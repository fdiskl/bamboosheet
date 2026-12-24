"""Shortcuts against the truth: what is remembered or taken from an earlier run must be exactly what a full fresh run gives."""

import contextlib
import json
import os
import random
import re
from collections import Counter, OrderedDict

import numpy as np
import pandas as pd
import pytest

from bamboosheet import live, reuse, same
from bamboosheet.session import OpError, Session

SEQUENCES = int(os.environ.get("REUSE_SEQUENCES", 96))  # 1600 (with values) and 3000 (without) were run when this was written; 0.2 s each
PARTS = 12
MAIN_PART = 3  # its sequences take every shortcut
ACTIONS = 20
START = (
    "sales = pd.DataFrame({'price': [3.0, 1.0, None, 5.0, 4.0, 7.0, -0.0, 2.5], 'qty': [2, 3, 4, 5, 6, 1, 3, 2], 'region': ['N', 'S', 'n', None, 'E', 'W', 'S', 'N'],"
    " 'k': [1, 2, 3, 1, 9, 2, 3, 1], 'day': pd.date_range('2024-01-01', periods=8), 'day2': pd.date_range('2023-01-01', periods=8), 'mark': pd.Categorical(list('abcabcab'))})\n"
    "ref = pd.DataFrame({'k': [1, 2, 3, 3, 4, 1], 'w': [10.0, 20.0, 30.0, 31.0, 40.0, 11.0], 'z': [5, 6, 7, 8, 9, 10]})"
)
HIT = Counter()


@pytest.fixture(autouse=True)
def fresh():
    same.clear()
    yield
    same.clear()


@contextlib.contextmanager
def without_shortcuts(s):
    """Every step runs from the first one, nothing is remembered, and what the other session remembers stays."""
    kept = same._facts, same._held, same.epoch
    old = same.recall, reuse.again, live._known, live._by_row, live._in_part
    same._facts, same._held = OrderedDict(), 0
    same.recall = lambda sealed, default=None: default
    reuse.again = lambda *a: None
    live._known = lambda *a: None
    live._by_row = lambda *a: False
    live._in_part = lambda *a: None
    for k in list(s._snaps):
        s._forget(k)
    try:
        yield
    finally:
        same.recall, reuse.again, live._known, live._by_row, live._in_part = old
        same._facts, same._held, same.epoch = kept


def exactly(a: pd.DataFrame, b: pd.DataFrame, where):
    pd.testing.assert_frame_equal(a, b, check_exact=True, check_column_type=True, check_freq=True, obj=str(where))
    assert type(a.index) is type(b.index), where
    for i in range(a.shape[1]):
        if a.iloc[:, i].dtype == "float64":  # -0.0 is not 0.0
            x, y = a.iloc[:, i].to_numpy(), b.iloc[:, i].to_numpy()
            assert (np.signbit(x) == np.signbit(y))[~np.isnan(x)].all(), (where, a.columns[i])


def tables(ns):
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")}


def shown(s):
    st = s.state()
    return {"steps": st["steps"], "sheets": [{k: v for k, v in x.items()} for x in st["sheets"]], "values": st["values"]}


def plain(s) -> str:
    def clean(x):
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items() if k not in ("columns_key", "rev")}
        return [clean(v) for v in x] if isinstance(x, (list, tuple)) else x

    return json.dumps(clean(shown(s)), default=str, sort_keys=True)


