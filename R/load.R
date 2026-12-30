#' Scan a local DERA table
#'
#' Reads the local Parquet repository without contacting the SEC. Use dplyr
#' verbs to select rows and columns before calling `dplyr::collect()`.
#'
#' @param table A statement table (`sub`, `num`, `tag` or `pre`) or a notes
#'   table (`sub_notes`, `num_notes`, `tag_notes`, `pre_notes`, `txt_notes`,
#'   `dim_notes`, `ren_notes` or `cal_notes`).
#' @param period One source quarter such as `"2024q1"` or, for notes, a month
#'   such as `"2025_10"`. Omit to scan all local periods outside `archive/`.
#'   When a quarter and a month within it both exist for the same table,
#'   the scan warns and uses the quarter. Request the month to read it alone.
#' @param data_dir Local Parquet repository root. Defaults to [dera_data_dir()].
#' @return A lazy Arrow Dataset. An unknown table or missing file is an error.
#' @examples
#' \dontrun{
#' library(dplyr)
#' load_dera("sub", "2024q1") |> count(form) |> collect()
#'
#' filings <- load_dera("sub") |>
#'   filter(form == "10-K") |>
#'   select(adsh, cik, filed)
#' ten_k <- collect(filings)
#'
#' load_dera("sub_notes") |> select(adsh, filed) |> head(10) |> collect()
#' }
#' @export
load_dera <- function(table, period = NULL, data_dir = NULL) {
  if (!is.character(table) || length(table) != 1L || is.na(table)) {
    stop("Supply one DERA table name.", call. = FALSE)
  }
  notes <- endsWith(table, "_notes")
  cfg <- dera_datasets(if (notes) "dera_notes" else "dera")
  if (!table %in% names(cfg$table_specs)) {
    stop("Unknown DERA table: ", table, call. = FALSE)
  }
  pattern <- .dera_period_pattern(cfg$dataset)
  dir <- file.path(dera_data_dir(data_dir), cfg$schema)
  if (!is.null(period)) {
    if (!is.character(period) || length(period) != 1L || is.na(period) ||
        !grepl(paste0("^", pattern, "$"), period)) {
      stop("Invalid source period for ", table, ".", call. = FALSE)
    }
    paths <- file.path(dir, paste0(table, "_", period, ".parquet"))
    if (!file.exists(paths) || dir.exists(paths)) {
      stop("Missing DERA file: ", paths, call. = FALSE)
    }
  } else {
    pattern <- paste0("^", table, "_", pattern, "[.]parquet$")
    paths <- list.files(dir, pattern, full.names = TRUE)
    paths <- paths[!dir.exists(paths)]
    if (!length(paths)) {
      stop("No Parquet files for ", table, " in ", dir, call. = FALSE)
    }
    if (notes) paths <- .prefer_quarters(paths)
  }
  arrow::open_dataset(paths, format = "parquet", partitioning = NULL)
}

.prefer_quarters <- function(paths) {
  monthly <- grep("_[0-9]{2}[.]parquet$", paths)
  if (!length(monthly)) return(paths)
  months <- as.integer(sub(".*_([0-9]{2})[.]parquet$", "\\1", paths[monthly]))
  quarters <- paste0(sub("_[0-9]{2}[.]parquet$", "", paths[monthly]),
                     "q", (months - 1L) %/% 3L + 1L, ".parquet")
  skip <- monthly[quarters %in% paths]
  if (!length(skip)) return(paths)
  warning("Using quarterly files instead of overlapping months: ",
          toString(basename(paths[skip])), call. = FALSE)
  paths[-skip]
}
