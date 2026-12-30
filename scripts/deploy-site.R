#!/usr/bin/env Rscript

# Separate, explicit publishing step for a previously reviewed Quarto build.
script <- sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE)[1])
setwd(file.path(dirname(normalizePath(script)), "..", "site"))
if (!file.exists("_site/index.html")) {
  stop("Render and review the site with Rscript scripts/build-site.R first.")
}
status <- system2("quarto", c("publish", "gh-pages", "--no-render"))
if (status != 0) stop("Quarto publication failed.", call. = FALSE)
