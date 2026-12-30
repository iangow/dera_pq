# R has already read .Renviron at startup. Consult only the requested key
# in the closest .env, without importing unrelated settings into the session.
.dera_setting <- function(key) {
  value <- Sys.getenv(key)
  if (nzchar(trimws(value))) return(value)

  dir <- getwd()
  repeat {
    path <- file.path(dir, ".env")
    if (file.exists(path) && !dir.exists(path)) break
    parent <- dirname(dir)
    if (identical(parent, dir)) return("")
    dir <- parent
  }

  # Use literal, single-line KEY=value assignments shared with Python.
  lines <- readLines(path, warn = FALSE, encoding = "UTF-8")
  prefix <- paste0("^\\s*(?:export\\s+)?", key, "\\s*=\\s*")
  entries <- grep(prefix, lines, perl = TRUE, value = TRUE)
  if (!length(entries)) return("")
  value <- trimws(sub(prefix, "", entries[[length(entries)]], perl = TRUE))
  if (startsWith(value, '"') || startsWith(value, "'")) {
    match <- regmatches(value, regexec("^(['\"])(.*)\\1\\s*(?:#.*)?$", value,
                                       perl = TRUE))[[1]]
    if (!length(match)) stop("Invalid quoted ", key, " in ", path, call. = FALSE)
    return(match[[3]])
  }
  trimws(sub("\\s+#.*$", "", value))
}

#' Find the default ZIP cache directory
#'
#' Uses `RAW_DATA_DIR` from the session or the nearest `.env`. If unset,
#' the root is `tools::R_user_dir("dera.pq", "cache")`. An explicit `cache`
#' path passed to an update function overrides this directory.
#'
#' @param dataset Either `"dera"` for statements or `"dera_notes"` for notes.
#' @return The cache path including the data set directory. No directory
#'   is created.
#' @export
dera_cache_dir <- function(dataset = c("dera", "dera_notes")) {
  dataset <- match.arg(dataset)
  root <- .dera_setting("RAW_DATA_DIR")
  if (!nzchar(root)) root <- tools::R_user_dir("dera.pq", "cache")
  file.path(path.expand(root), dataset)
}
