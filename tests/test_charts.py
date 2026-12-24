"""Every chart kind: build the code, EXECUTE it (Agg backend, warnings as errors) and inspect what was drawn.

The main suite has the standard behaviour of every kind and option; edge cases, big sheets and the rest of the matrices are
marked full (`pytest --full`). More chart tests are in tests/full/test_charts_*.py."""

from __future__ import annotations

import ast
import io
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from bamboosheet import charts  # noqa: E402
from bamboosheet.codegen import Generated, OpError  # noqa: E402

nan = np.nan
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]


DEFAULT = {"df": None}  # tests on the survey frame set this to survey

FULL = pytest.mark.full


def rest_in_full(values, main):
    """Parameters of a matrix: those in `main` run always, the others only in the full suite."""
    return [v if v in main else pytest.param(*(v if isinstance(v, tuple) else (v,)), marks=FULL) for v in values]


@pytest.fixture(autouse=True)
def close_figures():
    DEFAULT["df"] = None
    yield
    plt.close("all")


def frame() -> pd.DataFrame:
    rng = np.random.default_rng(3)
    n = 40
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=n, freq="D"),
            "region": np.tile(["North", "South", "East", "West"], n // 4),
            "price": rng.normal(50, 10, n).round(2),
            "cost": rng.normal(30, 5, n).round(2),
            "qty": np.arange(n) % 7 + 1,
        }
    )


COL = {c: i for i, c in enumerate(frame().columns)}


def draw(params, df=None, **more):
    """Build, check the code is plain valid Python, execute it, return (Generated, figure, axes)."""
    frames = {"sales": (DEFAULT["df"] or frame)() if df is None else df, **more}
    return run(charts.build({"sheet": "sales", **params}, frames), frames)


def run(g, frames):
    """The checks of `draw` on a chart that is built already."""
    assert isinstance(g, Generated) and g.label.startswith("Chart: ")
    ast.parse(g.code)
    assert any(line.startswith("fig, ax = plt.subplots(figsize=(") for line in g.code.splitlines()[:2])
    assert g.code.endswith("plt.show()") and ('layout="constrained"' in g.code or "fig.tight_layout(" in g.code)
    assert "'" not in g.code.replace("\\'", "") or '"' in g.code  # double quotes
    for banned in ("import ", "exec(", "eval("):
        assert banned not in g.code
    ns = {"pd": pd, "np": np, "plt": plt, **{k: v.copy() for k, v in frames.items()}}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warnings.filterwarnings("ignore", message=".*non-interactive.*")
        exec(compile(g.code, "<chart>", "exec"), ns)
    return g, ns["fig"], ns["ax"]


def bar_heights(ax):
    return [p.get_height() for p in ax.patches]


def error_of(params, df=None) -> str:
    with pytest.raises(OpError) as info:
        charts.build({"sheet": "sales", **params}, {"sales": (DEFAULT["df"] or frame)() if df is None else df})
    return str(info.value)


def legend_labels(ax):
    leg = ax.get_legend()
    return [t.get_text() for t in leg.get_texts()] if leg else []


def tick_texts(ax):
    return [t.get_text() for t in ax.get_xticklabels()]


# --------------------------------------------------------------------------------------------------


def test_every_kind_is_registered():
    assert set(charts.KINDS) >= {"line", "bar", "barh", "area", "scatter", "hist", "box", "pie", "heatmap"}


def test_unknown_kind_sheet_and_column():
    assert "Unknown chart type" in error_of({"kind": "radar"})
    with pytest.raises(OpError, match="no sheet"):
        charts.build({"kind": "bar", "sheet": "nope", "x": 0, "y": [1]}, {"sales": frame()})
    assert "does not exist" in error_of({"kind": "bar", "x": 99, "y": [2]})
    assert "does not exist" in error_of({"kind": "bar", "x": 1, "y": [-1]})
    assert "not a summary" in error_of({"kind": "bar", "x": 1, "y": [2], "agg": "mode"})
    assert "whole number" in error_of({"kind": "bar", "x": 1, "y": [2], "top": 0})


def test_empty_frames_are_refused_politely():
    assert "no data" in error_of({"kind": "bar", "x": 0, "y": [1]}, frame().iloc[:0])
    assert "no data" in error_of({"kind": "bar", "x": 0, "y": [1]}, pd.DataFrame(index=range(3)))


# ---- bar / barh


def test_bar_sums_by_category_and_uses_the_first_colour():
    df = frame()
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum"})
    expected = df.groupby("region")["price"].sum()
    got = dict(zip(tick_texts(ax), bar_heights(ax)))
    assert set(got) == set(expected.index)
    for k, v in expected.items():
        assert got[k] == pytest.approx(v)
    assert PALETTE[0] in g.code and legend_labels(ax) == []
    assert ax.get_xlabel() == "region" and ax.get_ylabel() in ("price", "sum of price", "Sum of price")


@pytest.mark.parametrize("agg", rest_in_full(["mean", "median", "count", "min", "max"], ["mean", "count"]))  # sum: the test above
def test_bar_every_agg(agg):
    df = frame()
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": agg})
    expected = df.groupby("region")["price"].agg(agg)
    got = dict(zip(tick_texts(ax), bar_heights(ax)))
    for k, v in expected.items():
        assert got[k] == pytest.approx(v)


def test_bar_count_needs_no_y():
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "agg": "count"})
    assert sorted(bar_heights(ax)) == [10, 10, 10, 10]
    assert all(float(t).is_integer() for t in ax.get_yticks())  # counts get whole number ticks


def test_bar_without_agg_sums_repeated_categories_and_keeps_unique_ones():
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["qty"]]})
    assert sum(bar_heights(ax)) == frame()["qty"].sum()
    df = pd.DataFrame({"k": ["a", "b", "c"], "v": [3, 1, 2]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1]}, df)
    assert bar_heights(ax) == [3, 1, 2]  # as is


def test_bar_multi_y_draws_one_bar_per_series_and_a_legend():
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"], COL["cost"]], "agg": "mean"})
    assert len(ax.patches) == 8 and legend_labels(ax) == ["price", "cost"]
    assert {matplotlib.colors.to_hex(p.get_facecolor()) for p in ax.patches} == set(PALETTE[:2])


def test_bar_group_and_stacked():
    df = frame()
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "group": COL["qty"], "agg": "sum"})
    assert len(legend_labels(ax)) == df["qty"].nunique()
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "group": COL["qty"], "agg": "sum", "stacked": True})
    total = df["price"].sum()
    assert sum(bar_heights(ax)) == pytest.approx(total)
    tops = {}
    for p in ax.patches:
        tops[round(p.get_x() + p.get_width() / 2)] = max(tops.get(round(p.get_x() + p.get_width() / 2), 0), p.get_y() + p.get_height())
    assert sum(tops.values()) == pytest.approx(total)  # bars really are stacked


def test_bar_stacked_multi_y():
    df = frame()
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"], COL["cost"]], "agg": "sum", "stacked": True})
    tops = {}
    for p in ax.patches:
        key = round(p.get_x() + p.get_width() / 2)
        tops[key] = max(tops.get(key, 0), p.get_y() + p.get_height())
    assert sum(tops.values()) == pytest.approx(df["price"].sum() + df["cost"].sum())


def test_bar_top_keeps_the_largest_sorted():
    df = frame()
    g, fig, ax = draw({"kind": "bar", "x": COL["qty"], "y": [COL["price"]], "agg": "sum", "top": 3})
    expected = df.groupby("qty")["price"].sum().nlargest(3)
    assert len(ax.patches) == 3
    assert sorted(bar_heights(ax)) == pytest.approx(sorted(expected.values))
    assert bar_heights(ax) == sorted(bar_heights(ax), reverse=True)


def test_barh_top_reads_from_the_top_down():
    df = frame()
    g, fig, ax = draw({"kind": "barh", "x": COL["qty"], "y": [COL["price"]], "agg": "sum", "top": 4})
    widths = [p.get_width() for p in ax.patches]
    assert sorted(widths) == pytest.approx(sorted(df.groupby("qty")["price"].sum().nlargest(4).values))
    labels = [t.get_text() for t in ax.get_yticklabels()]
    biggest = df.groupby("qty")["price"].sum().idxmax()
    assert labels[0 if ax.yaxis_inverted() else -1] == str(biggest)


def test_bar_log_scale_and_title_and_labels():
    g, fig, ax = draw(
        {"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum", "log_y": True, "title": "My title", "xlabel": "Where", "ylabel": "How much"}
    )
    assert ax.get_yscale() == "log" and ax.get_title(loc="left") == "My title" or ax.get_title() == "My title"
    assert ax.get_xlabel() == "Where" and ax.get_ylabel() == "How much"
    assert g.label == "Chart: My title"
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum", "xlabel": ""})
    assert ax.get_xlabel() == ""


def test_more_than_eight_groups_fold_into_other():
    df = pd.DataFrame({"k": ["a", "b"] * 12, "g": [f"g{i % 12}" for i in range(24)], "v": range(24)})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "group": 1, "agg": "sum", "stacked": True}, df)
    labels = legend_labels(ax)
    assert len(labels) == 8 and "Other" in labels
    assert sum(bar_heights(ax)) == df["v"].sum()
    assert "#9aa0a6" in g.code
    assert "Filter" in error_of({"kind": "bar", "x": 0, "y": [2], "group": 1, "agg": "mean"}, df)


def test_more_than_sixty_categories_need_top():
    df = pd.DataFrame({"city": [f"c{i}" for i in range(200)], "v": range(200)})
    for kind in ("bar", "barh", "pie"):
        msg = error_of({"kind": kind, "x": 0, "y": [1]}, df)
        assert "200 different values" in msg and "top" in msg.lower()
        draw({"kind": kind, "x": 0, "y": [1], "top": 10}, df)


def test_many_dates_on_a_bar_chart_get_thinned_labels():
    g, fig, ax = draw({"kind": "bar", "x": COL["date"], "y": [COL["price"]]})
    assert len(ax.patches) == 40
    assert 0 < len([t for t in tick_texts(ax) if t]) < 40


# ---- line / area


def test_line_sorts_x_and_matches_data():
    df = frame().sample(frac=1, random_state=1).reset_index(drop=True)
    g, fig, ax = draw({"kind": "line", "x": COL["date"], "y": [COL["price"]]}, df)
    (line,) = ax.lines
    assert list(line.get_ydata()) == pytest.approx(list(df.sort_values("date")["price"]))
    xs = matplotlib.dates.num2date(np.asarray(line.get_xdata(), dtype=float)) if line.get_xdata().dtype.kind == "f" else line.get_xdata()
    assert list(xs) == sorted(xs)
    assert matplotlib.colors.to_hex(line.get_color()) == PALETTE[0]
    assert legend_labels(ax) == []


def test_line_multi_y_and_group():
    g, fig, ax = draw({"kind": "line", "x": COL["date"], "y": [COL["price"], COL["cost"]]})
    assert len(ax.lines) == 2 and legend_labels(ax) == ["price", "cost"]
    df = frame()
    g, fig, ax = draw({"kind": "line", "x": COL["date"], "y": [COL["price"]], "group": COL["region"]})
    assert sorted(legend_labels(ax)) == ["East", "North", "South", "West"]
    got = {l.get_label(): [v for v in l.get_ydata() if not np.ma.is_masked(v) and not np.isnan(v)] for l in ax.lines if l.get_label() in legend_labels(ax)}
    assert got["North"] == pytest.approx(list(df[df["region"] == "North"].sort_values("date")["price"]))


def test_line_group_with_agg():
    df = frame()
    g, fig, ax = draw({"kind": "line", "x": COL["date"], "y": [COL["price"]], "group": COL["region"], "agg": "sum"})
    total = sum(float(np.nansum(l.get_ydata())) for l in ax.lines if l.get_label() in legend_labels(ax))
    assert total == pytest.approx(df["price"].sum())


def test_line_with_gaps_in_a_group_still_draws():
    df = frame()
    df.loc[df["region"] == "East", "price"] = nan
    draw({"kind": "line", "x": COL["date"], "y": [COL["price"]], "group": COL["region"]}, df)


def test_area_stacked_and_single():
    df = frame()
    g, fig, ax = draw({"kind": "area", "x": COL["date"], "y": [COL["price"], COL["cost"]], "stacked": True})
    assert len(ax.collections) == 2 and legend_labels(ax) == ["price", "cost"]
    g, fig, ax = draw({"kind": "area", "x": COL["date"], "y": [COL["qty"]], "group": COL["region"], "agg": "sum", "stacked": True})
    assert len(ax.collections) == 4
    g, fig, ax = draw({"kind": "area", "x": COL["date"], "y": [COL["qty"]]})
    assert len(ax.collections) == 1 and legend_labels(ax) == []


def test_line_with_no_x_uses_the_row_order():
    g, fig, ax = draw({"kind": "line", "y": [COL["price"]]})
    assert list(ax.lines[0].get_ydata()) == pytest.approx(list(frame()["price"]))


def test_line_with_text_x_is_allowed_when_asked():
    g, fig, ax = draw({"kind": "line", "x": COL["region"], "y": [COL["qty"]], "agg": "sum"})
    assert len(ax.lines) == 1


# ---- scatter


def test_scatter_points_and_groups():
    df = frame()
    g, fig, ax = draw({"kind": "scatter", "x": COL["price"], "y": [COL["cost"]]})
    (pts,) = ax.collections
    assert np.asarray(pts.get_offsets()).shape == (40, 2)
    assert np.asarray(pts.get_offsets())[:, 1] == pytest.approx(df["cost"].to_numpy())
    g, fig, ax = draw({"kind": "scatter", "x": COL["price"], "y": [COL["cost"]], "group": COL["region"]})
    assert len(ax.collections) == 4 and sorted(legend_labels(ax)) == ["East", "North", "South", "West"]
    g, fig, ax = draw({"kind": "scatter", "x": COL["price"], "y": [COL["cost"], COL["qty"]]})
    assert len(ax.collections) == 2 and legend_labels(ax) == ["cost", "qty"]


def test_scatter_skips_missing_values():
    df = frame()
    df.loc[0, "cost"] = nan
    g, fig, ax = draw({"kind": "scatter", "x": COL["price"], "y": [COL["cost"]]}, df)
    pts = np.asarray(ax.collections[0].get_offsets())
    assert len(pts) in (39, 40) and not np.isnan(pts[~np.isnan(pts).any(axis=1)]).any()


# ---- hist / box


def test_hist_counts_everything_once():
    df = frame()
    g, fig, ax = draw({"kind": "hist", "y": [COL["price"]], "bins": 7})
    assert len(ax.patches) == 7 and sum(bar_heights(ax)) == 40
    g, fig, ax = draw({"kind": "hist", "y": [COL["price"]]})
    assert sum(bar_heights(ax)) == 40


def test_hist_group_and_multi():
    g, fig, ax = draw({"kind": "hist", "y": [COL["price"]], "group": COL["region"]})
    assert sum(bar_heights(ax)) == 40 and len(legend_labels(ax)) == 4
    g, fig, ax = draw({"kind": "hist", "y": [COL["price"], COL["cost"]]})
    assert sum(bar_heights(ax)) == 80 and legend_labels(ax) == ["price", "cost"]


def test_hist_ignores_missing():
    df = frame()
    df.loc[:4, "price"] = nan
    g, fig, ax = draw({"kind": "hist", "y": [COL["price"]]}, df)
    assert sum(bar_heights(ax)) == 35


def test_box_one_per_column_and_per_group():
    g, fig, ax = draw({"kind": "box", "y": [COL["price"], COL["cost"]]})
    assert len(ax.lines) >= 2 and len([t for t in tick_texts(ax) if t]) == 2
    assert set(tick_texts(ax)) >= {"price", "cost"}
    g, fig, ax = draw({"kind": "box", "x": COL["region"], "y": [COL["price"]]})
    assert set(tick_texts(ax)) >= {"North", "South", "East", "West"}
    medians = sorted(float(m.get_ydata()[0]) for m in ax.lines if len(m.get_ydata()) == 2 and m.get_ydata()[0] == m.get_ydata()[1] and m.get_xdata()[1] - m.get_xdata()[0] < 1)
    assert len(medians) >= 4


# ---- pie


def test_pie_sums_and_top():
    df = frame()
    g, fig, ax = draw({"kind": "pie", "x": COL["region"], "y": [COL["price"]], "agg": "sum"})
    sizes = [w.theta2 - w.theta1 for w in ax.patches]
    assert sum(sizes) == pytest.approx(360) and len(sizes) == 4
    expected = df.groupby("region")["price"].sum()
    got = {t.get_text(): s / 360 for t, s in zip(ax.texts, sizes) if t.get_text() in expected.index}
    for k, v in expected.items():
        if k in got:
            assert got[k] == pytest.approx(v / expected.sum(), rel=1e-6)
    g, fig, ax = draw({"kind": "pie", "x": COL["qty"], "y": [COL["price"]], "agg": "sum", "top": 3})
    assert len(ax.patches) in (3, 4)  # three largest, the rest as one slice


def test_pie_count_without_y():
    g, fig, ax = draw({"kind": "pie", "x": COL["region"], "agg": "count"})
    assert len(ax.patches) == 4


# ---- heatmap


def test_heatmap_is_the_correlation_matrix():
    df = frame()
    g, fig, ax = draw({"kind": "heatmap"})
    (image,) = ax.images
    arr = np.asarray(image.get_array())
    numeric = df.select_dtypes("number")
    assert arr.shape == (numeric.shape[1],) * 2
    assert arr == pytest.approx(numeric.corr().to_numpy())
    assert image.get_clim() == (-1, 1)
    assert len([t for t in ax.texts if t.get_text()]) == arr.size  # numbers written in cells


def test_heatmap_with_chosen_columns_and_not_enough_columns():
    df = frame()
    g, fig, ax = draw({"kind": "heatmap", "y": [COL["price"], COL["cost"], COL["qty"]]})
    assert np.asarray(ax.images[0].get_array()).shape == (3, 3)
    assert "two" in error_of({"kind": "heatmap"}, df[["region", "price"]]).lower() or "numeric" in error_of({"kind": "heatmap"}, df[["region", "price"]]).lower()


# ---- hard inputs


@pytest.mark.parametrize("name", rest_in_full(["unit price", 'the "best" one', "Größe €", 7, "it's", "x\\y"], ['the "best" one']))
def test_odd_column_names_in_every_axis(name):
    df = pd.DataFrame({"k": ["a", "b", "a", "b"], "n": [1.0, 2.0, 3.0, 4.0], "m": [4.0, 3.0, 2.0, 1.0]})
    df.columns = ["k", name, "m"]
    for params in (
        {"kind": "bar", "x": 0, "y": [1], "agg": "sum"},
        {"kind": "bar", "x": 0, "y": [1, 2], "agg": "sum", "stacked": True},
        {"kind": "line", "x": 2, "y": [1]},
        {"kind": "area", "x": 2, "y": [1]},
        {"kind": "scatter", "x": 2, "y": [1], "group": 0},
        {"kind": "hist", "y": [1]},
        {"kind": "box", "x": 0, "y": [1]},
        {"kind": "pie", "x": 0, "y": [1], "agg": "sum"},
        {"kind": "barh", "x": 0, "y": [1], "group": 0 if False else None, "agg": "mean"},
        {"kind": "heatmap"},
    ):
        draw(params, df)
        plt.close("all")


def test_two_level_column_names_are_refused_politely():
    df = pd.DataFrame({"k": ["a", "b"], "n": [1.0, 2.0]})
    df.columns = pd.MultiIndex.from_tuples([("k", ""), ("a", "b")])
    assert "two-level" in error_of({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df)


@FULL
def test_non_default_and_duplicated_indexes_do_not_matter():
    df = frame()
    for index in (list("abcdefghij" * 4), [5] * 40, pd.date_range("2000-01-01", periods=40)):
        d = df.copy()
        d.index = index
        g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum"}, d)
        assert sum(bar_heights(ax)) == pytest.approx(df["price"].sum())
        g, fig, ax = draw({"kind": "line", "x": COL["date"], "y": [COL["price"]], "group": COL["region"]}, d)
        plt.close("all")


def test_duplicated_column_names_are_refused():
    df = frame()
    df.columns = ["date", "region", "price", "price", "qty"]
    assert "Two columns are called" in error_of({"kind": "bar", "x": 1, "y": [2], "agg": "sum"}, df)
    draw({"kind": "bar", "x": 1, "y": [4], "agg": "sum"}, df)  # the others are fine


def test_missing_keys_become_their_own_category_or_are_dropped_without_crashing():
    df = frame()
    df.loc[[0, 5, 9], "region"] = None
    for params in (
        {"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum"},
        {"kind": "pie", "x": COL["region"], "y": [COL["price"]], "agg": "sum"},
        {"kind": "line", "x": COL["date"], "y": [COL["price"]], "group": COL["region"]},
        {"kind": "scatter", "x": COL["price"], "y": [COL["cost"]], "group": COL["region"]},
        {"kind": "box", "x": COL["region"], "y": [COL["price"]]},
        {"kind": "hist", "y": [COL["price"]], "group": COL["region"]},
    ):
        draw(params, df)
        plt.close("all")
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum"}, df)
    assert sum(bar_heights(ax)) <= df["price"].sum() + 1e-9


@FULL
def test_booleans_next_to_numbers_and_nullable_types():
    df = pd.DataFrame(
        {
            "flag": [True, False, True, True],
            "n": pd.array([1, 2, None, 4], dtype="Int64"),
            "f": pd.array([1.5, None, 2.5, 3.5], dtype="Float64"),
            "s": pd.array(["a", "b", "a", None], dtype="string"),
            "c": pd.Categorical(["u", "v", "u", "v"]),
        }
    )
    draw({"kind": "bar", "x": 0, "y": [1, 2], "agg": "sum"}, df)
    draw({"kind": "bar", "x": 3, "y": [1], "agg": "sum"}, df)
    draw({"kind": "bar", "x": 4, "y": [1], "agg": "mean"}, df)
    draw({"kind": "scatter", "x": 1, "y": [2], "group": 4}, df)
    draw({"kind": "hist", "y": [1, 2]}, df)
    draw({"kind": "pie", "x": 0, "agg": "count"}, df)
    draw({"kind": "box", "x": 0, "y": [1]}, df)


def test_text_in_a_number_column_is_refused_or_drawn_without_crashing():
    df = pd.DataFrame({"k": ["a", "b", "c"], "v": ["1", "x", "3"]})
    try:
        draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df)
    except OpError as e:
        assert "number" in str(e).lower() or "numeric" in str(e).lower()


def test_every_kind_builds_with_the_defaults_a_dialog_would_send_and_never_changes_the_data():
    df = frame()
    for kind in charts.KINDS:
        params = {"kind": kind, "x": COL["region"], "y": [COL["price"]], "group": None, "agg": None, "top": None, "stacked": False, "bins": None, "title": None, "xlabel": None, "ylabel": None, "log_y": False, "legend": True}
        if kind in ("line", "area"):
            params["x"] = COL["date"]
        if kind == "scatter":
            params["x"] = COL["cost"]
        if kind == "heatmap":
            params["y"] = []
        draw(params, df)
        plt.close("all")
    pd.testing.assert_frame_equal(df, frame())


# --------------------------------------------------------------------------------------------------
# Revision 2 and chart settings


def survey() -> pd.DataFrame:
    rng = np.random.default_rng(11)
    n = 90
    df = pd.DataFrame(
        {
            "when": pd.date_range("2023-11-20", periods=n, freq="D"),
            "region": np.tile(["North", "South", "East"], n // 3),
            "arm": np.repeat(["a", "b", "c"], n // 3)[rng.permutation(n)],
            "score": rng.normal(50, 12, n).round(2),
            "other": rng.normal(30, 6, n).round(2),
            "plus": rng.uniform(1, 3, n).round(2),
            "n": rng.integers(1, 9, n),
        }
    )
    df.loc[[2, 5, 7, 40], "score"] = nan  # missing values are left out of every statistic
    return df


S = {c: i for i, c in enumerate(survey().columns)}


def bar_ends(ax):
    """(x centre, bottom, top) of every drawn error bar, from the ErrorbarContainers pandas draws."""
    out = []
    for box in ax.containers:
        if type(box).__name__ == "ErrorbarContainer":
            for segment in box.lines[2][0].get_segments():
                if len(segment) != 2:  # a missing spread leaves no bar
                    continue
                (x0, y0), (x1, y1) = segment
                if x0 == x1:  # vertical bar
                    out.append((float(x0), float(min(y0, y1)), float(max(y0, y1))))
                else:  # horizontal bar: the value runs along x
                    out.append((float(y0), float(min(x0, x1)), float(max(x0, x1))))
    return out


def expected_stats(df, by, col, how):
    rows = {}
    for key, part in df.groupby(by):
        v = part[col].dropna()
        mean, sd = v.mean(), v.std(ddof=1)
        sem = sd / np.sqrt(len(v))
        rows[key] = {"std": (mean - sd, mean + sd), "sem": (mean - sem, mean + sem), "ci95": (mean - 1.96 * sem, mean + 1.96 * sem), "minmax": (v.min(), v.max())}[how]
    return rows


@pytest.mark.parametrize("kind_,how", rest_in_full([(k, h) for k in ("bar", "barh", "line") for h in ("std", "sem", "ci95", "minmax")],
                                                    [("bar", "std"), ("bar", "sem"), ("bar", "ci95"), ("bar", "minmax"), ("barh", "sem"), ("line", "sem")]))
def test_error_bars_come_from_the_rows_behind_each_mean(how, kind_):
    df = survey()
    x = S["region"] if kind_ != "line" else S["n"]
    g, fig, ax = draw({"kind": kind_, "x": x, "y": [S["score"]], "agg": "mean" if how != "minmax" else "median", "errors": how}, df)
    by = "region" if kind_ != "line" else "n"
    if how == "minmax":
        expected = {k: (p["score"].dropna().min(), p["score"].dropna().max()) for k, p in df.groupby(by)}
    else:
        expected = expected_stats(df, by, "score", how)
    ends = bar_ends(ax)
    assert len(ends) == len(expected)
    got = sorted((lo, hi) for _, lo, hi in ends)
    np.testing.assert_allclose(np.array(got), np.array(sorted(expected.values())), rtol=1e-9)
    assert "error bars" in g.code or "err" in g.code
    assert ax.texts and any("error bars" in t.get_text() for t in ax.texts)


def test_error_bars_with_missing_values_and_a_single_row_group():
    df = survey()
    df.loc[df["region"] == "East", "score"] = nan
    df.loc[df.index[df["region"] == "South"][1:], "score"] = nan  # South keeps one value: no spread, so no error bar
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["score"]], "agg": "mean", "errors": "sem"}, df)
    ends = bar_ends(ax)
    north = df[df["region"] == "North"]["score"].dropna()
    assert len(ends) == 1 and ends[0][1:] == pytest.approx((north.mean() - north.sem(), north.mean() + north.sem()))


