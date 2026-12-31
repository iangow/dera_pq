"""Script real loopback responses, including truncated HTTP bodies."""

import io
import os
import shutil
import subprocess
import threading
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import httpx
import pytest

import dera_pq as dp
from dera_pq import _http
from dera_pq._cache import cache_lock, read_dcf, sidecar
from dera_pq._tables import NOTES_SPECS, SPECS
from dera_pq.download import _SOURCES

NAME = "2024q1.zip"
DATE = "Wed, 15 Nov 2023 21:46:14 GMT"
NEXT = "Thu, 16 Nov 2023 21:46:14 GMT"
AGENT = "Fixture test@example.org"
ROOT = Path(__file__).resolve().parents[2]


def make_zip(dataset="dera", label=b"original"):
    # Byte comparisons must not depend on when the ZIP was generated.
    stamp = (2024, 1, 1, 0, 0, 0)
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        for name in sorted(_SOURCES[dataset].required):
            header = (
                SPECS[name[:-4]]["columns"].replace(" ", "\t")
                if dataset == "dera"
                else NOTES_SPECS[name[:-4] + "_notes"]["columns"].replace(
                    " ", "\t"
                )
            )
            z.writestr(ZipInfo(name, stamp), header + "\n")
        z.writestr(ZipInfo("readme.htm", stamp), label)
    return stream.getvalue()


@pytest.fixture
def sec(tmp_path, monkeypatch):
    root = tmp_path / "R cache"
    monkeypatch.setenv("R_USER_CACHE_DIR", str(root))
    monkeypatch.setenv("SEC_USER_AGENT", AGENT)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    waits = []
    monkeypatch.setattr(_http, "sleep", waits.append)
    state = SimpleNamespace(
        requests=[],
        actions=deque(),
        waits=waits,
        modified=DATE,
        payload=make_zip(),
        listing=[NAME],
        cache=dp.dera_cache_dir(),
        output=tmp_path / "data",
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            state.requests.append((self.command, self.path, self.headers))
            page = self.path.startswith("/page/")
            action = (
                "head"
                if self.command == "HEAD"
                else "page"
                if page
                else "full"
            )
            if state.actions and (
                action == "full" or state.actions[0] == action + "-error"
            ):
                action = state.actions.popleft()
            if action == "drop":
                return
            headers = {"Last-Modified": state.modified, "ETag": '"old"'}
            status = 200
            body = state.payload
            if action == "page":
                body = (
                    '<a href="/unrelated.zip">noise</a>'
                    + "".join(
                        f'<a href="files/{name}?download=1">zip</a>'
                        for name in state.listing
                    )
                ).encode()
            if action in ("head-error", "page-error"):
                action = 503
            if isinstance(action, int):
                status = action
                body = b""
                if status == 429:
                    headers["Retry-After"] = "3"
            if action in ("changed", "wrong-tag"):
                headers.update({"ETag": '"new"', "Last-Modified": NEXT})
                body = make_zip(label=b"replaced")
            if action in ("interrupt-date", "partial-date"):
                headers["ETag"] = 'W/"weak"'
            if action == "interrupt-unknown":
                headers = {}
            if action in (
                "partial",
                "partial-date",
                "wrong-start",
                "wrong-tag",
                "wrong-total",
                "short-range",
            ):
                status = 206
                offset = int(self.headers["Range"][6:-1])
                start = offset if action != "wrong-start" else offset - 1
                total = len(body) + int(action == "wrong-total")
                end = offset + 32 if action == "short-range" else len(body)
                headers["Content-Range"] = f"bytes {start}-{end - 1}/{total}"
                body = body[offset:end]
            if action == "corrupt":
                body = body.replace(b"original", b"damaged!")
            if action == "garbage":
                body = b"invalid zip"
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if self.command == "HEAD":
                return
            if str(action).startswith("interrupt"):
                self.wfile.write(body[:64])
                self.wfile.flush()
                threading.Event().wait(0.1)
            else:
                self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}/"
        for dataset, src in _SOURCES.items():
            monkeypatch.setitem(
                _SOURCES,
                dataset,
                replace(
                    src,
                    page=base + "page/" + dataset,
                    base=base + "archives/" + dataset + "/",
                ),
            )
        thread = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


