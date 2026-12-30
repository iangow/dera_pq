# Converting complete SEC financial statement archives

## Automatic conversion

The current default, `strategy="auto"`, writes checked batches with Polars
`sink_parquet()`. If a batch needs repair, the converter rereads that ZIP
member with the previous diagnostic reader. The table compares the default
with `strategy="memory"`, which uses the diagnostic reader from the start.
Both strategies use the same input block sizes for notes.

These are medians of three local conversions per method and table in
separate Python processes with four Polars threads. Each run starts from
a cached ZIP and ends with the completed Parquet file. Times exclude
network transfers, interpreter startup and the subsequent comparison.
Memory is peak resident memory for the process.

| Table | Period | Rows | Auto (s) | Diagnostic (s) | Auto (MiB) | Diagnostic (MiB) |
|:--|:--|--:|--:|--:|--:|--:|
| `num` | 2024 Q1 | 3,428,694 | 1.04 | 2.15 | 384 | 3,611 |
| `num_notes` | 2024 Q1 | 9,101,360 | 4.57 | 6.98 | 712 | 637 |
| `txt_notes` | 2024 Q1 | 1,443,193 | 1.20 | 3.63 | 918 | 1,035 |
| `num_notes` | 2014 Q1 | 8,045,718 | 6.92 | 7.73 | 767 | 675 |

The 2014 Q1 run retried the member after encountering a malformed quote
on line 3,436,604. Both strategies produced byte-identical files and
preserved the 20 footnotes whose quotation marks differed in an earlier
one-pass experiment.

We compared every value, row order, Arrow types and metadata across the
four statements and eight notes tables for 2024 Q1, the 2014 Q1 numeric
notes and the 2015 Q1 text notes. All 14 comparisons matched. Neither
strategy changed the existing repository during the tests.

To time a selected table on macOS, run this in a fresh process from
`python/` with `POLARS_MAX_THREADS=4` and `RAW_DATA_DIR` set to the ZIP root. Repeat
with `strategy="memory"` for the diagnostic reader.

```python
import resource
from tempfile import TemporaryDirectory
from time import perf_counter

import dera_pq as dp

path = dp.dera_cache_dir("dera_notes") / "2014q1_notes.zip"
with TemporaryDirectory() as out:
    start = perf_counter()
    files = dp.convert_dera_file(
        path, out, tables="num_notes", strategy="auto"
    )
    print(perf_counter() - start, "seconds")
    print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, "MiB")
    print(dp.dera_file_metadata(files["num_notes"])["dera_parse_repairs"])
```

## Input block size for notes

Python uses 8 MiB blocks for `num_notes`, `pre_notes`, `tag_notes`,
`dim_notes`, `cal_notes` and `ren_notes`. It uses 16 MiB for `txt_notes`
and `sub_notes`. These settings apply to local ZIP and direct SEC
conversions, including diagnostic retries.

We varied the size of the input blocks Arrow reads from the ZIP member
and kept the Polars Parquet row group size fixed for each table. The
figures are medians of three `strategy="auto"` conversions per setting
for 2024 Q1. Each time is in seconds and peak resident memory is in MiB.

| Table | Rows | Time, 16 MiB | Time, 8 MiB | Peak, 16 MiB | Peak, 8 MiB |
|:--|--:|--:|--:|--:|--:|
| `num_notes` | 9,101,360 | 4.43 | 4.56 | 1,165 | 707 |
| `pre_notes` | 6,279,813 | 1.61 | 1.65 | 1,148 | 686 |
| `tag_notes` | 1,012,939 | 0.38 | 0.37 | 768 | 627 |
| `dim_notes` | 703,169 | 0.19 | 0.18 | 497 | 384 |
| `cal_notes` | 878,377 | 0.24 | 0.23 | 533 | 445 |
| `ren_notes` | 519,609 | 0.24 | 0.24 | 638 | 518 |
| `sub_notes` | 24,364 | 0.08 | 0.08 | 202 | 203 |
| `txt_notes` | 1,443,193 | 1.01 | 1.46 | 773 | 864 |

All eight 2024 Q1 outputs were byte-identical across block sizes.
Smaller blocks cut peak memory by about 40% for `num_notes` and
`pre_notes`. For `txt_notes`, 16 MiB was faster and used less memory in
2024 Q1, 2025 Q1 and March 2026. The `sub_notes` member fit in a single
block at either size in all three periods.

