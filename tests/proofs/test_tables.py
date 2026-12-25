"""EVERY CASE up to a size: join, group, pivot, filter, sort and remove duplicates give what their definition says.

These run in pandas, which cannot be proved from here. Instead of a few examples these are all tables up to 3 to 5 rows made of
a blank and two values: every way in which keys can be missing, repeated, alone on one side or out of order is among them. The
expected answers are the definitions themselves, written in plain Python. Of the 3-row tables with a key and a number, those where
the key b comes before a are run only with --full (small.named_first).
"""

import itertools
from collections import Counter

import pandas as pd
import pytest

from small import KEYS, key_number_tables, lists_of, rows, run


def keyed(keys, name, first):
    return pd.DataFrame({"k": pd.Series(keys, dtype="str"), name: pd.Series(range(first, first + len(keys)), dtype="int64")})


@pytest.mark.parametrize("how", ["inner", "left", "right", "outer"])
def test_join(how):
    """Every row meets every row with the same key; a blank key meets nothing; rows without a partner stay or go by the kind of join."""
    for left in lists_of(KEYS, 3):
        for right in lists_of(KEYS, 3):
            if left and right and [k for k in (*left, *right) if k][:1] == ["b"]:
                continue  # the same tables with a and b swapped
            lt, rt = keyed(left, "x", 1), keyed(right, "y", 11)
            pairs = [(k, x, y) for k, x in rows(lt) for q, y in rows(rt) if k is not None and k == q]
            alone_l = [(k, x, None) for k, x in rows(lt) if not any(x == p[1] for p in pairs)]
            alone_r = [(k, None, y) for k, y in rows(rt) if not any(y == p[2] for p in pairs)]
            want = pairs + (alone_l if how in ("left", "outer") else []) + (alone_r if how in ("right", "outer") else [])
            got = run("join", dict(other="r", left_on=[0], right_on=[0], how=how), t=lt, r=rt)
            assert list(got.columns) == ["k", "x", "y"] and Counter(rows(got)) == Counter(want), (left, right)


SUMMARY = {
    "sum": lambda v: sum(v), "count": len, "nunique": lambda v: len(set(v)), "mean": lambda v: sum(v) / len(v) if v else None,
    "min": lambda v: min(v, default=None), "max": lambda v: max(v, default=None),
    "first": lambda v: v[0] if v else None, "last": lambda v: v[-1] if v else None,
}


def test_group():
    """One row for every key there is, blank too, with the summary of the values of its rows."""
    aggs = [{"col": 1, "fn": fn} for fn in SUMMARY]
    for cells, t in key_number_tables(3):
        want = {(k, *(f([v for q, v in cells if q == k and v is not None]) for f in SUMMARY.values())) for k, _ in cells}
        got = rows(run("group", dict(keys=[0], aggs=aggs), t=t))
        assert len(got) == len(want) and set(got) == want, cells


@pytest.mark.parametrize("fn", ["sum", "count", "mean"])
def test_pivot(fn):
    """Each cell is the summary of the rows with that key on the left and that key above."""
    f = SUMMARY[fn]
    for cells in lists_of(list(itertools.product(KEYS, KEYS, (1.0, 2.0))), 2):
        if not cells:
            continue
        t = pd.DataFrame(cells, columns=["r", "c", "v"]).astype({"r": "str", "c": "str"})
        got = run("pivot", dict(rows=[0], columns=[1], value=2, fn=fn), t=t)
        across = {c for _, c, _ in cells}
        assert set(got.columns[1:]) == {c or "(blank)" for c in across}
        assert Counter(None if pd.isna(r) else r for r in got["r"]) == Counter({r for r, _, _ in cells})
        for _, line in got.iterrows():
            r = None if pd.isna(line["r"]) else line["r"]
            for c in across:
                v = [x for a, b, x in cells if (a, b) == (r, c)]
                value = line[c or "(blank)"]
                want = f(v) if v else (0 if fn == "count" else None)
                assert (value in (0, None) or pd.isna(value)) if not v and fn == "sum" else (None if pd.isna(value) else value) == want, (cells, fn)


TESTS = {
    "eq": lambda v: v == 2, "ne": lambda v: v != 2, "gt": lambda v: v is not None and v > 2, "ge": lambda v: v is not None and v >= 2,
    "lt": lambda v: v is not None and v < 2, "le": lambda v: v is not None and v <= 2, "blank": lambda v: v is None, "not_blank": lambda v: v is not None,
}


@pytest.mark.parametrize("dtype", ["float64", "Int64"])
def test_filter(dtype):
    """Exactly the rows that pass are kept, once and in their order, so a filter and its opposite together have every row."""
    for column in lists_of((None, 1, 2, 3), 3):
        t = pd.DataFrame({"v": pd.array(column, dtype=dtype), "n": range(len(column))})
        for op, keep in TESTS.items():
            got = run("filter", dict(conditions=[{"col": 0, "op": op, "value": "2"}]), t=t)
            assert got["n"].tolist() == [i for i, v in enumerate(column) if keep(v)], (op, column)


@pytest.mark.parametrize("asc", [True, False])
@pytest.mark.parametrize("values,dtype", [((None, 1, 2, 3), "float64"), ((None, "a", "B", "b"), "str")], ids=["numbers", "text"])
def test_sort(values, dtype, asc):
    """No row is lost or doubled, the order is right, equal rows keep theirs, blanks are last, capitals do not count."""
    order = lambda v: v.lower() if isinstance(v, str) else v  # noqa: E731
    for column in lists_of(values, 5 if dtype == "float64" else 4):
        t = pd.DataFrame({"v": pd.Series(column, dtype=dtype), "n": range(len(column))})
        filled = [i for i, v in enumerate(column) if v is not None]
        want = sorted(filled, key=lambda i: order(column[i]), reverse=not asc) + [i for i, v in enumerate(column) if v is None]
        assert run("sort", dict(by=[{"col": 0, "asc": asc}]), t=t)["n"].tolist() == want, column


def test_remove_duplicates():
    """The first row of every value stays, a blank being a value like the others."""
    for column in lists_of(KEYS, 5):
        t = pd.DataFrame({"v": pd.Series(column, dtype="str"), "n": range(len(column))})
        assert run("drop_duplicates", dict(cols=[0]), t=t)["n"].tolist() == [i for i, v in enumerate(column) if v not in column[:i]], column
