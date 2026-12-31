.true_values <- c("1", "T", "t", "TRUE", "True", "true")
.false_values <- c("0", "F", "f", "FALSE", "False", "false")

# Both the data-frame and Parquet paths use the same Arrow reader.
read_zip_table <- function(zip_file, spec, source_file = basename(zip_file),
                           table = spec$source) {
  tab <- read_parquet_input(zip_file, spec, source_file, table)
  df <- as.data.frame(tab)
  for (key in c("dera_initial_parse_problems", "dera_parse_problems", "dera_parse_repairs")) {
    attr(df, key) <- attr(tab, key)
  }
  df
}

read_parquet_input <- function(zip_file, spec, source_file, table) {
  tab <- .read_arrow_member(zip_file, spec)
  .warn_parsing_problems(attr(tab, "dera_parse_problems"), source_file, table, spec$source)
  tab
}

.read_tsv <- function(input, quote, convert, columns = character(),
                      block_size = 4L * 1024L * 1024L) {
  tryCatch(
    arrow::read_delim_arrow(
      input, delim = "\t", quote = quote,
      read_options = arrow::csv_read_options(
        column_names = columns, block_size = block_size
      ),
      convert_options = convert, as_data_frame = FALSE
    ),
    error = function(e) {
      # A long record can span multiple Arrow blocks. Retry just this
      # in-memory batch in one piece, without reopening the ZIP member.
      if (is.raw(input) && length(input) > block_size &&
          grepl("straddling object", conditionMessage(e), fixed = TRUE)) {
        return(.read_tsv(input, quote, convert, columns, length(input)))
      }
      if (!grepl("CSV parse error|CSV conversion error", conditionMessage(e))) {
        stop(e)
      }
      NULL
    }
  )
}

.member_layout <- function(zip_file, spec) {
  header <- readLines(unz(zip_file, spec$source), n = 1L, warn = FALSE)
  if (!length(header)) stop("Missing header in ", spec$source)
  columns <- strsplit(header, "\t", fixed = TRUE)[[1]]
  codes <- strsplit(spec$col_types, "", fixed = TRUE)[[1]]
  if (length(columns) != length(codes) || anyDuplicated(columns)) {
    stop("Unexpected header in ", spec$source)
  }

  types <- list(c = arrow::utf8(), i = arrow::int32(), d = arrow::float64(),
                l = arrow::boolean())
  schema <- do.call(arrow::schema, stats::setNames(types[codes], columns))
  convert <- arrow::csv_convert_options(
    col_types = schema, strings_can_be_null = TRUE,
    true_values = .true_values, false_values = .false_values
  )
  list(columns = columns, codes = codes, text = columns[codes == "c"],
       convert = convert)
}

.convert_dates <- function(values, spec) {
  # Parse only distinct dates, preserving the existing R date conventions.
  for (name in spec$date_cols) {
    x <- values[[name]]
    dates <- arrow::call_function("unique", x)
    index <- arrow::call_function(
      "index_in", x, options = list(value_set = dates, skip_nulls = FALSE)
    )
    parsed <- arrow::Array$create(lubridate::ymd(dates$as_vector()))
    values[[name]] <- arrow::call_function("take", parsed, index)
  }
  for (name in spec$datetime_cols) {
    values[[name]] <- arrow::Array$create(
      parse_sec_raw_datetime(values[[name]]$as_vector())
    )
  }
  do.call(arrow::Table$create, values)
}

.joined_records <- function(tab, text) {
  any(vapply(text, function(name) {
    .arrow_any(arrow::call_function(
      "match_substring", tab[[name]], options = list(pattern = "\n")
    ))
  }, logical(1)))
}

.arrow_any <- function(x) {
  isTRUE(arrow::call_function("any", x)$as_vector())
}

.arrow_text <- function(x, decoded = FALSE) {
  f <- arrow::call_function
  if (x$null_count == length(x)) return(x)
  trimmed <- f("ascii_trim", x, options = list(characters = " \t"))
  # The TSV reader already mapped "" and "NA" to null. Only trimming
  # or decoding quoted fields can expose additional null markers.
  if (!decoded && trimmed$Equals(x)) return(x)
  x <- trimmed
  nulls <- f("is_in", x, options = list(
    value_set = arrow::Array$create(c("", "NA")), skip_nulls = FALSE
  ))
  if (.arrow_any(nulls)) {
    x <- f("if_else", nulls, arrow::Scalar$create(NA_character_), x)
  }
  x
}

# Only materialise cells that start with a quote. If any are unmatched,
# keep *all* original fields, including earlier, correctly quoted footnotes.
.arrow_quotes <- function(values, text, keep_literal = FALSE) {
  f <- arrow::call_function
  decoded <- values
  problems <- data.frame()
  for (name in text) {
    x <- values[[name]]
    if (x$null_count == length(x)) next
    mask <- f("starts_with", x, options = list(pattern = '"'))
    if (!.arrow_any(mask)) next
    quoted <- f("filter", x, mask)
    counts <- f("count_substring", quoted, options = list(pattern = '"'))
    odd <- counts$as_vector() %% 2L == 1L
    if (any(odd)) {
      # Arrow positions are zero-based. Include the header in line numbers.
      index <- as.integer(f("indices_nonzero", mask)$as_vector())
      problems <- rbind(problems, data.frame(
        row = 2L + index[odd], col = match(name, names(values))
      ))
      keep_literal <- TRUE
    } else if (!keep_literal) {
      # Strip unescaped quotes and keep doubled quotes.
      field <- f("binary_replace_slice", quoted, options = list(
        start = 0L, stop = 1L, replacement = ""
      ))
      field <- f("replace_substring_regex", field, options = list(
        pattern = '"("?)', replacement = "\\1", max_replacements = -1L
      ))
      replacement <- .arrow_text(field, decoded = TRUE)
      # Only the mask and the replacements need to be contiguous.
      decoded[[name]] <- f(
        "replace_with_mask", x, do.call(arrow::concat_arrays, mask$chunks),
        do.call(arrow::concat_arrays, replacement$chunks)
      )
    }
  }
  list(values = if (keep_literal) values else decoded, problems = problems)
}
