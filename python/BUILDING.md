# Building dera-pq

Run these commands from `python/`. The ordinary source install and the
universal wheel use the checked Python reader. No Rust toolchain is needed
to run the package, build the documentation or produce these artifacts.

```sh
uv build
```

## Local Rust builds

With Rust and Cargo installed, build the optional field counter for an
editable checkout. The adjacent benchmark project uses this same checkout.

```sh
uv sync --locked
uv run --locked --with maturin maturin develop --release --locked --skip-install
uv run --locked dera-pq doctor --json
uv run --locked python -m pytest
```

Check for `"field_counter": "rust"`. Rebuild after changing `rust/lib.rs`.
The in-place extension lives under `src/dera_pq/_width*.so` (or `.pyd` on
Windows). Move that file out of the package to use the Python fallback.

Build a standalone accelerated wheel with

```sh
uvx maturin build --release --locked --out dist
```

Maturin warns about the `uv_build` backend. This is intentional. Standard
source builds use `uv_build` and only explicit native builds invoke Maturin.
Both use the same Python package, project version and dependencies.
The extension uses the CPython stable ABI starting with 3.12.

## Build distribution files on GitHub

Once the workflow is on the default branch, open **Actions → Build Python
wheels → Run workflow**. Select the revision to build. Download the four
artifacts from the completed run. Each job tests its installed wheel with
local fixtures. The workflow uses no SEC credentials, data repository or
documentation build.

- `dera-pq-universal` contains the source distribution and universal wheel.
- `dera-pq-linux-x86_64` contains the manylinux wheel.
- `dera-pq-windows-x86_64` contains the Windows wheel.
- `dera-pq-macos-arm64` contains the Apple Silicon wheel.

The workflow only builds and tests. For a PyPI release, collect the
artifacts from one revision and release the source archive and all four
wheels together under the same version. Compatible installers select a
platform wheel when available. Other installations can use the universal
wheel wherever the package dependencies are supported.

Build the [joint documentation](../scripts/README.md) locally with access
to the Parquet repository. Publication is independent of the wheel builds.
