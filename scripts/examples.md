<!-- Executed 2026-12-31 UTC -->

## python download_dera_file

Download the ZIP or reuse a current copy. The second call skips the
revision request. Check that the file's modification time stayed the same.

``` python
import dera_pq as dp

path = dp.download_dera_file("2024q1.zip", quiet=True)
print(path.name, path.stat().st_size, "bytes")
```

```
2024q1.zip 124336804 bytes
```

``` python
stamp = path.stat().st_mtime_ns
again = dp.download_dera_file("2024q1.zip", check_revision=False)
print(again == path and again.stat().st_mtime_ns == stamp)
```

```
True
```

## r update_dera_file

Python has already downloaded this ZIP. R checks the revision, reuses the
shared copy and reports the Parquet files it wrote.

``` r
library(dera.pq)

out <- update_dera_file("2024q1.zip", quiet = TRUE)
basename(out$parquet_file)
```

```
[1] "sub_2024q1.parquet" "tag_2024q1.parquet" "num_2024q1.parquet"
[4] "pre_2024q1.parquet"
```

## r update_dera_notes_file

Download or reuse a single quarter of notes and count the
rows in each table using only the Parquet footers.

``` r
library(dera.pq)

notes <- update_dera_notes_file("2024q1_notes.zip", quiet = TRUE)
rows <- function(path) arrow::ParquetFileReader$create(path)$num_rows
data.frame(table = notes$table, rows = vapply(
  notes$parquet_file, rows, numeric(1), USE.NAMES = FALSE
))
```

```
      table    rows
1 sub_notes   24364
2 tag_notes 1012939
3 dim_notes  703169
4 num_notes 9101360
5 txt_notes 1443193
6 ren_notes  519609
7 pre_notes 6279813
8 cal_notes  878377
```

## r cached_dera

Which statement and notes ZIPs can we reuse? Look for the SEC revision
next to each file in the shared cache.

``` r
library(dera.pq)

zips <- rbind(cached_dera(), cached_dera("dera_notes"))
as.data.frame(zips[c("file", "size_bytes", "last_modified_utc")])
```

```
              file size_bytes    last_modified_utc
1       2024q1.zip  124336804 2024-12-27T20:03:19Z
2 2024q1_notes.zip  619443584 2025-07-03T19:24:14Z
```

## python cached_dera

Inspect the shared cache after processing statements in Python and notes in R.
Reading these filenames and revision records makes no SEC requests.

``` python
import dera_pq as dp

for dataset in ["dera", "dera_notes"]:
    files = dp.cached_dera(dataset)
    print(files.select("file", "size_bytes", "last_modified_utc").row(0))
```

```
('2024q1.zip', 124336804, '2024-12-27T20:03:19Z')
('2024q1_notes.zip', 619443584, '2025-07-03T19:24:14Z')
```

## r local_dera_periods

Check that both sets of tables are complete after converting one quarter.

``` r
library(dera.pq)

periods <- rbind(local_dera_periods(), local_dera_periods("dera_notes"))
as.data.frame(periods[c("file", "n_tables", "complete")])
```

```
              file n_tables complete
1       2024q1.zip        4     TRUE
2 2024q1_notes.zip        8     TRUE
```

## r dera_file_metadata

Find the source ZIP, the member inside it and the revision of the ZIP
used to write the filing records.

``` r
library(dera.pq)

file <- file.path(dera_data_dir(), "dera", "sub_2024q1.parquet")
meta <- dera_file_metadata(file)
cat(meta$dera_source_file, meta$dera_source_inner_file,
    meta$last_modified_utc, "\n")
```

```
2024q1.zip sub.txt 2024-12-27T20:03:19Z
```

## r load_dera

Compare original and amended annual and quarterly reports in the first
quarter of 2024. Each form has a separate code.

``` r
library(dera.pq)
library(dplyr)

forms <- load_dera("sub", "2024q1") |>
  filter(form %in% c("10-K", "10-K/A", "10-Q", "10-Q/A")) |>
  count(form) |>
  arrange(form) |>
  collect()
as.data.frame(forms)
```

```
    form    n
1   10-K 3974
2 10-K/A   63
3   10-Q 1044
4 10-Q/A   81
```

## python read_dera_zip scan_dera_zip scan_dera_sec

How many filings are 10-Qs? Compare an eager read of a cached ZIP, a
streaming query of the same file and a direct request for the SEC member.
An exact match excludes amendments.

``` python
import dera_pq as dp
import polars as pl

quarterly = pl.col("form") == "10-Q"
records = dp.read_dera_zip("2024q1.zip", table="sub")
print(records.filter(quarterly).height)
```

```
1044
```

``` python
with dp.scan_dera_zip("2024q1.zip", table="sub", streaming=True) as sub:
    local = sub.filter(quarterly).collect()
    print(local.height)
```

```
1044
```

``` python
with dp.scan_dera_sec("2024q1.zip", table="sub") as sub:
    remote = sub.filter(quarterly).collect()
    print(remote.height)
```

```
1044
```

## python load_dera

Compare annual and quarterly reports with their amendments. Collect only
the four grouped counts.

``` python
import dera_pq as dp
import polars as pl

forms = (
    dp.load_dera("sub", "2024q1")
    .filter(pl.col("form").is_in(["10-K", "10-K/A", "10-Q", "10-Q/A"]))
    .group_by("form")
    .len()
    .sort("form")
    .collect()
)
for form, count in forms.rows():
    print(form, count)
```

```
10-K 3974
10-K/A 63
10-Q 1044
10-Q/A 81
```

## python dera_file_metadata

