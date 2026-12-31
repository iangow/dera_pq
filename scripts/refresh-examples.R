# Run in a separate R session with an isolated cache and Parquet repository.
# Keep the previous examples intact on failure. Only Markdown leaves tempdir().
root <- tempfile("dera-examples-")
stopifnot(dir.create(root))
Sys.setenv(
  DATA_DIR = file.path(root, "tables"),
  RAW_DATA_DIR = file.path(root, "raw"),
  PYTHON_DOTENV_DISABLED = "1"
)
# Copy rather than link the two files so a revised archive can be replaced
# without ever writing to the supplied cache.
seed <- Sys.getenv("DERA_EXAMPLE_CACHE")
if (nzchar(seed)) {
  files <- c(dera = "2024q1.zip", dera_notes = "2024q1_notes.zip")
  for (dataset in names(files)) {
    path <- file.path(path.expand(seed), dataset, files[[dataset]])
    target <- dera.pq::dera_cache_dir(dataset)
    dir.create(target, recursive = TRUE)
    if (!all(file.copy(c(path, paste0(path, ".dcf")), target))) {
      stop("Cannot seed the example cache for ", dataset)
    }
  }
}
contact <- dera.pq::dera_user_agent(prompt = FALSE)
Sys.setenv(SEC_USER_AGENT = contact)
path <- file.path(root, "examples.md")
knitr::knit("scripts/examples.Rmd", output = path, quiet = TRUE,
            envir = new.env(parent = globalenv()))
text <- trimws(readLines(path, warn = FALSE), which = "right")
text <- text[nzchar(text) | c(TRUE, nzchar(head(text, -1)))]
private <- c(root, path.expand("~"), contact, "@")
for (key in private) {
  if (any(grepl(key, text, fixed = TRUE))) stop("Private value in example output.")
}
writeLines(c(paste("<!-- Executed", format(Sys.time(), tz = "UTC", format = "%Y-%m-%d"),
                   "UTC -->"), text), "scripts/examples.md")
