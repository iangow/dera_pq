"""Compare each ordered table, its metadata and R's revision decisions."""

import argparse
import json
import subprocess
from pathlib import Path

import duckdb
import polars as pl
import pyarrow.parquet as pq
from benchmark import HERE, digest

from dera_pq import dera_file_metadata
from dera_pq.convert import SPECS


def compare(reference, candidate):
    assert pq.read_schema(reference).equals(pq.read_schema(candidate)), (
        candidate
    )
    left = dera_file_metadata(reference)
    right = dera_file_metadata(candidate)
    # Older benchmark files can contain a per-run timestamp.
    for metadata in (left, right):
        metadata.pop("dera_converted_at_utc", None)
    assert left == right, (candidate, left, right)
    a = pl.read_parquet(reference)
    b = pl.read_parquet(candidate)
    assert a.schema == b.schema and a.shape == b.shape, candidate
    assert a.null_count().equals(b.null_count()), candidate
    # Positional comparisons also test duplicates, order and null placement.
    for name in a.columns:
        mismatch = a[name].ne_missing(b[name])
        if mismatch.any():
            x, y = a[name].filter(mismatch), b[name].filter(mismatch)
            detail = ""
            if x.dtype == pl.Float64:
                delta = (x - y).abs()
                detail = f"max absolute={delta.max()}, max relative={(delta / x.abs()).max()}"
            raise AssertionError(
                (
                    candidate,
                    name,
                    mismatch.sum(),
                    detail,
                    x.head(3).to_list(),
                    y.head(3).to_list(),
                )
            )
    return a.height


def validate(root, archive, modified):
    results = {}
    with duckdb.connect(config={"threads": 4}) as con:
        for method in ("R", "tempfile", "memory"):
            subprocess.run(
                [
                    "Rscript",
                    "--vanilla",
                    HERE / "reference.R",
                    archive,
                    root / method,
                    modified,
                    "check",
                ],
                check=True,
            )
            for table in SPECS:
                name = f"{table}_{Path(archive).stem}.parquet"
                path = root / method / "dera" / name
                # Force DuckDB to decode every column, including all-null columns.
                rows, _ = con.execute(
                    "select count(*), bit_xor(hash(t)) from read_parquet(?) t",
                    [str(path)],
                ).fetchone()
                ref = root / "R" / "dera" / name
                assert dera_file_metadata(path)["last_modified"] == modified
                if method != "R":
                    assert compare(ref, path) == rows
                results[table] = rows
    print(archive, results, "OK", flush=True)
    return sum(results.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    records = [
        json.loads(line)
        for line in (args.root / "results.jsonl").read_text().splitlines()
    ]
    for archive in dict.fromkeys(r["archive"] for r in records):
        group = [r for r in records if r["archive"] == archive]
        assert len({r["sha256"] for r in group}) == 1
        for r in group:
            folder = args.root / r["method"] / "dera"
            hashes = [
                digest(folder / f"{t}_{Path(archive).stem}.parquet")
                for t in SPECS
            ]
            assert hashes == r["hashes"], (archive, r["method"], r["rep"])
        total = validate(args.root, archive, group[0]["modified"])
        assert all(r["rows"] == total for r in group)


if __name__ == "__main__":
    main()
