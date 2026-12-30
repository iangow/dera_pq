# Working with SEC DERA

See [the offline guide](python/src/dera_pq/llms.txt) or run
`python -m dera_pq guide` from an installed Python environment.
Inspect the local repository with `dera-pq doctor --json` and
`dera-pq inventory --json`. Do not print .env or contact details.
Use temporary output directories and fixture ZIPs for tests.

Run `uv run --locked python -m pytest` from `python/` for offline tests.
From the root run `R CMD build .` and `R CMD check --no-manual` on the
resulting tarball. Test changes to either parser against the other
language, including metadata, nulls, order, types and exact values.
Keep the release version in DESCRIPTION and python/pyproject.toml aligned.

For the shared site, see [scripts/README.md](scripts/README.md).
Local rendering and publication are separate operations.
