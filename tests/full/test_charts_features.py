"""Chart options that the tests in tests/test_charts.py touch little or not at all, and known bugs of the chart code."""
import matplotlib.colors
import numpy as np
import pandas as pd
import pytest

from bamboosheet import charts
from test_charts import COL, close_figures, draw, error_of, frame, legend_labels, sales_frame  # noqa: F401  (close_figures: a fixture)

S = {c: i for i, c in enumerate(sales_frame().columns)}


def two_values(**params):
    return {"kind": "bar", "x": COL["region"], "y": [COL["price"], COL["cost"]], "agg": "mean", **params}


@pytest.mark.parametrize("mode", ["right", "top", "bottom", "inside"])
def test_the_legend_is_where_it_was_asked_for(mode):
    g, fig, ax = draw(two_values(legend=mode))
    fig.canvas.draw()
    legend, plot = ax.get_legend().get_window_extent(), ax.get_window_extent()
    inside = legend.x0 >= plot.x0 - 1 and legend.x1 <= plot.x1 + 1 and legend.y0 >= plot.y0 - 1 and legend.y1 <= plot.y1 + 1
    where = {"right": legend.x0 >= plot.x1 - 1, "top": legend.y0 >= plot.y1 - 2, "bottom": legend.y1 <= plot.y0 + 2, "inside": inside}
    assert where[mode]


@pytest.mark.parametrize("style,drawn", [("solid", "-"), ("dashed", "--"), ("dotted", ":"), ("dashdot", "-.")])
def test_every_line_style(style, drawn):
    ax = draw({"kind": "line", "x": COL["date"], "y": [COL["price"]], "line_style": style})[2]
    assert ax.lines[0].get_linestyle() == drawn


@pytest.mark.parametrize("name", ["default", "blue", "grey", "pandas"])
@pytest.mark.parametrize("kind", ["line", "scatter", "area"])
def test_palettes_colour_lines_points_and_areas(kind, name):
    x = COL["cost"] if kind == "scatter" else COL["date"]
    ax = draw({"kind": kind, "x": x, "y": [COL["price"], COL["qty"]], "palette": name})[2]
    marks = ax.lines if kind == "line" else ax.collections
    colours = [matplotlib.colors.to_hex(m.get_color() if kind == "line" else m.get_facecolor()[0]) for m in marks]
    assert colours == [c.lower() for c in charts.PALETTES[name][:2]]


@pytest.mark.parametrize("kind", ["line", "area", "box", "scatter"])
def test_a_reference_line_with_its_name(kind):
    x = COL["cost"] if kind == "scatter" else COL["region"] if kind == "box" else COL["date"]
    ax = draw({"kind": kind, "x": x, "y": [COL["price"]], "ref_line": 45, "ref_label": "goal"})[2]
    assert [list(line.get_ydata()) for line in ax.lines if list(line.get_ydata()) == [45, 45]] == [[45, 45]]
    assert any("goal" in t.get_text() for t in ax.texts)


@pytest.mark.parametrize("value", [1, 25, 100])
def test_percent_error_bars_are_that_percent_of_each_mean(value):
    ax = draw({"kind": "bar", "x": COL["region"], "y": [COL["price"]], "agg": "mean", "errors": "percent", "error_value": value})[2]
    (bars,) = [c for c in ax.containers if type(c).__name__ == "ErrorbarContainer"]
    half = [(s[1][1] - s[0][1]) / 2 for s in bars.lines[2][0].get_segments()]
    assert half == pytest.approx([p.get_height() * value / 100 for p in ax.patches])


@pytest.mark.parametrize("agg_y2", ["sum", "mean", "median", "count", "min", "max"])
def test_the_right_axis_can_have_its_own_summary(agg_y2):
    df = sales_frame()
    g, fig, ax = draw({"kind": "bar", "x": S["kind"], "y": [S["revenue"]], "y2": [S["orders"]], "agg": "sum", "agg_y2": agg_y2}, df)
    right = fig.axes[1]
    np.testing.assert_allclose(right.lines[0].get_ydata(), df.groupby("kind", sort=False)["orders"].agg(agg_y2).to_numpy())
    np.testing.assert_allclose([p.get_height() for p in ax.patches], df.groupby("kind", sort=False)["revenue"].sum().to_numpy())
    assert agg_y2 in right.get_ylabel()


