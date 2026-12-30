"""Read SEC notes in batches and preserve one record per physical line."""

import io
import re
import tempfile
import warnings
from contextlib import ExitStack

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from ._scan import (
    ZONE,
    _blocks,
    _try_polars,
    arrow_batches,
    check_header,
    member_name,
    quoted_records,
    unmatched_quote,
)
from ._tables import NOTES_SPECS
from .convert import _arrow_table, _try_sink, _type_frame

_SMALL_BLOCK_SIZE = 8 << 20


class _UnmatchedQuote(Exception):
    """The member needs to be read with literal quotes."""


def _quoted_fields(column):
    indices = column.str.starts_with('"').arg_true()
    if not len(indices):
        return None
    values = column.gather(indices)
    odd = values.str.count_matches('"') % 2 == 1
    return indices, values, odd


def _literal_quote_rows(frame, offset):
    """Locate unmatched opening quotes after restoring physical records."""
    for column in frame:
        quoted = _quoted_fields(column)
        if quoted is not None:
            indices, _, odd = quoted
            yield from (indices.filter(odd) + offset + 2).to_list()


def _unquote_column(column, *, strict=False):
    # Interpret quotes within individual fields. Stray quotes in notes
    # must never absorb later SEC records.
    quoted = _quoted_fields(column)
    if quoted is None:
        return column
    indices, values, odd = quoted
    if odd.any():
        if strict:
            raise _UnmatchedQuote
        # A lazy scan cannot restart a query after returning a batch.
        # Keep malformed fields literal.
        indices = indices.filter(~odd)
        values = values.filter(~odd)
    # Strip unescaped quotes and retain doubled ones, as in readr.
    unquoted = values.str.slice(1).str.replace_all('"("?)', "$1")
    return column.scatter(indices, unquoted)


def _repair_rows(source, target, width):
    """Fold additional tabs into the final text field as in the R reader."""
    repaired = []
    for number, line in enumerate(source, 2):
        if line.count(b"\t") != width - 1 and line.strip():
            fields = line.rstrip(b"\r\n").split(b"\t", width - 1)
            fields[-1] = fields[-1].replace(b"\t", b" ")
            fields += [b""] * (width - len(fields))
            line = b"\t".join(fields) + b"\n"
            repaired.append(number)
        target.write(line)
    target.seek(0)
    return repaired


def _note_batches(source, names, mode, block_size):
    if not source.peek(1):
        return
    with arrow_batches(
        source, names, mode == "quoted", block_size=block_size
    ) as reader:
        for batch in reader:
            frame = pl.from_arrow(batch)
            if mode == "quoted":
                joined = frame.select(
                    pl.any_horizontal(
                        pl.all().str.contains("\n", literal=True)
                    )
                ).to_series()
                if joined.any():
                    raise _UnmatchedQuote
            elif mode == "fields":
                frame = pl.DataFrame(
                    [_unquote_column(c, strict=True) for c in frame]
                )
            yield frame


def _sink_batches(source, names, mode, block_size):
    """Parse regular blocks with Polars and diagnose ambiguous ones."""
    for block in _blocks(source, prefetch=True, block_size=block_size):
        frame = _try_polars(block, names)
        if frame is not None:
            yield frame
            continue

        # A query can repair individual fields. For a repository, a stray
        # quote must trigger a literal reread of the *whole* member, even
        # if earlier batches have already been written to the staged file.
        with io.BufferedReader(io.BytesIO(block)) as raw:
            yield from _note_batches(raw, names, mode, block_size)


def _write(
    source,
    path,
    table,
    metadata,
    block_size,
    *,
    mode="fields",
    repair=False,
):
    spec = NOTES_SPECS[table]
    names = spec["columns"].split()
    filename = metadata["dera_source_file"]
    check_header(source.readline(), names, metadata["dera_source_inner_file"])
    problems = []
    repairs = ["quote-fallback"] if mode == "literal" else []
    rows = 0
    initial = []
    with ExitStack() as stack:
        if repair:
            fixed = stack.enter_context(tempfile.TemporaryFile())
            initial = _repair_rows(source, fixed, len(names))
            source = fixed
            if initial:
                repairs.append("tab-repair")

        empty = pl.DataFrame(schema=dict.fromkeys(names, pl.String))
        schema = _arrow_table(
            _type_frame(empty, spec, [], table, filename)
        ).schema
        # Only the small filing index needs Arrow's timezone-aware schema.
        # Write that table once its final parsing metadata is known.
        if "datetime_cols" in spec:
            parts = []
            metadata.update(
                dera_datetime_columns=",".join(spec["datetime_cols"]),
                dera_datetime_timezone=ZONE,
            )
        else:
            writer = stack.enter_context(
                pq.ParquetWriter(
                    path,
                    schema,
                    version="2.4",
                    compression="snappy",
                    store_schema=False,
                )
            )
        for frame in _note_batches(source, names, mode, block_size):
            # Only the literal reread visits every physical record, including
            # quotes in later blocks or columns after the first failure.
            if mode == "literal":
                initial.extend(_literal_quote_rows(frame, rows))
            issues = []
            frame = _type_frame(frame, spec, issues, table, filename)
            if "datetime_cols" in spec:
                parts.append(_arrow_table(frame))
            else:
                writer.write_table(_arrow_table(frame))
            problems.extend(rows + i for i in issues)
            rows += frame.height

        first = sorted(problems + initial)
        metadata.update(
            dera_parse_problem_count=str(len(problems)),
            dera_parse_problem_rows=",".join(map(str, sorted(problems)[:50])),
            dera_initial_parse_problem_count=str(len(first)),
            dera_initial_parse_problem_rows=",".join(map(str, first[:50])),
            dera_parse_repairs=",".join(repairs),
        )
        if "datetime_cols" in spec:
            data = pa.concat_tables(parts) if parts else schema.empty_table()
            pq.write_table(
                data.replace_schema_metadata(metadata), path, version="2.4"
            )
        else:
            writer.add_key_value_metadata(metadata)
    if problems:
        warnings.warn(
            f"Parsing issues in {filename}, table {table}: {len(problems)} issue(s)"
        )
    return rows


