"""Exercise SEC range reads entirely offline."""

import io
from zipfile import ZipFile

import pytest
from polars.testing import assert_frame_equal
from test_convert import MODIFIED, make_archive, make_notes

import dera_pq as dp
from dera_pq import sec


@pytest.fixture
def serve(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Test test@example.com")
    monkeypatch.setattr(sec, "sleep", lambda _: None)
    monkeypatch.setattr(sec, "_pace", lambda _: None)

    def install(path, *, alter=None):
        data = path.read_bytes()
        size = len(data)
        responses = []

        def get(request, timeout):
            assert request.full_url.endswith("/" + path.name)
            assert request.get_header("User-agent") == "Test test@example.com"
            assert request.get_header("Accept-encoding") == "identity"
            span = request.get_header("Range").removeprefix("bytes=")
            left, right = span.split("-")
            if left:
                assert request.get_header("If-range") == MODIFIED
                start, end = int(left), int(right)
            else:
                start, end = max(0, size - int(right)), size - 1
            response = io.BytesIO(data[start : end + 1])
            response.status = 206
            response.headers = {
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Content-Length": str(end - start + 1),
                "Last-Modified": MODIFIED,
            }
            responses.append(response)
            if alter:
                alter(len(responses), response)
            return response

        monkeypatch.setattr(sec, "urlopen", get)
        return responses

    return install


def test_repeat_and_close(tmp_path, serve):
    path = make_archive(tmp_path)
    with ZipFile(path, "a") as z:
        z.comment = b"a" * 5100
    replies = serve(path)
    stats = []
    with dp.scan_dera_sec(
        path.name,
        tables=["sub", "num"],
        last_modified_utc="2023-11-15T21:46:14Z",
        on_complete=stats.append,
    ) as tables:
        assert len(replies) == 2  # Long comment requires a larger directory.
        for _ in range(2):
            assert_frame_equal(
                tables["sub"].collect(),
                dp.read_dera_zip(path, table="sub", streaming=True),
            )
    assert all(r.closed for r in replies)
    assert len(replies) == stats[0]["requests"] == 4
    assert stats[0]["members"] == "sub.txt sub.txt"
    with pytest.raises(ValueError, match="inside"):
        tables["sub"].collect()


@pytest.mark.parametrize(
    "condition", ["match", "missing", "changed", "wrong_size"]
)
def test_optional_cache(tmp_path, monkeypatch, serve, condition):
    path = make_archive(tmp_path)
    expected = dp.read_dera_zip(path, table="sub", streaming=True)
    replies = serve(path)
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    cached = tmp_path / "dera" / path.name
    cached.parent.mkdir()
    if condition != "missing":
        data = path.read_bytes()
        if condition == "changed":
            data = data.replace(b"quoted", b"cached")
        if condition == "wrong_size":
            data = data[:100]
        cached.write_bytes(data)
    stats = []
    with dp.scan_dera_sec(
        path.name, table=["sub"], cache=True, on_complete=stats.append
    ) as sub:
        assert_frame_equal(sub.collect(), expected)
    hit = condition == "match"
    assert len(replies) == (1 if hit else 2)
    assert stats[0]["source"] == ("cache" if hit else "sec")
    if condition != "missing":
        assert cached.read_bytes() == data
    else:
        assert not cached.exists()


def test_repair_notes(tmp_path, serve, monkeypatch):
    path = make_notes(
        tmp_path,
        {
            "txt_notes": [
                {"value": v} for v in ['"LIBOR', "next", "a\tb", '"words"']
            ]
        },
    )
    serve(path)
    monkeypatch.setattr("dera_pq._scan._STREAM_BLOCK_SIZE", 12)
    for cache in (False, tmp_path):
        stats = []
        with dp.scan_dera_sec(
            path.name, table="txt_notes", cache=cache, on_complete=stats.append
        ) as txt:
            assert txt.collect()["value"].to_list() == [
                '"LIBOR',
                "next",
                "a b",
                "words",
            ]
        assert stats[0]["tabs"] == stats[0]["quotes"] == 1


@pytest.mark.parametrize("change", ["status", "date", "bounds", "encoding"])
def test_reject_invalid_member(tmp_path, serve, change):
    def alter(number, reply):
        if number == 2:
            if change == "status":
                reply.status = 200
            elif change == "date":
                reply.headers["Last-Modified"] = (
                    "Thu, 16 Nov 2023 21:46:14 GMT"
                )
            elif change == "bounds":
                reply.headers["Content-Range"] = "bytes 0-50/12345"
            else:
                reply.headers["Content-Encoding"] = "gzip"

    path = make_archive(tmp_path)
    replies = serve(path, alter=alter)
    with (
        dp.scan_dera_sec(path.name, table="sub") as sub,
        pytest.raises(ValueError, match="Unexpected range"),
    ):
        sub.collect()
    assert len(replies) == 2 and replies[-1].closed


def test_interrupted_transfer(tmp_path, serve):
    def truncate(i, reply):
        if i == 2:
            reply.truncate(80)

    path = make_archive(tmp_path)
    replies = serve(path, alter=truncate)
    with dp.scan_dera_sec(path.name, table="sub") as sub:
        assert sub.collect().height == 2
    assert len(replies) == 3
    assert replies[-1].headers["Content-Range"].startswith("bytes 80-")


def test_validation_before_transfer(tmp_path, serve):
    path = make_archive(tmp_path)
    replies = serve(path)
    for name, options in [
        (str(path), {}),
        (path.name, {"table": "fake"}),
        (path.name, {"table": "sub", "tables": ["sub"]}),
        (path.name, {"user_agent": "bad"}),
    ]:
        with pytest.raises(ValueError), dp.scan_dera_sec(name, **options):
            pass
    assert not replies
    with (
        pytest.raises(ValueError, match="Revision changed"),
        dp.scan_dera_sec(
            path.name, table="sub", last_modified_utc="2020-01-01T00:00:00Z"
        ),
    ):
        pass
    assert len(replies) == 1 and replies[0].closed


def test_direct_update(tmp_path, serve, monkeypatch):
    path = make_notes(
        tmp_path,
        {
            "num_notes": [
                {"value": "123.00", "footnote": '"start'},
                {"value": "456"},
            ]
        },
    )
    responses = serve(path)
    root = tmp_path / "out"
    monkeypatch.setattr(
        "dera_pq.download._listing", lambda client, source: [path.name]
    )
    monkeypatch.setattr(
        "dera_pq.download.SECClient.last_modified", lambda self, url: MODIFIED
    )
    options = {
        "data_dir": root,
        "tables": "num_notes",
        "source": "sec",
        "cache": False,
        "quiet": True,
    }
    assert dp.update_dera(**options)["file"].to_list() == [path.name]
    output = root / "dera_notes" / "num_notes_2025_10.parquet"
    assert output.exists()
    assert dp.load_dera("num_notes", data_dir=root).collect()[
        "value"
    ].to_list() == [123.0, 456.0]
    meta = dp.dera_file_metadata(output)
    assert meta["last_modified"] == MODIFIED
    assert "dera_converted_at_utc" not in meta
    assert meta["dera_parse_repairs"] == "quote-fallback"
    assert len(responses) == 3
    responses.clear()
    old = output.read_bytes()
    folder = output.parent / "archive"
    assert dp.update_dera(files=path.name, archive=True, **options).is_empty()
    assert not responses and not folder.exists()
    result = dp.update_dera(
        files=path.name, force=True, archive=True, **options
    )
    assert result.height == 1 and len(responses) == 3
    saved = folder / "num_notes_2025_10_20231115T214614Z.parquet"
    assert saved.read_bytes() == output.read_bytes() == old
    local = dp.convert_dera_file(
        path, tmp_path / "offline", tables="num_notes", last_modified=MODIFIED
    )
    assert local["num_notes"].read_bytes() == old


def test_cache_conversion_and_failure(tmp_path, serve, monkeypatch):
    path = make_archive(tmp_path)
    replies = serve(path)
    options = {
        "file": path.name,
        "data_dir": tmp_path,
        "tables": "sub",
        "source": "sec",
    }
    out = dp.update_dera_file(**options, cache=tmp_path)["sub"]
    assert len(replies) == 1
    old = out.read_bytes()
    assert dp.dera_file_metadata(out)["last_modified"] == MODIFIED

    def change(i, response):
        if i == 2:
            response.status = 200

    serve(path, alter=change)
    with pytest.raises(ValueError, match="Unexpected range"):
        dp.update_dera_file(**options, cache=False, archive=True)
    assert out.read_bytes() == old
    folder = out.parent / "archive"
    assert not folder.exists()
    serve(path)
    dp.update_dera_file(**options, cache=tmp_path, archive=True)
    saved = folder / "sub_2024q1_20231115T214614Z.parquet"
    assert saved.read_bytes() == old


@pytest.mark.parametrize(
    "table,field",
    [("tag_notes", "doc"), ("pre_notes", "plabel"), ("ren_notes", "menucat")],
)
def test_labels_cannot_merge_records(tmp_path, serve, table, field):
    path = make_notes(
        tmp_path, {table: [{field: '"open'}, {field: "next"}, {field: 'end"'}]}
    )
    serve(path)
    with dp.scan_dera_sec(path.name, table=table) as frame:
        result = frame.collect()
    assert result[field].to_list() == ['"open', "next", 'end"']
    assert_frame_equal(
        result, dp.read_dera_zip(path, table=table, streaming=True)
    )


def test_skip_existing_direct_members(tmp_path, serve, monkeypatch):
    path = make_notes(
        tmp_path,
        {
            "sub_notes": [{"adsh": "a"}],
            "num_notes": [{"value": "123"}],
            "txt_notes": [{"value": "Text"}],
        },
    )
    root = tmp_path / "local"
    prior = dp.convert_dera_file(path, root, tables=["sub_notes", "num_notes"])
    prior["num_notes"].write_bytes(b"unreadable")
    replies = serve(path)
    tables = ["txt_notes", "sub_notes", "num_notes"]
    paths = dp.update_dera_file(
        path.name,
        root,
        tables=iter(tables),
        source="sec",
        cache=False,
        skip_existing=True,
        archive=True,
    )
    assert list(paths) == tables
    assert len(replies) == 3  # Directory, text and numbers only.
    assert paths["sub_notes"] == prior["sub_notes"]
    assert dp.dera_file_metadata(paths["sub_notes"])["last_modified"] == ""
    report = dp.check_dera("2025_10", "dera_notes", root, tables=tables)
    assert report["complete"]
    archived = list((root / "dera_notes/archive").glob("*.parquet"))
    assert len(archived) == 1 and archived[0].read_bytes() == b"unreadable"

    monkeypatch.delenv("SEC_USER_AGENT")
    for source in ("zip", "sec"):
        reused = dp.update_dera_file(
            path.name, root, source=source, tables=tables, skip_existing=True
        )
        assert reused == paths
    assert len(replies) == 3
