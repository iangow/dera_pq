test_that("a missing repository gives an empty inventory without creating it", {
  root <- tempfile()
  result <- local_dera_periods(data_dir = root)
  expect_equal(nrow(result), 0L)
  expect_type(result$last_modified_utc, "character")
  expect_false(dir.exists(root))
  expect_error(local_dera_periods("submissions", root), "dera_notes")
})

test_that("periods distinguish missing and unreadable files from empty tables", {
  root <- withr::local_tempdir()
  dir <- file.path(root, "dera")
  dir.create(file.path(dir, "archive"), recursive = TRUE)
  withr::local_envvar(c(DATA_DIR = root, SEC_USER_AGENT = NA))
  files <- c("sub_2024q1", "archive/sub_2023q4", "last_modified", "sub_2024_01",
             "other_2024q2", "num_2024q5", "pre_2024q3_copy")
  for (stem in files) {
    arrow::write_parquet(data.frame(id = integer()),
                         file.path(dir, paste0(stem, ".parquet")))
  }
  writeLines("truncated", file.path(dir, "num_2024q1.parquet"))
  expect_equal(local_dera_periods(), tibble::tibble(
    period = "2024q1", n_tables = 1L, complete = FALSE,
    file = NA_character_, last_modified_utc = NA_character_,
    missing_tables = "tag, pre", unreadable_tables = "num"
  ))
})

test_that("complete statements can lack source metadata", {
  root <- withr::local_tempdir()
  dir <- file.path(root, "dera")
  dir.create(dir)
  for (table in names(dera_table_specs())) {
    arrow::write_parquet(data.frame(id = 1L),
                         file.path(dir, paste0(table, "_2024q1.parquet")))
  }
  periods <- local_dera_periods(data_dir = root)
  expect_true(periods$complete)
  expect_true(is.na(periods$file))
  expect_true(is.na(periods$last_modified_utc))
})

test_that("notes inventory retains overlaps and only reports shared revisions", {
  root <- withr::local_tempdir()
  dir <- file.path(root, "dera_notes")
  dir.create(dir)
  empty <- data.frame(id = integer())
  for (period in c("2025q2", "2025_04", "2025_13")) {
    arrow::write_parquet(empty, file.path(dir, paste0("sub_notes_", period, ".parquet")))
  }
  file <- "2025_07_notes_1.zip"
  write_table <- function(table, source = file, date = "Wed, 15 Nov 2023 21:46:14 GMT") {
    metadata <- dera_metadata("dera_notes", source, "https://example.com", date)
    metadata$dera_source_table <- table
    write_parquet_with_metadata(
      empty, file.path(dir, paste0(table, "_2025_07.parquet")), metadata
    )
  }
  for (table in names(dera_notes_table_specs())) write_table(table)
  notes <- local_dera_periods("dera_notes", root)
  expect_equal(notes$period, c("2025q2", "2025_04", "2025_07"))
  expect_equal(notes$n_tables, c(1L, 1L, 8L))
  expect_equal(notes$complete, c(FALSE, FALSE, TRUE))
  expect_equal(notes$file, c(NA, NA, file))
  expect_equal(notes$last_modified_utc[3], "2023-11-15T21:46:14Z")

  write_table("cal_notes", date = "Thu, 16 Nov 2023 21:46:14 GMT")
  notes <- local_dera_periods("dera_notes", root)
  expect_true(notes$complete[3])
  expect_true(is.na(notes$last_modified_utc[3]))
  write_table("cal_notes", source = "2025_07_notes.zip")
  notes <- local_dera_periods("dera_notes", root)
  expect_true(is.na(notes$file[3]))
  expect_true(is.na(notes$last_modified_utc[3]))
})
