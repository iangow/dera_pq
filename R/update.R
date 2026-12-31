update_dataset <- function(dataset, data_dir = NULL,
                           user_agent = NULL,
                           archive_orphans = FALSE, quiet = FALSE,
                           cache = TRUE, force = FALSE,
                           archive = FALSE, workers = 1L,
                           prefetch = .native_prefetch()) {
  cfg <- dera_datasets(dataset)
  workers <- .worker_count(workers, cfg$table_specs, prefetch)
  data_dir <- dera_data_dir(data_dir)
  user_agent <- dera_user_agent(user_agent)

  available <- available_dera_files(cfg$dataset, user_agent = user_agent)
  current <- if (isTRUE(force)) NULL else local_source_metadata(available, cfg, data_dir)
  todo <- files_to_process(available, current, force = force)

  if (nrow(todo) > 0) {
    if (!quiet) {
      action <- if (isTRUE(force)) "Reprocessing " else "Updating "
      message(action, nrow(todo), " ", cfg$dataset, " zip file(s).")
    }
    # Reuse one pool across the sequential downloads in this update.
    pool <- .start_workers(workers)
    if (!is.null(pool)) on.exit(parallel::stopCluster(pool))
    purrr::pwalk(
      todo,
      function(file, last_modified, last_modified_utc) {
        update_dataset_file(
          file = file,
          dataset = cfg$dataset,
          data_dir = data_dir,
          user_agent = user_agent,
          last_modified = last_modified,
          quiet = quiet,
          cache = cache,
          archive = archive,
          prefetch = prefetch,
          pool = pool
        )
      }
    )
  }

  archived <- if (archive_orphans) {
    archive_orphaned_parquet(available, cfg, data_dir, quiet = quiet)
  }
  if (!quiet && !nrow(todo) && !length(archived)) {
    message("No updates needed for ", cfg$dataset, ".")
  }

  invisible(todo)
}

files_to_process <- function(available, current = NULL, force = FALSE) {
  if (isTRUE(force)) {
    return(available)
  }
  files_to_update(available, current)
}

#' Update SEC DERA Financial Statement Data Set Parquet files
#'
#' Downloads new or changed SEC DERA Financial Statement Data Set zip files and
#' writes `sub`, `tag`, `num`, and `pre` Parquet files under `$DATA_DIR/dera`.
#'
#' @param data_dir Root of the local Parquet repository. If omitted, resolved
#'   using `dera_data_dir()`.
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
#' @param workers Maximum number of R processes converting tables from each
#'   ZIP. The default, 1, runs in the current session. Larger values use
#'   local workers and can increase memory use. Downloads remain sequential.
#' @param prefetch Decompress the next block while parsing the current one
#'   for ZIP members of at least 256 MiB uncompressed. The default is `TRUE`
#'   when the package was built with `libarchive` and `FALSE` otherwise.
#'   The native reader uses one background thread per active large member
#'   and keeps the next block in memory. Without `libarchive`, explicitly
#'   setting `prefetch = TRUE` requires `callr` and uses a background R
#'   process and up to two temporary blocks per active large member.
#'   Set `prefetch = FALSE` to disable read-ahead on any build.
#' @param force If `TRUE`, reprocess all SEC source zip files listed by the SEC
#'   even when the local Parquet files already appear current.
#'
#' @return Invisibly, a tibble of source zip files that were updated.
#' @export
update_dera <- function(data_dir = NULL,
                        user_agent = NULL,
                        quiet = FALSE,
                        cache = TRUE,
                        force = FALSE,
                        archive = FALSE,
                        workers = 1L,
                        prefetch = .native_prefetch()) {
  update_dataset(
    dataset = "dera",
    data_dir = data_dir,
    user_agent = user_agent,
    archive_orphans = FALSE,
    quiet = quiet,
    cache = cache,
    force = force,
    archive = archive,
    workers = workers,
    prefetch = prefetch
  )
}

#' Update SEC DERA Financial Statement and Notes Parquet files
#'
#' Downloads new or changed SEC DERA Financial Statement and Notes zip files and
#' writes their component tables under `$DATA_DIR/dera_notes`.
#'
#' @inheritParams update_dera
#' @param archive_orphans If `TRUE`, move Parquet files for periods no longer
#'   listed by the SEC into `$DATA_DIR/dera_notes/archive`.
#'   Report the retired periods and archive location unless `quiet = TRUE`.
#'
#' @return Invisibly, a tibble of source zip files that were updated.
#' @export
update_dera_notes <- function(data_dir = NULL,
                              user_agent = NULL,
                              archive_orphans = TRUE,
                              quiet = FALSE,
                              cache = TRUE,
                              force = FALSE,
                              archive = FALSE,
                              workers = 1L,
                              prefetch = .native_prefetch()) {
  update_dataset(
    dataset = "dera_notes",
    data_dir = data_dir,
    user_agent = user_agent,
    archive_orphans = archive_orphans,
    quiet = quiet,
    cache = cache,
    force = force,
    archive = archive,
    workers = workers,
    prefetch = prefetch
  )
}

archive_orphaned_parquet <- function(available, cfg, data_dir, quiet = FALSE) {
  pq_dir <- file.path(data_dir, cfg$schema)
  if (!dir.exists(pq_dir)) return(invisible(character()))
  if (!nrow(available) || !all(grepl(.dera_zip_pattern(cfg$dataset), available$file))) {
    stop("Cannot archive periods without a valid SEC ZIP listing.")
  }

  pattern <- paste0("^(", paste(names(cfg$table_specs), collapse = "|"),
                    ")_(", .dera_period_pattern(cfg$dataset), ")[.]parquet$")
  files <- list.files(pq_dir, pattern = pattern, full.names = TRUE)
  links <- Sys.readlink(files)
  files <- files[!dir.exists(files) & (is.na(links) | !nzchar(links))]
  periods <- sub(pattern, "\\2", basename(files))
  obsolete <- setdiff(unique(periods), cfg$period(available$file))
  if (!length(obsolete)) return(invisible(character()))

  archive_dir <- file.path(pq_dir, "archive")
  dir.create(archive_dir, recursive = TRUE, showWarnings = FALSE)
  for (period in obsolete) {
    paths <- files[periods == period]
    dest <- archive_dir
    if (any(file.exists(file.path(dest, basename(paths))))) {
      dest <- tempfile("vintage-", tmpdir = archive_dir)
      if (!dir.create(dest)) stop("Cannot create Parquet archive directory.")
    }
    if (!all(file.rename(paths, file.path(dest, basename(paths))))) {
      stop("Could not archive all Parquet files for ", period, ".")
    }
    if (!quiet) {
      noun <- if (length(paths) == 1L) "file" else "files"
      message("The SEC no longer lists ", period, ". Archived ", length(paths),
              " Parquet ", noun, " under ", dest, ".")
    }
  }
  invisible(basename(files[periods %in% obsolete]))
}
