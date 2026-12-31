# dera-pq for Python

Download SEC Financial Statement Data Sets and Financial Statement and
Notes Data Sets. Convert all or selected tables to the same Parquet
layout used by the [R package](https://github.com/iangow/dera_pq/blob/main/README.md).

## Installation

With Python 3.12 or later, install the package with `uv add dera-pq` or

```sh
python -m pip install dera-pq
```

Import the package as `import dera_pq as dp`. To work from the repository,
run `cd python` and `uv sync --locked`. Run the examples in `uv run python`,
or install this directory with
`uv add /path/to/dera_pq/python` from another project.

When installing from a package index, a compatible platform wheel includes
a Rust helper for streaming queries and automatic conversion. The universal
wheel and a normal source install use the Python fallback. Neither requires
a local compiler. Run `dera-pq doctor --json` to check `field_counter`.

## Set up your project

In a notebook or Python console, run

```python
import dera_pq as dp

dp.configure()
```

The package asks only for missing settings. Enter your name and email
address for SEC requests (`SEC_USER_AGENT`). Choose directories for
Parquet files (`DATA_DIR`) and ZIP files (`RAW_DATA_DIR`), or press Enter
to accept the working directory and the platform's R cache, respectively.
Type `y` to save the new settings to `.env` in the working directory.
Press Enter to keep them in memory. Keep `.env` out of Git.

In a script, supply any settings you want to change directly. This skips
the prompts. Use `doctor()` to check the effective settings offline
without displaying the contact.

```python
import dera_pq as dp

dp.configure(
    data_dir="~/pq_data",
    raw_data_dir="/Volumes/External/raw_data",
    user_agent="Jane Doe jane@example.com",
)
print(dp.doctor())
print(dp.check_dera("2024q1", "dera_notes", tables="num_notes"))
```

Add `save=True` to the call with arguments to offer to save just those
settings. Paths become absolute.
`dp.reset_config()` clears session overrides and leaves saved settings intact.

Explicit arguments take priority over session defaults, followed by the
nearest `.env` from the working directory up and the process environment.
Set `PYTHON_DOTENV_DISABLED=1` to skip reading `.env`. Reading local files
needs no SEC contact.

## Download one quarter

```python
import dera_pq as dp

print(dp.dera_cache_dir())
zip_path = dp.download_dera_file("2024q1.zip")
paths = dp.update_dera_file("2024q1.zip")
print(dp.dera_file_metadata(paths["sub"]))
```

`download_dera_file()` returns a ZIP path. It also accepts notes filenames
such as `2025_10_notes.zip`. The update above checks the remote revision,
reuses the cached ZIP if current, and converts all four tables. A newer
Last-Modified date on the GET takes precedence over the discovery HEAD.

* `cached_dera()` and `cached_dera("dera_notes")` list local ZIPs offline.
  Missing sidecar records leave revision dates unknown.
* `available_dera()` and `available_dera_notes()` read the SEC listings
  and request the headers of each ZIP. They return Polars frames with
  `file`, `last_modified` and `last_modified_utc`. Use the exact listed
  filenames, including any SEC suffixes.
* `update_dera(data_dir="./example-data")` checks all standard quarters.
  It downloads and converts missing or revised quarters and returns a
  frame of updates. The first run can download several gigabytes.
  `force=True` reconverts current quarters while still using the ZIP cache.
* `update_dera_notes()` checks all notes periods and all eight tables.
  It calls `update_dera(dataset="dera_notes")`. Use
  `update_dera_notes(tables="num_notes")` for just one table.
  After a successful listing update, Python moves the selected tables for
  periods the SEC has retired to `dera_notes/archive/` and reports each
  period. Pass `archive_orphans=False` to keep them in place. Specifying
  `files` always leaves other periods alone.
* Requests are sequential and paced. By default, each request allows
  ten attempts with jittered exponential backoff and support for
  `Retry-After`. HTTP 403 and 404 stop immediately. Use `max_tries=` to
  change the limit and `quiet=True` to suppress progress.

## Reuse downloaded ZIPs

By default the download and update functions check the SEC revision.
To reuse a complete ZIP already in the cache, set `check_revision=False`.

```python
path = dp.download_dera_file("2024q1.zip", check_revision=False)
dp.update_dera(files=["2024q1.zip"], tables=["sub"], check_revision=False)
```

This also works with `update_dera_file()`. A cache hit checks the ZIP
directory for the expected members and skips the remote revision check.
It can therefore reuse an older revision. The recorded date comes from
the matching `.zip.dcf` file. An unknown date forces reconversion on
incremental updates. A miss follows the usual download rules. New downloads
still undergo full integrity checks.

With explicit filenames and usable ZIPs, no SEC credentials are needed.
Omitting `files` in `update_dera()` still requests the SEC listing.
For an entirely offline workflow that fails on a missing file, use
`scan_dera_zip()` or `convert_dera_file()`.

## Choose files and tables

Limit an update to exact SEC filenames. For example, keep all four statement
tables and three of the eight notes tables for one quarter.

```python
dp.update_dera(files=["2024q1.zip"])
tables = ["num_notes", "dim_notes", "txt_notes"]
dp.update_dera(files=["2024q1_notes.zip"], tables=tables)
print(dp.local_dera_periods("dera_notes", tables=tables))
```

Use separate calls for statements and notes. With `files=` the updater skips
the SEC listing and checks only the named ZIPs. Each download is a complete
ZIP. All rows and columns of the selected tables go into Parquet. A later
update can add missing tables without rewriting current ones. Omitting
`tables` selects all tables in each ZIP. No update deletes unselected files.

By default, `update_dera_file()` and `convert_dera_file()` reconvert the
selected tables. To fill gaps in a local repository, use `skip_existing=True`.

```python
paths = dp.update_dera_file(
    "2024q1_notes.zip",
    tables=["sub_notes", "num_notes"],
    skip_existing=True,
    source="sec",
    check_revision=False,
)
```

This returns both paths. If both Parquet footers are readable, it skips
the ZIP and the SEC entirely. Otherwise, it builds only the missing or
unreadable tables. Here `check_revision=False` lets it reuse a cached ZIP
offline, and `source="sec"` fetches only the required members on a cache
miss. Use `update_dera()` to check for newer revisions.

## Read a ZIP directly into Polars

Pass an SEC filename in the ZIP cache or a path to an existing local ZIP.
A file with that name in the current directory takes priority. Both readers
work offline, leave the ZIP in place and skip the Parquet write.

```python
import polars as pl

all_filings = dp.read_dera_zip("2024q1.zip", table="sub")

with dp.scan_dera_zip("2024q1.zip", table="sub", streaming=True) as sub:
    ten_k = sub.filter(pl.col("form") == "10-K").collect(engine="streaming")

with dp.scan_dera_zip("2024q1.zip", tables=["sub", "num"]) as tables:
    filings = tables["sub"].filter(pl.col("form") == "10-K")
    facts = (
        tables["num"]
        .join(filings.select("adsh"), on="adsh", how="semi")
        .select("adsh", "tag", "value")
        .collect(engine="streaming")
    )
```

Use `table="sub"` for one frame or `tables=["sub", "num"]` for a
dictionary of frames keyed by name. `read_dera_zip()` collects each
table into memory. With `scan_dera_zip()`, collect the lazy queries inside
the `with` block. Omitting both arguments includes all tables.

With `streaming=True`, each query reads the ZIP member in batches without
writing it to disk. A small `head()` can stop early. A filter may still need
to decompress the entire member. The final `collect()` result must fit in
memory.

Filter early and select just the columns you need. For example, a
`num_notes` query that filters on `tag`, `adsh` or `qtrs` can skip date
and amount conversions for discarded rows. The reader still checks the
structure of each block it reads. Both this reader and `scan_dera_sec()`
use Polars to parse decompressed blocks. For irregular rows or ambiguous
quotes, they retry just the affected block with Arrow. This needs no
additional ZIP read or HTTP request.

The optional Rust helper counts fields on each line without copying
the block. If the helper is unavailable or a quoted tab makes the
count ambiguous, the reader checks a temporary final field instead.
Both paths check every record, including fields omitted by the query.

For a large extract, use `sink_parquet()` inside the `with` block. For
example, you can save facts reported at a point in time without collecting
the full result in memory.

```python
with dp.scan_dera_zip("2024q1.zip", table="num", streaming=True) as num:
    (
        num.filter(pl.col("qtrs") == 0)
        .select("adsh", "ddate", "tag", "value", "uom")
        .sink_parquet("instant_facts.parquet")
    )
```

Keep the extract outside `DATA_DIR/dera` and `DATA_DIR/dera_notes`.
Use `convert_dera_file()` or `update_dera()` for complete tables with
SEC revisions and parsing diagnostics.

Both local ZIP and direct SEC streams check field counts, compare parsed
rows with physical lines, flag unmatched quotes in numeric notes and
verify the column names and types of each batch. These checks apply to
every block read. A short `head()` may leave later records unread.

By default, the reader extracts selected members to temporary files once
and removes them on exit. This allows reuse across queries and repairs
for irregular records. Set `TMPDIR` to a disk with enough space.

If you need the exact wording of notes, use the converted Parquet table.
On a malformed member the converter can reread the entire table with
literal quotes. A one-pass scan repairs individual fields and can remove
quotes around a word at the start of a footnote.

## Read directly from the SEC in Python

For a one-off query, request only the compressed ZIP member you need.
The following example asks for the directory and `sub.txt`. Filtering
and selecting columns happen locally. Collect the query inside the block.

```python
import dera_pq as dp
import polars as pl

with dp.scan_dera_sec("2024q1.zip", table="sub", cache=True) as sub:
    filings = (
        sub.filter(pl.col("form") == "10-K")
        .select("adsh", "cik", "filed")
        .collect()
    )
```

With `cache=True` the reader first compares the cached ZIP’s size and
directory bytes with the live SEC version. The directory includes a CRC
for every member. A match allows the reader to open the local ZIP even
without a metadata sidecar. A missing or different ZIP stays untouched.
The default `scan_dera_sec()` bypasses the cache. Every new scan can
transfer the member again. Only a complete read verifies its CRC.

To work offline, replace the first line of the block with
`with dp.scan_dera_zip("2024q1.zip", table="sub", streaming=True) as sub:`.
Both readers stream the same batches and repair stray opening quotes in
notes and extra tabs in the text field.

## Keep one table current

To maintain a complete table, use the updater. This example checks the
revision of a single notes ZIP and writes only the numeric notes.

```python
updates = dp.update_dera(
    files="2024q1_notes.zip", tables="num_notes", source="sec"
)
path = dp.dera_data_dir() / "dera_notes" / "num_notes_2024q1.parquet"
metadata = dp.dera_file_metadata(path)
print(metadata["last_modified_utc"])
```

`last_modified_utc` is the SEC ZIP revision. If a table’s source and
revision agree, `update_dera()` skips it. A second run on unchanged
files returns an empty frame. To rebuild after a parser fix, use `force=True`.
Keep filtered Polars exports outside the repository.

| Python update option | How the updater gets a changed table |
|:--|:--|
| `source="zip"` (default) | Download and cache the full ZIP or reuse a current copy. |
| `source="sec"` | Read a matching cached ZIP or request individual members. |
| `source="sec", cache=False` | Always request the required members from the SEC. |

Omit `files` to check every period in the appropriate SEC listing.
For example, `dp.update_dera(tables="num_notes", source="sec")`
covers the full notes history and can transfer many gigabytes.
The CLI (`dera-pq update --help`) also supports single-file updates and dry runs.

## Use the command line

```sh
dera-pq guide
dera-pq doctor --json
dera-pq check 2024q1 --table sub --json
dera-pq update 2024q1_notes.zip --table num_notes --source sec --dry-run
```

Use `python -m dera_pq` for the same commands in an installed environment.

## Read local tables

```python
import dera_pq as dp

forms = dp.load_dera("sub", "2024q1").group_by("form").len().collect()
notes = dp.load_dera("sub_notes")
```

Use `dp.local_dera_periods()` for statements or
`dp.local_dera_periods("dera_notes")` for notes. Both list local Parquet
periods, missing or unreadable tables and the recorded SEC revision.
`sub` and `sub_notes` contain filing records for their respective DERA data sets.

`load_dera()` returns a Polars LazyFrame. Omit the period to scan all local
periods, excluding archived files. If a quarter overlaps a month the
reader warns and prefers the quarter. Request the monthly file explicitly
with a period such as `"2025_10"`.

## Share a ZIP cache with R

The root defaults to `RAW_DATA_DIR` or, if unset,
`tools::R_user_dir("dera.pq", "cache")`. Both languages append `dera` or
`dera_notes`. You can also specify the same exact directory in each call.

```python
dp.download_dera_file("2024q1.zip", cache="./zips", archive=True)
```

```r
dera.pq::update_dera_file("2024q1.zip", data_dir = "./example-data",
                          cache = "./zips", archive = TRUE)
```

A custom cache directory contains the ZIP itself. Neither language
appends a dataset subdirectory to an explicit path. Both use the same
`.lock`, `.zip.dcf`, `.zip.part` and `.zip.part.dcf` files. Either can
resume a partial transfer with a matching strong ETag or Last-Modified
validator. Unsafe ranges restart from byte zero. A replacement must
contain the expected tables and pass CRC checks.

By default a successful update replaces the previous ZIP in place.
With `archive=True`, the previous ZIP and its DCF, if present, are
copied into `archive/<UTC timestamp>-<unique id>/` before replacement.
The SEC basename stays unchanged. Cache hits and failed downloads create
no ZIP snapshots. A ZIP without a DCF may need replacement when the SEC
reports a revision. Enable archiving to retain such local originals.

With `cache=False`, update functions clean up their temporary ZIPs on
exit. A download-only call returns a temporary ZIP for the caller to
remove along with its private directory. Neither operation uses the
shared cache in this mode.

## Keep earlier Parquet files

Pass `archive=True` to `convert_dera_file()`, `update_dera_file()` or
`update_dera()` to save the tables you replace. For example, to rebuild
after a parser fix while preserving the previous version, run

```python
dp.update_dera(
    files="2014q1_notes.zip", tables="num_notes", source="sec",
    force=True, archive=True,
)
```

The old file’s `last_modified_utc` identifies the SEC ZIP revision.
For example, `dera_notes/archive/num_notes_2014q1_20201222T201852Z.parquet`
comes from the ZIP last modified on 22 December 2020 at 20:18:52 UTC.
A missing revision gives the suffix `unknown_modified`. Identical bytes
reuse an existing archive. A different build of the same revision goes in
a separate subdirectory.
The CLI equivalent is `--archive` on `convert` or `update`.

## Convert a local ZIP offline

Local conversion requires no SEC credentials, network or installation of R.

```python
import dera_pq as dp
import polars as pl

paths = dp.convert_dera_file("2024q1.zip", data_dir="./example-data")
print(dp.dera_file_metadata(paths["sub"]))
facts = pl.scan_parquet(paths["num"])
```

Use the original SEC filename, such as `2024q1.zip`, `2024q1_notes.zip` or
`2025_10_notes.zip`. The result maps each selected table to a path such
as `example-data/dera/num_2024q1.parquet`.
The root defaults to `DATA_DIR`, then the current directory. Pass it
explicitly for experiments. The selected outputs are staged together
and then renamed individually. Avoid concurrent writers for one period.

* Supply the original HTTP date with `last_modified=` if known. By
  default a matching R cache sidecar (`2024q1.zip.dcf`) supplies it.
  Without either source, both revision fields are empty. R will
  request an update. Filesystem modification times are never substituted.
* The default `strategy="auto"` uses the same checked Polars parser as
  streaming ZIP and SEC queries. It writes batches with `sink_parquet()`.
  When a table needs repairs, the converter rereads that member with
  full diagnostics. An unmatched quote in notes can require reading the
  whole member again with literal quotes, including earlier batches.
  A direct SEC read can therefore transfer a member more than once.
  Check `dera_parse_repairs` and `dera_parse_problem_count` in the footer.
* To start with the previous converter, choose `strategy="memory"` to
  buffer a statement member or `strategy="tempfile"` to extract it to disk.
  Set `TMPDIR` to choose the scratch disk. Both alternatives use the same
  batched PyArrow writer for notes.
* The [statement](https://github.com/iangow/dera_pq/blob/main/python/src/dera_pq/schema.json) and
  [notes](https://github.com/iangow/dera_pq/blob/main/python/src/dera_pq/notes_schema.json) schemas use the positional type codes
  from `R/config.R`. The integration test checks them against R. Both
  parsers keep identifiers as strings, map empty fields and `NA` to nulls,
  and interpret `accepted` in `America/New_York`. Unexpected headers
  stop conversion. Bad typed fields and ragged rows produce warnings
  and parse counts in the footer. Invalid dates become nulls after typing.

## Development

Run `uv run --locked pytest` in this directory. The cross-language tests
use `Rscript`, the R dependencies in `../DESCRIPTION` and `jsonlite`.
The HTTP tests use a local server. R integration checks skip when
`Rscript` is unavailable. The [joint documentation build](https://github.com/iangow/dera_pq/blob/main/scripts/README.md)
uses the separate `docs` group in its own virtual environment.