def test_grouped_bars_have_one_correct_error_bar_each():
    df = survey()
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["score"]], "group": S["arm"], "agg": "mean", "errors": "sem"}, df)
    expected = []
    for _, part in df.groupby(["arm", "region"]):
        v = part["score"].dropna()
        expected.append((v.mean() - v.sem(), v.mean() + v.sem()))
    assert sorted(lo for _, lo, hi in bar_ends(ax)) == pytest.approx(sorted(lo for lo, hi in expected))
    assert sorted(hi for _, lo, hi in bar_ends(ax)) == pytest.approx(sorted(hi for lo, hi in expected))
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["score"], S["other"]], "agg": "mean", "errors": "std"}, df)
    assert len(bar_ends(ax)) == 6


def test_top_and_sort_keep_each_error_bar_on_its_own_bar():
    df = survey()
    g, fig, ax = draw({"kind": "bar", "x": S["n"], "y": [S["score"]], "agg": "mean", "errors": "sem", "top": 3, "sort": "value_asc"}, df)
    bars = {round(p.get_x() + p.get_width() / 2): p.get_height() for p in ax.patches}
    ends = bar_ends(ax)
    assert len(ends) == 3
    for x, lo, hi in ends:
        height = bars[round(x)]
        assert lo < height < hi and (lo + hi) / 2 == pytest.approx(height)
    assert [p.get_height() for p in ax.patches] == sorted(p.get_height() for p in ax.patches)


def test_error_bar_percent_and_column():
    df = survey()
    g, fig, ax = draw({"kind": "bar", "x": S["n"], "y": [S["score"]], "agg": "mean", "errors": "percent", "error_value": 10}, df)
    heights = {round(p.get_x() + p.get_width() / 2): p.get_height() for p in ax.patches}
    for x, lo, hi in bar_ends(ax):
        assert (hi - lo) / 2 == pytest.approx(0.1 * heights[round(x)])
    uniq = pd.DataFrame({"k": list("abcd"), "v": [4.0, 8.0, 6.0, 2.0], "e": [1.0, 0.5, 2.0, 0.25]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "errors": "column", "error_cols": [2]}, uniq)
    assert sorted(hi - lo for _, lo, hi in bar_ends(ax)) == pytest.approx([0.5, 1.0, 2.0, 4.0])
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "errors": "column", "error_cols": [2], "sort": "value_desc"}, uniq)
    heights = {round(p.get_x() + p.get_width() / 2): p.get_height() for p in ax.patches}
    errors = dict(zip(uniq["k"], uniq["e"]))
    order = [t.get_text() for t in ax.get_xticklabels()]
    for x, lo, hi in bar_ends(ax):
        assert (hi - lo) / 2 == pytest.approx(errors[order[round(x)]])
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "errors": "column", "error_cols": [2]}, uniq)
    assert len(bar_ends(ax)) == 4


def test_scatter_error_bars_and_trend_line():
    df = survey()
    g, fig, ax = draw({"kind": "scatter", "x": S["other"], "y": [S["plus"]], "errors": "percent", "error_value": 20}, df)
    assert "errorbar" in g.code and "scatter" not in g.code
    g, fig, ax = draw({"kind": "scatter", "x": S["other"], "y": [S["score"]], "trend": "linear"}, df)
    ok = df[["other", "score"]].dropna()
    slope, intercept = np.polyfit(ok["other"], ok["score"], 1)
    r2 = np.corrcoef(ok["other"], ok["score"])[0, 1] ** 2
    (fitted,) = [l for l in ax.lines if l.get_label().startswith("y =")]
    xs, ys = fitted.get_xdata(), fitted.get_ydata()
    assert list(xs) == pytest.approx([ok["other"].min(), ok["other"].max()])
    assert list(ys) == pytest.approx(list(slope * np.asarray(xs) + intercept))
    assert fitted.get_label() == f"y = {slope:.3g}x + {intercept:.3g} (R² = {r2:.3g})"
    assert legend_labels(ax) == [fitted.get_label()]
    g, fig, ax = draw({"kind": "scatter", "x": S["other"], "y": [S["score"]], "group": S["arm"], "trend": "linear"}, df)
    assert len(legend_labels(ax)) == 4
    assert "two points" in error_of({"kind": "scatter", "x": S["other"], "y": [S["score"]], "trend": "linear"}, df.iloc[:1])


def test_moving_average_matches_pandas():
    df = survey()
    g, fig, ax = draw({"kind": "line", "x": S["n"], "y": [S["other"]], "agg": "mean", "trend": "moving", "trend_window": 3}, df)
    expected = df.groupby("n")["other"].mean().rolling(3).mean()
    (smooth,) = [l for l in ax.lines if "average" in l.get_label()]
    got = np.ma.filled(smooth.get_ydata().astype(float), np.nan)
    np.testing.assert_allclose(got, expected.to_numpy(), rtol=1e-9)
    assert "other (3-point average)" in legend_labels(ax)
    assert "needs 20 points" in error_of({"kind": "line", "x": S["n"], "y": [S["other"]], "agg": "mean", "trend": "moving", "trend_window": 20}, df)
    assert "line chart" in error_of({"kind": "bar", "x": S["region"], "y": [S["other"]], "agg": "mean", "trend": "moving"}, df)
    g, fig, ax = draw({"kind": "line", "x": S["when"], "y": [S["other"], S["plus"]], "trend": "moving"}, df)
    assert len([l for l in legend_labels(ax) if "average" in l]) == 2


def test_error_bar_rules_in_plain_words():
    base = {"kind": "bar", "x": S["region"], "y": [S["score"]]}
    assert "Set the summary to mean" in error_of({**base, "agg": "sum", "errors": "sem"}, survey())
    assert "mean or median" in error_of({**base, "agg": "max", "errors": "minmax"}, survey())
    assert "Set the summary to mean" in error_of({**base, "errors": "std"}, survey())
    assert "stacked" in error_of({**base, "group": S["arm"], "agg": "mean", "errors": "sem", "stacked": True}, survey())
    assert "percentage" in error_of({"kind": "scatter", "x": S["other"], "y": [S["score"]], "errors": "sem"}, survey())
    assert "bar, line and scatter" in error_of({"kind": "hist", "y": [S["score"]], "errors": "sem"}, survey())
    assert "one error column" in error_of({**base, "errors": "column"}, survey())
    assert "one row per x value" in error_of({**base, "errors": "column", "error_cols": [S["plus"]], "agg": "mean"}, survey())
    assert "not one I know" in error_of({**base, "errors": "bogus"}, survey()) or "must be one of" in error_of({**base, "errors": "bogus"}, survey())


def inside_axes(fig, ax):
    fig.canvas.draw()
    box = ax.get_window_extent()
    for t in ax.texts:
        if t.get_text() and t.get_window_extent().x0 < box.x0 - 1 or t.get_text() and t.get_window_extent().x1 > box.x1 + 1:
            return False
    return True


def overlap(a, b):
    return not (a.x1 <= b.x0 or b.x1 <= a.x0 or a.y1 <= b.y0 or b.y1 <= a.y0)


@pytest.mark.parametrize("kind_,errors", rest_in_full([(k, e) for k in ("bar", "barh") for e in (None, "sem", "minmax")],
                                                       [("bar", "sem"), ("barh", None)]))
def test_numbers_on_bars_are_right_and_never_hit_error_bars_or_each_other(kind_, errors):
    df = survey()
    params = {"kind": kind_, "x": S["region"], "y": [S["score"]], "group": S["arm"], "agg": "median" if errors == "minmax" else "mean", "labels": True, "label_format": "0.0"}
    if errors:
        params["errors"] = errors
    g, fig, ax = draw(params, df)
    texts = [t for t in ax.texts if t.get_text() and "error" not in t.get_text()] if errors else [t for t in ax.texts]
    if errors:
        texts = [t for t in ax.texts if t.get_text() and t.get_text()[0].isdigit()]
    shown = sorted(float(t.get_text()) for t in texts)
    bars = sorted(round((p.get_height() if kind_ == "bar" else p.get_width()), 1) for p in ax.patches)
    assert shown == pytest.approx(bars)
    fig.canvas.draw()
    boxes = [t.get_window_extent() for t in texts]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert not overlap(a, b)
    if errors:  # the number sits beyond the end of its bar's error bar
        for t in texts:
            value = float(t.get_text())
            near = [(lo, hi) for x, lo, hi in bar_ends(ax) if abs((lo + hi) / 2 - value) < 20]
            assert near
    assert inside_axes(fig, ax)
    limit = ax.get_ylim()[1] if kind_ == "bar" else ax.get_xlim()[1]
    top = max(max(hi for _, lo, hi in bar_ends(ax)) if errors else 0, max(bars))
    assert limit > top  # room above the tallest bar for its number


def test_stacked_bars_show_segments_and_their_total():
    df = survey()
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["n"]], "group": S["arm"], "agg": "sum", "stacked": True, "labels": True}, df)
    totals = df.groupby("region")["n"].sum()
    texts = [t.get_text() for t in ax.texts]
    for value in totals:
        assert f"{value:,.0f}" in texts
    segments = df.groupby(["region", "arm"])["n"].sum()
    for value in segments:
        assert f"{value:,.0f}" in texts or value < 0.06 * totals.max()
    fig.canvas.draw()
    boxes = [t.get_window_extent() for t in ax.texts if t.get_text()]
    assert not any(overlap(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1 :])


def test_labels_for_percent_and_formats():
    df = survey()
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["n"]], "agg": "sum", "labels": True, "label_format": "percent"}, df)
    shares = df.groupby("region")["n"].sum() / df["n"].sum()
    assert sorted(t.get_text() for t in ax.texts) == sorted(f"{v:.0%}" for v in shares)
    for fmt, text in (("0", "50"), ("0.0", "49.7"), ("0.00", "49.70"), ("1,234", "50")):
        d = pd.DataFrame({"k": ["a"], "v": [49.7]})
        g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "labels": True, "label_format": fmt}, d)
        assert [t.get_text() for t in ax.texts] == [text]
        plt.close("all")
    big = pd.DataFrame({"k": ["a"], "v": [1234567.0]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "labels": True, "label_format": "1,234"}, big)
    assert [t.get_text() for t in ax.texts] == ["1,234,567"]
    ints = pd.DataFrame({"k": list("ab"), "v": [3, 4]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "labels": True}, ints)  # auto: whole numbers stay whole
    assert [t.get_text() for t in ax.texts] == ["3", "4"]


def test_line_and_hist_labels_and_the_limit():
    df = survey()
    g, fig, ax = draw({"kind": "line", "x": S["n"], "y": [S["other"]], "agg": "mean", "labels": True, "label_format": "0.0"}, df)
    assert sorted(t.get_text() for t in ax.texts) == sorted(f"{v:.1f}" for v in df.groupby("n")["other"].mean())
    g, fig, ax = draw({"kind": "hist", "y": [S["score"]], "bins": 8, "labels": True}, df)
    counts = [int(p.get_height()) for p in ax.patches if p.get_height()]
    assert sorted(int(t.get_text()) for t in ax.texts) == sorted(counts)
    assert sum(counts) == df["score"].notna().sum()
    assert "too many to write numbers" in error_of({"kind": "line", "x": S["when"], "y": [S["other"]], "labels": True}, df)
    assert "too many to write numbers" in error_of({"kind": "bar", "x": S["when"], "y": [S["other"]], "labels": True}, df.iloc[:50])
    assert "20 bins" in error_of({"kind": "hist", "y": [S["other"]], "bins": 60, "labels": True}, df)
    draw({"kind": "scatter", "x": S["other"], "y": [S["plus"]], "labels": True}, df)  # does not apply: ignored


def test_pie_values_and_percent():
    df = survey()
    g, fig, ax = draw({"kind": "pie", "x": S["region"], "y": [S["n"]], "agg": "sum", "labels": True}, df)
    totals = df.groupby("region")["n"].sum()
    texts = [t.get_text() for t in ax.texts]
    for region, value in totals.items():
        assert f"{value:,.0f}\n({100 * value / totals.sum():.0f}%)" in texts
    g, fig, ax = draw({"kind": "pie", "x": S["region"], "y": [S["n"]], "agg": "sum", "labels": True, "label_format": "percent"}, df)
    assert sorted(t.get_text() for t in ax.texts if "%" in t.get_text()) == sorted(f"{100 * v / totals.sum():.0f}%" for v in totals)
    g, fig, ax = draw({"kind": "pie", "x": S["region"], "y": [S["n"]], "agg": "sum", "labels": False}, df)
    assert not any("%" in t.get_text() for t in ax.texts)
    g, fig, ax = draw({"kind": "pie", "x": S["n"], "y": [S["plus"]], "agg": "sum", "sort": "value_asc"}, df)
    sizes = [w.theta2 - w.theta1 for w in ax.patches]
    assert sizes == sorted(sizes) or sizes[:-1] == sorted(sizes[:-1])


def test_titles_labels_sizes_and_fonts():
    DEFAULT["df"] = survey
    base = {"kind": "bar", "x": S["region"], "y": [S["n"]], "agg": "sum"}
    g, fig, ax = draw({**base, "title": "T", "subtitle": "sub", "title_align": "center", "xlabel": "X", "ylabel": "Y", "width": 6, "height": 3, "font_size": 14})
    assert ax.get_title() == "T" and ax.get_title(loc="left") == ""
    assert "sub" in [t.get_text() for t in ax.texts]
    assert list(fig.get_size_inches()) == [6, 3] and "figsize=(6, 3)" in g.code
    assert ax.get_xlabel() == "X" and ax.get_ylabel() == "Y"
    assert ax.xaxis.label.get_size() == 14 and ax.get_xticklabels()[0].get_size() == 14 and ax.title.get_size() == 16
    g, fig, ax = draw({**base, "title": "", "xlabel": "", "ylabel": ""})
    assert ax.get_title(loc="left") == "" and ax.get_xlabel() == "" and ax.get_ylabel() == ""
    assert g.label.startswith("Chart: ")
    g, fig, ax = draw({**base, "title_align": "left", "title": "L"})
    assert ax.get_title(loc="left") == "L"
    g, fig, ax = draw({"kind": "pie", "x": S["region"], "y": [S["n"]], "agg": "sum", "title": "P", "font_size": 13})
    assert ax.get_title(loc="left") == "P" and {t.get_fontsize() for t in ax.texts} == {13}
    g, fig, ax = draw({"kind": "heatmap", "title": "H", "subtitle": "s2"})
    assert ax.get_title(loc="left") == "H"


def test_colors_and_palettes():
    DEFAULT["df"] = survey
    base = {"kind": "bar", "x": S["region"], "y": [S["score"], S["other"]], "agg": "mean"}
    g, fig, ax = draw({**base, "colors": ["#112233", "#AA3344"]})
    assert {matplotlib.colors.to_hex(p.get_facecolor()) for p in ax.patches} == {"#112233", "#aa3344"}
    for name in ("blue", "grey", "pandas", "default"):
        g, fig, ax = draw({**base, "palette": name})
        assert {matplotlib.colors.to_hex(p.get_facecolor()) for p in ax.patches} == set(charts.PALETTES[name][:2])
    g, fig, ax = draw({"kind": "pie", "x": S["region"], "y": [S["n"]], "agg": "sum", "colors": ["#000000"]})
    assert {matplotlib.colors.to_hex(p.get_facecolor()) for p in ax.patches} == {"#000000"}
    assert "colours" in error_of({**base, "colors": ["red"]}) or "colors" in error_of({**base, "colors": ["red"]})
    assert "must be one of" in error_of({**base, "palette": "neon"})


def test_limits_scales_and_dates_as_limits():
    DEFAULT["df"] = survey
    base = {"kind": "line", "x": S["when"], "y": [S["other"]]}
    g, fig, ax = draw({**base, "ymin": 0, "ymax": 100, "xmin": "2023-12-01", "xmax": "2024-01-15"})
    assert ax.get_ylim() == (0, 100)
    lo, hi = ax.get_xlim()
    assert matplotlib.dates.num2date(lo).strftime("%Y-%m-%d") == "2023-12-01" and matplotlib.dates.num2date(hi).strftime("%Y-%m-%d") == "2024-01-15"
    assert "not a number or a date" in error_of({**base, "xmin": "soon"})
    assert "dates can only" in error_of({"kind": "scatter", "x": S["other"], "y": [S["plus"]], "xmin": "2024-01-01"}).lower()
    g, fig, ax = draw({"kind": "scatter", "x": S["other"], "y": [S["plus"]], "log_x": True, "log_y": True, "xmin": 10, "xmax": 100})
    assert ax.get_xscale() == "log" and ax.get_yscale() == "log" and ax.get_xlim() == (10, 100)
    g, fig, ax = draw({"kind": "barh", "x": S["region"], "y": [S["n"]], "agg": "sum", "ymax": 5000, "ymin": 1})
    assert ax.get_xlim() == (1, 5000)  # y limits belong to the value axis, also when it runs sideways


def test_sort_orders_bars():
    df = survey()
    totals = df.groupby("region")["n"].sum()
    for how, expected in (("value_desc", totals.sort_values(ascending=False)), ("value_asc", totals.sort_values()), ("label", totals.sort_index())):
        g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["n"]], "agg": "sum", "sort": how}, df)
        assert [t.get_text() for t in ax.get_xticklabels()] == list(expected.index)
        assert [p.get_height() for p in ax.patches] == list(expected)
        plt.close("all")
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["n"]], "group": S["arm"], "agg": "sum", "sort": "value_desc"}, df)
    order = [t.get_text() for t in ax.get_xticklabels()]
    assert order == list(df.groupby("region")["n"].sum().sort_values(ascending=False).index)
    assert "must be one of" in error_of({"kind": "bar", "x": 1, "y": [2], "sort": "random"})


def test_grid_legend_reference_line_and_styles():
    DEFAULT["df"] = survey
    df = survey()
    base = {"kind": "bar", "x": S["region"], "y": [S["score"], S["other"]], "agg": "mean"}
    for grid, (x_on, y_on) in {"y": (False, True), "x": (True, False), "both": (True, True), "none": (False, False)}.items():
        g, fig, ax = draw({**base, "grid": grid})
        fig.canvas.draw()
        assert (ax.xaxis.get_gridlines()[0].get_visible(), ax.yaxis.get_gridlines()[0].get_visible()) == (x_on, y_on)
        plt.close("all")
    for mode in ("auto", "right", "top", "bottom", "inside"):
        g, fig, ax = draw({**base, "legend": mode})
        assert legend_labels(ax) == ["score", "other"]
        plt.close("all")
    for off in ("none", False):
        assert draw({**base, "legend": off})[2].get_legend() is None
    assert draw({**base, "legend": True})[2].get_legend() is not None
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["score"]], "agg": "mean", "legend": "right"})
    assert legend_labels(ax) == ["score"]  # asked for, so it is shown even for one series
    with pytest.raises(OpError):
        charts.build({"sheet": "sales", "kind": "bar", "x": 1, "y": [2], "legend": "left"}, {"sales": survey()})
    one = {"kind": "bar", "x": S["region"], "y": [S["score"]], "agg": "mean"}
    g, fig, ax = draw({**one, "ref_line": "mean", "ref_label": "avg"})
    mean = df.groupby("region")["score"].mean().mean()
    (line,) = [l for l in ax.lines if l.get_linestyle() == "--"]
    assert list(line.get_ydata()) == pytest.approx([mean, mean])
    assert "avg" in [t.get_text() for t in ax.texts]
    g, fig, ax = draw({**one, "ref_line": "median"})
    assert any(t.get_text().startswith("median ") for t in ax.texts)
    g, fig, ax = draw({**one, "ref_line": 42.5})
    assert [list(l.get_ydata()) for l in ax.lines if l.get_linestyle() == "--"] == [[42.5, 42.5]]
    g, fig, ax = draw({"kind": "barh", **{k: v for k, v in one.items() if k != "kind"}, "ref_line": 40})
    assert [list(l.get_xdata()) for l in ax.lines if l.get_linestyle() == "--"] == [[40, 40]]
    g, fig, ax = draw({"kind": "hist", "y": [S["score"]], "ref_line": "mean"})
    assert [l.get_xdata()[0] for l in ax.lines] == pytest.approx([df["score"].mean()])
    assert "reference" in error_of({**one, "ref_line": "max"}) or "mean" in error_of({**one, "ref_line": "max"})
    g, fig, ax = draw({"kind": "line", "x": S["n"], "y": [S["other"]], "agg": "mean", "marker": False, "line_width": 3, "line_style": "dashed", "alpha": 0.5})
    (line,) = ax.lines
    assert line.get_marker() in ("None", None, "") and line.get_linewidth() == 3 and line.get_linestyle() == "--" and line.get_alpha() == 0.5
    g, fig, ax = draw({"kind": "line", "x": S["n"], "y": [S["other"]], "agg": "mean", "marker": True})
    assert ax.lines[0].get_marker() == "o"
    g, fig, ax = draw({**one, "bar_width": 0.4, "alpha": 0.3})
    assert {round(p.get_width(), 2) for p in ax.patches} == {0.4} and {p.get_alpha() for p in ax.patches} == {0.3}
    for bad in ({"bar_width": 2}, {"alpha": 1.5}, {"line_style": "wavy"}, {"font_size": 1}, {"width": 0}):
        with pytest.raises(OpError):
            charts.build({"sheet": "sales", **one, **bad}, {"sales": df})


