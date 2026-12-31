test_that("forced updates use all available SEC files", {
  available <- tibble::tibble(
    file = c("2024q1.zip", "2024q2.zip"),
    last_modified = c(
      "Wed, 15 Nov 2023 21:46:14 GMT",
      "Thu, 16 Nov 2023 21:46:14 GMT"
    ),
    last_modified_utc = c("2023-11-15T21:46:14Z", "2023-11-16T21:46:14Z")
  )
  current <- available

  expect_equal(nrow(files_to_update(available, current)), 0)
  expect_equal(
    files_to_process(available, current, force = TRUE)$file,
    c("2024q1.zip", "2024q2.zip")
  )
  expect_equal(nrow(files_to_process(available, current, force = FALSE)), 0)
})

test_that("retired periods are reported and earlier archives survive", {
  root <- withr::local_tempdir()
  folder <- file.path(root, "dera_notes")
  dir.create(folder)
  cfg <- dera_datasets("dera_notes")
  available <- data.frame(file = "2025q3_notes.zip")
  old <- file.path(folder, "sub_notes_2025_07.parquet")
  other <- file.path(folder, c("sub_notes_2025q3.parquet",
                               "extra_notes_2025_07.parquet",
                               "num_notes_2025_99.parquet"))
  writeLines("v1", old)
  file.create(other)
  expect_error(archive_orphaned_parquet(available[0, , drop = FALSE], cfg, root), "listing")
  expect_true(file.exists(old))
  expect_message(archive_orphaned_parquet(available, cfg, root),
                 "2025_07.*Archived 1.*archive")
  expect_true(all(file.exists(other)))
  expect_false(file.exists(old))
  writeLines("v2", old)
  expect_silent(archive_orphaned_parquet(available, cfg, root, quiet = TRUE))
  archived <- list.files(file.path(folder, "archive"), recursive = TRUE,
                         full.names = TRUE)
  expect_setequal(unname(vapply(archived, readLines, "")), c("v1", "v2"))
})
