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

try:
    from ._width import count_rows as _count_rows
except ImportError:
    _count_rows = None

ZONE = "America/New_York"
_STREAM_BLOCK_SIZE = 8 << 20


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
        read_options=arrow_csv.ReadOptions(
            column_names=names, block_size=block_size, use_threads=False
        ),
        parse_options=arrow_csv.ParseOptions(
            delimiter="\t",
            quote_char='"' if quoted else False,
            newlines_in_values=False,
        ),
        convert_options=arrow_csv.ConvertOptions(
            column_types=dict.fromkeys(names, pa.string()),
            include_columns=columns,
        ),
    )


def _quote_char(data):
    # Older filings contain literal quotes within unquoted fields. Disable
    # CSV quoting when no field starts with a quote. Otherwise require a
    # closing quote at a field boundary, allowing doubled quotes inside.
    quote = None
    pos = 0
    while (pos := data.find(b'"', pos)) >= 0:
        if pos and data[pos - 1] not in b"\t\n":
            pos += 1
            continue
        quote = '"'
        pos += 1
        while True:
            end = data.find(b'"', pos)
            if end < 0:
                raise ValueError("Missing closing quote")
            if data[end + 1] != ord('"'):
                break
            pos = end + 2
        if data[end + 1] not in b"\t\n":
            raise ValueError("Text after closing quote")
        pos = end + 2
    return quote


def _polars_block(data, names, columns):
    # Polars pads short records and can ignore surplus fields on projection.
    if b"\0" in data:
        raise ValueError("Record already contains the end marker")
    quote = _quote_char(data)
    rows = None
    if _count_rows is not None:
        rows = _count_rows(data, len(names), quote is not None)

    # Without the extension, or when a raw tab count is ambiguous, check
    # the position of a temporary final field on every physical line.
    marked = rows is None
    if marked:
        size = len(data)
        data = data.replace(b"\n", b"\t\0\n")
        rows = (len(data) - size) // 2
        names = [*names, "_end"]
        if columns is not None:
            columns = [*columns, "_end"]

    indices = None
    if columns is not None:
        # Polars needs a column to count rows for an empty projection.
        indices = [names.index(c) for c in columns] or [0]
    frame = pl.read_csv(
        data,
        has_header=False,
        separator="\t",
        quote_char=quote,
        schema=dict.fromkeys(names, pl.String),
        columns=indices,
        empty_string_is_null=False,
        glob=False,
    )
    if marked and not (frame.drop_in_place("_end") == "\0").all():
        raise ValueError("Unexpected number of SEC fields")
    if frame.height != rows:
        raise ValueError("Unexpected number of SEC records")
    return frame.drop(frame.columns) if columns == [] else frame


def _try_polars(block, names, columns=None):
    """Parse regular records for both queries and automatic conversion."""
    data = block.replace(b"\r\n", b"\n") if b"\r" in block else block
    if not data.endswith(b"\n"):
        data += b"\n"
    try:
        return _polars_block(data, names, columns)
    except (ValueError, pl.exceptions.ComputeError, pl.exceptions.SchemaError):
        # Let the caller choose whether to repair this block or retry
        # the member. Both need the original, unmodified bytes.
        return None


def _parse_block(block, names, columns, *, repair=None):
    frame = _try_polars(block, names, columns)
    if frame is not None:
        return frame

    def strict(chunk):
        with arrow_batches(
            pa.BufferReader(chunk), names, True, columns=columns
        ) as reader:
            return reader.read_all()

    try:
        parsed = strict(block)
    except pa.ArrowInvalid as exc:
        if repair is None or "CSV parse error" not in str(exc):
            raise
        parsed = strict(repair(block))
    if parsed.num_rows != block.count(b"\n") + int(not block.endswith(b"\n")):
        raise ValueError("Unexpected number of SEC records")
    frame = pl.from_arrow(parsed, rechunk=False)
    # Arrow treats an empty projection as a request for every column.
    return frame.drop(frame.columns) if columns == [] else frame


def unmatched_quote(block):
    """Check quote parity in fields that start with a quote after a tab."""
    pos = 0
    while (pos := block.find(b'"', pos)) >= 0:
        if not pos or block[pos - 1] != ord("\t"):
            pos += 1
            continue
        # Bound each search by the previous one. Single-byte searches are
        # faster than a regular expression over a long text field.
        end = len(block)
        for separator in (b"\n", b"\t", b"\r"):
            stop = block.find(separator, pos, end)
            if stop >= 0:
                end = stop
        if block.count(b'"', pos, end) % 2:
            return True
        pos = end
    return False


def _read_block(raw, size):
    block = raw.read(size)
    if block and not block.endswith(b"\n"):
        block += raw.readline()
    return block


def _blocks(raw, *, prefetch, block_size=None):
    # Decompress at most one block ahead while Polars parses the current one.
    size = _STREAM_BLOCK_SIZE if block_size is None else block_size
    block = _read_block(raw, size)
    with ThreadPoolExecutor(max_workers=1) as pool:
        while block:
            future = pool.submit(_read_block, raw, size) if prefetch else None
            yield block
            block = future.result() if prefetch else _read_block(raw, size)


def stream_tokens(archive, table, names):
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
            repair = raw.repair if table == "txt_notes" else None
            for block in _blocks(raw, prefetch=n_rows is None):
                try:
                    if table == "num_notes" and unmatched_quote(block):
                        raise ValueError("Unmatched quote in numeric notes")
                    frame = _parse_block(block, names, columns, repair=repair)
                except (ValueError, pl.exceptions.ComputeError) as exc:
                    raise ValueError(
                        f"Cannot stream {inner} in {archive.filename}. "
                        "Retry with streaming=False for parsing repairs."
                    ) from exc
                if n_rows is not None:
                    frame = frame.head(n_rows)
                    n_rows -= frame.height
                if predicate is not None:
                    frame = frame.filter(predicate)
                    if with_columns is not None:
                        frame = frame.select(with_columns)
                yield frame
                if n_rows == 0:
                    return

    return pl.io.plugins.register_io_source(
        source, schema=schema, validate_schema=True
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
            # Numeric conversion loses the leading zero in SEC dates such
            # as 02020630. Restore it for seven digits, as R's ymd() does.
            raw = (
                pl.when(raw.str.len_bytes() == 7)
                .then("0" + raw)
                .otherwise(raw)
            )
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
