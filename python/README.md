# dera-pq for Python

Convert a local quarterly SEC Financial Statement Data Sets ZIP to the
same four Parquet files used by the [R package](../README.md). Python
3.12 or newer, Polars and PyArrow suffice. No R installation, SEC
credentials, network connection or Python download helper is required
for conversion. Use R for downloads and for Financial Statement and Notes
Data Sets.

From the repository root, run `cd python` and `uv sync --locked`. Run
the following in `uv run python`, or install this directory with
`uv add /path/to/dera_pq/python` from another project.

```python
import dera_pq as dp
import polars as pl

paths = dp.convert_dera_file("2024q1.zip", data_dir="./example-data")
print(dp.dera_file_metadata(paths["sub"]))
facts = pl.scan_parquet(paths["num"])
```

`file` is a path to a local `YYYYqN.zip`. The result maps `sub`, `tag`,
`num` and `pre` to paths such as `example-data/dera/num_2024q1.parquet`.
The root defaults to `DATA_DIR`, then the current directory. Pass it
explicitly for experiments. Conversion replaces that quarter's files.
The four outputs are staged together and then renamed individually.
Do not run concurrent writers for the same quarter.

* Supply the original HTTP date with `last_modified=` if known. By
  default a matching R cache sidecar (`2024q1.zip.dcf`) supplies it.
  Without either source, both revision fields are empty. R will
  request an update. Filesystem modification times are never substituted.
* The default `strategy="memory"` buffers one uncompressed member at a
  time. Use `strategy="tempfile"` for a lower peak memory requirement
  on large quarters. Set `TMPDIR` to choose its scratch disk.
* [The schema](src/dera_pq/schema.json) uses the positional type codes
  from `R/config.R`. The integration test checks them against R. Both
  parsers keep identifiers as strings, map empty fields and `NA` to nulls,
  and interpret `accepted` in `America/New_York`. Unexpected headers
  stop conversion. Bad typed fields and ragged rows produce warnings
  and parse counts in the footer. Invalid dates become nulls after typing.

## Development

Run `uv run --locked pytest` in this directory. The cross-language test
uses `Rscript`, the R dependencies in `../DESCRIPTION` and `jsonlite`.
Use `-k "not r_contract"` for the standalone Python tests. The root uv
project remains the R documentation environment.

See the [full-table benchmark and reproduction commands](benchmarks/REPORT.md).
