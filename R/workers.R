.worker_count <- function(workers, tables, prefetch = .native_prefetch()) {
  if (!is.numeric(workers) || length(workers) != 1L ||
      !is.finite(workers) || workers < 1 || workers != floor(workers)) {
    stop("workers must be a positive whole number.", call. = FALSE)
  }
  if (!is.logical(prefetch) || length(prefetch) != 1L || is.na(prefetch)) {
    stop("prefetch must be TRUE or FALSE.", call. = FALSE)
  }
  if (prefetch && !.native_prefetch() &&
      !requireNamespace("callr", quietly = TRUE)) {
    stop("Install callr for prefetch = TRUE without libarchive.", call. = FALSE)
  }
  as.integer(min(workers, length(tables)))
}

# Use independent R sessions so workers never inherit an open Arrow writer.
# Load the same build as the parent, including during local package development.
.start_workers <- function(n) {
  if (n == 1L) return(NULL)
  pool <- parallel::makePSOCKcluster(n, rscript_args = "--vanilla")
  ready <- FALSE
  on.exit(if (!ready) parallel::stopCluster(pool))

  init <- function(lib, path, threads) {
    .libPaths(lib)
    if (file.exists(file.path(path, "R", "stream.R"))) {
      pkgload::load_all(path, helpers = FALSE, attach_testthat = FALSE,
                        quiet = TRUE)
    } else {
      loadNamespace("dera.pq", lib.loc = dirname(path))
    }
    arrow::set_cpu_count(threads)
    NULL
  }
  # Bootstrap before sending any closure from the package namespace.
  environment(init) <- baseenv()
  parallel::clusterCall(pool, init, .libPaths(), getNamespaceInfo("dera.pq", "path"),
                        max(1L, arrow::cpu_count() %/% n))
  ready <- TRUE
  pool
}

.convert_task <- function(task) {
  # PSOCK does not relay worker warnings. Return them with the result.
  warnings <- character()
  result <- withCallingHandlers(
    do.call(.convert_member, task),
    warning = function(w) {
      warnings <<- c(warnings, conditionMessage(w))
      invokeRestart("muffleWarning")
    }
  )
  list(path = result$path, warnings = warnings)
}

.member_sizes <- function(zip_file, specs) {
  entries <- zip::zip_list(zip_file)
  members <- vapply(specs, function(spec) spec$source, "")
  bytes <- entries$uncompressed_size[match(members, entries$filename)]
  if (anyNA(bytes)) stop("Missing ZIP member: ", members[which(is.na(bytes))[1L]])
  bytes
}

.convert_tables <- function(zip_file, specs, period, pq_dir, metadata,
                            pool = NULL, prefetch = .native_prefetch()) {
  # Starting a producer for small members costs more than it saves.
  ahead <- stats::setNames(rep(FALSE, length(specs)), names(specs))
  if (!is.null(pool) || prefetch) {
    bytes <- .member_sizes(zip_file, specs)
    if (prefetch) ahead[] <- bytes >= 256 * 1024^2
  }
  if (is.null(pool)) {
    return(purrr::imap_chr(specs, function(spec, table) {
      .convert_member(zip_file, spec, table, period, pq_dir, metadata,
                      prefetch = ahead[[table]])$path
    }))
  }

  # Finish every worker before replacing any output from this ZIP.
  dir.create(pq_dir, recursive = TRUE, showWarnings = FALSE)
  stage <- tempfile(".dera-", tmpdir = pq_dir)
  if (!dir.create(stage)) stop("Could not stage Parquet files in ", pq_dir)
  on.exit(unlink(stage, recursive = TRUE))

  # Share the input buffer budget in multiples of Arrow's 4 MiB blocks.
  size <- max(2L, 10L %/% length(pool)) * 4L * 1024L * 1024L
  tasks <- purrr::imap(specs, function(spec, table) {
    list(zip_file = zip_file, spec = spec, table = table, period = period,
         pq_dir = stage, metadata = metadata, size = size, prefetch = ahead[[table]])
  })
  # Start large members first, then restore the public table order.
  index <- order(bytes, decreasing = TRUE)
  results <- parallel::clusterApplyLB(pool, tasks[index], .convert_task)
  results <- results[order(index)]
  for (result in results) {
    for (msg in result$warnings) warning(msg, call. = FALSE)
  }
  staged <- vapply(results, function(result) result$path, "")
  paths <- file.path(pq_dir, basename(staged))
  if (!all(file.rename(staged, paths))) stop("Could not replace Parquet files.")
  stats::setNames(paths, names(specs))
}
