# Offsets include blank lines, even though Arrow skips them. Also count an
# unterminated final record. Only the diagnostic pass needs these offsets.
.record_ends <- function(block) {
  nl <- grepRaw("\n", block, fixed = TRUE, all = TRUE)
  if (block[length(block)] != as.raw(10L)) nl <- c(nl, length(block) + 1L)
  nl
}

# Work on bytes. Only an incorrect field count requires splitting a line
# into R strings. Count delimiters before changing any of them.
.repair_tabs <- function(block, width, nl = .record_ends(block)) {
  delimiters <- grepRaw("\t", block, fixed = TRUE, all = TRUE)
  ends <- c(0L, findInterval(nl, delimiters))
  counts <- diff(ends)
  starts <- c(0L, nl[-length(nl)]) + 1L
  bad <- which(counts != width - 1L & nl > starts)
  blank <- nl[bad] == starts[bad] + 1L & block[starts[bad]] == as.raw(13L)
  bad <- bad[!blank]
  long <- bad[counts[bad] >= width]
  for (i in long) {
    extra <- delimiters[(ends[i] + width):ends[i + 1L]]
    block[extra] <- as.raw(32L)
  }
  # Padding a short record changes byte offsets. Rebuild only these rare
  # blocks and leave complete fields (including trailing empties) intact.
  short <- bad[counts[bad] < width - 1L]
  if (length(short)) {
    lines <- .block_lines(block)
    lines[short] <- paste0(lines[short], strrep("\t", width - 1L - counts[short]))
    block <- charToRaw(paste(lines, collapse = "\n"))
  }
  list(block = block, rows = bad)
}

.block_lines <- function(block) {
  lines <- strsplit(rawToChar(block), "\n", fixed = TRUE, useBytes = TRUE)[[1]]
  Encoding(lines) <- "UTF-8"
  sub("\r$", "", lines)
}

.diagnose_block <- function(lines, columns, codes, quote, offset, source) {
  width <- length(columns)
  problems <- list()
  record <- function(row, col, expected, actual) {
    problems[[length(problems) + 1L]] <<- data.frame(
      row = offset + row, col = col, expected = expected, actual = actual,
      file = source
    )
  }
  indices <- which(nzchar(lines))
  fields <- lapply(indices, function(i) {
    line <- lines[i]
    if (nzchar(quote) && grepl('(^|\t)"', line)) {
      unfinished <- FALSE
      row <- withCallingHandlers(
        scan(text = line, what = "", sep = "\t", quote = quote,
             na.strings = character(), quiet = TRUE),
        warning = function(w) {
          if (grepl("EOF within quoted string", conditionMessage(w))) {
            unfinished <<- TRUE
            invokeRestart("muffleWarning")
          }
        }
      )
      if (unfinished) record(i, length(row), "closing quote", "end of line")
    } else {
      row <- strsplit(paste0(line, "\t"), "\t", fixed = TRUE)[[1]]
    }
    n <- length(row)
    if (n != width) {
      record(i, NA_integer_, paste(width, "fields"), paste(n, "fields"))
      if (n > width) row[width] <- paste(row[width:n], collapse = "\t")
      length(row) <- width
    }
    row
  })
  fields <- do.call(rbind, fields)
  values <- lapply(seq_along(columns), function(j) {
    x <- fields[, j]
    x <- trimws(x, whitespace = "[ \t]")
    x[x %in% c("", "NA")] <- NA_character_
    if (codes[j] == "c") return(x)
    value <- switch(codes[j],
      i = {
        numbers <- suppressWarnings(as.integer(x))
        numbers[!grepl("^-?[0-9]+$", x)] <- NA_integer_
        numbers
      },
      d = .parse_double(x),
      l = {
        flag <- rep(NA, length(x))
        flag[x %in% .true_values] <- TRUE
        flag[x %in% .false_values] <- FALSE
        flag
      }
    )
    bad <- which(!is.na(x) & is.na(value) & !is.nan(value))
    if (length(bad)) {
      expected <- switch(codes[j], i = "integer", d = "double", l = "logical")
      record(indices[bad], j, expected, x[bad])
    }
    value
  })
  issues <- dplyr::bind_rows(data.frame(row = integer()), problems)
  list(
    table = do.call(arrow::Table$create, stats::setNames(values, columns)),
    problems = issues[order(issues$row), , drop = FALSE]
  )
}

# Preserve the historical limits on scientific notation shared with Python.
.parse_double <- function(x) {
  number <- "([0-9]+\\.?[0-9]*|\\.[0-9]+)(e[+-]?[0-9]+)?"
  valid <- paste0("^[+-]?(", number, "|inf|nan)$")
  x[!grepl(valid, x, ignore.case = TRUE)] <- NA_character_
  rare <- grep("[eE][+-]?[0-9]{3,}$", x)
  if (length(rare)) {
    m <- stringr::str_match(x[rare], "^([+-]?[0-9]*)\\.?([0-9]*)[eE]([+-]?[0-9]+)$")
    power <- as.numeric(m[, 4]) - nchar(m[, 3])
    x[rare] <- paste0(m[, 2], m[, 3], "e", pmax(-307, pmin(307, power)))
  }
  # Use the same decimal conversion as the ordinary Arrow path. Base R
  # can round large whole amounts ending in .0000 to the adjacent double.
  arrow::Array$create(x)$cast(arrow::float64())$as_vector()
}