def test_discovery_and_contact(sec, monkeypatch):
    sec.listing = [NAME, "2010q3.zip", NAME]
    sec.actions.extend(["page-error", "head-error"])
    found = dp.available_dera(
        user_agent="Override other@example.org", quiet=True
    )
    assert found["file"].to_list() == ["2010q3.zip", NAME]
    assert found["last_modified_utc"].unique().to_list() == [
        "2023-11-15T21:46:14Z"
    ]
    assert len(sec.waits) == 2
    assert all(
        r[2]["User-Agent"] == "Override other@example.org"
        for r in sec.requests
    )
    assert [r[0] for r in sec.requests] == [
        "GET",
        "GET",
        "HEAD",
        "HEAD",
        "HEAD",
    ]
    monkeypatch.delenv("SEC_USER_AGENT")
    for agent in (None, "no contact", "a@b\nBad: header"):
        with pytest.raises(ValueError, match="SEC_USER_AGENT"):
            dp.download_dera_file(NAME, user_agent=agent)


def test_notes_keep_exact_names(sec):
    sec.listing = [
        "2010q1_notes_1.zip",
        "2026_08_notes.zip",
        "2024q1_notes.zip",
    ]
    assert dp.available_dera_notes()["file"].to_list() == sorted(sec.listing)
    sec.payload = make_zip("dera_notes")
    for name in sec.listing:
        path = dp.download_dera_file(name)
        assert path == dp.dera_cache_dir("dera_notes") / name
        assert path.read_bytes() == sec.payload
        assert read_dcf(path)["URL"] == _SOURCES["dera_notes"].base + name
        files = dp.update_dera_file(name)
        assert list(files) == list(NOTES_SPECS)
        assert (
            dp.dera_file_metadata(files["sub_notes"])["dera_source_file"]
            == name
        )
    assert (
        dp.local_dera_periods("dera_notes")["complete"].to_list() == [True] * 3
    )


@pytest.mark.parametrize(
    ("first", "second", "validator"),
    [
        ("interrupt", "partial", '"old"'),
        ("interrupt-date", "partial-date", DATE),
    ],
)
def test_resume_across_calls(sec, first, second, validator, capsys):
    sec.actions.extend([first, second])
    with pytest.raises(RuntimeError, match="after 1"):
        dp.download_dera_file(NAME, max_tries=1)
    part = sec.cache / (NAME + ".part")
    assert part.stat().st_size == 64
    assert read_dcf(part)["Total"] == str(len(sec.payload))
    path = dp.download_dera_file(NAME)
    assert "Resuming" in capsys.readouterr().err
    headers = sec.requests[-1][2]
    assert headers["If-Range"] == validator
    assert headers["Range"] == "bytes=64-"
    assert headers["Accept-Encoding"] == "identity"
    assert headers["User-Agent"] == AGENT
    assert path.read_bytes() == sec.payload
    assert not part.exists() and not sidecar(part).exists()
    assert dp.download_dera_file(NAME, quiet=True, archive=True) == path
    assert sec.requests[-1][0] == "HEAD"
    assert not (sec.cache / "archive").exists()
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "response", [416, "wrong-start", "wrong-tag", "wrong-total"]
)
def test_inconsistent_range_restarts(sec, response):
    sec.actions.extend(["interrupt", response, "changed"])
    paths = dp.update_dera_file(NAME)
    assert sec.requests[-2][2]["Range"] == "bytes=64-"
    assert "Range" not in sec.requests[-1][2]
    assert (sec.cache / NAME).read_bytes() == make_zip(label=b"replaced")
    assert read_dcf(sec.cache / NAME)["Last-Modified"] == NEXT
    assert all(
        dp.dera_file_metadata(p)["last_modified"] == NEXT
        for p in paths.values()
    )


@pytest.mark.parametrize("action", ["full", "changed", "short-range"])
def test_range_ignored_or_bounded(sec, action):
    sec.actions.extend(["interrupt", action, "partial"])
    path = dp.download_dera_file(NAME)
    assert sec.requests[2][2]["Range"] == "bytes=64-"
    if action == "short-range":
        assert sec.requests[-1][2]["Range"] == "bytes=96-"
    assert path.read_bytes() == (
        make_zip(label=b"replaced") if action == "changed" else sec.payload
    )


