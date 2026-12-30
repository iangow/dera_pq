test_that("interrupted transfers resume across calls and reuse the cache", {
  f <- zip_fixture(c("interrupt", "partial"))
  on.exit(f$cleanup())
  expect_error(f$download(1), "after 1")
  expect_equal(file.size(f$part), 64)
  expect_false(file.exists(f$dest))
  expect_message(f$download(quiet = FALSE), "Resuming")
  expect_true("Range: bytes=64-" %in% f$request(2))
  expect_true('If-Range: "old"' %in% f$request(2))
  expect_true("User-Agent: Test test@example.org" %in% f$request(2))
  expect_identical(f$bytes(), f$payload)
  expect_false(file.exists(f$part))
  expect_true(.zip_cache_metadata_matches(f$dest, f$date))
  expect_silent(expect_equal(f$download(), f$dest))
})

test_that("Last-Modified can replace a weak ETag", {
  f <- zip_fixture(c("interrupt-date", "date-only"))
  on.exit(f$cleanup())
  expect_silent(f$download())
  expect_true(paste("If-Range:", f$date) %in% f$request(2))
  expect_identical(f$bytes(), f$payload)
})

test_that("a 200 on resume replaces the partial and records the GET revision", {
  f <- zip_fixture(c("interrupt", "changed"))
  on.exit(f$cleanup())
  path <- f$download()
  expect_true("Range: bytes=64-" %in% f$request(2))
  expect_identical(f$bytes(), f$changed)
  expect_equal(attr(path, "last_modified"), "Thu, 16 Nov 2023 21:46:14 GMT")
  expect_true(.zip_cache_metadata_matches(path, attr(path, "last_modified")))
})

test_that("inconsistent 206 and rejected ranges restart without appending", {
  for (action in c("wrong-tag", "wrong-start", "416")) {
    f <- zip_fixture(c("interrupt", action, "changed"))
    tryCatch({
      f$download()
      expect_true("Range: bytes=64-" %in% f$request(2))
      expect_false(any(startsWith(f$request(3), "Range:")))
      expect_identical(f$bytes(), f$changed)
    }, finally = f$cleanup())
  }
})

test_that("no validator means no resume, including without caching", {
  f <- zip_fixture(c("interrupt-unknown", "complete"))
  on.exit(f$cleanup())
  path <- f$download(cache = NULL)
  on.exit(unlink(path), add = TRUE)
  expect_false(any(startsWith(f$request(2), "Range:")))
  expect_true(.valid_zip_file(path))
  expect_false(any(file.exists(paste0(path, c(".part", ".dcf", ".part.dcf")))))
})

test_that("connection failure, throttling and transient failures retry", {
  f <- zip_fixture(c("drop", "429", "503", "complete"))
  on.exit(f$cleanup())
  expect_silent(f$download())
  expect_length(f$delays(), 3L)
  expect_equal(f$delays()[2], 3)
  expect_true(f$delays()[1] >= 1 && f$delays()[1] <= 2)
  expect_identical(f$bytes(), f$payload)
})

test_that("permanent HTTP errors fail immediately", {
  f <- zip_fixture(c("403", "404"))
  on.exit(f$cleanup())
  expect_error(f$download(), "HTTP 403")
  expect_error(f$download(), "HTTP 404")
  expect_length(f$delays(), 0L)
})

test_that("corrupt ZIP data and exhausted retries preserve a valid cache", {
  f <- zip_fixture(c("corrupt", "garbage", rep("500", 8)))
  on.exit(f$cleanup())
  old <- "Tue, 14 Nov 2023 21:46:14 GMT"
  writeBin(f$changed, f$dest)
  .write_zip_cache_metadata(f$dest, f$url, old)
  expect_error(f$download(), "after 10 attempts")
  expect_identical(f$bytes(), f$changed)
  expect_true(.zip_cache_metadata_matches(f$dest, old))
  expect_false(file.exists(f$part))
  expect_length(f$delays(), 9)
  expect_true(all(f$delays() <= 60))
})

test_that("HEAD discovery retries a transient failure", {
  f <- zip_fixture(c("429", "complete"))
  on.exit(f$cleanup())
  expect_equal(get_last_modified(f$url, "Test test@example.org"), f$date)
  expect_match(f$request(2)[1], "^HEAD")
})

test_that("ignored ranges start from byte zero even for the same revision", {
  f <- zip_fixture(c("interrupt", "complete"))
  on.exit(f$cleanup())
  expect_silent(f$download())
  expect_true("Range: bytes=64-" %in% f$request(2))
  expect_identical(f$bytes(), f$payload)
})

test_that("archive validation requires the expected tables", {
  f <- zip_fixture("complete")
  on.exit(f$cleanup())
  writeBin(f$payload, f$dest)
  expect_false(.check_archive(f$dest, c("sub.txt", "num.txt")))
  expect_true(.check_archive(f$dest, "sub.txt"))
})

test_that("archiving is optional and preserves original ZIP and DCF names", {
  f <- zip_fixture(c("corrupt", "complete", "changed"))
  on.exit(f$cleanup())
  old <- "Tue, 14 Nov 2023 21:46:14 GMT"
  writeBin(f$changed, f$dest)
  .write_zip_cache_metadata(f$dest, f$url, old)
  archive <- file.path(dirname(f$dest), "archive")
  download <- function() {
    download_zip(f$url, "Test test@example.org", cache_file = f$dest,
                 last_modified = f$date, quiet = TRUE, max_tries = 1,
                 archive = TRUE)
  }
  expect_error(download(), "Invalid ZIP")
  expect_false(dir.exists(archive))
  expect_identical(f$bytes(), f$changed)
  expect_equal(download(), f$dest)
  saved <- file.path(archive, list.files(archive), basename(f$dest))
  expect_length(saved, 1)
  expect_identical(readBin(saved, "raw", file.size(saved)), f$changed)
  expect_true(.zip_cache_metadata_matches(saved, old))
  expect_identical(f$bytes(), f$payload)
  expect_silent(download())
  # The default replaces in place, keeping the prior snapshot untouched.
  download_zip(f$url, "Test test@example.org", cache_file = f$dest,
               last_modified = old, quiet = TRUE)
  expect_identical(f$bytes(), f$changed)
  expect_length(list.files(archive), 1)
})
