"""EVERY CASE up to a size: lookups and conditional totals give what their definition says.

All tables of up to 4 rows whose keys are a blank, 1, 2 or 3: in every order, with every repeat. Each is asked for a value
below, on, between and above its keys, and for a blank.
"""

import itertools

import numpy as np
import pandas as pd
import pytest

from bamboosheet import formula, ops

ASKED = (None, 0, 1, 1.5, 2, 2.5, 3, 4)
KINDS = {
    "numbers": lambda v: np.array(v, dtype="float64"),
    "text": lambda v: pd.array([None if x is None else f"k{x}" for x in v], dtype="str"),  # in the same order as the numbers
    "dates": lambda v: pd.to_datetime([None if x is None else pd.Timestamp(2024, 1, 1) + pd.Timedelta(days=x) for x in v]),
}
KIND = pytest.mark.parametrize("kind", KINDS)


def sheets(kind):
    """What is asked for (with row labels that are not row numbers) and every table to look it up in."""
    ask = pd.DataFrame({"x": KINDS[kind](ASKED)}, index=list("hgfedcba"))
    for n in range(1, 5 if kind == "numbers" else 4):
        for keys in itertools.product((None, 1, 2, 3), repeat=n):
            if any(keys) or kind == "numbers":  # a column with nothing in it has no kind
                yield ask, keys, pd.DataFrame({"k": KINDS[kind](keys), "v": [10.0 * (i + 1) for i in range(n)]})


def found(x, keys, mode):
    """The value beside the first key that is x, or else beside the nearest one below (-1) or above (1)."""
    if x is None:
        return None
    fits = [k for k in keys if k is not None and (k == x or (mode < 0 and k < x) or (mode > 0 and k > x))]
    return 10.0 * (keys.index(max(fits) if mode < 0 else min(fits)) + 1) if fits else None


def calc(text, ask, t):
    out = eval(formula.translate(text, ask, "s", {"t": t}), {"pd": pd, "np": np, "s": ask, "t": t})
    assert out.index.equals(ask.index), text
    return [None if pd.isna(v) else v for v in out]


@KIND
@pytest.mark.parametrize("mode", [0, -1, 1])
def test_xlookup(mode, kind):
    for ask, keys, t in sheets(kind):
        want = [found(x, keys, mode) for x in ASKED]
        assert calc(f'=XLOOKUP(x, t[k], t[v], "", {mode})', ask, t) == want, keys
        got = calc(f"=XLOOKUP(x, t[k], t[v], -9, {mode})", ask, t)
        assert got[1:] == [-9 if v is None else v for v in want[1:]] and got[0] in (None, -9), keys


@KIND
def test_vlookup_and_index_match_are_the_same_lookup(kind):
    for ask, keys, t in sheets(kind):
        exact = [found(x, keys, 0) for x in ASKED]
        assert calc("=VLOOKUP(x, t, 2, FALSE)", ask, t) == exact, keys
        assert calc("=INDEX(t[v], MATCH(x, t[k], 0))", ask, t) == exact, keys
        assert calc("=VLOOKUP(x, t, 2, TRUE)", ask, t) == [found(x, keys, -1) for x in ASKED], keys


@KIND
@pytest.mark.parametrize("match,mode", [("exact", 0), ("next_smaller", -1), ("next_larger", 1)])
def test_the_lookup_window(match, mode, kind):
    for ask, keys, t in sheets(kind):
        g = ops.build("lookup", "s", {"key": 0, "other": "t", "other_key": 0, "cols": [1], "match": match}, {"s": ask, "t": t})
        ns = {"pd": pd, "np": np, "s": ask.copy(), "t": t.copy()}
        exec(g.code, ns)
        assert [None if pd.isna(v) else v for v in ns["s"]["v"]] == [found(x, keys, mode) for x in ASKED], keys
        assert ns["s"].index.equals(ask.index)


SUMMARY = {"SUMIFS": sum, "COUNTIFS": len, "AVERAGEIFS": lambda v: sum(v) / len(v) if v else None,
           "MINIFS": lambda v: min(v, default=None), "MAXIFS": lambda v: max(v, default=None)}
CONDITIONS = {'"a"': lambda k, own: k == "a", '"<>a"': lambda k, own: k != "a", "k": lambda k, own: k is not None and k == own}


@pytest.mark.parametrize("fn", SUMMARY)
def test_totals_with_a_condition(fn):
    """Every table of up to 3 rows: the summary of the rows that fit, and nothing of the others."""
    f = SUMMARY[fn]
    for n in range(1, 4):
        for cells in itertools.product(itertools.product((None, "a", "b"), (1.0, 2.0)), repeat=n):
            t = pd.DataFrame({"k": pd.Series([k for k, _ in cells], dtype="str"), "v": [v for _, v in cells]})
            for text, fits in CONDITIONS.items():
                if text == "k" and any(k is None for k, _ in cells):
                    continue  # a blank as the condition is a question of its own
                out = eval(formula.translate(f"={fn}({'' if fn == 'COUNTIFS' else 'v, '}k, {text})", t, "t"), {"pd": pd, "np": np, "t": t})
                got = out.tolist() if np.ndim(out) else [out] * n
                want = [f([v for k, v in cells if fits(k, own)]) for own, _ in cells]
                got = [None if pd.isna(v) else v for v in got]
                assert got == want or (fn in ("MINIFS", "MAXIFS") and {*got, *want} <= {None, 0}), (text, cells)
