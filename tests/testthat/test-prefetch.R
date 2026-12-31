test_that("all updaters default to native read-ahead when available", {
  capture <- function(..., prefetch) prefetch
  local_mocked_bindings(
    .native_prefetch = function() available,
    update_dataset = capture,
    update_dataset_file = capture
  )
  for (available in c(FALSE, TRUE)) {
    for (fn in list(update_dera, update_dera_notes, update_dera_file,
                    update_dera_notes_file)) {
      args <- if ("file" %in% names(formals(fn))) list(file = "test.zip") else list()
      expect_identical(do.call(fn, args), available)
      expect_false(do.call(fn, c(args, list(prefetch = FALSE))))
      expect_true(do.call(fn, c(args, list(prefetch = TRUE))))
    }
  }
})

test_that("read-ahead is validated before downloads", {
  for (fn in list(update_dera, update_dera_file, update_dera_notes,
                  update_dera_notes_file)) {
    for (bad in list(NULL, NA, 1, "TRUE", c(TRUE, FALSE))) {
      expect_error(fn(prefetch = bad), "prefetch must be TRUE or FALSE")
    }
  }
})

test_that("read-ahead starts at 256 MiB per uncompressed ZIP member", {
  specs <- list(small = list(), exact = list(), large = list())
  local_mocked_bindings(
    .member_sizes = function(...) 256 * 1024^2 + c(-1, 0, 1),
    .convert_member = function(..., prefetch) {
      list(path = if (prefetch) "ahead" else "direct")
    }
  )
  run <- function(...) {
    unname(.convert_tables("example.zip", specs, "2024q1", "out", list(), ...))
  }
  eligible <- c("direct", "ahead", "ahead")
  direct <- rep("direct", 3)
  expect_identical(run(), if (.native_prefetch()) eligible else direct)
  expect_identical(run(prefetch = FALSE), direct)
  expect_identical(run(prefetch = TRUE), eligible)
})

test_that("read-ahead preserves byte boundaries, late repairs and metadata", {
  if (!.native_prefetch()) skip_if_not_installed("callr")
  withr::local_dir(withr::local_tempdir())
  spec <- table_spec("txt.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  for (late in list(character(), c('5\t"odd', "6\ttwo\twords", '7\tend"'))) {
    lines <- c("id\tlabel", '1\t"first"', "2\tcaf\u00e9", "3\t\u96ea",
               "4\tmore", late)
    writeBin(charToRaw(paste(enc2utf8(lines), collapse = "\r\n")), "txt.tsv")
    file <- paste0("test", length(late), ".zip")
    zip::zip(file, "txt.tsv")
    baseline <- .convert_member(file, spec, "txt_notes", "2015q1", "plain",
                                list(), size = 6L)
    ahead <- .convert_member(file, spec, "txt_notes", "2015q1", "ahead",
                             list(), size = 6L, prefetch = TRUE)
    expect_identical(arrow::read_parquet(baseline$path), arrow::read_parquet(ahead$path))
    expect_identical(dera_file_metadata(baseline$path), dera_file_metadata(ahead$path))
  }
})

test_that("a failed producer cannot silently truncate a table", {
  skip_if_not_installed("callr")
  reader <- .prefetch_files(tempfile(), "txt.tsv", 64L)
  on.exit(reader$close())
  expect_error(reader$read())
})

test_that("abandoning read-ahead cleans up the producer and staged data", {
  skip_if_not_installed("callr")
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tlabel", rep("1\ttext", 100L)), "txt.tsv")
  zip::zip("test.zip", "txt.tsv")
  reader <- .prefetch_files("test.zip", "txt.tsv", 6L)
  on.exit(reader$close())
  expect_gt(length(reader$read()), 0L)
  state <- environment(reader$read)
  expect_true(dir.exists(state$folder))
  reader$close()
  expect_false(state$worker$is_alive())
  expect_false(dir.exists(state$folder))
})

test_that("native read-ahead returns complete physical lines from the right member", {
  skip_if_not(.native_prefetch())
  withr::local_dir(withr::local_tempdir())
  writeLines("header", "empty.tsv")
  # A line can span several libarchive buffers. Keep the last record
  # unterminated and split both a CRLF and a multibyte character.
  first <- "1\tcaf\u00e9\r\n"
  long <- paste0("2\t", strrep("x", 600000L), "\r\n")
  bytes <- function(x) charToRaw(enc2utf8(x))
  writeBin(bytes(paste0("id\tlabel\r\n", first, long, "3\tend")), "txt.tsv")
  zip::zip("test.zip", c("empty.tsv", "txt.tsv"))
  for (size in c(6L, 8L, 9L)) {
    reader <- .prefetch_blocks("test.zip", "txt.tsv", size)
    expect_identical(reader$read(), bytes(first))
    expect_identical(reader$read(), bytes(long))
    expect_identical(reader$read(), bytes("3\tend"))
    expect_identical(reader$read(), raw())
    reader$close()
  }
  reader <- .prefetch_blocks("test.zip", "empty.tsv", 8L)
  expect_identical(reader$read(), raw())
  reader$close()
})

test_that("native cancellation joins outstanding work and closes only once", {
  skip_if_not(.native_prefetch())
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id", rep("1", 1000L)), "txt.tsv")
  zip::zip("test.zip", "txt.tsv")
  expect_error(.prefetch_blocks("test.zip", "missing.tsv", 4L), "Missing ZIP member")
  expect_error(.prefetch_blocks("test.zip", "txt.tsv", 0L), "block size")
  reader <- .prefetch_blocks("test.zip", "txt.tsv", 4L)
  expect_length(reader$read(), 4L)
  reader$close()
  reader$close()
  expect_error(reader$read(), "closed")
})

test_that("a native producer reports a corrupt member instead of EOF", {
  skip_if_not(.native_prefetch())
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id", "original"), "txt.tsv")
  zip::zip("test.zip", "txt.tsv", compression_level = 0)
  bytes <- readBin("test.zip", "raw", n = file.size("test.zip"))
  bytes[grepRaw("original", bytes)] <- charToRaw("X")
  writeBin(bytes, "bad.zip")
  reader <- .prefetch_blocks("bad.zip", "txt.tsv", 4L)
  on.exit(reader$close())
  expect_error(while (length(reader$read())) {}, "ZIP read-ahead failed")
})
