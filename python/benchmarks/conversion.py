"""Time selected complete tables in fresh processes using cached ZIPs."""

import argparse
import csv
import hashlib
import json
import os
import resource
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

CASES = [
    ("2024q1", "num"),
    ("2024q1", "num_notes"),
    ("2024q1", "txt_notes"),
    ("2014q1", "num_notes"),
]


def set_block_size(mib):
    """Override the input size for both the sink and any diagnostic retry."""
    from dera_pq import _notes

    original = _notes._write_notes

    def write(archive, table, output, metadata, sink, block_size):
        return original(archive, table, output, metadata, sink, mib << 20)

    _notes._write_notes = write


def measure(period, table, method, folder):
    import pyarrow.parquet as pq

    import dera_pq as dp
    from dera_pq import _scan

    notes = table.endswith("_notes")
    root = dp.dera_cache_dir("dera_notes" if notes else "dera")
    path = root / (period + ("_notes.zip" if notes else ".zip"))
    if method in ("8MiB", "16MiB"):
        set_block_size(int(method.removesuffix("MiB")))
    if method == "python":
        _scan._count_rows = None
    if method == "rust" and _scan._count_rows is None:
        raise RuntimeError("Build the Rust helper first")
    strategy = "memory" if method == "diagnostic" else "auto"
    load = os.getloadavg()[0]
    started = datetime.now(UTC).isoformat(timespec="milliseconds")
    start, cpu = perf_counter(), process_time()
    files = dp.convert_dera_file(path, folder, strategy=strategy, tables=table)
    elapsed, cpu = perf_counter() - start, process_time() - cpu
    end_load = os.getloadavg()[0]
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    file = files[table]
    meta = dp.dera_file_metadata(file)
    return {
        "seconds": round(elapsed, 5),
        "cpu_seconds": round(cpu, 5),
        "peak_mib": round(
            peak / (2**20 if sys.platform == "darwin" else 1024), 2
        ),
        "rows": pq.read_metadata(file).num_rows,
        "repairs": meta["dera_parse_repairs"],
        "initial_rows": meta["dera_initial_parse_problem_rows"],
        "revision": meta["last_modified_utc"],
        "started_utc": started,
        "logical_cpus": os.cpu_count(),
        "load1_start": round(load, 3),
        "load1_end": round(end_load, 3),
        "file": str(file),
    }


def check(file, reference, seen):
    """Verify each distinct output outside the timed child processes."""
    import pyarrow.parquet as pq

    from dera_pq import dera_file_metadata

    with file.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").digest()
    if digest in seen:
        return
    seen.add(digest)
    if not reference.exists():
        file.rename(reference)
        return
    assert dera_file_metadata(file) == dera_file_metadata(reference), file
    with pq.ParquetFile(reference) as a, pq.ParquetFile(file) as b:
        assert a.schema_arrow.equals(b.schema_arrow, check_metadata=True), file
        left, right = (f.iter_batches(use_threads=False) for f in (a, b))
        for x, y in zip(left, right, strict=True):
            assert x.equals(y), file


def runs(period, table, methods, args):
    if args.block_sizes:
        reps = 1 if period in {"2014q1", "2015q1"} else args.reps
    else:
        reps = args.reps * (2 if table == "txt_notes" else 1)
    with TemporaryDirectory() as tmp:
        seen = set()
        reference = Path(tmp) / "reference.parquet"
        for trial in range(reps):
            # Rotate which method starts each trial.
            j = trial % len(methods)
            for method in methods[j:] + methods[:j]:
                env = dict(os.environ, POLARS_MAX_THREADS="4")
                if method == "previous":
                    env["PYTHONPATH"] = str(args.previous.resolve())
                cmd = [sys.executable, "-B", __file__, "--measure"]
                cmd.extend([period, table, method, str(Path(tmp) / method)])
                result = json.loads(subprocess.check_output(cmd, env=env))
                check(Path(result.pop("file")), reference, seen)
                print(
                    period,
                    table,
                    trial + 1,
                    method,
                    result["seconds"],
                    flush=True,
                )
                yield dict(
                    period=period,
                    table=table,
                    trial=trial + 1,
                    method=method,
                    **result,
                )


def main():
    from dera_pq import _scan

    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--block-sizes",
        action="store_true",
        help="Compare 16 and 8 MiB blocks in notes conversion",
    )
    group.add_argument(
        "--previous", type=Path, help="Previous python/src directory"
    )
    parser.add_argument(
        "--reps",
        type=int,
        default=4,
        help="Runs per method (double for text notes in the main comparison)",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = CASES
    methods = ["python", "diagnostic"]
    if _scan._count_rows is not None:
        methods.insert(0, "rust")
    if args.previous:
        if not (args.previous / "dera_pq/convert.py").is_file():
            parser.error("Expected a previous checkout's python/src directory")
        methods.insert(1, "previous")
    if args.block_sizes:
        from dera_pq._tables import NOTES_SPECS

        cases = [("2024q1", table) for table in NOTES_SPECS]
        for period in ("2025q1", "2026_03"):
            cases.extend([(period, "txt_notes"), (period, "sub_notes")])
        cases.extend([("2015q1", "txt_notes"), ("2014q1", "num_notes")])
        methods = ["16MiB", "8MiB"]
    if args.reps < 1:
        parser.error("--reps must be positive")

    with args.output.open("x", newline="") as stream:
        writer = None
        for period, table in cases:
            for row in runs(period, table, methods, args):
                if writer is None:
                    writer = csv.DictWriter(
                        stream, row.keys(), lineterminator="\n"
                    )
                    writer.writeheader()
                writer.writerow(row)
                stream.flush()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--measure"]:
        print(json.dumps(measure(*sys.argv[2:])))
    else:
        main()
