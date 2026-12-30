"""Session defaults and offline diagnostics shared with the CLI."""

from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values, set_key

from . import _scan
from ._cache import dera_cache_dir
from ._http import dera_user_agent
from ._settings import _session, dera_data_dir, setting
from ._tables import TABLES


def doctor() -> dict:
    """Check effective Python settings offline without revealing the contact.

    Returns
    -------
    dict
        The same JSON-compatible report as ``dera-pq doctor --json``.
        Includes resolved paths, configuration and directory checks,
        package version and field counter. A valid contact only indicates
        that the local format check passed. No SEC request is made.

    Examples
    --------
    >>> import dera_pq as dp
    >>> report = dp.doctor()
    >>> ready = report["user_agent_configured"]
    """
    root = dera_data_dir().resolve()
    raw = setting("RAW_DATA_DIR")
    cache = Path(raw).expanduser().resolve() if raw else None
    try:
        dera_user_agent()
        contact = True
    except ValueError:
        contact = False
    return {
        "version": version("dera-pq"),
        "field_counter": "rust" if _scan._count_rows else "python",
        "data_dir": str(root),
        "data_dir_configured": bool(setting("DATA_DIR")),
        "data_dir_exists": root.is_dir(),
        "raw_data_dir": str(cache) if cache else None,
        "raw_data_dir_configured": bool(raw),
        "raw_data_dir_exists": cache is not None and cache.is_dir(),
        "zip_dirs": {d: str(dera_cache_dir(d).resolve()) for d in TABLES},
        "user_agent_configured": contact,
    }


def _confirm(path, values):
    prompt = f"Save {', '.join(values)} to {path}? [y/N] "
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, OSError):
        return False
    return answer in {"y", "yes"}


def _save(path, values):
    # Stage all keys together. Never replace a symlink or write through it.
    if path.is_symlink():
        raise ValueError("Cannot save settings to a symbolic link")
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / ".env"
        staged.write_bytes(path.read_bytes() if path.exists() else b"")
        for key, value in values.items():
            # R treats backslashes literally in .env. Choose the other
            # delimiter for apostrophes in contact names and directories.
            quote = '"' if "'" in value else "'"
            if quote in value or "${" in value:
                raise ValueError(f"Cannot save {key} as a literal .env value")
            set_key(staged, key, f"{quote}{value}{quote}", quote_mode="never")
        saved = dotenv_values(staged)
        if any(saved.get(k) != v for k, v in values.items()):
            raise ValueError("Could not save settings as literal .env values")
        staged.chmod(0o600)
        staged.replace(path)


def configure(
    *,
    data_dir: str | Path | None = None,
    raw_data_dir: str | Path | None = None,
    user_agent: str | None = None,
    save: bool = False,
) -> Path | None:
    """Set defaults for this Python session and optionally save them.

    Explicit function arguments take priority over these defaults, followed
    by the nearest ``.env`` and then the process environment. Omitted settings
    stay unchanged. This function leaves ``os.environ`` alone.

    Parameters
    ----------
    data_dir : str or Path, optional
        Parquet root (``DATA_DIR``). Directories are not created.
    raw_data_dir : str or Path, optional
        ZIP root (``RAW_DATA_DIR``) above ``dera`` and ``dera_notes``.
    user_agent : str, optional
        SEC contact including an email address (``SEC_USER_AGENT``).
    save : bool, optional
        Ask before writing only the supplied keys to ``.env`` in the
        working directory. A blank response or unavailable input keeps
        the settings in this session only. Keep this file out of Git.

    Returns
    -------
    pathlib.Path or None
        Path of the saved file, or ``None`` for session-only settings.

    Examples
    --------
    >>> import dera_pq as dp
    >>> dp.configure(data_dir="~/pq_data", raw_data_dir="~/raw_data")
    >>> dp.reset_config()
    """
    if not isinstance(save, bool):
        raise TypeError("save must be a boolean")
    values = {}
    for name, root in (("DATA_DIR", data_dir), ("RAW_DATA_DIR", raw_data_dir)):
        if root is not None:
            if not isinstance(root, (str, Path)):
                raise TypeError(f"{name} must be a string or Path")
            if not str(root).strip() or any(c in str(root) for c in "\r\n\0"):
                raise ValueError(f"{name} must be a nonempty single-line path")
            values[name] = Path(root).expanduser().resolve().as_posix()
    if user_agent is not None:
        if not isinstance(user_agent, str):
            raise TypeError("user_agent must be a string")
        if not user_agent.strip() or "\0" in user_agent:
            raise ValueError("Provide a contact email for SEC_USER_AGENT")
        values["SEC_USER_AGENT"] = dera_user_agent(user_agent)
    if not values:
        raise ValueError("Supply data_dir, raw_data_dir or user_agent")
    target = None
    if save:
        path = Path.cwd() / ".env"
        if _confirm(path, values):
            _save(path, values)
            target = path
    _session.update(values)
    return target


def reset_config() -> None:
    """Clear all Python session overrides without modifying any files.

    Subsequent calls use explicit arguments, the nearest ``.env`` and the
    process environment again, including any settings previously saved.

    Examples
    --------
    >>> import dera_pq as dp
    >>> dp.reset_config()
    """
    _session.clear()
