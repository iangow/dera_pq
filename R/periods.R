.dera_period_pattern <- function(dataset) {
  if (dataset == "dera") "[0-9]{4}q[1-4]" else "[0-9]{4}(q[1-4]|_(0[1-9]|1[0-2]))"
}

.dera_zip_pattern <- function(dataset, period = .dera_period_pattern(dataset)) {
  suffix <- if (dataset == "dera") "" else "_notes(_[0-9]+)?"
  paste0("^", period, suffix, "[.]zip$")
}

# Sort by start month, putting a quarter before a month with the same start.
.order_periods <- function(period) {
  quarter <- substr(period, 5, 5) == "q"
  month <- as.integer(substring(period, 6))
  month[quarter] <- 3L * month[quarter] - 2L
  order(substr(period, 1, 4), month, !quarter)
}

.period_source <- function(metadata, dataset, period) {
  field <- function(key) {
    vapply(metadata, function(m) m[[key]] %||% "", character(1))
  }
  file <- unique(field("dera_source_file"))
  if (length(file) != 1L || !grepl(.dera_zip_pattern(dataset, period), file) ||
      any(field("dera_dataset") != dataset) ||
      any(field("dera_source_table") != names(metadata))) {
    return(list(file = NA_character_, utc = NA_character_))
  }
  utc <- unique(field("last_modified_utc"))
  if (length(utc) != 1L || !nzchar(utc) ||
      !all(vapply(field("last_modified"), http_datetime_iso, character(1)) == utc)) {
    utc <- NA_character_
  }
  list(file = file, utc = utc)
}

#' List source periods in the local Parquet repository
#'
#' Reads only Parquet footers under `DATA_DIR/dera` or `DATA_DIR/dera_notes`.
#' Shows every period with at least one table, including overlapping quarters
#' and months. Excludes archived files. No SEC requests or ZIPs are needed.
#'
#' @param dataset Either `"dera"` for statements or `"dera_notes"` for notes.
#' @param data_dir Local Parquet repository root. Defaults to [dera_data_dir()]
#'   with prompting disabled.
#' @return A tibble in chronological order with one row per `period`. A missing
#'   directory gives zero rows. `n_tables` counts readable footers. `complete`
#'   indicates that all four statement or eight notes tables have readable
#'   footers. `missing_tables` and `unreadable_tables` list names separated by
#'   commas, or an empty string if none. For complete periods, `file` gives
#'   the shared source ZIP and `last_modified_utc` its recorded SEC revision.
#'   Missing or inconsistent source metadata leaves the corresponding value
#'   missing. This checks neither data rows nor the current SEC revision.
#' @seealso [cached_dera()], [load_dera()], [dera_file_metadata()]
#' @examples
#' local_dera_periods(data_dir = tempdir())
#' @export
local_dera_periods <- function(dataset = c("dera", "dera_notes"), data_dir = NULL) {
  dataset <- match.arg(dataset)
  tables <- names(dera_datasets(dataset)$table_specs)
  dir <- file.path(dera_data_dir(data_dir, prompt = FALSE), dataset)
  pattern <- paste0("^(", paste(tables, collapse = "|"), ")_(",
                    .dera_period_pattern(dataset), ")[.]parquet$")
  paths <- list.files(dir, pattern, full.names = TRUE)
  files <- basename(paths[!dir.exists(paths)])
  periods <- unique(sub(pattern, "\\2", files))
  periods <- periods[.order_periods(periods)]

  result <- tibble::tibble(
    period = periods, n_tables = 0L, complete = FALSE,
    file = NA_character_, last_modified_utc = NA_character_,
    missing_tables = "", unreadable_tables = ""
  )
  for (i in seq_along(periods)) {
    period <- periods[[i]]
    expected <- paste0(tables, "_", period, ".parquet")
    found <- expected %in% files
    metadata <- lapply(file.path(dir, expected[found]), function(path) {
      tryCatch(.parquet_footer(path), error = function(e) NULL)
    })
    names(metadata) <- tables[found]
    readable <- !vapply(metadata, is.null, logical(1))
    result$n_tables[i] <- sum(readable)
    result$missing_tables[i] <- toString(tables[!found])
    result$unreadable_tables[i] <- toString(names(metadata)[!readable])
    result$complete[i] <- all(found) && all(readable)
    if (result$complete[i]) {
      source <- .period_source(metadata, dataset, period)
      result$file[i] <- source$file
      result$last_modified_utc[i] <- source$utc
    }
  }
  result
}
