"""Convert one local quarterly archive. No network or R installation required."""

import csv
import io
import json
import os
import re
import tempfile
import warnings
from contextlib import nullcontext
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from time import perf_counter
from typing import Literal
from zipfile import ZipFile

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

SPECS = json.loads(files(__package__).joinpath("schema.json").read_text())
ZONE = "America/New_York"
BASE = "https://www.sec.gov/files/dera/data/financial-statement-data-sets/"
Strategy = Literal["memory", "tempfile"]


def dera_file_metadata(path: str | Path) -> dict[str, str]:
    """Read Arrow schema metadata, including both SEC revision fields."""
    metadata = pq.read_schema(path).metadata or {}
    return {k.decode(): v.decode() for k, v in metadata.items() if k != b"r"}


def _metadata(path, modified):
    if modified is None:
        # Read the R cache's DCF sidecar. Local mtime is not the SEC revision.
        sidecar = path.with_suffix(".zip.dcf")
        if sidecar.is_file():
            # write.dcf wraps long values (including the SEC URL) onto
            # indented continuation lines. read.dcf joins them with spaces.
            record = re.sub(r"\n[ \t]+", " ", sidecar.read_text())
            fields = dict(
                line.split(":", 1)
                for line in record.splitlines()
                if ":" in line and not line.startswith((" ", "\t"))
            )
            if fields.get("URL", "").strip() == BASE + path.name:
                modified = fields.get("Last-Modified", "").strip()
    iso = ""
    if modified:
        try:
            dt = datetime.strptime(modified, "%a, %d %b %Y %H:%M:%S GMT")
            iso = dt.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return {
        "dera_dataset": "dera",
        "dera_source_file": path.name,
        "dera_source_url": BASE + path.name,
        "last_modified": modified or "",
        "last_modified_utc": iso,
    }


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


def _scan(source, spec, tabs):
    names = spec["columns"].split()
    columns = dict.fromkeys(names, pl.String)
    # Preserve the tokens until after whitespace/NA handling so that a bad
    # numeric or logical value can be distinguished from a missing value.
    scan = pl.scan_csv(
        source, separator="\t", infer_schema=False, schema=columns
    )
    try:
        frame = scan.collect()
    except pl.exceptions.ComputeError:
        return _ragged(source, columns)

    # Polars silently pads short lines. Account for tabs inside quoted
    # fields before deciding whether to re-read a malformed table.
    extra = tabs - (frame.height + 1) * (len(names) - 1)
    if extra >= 0:
        extra -= sum(
            frame.select(pl.all().str.count_matches("\t").sum()).row(0)
        )
    if (
        extra
        or frame.select(pl.all_horizontal(pl.all().is_null()).any()).item()
    ):
        return _ragged(source, columns)
    return frame, []


def _cast(value, code):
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
        return value.cast(pl.Float64, strict=False)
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


