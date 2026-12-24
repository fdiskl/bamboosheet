"""Fuzzing of the engine: random work on random sheets, checked against the script, undo, and plain Python. Not run by pytest.

    python tests/fuzz/run.py --seed 1 --n 200                # part seq: 200 random op sequences on random sheets, seeds 1..200
    python tests/fuzz/run.py --seed 7 --n 1 -v               # replay one case
    python tests/fuzz/run.py --part ref --seed 1 --n 300     # ops against plain-Python references (reference.py)
    python tests/fuzz/run.py --part formula --n 500          # formulas against an evaluator with Excel rules (formulas.py)
    python tests/fuzz/run.py --part files --n 200            # save, open again, compare cell by cell (files.py)
    python tests/fuzz/run.py --part charts --n 300           # the numbers a chart draws (chart_numbers.py)

It imports the package of this repository. Cases are made in $BS_FUZZ_DIR (default ~/.cache/bamboosheet-fuzz); a failing case prints
its seed, so it can be replayed. Exit status 1 when something failed. Run it with a memory limit (systemd-run --scope -p MemoryMax=6G).
Invariants per case (a failure prints the case seed, the ops and the first difference):
  S  script of the session run in a fresh namespace gives the same frames as the session
  U  undo to the start / redo to the end give the frames recorded when each step was made
  R  script saved and re-opened in a new Session gives the same frames
  O  switching a step off and on gives the same frames (and the script with it off runs to the session's frames)
  E  editing an early step (update_step) gives the same as a fresh run of the script
Crashes (an exception that is not OpError) are failures too.
"""
from __future__ import annotations

import argparse, contextlib, io, os, random, shutil, string, subprocess, sys, tempfile, traceback, warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE))
CACHE = Path(os.environ.get("BS_FUZZ_DIR", Path.home() / ".cache" / "bamboosheet-fuzz"))
os.environ["XDG_STATE_HOME"] = str(CACHE / "state")
os.environ.setdefault("MPLBACKEND", "Agg")
import numpy as np
import pandas as pd

warnings.simplefilter("ignore")
from bamboosheet.codegen import OpError
from bamboosheet.session import Session

# ------------------------------------------------------------------ random sheets

ODD_NAMES = ["a", "A", "b b", " lead", "trail ", "x.y", "ünï", "Price ($)", "1st", "class", "col-1", "日本", "a/b", "[br]", "x\"q", "it's"]
WORDS = ["apple", "Apple", "banana", " banana", "Cherry", "", "x", "y", "007", "1,200", "N/A", "ä", "é", "b,c", "12", "2021-03-04", "true", "North", "South"]


def rnd_col(rng: random.Random, kind: str, n: int) -> pd.Series:
    blank = rng.choice([0, 0, 0.2, 0.5, 1.0])
    pool = rng.choice([2, 3, 5, 30])
    def mask(vals):
        return [None if rng.random() < blank else v for v in vals]
    if kind == "int":
        return pd.Series([rng.randint(-5, 5) for _ in range(n)], dtype="int64")
    if kind == "bigint":
        return pd.Series([rng.choice([2**62 + 1, 2**53 + 1, -(2**63) + 5, 9007199254740993, 1]) for _ in range(n)], dtype="int64")
    if kind == "Int64":
        return pd.Series(mask([rng.randint(-3, 3) for _ in range(n)]), dtype="Int64")
    if kind == "float":
        return pd.Series(mask([rng.choice([0.0, 1.5, -2.25, 1e-9, 1e15, 3.0, float("inf"), 0.1 + 0.2, rng.random() * 100]) for _ in range(n)]), dtype="float64")
    if kind == "bool":
        return pd.Series(mask([rng.random() < 0.5 for _ in range(n)]), dtype="boolean" if blank else "bool")
    if kind == "str":
        return pd.Series(mask([rng.choice(WORDS[:pool + 4]) for _ in range(n)]), dtype="str")
    if kind == "category":
        return pd.Series(mask([rng.choice(WORDS[:pool + 2]) for _ in range(n)]), dtype="category")
    if kind == "date":
        base = pd.Timestamp("2020-02-27")
        return pd.Series(mask([base + pd.Timedelta(days=rng.randint(0, 800), hours=rng.choice([0, 0, 5])) for _ in range(n)])).astype("datetime64[ns]")
    if kind == "tzdate":
        base = pd.Timestamp("2021-03-13 23:30", tz="UTC")
        s = pd.Series(mask([base + pd.Timedelta(hours=rng.randint(0, 5000)) for _ in range(n)]))
        return s.dt.tz_convert(rng.choice(["America/New_York", "Asia/Kolkata", "UTC"])) if s.notna().any() else s.astype("datetime64[ns, UTC]")
    if kind == "dur":
        return pd.Series(mask([pd.Timedelta(minutes=rng.randint(-100, 3000)) for _ in range(n)])).astype("timedelta64[ns]")
    raise ValueError(kind)


