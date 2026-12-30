"""Non-interactive command line for the shared DERA repository."""

import argparse
import json
import re
import sys
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from zipfile import BadZipFile

import httpx
import polars as pl

import dera_pq as dp

from . import _scan
from ._tables import PERIOD, TABLES, archive_info, selected_tables


def parser():
    cli = argparse.ArgumentParser(prog="dera-pq", description=__doc__)
    cli.add_argument("--version", action="version", version=version("dera-pq"))
    commands = cli.add_subparsers(dest="command", required=True)
    for name, help_text in {
        "guide": "Read the offline guide",
        "doctor": "Inspect configuration without contacting the SEC",
        "inventory": "List local Parquet periods",
        "check": "Check local Parquet footers for one period",
        "metadata": "Read a Parquet footer",
        "cached": "List local ZIPs",
        "available": "List ZIPs on the SEC website",
        "download": "Download or refresh a full ZIP",
        "convert": "Convert a local ZIP offline",
        "update": "Update selected Parquet tables for one SEC ZIP",
    }.items():
        cmd = commands.add_parser(name, help=help_text, description=help_text)
        if name == "guide":
            continue
        cmd.add_argument("--json", action="store_true", help="Emit JSON")
        if name in {"inventory", "check", "cached", "available"}:
            cmd.add_argument(
                "--dataset", choices=tuple(TABLES), default="dera"
            )
        if name == "check":
            cmd.add_argument("period")
        if name in {"metadata", "convert", "download", "update"}:
            cmd.add_argument("file")
        if name in {"inventory", "check", "convert", "update"}:
            cmd.add_argument("--data-dir", type=Path)
            cmd.add_argument(
                "--table",
                action="append",
                dest="tables",
                help="Repeat to select more tables",
            )
        if name in {"download", "update", "convert"}:
            cmd.add_argument(
                "--dry-run",
                action="store_true",
                help="Show destinations without network access or writes",
            )
            cmd.add_argument(
                "--archive",
                action="store_true",
                help={
                    "download": "Keep the previous ZIP and its metadata",
                    "convert": "Keep previous Parquet files",
                    "update": "Keep replaced Parquet files and cached ZIPs with their metadata",
                }[name],
            )
        if name == "update":
            cmd.add_argument(
                "--source",
                choices=("zip", "sec"),
                default="zip",
                help="Full ZIP (default) or individual members",
            )
            cmd.add_argument(
                "--force",
                action="store_true",
                help="Rebuild even when the revision matches",
            )
            cmd.add_argument(
                "--no-cache", action="store_true", help="Bypass the ZIP cache"
            )
    return cli


def execute(args):
    cmd = args.command
    if cmd == "doctor":
        try:
            dp.dera_user_agent()
            contact = True
        except ValueError:
            contact = False
        return {
            "version": version("dera-pq"),
            "field_counter": "rust" if _scan._count_rows else "python",
            "data_dir": dp.dera_data_dir().resolve(),
            "zip_dirs": {d: dp.dera_cache_dir(d).resolve() for d in TABLES},
            "user_agent_configured": contact,
        }
    if cmd == "metadata":
        return dp.dera_file_metadata(Path(args.file).expanduser())
    if cmd == "available":
        return dp.available_dera_files(args.dataset, quiet=True)
    if cmd == "cached":
        return dp.cached_dera(args.dataset)
    if cmd in {"inventory", "check"}:
        periods = dp.local_dera_periods(
            args.dataset, args.data_dir, tables=args.tables
        )
        if cmd == "inventory":
            return periods

        if not re.fullmatch(PERIOD[args.dataset], args.period):
            raise ValueError(f"Invalid {args.dataset} period: {args.period}")
        found = periods.filter(period=args.period)
        if found.height:
            return found.row(0, named=True)
        return {
            "period": args.period,
            "complete": False,
            "missing_tables": ", ".join(
                selected_tables(args.dataset, args.tables)
            ),
        }

    name = Path(args.file).name if cmd == "convert" else args.file
    dataset, period = archive_info(name)
    if cmd == "download":
        if args.dry_run:
            return {
                "zip": dp.dera_cache_dir(dataset) / name,
                "archive": args.archive,
            }
        return {
            "zip": dp.download_dera_file(
                name, archive=args.archive, quiet=True
            )
        }
    tables = selected_tables(dataset, args.tables)
    root = dp.dera_data_dir(args.data_dir)
    if args.dry_run:
        plan = {
            "file": args.file,
            "archive": args.archive,
            "outputs": {
                t: root / dataset / f"{t}_{period}.parquet" for t in tables
            },
        }
        if cmd == "update":
            plan.update(
                source=args.source,
                cache=not args.no_cache,
                force=args.force,
            )
        return plan
    if cmd == "convert":
        return dp.convert_dera_file(
            args.file, root, tables=tables, archive=args.archive
        )
    return dp.update_dera(
        root,
        files=name,
        tables=tables,
        source=args.source,
        force=args.force,
        cache=not args.no_cache,
        archive=args.archive,
        quiet=True,
    )


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "guide":
        print(files("dera_pq").joinpath("llms.txt").read_text(), end="")
        return 0
    try:
        result = execute(args)
        if isinstance(result, pl.DataFrame):
            if args.json:
                print(result.write_json())
            else:
                print(result.write_csv(), end="")
        else:
            print(
                json.dumps(
                    result, default=str, indent=None if args.json else 2
                )
            )
        return int(args.command == "check" and not result["complete"])
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        EOFError,
        BadZipFile,
        httpx.HTTPError,
        pl.exceptions.PolarsError,
    ) as error:
        message = str(error) or type(error).__name__
        print(
            json.dumps({"error": message})
            if args.json
            else f"dera-pq: {message}",
            file=sys.stderr,
        )
        return 2
