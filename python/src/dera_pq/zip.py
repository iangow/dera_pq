"""Read local SEC ZIP members as Polars frames without creating Parquet."""

import shutil
import warnings
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from zipfile import ZipFile

import polars as pl

from ._cache import dera_cache_dir
from ._notes import NoteMember, _repair_rows, _unquote_column
from ._scan import (
    cast,
    check_header,
    clean,
    date_exprs,
    member_name,
    quoted_records,
    scan_statement,
    scan_tokens,
    stream_tokens,
    unmatched_quote,
)
from ._tables import NOTES_SPECS, SPECS, Names, archive_info, selected_tables


def _copy_notes(source, path, names, table, repair):
    """Copy a notes member and choose the converter's quoting mode."""
    literal = False
    with path.open("wb") as target:
        header = source.readline()
        check_header(header, names, path.name)
        target.write(header)
        if not repair and table != "num_notes":
            shutil.copyfileobj(source, target, 4 << 20)
            return "quoted" if table == "dim_notes" else "fields"
        rows = tabs = 0
        ends_line = True
        while chunk := source.read(4 << 20):
            target.write(chunk)
            if repair:
                rows += chunk.count(b"\n")
                tabs += chunk.count(b"\t")
                ends_line = chunk.endswith(b"\n")
            elif not literal:
                if not chunk.endswith(b"\n"):
                    tail = source.readline()
                    target.write(tail)
                    chunk += tail
                literal = unmatched_quote(chunk)
        rows += int(not ends_line)
    if not repair or tabs == rows * (len(names) - 1):
        return "literal" if literal else "fields"
    with path.open("rb") as raw:
        raw.readline()
        if quoted_records(raw, names, rows):
            return "quoted"
    fixed = path.with_suffix(".fixed")
    with path.open("rb") as raw, fixed.open("wb") as target:
        target.write(raw.readline())
        _repair_rows(raw, target, len(names))
    fixed.replace(path)
    return "literal"


def _scan_table(archive, table, folder=None, *, validate=True):
    notes = table in NOTES_SPECS
    spec = (NOTES_SPECS if notes else SPECS)[table]
    names = spec["columns"].split()
    types = dict(zip(names, spec["col_types"], strict=True))
    unquote = False
    if folder is None:
        scan = stream_tokens(archive, table, names, validate=validate)
    elif notes:
        member = member_name(archive, table)
        path = folder / member
        with archive.open(member) as source:
            mode = _copy_notes(
                source, path, names, table, spec.get("repair_tabs")
            )
        unquote = mode == "fields"
        scan = scan_tokens(path, names, quoted=mode == "quoted")
    else:
        statement = scan_statement(archive, table, folder, lazy=True)
        if statement.needs_check:
            frame, problems = statement.collect_checked()
            if problems:
                warnings.warn(
                    f"Parsing issues in {archive.filename}, table {table}: "
                    f"{len(problems)} issue(s)"
                )
            scan = frame.lazy()
        else:
            scan = statement.tokens()

    def typed(name, code):
        expr = pl.col(name)
        if unquote:
            expr = expr.map_batches(
                _unquote_column, return_dtype=pl.String, is_elementwise=True
            )
        return cast(clean(expr), code).alias(name)

    # Give Polars a chance to filter by tag or filing form before
    # converting other columns, especially long note text. The filter
    # still sees the same cleaned strings as the collected table.
    keys = {"tag", "form"} & types.keys()
    if keys:
        scan = scan.with_columns(typed(name, types[name]) for name in keys)
    if folder is None:
        # Separate these common filters from dates and amounts so Polars
        # can discard rows before running the more expensive conversions.
        filters = {"adsh", "coreg", "qtrs", "stmt", "inpth"} & types.keys()
        if filters:
            scan = scan.with_columns(typed(k, types[k]) for k in filters)
            keys |= filters
    return scan.with_columns(
        typed(name, code) for name, code in types.items() if name not in keys
    ).with_columns(**date_exprs(spec, types))


def _selection(dataset, table, tables):
    if table is not None and tables is not None:
        raise ValueError("Supply either table or tables, not both")
    selection = selected_tables(
        dataset, table if table is not None else tables
    )
    if table is not None and len(selection) != 1:
        raise ValueError("Use tables for more than one table")
    return selection


class _StreamingArchive:
    """Give local and remote members the same repairs before parsing."""

    def __init__(self, archive):
        self.archive = archive
        self.filename = archive.filename
        self.namelist = archive.namelist
        self.repairs = {"tabs": 0, "quotes": 0}
        self.members = []
        self.lock = Lock()

    @contextmanager
    def open(self, name):
        repairs = {"tabs": 0, "quotes": 0}
        with self.archive.open(name) as raw:
            if name in ("num.tsv", "txt.tsv", "pre.tsv", "tag.tsv", "ren.tsv"):
                yield NoteMember(raw, repairs)
            else:
                yield raw
        with self.lock:
            self.members.append(name)
            for key, value in repairs.items():
                self.repairs[key] += value


def _streaming_frames(archive, selection, table, validate):
    source = _StreamingArchive(archive)
    frames = {
        name: _scan_table(source, name, validate=validate)
        for name in selection
    }
    return (frames[selection[0]] if table is not None else frames), source