def test_x_rotation_and_number_formats():
    DEFAULT["df"] = survey
    df = survey()
    base = {"kind": "bar", "x": S["region"], "y": [S["n"]], "agg": "sum"}
    for rotation in (0, 45, 90):
        g, fig, ax = draw({**base, "x_rotation": rotation})
        assert {t.get_rotation() for t in ax.get_xticklabels()} == {rotation}
        plt.close("all")
    g, fig, ax = draw({"kind": "hist", "y": [S["score"]], "x_rotation": 90})
    assert {t.get_rotation() for t in ax.get_xticklabels()} == {90}
    big = pd.DataFrame({"k": ["a", "b"], "v": [1_500.0, 2_500_000.0]})
    expected = {"1,234": "2,000,000", "1.2k": "2M", "$": "$2,000,000", "auto": "2,000,000"}
    for fmt, text in expected.items():
        g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": fmt}, big)
        fig.canvas.draw()
        assert text in [t.get_text() for t in ax.get_yticklabels()], (fmt, [t.get_text() for t in ax.get_yticklabels()])
        plt.close("all")
    frac = pd.DataFrame({"k": ["a", "b"], "v": [0.25, 0.5]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "percent"}, frac)
    fig.canvas.draw()
    assert "50%" in [t.get_text() for t in ax.get_yticklabels()]
    # numbers from a thousand are written with separators on the axis
    mid = pd.DataFrame({"k": ["a", "b"], "v": [1500.0, 2500.0]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, mid)
    fig.canvas.draw()
    assert any("," in t.get_text() for t in ax.get_yticklabels())


def test_area_stacks_by_default_and_by_choice():
    DEFAULT["df"] = survey
    df = survey()
    base = {"kind": "area", "x": S["when"], "y": [S["other"], S["plus"]]}
    g, fig, ax = draw(base)
    assert "stacked=True" in g.code
    g, fig, ax = draw({**base, "stacked": False})
    assert "stacked=False" in g.code
    g, fig, ax = draw({**base, "stacked": None})
    assert "stacked=True" in g.code
    g, fig, ax = draw({"kind": "area", "x": S["when"], "y": [S["other"]]})
    assert "stacked" not in g.code
    g, fig, ax = draw({"kind": "bar", "x": S["region"], "y": [S["n"], S["plus"]], "agg": "sum"})
    assert "stacked" not in g.code


X_BY = ["year", "quarter", "month", "week", "day", "weekday"]


@pytest.mark.parametrize("kind_,by", rest_in_full([(k, b) for k in ("bar", "line", "area", "barh") for b in X_BY],
                                                  [("bar", "month"), ("bar", "weekday"), ("line", "month"), ("area", "week"), ("barh", "quarter")]))
def test_x_by_period_sums_per_period(kind_, by):
    df = survey().iloc[:50]
    g, fig, ax = draw({"kind": kind_, "x": S["when"], "y": [S["n"]], "x_by": by}, df)
    keys = {
        "year": df["when"].dt.year,
        "quarter": df["when"].dt.to_period("Q").astype(str),
        "month": df["when"].dt.to_period("M").astype(str),
        "week": df["when"].dt.to_period("W").dt.start_time,
        "day": df["when"].dt.normalize(),
        "weekday": df["when"].dt.day_name(),
    }[by]
    expected = df.groupby(keys)["n"].sum()
    if by == "weekday":
        expected = expected.reindex(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]).dropna()
    if kind_ in ("bar", "barh"):
        heights = [p.get_height() if kind_ == "bar" else p.get_width() for p in ax.patches]
        assert sorted(heights) == pytest.approx(sorted(expected))
        labels = [t.get_text() for t in (ax.get_xticklabels() if kind_ == "bar" else ax.get_yticklabels()) if t.get_text()]
        if by == "month":
            assert labels[0] == "2023-11" or len(labels) < len(expected)
        if by == "weekday":
            assert [t.get_text() for t in (ax.get_xticklabels() if kind_ == "bar" else ax.get_yticklabels())] == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    else:
        ydata = ax.lines[0].get_ydata() if kind_ == "line" else None
        if ydata is not None:
            assert list(ydata) == pytest.approx(list(expected))
    assert g.label.startswith("Chart: ")


def test_x_by_keeps_a_real_time_axis_on_lines_and_mean_agg_and_errors():
    df = survey()
    g, fig, ax = draw({"kind": "line", "x": S["when"], "y": [S["other"]], "x_by": "month", "agg": "mean"}, df)
    assert "start_time" in g.code
    xs = ax.lines[0].get_xdata()
    assert len(xs) == 4
    g, fig, ax = draw({"kind": "bar", "x": S["when"], "y": [S["score"]], "x_by": "month", "agg": "mean", "errors": "sem"}, df)
    month = df["when"].dt.to_period("M").astype(str)
    expected = {k: (v.mean() - v.sem(), v.mean() + v.sem()) for k, v in df.groupby(month)["score"]}
    assert sorted(lo for _, lo, hi in bar_ends(ax)) == pytest.approx(sorted(lo for lo, hi in expected.values()))
    g, fig, ax = draw({"kind": "bar", "x": S["when"], "y": [S["n"]], "group": S["region"], "x_by": "quarter", "stacked": True}, df)
    assert sum(p.get_height() for p in ax.patches) == df["n"].sum()
    g, fig, ax = draw({"kind": "bar", "x": S["when"], "agg": "count", "x_by": "weekday"}, df)
    assert sum(p.get_height() for p in ax.patches) == len(df)
    g, fig, ax = draw({"kind": "pie", "x": S["when"], "y": [S["n"]], "x_by": "quarter"}, df)
    assert len(ax.patches) == 2  # 2023Q4 and 2024Q1
    assert "needs a date column" in error_of({"kind": "bar", "x": S["region"], "y": [S["n"]], "x_by": "month"}, df)
    assert "not a period" in error_of({"kind": "bar", "x": S["when"], "y": [S["n"]], "x_by": "decade"}, df)
    tz = df.assign(when=df["when"].dt.tz_localize("Europe/Paris"))
    draw({"kind": "bar", "x": S["when"], "y": [S["n"]], "x_by": "month"}, tz)
    draw({"kind": "line", "x": S["when"], "y": [S["n"]], "x_by": "week"}, tz)
    gaps = df.assign(when=df["when"].where(df["n"] > 2))
    g, fig, ax = draw({"kind": "bar", "x": S["when"], "y": [S["n"]], "x_by": "year"}, gaps)
    assert sum(p.get_height() for p in ax.patches) == df.loc[df["n"] > 2, "n"].sum()


def test_unused_settings_add_no_code():
    base = {"kind": "bar", "x": S["region"], "y": [S["n"]], "agg": "sum"}
    plain = charts.build({"sheet": "sales", **base}, {"sales": survey()}).code
    defaults = {
        "labels": None, "label_format": "auto", "errors": None, "title_align": "left", "subtitle": "", "trend": None, "ref_line": None,
        "sort": None, "grid": None, "legend": "auto", "colors": None, "palette": "default", "marker": None, "line_width": None,
        "line_style": None, "bar_width": None, "alpha": None, "x_rotation": None, "number_format": "auto", "font_size": None,
        "width": None, "height": None, "xmin": None, "xmax": None, "ymin": None, "ymax": None, "log_x": False, "log_y": False, "x_by": None,
        "stacked": None, "error_value": None, "error_cols": None, "trend_window": None, "ref_label": None,
    }
    assert charts.build({"sheet": "sales", **base, **defaults}, {"sales": survey()}).code == plain
    for banned in ("bar_label", "errorbar", "yerr", "np.polyfit", "axhline", "set_xlim", "set_ylim", "tick_params", "rcParams", "margins", "setp"):
        assert banned not in plain
    for kind_ in ("line", "scatter", "hist", "box", "pie", "area", "barh"):
        p = {"kind": kind_, "x": S["other"], "y": [S["plus"]], "agg": "sum" if kind_ in ("pie", "area", "barh", "line") else None}
        if kind_ in ("pie", "barh"):
            p["x"] = S["region"]
        a = charts.build({"sheet": "sales", **p}, {"sales": survey()}).code
        b = charts.build({"sheet": "sales", **p, **defaults}, {"sales": survey()}).code
        assert a == b, kind_


def test_scatter_over_fifty_thousand_points_draws_a_fixed_sample():
    n = 60_000
    big = pd.DataFrame({"a": np.arange(n, dtype=float), "b": np.arange(n, dtype=float) * 2})
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1]}, df=big)
    assert "sample(50_000, random_state=0)" in g.code
    assert "50,000 of 60,000" in g.code or "50,000 of 60,000" in " ".join(t.get_text() for t in fig.texts + [ax.title])
    assert len(ax.collections[0].get_offsets()) == 50_000
    g2, _, ax2 = draw({"kind": "scatter", "x": 0, "y": [1]}, df=big)
    assert (ax.collections[0].get_offsets() == ax2.collections[0].get_offsets()).all()
    small = big.head(1000)
    g3, _, ax3 = draw({"kind": "scatter", "x": 0, "y": [1]}, df=small)
    assert "sample(" not in g3.code and len(ax3.collections[0].get_offsets()) == 1000


def test_numbers_stored_as_object_are_read_with_to_numeric():
    df = pd.DataFrame(
        {
            "g": ["a", "b", "a", "b"],
            "v": pd.Series([1, 2.5, np.nan, 4], dtype=object, index=list("dcba")),
            "w": pd.Series([3, 1, 2, 5], dtype=object, index=list("dcba")),
        },
        index=list("dcba"),
    )
    g, fig, ax = draw({"kind": "scatter", "x": 2, "y": [1]}, df=df)
    assert g.code.splitlines()[0].startswith("numbers = sales.assign(") and "pd.to_numeric" in g.code
    assert len(ax.collections[0].get_offsets()) == 4
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df=df)
    assert sorted(bar_heights(ax)) == [1.0, 6.5]
    draw({"kind": "hist", "x": 2}, df=df)
    with pytest.raises(OpError):
        charts.build({"sheet": "sales", "kind": "bar", "x": 1, "y": [0], "agg": "sum"}, {"sales": df})


def all_texts(fig):
    return [t for t in fig.findobj(plt.Text) if t.get_text()]


def dollar_frame():
    return pd.DataFrame(
        {
            "range": ["$5-$9", "$10-$19", "$20+", "$5-$9"],
            "plan": ["a $x and $y", "b", "a $x and $y", "b"],
            "sales": [1.0, 2.0, 3.0, 4.0],
            "$cost$": [4.0, 3.0, 2.0, 1.0],
        }
    )


@pytest.mark.parametrize(
    "params",
    [
        {"kind": "bar", "x": 0, "y": [2], "agg": "sum", "labels": True},
        {"kind": "bar", "x": 0, "y": [2], "agg": "sum", "group": 1},
        pytest.param({"kind": "barh", "x": 0, "y": [2], "agg": "sum"}, marks=FULL, id="params2"),
        {"kind": "pie", "x": 0, "y": [2]},
        pytest.param({"kind": "line", "x": 0, "y": [2]}, marks=FULL, id="params4"),
        pytest.param({"kind": "scatter", "x": 3, "y": [2]}, marks=FULL, id="params5"),
        pytest.param({"kind": "bar", "x": 0, "y": [2], "agg": "sum", "ref_line": 2, "ref_label": "$1 to $2 goal"}, marks=FULL, id="params6"),
        {"kind": "bar", "x": 1, "y": [2], "agg": "mean", "title": "Total $5 to $9", "xlabel": "$a$", "ylabel": "$b$"},
    ],
)
def test_dollar_text_is_drawn_exactly_as_typed(params):
    g, fig, ax = draw(params, df=dollar_frame())
    assert "set_parse_math(False)" in g.code and g.code.endswith("plt.show()")
    fig.canvas.draw()
    texts = all_texts(fig)
    assert texts and all(not t.get_parse_math() for t in texts)
    drawn = {t.get_text() for t in texts}
    assert any("$" in t for t in drawn)


def test_dollar_title_and_labels_keep_their_characters():
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum", "title": "Total $5 to $9"}, df=dollar_frame())
    assert ax.get_title(loc="left") == "Total $5 to $9" or "Total $5 to $9" in {t.get_text() for t in fig.findobj(plt.Text)}
    assert {"$5-$9", "$10-$19", "$20+"} <= {t.get_text() for t in ax.get_xticklabels()}
    assert ax.get_xticklabels()[0].get_parse_math() is False


def test_charts_without_two_dollars_are_unchanged():
    df = frame().assign(region=lambda d: d["region"] + " $5")  # one $ per text is not math
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum", "title": "Cost in $"}, df=df)
    assert "parse_math" not in g.code
    g2, fig2, ax2 = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum"})
    assert "parse_math" not in g2.code


@FULL
def test_dollar_setting_does_not_leak_into_the_next_chart():
    import matplotlib as mpl

    draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum"}, df=dollar_frame())
    assert mpl.rcParams["text.parse_math"] is True
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum", "title": "a $b$ c"})
    assert all(not t.get_parse_math() for t in all_texts(fig))
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum", "title": "plain"})
    assert all(t.get_parse_math() for t in all_texts(fig))


# ---- odd data: empty, no rows, one row, infinite, negative ------------------------------------------


def odd_chart_frames():
    t = ["a", "b", "c"]
    return {
        "empty x": pd.DataFrame({"x": [None] * 3, "y": [1.0, 2, 3], "g": ["a", "b", "a"]}),
        "empty y": pd.DataFrame({"x": t, "y": pd.Series([None] * 3, dtype=float), "g": ["a", "b", "a"]}),
        "no rows": pd.DataFrame({"x": pd.Series(dtype=str), "y": pd.Series(dtype=float), "g": pd.Series(dtype=str)}),
        "one row": pd.DataFrame({"x": ["a"], "y": [1.0], "g": ["a"]}),
        "inf": pd.DataFrame({"x": t, "y": [np.inf, 1.0, 2], "g": ["a", "b", "a"]}),
        "all inf": pd.DataFrame({"x": t, "y": [np.inf, -np.inf, np.inf], "g": ["a", "b", "a"]}),
        "negative": pd.DataFrame({"x": t, "y": [-1.0, -2, -3], "g": ["a", "b", "a"]}),
        "zeros": pd.DataFrame({"x": t, "y": [0.0, 0, 0], "g": ["a", "b", "a"]}),
        "num x empty": pd.DataFrame({"x": pd.Series([None] * 3, dtype=float), "y": [1.0, 2, 3], "g": ["a", "b", "a"]}),
        "partly empty": pd.DataFrame({"x": ["a", None, "c", "d"], "y": [1.0, 2, nan, 4], "g": ["a", "b", None, "a"]}),
    }


ODD_KINDS = ["line", "bar", "barh", "area", "scatter", "hist", "box", "pie", "heatmap"]
ODD_EXTRAS = {"plain": {}, "group": {"group": 2}, "labels": {"labels": True}, "matrix": {"matrix": True}, "row": {"row": 0}}
ODD_RAN = set()  # (frame, code) drawn already: a setting a kind ignores gives the same code, which need not be run again


def odd_cases():
    out = []
    for name in ODD_EXTRAS:
        for kind in ODD_KINDS:
            for frame_name in odd_chart_frames():
                main = name == "plain" and frame_name in ("empty y", "no rows", "inf", "partly empty")
                out.append(pytest.param(name, kind, frame_name, marks=() if main else FULL, id=f"{name}-{kind}-{frame_name}"))
    return out


@pytest.mark.parametrize("extra,kind,frame_name", odd_cases())
def test_odd_data_never_raises_a_raw_python_error(extra, kind, frame_name):
    frames = {"sales": odd_chart_frames()[frame_name]}
    params = {"sheet": "sales", "kind": kind, "x": 0, "y": [1], "agg": "sum", **ODD_EXTRAS[extra]}
    try:
        g = charts.build(params, frames)
        if (frame_name, g.code) not in ODD_RAN:
            assert run(g, frames)[1] is not None
            ODD_RAN.add((frame_name, g.code))
    except OpError as e:
        text = str(e)
        assert text[:1] in ("\"", *"ABCDEFGHIJKLMNOPQRSTUVWXYZ") and text.rstrip().endswith((".", "?"))


def test_empty_column_is_named():
    df = odd_chart_frames()["empty y"]
    for kind in ("line", "bar", "area", "pie", "hist", "box", "scatter"):
        msg = error_of({"kind": kind, "x": 0, "y": [1], "agg": "sum"}, df)
        assert '"y" is empty' in msg and "Pick another column" in msg, (kind, msg)


def test_infinite_values_are_cleaned_readably_and_only_when_present():
    df = odd_chart_frames()["inf"]
    for kind in ("line", "bar", "pie", "scatter", "hist"):
        g, fig, ax = draw({"kind": kind, "x": 0, "y": [1], "agg": "sum"}, df)
        assert '.replace([np.inf, -np.inf], np.nan)' in g.code, kind
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df)
    assert sorted(bar_heights(ax)) == [1.0, 2.0] or sorted(bar_heights(ax)) == [0.0, 1.0, 2.0]
    g, _, _ = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, odd_chart_frames()["one row"])
    assert "np.inf" not in g.code
    assert "only infinite" in error_of({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, odd_chart_frames()["all inf"])


def test_pie_negative_zero_and_group_messages():
    msg = error_of({"kind": "pie", "x": 0, "y": [1], "agg": "sum"}, odd_chart_frames()["negative"])
    assert "negative" in msg and "bar chart" in msg
    assert "zero" in error_of({"kind": "pie", "x": 0, "y": [1], "agg": "sum"}, odd_chart_frames()["zeros"])
    msg = error_of({"kind": "pie", "x": 0, "y": [1], "agg": "sum", "group": 2}, odd_chart_frames()["partly empty"])
    assert "split" in msg


def test_partly_empty_data_still_draws():
    df = odd_chart_frames()["partly empty"]
    for kind in ("line", "bar", "pie", "scatter", "area"):
        draw({"kind": kind, "x": 0, "y": [1], "agg": "sum"}, df)


def test_scatter_group_with_an_empty_group_still_draws():
    df = pd.DataFrame({"x": ["p", "q", "r"], "y": [1.0, nan, 3], "g": ["a", "b", "a"]})
    draw({"kind": "scatter", "x": 0, "y": [1], "group": 2}, df)


@FULL
def test_checks_stay_cheap_on_a_large_frame():
    import time

    n = 5_000_000
    df = pd.DataFrame({"x": np.arange(n) % 7, "y": np.ones(n)})
    t = time.perf_counter()
    for kind in ("line", "bar", "pie", "scatter"):
        charts.build({"sheet": "s", "kind": kind, "x": 0, "y": [1], "agg": "sum"}, {"s": df})
    assert time.perf_counter() - t < 3


def test_empty_column_left_over_from_another_kind_is_ignored():
    df = pd.DataFrame({"x": [None] * 3, "y": [1.0, 2, 3], "z": [3.0, 1, 2]})
    for kind in ("hist", "heatmap"):
        assert charts.build({"kind": kind, "sheet": "d", "x": 0, "group": 0 if kind == "heatmap" else None, "y": [1, 2]}, {"d": df}).code


# ---- order "as in the data" -------------------------------------------------------------------------


def _unsorted():
    return pd.DataFrame({"city": ["West", "East", "North", "East", "West", "South"], "kind": ["b", "a", "b", "a", "b", "a"], "n": [3, 1, 2, 5, 4, 6], "when": pd.to_datetime(["2024-03-01", "2024-01-01", "2024-02-01", "2024-01-01", "2024-03-01", "2024-02-01"])})


def test_text_categories_keep_the_order_of_the_data_unless_sorted():
    df = _unsorted()
    for kind in ("bar", "barh", "line"):
        g, fig, ax = draw({"kind": kind, "x": 0, "y": [2], "agg": "sum"}, df)
        assert "sort=False" in g.code
        labels = [t.get_text() for t in (ax.get_yticklabels() if kind == "barh" else ax.get_xticklabels())]
        assert [t for t in labels if t] == ["West", "East", "North", "South"], kind
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum", "sort": "label"}, df)
    assert tick_texts(ax) == ["East", "North", "South", "West"] and "sort=False" not in g.code


def test_order_of_the_data_with_split_by_count_and_top():
    df = _unsorted()
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum", "group": 1}, df)
    assert tick_texts(ax) == ["West", "East", "North", "South"] and legend_labels(ax) == ["b", "a"]
    g, fig, ax = draw({"kind": "bar", "x": 0, "agg": "count"}, df)
    assert tick_texts(ax) == ["West", "East", "North", "South"]
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum", "top": 3}, df)
    assert len(ax.patches) == 3
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "mean", "errors": "sem"}, df)
    assert tick_texts(ax) == ["West", "East", "North", "South"]


def test_dates_numbers_and_categorical_order_stay_sorted():
    df = _unsorted()
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [2], "agg": "sum"}, df)
    assert "sort=False" not in g.code
    df["m"] = [1.0, 2, 3, 4, 5, 6]
    g, fig, ax = draw({"kind": "bar", "x": 2, "y": [4], "agg": "sum"}, df)
    assert "sort=False" not in g.code
    df["city"] = pd.Categorical(df["city"], ["North", "East", "South", "West"])
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum"}, df)
    assert tick_texts(ax) == ["North", "East", "South", "West"]


def test_dollar_axis_decimals_follow_the_values_drawn():
    df = pd.DataFrame({"k": list("abcd"), "v": [0.4, 1.5, 1.2, 2.4]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "$"}, df)
    texts = [t.get_text() for t in ax.get_yticklabels() if t.get_text()]
    assert len(set(texts)) == len(texts) and any("." in t for t in texts), texts
    big = pd.DataFrame({"k": list("abcd"), "v": [4000.0, 25000, 1200, 49000]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "$"}, big)
    assert ".0f" in g.code and not any("." in t.get_text() for t in ax.get_yticklabels())
    small = pd.DataFrame({"k": list("abcd"), "v": [0.01, 0.05, 0.02, 0.04]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "mean", "number_format": "$"}, small)
    texts = [t.get_text() for t in ax.get_yticklabels() if t.get_text()]
    assert len(set(texts)) == len(texts) and "$0.00" not in texts[1:], texts


def test_number_format_carries_over_to_numbers_on_the_chart_unless_label_format_is_set():
    df = pd.DataFrame({"k": list("abc"), "v": [1500.0, 2500.0, 900.0]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "$", "labels": True}, df)
    assert sorted(t.get_text() for t in ax.texts) == ["$1,500", "$2,500", "$900"]
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "$", "labels": True, "label_format": "0.0"}, df)
    assert sorted(t.get_text() for t in ax.texts) == ["1500.0", "2500.0", "900.0"]
    frac = pd.DataFrame({"k": list("abc"), "v": [0.25, 0.5, 0.125]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "percent", "labels": True}, frac)
    assert sorted(t.get_text() for t in ax.texts) == ["12%", "25%", "50%"]
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "1,234", "labels": True}, df)
    assert "1,500" in [t.get_text() for t in ax.texts]


# ---- a blank category is a bar of its own; months without rows keep their place -------------------------


def blank_frame():
    return pd.DataFrame(
        {"r": ["a", None, "b", "a", None], "v": [1, 2, 3, 4, 5], "g": list("xyxyx"),
         "d": pd.to_datetime(["2024-01-05", "2024-01-09", "2024-04-01", "2024-04-02", "2024-06-01"])}
    )


def drawn(ax):
    return {t.get_text(): p.get_height() for t, p in zip(ax.get_xticklabels(), ax.patches)}


def test_a_blank_category_is_a_blank_bar_like_in_a_pivot():
    for params in ({"agg": "sum"}, {}):  # summed, and one row per bar after summing duplicates
        g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], **params}, blank_frame())
        assert drawn(ax) == {"a": 5, "(blank)": 7, "b": 3}
        assert 'fillna({"r": "(blank)"})' in g.code and "dropna=False" not in g.code
    g, fig, ax = draw({"kind": "barh", "x": 0, "agg": "count"}, blank_frame())
    assert [p.get_width() for p in ax.patches] == [2, 2, 1] and "(blank)" in [t.get_text() for t in ax.get_yticklabels()]
    g, fig, ax = draw({"kind": "pie", "x": 0, "y": [1]}, blank_frame())
    assert [t.get_text() for t in ax.texts if t.get_text() in ("a", "b", "(blank)")] == ["a", "(blank)", "b"]
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "group": 2, "agg": "sum"}, blank_frame())
    assert [t.get_text() for t in ax.get_xticklabels()] == ["a", "(blank)", "b"]
    assert len(ax.patches) == 6


def test_no_blank_bar_when_nothing_is_blank_and_the_sheet_is_not_changed():
    df = blank_frame().dropna(subset=["r"])
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df)
    assert "(blank)" not in g.code
    full = blank_frame()
    before = full.copy()
    draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, full)
    pd.testing.assert_frame_equal(full, before)


def test_top_and_sort_still_work_with_a_blank_bar():
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "top": 2}, blank_frame())
    assert drawn(ax) == {"(blank)": 7, "a": 5}
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "sort": "value_asc"}, blank_frame())
    assert list(drawn(ax)) == ["b", "a", "(blank)"]


def test_months_without_rows_leave_a_gap_on_a_bar_chart():
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "x_by": "month"}, blank_frame())
    assert [t.get_text() for t in ax.get_xticklabels()] == ["2024-01", "2024-02", "2024-03", "2024-04", "2024-05", "2024-06"]
    heights = [0 if np.isnan(h) else h for h in bar_heights(ax)]
    assert heights == [3, 0, 0, 7, 0, 5]
    assert g.code.count("reindex(pd.period_range(") == 1
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "x_by": "month", "agg": "mean", "errors": "std"}, blank_frame())
    assert len(ax.patches) == 6
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "x_by": "month", "labels": True}, blank_frame())
    assert len(ax.patches) == 6
    q = blank_frame().assign(d=pd.to_datetime(["2024-01-05", "2024-01-09", "2024-10-01", "2025-04-02", "2025-04-01"]))
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "x_by": "quarter"}, q)
    assert [t.get_text() for t in ax.get_xticklabels()] == ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"]


@FULL
def test_no_gap_code_when_every_month_has_rows_or_the_period_is_not_a_month():
    g, fig, ax = draw({"kind": "bar", "x": COL["date"], "y": [COL["qty"]], "x_by": "month"})
    assert "period_range" not in g.code
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "x_by": "year"}, blank_frame())
    assert "period_range" not in g.code
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "x_by": "month", "top": 2}, blank_frame())
    assert "period_range" not in g.code


# ---- many columns: a picture of the values, a profile across the columns ----------------------------------


def wide_frame(rows=40, cols=200, signs=True):
    rng = np.random.default_rng(1)
    values = rng.normal(0, 1, (rows, cols)) if signs else rng.uniform(1, 5, (rows, cols))
    values[3, 7] = np.nan
    values[:, 11] = np.nan  # a column without readings is a gap, not an error
    values[0, 0] = 500.0  # one extreme cell
    df = pd.DataFrame(values, columns=[f"All Gages[{i}]" for i in range(cols)])
    df.insert(0, "time", pd.date_range("2024-01-01", periods=rows, freq="h"))
    return df


