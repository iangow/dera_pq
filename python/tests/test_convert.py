import json
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from zipfile import ZipExtFile, ZipFile

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from polars.testing import assert_frame_equal

import dera_pq as dp
from dera_pq._tables import NOTES_SPECS
from dera_pq.convert import BASE, SPECS

HERE = Path(__file__).resolve().parents[1]
MODIFIED = "Wed, 15 Nov 2023 21:46:14 GMT"


def make_archive(tmp_path, *, empty=False, broken=False, cik="000123"):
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
                            "cik": cik,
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


@pytest.mark.parametrize("strategy", ["auto", "memory", "tempfile"])
def test_values_and_metadata(tmp_path, strategy, monkeypatch):
    path = make_archive(tmp_path)
    path.with_suffix(".zip.dcf").write_text(
        f"URL: {BASE}{path.name}\nLast-Modified: {MODIFIED}\n"
    )
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with pytest.warns(UserWarning, match="Parsing issues"):
        paths = dp.convert_dera_file(path, strategy=strategy)
    assert list(paths) == list(SPECS)
    period = dp.local_dera_periods().row(0, named=True)
    assert period["complete"] and period["file"] == path.name
    assert period["last_modified_utc"] == "2023-11-15T21:46:14Z"
    for name, file in paths.items():
        assert file == tmp_path / "dera" / f"{name}_2024q1.parquet"
        assert pl.read_parquet(file).columns == SPECS[name]["columns"].split()
        meta = dp.dera_file_metadata(file)
        assert meta["last_modified_utc"] == "2023-11-15T21:46:14Z"
        assert meta["dera_source_file"] == path.name
        assert meta["dera_source_url"] == BASE + path.name
        assert "dera_converted_at_utc" not in meta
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
    period = dp.local_dera_periods(data_dir=tmp_path).row(0, named=True)
    assert period["complete"] and period["file"] == "2024q1.zip"
    assert period["last_modified_utc"] is None


def test_archive_reuses_only_identical_builds(tmp_path):
    path = make_archive(tmp_path)
    options = {"tables": "sub", "archive": True, "last_modified": MODIFIED}
    live = dp.convert_dera_file(path, tmp_path, **options)["sub"]
    first = live.read_bytes()
    folder = live.parent / "archive"
    assert not folder.exists()

    # The archive name uses the old revision, even if the ZIP has changed.
    dp.convert_dera_file(path, tmp_path, tables="sub", archive=True)
    saved = folder / "sub_2024q1_20231115T214614Z.parquet"
    assert saved.read_bytes() == first
    assert not dp.dera_file_metadata(live)["last_modified_utc"]
    dp.convert_dera_file(path, tmp_path, tables="sub", last_modified=MODIFIED)
    assert live.read_bytes() == first

    # The same SEC revision and file size do not guarantee the same bytes.
    make_archive(tmp_path, cik="000124")
    dp.convert_dera_file(path, tmp_path, **options)
    assert list(folder.iterdir()) == [saved]
    second = live.read_bytes()
    assert second != first and len(second) == len(first)
    assert dp.dera_file_metadata(live)["last_modified"] == MODIFIED
    dp.convert_dera_file(path, tmp_path, **options)
    (other,) = folder.glob("*/" + saved.name)
    assert saved.read_bytes() == first
    assert other.read_bytes() == second
    dp.convert_dera_file(path, tmp_path, **options)
    assert list(folder.glob("*/" + saved.name)) == [other]
    assert dp.load_dera("sub", data_dir=tmp_path).collect().height == 2


def test_archive_failure_leaves_all_tables(tmp_path, monkeypatch):
    path = make_archive(tmp_path, empty=True)
    files = dp.convert_dera_file(path, tmp_path, tables=["sub", "num"])
    old = {file: file.read_bytes() for file in files.values()}
    copy = shutil.copyfileobj

    def fail_second(source, target, **kwargs):
        if Path(source.name) == files["num"]:
            target.write(b"partial")
            raise OSError("copy failed")
        copy(source, target, **kwargs)

    monkeypatch.setattr(shutil, "copyfileobj", fail_second)
    with pytest.raises(OSError, match="copy failed"):
        dp.convert_dera_file(
            path, tmp_path, tables=["sub", "num"], archive=True
        )
    assert all(p.read_bytes() == data for p, data in old.items())
    folder = files["sub"].parent / "archive"
    assert not (folder / "num_2024q1_unknown_modified.parquet").exists()


