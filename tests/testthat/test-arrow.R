test_that("Arrow converts clean ZIP members and preserves their types", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c(
    "id\tday\tamount\tflag\tlabel",
    '1\t20240229\t68184366818436.0000\t1\t"a ""quoted"" name"',
    "2\t20240229\t\t0\t  NA  ",
    "3\t\t-0.1\t\t  ordinary  "
  ), "num.tsv")
  zip::zip("test.zip", "num.tsv")
  spec <- table_spec("num.tsv", "iddlc", date_cols = "day",
                     fallback_quote = "")
  tab <- read_parquet_input("test.zip", spec, "test.zip", "num_notes")
  expect_s3_class(tab, "Table")
  df <- as.data.frame(tab)
  expect_identical(df$id, 1:3)
  expect_identical(df$day, as.Date(c("2024-02-29", "2024-02-29", NA)))
  expect_identical(df$amount, c(68184366818436, NA_real_, -0.1))
  expect_identical(df$flag, c(TRUE, FALSE, NA))
  expect_identical(df$label, c('a "quoted" name', NA, "ordinary"))
  md <- .parsing_metadata(tab, "num_notes", spec$source)
  expect_identical(md$dera_parse_problem_count, "0")
  expect_identical(md$dera_parse_repairs, "")
  write_parquet_with_metadata(tab, "out.parquet", md)
  expect_identical(dera_file_metadata("out.parquet")[names(md)], md)
})

test_that("a late unmatched quote keeps earlier fields and counts physical lines", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c('id\tlabel\tdoc', 'a\t"balanced"\ttext', 'b\t"odd\t"other',
               'c\tend"\tmore', 'd\tvalue\t"later', 'e\tx\tend"'), "tag.tsv")
  zip::zip("test.zip", "tag.tsv")
  spec <- table_spec("tag.tsv", "ccc", fallback_quote = "", repair_tabs = TRUE)
  tab <- read_parquet_input("test.zip", spec, "test.zip", "tag_notes")
  expect_s3_class(tab, "Table")
  expect_identical(tab[["label"]]$as_vector()[1:2], c('"balanced"', '"odd'))
  md <- .parsing_metadata(tab, "tag_notes", spec$source)
  expect_identical(md$dera_initial_parse_problem_rows, "3,3,5")
  expect_identical(md$dera_parse_repairs, "quote-fallback")

  chunks <- arrow::chunked_array(c('"balanced"', NA), c("x", '"late'))
  decoded <- .arrow_quotes(list(x = chunks), "x")
  expect_equal(decoded$problems$row, 5L)
  expect_equal(decoded$values$x$as_vector(), chunks$as_vector())
})

test_that("Arrow accepts quoted tabs without swallowing physical records", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tvalue", '1\t"a\tb"', "2\tsecond"), "txt.tsv")
  zip::zip("valid.zip", "txt.tsv")
  spec <- table_spec("txt.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  tab <- .read_arrow_member("valid.zip", spec)
  expect_s3_class(tab, "Table")
  expect_identical(tab[["value"]]$as_vector(), c("a\tb", "second"))
  writeLines(c("id\tvalue", '1\t"open', "2\ttext\textra", '3\tclose"'), "txt.tsv")
  zip::zip("invalid.zip", "txt.tsv")
  tab <- .read_arrow_member("invalid.zip", spec)
  expect_identical(tab[["value"]]$as_vector(), c('"open', "text extra", 'close"'))
  md <- .parsing_metadata(tab, "txt_notes", spec$source)
  expect_identical(md$dera_initial_parse_problem_rows, "2,3")
  expect_identical(md$dera_parse_problem_count, "0")
})

test_that("Arrow repairs malformed rows and diagnoses invalid values", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tvalue", "1\ttext\textra", '2\t"LIBOR', '3\tend"'), "txt.tsv")
  writeLines(c("x", "bad"), "num.tsv")
  zip::zip("test.zip", c("txt.tsv", "num.tsv"))
  spec <- table_spec("txt.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  df <- read_parquet_input("test.zip", spec, "test.zip", "txt_notes")
  expect_s3_class(df, "Table")
  expect_identical(df[["value"]]$as_vector(), c("text extra", '"LIBOR', 'end"'))
  md <- .parsing_metadata(df, "txt_notes", spec$source)
  expect_identical(md$dera_initial_parse_problem_rows, "2,3")
  expect_identical(md$dera_parse_repairs, "quote-fallback,tab-repair")
  expect_warning(
    df <- read_parquet_input("test.zip", table_spec("num.tsv", "d"),
                             "test.zip", "num_notes"),
    "num_notes.*row 2"
  )
  expect_identical(.parsing_metadata(df, "num_notes", "num.tsv")$dera_parse_problem_rows, "2")
})

test_that("later repairs keep quotes and physical line numbers across blocks", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tvalue", '1\t"first"', rep("2\tordinary", 4095L),
               "3\tbad\textra", "4", "5\t", "oops\ttext"), "txt.tsv")
  zip::zip("test.zip", "txt.tsv")
  spec <- table_spec("txt.tsv", "ic", fallback_quote = "", repair_tabs = TRUE)
  expect_warning(
    tab <- read_parquet_input("test.zip", spec, "test.zip", "txt_notes"),
    "row 4101, col 1"
  )
  text <- tab[["value"]]$as_vector()
  expect_identical(text[1], '"first"')
  expect_identical(tail(text, 4), c("bad extra", NA, NA, "text"))
  md <- .parsing_metadata(tab, "txt_notes", spec$source)
  expect_identical(md$dera_initial_parse_problem_rows, "4098,4099,4101")
  expect_identical(md$dera_parse_problem_rows, "4101")
})

test_that("bad values retain good fields and separate diagnostics per column", {
  withr::local_dir(withr::local_tempdir())
  writeLines(c("id\tname\tflag\tvalue", '1\t"one\ttwo"\tT\t68184366818436.0000',
               "2\ttext\tbad\tbroken", "3\tother\t0\tNaN"), "num.txt")
  zip::zip("test.zip", "num.txt")
  spec <- table_spec("num.txt", "icld")
  expect_warning(df <- read_zip_table("test.zip", spec), "2 issue")
  expect_identical(df$name[1], "one\ttwo")
  expect_identical(df$value, c(68184366818436, NA_real_, NaN))
  expect_identical(df$flag, c(TRUE, NA, FALSE))
  problems <- attr(df, "dera_parse_problems")
  expect_identical(problems$row, c(3L, 3L))
  expect_identical(problems$col, c(3L, 4L))
})

test_that("quote decoding spans Arrow chunks and recognises new nulls", {
  x <- arrow::chunked_array(
    c(NA, '""', '  "caf\u00e9"  ', "NA  "), c("plain", NA),
    c('"NA"', '"a ""quote"""', ' "\u96ea" ', '"  "')
  )
  result <- .arrow_quotes(list(label = .arrow_text(x)), "label")
  expect_identical(result$values$label$as_vector(),
                   c(NA, NA, "caf\u00e9", NA, "plain", NA,
                     NA, 'a "quote"', "\u96ea", NA))
  expect_equal(nrow(result$problems), 0L)
})

test_that("a long field can cross several Arrow parser blocks", {
  value <- strrep("abc", 100L)
  input <- charToRaw(paste0("1\t", value, "\n2\tnext\n"))
  tab <- .read_tsv(input, "", arrow::csv_convert_options(),
                   c("id", "label"), block_size = 32L)
  expect_identical(tab[["label"]]$as_vector(), c(value, "next"))
})
