# dera.pq and dera-pq 0.1.1 (2026-12-31)

* In a Python notebook or console, call `configure()` without arguments
  to enter missing settings. The package offers to save them in the
  working directory's `.env`. Supplying settings directly still skips
  the prompts unless you pass `save=True`.
* In Python, pass `skip_existing=True` to `update_dera_file()` to build
  only missing tables and those with unreadable Parquet footers.
  The function returns paths for all requested tables.
* The six SEC examples now fetch the tables they need directly from SEC
  ZIPs and reuse local Parquet files or cached ZIPs when available.
  You can download the notebook from the guide.
* Build Python source distributions in POSIX pax format.

# dera.pq and dera-pq 0.1.0 (2026-12-31)

## Reading and configuring data

* In R, read ZIP members in blocks and write successive row groups to
  one Parquet file. Repair extra tabs at the byte level. During a repair,
  stage Arrow batches in a temporary file so late quoting problems can
  be recorded without losing earlier footnotes. R no longer depends on
  `readr`.
* R updates now accept `workers` to convert tables from a ZIP in parallel.
  The default remains one worker. Builds with `libarchive` now read ahead
  in memory by default for ZIP members of at least 256 MiB uncompressed.
  Set `prefetch = FALSE` to disable this. Other builds read ahead only
  when you set `prefetch = TRUE`, using `callr` and temporary files.
  Downloads remain sequential.
* In Python, `update_dera_notes()` calls `update_dera(dataset="dera_notes")`
  to refresh all eight notes tables, matching the R interface.
  Both packages report when they archive Parquet files for
  periods the SEC has stopped listing. Python limits this to the selected
  tables and skips it when given explicit filenames.
* Restore the leading zero in numeric dates such as `02020630` when
  reading them in Python, as R does.

* In Python, use `doctor()` to inspect configuration without revealing the
  SEC contact and `check_dera()` to check one local period. The CLI uses
  the same functions. Set session defaults with `configure()` and clear
  them with `reset_config()`. Pass `save=True` to request confirmation
  before updating the working directory's `.env`.

* Omit the local conversion time from Parquet metadata so rebuilding at
  a different time leaves the metadata unchanged. Both packages use the
  SEC ZIP's `last_modified_utc` to decide whether to update.

* Fix silent row loss in the R notes reader when a stray opening quote
  absorbs subsequent lines. Retry with literal quotes before repairing
  extra tabs. Rebuild affected older Parquet files explicitly, since their
  SEC revision dates have not changed.
* Count unmatched opening quotes across the entire notes table whenever
  R or Python rereads it with literal quotes, even if no tabs need repair.
  Both packages report physical line numbers, including all seven initial
  problems in the 2015 Q1 text notes.
* Preserve large whole amounts in the R numeric notes reader when the
  SEC appends a decimal point and trailing zeros.
* Add `cached_dera()` for inspecting local ZIPs offline. The
  `available_dera*()` functions query the SEC website.
* Add `local_dera_periods()` in both languages to list local Parquet periods,
  flag missing or unreadable tables and report the shared SEC revision.
* Add `load_dera()` for lazy local reads with Arrow in R and Polars in Python.
  Select one source period or scan all available periods for a table.
* Use `RAW_DATA_DIR` for the shared ZIP cache when set. Add `dera_cache_dir()`
  in R and `dera_data_dir()` in Python. Both packages support project `.env`
  settings. R gives existing session settings priority.

## R downloads

* Resume interrupted ZIP transfers using HTTP validators and retry transient
  failures. Verify each member before replacing a cached archive. This applies
  to both standard statements and notes.
* Optionally retain superseded ZIPs and metadata under timestamped cache
  subdirectories with `archive = TRUE`. R and Python keep the SEC filenames.

## Python

* Use `strategy="auto"` for conversion and updates by default. Write checked
  batches with Polars `sink_parquet()` and retry individual members with
  the existing diagnostic reader when parsing problems arise. Keep the
  Arrow schema and SEC revision metadata readable from both languages.
* Share the checked Polars parser and optional Rust field counter between
  streaming queries and automatic conversion. A late unmatched quote can
  still trigger a reread of the entire notes table to preserve earlier text.
* Target 8 MiB input blocks for Python notes conversions and updates,
  including diagnostic retries. Keep 16 MiB for `txt_notes` and `sub_notes`.
* Use `archive=True` on conversion or update to save replaced Parquet
  files by the old SEC ZIP revision. The CLI accepts `--archive`.
  Repeated builds reuse byte-identical archived copies.
* Scan individual members with `scan_dera_sec()` or set `source="sec"`
  in the update functions to maintain selected tables without downloading
  full ZIPs. A matching local ZIP can supply the same member bytes.
* Let streaming ZIP and SEC queries filter on filing identifiers and
  other selection fields before converting dates and amounts. Parse
  decompressed blocks directly in Polars, with an Arrow retry for
  irregular records and ambiguous quoting.
* Use an optional Rust extension to count fields directly in decompressed
  ZIP and SEC blocks. The Python fallback retains the same checks and
  repairs. `dera-pq doctor --json` reports the available field counter.
* Share streaming repairs for extra tabs and unmatched quotes in notes
  between local and SEC reads. Speed up streaming of `txt_notes` by
  checking for unmatched quotes first and checking field counts during
  parsing, even when the query selects only a subset of the columns.
* Add the `dera-pq` command with an offline guide, local diagnostics,
  JSON output, dry runs and selected updates.

* Optionally reuse a cached ZIP without contacting the SEC for its
  revision with `check_revision=False`. Revision checks remain the default.
* Add the separate `dera-pq` distribution in `python/` for local standard
  statement conversion with Polars, plus cross-language tests and benchmarks.
* Discover and download standard and notes ZIPs using the R cache, including
  resumable partial transfers, retries, validation and optional archiving.
* Convert quarterly and monthly notes in Python. Pass `files` to
  `update_dera()` to limit SEC requests to named ZIPs. Use `tables` to
  select tables for conversion, incremental updates and local inventories.
  The default selects every table in the requested ZIPs.
* Read selected ZIP members directly into Polars with `read_dera_zip()`
  or filter and select columns before collecting with `scan_dera_zip()`.
  Pass `table` for one frame or `tables` for a dictionary of frames.
  Lazy scans allow filters on form and tag before converting other columns.
* Pass `streaming=True` to either ZIP reader to decompress records in
  batches without temporary files. Local and direct SEC streams always
  check field and record counts, numeric note quotes and batch schemas.
  The Python readers no longer take a `validate` argument.

# dera.pq 0.0.1.9000 (2026-05-31)

## Bug fixes

* Interpret raw SEC `accepted` timestamps as `America/New_York` rather than UTC.
* Add a one-time repair script for legacy Parquet files written with the old
  `accepted` timestamp timezone assumption.
* Stop writing duplicate `sec_last_modified` Parquet metadata; `last_modified`
  and `last_modified_utc` are retained.

# dera.pq 0.0.0.9000 (2026-05-29)

## Initial version

* Add helpers to list available SEC DERA Financial Statement Data Sets and
  Financial Statement and Notes Data Sets.
* Add update helpers that download SEC source zip files and write component
  tables as Parquet files under a local `DATA_DIR` repository.
* Store SEC source metadata in Parquet schema metadata for update checks and
  auditability.
* Add configuration helpers for `SEC_USER_AGENT` and `DATA_DIR`.