def choose(rnd, s, it):
    """A random call: (method, arguments)."""
    st = s.state()
    steps, sheets = st["steps"], st["sheets"]
    pick = rnd.random()
    ids = [x["id"] for x in steps]
    if pick < 0.40 and len(ids) > 2:  # the timeline
        sid = rnd.choice(ids[1:])
        what = rnd.random()
        if what < 0.2:
            return "delete_step", (sid,)
        if what < 0.42:
            return "step_off", (sid, not next(x for x in steps if x["id"] == sid).get("off"))
        if what < 0.6:
            return "step_move", (sid, rnd.randrange(1, len(ids)))
        if what < 0.7:
            return "goto", (rnd.choice([len(ids), len(ids), rnd.randrange(1, len(ids) + 1)]),)
        mine = [x for x in steps[1:] if x["code"].startswith("# fx ") and re.match(r"# fx \w+ \w+ =", x["code"])]
        if what < 0.5 and mine:  # the code of a value step is edited: the formula is read back from it, or the value stops being live
            x = rnd.choice(mine)
            swap = rnd.choice([(".mean()", ".max()"), (".sum()", ".min()"), (".max()", ".sum()"), (".mean()", ".mean() + 1"), (".count()", ".sum()")])
            return "edit_step", (x["id"], x["code"].replace(*swap))
        if what < 0.75:
            code = next(x for x in steps if x["id"] == sid)["code"]
            return "edit_step", (sid, code + rnd.choice(["\n", "\nsales['price'] = sales['price'] + 1", "\nsales['qty'] = sales['qty'].fillna(0).round(1)", "\nsales['price'].array[0] = 50.0"]))
        if what < 0.8:
            return "step_join", (sid,)
        if what < 0.85:
            return "step_split", (sid,)
        ours = [x for x in s._doc.steps if x.info and x.info.params and x.info.op in ("sort", "filter", "add_column", "group", "set_cells")]
        if ours:
            x = rnd.choice(ours)
            p = json.loads(json.dumps(x.info.params))
            if x.info.op == "sort":
                p["by"][0]["asc"] = not p["by"][0].get("asc", True)
            elif x.info.op == "filter":
                p["conditions"][0]["value"] = str(rnd.randint(-2, 4))
            elif x.info.op == "set_cells":
                p["values"] = [[str(rnd.randint(1, 9))]]
            elif x.info.op == "add_column":
                p["formula"] += f"*{rnd.randint(2, 5)}"
            else:
                p["aggs"][0]["fn"] = rnd.choice(["mean", "max", "count"])
            return "update_step", (x.id, p)
        return "undo", ()
    if 0.40 <= pick < 0.47:
        return rnd.choice(["undo", "undo", "redo"]), ()
    if 0.47 <= pick < 0.50:
        return "add_code", (rnd.choice(["sales['price'].array[0] = 77.0", "extra = sales.head(3)", "sales['q2'] = sales['qty'] * 2", "ref['w'].array[1] = 5.0",
                                        "# one\nn = 3\n# two\nm = 4"]),)
    if not sheets:
        return "undo", ()
    sheet = rnd.choice([x for x in sheets if x["name"] == "sales"] or sheets) if rnd.random() < 0.75 else rnd.choice(sheets)
    name, rows, columns = sheet["name"], sheet["rows"], sheet["columns"]
    names = [c["name"] for c in columns]
    nums = [i for i, c in enumerate(columns) if c["kind"] == "number"]
    texts = [i for i, c in enumerate(columns) if c["kind"] == "text"]
    if not nums or not rows:
        return "undo", ()
    n, any_col = rnd.choice(nums), rnd.randrange(len(names))
    a, b = f"[{names[rnd.choice(nums)]}]", f"[{names[rnd.choice(nums)]}]"
    taken = [v["name"] for v in st["values"]]
    if taken and rnd.random() < 0.25:
        v = rnd.choice(taken)
        pick = rnd.random()
        if pick < 0.3:
            return "add_op", ("delete_value", name, {"name": v})
        if pick < 0.5:
            return "add_op", ("rename_value", name, {"name": v, "to": f"w{it}"})
    values = [f"={a}-${v}" for v in taken[:3]] + [f"=IF({a}>${v}, 1, 0)" for v in taken[:2]]
    formulas = [f"={a}*{b}", f"={a}+1", f"=CUMSUM({a})", f"={a}/SUM({b})", f"=IF({a}>2, {b}, 0)", f'=IF({a}>2, "big", "small")', f"=RANK({a})", f"=PREV({a})", f"=ROUND({a}/3, 1)",
                f"={a}[i-1]+{b}", f"=NEXT({a})", f"=DIFF({a})", f"=IF({a}>2, [f{it}][i-1]+1, 0)", f"=[f{it}][i-1]+{a}"]
    if texts:
        t = f"[{names[rnd.choice(texts)]}]"
        formulas += [f"=UPPER({t})", f'={t}&"x"', f"=LEN({t})", f'=IF({t}="N", {a}, {b})', f"=SUMIF({t}, {t}, {a})"]
    if "k" in names and name != "ref" and any(x["name"] == "ref" for x in sheets):
        formulas += ["=XLOOKUP(k, ref[k], ref[w], 0)"] * 3
    func = rnd.choice(["AVERAGE", "MAX", "MIN", "SUM", "COUNT"])
    ops = [
        ("set_value", {"name": rnd.choice(["v0", "v1", "v2", f"v{it}"]), "formula": rnd.choice([f"={func}({a})", f"={func}({a})", f"={func}({b})*2"]
                                                                       + [f"=${v}+1" for v in taken[:2]])}, 5),
        *([("add_column", {"name": f"f{it}", "formula": rnd.choice(values)}, 6)] if values else []),
        ("add_column", {"name": f"f{it}", "formula": rnd.choice(formulas)}, 8),
        ("add_column", {"name": f"f{it}", "formula": rnd.choice(formulas), "at": rnd.randrange(len(names))}, 2),
        ("set_column", {"col": n, "formula": rnd.choice(formulas)}, 1),
        ("set_cells", {"row": rnd.randrange(rows), "col": n, "values": [[rnd.choice(["7", "8", "", "2.5"])]]}, 7),
        ("sort", {"by": [{"col": any_col, "asc": rnd.random() < 0.5}] + ([{"col": n}] if rnd.random() < 0.3 and n != any_col else [])}, 4),
        ("filter", {"conditions": [{"col": n, "op": rnd.choice(["ge", "lt", "ne", "not_blank"]), "value": str(rnd.randint(0, 3))}], **({"into": "part"} if rnd.random() < 0.3 else {})}, 4),
        ("group", {"keys": [any_col], "aggs": [{"col": n, "fn": rnd.choice(["sum", "mean", "count"]), **({"show_as": "percent_total"} if rnd.random() < 0.3 else {})}]}, 3),
        ("running", {"col": n, "how": rnd.choice(["sum", "mean", "max", "rank", "change"]), **({"by": [any_col]} if rnd.random() < 0.5 and any_col != n else {}), **({"order": any_col} if rnd.random() < 0.3 else {})}, 3),
        ("flag_outliers", {"col": n, "method": rnd.choice(["iqr", "zscore"])}, 1),
        ("delete_columns", {"cols": [any_col]}, 1),
        ("move_column", {"col": any_col, "to": rnd.randrange(len(names))}, 1),
        ("duplicate_column", {"col": any_col}, 1),
        ("rename_column", {"col": any_col, "name": f"r{it}"}, 1),
        ("insert_rows", {"at": rnd.randrange(rows + 1), "count": 1}, 1),
        ("delete_rows", {"row0": (r := rnd.randrange(rows)), "row1": min(rows - 1, r + rnd.randint(0, 1))}, 2),
        ("drop_duplicates", {"cols": [any_col]}, 2),
        ("drop_missing", {"cols": [any_col]}, 1),
        ("fill_missing", {"cols": [n], "method": rnd.choice(["zero", "mean", "ffill"])}, 1),
        ("fill_down", {"row0": 0, "row1": rows - 1, "col0": n, "col1": n}, 1),
        ("change_type", {"cols": [any_col], "to": rnd.choice(["text", "category", "number"])}, 1),
        ("reset_index", {"drop": rnd.random() < 0.7}, 1),
        ("reduce_memory", {}, 1),
        ("duplicate_sheet", {}, 1),
        ("rename_sheet", {"name": f"s{it}"}, 0.4),
        ("replace", {"cols": [n], "find": "2", "replace": "20", "whole_cell": True}, 1),
    ]
    if texts:
        ops += [("text", {"cols": [rnd.choice(texts)], "how": rnd.choice(["upper", "trim", "lower"])}, 2)]
    if "k" in names and name != "ref" and any(x["name"] == "ref" for x in sheets):
        ref = [c["name"] for c in next(x for x in sheets if x["name"] == "ref")["columns"]]
        if "k" in ref and len(ref) > 1:
            ops += [("lookup", {"key": names.index("k"), "other": "ref", "other_key": ref.index("k"), "cols": [rnd.choice([i for i, c in enumerate(ref) if c != "k"])]}, 4)]
    op, params, _ = rnd.choices(ops, [w for *_, w in ops])[0]
    return "add_op", (op, name, params)