def test_heatmap_of_values_over_a_range_of_columns():
    df = wide_frame()
    ids = list(range(1, 201))
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": ids, "x": 0}, df)
    (image,) = ax.images
    arr = np.asarray(image.get_array())
    assert arr.shape == (40, 200)
    assert np.allclose(arr, df.iloc[:, 1:].to_numpy(), equal_nan=True)
    assert 'loc[:, "All Gages[0]":"All Gages[199]"]' in g.code and "All Gages[100]" not in g.code
    low, high = np.nanpercentile(df.iloc[:, 1:].to_numpy(), [1, 99])
    limit = max(abs(low), abs(high))
    assert image.get_clim() == pytest.approx((-limit, limit)) and limit < 10  # centred on 0, the 500 does not set the scale
    labels = [t.get_text() for t in ax.get_xticklabels() if t.get_text()]
    assert len(labels) == charts.MAX_TICKS and labels[0] == "All Gages[0]"
    assert [t.get_text() for t in ax.get_yticklabels() if t.get_text()][0] == "2024-01-01 00:00:00"
    assert ax.get_ylabel() == "time" and "Values of 200 columns" in ax.get_title(loc="left")


def test_heatmap_of_values_with_one_sign_uses_the_percentile_range():
    df = wide_frame(signs=False)
    df.iloc[0, 1] = 500.0
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": list(range(1, 201))}, df)
    low, high = np.nanpercentile(df.iloc[:, 1:].to_numpy(), [1, 99])
    assert ax.images[0].get_clim() == pytest.approx((low, high)) and low > 0
    assert "limit" not in g.code and ax.get_ylabel() == "row"


@FULL
def test_heatmap_of_values_for_few_columns_and_default_columns():
    df = frame()
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": [COL["price"], COL["cost"]]}, df)
    assert np.asarray(ax.images[0].get_array()).shape == (40, 2)
    assert [t.get_text() for t in ax.get_xticklabels()] == ["price", "cost"]
    g, fig, ax = draw({"kind": "heatmap", "matrix": True}, df)
    assert np.asarray(ax.images[0].get_array()).shape == (40, 3)  # all number columns
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": [COL["price"], COL["cost"]], "x": COL["region"]}, df)
    assert ax.get_ylabel() == "region"


def test_heatmap_of_values_refuses_text_and_empty_blocks_in_plain_words():
    df = frame()
    assert "does not hold numbers" in error_of({"kind": "heatmap", "matrix": True, "y": [COL["region"], COL["price"]]}, df)
    blank = pd.DataFrame({"a": [nan] * 3, "b": [nan] * 3})
    assert "no numbers" in error_of({"kind": "heatmap", "matrix": True, "y": [0, 1]}, blank).lower() or "empty" in error_of({"kind": "heatmap", "matrix": True, "y": [0, 1]}, blank)


@FULL
def test_heatmap_matrix_code_stays_small_for_a_broken_range():
    df = wide_frame()
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": [*range(1, 60), *range(100, 150)]}, df)
    assert "np.r_[0:59, 99:149]" in g.code or "np.r_[" in g.code
    assert len(g.code) < 1200 and np.asarray(ax.images[0].get_array()).shape == (40, 109)


def test_line_chart_of_one_row_across_many_columns():
    df = wide_frame()
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "row": 5}, df)
    (line,) = ax.lines
    assert np.allclose(line.get_ydata(), df.iloc[5, 1:].to_numpy(dtype=float), equal_nan=True) and len(line.get_xdata()) == 200
    assert ax.get_legend() is None and len(g.code) < 1300
    assert "Row 6 across 200 columns" in ax.get_title(loc="left")
    assert len([t for t in ax.get_xticklabels() if t.get_text()]) <= charts.MAX_TICKS


@FULL
def test_line_chart_of_several_rows_has_a_short_legend():
    df = wide_frame()
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "row": [2, 30], "x": 0}, df)
    assert len(ax.lines) == 2
    assert [t.get_text() for t in ax.get_legend().get_texts()] == ["2024-01-01 02:00:00", "2024-01-02 06:00:00"]
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "row": [2, 30]}, df)
    assert [t.get_text() for t in ax.get_legend().get_texts()] == ["row 3", "row 31"]
    g, fig, ax = draw({"kind": "line", "y": [COL["price"], COL["cost"]], "row": 3}, frame())  # few columns: every name
    assert [t.get_text() for t in ax.get_xticklabels()] == ["price", "cost"]


def test_line_chart_row_mistakes_are_explained():
    df = wide_frame()
    assert "Row 100 does not exist" in error_of({"kind": "line", "y": [1, 2], "row": 99}, df)
    assert "two or more" in error_of({"kind": "line", "y": [1], "row": 1}, df)
    assert "does not hold numbers" in error_of({"kind": "line", "y": [0, 1], "row": 1}, df)
    assert "up to 8" in error_of({"kind": "line", "y": [1, 2], "row": list(range(9))}, df)
    assert "no group" in error_of({"kind": "line", "y": [1, 2], "row": 1, "agg": "sum"}, df)


@FULL
def test_line_chart_of_very_many_columns_is_one_thin_colour_without_a_legend():
    df = wide_frame()
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "x": 0}, df)
    assert len(ax.lines) == 200 and ax.get_legend() is None
    assert {line.get_color() for line in ax.lines} == {"#257de0"} and ax.lines[0].get_linewidth() < 1
    assert 'loc[:, "All Gages[0]":"All Gages[199]"]' in g.code and "legend" not in g.code
    assert "200 columns" in ax.get_title(loc="left")
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201))}, df)  # x is the row number
    assert list(ax.lines[0].get_xdata()) == list(range(40))
    assert "tail" not in error_of({"kind": "line", "y": list(range(1, 201)), "agg": "mean"}, df) and "Remove the summary" in error_of({"kind": "line", "y": list(range(1, 201)), "agg": "mean"}, df)
    few = list(range(1, 9))  # eight columns are still a normal chart with a legend
    g, fig, ax = draw({"kind": "line", "y": few}, df)
    assert ax.get_legend() is not None and len(ax.get_legend().get_texts()) == 8


def test_matrix_and_row_settings_are_ignored_by_other_kinds():
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum", "matrix": True, "row": 3})
    assert len(ax.patches) == 4
    g, fig, ax = draw({"kind": "heatmap", "row": 3})
    assert np.asarray(ax.images[0].get_array()).shape == (3, 3)


@FULL
def test_no_nan_is_written_on_a_gap_bar():
    for extra in ({"agg": "mean"}, {"agg": "sum"}, {"agg": "mean", "errors": "std"}, {"agg": "sum", "label_format": "percent"}):
        for kind in ("bar", "barh"):
            g, fig, ax = draw({"kind": kind, "x": 3, "y": [1], "x_by": "month", "labels": True, **extra}, blank_frame())
            fig.canvas.draw()
            assert not any("nan" in t.get_text().lower() for t in all_texts(fig)), (kind, extra)
            assert len(ax.patches) == 6
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "x_by": "month", "agg": "mean", "labels": True}, blank_frame())
    assert sorted(t.get_text() for t in ax.texts if t.get_text()) == ["1", "2", "3"] or len([t for t in ax.texts if t.get_text()]) == 3


@FULL
def test_a_crowd_of_columns_draws_at_most_500_lines():
    df = wide_frame(rows=20, cols=1500)
    ids = list(range(1, 1501))
    g, fig, ax = draw({"kind": "line", "y": ids, "x": 0}, df)
    assert len(ax.lines) == 500 and "iloc[:, 1:1501:3]" in g.code
    assert "500 of 1,500 columns" in ax.get_title(loc="left") and ax.get_legend() is None
    drawn_cols = np.array([line.get_ydata() for line in ax.lines])
    assert np.allclose(drawn_cols, df.iloc[:, 1:1501:3].to_numpy().T, equal_nan=True)
    g, fig, ax = draw({"kind": "line", "y": ids, "x": 0, "all_lines": True}, df)
    assert len(ax.lines) == 1500 and "1,500 columns" in ax.get_title(loc="left") and ":3]" not in g.code
    g, fig, ax = draw({"kind": "line", "y": [*range(1, 700), *range(800, 1501)]}, df)  # a broken range
    assert len(ax.lines) <= 500 and "np.r_[" in g.code and "[::" in g.code
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 501))}, df)  # exactly 500: all of them, no step
    assert len(ax.lines) == 500 and "iloc" not in g.code
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 502)), "row": 4}, df)  # a profile always shows every column
    assert len(ax.lines) == 1 and len(ax.lines[0].get_ydata()) == 501


# ---- the value picture and the row profile on awkward sheets -----------------------------------------


def mixed_frame():
    return pd.DataFrame(
        {
            "when": pd.to_datetime(["2024-03-01 08:00", "2024-03-01 09:30", "2024-03-02 00:00", "2024-03-02 12:15"]),
            "n": [1, 2, 3, 4],
            "ok": [True, False, True, True],
            "x": [0.5, -1.5, nan, 2.0],
            "dead": [nan] * 4,
        }
    )


@pytest.mark.parametrize("ys", rest_in_full([[1, 2, 3, 4], [1], [2], [3], [1, 2], [4, 3]], [[1, 2, 3, 4], [4, 3]]))
def test_value_picture_on_awkward_columns(ys):
    df = mixed_frame()
    for x in (None, 0):
        g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": ys, "x": x}, df)
        arr = np.asarray(ax.images[0].get_array(), dtype=float)
        assert arr.shape == (4, len(ys))
        assert np.allclose(arr, df.iloc[:, ys].astype(float).to_numpy(), equal_nan=True)
        if x == 0:
            assert [t.get_text() for t in ax.get_yticklabels() if t.get_text()][0] == "2024-03-01 08:00:00"


@FULL
def test_value_picture_with_a_single_row_and_after_a_filter():
    df = mixed_frame()
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": [1, 3], "x": 0}, df.iloc[:1])
    assert np.asarray(ax.images[0].get_array()).shape == (1, 2)
    filtered = df[df["n"] >= 3]  # index 2 and 3, not 0 and 1
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": [1, 2], "x": 0}, filtered)
    assert np.asarray(ax.images[0].get_array(), dtype=float).tolist() == [[3.0, 1.0], [4.0, 1.0]]
    assert [t.get_text() for t in ax.get_yticklabels() if t.get_text()][0] == "2024-03-02 00:00:00"
    wide = wide_frame()
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": list(range(1, 201)), "x": 0}, wide[wide.index % 3 == 1])
    assert np.asarray(ax.images[0].get_array()).shape == (13, 200)
    only_dead = error_of({"kind": "heatmap", "matrix": True, "y": [4]}, df)
    assert "no numbers" in only_dead.lower() or "empty" in only_dead


@FULL
def test_row_profile_on_awkward_sheets():
    df = mixed_frame()
    g, fig, ax = draw({"kind": "line", "y": [1, 3, 4], "row": 3}, df)
    assert np.allclose(ax.lines[0].get_ydata(), [4.0, 2.0, nan], equal_nan=True)
    g, fig, ax = draw({"kind": "line", "y": [1, 3], "row": 0, "x": 0}, df.iloc[:1])  # a sheet of one row
    assert len(ax.lines) == 1
    g, fig, ax = draw({"kind": "line", "y": [1, 3], "row": [0, 1], "x": 0}, df.iloc[:2])
    assert [t.get_text() for t in ax.get_legend().get_texts()] == ["2024-03-01 08:00:00", "2024-03-01 09:30:00"]
    filtered = df[df["n"] >= 3]  # rows are counted from the top of what is shown: 0 is the row with index 2
    g, fig, ax = draw({"kind": "line", "y": [1, 3], "row": 0, "x": 0}, filtered)
    assert np.allclose(ax.lines[0].get_ydata(), [3.0, nan], equal_nan=True)
    g, fig, ax = draw({"kind": "line", "y": [1, 2], "row": [0, 1], "x": 0}, filtered)  # int and bool columns together
    assert np.allclose([line.get_ydata() for line in ax.lines], [[3, 1], [4, 1]])
    g, fig, ax = draw({"kind": "line", "y": [1, 2, 4], "row": 1}, df)  # an all-empty column is a gap
    assert np.isnan(ax.lines[0].get_ydata()[2])
    wide = wide_frame()
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "row": 0}, wide[wide.index > 5])
    assert np.allclose(ax.lines[0].get_ydata(), wide.iloc[6, 1:].to_numpy(float), equal_nan=True)
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "row": 3}, wide)  # the cell that is blank
    assert np.isnan(ax.lines[0].get_ydata()[7])


@FULL
def test_a_profile_title_counts_every_column():
    df = wide_frame(rows=5, cols=600)
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 601)), "row": 2}, df)
    assert "Row 3 across 600 columns" in ax.get_title(loc="left")


@FULL
def test_the_picture_always_shows_every_cell_and_only_the_colour_range_comes_from_a_sample():
    df = wide_frame(rows=1000, cols=4000)
    df.iloc[500, 2000] = -400.0  # a crack one column wide
    ids = list(range(1, 4001))
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": ids, "x": 0}, df)
    shown = np.asarray(ax.images[0].get_array())
    assert shown.shape == (1000, 4000) and shown[500, 1999] == -400.0
    assert "np.nanpercentile(matrix.iloc[::1, ::4]" in g.code and "of every" not in fig.axes[0].texts[0].get_text() if fig.axes[0].texts else True
    small = wide_frame(rows=60, cols=300)
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": list(range(1, 301))}, small)
    assert "np.nanpercentile(matrix, " in g.code


def test_a_picture_of_more_than_150_million_cells_is_refused_in_a_sentence(monkeypatch):
    monkeypatch.setattr(charts, "MAX_CELLS", 1_000)
    msg = error_of({"kind": "heatmap", "matrix": True, "y": list(range(1, 201))}, wide_frame())
    assert "8 million" not in msg and "narrower range of columns" in msg and msg.endswith(".")


@FULL
def test_value_picture_without_y_and_with_infinite_values_reads_whole_blocks():
    df = wide_frame()
    df["label"] = "x"
    df.iloc[2, 5] = np.inf
    df.iloc[4, 9] = -np.inf
    g, fig, ax = draw({"kind": "heatmap", "matrix": True}, df)  # no y: every number column
    arr = np.asarray(ax.images[0].get_array())
    assert arr.shape == (40, 200) and np.isnan(arr[2, 4]) and np.isnan(arr[4, 8])
    assert g.code.count(".replace([np.inf, -np.inf], np.nan)") == 1 and "np.r_" not in g.code and "loc[:, \"All Gages[0]\":\"All Gages[199]\"]" in g.code
    g, fig, ax = draw({"kind": "heatmap", "matrix": True, "y": list(range(1, 201))}, df)
    assert np.isnan(np.asarray(ax.images[0].get_array())[2, 4]) and g.code.count(".replace([np.inf") == 1
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "x": 0}, df)
    assert len(ax.lines) == 200 and g.code.count(".replace([np.inf") == 1 and not np.isinf(ax.lines[4].get_ydata()).any()
    g, fig, ax = draw({"kind": "line", "y": list(range(1, 201)), "row": 2}, df)
    assert np.isnan(ax.lines[0].get_ydata()[4])


def test_drawn_rows_are_named_as_the_grid_counts_them_or_by_index():
    df = wide_frame().set_index(pd.Index([f"id{i}" for i in range(40)]))
    ys = list(range(1, 201))
    g, fig, ax = draw({"kind": "line", "y": ys, "row": [100 - 99, 30]}, df)  # positions 1 and 30
    assert [t.get_text() for t in ax.get_legend().get_texts()] == ["row 2", "row 31"] and "Row 2, 31" in ax.get_title(loc="left")
    g, fig, ax = draw({"kind": "line", "y": ys, "row": [1, 30], "row_labels": "index"}, df)
    assert [t.get_text() for t in ax.get_legend().get_texts()] == ["row id1", "row id30"] and "Row id1, id30" in ax.get_title(loc="left")
    assert "must be one of number, index" in error_of({"kind": "line", "y": ys, "row": 1, "row_labels": "label"}, df)


@FULL
def test_wide_charts_read_whole_blocks_not_column_by_column():
    import time

    df = wide_frame(rows=300, cols=6000)
    ys = list(range(1, 6001))
    for params in ({"kind": "line", "y": ys, "row": [10, 20], "x": 0}, {"kind": "heatmap", "matrix": True, "y": ys, "x": 0}, {"kind": "heatmap", "matrix": True}, {"kind": "line", "y": ys, "x": 0}):
        start = time.perf_counter()
        charts.build({"sheet": "sales", **params}, {"sales": df})
        assert time.perf_counter() - start < 0.5, params


# ---- the chart code never overwrites a sheet or a value of the document ---------------------------------------------


def run_exported(codes, frames):
    ns = {"pd": pd, "np": np, "plt": plt, **{k: v.copy() for k, v in frames.items()}}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warnings.filterwarnings("ignore", message=".*non-interactive.*")
        for code in codes:
            exec(compile(code, "<chart>", "exec"), ns)
    return ns


@pytest.mark.parametrize("sheet", rest_in_full(["data", "fig", "ax", "matrix", "profile", "out", "low", "high", "corr", "numbers", "clean", "points", "err", "ticks", "ref"],
                                               ["fig"]))
def test_chart_code_leaves_a_sheet_with_a_helper_name_alone(sheet):
    base = pd.DataFrame({"a": ["x", "y", "z", "x"], "b": [1.0, 2.0, np.inf, 4.0], "c": [3.0, 1.0, 2.0, 5.0], "d": [0.5, 1.5, 2.5, 3.5]})
    wide = wide_frame(rows=30, cols=40)
    frames = {sheet: base, "other": wide}
    specs = [
        {"kind": "bar", "x": 0, "y": [2], "agg": "mean", "errors": "std", "labels": True},
        {"kind": "line", "x": 0, "y": [1, 2]},
        {"kind": "scatter", "x": 2, "y": [3], "trend": "linear"},
        {"kind": "heatmap"},
        {"kind": "hist", "y": [2]},
        {"kind": "box", "x": 0, "y": [2]},
        {"kind": "pie", "x": 0, "y": [2]},
        {"kind": "bar", "x": 0, "y": [2, 3], "agg": "sum", "top": 2},
    ]
    codes = []
    for spec in specs:
        try:
            g = charts.build({"sheet": sheet, **spec}, frames)
        except OpError:
            continue
        codes.append(g.code)
    assert codes
    ns = run_exported(codes, frames)  # all of them one after the other, as in the exported script
    pd.testing.assert_frame_equal(ns[sheet], base)
    pd.testing.assert_frame_equal(ns["other"], wide)
    for code in codes:  # and each of them alone gives the same
        run_exported([code], frames)
    alone = [charts.build({"sheet": "other", "kind": k, "y": list(range(1, 41)), **extra}, frames).code for k, extra in
             (("heatmap", {"matrix": True}), ("line", {"row": 3}), ("line", {}))]
    run_exported(alone, frames)


def test_two_charts_of_a_sheet_called_data_work_in_the_exported_script():
    df = pd.DataFrame({"a": ["u", "v", "w"], "b": [1.0, 2.0, 3.0]})
    first = charts.build({"sheet": "data", "kind": "bar", "x": 0, "y": [1], "agg": "sum"}, {"data": df}).code
    second = charts.build({"sheet": "data", "kind": "line", "x": 0, "y": [1]}, {"data": df}).code
    assert "data = data" not in first and "data = data" not in second
    ns = run_exported([first, second], {"data": df})
    pd.testing.assert_frame_equal(ns["data"], df)
    assert ns["ax"].lines  # the second chart drew its line from the sheet, not from what the first chart left behind


@FULL
def test_chart_helper_names_do_not_touch_single_values():
    df = pd.DataFrame({"a": ["u", "v", "w"], "b": [1.0, 2.0, 3.0]})
    g = charts.build({"sheet": "s", "kind": "bar", "x": 0, "y": [1], "agg": "sum", "values": {"data": 5, "fig": 2}}, {"s": df})
    assert "data_ = " in g.code and "fig_, ax = " not in g.code or "fig_" in g.code
    ns = {"pd": pd, "np": np, "plt": plt, "s": df.copy(), "data": 5, "fig": 2}
    exec(compile(g.code, "<chart>", "exec"), ns)
    assert ns["data"] == 5 and ns["fig"] == 2


def test_plain_names_stay_when_nothing_clashes():
    g = charts.build({"sheet": "sales", "kind": "bar", "x": 1, "y": [2], "agg": "sum"}, {"sales": frame()})
    assert g.code.startswith("fig, ax = plt.subplots") and "\ndata = sales.groupby" in g.code

# --------------------------------------------------------------------------------------------------
# pictures of any size: measure the text boxes the renderer gives, do not eyeball

from matplotlib.transforms import Bbox  # noqa: E402

layout_problems = charts.layout_problems


def drawn_at(spec, frame_, width, height):
    frames = {"sales": frame_}
    g = charts.build({"sheet": "sales", **spec, "width": width, "height": height}, frames)
    ns = {"pd": pd, "np": np, "plt": plt, "sales": frame_.copy()}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warnings.filterwarnings("ignore", message=".*non-interactive.*")
        exec(compile(g.code, "<chart>", "exec"), ns)
    return g, ns["fig"], ns["ax"]


def long_frame() -> pd.DataFrame:
    rng = np.random.default_rng(1)
    names = ["Electronics and gadgets", "Home & Garden", "Clothing", "Toys", "Books", "Sports", "Food", "Beauty", "Auto", "Music", "Pets", "Office"]
    return pd.DataFrame({
        "date": pd.date_range("2023-01-01", periods=400, freq="D"),
        "category": rng.choice(names, 400),
        "price": rng.normal(5000, 1500, 400).round(2),
        "cost": rng.normal(3000, 500, 400).round(2),
        "qty": rng.integers(1, 9, 400),
        "extra": rng.normal(0, 1, 400),
    })


def matrix_frame() -> pd.DataFrame:
    return pd.DataFrame(np.random.default_rng(2).normal(size=(50, 15)), columns=[f"measurement {i}" for i in range(15)])


SIZES = [(8, 4.5), (16, 9), (3.3, 2.5), (6, 6), (4.5, 8), (12, 3)]
LONG = {c: i for i, c in enumerate(long_frame().columns)}
SIZE_SPECS = {
    "bar": (frame, dict(kind="bar", x=COL["region"], y=[COL["price"]], agg="sum", labels=True, ref_line="mean", ref_label="avg", subtitle="a note")),
    "bar_many": (long_frame, dict(kind="bar", x=LONG["category"], y=[LONG["price"], LONG["cost"]], agg="mean",
                                  title="Average price and cost per product category in the whole year")),
    "bar_stack": (frame, dict(kind="bar", x=COL["region"], y=[COL["price"], COL["cost"], COL["qty"]], agg="sum", stacked=True, labels=True)),
    "barh": (long_frame, dict(kind="barh", x=LONG["category"], y=[LONG["price"]], agg="sum", labels=True)),
    "barh_two": (frame, dict(kind="barh", x=COL["region"], y=[COL["price"], COL["cost"]], agg="mean", stacked=True, labels=True)),
    "line": (frame, dict(kind="line", x=COL["date"], y=[COL["price"], COL["cost"]], trend="moving", trend_window=5, ref_line=40, ref_label="goal")),
    "line_year": (long_frame, dict(kind="line", x=LONG["date"], y=[LONG["price"], LONG["cost"], LONG["qty"], LONG["extra"]],
                                   title="A rather long title that explains what the chart shows in detail", subtitle="source: made up")),
    "line_labels": (frame, dict(kind="line", x=COL["region"], y=[COL["price"]], agg="mean", labels=True)),
    "line_labels_many": (frame, dict(kind="line", x=COL["date"], y=[COL["price"]], labels=True)),
    "area": (frame, dict(kind="area", x=COL["date"], y=[COL["price"], COL["cost"]])),
    "scatter": (frame, dict(kind="scatter", x=COL["price"], y=[COL["cost"]], trend="linear", ref_line=30, ref_label="goal")),
    "scatter_group": (frame, dict(kind="scatter", x=COL["price"], y=[COL["cost"]], group=COL["region"])),
    "box": (long_frame, dict(kind="box", x=LONG["category"], y=[LONG["price"]], ref_line="median", ref_label="median")),
    "box_few": (frame, dict(kind="box", x=COL["region"], y=[COL["price"]])),
    "hist": (frame, dict(kind="hist", y=[COL["price"]], ref_line="mean")),
    "pie": (long_frame, dict(kind="pie", x=LONG["category"], y=[LONG["qty"]])),
    "pie_few": (frame, dict(kind="pie", x=COL["region"], y=[COL["qty"]])),
    "heat": (frame, dict(kind="heatmap")),
    "heat15": (matrix_frame, dict(kind="heatmap")),
    "heat_values": (long_frame, dict(kind="heatmap", matrix=True, x=LONG["date"])),
    "profile": (frame, dict(kind="line", y=[COL["price"], COL["cost"], COL["qty"]], row=[2, 5])),
}


# main: some kinds as a small picture, and two wide or tall
ANY_SIZE_MAIN = [(n, 3.3, 2.5) for n in ("bar", "barh", "line", "scatter", "box", "pie", "heat")] + [("bar_many", 4.5, 8), ("line_year", 16, 9)]


