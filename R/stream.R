# Finish the current physical record. Keeping the tail as bytes also works
# when the buffer ends in the middle of a UTF-8 character or a CRLF pair.
.read_block <- function(input, size) {
  block <- readBin(input, "raw", n = size)
  if (length(block) == size && block[size] != as.raw(10L)) {
    tail <- readLines(input, n = 1L, warn = FALSE, encoding = "bytes")
    if (length(tail)) {
      rest <- c(charToRaw(tail), as.raw(10L))
      block[size + seq_along(rest)] <- rest
    }
  }
  block
}

# A reader can emit batches to an open writer or collect a small data frame.
# If the quoting rule changes, discard the entire attempt, including any
# earlier (apparently valid) quoted fields.
.read_batches <- function(zip_file, spec, layout, mode, emit, size,
                          prefetch) {
  if (prefetch) {
    reader <- .prefetch_blocks(zip_file, spec$source, size)
    on.exit(reader$close())
    next_block <- reader$read
  } else {
    input <- unz(zip_file, spec$source, open = "rb")
    on.exit(close(input))
    readLines(input, n = 1L, warn = FALSE)
    next_block <- function() .read_block(input, size)
  }
  retry <- mode == "repair"
  literal <- mode != "quoted" && !is.null(spec$fallback_quote)
  quote <- if (literal) spec$fallback_quote else spec$quote
  columns <- layout$columns
  initial <- problems <- data.frame(row = integer())
  repairs <- character()
  rows <- n <- 0L
  offset <- 1L
  repeat {
    block <- next_block()
    if (!length(block)) break
    if (retry) nl <- .record_ends(block)
    tab <- .read_tsv(block, quote, layout$convert, columns)
    if (is.null(tab)) {
      if (!retry) return(list(retry = if (literal) "quoted" else "repair"))
      if (spec$repair_tabs) {
        fixed <- .repair_tabs(block, length(columns), nl)
        if (length(fixed$rows)) {
          initial <- dplyr::bind_rows(initial, data.frame(row = offset + fixed$rows))
          repairs <- c("quote-fallback", "tab-repair")
          block <- fixed$block
          tab <- .read_tsv(block, quote, layout$convert, columns)
        }
      }
      if (is.null(tab)) {
        parsed <- .diagnose_block(.block_lines(block), columns, layout$codes,
                                  quote, offset, spec$source)
        tab <- parsed$table
        problems <- dplyr::bind_rows(problems, parsed$problems)
      }
    }
    if (mode == "quoted" && !is.null(spec$fallback_quote) &&
        .joined_records(tab, layout$text)) return(list(retry = "repair"))
    if (!identical(names(tab), columns)) stop("Unexpected columns in ", spec$source)
    values <- stats::setNames(tab$columns, columns)
    for (name in layout$text) {
      values[[name]] <- .arrow_text(values[[name]])
    }
    if (literal) {
      decoded <- .arrow_quotes(values, layout$text, keep_literal = retry)
      if (nrow(decoded$problems)) {
        if (!retry) return(list(retry = "repair"))
        issues <- decoded$problems
        index <- issues$row - 1L
        if (nrow(tab) < length(nl)) {
          starts <- c(0L, nl[-length(nl)]) + 1L
          present <- nl > starts + as.integer(block[starts] == as.raw(13L))
          index <- which(present)[index]
        }
        issues$row <- offset + index
        initial <- dplyr::bind_rows(initial, issues)
        repairs <- union(repairs, "quote-fallback")
      }
      values <- decoded$values
    }
    emit(.convert_dates(values, spec))
    rows <- rows + nrow(tab)
    if (retry) offset <- offset + length(nl)
    n <- n + 1L
    # Release the previous batch before reading more ZIP bytes. R's
    # allocator does not track all of Arrow's native buffers.
    block <- tab <- values <- decoded <- NULL
    if (n %% 2L == 0L) gc(full = FALSE)
  }
  if (n == 0L) {
    # Use the original header for the typed, zero-row result.
    empty <- .read_tsv(unz(zip_file, spec$source), quote, layout$convert)
    emit(.convert_dates(stats::setNames(empty$columns, columns), spec))
  }
  initial <- dplyr::bind_rows(initial, problems)
  list(rows = rows, dera_parse_problems = problems,
       dera_initial_parse_problems = initial[order(initial$row), , drop = FALSE],
       dera_parse_repairs = repairs)
}