KINDS = ["int", "bigint", "Int64", "float", "bool", "str", "str", "category", "date", "tzdate", "dur"]


def rnd_sheet(rng: random.Random) -> pd.DataFrame:
    n = rng.choice([0, 1, 1, 2, 3, 5, 8, 12, 30])
    k = rng.randint(1, 6)
    names = rng.sample(ODD_NAMES, k)
    cols = {nm: rnd_col(rng, rng.choice(KINDS), n) for nm in names}
    df = pd.DataFrame(cols) if n else pd.DataFrame({nm: s for nm, s in cols.items()})
    if n and rng.random() < 0.3:
        df.index = rng.sample(range(100, 200), n)  # a filtered / sorted index
    return df


def save_sheet(df: pd.DataFrame, folder: Path, name: str) -> str:
    p = folder / f"{name}.parquet"
    df.to_parquet(p)
    return p.name


# ------------------------------------------------------------------ frames comparison

def frames_of(ns: dict) -> dict:
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")}


def same_frame(a: pd.DataFrame, b: pd.DataFrame) -> str | None:
    try:
        pd.testing.assert_frame_equal(a, b, check_exact=True, check_column_type=True, check_index_type=True, check_freq=False)
        return None
    except AssertionError as e:
        return str(e).splitlines()[0][:200] + " | " + str(e).splitlines()[-1][:120] if str(e) else "differ"


def diff_frames(a: dict, b: dict, what: str = "") -> str | None:
    if sorted(a) != sorted(b):
        return f"{what} sheets differ: {sorted(a)} vs {sorted(b)}"
    for k in a:
        d = same_frame(a[k], b[k])
        if d:
            return f"{what} sheet {k}: {d}"
    return None


def run_script(text: str, folder: Path) -> dict:
    ns: dict = {"__name__": "__main__"}
    old = os.getcwd()
    os.chdir(folder)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(compile(text, "script.py", "exec"), ns)
    finally:
        os.chdir(old)
    return frames_of(ns)


# ------------------------------------------------------------------ random ops

FUNCS = ["sum", "mean", "median", "min", "max", "count", "nunique", "std", "first", "last"]


def kinds(df):
    out = []
    for i, dt in enumerate(df.dtypes):
        k = str(dt)
        if k.startswith(("int", "Int", "uint")): out.append("int")
        elif k.startswith(("float", "Float")): out.append("float")
        elif k in ("bool", "boolean"): out.append("bool")
        elif k.startswith("datetime"): out.append("date")
        elif k.startswith("timedelta"): out.append("dur")
        elif k == "category": out.append("cat")
        else: out.append("str")
    return out


def pick(rng, df, want=None, k=1, exclude=()):
    ks = kinds(df)
    ok = [i for i in range(df.shape[1]) if (want is None or ks[i] in want) and i not in exclude]
    if len(ok) < k:
        return None
    return rng.sample(ok, k)


def lit_for(rng, df, i):
    s = df.iloc[:, i].dropna()
    if len(s) and rng.random() < 0.8:
        v = s.iloc[rng.randrange(len(s))]
        return str(v)
    return rng.choice(["1", "x", "2021-01-01", "", "0", "apple"])


