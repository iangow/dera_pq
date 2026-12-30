import json
import tomllib
from pathlib import Path

from test_convert import make_archive

import dera_pq as dp
from dera_pq import _scan
from dera_pq._cli import main


def test_guide_and_versions(capsys, monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Name private@example.org")
    assert main(["guide"]) == 0
    assert "dera-pq doctor" in capsys.readouterr().out
    assert main(["doctor", "--json"]) == 0
    report = capsys.readouterr().out
    assert "private@example.org" not in report
    meta = json.loads(report)
    assert meta["user_agent_configured"]
    expected_counter = "rust" if _scan._count_rows else "python"
    assert meta["field_counter"] == expected_counter
    root = Path(__file__).resolve().parents[1]
    expected = tomllib.loads((root / "pyproject.toml").read_text())["project"][
        "version"
    ]
    assert meta["version"] == expected
    assert (
        f"Version: {expected}"
        in (root.parent / "DESCRIPTION").read_text().splitlines()
    )


def test_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "out"))
    path = make_archive(tmp_path)
    assert main(["check", "2024q1", "--json"]) == 1
    assert not json.loads(capsys.readouterr().out)["complete"]
    assert main(["convert", str(path), "--table", "sub", "--json"]) == 0
    file = json.loads(capsys.readouterr().out)["sub"]
    convert = ["convert", str(path), "--table", "sub", "--archive", "--json"]
    assert main(convert + ["--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["archive"]
    folder = Path(file).parent / "archive"
    assert not folder.exists()
    old = Path(file).read_bytes()
    assert main(convert) == 0
    assert json.loads(capsys.readouterr().out)["sub"] == file
    assert (folder / "sub_2024q1_unknown_modified.parquet").read_bytes() == old
    assert main(["metadata", file, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["dera_source_table"] == "sub"
    assert main(["check", "2024q1", "--table", "sub", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["complete"]
    assert main(["inventory", "--json"]) == 0
    assert not json.loads(capsys.readouterr().out)[0]["complete"]
    assert main(["check", "bad", "--json"]) == 2
    assert "error" in json.loads(capsys.readouterr().err)


def test_dry_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "out"))
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    action = [
        "update",
        "2024q1_notes.zip",
        "--source",
        "sec",
        "--table",
        "num_notes",
        "--json",
    ]
    assert main(action + ["--dry-run"]) == 0
    assert "num_notes" in json.loads(capsys.readouterr().out)["outputs"]
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(dp, "update_dera", lambda *args, **kwargs: kwargs)
    assert main(action) == 0
    values = json.loads(capsys.readouterr().out)
    assert values["source"] == "sec" and values["tables"] == ["num_notes"]
    assert main(action + ["--archive", "--no-cache", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["archive"]
    assert list(tmp_path.iterdir()) == []