The 2015 Q1 `txt_notes` member required quote and tab repairs. In a single
comparison, 8 MiB used 651 MiB of peak memory and 16 MiB used 1,008 MiB.
Both took about six seconds and produced the same values and diagnostics.

If a record crosses two 8 MiB block boundaries, the reader retries
that member with 16 MiB blocks.

The diagnostic writer produces a Parquet row group per input batch for
numeric notes. For the repaired 2014 Q1 `num_notes` table, switching from
16 MiB to 8 MiB increased the file size from 109 to 113 MiB. All values,
row order, types and metadata matched, including the repair diagnostics.

## Earlier full-quarter comparison

The original six-quarter benchmark below predates `strategy="auto"`.
It compares two Python strategies that remain available with the R
reader. For 2024 Q1, `strategy="memory"` converted all four tables in
2.797 seconds, versus 3.129 seconds using a temporary file and 5.864
seconds in R. The temporary-file alternative reduced peak memory by
624–1,074 MiB on the five larger quarters.

The first table reports compressed inputs, the sum of the four uncompressed
members and Parquet output sizes in MiB. Both Python methods produced the
same outputs. The time ratio divides the median R time by the median
in-memory time.

The second table reports medians over three runs with elapsed min–max in
parentheses. Times are seconds, peak RSS and temporary disk use are MiB,
and throughput is millions of rows per second. R's parse column includes
decompression and readr's temporary file. Python's extract column includes
decompression, counting tabs and, where applicable, writing the temporary
file. Parse includes conversion and diagnostics. Write includes Arrow
conversion and the Parquet writer. Phase medians need not add to the median
total.

| Quarter | Rows | ZIP | TSV | R output | Python output | R / memory time |
|---|---:|---:|---:|---:|---:|---:|
| 2009q3 | 183,863 | 3.4 | 21.3 | 2.8 | 2.8 | 2.35× |
| 2019q1 | 3,794,432 | 91.5 | 490.1 | 103.9 | 103.9 | 2.33× |
| 2022q2 | 4,058,781 | 92.6 | 503.7 | 109.2 | 108.9 | 2.26× |
| 2024q1 | 4,247,406 | 118.6 | 569.2 | 138.9 | 138.1 | 2.10× |
| 2025q1 | 4,506,215 | 121.8 | 614.3 | 145.8 | 145.5 | 2.26× |
| 2025q3 | 4,536,293 | 121.9 | 620.5 | 143.0 | 142.1 | 2.03× |

| Quarter | Method | Elapsed (range) | CPU | Peak RSS | Scratch | M rows/s | Extract | Parse | Write |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2009q3 | R | 0.299 (0.298–0.300) | 0.321 | 273.4 | 13.3 | 0.61 | — | 0.174 | 0.121 |
| 2009q3 | tempfile | 0.159 (0.158–0.167) | 0.195 | 248.9 | 13.3 | 1.16 | 0.047 | 0.042 | 0.066 |
| 2009q3 | memory | 0.127 (0.127–0.129) | 0.189 | 251.3 | 0.0 | 1.45 | 0.025 | 0.034 | 0.067 |
| 2019q1 | R | 5.233 (5.095–5.238) | 5.976 | 2,032.1 | 397.4 | 0.73 | — | 3.028 | 2.161 |
| 2019q1 | tempfile | 2.677 (2.677–2.876) | 3.645 | 2,328.2 | 397.4 | 1.42 | 1.051 | 0.530 | 1.089 |
| 2019q1 | memory | 2.250 (2.226–2.326) | 3.538 | 3,133.5 | 0.0 | 1.69 | 0.649 | 0.501 | 1.090 |
| 2022q2 | R | 5.307 (5.133–5.340) | 6.123 | 1,908.1 | 376.0 | 0.76 | — | 3.084 | 2.220 |
| 2022q2 | tempfile | 2.747 (2.716–2.750) | 3.735 | 2,279.9 | 376.0 | 1.48 | 1.076 | 0.527 | 1.121 |
| 2022q2 | memory | 2.353 (2.284–2.540) | 3.744 | 2,961.6 | 0.0 | 1.72 | 0.649 | 0.520 | 1.168 |
| 2024q1 | R | 5.864 (5.854–5.936) | 6.791 | 2,105.8 | 464.2 | 0.72 | — | 3.415 | 2.486 |
| 2024q1 | tempfile | 3.129 (3.123–3.160) | 4.185 | 2,651.5 | 464.2 | 1.36 | 1.253 | 0.586 | 1.278 |
| 2024q1 | memory | 2.797 (2.730–2.817) | 4.289 | 3,404.2 | 0.0 | 1.52 | 0.780 | 0.593 | 1.404 |
| 2025q1 | R | 6.253 (6.139–6.281) | 7.224 | 2,232.2 | 505.6 | 0.72 | — | 3.619 | 2.631 |
| 2025q1 | tempfile | 3.312 (3.309–3.317) | 4.424 | 2,900.8 | 505.6 | 1.36 | 1.332 | 0.615 | 1.342 |
| 2025q1 | memory | 2.771 (2.760–2.933) | 4.310 | 3,974.8 | 0.0 | 1.63 | 0.805 | 0.595 | 1.378 |
| 2025q3 | R | 6.181 (6.117–6.185) | 7.161 | 2,230.9 | 517.1 | 0.73 | — | 3.633 | 2.545 |
| 2025q3 | tempfile | 3.339 (3.302–3.360) | 4.505 | 2,964.0 | 517.1 | 1.36 | 1.347 | 0.627 | 1.339 |
| 2025q3 | memory | 3.039 (2.809–3.180) | 4.650 | 3,587.7 | 0.0 | 1.49 | 0.852 | 0.614 | 1.519 |