def test_bad_archive_leaves_existing_files(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    old = dp.convert_dera_file(make_archive(tmp_path, empty=True), tmp_path)
    with pytest.warns(UserWarning), pytest.raises(ValueError, match="columns"):
        dp.convert_dera_file(
            make_archive(tmp_path, broken=True),
            tmp_path,
            strategy="tempfile",
            archive=True,
        )
    assert not list(scratch.iterdir())
    assert all(pl.read_parquet(p).height == 0 for p in old.values())
    assert sorted((tmp_path / "dera").iterdir()) == sorted(old.values())
    with pytest.raises(ValueError, match="standard"):
        dp.convert_dera_file("2024q5_notes.zip", tmp_path)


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
    for strategy in ("auto", "tempfile", "memory"):
        with pytest.warns(UserWarning):
            dp.convert_dera_file(
                archive,
                tmp_path / strategy,
                strategy=strategy,
            )
    sys.path.insert(0, str(bench))
    from validate import compare, validate

    assert validate(tmp_path, archive.name, MODIFIED) == 21
    for path in (tmp_path / "R" / "dera").glob("*.parquet"):
        compare(path, tmp_path / "auto" / "dera" / path.name)


def test_offline_subset_leaves_unselected_alone(tmp_path):
    old = dp.convert_dera_file(make_archive(tmp_path, empty=True), tmp_path)
    archive = make_archive(tmp_path, broken=True)
    files = dp.convert_dera_file(archive, tmp_path, tables=["sub"])
    assert files == {"sub": old["sub"]}
    assert pl.read_parquet(old["sub"]).height == 2
    for table in ("tag", "pre", "num"):
        assert pl.read_parquet(old[table]).is_empty()
    for selection in ([], ["pre", "num_notes"], "mistyped"):
        with pytest.raises(ValueError):
            dp.convert_dera_file(archive, tmp_path, tables=selection)


def make_notes(tmp_path, rows):
    archive = tmp_path / "2025_10_notes.zip"
    with ZipFile(archive, "w") as z:
        for table, records in rows.items():
            cols = NOTES_SPECS[table]["columns"].split()
            lines = ["\t".join(cols)]
            for record in records:
                lines.append("\t".join(record.get(col, "") for col in cols))
            z.writestr(
                table.removesuffix("_notes") + ".tsv", "\n".join(lines) + "\n"
            )
    return archive


@pytest.mark.skipif(not shutil.which("Rscript"), reason="Rscript unavailable")
@pytest.mark.parametrize("middle", ["another filing", "another\tfiling"])
def test_r_notes_recover_rows_and_exact_amounts(tmp_path, middle):
    records = {
        "num_notes": [
            {"adsh": "a", "footnote": '"open', "value": "68184366818436.0000"},
            {"adsh": "b", "value": "34038701741490.0000"},
            {"adsh": "c", "footnote": 'end"'},
        ],
        "tag_notes": [
            {"tag": "a", "doc": '"first'},
            {"tag": "b", "doc": 'end"'},
            {"tag": "c", "tlabel": '"next'},
        ],
        "txt_notes": [
            {"adsh": "a", "value": '"LIBOR'},
            {"adsh": "b", "value": middle},
            {"adsh": "c", "value": 'end"'},
        ],
    }
    archive = make_notes(tmp_path, records)
    subprocess.run(
        [
            "Rscript",
            "--vanilla",
            HERE / "benchmarks" / "reference.R",
            archive,
            tmp_path / "R",
            MODIFIED,
            "convert",
            *records,
        ],
        check=True,
    )
    paths = dp.convert_dera_file(
        archive, tmp_path / "py", tables=records, last_modified=MODIFIED
    )
    for table, path in paths.items():
        reference = tmp_path / "R" / "dera_notes" / path.name
        actual = pl.read_parquet(path)
        key = "tag" if table == "tag_notes" else "adsh"
        assert actual[key].to_list() == ["a", "b", "c"]
        assert_frame_equal(
            pl.read_parquet(reference), actual, check_exact=True
        )
        streamed = dp.read_dera_zip(archive, table=table, streaming=True)
        assert_frame_equal(streamed, actual, check_exact=True)
        left, right = map(dp.dera_file_metadata, (reference, path))
        assert "dera_converted_at_utc" not in right
        assert left == right
        if table == "tag_notes":
            assert right["dera_initial_parse_problem_rows"] == "2,4"
        if table == "txt_notes" and "\t" in middle:
            assert right["dera_initial_parse_problem_rows"] == "2,3"


@pytest.mark.parametrize("strategy", ["auto", "memory"])
def test_quote_only_diagnostics_span_batches(tmp_path, monkeypatch, strategy):
    # More than 50 issues spread across columns and several input batches.
    monkeypatch.setattr("dera_pq._notes._SMALL_BLOCK_SIZE", 128)
    records = [
        {"tag": str(i), "doc" if i % 2 else "tlabel": '"open'}
        for i in range(1, 54)
    ]
    records.insert(2, {"tag": "ok", "doc": '"a ""balanced"" phrase"'})
    archive = make_notes(tmp_path, {"tag_notes": records})
    path = dp.convert_dera_file(
        archive, tmp_path, tables="tag_notes", strategy=strategy
    )["tag_notes"]
    meta = dp.dera_file_metadata(path)
    assert meta["dera_parse_repairs"] == "quote-fallback"
    assert meta["dera_parse_problem_count"] == "0"
    assert meta["dera_initial_parse_problem_count"] == "53"
    assert meta["dera_initial_parse_problem_rows"] == ",".join(
        str(i) for i in range(2, 53) if i != 4
    )
    assert pl.read_parquet(path)["doc"][2] == '"a ""balanced"" phrase"'


@pytest.mark.parametrize("strategy", ["auto", "memory"])
def test_mixed_note_problems_use_physical_lines(tmp_path, strategy):
    values = [
        "a\tb",
        '"LIBOR',
        "middle",
        'end"',
        "c\td",
        '"balanced"',
        '"second',
        'close"',
        "e\tf",
    ]
    archive = make_notes(
        tmp_path, {"txt_notes": [{"value": v} for v in values]}
    )
    path = dp.convert_dera_file(
        archive, tmp_path, tables="txt_notes", strategy=strategy
    )["txt_notes"]
    meta = dp.dera_file_metadata(path)
    assert meta["dera_initial_parse_problem_count"] == "5"
    assert meta["dera_initial_parse_problem_rows"] == "2,3,6,8,10"
    assert meta["dera_parse_repairs"] == "quote-fallback,tab-repair"
    assert meta["dera_parse_problem_count"] == "0"
    assert pl.read_parquet(path)["value"].to_list() == [
        v.replace("\t", " ") for v in values
    ]


def test_sink_keeps_arrow_schema_and_diagnostics(tmp_path, monkeypatch):
    path = make_archive(tmp_path)
    expected = dp.convert_dera_file(
        path,
        tmp_path / "old",
        tables="sub",
        strategy="memory",
        last_modified=MODIFIED,
    )["sub"]

    def no_retry(*args):
        pytest.fail("Clean statements should use the sink")

    monkeypatch.setattr("dera_pq.convert._parse", no_retry)
    actual = dp.convert_dera_file(
        path, tmp_path, tables="sub", last_modified=MODIFIED
    )["sub"]
    assert pq.read_schema(actual).equals(
        pq.read_schema(expected), check_metadata=True
    )
    assert dp.dera_file_metadata(actual) == dp.dera_file_metadata(expected)
    assert pq.read_table(actual).equals(pq.read_table(expected))


def test_clean_quoted_tab_does_not_require_a_retry(tmp_path, monkeypatch):
    path = tmp_path / "2024q1.zip"
    header = SPECS["num"]["columns"].replace(" ", "\t")
    with ZipFile(path, "w") as z:
        z.writestr(
            "num.txt", header + '\na\tt\tv\t20240331\t0\tUSD\t"a\tb"\t\t1\t\n'
        )

    def no_retry(*args):
        pytest.fail("A quoted tab is valid")

    monkeypatch.setattr("dera_pq.convert._parse", no_retry)
    out = dp.convert_dera_file(path, tmp_path, tables="num")["num"]
    assert pl.read_parquet(out)["segments"].item() == "a\tb"


def test_sink_retries_if_arrow_metadata_is_missing(tmp_path, monkeypatch):
    path = make_archive(tmp_path)
    original = pl.LazyFrame.sink_parquet

    def omit_metadata(frame, staged, **kwargs):
        kwargs.pop("metadata")
        return original(frame, staged, **kwargs)

    monkeypatch.setattr(pl.LazyFrame, "sink_parquet", omit_metadata)
    out = dp.convert_dera_file(
        path, tmp_path, tables="sub", last_modified=MODIFIED
    )["sub"]
    assert dp.dera_file_metadata(out)["last_modified"] == MODIFIED
    assert pq.read_schema(out).field("adsh").type == pa.string()


@pytest.mark.parametrize("strategy", ["auto", "memory"])
def test_notes_input_block_sizes(tmp_path, monkeypatch, strategy):
    from dera_pq import _notes

    rows = {
        table: [{spec["columns"].split()[0]: "a"}]
        for table, spec in NOTES_SPECS.items()
    }
    archive = make_notes(tmp_path, rows)
    sizes = {}
    original = _notes._blocks if strategy == "auto" else _notes.arrow_batches

    def record(source, *args, block_size, **kwargs):
        sizes[source.name] = block_size
        return original(source, *args, block_size=block_size, **kwargs)

    if strategy == "auto":
        monkeypatch.setattr(_notes, "_blocks", record)

        def no_retry(*args, **kwargs):
            pytest.fail("Expected clean notes to use the shared Polars parser")

        monkeypatch.setattr(_notes, "arrow_batches", no_retry)
    else:
        monkeypatch.setattr(_notes, "arrow_batches", record)
    dp.convert_dera_file(archive, tmp_path, strategy=strategy)
    assert sizes == {
        "cal.tsv": 8 << 20,
        "dim.tsv": 8 << 20,
        "num.tsv": 8 << 20,
        "pre.tsv": 8 << 20,
        "ren.tsv": 8 << 20,
        "tag.tsv": 8 << 20,
        "sub.tsv": 16 << 20,
        "txt.tsv": 16 << 20,
    }


@pytest.mark.parametrize("table", ["sub", "num_notes"])
def test_conversion_and_queries_share_parser(tmp_path, monkeypatch, table):
    from dera_pq import _scan

    archive = (
        make_archive(tmp_path)
        if table == "sub"
        else make_notes(tmp_path, {table: [{"adsh": "a", "footnote": '"hi"'}]})
    )
    calls = []
    parse = _scan._polars_block

    def trace(data, names, columns):
        calls.append((data, names))
        return parse(data, names, columns)

    monkeypatch.setattr(_scan, "_polars_block", trace)
    file = dp.convert_dera_file(archive, tmp_path, tables=table)[table]
    query = dp.read_dera_zip(archive, table=table, streaming=True)
    assert len(calls) == 2 and calls[0] == calls[1]
    assert_frame_equal(pl.read_parquet(file), query, check_exact=True)


def test_sink_retries_entire_member_on_late_quote(tmp_path, monkeypatch):
    from dera_pq import _notes

    quoted = '"This entire footnote was quoted in the original SEC file."'
    archive = make_notes(
        tmp_path,
        {
            "num_notes": [
                {"footnote": quoted},
                {"footnote": '"SBC" stands for share-based compensation.'},
                {"footnote": '"open'},
                {"footnote": 'end"'},
            ],
            "cal_notes": [{"adsh": "second table"}],
        },
    )
    # Put the unmatched quote in a later block, after some rows have
    # already been sent to the sink. The problem line is member-relative.
    monkeypatch.setattr(_notes, "_SMALL_BLOCK_SIZE", 64)
    opened = []
    original_open = ZipFile.open

    def record(z, member, *args, **kwargs):
        opened.append(member)
        return original_open(z, member, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", record)
    options = {"tables": ["cal_notes", "num_notes"], "last_modified": MODIFIED}
    actual = dp.convert_dera_file(archive, tmp_path, **options)
    assert opened == ["cal.tsv", "num.tsv", "num.tsv"]
    expected = dp.convert_dera_file(
        archive, tmp_path / "old", strategy="memory", **options
    )
    assert (
        actual["num_notes"].read_bytes() == expected["num_notes"].read_bytes()
    )
    meta = dp.dera_file_metadata(actual["num_notes"])
    assert meta["dera_parse_repairs"] == "quote-fallback"
    assert meta["dera_initial_parse_problem_rows"] == "4"
    assert meta["dera_parse_problem_count"] == "0"
    assert pl.read_parquet(actual["num_notes"])["footnote"].to_list() == [
        quoted,
        '"SBC" stands for share-based compensation.',
        '"open',
        'end"',
    ]


@pytest.mark.parametrize("strategy", ["auto", "memory"])
def test_large_note_record_crosses_block_boundaries(
    tmp_path, monkeypatch, strategy
):
    from dera_pq import _notes

    monkeypatch.setattr(_notes, "_SMALL_BLOCK_SIZE", 128)
    values = ["first", "x" * 300, "last"]
    archive = make_notes(
        tmp_path, {"num_notes": [{"footnote": value} for value in values]}
    )
    out = dp.convert_dera_file(
        archive, tmp_path, tables="num_notes", strategy=strategy
    )["num_notes"]
    assert pl.read_parquet(out)["footnote"].to_list() == values
    meta = dp.dera_file_metadata(out)
    assert meta["dera_parse_repairs"] == ""
    assert meta["dera_initial_parse_problem_count"] == "0"


def test_leading_zero_in_numeric_date(tmp_path):
    # EquipmentDeposits in the August 2026 notes has a year of 0202.
    archive = make_notes(tmp_path, {"num_notes": [{"ddate": "02020630"}]})
    expected = [date(202, 6, 30)]
    for streaming in (False, True):
        df = dp.read_dera_zip(archive, table="num_notes", streaming=streaming)
        assert df["ddate"].to_list() == expected
    path = dp.convert_dera_file(archive, tmp_path, tables="num_notes")
    assert pl.read_parquet(path["num_notes"])["ddate"].to_list() == expected


def test_invalid_typed_note_retries_with_diagnostics(tmp_path):
    path = make_notes(
        tmp_path, {"num_notes": [{"value": "NA"}, {"value": "bad"}]}
    )
    with pytest.warns(UserWarning, match="1 issue") as warnings:
        out = dp.convert_dera_file(path, tmp_path, tables="num_notes")[
            "num_notes"
        ]
    assert len(warnings) == 1
    meta = dp.dera_file_metadata(out)
    assert meta["dera_parse_problem_count"] == "1"
    assert meta["dera_parse_problem_rows"] == "3"
    assert meta["dera_initial_parse_problem_rows"] == "3"


def test_sink_write_error_does_not_replace_or_archive(tmp_path, monkeypatch):
    path = make_archive(tmp_path)
    out = dp.convert_dera_file(path, tmp_path, tables="sub")["sub"]
    old = out.read_bytes()

    def fail(frame, staged, **kwargs):
        staged.write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(pl.LazyFrame, "sink_parquet", fail)
    with pytest.raises(OSError, match="disk full"):
        dp.convert_dera_file(path, tmp_path, tables="sub", archive=True)
    assert list(out.parent.iterdir()) == [out]
    assert out.read_bytes() == old


def test_notes_subset_preserves_rows_and_text(tmp_path):
    rows = {
        "num_notes": [
            {"adsh": "first", "ddate": "20240331", "footnote": '"unclosed'},
            {"adsh": "second", "value": "2.5", "footnote": 'end"'},
        ],
        "txt_notes": [{"adsh": "a", "value": "text\twith\ttabs"}],
        "dim_notes": [{"dimhash": "a", "segments": '"first\tsecond"'}],
        "sub_notes": [{"adsh": "a", "accepted": "2024-07-04 15:01:02.123"}],
    }
    archive = make_notes(tmp_path, rows)
    files = dp.convert_dera_file(
        archive, tmp_path, tables=rows.keys(), last_modified=MODIFIED
    )
    assert list(files) == list(rows)
    num = dp.load_dera("num_notes", "2025_10", data_dir=tmp_path).collect()
    assert num["adsh"].to_list() == ["first", "second"]
    assert num["ddate"][0] == date(2024, 3, 31)
    assert num["value"][1] == 2.5
    assert num["footnote"].to_list() == ['"unclosed', 'end"']
    assert (
        dp.dera_file_metadata(files["num_notes"])["dera_parse_repairs"]
        == "quote-fallback"
    )
    assert (
        pl.read_parquet(files["dim_notes"])["segments"].item()
        == "first\tsecond"
    )
    assert (
        pl.read_parquet(files["txt_notes"])["value"].item() == "text with tabs"
    )
    meta = dp.dera_file_metadata(files["txt_notes"])
    assert "tab-repair" in meta["dera_parse_repairs"]
    assert meta["dera_source_inner_file"] == "txt.tsv"
    assert meta["last_modified_utc"] == "2023-11-15T21:46:14Z"
    assert pl.read_parquet(files["sub_notes"])[
        "accepted"
    ].dt.convert_time_zone("UTC").item() == datetime(
        2024, 7, 4, 19, 1, 2, 123000, tzinfo=UTC
    )
    with pytest.raises(ValueError, match="cal.tsv"):
        dp.convert_dera_file(
            make_notes(tmp_path, {"num_notes": []}),
            tmp_path,
            tables=["num_notes", "cal_notes"],
        )
    assert pl.read_parquet(files["num_notes"]).height == 2


@pytest.mark.skipif(not shutil.which("Rscript"), reason="Rscript unavailable")
def test_r_notes_contract():
    output = subprocess.check_output(
        [
            "Rscript",
            "--vanilla",
            "-e",
            'source("../R/config.R"); cat(jsonlite::toJSON(dera_notes_table_specs()))',
        ],
        cwd=HERE,
        text=True,
    )
    specs = json.loads(output)
    assert list(specs) == list(NOTES_SPECS)
    for name, spec in NOTES_SPECS.items():
        assert specs[name]["source"] == [name.removesuffix("_notes") + ".tsv"]
        assert specs[name]["col_types"] == [spec["col_types"]]
        assert specs[name]["repair_tabs"] == [spec.get("repair_tabs", False)]
        for field in ("date_cols", "datetime_cols"):
            assert specs[name][field] == spec.get(field, [])


def test_direct_zip_readers(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "unused"))
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    cache = dp.dera_cache_dir()
    cache.mkdir()
    archive = make_archive(cache, empty=True)
    empty = dp.read_dera_zip(archive)
    assert list(empty) == list(SPECS)
    assert all(df.is_empty() for df in empty.values())

    # The broken 'pre' header must not be read when only 'sub' is selected.
    archive = make_archive(cache, broken=True)
    with dp.scan_dera_zip(archive.name, tables=["sub", "sub"]) as scans:
        assert list(scans) == ["sub"]
        assert isinstance(scans["sub"], pl.LazyFrame)
        assert [f.name for f in scratch.glob("*/*")] == ["sub.txt"]
        dates = (
            scans["sub"]
            .filter(pl.col("cik") == 123)
            .select("period", "accepted")
            .collect()
        )
        assert dates["period"].to_list() == [date(2023, 12, 31)] * 2
        assert dates["accepted"].dtype.time_zone == "America/New_York"
    assert not list(scratch.iterdir())
    frames = dp.read_dera_zip(archive, tables="sub")
    assert frames["sub"].select("period", "accepted").equals(dates)
    assert not (tmp_path / "unused").exists()
    with pytest.raises(ValueError, match="columns"):
        dp.read_dera_zip(archive, tables=["sub", "pre"])
    with pytest.raises(ValueError, match="tables"):
        dp.read_dera_zip(archive, tables=["num_notes"])
    with pytest.raises(ValueError, match="tables"):
        dp.read_dera_zip(archive, tables=[])
    with (
        pytest.raises(RuntimeError),
        dp.scan_dera_zip(archive, tables=["sub"]),
    ):
        raise RuntimeError("user query failed")
    assert not list(scratch.iterdir())


def test_statement_scans_match_conversion(tmp_path):
    # Include ragged records, quoted tabs and out-of-range exponents.
    archive = make_archive(tmp_path)
    with pytest.warns(UserWarning, match="Parsing issues"):
        paths = dp.convert_dera_file(archive, tmp_path)
    with pytest.warns(UserWarning, match="table tag"):
        direct = dp.read_dera_zip(archive)
    for table, path in paths.items():
        assert_frame_equal(
            direct[table], pl.read_parquet(path), check_exact=True
        )


def test_valid_quoted_tabs_stay_lazy(tmp_path, monkeypatch):
    archive = make_archive(tmp_path)

    def unexpected_collect(*args, **kwargs):
        pytest.fail("A quoted tab should not force an eager read")

    monkeypatch.setattr(pl.LazyFrame, "collect", unexpected_collect)
    with dp.scan_dera_zip(archive, table=["num"]) as num:
        assert isinstance(num, pl.LazyFrame)


@pytest.mark.parametrize("streaming", [False, True])
def test_quoted_notes_match_conversion(tmp_path, streaming):
    data = {
        "txt_notes": [{"value": '"a\tb"'}],
        "num_notes": [{"value": '"2.5"', "ddate": '"20240331"'}],
    }
    archive = make_notes(tmp_path, data)
    frames = dp.read_dera_zip(archive, tables=data, streaming=streaming)
    assert frames["txt_notes"]["value"].item() == "a\tb"
    assert frames["num_notes"]["value"].item() == 2.5
    paths = dp.convert_dera_file(archive, tmp_path, tables=data)
    for table, path in paths.items():
        assert_frame_equal(
            frames[table], pl.read_parquet(path), check_exact=True
        )


def test_notes_zip_readers(tmp_path):
    archive = make_notes(
        tmp_path,
        {
            "num_notes": [
                {"adsh": "1", "ddate": "20231231", "footnote": '"unfinished'},
                {"adsh": "2", "value": "2.25", "footnote": '"literal"'},
            ],
            "txt_notes": [{"adsh": "2", "value": "a\tb\tc"}],
            "dim_notes": [{"segments": '"a\tb"'}],
            "tag_notes": [{"tag": "a", "tlabel": '"a ""word"""'}],
        },
    )
    selection = ["num_notes", "dim_notes", "txt_notes", "tag_notes"]
    frames = dp.read_dera_zip(archive, tables=selection)
    assert list(frames) == selection
    assert frames["num_notes"]["footnote"].to_list() == [
        '"unfinished',
        '"literal"',
    ]
    assert frames["txt_notes"]["value"].item() == "a b c"
    assert frames["dim_notes"]["segments"].item() == "a\tb"
    assert frames["tag_notes"]["tlabel"].item() == 'a "word"'
    assert not list(tmp_path.rglob("*.parquet"))
    paths = dp.convert_dera_file(archive, tmp_path, tables=selection)
    for table, path in paths.items():
        assert pl.read_parquet(path).equals(frames[table])
    with pytest.raises(ValueError, match="cal.tsv"):
        dp.read_dera_zip(archive, tables="cal_notes")


@pytest.mark.parametrize("name", ["sub", ["sub"]])
def test_single_zip_table(tmp_path, monkeypatch, name):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    archive = make_archive(tmp_path, broken=True)
    with dp.scan_dera_zip(archive, table=name) as sub:
        assert isinstance(sub, pl.LazyFrame)
        assert [f.name for f in scratch.glob("*/*")] == ["sub.txt"]
        selected = sub.filter(pl.col("cik") == 123).collect()
    assert not list(scratch.iterdir())
    assert selected.height == 2
    assert dp.read_dera_zip(archive, table=name).equals(selected)
    assert dp.read_dera_zip(archive, tables=["sub"])["sub"].equals(selected)
    with pytest.raises(RuntimeError), dp.scan_dera_zip(archive, table=name):
        raise RuntimeError("user query failed")
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("streaming", [False, True])
def test_zip_filter_uses_cleaned_keys(tmp_path, streaming):
    archive = make_notes(
        tmp_path,
        {
            "txt_notes": [
                {"adsh": "first", "tag": '"TradingSymbol"', "value": "  XYZ "},
                {"adsh": "second", "tag": " TradingSymbol ", "value": "ABC"},
                {"adsh": "third", "tag": "Other", "value": "ignore"},
            ]
        },
    )
    with dp.scan_dera_zip(
        archive, table="txt_notes", streaming=streaming
    ) as txt:
        symbols = txt.filter(pl.col("tag") == "TradingSymbol").select("value")
        assert symbols.collect(engine="streaming")["value"].to_list() == [
            "XYZ",
            "ABC",
        ]
    frame = dp.read_dera_zip(archive, table="txt_notes")
    assert frame.columns == NOTES_SPECS["txt_notes"]["columns"].split()
    assert frame["value"].to_list() == ["XYZ", "ABC", "ignore"]


def test_stream_filters_before_converting_amounts(tmp_path, monkeypatch):
    from dera_pq import _scan

    rows = [
        {"adsh": "a", "tag": "other", "qtrs": "4", "value": "1"},
        {"adsh": "b", "tag": "cost", "qtrs": "4", "value": "2"},
        {"adsh": "a", "tag": "cost", "qtrs": "1", "value": "3"},
        {"adsh": " a ", "tag": " cost ", "qtrs": " 4 ", "value": "4.5"},
        {"adsh": "a", "tag": "cost", "qtrs": "4", "value": "NA"},
    ]
    archive = make_notes(tmp_path, {"num_notes": rows})
    original = _scan._as_double
    converted = []

    def trace(tokens):
        converted.extend(tokens.to_list())
        return original(tokens)

    monkeypatch.setattr(_scan, "_as_double", trace)
    monkeypatch.setattr(_scan, "_STREAM_BLOCK_SIZE", 48)
    with dp.scan_dera_zip(archive, table="num_notes", streaming=True) as notes:
        amounts = (
            notes.filter(pl.col("tag") == "cost")
            .filter(pl.col("adsh") == "a", pl.col("qtrs") == 4)
            .select("value")
            .collect(engine="streaming")
        )
    assert amounts["value"].to_list() == [4.5, None]
    assert converted == ["4.5", None]


def test_stream_numeric_blocks_preserve_long_rows(tmp_path, monkeypatch):
    from dera_pq import _scan

    rows = [
        {"adsh": str(i), "tag": "item", "value": str(i), "footnote": text}
        for i, text in enumerate(["first", "x" * 500, "last"])
    ]
    archive = make_notes(tmp_path, {"num_notes": rows})
    expected = dp.read_dera_zip(archive, table="num_notes")
    monkeypatch.setattr(_scan, "_STREAM_BLOCK_SIZE", 128)
    actual = dp.read_dera_zip(archive, table="num_notes", streaming=True)
    assert_frame_equal(actual, expected, check_exact=True)


def test_stream_numeric_blocks_check_filtered_rows(tmp_path, monkeypatch):
    from dera_pq import _scan

    path = tmp_path / "2024q1_notes.zip"
    header = NOTES_SPECS["num_notes"]["columns"].replace(" ", "\t")
    row = "a\tkeep" + "\t" * 14 + "\n"
    with ZipFile(path, "w") as z:
        z.writestr("num.tsv", header + "\n" + row * 20 + "b\tskip\n")
    monkeypatch.setattr(_scan, "_STREAM_BLOCK_SIZE", 128)
    with (
        dp.scan_dera_zip(path, table="num_notes", streaming=True) as notes,
        pytest.raises(ValueError, match="Cannot stream"),
    ):
        notes.filter(pl.col("tag") == "keep").select("value").collect()


def test_stream_polars_preserves_tokens_and_projection(monkeypatch):
    from dera_pq import _scan

    def no_retry(*args, **kwargs):
        pytest.fail("Regular blocks should only need Polars")

    monkeypatch.setattr(_scan, "arrow_batches", no_retry)
    block = b'a\t\t"one\ttwo"\r\nb\t\t"three ""words"""'
    names = ["id", "blank", "text"]
    frame = _scan._parse_block(block, names, ["text", "blank"])
    assert frame.columns == ["text", "blank"]
    assert frame.rows() == [("one\ttwo", ""), ('three "words"', "")]
    assert _scan._parse_block(block, names, []).shape == (2, 0)


@pytest.mark.parametrize("columns", [None, ["id"], []])
def test_stream_detects_offsetting_width_errors(columns):
    from dera_pq import _scan

    # These rows have the right total number of tabs but the wrong widths.
    block = b"a\t1\t2\nb\t3\nc\t4\t5\textra\n"
    with pytest.raises(pa.ArrowInvalid, match="CSV parse error"):
        _scan._parse_block(block, ["id", "x", "y"], columns)


def test_stream_rechecks_repaired_numeric_quotes(tmp_path, monkeypatch):
    from dera_pq._notes import NoteMember

    # Simulate a repair that left the stray quote in the input.
    monkeypatch.setattr(NoteMember, "repair", lambda self, block: block)
    archive = make_notes(tmp_path, {"num_notes": [{"footnote": '"open'}]})
    with pytest.raises(ValueError, match="Cannot stream") as error:
        dp.read_dera_zip(archive, table="num_notes", streaming=True)
    assert "Unmatched quote in numeric notes" in str(error.value.__cause__)


def test_stream_rejects_quoted_newline():
    from dera_pq import _scan

    block = b'a\t"two\nlines"\n'
    names = ["id", "text"]
    with pytest.raises(ValueError, match="number of SEC records"):
        _scan._parse_block(block, names, None)


def test_stream_preserves_quotes_after_a_quoted_phrase(tmp_path):
    # A 2014 Q2 numeric footnote begins with one quoted phrase and
    # includes a second one later in the same field.
    records = [
        {"adsh": "a", "footnote": '"Assets" in Note 4 "Goodwill"'},
        {"adsh": "b", "footnote": 'a "literal" quote'},
    ]
    path = make_notes(tmp_path, {"num_notes": records})
    with dp.scan_dera_zip(path, table="num_notes", streaming=True) as data:
        assert data.select("footnote", "adsh").collect().rows() == [
            ('Assets in Note 4 "Goodwill"', "a"),
            ('a "literal" quote', "b"),
        ]
        assert data.select(pl.len()).collect().item() == 2


@pytest.mark.parametrize("suffix", [b"", b"\textra"])
def test_stream_checks_unselected_fields(tmp_path, suffix):
    # Projecting the first column must not hide a missing or extra field.
    path = tmp_path / "2024q1.zip"
    names = SPECS["num"]["columns"].split()
    row = b"a" + b"\t" * (len(names) - 1)
    bad = row + suffix if suffix else row[:-1]
    with ZipFile(path, "w") as z:
        header = "\t".join(names).encode()
        z.writestr("num.txt", b"\n".join([header, row, bad]))
    with (
        dp.scan_dera_zip(path, table="num", streaming=True) as data,
        pytest.raises(ValueError, match="Cannot stream"),
    ):
        data.select("adsh").collect()


def test_streaming_is_lazy_and_reusable(tmp_path, monkeypatch):
    archive = make_archive(tmp_path)
    expected = dp.read_dera_zip(archive, table="num")
    with ZipFile(archive) as z:
        size = z.getinfo("num.txt").file_size
    reads = []
    original = ZipExtFile.read

    def record_read(member, n=-1):
        assert n >= 0
        data = original(member, n)
        reads.append((member.name, len(data)))
        return data

    def no_scratch(*args, **kwargs):
        pytest.fail("Streaming should not extract temporary files")

    monkeypatch.setattr(ZipExtFile, "read", record_read)
    monkeypatch.setattr("dera_pq.zip.TemporaryDirectory", no_scratch)
    monkeypatch.setattr("dera_pq._scan._STREAM_BLOCK_SIZE", 23)
    with dp.scan_dera_zip(
        archive, tables=["num", "sub"], streaming=True
    ) as data:
        num = data["num"]
        assert num.collect_schema() == expected.schema
        assert not reads
        first = num.select("segments", "value").head(1)
        assert_frame_equal(
            first.collect(engine="streaming"),
            expected.select("segments", "value").head(1),
        )
        assert 0 < sum(n for _, n in reads) < size
        assert_frame_equal(num.collect(), expected, check_exact=True)
        assert {name for name, n in reads} == {"num.txt"}
        assert data["sub"].filter(pl.col("cik") == 123).collect().height == 2
    assert not list(tmp_path.rglob("*.parquet"))


def test_streaming_parallel_members(tmp_path, monkeypatch):
    archive = make_archive(tmp_path)
    selection = ["sub", "num"]
    expected = dp.read_dera_zip(archive, tables=selection)
    # Force several blocks per member and avoid splitting quoted tabs.
    monkeypatch.setattr("dera_pq._scan._STREAM_BLOCK_SIZE", 23)
    with dp.scan_dera_zip(archive, tables=selection, streaming=True) as scans:
        result = pl.collect_all(list(scans.values()), engine="streaming")
    for table, frame in zip(selection, result, strict=True):
        assert_frame_equal(frame, expected[table], check_exact=True)


@pytest.mark.parametrize("streaming", [False, True])
def test_quotes_inside_numeric_notes(tmp_path, streaming, monkeypatch):
    values = ['a "remark', '"a ""word"""', '"last"', "simple"]
    archive = make_notes(
        tmp_path, {"num_notes": [{"footnote": v} for v in values]}
    )
    monkeypatch.setattr("dera_pq._scan._STREAM_BLOCK_SIZE", 17)
    num = dp.read_dera_zip(archive, table="num_notes", streaming=streaming)
    assert num["footnote"].to_list() == [
        'a "remark',
        'a "word"',
        "last",
        "simple",
    ]


def test_stream_text_notes_retries_only_irregular_blocks(
    tmp_path, monkeypatch
):
    from dera_pq._notes import NoteMember

    # One record per block, including CRLF and an unterminated last row.
    path = tmp_path / "2014q1_notes.zip"
    names = NOTES_SPECS["txt_notes"]["columns"].split()
    prefix = b"\t" * (len(names) - 1)
    rows = [
        b"a" + prefix + b'"long ' + b"x" * 4096 + b' ""text"""',
        b"b" + prefix + b"extra\ttab",
        b"c\tshort",
        b"d" + prefix + b'"last"',
    ]
    with ZipFile(path, "w") as z:
        header = "\t".join(names).encode()
        z.writestr("txt.tsv", b"\r\n".join([header, *rows]))

    repaired = []
    repair = NoteMember.repair

    def trace(self, block):
        repaired.append(block[:1])
        return repair(self, block)

    monkeypatch.setattr(NoteMember, "repair", trace)
    monkeypatch.setattr("dera_pq._scan._STREAM_BLOCK_SIZE", 8)
    with dp.scan_dera_zip(path, table="txt_notes", streaming=True) as txt:
        result = txt.select("adsh", "value").collect(engine="streaming")
    assert result.rows() == [
        ("a", "long " + "x" * 4096 + ' "text"'),
        ("b", "extra tab"),
        ("c", None),
        ("d", "last"),
    ]
    assert repaired == [b"b", b"c"]


def test_streaming_prevents_joined_lines(tmp_path):
    archive = make_notes(
        tmp_path,
        {"txt_notes": [{"value": '"open'}, {"value": 'closed"'}]},
    )
    frame = dp.read_dera_zip(archive, table="txt_notes", streaming=True)
    assert frame["value"].to_list() == ['"open', 'closed"']


def test_stream_always_validates_schema(tmp_path, monkeypatch):
    archive = make_archive(tmp_path)
    registrations = []
    register = pl.io.plugins.register_io_source

    def capture(*args, **kwargs):
        registrations.append(kwargs["validate_schema"])
        return register(*args, **kwargs)

    monkeypatch.setattr(pl.io.plugins, "register_io_source", capture)
    dp.read_dera_zip(archive, table="sub", streaming=True)
    assert registrations == [True]


def test_stream_repairs_quotes_inside_a_field(tmp_path):
    # A quote inside a field can change tokens without merging rows.
    archive = make_notes(
        tmp_path, {"num_notes": [{"footnote": '"cost" and "fees'}]}
    )
    frame = dp.read_dera_zip(archive, table="num_notes", streaming=True)
    assert frame["footnote"].to_list() == ['"cost" and "fees']


def test_stream_rejects_duplicate_members(tmp_path):
    archive = make_archive(tmp_path)
    with (
        ZipFile(archive, "a") as z,
        pytest.warns(UserWarning, match="Duplicate"),
    ):
        z.writestr("sub.txt", "duplicate")
    with pytest.raises(ValueError, match="exactly one"):
        dp.read_dera_zip(archive, table="sub", streaming=True)


def test_streaming_header_only_and_bad_input(tmp_path):
    archive = make_archive(tmp_path, empty=True)
    with dp.scan_dera_zip(archive, table=["sub"], streaming=True) as sub:
        assert sub.collect(engine="streaming").is_empty()
        assert sub.collect_schema()["cik"] == pl.Int32

    archive = make_archive(tmp_path, broken=True)
    with pytest.raises(ValueError, match="columns"):
        dp.read_dera_zip(archive, table="pre", streaming=True)
    with pytest.raises(ValueError, match="streaming=False"):
        dp.read_dera_zip(archive, table="tag", streaming=True)
    archive = make_notes(
        tmp_path,
        {
            "num_notes": [{"footnote": '"unclosed'}, {"footnote": 'end"'}],
            "txt_notes": [{"value": "broken\ttext"}],
        },
    )
    frames = dp.read_dera_zip(
        archive, tables=["num_notes", "txt_notes"], streaming=True
    )
    assert frames["num_notes"]["footnote"].to_list() == ['"unclosed', 'end"']
    assert frames["txt_notes"]["value"].to_list() == ["broken text"]


def test_zip_table_validation(tmp_path):
    archive = tmp_path / "2024q1.zip"
    with pytest.raises(ValueError, match="either"):
        dp.read_dera_zip(archive, table="sub", tables=["num"])
    for invalid in ([], ["sub", "num"], "sub_notes", "bad"):
        with pytest.raises(ValueError, match="table"):
            dp.read_dera_zip(archive, table=invalid)