def test_a_logarithmic_right_axis_counts_what_it_cannot_show_and_refuses_when_nothing_is_left():
    df = sales_frame()
    df.loc[[0, 1], "orders"] = [0.0, -3.0]
    params = {"kind": "line", "x": S["date"], "y": [S["revenue"]], "y2": [S["orders"]], "scale_y2": "log"}
    g, fig, ax = draw(params, df)
    assert "2 values of 0 or below cannot be shown on the logarithmic right axis." in g.drawn
    assert fig.axes[1].get_yscale() == "log" and ax.get_yscale() == "linear"
    assert "symlog" in error_of(params, df.assign(orders=-1.0))
    assert draw({**params, "scale_y2": "symlog"}, df)[1].axes[1].get_yscale() == "symlog"


@pytest.mark.parametrize("values,biggest", [([1_500.0, 2_000.0], "2k"), ([1.5e6, 2e6], "2M")])
def test_short_numbers_on_the_axis(values, biggest):
    g, fig, ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum", "number_format": "1.2k"}, pd.DataFrame({"k": ["a", "b"], "v": values}))
    fig.canvas.draw()
    assert biggest in [t.get_text() for t in ax.get_yticklabels()]


@pytest.mark.parametrize("answers", [
    ["never", "rarely", "sometimes", "often", "always"], ["low", "medium", "high", "very high"],
    ["very dissatisfied", "dissatisfied", "neutral", "satisfied", "very satisfied"], ["poor", "fair", "good", "excellent"],
    ["not important", "slightly important", "important", "very important"],
])
def test_every_scale_of_answers_is_drawn_in_its_order(answers):
    df = pd.DataFrame({"a": [w.capitalize() for w in reversed(answers)], "n": np.arange(1.0, len(answers) + 1)})
    ax = draw({"kind": "bar", "x": 0, "y": [1], "agg": "sum"}, df)[2]
    assert [t.get_text().replace("\n", " ").lower() for t in ax.get_xticklabels()] == answers


@pytest.mark.parametrize("kind", ["line", "area", "bar", "barh"])
def test_a_split_by_group_draws_each_group_from_its_own_rows(kind):
    df = frame().assign(half=lambda d: np.where(d.index < 20, "first", "second"))
    ax = draw({"kind": kind, "x": COL["region"], "y": [COL["qty"]], "group": 5, "agg": "sum"}, df)[2]
    assert legend_labels(ax) == ["first", "second"]
    if kind in ("bar", "barh"):
        total = sum(p.get_height() if kind == "bar" else p.get_width() for p in ax.patches)
        assert total == df["qty"].sum()


# ---- known bugs: found by the random settings of test_charts_fuzz.py -------------------------------------------------


def known(reason):
    return pytest.mark.xfail(reason=f"product bug: {reason}", strict=False)


@known("a line or area split by a group, several rows per x and group and no summary: ValueError from pivot (bars are summed)")
@pytest.mark.parametrize("kind", ["line", "area"])
def test_a_split_line_with_repeated_x_is_drawn(kind):
    draw({"kind": kind, "x": 0, "y": [2], "group": 1}, pd.DataFrame({"c": ["a", "a", "b"], "g": ["u", "u", "v"], "v": [1.0, 2, 3]}))


@known("square_table sorts a text column with a blank: TypeError when the sheet has as many rows as number columns")
def test_a_heatmap_of_a_sheet_with_a_blank_name():
    draw({"kind": "heatmap"}, pd.DataFrame({"c": ["a", None], "v": [1.0, 2], "w": [2.0, 1]}))


@known("a pie without a summary with a blank value: ValueError 'Wedge sizes must be finite numbers'")
def test_a_pie_with_a_blank_value():
    draw({"kind": "pie", "x": 0, "y": [1]}, pd.DataFrame({"a": ["a", "b"], "v": [np.nan, 1.0]}))


@known("a trend line for a scatter of a column against itself: TypeError 'expected 1D vector for x'")
def test_a_trend_line_of_a_column_against_itself():
    draw({"kind": "scatter", "x": 0, "y": [0], "trend": "linear"}, pd.DataFrame({"a": [1.0, 2, 3]}))
