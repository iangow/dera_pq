.sec_request <- function(url, user_agent) {
  # Space discovery, HEAD and archive requests even on a fast connection.
  if (grepl("^https://(www[.])?sec[.]gov/", url)) Sys.sleep(0.15)
  httr2::request(url) |>
    httr2::req_user_agent(user_agent) |>
    httr2::req_options(connecttimeout = 30, low_speed_limit = 1000,
                       low_speed_time = 60)
}

.transient <- function(resp) {
  httr2::resp_status(resp) %in% c(408, 429, 500, 502, 503, 504)
}

.backoff <- function(attempt) {
  cap <- min(60, 2^attempt)
  stats::runif(1, cap / 2, cap)
}

.retry_after <- function(resp) {
  value <- httr2::resp_header(resp, "Retry-After", "")
  if (grepl("^[0-9]+$", value)) return(as.numeric(value))
  when <- parse_http_datetime_utc(value)
  if (is.na(when)) return(NA_real_)
  max(0, as.numeric(when) - as.numeric(Sys.time()))
}

# Discovery and streaming share the retry budget and pacing policy.
.with_retries <- function(url, perform, quiet = TRUE, max_tries = 10L,
                          sleep = Sys.sleep) {
  for (attempt in seq_len(max_tries)) {
    result <- tryCatch(
      perform(),
      dera_retry = identity, httr2_failure = identity, curl_error = identity
    )
    if (!inherits(result, "error")) return(result)
    if (attempt == max_tries) {
      stop("Failed to download ", url, " after ", attempt, " attempts: ",
           conditionMessage(result), call. = FALSE)
    }
    delay <- result$delay %||% NA_real_
    if (!is.finite(delay)) delay <- .backoff(attempt)
    if (!quiet) message(conditionMessage(result), ". Retrying in ",
                        round(delay, 2), " s (", attempt + 1, "/", max_tries, ")")
    sleep(delay)
  }
}

.discovery_request <- function(url, user_agent, method = "GET") {
  .with_retries(url, function() {
    resp <- .sec_request(url, user_agent) |>
      httr2::req_method(method) |>
      httr2::req_error(is_error = function(resp) FALSE) |>
      httr2::req_perform()
    if (.transient(resp)) {
      .retry_download(paste("HTTP", httr2::resp_status(resp)), .retry_after(resp))
    }
    httr2::resp_check_status(resp)
    resp
  })
}

# A central-directory listing alone misses damaged compressed data. Extract
# one flat member at a time with CRC verification to bound scratch space.
.check_archive <- function(path, required) {
  scratch <- tempfile(tmpdir = dirname(path))
  dir.create(scratch)
  on.exit(unlink(scratch, recursive = TRUE), add = TRUE)
  tryCatch({
    entries <- zip::zip_list(path)
    names <- entries$filename
    if (!length(names) || anyDuplicated(names) || !all(required %in% names) ||
        any(!grepl("^[A-Za-z0-9][A-Za-z0-9_. -]*$", names)) ||
        any(entries$type != "file")) return(FALSE)
    for (name in names) {
      zip::unzip(path, files = name, exdir = scratch, junkpaths = TRUE)
      unlink(file.path(scratch, name))
    }
    TRUE
  }, error = function(e) FALSE)
}

.discard_part <- function(part) {
  unlink(c(part, .zip_cache_metadata_file(part)))
}

.validator <- function(etag, modified) {
  # Weak ETags cannot be used in If-Range.
  if (grepl('^"[^"]*"$', etag)) return(etag)
  if (nzchar(http_datetime_iso(modified))) return(modified)
  ""
}

.resume_info <- function(part, url, modified) {
  saved <- .read_zip_cache_metadata(part)
  if (!file.exists(part) || !identical(saved$URL, url)) return(NULL)
  date <- saved[["Last-Modified"]] %||% ""
  if (nzchar(modified) && nzchar(date) &&
      !http_datetime_equal(modified, date)) return(NULL)
  validator <- .validator(saved$ETag %||% "", date)
  size <- file.size(part)
  if (!nzchar(validator) || size <= 0) return(NULL)
  list(size = size, validator = validator, date = date,
       total = as.numeric(saved$Total %||% NA_character_))
}

.retry_download <- function(message, delay = NA_real_) {
  rlang::abort(message, class = "dera_retry", delay = delay, call = NULL)
}

# Require an exact match before appending. A server may return just a
# portion of the remaining range. Validate both its end and the total.
.range_end <- function(resp, resume, validator, size, date) {
  range <- httr2::resp_header(resp, "Content-Range", "")
  match <- stringr::str_match(range, "^bytes ([0-9]+)-([0-9]+)/([0-9]+)$")
  start <- as.numeric(match[2])
  end <- as.numeric(match[3])
  total <- as.numeric(match[4])
  if (is.null(resume) || is.na(start) || start != resume$size ||
      end < start || end >= total || !identical(resume$validator, validator) ||
      (nzchar(resume$date) && nzchar(date) && !identical(date, resume$date)) ||
      (!is.na(resume$total) && total != resume$total) ||
      (!is.na(size) && end - start + 1 != size)) return(NULL)
  list(end = end + 1, total = total)
}

.stream_part <- function(resp, part, append) {
  out <- file(part, if (append) "ab" else "wb")
  on.exit(close(out), add = TRUE)
  repeat {
    bytes <- httr2::resp_stream_raw(resp, kb = 256)
    if (length(bytes)) {
      writeBin(bytes, out)
    } else if (httr2::resp_stream_is_complete(resp)) {
      break
    } else {
      Sys.sleep(0.005)
    }
  }
}

