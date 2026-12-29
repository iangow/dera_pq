# A real socket lets us close a response before Content-Length bytes arrive.
# Each request consumes one scripted response. No SEC traffic is involved.
serve_zip <- function(dir, replies, payload, changed, damaged, modified) {
  for (port in sample(20000:45000, 50)) {
    listener <- try(serverSocket(port), silent = TRUE)
    if (!inherits(listener, "try-error")) break
  }
  on.exit(close(listener))
  writeLines(as.character(port), file.path(dir, "port"))
  respond <- function(i) {
    con <- socketAccept(listener, blocking = TRUE, open = "a+b", timeout = 5)
    on.exit(close(con))
    request <- character()
    repeat {
      line <- readLines(con, n = 1L)
      if (!length(line) || !nzchar(line)) break
      request <- c(request, line)
    }
    writeLines(request, file.path(dir, paste0("request", i)))
    action <- replies[[i]]
    headers <- "Connection: close"
    status <- 200L
    body <- payload
    etag <- '"old"'
    date <- modified
    if (action == "drop") return()
    if (action %in% c("changed", "wrong-tag")) {
      body <- changed
      etag <- '"new"'
      date <- "Thu, 16 Nov 2023 21:46:14 GMT"
    }
    if (action %in% c("partial", "wrong-tag", "wrong-start", "date-only")) {
      status <- 206L
      start <- if (action == "wrong-start") 1L else 64L
      headers <- c(headers, sprintf("Content-Range: bytes %d-%d/%d",
                                    start, length(body) - 1, length(body)))
      body <- body[-seq_len(64)]
    }
    if (action == "corrupt") body <- damaged
    if (action == "garbage") body <- charToRaw("invalid")
    if (grepl("^[0-9]+$", action)) {
      status <- as.integer(action)
      body <- raw()
      if (status == 416) headers <- c(headers, "Content-Range: bytes */100")
      if (status == 429) {
        delay <- if (startsWith(request[[1]], "HEAD ")) 0 else 3
        headers <- c(headers, paste("Retry-After:", delay))
      }
    }
    if (action == "interrupt-date" || action == "date-only") etag <- 'W/"weak"'
    if (action != "interrupt-unknown") {
      headers <- c(headers, paste("ETag:", etag), paste("Last-Modified:", date))
    }
    headers <- c(sprintf("HTTP/1.1 %d Fixture", status), headers,
                 paste("Content-Length:", length(body)), "", "")
    writeBin(charToRaw(paste(headers, collapse = "\r\n")), con)
    if (startsWith(action, "interrupt")) {
      writeBin(body[1:64], con)
      Sys.sleep(0.1)
    } else if (!startsWith(request[[1]], "HEAD ")) {
      writeBin(body, con)
    }
  }
  for (i in seq_along(replies)) respond(i)
}

zip_fixture <- function(replies) {
  skip_if_not_installed("callr")
  dir <- tempfile()
  dir.create(dir)
  date <- "Wed, 15 Nov 2023 21:46:14 GMT"
  archive <- function(value) {
    writeLines(rep(value, 40), file.path(dir, "sub.txt"))
    path <- tempfile(tmpdir = dir, fileext = ".zip")
    zip::zipr(path, "sub.txt", root = dir, compression_level = 0)
    readBin(path, "raw", file.size(path))
  }
  payload <- archive("original")
  changed <- archive("replaced")
  damaged <- payload
  damaged[100] <- as.raw(255)
  proc <- callr::r_bg(serve_zip, args = list(
    dir, replies, payload, changed, damaged, date
  ))
  port <- file.path(dir, "port")
  for (i in seq_len(200)) {
    if (file.exists(port) && file.size(port) > 0) break
    if (!proc$is_alive()) proc$get_result()
    Sys.sleep(0.025)
  }
  url <- paste0("http://127.0.0.1:", readLines(port), "/test.zip")
  dest <- file.path(dir, "cached.zip")
  delays <- numeric()
  download <- function(tries = 10L, cache = dest, quiet = TRUE) {
    download_zip(url, user_agent = "Test test@example.org", quiet = quiet,
                 cache_file = cache, last_modified = date, max_tries = tries,
                 required = "sub.txt",
                 sleep = function(x) delays <<- c(delays, x))
  }
  list(url = url, dest = dest, part = paste0(dest, ".part"),
       download = download, delays = function() delays, date = date,
       request = function(i) readLines(file.path(dir, paste0("request", i))),
       bytes = function() readBin(dest, "raw", file.size(dest)),
       payload = payload, changed = changed,
       cleanup = function() {
         if (proc$is_alive()) proc$kill()
         unlink(dir, recursive = TRUE)
       })
}
