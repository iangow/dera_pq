import json
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from zipfile import ZipFile

import polars as pl
import pytest

import dera_pq as dp
from dera_pq.convert import BASE, SPECS

HERE = Path(__file__).resolve().parents[1]
MODIFIED = "Wed, 15 Nov 2023 21:46:14 GMT"


def make_archive(tmp_path, *, empty=False, broken=False):
    path = tmp_path / "2024q1.zip"
    with ZipFile(path, "w") as z:
        for table, spec in SPECS.items():
            names = spec["columns"].split()
            lines = ["\t".join(names)]
            if not empty:
                if table == "sub":
                    for accepted in [
                        "2024-01-04 15:01:02.0",
                        "2024-07-04 15:01:02.123",
                    ]:
                        row = {
                            "cik": "000123",
                            "name": '  A "quoted" name  ',
                            "period": "20231231",
                            "changed": "20210101",
                            "accepted": accepted,
                            "filed": "20240221",
                            "wksi": "1",
                            "detail": "0",
                            "fye": "0131",
                        }
                        lines.append("\t".join(row.get(k, "") for k in names))
                elif table == "num":
                    for value in [
                        "-1.125",
                        "1.2345e-7",
                        "9007199254740992",
                        "NA",
                        "Inf",
                        "-Inf",
                        "NaN",
                        "broken",
                        "1e309",
                        "1.23e-321",
                        "Infinity",
                        "-1.125",
                    ]:
                        lines.append(
                            f'a\tt\tv\t20240229\t0\tUSD\t"a\tb"\t\t{value}\t'
                        )
                elif table == "tag":
                    lines += [
                        't\tv\t1\t0\ttext\t\t\t"a ""label"""\t"doc\there"',
                        "u\tv\tT\tF\t\t\t\ttext\tmore\tfields",
                        "v\tv\tbad\t0",
                        'w\tv\t0\t1\t\t\t\tNA\t""',
                        'x\tv\t1\t1\t\t\t\ttext\t"unfinished',
                    ]
                elif table == "pre":
                    lines += [
                        "a\tbad\t1\tBS\t1\tH\tt\tv\t Name \t0",
                        "a\t2\t1\tBS\t1\tH\tt\tv\t Name \t0",
                    ]
                    if broken:
                        lines[0] += "\tunknown"
            z.writestr(f"{table}.txt", "\n".join(lines) + "\n")
    return path


@pytest.mark.parametrize("strategy", ["memory", "tempfile"])
def test_values_and_metadata(tmp_path, strategy, monkeypatch):
    path = make_archive(tmp_path)
    path.with_suffix(".zip.dcf").write_text(
        f"URL: {BASE}{path.name}\nLast-Modified: {MODIFIED}\n"
    )
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with pytest.warns(UserWarning, match="Parsing issues"):
        paths = dp.convert_dera_file(path, strategy=strategy)
    assert list(paths) == list(SPECS)
    for name, file in paths.items():
        assert file == tmp_path / "dera" / f"{name}_2024q1.parquet"
        assert pl.read_parquet(file).columns == SPECS[name]["columns"].split()
        meta = dp.dera_file_metadata(file)
        assert meta["last_modified_utc"] == "2023-11-15T21:46:14Z"
        assert meta["dera_source_file"] == path.name
        assert meta["dera_source_url"] == BASE + path.name
    sub = pl.read_parquet(paths["sub"])
    assert sub["period"][0] == date(2023, 12, 31)
    assert sub["name"][0] == 'A "quoted" name'
    assert sub["fye"][0] == "0131"
    assert sub["cik"].dtype == pl.Int32
    assert sub["accepted"].dt.convert_time_zone("UTC").to_list() == [
        datetime(2024, 1, 4, 20, 1, 2, tzinfo=UTC),
        datetime(2024, 7, 4, 19, 1, 2, 123000, tzinfo=UTC),
    ]
    num = pl.read_parquet(paths["num"])
    assert num["value"].null_count() == 3
    assert num["value"][8:11].to_list() == [1e307, 1.23e-305, None]
    assert num["value"][1] == 1.2345e-7
    assert num["segments"][0] == "a\tb"
    assert num.row(0) == num.row(-1)
    tag = pl.read_parquet(paths["tag"])
    assert tag["doc"].to_list() == [
        "doc\there",
        "more\tfields",
        None,
        None,
        "unfinished\n",
    ]
    assert tag["tlabel"][0] == 'a "label"'
    assert (
        dp.dera_file_metadata(paths["tag"])["dera_parse_problem_rows"]
        == "3,4,4,6"
    )
    assert (
        dp.dera_file_metadata(paths["num"])["dera_parse_problem_rows"]
        == "9,12"
    )


def test_empty_and_unknown_revision(tmp_path):
    files = dp.convert_dera_file(make_archive(tmp_path, empty=True), tmp_path)
    for path in files.values():
        assert pl.read_parquet(path).height == 0
        assert dp.dera_file_metadata(path)["last_modified_utc"] == ""


def test_bad_archive_leaves_existing_files(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    old = dp.convert_dera_file(make_archive(tmp_path, empty=True), tmp_path)
    with pytest.warns(UserWarning), pytest.raises(ValueError, match="columns"):
        dp.convert_dera_file(
            make_archive(tmp_path, broken=True), tmp_path, strategy="tempfile"
        )
    assert not list(scratch.iterdir())
    assert all(pl.read_parquet(p).height == 0 for p in old.values())
    assert sorted((tmp_path / "dera").iterdir()) == sorted(old.values())
    with pytest.raises(ValueError, match="standard"):
        dp.convert_dera_file("2024q1_notes.zip", tmp_path)


@pytest.mark.skipif(not shutil.which("Rscript"), reason="Rscript unavailable")
def test_r_contract(tmp_path):
    # This integration test needs the R package dependencies and jsonlite.
    r = ["Rscript", "--vanilla"]
    result = subprocess.check_output(
        r
        + [
            "-e",
            'source("../R/config.R"); cat(jsonlite::toJSON(dera_table_specs()))',
        ],
        cwd=HERE,
        text=True,
    )
    specs = json.loads(result)
    assert list(specs) == list(SPECS)
    for name, spec in SPECS.items():
        assert specs[name]["source"] == [name + ".txt"]
        assert specs[name]["col_types"] == [spec["col_types"]]
        for field in ("date_cols", "datetime_cols"):
            assert specs[name][field] == spec.get(field, [])
    archive = make_archive(tmp_path)
    subprocess.run(
        r
        + [
            "-e",
            """
        source("../R/config.R")
        source("../R/metadata.R")
        source("../R/convert.R")
        args <- commandArgs(TRUE)
        url <- paste0(dera_datasets("dera")$zip_base_url, basename(args[1]))
        .write_zip_cache_metadata(args[1], url, args[2])
        """,
            archive,
            MODIFIED,
        ],
        cwd=HERE,
        check=True,
    )
    bench = HERE / "benchmarks"
    subprocess.run(
        r
        + [
            bench / "reference.R",
            archive,
            tmp_path / "R",
            MODIFIED,
            "convert",
        ],
        check=True,
    )
    for strategy in ("tempfile", "memory"):
        with pytest.warns(UserWarning):
            dp.convert_dera_file(
                archive,
                tmp_path / strategy,
                strategy=strategy,
            )
    sys.path.insert(0, str(bench))
    from validate import validate

    assert validate(tmp_path, archive.name, MODIFIED) == 21
