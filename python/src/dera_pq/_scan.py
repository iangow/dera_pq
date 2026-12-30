"""ZIP member and token readers shared by queries and Parquet conversion."""

import csv
import io
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import polars as pl
import pyarrow as pa
from pyarrow import csv as arrow_csv

from ._tables import NOTES_SPECS, SPECS

ZONE = "America/New_York"
_FIELD = re.compile(rb"[^\t\r\n]*")
_STREAM_BLOCK_SIZE = 8 << 20
_NUMERIC_CHUNK_SIZE = 2 << 20


def member_name(archive, table):
    inner = table.removesuffix("_notes") + (
        ".tsv" if table in NOTES_SPECS else ".txt"
    )
    if archive.namelist().count(inner) != 1:
        raise ValueError(f"Expected exactly one {inner} in {archive.filename}")
    return inner


def check_header(header, names, inner):
    if header.decode("utf-8-sig").rstrip("\r\n").split("\t") != names:
        raise ValueError(f"Unexpected columns in {inner}")


def scan_tokens(source, names, *, quoted=True):
    # Keep original tokens until we can distinguish missing and invalid values.
    return pl.scan_csv(
        source,
        separator="\t",
        schema=dict.fromkeys(names, pl.String),
        quote_char='"' if quoted else None,
        glob=False,
    )


def arrow_batches(source, names, quoted, *, columns=None, block_size=16 << 20):
    return arrow_csv.open_csv(
        source,
        **_csv_options(names, quoted, columns, block_size, threads=False),
    )


def _csv_options(names, quoted, columns, block_size, *, threads):
    return {
        "read_options": arrow_csv.ReadOptions(
            column_names=names, block_size=block_size, use_threads=threads
        ),
        "parse_options": arrow_csv.ParseOptions(
            delimiter="\t",
            quote_char='"' if quoted else False,
            newlines_in_values=False,
        ),
        "convert_options": arrow_csv.ConvertOptions(
            column_types=dict.fromkeys(names, pa.string()),
            include_columns=columns,
        ),
    }


def _parse_block(block, names, columns, table):
    # Only parallelize the in-memory block. ZIP access stays sequential,
    # including when the member comes from an HTTP range request.
    if table in {"num", "num_notes"} and len(block) > _NUMERIC_CHUNK_SIZE:
        try:
            return arrow_csv.read_csv(
                pa.BufferReader(block),
                **_csv_options(
                    names, True, columns, _NUMERIC_CHUNK_SIZE, threads=True
                ),
            )
        except pa.ArrowInvalid as exc:
            # A long field can span two internal chunk boundaries.
            if "straddles two block boundaries" not in str(exc):
                raise
    with arrow_batches(
        pa.BufferReader(block), names, True, columns=columns
    ) as reader:
        return reader.read_all()


def unmatched_quote(block):
    """Detect a numeric footnote that requires literal quotes throughout."""
    # Quotes are rare, whereas every row has many tabs. Jump to the next
    # quote and only count quotes for fields that start with one.
    pos = block.find(b'"')
    while pos >= 0:
        if pos and block.startswith(b"\t", pos - 1):
            end = _FIELD.match(block, pos).end()
            if block.count(b'"', pos, end) % 2:
                return True
            pos = end
        else:
            pos += 1
        pos = block.find(b'"', pos)
    return False


def _read_block(raw):
    block = raw.read(_STREAM_BLOCK_SIZE)
    if block and not block.endswith(b"\n"):
        block += raw.readline()
    return block


def _blocks(raw, *, prefetch):
    # Decompress at most one block ahead while Arrow parses the current one.
    block = _read_block(raw)
    with ThreadPoolExecutor(max_workers=1) as pool:
        while block:
            future = pool.submit(_read_block, raw) if prefetch else None
            yield block
            block = future.result() if future is not None else _read_block(raw)


