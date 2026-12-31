test_that("one Parquet file holds successive batches with UTF-8 and CRLF", {
  withr::local_dir(withr::local_tempdir())
  x <- c("id\tlabel", "1\tcaf\u00e9", "2\t\u96ea", "3\tlast")
  writeBin(charToRaw(paste(enc2utf8(x), collapse = "\r\n")), "tag.tsv")
  zip::zip("test.zip", "tag.tsv")
  spec <- table_spec("tag.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  for (size in c(6L, 8L)) {
    result <- .convert_member("test.zip", spec, "tag_notes", "2024q1", "out",
                              list(dera_dataset = "dera_notes"), size)
    expect_equal(result$rows, 3L)
    expect_gt(arrow::ParquetFileReader$create(result$path)$num_row_groups, 1L)
    expect_equal(arrow::read_parquet(result$path)$label,
                 c("caf\u00e9", "\u96ea", "last"))
    md <- dera_file_metadata(result$path)
    expect_identical(md$dera_dataset, "dera_notes")
    expect_identical(md$dera_initial_parse_problem_count, "0")
  }
})

test_that("a late issue preserves earlier footnotes and final metadata", {
  withr::local_dir(withr::local_tempdir())
  lines <- c("id\tfootnote", '1\t"first"', "2\tsecond", "3\tthird",
             '4\t"LIBOR', "5\tmore\ttext", '6\tend"', "7")
  writeLines(lines, "txt.tsv")
  zip::zip("test.zip", "txt.tsv")
  spec <- table_spec("txt.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  result <- .convert_member("test.zip", spec, "txt_notes", "2015q1", "out",
                            list(), size = 8L)
  df <- arrow::read_parquet(result$path)
  expect_identical(df$id, 1:7)
  expect_identical(df$footnote, c('"first"', "second", "third", '"LIBOR',
                                  "more text", 'end"', NA))
  md <- dera_file_metadata(result$path)
  expect_identical(md$dera_initial_parse_problem_rows, "5,6,8")
  expect_identical(md$dera_parse_repairs, "quote-fallback,tab-repair")
  expect_identical(md$dera_parse_problem_count, "0")
  expect_identical(list.files("out"), basename(result$path))
})

test_that("header-only ZIP members produce a typed, empty Parquet file", {
  withr::local_dir(withr::local_tempdir())
  writeLines("id\tvalue", "txt.tsv")
  zip::zip("test.zip", "txt.tsv")
  spec <- table_spec("txt.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  result <- .convert_member("test.zip", spec, "txt_notes", "2015q1", "out", list())
  df <- arrow::read_parquet(result$path)
  expect_identical(df$id, integer())
  expect_identical(df$value, character())
})

test_that("a failed late write leaves the prior file untouched", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tvalue", "1\tfirst", "2\tsecond", "3\tthird"), "txt.tsv")
  zip::zip("test.zip", "txt.tsv")
  spec <- table_spec("txt.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  dir.create("out")
  path <- file.path("out", "txt_notes_2024q1.parquet")
  writeLines("existing", path)
  write_group <- .write_row_group
  n <- 0L
  local_mocked_bindings(.write_row_group = function(writer, tab) {
    n <<- n + 1L
    if (n == 2L) stop("second group failed")
    write_group(writer, tab)
  })
  expect_error(.convert_member("test.zip", spec, "txt_notes", "2024q1", "out",
                               list(), size = 4L), "second group failed")
  expect_identical(readLines(path), "existing")
  expect_identical(list.files("out"), basename(path))
})

test_that("line numbers survive skipped blank records and a late type error", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tvalue", '1\t"first"', "", "2\tordinary", "bad\tend"),
             "num.tsv")
  zip::zip("test.zip", "num.tsv")
  spec <- table_spec("num.tsv", "ic", fallback_quote = "")
  expect_warning(
    result <- .convert_member("test.zip", spec, "num_notes", "2015q1", "out",
                              list(), size = 10L),
    "row 5, col 1"
  )
  df <- arrow::read_parquet(result$path)
  expect_identical(df$value, c("first", "ordinary", "end"))
  expect_identical(df$id, c(1L, 2L, NA_integer_))
  md <- dera_file_metadata(result$path)
  expect_identical(md$dera_parse_problem_rows, "5")
  expect_identical(md$dera_parse_repairs, "")
})