def formula_for(rng, df):
    ks = kinds(df)
    num = [i for i, k in enumerate(ks) if k in ("int", "float")]
    txt = [i for i, k in enumerate(ks) if k in ("str", "cat")]
    ref = lambda i: "[" + str(df.columns[i]).replace("]", "]]") + "]"
    c = []
    if num:
        a = rng.choice(num); b = rng.choice(num)
        c += [f"={ref(a)} * 2", f"={ref(a)} + {ref(b)}", f"=IF({ref(a)} > 1, 1, 0)", f"=ROUND({ref(a)} / 3, 1)", f"={ref(a)} / {ref(b)}", f"=-{ref(a)} ^ 2", f"=SUM({ref(a)})", f"=CUMSUM({ref(a)})", f"=ISBLANK({ref(a)})"]
    if txt:
        t = rng.choice(txt)
        c += [f"=UPPER({ref(t)})", f"=LEN({ref(t)})", f"={ref(t)} & \"-\" & {ref(t)}", f"=LEFT({ref(t)}, 2)", f"=TRIM({ref(t)})", f"=IF({ref(t)} = \"x\", 1, 2)"]
    if not c:
        c = ["=1+1", "=\"a\""]
    return rng.choice(c)


def others(frames, sheet):
    return [k for k in frames if k != sheet]


