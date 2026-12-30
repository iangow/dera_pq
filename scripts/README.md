# Building the documentation

From the repository root, set `DATA_DIR` to an existing local Parquet
repository in the R session or the nearest `.env` and run

```sh
Rscript scripts/build-site.R
```

Use Quarto, uv, R with the package imports, pkgdown 2.2 or later, knitr,
rmarkdown and reticulate. The examples read the four standard 2024 Q1
tables and the corresponding `sub_notes` file. The 10-K example compares
the R and Python results across all local `sub` quarters. The notes
inventory comparison reads only the Parquet footers.
The build stops if a required input is missing. No SEC credentials or data refresh are needed.

The script installs the checkout in a temporary R library. It uses the
`docs` group from `python/uv.lock` in `site/.venv`, leaving the two existing
Python environments alone. It runs both languages against the same data.
The build uses R’s resolved `DATA_DIR` for both languages so a second
`.env` lookup cannot switch the Python examples to a different repository.
The filing comparison checks keys, rows and revisions before rendering.

Edit the home page and guides in `site/` and the original notes guide in
`vignettes/getting-dera-notes.qmd`. The reference pages come from the R
manual via pkgdown and the Python docstrings via quartodoc. The build copies
the benchmark report and news from their existing Markdown sources.
Keep generated pages and `site/_site/` out of version control.

To check navigation and search, serve the static output locally and open
[the preview](http://127.0.0.1:8000/).

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory site/_site
```

Publishing is a separate step. Only after reviewing the local build,
`Rscript scripts/deploy-site.R` publishes that build to `gh-pages` without
rerunning the examples.

## Include the Tidy Finance book

The benchmark remains a separate client in the adjacent `dera_pq_test`
checkout. Render its `book/` first as described in its README. Then run
`Rscript scripts/build-site.R --tidy-finance` in this repository.
This adds the prebuilt book under `tidy-finance/` and a link from the
benchmarks page. The full comparison is at `tidy-finance/full-sample.html`
and the RAM measurements at `tidy-finance/full-sample.html#memory`.
The ordinary build needs only the package checkout.
Both builds copy the installed Python guide to `llms.txt`.