def _parse(source, table, tabs, filename):
    spec = SPECS[table]
    frame, problems = _scan(source, spec, tabs)
    frame = frame.select(
        pl.all().str.strip_chars(" \t").replace(["", "NA"], None)
    )
    types = dict(zip(frame.columns, spec["col_types"], strict=True))
    typed = frame.with_columns(
        _cast(pl.col(name), code).alias(name)
        for name, code in types.items()
        if code != "c"
    )
    for name, code in types.items():
        if code == "d":
            tokens = frame[name]
            rare = tokens.str.contains(r"(?i)(e[+-]?[0-9]{3,}|infinity)$")
            indices = (rare & typed[name].is_not_null()).arg_true()
            if len(indices):
                values = [_extreme_double(t) for t in tokens.gather(indices)]
                typed = typed.with_columns(
                    typed[name].scatter(indices, values)
                )
        if (
            code != "c"
            and typed[name].null_count() != frame[name].null_count()
        ):
            invalid = typed[name].is_null() & frame[name].is_not_null()
            problems.extend((invalid.arg_true() + 2).to_list())
    del frame

    # Date conversion happens after readr has recorded parsing issues.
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
    result = typed.with_columns(**dates)
    for name in dates:
        failed = result[name].null_count() - typed[name].null_count()
        if failed:
            warnings.warn(
                f"{filename} {table}.{name}: {failed} failed to parse"
            )
    rows = ",".join(map(str, sorted(problems)[:50]))
    if problems:
        warnings.warn(
            f"Parsing issues in {filename}, table {table}: "
            f"{len(problems)} issue(s), rows {rows}"
        )
    metadata = {
        "dera_source_table": table,
        "dera_source_inner_file": f"{table}.txt",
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
    return result, metadata


def _write(frame, path, metadata):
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
    pq.write_table(
        table.cast(schema), path, version="2.4", compression="snappy"
    )


def _extract(member, path):
    if path is None:
        data = member.read()
        header = io.BytesIO(data).readline()
        return data, header, data.count(b"\t")
    header = member.readline()
    tabs = header.count(b"\t")
    with path.open("wb") as out:
        out.write(header)
        while chunk := member.read(4 << 20):
            tabs += chunk.count(b"\t")
            out.write(chunk)
    return path, header, tabs


def _convert(archive, destination, strategy, metadata):
    stats = {"extract": 0.0, "parse": 0.0, "write": 0.0, "rows": 0}
    paths = {}
    destination.mkdir(parents=True, exist_ok=True)
    with (
        ZipFile(archive) as z,
        tempfile.TemporaryDirectory(dir=destination) as stage,
    ):
        for table, spec in SPECS.items():
            inner = f"{table}.txt"
            if z.namelist().count(inner) != 1:
                raise ValueError(f"Expected exactly one {inner} in {archive}")
            scratch = (
                tempfile.TemporaryDirectory()
                if strategy == "tempfile"
                else nullcontext()
            )
            with scratch as tmp:
                path = Path(tmp) / inner if tmp else None
                start = perf_counter()
                with z.open(inner) as member:
                    source, header, tabs = _extract(member, path)
                stats["extract"] += perf_counter() - start
                if (
                    header.decode("utf-8-sig").rstrip("\r\n").split("\t")
                    != spec["columns"].split()
                ):
                    raise ValueError(f"Unexpected columns in {inner}")
                start = perf_counter()
                frame, fields = _parse(source, table, tabs, archive.name)
                stats["parse"] += perf_counter() - start
                stats["rows"] += frame.height
                del source
            output = destination / f"{table}_{archive.stem}.parquet"
            start = perf_counter()
            _write(frame, Path(stage) / output.name, metadata | fields)
            stats["write"] += perf_counter() - start
            del frame
            paths[table] = output
        for output in paths.values():
            (Path(stage) / output.name).replace(output)
    return paths, stats


def convert_dera_file(
    file: str | Path,
    data_dir: str | Path | None = None,
    *,
    last_modified: str | None = None,
    strategy: Strategy = "memory",
) -> dict[str, Path]:
    """Write all four tables from a local YYYYqN.zip and return their paths.

    data_dir defaults to DATA_DIR, then the working directory. last_modified
    is the SEC HTTP Last-Modified value. If omitted, read the R cache DCF
    when available, otherwise leave the revision unknown. Set strategy to
    'tempfile' to extract one member at a time under the system temp directory.
    """
    archive = Path(file).expanduser()
    if not re.fullmatch(r"[0-9]{4}q[1-4]\.zip", archive.name):
        raise ValueError(
            "Expected a standard YYYYqN.zip financial statement archive"
        )
    if strategy not in ("memory", "tempfile"):
        raise ValueError("strategy must be 'memory' or 'tempfile'")
    root = Path(data_dir or os.getenv("DATA_DIR") or ".").expanduser()
    paths, _ = _convert(
        archive, root / "dera", strategy, _metadata(archive, last_modified)
    )
    return paths
