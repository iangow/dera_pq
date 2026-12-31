#' dera.pq: SEC DERA data sets as local Parquet files
#'
#' `dera.pq` downloads SEC DERA zip archives and writes the component
#' tab-delimited tables to Parquet files in a local `DATA_DIR` repository.
#'
#' @keywords internal
#' @importFrom rlang .data
#' @useDynLib dera.pq, .registration = TRUE, .fixes = "C_"
"_PACKAGE"
