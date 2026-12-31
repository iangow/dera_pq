"""SEC archive discovery, shared ZIP cache and Parquet updates."""

import re
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import polars as pl
import pyarrow as pa

from ._cache import (
    BASE,
    NOTES,
    cache_lock,
    dera_cache_dir,
    http_iso,
    promote,
    read_dcf,
    sidecar,
)
from ._http import SECClient, transfer, valid_zip
from ._settings import dera_data_dir
from ._tables import (
    NOTES_SPECS,
    PERIOD,
    SPECS,
    ZIP_SUFFIX,
    Names,
    archive_info,
    conversion_tables,
    names,
)
from .convert import (
    Strategy,
    _archive_parquet,
    _convert_open,
    _metadata,
    convert_dera_file,
    dera_file_metadata,
)
from .periods import check_dera

Cache = bool | str | Path
_COLUMNS = {
    "file": pl.String,
    "last_modified": pl.String,
    "last_modified_utc": pl.String,
}


@dataclass(frozen=True)
class _Source:
    page: str
    base: str
    pattern: str
    required: frozenset[str]


_SOURCES = {
    "dera": _Source(
        "https://www.sec.gov/data-research/sec-markets-data/financial-statement-data-sets",
        BASE,
        PERIOD["dera"] + ZIP_SUFFIX["dera"],
        frozenset(f"{name}.txt" for name in SPECS),
    ),
    "dera_notes": _Source(
        "https://www.sec.gov/data-research/financial-statement-notes-data-sets",
        NOTES,
        PERIOD["dera_notes"] + ZIP_SUFFIX["dera_notes"],
        frozenset(
            name.removesuffix("_notes") + ".tsv" for name in NOTES_SPECS
        ),
    ),
}


class _Links(HTMLParser):
    def __init__(self, pattern):
        super().__init__()
        self.pattern = pattern
        self.files = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a" and (href := dict(attrs).get("href")):
            name = urlsplit(href).path.rsplit("/", 1)[-1]
            if re.fullmatch(self.pattern, name):
                self.files.add(name)


def _listing(client, source):
    # Request only canonical SEC URLs, regardless of the link's host.
    page = client.retry(
        source.page, lambda: client.get(source.page).raise_for_status().text
    )
    links = _Links(source.pattern)
    links.feed(page)
    links.close()
    if not links.files:
        raise ValueError(f"No SEC ZIP links found on {source.page}")
    return sorted(links.files)


def _available(client, source):
    for file in _listing(client, source):
        modified = client.last_modified(source.base + file)
        yield file, modified, http_iso(modified)


def available_dera_files(
    dataset: str = "dera",
    *,
    user_agent: str | None = None,
    quiet: bool = False,
    max_tries: int = 10,
) -> pl.DataFrame:
    """List ZIPs for a data set on the SEC website.

    Read the SEC listing and request the HTTP headers for each archive.
    Local ZIPs and Parquet files do not affect the listing. The ZIP
    contents are not downloaded.

    Parameters
    ----------
    dataset : {"dera", "dera_notes"}
        Use ``dera`` for statements or ``dera_notes`` for statements and notes.
    user_agent : str, optional
        Name and contact email for SEC requests. Defaults to ``SEC_USER_AGENT``.
    quiet : bool
        Suppress progress messages when true.
    max_tries : int
        Maximum attempts per request, including the first attempt.

    Returns
    -------
    polars.DataFrame
        One row per archive with ``file``, the SEC ``last_modified`` header and
        its UTC representation, ``last_modified_utc``.

    Examples
    --------
    >>> import dera_pq as dp
    >>> files = dp.available_dera_files("dera_notes")
    """
    if dataset not in _SOURCES:
        raise ValueError("Expected 'dera' or 'dera_notes'")
    with SECClient(user_agent, quiet, max_tries) as client:
        rows = list(_available(client, _SOURCES[dataset]))
    return pl.DataFrame(rows, schema=_COLUMNS, orient="row")


