"""Times the engine and the real window. Results go to a JSON file so that two runs can be compared.

    python benchmarks/bench.py run out.json [--rows 1200,1000000,10000000] [--no-window] [--no-engine] [--only sort]
    python benchmarks/bench.py run out.json --waits [--only "Excel"]    # what a person waits for: start, opening, saving, steps, charts
    BAMBOOSHEET_BENCH=folder  (where the big test files are made; they are kept)
    python benchmarks/bench.py compare before.json after.json

Every engine time is the median of several runs on a fresh document state, so caches filled by the previous run of the
same action do not count, except for the rows called "again". Window times are from the key press or click until the
new content is on the screen, in Chrome at 1440x900.
"""

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).parent.parent))

import numpy as np
import pandas as pd

from bamboosheet.server import make_server
from bamboosheet.session import Session

DATA = Path(os.environ.get("BAMBOOSHEET_BENCH", Path.home() / ".cache" / "bamboosheet-bench"))


def data(n: int) -> Path:
    f = DATA / f"big_{n}.csv"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        r = np.random.default_rng(0)
        pd.DataFrame({
            "date": np.datetime64("2015-01-01") + r.integers(0, 3650, n).astype("timedelta64[D]"),
            "region": np.array(["North", "South", "East", "West"])[r.integers(0, 4, n)],
            "customer": np.char.add("Customer ", r.integers(0, 200_000, n).astype(str)),
            "price": np.where(r.random(n) < 0.02, np.nan, (r.random(n) * 500).round(2)),
            "quantity": r.integers(1, 13, n),
        }).to_csv(f, index=False)
    return f


def engine(n: int, only: str | None) -> dict:
    f, out = data(n), {}
    base = Session(cwd=f.parent)

    def timed(name, call, before=None, times=3, after=None):
        if only and only not in name:
            return
        spent = []
        for _ in range(times):
            if before:
                before()
            t = time.perf_counter()
            call()
            spent.append((time.perf_counter() - t) * 1000)
            if after:
                after()
        out[name] = round(statistics.median(spent), 3)
        print(f"  {name:32s}{out[name]:12.1f} ms", flush=True)

    timed("open", lambda: Session(cwd=f.parent).open(f.name))
    base.open(f.name)
    s, sh = base, f.stem
    s.add_op("add_column", sh, {"name": "total", "formula": "=price*quantity"})

    def touch():  # a new revision, so results kept for the old one do not count
        s.undo()
        s.redo()

    timed("rows near the end", lambda: s.rows(sh, max(0, n - 300), 200), touch)
    timed("state", s.state, touch)
    timed("profile all columns", lambda: s.profile(sh, list(range(6))), touch)
    timed("profile again", lambda: s.profile(sh, list(range(6))))
    timed("unique text values", lambda: s.unique(sh, 2, limit=500), touch)
    timed("totals of a column", lambda: s.stats(sh, 0, n - 1, 3, 3), touch)
    timed("find text", lambda: s.find(sh, "Customer 777"), touch)
    timed("find next", lambda: s.find(sh, "Customer 777", 5, 0))

    def op(name, kind, params):
        timed(name, lambda: s.add_op(kind, sh, params), after=s.undo)

    op("edit a number", "set_cells", {"row": 5, "col": 3, "values": [["9"]]})
    op("edit a text", "set_cells", {"row": 5, "col": 1, "values": [["North"]]})
    op("filter", "filter", {"conditions": [{"col": 1, "op": "eq", "value": "North"}]})
    op("filter contains", "filter", {"conditions": [{"col": 2, "op": "contains", "value": "77"}]})
    op("sort by number", "sort", {"by": [{"col": 3, "asc": True}]})
    op("sort by text", "sort", {"by": [{"col": 2, "asc": True}]})
    op("group by region", "group", {"keys": [1], "aggs": [{"col": 5, "fn": "sum"}]})
    op("group by customer", "group", {"keys": [2], "aggs": [{"col": 5, "fn": "sum"}]})
    op("pivot by month", "pivot", {"rows": [{"col": 0, "by": "month"}], "columns": [1], "values": [{"col": 5, "fn": "sum"}]})
    op("remove duplicates", "drop_duplicates", {"cols": [], "keep": "first"})
    op("formula with IF", "add_column", {"name": "big", "formula": '=IF(price>250,"high","low")'})
    timed("undo an edit", s.undo, lambda: s.add_op("set_cells", sh, {"row": 6, "col": 3, "values": [["1"]]}))
    timed("preview of a group", lambda: s.op_preview("group", sh, {"keys": [1], "aggs": [{"col": 5, "fn": "sum"}]}, result=True), touch)
    for kind, p in {"bar": {"x": 1, "y": [5], "agg": "sum"}, "line": {"x": 0, "y": [5], "agg": "sum"},
                    "scatter": {"x": 3, "y": [5]}, "hist": {"y": [3]}}.items():
        timed(f"chart {kind}", lambda: s.preview_chart({"kind": kind, "sheet": sh, **p}), s._images.clear)
    return out


