# dera.pq

`dera.pq` downloads SEC DERA Financial Statement Data Sets and Financial
Statement and Notes Data Sets, then stores their component tables as Parquet
files in a local `DATA_DIR` repository.

The package is based on the scripts `get_dera.R` and `get_dera_notes.R` from
`~/git/notes/published`.

## Installation

Install the development version from GitHub with `pak`:

```r
install.packages("pak")
pak::pak("iangow/dera_pq")
```

## Setup

```r
dera_set_user_agent("your_name@email.com")
dera_data_dir()
```

In interactive sessions, `dera.pq` prompts for missing configuration and offers
to store `SEC_USER_AGENT` and `DATA_DIR` in either project-level `.Renviron` or
user-level `~/.Renviron`.

## Usage

```r
library(dera.pq)

available_dera()
available_dera_notes()

update_dera()
update_dera_notes()

update_dera_file("2024q1.zip")
update_dera_notes_file("2024q1_notes.zip")
```

The standard financial-statement files are written under
`$DATA_DIR/dera`. The financial-statement-and-notes files are written under
`$DATA_DIR/dera_notes`.

## ZIP cache and interrupted downloads

By default, ZIPs and their revision records live under
`tools::R_user_dir("dera.pq", "cache")` in `dera` and `dera_notes`.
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

## Local conversion in Python

The independent [Python package](python/README.md) converts a local standard
financial statement ZIP into the same four Parquet tables. From `python/`,
run `uv sync --locked`, then use `uv run python`.

```python
import dera_pq as dp

paths = dp.convert_dera_file("2024q1.zip", data_dir="./example-data")
```

The [benchmark report](python/benchmarks/REPORT.md) covers full-table
conversion, memory use and cross-language checks.

## Website

The pkgdown site is intended to be rendered locally, not in GitHub Actions.
That allows articles to include examples and summaries based on the local SEC
DERA Parquet repository without making CI download many gigabytes of data.

Build the site locally:

```sh
Rscript scripts/build-site.R
```

Publish the rendered static site to the `gh-pages` branch:

```sh
Rscript scripts/deploy-site.R
```

Keep `docs/` ignored on `main`; `pkgdown::deploy_to_branch()` handles the
rendered website branch.