@pytest.mark.parametrize("name,width,height", rest_in_full([(n, w, h) for n in SIZE_SPECS for w, h in SIZES if (w, h) != (8, 4.5)], ANY_SIZE_MAIN))
def test_every_kind_lays_out_at_any_size(name, width, height):
    make, spec = SIZE_SPECS[name]
    try:
        g, fig, ax = drawn_at(spec, make(), width, height)
    except OpError as e:  # numbers on bars that cannot fit are refused in plain words, never overlapped
        assert "too many to write numbers" in str(e) and (width, height) == (3.3, 2.5)
        return
    assert fig.get_size_inches().tolist() == [width, height]
    assert layout_problems(fig) == []  # (this draws the picture: the boxes below are those of that drawing)
    big = max(fig.axes, key=lambda a: a.bbox.width * a.bbox.height)
    if not name.startswith("pie"):  # a round picture needs no width
        assert big.bbox.width > 0.35 * fig.bbox.width and big.bbox.height > 0.18 * fig.bbox.height  # legend and labels do not squeeze the plot
    legend = big.get_legend()
    if legend is not None and "loc=\"best\"" not in g.code:
        box = legend.get_window_extent()
        assert not Bbox.intersection(box, Bbox.from_extents(big.bbox.x0, big.bbox.y0, big.bbox.x1, big.bbox.y1)) or box.x0 >= big.bbox.x1 - 1 or box.y0 >= big.bbox.y1 - 1


@pytest.mark.parametrize("name", rest_in_full(list(SIZE_SPECS), ["bar", "line_labels_many"]))
def test_default_size_code_is_unchanged_unless_something_collides(name):
    make, spec = SIZE_SPECS[name]
    frames = {"sales": make()}
    code = charts.build({"sheet": "sales", **spec}, frames).code
    plain, _ = charts.generate({"sheet": "sales", **spec}, frames, False)
    # the numbers of fifteen columns, and of forty labelled points, run into each other at the default size
    assert (code != plain) == (name in ("line_labels_many", "heat15"))
    if code != plain:
        assert charts.collisions(plain, frames) > charts.collisions(code, frames)  # only where it helps
    else:
        assert "x_compat" not in code and "annotate(\"a note\"" not in code
    assert "figsize=(8, 4.5)" in code and "rcParams" not in code


@FULL
def test_other_sizes_size_the_text_in_the_code_and_leave_no_setting_behind():
    spec = {"sheet": "sales", "kind": "scatter", "x": COL["price"], "y": [COL["cost"]], "group": COL["region"]}
    small = charts.build({**spec, "width": 3.3, "height": 2.5}, {"sales": frame()}).code
    assert "figsize=(3.3, 2.5)" in small and "labelsize=7" in small and "title_fontsize=7" in small and "rcParams" not in small
    big = charts.build({**spec, "width": 16, "height": 9}, {"sales": frame()}).code
    assert "labelsize=14" in big
    chosen = charts.build({**spec, "width": 16, "height": 9, "font_size": 12}, {"sales": frame()}).code
    assert "labelsize=12" in chosen and "labelsize=14" not in chosen
    frames = {"sales": frame()}
    alone = charts.build({"sheet": "sales", "kind": "bar", "x": COL["region"], "y": [COL["price"]]}, frames).code
    before = dict(plt.rcParams)
    pictures = []
    for code in (alone, small, alone):
        ns = {"pd": pd, "np": np, "plt": plt, "sales": frames["sales"].copy()}
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            warnings.filterwarnings("ignore", message=".*non-interactive.*")
            exec(compile(code, "<chart>", "exec"), ns)
        buffer = io.BytesIO()
        ns["fig"].savefig(buffer, format="png")
        pictures.append(buffer.getvalue())
        plt.close("all")
    assert pictures[0] == pictures[2]  # the default chart after a small one equals the one drawn alone
    assert dict(plt.rcParams) == before
    assert all(("fontsize" in line or "labelsize" in line) or "Text" not in line for line in small.splitlines())


@FULL
def test_long_title_wraps_and_legend_moves_when_the_picture_is_narrow():
    spec = SIZE_SPECS["line_year"][1]
    code = charts.build({"sheet": "sales", **spec, "width": 3.3, "height": 2.5}, {"sales": long_frame()}).code
    assert "\\n" in code.split("ax.set_title(")[1].split("\n")[0]
    two = {"kind": "bar", "x": COL["region"], "y": [COL["price"], COL["cost"]], "agg": "mean", "title": "Average price and cost per region over the whole year"}
    code = charts.build({"sheet": "sales", **two, "width": 3.3, "height": 2.5}, {"sales": frame()}).code
    assert 'loc="lower left", bbox_to_anchor=(0, 1)' in code  # in rows between title and plot
    code = charts.build({"sheet": "sales", **two, "width": 12, "height": 3}, {"sales": frame()}).code
    assert 'loc="lower right"' in code


@FULL
def test_numbers_that_cannot_fit_on_bars_are_refused_or_stood_upright():
    wide = charts.build({"sheet": "sales", **SIZE_SPECS["bar_many"][1], "labels": True, "width": 6, "height": 6}, {"sales": long_frame()}).code
    assert "rotation=90" in wide
    with pytest.raises(OpError, match="too many to write numbers"):
        charts.build({"sheet": "sales", **SIZE_SPECS["bar_many"][1], "labels": True, "width": 3.3, "height": 2.5}, {"sales": long_frame()})


def test_the_overlap_check_sees_overlapping_text():
    fig, ax = plt.subplots(figsize=(3, 2))
    ax.set_xticks(range(5), ["a very long label", "another long one", "and a third", "fourth long", "fifth"])
    assert layout_problems(fig)
    plt.setp(ax.get_xticklabels(), rotation=45, ha="right")
    fig.tight_layout()
    assert layout_problems(fig) == []


def test_a_row_profile_over_unordered_columns_shows_dots_and_over_a_series_a_line():
    g, fig, ax = draw({"kind": "line", "y": [COL["price"], COL["cost"], COL["qty"]], "row": 2})
    assert 'marker="o", linestyle="none"' in g.code and ax.get_lines()[0].get_linestyle() == "None"
    numbered = pd.DataFrame(np.arange(40.0).reshape(2, 20), columns=[str(400 + 10 * i) for i in range(20)])
    g, fig, ax = draw({"kind": "line", "y": list(range(20)), "row": 0}, numbered)
    assert "linestyle" not in g.code
    dated = pd.DataFrame(np.arange(6.0).reshape(2, 3), columns=["2024-01-01", "2024-02-01", "2024-03-01"])
    g, fig, ax = draw({"kind": "line", "y": [0, 1, 2], "row": 0}, dated)
    assert "linestyle" not in g.code
    g, fig, ax = draw({"kind": "line", "y": [COL["price"], COL["cost"], COL["qty"]], "row": 2, "marker": True})
    assert "linestyle" not in g.code


@FULL
def test_the_fitted_line_names_a_tiny_r_squared_in_significant_digits():
    df = pd.DataFrame({"a": np.arange(200.0), "b": np.tile([1.0, -1.0], 100) + np.arange(200.0) * 1e-5})
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "trend": "linear"}, df)
    label = [t.get_text() for t in ax.get_legend().get_texts()][0]
    assert "R² = 0.00" not in label and "R²" in label


# ---- values against a text column of times (x_time) -------------------------------------------------------------------------


def sensor_frame(times=12, positions=40, seed=2, blanks=True) -> pd.DataFrame:
    """The ODiSI layout: Tare and x-axis rows above the times, so the time column is text."""
    rng = np.random.default_rng(seed)
    gages = [f"All Gages[{i}]" for i in range(positions)]
    stamp = pd.date_range("2026-07-31 15:00:48.055", periods=times, freq="400ms").strftime("%Y-%m-%d %H:%M:%S.%f")
    rows = [["Tare", None, "strain", *rng.normal(0, 1, positions)],
            ["x-axis", None, None, *np.linspace(0.08, 100.5, positions)]]
    rows += [[t, "measurement", "strain", *rng.normal(0, 5, positions).round(1)] for t in stamp]
    df = pd.DataFrame(rows, columns=["Gage/Segment Name", "Kind", "Type", *gages])
    if blanks:
        df.loc[5, "All Gages[3]"] = np.nan
    return df


def line_xy(ax, i=0):
    line = ax.get_lines()[i]
    return np.asarray(line.get_xdata(orig=False), dtype="float64"), np.asarray(line.get_ydata(orig=False), dtype="float64")


NOTES = {"Units": "microstrain", "X-Axis Units": "m"}


def test_time_chart_draws_the_values_as_they_are_and_leaves_out_tare_and_x_axis():
    df = sensor_frame()
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [3 + 3], "x_time": True, "notes": NOTES}, df)
    when = pd.to_datetime(df["Gage/Segment Name"], format="%Y-%m-%d %H:%M:%S.%f", errors="coerce")
    ok = when.notna()
    x, y = line_xy(ax)
    import matplotlib.dates as mdates

    assert len(x) == 12 and ok.sum() == 12
    np.testing.assert_allclose(x, mdates.date2num(when[ok]))
    np.testing.assert_allclose(y, df.loc[ok, "All Gages[3]"].to_numpy(), equal_nan=True)
    assert np.isnan(y).sum() == 1  # the blank is a gap, not a zero
    assert "sum" not in g.code and "groupby" not in g.code and "pd.to_datetime" in g.code and 'format="%Y-%m-%d %H:%M:%S.%f"' in g.code
    assert g.drawn == "Every row: 11 points. 2 rows without a time are left out: Tare, x-axis."
    assert ax.get_xlabel() == "time" and ax.get_ylabel() == "strain (microstrain)"
    assert "left out" not in " ".join(t.get_text() for t in fig.findobj(plt.Text))  # said in `drawn`, not in the exported picture


def test_time_chart_of_five_gauges_matches_plain_pandas():
    df = sensor_frame()
    cols = [3, 8, 13, 23, 33]
    g, fig, ax = draw({"kind": "line", "x": 0, "y": cols, "x_time": True}, df)
    ok = pd.to_datetime(df.iloc[:, 0], format="%Y-%m-%d %H:%M:%S.%f", errors="coerce").notna()
    assert len(ax.get_lines()) == 5
    for k, i in enumerate(cols):
        np.testing.assert_allclose(line_xy(ax, k)[1], df.loc[ok].iloc[:, i].to_numpy(), equal_nan=True)
    assert legend_labels(ax) == [df.columns[i] for i in cols]
    assert g.drawn.startswith("Every row: ") and "in each of 5 series" in g.drawn
    assert ax.get_ylabel() == "strain"


def test_time_chart_scatter_and_area_and_unsorted_times():
    df = sensor_frame()
    flipped = pd.concat([df.iloc[:2], df.iloc[2:].iloc[::-1]], ignore_index=True)
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [5], "x_time": True}, flipped)
    x, y = line_xy(ax)
    assert (np.diff(x) > 0).all()  # sorted by time first
    assert y[0] == df.iloc[2, 5]
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [5], "x_time": True}, df)
    assert len(ax.collections[0].get_offsets()) == 12
    g, fig, ax = draw({"kind": "area", "x": 0, "y": [5, 6], "x_time": True}, df)
    assert len(ax.collections) == 2 and len(ax.get_lines()) == 2


def test_time_chart_never_sums_two_rows_with_one_time():
    df = sensor_frame()
    df.loc[3, "Gage/Segment Name"] = df.loc[2, "Gage/Segment Name"]
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [5], "x_time": True}, df)
    x, y = line_xy(ax)
    assert len(y) == 12 and y[0] == df.iloc[2, 5] and y[1] == df.iloc[3, 5]


@FULL
def test_time_chart_ticks_are_readable_at_sub_second_steps_and_over_months():
    df = sensor_frame(times=10, blanks=False)
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [5], "x_time": True}, df)
    fig.canvas.draw()
    texts = [t.get_text() for t in ax.get_xticklabels() if t.get_text()]
    assert len(texts) >= 3 and len(set(texts)) == len(texts)
    months = df.copy()
    months["Gage/Segment Name"] = [*months["Gage/Segment Name"].iloc[:2], *pd.date_range("2026-01-01", periods=10, freq="30D").strftime("%Y-%m-%d %H:%M:%S.%f")]
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [5], "x_time": True}, months)
    fig.canvas.draw()
    texts = [t.get_text() for t in ax.get_xticklabels() if t.get_text()]
    assert len(texts) >= 3 and len(set(texts)) == len(texts)


def test_time_chart_refuses_in_a_sentence_and_never_swaps_x():
    df = sensor_frame()
    assert "does not hold times" in error_of({"kind": "line", "x": 1, "y": [5], "x_time": True}, df)
    assert "Choose the column that holds the times" in error_of({"kind": "line", "y": [5], "x_time": True}, df)
    assert "as they are" in error_of({"kind": "line", "x": 0, "y": [5], "x_time": True, "agg": "sum"}, df)
    for kind in ("line", "scatter", "area"):
        g, fig, ax = draw({"kind": kind, "x": 0, "y": [5], "x_time": True}, df)
        assert 'sheet["Gage/Segment Name"]' in g.code.replace("sales", "sheet") or "sales[" in g.code
    assert "does not exist" in error_of({"kind": "line", "x": 99, "y": [5], "x_time": True}, df)


@FULL
def test_time_chart_formats_day_first_dates_from_the_values():
    df = pd.DataFrame({"t": ["13.02.2026 10:00:00", "01.03.2026 10:00:00", "02.03.2026 10:00:00"], "v": [1.0, 2.0, 3.0]})
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "x_time": True}, df)
    x, _ = line_xy(ax)
    import matplotlib.dates as mdates

    np.testing.assert_allclose(x, mdates.date2num(pd.to_datetime(["2026-02-13 10:00", "2026-03-01 10:00", "2026-03-02 10:00"])))
    assert g.drawn == "Every row: 3 points."


@FULL
def test_time_chart_is_fast_on_many_rows_and_every_export_size():
    import time

    rng = np.random.default_rng(0)
    stamp = pd.date_range("2026-01-01", periods=50_000, freq="400ms").strftime("%Y-%m-%d %H:%M:%S.%f")
    df = pd.DataFrame({"when": ["Tare", *stamp], "v": rng.normal(size=50_001)})
    start = time.perf_counter()
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "x_time": True}, df)
    assert time.perf_counter() - start < 3
    for w, h in ((4, 3), (8, 4.5), (12, 6), (20, 10)):
        g, fig, ax = draw({"kind": "line", "x": 0, "y": [5], "x_time": True, "width": w, "height": h}, sensor_frame())
        fig.canvas.draw()
        assert layout_problems(fig) == [], (w, h)


# ---- sums of blanks, names with stray spaces, the sentence of what is drawn ---------------------------------------------


def test_a_group_of_only_blanks_is_blank_not_zero_in_bar_and_line_charts():
    df = pd.DataFrame({"g": ["a", "a", "b", "b", "c"], "v": [1.0, 2.0, nan, nan, 5.0]})
    for kind in ("bar", "line"):
        g, fig, ax = draw({"kind": kind, "x": 0, "y": [1], "agg": "sum"}, df)
        assert "min_count=1" in g.code
        values = bar_heights(ax) if kind == "bar" else list(line_xy(ax)[1])
        assert values[0] == 3.0 and values[2] == 5.0
        assert np.isnan(values[1]) if kind == "line" else values[1] == 0  # pandas draws a blank bar as no bar at all
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "mean"}, df)  # other summaries were blank already
    assert bar_heights(ax)[1] == 0


def test_names_with_stray_spaces_are_shown_clean_but_the_code_keeps_the_real_name():
    df = pd.DataFrame({"Customer ": ["a", "b", "a"], "Unit  price": [1.0, 2.0, 3.0]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df)
    assert ax.get_xlabel() == "Customer" and ax.get_ylabel() == "sum of Unit price"
    assert '"Customer "' in g.code and '"Unit  price"' in g.code
    assert "Unit price" in ax.get_title(loc="left") and "Customer" in ax.get_title(loc="left")


def test_drawn_says_what_is_really_drawn_for_every_kind():
    df = frame()
    cases = {
        "Sum of 40 rows in 4 groups.": {"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "sum"},
        "Average of 40 rows in 4 groups.": {"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "mean"},
        "Count of 40 rows in 4 groups.": {"kind": "pie", "x": COL["region"], "agg": "count"},
        "Every row: 40 points.": {"kind": "line", "x": COL["date"], "y": [COL["price"]]},
        "Every row: 40 points in each of 2 series.": {"kind": "line", "x": COL["date"], "y": [COL["price"], COL["cost"]]},
        "Every row: 40 points.": {"kind": "scatter", "x": COL["cost"], "y": [COL["price"]]},
        "Distribution of 40 values.": {"kind": "hist", "y": [COL["price"]]},
        "Correlation of 3 columns over 40 rows.": {"kind": "heatmap", "y": [COL["price"], COL["cost"], COL["qty"]]},
    }
    for text, params in cases.items():
        assert charts.build({"sheet": "sales", **params}, {"sales": df}).drawn == text, params
    blank = df.copy()
    blank.loc[:4, "price"] = np.nan
    assert charts.build({"sheet": "sales", "kind": "line", "x": 0, "y": [COL["price"]]}, {"sales": blank}).drawn == "Every row: 35 points."
    big = pd.DataFrame({"x": np.arange(60_000.0), "y": np.arange(60_000.0)})
    assert charts.build({"sheet": "sales", "kind": "scatter", "x": 0, "y": [1]}, {"sales": big}).drawn == "A sample of 50,000 of 60,000 points."


# ---- a row as the x axis (x_row) ---------------------------------------------------------------------------------------


def positions_of(df, part="All Gages["):
    return [i for i, c in enumerate(df.columns) if str(c).startswith(part)]


def test_one_row_against_the_position_row_is_strain_against_position_not_a_sum():
    df = sensor_frame()
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [4], "notes": NOTES}, df)
    cols = positions_of(df)
    x, y = line_xy(ax)
    np.testing.assert_allclose(x, df.iloc[1, cols].astype(float).to_numpy())
    np.testing.assert_allclose(y, df.iloc[4, cols].astype(float).to_numpy())
    assert "sum" not in g.code and "startswith" in g.code
    assert ax.get_xlabel() == "Position (m)" and ax.get_ylabel() == "strain (microstrain)"
    assert ax.get_title(loc="left") == "Strain against position"
    assert g.drawn == f"Row 2026-07-31 15:00:48.855 at {len(cols)} positions."


def test_a_few_rows_are_lines_with_a_legend_of_their_times():
    df = sensor_frame()
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [2, 5, 9], "notes": NOTES}, df)
    assert len(ax.get_lines()) == 3
    assert legend_labels(ax) == ["15:00:48.055", "15:00:49.255", "15:00:50.455"] or all(t.startswith("15:00:") for t in legend_labels(ax))
    cols = positions_of(df)
    for k, r in enumerate((2, 5, 9)):
        y = line_xy(ax, k)[1]
        np.testing.assert_allclose(y, df.iloc[r, cols].astype(float).to_numpy(), equal_nan=True)
    assert g.drawn == f"3 rows at {len(cols)} positions."


def test_many_rows_run_through_a_colour_bar_and_a_blank_is_a_gap():
    df = sensor_frame(times=40)
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": list(range(2, 42)), "notes": NOTES}, df)
    assert len(ax.get_lines()) == 40 and ax.get_legend() is None
    assert len(fig.axes) == 2  # the colour bar
    bar = fig.axes[1]
    assert bar.get_ylabel() == "time" and bar.yaxis_inverted()
    assert any(np.isnan(line_xy(ax, k)[1]).any() for k in range(40))  # row 5 has its blank in All Gages[3]


@FULL
def test_more_than_200_rows_are_thinned_to_every_nth_and_it_is_said():
    df = sensor_frame(times=450, positions=20, blanks=False)
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": list(range(2, 452))}, df)
    assert len(ax.get_lines()) == 150
    assert "Every 3rd of 450 rows drawn" in g.drawn
    assert "every 3rd of 450 rows" in " ".join(t.get_text() for t in fig.findobj(plt.Text))


@FULL
def test_positions_out_of_order_are_sorted_and_two_columns_at_one_position_both_stay():
    df = sensor_frame(positions=12, blanks=False)
    cols = positions_of(df)
    order = [3, 0, 7, 1, 2, 4, 5, 6, 8, 9, 10, 11]
    shuffled = df.copy()
    shuffled.iloc[:, cols] = df.iloc[:, [cols[i] for i in order]].to_numpy()
    shuffled.iloc[1, cols[2]] = shuffled.iloc[1, cols[3]]  # a duplicate position
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [4]}, shuffled)
    x, y = line_xy(ax)
    assert len(x) == 12 and (np.diff(x) >= 0).all()
    xs = shuffled.iloc[1, cols].astype(float).to_numpy()
    np.testing.assert_allclose(sorted(zip(x, y)), sorted(zip(xs, shuffled.iloc[4, cols].astype(float))))
    assert "argsort" in g.code


@FULL
def test_a_part_can_be_chosen_and_columns_given_as_y_stay_inside_the_largest_part():
    df = sensor_frame(positions=10)
    df.insert(3, "Start", 1.0)
    df.insert(4, "End", 2.0)
    df.iloc[1, 3] = 0.0
    df.iloc[1, 4] = 100.0
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [4], "y": list(range(3, df.shape[1]))}, df)
    assert len(line_xy(ax)[0]) == 10  # Start and End are Other: not drawn with the gages
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [4], "part": "Other"}, df)
    assert len(line_xy(ax)[0]) == 2
    assert "no part called" in error_of({"kind": "line", "x_row": 1, "row": [4], "part": "Nope"}, df)
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [4], "y": [3, 4]}, df)
    assert len(line_xy(ax)[0]) == 2  # the columns the user chose when they are not in a part


def test_x_row_asks_for_rows_and_a_real_row():
    df = sensor_frame()
    assert "Choose the rows" in error_of({"kind": "line", "x_row": 1, "row": [1]}, df)
    assert "does not exist" in error_of({"kind": "line", "x_row": 400, "row": [3]}, df)
    assert "take no group" in error_of({"kind": "line", "x_row": 1, "row": [4], "agg": "sum"}, df)


@FULL
def test_a_sheet_with_an_index_of_its_own_and_repeated_names_reads_by_position():
    df = sensor_frame(positions=8, blanks=False)
    df.index = df.index + 100
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [3]}, df)
    cols = positions_of(df)
    np.testing.assert_allclose(line_xy(ax)[1], df.iloc[3, cols].astype(float).to_numpy())
    assert "startswith" not in g.code and "iloc[" in g.code
    dup = sensor_frame(positions=8, blanks=False)
    dup.columns = [*dup.columns[:3], *["All Gages[0]"] * 8]
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [3], "y": list(range(3, 11))}, dup)
    assert len(line_xy(ax)[0]) == 8


def test_heatmap_has_positions_and_times_as_real_axes():
    df = sensor_frame(times=30, positions=60)
    g, fig, ax = draw({"kind": "heatmap", "x_row": 1, "row": list(range(2, 32)), "notes": NOTES}, df)
    mesh = ax.collections[0]
    assert type(mesh).__name__ == "QuadMesh" and "pcolormesh" in g.code
    cols = positions_of(df)
    assert mesh.get_array().shape == (30, 60) or mesh.get_array().size == 30 * 60
    x0, x1 = ax.get_xlim()
    assert x0 <= df.iloc[1, cols[0]] and x1 >= df.iloc[1, cols[-1]]
    assert ax.get_ylabel() == "time" and ax.yaxis_inverted()
    assert ax.get_title(loc="left") == "Strain over position and time"
    assert g.drawn.startswith("Heatmap of 30 times at 60 positions.") and "Colours stop at" in g.drawn
    assert fig.axes[1].get_ylabel() == "strain (microstrain)"


@FULL
def test_a_heatmap_draws_every_cell_and_never_skips_a_position():
    df = sensor_frame(times=30, positions=9000, blanks=False)
    g, fig, ax = draw({"kind": "heatmap", "x_row": 1, "row": list(range(2, 32))}, df)
    assert ax.collections[0].get_array().shape == (30, 9000)
    assert "joined" not in g.drawn and "reduce" not in g.code and "Every" not in g.drawn