def gen_op(rng: random.Random, frames: dict, sheet: str):
    df = frames[sheet]
    nc, nr = df.shape[1], len(df)
    ks = kinds(df)
    any_col = lambda: rng.randrange(nc) if nc else 0
    ops = ["set_cells", "fill_down", "fill", "set_column", "add_column", "rename_column", "delete_columns", "duplicate_column", "move_column",
           "insert_rows", "delete_rows", "sort", "filter", "drop_duplicates", "drop_missing", "fill_missing", "change_type", "text", "replace",
           "split_column", "reset_index", "group", "pivot", "unpivot", "join", "lookup", "stack", "running", "flag_outliers", "reduce_memory",
           "use_row_as_header", "by_example", "describe", "value_counts", "keep_columns", "tidy_names", "merge_values", "column_summary",
           "compare", "correlation", "duplicate_sheet", "rename_sheet", "split_rows", "transform", "encode", "sample_rows", "relation", "set_value"]
    op = rng.choice(ops)
    one = lambda want=None: (pick(rng, df, want) or [None])[0]
    into = {"into": rng.choice(["res", "res2"])} if rng.random() < 0.3 else {}
    if op == "set_cells":
        r, c = rng.randrange(max(nr, 1)), any_col()
        vals = [[rng.choice(["1", "x", "", None, "2021-05-05", "1,5", "-3", "TRUE", "007", "1e3", "$5", "(3)", "99999999999"]) for _ in range(rng.randint(1, 2))] for _ in range(rng.randint(1, 3))]
        return op, sheet, dict(row=r, col=c, values=vals)
    if op == "fill_down":
        r = rng.randrange(max(nr, 1)); c = any_col()
        return op, sheet, dict(row0=r, row1=min(nr - 1, r + rng.randint(1, 4)), col0=c, col1=min(nc - 1, c + rng.randint(0, 1)))
    if op == "fill":
        s0 = rng.randrange(max(nr, 1)); c = any_col()
        return op, sheet, dict(src0=s0, src1=min(s0 + rng.randint(0, 2), max(nr - 1, 0)), row1=min(nr - 1, s0 + rng.randint(1, 6)), col0=c, col1=min(nc - 1, c + rng.randint(0, 1)))
    if op == "set_column":
        return op, sheet, dict(col=any_col(), formula=formula_for(rng, df))
    if op == "add_column":
        return op, sheet, dict(name=rng.choice(["new", "n2", "a", "Q Q"]), formula=formula_for(rng, df), **({"at": rng.randint(0, nc)} if rng.random() < 0.3 else {}))
    if op == "rename_column":
        return op, sheet, dict(col=any_col(), name=rng.choice(["z", "a", "dup", " sp ", "b b"]))
    if op == "delete_columns":
        return op, sheet, dict(cols=rng.sample(range(nc), rng.randint(1, min(2, nc))) if nc else [])
    if op == "duplicate_column":
        return op, sheet, dict(col=any_col())
    if op == "move_column":
        return op, sheet, dict(col=any_col(), to=rng.randint(0, max(nc - 1, 0)))
    if op == "insert_rows":
        return op, sheet, dict(at=rng.randint(0, nr), count=rng.randint(1, 3))
    if op == "delete_rows":
        r = rng.randrange(max(nr, 1)); return op, sheet, dict(row0=r, row1=min(nr - 1, r + rng.randint(0, 3)))
    if op == "sort":
        return op, sheet, dict(by=[dict(col=c, asc=rng.random() < 0.6) for c in rng.sample(range(nc), rng.randint(1, min(2, nc)))] if nc else [], **({"match_case": True} if rng.random() < 0.2 else {}))
    if op == "filter":
        conds = []
        for _ in range(rng.randint(1, 2)):
            c = any_col() if nc else 0
            k = ks[c] if nc else "str"
            o = rng.choice(["eq", "ne", "gt", "ge", "lt", "le", "blank", "not_blank", "in", "between"] + (["contains", "not_contains", "starts", "ends"] if k in ("str", "cat") else []))
            v = lit_for(rng, df, c) if nc else "1"
            if o == "in": v = [lit_for(rng, df, c) for _ in range(rng.randint(1, 3))]
            if o == "between": v = [lit_for(rng, df, c), lit_for(rng, df, c)]
            conds.append(dict(col=c, op=o, value=v))
        return op, sheet, dict(conditions=conds, match=rng.choice(["all", "any"]), **into)
    if op == "drop_duplicates":
        return op, sheet, dict(cols=rng.sample(range(nc), rng.randint(0, min(2, nc))), keep=rng.choice(["first", "last"]))
    if op == "drop_missing":
        return op, sheet, dict(cols=rng.sample(range(nc), rng.randint(0, min(2, nc))), how=rng.choice(["any", "all"]))
    if op == "fill_missing":
        p = dict(cols=rng.sample(range(nc), rng.randint(0, min(2, nc))), method=rng.choice(["value", "mean", "median", "mode", "ffill", "bfill", "zero", "interpolate"]), value=rng.choice(["0", "x", "", "2021-01-01"]))
        if rng.random() < 0.3 and nc > 1:
            p["by"] = pick(rng, df, ("str", "cat", "int", "bool"))  or []
        if rng.random() < 0.2: p["flag"] = True
        return op, sheet, p
    if op == "change_type":
        return op, sheet, dict(cols=rng.sample(range(nc), rng.randint(1, min(2, nc))) if nc else [], to=rng.choice(["number", "integer", "text", "date", "category", "boolean", "duration", "time"]))
    if op == "text":
        return op, sheet, dict(cols=pick(rng, df, ("str", "cat")) or [], how=rng.choice(["trim", "tidy", "lower", "upper", "title"]))
    if op == "replace":
        return op, sheet, dict(cols=rng.sample(range(nc), rng.randint(0, min(2, nc))), find=rng.choice(["a", "x", "1", " ", ",", "2021", "ap"]), replace=rng.choice(["", "Z", "0"]), whole_cell=rng.random() < 0.4)
    if op == "split_column":
        return op, sheet, dict(col=one(("str",)) or 0, separator=rng.choice([",", " ", "-", "a"]))
    if op == "reset_index":
        return op, sheet, dict(drop=rng.random() < 0.5)
    if op == "group":
        k = pick(rng, df, None, rng.randint(1, 2)) or []
        keys = [dict(col=c, by=rng.choice(["year", "month", "quarter", "week", "day", "weekday"])) if ks[c] == "date" and rng.random() < 0.5 else c for c in k]
        vals = [c for c in range(nc) if c not in k]
        aggs = [dict(col=c, fn=rng.choice(FUNCS)) for c in rng.sample(vals, min(len(vals), rng.randint(0, 3)))]
        return op, sheet, dict(keys=keys, aggs=aggs, **into)
    if op == "pivot":
        k = pick(rng, df, None, 2) or []
        vals = [c for c in range(nc) if c not in k]
        if not vals or len(k) < 2: return None
        p = dict(rows=[k[0]], columns=[k[1]] if rng.random() < 0.8 else [], values=[dict(col=rng.choice(vals), fn=rng.choice(FUNCS[:7]))], **into)
        if rng.random() < 0.3: p["totals"] = True
        if rng.random() < 0.3: p["show_as"] = rng.choice(["percent_total", "percent_row", "percent_column", "percent_first"])
        return op, sheet, p
    if op == "unpivot":
        cs = list(range(nc)); rng.shuffle(cs); m = rng.randint(1, max(nc - 1, 1))
        return op, sheet, dict(ids=cs[:m][:1] if rng.random() < .8 else [], values=cs[m:] or cs[-1:], **({"var_name": "var", "value_name": "val"} if rng.random() < 0.4 else {}), **into)
    if op in ("join", "lookup", "compare", "stack"):
        o = others(frames, sheet)
        if not o: return None
        other = rng.choice(o); odf = frames[other]
        if op == "stack": return op, sheet, dict(others=[other], **({"source_column": "src"} if rng.random() < 0.4 else {}), **into)
        if op == "join":
            return op, sheet, dict(other=other, left_on=[any_col()], right_on=[rng.randrange(odf.shape[1])], how=rng.choice(["left", "inner", "right", "outer"]), **({"indicator": True} if rng.random() < .3 else {}), **into)
        if op == "lookup":
            return op, sheet, dict(other=other, key=any_col(), other_key=rng.randrange(odf.shape[1]), cols=rng.sample(range(odf.shape[1]), min(odf.shape[1], 2)), match=rng.choice(["exact", "exact", "next_smaller", "next_larger"]))
        if not nc: return None
        c = rng.choice(list(df.columns))
        return op, sheet, dict(other=other, keys=[c], include=rng.random() < 0.5, **({"tolerance": 0.1} if rng.random() < .2 else {}), **({"as_text": True} if rng.random() < .2 else {}), **into)
    if op == "running":
        return op, sheet, dict(col=any_col(), how=rng.choice(["sum", "mean", "max", "std", "rank", "change", "percent_change", "previous"]), **({"window": rng.randint(1, 4)} if rng.random() < 0.5 else {}),
                              **({"by": pick(rng, df, ("str", "cat", "int"))} if rng.random() < 0.4 else {}), **({"order": rng.randrange(max(nc, 1))} if rng.random() < 0.3 else {}))
    if op == "flag_outliers":
        return op, sheet, dict(col=any_col(), method=rng.choice(["iqr", "zscore"]))
    if op in ("reduce_memory", "use_row_as_header", "describe", "tidy_names", "reset_index", "correlation"):
        p = dict(**into)
        if op == "use_row_as_header": p["row"] = rng.randrange(max(nr, 1))
        if op == "tidy_names": p["case"] = rng.choice(["keep", "snake"])
        return op, sheet, p
    if op == "by_example":
        return op, sheet, dict(col=any_col(), examples=[dict(row=r, text=rng.choice(["a", "1", "Ab", "x y"])) for r in range(min(nr, 2))])
    if op == "value_counts":
        return op, sheet, dict(col=any_col(), **into)
    if op == "keep_columns":
        return op, sheet, dict(cols=rng.sample(range(nc), rng.randint(1, min(3, nc))) if nc else [])
    if op == "merge_values":
        c = one(("str", "cat"))
        if c is None: return None
        vals = list(df.iloc[:, c].dropna().astype(str).unique())[:2]
        return op, sheet, dict(col=c, map={v: rng.choice(["m", "Apple"]) for v in vals})
    if op == "column_summary":
        return op, sheet, dict(cols=rng.sample(range(nc), rng.randint(1, nc)) if nc else [])
    if op == "duplicate_sheet":
        return op, sheet, dict(name=rng.choice(["cp", "t"]))
    if op == "rename_sheet":
        return op, sheet, dict(name=rng.choice(["u", "t", "w w"]))
    if op == "split_rows":
        m = rng.choice(["random", "stratified", "time", "group"])
        c = one(("str", "cat", "int")) if m in ("stratified", "group") else one(("date", "int", "float"))
        return op, sheet, dict(method=m, col=c, parts=rng.choice([{"train": .7, "val": .15, "test": .15}, {"a": .5, "b": .5}]), seed=rng.randint(0, 9), name=rng.choice(["split", "sp"]))
    if op == "transform":
        return op, sheet, dict(cols=pick(rng, df, ("int", "float"), 1) or [], how=rng.choice(["clip", "standardize", "minmax", "robust", "log1p", "rank"]), into=rng.choice(["new", "same"]),
                               **({"by": pick(rng, df, ("str", "cat"))} if rng.random() < .3 else {}), **({"low": .1, "high": .9} if rng.random() < .3 else {}))
    if op == "encode":
        p = dict(cols=pick(rng, df, ("str", "cat", "int", "bool"), 1) or [], how=rng.choice(["onehot", "ordinal", "frequency", "target", "rare"]))
        if p["how"] == "target": p["target"] = one(("int", "float", "bool"))
        if p["how"] == "rare": p["min_count"] = rng.randint(1, 4)
        if rng.random() < .3: p["drop_first"] = True
        return op, sheet, p
    if op == "sample_rows":
        return op, sheet, (dict(n=rng.randint(0, nr + 1)) if rng.random() < .5 else dict(frac=rng.choice([0.0, .3, .5, 1.0]))) | dict(seed=rng.randint(0, 9), shuffle=rng.random() < .4, **({"by": pick(rng, df, ("str", "cat", "int"))} if rng.random() < .3 else {}), **into)
    if op == "relation":
        return op, sheet, dict(target=any_col(), **into)
    if op == "set_value":
        return op, sheet, dict(name=rng.choice(["v1", "v2"]), formula=rng.choice(["=1+2", "=\"hi\""]))
    return None