def available_dera(**kwargs) -> pl.DataFrame:
    """List quarterly financial statement ZIPs on the SEC website.

    Query the SEC listing and revision dates without downloading ZIPs.
    The result is independent of the local ZIP cache and Parquet files.

    Parameters
    ----------
    **kwargs
        Optional ``user_agent``, ``quiet`` and ``max_tries`` arguments passed
        to ``available_dera_files()``.

    Returns
    -------
    polars.DataFrame
        One row per archive with ``file``, the SEC ``last_modified`` header and
        its UTC representation, ``last_modified_utc``.

    Examples
    --------
    >>> import dera_pq as dp
    >>> files = dp.available_dera()
    """
    return available_dera_files("dera", **kwargs)


def available_dera_notes(**kwargs) -> pl.DataFrame:
    """List quarterly and monthly notes ZIPs on the SEC website.

    Query the SEC listing and revision dates without downloading ZIPs.
    The result is independent of the local ZIP cache and Parquet files.

    Parameters
    ----------
    **kwargs
        Optional ``user_agent``, ``quiet`` and ``max_tries`` arguments passed
        to ``available_dera_files()``.

    Returns
    -------
    polars.DataFrame
        One row per archive with ``file``, the SEC ``last_modified`` header and
        its UTC representation, ``last_modified_utc``.

    Examples
    --------
    >>> import dera_pq as dp
    >>> files = dp.available_dera_notes()
    """
    return available_dera_files("dera_notes", **kwargs)


def cached_dera(
    dataset: str = "dera",
    cache: str | Path | None = None,
) -> pl.DataFrame:
    """List ZIPs in the local cache.

    Check local filenames without contacting the SEC or opening the ZIPs.
    Exclude partial transfers and archived copies. Use ``available_dera()``
    or ``available_dera_notes()`` for the listing on the SEC website.

    Parameters
    ----------
    dataset : {"dera", "dera_notes"}
        Use ``dera`` for statements or ``dera_notes`` for notes.
    cache : str or Path, optional
        Exact directory containing the ZIPs. Defaults to the selected
        data set's ``dera_cache_dir()``.

    Returns
    -------
    polars.DataFrame
        One row per ZIP with ``file``, ``last_modified``, ``last_modified_utc``
        and ``size_bytes``. Revision dates come from adjacent ``.zip.dcf``
        records. Unknown revisions are null. A missing cache gives zero rows.

    Examples
    --------
    >>> import dera_pq as dp
    >>> files = dp.cached_dera()
    >>> notes = dp.cached_dera("dera_notes")
    """
    if dataset not in _SOURCES:
        raise ValueError("Expected 'dera' or 'dera_notes'")
    folder = (
        dera_cache_dir(dataset) if cache is None else Path(cache).expanduser()
    )
    rows = []
    for path in sorted(folder.glob("*.zip")):
        if (
            re.fullmatch(_SOURCES[dataset].pattern, path.name)
            and path.is_file()
        ):
            modified = read_dcf(path).get("Last-Modified") or None
            rows.append(
                (
                    path.name,
                    modified,
                    http_iso(modified) or None,
                    path.stat().st_size,
                )
            )
    schema = {**_COLUMNS, "size_bytes": pl.Int64}
    return pl.DataFrame(rows, schema=schema, orient="row")


def _cache_folder(dataset, cache):
    return (
        dera_cache_dir(dataset) if cache is True else Path(cache).expanduser()
    )


@contextmanager
def _cache_hit(file, cache, check_revision):
    """Keep a local ZIP locked through any conversion it supplies."""
    dataset, _ = archive_info(file)
    if not isinstance(check_revision, bool):
        raise TypeError("check_revision must be a boolean")
    if check_revision or cache is False:
        yield None
        return

    path = _cache_folder(dataset, cache) / file
    source = _SOURCES[dataset]
    if path.is_file():
        with cache_lock(path):
            if valid_zip(path, source.required, check_crc=False):
                record = read_dcf(path)
                date = record.get("Last-Modified", "")
                if record.get("URL") != source.base + file or not http_iso(
                    date
                ):
                    date = ""
                yield path, date
                return
    yield None


