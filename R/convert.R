.valid_zip_file <- function(path) {
  file.exists(path) &&
    isTRUE(file.info(path)$size > 0) &&
    !inherits(try(utils::unzip(path, list = TRUE), silent = TRUE), "try-error")
}

.zip_cache_file <- function(file, cfg, data_dir = NULL, cache = TRUE) {
  if (isFALSE(cache) || is.null(cache)) {
    return(NULL)
  }

  cache_dir <- if (isTRUE(cache)) {
    dera_cache_dir(cfg$schema)
  } else {
    path.expand(cache)
  }

  file.path(cache_dir, basename(file))
}

.zip_cache_metadata_file <- function(cache_file) {
  paste0(cache_file, ".dcf")
}

.read_zip_cache_metadata <- function(cache_file) {
  metadata_file <- .zip_cache_metadata_file(cache_file)
  if (!file.exists(metadata_file)) {
    return(NULL)
  }

  metadata <- tryCatch(
    as.list(read.dcf(metadata_file)[1, ]),
    error = function(e) NULL
  )
  if (is.null(metadata)) {
    return(NULL)
  }
  metadata
}

.write_zip_cache_metadata <- function(cache_file, url, last_modified = NULL) {
  metadata_file <- .zip_cache_metadata_file(cache_file)
  dir.create(dirname(metadata_file), recursive = TRUE, showWarnings = FALSE)
  metadata <- list(
    URL = url,
    "Last-Modified" = last_modified %||% "",
    "Last-Modified-UTC" = http_datetime_iso(last_modified),
    "Downloaded-At-UTC" = format(Sys.time(), "%Y-%m-%dT%H:%M:%SZ", tz = "UTC")
  )
  write.dcf(as.data.frame(metadata, check.names = FALSE), metadata_file)
  invisible(metadata_file)
}

.zip_cache_metadata_matches <- function(cache_file, last_modified = NULL) {
  if (is.null(last_modified) || !nzchar(last_modified)) {
    return(TRUE)
  }

  metadata <- .read_zip_cache_metadata(cache_file)
  if (is.null(metadata)) {
    return(FALSE)
  }

  cached_modified <- metadata[["Last-Modified"]] %||% ""
  nzchar(cached_modified) && http_datetime_equal(cached_modified, last_modified)
}

sec_raw_datetime_tz <- "America/New_York"

parse_sec_raw_datetime <- function(x) {
  lubridate::ymd_hms(x, tz = sec_raw_datetime_tz)
}

# A quoted field spanning physical lines can silently absorb later records.
# Its presence triggers a retry. Only the literal reread has reliable rows.
.has_joined_record <- function(df) {
  any(vapply(df, function(x) {
    is.character(x) && any(grepl("\n", x, fixed = TRUE, useBytes = TRUE))
  }, logical(1)))
}

# After a literal reread, every row corresponds to one physical line.
# Look only at fields beginning with a quote. Doubled quotes are balanced.
.literal_quote_problems <- function(df, source) {
  dplyr::bind_rows(lapply(seq_along(df), function(col) {
    x <- df[[col]]
    if (!is.character(x)) return(NULL)
    i <- which(startsWith(x, '"'))
    if (!length(i)) return(NULL)
    odd <- stringr::str_count(x[i], stringr::fixed('"')) %% 2L == 1L
    if (!any(odd)) return(NULL)
    tibble::tibble(
      row = i[odd] + 1L, col = col, expected = "balanced quotes",
      actual = "unmatched opening quote", file = source
    )
  }))
}

read_zip_table <- function(zip_file, spec, source_file = basename(zip_file),
                           table = spec$source) {
  parsed <- .read_zip_table_once(
    unz(zip_file, spec$source),
    spec = spec
  )
  initial_problems <- parsed$problems
  repairs <- character()
  joined <- !is.null(spec$fallback_quote) && .has_joined_record(parsed$df)
  if (joined) parsed$df <- NULL

  if (!is.null(spec$fallback_quote) && (joined || nrow(initial_problems) > 0)) {
    fallback_spec <- spec
    fallback_spec$quote <- spec$fallback_quote
    parsed_fallback <- .read_zip_table_once(
      unz(zip_file, spec$source),
      spec = fallback_spec
    )
    # A literal read may expose extra tabs that were hidden in a merged
    # record. Keep the separate records and let tab repair handle them.
    if (joined || nrow(parsed_fallback$problems) <= nrow(parsed$problems)) {
      parsed <- parsed_fallback
      initial_problems <- parsed$problems
      repairs <- c(repairs, "quote-fallback")
    }
  }

  if (nrow(parsed$problems) > 0 && isTRUE(spec$repair_tabs)) {
    repaired_input <- .repair_zip_table_tabs(zip_file, spec)
    repair_spec <- spec
    if (!is.null(spec$fallback_quote)) {
      repair_spec$quote <- spec$fallback_quote
    }
    parsed_repaired <- .read_zip_table_once(
      repaired_input,
      spec = repair_spec
    )
    if (nrow(parsed_repaired$problems) <= nrow(parsed$problems)) {
      parsed <- parsed_repaired
      repairs <- union(repairs, "tab-repair")
    }
  }

  if ("quote-fallback" %in% repairs) {
    # Count every unmatched field, even if the first read joined several
    # records or emitted multiple warnings for the same opening quote.
    quotes <- .literal_quote_problems(parsed$df, spec$source)
    initial_problems <- dplyr::bind_rows(initial_problems, quotes)
    initial_problems <- initial_problems[order(initial_problems$row), ]
  }

  df <- parsed$df

  problems <- .warn_parsing_problems(
    problems = parsed$problems,
    source_file = source_file,
    table = table,
    source = spec$source,
    parsing_warning = parsed$parsing_warning
  )
  attr(df, "dera_parse_problems") <- problems
  attr(df, "dera_initial_parse_problems") <- initial_problems
  attr(df, "dera_parse_repairs") <- repairs

  for (col in spec$date_cols) {
    df[[col]] <- lubridate::ymd(df[[col]])
  }
  for (col in spec$datetime_cols) {
    df[[col]] <- parse_sec_raw_datetime(df[[col]])
  }

  df
}

