"""Print Markdown tables from a benchmark directory's results.jsonl."""

import json
import sys
from pathlib import Path
from statistics import median

mib = 2**20
rows = [
    json.loads(line)
    for line in (Path(sys.argv[1]) / "results.jsonl").read_text().splitlines()
]
archives = list(dict.fromkeys(r["archive"] for r in rows))


def values(archive, method, field):
    return [
        r[field]
        for r in rows
        if r["archive"] == archive and r["method"] == method
    ]


print(
    "| Quarter | Rows | ZIP | TSV | R output | Python output | R / memory time |"
)
print("|---|---:|---:|---:|---:|---:|---:|")
for archive in archives:
    r = next(r for r in rows if r["archive"] == archive)
    ratio = median(values(archive, "R", "elapsed")) / median(
        values(archive, "memory", "elapsed")
    )
    print(
        f"| {Path(archive).stem} | {r['rows']:,} | {r['size'] / mib:.1f} | "
        f"{r['expanded'] / mib:.1f} | {median(values(archive, 'R', 'output')) / mib:.1f} | "
        f"{median(values(archive, 'memory', 'output')) / mib:.1f} | {ratio:.2f}× |"
    )

print()
print(
    "| Quarter | Method | Elapsed (range) | CPU | Peak RSS | Scratch | M rows/s | Extract | Parse | Write |"
)
print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")


def print_timing(archive, method):
    def mid(field):
        return median(values(archive, method, field))

    t = values(archive, method, "elapsed")
    extract = "—" if method == "R" else f"{mid('extract'):.3f}"
    print(
        f"| {Path(archive).stem} | {method} | {median(t):.3f} "
        f"({min(t):.3f}–{max(t):.3f}) | {mid('cpu'):.3f} | "
        f"{mid('rss') / mib:,.1f} | {mid('temporary') / mib:.1f} | "
        f"{mid('rows') / median(t) / 1e6:.2f} | {extract} | "
        f"{mid('parse'):.3f} | {mid('write'):.3f} |"
    )


for archive in archives:
    for method in ("R", "tempfile", "memory"):
        print_timing(archive, method)
