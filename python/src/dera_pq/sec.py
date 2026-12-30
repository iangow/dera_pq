"""Stream individual SEC ZIP members using validated HTTP ranges."""

import io
import re
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from http.client import IncompleteRead
from pathlib import Path
from threading import Lock
from time import perf_counter, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

import httpx
import polars as pl

from ._cache import dera_cache_dir, http_iso
from ._http import TRANSIENT, _pace, _retry_after, dera_user_agent
from ._tables import Names, archive_info
from .download import _SOURCES
from .zip import _selection, _streaming_frames

# Most SEC directories fit in one small suffix request.
TAIL = 4096
gate = Lock()


def _request(url, span, agent, max_tries, modified=None):
    headers = {
        "User-Agent": agent,
        "Range": "bytes=" + span,
        "Accept-Encoding": "identity",
    }
    if modified:
        headers["If-Range"] = modified
    for attempt in range(max_tries):
        try:
            with gate:
                _pace(httpx.Request("GET", "https://www.sec.gov/"))
                return urlopen(Request(url, headers=headers), timeout=90)
        except HTTPError as error:
            if error.code not in TRANSIENT or attempt + 1 == max_tries:
                raise
            delay = _retry_after(error.headers.get("Retry-After", ""))
            error.close()
            sleep(delay if delay is not None else min(60, 2 ** (attempt + 1)))
        except (URLError, TimeoutError, ConnectionError):
            if attempt + 1 == max_tries:
                raise
            sleep(min(60, 2 ** (attempt + 1)))


class Body:
    """Continue a dropped connection at the first missing compressed byte."""

    def __init__(self, archive, start, end):
        self.archive, self.pos, self.end = archive, start, end
        self.response = None
        self.opens = 0
        self.wait_seconds = 0.0

    def close(self):
        if self.response:
            self.response.close()
            self.response = None

    def connect(self):
        span = f"{self.pos}-{self.end}"
        self.response = _request(
            self.archive.filename,
            span,
            self.archive.agent,
            self.archive.max_tries,
            self.archive.modified,
        )
        self.opens += 1
        headers = self.response.headers
        if (
            self.response.status != 206
            or headers.get("Content-Range")
            != f"bytes {span}/{self.archive.size}"
            or headers.get("Last-Modified") != self.archive.modified
            or headers.get("Content-Encoding", "identity").lower()
            != "identity"
            or headers.get("Content-Length", str(self.end - self.pos + 1))
            != str(self.end - self.pos + 1)
        ):
            self.close()
            raise ValueError("Unexpected range or different ZIP revision")

    def read(self, n):
        start = perf_counter()
        try:
            return self.receive(n)
        finally:
            self.wait_seconds += perf_counter() - start

    def receive(self, n):
        n = min(n, self.end - self.pos + 1)
        while n > 0:
            if self.response is None:
                self.connect()
            try:
                data = self.response.read(n)
                if data:
                    self.pos += len(data)
                    return data
            except (IncompleteRead, TimeoutError, ConnectionError):
                pass
            self.close()
            if self.opens >= self.archive.max_tries:
                raise EOFError(self.archive.filename)
            sleep(min(60, 2**self.opens))
        return b""


class View:
    """Let ZipFile seek in the directory and read one member forward."""

    def __init__(self, archive):
        self.archive = archive
        self.pos = 0
        self.body = None

    def tell(self):
        return self.pos

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        position = (0, self.pos, self.archive.size)[whence] + offset
        if position < 0:
            raise OSError("Seek before beginning of archive")
        self.pos = position
        return self.pos

    def read(self, n=-1):
        offset = self.pos - (self.archive.size - len(self.archive.tail))
        if self.body and self.body.pos <= self.pos <= self.body.end and n >= 0:
            # ZipFile skips the local header's optional extra field by
            # seeking forward. Consume it on the same HTTP response.
            while self.body.pos < self.pos:
                self.body.read(min(self.pos - self.body.pos, 65536))
            data = self.body.read(n)
        elif offset >= 0:
            data = self.archive.tail[offset:]
            if n >= 0:
                data = data[:n]
        else:
            # ZIP comments and unusually large central directories can
            # extend beyond the first suffix. Fetch just the missing prefix.
            if self.body or self.pos < 0 or -offset > 1 << 20:
                raise OSError("Read outside ZIP directory or selected member")
            self.archive.extend(self.pos)
            return self.read(n)
        self.pos += len(data)
        return data