.read_zip_table_once <- function(input, spec) {
  types <- spec$col_types
  col <- spec$decimal_col
  if (!is.null(col)) substr(types, col, col) <- "c"
  parsing_warning <- FALSE
  df <- withCallingHandlers(
    readr::read_tsv(
      input,
      col_types = types,
      progress = FALSE,
      quote = spec$quote %||% "\""
    ),
    warning = function(cnd) {
      if (grepl("One or more parsing issues", conditionMessage(cnd), fixed = TRUE)) {
        parsing_warning <<- TRUE
        rlang::cnd_muffle(cnd)
      }
    }
  )

  problems <- readr::problems(df)
  if (!is.null(col)) {
    # readr can lose a digit when it scales a large integer by 10^4
    # before converting it back to a double. Drop only all-zero fractions.
    tokens <- sub("^([+-]?[0-9]+)\\.0+$", "\\1", df[[col]], perl = TRUE)
    values <- suppressWarnings(readr::parse_double(tokens))
    issues <- readr::problems(values)
    if (nrow(issues)) {
      issues$row <- issues$row + 1L  # header
      issues$col <- col
      issues$file <- spec$source
      problems <- dplyr::bind_rows(problems, issues)
      problems <- problems[order(problems$row), ]
    }
    df[[col]] <- values
  }

  list(df = df, problems = problems, parsing_warning = parsing_warning)
}

.repair_zip_table_tabs <- function(zip_file, spec) {
  con <- unz(zip_file, spec$source)
  on.exit(close(con), add = TRUE)
  lines <- readLines(con, warn = FALSE)
  I(paste(.repair_tsv_lines(lines, nchar(spec$col_types)), collapse = "\n"))
}

.repair_tsv_lines <- function(lines, expected_cols) {
  vapply(lines, .repair_tsv_line, character(1), expected_cols = expected_cols)
}

.repair_tsv_line <- function(line, expected_cols) {
  fields <- strsplit(line, "\t", fixed = TRUE)[[1]]
  n_fields <- length(fields)

  if (n_fields == expected_cols) {
    return(line)
  }
  if (n_fields < expected_cols) {
    return(paste(c(fields, rep("", expected_cols - n_fields)), collapse = "\t"))
  }

  paste(
    c(fields[seq_len(expected_cols - 1L)],
      paste(fields[expected_cols:n_fields], collapse = " ")),
    collapse = "\t"
  )
}

.parsing_metadata <- function(df, table, source) {
  problems <- attr(df, "dera_parse_problems")
  if (is.null(problems)) {
    problems <- readr::problems(df)
  }
  initial_problems <- attr(df, "dera_initial_parse_problems")
  if (is.null(initial_problems)) {
    initial_problems <- problems
  }
  repairs <- attr(df, "dera_parse_repairs") %||% character()

  list(
    dera_source_table = table,
    dera_source_inner_file = source,
    dera_parse_problem_count = as.character(nrow(problems)),
    dera_parse_problem_rows = paste(utils::head(problems$row, 50), collapse = ","),
    dera_initial_parse_problem_count = as.character(nrow(initial_problems)),
    dera_initial_parse_problem_rows = paste(utils::head(initial_problems$row, 50), collapse = ","),
    dera_parse_repairs = paste(repairs, collapse = ",")
  )
}

.datetime_metadata <- function(spec) {
  datetime_cols <- spec$datetime_cols %||% character()
  if (length(datetime_cols) == 0L) {
    return(list())
  }

  list(
    dera_datetime_columns = paste(datetime_cols, collapse = ","),
    dera_datetime_timezone = sec_raw_datetime_tz
  )
}

.warn_parsing_problems <- function(problems, source_file, table, source,
                                   parsing_warning = FALSE) {
  if (!isTRUE(parsing_warning) && nrow(problems) == 0) {
    return(invisible(problems))
  }

  details <- .format_parsing_problems(problems)
  warning(
    paste0(
      "Parsing issues in SEC source file '", source_file, "', table '", table,
      "' (", source, "): ", nrow(problems), " issue(s).",
      details
    ),
    call. = FALSE
  )
  invisible(problems)
}