def write_notes(archive, table, output, metadata, *, sink=False):
    """Use the same input block size for conversion and diagnostic retries."""
    if table not in {"txt_notes", "sub_notes"}:
        try:
            return _write_notes(
                archive, table, output, metadata, sink, _SMALL_BLOCK_SIZE
            )
        except pa.ArrowInvalid as exc:
            # A long record can cross two Arrow blocks. Retry this member
            # at the previous size without treating it as malformed data.
            if "straddles two block boundaries" not in str(exc):
                raise
    return _write_notes(archive, table, output, metadata, sink, 16 << 20)


def _write_notes(archive, table, output, metadata, sink, block_size):
    inner = member_name(archive, table)
    fields = metadata | {
        "dera_source_table": table,
        "dera_source_inner_file": inner,
    }
    # A quoted tab can be part of a field (e.g. a dimension label).
    # Try CSV quoting for those rows before repairing malformed records.
    modes = ("quoted",) if table == "dim_notes" else ("fields", "quoted")
    for mode in modes:
        try:
            if sink:
                sink = False
                spec = NOTES_SPECS[table]
                names = spec["columns"].split()
                with archive.open(inner) as source:
                    check_header(source.readline(), names, inner)
                    rows = _try_sink(
                        _sink_batches(source, names, mode, block_size),
                        output,
                        metadata,
                        spec,
                        table,
                        inner,
                    )
                if rows is not None:
                    return rows
                output.unlink(missing_ok=True)
            with archive.open(inner) as source:
                return _write(
                    source, output, table, fields, block_size, mode=mode
                )
        except _UnmatchedQuote:
            break
        except pa.ArrowInvalid as exc:
            if "CSV parse error" not in str(exc):
                raise
    with archive.open(inner) as source:
        return _write(
            source,
            output,
            table,
            fields,
            block_size,
            mode="literal",
            repair=bool(NOTES_SPECS[table].get("repair_tabs")),
        )


class NoteMember:
    """Repair only suspect blocks, before the checked CSV reader sees them."""

    def __init__(self, member, repairs):
        self.member = member
        self.repairs = repairs
        self.readline = member.readline
        spec = NOTES_SPECS[member.name.removesuffix(".tsv") + "_notes"]
        self.tab_columns = (
            spec["columns"].split() if spec.get("repair_tabs") else None
        )

    def read(self, n):
        block = self.member.read(n)
        if not block:
            return block
        if not block.endswith(b"\n"):
            block += self.member.readline()
        # The parser checks field counts. Handle stray quotes first, since
        # they can silently join physical lines.
        if self.member.name == "txt.tsv" and not unmatched_quote(block):
            return block
        return self.repair(block)

    def repair(self, block):
        if self.tab_columns:
            names = self.tab_columns
            rows = block.count(b"\n") + int(not block.endswith(b"\n"))
            if block.count(b"\t") != rows * (len(names) - 1):
                if quoted_records(io.BytesIO(block), names, rows):
                    return block
                target = io.BytesIO()
                fixed = _repair_rows(io.BytesIO(block), target, len(names))
                self.repairs["tabs"] += len(fixed)
                block = target.read()
        # A single opening quote can swallow many later lines in a
        # notes table, even when the number of tabs is exactly right.
        if unmatched_quote(block):
            return re.sub(rb'\t"[^\t\r\n]*', self.protect, block)
        return block

    def protect(self, match):
        field = match[0][1:]
        if field.count(b'"') % 2 == 0:
            return match[0]
        self.repairs["quotes"] += 1
        return b'\t"' + field.replace(b'"', b'""') + b'"'