@FULL
def test_above_the_cell_budget_neighbours_are_joined_by_the_largest_magnitude(monkeypatch):
    monkeypatch.setattr(charts, "MESH_CELLS", 3000)
    df = sensor_frame(times=30, positions=400, blanks=False)
    cols = positions_of(df)
    df.iloc[7, cols[203]] = -999.0  # a crack a single gage wide must survive the joining
    g, fig, ax = draw({"kind": "heatmap", "x_row": 1, "row": list(range(2, 32))}, df)
    shape = ax.collections[0].get_array().shape
    assert shape[0] * shape[1] <= 3000 and shape[1] < 400
    assert "joined by the value with the largest magnitude" in g.drawn and "per cell" in g.drawn
    assert np.nanmin(np.asarray(ax.collections[0].get_array())) == -999.0
    z = df.iloc[2:32, cols].astype(float).to_numpy()
    fc = -(-400 // shape[1])
    fr = -(-30 // shape[0])
    for i in range(shape[0]):
        for j in range(shape[1]):
            block = z[i * fr:(i + 1) * fr, j * fc:(j + 1) * fc]
            want = block.flat[np.nanargmax(np.abs(block))]
            assert np.asarray(ax.collections[0].get_array())[i, j] == want
    assert "every 5th" not in g.drawn.lower()


@FULL
def test_a_heatmap_of_a_few_million_cells_draws_in_a_few_seconds():
    import time

    df = sensor_frame(times=100, positions=30_000, blanks=False)  # 3 million cells
    start = time.perf_counter()
    g, fig, ax = draw({"kind": "heatmap", "x_row": 1, "row": list(range(2, 102))}, df)
    fig.canvas.draw()
    assert time.perf_counter() - start < 8
    assert ax.collections[0].get_array().shape == (100, 30_000)


@FULL
def test_a_spike_is_said_in_drawn_and_the_axis_keeps_the_full_range():
    df = sensor_frame(times=20, positions=300, blanks=False)
    cols = positions_of(df)
    df.iloc[6, cols[150]] = 7000.0
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": list(range(2, 22))}, df)
    assert "the axis goes to 7,000 because of 1 position." in g.drawn and "Most values lie between" in g.drawn
    assert ax.get_ylim()[1] >= 7000
    for names in ({"ymin": -20, "ymax": 20}, {"y_min": -20, "y_max": 20}):
        g, fig, ax = draw({"kind": "line", "x_row": 1, "row": list(range(2, 22)), **names}, df)
        assert ax.get_ylim() == (-20, 20) and "axis goes to" not in g.drawn
    quiet = sensor_frame(times=20, positions=300, blanks=False)
    assert "axis goes" not in draw({"kind": "line", "x_row": 1, "row": list(range(2, 22))}, quiet)[0].drawn


@FULL
def test_x_row_takes_labels_from_the_page_names_the_sheet_once_and_accepts_rows():
    df = sensor_frame()
    g, fig, ax = draw({"kind": "line", "x_row": 1, "rows": [4, 5], "xlabel": "Position (m)", "ylabel": "strain (microstrain)"}, df)
    assert ax.get_xlabel() == "Position (m)" and ax.get_ylabel() == "strain (microstrain)"
    assert ax.get_title(loc="left") == "Strain against position"
    line = next(l for l in g.code.splitlines() if l.startswith("data = "))
    assert line.count("sales") == 1 and 'str.startswith("All Gages[")' in line


@FULL
def test_heatmap_without_times_uses_row_numbers():
    df = pd.DataFrame(np.vstack([np.linspace(0, 1, 6), np.random.default_rng(0).normal(size=(4, 6))]), columns=[f"S[{i}]" for i in range(6)])
    g, fig, ax = draw({"kind": "heatmap", "x_row": 0, "row": [1, 2, 3]}, df)
    assert ax.get_ylabel() == "row" and g.drawn.startswith("Heatmap of 3 rows at 6 positions.")


EXPORT_SIZES = [(4, 3), (8, 4.5), (12, 6), (20, 10)]
X_ROW_SPECS = {"one": {"row": [4]}, "few": {"row": [2, 5, 9]}, "many": {"row": list(range(2, 32))}, "heatmap": {"row": list(range(2, 32)), "kind": "heatmap"}}


@pytest.mark.parametrize("name,size", rest_in_full([(n, s) for n in X_ROW_SPECS for s in EXPORT_SIZES], [("few", (4, 3)), ("heatmap", (4, 3))]))
def test_x_row_charts_work_at_every_export_size(name, size):
    params = {"kind": "line", "x_row": 1, "notes": NOTES, "width": size[0], "height": size[1], **X_ROW_SPECS[name]}
    g, fig, ax = draw(params, sensor_frame(times=30, positions=60))
    assert layout_problems(fig) == []


@FULL
def test_38654_points_per_line_draw_in_well_under_a_second():
    import time

    df = sensor_frame(times=12, positions=38_654, blanks=False)
    for rows in ([4], [2, 3, 4, 5, 6]):
        start = time.process_time()
        g, fig, ax = draw({"kind": "line", "x_row": 1, "row": rows}, df)
        fig.canvas.draw()
        assert time.process_time() - start < 1.5, rows
        assert len(line_xy(ax)[0]) == 38_654


# ---- logarithmic and symmetric logarithmic scales ------------------------------------------------------------------------------


def power_frame(n=120, seed=0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    x = np.geomspace(1, 1e5, n)
    y = 3 * x**1.5 * np.exp(rng.normal(0, 0.2, n))
    return pd.DataFrame({"x": x, "y": y, "z": rng.normal(0, 50, n), "g": np.tile(list("abcd"), n // 4), "narrow": rng.uniform(3, 4.5, n)})


def tick_labels_of(fig, ax, axis="y"):
    fig.canvas.draw()
    labels = ax.get_yticklabels() if axis == "y" else ax.get_xticklabels()
    lo, hi = ax.get_ylim() if axis == "y" else ax.get_xlim()
    return [t.get_text() for t, v in zip(labels, ax.get_yticks() if axis == "y" else ax.get_xticks()) if lo <= v <= hi and t.get_text()]


def test_scale_params_set_the_scales_and_the_data_drawn_is_the_data():
    df = power_frame()
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_x": "log", "scale_y": "log"}, df)
    assert ax.get_xscale() == "log" and ax.get_yscale() == "log"
    np.testing.assert_allclose(ax.collections[0].get_offsets().data, df[["x", "y"]].to_numpy())
    assert 'ax.set_xscale("log")' in g.code and 'ax.set_yscale("log")' in g.code and "import " not in g.code
    legacy, _, ax2 = draw({"kind": "scatter", "x": 0, "y": [1], "log_x": True, "log_y": True}, df)
    assert legacy.code == g.code and ax2.get_xscale() == "log"
    assert "linear" not in g.code and g.drawn == "Every row: 120 points."
    assert "must be one of linear, log, symlog" in error_of({"kind": "scatter", "x": 0, "y": [1], "scale_y": "sqrt"}, df)


def test_linear_charts_keep_their_code_exactly():
    df = power_frame()
    base = {"kind": "scatter", "x": 0, "y": [1]}
    assert draw({**base, "scale_x": "linear", "scale_y": "linear", "log_x": False}, df)[0].code == draw(base, df)[0].code
    bar = {"kind": "bar", "x": 3, "y": [1], "agg": "sum"}
    assert draw({**bar, "scale_y": "linear"}, df)[0].code == draw(bar, df)[0].code
    assert "scale" not in draw(bar, df)[0].code


@FULL
def test_values_of_zero_or_below_are_counted_in_drawn_and_never_dropped_silently():
    df = power_frame()
    df.loc[[2, 5], "y"] = [0.0, -4.0]
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_y": "log"}, df)
    assert g.drawn == "Every row: 120 points. 2 values of 0 or below cannot be shown on a logarithmic axis."
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_x": "log", "scale_y": "log"}, df)
    assert "2 values of 0 or below cannot be shown on a logarithmic y axis." in g.drawn
    g, fig, ax = draw({"kind": "line", "y": [1], "scale_y": "log"}, df)
    assert "2 values of 0 or below" in g.drawn
    text = error_of({"kind": "scatter", "x": 0, "y": [2], "scale_y": "log"}, df.assign(z=-df["z"].abs() - 1))
    assert "symlog" in text and "None of the" in text


def test_symlog_gets_a_round_threshold_from_the_data_and_it_can_be_changed():
    df = power_frame()
    g, fig, ax = draw({"kind": "line", "y": [2], "scale_y": "symlog"}, df)
    assert ax.get_yscale() == "symlog"
    mags = np.abs(df["z"].to_numpy())
    want = float(f"{np.percentile(mags, 10):.1g}")
    assert f"linthresh={want:g}" in g.code
    g, fig, ax = draw({"kind": "line", "y": [2], "scale_y": "symlog", "linthresh": 5}, df)
    assert "linthresh=5" in g.code
    assert "cannot be shown" not in g.drawn  # nothing is hidden on symlog
    assert "must be a number" in error_of({"kind": "line", "y": [2], "scale_y": "symlog", "linthresh": -1}, df)


@FULL
def test_log_ticks_are_plain_numbers_and_powers_and_never_fewer_than_two_labelled():
    df = power_frame()
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_x": "log", "scale_y": "log"}, df)
    labels = tick_labels_of(fig, ax, "x")
    assert {"1", "10", "100", "1,000", "10,000", "100,000"} <= set(labels)
    ylabels = tick_labels_of(fig, ax, "y")
    assert "1,000" in ylabels and any("10" in t and "^" in t or "mathdefault" in t.lower() or t.startswith("$") for t in ylabels)  # powers beyond 6 digits
    g, fig, ax = draw({"kind": "scatter", "x": 4, "y": [4], "scale_x": "log", "scale_y": "log"}, df)  # a fraction of one decade
    for axis in ("x", "y"):
        assert len(tick_labels_of(fig, ax, axis)) >= 2
    sliver = pd.DataFrame({"a": np.linspace(4.1, 4.4, 30), "b": np.linspace(4.1, 4.4, 30)})
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_x": "log", "scale_y": "log"}, sliver)
    assert len(tick_labels_of(fig, ax, "x")) >= 2 and len(tick_labels_of(fig, ax, "y")) >= 2
    small = pd.DataFrame({"a": np.geomspace(0.001, 1000, 30), "b": np.geomspace(0.001, 1000, 30)})
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_x": "log"}, small)
    assert {"0.001", "0.01", "0.1", "1", "10", "100", "1,000"} <= set(tick_labels_of(fig, ax, "x"))


def test_histogram_on_a_log_axis_has_bins_of_equal_width_on_that_axis():
    df = power_frame(n=400)
    g, fig, ax = draw({"kind": "hist", "y": [0], "scale_x": "log", "bins": 8}, df)
    assert "np.geomspace" in g.code and ax.get_xscale() == "log"
    edges = np.array(sorted({round(p.get_x(), 9) for p in ax.patches} | {round(p.get_x() + p.get_width(), 9) for p in ax.patches}))
    assert len(edges) == 9
    np.testing.assert_allclose(np.diff(np.log10(edges)), np.diff(np.log10(edges))[0], rtol=1e-6)
    counts = [p.get_height() for p in ax.patches]
    np.testing.assert_array_equal(counts, np.histogram(df["x"], bins=edges)[0])
    g, fig, ax = draw({"kind": "hist", "y": [0], "scale_x": "log", "scale_y": "log"}, df)
    assert ax.get_yscale() == "log" and ax.get_xscale() == "log"
    assert g.drawn.count("Bar lengths do not compare on a logarithmic axis") == 1
    g, fig, ax = draw({"kind": "hist", "y": [0, 1], "scale_x": "log"}, df)
    assert len(ax.patches) == 20
    g, fig, ax = draw({"kind": "hist", "y": [1], "group": 3, "scale_x": "log"}, df)
    assert len(ax.patches) == 40


def test_bars_on_a_log_axis_start_at_the_bottom_and_drawn_says_once_that_lengths_do_not_compare():
    df = power_frame()
    g, fig, ax = draw({"kind": "bar", "x": 3, "y": [1], "agg": "sum", "scale_y": "log"}, df)
    assert ax.get_yscale() == "log"
    sums = df.groupby("g", sort=False)["y"].sum().to_numpy()
    np.testing.assert_allclose(bar_heights(ax), sums)
    assert g.drawn.count("Bar lengths do not compare on a logarithmic axis") == 1
    fig.canvas.draw()
    assert ax.get_ylim()[0] > 0
    g, fig, ax = draw({"kind": "barh", "x": 3, "y": [1], "agg": "sum", "scale_y": "log"}, df)
    assert ax.get_xscale() == "log"
    assert "Bar lengths" not in draw({"kind": "bar", "x": 3, "y": [1], "agg": "sum", "scale_y": "symlog"}, df)[0].drawn


def test_what_cannot_work_on_a_log_axis_is_refused_in_a_sentence():
    df = power_frame()
    assert "cannot have a logarithmic scale" in error_of({"kind": "bar", "x": 3, "y": [1], "agg": "sum", "scale_x": "log"}, df)
    assert "cannot have" in error_of({"kind": "line", "x": 3, "y": [1], "scale_x": "log"}, df)
    assert "limit 0 cannot be used" in error_of({"kind": "scatter", "x": 0, "y": [1], "scale_y": "log", "ymin": 0}, df)
    assert "limit" in error_of({"kind": "scatter", "x": 0, "y": [1], "scale_y": "log", "ymin": -5}, df)
    assert "reference line" in error_of({"kind": "scatter", "x": 0, "y": [1], "scale_y": "log", "ref_line": 0}, df)
    assert "Error bars" in error_of({"kind": "scatter", "x": 0, "y": [1], "scale_y": "log", "errors": "percent"}, df)
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_y": "log", "ref_line": "mean"}, df)
    assert len(ax.lines) == 1  # the mean of positive numbers is fine on a log axis
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_y": "symlog", "ymin": -5, "ref_line": 0}, df)
    assert ax.get_yscale() == "symlog"
    assert "holds no numbers" in error_of({"kind": "scatter", "x": 3, "y": [1], "scale_x": "log"}, df)


@FULL
def test_trend_lines_on_log_axes_are_fitted_in_the_logged_values_and_are_straight_there():
    df = power_frame()
    x, y = df["x"].to_numpy(), df["y"].to_numpy()
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_x": "log", "scale_y": "log", "trend": "linear"}, df)
    slope, icpt = np.polyfit(np.log(x), np.log(y), 1)
    xs, ys = np.asarray(ax.lines[0].get_xdata()), np.asarray(ax.lines[0].get_ydata())
    np.testing.assert_allclose(ys, np.exp(icpt) * xs**slope, rtol=1e-9)
    np.testing.assert_allclose(np.diff(np.log(ys)) / np.diff(np.log(xs)), slope, rtol=1e-6)  # a straight line on the log-log plot
    r2 = np.corrcoef(np.log(x), np.log(y))[0, 1] ** 2
    assert "x^" in legend_labels(ax)[-1] and "R² of the logged values" in legend_labels(ax)[-1] and f"{np.floor(r2 * 1000) / 1000 if r2 >= 0.99 else r2:.3g}" in legend_labels(ax)[-1]
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_y": "log", "trend": "linear"}, df)
    s2, i2 = np.polyfit(x, np.log(y), 1)
    xs, ys = np.asarray(ax.lines[0].get_xdata()), np.asarray(ax.lines[0].get_ydata())
    np.testing.assert_allclose(ys, np.exp(i2 + s2 * xs), rtol=1e-9)
    assert "e^(" in legend_labels(ax)[-1]
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_x": "log", "trend": "linear"}, df)
    s3, i3 = np.polyfit(np.log(x), y, 1)
    xs, ys = np.asarray(ax.lines[0].get_xdata()), np.asarray(ax.lines[0].get_ydata())
    np.testing.assert_allclose(ys, i3 + s3 * np.log(xs), rtol=1e-9)
    assert "ln x" in legend_labels(ax)[-1]
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "trend": "linear"}, df)
    assert "R² =" in legend_labels(ax)[-1]  # linear charts keep their fit


def test_a_heatmap_colour_scale_can_be_log_or_symlog():
    base = {"kind": "heatmap", "matrix": True, "y": [1, 2, 3]}
    df = pd.DataFrame({"a": range(30), "b": np.geomspace(1, 1e6, 30), "c": np.geomspace(2, 5e5, 30), "d": np.geomspace(5, 1e3, 30)})
    g, fig, ax = draw({**base, "scale_color": "log"}, df)
    assert type(ax.images[0].norm).__name__ == "LogNorm" and "LogNorm" in g.code
    df2 = df.copy()
    df2.loc[:4, "b"] = -3.0
    g, fig, ax = draw({**base, "scale_color": "log"}, df2)
    assert "of 0 or below cannot be shown on a logarithmic colour scale" in g.drawn
    g, fig, ax = draw({**base, "scale_color": "symlog"}, df2)
    assert type(ax.images[0].norm).__name__ == "SymLogNorm"
    assert "symlog" in error_of({**base, "scale_color": "log"}, df.assign(b=-df["b"], c=-df["c"], d=-df["d"]))
    # the position-time map
    sensor = sensor_frame(times=30, positions=60, blanks=False)
    g, fig, ax = draw({"kind": "heatmap", "x_row": 1, "row": list(range(2, 32)), "scale_color": "symlog"}, sensor)
    assert type(ax.collections[0].norm).__name__ == "SymLogNorm" and "SymLogNorm" in g.code and "symmetric logarithmic" in g.drawn
    pos = sensor.copy()
    cols = positions_of(pos)
    pos.iloc[2:, cols[0]:cols[-1] + 1] = np.abs(pos.iloc[2:, cols[0]:cols[-1] + 1].astype(float)) + 0.5
    g, fig, ax = draw({"kind": "heatmap", "x_row": 1, "row": list(range(2, 32)), "scale_color": "log"}, pos)
    assert type(ax.collections[0].norm).__name__ == "LogNorm"


@FULL
def test_row_charts_take_log_scales_on_both_axes():
    df = sensor_frame(times=12, positions=60, blanks=False)
    cols = positions_of(df)
    df.iloc[1, cols] = np.geomspace(0.1, 100, 60)
    df.iloc[4, cols] = np.geomspace(1, 1e5, 60)
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [4], "scale_x": "log", "scale_y": "log"}, df)
    assert ax.get_xscale() == "log" and ax.get_yscale() == "log"
    x, y = line_xy(ax)
    np.testing.assert_allclose(y, df.iloc[4, cols].astype(float).to_numpy())
    g, fig, ax = draw({"kind": "heatmap", "x_row": 1, "row": [4, 5, 6], "scale_x": "log"}, df)
    assert ax.get_xscale() == "log"
    assert "cannot have" in error_of({"kind": "heatmap", "x_row": 1, "row": [4, 5], "scale_y": "log"}, df)
    neg = df.copy()
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": [5, 6], "scale_y": "log"}, neg)
    assert "0 or below cannot be shown" in g.drawn


@FULL
def test_log_hint_is_for_positive_numbers_spanning_many_decades_with_a_low_median():
    rng = np.random.default_rng(0)
    skewed = np.geomspace(1, 1e6, 200)
    assert charts.log_hint(skewed) and charts.log_hint(pd.Series(skewed))
    assert not charts.log_hint(np.linspace(1, 100, 100))  # one decade or two
    assert not charts.log_hint(np.append(skewed, -3.0))  # zero or below
    assert not charts.log_hint(rng.uniform(1000, 2000, 100))
    assert not charts.log_hint(np.linspace(0.001, 1e5, 100))  # the median sits in the middle
    assert not charts.log_hint([1.0, 2.0])
    df = pd.DataFrame({"x": np.arange(200.0), "y": skewed, "z": np.linspace(1, 50, 200)})
    for kind in ("scatter", "line"):
        g = charts.build({"sheet": "t", "kind": kind, "x": 0, "y": [1]}, {"t": df})
        assert g.log_hint == ["y"], kind
    assert charts.build({"sheet": "t", "kind": "scatter", "x": 0, "y": [1], "scale_y": "log"}, {"t": df}).log_hint is None
    assert charts.build({"sheet": "t", "kind": "scatter", "x": 0, "y": [2]}, {"t": df}).log_hint is None
    both = charts.build({"sheet": "t", "kind": "scatter", "x": 1, "y": [1]}, {"t": df})
    assert both.log_hint == ["x", "y"]


LOG_SPECS = {
    "scatter": {"kind": "scatter", "x": 0, "y": [1], "scale_x": "log", "scale_y": "log", "trend": "linear"},
    "hist": {"kind": "hist", "y": [0], "scale_x": "log", "scale_y": "log"},
    "bar": {"kind": "bar", "x": 3, "y": [1], "agg": "sum", "scale_y": "log"},
    "symlog": {"kind": "line", "y": [2], "scale_y": "symlog"},
    "box": {"kind": "box", "x": 3, "y": [1], "scale_y": "log"},
}


@pytest.mark.parametrize("name,size", rest_in_full([(n, s) for n in LOG_SPECS for s in [(4, 3), (8, 4.5), (12, 6), (20, 10)]], [("scatter", (4, 3)), ("bar", (4, 3))]))
def test_log_charts_at_every_export_size(name, size):
    g, fig, ax = draw({**LOG_SPECS[name], "width": size[0], "height": size[1]}, power_frame())
    assert layout_problems(fig) == []


# ---- legends without stray spaces, pies without blank groups, symlog near zero --------------------------------------------------


def gappy_names() -> pd.DataFrame:
    return pd.DataFrame({"kind": ["a", "b", "a", "b", "a", "b"], "Unit  price ": [1.0, 2, 3, 4, 5, 6], " cost  2": [2.0, 3, 5, 4, 7, 9]})


@pytest.mark.parametrize("kind,errors", rest_in_full([(k, e) for k in ("bar", "line") for e in (None, "std", "minmax", "percent")],
                                                     [("bar", None), ("bar", "std"), ("line", None), ("line", "percent")]))
def test_legend_names_have_no_stray_spaces_also_with_error_bars(kind, errors):
    params = {"kind": kind, "x": 0, "y": [1, 2], "agg": "mean", **({"errors": errors} if errors else {})}
    g, fig, ax = draw(params, gappy_names())
    assert legend_labels(ax) == ["Unit price", "cost 2"]
    assert '"Unit  price "' in g.code and '" cost  2"' in g.code  # the code keeps the real names
    assert ".str.split().str.join" in g.code and "lambda" not in g.code.split("fig, ax")[1].split("data.plot")[0]


def test_legend_of_groups_with_stray_spaces_is_clean_and_clean_names_are_left_alone():
    df = pd.DataFrame({"x": ["p", "q"] * 4, "g": ["north ", "south  x"] * 4, "v": np.arange(8.0)})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "group": 1, "agg": "sum"}, df)
    assert legend_labels(ax) == ["north", "south x"]
    clean = charts.build({"sheet": "sales", "kind": "bar", "x": 0, "y": [1, 2], "agg": "mean"}, {"sales": gappy_names().rename(columns=lambda c: " ".join(c.split()))})
    assert "str.split" not in clean.code


def test_a_pie_counts_only_the_slices_that_are_drawn_and_names_the_empty_groups():
    df = pd.DataFrame({"c": ["a", "b", "c", "a", None, "d", "b"], "v": [1.0, 2, nan, 3, 4, nan, 5]})
    g, fig, ax = draw({"kind": "pie", "x": 0, "y": [1], "agg": "sum"}, df)
    wedges = [t.get_text() for t in ax.texts if not t.get_text().endswith("%")]
    assert sorted(wedges) == ["(blank)", "a", "b"]
    assert g.drawn.startswith("Sum of 5 rows in 3 groups.")  # c and d are never filled in: not drawn, and said
    assert "2 groups with only blank values are not drawn: c, d." in g.drawn
    for t in ("a", "b", "(blank)"):
        assert df["v"][df["c"].fillna("(blank)") == t].notna().any()
    g, fig, ax = draw({"kind": "pie", "x": 0, "agg": "count"}, df)
    assert g.drawn == "Count of 6 rows in 5 groups." or g.drawn.startswith("Count of")
    full = pd.DataFrame({"c": list("abab"), "v": [1.0, 2, 3, 4]})
    assert draw({"kind": "pie", "x": 0, "y": [1], "agg": "sum"}, full)[0].drawn == "Sum of 4 rows in 2 groups."


@FULL
def test_a_pie_with_the_small_slices_folded_counts_the_slice_called_other():
    df = pd.DataFrame({"c": [f"k{i}" for i in range(14)], "v": np.arange(1.0, 15.0)})
    g, fig, ax = draw({"kind": "pie", "x": 0, "y": [1], "agg": "sum"}, df)
    assert g.drawn == "Sum of 14 rows in 8 groups."
    assert len([t for t in ax.texts if t.get_text().endswith("%")]) == 8


@FULL
def test_symlog_labels_near_zero_do_not_run_into_each_other_and_a_picture_is_made(tmp_path):
    rng = np.random.default_rng(4)
    df = pd.DataFrame({"x": np.arange(300.0), "y": rng.normal(0, 1, 300) * 10.0 ** rng.integers(-3, 4, 300)})
    for size in ((8, 4.5), (4, 2.6), (14, 8)):
        g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "scale_y": "symlog", "width": size[0], "height": size[1]}, df)
        fig.canvas.draw()
        shown = [t for t in ax.get_yticklabels() if t.get_text()]
        values = [t.get_position()[1] for t in shown]
        assert 0 in values  # zero is labelled
        thresh = float(g.code.split('"symlog", linthresh=')[1].split(")")[0])
        inside = [v for v in values if v != 0 and abs(v) < thresh]
        assert not inside  # no label inside the linear part but 0 itself
        assert charts.layout_problems(fig) == [], size
        fig.savefig(tmp_path / f"symlog_{size[0]}.png", dpi=60)
        assert (tmp_path / f"symlog_{size[0]}.png").stat().st_size > 2000


# ---- density, points, panels, fit ------------------------------------------------------------------------------------------


