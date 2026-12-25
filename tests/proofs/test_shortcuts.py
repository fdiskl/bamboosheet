"""EVERY CASE up to a length: after steps are switched off, moved, changed or deleted, the sheets are what the script makes from nothing.

When a step in the middle changes, results of later steps are taken over from the earlier run where possible. A mistake there would show
old numbers without a word. Seven steps after the first that read each other in the ways there are (same column, another column, all rows, another
sheet, nothing in common, a total that a later sort and edit change), and pairs of changes to them, one after the other: every single
change, and every second change after a first one to step 1 or 5. With --full every pair.

The formulas of two functions use the column x as second input; with --full x and n.
"""

import itertools

import numpy as np
import pandas as pd
import pytest

from bamboosheet import live, reuse, same
from bamboosheet.codegen import OpError
from bamboosheet.session import Session

from small import FULL

START = """t = pd.DataFrame({"n": [3.0, None, 2.0, 5.0], "k": ["a", "b", None, "a"], "m": [1, 2, 3, 4]})
ref = pd.DataFrame({"k": ["a", "b"], "price": [10.0, 20.0]})"""
STEPS = [
    ("add_column", "t", {"name": "double", "formula": "=n * 2"}),
    ("add_column", "t", {"name": "apart", "formula": "=m + 1"}),
    ("add_column", "t", {"name": "price", "formula": "=XLOOKUP(k, ref[k], ref[price], 0)"}),
    ("add_column", "t", {"name": "run", "formula": "=CUMSUM(n)"}),
    ("sort", "t", {"by": [{"col": 0, "asc": False}]}),
    ("set_cells", "ref", {"row": 0, "col": 1, "values": [["99"]]}),
    ("set_cells", "t", {"row": 1, "col": 0, "values": [["8"]]}),
]
OTHER = [{"name": "double", "formula": "=n * 3"}, {"name": "apart", "formula": "=m - 1"}, {"name": "price", "formula": "=XLOOKUP(k, ref[k], ref[price], 7)"},
         {"name": "run", "formula": "=n / SUM(n)"}, {"by": [{"col": 2, "asc": False}]}, {"row": 1, "col": 1, "values": [["5"]]}, {"row": 0, "col": 0, "values": [["4"]]}]


def changes():
    """(method, number of the step, the rest of its arguments)."""
    for i in range(1, len(STEPS) + 1):
        yield "step_off", i, True
        yield "step_off", i, False
        yield "delete_step", i
        yield "update_step", i, OTHER[i - 1]
        for to in {1, i - 1, i + 1, len(STEPS)} - {0, i, len(STEPS) + 1}:
            yield "step_move", i, to


def sheets(ns):
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")}


def check(s, done):
    ns = {}
    exec(s.script(), ns)
    want, got = sheets(ns), {x["name"]: s[x["name"]] for x in s.state()["sheets"]}
    assert want.keys() == got.keys(), done
    for name, df in want.items():
        pd.testing.assert_frame_equal(got[name], df, check_exact=True, obj=f"{done} {name}")


# The ordinary run starts with every change to two of the steps, --full with all. "Switch on step 1" changes nothing, so with it first
# every single change to every step is checked; the same start for step 5 would be that again.
FIRST = [c if c[1] in (1, 5) and c != ("step_off", 5, False) else pytest.param(c, marks=pytest.mark.full) for c in changes()]


