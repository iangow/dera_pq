#!/usr/bin/env Rscript

# SEC requests are opt-in and run in a disposable project.
script <- sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE)[1])
root <- normalizePath(file.path(dirname(script), ".."))
setwd(root)
with_book <- "--tidy-finance" %in% commandArgs(trailingOnly = TRUE)
book <- file.path(root, "..", "dera_pq_test", "book", "_book")
if (with_book && !all(file.exists(file.path(book, c("index.html", "full-sample.html"))))) {
  stop("Render the adjacent dera_pq_test/book first.")
}

run <- function(command, args) {
  status <- system2(command, shQuote(args))
  if (status != 0) stop(command, " failed (exit ", status, ").", call. = FALSE)
}

# Pin the same resolved data root for knitr and embedded Python.
source("R/settings.R")
data_dir <- .dera_setting("DATA_DIR")
if (!nzchar(data_dir)) stop("Set DATA_DIR to the local Parquet repository.")
Sys.setenv(DATA_DIR = normalizePath(data_dir, mustWork = TRUE),
           PYTHON_DOTENV_DISABLED = "1")
files <- c(file.path("dera", paste0(c("sub", "tag", "num", "pre"), "_2024q1.parquet")),
           "dera_notes/sub_notes_2024q1.parquet", "dera_notes/txt_notes_2024q1.parquet")
missing <- files[!file.exists(file.path(data_dir, files))]
if (length(missing)) stop("Missing inputs under DATA_DIR: ", toString(missing))

# Keep the website independent of users' R libraries and Python environments.
venv <- file.path(root, "site", ".venv")
Sys.setenv(UV_PROJECT_ENVIRONMENT = venv)
run("uv", c("sync", "--project", "python", "--locked", "--no-dev", "--group", "docs"))
bin <- file.path(venv, if (.Platform$OS.type == "windows") "Scripts" else "bin")
Sys.setenv(RETICULATE_PYTHON = file.path(bin, "python"))

# Build only the R manual in a temporary package tree. pkgdown's full site
# build produces Markdown in addition to HTML. Quarto supplies the final HTML.
pkg <- file.path(tempdir(), "dera.pq")
lib <- file.path(tempdir(), "library")
dir.create(lib)
dir.create(pkg)
inputs <- c("DESCRIPTION", "LICENSE", "NAMESPACE", "R", "man", "_pkgdown.yml",
            "src", "configure", "configure.win")
stopifnot(all(file.copy(inputs, pkg, recursive = TRUE)))
run(file.path(R.home("bin"), "R"), c("CMD", "INSTALL", "--preclean", "-l", lib, pkg))
Sys.setenv(R_LIBS = paste(c(lib, .libPaths()), collapse = .Platform$path.sep))
pkgdown::build_site(pkg, install = FALSE, examples = FALSE,
                    preview = FALSE, new_process = FALSE)

# Share one executed example between related reference pages. Refresh only
# on request, in a separate process with its own ZIP and Parquet directories.
if ("--refresh-examples" %in% commandArgs(trailingOnly = TRUE)) {
  withr::with_envvar(c(SEC_USER_AGENT = .dera_setting("SEC_USER_AGENT")),
    run(file.path(R.home("bin"), "Rscript"),
        c("--vanilla", "scripts/refresh-examples.R")))
}
examples <- readLines("scripts/examples.md", encoding = "UTF-8")
stamp <- sub("^<!-- Executed (.*) -->$", "\\1", examples[1])
starts <- grep("^## (r|python) ", examples)
ends <- c(starts[-1] - 1L, length(examples))
worked <- list()
for (i in seq_along(starts)) {
  keys <- strsplit(examples[starts[i]], " ", fixed = TRUE)[[1]]
  body <- examples[(starts[i] + 1L):ends[i]]
  for (name in keys[-(1:2)]) {
    key <- paste(keys[2], name)
    if (!is.null(worked[[key]])) stop("Duplicate example for ", key)
    if (!any(grepl(paste0(name, "("), body, fixed = TRUE))) {
      stop("Example does not call ", key)
    }
    worked[[key]] <- c("", "## Worked example", body,
      paste0("*Run on ", stamp, " with temporary ZIP and Parquet directories.*"))
  }
}
example_for <- function(language, name) {
  key <- paste(language, name)
  if (is.null(worked[[key]])) stop("Missing worked example for ", key)
  worked[[key]]
}

setwd("site")
stopifnot(file.copy("../python/src/dera_pq/llms.txt", "llms.txt", overwrite = TRUE))
for (dir in c("reference", "python", "news")) {
  dir.create(dir, showWarnings = FALSE)
  # These directories contain generated pages only.
  unlink(list.files(dir, pattern = "[.]qmd$", full.names = TRUE))
}
run(file.path(bin, "quartodoc"), "build")