@contextmanager
def _one_zip(
    file,
    cache,
    archive,
    check_revision,
    user_agent,
    quiet,
    max_tries,
    *,
    keep=False,
):
    # A local hit needs neither an HTTP client nor SEC credentials.
    with _cache_hit(file, cache, check_revision) as hit:
        if hit is not None:
            yield hit
            return
    with (
        SECClient(user_agent, quiet, max_tries) as client,
        _local_zip(client, file, cache, archive, keep=keep) as data,
    ):
        yield data


@contextmanager
def _local_zip(client, file, cache, archive, *, modified=None, keep=False):
    dataset, _ = archive_info(file)
    source = _SOURCES[dataset]
    url = source.base + file
    if modified is None:
        modified = client.last_modified(url)

    temporary = None
    if cache is False:
        temporary = TemporaryDirectory(delete=False)
        directory = Path(temporary.name)
    else:
        directory = _cache_folder(dataset, cache)
        directory.mkdir(parents=True, exist_ok=True)
    dest = directory / file
    try:
        # Keep the lock through conversion so the revision describes the
        # exact bytes being read, even if another updater is running.
        with cache_lock(dest) if temporary is None else nullcontext():
            if temporary is None and _current_zip(
                dest, url, modified, source.required
            ):
                client.log(f"Using cached {dest}")
                yield dest, modified
                return
            client.log(f"Downloading {url}")
            part = directory / (file + ".part")
            revision = transfer(client, url, part, modified, source.required)
            if temporary is None:
                previous = promote(part, dest, url, revision, archive)
                if previous:
                    client.log(f"Archived {previous}")
            else:
                part.replace(dest)
                sidecar(part).unlink()
            client.log(f"Downloaded {url}")
            yield dest, revision
            if keep:
                temporary = None
    finally:
        if temporary is not None:
            temporary.cleanup()


def _current_zip(path, url, modified, required):
    # R reuses a valid local ZIP when HEAD supplies no revision.
    if modified:
        record = read_dcf(path)
        iso = http_iso(modified)
        if not iso or record.get("URL") != url:
            return False
        if http_iso(record.get("Last-Modified")) != iso:
            return False
    return valid_zip(path, required, check_crc=False)


def download_dera_file(
    file: str,
    *,
    cache: Cache = True,
    check_revision: bool = True,
    archive: bool = False,
    user_agent: str | None = None,
    quiet: bool = False,
    max_tries: int = 10,
) -> Path:
    """Download or reuse a standard or notes ZIP.

    An interrupted transfer can resume when the server confirms the
    revision. A new ZIP must pass member and CRC checks before replacement.

    Parameters
    ----------
    file : str
        Exact SEC basename, such as ``2024q1.zip`` or ``2025_10_notes.zip``.
    cache : bool or path
        Use the shared R cache by default. A path sets the exact directory
        containing the ZIP. False disables persistent caching.
    check_revision : bool
        By default, check the SEC revision. False reuses a cached ZIP
        with the expected members without a remote check. Missing or
        unusable ZIPs follow the usual download rules. A cached copy
        can be out of date.
    archive : bool
        Copy the old ZIP and its metadata, if present, into a timestamped
        ``archive/`` folder before a validated replacement. Requires caching.
    user_agent : str, optional
        Name and contact email for SEC requests. Defaults to ``SEC_USER_AGENT``.
    quiet : bool
        Suppress progress messages when true.
    max_tries : int
        Maximum attempts per request, including the first attempt.

    Returns
    -------
    pathlib.Path
        Path to the local ZIP. With ``cache=False``, the caller is responsible
        for removing the temporary file and its private directory.

    Examples
    --------
    >>> import dera_pq as dp
    >>> path = dp.download_dera_file("2024q1.zip", archive=True)
    """
    with _one_zip(
        file,
        cache,
        archive,
        check_revision,
        user_agent,
        quiet,
        max_tries,
        keep=True,
    ) as (path, _):
        return path


