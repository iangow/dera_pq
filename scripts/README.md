# Building the documentation

From the repository root, set `DATA_DIR` to an existing local Parquet
repository in the R session or the nearest `.env` and run

```sh
Rscript scripts/build-site.R
```

Use Quarto, uv, R with the package imports, pkgdown 2.2 or later, knitr,
rmarkdown and reticulate. The examples read the four standard 2024 Q1
tables and the corresponding `sub_notes` and `txt_notes` files. The 10-K example compares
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
manual via pkgdown and the Python docstrings via quartodoc. The build uses
`NEWS.md` for the news page. The conversion report stays in `python/benchmarks/`.
Keep generated pages and `site/_site/` out of version control.

Edit the six examples in `site/articles/six-questions.ipynb`. Quarto uses
the stored outputs for the site. The build also converts the notebook to
`_site/articles/six-questions.qmd` for Positron, enabling execution in the
download and omitting the page's download links. Both files are served
alongside the HTML article.

The transfer figures in question 1 describe a single run. To refresh them,
create `stats = {}` and temporarily add `on_complete=stats.update` to
`scan_dera_sec()`. After the block, use `stats["requests"]`, `stats["received"]`
and `stats["size"]` (both sizes in bytes), and `stats["elapsed"]` (seconds).
Keep the measurement code out of the downloadable examples.

To check navigation and search, serve the static output locally and open
[the preview](http://127.0.0.1:8000/).

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory site/_site
```

Publishing is a separate step. Only after reviewing the local build,
`Rscript scripts/deploy-site.R` publishes that build to `gh-pages` without
rerunning the examples.

## Refresh the worked examples

Each R and Python function page includes an example with its output. Normal
renders use the Markdown saved in `scripts/examples.md`. Edit the executable
source in `scripts/examples.Rmd`, then refresh with a configured
`SEC_USER_AGENT` and the `withr` package installed.

```sh
Rscript scripts/build-site.R --refresh-examples
```

The refresh runs in a separate process with disposable `RAW_DATA_DIR` and
`DATA_DIR` directories. It downloads the 2024 Q1 statement and notes
ZIPs, reuses them across languages and reads the statement filing records
directly from the SEC once. It verifies that both SEC pages list the selected
files. Only the 2024 Q1 link from each listing is exposed to the discovery
and bulk update examples. Revision checks use the live SEC headers. In
ordinary use the listing functions check all periods.

Headings in the source identify the language and one or more functions that
share an example. The site build checks the mapping for every reference page.
Review and keep the refreshed Markdown with the source. No ZIPs, Parquet
files or settings belong in the site. To avoid a full download on refresh,
set `DERA_EXAMPLE_CACHE` to a ZIP cache root containing the two 2024 Q1 ZIPs
and their `.zip.dcf` records under `dera/` and `dera_notes/`. The script copies
these files to temporary storage before checking the live revisions. Changes
stay in the temporary copy. Without a seed cache, allow about 710 MiB of
downloads per refresh. The flag can be combined with
`--tidy-finance`.

## Include the Tidy Finance book

The benchmark remains a separate client in the adjacent `dera_pq_test`
checkout. Render its `book/` first as described in its README. Then run
`Rscript scripts/build-site.R --tidy-finance` in this repository.
The prebuilt book is available by direct link at `tidy-finance/index.html`.
The full comparison is at `tidy-finance/full-sample.html`
and the RAM measurements at `tidy-finance/full-sample.html#memory`.
The ordinary build needs only the package checkout.
Both builds copy the installed Python guide to `llms.txt`.