def test_transient_errors_then_success(sec, capsys):
    sec.actions.extend(
        ["drop", 429, 408, 500, 502, 503, 504, "interrupt-unknown", "full"]
    )
    assert dp.download_dera_file(NAME, quiet=True).read_bytes() == sec.payload
    assert capsys.readouterr().err == ""
    assert "Range" not in sec.requests[-1][2]
    assert len(sec.waits) == 8
    assert (
        sec.waits[1] == 3 and 1 <= sec.waits[0] <= 2 and max(sec.waits) <= 60
    )
    later = datetime.now(UTC) + timedelta(seconds=30)
    assert 28 < _http._retry_after(format_datetime(later, usegmt=True)) <= 30


@pytest.mark.parametrize("status", [403, 404])
def test_permanent_http_failure(sec, status):
    sec.actions.append(status)
    with pytest.raises(httpx.HTTPStatusError, match=str(status)):
        dp.download_dera_file(NAME)
    assert not sec.waits


def test_failed_update_preserves_cache(sec):
    path = dp.download_dera_file(NAME)
    original = sidecar(path).read_bytes()
    sec.modified = NEXT
    sec.actions.extend(["corrupt", "garbage"] + [503] * 8)
    with pytest.raises(RuntimeError, match="10 attempts"):
        dp.download_dera_file(NAME, archive=True)
    assert len(sec.waits) == 9
    assert path.read_bytes() == sec.payload
    assert sidecar(path).read_bytes() == original
    assert not list(sec.cache.glob("*.part*"))
    assert not (sec.cache / "archive").exists()


def test_optional_archiving(sec):
    path = dp.download_dera_file(NAME)
    old_meta = sidecar(path).read_bytes()
    sec.modified = NEXT
    sec.actions.append("changed")
    assert dp.download_dera_file(NAME, archive=True) == path
    (saved,) = (sec.cache / "archive").glob("*/" + NAME)
    assert saved.read_bytes() == sec.payload
    assert sidecar(saved).read_bytes() == old_meta
    assert path.read_bytes() == make_zip(label=b"replaced")
    sec.modified = DATE
    dp.download_dera_file(NAME)
    assert list((sec.cache / "archive").glob("*/" + NAME)) == [saved]
    assert path.read_bytes() == sec.payload