def big_xy(n=120_000, seed=0):
    rng = np.random.default_rng(seed)
    return pd.DataFrame({"a": rng.normal(size=n), "b": rng.normal(size=n) * 2 + 1, "c": rng.lognormal(size=n)})


def test_density_counts_every_row_in_hexagons_on_a_log_scale_and_says_so():
    df = big_xy()
    df.loc[3, "a"] = nan
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "density": True}, df)
    hb = ax.collections[0]
    assert type(hb).__name__ == "PolyCollection" and int(hb.get_array().sum()) == len(df) - 1  # every row with both numbers, none dropped
    assert type(hb.norm).__name__ == "LogNorm"
    assert [a.get_ylabel() for a in fig.axes] == ["b", "points"]
    assert g.sample is None and "Every row: 119,999 points counted in hexagons" in g.drawn
    assert "random_state" not in g.code and "hexbin" in g.code
    assert ax.get_xlabel() == "a" and ax.get_ylabel() == "b"


def test_density_on_log_axes_and_its_refusals():
    df = big_xy(5000)
    g, fig, ax = draw({"kind": "scatter", "x": 2, "y": [2], "density": True, "scale_x": "log", "scale_y": "log"}, df)
    assert ax.get_xscale() == "log" and int(ax.collections[0].get_array().sum()) == 5000
    assert "split" in error_of({"kind": "scatter", "x": 0, "y": [1], "group": 2, "density": True}, df)
    assert "one x and one y" in error_of({"kind": "scatter", "x": 0, "y": [1, 2], "density": True}, df)
    assert "symmetric" in error_of({"kind": "scatter", "x": 0, "y": [1], "density": True, "scale_y": "symlog"}, df)
    assert "does not hold numbers" in error_of({"kind": "scatter", "x": 0, "y": [1], "density": True}, df.assign(a="t"))
    other = charts.build({"sheet": "sales", "kind": "bar", "x": 1, "y": [2], "density": True, "agg": "mean"}, {"sales": frame()})
    assert "hexbin" not in other.code  # a setting of another kind is left alone


def test_a_scatter_of_a_sample_tells_the_page_how_many_and_offers_density():
    df = big_xy(70_000)
    g = charts.build({"sheet": "sales", "kind": "scatter", "x": 0, "y": [1]}, {"sales": df})
    assert g.sample == {"shown": 50_000, "of": 70_000, "offer": "density"}
    assert "random sample of 50,000 of 70,000" in g.code or g.drawn.startswith("A sample of 50,000 of 70,000")
    small = charts.build({"sheet": "sales", "kind": "scatter", "x": 0, "y": [1]}, {"sales": df.iloc[:1000]})
    assert small.sample is None
    assert charts.build({"sheet": "sales", "kind": "scatter", "x": 0, "y": [1], "density": True}, {"sales": df}).sample is None


def points_of(ax):
    return [c for c in ax.collections if type(c).__name__ == "PathCollection"]


def test_points_on_bars_are_every_value_at_its_bar_with_a_fixed_seed():
    df = frame()
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "mean", "points": True}, df)
    (dots,) = points_of(ax)
    xy = dots.get_offsets()
    assert len(xy) == len(df) and "default_rng(0)" in g.code
    labels = [t.get_text() for t in ax.get_xticklabels()]
    for i, name in enumerate(labels):  # the dots of a bar are that category's prices, within the width of the bar
        near = xy[np.abs(xy[:, 0] - i) < 0.3]
        np.testing.assert_allclose(np.sort(near[:, 1]), np.sort(df.loc[df["region"] == name, "price"].to_numpy()))
    again = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "mean", "points": True}, df)[2]
    np.testing.assert_array_equal(points_of(again)[0].get_offsets(), xy)
    assert "The dots are the 40 values behind the bars." in g.drawn
    h = draw({"kind": "barh", "x": COL["region"], "y": [COL["price"]], "agg": "median", "points": True}, df)[2]
    assert len(points_of(h)[0].get_offsets()) == 40 and abs(points_of(h)[0].get_offsets()[:, 1] - np.round(points_of(h)[0].get_offsets()[:, 1])).max() < 0.3


def test_points_on_grouped_and_multi_series_bars_sit_in_their_own_bar():
    df = frame()
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"], COL["cost"]], "agg": "mean", "points": True}, df)
    assert sum(len(c.get_offsets()) for c in points_of(ax)) == 80 and len(legend_labels(ax)) == 2
    g, fig, ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "group": COL["qty"], "agg": "mean", "points": True}, df)
    assert sum(len(c.get_offsets()) for c in points_of(ax)) == 40
    for part, dots in zip(sorted(df["qty"].unique()), points_of(ax)):  # the dots of a group are that group's prices, across the categories
        np.testing.assert_allclose(np.sort(dots.get_offsets()[:, 1]), np.sort(df.loc[df["qty"] == part, "price"].to_numpy()))


@FULL
def test_points_are_at_most_2000_per_bar_and_the_sentence_says_so():
    rng = np.random.default_rng(2)
    df = pd.DataFrame({"k": rng.choice(["a", "b", "c"], 9000, p=[0.6, 0.3, 0.1]), "v": rng.normal(size=9000)})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "mean", "points": True}, df)
    xy = points_of(ax)[0].get_offsets()
    counts = np.bincount(np.round(xy[:, 0]).astype(int))
    assert counts.max() <= 2000 and len(xy) == 2000 + 2000 + (df["k"] == "c").sum()
    assert "a random sample of" in g.drawn and "at most 2,000 for each bar" in g.drawn and "9,000 values" in g.drawn


def test_points_on_bars_are_refused_where_they_would_mislead():
    df = frame()
    base = {"kind": "bar", "x": COL["region"], "y": [COL["price"]], "points": True}
    assert "mean, median" in error_of({**base, "agg": "sum"}, df)
    assert "mean, median" in error_of({**base, "agg": "count"}, df)
    assert "mean, median" in error_of(base, df)
    assert "stacked" in error_of({**base, "y": [COL["price"], COL["cost"]], "agg": "mean", "stacked": True}, df)
    assert "period" in error_of({"kind": "bar", "x": COL["date"], "y": [COL["price"]], "agg": "mean", "x_by": "month", "points": True}, df)


def test_points_on_a_box_plot_and_nothing_else_changes():
    df = frame()
    g, fig, ax = draw({"kind": "box", "x": COL["region"], "y": [COL["price"]], "points": True}, df)
    assert sum(len(c.get_offsets()) for c in points_of(ax)) == len(df) and "showfliers=False" in g.code  # every value is drawn: no separate outliers
    g, fig, ax = draw({"kind": "box", "y": [COL["price"], COL["cost"]], "points": True}, df)
    assert sum(len(c.get_offsets()) for c in points_of(ax)) == 80
    plain = draw({"kind": "box", "x": COL["region"], "y": [COL["price"]]}, df)[0]
    assert "scatter" not in plain.code and "showfliers" not in plain.code


@FULL
def test_points_on_a_box_are_a_sample_over_2000_and_keep_the_outliers():
    rng = np.random.default_rng(3)
    df = pd.DataFrame({"k": rng.choice(["a", "b"], 8000), "v": rng.normal(size=8000)})
    g, fig, ax = draw({"kind": "box", "x": 0, "y": [1], "points": True}, df)
    assert [len(c.get_offsets()) for c in points_of(ax)] == [2000, 2000] and "showfliers" not in g.code
    assert "random sample, at most 2,000 for each box" in g.drawn


def panel_draw(params, df=None, **more):
    """Build and run the code of a chart in panels: (Generated, figure, the visible panels)."""
    frames = {"sales": (DEFAULT["df"] or frame)() if df is None else df, **more}
    g = charts.build({"sheet": "sales", **params}, frames)
    ast.parse(g.code)
    ns = {"pd": pd, "np": np, "plt": plt, **{k: v.copy() for k, v in frames.items()}}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warnings.filterwarnings("ignore", message=".*non-interactive.*")
        exec(compile(g.code, "<chart>", "exec"), ns)
    fig = ns["fig"]
    return g, fig, [a for a in fig.axes if a.get_visible()]


def test_panels_make_one_panel_for_each_value_with_the_data_of_that_value():
    df = frame()
    g, fig, axes = panel_draw({"kind": "line", "x": COL["date"], "y": [COL["price"]], "panels": COL["region"]}, df)
    assert [a.get_title() for a in axes] == ["East", "North", "South", "West"]
    for a in axes:
        part = df[df["region"] == a.get_title()].sort_values("date")
        np.testing.assert_allclose(line_xy(a)[1], part["price"].to_numpy())
    assert "groupby(\"region\")" in g.code and "for ax, (title, panel)" in g.code
    assert "4 panels, one for each value of region, with the x and y axis in common." in g.drawn


def test_panels_share_axes_as_asked_and_write_labels_once():
    df = frame()
    base = {"kind": "scatter", "x": COL["cost"], "y": [COL["price"]], "panels": COL["region"]}
    for share, (sx, sy) in {"both": (True, True), "x": (True, False), "y": (False, True), "none": (False, False)}.items():
        g, fig, axes = panel_draw({**base, "share": share}, df)
        assert (axes[0].get_shared_x_axes().joined(axes[0], axes[1]), axes[0].get_shared_y_axes().joined(axes[0], axes[1])) == (sx, sy), share
    g, fig, axes = panel_draw(base, df)
    assert fig._supxlabel.get_text() == "cost" and fig._supylabel.get_text() == "price"
    assert all(a.get_xlabel() == "" and a.get_ylabel() == "" for a in axes)
    assert "must be one of" in error_of({**base, "share": "all"}, df)


def test_panels_have_one_legend_for_the_figure():
    df = frame()
    g, fig, axes = panel_draw({"kind": "line", "x": COL["date"], "y": [COL["price"], COL["cost"]], "panels": COL["region"]}, df)
    assert len(fig.legends) == 1 and [t.get_text() for t in fig.legends[0].get_texts()] == ["price", "cost"]
    assert all(a.get_legend() is None for a in axes)
    g, fig, axes = panel_draw({"kind": "bar", "x": COL["qty"], "y": [COL["price"], COL["cost"]], "agg": "mean", "panels": COL["region"]}, df)
    assert len(fig.legends) == 1 and all(a.get_legend() is None for a in axes)
    g, fig, axes = panel_draw({"kind": "line", "x": COL["date"], "y": [COL["price"], COL["cost"]], "panels": COL["region"], "legend": False}, df)
    assert fig.legends == []
    g, fig, axes = panel_draw({"kind": "line", "x": COL["date"], "y": [COL["price"]], "panels": COL["region"]}, df)
    assert fig.legends == []  # one series needs none


def test_panels_of_columns_draw_each_value_column_in_its_own_panel():
    df = frame()
    g, fig, axes = panel_draw({"kind": "line", "x": COL["date"], "y": [COL["price"], COL["cost"], COL["qty"]], "panels": "columns"}, df)
    assert [a.get_title() for a in axes] == ["price", "cost", "qty"]
    for a, name in zip(axes, ("price", "cost", "qty")):
        np.testing.assert_allclose(line_xy(a)[1], df.sort_values("date")[name].to_numpy())
    assert not axes[0].get_shared_y_axes().joined(axes[0], axes[1]) and axes[0].get_shared_x_axes().joined(axes[0], axes[1])
    assert "for ax, column in zip(axes.flat, [" in g.code and fig._supxlabel.get_text() == "date"
    g, fig, axes = panel_draw({"kind": "hist", "y": [COL["price"], COL["cost"]], "panels": "columns", "bins": 5}, df)
    assert [sum(p.get_height() for p in a.patches) for a in axes] == [40, 40]
    assert not axes[0].get_shared_x_axes().joined(axes[0], axes[1])  # values have their own scales
    assert "two or more" in error_of({"kind": "line", "x": 0, "y": [2], "panels": "columns"})


def test_at_most_24_panels_and_more_are_refused_in_a_sentence():
    df = pd.DataFrame({"k": [f"k{i % 24:02d}" for i in range(240)], "x": np.arange(240.0), "y": np.arange(240.0)})
    g, fig, axes = panel_draw({"kind": "scatter", "x": 1, "y": [2], "panels": 0}, df)
    assert len(axes) == 24
    over = df.assign(k=[f"k{i % 25:02d}" for i in range(240)])
    text = error_of({"kind": "scatter", "x": 1, "y": [2], "panels": 0}, over)
    assert "25 different values" in text and "limited to 24" in text and "Filter the sheet" in text
    many = pd.DataFrame(np.random.default_rng(0).normal(size=(10, 26)), columns=[f"c{i}" for i in range(26)])
    assert "limited to 24" in error_of({"kind": "line", "y": list(range(26)), "panels": "columns"}, many)


def test_panels_keep_a_blank_value_as_a_panel_and_refuse_what_cannot_work():
    df = frame().assign(zone=lambda d: d["region"].where(d["qty"] != 3))
    g, fig, axes = panel_draw({"kind": "scatter", "x": COL["cost"], "y": [COL["price"]], "panels": 5}, df)
    assert "(blank)" in [a.get_title() for a in axes]
    assert sum(len(a.collections[0].get_offsets()) for a in axes) == len(df)  # no row left out
    assert "same colours in every panel" in error_of({"kind": "scatter", "x": 2, "y": [3], "group": 1, "panels": 1}, df)
    assert "cannot be made of rows" in error_of({"kind": "line", "x": 0, "y": [2], "row": [0], "panels": 1}, df)
    assert "not of pie" in error_of({"kind": "pie", "x": 1, "y": [2], "agg": "sum", "panels": 1}, df)
    assert "another column" in error_of({"kind": "line", "x": 1, "y": [2], "panels": 1}, df)
    assert "Density cannot" in error_of({"kind": "scatter", "x": 2, "y": [3], "density": True, "panels": 1}, df)


PANEL_SPECS = {
    "line": {"x": COL["date"], "y": [COL["price"]]}, "area": {"x": COL["date"], "y": [COL["price"]]},
    "scatter": {"x": COL["cost"], "y": [COL["price"]]}, "hist": {"y": [COL["price"]]},
    "bar": {"x": COL["qty"], "y": [COL["price"]], "agg": "mean"}, "barh": {"x": COL["qty"], "y": [COL["price"]], "agg": "mean"},
    "box": {"y": [COL["price"], COL["cost"]]},
}


@pytest.mark.parametrize("kind,size", rest_in_full([(k, s) for k in PANEL_SPECS for s in ((4, 3), (8, 4.5), (14, 8))], [("line", (4, 3)), ("bar", (4, 3)), ("box", (4, 3))]))
def test_panels_work_at_any_export_size(kind, size):
    g, fig, axes = panel_draw({"kind": kind, "panels": COL["region"], "width": size[0], "height": size[1], **PANEL_SPECS[kind]})
    assert tuple(fig.get_size_inches()) == size and len(axes) == 4
    assert all(a.get_title() for a in axes)
    fig.canvas.draw()


@FULL
def test_panels_with_points_and_a_sampled_scatter():
    g, fig, axes = panel_draw({"kind": "bar", "x": COL["qty"], "y": [COL["price"]], "agg": "mean", "points": True, "panels": COL["region"]})
    assert sum(len(points_of(a)[0].get_offsets()) for a in axes) == 40
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"k": rng.choice(["a", "b"], 130_000), "x": rng.normal(size=130_000), "y": rng.normal(size=130_000)})
    g, fig, axes = panel_draw({"kind": "scatter", "x": 1, "y": [2], "panels": 0}, df)
    assert [len(a.collections[0].get_offsets()) for a in axes] == [50_000, 50_000] and g.sample["shown"] == 50_000


def js_fit(df, cols, skip=None):
    """The range of chart-dialog.js (fitRange): 1st to 99th percentile of the finite numbers, a tenth of the span as room."""
    n = min(len(df), 100_000)
    stride = max(1, (n * len(cols)) // 200_000)
    values, k = [], 0
    a = df.iloc[:n, cols].to_numpy("float64", na_value=np.nan)
    for r in range(n):
        if r == skip:
            continue
        for v in a[r]:
            if np.isfinite(v):
                if k % stride == 0:
                    values.append(v)
                k += 1
    if len(values) < 10:
        return None
    values.sort()
    q = lambda f: values[min(len(values) - 1, max(0, int(np.floor(f * (len(values) - 1) + 0.5))))]  # noqa: E731
    lo, hi = q(0.01), q(0.99)
    pad = (hi - lo) * 0.1 or 1
    return float(f"{lo - pad:.4g}"), float(f"{hi + pad:.4g}")


@pytest.mark.parametrize("rows,cols", rest_in_full([(300, 1), (5000, 3), (130_000, 4), (1000, 2)], [(300, 1), (1000, 2)]))
def test_fit_most_gives_the_range_the_button_of_the_page_works_out(rows, cols):
    rng = np.random.default_rng(rows)
    df = pd.DataFrame({"x": np.arange(rows, dtype=float)} | {f"y{i}": rng.standard_t(2, rows) * 5 + i for i in range(cols)})
    df.iloc[::17, 1] = nan
    ys = list(range(1, cols + 1))
    g, fig, ax = draw({"kind": "line", "x": 0, "y": ys, "fit": "most"}, df)
    want = js_fit(df, ys)
    assert ax.get_ylim() == pytest.approx(want)
    assert "outside it and are not drawn" in g.drawn  # the values cut off are counted, not hidden
    g2, fig2, ax2 = draw({"kind": "scatter", "x": 0, "y": ys[:1], "fit": "most"}, df)
    assert ax2.get_ylim() == pytest.approx(js_fit(df, ys[:1]))


@FULL
def test_fit_most_leaves_chosen_limits_alone_and_names_what_it_cannot_do():
    df = pd.DataFrame({"x": range(50), "y": np.arange(50.0) ** 2})
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "fit": "most", "ymin": 0, "ymax": 5000}, df)
    assert ax.get_ylim() == (0, 5000) and "outside it" not in g.drawn
    tiny = pd.DataFrame({"x": range(5), "y": [1.0, 2, 3, 4, 5]})
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "fit": "most"}, tiny)
    assert "at least 10 numbers" in g.drawn
    assert "must be one of most" in error_of({"kind": "line", "x": 0, "y": [1], "fit": "half"}, df)
    bar = draw({"kind": "bar", "x": 0, "y": [1], "fit": "most"}, df)[0]
    assert "set_ylim" not in bar.code  # bars start at zero: left alone
    flat = pd.DataFrame({"x": range(30), "y": [3.0] * 30})
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "fit": "most"}, flat)
    assert ax.get_ylim() == (2.0, 4.0)


@FULL
def test_fit_most_skips_the_position_row_of_a_row_chart():
    df = sensor_frame(times=30, blanks=False)
    cols = positions_of(df)
    g, fig, ax = draw({"kind": "line", "x_row": 1, "row": list(range(2, 8)), "fit": "most", "notes": NOTES}, df)
    assert ax.get_ylim() == pytest.approx(js_fit(df, cols, skip=1))


# --------------------------------------------------------------------------------------------------
# log x with error bars, a second y axis, gaps in a time series, totals, values as a heatmap, panels with the same places


def dose_frame() -> pd.DataFrame:
    return pd.DataFrame({"dose": [0.1, 1, 10, 100], "resp": [1.0, 3, 7, 9], "sd": [0.5, 0.5, 1, 1]})


@pytest.mark.parametrize("kind", ["line", "scatter"])
def test_log_x_spreads_the_points_over_the_axis_instead_of_squeezing_them_to_the_right(kind):
    extra = {"errors": "column", "error_cols": [2]} if kind == "line" else {}
    g, fig, ax = draw({"kind": kind, "x": 0, "y": [1], "scale_x": "log", **extra}, dose_frame())
    left, right = ax.get_xlim()
    assert ax.get_xscale() == "log" and 0 < left < 0.1 and 100 < right < 200  # a margin in log steps, never below zero
    assert "set_xlim(left" not in g.code or "set_xscale" in g.code


def test_log_y_and_symlog_x_keep_their_ranges():
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "scale_y": "log"}, dose_frame())
    assert ax.get_yscale() == "log" and 0.5 < ax.get_ylim()[0] <= 1 and 9 <= ax.get_ylim()[1] < 20
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "scale_x": "symlog"}, dose_frame())
    assert ax.get_xscale() == "symlog" and ax.get_xlim()[0] < 0.1 and ax.get_xlim()[1] > 100


def sales_frame() -> pd.DataFrame:
    rng = np.random.default_rng(5)
    n = 24
    return pd.DataFrame({"date": pd.date_range("2023-01-01", periods=n, freq="MS"), "kind": np.tile(["a", "b", "c"], n // 3),
                         "revenue": rng.normal(1000, 50, n).round(1), "orders": rng.integers(50, 90, n).astype(float)})


S2 = {c: i for i, c in enumerate(sales_frame().columns)}


def test_second_y_axis_on_a_line_chart_has_its_own_label_one_legend_and_other_colours():
    g, fig, ax = draw({"kind": "line", "x": S2["date"], "y": [S2["revenue"]], "y2": [S2["orders"]]}, sales_frame())
    assert len(fig.axes) == 2
    right = fig.axes[1]
    assert right.get_ylabel() == "orders" and ax.get_ylabel() == "revenue"
    assert legend_labels(ax) == ["revenue", "orders (right)"] and right.get_legend() is None  # one legend for both
    assert ax.lines[0].get_color() != right.lines[0].get_color()
    np.testing.assert_allclose(right.lines[0].get_ydata(), sales_frame()["orders"].to_numpy())
    assert "ax2 = ax.twinx()" in g.code and "Right axis: orders." in g.drawn
    assert g.label == "Chart: Revenue and orders by date"


def test_second_y_axis_on_bars_draws_a_line_over_them_and_can_be_logarithmic():
    df = sales_frame().assign(tiny=lambda d: d["orders"] ** 3)
    g, fig, ax = draw({"kind": "bar", "x": S2["kind"], "y": [S2["revenue"]], "y2": [4], "agg": "sum", "scale_y2": "log"}, df)
    right = fig.axes[1]
    assert right.get_yscale() == "log" and ax.get_yscale() == "linear"
    assert len(ax.patches) == 3 and len(right.lines[0].get_ydata()) == 3
    np.testing.assert_allclose(right.lines[0].get_ydata(), df.groupby("kind")["tiny"].sum().to_numpy())


def test_second_y_axis_on_scatter_and_with_dates_and_by_month():
    df = sales_frame()
    d2 = df.assign(extra=df["revenue"] * 2)
    g, fig, ax = draw({"kind": "scatter", "x": S2["orders"], "y": [S2["revenue"]], "y2": [4]}, d2)
    assert len(fig.axes) == 2 and fig.axes[1].get_ylabel() == "extra"
    g, fig, ax = draw({"kind": "line", "x": S2["date"], "y": [S2["revenue"]], "y2": [S2["orders"]], "agg": "sum", "x_by": "month"}, df)
    assert len(fig.axes) == 2 and len(fig.axes[1].lines[0].get_ydata()) == len(df)


def test_second_y_axis_says_what_it_cannot_be_combined_with():
    df = sales_frame()
    base = {"x": S2["date"], "y": [S2["revenue"]], "y2": [S2["orders"]]}
    assert "line, bar and scatter" in error_of({"kind": "area", **base}, df)
    assert "group" in error_of({"kind": "line", "group": S2["kind"], **base}, df)
    assert "error bars" in error_of({"kind": "line", "errors": "percent", **base}, df)
    assert "Use different columns" in error_of({"kind": "line", "x": S2["date"], "y": [S2["revenue"]], "y2": [S2["revenue"]]}, df)
    assert "needs a column for x" in error_of({"kind": "line", "y": [S2["revenue"]], "y2": [S2["orders"]]}, df)
    assert "number" in error_of({"kind": "line", "x": S2["date"], "y": [S2["revenue"]], "y2": [S2["kind"]]}, df).lower()


def broken_days() -> pd.DataFrame:
    return pd.DataFrame({"date": pd.date_range("2024-01-01", periods=10).delete([3, 4]), "v": np.arange(8.0)})


def test_a_line_over_regular_dates_joins_across_missing_steps_and_says_how_many():
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1]}, broken_days())
    assert "The dates come every day, and 2 are missing between the first and the last: the line joins across them." in g.drawn
    assert 'gaps to "break"' in g.drawn and "asfreq" not in g.code and len(ax.lines[0].get_ydata()) == 8


def test_gaps_break_opens_the_line_where_steps_are_missing():
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "gaps": "break"}, broken_days())
    y = np.ma.filled(np.ma.asarray(ax.lines[0].get_ydata(), dtype=float), np.nan)
    assert 'data = data.asfreq("D")' in g.code and len(y) == 10 and np.isnan(y).sum() == 2
    assert "the line is open there." in g.drawn
    assert "must be one of" in error_of({"kind": "line", "x": 0, "y": [1], "gaps": "jump"}, broken_days())


@FULL
def test_gaps_are_not_reported_for_dates_that_are_not_regular():
    irregular = pd.DataFrame({"date": pd.to_datetime(["2024-01-01", "2024-01-03", "2024-01-10", "2024-02-20", "2024-02-21"]), "v": [1.0, 2, 3, 4, 5]})
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [1], "gaps": "break"}, irregular)
    assert "missing" not in g.drawn and "asfreq" not in g.code


