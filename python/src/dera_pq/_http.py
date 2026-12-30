"""SEC access policy and validated, resumable ZIP transfers."""

import random
import re
import stat
import sys
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic, sleep
from zipfile import BadZipFile, ZipFile

import httpx

from ._cache import http_iso, read_dcf, sidecar, write_dcf
from ._settings import setting

TRANSIENT = {408, 429, 500, 502, 503, 504}


def dera_user_agent(user_agent: str | None = None) -> str:
    """Resolve the SEC user agent for a request.

    Parameters
    ----------
    user_agent : str, optional
        Explicit contact. Otherwise use the session default, then
        ``SEC_USER_AGENT`` from the nearest ``.env`` or the environment.

    Returns
    -------
    str
        A single line containing an email address. An invalid or missing
        contact raises ``ValueError``.

    Examples
    --------
    >>> import dera_pq as dp
    >>> agent = dp.dera_user_agent("Jane Doe jane@example.com")
    """
    agent = user_agent or setting("SEC_USER_AGENT")
    if (
        not re.search(r"[^\s@]+@[^\s@]+", agent)
        or "\r" in agent
        or "\n" in agent
    ):
        raise ValueError(
            "Provide user_agent or SEC_USER_AGENT with a contact email"
        )
    return agent.strip()


def _retry_after(header):
    if header.isdecimal():
        return int(header)
    try:
        when = parsedate_to_datetime(header)
        return max(0, (when - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


class _Retry(Exception):
    """A recoverable response or incomplete transfer."""


class SECClient(httpx.Client):
    def __init__(self, user_agent, quiet, max_tries):
        if not isinstance(max_tries, int) or max_tries < 1:
            raise ValueError("max_tries must be a positive integer")
        self.max_tries = max_tries
        self.quiet = quiet
        super().__init__(
            headers={
                "User-Agent": dera_user_agent(user_agent),
                "Accept-Encoding": "identity",
            },
            timeout=httpx.Timeout(60, connect=30),
            follow_redirects=True,
            event_hooks={"request": [_pace]},
        )

    def log(self, message):
        if not self.quiet:
            print(message, file=sys.stderr)

    def retry(self, url, operation):
        for attempt in range(1, self.max_tries + 1):
            delay = None
            try:
                return operation()
            except httpx.HTTPStatusError as error:
                if error.response.status_code not in TRANSIENT:
                    raise
                delay = _retry_after(
                    error.response.headers.get("retry-after", "")
                )
                failure = error
            except (httpx.TransportError, _Retry) as error:
                failure = error
            if attempt == self.max_tries:
                raise RuntimeError(
                    f"Failed to download {url} after {attempt} attempts: {failure}"
                ) from failure
            if delay is None:
                cap = min(60, 2**attempt)
                delay = random.uniform(cap / 2, cap)
            self.log(
                f"{failure}. Retrying in {delay:.2f} s ({attempt + 1}/{self.max_tries})"
            )
            sleep(delay)

    def last_modified(self, url):
        def head():
            return (
                self.head(url)
                .raise_for_status()
                .headers.get("last-modified", "")
            )

        return self.retry(url, head)


def _pace(request):
    if request.url.host in ("www.sec.gov", "sec.gov"):
        sleep(0.15)


def valid_zip(path, required, *, check_crc):
    """Check the flat SEC layout. Verify every member before promotion."""
    try:
        with ZipFile(path) as archive:
            names = archive.namelist()
            if not required.issubset(names) or len(names) != len(set(names)):
                return False
            for entry in archive.infolist():
                if (
                    not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9_. -]*", entry.filename
                    )
                    or stat.S_ISLNK(entry.external_attr >> 16)
                    or entry.flag_bits & 1
                ):
                    return False
            return not check_crc or archive.testzip() is None
    except (
        FileNotFoundError,
        BadZipFile,
        EOFError,
        zlib.error,
        NotImplementedError,
    ):
        return False


