# Run the package's existing conversion functions, bypassing HEAD and download.
args <- commandArgs(trailingOnly = TRUE)
script <- sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE))
root <- normalizePath(file.path(dirname(script), "../.."))
for (source_file in list.files(file.path(root, "R"), full.names = TRUE)) {
  source(source_file)
}
cfg <- dera_datasets("dera")
archive <- args[[1]]
out <- args[[2]]
modified <- args[[3]]
file <- basename(archive)
period <- cfg$period(file)
meta <- dera_metadata("dera", file, paste0(cfg$zip_base_url, file), modified)
if (args[[4]] == "check") {
  available <- tibble::tibble(file = file, last_modified = modified,
                              last_modified_utc = http_datetime_iso(modified))
  current <- local_source_metadata(available, cfg, out)
  stopifnot(identical(current, available),
            nrow(files_to_update(available, current)) == as.integer(!nzchar(modified)))
  available$last_modified <- "Sun, 01 Jan 1995 00:00:00 GMT"
  stopifnot(nrow(files_to_update(available, current)) == 1L)
  for (name in names(cfg$table_specs)) {
    path <- file.path(out, "dera", paste0(name, "_", period, ".parquet"))
    df <- arrow::read_parquet(path)
    stopifnot(nrow(df) == arrow::ParquetFileReader$create(path)$num_rows,
              identical(dera_file_metadata(path)[names(meta)], meta))
    if (name == "sub") {
      stopifnot(identical(attr(df$accepted, "tzone"), sec_raw_datetime_tz))
    }
    rm(df)
  }
  quit()
}
threads <- as.integer(Sys.getenv("POLARS_MAX_THREADS", "4"))
options(readr.num_threads = threads)
arrow::set_cpu_count(threads)
for (pkg in c("readr", "lubridate", "purrr", "stringr")) loadNamespace(pkg)
stopifnot(readr::readr_threads() == threads)
elapsed <- function() unname(proc.time()[3])
parse <- write <- rows <- 0
start <- proc.time()
for (table in names(cfg$table_specs)) {
  spec <- cfg$table_specs[[table]]
  t <- elapsed()
  df <- read_zip_table(archive, spec, file, table)
  parse <- parse + elapsed() - t
  rows <- rows + nrow(df)
  t <- elapsed()
  write_table_parquet(
    df, table, period, file.path(out, "dera"),
    c(meta, .parsing_metadata(df, table, spec$source), .datetime_metadata(spec))
  )
  write <- write + elapsed() - t
  rm(df)
}
duration <- proc.time() - start
cat(jsonlite::toJSON(list(
  elapsed = unname(duration[3]), cpu = sum(duration[1:2]), parse = parse,
  write = write, rows = rows, R = R.version.string,
  readr = as.character(packageVersion("readr")),
  arrow = as.character(packageVersion("arrow"))
), auto_unbox = TRUE, digits = 8), "\n")
