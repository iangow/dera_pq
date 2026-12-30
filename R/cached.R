#' List ZIPs in the local cache
#'
#' Lists local ZIP filenames for one data set without contacting the SEC or
#' opening the archives. Partial downloads and archived copies are excluded.
#' Use [available_dera_files()] to check the SEC website.
#'
#' @param dataset Either `"dera"` for statements or `"dera_notes"` for notes.
#' @param cache Optional directory holding the ZIPs. Defaults to
#'   [dera_cache_dir()] for the selected data set.
#' @return A tibble with `file`, `last_modified`, `last_modified_utc` and
#'   `size_bytes`. Revision dates come from the adjacent `.zip.dcf` record.
#'   Unknown revisions are missing. A missing directory gives zero rows.
#' @examples
#' cached_dera(cache = tempdir())
#' @export
cached_dera <- function(dataset = c("dera", "dera_notes"), cache = NULL) {
  dataset <- match.arg(dataset)
  dir <- cache %||% dera_cache_dir(dataset)
  if (!is.character(dir) || length(dir) != 1L || is.na(dir) || !nzchar(dir)) {
    stop("Supply a cache directory.", call. = FALSE)
  }
  paths <- list.files(path.expand(dir), .dera_zip_pattern(dataset), full.names = TRUE)
  paths <- paths[!dir.exists(paths)]
  modified <- vapply(paths, function(path) {
    record <- .read_zip_cache_metadata(path)
    record[["Last-Modified"]] %||% ""
  }, character(1), USE.NAMES = FALSE)
  utc <- vapply(modified, http_datetime_iso, character(1), USE.NAMES = FALSE)
  tibble::tibble(
    file = basename(paths),
    last_modified = dplyr::na_if(modified, ""),
    last_modified_utc = dplyr::na_if(utc, ""),
    size_bytes = file.size(paths)
  )
}
