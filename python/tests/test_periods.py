import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import dera_pq as dp


def test_empty_inventory(tmp_path):
    root = tmp_path / "missing"
    periods = dp.local_dera_periods(data_dir=root)
    assert periods.is_empty()
    assert "last_modified_utc" in periods.columns
    assert not root.exists()
    with pytest.raises(ValueError, match="dera_notes"):
        dp.local_dera_periods("submissions", root)


def test_missing_and_unreadable_tables(tmp_path, monkeypatch):
    folder = tmp_path / "dera"
    (folder / "archive").mkdir(parents=True)
    for name in [
        "sub_2024q1",
        "archive/sub_2023q4",
        "last_modified",
        "sub_2024_01",
        "other_2024q2",
        "num_2024q5",
        "pre_2024q3_copy",
    ]:
        pq.write_table(pa.table({"id": []}), folder / f"{name}.parquet")
    (folder / "num_2024q1.parquet").write_bytes(b"truncated")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    assert dp.local_dera_periods().to_dicts() == [
        {
            "period": "2024q1",
            "n_tables": 1,
            "complete": False,
            "file": None,
            "last_modified_utc": None,
            "missing_tables": "tag, pre",
            "unreadable_tables": "num",
        }
    ]


def test_notes_periods_and_revisions(tmp_path):
    folder = tmp_path / "dera_notes"
    folder.mkdir()
    for period in ["2025q2", "2025_04", "2025_13"]:
        pq.write_table(
            pa.table({"id": []}), folder / f"sub_notes_{period}.parquet"
        )
    file = "2025_07_notes_1.zip"

    def write(name, **overrides):
        table = f"{name}_notes"
        metadata = {
            "dera_dataset": "dera_notes",
            "dera_source_file": file,
            "dera_source_table": table,
            "last_modified": "Wed, 15 Nov 2023 21:46:14 GMT",
            "last_modified_utc": "2023-11-15T21:46:14Z",
            **overrides,
        }
        pq.write_table(
            pa.table({"id": []}, metadata=metadata),
            folder / f"{table}_2025_07.parquet",
        )

    for name in ("sub", "tag", "dim", "num", "txt", "ren", "pre", "cal"):
        write(name)
    notes = dp.local_dera_periods("dera_notes", tmp_path)
    assert notes["period"].to_list() == ["2025q2", "2025_04", "2025_07"]
    assert notes["n_tables"].to_list() == [1, 1, 8]
    assert notes["complete"].to_list() == [False, False, True]
    assert notes["file"].to_list() == [None, None, file]
    assert notes["last_modified_utc"][-1] == "2023-11-15T21:46:14Z"
    write(
        "cal",
        last_modified="Thu, 16 Nov 2023 21:46:14 GMT",
        last_modified_utc="2023-11-16T21:46:14Z",
    )
    notes = dp.local_dera_periods("dera_notes", tmp_path)
    assert notes["complete"][-1] and notes["last_modified_utc"][-1] is None
    write("cal", dera_source_file="2025_07_notes.zip")
    notes = dp.local_dera_periods("dera_notes", tmp_path)
    assert notes["file"][-1] is None and notes["last_modified_utc"][-1] is None


def test_check_one_period(tmp_path, monkeypatch):
    folder = tmp_path / "dera_notes"
    folder.mkdir()
    for period in ("2025_10", "2025_11"):
        pq.write_table(
            pa.table({"id": [1]}), folder / f"sub_notes_{period}.parquet"
        )
    (folder / "num_notes_2025_10.parquet").write_bytes(b"broken")
    tables = ["sub_notes", "num_notes", "txt_notes"]
    inventory = dp.local_dera_periods("dera_notes", tmp_path, tables=tables)
    monkeypatch.setattr(
        "pathlib.Path.glob", lambda *a: pytest.fail("scanned repository")
    )
    actual = dp.check_dera(
        "2025_10", "dera_notes", tmp_path, tables=iter(tables)
    )
    assert actual == inventory.row(0, named=True)
    assert actual["missing_tables"] == "txt_notes"
    assert actual["unreadable_tables"] == "num_notes"
    assert dp.check_dera(
        "2025_11", "dera_notes", tmp_path, tables="sub_notes"
    )["complete"]
    absent = dp.check_dera("2025_12", "dera_notes", tmp_path, tables=tables)
    assert not absent["complete"] and absent["n_tables"] == 0
    assert absent["missing_tables"] == ", ".join(tables)
    with pytest.raises(ValueError):
        dp.check_dera("2025_10")
    with pytest.raises(ValueError):
        dp.check_dera("2025q1", "unknown")