.read_member <- function(zip_file, spec, size, attempt, prefetch = FALSE) {
  layout <- .member_layout(zip_file, spec)
  mode <- if (is.null(spec$fallback_quote)) "quoted" else "fields"
  produce <- function(emit) {
    .read_batches(zip_file, spec, layout, mode, emit, size, prefetch)
  }
  repeat {
    result <- attempt(produce, mode == "repair")
    if (is.null(result$retry)) return(result)
    prefetch <- FALSE  # Reread a malformed member directly from the ZIP.
    mode <- result$retry
  }
}

.block_size <- 40L * 1024L * 1024L

.read_arrow_member <- function(zip_file, spec, size = .block_size) {
  parts <- list()
  stats <- .read_member(zip_file, spec, size, function(produce, repair) {
    parts <<- list()
    produce(function(tab) parts[[length(parts) + 1L]] <<- tab)
  })
  result <- do.call(arrow::concat_tables, c(parts, list(unify_schemas = FALSE)))
  result <- .finish_repair(result, stats, spec)
  for (key in setdiff(names(stats), "rows")) attr(result, key) <- stats[[key]]
  result
}

# A type error alone does not justify changing the quoting convention.
# Defer decoding until we know there were no quote or tab repairs.
.finish_repair <- function(tab, stats, spec) {
  if (is.null(spec$fallback_quote) || length(stats$dera_parse_repairs) ||
      !nrow(stats$dera_parse_problems)) return(tab)
  text <- names(tab)[strsplit(spec$col_types, "", fixed = TRUE)[[1]] == "c"]
  values <- stats::setNames(tab$columns, names(tab))
  do.call(arrow::Table$create, .arrow_quotes(values, text)$values)
}

# Arrow fixes schema metadata at open. A clean attempt can write directly
# to staged Parquet. During repairs, spool Arrow batches until the final
# diagnostics are known, then replay them once into the same Parquet writer.
.write_batches <- function(path, produce, metadata = NULL) {
  sink <- arrow::FileOutputStream$create(path)
  writer <- NULL
  on.exit(sink$close())
  on.exit({
    if (!is.null(writer)) {
      if (is.null(metadata)) writer$close() else writer$Close()
    }
  }, add = TRUE, after = FALSE)
  produce(function(tab) {
    if (is.null(writer)) {
      if (is.null(metadata)) {
        writer <<- arrow::RecordBatchStreamWriter$create(sink, tab$schema)
      } else {
        schema <- tab$schema$WithMetadata(scalar_parquet_metadata(
          c(tab$schema$metadata, metadata)
        ))
        props <- arrow::ParquetWriterProperties$create(names(tab), version = "2.4")
        writer <<- arrow::ParquetFileWriter$create(schema, sink, properties = props)
      }
    }
    if (is.null(metadata)) {
      writer$write_table(tab)
    } else {
      .write_row_group(writer, tab)
    }
  })
}

.write_row_group <- function(writer, tab) {
  writer$WriteTable(tab, chunk_size = max(1L, nrow(tab)))
}

.replay_batches <- function(path, emit) {
  input <- arrow::ReadableFile$create(path)
  on.exit(input$close())
  reader <- arrow::RecordBatchStreamReader$create(input)
  on.exit(reader$Close(), add = TRUE, after = FALSE)
  i <- 0L
  repeat {
    batch <- reader$read_next_batch()
    if (is.null(batch)) break
    emit(arrow::Table$create(batch))
    i <- i + 1L
    if (i %% 16L == 0L) gc(full = FALSE)
  }
}

.convert_member <- function(zip_file, spec, table, period, pq_dir, metadata,
                            size = .block_size, prefetch = FALSE) {
  dir.create(pq_dir, recursive = TRUE, showWarnings = FALSE)
  path <- file.path(pq_dir, paste0(table, "_", period, ".parquet"))
  stage <- tempfile(tmpdir = pq_dir)
  on.exit(unlink(stage))
  meta <- function(stats = list()) {
    c(metadata, .parsing_metadata(NULL, table, spec$source, stats),
      .datetime_metadata(spec))
  }
  stats <- .read_member(zip_file, spec, size, function(produce, repair) {
    if (!repair) return(.write_batches(stage, produce, meta()))

    spool <- tempfile()
    on.exit(unlink(spool))
    parsed <- .write_batches(spool, produce)
    .warn_parsing_problems(parsed$dera_parse_problems, basename(zip_file),
                           table, spec$source)
    .write_batches(stage, function(emit) {
      .replay_batches(spool, function(tab) emit(.finish_repair(tab, parsed, spec)))
    }, meta(parsed))
    parsed
  }, prefetch = prefetch)
  if (!file.rename(stage, path)) stop("Could not replace ", path)
  list(path = path, rows = stats$rows)
}