@pytest.mark.parametrize("first", FIRST, ids=lambda c: f"{c[0]} {c[1]} {c[2] if len(c) > 2 and not isinstance(c[2], dict) else ''}".strip())
def test_every_two_changes(first, tmp_path, monkeypatch):
    """The first change is made once; each second one is made, checked and undone. Two pairs that leave the same steps (one is switched
    off, or deleted) are then run once, by the same shortcut. With --full the sheet is built from nothing for every pair."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    taken, again = [], reuse.again
    monkeypatch.setattr(reuse, "again", lambda *a: count(taken, again(*a)))

    def start():
        same.clear()  # nothing is remembered from other sheets (clearing it later would switch the shortcuts off)
        s = Session(autosave=False)
        s.add_code(START)
        for step in STEPS:
            s.add_op(*step)
        change(s, first)
        return s

    s = start()
    check(s, first)
    ids, was = [x["id"] for x in s.state()["steps"]], s.script()
    for second in changes():
        if second[0] == "step_off" and not second[2] and first[:2] != ("step_off", second[1]):
            continue  # it is on already
        if FULL:
            s = start()
        if change(s, second):
            check(s, (first, second))
            if not FULL:
                s.undo()
        if not FULL:
            assert ([x["id"] for x in s.state()["steps"]], s.script()) == (ids, was), (first, second)
    if not FULL:
        check(s, first)
    assert sum(taken) > 20, sum(taken)  # the shortcuts were taken


def change(s, what):
    """Makes the change; False when it was refused or there was nothing to change."""
    (method, i, *rest), ids, at = what, [x["id"] for x in s.state()["steps"]], (s._pos, len(s._hist))
    if i >= len(ids):
        return False
    try:
        getattr(s, method)(ids[i], *rest)
    except OpError:
        return False
    return (s._pos, len(s._hist)) != at


def count(taken, got):
    taken.append(got is not None)
    return got


VALUES = {"x": [0.0, -0.0, 1.0, -2.5, 1e17, np.inf, np.nan], "n": [0, 1, -5, 2**53 + 1], "t": ["a", " A  b ", "", None], "b": [True, False]}
TYPES = {"x": "float64", "n": "int64", "t": "str", "b": "bool"}
NUMBER = ["{0}+{1}", "{0}-{1}", "{0}*{1}", "{0}/{1}", "-{0}", "ABS({0})", "SQRT({0})", "ROUND({0}, 1)", "IFERROR({0}, 0)", "IF({0}>1, {1}, 0)", "MAX({0}, {1})", "LEN({2})", "N(b)", "PREV({0})", "NEXT({0})", "SUM({0})", "{0}%3"]
OUTSIDE = ["{n}", "{n}>x", "({n})*2", "ROUND({n}, 1)", "IF({n}=1, t, \"z\")", "IF(ISBLANK({n}), 1, x)", "IFERROR({n}, 0)", "t&({n})", 'TEXT({n}, "0.00")', "IF(b, {n}, n)", "AND({n}>0, b)"]
TEXT = ["UPPER(t)", "TRIM(t)", "LEFT(t, 1)", "t&t", 'IF(t="a", t, "z")', 'CONTAINS(t, "a")', "ISBLANK(t)", "NOT(b)", 'IF(b, UPPER(t), "")', "LEN(TRIM(t))"]


def formulas():
    inner = {f.format(a, b, "t") for f in NUMBER for a, b in itertools.product("xn", "xn" if FULL else "x")}
    return [*TEXT, *sorted(o.format(n=n) for o in OUTSIDE for n in inner)]


@pytest.mark.parametrize("part", range(8))
def test_a_formula_worked_out_for_the_changed_rows_only(part, monkeypatch):
    """After an edit of a long column only the changed rows are worked out. Every formula of two steps, and every value there is a rule
    for put in place of another: the whole column worked out again is the same, to the sign of zero and the type. Two steps stand for
    any depth: `_kind` judges a step by the kinds of what goes into it and by nothing else."""
    monkeypatch.setattr(live, "PART_ROWS", 0)
    monkeypatch.setattr(live, "_SLOW_TEXT", live.re.compile(""))
    old = pd.DataFrame({c: pd.Series((v * 16)[:16], dtype=TYPES[c]) for c, v in VALUES.items()})
    # tables where all other rows are alike: there the type of the column hangs on the changed row
    alike = [pd.DataFrame({"x": [x] * 16, "n": [1] * 16, "t": pd.Series([t] * 16, dtype="str"), "b": [b] * 16}) for x, t, b in [(1.0, "a", True), (np.nan, None, False)]]
    taken = 0
    with np.errstate(all="ignore"):
        for text, table in itertools.product(formulas()[part::8], [old, *alike]):
            table = table.copy()
            try:
                expr, reads, _ = live._translated({"d": table}, "d", "=" + text)
                table["f"] = live._value({"d": table}, "d", expr)[0]
            except OpError:
                continue
            for c in sorted({c for _, c in reads}):
                for v in VALUES[c]:
                    new = table.copy(deep=False)
                    new[c] = pd.Series([v, VALUES[c][0], *table[c].tolist()[2:]], dtype=TYPES[c])  # two rows: one may be like it was but for its sign
                    got = live._in_part(table, new, "d", "f", expr, reads)
                    if got is None:
                        continue  # not sure: the whole column is worked out
                    taken += 1
                    want = live._value({"d": new}, "d", expr)[0]
                    pd.testing.assert_series_equal(got, want, check_exact=True, check_names=False, obj=f"{text} {c}={v}")
                    if got.dtype == "float64":
                        assert (np.signbit(got) == np.signbit(want))[got.notna()].all(), (text, c, v)
    assert taken > 100