### Correctness

Each Python method matched the R conversion on 24 tables, totaling
21,326,990 rows and 213,694,271 cells per method. Comparisons covered
ordered columns, Arrow and Polars types, row counts, per-column null
counts and every value in its original position, including duplicates.
All 17,053,689 positions in `num.value` matched without a floating-point
tolerance. No benchmark archive reported parsing problems.

| Check | Result |
|---|---|
| R Arrow, Polars and DuckDB full reads | All 72 files passed |
| Schema metadata, source, revision, parsing and time zone | Matched for both Python methods |
| R update decision on unchanged and changed revisions | Skipped unchanged and selected changed |
| Output stability within a method | SHA-256 matched across all three repetitions |
| Standalone wheel | Reproduced both Python methods on all six archives |

The checks compare schema metadata, excluding any R-only serialized object
under `r`. Different physical Parquet encodings and file sizes are allowed.
The R reader checks the New York time zone and uses its own
`local_source_metadata()` and `files_to_update()`. DuckDB hashes the full
row to exercise all columns. Polars performs the ordered value comparison.

The SEC's header-only 2009q1 ZIP passed a separate check using the actual
R cache writer. Its DCF sidecar wraps the source URL onto a continuation
line. Python read the revision and R recognized all four empty outputs.

The automated fixtures include quoted and unquoted tabs, escaped and unterminated
quotes, short rows, invalid typed fields, duplicates, empty strings,
`NA`, nonfinite doubles, fractional seconds and summer/winter timestamps.
An extreme-exponent test found that readr 2.2.0 limits the exponent after
removing the decimal point. For example, it reads `1e309` as `1e307`
and `1.23e-321` as `1.23e-305`. The unadjusted Polars cast yielded
infinity and approximately `1.23e-321`, respectively. Python now matches
the R results and treats `Infinity` as a parsing problem while retaining
`Inf`. This change left every real archive's output unchanged. The
reported measurements include the compatibility check.

The checks establish parity for these inputs. New SEC layouts and other
malformed text may require additional fixtures.

### Method and limitations

* Apple M4 Pro, 14 CPU cores, 24 GiB RAM, macOS 27.4 arm64. ZIPs,
  temporary files and output were on the same external OWC3 volume.
  Python 3.13.11, Polars 2.2.0, PyArrow 27.0.0, DuckDB 2.0.1,
  R 4.6.1, readr 2.2.0 and R Arrow 25.0.1.
* Each archive ran in three randomized, rotated orders, one process at
  a time, with four threads configured for Polars, readr and Arrow.
  The driver read and hashed the input immediately before each run.
  These are **warm-cache measurements**. Three repetitions give a
  descriptive range. They do not estimate cold-start latency.
