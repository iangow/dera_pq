import json
import os
from pathlib import Path

import pytest
from test_download import run_r

import dera_pq as dp
from dera_pq._cli import main

AGENT = "Pat O'Neil pat@example.org"


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("PYTHON_DOTENV_DISABLED", "DATA_DIR", "SEC_USER_AGENT"):
        monkeypatch.delenv(key, raising=False)
    dp.reset_config()
    yield
    dp.reset_config()


def test_session_precedence_and_doctor(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_DIR", "shell")
    path = tmp_path / ".env"
    path.write_text("DATA_DIR=project\nSEC_USER_AGENT=invalid\n")
    assert not dp.doctor()["user_agent_configured"]
    dp.configure(data_dir="local", raw_data_dir="zips")
    dp.configure(user_agent=AGENT)
    assert dp.dera_data_dir() == tmp_path / "local"
    assert dp.dera_cache_dir("dera_notes") == tmp_path / "zips/dera_notes"
    assert dp.dera_data_dir("override") == Path("override")
    assert dp.dera_user_agent("other@example.org") == "other@example.org"
    assert dp.dera_user_agent() == AGENT
    assert os.getenv("DATA_DIR") == "shell"
    assert os.getenv("SEC_USER_AGENT") is None
    assert path.read_text() == "DATA_DIR=project\nSEC_USER_AGENT=invalid\n"
    assert main(["doctor", "--json"]) == 0
    report = capsys.readouterr().out
    assert "pat@example.org" not in report
    info = dp.doctor()
    assert json.loads(report) == info
    assert info["data_dir_configured"] and not info["data_dir_exists"]
    assert info["raw_data_dir_configured"] and not info["raw_data_dir_exists"]
    assert info["user_agent_configured"]
    assert not (tmp_path / "zips").exists()
    dp.reset_config()
    assert dp.dera_data_dir() == Path("project")
    assert not dp.doctor()["user_agent_configured"]


def test_unset_directory_falls_back_to_cwd(tmp_path):
    info = dp.doctor()
    assert not info["data_dir_configured"]
    assert info["data_dir"] == str(tmp_path.resolve())
    assert info["data_dir_exists"]
    assert not info["raw_data_dir_configured"]
    assert not info["user_agent_configured"]


@pytest.mark.parametrize("answer", ["", "n", "No", "maybe", EOFError, OSError])
def test_only_explicit_yes_writes(answer, monkeypatch):
    def respond(prompt):
        assert "SEC_USER_AGENT" in prompt
        assert "pat@example.org" not in prompt
        if isinstance(answer, type):
            raise answer
        return answer

    monkeypatch.setattr("builtins.input", respond)
    assert dp.configure(user_agent=AGENT, save=True) is None
    assert dp.dera_user_agent() == AGENT
    assert not Path(".env").exists()


def test_save_only_requested_settings(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# keep this\nOTHER=kept\nDATA_DIR=old\n")
    prompts = []
    monkeypatch.setattr("builtins.input", lambda s: prompts.append(s) or "YES")
    dp.configure(user_agent=AGENT)
    assert dp.configure(data_dir="new path", save=True) == path
    assert len(prompts) == 1 and str(path) in prompts[0]
    assert "DATA_DIR" in prompts[0] and "SEC_USER_AGENT" not in prompts[0]
    assert "pat@example.org" not in path.read_text()
    assert "# keep this\nOTHER=kept\n" in path.read_text()
    assert path.read_text().count("DATA_DIR=") == 1
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    dp.reset_config()
    assert dp.dera_data_dir() == tmp_path / "new path"
    assert not dp.doctor()["user_agent_configured"]


def test_r_reads_confirmed_project_defaults(tmp_path, monkeypatch):
    child = tmp_path / "nested"
    child.mkdir()
    parent = tmp_path / ".env"
    parent.write_text("DATA_DIR=parent\n")
    monkeypatch.chdir(child)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    target = dp.configure(
        data_dir="repo #1",
        raw_data_dir="ZIP files",
        user_agent=AGENT,
        save=True,
    )
    assert target == child / ".env"
    assert parent.read_text() == "DATA_DIR=parent\n"
    dp.reset_config()
    assert dp.dera_user_agent() == AGENT
    assert dp.dera_data_dir() == child / "repo #1"
    assert dp.dera_cache_dir() == child / "ZIP files/dera"
    run_r(
        """
        setwd(a[[1]])
        Sys.unsetenv(c("DATA_DIR", "RAW_DATA_DIR", "SEC_USER_AGENT"))
        stopifnot(identical(.dera_setting("DATA_DIR"), a[[2]]),
                  identical(.dera_setting("RAW_DATA_DIR"), a[[3]]),
                  identical(.dera_setting("SEC_USER_AGENT"), a[[4]]))
        """,
        str(child),
        dp.dera_data_dir().as_posix(),
        dp.dera_cache_dir().parent.as_posix(),
        AGENT,
    )


@pytest.mark.parametrize("invalid", ["", "bad", "a@b\nOTHER=x", "x\0@y"])
def test_invalid_settings_do_not_prompt_or_change_session(
    invalid, monkeypatch
):
    dp.configure(data_dir="previous", user_agent=AGENT)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("unexpected"))
    with pytest.raises(ValueError):
        dp.configure(data_dir="changed", user_agent=invalid, save=True)
    assert dp.dera_data_dir() == Path.cwd() / "previous"
    assert dp.dera_user_agent() == AGENT
    assert not Path(".env").exists()


def test_save_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("OTHER=keep\n")
    monkeypatch.setattr("builtins.input", lambda _: "y")
    with pytest.raises(ValueError):
        dp.configure(data_dir="valid", raw_data_dir="${HOME}", save=True)
    assert path.read_text() == "OTHER=keep\n"
    assert not dp.doctor()["data_dir_configured"]
