"""Field checks must give the same results with or without the Rust wheel."""

import polars as pl
import pyarrow as pa
import pytest

from dera_pq import _scan


@pytest.fixture(params=["python", "rust"] if _scan._count_rows else ["python"])
def counter(request, monkeypatch):
    if request.param == "python":
        monkeypatch.setattr(_scan, "_count_rows", None)
    return request.param


def test_width_projection(counter, monkeypatch):
    # Inspect the source Polars actually receives. A broken native install
    # must not silently turn the accelerated test into another fallback test.
    sources = []
    read = pl.read_csv

    def record(source, **kw):
        sources.append(source)
        return read(source, **kw)

    monkeypatch.setattr(_scan.pl, "read_csv", record)
    names = ["id", "x", "y"]
    data = b'a\t\t"one ""two"""\r\nb\tc\t'
    frame = _scan._parse_block(data, names, ["y", "x"])
    assert frame.rows() == [('one "two"', ""), ("", "c")]
    assert _scan._parse_block(data, names, []).shape == (2, 0)
    assert len(sources) == 2
    assert all((b"\0" in block) == (counter == "python") for block in sources)


def test_width_quoted_tab(counter):
    data = b'a\t"b""\tc"\td\n'
    frame = _scan._parse_block(data, ["id", "x", "y"], None)
    assert frame.rows() == [("a", 'b"\tc', "d")]


@pytest.mark.parametrize(
    "block",
    [
        b"a\tb\nc\td\te\tf\n",
        b'a\t"b\tc"\n',
        b'a\t"b""\tc"\n',
        b'"a\tb"\tc\n',
    ],
)
def test_width_of_unselected_fields(counter, block):
    with pytest.raises(pa.ArrowInvalid, match="CSV parse error"):
        _scan._parse_block(block, ["id", "x", "y"], ["id"])


def test_width_wrong_record_count(monkeypatch):
    # A bad count must recheck the same bytes with Arrow.
    monkeypatch.setattr(_scan, "_count_rows", lambda *args: 2)
    with pytest.raises(ValueError, match="number of SEC records"):
        _scan._polars_block(b"a\tb\n", ["id", "x"], None)
    result = _scan._parse_block(b"a\tb\n", ["id", "x"], None)
    assert result.rows() == [("a", "b")]