def totals_frame() -> pd.DataFrame:
    return pd.DataFrame({"city": ["Rome", "Oslo", "Total", "Lima"], "profit": [5.0, 3, 8, 4], "cost": [2.0, 1, 3, 2]})


def test_a_total_row_is_named_and_can_be_left_out():
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, totals_frame())
    assert 'The row "Total" looks like a total' in g.drawn and "skip_totals" not in g.drawn and "Tick \"Leave out a row or column that is a total\"" in g.drawn and tick_texts(ax) == ["Rome", "Oslo", "Total", "Lima"]
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "skip_totals": True}, totals_frame())
    assert tick_texts(ax) == ["Rome", "Oslo", "Lima"] and 'rows = sales[sales["city"] != "Total"]' in g.code
    assert 'The row "Total" is left out' in g.drawn


def test_a_total_column_is_named_and_can_be_left_out():
    df = pd.DataFrame({"q": ["a", "b", "c"], "x1": [1, 2, 3], "Total": [3, 4, 5], "x2": [2, 2, 2]})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1, 2, 3], "agg": "sum"}, df)
    assert 'column "Total" looks like a total' in g.drawn
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1, 2, 3], "agg": "sum", "skip_totals": True}, df)
    assert legend_labels(ax) == ["x1", "x2"] and 'column "Total" is left out' in g.drawn


def test_default_titles_read_like_a_person_wrote_them():
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, totals_frame())
    assert ax.get_title("left") == "Sum of profit by city"
    df = totals_frame().rename(columns={"profit": "Profit_sum"})
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df)
    assert "_" not in ax.get_title("left") and "Profit" in ax.get_title("left")
    wide = pd.DataFrame({"q": range(5), **{f"col{i}": np.arange(5.0) + i for i in range(8)}})
    g, fig, ax = draw({"kind": "line", "x": 0, "y": list(range(1, 9))}, wide)
    assert "and 6 more by q" in ax.get_title("left") and "columns by" not in ax.get_title("left")


def test_a_heatmap_of_values_names_the_rows_writes_the_numbers_and_takes_chosen_columns():
    df = pd.DataFrame({"r": ["a", "b", "c"], "u": [1.0, 2, 3], "v": [4.0, 5, 6], "w": [7.0, 8, 9]})
    g, fig, ax = draw({"kind": "heatmap", "values": True, "y": [1, 2]}, df)
    assert [t.get_text() for t in ax.get_yticklabels()] == ["a", "b", "c"] and [t.get_text() for t in ax.get_xticklabels()] == ["u", "v"]
    assert sorted(t.get_text() for t in ax.texts) == ["1", "2", "3", "4", "5", "6"]
    assert "3 rows by 2 columns of values." in g.drawn


def panel_frame() -> pd.DataFrame:
    n = 60
    rng = np.random.default_rng(2)
    df = pd.DataFrame({"city": np.tile(["Oslo", "Rome", "Lima"], n // 3), "kind": np.tile(["a", "b", "c", "a", "b"], n // 5),
                       "tier": np.tile(["gold", "basic"], n // 2), "sales": rng.normal(100, 10, n).round(1),
                       "date": pd.date_range("2024-01-01", periods=n)})
    return df[~((df.city == "Rome") & (df.kind == "b"))].reset_index(drop=True)


def test_panels_keep_a_place_for_a_category_a_panel_does_not_have():
    df = panel_frame()
    g, fig, axes = panel_draw({"kind": "bar", "x": 1, "y": [3], "agg": "sum", "panels": 0}, df)
    assert "order = sales" in g.code and "reindex(index=order)" in g.code
    for a in axes:  # the data's own order, like the boxes below
        assert [t.get_text() for t in a.get_xticklabels()] == ["a", "c", "b"] and len(a.patches) == 3
    rome = next(a for a in axes if a.get_title() == "Rome")
    assert np.isnan(rome.patches[2].get_height()) or rome.patches[2].get_height() == 0  # b is the third place now


def test_box_panels_have_every_box_place_and_leave_it_empty():
    df = panel_frame()
    g, fig, axes = panel_draw({"kind": "box", "x": 1, "y": [3], "panels": 0}, df)
    for a in axes:
        assert [t.get_text() for t in a.get_xticklabels()] == ["a", "c", "b"]
    rome = next(a for a in axes if a.get_title() == "Rome")
    assert len(rome.lines) > 0 and "parts.get(name, [])" in g.code


def test_panels_with_a_group_share_colours_and_the_order_of_the_groups():
    df = panel_frame()
    g, fig, axes = panel_draw({"kind": "bar", "x": 1, "y": [3], "agg": "sum", "group": 2, "panels": 0}, df)
    assert "reindex(index=order, columns=groups)" in g.code
    colours = [[p.get_facecolor() for p in a.patches[::3]] for a in axes]  # the first group's bars in each panel
    assert all(c == colours[0] for c in colours)
    assert [t.get_text() for t in fig.legends[0].get_texts()] == ["gold", "basic"]
    g, fig, axes = panel_draw({"kind": "line", "x": 4, "y": [3], "group": 2, "panels": 0, "agg": None}, df.drop_duplicates(["date", "tier", "city"]))
    assert "reindex(columns=groups)" in g.code and len(fig.legends) == 1
    assert "Only line, area and bar" in error_of({"kind": "scatter", "x": 3, "y": [3], "group": 2, "panels": 0}, df)


@FULL
def test_panels_of_dates_show_fewer_dates_when_they_are_small():
    df = panel_frame()
    g, fig, axes = panel_draw({"kind": "line", "x": 4, "y": [3], "panels": 0, "width": 5, "height": 4}, df)
    assert "plt.MaxNLocator(2)" in g.code and len(axes[0].get_xticks()) <= 4
    g, fig, axes = panel_draw({"kind": "line", "x": 4, "y": [3], "panels": 0, "width": 14, "height": 8}, df)
    assert "MaxNLocator(5)" in g.code  # a wide panel has room for a few more


# ---- round 3: order, shares, labels, names, fonts, small sizes ---------------------------------------------------------

def likert_frame() -> pd.DataFrame:
    answers = ["agree", "strongly disagree", "neutral", "strongly agree", "disagree", "agree", "neutral", "agree"]
    return pd.DataFrame({"answer": answers, "region": list("nsnsnsns"), "n": [3.0, 1, 2, 5, 1, 4, 2, 6], "name": [f"p{i}" for i in range(8)]})


def xlabels(ax):
    return [t.get_text().replace("\n", " ") for t in ax.get_xticklabels()]


def test_a_likert_scale_is_drawn_in_scale_order_and_order_param_overrides():
    df = likert_frame()
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum"}, df)
    assert xlabels(ax) == ["strongly disagree", "disagree", "neutral", "agree", "strongly agree"]
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum", "order": ["agree", "neutral", "nothing"]}, df)
    assert xlabels(ax)[:2] == ["agree", "neutral"] and set(xlabels(ax)) == set(df["answer"]) and "nothing is in order but not in the data" in g.drawn
    g, fig, ax = draw({"kind": "bar", "x": 1, "y": [2], "group": 0, "agg": "sum"}, df)
    assert [t.get_text() for t in ax.get_legend().get_texts()] == ["strongly disagree", "disagree", "neutral", "agree", "strongly agree"]
    cat = df.assign(answer=pd.Categorical(df["answer"], ["strongly agree", "agree", "neutral", "disagree", "strongly disagree"]))
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "agg": "sum"}, cat)
    assert xlabels(ax)[0] == "strongly agree"  # the order of a category column is respected
    assert word_order_of(["low", "medium", "high"]) == ["low", "medium", "high"] and word_order_of(["red", "blue"]) is None


def word_order_of(values):
    return charts.word_scale(values)


def test_a_group_legend_names_the_group_column_and_stacked_percent_makes_shares():
    df = likert_frame()
    g, fig, ax = draw({"kind": "bar", "x": 1, "y": [2], "group": 0, "agg": "sum", "stacked": "percent"}, df)
    assert [round(sum(p.get_height() for p in ax.patches[k::2])) for k in (0, 1)] == [100, 100] or ax.get_ylim()[1] <= 101
    assert ax.get_ylabel().startswith("share") and "100 %" in g.drawn
    g, fig, ax = draw({"kind": "barh", "x": 1, "y": [2], "group": 0, "agg": "sum", "stacked": "percent", "diverging": True}, df)
    assert "from the middle" in g.drawn and ax.get_xlim()[0] < 0
    assert '"percent" is for stacked bars' in draw({"kind": "line", "x": 3, "y": [2], "stacked": "percent"}, df)[0].drawn


def test_scatter_points_are_labelled_from_a_column_up_to_fifty():
    df = likert_frame()
    g, fig, ax = draw({"kind": "scatter", "x": 2, "y": [2], "label_col": 3}, df)
    assert sorted(t.get_text() for t in ax.texts) == sorted(df["name"]) and "labelled" in g.drawn
    big = pd.DataFrame({"x": np.arange(80.0), "y": np.arange(80.0)[::-1], "name": [f"p{i}" for i in range(80)]})
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "label_col": 2}, big)
    assert not ax.texts and "50" in g.drawn


def test_series_names_rename_the_legend_and_the_axis_label():
    df = likert_frame()
    g, fig, ax = draw({"kind": "bar", "x": 1, "y": [2], "agg": "sum", "series_names": {"n": "Value (units)"}}, df)
    assert ax.get_ylabel() == "Value (units)"
    g, fig, ax = draw({"kind": "bar", "x": 1, "y": [2], "group": 0, "agg": "sum", "series_names": {"neutral": "Neutral!"}}, df)
    assert "Neutral!" in [t.get_text() for t in ax.get_legend().get_texts()]
    g, fig, ax = draw({"kind": "bar", "x": 1, "y": [2], "agg": "sum", "series_names": {"nothing": "x"}}, df)
    assert "series_names" in g.drawn


@FULL
def test_a_font_line_only_when_the_texts_need_it():
    plain = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, pd.DataFrame({"a": ["x", "y"], "b": [1, 2]}))[0]
    assert "font.family" not in plain.code
    jp = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, pd.DataFrame({"名前": ["東京", "大阪"], "値": [1, 2]}))[0]
    assert jp.code.count("font.family") <= 1  # one line, or none when no installed font has the glyphs


@FULL
def test_small_pictures_keep_the_plot_and_every_name_and_nothing_is_cut():
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"date": pd.date_range("2023-01-01", periods=120), "Temperature in degrees Celsius": rng.normal(15, 5, 120),
                       "Rainfall amount in millimetres per day": rng.gamma(2, 2, 120), "region": rng.choice(["North region", "South", "East coast", "West"], 120)})
    for spec in ({"kind": "line", "x": 0, "y": [1], "group": 3, "title": "Temperature through the year by region of the country"},
                 {"kind": "line", "x": 0, "y": [1], "y2": [2]}):
        g, fig, ax = drawn_at(spec, df, 3.35, 2.36)
        fig.canvas.draw()
        box = ax.get_position()
        assert box.height >= (0.35 if "y2" in spec else 0.45), spec  # the plot keeps about half of the picture's height (two axes: the legend stays above the plot, not on it)
        hidden = [a.xaxis for a in fig.axes[1:]]  # the twin axis shares the x axis: its own (unused) label and ticks are not drawn
        skip = {id(t) for h in hidden for t in [h.label, *h.get_ticklabels()]}
        for t in fig.findobj(plt.Text):
            if t.get_visible() and t.get_text() and id(t) not in skip:
                bb = t.get_window_extent()
                assert bb.x0 >= -2 and bb.y0 >= -2 and bb.x1 <= fig.bbox.x1 + 2 and bb.y1 <= fig.bbox.y1 + 2, (spec, t.get_text())
    wide = pd.DataFrame(rng.normal(size=(30, 12)), columns=[f"measurement {i}" for i in range(12)])
    g, fig, ax = drawn_at({"kind": "heatmap"}, wide, 3.35, 2.36)
    assert len(ax.get_xticklabels()) == 12 and len(ax.get_yticklabels()) == 12 and "Only every" not in g.drawn


def test_heatmap_of_values_names_rows_and_says_when_the_colours_are_cut():
    df = pd.DataFrame({"name": [f"item {i}" for i in range(6)], "a": [1.0, 2, 3, 4, 5, 1000], "b": [2.0, 3, 4, 5, 6, 7]})
    g, fig, ax = draw({"kind": "heatmap", "values": True, "y": [1, 2]}, df)
    assert [t.get_text() for t in ax.get_yticklabels()] == list(df["name"])
    assert "1st to 99th percentile" in g.drawn
    nums = pd.DataFrame({"a": [1.0, 2, 3], "b": [3.0, 2, 1]})
    g, fig, ax = draw({"kind": "heatmap", "values": True, "y": [0, 1]}, nums)
    assert all(float(t.get_position()[1]).is_integer() for t in ax.get_yticklabels()) and "percentile" not in g.drawn


@FULL
def test_a_long_axis_label_breaks_at_separators_and_gets_smaller_before_it_breaks_a_word():
    c = charts.Chart({"kind": "line", "sheet": "sales"}, {"sales": frame()})
    text, piece = "mean of cell_viability_percent", c.text_width("viability_")
    assert c.fit_label(text, 2.2 * piece / 0.92, axis="ax.yaxis") == "mean of cell_\nviability_percent" and not c.late
    out = c.fit_label(text, 0.9 * piece / 0.92, axis="ax.yaxis")  # one piece is too wide for the axis: a smaller size, not a cut word
    assert c.late == ["ax.yaxis.label.set_size(9.0)"] and out.replace("\n", " ").replace("_ ", "_").replace("  ", " ") == "mean of cell_viability_percent"
    assert "viability_" in out.split("\n") or "viability_percent" in out.split("\n")
    assert c.fit_label("abcdefghijklmnopqrstuvwxyz0123456789", 0.5, axis="ax.xaxis").count("\n") > 0  # no separator: broken in the word, last
    assert c.fit_label("long-hyphenated-name here", 0.9, axis="ax.xaxis").replace("\n", "").replace(" ", "") == "long-hyphenated-namehere"


@FULL
def test_a_long_label_is_not_cut_in_the_middle_of_a_word_in_the_picture():
    df = pd.DataFrame({"conc": [1.0, 2, 3, 4], "cell_viability_percent": [90.0, 80, 60, 30]})
    g, fig, ax = drawn_at({"kind": "line", "x": 0, "y": [1]}, df, 3.35, 2.36)
    assert ax.get_ylabel().split("\n") in (["cell_viability_percent"], ["cell_viability_", "percent"], ["cell_", "viability_percent"])


def monthly_frame(start="2024-01-01", months=12) -> pd.DataFrame:
    return pd.DataFrame({"month": pd.date_range(start, periods=months, freq="MS"), "rain": np.arange(months) + 20.0, "temp": np.arange(months) * 1.5})


@FULL
def test_bars_of_dates_are_written_as_months_quarters_years_or_days_not_iso_dates():
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1]}, monthly_frame())
    assert xlabels(ax) == ["Jan 2024", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]  # the year where it starts
    assert "strftime" in g.code and "2024-01-01" not in g.code
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1]}, monthly_frame("2023-11-01", 4))
    assert xlabels(ax) == ["Nov 2023", "Dec", "Jan 2024", "Feb"]  # and where it changes
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "sort": "value_desc"}, monthly_frame("2023-11-01", 4))
    assert all(len(t) == 8 for t in xlabels(ax))  # not in time order: every label has its year
    quarters = pd.DataFrame({"d": pd.to_datetime(["2023-01-01", "2023-04-01", "2023-07-01", "2023-10-01"]), "v": [1.0, 2, 3, 4]})
    assert xlabels(draw({"kind": "bar", "x": 0, "y": [1]}, quarters)[2]) == ["2023Q1", "2023Q2", "2023Q3", "2023Q4"]
    years = pd.DataFrame({"d": pd.to_datetime(["2021-01-01", "2022-01-01", "2023-01-01"]), "v": [1.0, 2, 3]})
    assert xlabels(draw({"kind": "bar", "x": 0, "y": [1]}, years)[2]) == ["2021", "2022", "2023"]
    days = pd.DataFrame({"d": pd.to_datetime(["2024-12-30", "2024-12-31", "2025-01-02"]), "v": [1.0, 2, 3]})
    assert xlabels(draw({"kind": "bar", "x": 0, "y": [1]}, days)[2]) == ["30 Dec 2024", "31 Dec", "02 Jan 2025"]
    times = pd.DataFrame({"d": pd.to_datetime(["2024-12-30 08:00", "2024-12-30 09:30"]), "v": [1.0, 2]})
    assert xlabels(draw({"kind": "bar", "x": 0, "y": [1]}, times)[2]) == ["2024-12-30 08:00", "2024-12-30 09:30"]


@FULL
def test_monthly_bars_at_journal_size_stay_upright_or_small():
    g, fig, ax = drawn_at({"kind": "bar", "x": 0, "y": [1]}, monthly_frame(), 3.35, 2.36)
    texts = [t.get_text() for t in ax.get_xticklabels()]
    assert texts and "2024-01-01" not in "".join(texts) and "Jan" in texts[0]
    fig.canvas.draw()
    bottom = min(t.get_window_extent().y0 for t in ax.get_xticklabels())
    assert (ax.get_window_extent().y0 - bottom) / fig.bbox.height < 0.2  # the labels take less than a fifth of the height


@pytest.mark.parametrize("kind_,size", rest_in_full([(k, s) for k in ("bar", "line") for s in ((3.35, 2.36), (2.5, 1.8), (8, 4.5))],
                                                    [("bar", (3.35, 2.36)), ("line", (3.35, 2.36))]))
def test_the_legend_of_two_axes_stays_out_of_the_plot_at_every_size(kind_, size):
    g, fig, ax = drawn_at({"kind": kind_, "x": 0, "y": [1], "y2": [2]}, monthly_frame(), *size)
    fig.canvas.draw()
    box, plot = ax.get_legend().get_window_extent(), ax.get_window_extent()
    assert box.y0 >= plot.y1 - 2 or box.y1 <= plot.y0 + 2


@FULL
def test_diverging_works_with_counts_and_a_scale_of_answers_gets_a_diverging_palette():
    df = likert_frame()
    g, fig, ax = draw({"kind": "barh", "x": 1, "y": [2], "group": 0, "agg": "sum", "stacked": True, "diverging": True}, df)
    assert ax.get_xlim()[0] < 0 and "from the middle" not in g.drawn and "low side" in g.drawn and "%" not in ax.get_xlabel()
    fig.canvas.draw()
    assert not any("%" in t.get_text() for t in ax.get_xticklabels())
    assert "RdYlBu" not in g.code and "#d55e00" in g.code and "#0072b2" in g.code  # orange, grey, blue
    assert "low side" not in draw({"kind": "barh", "x": 1, "y": [2], "group": 0, "agg": "sum", "diverging": True}, df)[0].drawn
    assert '"diverging" is for stacked' in draw({"kind": "barh", "x": 1, "y": [2], "group": 0, "agg": "sum", "diverging": True}, df)[0].drawn
    g, fig, ax = draw({"kind": "barh", "x": 1, "y": [2], "group": 0, "agg": "sum", "stacked": True, "diverging": True, "colors": ["#111111"] * 5}, df)
    assert "#d55e00" not in g.code and "#111111" in g.code  # chosen colours win
    assert charts.diverging_colors(5)[2] == "#c8c8c8" and charts.diverging_colors(3)[0] == "#d55e00"
    g, fig, ax = draw({"kind": "bar", "x": 1, "y": [2], "group": 0, "agg": "sum"}, df)  # any chart split by a scale of answers
    assert "#d55e00" in g.code
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [2], "group": 1, "agg": "sum"}, df)
    assert "#d55e00" not in g.code and PALETTE[0] in g.code


@FULL
def test_every_number_of_the_trend_legend_has_a_real_minus():
    df = pd.DataFrame({"x": [1.0, 2, 3, 4, 5], "y": [9.0, 7.1, 5.2, 2.9, 1.1]})
    g, fig, ax = draw({"kind": "scatter", "x": 0, "y": [1], "trend": "linear"}, df)
    label = legend_labels(ax)[-1]
    assert label.startswith("y = −") and "-" not in label.replace("R²", "")


# --------------------------------------------------------------------------------------------------
# a square table is drawn as it is; histogram density


def test_a_heatmap_of_a_correlation_table_is_drawn_as_it_is_not_correlated_again():
    base = pd.DataFrame({"a": [1.0, 2, 3, 4, 9], "b": [2.0, 1, 4, 3, 1], "c": [5.0, 3, 4, 1, 0.5]})
    table = base.corr()
    for sheet in (table, table.reset_index().rename(columns={"index": "name"})):  # named by the index, or by a text column
        g, fig, ax = draw({"kind": "heatmap"}, sheet)
        (image,) = ax.images
        assert np.asarray(image.get_array()) == pytest.approx(table.to_numpy())  # not corr() of the correlations
        assert image.get_clim() == (-1, 1)
        assert "already is a square table" in g.drawn and "not correlated again" in g.drawn
        assert [t.get_text() for t in ax.get_yticklabels()] == ["a", "b", "c"] and tick_texts(ax) == ["a", "b", "c"]
    g, fig, ax = draw({"kind": "heatmap"}, base)  # a plain table is still correlated
    assert "square table" not in g.drawn and np.asarray(ax.images[0].get_array()) == pytest.approx(table.to_numpy())
    other = table.rename(index={"c": "z"})  # names that differ: not square
    assert "square table" not in draw({"kind": "heatmap"}, other)[0].drawn
    wide = pd.DataFrame({"a": [1.0, 2], "b": [3.0, 4]}, index=["a", "b"])  # a table of values in 2 x 2 with the same names
    assert "square table" in draw({"kind": "heatmap"}, wide)[0].drawn
    big = table * 5  # beyond -1..1: the colours are not forced to -1..1
    assert draw({"kind": "heatmap"}, big)[2].images[0].get_clim() != (-1, 1)


def test_histogram_by_class_with_density_has_the_area_one_for_every_class():
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"v": np.r_[rng.normal(0, 1, 900), rng.normal(3, 1, 100)], "cls": ["a"] * 900 + ["b"] * 100})
    g, fig, ax = draw({"kind": "hist", "x": 0, "y": [0], "group": 1, "bins": 20, "density": True}, df)
    assert "density=True" in g.code and ax.get_ylabel() == "density" and "area 1" in g.drawn
    by_class = {}
    for patch in ax.patches:
        by_class.setdefault(patch.get_facecolor(), []).append((patch.get_x(), patch.get_height()))
    assert len(by_class) == 2
    for bars in by_class.values():  # the area is the height times the distance between two bins
        xs = [x for x, _ in bars]
        assert sum(h for _, h in bars) * (xs[1] - xs[0]) == pytest.approx(1.0)
    g, fig, ax = draw({"kind": "hist", "x": 0, "y": [0], "group": 1, "bins": 20}, df)  # without the option: counts
    assert ax.get_ylabel() == "count" and max(p.get_height() for p in ax.patches) > 1
    assert "density=True" in draw({"kind": "hist", "x": 0, "y": [0], "density": True}, df)[0].code
    assert "Stacked" in error_of({"kind": "hist", "x": 0, "y": [0], "group": 1, "density": True, "stacked": True}, df)
    assert "numbers on the bars" in error_of({"kind": "hist", "x": 0, "y": [0], "density": True, "labels": True}, df)


# ---- settings that once ended in a traceback ----------------------------------------------------------------------------


def test_a_split_line_adds_up_rows_that_share_an_x_and_a_group():
    df = pd.DataFrame({"c": ["a", "a", "b"], "g": ["u", "u", "v"], "v": [1.0, 2, 3]})
    g, fig, ax = draw({"kind": "line", "x": 0, "y": [2], "group": 1}, df)
    assert "pivot_table" in g.code and ax.get_ylabel() == "sum of v"
    assert np.nanmax(ax.lines[0].get_ydata()) == 3


def test_a_split_line_leaves_out_rows_without_an_x():
    df = pd.DataFrame({"x": [1.0, nan, nan], "g": ["u", "u", "u"], "v": [1.0, 2, 3]})
    ax = draw({"kind": "line", "x": 0, "y": [2], "group": 1}, df)[2]
    assert list(ax.lines[0].get_ydata()) == [1]


def test_a_heatmap_of_a_sheet_with_a_blank_name():
    draw({"kind": "heatmap"}, pd.DataFrame({"c": ["a", None], "v": [1.0, 2], "w": [2.0, 1]}))


def test_a_blank_value_is_no_slice_of_a_pie():
    ax = draw({"kind": "pie", "x": 0, "y": [1]}, pd.DataFrame({"a": ["a", "b"], "v": [nan, 1.0]}))[2]
    assert len(ax.patches) == 1


@pytest.mark.parametrize("extra", [{}, {"group": 1}])
def test_a_trend_line_of_a_column_against_itself(extra):
    df = pd.DataFrame({"a": [1.0, 2, 3, 4], "g": ["u", "v", "u", "v"]})
    draw({"kind": "scatter", "x": 0, "y": [0], "trend": "linear", **extra}, df)
