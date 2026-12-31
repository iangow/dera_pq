# The offline comparison scripts can also source these files without a DLL.
.native_prefetch <- function() {
  exists("C_zip_available", envir = environment(.native_prefetch), inherits = FALSE) &&
    .Call(C_zip_available)
}

.prefetch_blocks <- function(zip_file, member, size) {
  if (!.native_prefetch()) return(.prefetch_files(zip_file, member, size))
  handle <- .Call(C_zip_open, path.expand(zip_file), member, size)
  list(
    read = function() .Call(C_zip_next, handle),
    close = function() .Call(C_zip_close, handle)
  )
}

# Keep at most two complete batches on disk, including the one being read.
# Publish each file only after closing it. An empty batch marks successful EOF.
.produce_blocks <- function(zip_file, member, size, folder, read_block) {
  options(warn = 2L)  # Surface ZIP and write warnings in the calling process.
  input <- unz(zip_file, member, open = "rb")
  on.exit(close(input))
  readLines(input, n = 1L, warn = FALSE)
  i <- 0L
  repeat {
    i <- i + 1L
    if (i > 2L) {
      previous <- file.path(folder, i - 2L)
      while (file.exists(previous)) Sys.sleep(0.001)
    }
    block <- read_block(input, size)
    partial <- file.path(folder, "partial")
    writeBin(block, partial)
    if (file.size(partial) != length(block) ||
        !file.rename(partial, file.path(folder, i))) {
      stop("Could not stage ZIP member ", member)
    }
    if (!length(block)) break
    block <- NULL
  }
  invisible(NULL)
}

.prefetch_files <- function(zip_file, member, size) {
  folder <- tempfile("dera-blocks-")
  if (!dir.create(folder)) stop("Could not create ZIP read-ahead directory.")
  # The producer needs only base R, including when run from a source checkout.
  producer <- .produce_blocks
  read_block <- .read_block
  environment(producer) <- environment(read_block) <- baseenv()
  worker <- NULL
  cleanup <- function() {
    if (!is.null(worker) && worker$is_alive()) worker$kill()
    unlink(folder, recursive = TRUE)
  }
  on.exit(cleanup())
  worker <- callr::r_bg(
    producer, args = list(zip_file, member, size, folder, read_block),
    supervise = TRUE, user_profile = FALSE
  )
  i <- 0L
  read <- function() {
    i <<- i + 1L
    path <- file.path(folder, i)
    while (!file.exists(path)) {
      if (!worker$is_alive()) {
        worker$get_result()
        if (!file.exists(path)) stop("Unexpected end of ZIP read-ahead.")
        break
      }
      Sys.sleep(0.001)
    }
    n <- file.size(path)
    if (!n) {
      worker$wait()
      worker$get_result()
      return(raw())
    }
    block <- readBin(path, "raw", n = n)
    if (length(block) != n || unlink(path) != 0L) stop("ZIP read-ahead failed.")
    block
  }
  on.exit(NULL)
  list(read = read, close = cleanup)
}
