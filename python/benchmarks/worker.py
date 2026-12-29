"""Measure one local conversion. Run via benchmark.py."""

import json
import sys
from pathlib import Path
from time import perf_counter, process_time

import polars as pl
import pyarrow as pa

from dera_pq.convert import _convert, _metadata

archive, root, modified, strategy = sys.argv[1:]
pa.set_cpu_count(pl.thread_pool_size())
path = Path(archive)
metadata = _metadata(path, modified)
start, cpu = perf_counter(), process_time()
_, stats = _convert(path, Path(root) / "dera", strategy, metadata)
stats.update(
    elapsed=perf_counter() - start,
    cpu=process_time() - cpu,
    python=sys.version.split()[0],
    polars=pl.__version__,
    pyarrow=pa.__version__,
    threads=pl.thread_pool_size(),
)
print(json.dumps(stats))