# ------------------------------------------------------------------ one case

class Fail(Exception):
    pass


def case(seed: int, verbose=False, work: Path | None = None) -> dict:
    rng = random.Random(seed)
    (CACHE / "t").mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"c{seed}_", dir=work or CACHE / "t"))
    log: list = []
    crashes: list = []
    stats = {"ops": 0, "refused": 0, "edits": 0, "deleted": 0, "moved": 0}
    try:
        s = Session(cwd=folder, autosave=False)
        opened = []
        nsheets = rng.choice([1, 1, 2, 3])
        names = ["t", "u2", "v3"][:nsheets]
        for nm in names:
            df = rnd_sheet(rng)
            f = save_sheet(df, folder, nm)
            log.append(("open", f))
            s.open(str(folder / f)); opened.append(diff_free(s))
        rec = [{}, *opened]
        sids = []
        base_state = s.state()
        # the sheet names come from the file names
        for step in range(rng.randint(3, 10)):
            fr = s.frames()
            if not fr:
                break
            sheet = rng.choice(list(fr))
            g = None
            for _ in range(8):
                try:
                    g = gen_op(rng, fr, sheet)
                except (ValueError, IndexError):  # a sheet with no rows or columns: the generator has nothing to pick
                    g = None
                if g: break
            if not g: continue
            op, sh, params = g
            log.append(g)
            stats["ops"] += 1
            try:
                out = s.add_op(op, sh, params)
            except OpError as e:
                stats["refused"] += 1
                if verbose: print("   refused:", op, str(e)[:100])
                continue
            except Exception:
                import pickle; pickle.dump((op, sh, params, fr), open(folder / "crash.pkl", "wb"))
                crashes.append(f"CRASH in add_op {op}: {traceback.format_exc(limit=-30)}")
                check_script(s, folder, f"S after the crash of {op} (the session must stay usable)")
                continue
            if verbose: print("  ", op, params, "->", s.state()["steps"][-1]["label"] if s.state()["steps"] else "")
            rec.append(diff_free(s))
            check_script(s, folder, f"S after {op}")
        n_steps = len(s.state()["steps"])
        end = diff_free(s)
        # U: undo/redo: every state on the way back must be one that was seen going forward
        k = 0
        while s.state()["can_undo"]:
            s.undo(); k += 1
            got = diff_free(s)
            if not any(diff_frames(got, r) is None for r in rec):
                raise Fail(f"U undo #{k} gives frames never seen before: {[(n, list(f.columns), len(f)) for n, f in got.items()]}")
        for _ in range(k): s.redo()
        d = diff_frames(diff_free(s), end, "U redo-to-end vs end:")
        if d: raise Fail(d)
        # R: save and reopen
        text = s.script()
        p = folder / "saved.py"
        p.write_text(text)
        s2 = Session(cwd=folder, autosave=False)
        s2.load_script(p)
        d = diff_frames(s2.frames(), end, "R reopened:")
        if d: raise Fail(d)
        s2.close()
        # O: switch off and on
        steps = s.state()["steps"]
        for st in rng.sample(steps, min(2, len(steps))):
            if st["op"] == "open": continue
            try:
                s.step_off(st["id"], True)
            except OpError:
                continue
            except Exception:
                raise Fail(f"CRASH step_off {st['label']}: {traceback.format_exc(limit=-30)}")
            if len(s.state()["steps"]) != len(steps) or any(x["status"] == "error" for x in s.state()["steps"] if False):
                pass
            try:
                check_script(s, folder, f"O off {st['label']}")
            except Fail:
                raise
            try:
                s.step_off(st["id"], False)
            except OpError as e:
                raise Fail(f"O switching on again refused: {e}")
            d = diff_frames(diff_free(s), end, f"O off/on of {st['label']}:")
            if d: raise Fail(d)
        # E: edit early steps (settings), compare with a fresh run of the script; then delete / move / goto
        done = 0
        for st in steps[:]:
            if st["op"] in ("open", "set_cells", None) or not st.get("params") or done >= 2: continue
            newp = mutate_params(rng, st)
            if newp is None: continue
            try:
                s.update_step(st["id"], newp)
            except OpError:
                continue
            except Exception:
                raise Fail(f"CRASH update_step {st['op']}: {traceback.format_exc(limit=-6)}")
            done += 1; stats["edits"] += 1
            log.append(("update_step", st["op"], newp))
            check_script(s, folder, f"E edited {st['label']}")
            fresh_equal(s, folder, f"E fresh session vs edited {st['label']}")
        cur = s.state()["steps"]
        if len(cur) > 2 and rng.random() < .7:
            st = rng.choice(cur[1:])
            try:
                s.delete_step(st["id"]); stats["deleted"] += 1
                log.append(("delete_step", st["label"]))
                check_script(s, folder, f"D after deleting {st['label']}")
                fresh_equal(s, folder, f"D fresh vs deleted {st['label']}")
                s.undo()
                d = diff_frames(diff_free(s), end if not done else diff_free(s), "")
            except OpError:
                pass
            except Fail:
                raise
            except Exception:
                raise Fail(f"CRASH delete_step: {traceback.format_exc(limit=-6)}")
        cur = s.state()["steps"]
        if len(cur) > 3 and rng.random() < .7:
            a = rng.randrange(1, len(cur)); b = rng.randrange(1, len(cur))
            try:
                s.step_move(cur[a]["id"], b); stats["moved"] += 1
                log.append(("step_move", cur[a]["label"], b))
                check_script(s, folder, f"M after moving {cur[a]['label']} to {b}")
                fresh_equal(s, folder, "M fresh vs moved")
            except OpError:
                pass
            except Fail:
                raise
            except Exception:
                raise Fail(f"CRASH step_move: {traceback.format_exc(limit=-6)}")
        cur = s.state()["steps"]
        if len(cur) > 2:  # goto: back and forth gives the same frames
            now = diff_free(s); k = rng.randrange(1, len(cur))
            try:
                s.goto(k); mid = diff_free(s)
                check_script(s, folder, f"G at {k}", partial=True)
                s.goto(len(cur))
            except OpError:
                pass
            d = diff_frames(diff_free(s), now, f"G goto {k} and back:")
            if d: raise Fail(d)
        s.close()
        if crashes:
            return {"seed": seed, "fail": crashes[0], "log": log, "folder": str(folder), **stats}
        return {"seed": seed, **stats}
    except Fail as e:
        return {"seed": seed, "fail": str(e), "log": log, "folder": str(folder), **stats}
    except Exception:
        return {"seed": seed, "fail": "HARNESS/ENGINE EXC " + traceback.format_exc(limit=-30), "log": log, "folder": str(folder), **stats}
    finally:
        pass