def stream_tokens(archive, table, names, *, validate):
    """Expose a ZIP member as a repeatable, projected Polars batch source."""
    inner = member_name(archive, table)
    schema = dict.fromkeys(names, pl.String)

    def source(with_columns, predicate, n_rows, batch_size):
        # Reopen on every scan, including separate branches of a join.
        # A pushed-down limit such as head(5) disables read-ahead.
        columns = with_columns if predicate is None else None
        with archive.open(inner) as raw:
            check_header(raw.readline(), names, inner)
            if n_rows == 0:
                return
            for block in _blocks(raw, prefetch=n_rows is None):
                try:
                    if (
                        validate
                        and table == "num_notes"
                        and unmatched_quote(block)
                    ):
                        raise ValueError("Unmatched quote in numeric notes")
                    data = _parse_block(block, names, columns, table)
                    if validate:
                        # SEC records occupy one line. Quoting can cause
                        # Arrow to merge two records without a parse error.
                        rows = block.count(b"\n") + int(
                            not block.endswith(b"\n")
                        )
                        if data.num_rows != rows:
                            raise ValueError(
                                "Unexpected number of SEC records"
                            )
                except ValueError as exc:
                    raise ValueError(
                        f"Cannot stream {inner} in {archive.filename}. "
                        "Retry with streaming=False for parsing repairs."
                    ) from exc
                if n_rows is not None:
                    data = data.slice(0, n_rows)
                    n_rows -= data.num_rows
                frame = pl.from_arrow(data, rechunk=False)
                if predicate is not None:
                    frame = frame.filter(predicate)
                    if with_columns is not None:
                        frame = frame.select(with_columns)
                yield frame
                if n_rows == 0:
                    return

    return pl.io.plugins.register_io_source(
        source, schema=schema, validate_schema=validate
    )


def quoted_records(source, names, rows):
    """Could CSV quoting explain extra tabs without joining SEC records?"""
    try:
        with arrow_batches(source, names, True) as reader:
            return sum(batch.num_rows for batch in reader) == rows
    except pa.ArrowInvalid as exc:
        if "CSV parse error" not in str(exc):
            raise
        return False


@dataclass
class StatementScan:
    """The raw statement source and counts needed for parsing diagnostics."""

    source: bytes | Path
    names: list[str]
    tabs: int
    needs_check: bool = False

    def tokens(self):
        return scan_tokens(self.source, self.names)

    def collect_checked(self):
        """Recover irregular records and report their original line numbers."""
        columns = dict.fromkeys(self.names, pl.String)
        try:
            frame = self.tokens().collect()
        except pl.exceptions.ComputeError:
            return _ragged(self.source, columns)

        if not self.regular(frame):
            return _ragged(self.source, columns)
        return frame, []

    def regular(self, frame):
        # Polars silently pads short lines. Account for tabs inside quoted
        # fields before deciding whether to re-read a malformed table.
        extra = self.tabs - (frame.height + 1) * (len(self.names) - 1)
        if extra >= 0:
            extra -= sum(
                frame.select(pl.all().str.count_matches("\t").sum()).row(0)
            )
        return (
            extra == 0
            and not frame.select(
                pl.all_horizontal(pl.all().is_null()).any()
            ).item()
        )


def scan_statement(archive, table, folder, *, lazy=False) -> StatementScan:
    """Open one statement member. Use bytes or a caller-owned scratch file."""
    inner = member_name(archive, table)
    names = SPECS[table]["columns"].split()
    with archive.open(inner) as member:
        if folder is None:
            data = member.read()
            check_header(io.BytesIO(data).readline(), names, inner)
            return StatementScan(data, names, data.count(b"\t"))

        header = member.readline()
        check_header(header, names, inner)
        path = folder / inner
        scan = StatementScan(path, names, header.count(b"\t"))
        with path.open("wb") as out:
            out.write(header)
            while chunk := member.read(4 << 20):
                # Check complete lines in small blocks. A quoted tab in a
                # valid record must not force an eager read of the table.
                if lazy and not chunk.endswith(b"\n"):
                    chunk += member.readline()
                out.write(chunk)
                tabs = chunk.count(b"\t")
                scan.tabs += tabs
                if not lazy or scan.needs_check:
                    continue
                rows = chunk.count(b"\n") + int(not chunk.endswith(b"\n"))
                if tabs != rows * (len(names) - 1):
                    scan.needs_check = not quoted_records(
                        pa.BufferReader(chunk), names, rows
                    )
        return scan