def call(s, method, args):
    try:
        got = getattr(s, method)(*json.loads(json.dumps(args)))
        return "done", got.get("notice"), got.get("stopped")
    except OpError as e:
        return "refused", str(e), None


@pytest.mark.parametrize("part", [pytest.param(i, marks=[] if i == MAIN_PART else pytest.mark.full) for i in range(PARTS)])
def test_random_sequences_give_what_a_full_fresh_run_gives(part, monkeypatch):
    again, known = reuse.again, live._known
    HIT.clear()

    def counted(*a):
        got = again(*a)
        HIT["taken" if got is not None else "run"] += 1
        return got

    def counted_formula(*a):
        got = known(*a)
        HIT["formula"] += got is not None
        return got

    monkeypatch.setattr(reuse, "again", counted)
    monkeypatch.setattr(live, "_known", counted_formula)
    part_of = live._in_part

    def counted_part(*a):
        got = part_of(*a)
        HIT["part"] += got is not None
        return got

    monkeypatch.setattr(live, "PART_ROWS", 0)
    monkeypatch.setattr(live, "_in_part", counted_part)
    for seed in range(part, SEQUENCES, PARTS):
        rnd = random.Random(seed)
        quick, slow = Session(autosave=False), Session(autosave=False)
        with without_shortcuts(slow):
            slow.add_code(START)
        quick.add_code(START)
        log = []
        for it in range(ACTIONS):
            method, args = choose(rnd, quick, it)
            log.append((method, args))
            got = call(quick, method, args)
            with without_shortcuts(slow):
                want = call(slow, method, args)
                truth = plain(slow)
            where = (seed, it, log)
            assert got == want, where
            assert plain(quick) == truth, where
            a, b = tables(quick._ns), tables(slow._ns)
            assert list(a) == list(b), where
            for k in a:
                exactly(a[k], b[k], (seed, it, k, log[-1]))
            assert repr(live.scalars(quick._ns)) == repr(live.scalars(slow._ns)), where
            HIT[want[0]] += 1
    assert HIT["taken"] > HIT["done"] // 100, HIT  # the shortcuts were taken
    if part == MAIN_PART:  # formulas are rarer: not every part meets one
        assert HIT["formula"] and HIT["part"], HIT


