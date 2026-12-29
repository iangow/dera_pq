"""Alternate isolated warm conversions and save per-run metrics as JSONL."""

import argparse
import hashlib
import json
import os
import platform
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile

from dera_pq.convert import SPECS, _metadata

HERE = Path(__file__).resolve().parent


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def usage(path):
    total = 0
    for root, _, names in os.walk(path):
        for name in names:
            try:
                total += os.stat(os.path.join(root, name)).st_size
            except FileNotFoundError:
                pass
    return total


def measure(method, archive, modified, directory, threads):
    out = directory / method
    out.mkdir(exist_ok=True)
    command = (
        ["Rscript", "--vanilla", HERE / "reference.R"]
        if method == "R"
        else [sys.executable, HERE / "worker.py"]
    )
    command.extend([archive, out, modified, method])
    peak = 0
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        env = dict(
            os.environ,
            TMPDIR=tmp,
            TMP=tmp,
            TEMP=tmp,
            DATA_DIR=str(out),
            POLARS_MAX_THREADS=str(threads),
        )
        with subprocess.Popen(
            command, env=env, stdout=subprocess.PIPE, text=True
        ) as proc:
            # wait4 reports the process high-water mark even for short runs.
            while True:
                pid, status, resources = os.wait4(proc.pid, os.WNOHANG)
                if pid:
                    proc.returncode = os.waitstatus_to_exitcode(status)
                    break
                peak = max(peak, usage(tmp))
                time.sleep(0.01)
            if proc.returncode:
                raise subprocess.CalledProcessError(proc.returncode, command)
            record = json.loads(proc.stdout.read())
    paths = [out / "dera" / f"{t}_{archive.stem}.parquet" for t in SPECS]
    record.update(
        method=method,
        temporary=peak,
        threads=threads,
        rss=resources.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        output=sum(p.stat().st_size for p in paths),
        hashes=[digest(p) for p in paths],
    )
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument(
        "--revisions",
        type=Path,
        help="Optional file/last_modified Parquet index",
    )
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    revisions = {}
    if args.revisions:
        import polars as pl

        revisions = dict(
            pl.read_parquet(args.revisions)
            .select("file", "last_modified")
            .rows()
        )
    rng = random.Random(202412)
    with (out / "results.jsonl").open("x") as log:
        for archive in args.archives:
            archive = archive.resolve()
            modified = revisions.get(
                archive.name, _metadata(archive, None)["last_modified"]
            )
            with ZipFile(archive) as z:
                members = [z.getinfo(t + ".txt").file_size for t in SPECS]
            info = {
                "archive": archive.name,
                "modified": modified,
                "size": archive.stat().st_size,
                "expanded": sum(members),
                "largest": max(members),
                "sha256": digest(archive),
                "platform": platform.platform(),
            }
            order = ["R", "tempfile", "memory"]
            rng.shuffle(order)
            for rep in range(args.reps):
                for method in order:
                    # Explicitly pre-read the same compressed input before each run.
                    if digest(archive) != info["sha256"]:
                        raise RuntimeError(f"Archive changed: {archive}")
                    result = measure(
                        method, archive, modified, out, args.threads
                    )
                    print(
                        json.dumps(dict(info, rep=rep + 1, **result)),
                        file=log,
                        flush=True,
                    )
                    print(
                        archive.name,
                        rep + 1,
                        method,
                        round(result["elapsed"], 3),
                        result["rows"],
                        result["temporary"],
                        flush=True,
                    )
                order = order[1:] + order[:1]


if __name__ == "__main__":
    main()
