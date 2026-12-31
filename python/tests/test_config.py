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


def test_interactive_setup_and_repeat(tmp_path, monkeypatch, capsys):
    prompts = []
    contacts = iter(["", "invalid", AGENT])
    answers = iter(["tables", "raw files", "yes"])

    def contact(prompt):
        assert "SEC_USER_AGENT" in prompt
        prompts.append(prompt)
        return next(contacts)

    def respond(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("getpass.getpass", contact)
    monkeypatch.setattr("builtins.input", respond)
    path = tmp_path / ".env"
    assert dp.configure() == path
    assert len(prompts) == 6
    assert "DATA_DIR" in prompts[3] and "RAW_DATA_DIR" in prompts[4]
    assert str(path) in prompts[-1]
    assert "pat@example.org" not in "".join(prompts) + capsys.readouterr().out
    assert os.getenv("SEC_USER_AGENT") is None
    dp.reset_config()
    assert dp.configure() is None  # Saved settings require no further input.
    assert dp.dera_user_agent() == AGENT
    assert dp.dera_data_dir() == tmp_path / "tables"
    assert dp.dera_cache_dir() == tmp_path / "raw files/dera"


def test_interactive_only_missing_settings(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("OTHER=keep\nDATA_DIR=tables\nSEC_USER_AGENT=invalid\n")
    monkeypatch.setenv("RAW_DATA_DIR", "existing")
    monkeypatch.setattr("getpass.getpass", lambda _: AGENT)

    def confirm(prompt):
        assert "Save SEC_USER_AGENT to" in prompt and "DATA_DIR" not in prompt
        return "y"

    monkeypatch.setattr("builtins.input", confirm)
    assert dp.configure() == path
    dp.reset_config()
    assert dp.dera_user_agent() == AGENT
    assert dp.dera_data_dir() == Path("tables")
    assert dp.dera_cache_dir() == Path("existing/dera")
    assert "OTHER=keep" in path.read_text()
    assert "RAW_DATA_DIR" not in path.read_text()


@pytest.mark.parametrize("options", [{}, {"save": False}])
def test_interactive_session_only(tmp_path, monkeypatch, options):
    dp.configure(user_agent=AGENT)
    cache = dp.dera_cache_dir()
    monkeypatch.setattr("getpass.getpass", lambda _: pytest.fail("unexpected"))
    answers = iter(["", ""] if options else ["", "", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert dp.configure(**options) is None
    assert not list(answers)
    assert dp.dera_data_dir() == tmp_path
    assert dp.dera_cache_dir() == cache
    assert dp.dera_user_agent() == AGENT
    assert not (tmp_path / ".env").exists()


def test_interrupted_setup_keeps_session(tmp_path, monkeypatch):
    monkeypatch.setattr("getpass.getpass", lambda _: AGENT)

    def unavailable(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", unavailable)
    with pytest.raises(ValueError, match="configure"):
        dp.configure()
    assert not dp.doctor()["user_agent_configured"]
    assert not (tmp_path / ".env").exists()


def test_new_project_file_keeps_parent_contact_private(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(f"SEC_USER_AGENT={AGENT}\n")
    project = tmp_path / "notebooks"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr("getpass.getpass", lambda _: pytest.fail("unexpected"))
    answers = iter(["tables", "zips", "yes"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    path = dp.configure()
    assert path == project / ".env"
    assert "SEC_USER_AGENT" not in path.read_text()
    assert dp.dera_user_agent() == AGENT
    assert dp.configure() is None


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
