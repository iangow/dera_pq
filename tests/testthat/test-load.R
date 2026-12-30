test_that("load_dera scans only active files of the requested table", {
  root <- withr::local_tempdir()
  dir <- file.path(root, "dera")
  dir.create(file.path(dir, "archive"), recursive = TRUE)
  withr::local_envvar(c(DATA_DIR = root, SEC_USER_AGENT = NA))
  files <- c("sub_2024q1", "sub_2024q2", "sub_2024q5", "sub_2024_01",
             "sub_2024q1_copy", "tag_2024q1", "archive/sub_2023q4")
  for (i in seq_along(files)) {
    arrow::write_parquet(data.frame(id = i),
                         file.path(dir, paste0(files[i], ".parquet")))
  }

  scan <- load_dera("sub")
  expect_s3_class(scan, "Dataset")
  expect_equal(sort(dplyr::collect(scan)$id), 1:2)
  expect_equal(dplyr::collect(load_dera("sub", "2024q2"))$id, 2L)
  expect_equal(dplyr::collect(load_dera("tag", data_dir = root))$id, 6L)
  expect_error(load_dera("sub", "2024_10"), "Invalid source period")
  expect_error(load_dera("sub", "../file"), "Invalid source period")
  expect_error(load_dera("../sub"), "Unknown DERA table")
  expect_error(load_dera("tag_notes"), "No Parquet files")
})

test_that("notes allow a specific month and avoid double-counting overlaps", {
  root <- withr::local_tempdir()
  dir <- file.path(root, "dera_notes")
  dir.create(dir)
  periods <- c("2024q4", "2024_10", "2025_01")
  for (i in seq_along(periods)) {
    arrow::write_parquet(data.frame(id = i),
                         file.path(dir, paste0("sub_notes_", periods[i], ".parquet")))
  }
  expect_warning(x <- load_dera("sub_notes", data_dir = root), "sub_notes_2024_10")
  expect_equal(sort(dplyr::collect(x)$id), c(1L, 3L))
  expect_equal(dplyr::collect(load_dera("sub_notes", "2024_10", root))$id, 2L)
  expect_error(load_dera("sub_notes", "2025q1", root), "sub_notes_2025q1")
  expect_error(load_dera("sub_notes", "2024_13", root), "Invalid source period")
})

test_that("the nearest .env fills missing R settings without changing the session", {
  root <- withr::local_tempdir()
  project <- file.path(root, "project")
  dir.create(file.path(project, "work"), recursive = TRUE)
  withr::local_dir(file.path(project, "work"))
  withr::local_envvar(c(DATA_DIR = NA, RAW_DATA_DIR = NA, SEC_USER_AGENT = NA,
                        DERA_TEST_OTHER = NA))
  writeLines("DATA_DIR=outside", file.path(root, ".env"))
  settings <- file.path(project, ".env")
  writeLines(c('DATA_DIR="my data" # local', "RAW_DATA_DIR='raw #1'",
               "SEC_USER_AGENT=Test Person test@example.com", "DERA_TEST_OTHER=x"),
             settings)
  expect_equal(dera_data_dir(prompt = FALSE), "my data")
  expect_equal(dera_cache_dir("dera_notes"), file.path("raw #1", "dera_notes"))
  expect_equal(dera_user_agent(prompt = FALSE), "Test Person test@example.com")
  expect_equal(Sys.getenv("DATA_DIR"), "")
  expect_equal(Sys.getenv("DERA_TEST_OTHER"), "")
  writeLines("DATA_DIR=edited", settings)
  expect_equal(dera_data_dir(prompt = FALSE), "edited")
  writeLines(c("DATA_DIR=project", "RAW_DATA_DIR=project",
               "SEC_USER_AGENT=project@example.com"), settings)
  Sys.setenv(DATA_DIR = "session", RAW_DATA_DIR = "zips",
             SEC_USER_AGENT = "session@example.com")
  expect_equal(dera_data_dir(), "session")
  expect_equal(dera_data_dir("explicit"), "explicit")
  expect_equal(dera_user_agent(), "session@example.com")
  expect_equal(dera_user_agent("explicit@example.com"), "explicit@example.com")
  cfg <- dera_datasets("dera")
  expect_equal(.zip_cache_file("2024q1.zip", cfg),
               file.path("zips", "dera", "2024q1.zip"))
  expect_equal(.zip_cache_file("2024q1.zip", cfg, cache = "other"),
               file.path("other", "2024q1.zip"))
  expect_null(.zip_cache_file("2024q1.zip", cfg, cache = FALSE))
})