* Timers cover local conversion after imports and metadata setup,
  excluding interpreter startup, HTTP, hashing and validation. CPU is
  user plus system time. Peak RSS comes from the OS via `wait4` and
  includes startup. Scratch use is the maximum logical file size sum
  sampled every 10 ms under an isolated temporary directory. Short-lived
  files can escape sampling. Output sizes are separate and include the
  Python files staged for replacement.
* The R baseline uses the repository's `read_zip_table()` and
  `write_table_parquet()` on local ZIPs. Both Python paths use
  `scan_csv()` with an explicit string schema, then typed Polars
  expressions. All paths process all four members, use Snappy, Parquet
  2.4, dictionary encoding and statistics, with row groups of up to
  1,048,576 rows on these files.
* On 2024q1, passing `ZipFile.open()` directly to `scan_csv()` consumed
  all 486,746,093 bytes of `num.txt` before `collect()`. The other three
  members behaved identically. Collection succeeded after closing each
  stream. This version buffers the input, so the benchmark uses explicit
  buffering for the no-intermediate-file case. No crash occurred. These
  results do not establish the behavior of streaming notes conversion.
* The [Tidy Finance converter](https://github.com/tidy-finance/blog/blob/sec-financial-statements/posts/sec-financial-statements/prepare_sec_financials.py)
  informed the temporary-file approach. Its 10-K sample, tag selection
  and accounting transformations answer a different question. The earlier
  one-second filtered extraction is excluded from these comparisons.

### Reproduction

Run from `python/` with the R package dependencies and `jsonlite` installed.
The example assumes a POSIX system with `wait4`, local ZIPs under
`$RAW_DATA_DIR/dera` and a new destination outside the production repository.

```sh
uv sync --locked --python 3.13
out=$(mktemp -d "$RAW_DATA_DIR/dera-benchmark.XXXXXXXX")/full
uv run --locked python benchmarks/benchmark.py --reps 3 --threads 4 \
  --output "$out" --revisions "$DATA_DIR/dera/last_modified.parquet" \
  "$RAW_DATA_DIR"/dera/{2009q3,2019q1,2022q2,2024q1,2025q1,2025q3}.zip
uv run --locked python benchmarks/validate.py "$out"
uv run --locked python benchmarks/summarize.py "$out"
uv run --locked python benchmarks/probe.py "$RAW_DATA_DIR/dera/2024q1.zip"
```

The optional revision index supplied the same historical HTTP dates to
all methods. It does not authenticate the ZIP bytes. Only use a matching
index. Omit `--revisions` to use adjacent R cache sidecars or unknown
revisions. The driver records input hashes, versions, output hashes
and measurements in `results.jsonl`. The validation command checks that
each run reproduced its own method's retained files before comparing
across languages. The two early ZIPs came from the SEC, with downloads
capped at 2 and 5 MiB respectively. The remaining inputs were copies
of local archives. The R cache directory was absent on this machine.

## Input versions

| Archive | Last-Modified (GMT) | ZIP SHA-256 |
|---|---|---|
| 2009q3.zip | Fri, 27 Dec 2024 18:08:59 | `dca07de82a7c40d28108cd3ba4fbce4225a9c5bd2bd9deea7167ff4992c8ddfa` |
| 2019q1.zip | Fri, 27 Dec 2024 19:43:35 | `49f6f0a00b6f1792d22893a3e261f7a329377048eb826079f1a16c7895b76d9d` |
| 2022q2.zip | Fri, 27 Dec 2024 19:56:32 | `8939a4cafeabf7c94bde48be0e8c444f6332e4a9663698a89242eddd1036d27e` |
| 2024q1.zip | Fri, 27 Dec 2024 20:03:19 | `94c7894b00903f8ff7186c4250ba1c1daa1bde8b3a0b26fae68f72608b2ffc9b` |
| 2025q1.zip | Thu, 10 Apr 2025 17:48:03 | `4386e7057cc216b6fc729d8f957998acb831d29be7b16f6d8ed0f6b1ab74eba5` |
| 2025q3.zip | Mon, 01 Dec 2025 14:40:25 | `ebe25fa74c3655f4738ed9eb144af3953c3981c80f57d74829fb9ad68b114710` |
