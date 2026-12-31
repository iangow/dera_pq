parse_http_datetime_utc <- function(x) {
  if (is.null(x) || length(x) == 0 || is.na(x) || !nzchar(x)) {
    return(as.POSIXct(NA_real_, origin = "1970-01-01", tz = "UTC"))
  }
  parsed <- strptime(x, format = "%a, %d %b %Y %H:%M:%S GMT", tz = "GMT")
  structure(as.numeric(parsed), class = c("POSIXct", "POSIXt"), tzone = "UTC")
}

http_datetime_iso <- function(x) {
  parsed <- parse_http_datetime_utc(x)
  if (is.na(parsed)) {
    return("")
  }
  format(parsed, "%Y-%m-%dT%H:%M:%SZ", tz = "UTC")
}

http_datetime_equal <- function(x, y) {
  parsed_x <- parse_http_datetime_utc(x)
  parsed_y <- parse_http_datetime_utc(y)
  if (is.na(parsed_x) || is.na(parsed_y)) {
    return(FALSE)
  }
  identical(as.numeric(parsed_x), as.numeric(parsed_y))
}

dera_metadata <- function(dataset, file, source_url, last_modified) {
  list(
    dera_dataset = dataset,
    dera_source_file = file,
    dera_source_url = source_url,
    last_modified = last_modified %||% "",
    last_modified_utc = http_datetime_iso(last_modified)
  )
}

write_parquet_with_metadata <- function(df, sink, metadata) {
  tab <- arrow::as_arrow_table(df)
  existing <- tab$schema$metadata
  metadata <- scalar_parquet_metadata(c(existing, metadata))
  tab <- tab$ReplaceSchemaMetadata(metadata)
  arrow::write_parquet(tab, sink = sink)
}

scalar_parquet_metadata <- function(metadata) {
  if (is.null(metadata)) {
    return(list())
  }

  keep <- vapply(
    metadata,
    function(x) is.atomic(x) && length(x) == 1L && !is.na(x),
    logical(1)
  )
  metadata <- lapply(metadata[keep], as.character)
  metadata[!duplicated(names(metadata), fromLast = TRUE)]
}

.parquet_footer <- function(path) {
  file <- arrow::ReadableFile$create(path)
  on.exit(file$close())
  reader <- arrow::ParquetFileReader$create(file)
  reader$GetSchema()$metadata %||% list()
}

read_parquet_metadata <- function(path) {
  if (!file.exists(path)) {
    return(list())
  }
  tryCatch(.parquet_footer(path), error = function(e) list())
}

#' Read DERA metadata embedded in a Parquet file
#'
#' The metadata includes `dera_source_file` and `dera_source_url` for the SEC ZIP,
#' `dera_source_table` and `dera_source_inner_file` for its contents, and the
#' ZIP's HTTP `last_modified` date and `last_modified_utc` equivalent when known.
#' Use [local_dera_periods()] to check the revision across tables.
#'
#' @param path Path to a Parquet file written by either DERA package.
#'
#' @return A named list of Parquet schema metadata.
#' @export
dera_file_metadata <- function(path) {
  read_parquet_metadata(path)
}

metadata_last_modified_utc <- function(path) {
  metadata <- read_parquet_metadata(path)
  value <- metadata[["last_modified_utc"]]
  if (is.null(value) || is.na(value) || !nzchar(value)) {
    return("")
  }
  value
}

`%||%` <- function(x, y) {
  if (is.null(x)) y else x
}