def test_uncached_update_cleans_up(sec, monkeypatch, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    sec.actions.extend(["interrupt", "partial", "garbage"])
    paths = dp.update_dera_file(NAME, cache=False)
    assert dp.dera_file_metadata(paths["num"])["last_modified"] == DATE
    with pytest.raises(RuntimeError):
        dp.download_dera_file(NAME, cache=False, max_tries=1)
    assert not sec.cache.exists() and not list(scratch.iterdir())
    path = dp.download_dera_file(NAME, cache=False)
    assert path.read_bytes() == sec.payload and not sidecar(path).exists()


def test_incremental_update_and_force(sec):
    assert dp.update_dera()["file"].to_list() == [NAME]
    assert dp.update_dera().is_empty()
    target = sec.output / "dera" / "num_2024q1.parquet"
    target.unlink()
    assert dp.update_dera().height == 1 and target.exists()
    assert dp.update_dera(force=True).height == 1
    assert [r[0] for r in sec.requests if r[1].endswith(NAME)].count(
        "GET"
    ) == 1
    sec.modified = NEXT
    assert dp.update_dera()["last_modified"].to_list() == [NEXT]
    assert dp.dera_file_metadata(target)["last_modified"] == NEXT


def test_reject_bad_names_and_wrong_members(sec):
    for name in ("../2024q1.zip", "2024q5.zip", "https://invalid/2024q1.zip"):
        with pytest.raises(ValueError):
            dp.download_dera_file(name)
    assert not sec.requests
    sec.payload = make_zip("dera_notes")
    with pytest.raises(RuntimeError, match="Invalid ZIP"):
        dp.download_dera_file(NAME, max_tries=1)


def run_r(code, *args):
    if not shutil.which("Rscript"):
        pytest.skip("Rscript unavailable")
    return subprocess.check_output(
        [
            "Rscript",
            "--vanilla",
            "-e",
            'for(f in list.files("R", full.names=TRUE)) source(f); a <- commandArgs(TRUE);'
            'setwd(tempdir()); writeLines("",".env");' + code,
            *args,
        ],
        cwd=ROOT,
        text=True,
        timeout=20,
    )


def from_r(sec, *, interrupt=False):
    run_r(
        """
        cfg <- dera_datasets("dera")
        path <- .zip_cache_file(a[1], cfg)
        stopifnot(identical(path, a[2]))
        x <- try(download_zip(a[3], cache_file=path, last_modified=a[4],
                       required=vapply(cfg$table_specs, `[[`, "", "source"),
                       quiet=TRUE, max_tries=1L, archive=TRUE), silent=TRUE)
        if (a[5]=="interrupt") {
          stopifnot(inherits(x, "try-error"), file.size(paste0(path, ".part"))==64)
        } else {
          if (inherits(x, "try-error")) stop(as.character(x))
          stopifnot(.zip_cache_metadata_matches(path,a[4]))
        }
        """,
        NAME,
        sec.cache / NAME,
        _SOURCES["dera"].base + NAME,
        sec.modified,
        "interrupt" if interrupt else "complete",
    )


@pytest.mark.parametrize("starter", ["R", "Python"])
def test_interoperable_transfers_and_archives(sec, starter):
    sec.actions.extend(["interrupt", "partial"])
    path = sec.cache / NAME
    if starter == "R":
        from_r(sec, interrupt=True)
        dp.download_dera_file(NAME)
    else:
        with pytest.raises(RuntimeError):
            dp.download_dera_file(NAME, max_tries=1)
        from_r(sec)
    assert sec.requests[-1][2]["Range"] == "bytes=64-"
    assert sec.requests[-1][2]["If-Range"] == '"old"'
    assert path.read_bytes() == sec.payload
    original = sidecar(path).read_bytes()
    count = len(sec.requests)
    from_r(sec)
    dp.download_dera_file(NAME)
    assert len(sec.requests) == count + 1 and sec.requests[-1][0] == "HEAD"
    sec.modified = NEXT
    sec.actions.append("changed")
    if starter == "R":
        from_r(sec)
    else:
        dp.download_dera_file(NAME, archive=True)
    (saved,) = (sec.cache / "archive").glob("*/" + NAME)
    assert saved.read_bytes() == sec.payload
    assert sidecar(saved).read_bytes() == original
    assert read_dcf(path)["Last-Modified"] == NEXT
    assert path.read_bytes() == make_zip(label=b"replaced")


def test_lock_and_default_paths(tmp_path, monkeypatch):
    path = tmp_path / NAME
    code = "cat(is.null(filelock::lock(a[1], timeout=0)))"
    with cache_lock(path):
        assert run_r(code, str(path) + ".lock") == "TRUE"
    assert run_r(code, str(path) + ".lock") == "FALSE"
    monkeypatch.delenv("R_USER_CACHE_DIR", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    for var in (None, "XDG_CACHE_HOME", "R_USER_CACHE_DIR", "RAW_DATA_DIR"):
        if var:
            monkeypatch.setenv(var, str(tmp_path / var))
        for dataset in ("dera", "dera_notes"):
            actual = run_r(
                'cat(dirname(.zip_cache_file("file.zip",dera_datasets(a[1]))))',
                dataset,
            )
            assert dp.dera_cache_dir(dataset) == Path(actual)


def test_timeout_then_success(sec, monkeypatch):
    original = httpx.Client.head

    def timeout(client, *args, **kwargs):
        monkeypatch.setattr(httpx.Client, "head", original)
        raise httpx.ReadTimeout("read timed out")

    monkeypatch.setattr(httpx.Client, "head", timeout)
    assert dp.download_dera_file(NAME).is_file()
    assert len(sec.waits) == 1


def test_changed_head_invalidates_partial(sec):
    sec.actions.extend(["interrupt", "changed"])
    with pytest.raises(RuntimeError):
        dp.download_dera_file(NAME, max_tries=1)
    sec.modified = NEXT
    dp.download_dera_file(NAME)
    assert "Range" not in sec.requests[-1][2]


def test_slow_response_persists_partial(sec, monkeypatch):
    clock = iter([0, 61])
    monkeypatch.setattr(_http, "monotonic", lambda: next(clock))
    with pytest.raises(RuntimeError, match="Transfer below"):
        dp.download_dera_file(NAME, max_tries=1)
    assert (sec.cache / (NAME + ".part")).stat().st_size > 0


def test_previous_zip_without_dcf_is_archived(sec, tmp_path):
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / NAME).write_bytes(sec.payload)
    sec.actions.append("changed")
    path = dp.download_dera_file(NAME, cache=custom, archive=True)
    (saved,) = (custom / "archive").glob("*/" + NAME)
    assert path == custom / NAME
    assert saved.read_bytes() == sec.payload
    assert not sidecar(saved).exists()
    assert read_dcf(path)["Last-Modified"] == NEXT


def test_cannot_archive_leaves_old_files(sec):
    path = dp.download_dera_file(NAME)
    previous = sidecar(path).read_bytes()
    (sec.cache / "archive").write_text("occupied")
    sec.modified = NEXT
    sec.actions.append("changed")
    with pytest.raises(FileExistsError):
        dp.download_dera_file(NAME, archive=True)
    assert path.read_bytes() == sec.payload
    assert sidecar(path).read_bytes() == previous


def test_archive_updated_parquet_and_zip(sec):
    old = dp.update_dera_file(NAME, tables=["num", "sub"])
    payload = old["num"].read_bytes()
    folder = old["num"].parent / "archive"
    assert dp.update_dera(files=NAME, tables="num", archive=True).is_empty()
    assert not folder.exists()
    sec.modified = NEXT
    sec.actions.append("changed")
    result = dp.update_dera(files=NAME, tables="num", archive=True)
    assert result.height == 1
    (saved,) = folder.iterdir()
    assert saved.name == "num_2024q1_20231115T214614Z.parquet"
    assert saved.read_bytes() == payload
    (previous,) = (sec.cache / "archive").glob("*/" + NAME)
    assert previous.read_bytes() == sec.payload
    assert sidecar(previous).is_file()
    assert dp.dera_file_metadata(old["num"])["last_modified"] == NEXT
    assert dp.dera_file_metadata(old["sub"])["last_modified"] == DATE
    dp.update_dera_file(NAME, tables="sub", archive=True, check_revision=False)
    assert (folder / "sub_2024q1_20231115T214614Z.parquet").is_file()
    assert list((sec.cache / "archive").glob("*/" + NAME)) == [previous]


def test_selected_files_and_incremental_tables(sec):
    assert dp.update_dera(files=[NAME, NAME], tables=["sub", "sub"])[
        "file"
    ].to_list() == [NAME]
    assert [(r[0], r[1]) for r in sec.requests] == [
        (method, f"/archives/dera/{NAME}") for method in ("HEAD", "GET")
    ]
    folder = sec.output / "dera"
    sub = folder / "sub_2024q1.parquet"
    assert list(folder.iterdir()) == [sub]
    os.utime(sub, (10, 10))
    assert dp.update_dera(files=NAME, tables="sub").is_empty()
    assert dp.update_dera(files=NAME, tables=["num", "sub"]).height == 1
    assert sub.stat().st_mtime == 10
    num = folder / "num_2024q1.parquet"
    assert num.exists()
    assert sum(method == "GET" for method, *_ in sec.requests) == 1
    sec.modified = NEXT
    assert dp.update_dera(files=NAME, tables="num").height == 1
    assert dp.dera_file_metadata(num)["last_modified"] == NEXT
    assert dp.dera_file_metadata(sub)["last_modified"] == DATE
    assert dp.update_dera(files=NAME, tables="num", force=True).height == 1
    assert sub.stat().st_mtime == 10
    assert dp.update_dera(files=NAME).height == 1
    assert dp.local_dera_periods()["complete"].item()


def test_incremental_notes(sec):
    sec.payload = make_zip("dera_notes")
    files = ["2024q1_notes_1.zip", "2025_10_notes.zip"]
    tables = ["num_notes", "dim_notes", "txt_notes"]
    assert (
        dp.update_dera(files=files, tables=tables)["file"].to_list() == files
    )
    assert dp.update_dera(files=files, tables=tables).is_empty()
    assert all(r[1].startswith("/archives/dera_notes/") for r in sec.requests)
    found = dp.local_dera_periods("dera_notes", tables=tables)
    assert found["file"].to_list() == files
    assert found["n_tables"].to_list() == [3, 3]
    assert found["complete"].all()
    assert not dp.local_dera_periods("dera_notes")["complete"].any()
    assert dp.local_dera_periods("dera_notes", tables="sub_notes").is_empty()
    assert list(dp.update_dera_file(files[0], tables="sub_notes")) == [
        "sub_notes"
    ]
    assert dp.local_dera_periods("dera_notes")["n_tables"].to_list() == [4, 3]


def test_invalid_selection_before_requests(sec):
    for files, tables in [
        ([], None),
        ([NAME, "../bad.zip"], None),
        ([NAME, "2024q1_notes.zip"], None),
        (["2024q1_notes.zip", "2024q1_notes_1.zip"], None),
        (NAME, []),
        (NAME, ["sub", "num_notes"]),
        ("2025_10_notes.zip", ["num"]),
        (None, "bad"),
    ]:
        with pytest.raises(ValueError):
            dp.update_dera(files=files, tables=tables)
    with pytest.raises(ValueError):
        dp.update_dera_file(NAME, tables=["txt_notes"])
    assert not sec.requests


def test_skip_revision_uses_cache_without_credentials(sec, monkeypatch):
    path = dp.download_dera_file(NAME, check_revision=False)
    assert [r[0] for r in sec.requests] == ["HEAD", "GET"]
    original = sidecar(path).read_bytes()
    sec.requests.clear()
    sec.modified = NEXT
    monkeypatch.delenv("SEC_USER_AGENT")
    assert dp.download_dera_file(NAME, check_revision=False) == path
    files = dp.update_dera_file(NAME, check_revision=False, tables="sub")
    assert dp.dera_file_metadata(files["sub"])["last_modified"] == DATE
    assert dp.update_dera(
        files=NAME, check_revision=False, tables="sub"
    ).is_empty()
    added = dp.update_dera(
        files=NAME, check_revision=False, tables=["num", "sub"]
    )
    assert added["last_modified"].to_list() == [DATE]
    assert not sec.requests
    assert sidecar(path).read_bytes() == original

    # By default we still discover a revision on the SEC server.
    monkeypatch.setenv("SEC_USER_AGENT", AGENT)
    assert (
        dp.update_dera(files=NAME, tables="sub")["last_modified"].item()
        == NEXT
    )
    assert [r[0] for r in sec.requests] == ["HEAD", "GET"]


def test_skip_revision_without_sidecar(sec):
    path = dp.download_dera_file(NAME)
    sidecar(path).unlink()
    sec.requests.clear()
    assert dp.download_dera_file(NAME, check_revision=False) == path
    paths = dp.update_dera_file(NAME, tables="sub", check_revision=False)
    assert dp.dera_file_metadata(paths["sub"])["last_modified_utc"] == ""
    assert (
        dp.update_dera(files=NAME, tables="sub", check_revision=False).height
        == 1
    )
    assert not sidecar(path).exists()
    assert not sec.requests


def test_skip_revision_only_for_usable_zip(sec):
    path = dp.download_dera_file(NAME)
    for invalid in [b"broken", make_zip("dera_notes")]:
        path.write_bytes(invalid)
        sec.requests.clear()
        assert (
            dp.download_dera_file(NAME, check_revision=False).read_bytes()
            == sec.payload
        )
        assert [r[0] for r in sec.requests] == ["HEAD", "GET"]


def test_cache_preference_discovery_and_mixed_hit(sec):
    dp.download_dera_file(NAME)
    sec.requests.clear()
    sec.listing = [NAME, "2024q2.zip"]
    updates = dp.update_dera(check_revision=False, tables="sub")
    assert updates["file"].to_list() == sec.listing
    assert [(method, path) for method, path, _ in sec.requests] == [
        ("GET", "/page/dera"),
        ("HEAD", "/archives/dera/2024q2.zip"),
        ("GET", "/archives/dera/2024q2.zip"),
    ]
    sec.requests.clear()
    assert dp.update_dera(check_revision=False, tables="sub").is_empty()
    assert [(method, path) for method, path, _ in sec.requests] == [
        ("GET", "/page/dera")
    ]


def test_skip_revision_notes_in_custom_cache(sec, tmp_path):
    sec.payload = make_zip("dera_notes")
    name = "2025_10_notes.zip"
    folder = tmp_path / "notes"
    path = dp.download_dera_file(name, cache=folder)
    sec.requests.clear()
    assert (
        dp.download_dera_file(name, cache=folder, check_revision=False) == path
    )
    assert (
        dp.update_dera(
            files=name, cache=folder, check_revision=False, tables="txt_notes"
        ).height
        == 1
    )
    with pytest.raises(TypeError, match="check_revision"):
        dp.download_dera_file(name, cache=folder, check_revision="False")
    assert not sec.requests


def test_update_dera_notes_uses_notes_defaults_and_forwards_options(sec):
    sec.payload = make_zip("dera_notes")
    sec.listing = ["2025q3_notes.zip"]
    assert dp.update_dera_notes()["file"].to_list() == sec.listing
    assert dp.local_dera_periods("dera_notes")["complete"].to_list() == [True]
    assert dp.update_dera(dataset="dera_notes").is_empty()

    root = sec.output / "sample"
    updates = dp.update_dera_notes(
        root, files=sec.listing, tables="num_notes", check_revision=False
    )
    assert updates["file"].to_list() == sec.listing
    assert list((root / "dera_notes").glob("*.parquet")) == [
        root / "dera_notes" / "num_notes_2025q3.parquet"
    ]
    with pytest.raises(ValueError, match="dataset"):
        dp.update_dera_notes(files=NAME)


def test_notes_listing_archives_replaced_months_and_reports(sec, capsys):
    sec.payload = make_zip("dera_notes")
    old = dp.update_dera_file("2025_07_notes.zip")
    folder = old["sub_notes"].parent
    original = old["sub_notes"].read_bytes()
    extra = folder / "custom_notes_2025_07.parquet"
    extra.write_bytes(b"unmanaged")
    sec.listing = ["2025q3_notes.zip"]
    dp.update_dera(dataset="dera_notes", archive_orphans=False)
    assert all(p.exists() for p in old.values())
    capsys.readouterr()

    assert dp.update_dera_notes().is_empty()
    notice = capsys.readouterr().err
    assert "2025_07" in notice and "Archived 8" in notice
    assert str(folder / "archive") in notice
    assert "No updates needed" not in notice
    assert not any(p.exists() for p in old.values())
    assert extra.read_bytes() == b"unmanaged"
    assert dp.local_dera_periods("dera_notes")["period"].to_list() == [
        "2025q3"
    ]
    copies = list((folder / "archive").glob("sub_notes_2025_07_*.parquet"))
    assert len(copies) == 1 and copies[0].read_bytes() == original
    dp.update_dera_file("2025_07_notes.zip", tables="sub_notes")
    dp.update_dera(dataset="dera_notes", quiet=True)
    assert not old["sub_notes"].exists()
    assert "Archived" not in capsys.readouterr().err
    assert list((folder / "archive").glob("sub_notes_*.parquet")) == copies


def test_archive_orphans_scoped_to_successful_listing(sec):
    sec.payload = make_zip("dera_notes")
    old = dp.update_dera_file("2025_07_notes.zip")
    sec.listing = ["2025q3_notes.zip"]
    dp.update_dera(files=sec.listing)
    assert all(p.exists() for p in old.values())
    sec.actions.append("head-error")
    with pytest.raises(RuntimeError, match="503"):
        dp.update_dera(tables="sub_notes", max_tries=1)
    assert all(p.exists() for p in old.values())
    dp.update_dera(tables="sub_notes")
    assert not old["sub_notes"].exists()
    assert old["num_notes"].is_file()


def test_archive_failure_keeps_period(sec):
    sec.payload = make_zip("dera_notes")
    old = dp.update_dera_file("2025_07_notes.zip", tables="tag_notes")
    path = old["tag_notes"]
    (path.parent / "archive").write_text("occupied")
    sec.listing = ["2025q3_notes.zip"]
    with pytest.raises(FileExistsError):
        dp.update_dera(tables="tag_notes")
    assert path.is_file()


def test_explicit_dataset_matches_selection(sec):
    for selection in (
        {"dataset": "unknown"},
        {"dataset": "dera_notes", "files": NAME},
        {"dataset": "dera", "tables": "sub_notes"},
    ):
        with pytest.raises(ValueError):
            dp.update_dera(**selection)
    assert not sec.requests


@pytest.mark.parametrize("source", ["zip", "sec"])
def test_skip_existing_with_cached_zip(sec, monkeypatch, source):
    path = dp.download_dera_file(NAME)
    first = dp.convert_dera_file(path, sec.output, tables="sub")
    sec.requests.clear()
    monkeypatch.delenv("SEC_USER_AGENT")
    opts = {
        "source": source,
        "skip_existing": True,
        "check_revision": False,
        "archive": True,
    }
    paths = dp.update_dera_file(NAME, **opts)
    assert list(paths) == list(SPECS)
    assert paths["sub"] == first["sub"]
    assert not (sec.output / "dera/archive").exists()
    path.unlink()
    assert dp.update_dera_file(NAME, **opts) == paths
    with pytest.raises(TypeError, match="skip_existing"):
        dp.update_dera_file(NAME, skip_existing="False")
    with pytest.raises(ValueError, match="SEC_USER_AGENT"):
        dp.update_dera_file(NAME, tables="sub", source=source)
    assert not sec.requests
