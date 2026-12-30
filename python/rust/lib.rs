//! Check record widths in the original bytes before projecting CSV columns.
use memchr::{memchr, memchr2};
use pyo3::prelude::*;

// Python has already checked quote syntax. A quoted tab could hide a missing
// field, and a quoted newline could join records. In either case defer to
// the full parser. Literal quotes in the middle of unquoted fields are data.
fn simple_quotes(data: &[u8]) -> bool {
    let mut pos = 0;
    while let Some(i) = memchr(b'"', &data[pos..]) {
        pos += i;
        let boundary = pos == 0 || matches!(data[pos - 1], b'\t' | b'\n');
        pos += 1;
        if !boundary {
            continue;
        }
        loop {
            let Some(len) = memchr(b'"', &data[pos..]) else {
                return false;
            };
            if memchr2(b'\t', b'\n', &data[pos..pos + len]).is_some() {
                return false;
            }
            pos += len + 1;
            // A doubled quote continues the same field.
            if data.get(pos) != Some(&b'"') {
                break;
            }
            pos += 1;
        }
    }
    true
}

fn count(mut data: &[u8], width: usize, quoted: bool) -> Option<usize> {
    if width == 0 || (quoted && !simple_quotes(data)) {
        return None;
    }
    let mut rows = 0;
    while !data.is_empty() {
        let n = memchr(b'\n', data)?;
        // An unusually long record can exceed the nominal block size.
        if n > u32::MAX as usize {
            return None;
        }
        let tabs: u32 = data[..n].iter().map(|&b| u32::from(b == b'\t')).sum();
        if tabs as usize != width - 1 {
            return None;
        }
        rows += 1;
        data = &data[n + 1..];
    }
    Some(rows)
}

/// Return the physical row count, or None to use the checked marker parser.
#[pyfunction]
fn count_rows(py: Python<'_>, data: &[u8], width: usize, quoted: bool) -> Option<usize> {
    py.detach(|| count(data, width, quoted))
}

#[pymodule]
fn _width(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(count_rows, m)?)
}