def update_dera_file(
    file: str,
    data_dir: str | Path | None = None,
    *,
    cache: Cache = True,
    check_revision: bool = True,
    skip_existing: bool = False,
    archive: bool = False,
    user_agent: str | None = None,
    quiet: bool = False,
    max_tries: int = 10,
    strategy: Strategy = "auto",
    tables: Names | None = None,
    source: str = "zip",
) -> dict[str, Path]:
    """Convert selected tables from a full ZIP or individual SEC members.

    By default, reconvert the requested tables even on a cache hit.
    Other tables are left alone. With ``cache=False``, temporary files
    are removed on exit.

    Parameters
    ----------
    file : str
        SEC filename such as ``2024q1.zip`` or ``2025_10_notes.zip``.
    data_dir : str or Path, optional
        Root of the Parquet repository. Defaults to ``DATA_DIR`` and then
        the working directory. Tables go under ``dera/`` or ``dera_notes/``.
    source : {"zip", "sec"}
        With ``"zip"``, download or reuse a full ZIP. With ``"sec"``, read
        just the selected members from the SEC or a matching cached ZIP.
        Direct reads never populate or replace the ZIP cache. Use
        ``cache=False`` to bypass it. A repair may reread a member.
    cache : bool or path
        Use the shared R cache by default. A path sets the exact directory
        containing the ZIP. False disables persistent caching.
    check_revision : bool
        By default, check the SEC revision. False reuses a cached ZIP
        with the expected members without a remote check. Missing or
        unusable ZIPs follow the usual download rules. A cached copy
        can be out of date.
    skip_existing : bool
        Reuse each requested Parquet file with a readable footer, without
        checking its revision. If all are readable, return their paths
        without opening a ZIP or contacting the SEC. Otherwise, convert
        only missing or unreadable tables. ``check_revision`` controls
        whether to check the cached ZIP used for that conversion.
    archive : bool
        Save replaced Parquet files under ``archive/`` with the old SEC ZIP
        revision in each filename. Reuse byte-identical archived copies.
        Also keep the old ZIP and its metadata if replacing a cached ZIP.
    user_agent : str, optional
        Name and contact email for SEC requests. Defaults to ``SEC_USER_AGENT``.
    quiet : bool
        Suppress progress messages when true.
    max_tries : int
        Maximum attempts per request, including the first attempt.
    strategy : {"auto", "memory", "tempfile"}
        By default, stream checked batches to Parquet and retry a table
        that needs repairs. To use the diagnostic reader from the start,
        buffer statements in memory or extract them to a temporary file.
        Both alternatives read notes in batches with PyArrow.
    tables : str or iterable of str, optional
        Omit to convert all tables in each ZIP (four statements or eight
        notes). Use table names as in ``load_dera()``, including the ``_notes``
        suffix for notes tables. Unselected tables are left untouched.

    Returns
    -------
    dict
        Paths to all requested Parquet files, including reused files,
        keyed by table name in request order.

    Examples
    --------
    >>> import dera_pq as dp
    >>> paths = dp.update_dera_file("2024q1.zip", tables=["sub", "num"])
    >>> notes = dp.update_dera_file("2024q1_notes.zip", tables="txt_notes")
    """
    dataset, period = archive_info(file)
    tables = conversion_tables(dataset, tables, strategy)
    _check_source(source)
    if not isinstance(skip_existing, bool):
        raise TypeError("skip_existing must be a boolean")
    if not isinstance(check_revision, bool):
        raise TypeError("check_revision must be a boolean")

    root = dera_data_dir(data_dir)
    paths = {t: root / dataset / f"{t}_{period}.parquet" for t in tables}
    if skip_existing:
        tables = tuple(
            t
            for t in tables
            if not check_dera(period, dataset, root, tables=t)["complete"]
        )
        if not tables:
            return paths

    # Both sources keep a cached ZIP locked until conversion finishes.
    if source == "sec":
        archive_source = _cache_hit(file, cache, check_revision)
    else:
        archive_source = _one_zip(
            file, cache, archive, check_revision, user_agent, quiet, max_tries
        )
    with archive_source as local:
        if local is None:
            _direct(
                file,
                dataset,
                root,
                tables,
                strategy,
                cache,
                user_agent,
                max_tries,
                archive=archive,
            )
        else:
            path, revision = local
            convert_dera_file(
                path,
                root,
                last_modified=revision,
                strategy=strategy,
                tables=tables,
                archive=archive,
            )
    return paths


