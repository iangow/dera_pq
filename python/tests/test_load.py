import os

import polars as pl
import pytest

import dera_pq as dp


def write_table(folder, stem, value):
    folder.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"id": [value]}).write_parquet(folder / (stem + ".parquet"))


def test_lazy_local_scan(tmp_path, monkeypatch):
    root = tmp_path / "repo [1]"
    data = root / "dera"
    write_table(data, "sub_2024q1", 1)
    write_table(data, "sub_2024q2", 2)
    write_table(data, "sub_2024q5", 3)
    write_table(data, "sub_2024_01", 4)
    write_table(data, "sub_2024q1_copy", 5)
    write_table(data, "tag_2024q1", 6)
    write_table(data / "archive", "sub_2023q4", 7)
    monkeypatch.setenv("DATA_DIR", str(root))
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    scan = dp.load_dera("sub")
    assert isinstance(scan, pl.LazyFrame)
    assert scan.collect()["id"].sort().to_list() == [1, 2]
    assert dp.load_dera("sub", "2024q2").collect().item() == 2
    assert dp.load_dera("tag", data_dir=root).collect().item() == 6


def test_notes_periods(tmp_path):
    directory = tmp_path / "dera_notes"
    for stamp, v in [("2024q4", 1), ("2024_10", 2), ("2025_01", 3)]:
        write_table(directory, "sub_notes_" + stamp, v)
    with pytest.warns(UserWarning, match="sub_notes_2024_10"):
        data = dp.load_dera("sub_notes", data_dir=tmp_path)
    assert data.collect()["id"].sort().to_list() == [1, 3]
    assert dp.load_dera("sub_notes", "2024_10", tmp_path).collect().item() == 2
    with pytest.raises(FileNotFoundError, match="sub_notes_2025q1"):
        dp.load_dera("sub_notes", "2025q1", tmp_path)
    with pytest.raises(FileNotFoundError, match="txt_notes"):
        dp.load_dera("txt_notes", data_dir=tmp_path)


@pytest.mark.parametrize(
    ("table", "period"),
    [
        ("sub", "2024_10"),
        ("dim_notes", "2024_13"),
        ("sub", "2024q5"),
        ("sub", "../file"),
        ("other", None),
        ("../sub", None),
    ],
)
def test_invalid_input(tmp_path, table, period):
    with pytest.raises(ValueError):
        dp.load_dera(table, period, tmp_path)


def test_project_settings(tmp_path, monkeypatch):
    nested = tmp_path / "project" / "work"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED")
    monkeypatch.setenv("DATA_DIR", "shell")
    monkeypatch.setenv("SEC_USER_AGENT", "shell@example.com")
    monkeypatch.setenv("RAW_DATA_DIR", "shell-zips")
    (tmp_path / ".env").write_text("DATA_DIR=outside\n")
    settings = nested.parent / ".env"
    settings.write_text(
        'DATA_DIR="my data"\nRAW_DATA_DIR=raw\n'
        'SEC_USER_AGENT="Example Person test@example.com"\n'
    )
    assert dp.dera_data_dir().name == "my data"
    assert dp.dera_cache_dir("dera_notes").as_posix() == "raw/dera_notes"
    assert dp.dera_user_agent() == "Example Person test@example.com"
    assert dp.dera_data_dir("other").name == "other"
    assert dp.dera_user_agent("other@example.com") == "other@example.com"
    assert os.environ["DATA_DIR"] == "shell"
    settings.write_text("RAW_DATA_DIR=new\n")
    assert dp.dera_cache_dir().as_posix() == "new/dera"
    assert dp.dera_data_dir().name == "shell"
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    assert dp.dera_cache_dir().as_posix() == "shell-zips/dera"


def test_cached_dera_offline(tmp_path, monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    cache = tmp_path / "dera"
    assert dp.cached_dera().is_empty()
    assert not cache.exists()
    cache.mkdir()
    (cache / "archive").mkdir()
    (cache / "archive" / "2023q1.zip").write_bytes(b"old")
    (cache / "2024q1.zip").write_bytes(b"data")
    (cache / "2024q2.zip").write_bytes(b"legacy")
    (cache / "2024q3.zip.part").write_bytes(b"unfinished")
    (cache / "2024q1_notes_1.zip").write_bytes(b"notes")
    (cache / "2025_10_notes.zip").write_bytes(b"notes")
    (cache / "2024q1.zip.dcf").write_text(
        "Last-Modified: Wed, 15 Nov 2023 21:46:14 GMT\n"
    )
    rows = dp.cached_dera()
    assert rows["file"].to_list() == ["2024q1.zip", "2024q2.zip"]
    assert rows["last_modified_utc"].to_list() == [
        "2023-11-15T21:46:14Z",
        None,
    ]
    assert rows["size_bytes"].to_list() == [4, 6]
    assert dp.cached_dera("dera_notes").is_empty()
    assert dp.cached_dera("dera_notes", cache=cache)["file"].to_list() == [
        "2024q1_notes_1.zip",
        "2025_10_notes.zip",
    ]
