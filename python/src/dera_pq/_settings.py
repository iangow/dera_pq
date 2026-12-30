"""Read project defaults without changing the calling environment."""

import os
from pathlib import Path

from dotenv import dotenv_values, find_dotenv

_session: dict[str, str] = {}


def setting(name: str) -> str:
    """Follow era_pl's project-first precedence and recheck each call."""
    if name in _session:
        return _session[name]
    disabled = os.getenv("PYTHON_DOTENV_DISABLED", "").strip().lower()
    if disabled not in {"1", "true", "yes", "on", "t", "y"}:
        path = find_dotenv(usecwd=True)
        if path:
            value = dotenv_values(path).get(name)
            if value is not None:
                return value
    return os.getenv(name, "")


def dera_data_dir(data_dir: str | Path | None = None) -> Path:
    """Resolve the root of the local Parquet repository.

    Parameters
    ----------
    data_dir : str or Path, optional
        Override the session default, the nearest ``.env`` and then
        ``DATA_DIR`` in the process environment.

    Returns
    -------
    pathlib.Path
        Repository root, defaulting to the working directory. No directory
        is created.

    Examples
    --------
    >>> import dera_pq as dp
    >>> root = dp.dera_data_dir()
    """
    return Path(data_dir or setting("DATA_DIR") or ".").expanduser()
