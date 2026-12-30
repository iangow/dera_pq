"""ZIP names, metadata and locking shared with the R package."""

import os
import re
import shutil
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory, mkdtemp
from threading import Lock

from ._settings import setting

BASE = "https://www.sec.gov/files/dera/data/financial-statement-data-sets/"
NOTES = (
    "https://www.sec.gov/files/dera/data/financial-statement-notes-data-sets/"
)


def dera_cache_dir(dataset: str = "dera") -> Path:
    """Find the shared ZIP cache directory for a data set.

    Parameters
    ----------
    dataset : {"dera", "dera_notes"}
        Use ``dera`` for statements or ``dera_notes`` for statements and notes.

    Returns
    -------
    pathlib.Path
        The data set directory under ``RAW_DATA_DIR``. If unset, use
        the platform-specific R cache, respecting ``R_USER_CACHE_DIR``
        and ``XDG_CACHE_HOME``.
        Resolving the path does not create the directory.

    Examples
    --------
    >>> import dera_pq as dp
    >>> cache = dp.dera_cache_dir("dera_notes")
    """
    if dataset not in ("dera", "dera_notes"):
        raise ValueError("Expected 'dera' or 'dera_notes'")
    raw = setting("RAW_DATA_DIR")
    if raw:
        return Path(raw).expanduser() / dataset
    override = os.getenv("R_USER_CACHE_DIR") or os.getenv("XDG_CACHE_HOME")
    if override:
        base = Path(override).expanduser()
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Caches/org.R-project.R"
    elif os.name == "nt":
        base = Path(os.environ["LOCALAPPDATA"]) / "R/cache"
    else:
        base = Path.home() / ".cache"
    return base / "R/dera.pq" / dataset


# R's filelock uses POSIX record locks. These are process-wide, so threads
# must also serialize access before opening and closing the lock file.
_locks = {}


@contextmanager
def cache_lock(path):
    lock = path.with_name(path.name + ".lock")
    with _locks.setdefault(lock.resolve(), Lock()), lock.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.lockf(handle, fcntl.LOCK_EX)
        yield  # Closing the handle releases the OS lock.


def http_iso(value):
    if not value:
        return ""
    try:
        dt = datetime.strptime(value, "%a, %d %b %Y %H:%M:%S GMT")
    except ValueError:
        return ""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def sidecar(path):
    return path.with_name(path.name + ".dcf")


def read_dcf(path):
    """Read the single record written by R's write.dcf(), including folds."""
    try:
        text = sidecar(path).read_text(encoding="utf-8")
    except (FileNotFoundError, UnicodeError):
        return {}
    fields = {}
    for line in re.sub(r"\n[ \t]+", " ", text).splitlines():
        key, sep, value = line.partition(":")
        if not sep or not key or key in fields:
            return {}
        fields[key] = value.strip()
    return fields


def write_dcf(path, fields):
    with NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            for key, value in fields.items():
                if "\n" in value or "\r" in value:
                    raise ValueError(f"Invalid {key} header")
                stream.write(f"{key}: {value}\n")
            stream.close()
            temporary.replace(sidecar(path))
        finally:
            temporary.unlink(missing_ok=True)


def _archive_zip(dest):
    # Preserve the SEC basename even for repeated revisions in one second.
    parent = dest.parent / "archive"
    parent.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-")
    folder = Path(mkdtemp(dir=parent, prefix=stamp))
    try:
        shutil.copy2(dest, folder)
        if sidecar(dest).exists():
            shutil.copy2(sidecar(dest), folder)
    except OSError:
        shutil.rmtree(folder)
        raise
    return folder / dest.name


def promote(part, dest, url, modified, archive):
    """Install a verified ZIP without attaching an older revision to it."""
    with TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp) / "new"
        backup = Path(tmp) / "old.dcf"
        write_dcf(
            staged,
            {
                "URL": url,
                "Last-Modified": modified,
                "Last-Modified-UTC": http_iso(modified),
                "Downloaded-At-UTC": datetime.now(UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
            },
        )
        previous = _archive_zip(dest) if archive and dest.is_file() else None
        # If interrupted between the renames the revision is unknown.
        if sidecar(dest).exists():
            sidecar(dest).replace(backup)
        try:
            part.replace(dest)
        except OSError:
            if backup.exists():
                backup.replace(sidecar(dest))
            raise
        sidecar(staged).replace(sidecar(dest))
    sidecar(part).unlink(missing_ok=True)
    return previous