@contextmanager
def scan_dera_zip(
    file: str | Path,
    *,
    table: Names | None = None,
    tables: Names | None = None,
    streaming: bool = False,
    validate: bool = True,
) -> Iterator[pl.LazyFrame | dict[str, pl.LazyFrame]]:
    """Scan selected tables from a local ZIP with Polars.

    No network access or Parquet conversion. Collect queries inside the
    ``with`` block. Leaving the block closes the ZIP and removes any
    temporary files, including on exceptions.
    The scans use the same column types as ``convert_dera_file()``.
    If a statement has irregular rows, the reader may load that table
    into memory to repair them. Use ``convert_dera_file()`` to save
    Parquet files with parsing diagnostics and revision metadata.

    Parameters
    ----------
    file : str or Path
        A local SEC ZIP path or an SEC filename in the shared ZIP cache.
        A file in the working directory takes precedence over the cache.
    table : str or single-element iterable of str, optional
        Return one frame directly. Use either ``table`` or ``tables``.
    tables : str or iterable of str, optional
        Return a dictionary keyed by table name, even for one table.
        With neither argument, include all four statement tables or
        all eight notes tables.
    streaming : bool
        Pass decompressed records directly to Polars in batches without
        extracting temporary files. Each query reads the member again.
        Both streaming readers repair individual fields. On malformed notes
        this can yield different quotation marks from the converter's
        whole-table retry. The default extracts each member once
        for reuse and supports additional statement repairs.
    validate : bool
        With ``streaming=True``, check the parsed row count against physical
        lines, detect unmatched quotes in numeric notes and verify each
        Polars batch schema. Set ``validate=False`` only to repeat a query
        on the same validated files. Malformed records could otherwise
        merge silently. Member, header and CSV parsing checks still apply.

    Returns
    -------
    context manager
        Entering the context gives a Polars LazyFrame for ``table`` or
        a dictionary of LazyFrames otherwise. Set ``TMPDIR`` to choose
        the scratch disk for the uncompressed members.

    Examples
    --------
    >>> import dera_pq as dp
    >>> import polars as pl
    >>> with dp.scan_dera_zip("2024q1.zip", table="sub", streaming=True) as sub:
    ...     filings = sub.filter(pl.col("form") == "10-K").collect(engine="streaming")
    >>> with dp.scan_dera_zip("2024q1.zip", tables=["sub", "num"]) as data:
    ...     facts = data["num"].select("adsh", "tag", "value").collect()
    """
    if not isinstance(validate, bool):
        raise TypeError("validate must be a boolean")
    if not streaming and not validate:
        raise ValueError("validate=False requires streaming=True")
    path = Path(file).expanduser()
    dataset, _ = archive_info(path.name)
    selection = _selection(dataset, table, tables)
    if path.parent == Path(".") and not path.exists():
        path = dera_cache_dir(dataset) / path
    if streaming:
        with ZipFile(path) as archive:
            frames, _ = _streaming_frames(archive, selection, table, validate)
            yield frames
        return
    with TemporaryDirectory() as tmp:
        if table is not None:
            with ZipFile(path) as archive:
                frame = _scan_table(archive, selection[0], Path(tmp))
            yield frame
            return
        with (
            ZipFile(path) as archive,
            ThreadPoolExecutor(max_workers=min(len(selection), 3)) as pool,
        ):

            def extract(table):
                return _scan_table(archive, table, Path(tmp))

            scans = dict(
                zip(selection, pool.map(extract, selection), strict=True)
            )
        yield scans


def read_dera_zip(
    file: str | Path,
    *,
    table: Names | None = None,
    tables: Names | None = None,
    streaming: bool = False,
    validate: bool = True,
) -> pl.DataFrame | dict[str, pl.DataFrame]:
    """Read selected tables from a local SEC ZIP into Polars DataFrames.

    Parameters
    ----------
    file : str or Path
        A local SEC ZIP path or a filename in the shared ZIP cache.
    table : str or single-element iterable of str, optional
        Return one frame directly. Use either ``table`` or ``tables``.
    tables : str or iterable of str, optional
        Return a dictionary of selected tables. With neither argument,
        read all tables. Large notes tables may require several GB of memory.
        Use ``scan_dera_zip()`` to filter and select before collecting.
    streaming : bool
        Decompress in batches without temporary files. The returned
        DataFrames still need to fit into memory.
    validate : bool
        With ``streaming=True``, check record counts, numeric note quotes
        and batch schemas. Only disable these checks for unchanged inputs
        previously checked with ``scan_dera_zip()`` or ``read_dera_zip()``.

    Returns
    -------
    polars.DataFrame or dict
        A DataFrame for ``table`` or a dictionary keyed by table name.

    Examples
    --------
    >>> import dera_pq as dp
    >>> sub = dp.read_dera_zip("2024q1.zip", table="sub")
    """
    with scan_dera_zip(
        file,
        table=table,
        tables=tables,
        streaming=streaming,
        validate=validate,
    ) as scans:
        if isinstance(scans, pl.LazyFrame):
            return scans.collect(engine="streaming")
        return {
            table: frame.collect(engine="streaming")
            for table, frame in scans.items()
        }