# Promote generated headings to Quarto titles for search and navigation.
page <- function(path, title, body, options = NULL) {
  writeLines(c("---", paste("title:", encodeString(title, quote = '"')), options,
               "---", "", body), path)
}

manual <- file.path(pkg, "docs", "reference")
if (!file.exists(file.path(manual, "index.md"))) {
  stop("The R reference needs pkgdown 2.2 or later with Markdown output.")
}
base_url <- read.dcf("../DESCRIPTION")[1, "URL"]
r_files <- list.files(manual, pattern = "[.]md$")
py_files <- list.files("python", pattern = "[.]qmd$")
common <- intersect(tools::file_path_sans_ext(r_files),
                    tools::file_path_sans_ext(py_files))

for (file in r_files) {
  text <- readLines(file.path(manual, file))[-1]
  # Keep links local even when previewing the site offline.
  text <- gsub(paste0("](", base_url, "reference/"), "](", text, fixed = TRUE)
  text <- gsub("\\]\\(([^/()]+)[.]md\\)", "](\\1.qmd)", text)
  name <- tools::file_path_sans_ext(file)
  target <- file.path("reference", paste0(name, ".qmd"))
  if (name == "index") {
    text <- sub("^  : ", "  — ", text)
    page(target, "R reference",
         c("Load the package with `library(dera.pq)`.", text,
           "", "[About the R package](dera.pq-package.qmd)"))
  } else if (name == "dera.pq-package") {
    page(target, "About dera.pq", text, "aliases: [dera.pq.html]")
  } else {
    text <- sub("^- ([a-z_]+):$", "- **\\1**", text)
    if (name %in% common) {
      text <- c(text, "", sprintf("[Python equivalent](../python/%s.qmd)", name))
    }
    page(target, paste(name, "(R)"), c(text, example_for("r", name)))
  }
}

for (file in py_files) {
  target <- file.path("python", file)
  name <- tools::file_path_sans_ext(file)
  text <- readLines(target, warn = FALSE)[-1]
  if (name == "index") {
    page(target, "Python reference",
         c("Import the package with `import dera_pq as dp`.", text))
  } else {
    # Keep the anchor used by quartodoc's index and external inventory.
    anchor <- sprintf("[]{#dera_pq.%s}", name)
    if (name %in% common) {
      text <- c(text, "", sprintf("[R equivalent](../reference/%s.qmd)", name))
    }
    page(target, paste(name, "(Python)"),
         c(anchor, text, example_for("python", name)))
  }
}

stopifnot(file.copy("../vignettes/getting-dera-notes.qmd", "articles", overwrite = TRUE))
page("news/index.qmd", "News", sub("^#", "##", readLines("../NEWS.md")))
authors <- readLines(file.path(pkg, "docs", "authors.md"))
authors <- sub("[](", "[ORCID](", authors, fixed = TRUE)
authors <- sub("^## Citation$", "## R package {#citation}", authors)
version <- system2(file.path(bin, "python"),
                   c("-c", shQuote("import importlib.metadata as m; print(m.version('dera-pq'))")),
                   stdout = TRUE)
stopifnot(length(version) == 1, is.null(attr(version, "status")))
page("authors.qmd", "Authors and citation",
     c(authors[-1], "", "## Python package", "",
       paste0("Ian D. Gow. *dera-pq*, version ", version,
              ". [Python reference](python/index.qmd).")))
page("LICENSE-text.qmd", "License",
     c("Both packages use the [MIT license](https://opensource.org/license/mit).",
       "", paste("   ", readLines("../LICENSE"))))

run("quarto", "render")

# Publish the same prose and Python cells as a runnable, standalone document.
# Only the website uses stored outputs and links to the two downloads.
notebook <- "articles/six-questions.ipynb"
qmd <- "_site/articles/six-questions.qmd"
run("quarto", c("convert", notebook, "--output", qmd))
text <- readLines(qmd, encoding = "UTF-8")
stopifnot(sum(text == "  enabled: false") == 1L,
          sum(startsWith(text, "Download the <a href=")) == 1L)
text <- text[!startsWith(text, "Download the <a href=")]
text[text == "  enabled: false"] <- "  enabled: true"
text[text == "jupyter: python3"] <- paste(
  "jupyter: python3", "format:", "  html:", "    toc: true",
  "    code-copy: true", "    theme: cosmo", sep = "\n"
)
writeLines(text, qmd)

if (with_book) {
  # Include only the rendered HTML, assets and benchmark data.
  target <- file.path("_site", "tidy-finance")
  dir.create(target, recursive = TRUE, showWarnings = FALSE)
  pages <- list.files(book, pattern = "[.]html$|^search[.]json$", full.names = TRUE)
  assets <- file.path(book, c("data", "site_libs", "book.css"))
  stopifnot(all(file.copy(c(pages, assets), target, recursive = TRUE,
                          overwrite = TRUE)))
}
message("Local site: ", normalizePath("_site/index.html", mustWork = TRUE))
