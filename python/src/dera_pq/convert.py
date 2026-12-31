"""Convert one local statement or notes archive. No network or R installation required."""

import base64
import shutil
import tempfile
import warnings
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Literal
from zipfile import ZipFile

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from ._cache import BASE, NOTES, http_iso, read_dcf
from ._scan import (
    ZONE,
    _blocks,
    _try_polars,
    cast,
    check_header,
    clean,
    date_exprs,
    member_name,
    scan_statement,
)
from ._settings import dera_data_dir
from ._tables import SPECS, TABLES, Names, archive_info, conversion_tables

Strategy = Literal["auto", "memory", "tempfile"]


class _RetryParse(Exception):
    """Reopen this member with full diagnostics before promoting any files."""


def dera_file_metadata(path: str | Path) -> dict[str, str]:
    """Read SEC source and revision metadata from a Parquet file.

    Parameters
    ----------
    path : str or Path
        Path to a Parquet file produced by either package.

    Returns
    -------
    dict
        Arrow schema metadata as strings, excluding the R serialization.
        ``dera_source_file`` and ``dera_source_url`` identify the SEC ZIP.
        ``dera_source_table`` and ``dera_source_inner_file`` identify its
        contents. ``last_modified`` is the ZIP's HTTP date when known and
        ``last_modified_utc`` its UTC equivalent. Use ``local_dera_periods()``
        to check the revision across tables.

    Examples
    --------
    >>> import dera_pq as dp
    >>> meta = dp.dera_file_metadata("dera/sub_2024q1.parquet")
    """
    metadata = pq.read_schema(path).metadata or {}
    return {k.decode(): v.decode() for k, v in metadata.items() if k != b"r"}


def _metadata(path, modified):
    dataset, _ = archive_info(path.name)
    url = (NOTES if dataset == "dera_notes" else BASE) + path.name
    if modified is None:
        fields = read_dcf(path)
        if fields.get("URL") == url:
            modified = fields.get("Last-Modified")
    return {
        "dera_dataset": dataset,
        "dera_source_file": path.name,
        "dera_source_url": url,
        "last_modified": modified or "",
        "last_modified_utc": http_iso(modified),
    }


def _type_frame(frame, spec, problems, table, filename, *, strict=False):
    frame = frame.select(clean(pl.all()))
    types = dict(zip(frame.columns, spec["col_types"], strict=True))
    typed = frame.with_columns(
        cast(pl.col(name), code).alias(name)
        for name, code in types.items()
        if code != "c"
    )
    for name, code in types.items():
        if (
            code != "c"
            and typed[name].null_count() != frame[name].null_count()
        ):
            if strict:
                raise _RetryParse
            invalid = typed[name].is_null() & frame[name].is_not_null()
            problems.extend((invalid.arg_true() + 2).to_list())
    del frame

    # Date conversion happens after the R reader records parsing issues.
    dates = date_exprs(spec, types)
    result = typed.with_columns(**dates)
    for name in dates:
        failed = result[name].null_count() - typed[name].null_count()
        if failed:
            if strict:
                raise _RetryParse
            warnings.warn(
                f"{filename} {table}.{name}: {failed} failed to parse"
            )
    return result


def _parse(scan, table, filename):
    spec = SPECS[table]
    frame, problems = scan.collect_checked()
    result = _type_frame(frame, spec, problems, table, filename)
    fields = _table_fields(spec, table, f"{table}.txt", problems)
    if problems:
        rows = fields["dera_parse_problem_rows"]
        warnings.warn(
            f"Parsing issues in {filename}, table {table}: "
            f"{len(problems)} issue(s), rows {rows}"
        )
    return result, fields


def _table_fields(spec, table, inner, problems=()):
    rows = ",".join(map(str, sorted(problems)[:50]))
    metadata = {
        "dera_source_table": table,
        "dera_source_inner_file": inner,
        "dera_parse_problem_count": str(len(problems)),
        "dera_parse_problem_rows": rows,
        "dera_initial_parse_problem_count": str(len(problems)),
        "dera_initial_parse_problem_rows": rows,
        "dera_parse_repairs": "",
    }
    if "datetime_cols" in spec:
        metadata.update(
            dera_datetime_columns=",".join(spec["datetime_cols"]),
            dera_datetime_timezone=ZONE,
        )
    return metadata


