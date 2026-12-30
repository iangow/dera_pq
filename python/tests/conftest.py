import pytest


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    """Never use a developer's real project settings or ZIP cache in tests."""
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("RAW_DATA_DIR", raising=False)
