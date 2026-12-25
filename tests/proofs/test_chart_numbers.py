"""EVERY CASE up to a size: the numbers a bar, line or pie chart draws are those of plain Python.

All tables of up to 3 rows (2 for lines, pies and groups) with blanks and repeats, and every summary. Only the lines that work out `data` are run;
that the picture shows `data` is for the ordinary tests (tests/test_charts.py and tests/full/test_charts_fuzz.py).
Only with --full: what `top` and `sort` do, the error bars, and the 3-row tables where the key b comes before a.
"""

import ast
import itertools
import statistics

import numpy as np
import pandas as pd
import pytest

from bamboosheet import charts
from bamboosheet.codegen import OpError

from small import FULL, key_number_tables, lists_of, plain

SUMMARIES = {"sum": sum, "mean": statistics.mean, "median": statistics.median, "min": min, "max": max, "count": len}


def numbers(df, **params):
    """`data` of the chart: the numbers it draws."""
    return drawn(df, **params)["data"]


def drawn(df, **params):
    """All tables that the lines before the drawing make: `data`, and `err` or `lo` and `hi` for error bars."""
    tree = ast.parse(charts.generate({"sheet": "t", **params}, {"t": df}, False)[0])
    tree.body = [n for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("data", "keep", "err", "lo", "hi")]
    ns = {"pd": pd, "np": np, "t": df.copy()}
    exec(compile(tree, "<chart>", "exec"), ns)
    return ns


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
    assert drawn > (300 if kind == "bar" else 50)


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
        nothing = 0 if how == "count" else None  # a place of only blanks, or without rows: no bar, which is not a bar of 0
        assert got == {p: pytest.approx(want[p]) if want.get(p) is not None else nothing for p in got}, cells
        assert all(p in got or v is None for p, v in want.items()), cells
        drawn += 1
    assert drawn > 400


@pytest.mark.full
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


@pytest.mark.full
@pytest.mark.parametrize("errors", ["std", "sem", "ci95", "minmax", "percent"])
def test_error_bars_are_those_of_the_rows_behind_each_bar(errors):
    """Rows of two categories in every order, with blanks. A spread needs two numbers: with one there is no error bar."""
    for cells, t in key_number_tables(4 if FULL and errors in ("std", "minmax") else 3, (None, 1.0, 4.0)):
        groups = {}
        for k, v in cells:
            if k is None:
                break  # a blank category is proved above
            groups.setdefault(k, []).extend([] if v is None else [v])
        else:
            if not any(groups.values()):
                continue
            ns = drawn(t, kind="bar", x=0, y=[1], agg="mean", errors=errors, **({"error_value": 10} if errors == "percent" else {}))
            for k, v in groups.items():
                std = statistics.stdev(v) if len(v) > 1 else None
                mean = statistics.mean(v) if v else None
                if errors == "minmax":
                    want, got = (mean - min(v), max(v) - mean) if v else (None, None), (plain(ns["lo"][k]), plain(ns["hi"][k]))
                    assert got == pytest.approx(want), cells
                    continue
                want = {"std": std, "sem": std and std / len(v) ** 0.5, "ci95": std and 1.96 * std / len(v) ** 0.5, "percent": mean and mean * 0.1}[errors]
                want = 0.0 if std == 0 and errors != "percent" else want
                assert plain(ns["err"][k]) == (pytest.approx(want) if want is not None else None), (cells, k)


@pytest.mark.parametrize("by", ["month", "quarter", "year"])
def test_dates_by_period(by):
    """Every table of up to 2 rows of dates around the ends of periods: each row is counted in the period of its date, once."""
    days = [None, "2023-12-31", "2024-01-01", "2024-03-31", "2024-04-01"]
    name = {"month": lambda d: d[:7], "quarter": lambda d: f"{d[:4]}Q{(int(d[5:7]) + 2) // 3}", "year": lambda d: d[:4]}[by]
    for cells in lists_of(list(itertools.product(days, (None, 1.0, 2.0))), 2, 1):
        want = {}
        for d, v in cells:
            if d is not None:
                want.setdefault(name(d), []).append(v)
        if not any(v is not None for vs in want.values() for v in vs):
            continue
        t = pd.DataFrame({"d": pd.to_datetime(pd.Series([d for d, _ in cells])), "v": pd.Series([v for _, v in cells], dtype="float64")})
        got = {str(k): plain(v) for k, v in numbers(t, kind="bar", x=0, y=[1], agg="sum", x_by=by).items()}
        assert {k: v for k, v in got.items() if v is not None} == {k: summary("sum", v) for k, v in want.items() if summary("sum", v) is not None}, (cells, got)
        assert list(got) == sorted(got) and set(want) <= set(got), cells


def test_stacked_shares():
    """Every table of 2 categories by 2 groups: each part is its share of the bar, and the parts of a bar make 100 %.
    Negative numbers are left out: what a share of them should be is not decided."""
    for values in itertools.product((None, 0.0, 1.0, 3.0), repeat=4):
        t = pd.DataFrame({"k": ["a", "a", "b", "b"], "g": ["u", "v", "u", "v"], "v": pd.Series(values, dtype="float64")})
        try:
            data = numbers(t, kind="bar", x=0, y=[2], group=1, agg="sum", stacked="percent")
        except OpError:
            assert not any(values)
            continue
        for k, parts in (("a", values[:2]), ("b", values[2:])):
            total = sum(v or 0 for v in parts)
            for g, v in zip("uv", parts):
                got = plain(data.loc[k, g]) if k in data.index and g in data.columns else None
                assert (got or 0) == (pytest.approx(100 * (v or 0) / total) if total else 0), (values, k, g, got)