Read the source details embedded in the local filing records.

``` python
import dera_pq as dp

file = dp.dera_data_dir() / "dera" / "sub_2024q1.parquet"
meta = dp.dera_file_metadata(file)
print(meta["dera_source_file"], meta["dera_source_inner_file"],
      meta["last_modified_utc"])
```

```
2024q1.zip sub.txt 2024-12-27T20:03:19Z
```

## python convert_dera_file check_dera local_dera_periods

Build a temporary repository containing only the filing records. The full
quarter is incomplete, but the requested table is ready.

``` python
from tempfile import TemporaryDirectory
import dera_pq as dp

zip_path = dp.dera_cache_dir() / "2024q1.zip"
with TemporaryDirectory() as data:
    paths = dp.convert_dera_file(zip_path, data_dir=data, tables="sub")
    inventory = dp.local_dera_periods(data_dir=data)
    print(inventory.select("period", "n_tables", "missing_tables").row(0))
    status = dp.check_dera("2024q1", data_dir=data, tables="sub")
    print(status["complete"])
```

```
('2024q1', 1, 'tag, num, pre')
True
```

## python update_dera_file

Reuse the notes ZIP from R to convert just the filing records.
The temporary output directory is removed at the end of the block.

``` python
from tempfile import TemporaryDirectory
import dera_pq as dp

with TemporaryDirectory() as data:
    paths = dp.update_dera_file(
        "2024q1_notes.zip", data_dir=data, tables="sub_notes",
        check_revision=False,
    )
    print(paths["sub_notes"].name)
```

```
sub_notes_2024q1.parquet
```

## python update_dera update_dera_notes

Start with no Parquet files. Request one table from each cached ZIP,
then repeat. Each row in the result represents an archive that needed work.

``` python
from tempfile import TemporaryDirectory
import dera_pq as dp

with TemporaryDirectory() as data:
    print("Run  Statements  Notes")
    for run in (1, 2):
        statements = dp.update_dera(
            files="2024q1.zip", tables="sub", data_dir=data,
            check_revision=False,
        )
        notes = dp.update_dera_notes(
            files="2024q1_notes.zip", tables="sub_notes", data_dir=data,
            check_revision=False,
        )
        print(f"{run:3}  {statements.height:10}  {notes.height:5}")
```

```
Run  Statements  Notes
  1           1      1
  2           0      0
```

## r available_dera available_dera_notes available_dera_files

The example limits each SEC listing to its 2024 Q1 link before requesting
revision dates. In normal use these functions check every listed archive.

``` r
library(dera.pq)

statements <- available_dera()
notes <- available_dera_notes()
stopifnot(identical(notes, available_dera_files("dera_notes")))
as.data.frame(rbind(statements, notes)[c("file", "last_modified_utc")])
```

```
              file    last_modified_utc
1       2024q1.zip 2024-12-27T20:03:19Z
2 2024q1_notes.zip 2025-07-03T19:24:14Z
```

## r update_dera update_dera_notes

**These calls normally check all periods and can download many ZIPs.**
This example uses a temporary repository and limits each SEC listing
to 2024 Q1. All 12 tables are already current. How many ZIPs need work?

``` r
library(dera.pq)

changed <- update_dera(quiet = TRUE)
changed_notes <- update_dera_notes(archive_orphans = FALSE, quiet = TRUE)
c(statements = nrow(changed), notes = nrow(changed_notes))
```

```
statements      notes
         0          0
```

## python available_dera available_dera_notes available_dera_files

The example limits each SEC listing to its 2024 Q1 link before requesting
revision dates. In normal use these functions check every listed archive.

``` python
import dera_pq as dp

statements = dp.available_dera()
notes = dp.available_dera_notes()
assert notes.equals(dp.available_dera_files("dera_notes"))
for listing in (statements, notes):
    print(listing.select("file", "last_modified_utc").row(0))
```

```
('2024q1.zip', '2024-12-27T20:03:19Z')
('2024q1_notes.zip', '2025-07-03T19:24:14Z')
```

## r dera_data_dir dera_cache_dir

Check the folder names without disclosing the full paths. This run uses
a temporary Parquet root named `tables` and separate ZIP directories.

``` r
library(dera.pq)

basename(dera_data_dir())
```

```
[1] "tables"
```

``` r
basename(dera_cache_dir())
```

```
[1] "dera"
```

``` r
basename(dera_cache_dir("dera_notes"))
```

```
[1] "dera_notes"
```

## r dera_user_agent dera_set_user_agent

Validate the configured contact for this session without displaying it
or saving it to a file.

``` r
library(dera.pq)

contact <- dera_user_agent(prompt = FALSE)
dera_set_user_agent(contact, save = FALSE)
identical(dera_user_agent(), contact)
```

```
[1] TRUE
```

## python configure reset_config doctor dera_user_agent dera_data_dir dera_cache_dir

Use a temporary project for this session and check the settings without
printing the contact address or absolute paths. Resetting the configuration
restores the previous data directory.

``` python
from pathlib import Path
from tempfile import TemporaryDirectory
import dera_pq as dp

original = dp.dera_data_dir()
with TemporaryDirectory() as project:
    root = Path(project)
    dp.configure(data_dir=root / "tables", raw_data_dir=root / "raw",
                 user_agent=dp.dera_user_agent())
    try:
        print(dp.dera_data_dir().name, dp.dera_cache_dir().name)
        print(dp.doctor()["user_agent_configured"])
    finally:
        dp.reset_config()
```

```
tables dera
True
```

``` python
print(dp.dera_data_dir() == original)
```

```
True
```
