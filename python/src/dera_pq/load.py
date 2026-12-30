"""Lazy scans of the local DERA repository."""

import re
import warnings
from pathlib import Path

import polars as pl

from ._settings import dera_data_dir
from ._tables import PERIOD, TABLES


def _prefer_quarters(paths: list[Path]) -> list[Path]:
    files = set(paths)
    skip = []
    for path in paths:
        prefix, suffix = path.stem.rsplit("_", 1)
        if len(suffix) == 2:
            quarter = (int(suffix) - 1) // 3 + 1
            if path.with_name(f"{prefix}q{quarter}.parquet") in files:
                skip.append(path)
    if skip:
        warnings.warn(
            "Using quarterly files instead of overlapping months: "
            + ", ".join(path.name for path in skip),
            stacklevel=3,
        )
    return [path for path in paths if path not in skip]


def load_dera(
    table: str,
    period: str | None = None,
    data_dir: str | Path | None = None,
) -> pl.LazyFrame:
    """Scan a local DERA table without contacting the SEC.

    Filter or select columns before calling ``collect()``. A missing table
    or period raises ``FileNotFoundError``. Both packages can read tables
    created by either language.

    Parameters
    ----------
    table : str
        A statement table (sub, num, tag, pre) or a notes table
        (sub_notes, num_notes, tag_notes, pre_notes, txt_notes,
        dim_notes, ren_notes, cal_notes).
    period : str, optional
        One quarter such as ``2024q1`` or, for notes, a month like ``2025_10``.
        Omit to scan all local periods outside the archive. If a quarter
        and a month within it both exist, the scan warns and uses the
        quarter. Request the month explicitly to read it alone.
    data_dir : str or Path, optional
        Parquet repository root. Defaults to ``dera_data_dir()``.

    Returns
    -------
    polars.LazyFrame
        Lazy scan of one or more local Parquet files.

    Examples
    --------
    >>> import dera_pq as dp
    >>> import polars as pl
    >>> sub = dp.load_dera("sub", "2024q1")
    >>> forms = sub.group_by("form").len().collect()
    >>>
    >>> filings = (
    ...     dp.load_dera("sub")
    ...     .filter(pl.col("form") == "10-K")
    ...     .select("adsh", "cik", "filed")
    ... )
    >>> ten_k = filings.collect()
    >>>
    >>> notes = dp.load_dera("sub_notes")
    """
    if not isinstance(table, str):
        raise TypeError("Supply one DERA table name")
    notes = table.endswith("_notes")
    dataset = "dera_notes" if notes else "dera"
    if table not in TABLES[dataset]:
        raise ValueError(f"Unknown DERA table: {table}")
    folder = dera_data_dir(data_dir) / dataset
    pattern = PERIOD[dataset]
    if period is not None:
        if not isinstance(period, str) or not re.fullmatch(pattern, period):
            raise ValueError(f"Invalid source period for {table}")
        path = folder / f"{table}_{period}.parquet"
        if not path.is_file():
            raise FileNotFoundError(f"Missing DERA file: {path}")
        paths = [path]
    else:
        paths = sorted(
            path
            for path in folder.glob(f"{table}_*.parquet")
            if re.fullmatch(f"{table}_{pattern}", path.stem) and path.is_file()
        )
        if not paths:
            raise FileNotFoundError(
                f"No Parquet files for {table} in {folder}"
            )
        if notes:
            paths = _prefer_quarters(paths)
    return pl.scan_parquet(paths, glob=False, hive_partitioning=False)
