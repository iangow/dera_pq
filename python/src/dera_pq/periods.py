"""Inspect local DERA source periods from Parquet footers."""

import re
from pathlib import Path

import polars as pl

from ._cache import http_iso
from ._settings import dera_data_dir
from ._tables import PERIOD, TABLES, ZIP_SUFFIX, Names, selected_tables
from .convert import dera_file_metadata

_COLUMNS = {
    "period": pl.String,
    "n_tables": pl.Int64,
    "complete": pl.Boolean,
    "file": pl.String,
    "last_modified_utc": pl.String,
    "missing_tables": pl.String,
    "unreadable_tables": pl.String,
}


def _start_month(period):
    quarter = period[4] == "q"
    number = int(period[5:])
    month = 3 * number - 2 if quarter else number
    return period[:4], month, not quarter


def _period_source(metadata, dataset, period):
    files = {m.get("dera_source_file", "") for m in metadata.values()}
    if len(files) != 1:
        return None, None
    file = files.pop()
    if not re.fullmatch(period + ZIP_SUFFIX[dataset], file) or any(
        m.get("dera_dataset") != dataset or m.get("dera_source_table") != table
        for table, m in metadata.items()
    ):
        return None, None
    revisions = {m.get("last_modified_utc") for m in metadata.values()}
    if len(revisions) != 1:
        return file, None
    utc = revisions.pop()
    if not utc or any(
        http_iso(m.get("last_modified")) != utc for m in metadata.values()
    ):
        return file, None
    return file, utc


def local_dera_periods(
    dataset: str = "dera",
    data_dir: str | Path | None = None,
    *,
    tables: Names | None = None,
) -> pl.DataFrame:
    """List source periods in the local Parquet repository.

    Read only Parquet footers, without contacting the SEC or opening ZIPs.
    Include overlapping quarters and months and exclude archived files.

    Parameters
    ----------
    dataset : {"dera", "dera_notes"}
        Use ``dera`` for statements or ``dera_notes`` for notes.
    data_dir : str or Path, optional
        Parquet repository root. Defaults to ``dera_data_dir()``.
    tables : str or iterable of str, optional
        Check only these tables. By default, check all tables in the data set.
        A period appears if it contains at least one requested table.

    Returns
    -------
    polars.DataFrame
        One row per ``period`` with at least one table, in chronological
        order. A missing directory gives zero rows. ``n_tables`` counts
        readable footers. ``complete`` indicates that all requested tables
        have readable footers (four statements or eight notes by default).
        ``missing_tables`` and ``unreadable_tables`` list names separated by
        commas, or an empty string if none. For complete periods, ``file`` gives the
        shared source ZIP and ``last_modified_utc`` its recorded SEC revision.
        Missing or inconsistent source metadata leaves the corresponding
        value null. This checks neither data rows nor the current SEC revision.

    Examples
    --------
    >>> import dera_pq as dp
    >>> statements = dp.local_dera_periods()
    >>> notes = dp.local_dera_periods("dera_notes")
    >>> subset = dp.local_dera_periods("dera_notes", tables="num_notes")
    """
    if dataset not in TABLES:
        raise ValueError("Expected 'dera' or 'dera_notes'")
    folder = dera_data_dir(data_dir) / dataset
    tables = selected_tables(dataset, tables)
    pattern = re.compile(rf"({'|'.join(tables)})_({PERIOD[dataset]})")
    periods = {}
    for path in folder.glob("*.parquet"):
        match = pattern.fullmatch(path.stem)
        if match and path.is_file():
            table, period = match.groups()
            periods.setdefault(period, {})[table] = path

    rows = [
        _period_row(dataset, period, tables, periods[period])
        for period in sorted(periods, key=_start_month)
    ]
    return pl.DataFrame(rows, schema=_COLUMNS)


def _period_row(dataset, period, tables, paths):
    metadata = {}
    missing, unreadable = [], []
    for table in tables:
        if table not in paths:
            missing.append(table)
            continue
        try:
            metadata[table] = dera_file_metadata(paths[table])
        except (OSError, ValueError, NotImplementedError):
            unreadable.append(table)
    complete = not missing and not unreadable
    file, utc = None, None
    if complete:
        file, utc = _period_source(metadata, dataset, period)
    return {
        "period": period,
        "n_tables": len(metadata),
        "complete": complete,
        "file": file,
        "last_modified_utc": utc,
        "missing_tables": ", ".join(missing),
        "unreadable_tables": ", ".join(unreadable),
    }


def check_dera(
    period: str,
    dataset: str = "dera",
    data_dir: str | Path | None = None,
    *,
    tables: Names | None = None,
) -> dict:
    """Check one local period using only the requested Parquet footers.

    Parameters
    ----------
    period : str
        SEC source period such as ``2024q1`` or ``2025_10`` for monthly notes.
    dataset : {"dera", "dera_notes"}
        Use ``dera`` for statements or ``dera_notes`` for notes.
    data_dir : str or Path, optional
        Override the local Parquet root.
    tables : str or iterable of str, optional
        Check only these tables. Defaults to all tables in the data set.

    Returns
    -------
    dict
        The same fields as a row of ``local_dera_periods()``. An absent
        period lists every requested table as missing. A complete result
        means all requested footers are readable. No rows are scanned
        and no SEC request is made.

    Examples
    --------
    >>> import dera_pq as dp
    >>> report = dp.check_dera("2024q1", "dera_notes", tables="num_notes")
    """
    if dataset not in TABLES:
        raise ValueError("Expected 'dera' or 'dera_notes'")
    if not isinstance(period, str) or not re.fullmatch(
        PERIOD[dataset], period
    ):
        raise ValueError(f"Invalid {dataset} period: {period}")
    tables = selected_tables(dataset, tables)
    root = dera_data_dir(data_dir) / dataset
    paths = {t: root / f"{t}_{period}.parquet" for t in tables}
    return _period_row(
        dataset,
        period,
        tables,
        {t: p for t, p in paths.items() if p.is_file()},
    )