class RangeArchive:
    def __init__(self, url, agent, expected, max_tries):
        if not isinstance(max_tries, int) or max_tries < 1:
            raise ValueError("max_tries must be a positive integer")
        self.max_tries = max_tries
        self.agent = agent
        self.closed = False
        self.lock = Lock()
        self.gets = 1
        self.started = perf_counter()
        self.filename = url
        with _request(url, f"-{TAIL}", agent, max_tries) as reply:
            self.modified = reply.headers.get("Last-Modified")
            span = reply.headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", span)
            if (
                reply.status != 206
                or not match
                or not http_iso(self.modified)
                or reply.headers.get("Content-Encoding", "identity").lower()
                != "identity"
            ):
                raise ValueError("Expected a dated ZIP directory range")
            start, end, self.size = map(int, match.groups())
            if start != max(0, self.size - TAIL) or end != self.size - 1:
                raise ValueError("Incorrect ZIP directory range")
            if expected is not None and http_iso(self.modified) != expected:
                raise ValueError(f"Revision changed for {url}")
            self.tail = reply.read(TAIL + 1)
            if len(self.tail) != self.size - start:
                raise EOFError(url)
            self.received = len(self.tail)
        self.wait_seconds = perf_counter() - self.started
        with ZipFile(View(self)) as z:
            files = sorted(z.infolist(), key=lambda m: m.header_offset)
            self.names = z.namelist()
            ends = [m.header_offset for m in files[1:]] + [z.start_dir]
            self.bounds = {
                m.filename: (m.header_offset, end - 1)
                for m, end in zip(files, ends, strict=True)
            }

    def extend(self, start):
        end = self.size - len(self.tail) - 1
        body = Body(self, start, end)
        try:
            prefix = io.BytesIO()
            while body.pos <= end:
                prefix.write(body.read(end - body.pos + 1))
            self.tail = prefix.getvalue() + self.tail
            self.received += end - start + 1
            self.gets += body.opens
            self.wait_seconds += body.wait_seconds
        finally:
            body.close()

    def namelist(self):
        return self.names

    @contextmanager
    def open(self, name):
        if self.closed:
            raise ValueError(
                "Collect the query inside the scan_dera_sec block"
            )
        start, end = self.bounds[name]
        body = Body(self, start, end)
        try:
            view = View(self)
            with ZipFile(view) as archive:
                view.body = body
                with archive.open(name) as member:
                    yield member
                    # Drain a trailing data descriptor only after a full read.
                    # A pushed-down limit must not download the remainder.
                    if member.tell() == archive.getinfo(name).file_size:
                        while body.pos <= end:
                            body.read(min(end - body.pos + 1, 65536))
        finally:
            body.close()
            with self.lock:
                self.received += body.pos - start
                self.gets += body.opens
                self.wait_seconds += body.wait_seconds


def _matching_zip(stack, path, remote):
    """Compare the size and complete central directory on one open handle."""
    try:
        handle = stack.enter_context(path.open("rb"))
        if handle.seek(0, 2) != remote.size:
            return None
        # The tail includes every directory entry with its member's CRC.
        # Keep this descriptor open even if the cache is replaced mid-query.
        handle.seek(-len(remote.tail), 2)
        if handle.read() != remote.tail:
            return None
        return stack.enter_context(ZipFile(handle))
    except (OSError, BadZipFile):
        return None


