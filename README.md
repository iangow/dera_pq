# SEC DERA data in R and Python

The R package `dera.pq` and the [Python package](python/README.md)
`dera-pq` download SEC DERA financial statements and notes. They share a local Parquet layout for
both data sets. See the [documentation](https://iangow.github.io/dera_pq/)
for guides and examples.

## Installation in R

Install the development version from GitHub with `pak`:

```r
install.packages("pak")
pak::pak("iangow/dera_pq")
```

Building from source requires a C++ compiler. The installer looks for
`libarchive` via `pkg-config` and tests whether it can link the library and
its dependencies (statically on macOS and Windows). If the test fails,
installation continues with the R reader. To require or disable the native
reader, pass `--configure-args=--enable-libarchive` or
`--configure-args=--disable-libarchive` to `R CMD INSTALL`. For a binary
installation, the build determines which reader is available.

## Installation in Python

With Python 3.12 or later, use `uv add dera-pq` or
`python -m pip install dera-pq`. Import it as `import dera_pq as dp`.

## Project settings

Put your own paths and SEC contact in a local `.env` file. R also reads
a project `.Renviron` at startup. Keep both files out of version control.

```text
DATA_DIR=~/pq_data
RAW_DATA_DIR=/Volumes/External/raw_data
SEC_USER_AGENT="Jane Doe jane@example.com"
```

Both packages look for the nearest `.env` from the working directory up.
R checks its session environment first, then uses `.env` for missing
settings. Python checks `.env` before the environment. Explicit arguments
take priority. Use one literal assignment per line.

## Read local tables

```r
library(dera.pq)
library(dplyr)

load_dera("sub", "2024q1") |> count(form) |> collect()
```

```python
import dera_pq as dp

dp.load_dera("sub", "2024q1").group_by("form").len().collect()
```

Use `local_dera_periods()` for statement quarters or
`local_dera_periods("dera_notes")` for notes quarters and months. Both
list missing or unreadable tables and the recorded SEC revision.

`sub` and `sub_notes` contain filing records for their respective DERA
data sets. Omit the period to scan all available periods for a table.
Both readers are lazy. No database connection or SEC contact is needed.

## Usage in R

The `available_dera*()` functions list ZIPs on the SEC website. To check
local ZIPs, use `cached_dera()` or `cached_dera("dera_notes")`.

```r
available_dera()
available_dera_notes()

update_dera()
update_dera_notes()

update_dera_file("2024q1.zip")
update_dera_notes_file("2024q1_notes.zip")
```

To convert several tables at once, try
`update_dera_notes_file("2024q1_notes.zip", workers = 3)`. The four R
update functions default to one worker. Downloads remain sequential.

For ZIP members of at least 256 MiB uncompressed, builds with `libarchive`
automatically decompress the next block in memory while R parses the
current one. Set `prefetch = FALSE` to turn this off. Without `libarchive`,
read-ahead is off by default. Setting `prefetch = TRUE` on those builds
uses the optional `callr` package and temporary files.

The standard financial-statement files are written under
`$DATA_DIR/dera`. The financial-statement-and-notes files are written under
`$DATA_DIR/dera_notes`.

## ZIP cache and interrupted downloads

The cache uses `RAW_DATA_DIR` or, if unset,
`tools::R_user_dir("dera.pq", "cache")` with `dera` or `dera_notes` appended.
Use `cache = "/path/to/zip-cache"` for a different directory. A partial
transfer keeps its `.part` file and validator there. Repeating the same
update can resume it. A changed or unverified representation triggers a
fresh download. A valid cached ZIP remains available until its replacement
passes the member and CRC checks. Allow scratch space for the largest
uncompressed member. The small `.lock` file coordinates concurrent downloads.

Archive discovery, revision checks and downloads retry transient failures up
to ten total attempts per request. The downloader honors `Retry-After` and
stops immediately on 403 or 404. Use `quiet = TRUE` to suppress progress.
With `cache = FALSE`, retries can resume within one call and no partial
transfer is kept between calls.

By default a validated replacement overwrites the previous cached ZIP.
Set `archive = TRUE` on any of the four R update functions to retain
the previous ZIP and its DCF, if present, under
`archive/<UTC timestamp>-<unique id>/` in the cache. The active and
archived files keep the SEC filename. This option is independent of
`archive_orphans`, which applies to notes Parquet files.

## Downloads and conversion in Python

The independent [Python package](python/README.md) shares the R ZIP cache
and can resume interrupted transfers in either direction. It converts both
statements and notes. In a notebook or console, call `dp.configure()` to
enter missing settings and optionally save them to a private `.env` file.

```python
import dera_pq as dp

dp.configure()
zip_path = dp.download_dera_file("2024q1.zip", archive=True)
paths = dp.convert_dera_file(zip_path, data_dir="./example-data", archive=True)
```

In Python, `archive=True` saves replaced Parquet files under `archive/`
with the old SEC ZIP revision in the filename. The download step keeps
the previous ZIP and its metadata if the cached ZIP changes.

Use `dp.update_dera_file()` for a single download and conversion. For
incremental updates, use `dp.update_dera()` for statements and
`dp.update_dera_notes()` for notes. Both R and Python report when they
archive retired notes periods after a successful refresh.
Pass `files=` to choose ZIPs and `tables=` to convert a subset. For example,
`dp.update_dera_notes(files="2024q1_notes.zip", tables=["num_notes", "dim_notes"])`
keeps just those two tables current. Omitting `tables` selects all four
statement tables or all eight notes tables in each requested ZIP.

To work directly with ZIPs in Polars, use `dp.read_dera_zip()` for
DataFrames or `dp.scan_dera_zip()` for lazy queries inside a `with` block.
Pass `table="sub"` for one frame or `tables=["sub", "num"]` for a dictionary
of frames. Add `streaming=True` to read directly from the ZIP in batches
without temporary files. Neither reader writes Parquet.

To request a single member from the SEC, use `dp.scan_dera_sec()`.
Use `dp.update_dera(files="2024q1_notes.zip", tables="num_notes", source="sec")`
to maintain that table. Full ZIP caching remains the default for updates.
The [offline guide](python/src/dera_pq/llms.txt) and [CLI](site/cli.qmd)
cover inspecting and maintaining the local repository.

The [benchmark report](python/benchmarks/REPORT.md) covers full-table
conversion, memory use and cross-language checks.