def _validator(etag, date):
    if re.fullmatch(r'"[^"]*"', etag):
        return etag
    return date if http_iso(date) else ""


@dataclass(frozen=True)
class _Resume:
    offset: int
    validator: str
    date: str
    total: int | None


def _resume(part, url, modified):
    if not part.is_file() or not (offset := part.stat().st_size):
        return None
    record = read_dcf(part)
    date = record.get("Last-Modified", "")
    validator = _validator(record.get("ETag", ""), date)
    if not validator or record.get("URL") != url:
        return None
    if date and modified and http_iso(date) != http_iso(modified):
        return None
    try:
        # R can write large counts in scientific notation or omit Total.
        total = int(float(record["Total"])) if record.get("Total") else None
    except (ValueError, OverflowError):
        return None
    return _Resume(offset, validator, date, total)


def _range(response, resume, size):
    h = response.headers
    match = re.fullmatch(
        r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", h.get("content-range", "")
    )
    if not resume or not match:
        return None
    start, end, total = map(int, match.groups())
    date = h.get("last-modified", "")
    if (
        start != resume.offset
        or not start <= end < total
        or _validator(h.get("etag", ""), date) != resume.validator
        or (resume.date and date and resume.date != date)
        or (resume.total is not None and resume.total != total)
        or (size is not None and size != end - start + 1)
    ):
        return None
    return end + 1, total


def _discard(part):
    part.unlink(missing_ok=True)
    sidecar(part).unlink(missing_ok=True)


def _receive(response, part, resume, url, modified, required):
    status = response.status_code
    if status == 416 and resume:
        _discard(part)
        raise _Retry("HTTP 416, restarting from byte zero")
    response.raise_for_status()
    if status not in (200, 206):
        raise ValueError(f"Unexpected HTTP {status} for {url}")
    headers = response.headers
    if headers.get("content-encoding", "identity").lower() != "identity":
        raise ValueError("Expected identity encoding for a ZIP download")
    date = headers.get("last-modified", "")
    size = (
        int(headers["content-length"]) if "content-length" in headers else None
    )
    if status == 206:
        bounds = _range(response, resume, size)
        if bounds is None:
            _discard(part)
            raise _Retry("Inconsistent partial response, restarting")
        end, total = bounds
    else:
        # A full response to If-Range always starts a new representation.
        _discard(part)
        end = total = size
    write_dcf(
        part,
        {
            "URL": url,
            "ETag": headers.get("etag", ""),
            "Last-Modified": date,
            "Total": "" if total is None else str(total),
        },
    )
    # Preserve short reads even when the connection dies within a block.
    start = monotonic()
    received = 0
    with part.open("ab" if status == 206 else "wb") as out:
        for chunk in response.iter_raw():
            out.write(chunk)
            # A slow trickle can keep the socket's idle timeout from firing.
            received += len(chunk)
            elapsed = monotonic() - start
            if elapsed >= 60:
                if received < 1000 * elapsed:
                    raise _Retry("Transfer below 1,000 bytes/s for 60 seconds")
                start, received = monotonic(), 0
    actual = part.stat().st_size
    if end is not None and actual > end:
        _discard(part)
        raise _Retry("Received more bytes than the requested range")
    if total is not None and actual != total:
        raise _Retry("Incomplete download")
    if not valid_zip(part, required, check_crc=True):
        _discard(part)
        raise _Retry("Invalid ZIP archive")
    return date or modified


def transfer(client, url, part, modified, required):
    def attempt():
        resume = _resume(part, url, modified)
        headers = {}
        if resume:
            client.log(f"Resuming {url} at byte {resume.offset}")
            headers = {
                "Range": f"bytes={resume.offset}-",
                "If-Range": resume.validator,
            }
        with client.stream("GET", url, headers=headers) as response:
            return _receive(response, part, resume, url, modified, required)

    return client.retry(url, attempt)
