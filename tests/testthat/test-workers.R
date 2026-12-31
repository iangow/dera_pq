test_that("all four updaters default to one worker and validate before SEC access", {
  for (fn in list(update_dera, update_dera_notes, update_dera_file,
                  update_dera_notes_file)) {
    expect_identical(formals(fn)$workers, 1L)
    for (bad in list(NULL, FALSE, -2, 0, 1.5, Inf, NA, NaN, "2", 1:2)) {
      expect_error(fn(workers = bad), "workers must be a positive whole number")
    }
  }
  expect_identical(.worker_count(50, dera_table_specs()), 4L)
  expect_null(.start_workers(1L))
})

test_that("parallel ZIP conversion preserves order, repairs, warnings and metadata", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\ttext", '1\t"first"', '2\t"odd', "3\tmore\twords"), "txt.tsv")
  writeLines(c("id\ttext", "1\tone", "bad\ttwo"), "num.tsv")
  writeLines(c("id\ttext", "1\tshort"), "sub.tsv")
  zip::zip("data.zip", c("txt.tsv", "num.tsv", "sub.tsv"))
  specs <- list(sub_notes = table_spec("sub.tsv", "ic"),
                num_notes = table_spec("num.tsv", "ic"),
                txt_notes = table_spec("txt.tsv", "ic", fallback_quote = "",
                                       repair_tabs = TRUE))
  meta <- list(dera_dataset = "dera_notes")
  pool <- .start_workers(2L)
  on.exit(parallel::stopCluster(pool))
  expect_warning(
    serial <- .convert_tables("data.zip", specs, "2024q1", "serial", meta),
    "num_notes.*row 3"
  )
  expect_warning(
    concurrent <- .convert_tables("data.zip", specs, "2024q1", "multi", meta, pool),
    "num_notes.*row 3"
  )
  expect_identical(names(concurrent), names(specs))
  expect_identical(basename(serial), basename(concurrent))
  for (name in names(specs)) {
    expect_identical(arrow::read_parquet(serial[[name]]),
                     arrow::read_parquet(concurrent[[name]]))
    expect_identical(dera_file_metadata(serial[[name]]),
                     dera_file_metadata(concurrent[[name]]))
  }

  # Reuse the pool. Failure in one worker must not promote its siblings.
  before <- tools::md5sum(concurrent)
  writeLines(c("id\ttext", "2\tchanged"), "sub.tsv")
  writeLines("unexpected", "num.tsv")
  zip::zip("broken.zip", c("txt.tsv", "num.tsv", "sub.tsv"))
  expect_error(.convert_tables("broken.zip", specs, "2024q1", "multi", meta, pool),
               "Unexpected header")
  expect_identical(tools::md5sum(concurrent), before)
  expect_setequal(list.files("multi", all.files = TRUE, no.. = TRUE),
                  basename(concurrent))
})

test_that("public updates reuse a pool across ZIPs and retain period order", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tlabel", "1\tshort"), "a.tsv")
  writeLines(c("id\tlabel", "2\ta longer value"), "b.tsv")
  zip::zip("example.zip", c("a.tsv", "b.tsv"))
  cfg <- dera_datasets("dera_notes")
  cfg$table_specs <- list(a = table_spec("a.tsv", "ic"), b = table_spec("b.tsv", "ic"))
  todo <- data.frame(file = c("2024q1_notes.zip", "2024q2_notes.zip"),
                     last_modified = "Thu, 16 Nov 2023 21:46:14 GMT",
                     last_modified_utc = "2023-11-16T21:46:14Z")
  starts <- 0L
  start <- .start_workers
  local_mocked_bindings(
    dera_datasets = function(dataset) cfg,
    available_dera_files = function(...) todo,
    get_last_modified = function(...) todo$last_modified[1],
    download_zip = function(...) "example.zip",
    .start_workers = function(n) {
      starts <<- starts + 1L
      start(n)
    }
  )
  agent <- "DERA Test test@example.org"
  result <- update_dera_notes("root", agent, quiet = TRUE,
                              archive_orphans = FALSE, workers = 2L)
  expect_identical(starts, 1L)
  expect_identical(result$file, todo$file)
  expect_length(list.files("root/dera_notes", pattern = "parquet$"), 4L)
  one <- update_dera_notes_file(todo$file[1], "root", agent, workers = 2L)
  expect_identical(one$table, c("a", "b"))
  expect_true(all(file.exists(one$parquet_file)))
  expect_identical(starts, 2L)
})
