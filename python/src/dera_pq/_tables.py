"""Table names, token types and canonical archive names shared by both APIs."""

import json
import re
from collections.abc import Iterable
from importlib.resources import files

Names = str | Iterable[str]
SPECS = json.loads(files(__package__).joinpath("schema.json").read_text())
NOTES_SPECS = json.loads(
    files(__package__).joinpath("notes_schema.json").read_text()
)
TABLES = {"dera": tuple(SPECS), "dera_notes": tuple(NOTES_SPECS)}
PERIOD = {
    "dera": r"[0-9]{4}q[1-4]",
    "dera_notes": r"[0-9]{4}(?:q[1-4]|_(?:0[1-9]|1[0-2]))",
}
ZIP_SUFFIX = {"dera": r"\.zip", "dera_notes": r"_notes(?:_[0-9]+)?\.zip"}


def archive_info(file: str) -> tuple[str, str]:
    if isinstance(file, str):
        for dataset, pattern in PERIOD.items():
            match = re.fullmatch(f"({pattern})" + ZIP_SUFFIX[dataset], file)
            if match:
                return dataset, match[1]
    raise ValueError(
        f"Expected a standard SEC statement or notes ZIP filename: {file!r}"
    )


def names(values: Names, label: str) -> tuple[str, ...]:
    if isinstance(values, str):
        values = [values]
    result = tuple(values)
    if not result or not all(isinstance(n, str) and n for n in result):
        raise ValueError(f"Supply at least one valid name for {label}")
    return tuple(dict.fromkeys(result))


def selected_tables(dataset, tables):
    available = TABLES[dataset]
    if tables is None:
        return available
    selection = names(tables, "tables")
    if not set(selection).issubset(available):
        raise ValueError(
            f"Expected {dataset} tables from: " + ", ".join(available)
        )
    return selection


def conversion_tables(dataset, tables, strategy):
    if strategy not in ("auto", "memory", "tempfile"):
        raise ValueError("strategy must be 'auto', 'memory' or 'tempfile'")
    return selected_tables(dataset, tables)