@pytest.mark.parametrize("code, fine", [
    ('d["a"] = d["a"] * 2', True), ('d["b"] = np.where(d["a"] > 1, "x", d["t"].str.upper())', True), ('d["c"] = d.groupby("t")["a"].transform("sum")', True),
    ('d["a"].array[0] = 1', False), ('d["b"] = np.add(d["a"], 1, out=d["a"].array)', False), ('d["b"] = d["t"].map(lambda v: v)', False), ('d["b"] = poke(d["a"])', False),
    ('d["b"] = mine["a"]', False), ('d.loc[0, "a"] = 1', False), ('import os\nd["a"] = 1', False), ('d["b"] = d["a"].array', False), ('d["b"] = d["a"].transform(poke)', False),
    ('d["b"] = d.eval("a")', False),
])
def test_only_plain_columns_are_trusted_to_change_nothing_else(code, fine):
    ns = {"pd": pd, "np": np, "d": pd.DataFrame({"a": [1.0], "t": ["x"]}), "poke": len, "mine": {"a": 1}}
    assert reuse.harmless(ns, code) is fine
    assert not reuse.harmless({**ns, "np": object()}, 'd["b"] = np.sqrt(d["a"])')


def a_formula(rnd, kind, deep=0):
    """A random formula over x, y (float), n (int), t, u (text), b (yes/no)."""
    def f(k):
        return a_formula(rnd, k, deep + 1)

    leaf = deep > 2 or rnd.random() < 0.25
    if kind == "number":
        if leaf:
            return rnd.choice(["x", "y", "n", "x", "n", "0", "2", "1.5", "-3"])
        return rnd.choice([lambda: f"({f('number')}{rnd.choice('+-*/')}{f('number')})", lambda: f"IF({f('bool')}, {f('number')}, {f('number')})", lambda: f"ROUND({f('number')}, 1)",
                           lambda: f"LEN({f('text')})", lambda: f"IFERROR({f('number')}, 0)", lambda: f"ABS({f('number')})", lambda: f"SQRT({f('number')})", lambda: "PREV(x)", lambda: "n%3",
                           lambda: "x[i-1]", lambda: "NEXT(n)", lambda: "SUM(x)", lambda: f"MAX({f('number')}, y)"])()
    if kind == "bool":
        return rnd.choice([lambda: f"{f('number')}{rnd.choice(['>', '<=', '=', '<>'])}{f('number')}", lambda: f"{f('text')}=\"a\"", lambda: "ISBLANK(x)", lambda: "ISBLANK(t)", lambda: "b",
                           lambda: f"AND({f('number')}>1, {f('number')}<5)", lambda: "NOT(b)", lambda: 'CONTAINS(t, "a")'])()
    if leaf:
        return rnd.choice(["t", "u", '"a"', '"zz"', '""'])
    return rnd.choice([lambda: f"IF({f('bool')}, {f('text')}, {f('text')})", lambda: f"UPPER({f('text')})", lambda: f"({f('text')}&{f('text')})", lambda: f"({f('text')}&{f('number')})",
                       lambda: f"LEFT({f('text')}, 1)", lambda: f"TRIM({f('text')})", lambda: f'TEXT({f("number")}, "0.00")', lambda: f"IF({f('bool')}, {f('text')}, {f('number')})"])()