def _check_source(source):
    if source not in ("zip", "sec"):
        raise ValueError("source must be 'zip' or 'sec'")


def _direct(
    file,
    dataset,
    root,
    tables,
    strategy,
    cache,
    user_agent,
    max_tries,
    *,
    archive,
    checked=None,
):
    from .sec import _open_sec

    with _open_sec(file, dataset, cache, user_agent, max_tries=max_tries) as (
        remote,
        local,
    ):
        # The ZIP may have changed between HEAD and the directory GET.
        # Never mark skipped tables with the new revision.
        if checked is not None and remote.modified == checked[0]:
            tables = checked[1]
        paths, _ = _convert_open(
            local or remote,
            dera_data_dir(root) / dataset,
            strategy,
            _metadata(Path(file), remote.modified),
            tables,
            archive=archive,
        )
        return paths, remote.modified


def _current_table(path, file, iso, table):
    if not iso:
        return False
    try:
        meta = dera_file_metadata(path)
    except (FileNotFoundError, pa.ArrowInvalid):
        return False
    return (
        meta.get("last_modified_utc") == iso
        and http_iso(meta.get("last_modified")) == iso
        and meta.get("dera_dataset") == path.parent.name
        and meta.get("dera_source_file") == file
        and meta.get("dera_source_table") == table
    )


def _requested_files(files):
    """Validate the whole request before any network or file operations."""
    files = names(files, "files")
    dataset, _ = archive_info(files[0])
    seen = set()
    for file in files:
        kind, period = archive_info(file)
        if kind != dataset:
            raise ValueError("Request statements and notes in separate calls")
        if period in seen:
            raise ValueError(f"Multiple ZIP names for {period}")
        seen.add(period)
    return dataset, files


def _archive_orphans(folder, files, tables, client):
    """Only a successful listing-based refresh can retire local periods."""
    listed = {archive_info(file)[1] for file in files}
    pattern = re.compile(rf"({'|'.join(tables)})_({PERIOD['dera_notes']})")
    missing = {}
    for path in sorted(folder.glob("*.parquet")):
        match = pattern.fullmatch(path.stem)
        if not match or match[2] in listed:
            continue
        if path.is_file() and not path.is_symlink():
            missing.setdefault(match[2], []).append(path)

    for period, paths in missing.items():
        for path in paths:
            _archive_parquet(path)
            path.unlink()
        noun = "file" if len(paths) == 1 else "files"
        client.log(
            f"The SEC no longer lists {period}. Archived {len(paths)} "
            f"Parquet {noun} under {folder / 'archive'}."
        )
    return bool(missing)