def _ragged(source, columns):
    # Like readr, pad short records and keep excess fields in the last
    # column, including their tabs. Do not apply the notes-only tab repair.
    stream = (
        source.open("rb") if isinstance(source, Path) else io.BytesIO(source)
    )
    problems = []
    width = len(columns)

    # Recheck quoted records for a missing closing quote. The permissive
    # reader retains the remainder of the input as one field, like readr.
    current = []

    def lines(text):
        for line in text:
            current.append(line)
            yield line

    def records(reader):
        next(reader)
        current.clear()
        number = 1
        for row in reader:
            if not any(field.strip(" \t") for field in row):
                current.clear()
                continue
            number += 1
            if len(row) != width:
                problems.append(number)
                if len(row) > width:
                    row[width - 1 :] = ["\t".join(row[width - 1 :])]
                else:
                    row.extend([""] * (width - len(row)))
            yield row
            if current and (len(current) > 1 or '"' in current[0]):
                try:
                    next(
                        csv.reader(
                            current,
                            delimiter="\t",
                            skipinitialspace=True,
                            strict=True,
                        )
                    )
                except csv.Error as e:
                    if "unexpected end" in str(e):
                        problems.append(number)
            current.clear()

    with io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        reader = csv.reader(lines(text), delimiter="\t", skipinitialspace=True)
        frame = pl.DataFrame(records(reader), schema=columns, orient="row")
    return frame, problems


def clean(expr):
    return expr.str.strip_chars(" \t").replace(["", "NA"], None)


def cast(value, code):
    if code == "i":
        number = value.cast(pl.Int32, strict=False)
        return pl.when(
            ~value.str.starts_with("+") & (number != -2147483648)
        ).then(number)
    if code == "l":
        return (
            pl.when(value.is_in(["0", "F", "f", "FALSE", "False", "false"]))
            .then(False)
            .when(value.is_in(["1", "T", "t", "TRUE", "True", "true"]))
            .then(True)
        )
    if code == "d":
        return value.map_batches(
            _as_double, return_dtype=pl.Float64, is_elementwise=True
        )
    return value


def _extreme_double(token):
    # vroom parses the coefficient without its decimal point and caps the
    # adjusted exponent at +/-307. It accepts Inf but rejects Infinity.
    match = re.fullmatch(
        r"([+-]?[0-9]*)(?:\.([0-9]*))?[eE]([+-]?[0-9]+)", token
    )
    if not match:
        return None
    whole, fraction, power = match.groups(default="")
    exponent = max(-307, min(307, int(power) - len(fraction)))
    return float(f"{whole}{fraction}e{exponent}")


def _as_double(tokens):
    values = tokens.cast(pl.Float64, strict=False)
    rare = tokens.str.contains(r"(?i)(e[+-]?[0-9]{3,}|infinity)$")
    indices = (rare & values.is_not_null()).arg_true()
    if len(indices):
        values = values.scatter(
            indices, [_extreme_double(t) for t in tokens.gather(indices)]
        )
    return values


def date_exprs(spec, types):
    dates = {}
    for name in spec.get("date_cols", []):
        raw = pl.col(name)
        if types[name] == "d":
            raw = raw.cast(pl.Int64, strict=False).cast(pl.String)
        else:
            raw = raw.str.replace_all(r"[-/]", "")
        dates[name] = raw.str.to_date("%Y%m%d", strict=False)
    for name in spec.get("datetime_cols", []):
        dates[name] = (
            pl.col(name)
            .str.to_datetime(
                "%Y-%m-%d %H:%M:%S%.f", time_unit="us", strict=False
            )
            .dt.replace_time_zone(
                ZONE, ambiguous="latest", non_existent="null"
            )
        )
    return dates