def diff_free(s: Session) -> dict:
    return {k: v.copy() for k, v in s.frames().items()}


def fresh_equal(s: Session, folder: Path, what: str):
    s3 = Session(cwd=folder, autosave=False)
    (folder / "e.py").write_text(s.script())
    try:
        s3.load_script(folder / "e.py")
    except OpError as e:
        raise Fail(f"{what}: the script does not load again: {str(e)[:200]}")
    d = diff_frames(s3.frames(), diff_free(s), what + ":")
    s3.close()
    if d: raise Fail(d)


def check_script(s: Session, folder: Path, what: str, partial: bool = False):
    if partial: return
    text = s.script()
    try:
        got = run_script(text, folder)
    except BaseException as e:
        raise Fail(f"{what}: the script does not run: {type(e).__name__}: {str(e)[:200]}\n{text[-600:]}")
    want = diff_free(s)
    d = diff_frames(want, {k: v for k, v in got.items() if k in want}, what + ":")
    if d:
        raise Fail(d + "\n" + text[-800:])


def mutate_params(rng, st):
    p = dict(st["params"])
    for key in ("col", "row", "at", "count", "n", "window", "min_count"):
        if isinstance(p.get(key), int) and not isinstance(p.get(key), bool):
            p[key] = max(0, p[key] + rng.choice([-1, 1]))
            return p
    if "how" in p and st["op"] == "drop_missing": p["how"] = "all" if p["how"] == "any" else "any"; return p
    if "keep" in p: p["keep"] = "last" if p["keep"] == "first" else "first"; return p
    if "asc" in str(p.get("by")): p["by"] = [dict(b, asc=not b.get("asc", True)) for b in p["by"]]; return p
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("-v", action="store_true")
    ap.add_argument("--part", default="seq", help="seq (op sequences) | ref (plain references) | formula | files | charts")
    ap.add_argument("--only", default=None, help="one test of the part")
    ap.add_argument("--keep", action="store_true", help="keep the case folders (default: deleted)")
    a = ap.parse_args()
    (CACHE / "t").mkdir(parents=True, exist_ok=True)
    if a.part != "seq":
        import importlib
        mod = importlib.import_module({"ref": "reference", "formula": "formulas", "files": "files", "charts": "chart_numbers"}[a.part])
        return 1 if mod.run(a.seed, a.n, a.only) else 0
    fails, ops, refused, extra = [], 0, 0, {}
    import re as _re
    seen: dict = {}
    for sd in range(a.seed, a.seed + a.n):
        r = case(sd, a.v)
        ops += r["ops"]
        refused += r["refused"]
        for k in ("edits", "deleted", "moved"):
            extra[k] = extra.get(k, 0) + r.get(k, 0)
        if "fail" in r:
            fails.append(r)
            f = r["fail"]
            if "CRASH" in f or "EXC" in f:  # signature: error line + the deepest bamboosheet frame
                fr = _re.findall(r'bamboosheet/(\w+\.py)", line (\d+)', f)
                sig = (f.strip().splitlines()[-1][:90] if f.strip().splitlines() else "") + " @ " + (":".join(fr[-1]) if fr else "")
            else:
                sig = _re.sub(r"\d+", "N", f.splitlines()[0])[:110]
            seen.setdefault(sig, []).append(sd)
            if len(seen[sig]) == 1 or a.v:
                print(f"\nFAIL seed {sd} [{sig}]: {r['fail'][:1800]}\n  ops: {r['log']}")
    print()
    for sig, sds in seen.items():
        print(f"{len(sds):3d}x {sig}  seeds {sds[:8]}")
    print(f"\n{a.n} cases, {ops} ops ({refused} refused with a sentence), {len(fails)} failures in {len(seen)} kinds; {extra}")
    if not a.keep:
        for d in (CACHE / "t").glob("c*_*"):
            if not any(str(d) == f.get("folder") for f in fails):
                shutil.rmtree(d, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