.format_parsing_problems <- function(problems, n = 5) {
  if (nrow(problems) == 0) {
    return("")
  }

  shown <- utils::head(problems, n)
  lines <- purrr::pmap_chr(shown, function(row, col, expected, actual, file, ...) {
    paste0(
      "\n  row ", row,
      ", col ", col,
      ": expected ", expected,
      ", actual ", actual
    )
  })

  more <- nrow(problems) - length(lines)
  if (more > 0) {
    lines <- c(lines, paste0("\n  ... and ", more, " more issue(s)"))
  }

  paste0(lines, collapse = "")
}

write_table_parquet <- function(df, table, period, pq_dir, metadata) {
  dir.create(pq_dir, recursive = TRUE, showWarnings = FALSE)
  pq_file <- file.path(pq_dir, paste0(table, "_", period, ".parquet"))
  write_parquet_with_metadata(df, sink = pq_file, metadata = metadata)

  pq_file
}

update_dataset_file <- function(file, dataset, data_dir = NULL,
                                user_agent = NULL, last_modified = NULL,
                                quiet = FALSE, cache = TRUE, archive = FALSE) {
  cfg <- dera_datasets(dataset)
  data_dir <- dera_data_dir(data_dir)
  user_agent <- dera_user_agent(user_agent)
  source_url <- paste0(cfg$zip_base_url, file)
  if (is.null(last_modified)) {
    last_modified <- get_last_modified(source_url, user_agent = user_agent)
  }
  zip_file <- download_zip(
    source_url,
    user_agent = user_agent,
    quiet = quiet,
    cache_file = .zip_cache_file(file, cfg, data_dir, cache = cache),
    last_modified = last_modified,
    required = vapply(cfg$table_specs, `[[`, "", "source"),
    archive = archive
  )
  last_modified <- attr(zip_file, "last_modified") %||% last_modified
  if (isFALSE(cache) || is.null(cache)) {
    on.exit(unlink(zip_file), add = TRUE)
  }

  period <- cfg$period(file)
  pq_dir <- file.path(data_dir, cfg$schema)
  metadata <- dera_metadata(
    dataset = cfg$dataset,
    file = file,
    source_url = source_url,
    last_modified = last_modified
  )

  out <- purrr::imap_chr(cfg$table_specs, function(spec, table) {
    df <- read_zip_table(
      zip_file,
      spec,
      source_file = file,
      table = table
    )
    write_table_parquet(
      df,
      table,
      period,
      pq_dir,
      metadata = c(
        metadata,
        .parsing_metadata(df, table, spec$source),
        .datetime_metadata(spec)
      )
    )
  })

  tibble::tibble(
    dataset = cfg$dataset,
    file = file,
    period = period,
    table = names(out),
    parquet_file = unname(out)
  )
}

#' Update one SEC DERA Financial Statement Data Set source file
#'
#' Downloads one SEC DERA Financial Statement Data Set zip file and writes its
#' component Parquet files under `$DATA_DIR/dera`.
#'
#' @param file Zip file name from the SEC DERA page, such as `"2024q1.zip"`.
#' @param data_dir Root of the local Parquet repository. Defaults to `DATA_DIR`.
#' @param user_agent Optional SEC-compliant user agent. If omitted, resolved
#'   using `dera_user_agent()`.
#' @param quiet If `TRUE`, suppress progress messages.
#' @param cache If `TRUE`, use [dera_cache_dir()] under `RAW_DATA_DIR`
#'   or the R user cache. If a string, use that directory
#'   as the zip cache. If `FALSE`, download to a temporary file and delete it
#'   after processing.
#' @param archive If `TRUE`, preserve a previous cached ZIP and its metadata
#'   under a timestamped `archive/` subdirectory before replacement. Ignored
#'   when caching is disabled.
#'
#' @return A tibble describing the Parquet files written.
#' @export
update_dera_file <- function(file, data_dir = NULL,
                             user_agent = NULL,
                             quiet = FALSE,
                             cache = TRUE,
                             archive = FALSE) {
  update_dataset_file(
    file = file,
    dataset = "dera",
    data_dir = data_dir,
    user_agent = user_agent,
    quiet = quiet,
    cache = cache,
    archive = archive
  )
}

#' Update one SEC DERA Financial Statement and Notes source file
#'
#' Downloads one SEC DERA Financial Statement and Notes zip file and writes its
#' component Parquet files under `$DATA_DIR/dera_notes`.
#'
#' @inheritParams update_dera_file
#'
#' @return A tibble describing the Parquet files written.
#' @export
update_dera_notes_file <- function(file, data_dir = NULL,
                                   user_agent = NULL,
                                   quiet = FALSE,
                                   cache = TRUE,
                                   archive = FALSE) {
  update_dataset_file(
    file = file,
    dataset = "dera_notes",
    data_dir = data_dir,
    user_agent = user_agent,
    quiet = quiet,
    cache = cache,
    archive = archive
  )
}