@pytest.mark.parametrize("part", [0] + [pytest.param(i, marks=pytest.mark.full) for i in range(1, 4)])
def test_a_formula_worked_out_for_the_changed_rows_equals_the_whole_column(part, monkeypatch):
    monkeypatch.setattr(live, "PART_ROWS", 0)
    monkeypatch.setattr(live, "_SLOW_TEXT", live.re.compile(""))
    rnd, taken = random.Random(part), 0
    floats, ints, texts = [0.0, -0.0, 1.0, 2.5, -3.1, 1e17, np.inf, np.nan, np.nan, 7.25], [0, 1, 2, -5, 2**53 + 1, 7], ["a", "A b", " a  b ", "", None, "\u00fc", "zz"]
    make = {"x": lambda: rnd.choice(floats), "y": lambda: rnd.choice(floats[:5]), "n": lambda: rnd.choice(ints), "t": lambda: rnd.choice(texts), "u": lambda: rnd.choice(["a", "c"]),
            "b": lambda: rnd.random() < 0.5}
    types = {"x": "float64", "y": "float64", "n": "int64", "t": "str", "u": "str", "b": "bool"}
    for _ in range(int(os.environ.get("REUSE_FORMULAS", 1500)) // 4):
        text = "=" + a_formula(rnd, rnd.choice(["number", "text", "bool"]))
        size = rnd.choice([16, 40])
        old = pd.DataFrame({c: pd.Series([make[c]() for _ in range(size)], dtype=types[c]) for c in make})
        with np.errstate(all="ignore"):
            try:
                expr, reads, _ = live._translated({"d": old}, "d", text)
                old["f"] = live._value({"d": old}, "d", expr)[0]
            except Exception:
                continue
            for _ in range(4):
                new = old.copy(deep=False)
                for _ in range(rnd.randint(1, 2)):
                    c = rnd.choice(sorted({c for _, c in reads}) or ["x"])
                    values = new[c].tolist()
                    values[rnd.randrange(size)] = make[c]()
                    new[c] = pd.Series(values, dtype=types[c])
                got = live._in_part(old, new, "d", "f", expr, reads)
                if got is None:
                    continue
                taken += 1
                whole = new.copy(deep=False)
                try:
                    whole["f"] = live._value({"d": new}, "d", expr)[0]
                except Exception as e:
                    raise AssertionError((text, expr)) from e
                exactly(pd.DataFrame({"f": got}), whole[["f"]], (text, expr))
    assert taken > 100


def test_moving_a_column_step_earlier_gives_the_same_sheet_as_running_everything():
    code = "w = pd.DataFrame(np.random.default_rng(0).normal(size=(300, 40)), columns=[f'g{i}' for i in range(40)])"

    def build():
        s = Session(autosave=False)
        s.add_code(code)
        s.add_op("sort", "w", {"by": [{"col": 0, "asc": True}]})
        s.add_op("filter", "w", {"conditions": [{"col": 1, "op": "ge", "value": "-1"}], "match": "all"})
        s.add_op("move_column", "w", {"col": 30, "to": 2})
        s.add_op("sort", "w", {"by": [{"col": 3, "asc": False}]})
        return s

    s = build()
    s.step_move(s.state()["steps"][3]["id"], 1)  # the move now happens first: the sort and the filter see other column order
    fresh = Session(autosave=False)
    fresh.add_code(code)
    fresh.add_op("move_column", "w", {"col": 30, "to": 2})
    fresh.add_op("sort", "w", {"by": [{"col": 0, "asc": True}]})
    fresh.add_op("filter", "w", {"conditions": [{"col": 1, "op": "ge", "value": "-1"}], "match": "all"})
    fresh.add_op("sort", "w", {"by": [{"col": 3, "asc": False}]})
    pd.testing.assert_frame_equal(s["w"], fresh["w"])
    assert list(s["w"].columns[:4]) == ["g0", "g1", "g30", "g2"]
