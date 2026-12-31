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

.parsing_metadata <- function(df, table, source, diagnostics = attributes(df)) {
  problems <- diagnostics$dera_parse_problems %||% data.frame()
  initial_problems <- diagnostics$dera_initial_parse_problems %||% problems
  repairs <- diagnostics$dera_parse_repairs %||% character()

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

.warn_parsing_problems <- function(problems, source_file, table, source) {
  if (nrow(problems) == 0) {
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
                                quiet = FALSE, cache = TRUE, archive = FALSE,
                                workers = 1L, prefetch = .native_prefetch(),
                                pool = NULL) {
  cfg <- dera_datasets(dataset)
  workers <- .worker_count(workers, cfg$table_specs, prefetch)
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

  if (is.null(pool) && workers > 1L) {
    pool <- .start_workers(workers)
    on.exit(parallel::stopCluster(pool), add = TRUE)
  }
  out <- .convert_tables(zip_file, cfg$table_specs, period, pq_dir, metadata,
                         pool, prefetch)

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
#' @inheritParams update_dera
#'
#' @return A tibble describing the Parquet files written.
#' @export
update_dera_file <- function(file, data_dir = NULL,
                             user_agent = NULL,
                             quiet = FALSE,
                             cache = TRUE,
                             archive = FALSE,
                             workers = 1L,
                             prefetch = .native_prefetch()) {
  update_dataset_file(
    file = file,
    dataset = "dera",
    data_dir = data_dir,
    user_agent = user_agent,
    quiet = quiet,
    cache = cache,
    archive = archive,
    workers = workers,
    prefetch = prefetch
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
                                   archive = FALSE,
                                   workers = 1L,
                                   prefetch = .native_prefetch()) {
  update_dataset_file(
    file = file,
    dataset = "dera_notes",
    data_dir = data_dir,
    user_agent = user_agent,
    quiet = quiet,
    cache = cache,
    archive = archive,
    workers = workers,
    prefetch = prefetch
  )
}