def window(n: int) -> dict:
    from playwright.sync_api import sync_playwright

    f, out = data(n), {}
    s = Session(cwd=f.parent)
    s.open(f.name)
    s.add_op("add_column", f.stem, {"name": "total", "formula": "=price*quantity"})
    server = make_server(s).start()
    painted = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        page = b.new_context(viewport={"width": 1440, "height": 900}, bypass_csp=True).new_page()  # the checks are strings of script

        def timed(name, act, until, times=5, after=None):
            spent = []
            for i in range(times):
                t = time.perf_counter()
                act(i)
                page.wait_for_function(until(i) if callable(until) else until, polling="raf")
                page.evaluate(painted)
                spent.append((time.perf_counter() - t) * 1000)
                if after:
                    after(i)
            out[name] = round(statistics.median(spent), 1)
            print(f"  {name:32s}{out[name]:12.1f} ms", flush=True)

        def text(r, c):
            return f"__grid.rowEls.get({r})?._cells.get({c})?.textContent"

        timed("window: first sheet on screen", lambda i: page.goto(server.url + "?debug"), "document.querySelectorAll('.strip-svg').length >= 6", 3)
        page.wait_for_timeout(500)
        page.evaluate("__grid.select(0, 3)")
        page.evaluate("__grid.focus()")

        def edit(i):
            page.evaluate("__grid.select(0, 3)")
            page.evaluate("__grid.focus()")
            page.keyboard.type(str(i + 2))
            page.keyboard.press("Enter")

        timed("window: edit until total follows", edit, lambda i: f"parseFloat({text(0, 3)}) === {i + 2} && Math.abs(parseFloat({text(0, 5)}.replaceAll(',', '')) - {i + 2} * parseFloat({text(0, 4)})) < 0.01")
        timed("window: jump to the end", lambda i: page.keyboard.press("Control+End"), f"!!{text(n - 1, 4)}", 5,
              lambda i: (page.keyboard.press("Control+Home"), page.wait_for_timeout(150)))
        timed("window: arrow key", lambda i: page.keyboard.press("ArrowDown"), "true", 20)
        page.mouse.move(400, 500)
        frames = page.evaluate("""async () => {
            const el = document.querySelector('.g-scroller'), t = []; let last = performance.now();
            for (let i = 0; i < 120; i++) { el.scrollTop += 700; await new Promise(requestAnimationFrame); const now = performance.now(); t.push(now - last); last = now; }
            return t.sort((a, b) => a - b); }""")
        out["window: scroll frame (95%)"] = round(frames[int(len(frames) * 0.95)], 1)
        print(f"  {'window: scroll frame (95%)':32s}{out['window: scroll frame (95%)']:12.1f} ms")
        b.close()
    server.stop()
    return out


def wide_data(cols: int = 15000, rows: int = 100) -> Path:
    f = DATA / f"wide_{cols}x{rows}.csv"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        r = np.random.default_rng(1)
        pd.DataFrame(r.random((rows, cols)).round(3), columns=[f"c{i}" for i in range(cols)]).to_csv(f, index=False)
    return f


def table20(n: int = 200_000) -> Path:
    """n rows x 20 columns of every kind: the shape of a typical work file."""
    f = DATA / f"t20_{n}.csv"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        r = np.random.default_rng(2)
        cols = {"id": np.arange(n), "date": np.datetime64("2015-01-01") + r.integers(0, 3650, n).astype("timedelta64[D]"),
                "region": np.array(["North", "South", "East", "West"])[r.integers(0, 4, n)],
                "customer": np.char.add("Customer ", r.integers(0, 20_000, n).astype(str)),
                "note": np.where(r.random(n) < 0.3, "", np.char.add("note ", r.integers(0, 500, n).astype(str)))}
        for i in range(5):
            cols[f"amount{i}"] = (r.random(n) * 1000).round(2)
        for i in range(5):
            cols[f"count{i}"] = r.integers(0, 100, n)
        for i in range(5):
            cols[f"cat{i}"] = np.char.add("c", r.integers(0, 30, n).astype(str))
        pd.DataFrame(cols).to_csv(f, index=False)
    return f


