"""EVERY CASE up to a size: the numbers a bar, line or pie chart draws are those of plain Python.

All tables of up to 3 rows (2 for lines, pies and groups) with blanks and repeats, and every summary. Only the lines that work out `data` are run;
that the picture shows `data` is for the ordinary tests (tests/test_charts.py and tests/full/test_charts_fuzz.py).
"""

import ast
import itertools
import statistics

import numpy as np
import pandas as pd
import pytest

from bamboosheet import charts
from bamboosheet.codegen import OpError

from small import key_number_tables, lists_of, plain

SUMMARIES = {"sum": sum, "mean": statistics.mean, "median": statistics.median, "min": min, "max": max, "count": len}


def numbers(df, **params):
    """`data` of the chart: the numbers it draws."""
    tree = ast.parse(charts.generate({"sheet": "t", **params}, {"t": df}, False)[0])
    tree.body = [n for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("data", "keep")]
    ns = {"pd": pd, "np": np, "t": df.copy()}
    exec(compile(tree, "<chart>", "exec"), ns)
    return ns["data"]


def summary(how, values):
    values = [v for v in values if v is not None]
    return SUMMARIES[how](values) if values or how == "count" else None


@pytest.mark.parametrize("kind", ["bar", "line", "pie"])
@pytest.mark.parametrize("how", SUMMARIES)
def test_one_number_per_category(kind, how):
    drawn = 0
    for cells, t in key_number_tables(3 if kind == "bar" else 2):
        want = {}
        for k, v in cells:
            want.setdefault(k, []).append(v)
        want = {("(blank)" if k is None else k): summary(how, v) for k, v in want.items() if k is not None or kind != "line"}
        if kind == "pie":
            want = {k: v for k, v in want.items() if v is not None}  # nothing to cut a slice from
        try:
            data = numbers(t, kind=kind, x=0, y=[1], agg=how)
        except OpError:
            continue
        got = {k: plain(v) for k, v in data.items()}
        assert got == pytest.approx(want), cells
        assert list(got) == list(want), cells  # in the order of the sheet
        drawn += 1
    assert drawn > (600 if kind == "bar" else 50)


@pytest.mark.parametrize("how", SUMMARIES)
def test_one_number_per_category_and_group(how):
    drawn = 0
    for cells in lists_of(list(itertools.product((None, "a", "b"), (None, "u", "v"), (None, 1.0, 2.0))), 2, 1):
        t = pd.DataFrame({"k": pd.Series([c[0] for c in cells], dtype="str"), "g": pd.Series([c[1] for c in cells], dtype="str"), "v": pd.Series([c[2] for c in cells], dtype="float64")})
        want = {}
        for k, g, v in cells:
            if g is not None:
                want.setdefault(("(blank)" if k is None else k, g), []).append(v)
        want = {place: summary(how, v) for place, v in want.items()}
        try:
            data = numbers(t, kind="bar", x=0, y=[2], group=1, agg=how)
        except OpError:
            continue
        got = {(k, g): plain(data.loc[k, g]) for k in data.index for g in data.columns}
        assert {p: v for p, v in got.items() if v} == pytest.approx({p: v for p, v in want.items() if v}), cells
        drawn += 1
    assert drawn > 400


@pytest.mark.parametrize("sort", [None, "value_desc", "value_asc", "label"])
@pytest.mark.parametrize("top", [None, 1, 2])
def test_top_and_sort_only_choose_and_order_the_bars(sort, top):
    """The bars kept are the largest, their numbers are those without `top`, and they stand in the order asked for."""
    orders = [k for n in (1, 2, 3) for k in itertools.permutations(("b", "a", None), n)]  # each category once: repeats are summed as proved above
    for cells in [list(zip(k, v)) for k in orders for v in itertools.product((None, -1.0, 2.0), repeat=len(k))]:
        t = pd.DataFrame({"k": pd.Series([k for k, _ in cells], dtype="str"), "v": pd.Series([v for _, v in cells], dtype="float64")})
        if not any(k and v is not None for k, v in cells):
            continue  # refused: nothing to draw
        every = {k: plain(v) for k, v in numbers(t, kind="bar", x=0, y=[1], agg="sum").items()}
        got = {k: plain(v) for k, v in numbers(t, kind="bar", x=0, y=[1], agg="sum", **({"sort": sort} if sort else {}), **({"top": top} if top else {})).items()}
        assert all(got[k] == every[k] for k in got), (cells, got)
        there = [v for v in got.values() if v is not None]
        if top:
            assert there == sorted(there, reverse=True) or sort in ("value_asc", "label")
            assert sorted(there, reverse=True) == sorted((v for v in every.values() if v is not None), reverse=True)[:top], (cells, got)
        else:
            assert got.keys() == every.keys()
        if sort == "label":
            assert list(got) == sorted(got), cells
        elif sort:
            assert there == sorted(there, reverse=sort == "value_desc"), (cells, got)
