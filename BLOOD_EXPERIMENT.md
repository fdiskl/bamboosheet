# BambooSheet — Blood Language Experiment

This branch (`experiment/blood`) contains an experimental rewrite of the BambooSheet backend in the **Blood** programming language (`anomalyco/blood`, v0.0.28), serving the existing browser frontend from `bamboosheet/static/`.

## Build, test, and run

```sh
export PATH="$HOME/.blood/bin:$PATH"

# Type-check
blood check

# Run unit + property tests
blood test --show-output

# Build native executable (~1.7 MB)
blood build -o ./bamboosheet-blood

# Launch with sample sales.csv
./bamboosheet-blood --port 0 --no-browser
```

The server listens on `127.0.0.1` only, prints a secret `/open/<token>` URL, enforces `Host`/`Origin`/`X-Token` (constant-time check), CSP `frame-ancestors 'none'`, and path-traversal protection on `/static/`.

## Architecture (`src/`)

| File | Responsibility |
|---|---|
| `package.blood` | Manifest declaring `csv`, `http`, `zip`, and `xml` first-party Blood deps + capability grants |
| `src/json_util.blood` | Dynamic JSON AST backed by `std.json.Cursor` with strict JSON encoding (`NaN` → `null`, `±inf` → `"inf"`/`"-inf"`) |
| `src/table.blood` | Columnar `DataFrame` / `Column` / `Cell` engine, type inference, pagination, `stats`, `copy`, `unique`, `profile`, `overview`, `find`, `columns_table`, `suggestions`, `similar_values` |
| `src/csv_io.blood` | CSV/TSV reader/writer (`csv` package) with delimiter detection & BOM stripping, plus JSON/JSONL import/export |
| `src/xlsx_io.blood` | Minimal pure-Blood `.xlsx` reader/writer (`zip` + `xml` packages) |
| `src/formula.blood` | Formula tokenizer, arena-indexed recursive-descent parser, evaluator, functions catalog, and pandas code generator |
| `src/charts.blood` | Pure-Blood SVG chart renderer (`bar`, `hbar`, `line`, `scatter`, `hist`, `pie`) with light/dark themes and matplotlib codegen |
| `src/ops.blood` | Core spreadsheet operations + readable pandas code generation |
| `src/session.blood` | Multi-sheet document state, undo/redo snapshots, step replay, charts, script export, directory listing, file load/save |
| `src/server.blood` | HTTP/1.1 reactor server using Blood's stateful service layer (`http.ConnHandler` + `std.sync.Mutex` + `needs { std.sys.Fs }`) |
| `src/main.blood` | CLI entry point (`[files...] [--port N] [--no-browser] [--static DIR]`) |
| `src/bamboosheet_tests.blood` | Unit tests and property-based JSON round-trip test |

## Experiment scope & known gaps

- The browser frontend (`bamboosheet/static/`) and sample dataset (`bamboosheet/data/sales.csv`) are reused as-is.
- The original Python modules remain untouched on this branch for side-by-side comparison.
- Implemented: CSV/TSV/JSON/JSONL/XLSX I/O, core columnar grid API, `columns_key` delta caching, formula engine (~28 functions + `$named` values), core ops (`sort`, `filter`, `group`, `value_counts`, `describe`, `transpose`, `split_column`, `drop_duplicates`, `drop_missing`, `fill_missing`, `text`, `replace`, `change_type`, `tidy_names`, `use_row_as_header`, `merge_values`, `set_cells`, `fill_down`, row/column/sheet CRUD), undo/redo/replay, SVG chart rendering, and security headers.
- Not yet ported from the ~28k-line Python/pandas/matplotlib/pyarrow backend: Parquet/Arrow I/O, disk-backed multi-GB streaming, arbitrary Python code execution (`code` / `step_edit`), `pivot`/`unpivot`/`join`/`lookup`/`stack`/`running`/`flag_outliers`/`correlation`/`compare`/`by_example`, matplotlib PNG/PDF export, and editor live-sync.
- `blood build` printed a note that Clang 23.1.5 has a known loop-vectorization miscompile at `-O2/-O3` (upgrading to Clang 23.1.8+ or setting `BLOOD_CC` is recommended for release builds).