def _arrow_table(frame, metadata=None):
    # Match R Arrow's UTF-8 offsets (Polars exports large_string by default).
    table = frame.to_arrow()
    schema = pa.schema(
        [
            (
                field.name,
                pa.string()
                if pa.types.is_large_string(field.type)
                else field.type,
            )
            for field in table.schema
        ],
        metadata=metadata,
    )
    return table.cast(schema)


def _write(frame, path, metadata):
    pq.write_table(
        _arrow_table(frame, metadata),
        path,
        version="2.4",
        compression="snappy",
    )


def _statement_batches(member, names, inner):
    check_header(member.readline(), names, inner)
    for block in _blocks(member, prefetch=True):
        frame = _try_polars(block, names)
        # The diagnostic statement reader skips entirely empty records.
        if (
            frame is None
            or frame.select(pl.all_horizontal(pl.all() == "").any()).item()
        ):
            raise _RetryParse
        yield frame


def _try_sink(batches, path, metadata, spec, table, inner):
    """Return a row count on a clean read, or None to retry this member."""
    filename = metadata["dera_source_file"]
    fields = metadata | _table_fields(spec, table, inner)
    empty = pl.DataFrame(
        schema=dict.fromkeys(spec["columns"].split(), pl.String)
    )
    typed = _type_frame(empty, spec, [], table, filename)
    schema = _arrow_table(typed, fields).schema
    # Embed the same IPC schema as PyArrow. File-level keys alone are
    # invisible to R Arrow, and Polars otherwise uses large_string.
    fields["ARROW:schema"] = base64.b64encode(schema.serialize()).decode(
        "ascii"
    )
    rows = 0

    def source(with_columns, predicate, n_rows, batch_size):
        nonlocal rows
        for frame in batches:
            rows += frame.height
            yield _type_frame(frame, spec, [], table, filename, strict=True)

    scan = pl.io.plugins.register_io_source(source, schema=typed.schema)
    with closing(batches):
        try:
            scan.sink_parquet(
                path,
                compression="snappy",
                metadata=fields,
                # A single text note can contain thousands of characters.
                row_group_size=16_384 if table == "txt_notes" else 131_072,
                engine="streaming",
            )
        except _RetryParse:
            return None
    footer = pq.read_metadata(path)
    if footer.num_rows != rows or not footer.schema.to_arrow_schema().equals(
        schema, check_metadata=True
    ):
        return None
    return rows


def _revision_stamp(path):
    """Use the superseded table's SEC revision, even after a ZIP refresh."""
    try:
        meta = dera_file_metadata(path)
    except ValueError:
        return "unknown_modified"
    for value in (
        meta.get("last_modified_utc"),
        http_iso(meta.get("last_modified")),
    ):
        if value:
            try:
                date = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
                return date.strftime("%Y%m%dT%H%M%SZ")
            except ValueError:
                continue
    return "unknown_modified"


def _same_bytes(path, other):
    if path.stat().st_size != other.stat().st_size:
        return False
    with path.open("rb") as left, other.open("rb") as right:
        while block := left.read(1024 * 1024):
            if block != right.read(len(block)):
                return False
        return not right.read(1)


