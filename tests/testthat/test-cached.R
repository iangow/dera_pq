test_that("cached_dera lists only active local ZIPs with optional metadata", {
  root <- withr::local_tempdir()
  withr::local_envvar(c(RAW_DATA_DIR = root, SEC_USER_AGENT = NA))
  cache <- file.path(root, "dera")
  expect_equal(nrow(cached_dera()), 0L)
  expect_false(dir.exists(cache))
  dir.create(file.path(cache, "archive"), recursive = TRUE)
  files <- c("2024q1.zip", "2024q2.zip", "2024q3.zip.part", "archive/2023q1.zip",
             "2024q1_notes_1.zip", "2025_10_notes.zip")
  for (file in files) writeBin(charToRaw("data"), file.path(cache, file))
  .write_zip_cache_metadata(file.path(cache, "2024q1.zip"), "https://example.org",
                            "Wed, 15 Nov 2023 21:46:14 GMT")
  rows <- cached_dera()
  expect_equal(rows$file, c("2024q1.zip", "2024q2.zip"))
  expect_equal(rows$last_modified_utc, c("2023-11-15T21:46:14Z", NA_character_))
  expect_equal(rows$size_bytes, c(4, 4))
  expect_equal(nrow(cached_dera("dera_notes")), 0L)
  expect_equal(cached_dera("dera_notes", cache = cache)$file,
               c("2024q1_notes_1.zip", "2025_10_notes.zip"))
})