def update_dera(
    data_dir: str | Path | None = None,
    *,
    dataset: str | None = None,
    cache: Cache = True,
    check_revision: bool = True,
    archive: bool = False,
    archive_orphans: bool = True,
    user_agent: str | None = None,
    quiet: bool = False,
    max_tries: int = 10,
    force: bool = False,
    strategy: Strategy = "auto",
    files: Names | None = None,
    tables: Names | None = None,
    source: str = "zip",
) -> pl.DataFrame:
    """Update missing or revised Parquet tables for selected SEC ZIPs.

    By default, check all statement quarters and all four statement tables.
    A selection limits both revision checks and conversion. When ``files``
    is omitted, a notes table such as ``num_notes`` selects the notes
    listing. Give explicit filenames to restrict periods. Unselected
    Parquet files are left alone.
    With ``check_revision=False``, supply ``files`` to avoid SEC discovery.
    The updater compares Parquet metadata to the cached ZIP revision.
    An unknown ZIP revision requires reconversion.

    Parameters
    ----------
    data_dir : str or Path, optional
        Root of the Parquet repository. Defaults to ``DATA_DIR`` and then
        the working directory. Tables go under ``dera/`` or ``dera_notes/``.
    dataset : {"dera", "dera_notes"}, optional
        Select the full listing, including all eight notes tables for
        ``"dera_notes"``. Inferred from filenames or tables when supplied.
        Defaults to statements.
    source : {"zip", "sec"}
        With ``"zip"``, download or reuse a full ZIP. With ``"sec"``, read
        just the selected members from the SEC or a matching cached ZIP.
        Direct reads never populate or replace the ZIP cache. Use
        ``cache=False`` to bypass it. A repair may reread a member.
    cache : bool or path
        Use the shared R cache by default. A path sets the exact directory
        containing the ZIP. False disables persistent caching.
    check_revision : bool
        By default, check the SEC revision. False reuses a cached ZIP
        with the expected members without a remote check. Missing or
        unusable ZIPs follow the usual download rules. A cached copy
        can be out of date.
    archive : bool
        Save replaced Parquet files under ``archive/`` with the old SEC ZIP
        revision in each filename. Reuse byte-identical archived copies.
        Also keep the old ZIP and its metadata if replacing a cached ZIP.
    archive_orphans : bool
        After a successful notes listing update, archive selected tables
        for periods the SEC no longer lists. Report the periods and archive
        location unless quiet. Pass False to keep them in place. Independent
        of ``archive``. Giving explicit ``files`` never retires other periods.
    user_agent : str, optional
        Name and contact email for SEC requests. Defaults to ``SEC_USER_AGENT``.
    quiet : bool
        Suppress progress messages when true.
    max_tries : int
        Maximum attempts per request, including the first attempt.
    force : bool
        Reconvert requested tables even if current, reusing cached ZIPs.
    strategy : {"auto", "memory", "tempfile"}
        By default, stream checked batches to Parquet and retry a table
        that needs repairs. To use the diagnostic reader from the start,
        buffer statements in memory or extract them to a temporary file.
        Both alternatives read notes in batches with PyArrow.
    files : str or iterable of str, optional
        Exact SEC filenames for one data set. When supplied, skip discovery
        and limit SEC requests to these files. Use a separate call for
        notes.
    tables : str or iterable of str, optional
        Omit to convert all tables in each ZIP (four statements or eight
        notes). Use table names as in ``load_dera()``, including the ``_notes``
        suffix for notes tables. Unselected tables are left untouched.

    Returns
    -------
    polars.DataFrame
        Updated ZIPs with ``file``, ``last_modified`` and ``last_modified_utc``.
        The result is empty when all requested tables are current.

    Examples
    --------
    >>> import dera_pq as dp
    >>> notes = dp.update_dera(dataset="dera_notes")
    >>> updates = dp.update_dera(
    ...     files="2024q1_notes.zip", tables="num_notes", source="sec"
    ... )
    >>> updates = dp.update_dera(files=["2024q1.zip", "2024q2.zip"])
    >>> notes = dp.update_dera(
    ...     files=["2024q1_notes.zip", "2025_10_notes.zip"],
    ...     tables=["num_notes", "dim_notes", "txt_notes"],
    ... )
    """
    _check_source(source)
    if dataset is not None and dataset not in _SOURCES:
        raise ValueError("Expected 'dera' or 'dera_notes'")
    if files is not None:
        kind, files = _requested_files(files)
        if dataset is not None and dataset != kind:
            raise ValueError(
                "ZIP filenames do not match the requested dataset"
            )
        dataset = kind
    if dataset is None:
        dataset = "dera"
        if tables is not None:
            tables = names(tables, "tables")
            if tables[0] in NOTES_SPECS:
                dataset = "dera_notes"
    retire = files is None and dataset == "dera_notes" and archive_orphans
    tables = conversion_tables(dataset, tables, strategy)
    root = dera_data_dir(data_dir)
    updated = []
    listing = _SOURCES[dataset]
    with ExitStack() as session:
        client = None
        if files is None:
            client = session.enter_context(
                SECClient(user_agent, quiet, max_tries)
            )
            files = _listing(client, listing)
        for file in files:
            _, period = archive_info(file)
            with ExitStack() as current:
                hit = current.enter_context(
                    _cache_hit(file, cache, check_revision)
                )
                if hit is None:
                    if client is None:
                        client = session.enter_context(
                            SECClient(user_agent, quiet, max_tries)
                        )
                    modified = client.last_modified(listing.base + file)
                else:
                    _, modified = hit
                iso = http_iso(modified)
                needed = [
                    table
                    for table in tables
                    if force
                    or not _current_table(
                        root / dataset / f"{table}_{period}.parquet",
                        file,
                        iso,
                        table,
                    )
                ]
                if not needed:
                    continue
                if source == "sec" and hit is None:
                    _, revision = _direct(
                        file,
                        dataset,
                        root,
                        tables,
                        strategy,
                        cache,
                        user_agent,
                        max_tries,
                        archive=archive,
                        checked=(modified, needed),
                    )
                    updated.append((file, revision, http_iso(revision)))
                    continue
                path, revision = hit or current.enter_context(
                    _local_zip(client, file, cache, archive, modified=modified)
                )
                # The GET may have been served a newer ZIP than the HEAD.
                if http_iso(revision) != iso:
                    needed = tables
                convert_dera_file(
                    path,
                    root,
                    last_modified=revision,
                    strategy=strategy,
                    tables=needed,
                    archive=archive,
                )
                updated.append((file, revision, http_iso(revision)))
        archived = retire and _archive_orphans(
            root / dataset, files, tables, client
        )
        if not updated and not archived and client is not None:
            client.log(f"No updates needed for {dataset}.")
    return pl.DataFrame(updated, schema=_COLUMNS, orient="row")


def update_dera_notes(
    data_dir: str | Path | None = None, **kwargs
) -> pl.DataFrame:
    """Update missing or revised Financial Statement and Notes tables.

    Equivalent to ``update_dera(dataset="dera_notes")``. By default, check
    all eight tables for every period on the SEC notes listing. After a
    successful listing update, report and archive retired periods for the
    selected tables. Specify ``files`` to update only those ZIPs and leave
    all other periods in place.

    Parameters
    ----------
    data_dir : str or Path, optional
        Parquet root. Defaults to ``DATA_DIR`` and then the working directory.
    **kwargs
        Other options for ``update_dera()``, such as ``tables``, ``files``,
        ``source`` and ``archive_orphans``. The dataset is fixed to notes.

    Returns
    -------
    polars.DataFrame
        Updated ZIPs with ``file``, ``last_modified`` and ``last_modified_utc``.

    Examples
    --------
    >>> import dera_pq as dp
    >>> notes = dp.update_dera_notes()
    >>> amounts = dp.update_dera_notes(tables="num_notes", source="sec")
    """
    return update_dera(data_dir, dataset="dera_notes", **kwargs)
