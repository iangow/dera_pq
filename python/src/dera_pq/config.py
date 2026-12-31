"""Session defaults and offline diagnostics shared with the CLI."""

import getpass
import warnings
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


def _directory(name, root):
    if not isinstance(root, (str, Path)):
        raise TypeError(f"{name} must be a string or Path")
    if not str(root).strip() or any(c in str(root) for c in "\r\n\0"):
        raise ValueError(f"{name} must be a nonempty single-line path")
    return Path(root).expanduser().resolve().as_posix()


def _contact(agent):
    if not isinstance(agent, str):
        raise TypeError("user_agent must be a string")
    if not agent.strip() or "\0" in agent:
        raise ValueError("Provide a contact email for SEC_USER_AGENT")
    return dera_user_agent(agent)


def _prompt_contact():
    prompt = "SEC_USER_AGENT (your name and email, input hidden): "
    # Avoid getpass's echoing fallback in environments without secure input.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            contact = getpass.getpass(prompt)
            try:
                return _contact(contact)
            except ValueError:
                prompt = "Include a contact email in SEC_USER_AGENT: "


def _prompt_missing():
    values = {}
    try:
        if not doctor()["user_agent_configured"]:
            values["SEC_USER_AGENT"] = _prompt_contact()
        for key, label, default in (
            ("DATA_DIR", "Parquet files", Path.cwd()),
            ("RAW_DATA_DIR", "ZIP files", dera_cache_dir().parent),
        ):
            if not setting(key).strip():
                answer = input(f"{key} ({label}) [{default}]: ").strip()
                values[key] = _directory(key, answer or default)
    except (EOFError, OSError, getpass.GetPassWarning) as error:
        raise ValueError(
            "No input available. Pass data_dir, raw_data_dir and user_agent "
            "to configure() directly."
        ) from error
    return values


def configure(
    *,
    data_dir: str | Path | None = None,
    raw_data_dir: str | Path | None = None,
    user_agent: str | None = None,
    save: bool | None = None,
) -> Path | None:
    """Set defaults for this Python session and optionally save them.

    Call ``configure()`` without arguments in a notebook or Python console
    to enter missing settings. The SEC contact is hidden as you type.
    Press Enter to accept the suggested directory for either type of file.
    If everything is configured, the call does nothing.

    For scripts, supply one or more settings directly. Omitted settings
    stay unchanged. Explicit function arguments take priority over session
    defaults, followed by the nearest ``.env`` and the process environment.
    This function leaves ``os.environ`` alone.

    Parameters
    ----------
    data_dir : str or Path, optional
        Parquet root (``DATA_DIR``). Directories are not created.
    raw_data_dir : str or Path, optional
        ZIP root (``RAW_DATA_DIR``) above ``dera`` and ``dera_notes``.
    user_agent : str, optional
        SEC contact including an email address (``SEC_USER_AGENT``).
    save : bool, optional
        Offer to save the new settings to ``.env`` in the working directory.
        Defaults to True for interactive setup and False when settings
        are supplied directly. Only ``y`` or ``yes`` writes the file.
        Keep this file out of Git.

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
    if save is not None and not isinstance(save, bool):
        raise TypeError("save must be a boolean")
    values = {}
    for name, root in (("DATA_DIR", data_dir), ("RAW_DATA_DIR", raw_data_dir)):
        if root is not None:
            values[name] = _directory(name, root)
    if user_agent is not None:
        values["SEC_USER_AGENT"] = _contact(user_agent)
    if not values:
        values = _prompt_missing()
        if not values:
            return None
        if save is None:
            save = True
    target = None
    if save:
        path = Path.cwd() / ".env"
        if _confirm(path, values):
            # A new local .env hides a parent's settings. Keep those in
            # this session without copying unrequested keys to disk.
            inherited = {
                key: setting(key)
                for key in ("SEC_USER_AGENT", "DATA_DIR", "RAW_DATA_DIR")
                if key not in values and not path.exists()
            }
            _save(path, values)
            for key, value in inherited.items():
                if value and value != setting(key):
                    _session[key] = value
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