.download_once <- function(url, user_agent, part, modified, quiet, required) {
  resume <- .resume_info(part, url, modified)
  req <- .sec_request(url, user_agent) |>
    httr2::req_headers(`Accept-Encoding` = "identity") |>
    httr2::req_error(is_error = function(resp) FALSE)
  if (!is.null(resume)) {
    if (!quiet) message("Resuming ", url, " at byte ", resume$size)
    req <- httr2::req_headers(
      req, Range = sprintf("bytes=%.0f-", resume$size),
      `If-Range` = resume$validator
    )
  }

  # Inspect headers before opening the part file. Nonblocking reads save
  # short chunks even if the connection drops before the buffer fills.
  resp <- httr2::req_perform_connection(req, blocking = FALSE)
  on.exit(close(resp), add = TRUE)
  status <- httr2::resp_status(resp)
  if (.transient(resp)) {
    .retry_download(paste("HTTP", status), .retry_after(resp))
  }
  if (status == 416 && !is.null(resume)) {
    .discard_part(part)
    .retry_download("HTTP 416, restarting from byte zero")
  }
  if (!status %in% c(200, 206)) {
    stop("HTTP ", status, " downloading ", url, call. = FALSE)
  }
  if (httr2::resp_header(resp, "Content-Encoding", "identity") != "identity") {
    stop("Expected identity encoding for a ZIP download", call. = FALSE)
  }

  etag <- httr2::resp_header(resp, "ETag", "")
  date <- httr2::resp_header(resp, "Last-Modified", "")
  size <- as.numeric(httr2::resp_header(resp, "Content-Length", NA_character_))
  if (status == 206) {
    bounds <- .range_end(resp, resume, .validator(etag, date), size, date)
    if (is.null(bounds)) {
      .discard_part(part)
      .retry_download("Inconsistent partial response, restarting")
    }
  } else {
    # Range ignored, or If-Range failed. Never append a full response.
    .discard_part(part)
    bounds <- list(end = size, total = size)
  }
  write.dcf(data.frame(URL = url, ETag = etag, `Last-Modified` = date,
                       Total = bounds$total, check.names = FALSE),
            .zip_cache_metadata_file(part))
  .stream_part(resp, part, status == 206)
  if (!is.na(bounds$total) && (file.size(part) != bounds$total ||
                               file.size(part) != bounds$end)) {
    if (file.size(part) > bounds$end) .discard_part(part)
    .retry_download("Incomplete download")
  }
  if (!.check_archive(part, required)) {
    .discard_part(part)
    .retry_download("Invalid ZIP archive")
  }
  if (nzchar(date)) date else modified
}

# Preserve the SEC basename and the exact DCF, even for repeated revisions.
.archive_zip <- function(dest) {
  parent <- file.path(dirname(dest), "archive")
  dir.create(parent, recursive = TRUE, showWarnings = FALSE)
  stamp <- format(Sys.time(), "%Y%m%dT%H%M%SZ-", tz = "UTC")
  folder <- tempfile(stamp, tmpdir = parent)
  if (!dir.create(folder)) stop("Cannot create ZIP archive directory")
  files <- c(dest, .zip_cache_metadata_file(dest))
  files <- files[file.exists(files)]
  if (!all(file.copy(files, folder, copy.date = TRUE))) {
    unlink(folder, recursive = TRUE)
    stop("Cannot archive cached ZIP")
  }
  file.path(folder, basename(dest))
}

.promote_zip <- function(part, dest, url, modified, cache,
                         archive = FALSE, quiet = FALSE) {
  if (cache) {
    .write_zip_cache_metadata(part, url, modified)
    if (isTRUE(archive) && file.exists(dest)) {
      previous <- .archive_zip(dest)
      if (!quiet) message("Archived ", previous)
    }
    # A crash between renames must leave an unknown revision, never a
    # previous revision attached to a newly installed archive.
    old <- .zip_cache_metadata_file(dest)
    backup <- tempfile(tmpdir = dirname(dest))
    if (file.exists(old) && !file.rename(old, backup)) {
      stop("Cannot stage cache metadata")
    }
    on.exit(unlink(backup), add = TRUE)
  }
  if (!file.rename(part, dest)) {
    if (cache && file.exists(backup)) file.rename(backup, old)
    stop("Cannot install downloaded ZIP")
  }
  if (cache && !file.rename(.zip_cache_metadata_file(part), old)) {
    stop("Cannot install cache metadata")
  }
}

download_zip <- function(url, user_agent = NULL, quiet = FALSE,
                         cache_file = NULL, last_modified = NULL,
                         required = character(), max_tries = 10L,
                         sleep = Sys.sleep, archive = FALSE) {
  user_agent <- dera_user_agent(user_agent)
  dest <- cache_file %||% tempfile(fileext = ".zip")
  part <- paste0(dest, ".part")
  cached <- !is.null(cache_file)
  if (cached) {
    dir.create(dirname(dest), recursive = TRUE, showWarnings = FALSE)
    lock <- filelock::lock(paste0(dest, ".lock"))
    on.exit(filelock::unlock(lock), add = TRUE)
    if (.valid_zip_file(dest) && .zip_cache_metadata_matches(dest, last_modified)) {
      if (!quiet) message("Using cached ", dest)
      return(dest)
    }
  } else {
    on.exit(.discard_part(part), add = TRUE)
  }
  if (!quiet) message("Downloading ", url)
  modified <- last_modified %||% ""
  result <- .with_retries(
    url, function() .download_once(url, user_agent, part, modified, quiet, required),
    quiet = quiet, max_tries = max_tries, sleep = sleep
  )
  .promote_zip(part, dest, url, result, cached, archive, quiet)
  if (!quiet) message("Downloaded ", url)
  # A full GET can carry a newer revision than the earlier discovery HEAD.
  if (!identical(result, modified)) attr(dest, "last_modified") <- result
  dest
}