def _archive_parquet(path):
    folder = path.parent / "archive"
    folder.mkdir(exist_ok=True)
    name = f"{path.stem}_{_revision_stamp(path)}.parquet"
    target = folder / name
    if target.exists():
        # Repeated builds can have the same SEC revision but different bytes.
        for candidate in (target, *folder.glob(f"*/{name}")):
            if (
                candidate.is_file()
                and not candidate.is_symlink()
                and _same_bytes(path, candidate)
            ):
                return candidate
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        target = folder / stamp / name
        target.parent.mkdir()

    # Exclusive creation prevents a concurrent writer from being overwritten.
    with path.open("rb") as source:
        stream = target.open("xb")
        try:
            with stream:
                shutil.copyfileobj(source, stream, length=1024 * 1024)
            shutil.copystat(path, target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    return target


def _promote_parquet(stage, paths, *, archive):
    """Finish all requested backups before replacing the first table."""
    paths = tuple(paths)
    saved = {p: _archive_parquet(p) for p in paths if archive and p.is_file()}
    for path in paths:
        (stage / path.name).replace(path)
    return saved


def _convert(
    zip_path, destination, strategy, metadata, tables=None, *, archive=False
):
    with ZipFile(zip_path) as z:
        return _convert_open(
            z, destination, strategy, metadata, tables, archive=archive
        )


def _convert_open(
    z, destination, strategy, metadata, tables=None, *, archive=False
):
    """Use the same staging, diagnostics and writers for either ZIP source."""
    stats = {"extract": 0.0, "parse": 0.0, "write": 0.0, "rows": 0}
    paths = {}
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as stage:
        file = metadata["dera_source_file"]
        dataset, period = archive_info(file)
        if tables is None:
            tables = TABLES[dataset]
        for table in tables:
            output = destination / f"{table}_{period}.parquet"
            paths[table] = output
            staged = Path(stage) / output.name
            if dataset == "dera_notes":
                from ._notes import write_notes

                stats["rows"] += write_notes(
                    z, table, staged, metadata, sink=strategy == "auto"
                )
                continue
            if strategy == "auto":
                inner = member_name(z, table)
                spec = SPECS[table]
                with z.open(inner) as member:
                    batches = _statement_batches(
                        member, spec["columns"].split(), inner
                    )
                    rows = _try_sink(
                        batches, staged, metadata, spec, table, inner
                    )
                if rows is not None:
                    stats["rows"] += rows
                    continue
                staged.unlink(missing_ok=True)
            scratch = (
                tempfile.TemporaryDirectory()
                if strategy == "tempfile"
                else nullcontext()
            )
            with scratch as tmp:
                start = perf_counter()
                scan = scan_statement(z, table, Path(tmp) if tmp else None)
                stats["extract"] += perf_counter() - start
                start = perf_counter()
                frame, fields = _parse(scan, table, file)
                stats["parse"] += perf_counter() - start
                stats["rows"] += frame.height
                del scan
            start = perf_counter()
            _write(frame, staged, metadata | fields)
            stats["write"] += perf_counter() - start
            del frame
        _promote_parquet(Path(stage), paths.values(), archive=archive)
    return paths, stats


def convert_dera_file(
    file: str | Path,
    data_dir: str | Path | None = None,
    *,
    last_modified: str | None = None,
    strategy: Strategy = "auto",
    tables: Names | None = None,
    archive: bool = False,
) -> dict[str, Path]:
    """Convert selected tables from one local SEC ZIP to Parquet.

    This operation works offline. Only selected tables are replaced.
    Each selected table retains all its rows and columns.

    The default uses the same checked Polars parser as streaming ZIP and
    SEC queries. It writes batches to a temporary Parquet file. If a table
    needs repair, conversion discards that output and rereads the entire
    member with diagnostics. For example, a late unmatched quote in notes
    can require preserving literal quotes in earlier rows. ZIP and I/O
    errors propagate.

    Parameters
    ----------
    file : str or Path
        Path to a statement or notes ZIP with its original SEC filename.
    data_dir : str or Path, optional
        Root of the Parquet repository. Defaults to ``DATA_DIR`` and then
        the working directory. Tables go under ``dera/`` or ``dera_notes/``.
    last_modified : str, optional
        The SEC HTTP Last-Modified header. If omitted, use the matching
        cache record beside the ZIP. Without either source the revision
        is unknown.
    strategy : {"auto", "memory", "tempfile"}
        By default, stream checked batches to Parquet and retry a table
        that needs repairs. To use the diagnostic reader from the start,
        buffer statements in memory or extract them to a temporary file.
        Both alternatives read notes in batches with PyArrow.
    tables : str or iterable of str, optional
        Omit to convert all tables in each ZIP (four statements or eight
        notes). Use table names as in ``load_dera()``, including the ``_notes``
        suffix for notes tables. Unselected tables are left untouched.
    archive : bool
        Save each Parquet file being replaced under ``archive/``. The filename
        includes the old table's SEC ZIP revision or ``unknown_modified``.
        Reuse byte-identical copies. Keep distinct builds of the same
        revision in separate directories. The source ZIP is unchanged.

    Returns
    -------
    dict
        Paths to the converted Parquet files keyed by table name.

    Examples
    --------
    >>> import dera_pq as dp
    >>> paths = dp.convert_dera_file("2024q1.zip", tables=["sub", "num"])
    >>> notes = dp.convert_dera_file("2024q1_notes.zip", tables="txt_notes")
    """
    zip_path = Path(file).expanduser()
    dataset, _ = archive_info(zip_path.name)
    tables = conversion_tables(dataset, tables, strategy)
    root = dera_data_dir(data_dir)
    paths, _ = _convert(
        zip_path,
        root / dataset,
        strategy,
        _metadata(zip_path, last_modified),
        tables,
        archive=archive,
    )
    return paths
