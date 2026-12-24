"""Times the engine and the real window. Results go to a JSON file so that two runs can be compared.

    python benchmarks/bench.py run out.json [--rows 1200,1000000,10000000] [--no-window] [--only sort]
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
        page = b.new_page(viewport={"width": 1440, "height": 900})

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


def compare(a: dict, b: dict):
    for rows in a:
        print(f"\n{int(rows):,} rows\n{'':34s}{'before':>10s}{'after':>10s}{'faster':>9s}")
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
    r.add_argument("--only")
    c = sub.add_parser("compare")
    c.add_argument("before")
    c.add_argument("after")
    args = ap.parse_args()
    if args.cmd == "compare":
        compare(*(json.loads(Path(x).read_text()) for x in (args.before, args.after)))
    else:
        result = {}
        for n in map(int, args.rows.split(",")):
            print(f"\n{n:,} rows")
            result[n] = engine(n, args.only)
            if not args.no_window and not args.only:
                result[n].update(window(n))
        Path(args.out).write_text(json.dumps(result, indent=1))