@contextmanager
def _open_sec(
    file, dataset, cache, user_agent, last_modified_utc=None, max_tries=4
):
    if not isinstance(cache, (bool, str, Path)) or cache == "":
        raise TypeError("cache must be a boolean or a directory")
    archive = RangeArchive(
        _SOURCES[dataset].base + file,
        dera_user_agent(user_agent),
        last_modified_utc,
        max_tries,
    )
    with ExitStack() as stack:
        local = None
        if cache:
            folder = (
                dera_cache_dir(dataset)
                if cache is True
                else Path(cache).expanduser()
            )
            local = _matching_zip(stack, folder / file, archive)
        try:
            yield archive, local
        finally:
            archive.closed = True


@contextmanager
def scan_dera_sec(
    file: str,
    *,
    table: Names | None = None,
    tables: Names | None = None,
    cache: bool | str | Path = False,
    user_agent: str | None = None,
    validate: bool = True,
    last_modified_utc: str | None = None,
    on_complete: Callable[[dict], None] | None = None,
) -> Iterator[pl.LazyFrame | dict[str, pl.LazyFrame]]:
    """Scan selected tables directly from an SEC ZIP with Polars.

    Entering the context requests the ZIP directory. Collect a query inside
    the block to request its compressed member. Repeated scans repeat the
    transfer. No local ZIP or Parquet files are created. Use
    ``scan_dera_zip()`` to work offline with an existing archive.

    The reader requires HTTP partial responses from the same revision.
    It resumes interrupted member transfers and checks the CRC of every
    member read to the end. A limit may stop a transfer early. The reader
    repairs unmatched opening quotes in notes and handles irregular tabs
    in text, presentation and tag records before parsing. These repairs
    apply to individual fields. For exact note text, use ``update_dera()``
    and ``load_dera()`` so the converter can retry the entire member.

    Parameters
    ----------
    file : str
        SEC filename such as ``2024q1.zip`` or ``2024q1_notes.zip``.
    table : str or single-element iterable of str, optional
        Give one table name to get a LazyFrame directly.
    tables : str or iterable of str, optional
        Return a dictionary of LazyFrames. With neither selector, expose
        all tables. Unused members are not requested.
    cache : bool or path
        With True, check the shared ZIP cache. A path selects the directory
        containing the ZIP. Reuse a local file only when its size and the
        bytes of the live ZIP directory (including all member CRCs) match.
        Otherwise stream the requested members. This never writes the cache.
        The default always uses the SEC.
    user_agent : str, optional
        Contact name and email. Defaults to ``SEC_USER_AGENT``.
    validate : bool
        Check physical records, numeric note quotes and batch schemas.
        Leave enabled for new data. HTTP and ZIP checks always apply.
    last_modified_utc : str, optional
        Require this revision from ``available_dera_files()``. Without it
        each scan still checks that the ZIP has not changed mid-query.
    on_complete : callable, optional
        On normal exit, call once with a dictionary of the source revision,
        source (sec or cache), members read, successful requests, bytes read,
        elapsed seconds, summed read times and repair counts.

    Returns
    -------
    context manager
        A Polars LazyFrame for ``table`` or a dictionary otherwise.

    Examples
    --------
    >>> import dera_pq as dp
    >>> import polars as pl
    >>> with dp.scan_dera_sec("2024q1.zip", table="sub") as sub:
    ...     filings = sub.filter(pl.col("form") == "10-K").collect()
    """
    dataset, _ = archive_info(file)
    selection = _selection(dataset, table, tables)
    if not isinstance(validate, bool):
        raise TypeError("validate must be a boolean")
    if on_complete is not None and not callable(on_complete):
        raise TypeError("on_complete must be callable")
    with _open_sec(file, dataset, cache, user_agent, last_modified_utc) as (
        archive,
        local,
    ):
        scans, stats = _streaming_frames(
            local or archive, selection, table, validate
        )
        yield scans
    if on_complete is not None:
        on_complete(
            {
                "file": file,
                "last_modified_utc": http_iso(archive.modified),
                "size": archive.size,
                "received": archive.received,
                "requests": archive.gets,
                "source": "cache" if local else "sec",
                "members": " ".join(sorted(stats.members)),
                "elapsed": round(perf_counter() - archive.started, 3),
                "read_seconds_sum": round(archive.wait_seconds, 3),
                **stats.repairs,
            }
        )
