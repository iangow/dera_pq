# Run the package's existing conversion functions, bypassing HEAD and download.
args <- commandArgs(trailingOnly = TRUE)
script <- sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE))
root <- normalizePath(file.path(dirname(script), "../.."))
for (source_file in list.files(file.path(root, "R"), full.names = TRUE)) {
  source(source_file)
}
archive <- args[[1]]
out <- args[[2]]
modified <- args[[3]]
file <- basename(archive)
dataset <- if (endsWith(file, "_notes.zip")) "dera_notes" else "dera"
cfg <- dera_datasets(dataset)
period <- cfg$period(file)
meta <- dera_metadata(dataset, file, paste0(cfg$zip_base_url, file), modified)
if (args[[4]] == "check") {
  available <- tibble::tibble(file = file, last_modified = modified,
                              last_modified_utc = http_datetime_iso(modified))
  current <- local_source_metadata(available, cfg, out)
  stopifnot(identical(current, available),
            nrow(files_to_update(available, current)) == as.integer(!nzchar(modified)))
  available$last_modified <- "Sun, 01 Jan 1995 00:00:00 GMT"
  stopifnot(nrow(files_to_update(available, current)) == 1L)
  for (name in names(cfg$table_specs)) {
    path <- file.path(out, cfg$schema, paste0(name, "_", period, ".parquet"))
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
arrow::set_cpu_count(threads)
for (pkg in c("lubridate", "purrr", "stringr")) loadNamespace(pkg)
elapsed <- function() unname(proc.time()[3])
# Time only Parquet row-group writes. Reading, any retries and temporary
# Arrow streams are included in the remaining conversion time.
write <- rows <- 0
write_group <- .write_row_group
.write_row_group <- function(writer, tab) {
  t <- elapsed()
  write_group(writer, tab)
  write <<- write + elapsed() - t
}
start <- proc.time()
# Optional table names allow a local comparison of just the affected members.
tables <- if (length(args) > 4L) args[-(1:4)] else names(cfg$table_specs)
stopifnot(all(tables %in% names(cfg$table_specs)))
for (table in tables) {
  spec <- cfg$table_specs[[table]]
  result <- .convert_member(
    archive, spec, table, period, file.path(out, cfg$schema), meta
  )
  rows <- rows + result$rows
}
duration <- proc.time() - start
parse <- unname(duration[3]) - write
cat(jsonlite::toJSON(list(
  elapsed = unname(duration[3]), cpu = sum(duration[1:2]), parse = parse,
  write = write, rows = rows, R = R.version.string,
  arrow = as.character(packageVersion("arrow"))
), auto_unbox = TRUE, digits = 8), "\n")