def waits(only: str | None) -> dict:
    """What a person waits for in a typical session: opening, scrolling, editing, steps, charts, saving. Medians of a few runs."""
    out = {}

    def timed(name, call, before=None, times=3, after=None):
        if only and only not in name:
            return
        spent = []
        for _ in range(times):
            if before:
                before()
            t = time.perf_counter()
            call()
            spent.append((time.perf_counter() - t) * 1000)
            if after:
                after()
        out[name] = round(statistics.median(spent), 3)
        print(f"  {name:36s}{out[name]:12.1f} ms", flush=True)

    # start: a new process, until the address is printed and the page and the first state are served
    import subprocess
    import urllib.request

    def start():
        proc = subprocess.Popen([sys.executable, "-m", "bamboosheet", "--no-browser"], stdout=subprocess.PIPE, text=True,
                                cwd=Path(__file__).parent.parent, env={**os.environ, "XDG_STATE_HOME": os.environ["XDG_STATE_HOME"]})
        url = proc.stdout.readline().split()[4]
        urllib.request.urlopen(url).read()
        proc.terminate()
        proc.wait()
    timed("start until the page is served", start)

    small = Path(__file__).parent.parent / "examples" / "sales.csv"
    t20, wide = table20(), wide_data()
    big, mid = data(5_500_000), data(600_000)
    timed("open small file (cold process)", lambda: subprocess.run(
        [sys.executable, "-c", f"from bamboosheet.session import Session; Session().open({str(small)!r})"], check=True,
        cwd=Path(__file__).parent.parent), times=3)
    for label, f in [("small", small), ("200k x 20", t20), ("600k x 5", mid), ("5.5M x 5 (from disk)", big), ("15000 columns", wide)]:
        if not only or "open" in only:
            Session(cwd=f.parent).open(str(f))  # warm: the file is in the cache of the system for all of them
        timed(f"open {label}", lambda f=f: Session(cwd=f.parent).open(str(f)), times=3)

    def mk(f):
        s = Session(cwd=f.parent, autosave=False)
        s.open(str(f))
        return s, next(iter(s.state()["sheets"]))["name"]

    s, sh = mk(t20)
    n = 200_000

    def touch():
        s.undo()
        s.redo()
    s.add_op("add_column", sh, {"name": "total", "formula": "=amount0*count0"})
    timed("scroll: rows far down", lambda: s.rows(sh, 150_000, 60), touch)
    timed("scroll: next rows", lambda: s.rows(sh, 150_060, 60))
    timed("state", s.state, touch)
    timed("column profiles (strips)", lambda: s.profile(sh, list(range(21))), touch)
    timed("suggestions", lambda: s.suggestions(sh), touch)
    timed("columns table", lambda: s.columns_table(sh), touch)
    timed("find in loaded rows", lambda: s.find(sh, "Customer 777"), touch)
    timed("selection totals", lambda: s.stats(sh, 0, n - 1, 5, 9), touch)

    def op(name, kind, params, sheet=None):
        timed(name, lambda: s.add_op(kind, sheet or sh, params), after=s.undo)
    op("edit a cell", "set_cells", {"row": 5, "col": 5, "values": [["9"]]})
    op("formula column", "add_column", {"name": "f", "formula": "=amount1+amount2*2"})
    op("formula column IF text", "add_column", {"name": "g", "formula": '=IF(amount1>500,"hi","lo")'})
    op("sort", "sort", {"by": [{"col": 6, "asc": True}]})
    op("sort text", "sort", {"by": [{"col": 3, "asc": True}]})
    op("filter", "filter", {"conditions": [{"col": 2, "op": "eq", "value": "North"}]})
    op("group", "group", {"keys": [3], "aggs": [{"col": 5, "fn": "sum"}]})
    op("pivot", "pivot", {"rows": [{"col": 1, "by": "month"}], "columns": [2], "values": [{"col": 5, "fn": "sum"}]})
    s.add_frames({"regions": pd.DataFrame({"region": ["North", "South", "East", "West"], "boss": list("abcd")})})
    op("join", "join", {"other": "regions", "how": "left", "left_on": [2], "right_on": [0], "into": "j1"})
    timed("undo", s.undo, lambda: s.add_op("set_cells", sh, {"row": 6, "col": 5, "values": [["1"]]}))
    timed("redo", s.redo, lambda: (s.add_op("set_cells", sh, {"row": 6, "col": 5, "values": [["1"]]}), s.undo()))

    # a long timeline: edit an early step, move one
    ls, lsh = mk(small)
    for i in range(20):
        ls.add_op("add_column", lsh, {"name": f"x{i}", "formula": f"=quantity*{i + 1}"})
    ids = [x["id"] for x in ls.state()["steps"]]
    if not only or "early step" in only:
        timed("edit an early step (20 later)", lambda: ls.update_step(ids[1], {"name": "x1", "formula": "=quantity*7"}), times=3)
    ws, wsh = mk(wide)
    for i in range(3):
        ws.add_op("add_column", wsh, {"name": f"n{i}", "formula": f"=c1*{i + 2}"})
    wids = [x["id"] for x in ws.state()["steps"]]
    timed("move a step (15000 columns)", lambda: ws.step_move(wids[-1], 1), after=lambda: ws.step_move(wids[-1], 3))
    timed("edit a cell (15000 columns)", lambda: ws.add_op("set_cells", wsh, {"row": 5, "col": 5, "values": [["9"]]}), after=ws.undo)

    for kind, p in {"bar": {"x": 2, "y": [5], "agg": "sum"}, "line": {"x": 1, "y": [5], "agg": "sum"}, "scatter": {"x": 5, "y": [6]},
                    "hist": {"y": [5]}}.items():
        timed(f"chart {kind} (first picture)", lambda p=p, kind=kind: s.preview_chart({"kind": kind, "sheet": sh, **p}), s._images.clear)
    timed("chart next picture (same data)", lambda: s.preview_chart({"kind": "bar", "sheet": sh, "x": 2, "y": [5], "agg": "mean"}))
    bs, bsh = mk(big)
    timed("whole-file chart 5.5M", lambda: bs.preview_chart({"kind": "line", "sheet": bsh, "x": 0, "y": [3], "agg": "mean", "from_file": True}),
          bs._images.clear, times=2)
    timed("find in a big file (rest of file)", lambda: bs.disk_find(bsh, "Customer 199999"), times=2)
    timed("big file: rows from disk", lambda: bs.disk_rows(bsh, 3_000_000, 3_000_060))

    # saving
    tmp = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
    ss, ssh = mk(t20)
    ss.cwd = tmp
    k = [0]

    def path(ext):
        k[0] += 1
        return str(tmp / f"o{k[0]}{ext}")
    timed("save csv 200k x 20", lambda: ss.save_data(ssh, path(".csv")))
    timed("save parquet 200k x 20", lambda: ss.save_data(ssh, path(".parquet")), times=2)
    timed("save xlsx 200k x 20", lambda: ss.save_data(ssh, path(".xlsx")), times=1)
    timed("Excel dialog check 200k x 20", lambda: ss.export_xlsx_check(path(".xlsx")))
    timed("export Excel 200k x 20", lambda: ss.export_xlsx(path(".xlsx")), times=2)
    xf = DATA / "t20_50000.xlsx"
    if not xf.exists() and (not only or "xlsx" in only):
        pd.read_csv(t20, nrows=50_000).to_excel(xf, index=False)
    if xf.exists():
        timed("open xlsx 50k x 20", lambda: Session(cwd=DATA).open(str(xf)), times=2)
    xb = DATA / "t20_200000.xlsx"  # a big sheet: only its first rows are loaded, and the rest is counted in the background
    if not xb.exists() and (not only or "xlsx" in only):
        pd.read_csv(t20).to_excel(xb, index=False)
    if xb.exists():
        timed("open big xlsx 200k x 20 (first rows)", lambda: Session(cwd=DATA).open(str(xb)), times=2)
    script = tmp / "doc.py"
    ls.save_script(str(script), overwrite=True)
    timed("script reload", lambda: Session(cwd=small.parent).load_script(str(script)))
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def compare(a: dict, b: dict):
    for rows in a:
        print(f"\n{f'{int(rows):,} rows' if rows.isdigit() else rows}\n{'':34s}{'before':>10s}{'after':>10s}{'faster':>9s}")
        for name, old in a[rows].items():
            new = b.get(rows, {}).get(name)
            if new is not None:
                print(f"{name:34s}{old:10.1f}{new:10.1f}{old / max(new, 0.001):8.1f}x")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("out")
    r.add_argument("--rows", default="1200,1000000,10000000")
    r.add_argument("--no-window", action="store_true")
    r.add_argument("--no-engine", action="store_true")
    r.add_argument("--only")
    r.add_argument("--waits", action="store_true", help="the long list of what a person waits for (see waits()), instead of the rows lists")
    c = sub.add_parser("compare")
    c.add_argument("before")
    c.add_argument("after")
    args = ap.parse_args()
    if args.cmd == "compare":
        compare(*(json.loads(Path(x).read_text()) for x in (args.before, args.after)))
    else:
        result = {}
        if args.waits:
            result["waits"] = waits(args.only)
            Path(args.out).write_text(json.dumps(result, indent=1))
            sys.exit(0)
        for n in map(int, args.rows.split(",")):
            print(f"\n{n:,} rows")
            result[n] = {} if args.no_engine else engine(n, args.only)
            if not args.no_window and not args.only:
                result[n].update(window(n))
        Path(args.out).write_text(json.dumps(result, indent=1))
