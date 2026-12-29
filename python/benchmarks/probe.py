"""Determine whether scan_csv consumes a ZIP stream before collect()."""

import sys
from zipfile import ZipFile

import polars as pl

from dera_pq.convert import SPECS

with ZipFile(sys.argv[1]) as z:
    for table, spec in SPECS.items():
        info = z.getinfo(table + ".txt")
        with z.open(info) as member:
            scan = pl.scan_csv(
                member,
                separator="\t",
                schema=dict.fromkeys(spec["columns"].split(), pl.String),
            )
            print(
                pl.__version__,
                table,
                member.tell(),
                "of",
                info.file_size,
                "bytes consumed before collect()",
            )
        print(scan.collect().shape, "after closing member")
