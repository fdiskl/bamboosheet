"""Chart parameters in, pyplot code out. One registered function per chart kind."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

import io
import keyword
import re
import textwrap
import tokenize

from .codegen import Generated, OpError, lit
from . import rowaxis
from .ops import PERIODS, kind_of, numeric_object, period_code, wrap

PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
PALETTES = {
    "default": PALETTE,
    "blue": ["#1f5fa8", "#4c8fd6", "#0d3b6e", "#8bb8e8", "#2a7fd6", "#6fa0cf", "#b5d3f0", "#154a85"],
    "grey": ["#4d4d4d", "#8c8c8c", "#262626", "#b3b3b3", "#666666", "#a0a0a0", "#333333", "#cccccc"],
    "pandas": ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f"],
}
OTHER_COLOR = "#9aa0a6"
LABEL_FORMATS = ("auto", "0", "0.0", "0.00", "1,234", "percent")
ERRORS = ("std", "sem", "ci95", "minmax", "percent", "column")
ERROR_TEXT = {"std": "standard deviation", "sem": "standard error", "ci95": "95% confidence", "minmax": "lowest to highest value"}
LEGENDS = ("auto", "right", "top", "bottom", "inside", "none")
GRIDS = ("y", "x", "both", "none")
SORTS = ("value_desc", "value_asc", "label")
NUMBER_FORMATS = ("auto", "1,234", "1.2k", "percent", "$")
SCALES = ("linear", "log", "symlog")
LINE_STYLES = ("solid", "dashed", "dotted", "dashdot")
FITS = ("most",)
FIT_LOW, FIT_HIGH, FIT_PAD = 0.01, 0.99, 0.1  # "most values": the 1st to the 99th percentile, with a tenth of the span as room (as the page does)
MAX_ROW_NAMES = 40  # a heatmap of values with up to this many rows names every row
MAX_WRITTEN = 300  # a heatmap of values with up to this many cells writes the number in each
MAX_PANELS = 24  # small multiples: more panels than this are refused
SHARES = ("both", "x", "y", "none")
PANEL_KINDS = ("line", "area", "scatter", "hist", "bar", "barh", "box")
POINTS_PER_GROUP = 2_000  # points drawn beside a bar or box: more than this in one group are a random sample
MAX_POINTS = 50_000  # a scatter chart with more rows draws a sample
MAX_LABELLED = 40  # numbers on the chart for more bars or points than this would run into each other
GAP_MODES = ("connect", "break")
TOTAL_NAME = re.compile(r"\s*(?:(?:grand|overall|sub)[\s_-]*)?totals?(?:[\s_-]*general)?\s*|\s*(?:gesamt|summe|insgesamt|gesamtsumme)\s*", re.I)  # Total, Grand total, Subtotal, Gesamt...
INTENSIVE = re.compile(r"temp|celsius|fahrenheit|°|\brate\b|ratio|percent|pct|%|\bprice|humid|pressure|\bavg\b|average|\bmean\b|\bindex\b|score|\blevel\b|speed|\bph\b|density|margin|\brank|\bage\b|height|weight|\bsalary", re.I)  # columns that are summarised by their average, not added up
AGGS = ("sum", "mean", "median", "count", "min", "max")
MAX_BARS = 60  # more categories than this need "top"
MAX_GROUPS = 8  # more groups than this are folded into "Other"
MAX_LINES = 30  # more value columns than this are drawn as thin lines of one colour, without a legend
MAX_TICKS = 10  # labels written along a picture of many columns
MAX_ALL_LINES = 500  # more value columns than this: every n-th column is drawn, unless "all_lines" is set
MAX_CELLS = 150_000_000  # a picture of more values than this is refused
MAX_NAMES = 12  # more columns than this are written as a range in the code
LOG_LABEL = 'lambda v, pos: f"{v:,.10g}" if v == 0 or 1e-3 <= abs(v) < 1e6 else ("-" if v < 0 else "") + power(abs(v))'  # 1, 10, 1,000, 100,000, then 10^6
POWER = "power = plt.matplotlib.ticker.LogFormatterSciNotation()"
WHITE = '{"facecolor": ax.get_facecolor(), "alpha": 0.7, "edgecolor": "none", "pad": 1}'  # the colour of the axes, light or dark
X_ROOM = ["left, right = ax.get_xlim()", "ax.set_xlim(left - 0.06 * (right - left), right + 0.06 * (right - left))"]  # pandas fixes the x limits of a line
X_ROOM_LOG = ["left, right = data.index[data.index > 0].min(), data.index.max()", "ax.set_xlim(left / (right / left) ** 0.06, right * (right / left) ** 0.06)"]  # the same in log space, from the data: pandas' own limits (with a margin) run below 0
TILT = 'plt.setp(ax.get_xticklabels(), rotation=45, ha="right")'

# scales of answers in their natural order: each step lists the words that stand there. A column whose values all come from one scale
# is drawn in that order (strongly disagree ... strongly agree), not alphabetically.
SCALES_OF_WORDS = [
    [("strongly disagree", "totally disagree", "completely disagree"), ("disagree",), ("somewhat disagree", "slightly disagree", "tend to disagree"),
     ("neither agree nor disagree", "neither agree or disagree", "neutral", "undecided", "neither", "no opinion", "not sure", "don't know"),
     ("somewhat agree", "slightly agree", "tend to agree"), ("agree",), ("strongly agree", "totally agree", "completely agree")],
    [("never",), ("almost never", "very rarely", "hardly ever"), ("rarely", "seldom"), ("occasionally", "sometimes", "once in a while"),
     ("often", "frequently"), ("very often", "usually"), ("almost always",), ("always",)],
    [("none", "not at all"), ("very low", "very small", "extremely low"), ("low", "small"), ("medium", "moderate", "mid", "middle", "average"),
     ("high", "large"), ("very high", "very large", "extremely high")],
    [("very dissatisfied", "extremely dissatisfied"), ("dissatisfied", "unsatisfied"), ("neutral", "neither satisfied nor dissatisfied"), ("satisfied",),
     ("very satisfied", "extremely satisfied")],
    [("very poor", "terrible"), ("poor", "bad"), ("fair", "ok", "okay"), ("good",), ("very good",), ("excellent", "great")],
    [("not important", "not at all important"), ("slightly important",), ("moderately important",), ("important",), ("very important", "extremely important")],
]


def word_scale(values) -> list | None:
    """The values (text, as they appear) in the order of the scale of answers they all belong to, or None."""
    shown = {str(v): str(v).strip().lower().replace("’", "'") for v in values}
    if len(shown) < 2:
        return None
    for scale in SCALES_OF_WORDS:
        rank = {w: i for i, step in enumerate(scale) for w in step}
        if all(w in rank for w in shown.values()):
            return sorted(shown, key=lambda v: (rank[shown[v]], v))
    return None


def diverging_colors(n: int, low: str = "#d55e00", middle: str = "#c8c8c8", high: str = "#0072b2") -> list[str]:
    """n colours from orange (the negative end) through grey to blue (the positive end)."""
    def mix(a: str, b: str, share: float) -> str:
        pair = [(int(a[i:i + 2], 16), int(b[i:i + 2], 16)) for i in (1, 3, 5)]
        return "#" + "".join(f"{round(x + (y - x) * share):02x}" for x, y in pair)

    steps = [k / (n - 1) for k in range(n)]
    return [mix(low, middle, 2 * t) if t <= 0.5 else mix(middle, high, 2 * t - 1) for t in steps]


MINUS = 'slope_text = f"{slope:.3g}".replace("-", "−")'  # a real minus sign for the slope in the legend
SHEET = "SHEETVAR__"
KINDS: dict[str, Callable[["Chart"], list[str]]] = {}


def kind(*names: str):
    def register(fn):
        for name in names:
            KINDS[name] = fn
        return fn

    return register


CHECK_LIMIT = 1_000_000  # cells of a sheet: a bigger one is not drawn once more to look for text that collides


def build(params: dict, frames: dict[str, pd.DataFrame]) -> Generated:
    """The code of a chart. At the default size it is drawn once to see whether any text collides or runs out of the picture:
    only then does the layout adapt to the size, like in a picture of another size. A chart that is fine keeps its code."""
    code, chart = generate(params or {}, frames, False)
    if chart.df.size <= CHECK_LIMIT and not chart.panel:
        found, share = measured(code, frames)
        if not chart.sized and found:
            again, adapted = generate(params or {}, frames, True)
            if (measured(again, frames)[0] or 0) < found:
                code, chart = again, adapted
                found, share = measured(code, frames)
        for level in (1, 2):  # a small picture: the plot keeps about half of the height, with smaller title and legend text, then the legend inside
            if share is None or share >= MIN_SHARE or not chart.show_legend and level == 2 and not chart.title:
                break
            again, smaller = generate(params or {}, frames, chart.adapt, level)
            n, wider = measured(again, frames)
            if wider is not None and wider > share and (n or 0) <= (found or 0):
                code, chart, found, share = again, smaller, n, wider
    return Generated(f"Chart: {chart.title or chart.default_title()}", code, drawn=drawn_sentence(chart), log_hint=log_hints(chart) or None, sample=chart.sample)


def generate(params: dict, frames: dict[str, pd.DataFrame], adapt: bool, compact: int = 0) -> tuple[str, "Chart"]:
    chart = Chart(params, frames)
    chart.adapt = adapt
    chart.compact = compact
    if chart.panel:
        return panel_figure(chart, params, frames), chart
    body = KINDS[chart.kind](chart)
    font = font_line(chart_texts(chart, body))
    if font:
        chart.prelude.append(font)
    size = f"({chart.width:g}, {chart.height:g})"
    literal = [
        "for text in fig.findobj(plt.Text):  # two $ signs would otherwise switch to math text",
        "    text.set_parse_math(False)",
    ] if chart.draws_dollars() else []
    code = "\n".join([*chart.prelude, f"fig, ax = plt.subplots(figsize={size}, layout=\"constrained\")", *body, *chart.fonts(), *chart.late, *literal, "plt.show()"])
    values = params.get("values") if isinstance(params.get("values"), dict) else {}
    return safe_names(code, set(frames) | set(values), chart.real), chart


FALLBACK_FONTS = ["Noto Sans CJK JP", "Noto Sans CJK SC", "Noto Sans CJK TC", "Noto Sans CJK KR", "Microsoft YaHei", "SimHei", "Yu Gothic", "Meiryo",
                  "Malgun Gothic", "PingFang SC", "Hiragino Sans", "Apple SD Gothic Neo", "WenQuanYi Micro Hei", "Droid Sans Fallback", "IPAGothic",
                  "Source Han Sans", "Noto Sans", "Noto Sans Arabic", "Noto Sans Hebrew", "Noto Sans Devanagari", "Noto Sans Thai", "Noto Sans Bengali",
                  "Noto Sans Tamil", "Noto Sans Georgian", "Noto Sans Armenian", "Noto Sans Symbols", "Noto Sans Symbols 2", "Noto Sans Math",
                  "Arial Unicode MS", "Segoe UI Symbol", "Arial"]  # fonts that cover what DejaVu Sans does not, in the order they are tried


def _glyphs(path: str) -> frozenset:
    from matplotlib.ft2font import FT2Font

    try:
        return frozenset(FT2Font(path).get_charmap())
    except Exception:
        return frozenset()


_GLYPHS: dict[str, frozenset] = {}


def glyphs(path: str) -> frozenset:
    if path not in _GLYPHS:
        _GLYPHS[path] = _glyphs(path)
    return _GLYPHS[path]


def font_line(texts: list[str]) -> str | None:
    """`plt.rcParams["font.family"] = [...]` when some text holds characters that DejaVu Sans (matplotlib's own font) does not have
    (Chinese, Japanese, Korean, Arabic, Hebrew, Thai...), naming only fonts that are installed here; None when the texts need none."""
    from matplotlib import font_manager

    needed = {ch for t in texts for ch in t if ord(ch) > 0x2FF and not ch.isspace() and ch.isprintable()}
    if not needed:
        return None
    base = glyphs(font_manager.findfont("DejaVu Sans"))
    missing = {ch for ch in needed if ord(ch) not in base}
    if not missing:
        return None
    installed: dict[str, str] = {}
    for f in font_manager.fontManager.ttflist:
        installed.setdefault(f.name, f.fname)
    chosen = []
    for name in [*FALLBACK_FONTS, *sorted(installed)]:
        if not missing:
            break
        if name in installed and name not in chosen:
            have = glyphs(installed[name])
            covered = {ch for ch in missing if ord(ch) in have}
            if covered:
                chosen.append(name)
                missing -= covered
    if not chosen:
        return None  # nothing installed has them: the boxes stay
    return f'plt.rcParams["font.family"] = {lit(["DejaVu Sans", *chosen])}'


def chart_texts(c: "Chart", body: list[str]) -> list[str]:
    """The texts a chart writes that are not in its code: category and group names, and every column name and the code itself."""
    out = ["\n".join(body), str(c.title), *map(str, c.df.columns[:300])]
    for i in (c.x, c.group, c.panel_by if c.panel else None):
        if i is not None and c.ckind(i) in ("text", "bool"):
            out += [str(v) for v in c.series(i).dropna().unique()[:300]]
    return out


def panel_figure(chart: "Chart", params: dict, frames: dict[str, pd.DataFrame]) -> str:
    """Small multiples: the code of one chart is the body of a loop over the panels, so that every panel is drawn the same way."""
    c = chart
    n, cols = c.panel_count, c.pcols
    rows = -(-n // cols)
    first = c.src
    c.whole_src = first
    categories_x = c.kind in ("bar", "box")  # the categories differ between panels: they are never shared
    categories_y = c.kind == "barh"
    sharex = c.share in ("both", "x") and not categories_x
    sharey = c.share in ("both", "y") and not categories_y
    if c.panel_by is not None:
        key, text = c.key(c.panel_by), c.ckind(c.panel_by) == "text" and not isinstance(c.series(c.panel_by).dtype, pd.CategoricalDtype)
        blank = bool(c.series(c.panel_by).isna().any())
        source = f"{first}.fillna({{{key}: \"(blank)\"}})" if blank and text else first
        drop = ", dropna=False" if blank and not text else ""
        head = f"for ax, (title, panel) in zip(axes.flat, {source}.groupby({key}{drop})):"
        c.src = "panel"
        shown = '"(blank)" if pd.isna(title) else title' if blank and not text else "title"
    else:
        every = list(c.ys)
        if c.agg != "count":
            for i in every:
                if c.ckind(i) != "bool":
                    c.need_numbers(i)
        head = f"for ax, column in zip(axes.flat, {c.keys(every)}):"
        c.ys, c.var = [every[0]], {every[0]: "column"}
        shown = "column"
    body = KINDS[c.kind](c)
    font = font_line(chart_texts(c, body))
    if font:
        c.prelude.append(font)
    what = f"one for each value of {c.name(c.panel_by)}" if c.panel_by is not None else "one for each value column"
    wide = int(c.width / cols / 0.9)  # about one date label for every 0.9 inch of a panel
    if "x_compat=True" in "".join(body) and wide < 6:
        body.append(f"ax.xaxis.set_major_locator(plt.MaxNLocator({max(wide, 2)}))")  # fewer dates, so that they do not run into each other
    kept = [w for w, on in (("x", sharex), ("y", sharey)) if on]
    c.more.append(f"{n} panels, {what}" + (f", with the {' and '.join(kept)} axis in common." if kept else ", each with its own axes."))
    fs = f"ax.tick_params(labelsize={c.font_size})" if c.font_size else None
    inside = "\n".join([*body, *([fs] if fs else [])]).splitlines()
    names = [str(v) for v in c.series(c.panel_by).dropna().unique()[:60]] if c.panel_by is not None else [c.name(i) for i in every]
    panel_w = max(c.width / cols - 0.5 * c.pt / 10, 0.5)  # (a title is as wide as its panel at most: smaller text, then two lines)
    title_pt = c.font_size or 10
    while title_pt > 6 and names and max(c.text_width(v, title_pt / c.pt) for v in names) > 0.95 * panel_w:
        title_pt -= 1
    wrapped = bool(names) and max(c.text_width(v, title_pt / c.pt) for v in names) > 0.95 * panel_w
    title_args = ", fontsize=" + f"{title_pt:g}" if title_pt != 10 else ""
    shown_title = f'str({shown}).replace(" ", "\\n")' if wrapped else shown
    loop = [head, *(f"    {line}" for line in inside), f"    ax.set_title({shown_title}{title_args})"]
    share = f", sharex=True" * sharex + f", sharey=True" * sharey
    out = [f"fig, axes = plt.subplots({rows}, {cols}, figsize=({c.width:g}, {c.height:g}){share}, squeeze=False, layout=\"constrained\")"]
    if rows * cols > n and sharex and rows > 1:  # the panels above an empty place carry the x labels
        out += [f"for ax in axes.flat[{n - cols}:{n}]:", "    ax.tick_params(labelbottom=True)"]
    out += loop
    if rows * cols > n:
        out += [f"for ax in axes.flat[{n}:]:", "    ax.set_visible(False)"]
    xl, yl = c.axis_texts
    size = f", fontsize={c.font_size}" if c.font_size else ""
    if c.panel_by is None:  # each panel is called by its column: only the x column and a text of the user's are common to all of them
        yl = c.p.get("ylabel")
        xl = c.p.get("xlabel") or (c.name(c.x) if c.x is not None and c.kind in ("line", "area", "scatter", "bar") else None)
    for text, call in ((xl, "supxlabel"), (yl, "supylabel")):
        if text:
            out.append(f"fig.{call}({lit(text)}{size})")
    top = bool(c.title) or bool(c.panel_legend)
    if c.title:
        big = c.font_size + 2 if c.font_size else (11 if c.width >= 5 else 8)
        title = c.fit_label(c.title, c.width - 0.4, big)
        out.append(f"fig.suptitle({lit(title)}, x=0.01, ha=\"left\"{f', fontsize={big}' if c.font_size or big != 11 else ''})")
    if c.panel_legend:
        fs = f", fontsize={c.font_size}" if c.font_size else ""
        out += ["handles, labels = axes.flat[0].get_legend_handles_labels()",
                f'fig.legend(handles, labels, loc="outside upper right", ncols=min(len(labels), 4), frameon=False{fs})']
    if c.draws_dollars():
        out += ["for text in fig.findobj(plt.Text):  # two $ signs would otherwise switch to math text", "    text.set_parse_math(False)"]
    out.append("plt.show()")
    values = params.get("values") if isinstance(params.get("values"), dict) else {}
    return safe_names("\n".join([*c.prelude, *out]), set(frames) | set(values), c.real)


AGG_WORD = {"sum": "Sum", "mean": "Average", "median": "Median", "count": "Count", "min": "Lowest value", "max": "Highest value"}


def points_text(counts: list[int], unit: str = "series") -> str:
    """"86 points", or "86 points in each of 5 series", or "80 to 86 points per series"."""
    if len(counts) == 1:
        return f"{counts[0]:,} point{'s' if counts[0] != 1 else ''}"
    if len(set(counts)) == 1:
        return f"{counts[0]:,} points in each of {len(counts)} {unit}"
    return f"{min(counts):,} to {max(counts):,} points per {unit if unit == 'series' else unit[:-1] if unit.endswith('s') else unit}"


def drawn_sentence(c: "Chart") -> str:
    """What is really drawn, in a sentence the page shows under the picture (blank values are not counted)."""
    try:
        base = c.drawn or plain_drawn(c)
    except Exception:  # a sentence is a courtesy: never the reason a chart fails
        base = ""
    return " ".join(t for t in (base, *c.more) if t)


def log_hint(values) -> bool:
    """Would a logarithmic axis show these numbers better? All above 0, spanning more than 3 decades, the median far below the middle."""
    arr = values.to_numpy("float64", na_value=np.nan) if isinstance(values, (pd.Series, pd.Index)) else np.asarray(values, dtype="float64")
    arr = arr[np.isfinite(arr)]
    if arr.size < 3 or arr.min() <= 0 or arr.max() / arr.min() <= 1000:
        return False
    return bool(np.median(arr) < 0.1 * (arr.min() + arr.max()) / 2)


def log_hints(c: "Chart") -> list[str]:
    """The axes that are still linear and would read better on a log scale (the page offers it)."""
    out = []
    for axis in ("x", "y"):
        arr = c.numbers.get(axis)
        if c.scale[axis] == "linear" and arr is not None and log_hint(arr):
            out.append(axis)
    return out


def plain_drawn(c: "Chart") -> str:
    k, n = c.kind, len(c.df)
    ys = c.ys
    xs = c.series(c.x).notna() if c.x is not None else None
    if k == "hist":
        col = ys[0] if ys else c.x
        return f"Distribution of {int(c.series(col).notna().sum()):,} values."
    if k == "box":
        by = c.group if c.group is not None else c.x
        total = int(sum(c.series(i).notna().sum() for i in ys[:30]))
        boxes = c.distinct(by) if by is not None else len(ys)
        return f"{total:,} values in {boxes:,} box{'es' if boxes != 1 else ''}."
    if k == "heatmap":
        if c.matrix:
            cols = c.matrix_cols or len(ys) or c.df.shape[1]
            return f"{n:,} rows by {cols:,} columns of values."
        cols = len(ys) or sum(c.ckind(i) in ("number", "bool") for i in range(c.df.shape[1]))
        return f"Correlation of {cols:,} columns over {n:,} rows."
    if c.many():
        lines = len(ys[:: c.step])
        note = f" (every {ordinal(c.step)} of {len(ys):,} columns)" if c.step > 1 else ""
        return f"{lines:,} lines of {n:,} rows{note}."
    if k in ("pie", "bar", "barh", "line", "area") and c.agg and c.x is not None:
        rows = int((xs & (pd.concat([c.series(i).notna() for i in ys], axis=1).any(axis=1) if ys else True)).sum()) if ys else int(xs.sum())
        groups = min(c.distinct(c.x), c.top) if c.top else c.distinct(c.x)
        word = AGG_WORD.get(c.agg, c.agg.title())
        if c.agg == "count":
            return f"Count of {rows:,} rows in {groups:,} group{'s' if groups != 1 else ''}."
        text = f"{word} of {rows:,} rows in {groups:,} group{'s' if groups != 1 else ''}."
        if k != "pie" and len(ys) == 1 and c.group is None and not c.x_by and c.top is None:  # a group of blanks only has no number: a gap, said here
            has = pd.Series(c.series(ys[0]).notna().to_numpy(), index=c.series(c.x).to_numpy()).groupby(level=0).any()
            empty = [v.strftime('%Y-%m-%d') if isinstance(v, pd.Timestamp) else str(v) for v, ok in has.items() if not ok and pd.notna(v)]
            if empty:
                text += f" {len(empty):,} group{'s' if len(empty) != 1 else ''} with only blank values {'have' if len(empty) != 1 else 'has'} no number, so nothing is drawn for {'them' if len(empty) != 1 else 'it'}: {', '.join(empty[:5])}{' and more' if len(empty) > 5 else ''}."
        return text
    if c.agg and c.x is None:
        return f"{AGG_WORD.get(c.agg, c.agg.title())} of {n:,} rows in {len(ys)} column{'s' if len(ys) != 1 else ''}."
    if not ys:
        return ""
    counts = [int((c.series(i).notna() & xs).sum()) if xs is not None else int(c.series(i).notna().sum()) for i in ys[:30]]
    if k == "scatter" and c.biggest > MAX_POINTS:
        return f"A sample of {MAX_POINTS:,} of {c.biggest:,} points." if not c.panel else f"A sample of {MAX_POINTS:,} points in each panel with more."
    return f"Every row: {points_text(counts)}."


MIN_SHARE = 0.5  # the plot keeps at least this share of the height of a small picture


def measured(code: str, frames: dict[str, pd.DataFrame]) -> tuple[int | None, float | None]:
    """(texts that collide, height of the plot as a share of the picture) of the picture this code draws; None for what could not be found."""
    holder: dict = {}
    found = collisions(code, frames, holder)
    return found, holder.get("share")


def collisions(code: str, frames: dict[str, pd.DataFrame], holder: dict | None = None) -> int | None:
    """How many texts of the picture this code draws overlap or run out of it (None when the code could not be drawn)."""
    import warnings

    import matplotlib
    import matplotlib.figure
    import matplotlib.pyplot as plt

    before = matplotlib.get_backend()
    if before.lower() != "agg":
        plt.switch_backend("agg")
    before_nums = set(plt.get_fignums())
    fig = None
    try:
        ns = {"pd": pd, "np": np, "plt": plt, **frames}
        with warnings.catch_warnings(), plt.rc_context():
            warnings.simplefilter("ignore")
            exec(code, ns)  # noqa: S102
            fig = next(v for v in ns.values() if isinstance(v, matplotlib.figure.Figure))  # a sheet may be called "fig"
            problems = len(layout_problems(fig))
            if holder is not None and fig.axes:
                holder["share"] = fig.axes[0].get_position().height
            return problems
    except Exception:
        return None
    finally:
        for num in set(plt.get_fignums()) - before_nums:
            plt.close(num)
        if fig is not None:
            plt.close(fig)
        if before.lower() != "agg":
            plt.switch_backend(before)


def layout_problems(fig) -> list[str]:
    """Texts that run out of the picture or overlap another text, measured from the renderer's boxes (rotated text as the tilted
    rectangle it is). Written as sentences for the tests and for the check at the default size."""
    import copy
    import math

    from matplotlib.text import Text
    from matplotlib.transforms import Bbox

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()

    def polygon(t) -> list[tuple[float, float]]:
        box = t.get_window_extent(renderer)
        if t.get_text().startswith("\n") and t.get_rotation() == 0:  # blank first lines of a date label are not text
            bare = copy.copy(t)
            bare.set_text(t.get_text().lstrip("\n"))
            box = Bbox.from_extents(box.x0, box.y0, box.x1, box.y0 + bare.get_window_extent(renderer).height)
        angle = t.get_rotation() % 180
        if angle == 0 or angle == 90:
            return [(box.x0, box.y0), (box.x1, box.y0), (box.x1, box.y1), (box.x0, box.y1)]
        flat = copy.copy(t)
        flat.set_rotation(0)
        w, h = flat.get_window_extent(renderer).width, flat.get_window_extent(renderer).height
        cx, cy, a = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2, math.radians(angle)
        cos, sin = math.cos(a), math.sin(a)
        return [(cx + dx * cos - dy * sin, cy + dx * sin + dy * cos) for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))]

    def apart(p, q) -> bool:
        for poly in (p, q):
            for i in range(4):
                (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % 4]
                nx, ny = y1 - y2, x2 - x1
                size = math.hypot(nx, ny) or 1
                a = [(nx * x + ny * y) / size for x, y in p]
                b = [(nx * x + ny * y) / size for x, y in q]
                if max(a) <= min(b) + 1 or max(b) <= min(a) + 1:
                    return True
        return False

    texts, ticks = [], set()
    for ax in fig.axes:
        for axis in (ax.xaxis, ax.yaxis):
            low, high = sorted(axis.get_view_interval())
            slack = 1e-9 * abs(high - low)
            for t in axis.get_ticklabels(which="both"):
                ticks.add(id(t))
                at = t.get_position()[0 if axis is ax.xaxis else 1]
                if t.get_text() and t.get_visible() and axis.get_visible() and low - slack <= at <= high + slack:  # (a twin axis keeps its x labels, unseen)
                    texts.append(t)
    for t in fig.findobj(Text):
        if id(t) not in ticks and t.get_visible() and t.get_text().strip() and t.get_figure() is not None:
            texts.append(t)
    shapes = [polygon(t) for t in texts]
    out = []
    for t, shape in zip(texts, shapes):
        xs, ys = [x for x, _ in shape], [y for _, y in shape]
        if min(xs) < -1 or max(xs) > fig.bbox.x1 + 1 or min(ys) < -1 or max(ys) > fig.bbox.y1 + 1:
            out.append(f"outside figure: {t.get_text()[:30]!r}")
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            if not apart(shapes[i], shapes[j]):
                out.append(f"overlap: {texts[i].get_text()[:25]!r} / {texts[j].get_text()[:25]!r}")
    return out


# --------------------------------------------------------------------------------------------------


def safe_names(code: str, taken: set[str], sheet: str) -> str:
    """Write the sheet's real name where the code has its token, and give every helper variable of the chart (data, fig, ax, ...)
    another name when a sheet or a single value of the document has it, so that the chart never overwrites the user's data."""
    import ast
    import io
    import tokenize

    stores = {n.id for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    taken = taken | {"pd", "np", "plt"}
    rename = {}
    for name in sorted(stores & taken):
        new = name + "_"
        while new in taken or new in stores or new in rename.values():
            new += "_"
        rename[name] = new
    rename[SHEET] = sheet
    edits, depth, prev, toks = [], 0, None, list(tokenize.generate_tokens(io.StringIO(code).readline))
    for i, t in enumerate(toks):
        if t.type == tokenize.OP and t.string in "([{":
            depth += 1
        elif t.type == tokenize.OP and t.string in ")]}":
            depth -= 1
        elif t.type == tokenize.NAME and t.string in rename and not (prev is not None and prev.string == "."):
            nxt = next((u for u in toks[i + 1 :] if u.type not in (tokenize.NL, tokenize.COMMENT)), None)
            keyword_arg = depth > 0 and prev is not None and prev.string in "(," and nxt is not None and nxt.string == "="
            if not keyword_arg or t.string == SHEET:
                edits.append((t.start, t.end, rename[t.string]))
        if t.type not in (tokenize.NL, tokenize.COMMENT):
            prev = t
    lines = code.split("\n")
    for (row, a), (_, b), text in reversed(edits):
        lines[row - 1] = lines[row - 1][:a] + text + lines[row - 1][b:]
    return "\n".join(lines)


def has_values(series: pd.Series, chunk: int = 1_000_000) -> bool:
    """Is any cell filled in? Stops at the first filled chunk, so a normal column is looked at only briefly."""
    for start in range(0, len(series), chunk):
        if series.iloc[start : start + chunk].notna().any():
            return True
    return False


def has_inf(series: pd.Series) -> bool:
    if getattr(series.dtype, "kind", "O") != "f":
        return False
    return bool(np.isinf(series.to_numpy(dtype="float64", na_value=np.nan)).any())


def assign_code(sheet: str, parts: list[tuple[object, str]]) -> str:
    """`sheet.assign(y=...)`: a copy of the sheet with some columns replaced."""
    if all(isinstance(k, str) and k.isidentifier() and not keyword.iskeyword(k) for k, _ in parts):
        return wrap(f"{sheet}.assign(", [f"{k}={v}" for k, v in parts], ")")
    return wrap(f"{sheet}.assign(**{{", [f"{lit(k)}: {v}" for k, v in parts], "})")


def assign_lines(target: str, sheet: str, parts: list[tuple[object, str]]) -> list[str]:
    """Statements assigning `target` as a copy of `sheet` with columns replaced (handles non-string column labels)."""
    if all(isinstance(k, str) for k, _ in parts):
        return [f"{target} = {assign_code(sheet, parts)}"]
    return [f"{target} = {sheet}.copy()", *(f"{target}[{lit(k)}] = {v}" for k, v in parts)]


def upper(text: str) -> str:
    """The first letter in capitals and the rest as it is (str.capitalize would lower the names inside)."""
    return text[:1].upper() + text[1:]


class Chart:
    def __init__(self, p: dict, frames: dict[str, pd.DataFrame]):
        p = {**p}  # settings the page may name another way
        for new, old in (("row", "rows"), ("ymin", "y_min"), ("ymax", "y_max"), ("xmin", "x_min"), ("xmax", "x_max")):
            if p.get(new) is None and p.get(old) is not None:
                p[new] = p[old]
        self.p = p
        self.kind = p.get("kind")
        if self.kind not in KINDS:
            raise OpError(f'Unknown chart type "{self.kind}". Choose one of {", ".join(KINDS)}.')
        self.real = p.get("sheet")
        if self.real not in frames:
            raise OpError(f'There is no sheet called "{self.real}".')
        self.s = SHEET  # the sheet's name in the code: a token of its own, put right at the end (see safe_names)
        self.df = frames[self.real]
        self.src = self.s  # where the points are read from (a sample of the sheet for a huge scatter chart)
        self.whole_src = self.s  # the whole sheet, also inside the loop of a chart in panels (where `src` is one panel)
        if self.df.shape[0] == 0 or self.df.shape[1] == 0:
            raise OpError("The sheet has no data to chart.")
        self._dups = np.asarray(self.df.columns.duplicated(keep=False))
        self._dtypes: list | None = None  # of the columns, read once (a sheet can have thousands of columns)
        self.x = self.col("x")
        raw = p.get("y")
        raw = [] if raw is None else raw if isinstance(raw, (list, tuple)) else [raw]
        self.ys = list(dict.fromkeys(self.check(v) for v in raw))
        self.group = self.col("group")
        raw = p.get("series_names")
        self.series_names = {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}  # legend texts chosen by the user
        self.label_col = self.col("label_col")  # scatter: a column whose value is written at each point
        raw = p.get("y2")  # columns drawn against a second y axis on the right
        raw = [] if raw is None else raw if isinstance(raw, (list, tuple)) else [raw]
        self.y2 = list(dict.fromkeys(self.check(v) for v in raw))
        self.agg_y2: str | None = None  # how the rows are summarised for the right axis (None: as for the left one, unless that makes no sense)
        self.step = 1  # every n-th column of a crowd of lines
        if self.many() and p.get("row") is None and not p.get("all_lines") and len(self.ys) > MAX_ALL_LINES:
            self.step = -(-len(self.ys) // MAX_ALL_LINES)
        self.error_ids: list[int] = []
        self.prelude: list[str] = []
        self.agg = p.get("agg") or None
        if self.agg not in (None, *AGGS):
            raise OpError(f'"{self.agg}" is not a summary I know. Use one of {", ".join(AGGS)}.')
        self.top = self.whole("top", 1)
        self.bins = self.whole("bins", 1)
        self.percent = p.get("stacked") == "percent"  # stacked bars that each add up to 100 %
        self.stacked = None if p.get("stacked") is None else bool(p["stacked"])  # None: the default of the kind
        self.diverging = bool(p.get("diverging"))  # stacked horizontal bars of a scale of answers, from the middle
        self.scale = {k: self.scale_of(k) for k in ("x", "y", "y2")}  # "linear" | "log" | "symlog" of the x axis, of the value (y) axis and of the second one
        self.log_x, self.log_y = self.scale["x"] == "log", self.scale["y"] == "log"
        self.scale_color = self.option("scale_color", SCALES, "linear")
        self.linthresh = self.number("linthresh", None, low=1e-300)
        self.more: list[str] = []  # sentences added to `drawn`
        self.sample: dict | None = None  # a scatter chart that draws a sample: {"shown", "of", "offer"}
        self.points = bool(p.get("points")) and self.kind in ("bar", "barh", "box")  # every value beside its bar or box
        self.density = bool(p.get("density")) and self.kind == "scatter"  # hexagons counted over all rows instead of points
        self.hist_density = bool(p.get("density")) and self.kind == "hist"  # a histogram of shares: every group has the area 1
        self.numbers: dict[str, np.ndarray | None] = {}  # the numbers drawn on each axis ("x", "y"), set by the kind before `finish`
        self.matrix_cols = 0  # columns of a heatmap of values, once chosen
        self.matrix = bool(p.get("matrix")) or p.get("values") is True  # heatmap: the values themselves, not the correlation
        self.x_time = bool(p.get("x_time"))  # x is a text column whose values are times: parsed once, drawn as they are
        self.row_labels = self.option("row_labels", ("number", "index"), "number")  # how a drawn row is named
        self.gap_mode = self.option("gaps", GAP_MODES, "connect")  # a line through a regular series with missing steps: joined, or open there
        self.skip_totals = bool(p.get("skip_totals"))
        self.total_rows: list = []  # categories (x) that look like a total row, and columns (y) that look like a total column
        self.total_cols: list[int] = []
        self.rows = self.row_list()  # line: the rows whose values are drawn across the chosen columns
        self.xr: int | None = None  # the row that holds the positions (fibre sensors, spectra): then rows are drawn against it
        self.setup_axis()
        self.square = False  # a heatmap of a table whose row names are its column names (a correlation table): drawn as it is
        if self.kind == "heatmap" and self.xr is None and not self.matrix and self.square_table():
            self.matrix = self.square = True
            self.more.append("This sheet already is a square table (its row names are its column names, like a correlation table), so it is drawn as it is, not correlated again.")
        self.x_by = p.get("x_by") or None
        if self.x_by is not None:
            if self.x_by not in PERIODS:
                raise OpError(f'"{self.x_by}" is not a period I know. Use one of {", ".join(PERIODS)}.')
            if self.x is None or self.ckind(self.x) != "date":
                raise OpError("Grouping by a period needs a date column for x.")
            self.agg = self.agg or "sum"  # several rows share a period, so they are added up
        self.legend_mode = self.option("legend", LEGENDS, "auto", {True: "auto", False: "none"})
        self.show_legend = self.legend_mode != "none"
        self.labels = bool(p.get("labels"))
        self.label_format = self.option("label_format", LABEL_FORMATS, "auto")
        self.errors = self.option("errors", ERRORS, None)
        self.error_value = self.number("error_value", 5.0, low=0)
        raw = p.get("error_cols")
        self.error_cols = [] if raw is None else [self.check(v) for v in (raw if isinstance(raw, (list, tuple)) else [raw])]
        self.var: dict[int, str] = {}  # a column that the code names by a variable (panels of value columns)
        self.find_totals()
        self.read_numbers()
        self.sort = self.option("sort", SORTS, None)
        self.grid = self.option("grid", GRIDS, None)
        self.trend = self.option("trend", ("linear", "moving"), None)
        self.trend_window = self.whole("trend_window", 2)
        self.ref_line = self.reference()
        self.ref_label = p.get("ref_label") or None
        self.marker = None if p.get("marker") is None else bool(p["marker"])
        self.line_width = self.number("line_width", None, low=0.1)
        self.line_style = self.option("line_style", LINE_STYLES, None)
        self.bar_width = self.number("bar_width", None, low=0.05)
        if self.bar_width is not None and self.bar_width > 1:
            raise OpError('"bar_width" must be between 0.05 and 1.')
        self.alpha = self.number("alpha", None, low=0)
        if self.alpha is not None and self.alpha > 1:
            raise OpError('"alpha" must be between 0 and 1.')
        self.x_rotation = self.option("x_rotation", (0, 45, 90), None)
        self.number_format = self.option("number_format", NUMBER_FORMATS, "auto")
        self.extent: tuple[float, float] | None = None  # lowest and highest number drawn, when known
        self.font_size = self.whole("font_size", 4)
        self.width = self.number("width", 8.0, low=1)
        self.height = self.number("height", 4.5, low=1)
        if self.font_size is None:  # a picture of another size gets the text size that suits it, written like a chosen one
            self.font_size = self.suited_size()
        self.stacked_legend = 0.0
        self.adapt = False
        self.late: list[str] = []  # lines that come after the text sizes (a smaller size of the category names)
        self.tick_size: float | None = None  # a smaller size of the category names under the bars
        self.tilt: int | None = None  # the category names under bars stand upright (see `wrap_category_names`)
        self.side_room = 0.0  # inches the category names beside a horizontal bar take
        self.wrapped: list[str] | None = None  # the category names as they are broken into lines (see `wrap_category_names`)
        self._orders: tuple[list | None, list | None] | None = None
        self.compact = 0  # 0: normal; 1: smaller title and legend text; 2: the legend inside the plot (see `build`, for a picture that is small)
        self.title_align = self.option("title_align", ("left", "center"), "left")
        self.palette = self.colour_list()
        self.limits = {k: self.limit(k) for k in ("xmin", "xmax", "ymin", "ymax")}
        self.fit = self.option("fit", FITS, None)
        if self.fit and self.kind in ("line", "area", "scatter", "box"):
            self.fit_most()
        # bars and slices that share a name are added up, and so are the points of a line or area split by a group: its table has
        # one number for each x and group
        split = self.kind in ("line", "area") and self.group is not None and not self.many()
        if self.agg is None and self.x is not None and (self.kind in ("bar", "barh", "pie") or split):
            pair = [i for i in (self.x, self.group) if i is not None]
            if split and p.get("panels") not in (None, False, "columns"):
                pair.append(self.check(p["panels"]))  # each panel has a table of its own
            if self.df.iloc[:, pair].dropna().duplicated().any():
                self.agg = "sum"
        self.panel = False  # small multiples: one picture of several axes, see `panels_setup`
        self.pcols = 1
        self.panel_legend = 0  # series of a legend to be written once for all the panels
        self.axis_texts: tuple[str | None, str | None] = (None, None)
        self.panels_setup()
        self.second_axis_setup()
        self.title = self.default_title() if p.get("title") is None else p["title"]
        if self.panel and p.get("title") is None:
            self.title += f" in panels by {self.name(self.panel_by)}" if self.panel_by is not None else ""
            if self.panel_by is None and self.kind == "hist":
                self.title = "Distribution of " + ", ".join(self.panel_names[:-1]) + " and " + self.panel_names[-1]
        self.subtitle = p.get("subtitle") or ""
        self.caption = ""  # what the error bars show, written under the title
        self.drawn = ""  # one plain sentence on what is really drawn (a kind that knows better than `drawn_sentence` sets it)

    def number_blocks(self, ys: list[int], rows: int | None = None):
        """The numbers of these columns, rows in blocks, as float arrays (blank or not a number: nan). The row that holds the positions is left out."""
        per = max(1, 4_000_000 // max(len(ys), 1))
        end = len(self.df) if rows is None else min(rows, len(self.df))
        for a in range(0, end, per):
            part = self.df.iloc[a : min(a + per, end), ys]
            cols = []
            for k, i in enumerate(ys):
                col = part.iloc[:, k]
                kind = kind_of(col.dtype)
                if kind in ("bool", "date", "timedelta", "str", "category", "other"):
                    cols.append(np.full(len(col), np.nan))
                else:
                    cols.append(pd.to_numeric(col, errors="coerce").to_numpy("float64", na_value=np.nan))
            block = np.column_stack(cols) if cols else np.empty((len(part), 0))
            if self.xr is not None and a <= self.xr < a + per:
                block[self.xr - a] = np.nan
            yield block

    def fit_most(self) -> None:
        """`fit: "most"`: the value axis from the 1st to the 99th percentile of the numbers in the chosen columns with a tenth of the span as
        room: the range the page's button "Fit to most values" works out, so that both give the same picture. A limit that was set stays."""
        if self.limits["ymin"] is not None or self.limits["ymax"] is not None:
            return
        ys = [i for i in self.ys if self.ckind(i) == "number"]
        if not ys:
            return
        n = min(len(self.df), 100_000)
        stride = max(1, (n * len(ys)) // 200_000)
        taken, seen = [], 0
        for block in self.number_blocks(ys, n):
            flat = block.reshape(-1)
            flat = flat[np.isfinite(flat)]
            taken.append(flat[(-seen) % stride :: stride])
            seen += flat.size
        vals = np.sort(np.concatenate(taken)) if taken else np.empty(0)
        if self.scale["y"] == "log":
            vals = vals[vals > 0]
        if vals.size < 10:
            self.more.append("Fit to most values needs at least 10 numbers, so the whole range is shown.")
            return
        q = lambda f: vals[min(vals.size - 1, max(0, int(np.floor(f * (vals.size - 1) + 0.5))))]  # noqa: E731
        lo, hi = float(q(FIT_LOW)), float(q(FIT_HIGH))
        if self.scale["y"] == "log":
            room = 10 ** (FIT_PAD * (np.log10(hi / lo) if hi > lo else 1.0))
            lo, hi = lo / room, hi * room
        else:
            room = (hi - lo) * FIT_PAD or 1.0
            lo, hi = lo - room, hi + room
        lo, hi = float(f"{lo:.4g}"), float(f"{hi:.4g}")
        self.limits["ymin"], self.limits["ymax"] = lo, hi
        outside = total = 0
        for block in self.number_blocks(ys):
            flat = block.reshape(-1)
            flat = flat[np.isfinite(flat)]
            total += flat.size
            outside += int(((flat < lo) | (flat > hi)).sum())
        if outside:
            self.more.append(f"The value axis shows most values ({lo:g} to {hi:g}): {outside:,} of {total:,} ({outside / total:.1%}) lie outside it and are not drawn.")

    def scale_of(self, axis: str) -> str:
        v = self.p.get(f"scale_{axis}")
        if v is None:
            return "log" if self.p.get(f"log_{axis}") else "linear"
        if v not in SCALES or isinstance(v, bool):
            raise OpError(f'"scale_{axis}" must be one of {", ".join(SCALES)}.')
        return v

    def panels_setup(self) -> None:
        """`panels`: a column (one panel for each of its values) or "columns" (one panel for each value column); `share`: which axes the
        panels have in common. The picture is one figure of at most 24 panels, drawn by a loop over them."""
        v = self.p.get("panels")
        self.panel_by: int | None = None
        self.panel_count = 0
        self.panel_names: list = []
        self.share = self.option("share", SHARES, "both" if v != "columns" else "x" if self.kind in ("line", "area", "scatter") else "none")  # value columns have their own scales
        if v is None or v is False:
            return
        if self.kind not in PANEL_KINDS:
            raise OpError(f"Panels can be made of line, area, scatter, histogram, bar and box charts, not of {self.kind} charts.")
        if self.rows or self.xr is not None:
            raise OpError("Panels cannot be made of rows. Choose columns, or turn off the panels.")
        if self.group is not None and self.kind not in ("line", "area", "bar", "barh"):
            raise OpError("Only line, area and bar charts can be split by a group and be in panels at once, with the same colours in every panel. Remove the group or the panels.")
        if self.group is not None and self.distinct(self.group) > MAX_GROUPS:
            raise OpError(f'"{self.name(self.group)}" has {self.distinct(self.group)} different values: with panels, up to {MAX_GROUPS} groups can share the colours. Filter the sheet, or remove the group.')
        if self.many():
            raise OpError(f"{len(self.ys):,} value columns are too many for panels. Choose up to {MAX_PANELS}.")
        if self.errors and self.kind in ("hist", "box"):
            self.errors = None
        if v == "columns":
            if len(self.ys) < 2:
                raise OpError("Panels of columns need two or more value columns.")
            self.panel_count = len(self.ys)
            if self.panel_count > MAX_PANELS:
                raise OpError(f"{self.panel_count:,} value columns would make {self.panel_count:,} panels. Panels are limited to {MAX_PANELS}: choose fewer columns.")
            for i in self.ys:
                self.key(i)  # a name that cannot be written in code is refused here
            self.panel_names = [self.name(i) for i in self.ys]
            if len(set(self.panel_names)) < len(self.panel_names):
                raise OpError("Two of the columns have the same name. Rename one of them first.")
        else:
            by = self.check(v)
            self.panel_by = by
            self.key(by)
            if by in self.ys or by == self.x:
                raise OpError("Make the panels from another column than the x axis and the values.")
            names = self.series(by).drop_duplicates()
            self.panel_count = len(names)
            if self.panel_count > MAX_PANELS:
                raise OpError(f'"{self.name(by)}" has {self.panel_count:,} different values, so it would make {self.panel_count:,} panels. '
                              f"Panels are limited to {MAX_PANELS}. Filter the sheet to fewer values, or choose another column.")
            self.panel_names = [str(n) if pd.notna(n) else "(blank)" for n in names]
        self.panel = True
        n = self.panel_count
        self.pcols = {1: 1, 2: 2, 3: 3, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4}.get(n, int(np.ceil(np.sqrt(n))))
        rows = -(-n // self.pcols)
        if self.p.get("width") is None:
            self.width = float(min(12.0, max(6.5, 2.9 * self.pcols + 0.8)))
        if self.p.get("height") is None:
            self.height = float(min(11.0, max(4.0, 2.3 * rows + 1.2)))
        if self.p.get("font_size") is None:  # a size that suits the picture, a point less when there are many small panels
            self.font_size = self.suited_size()
            if n > 3:
                self.font_size = max(7, (self.font_size or 10) - 1)

    @property
    def biggest(self) -> int:
        """Rows of the largest panel (or of the sheet)."""
        if self.panel and self.panel_by is not None:
            return int(self.series(self.panel_by).value_counts(dropna=False).max())
        return len(self.df)

    def suited_size(self) -> int | None:
        """The text size (points) that suits a picture of another size than the default; None for the default size."""
        if (self.width, self.height) == (8.0, 4.5):
            return None
        scale = min(1.5, max(0.7, min(self.width / 8, self.height / 4.5) ** 0.5))
        size = round(10 * scale)
        return None if size == 10 else size

    @property
    def sized(self) -> bool:
        """Is the picture another size than the default? Only then does the layout adapt to the size."""
        return self.adapt or (self.width, self.height) != (8.0, 4.5)

    @property
    def title_scale(self) -> float:
        return self.title_size / self.pt

    @property
    def title_size(self) -> float:
        return self.pt + (1 if self.compact else 2)

    @property
    def legend_size(self) -> float:
        return self.pt - (1 if self.compact else 0)

    @property
    def pt(self) -> float:
        return self.font_size or 10.0

    def text_width(self, text: str, scale: float = 1.0) -> float:
        """Inches a text takes at the base size (times scale), measured with the font matplotlib draws with."""
        from matplotlib.font_manager import FontProperties
        from matplotlib.textpath import text_to_path

        import warnings

        prop = FontProperties(size=self.pt * scale)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a glyph DejaVu lacks is drawn with the fallback font: only its width is a guess here
            return max((text_to_path.get_text_width_height_descent(line, prop, False)[0] for line in str(text).split("\n")), default=0.0) / 72

    def colorbar(self, mappable: str, label: str | None = None, extra: str = "") -> list[str]:
        """The colour bar, its numbers and its label in the chosen text size."""
        args = f"{mappable}, ax=ax" + (f", label={lit(label)}" if label else "") + extra
        if not self.font_size:
            return [f"fig.colorbar({args})"]
        return [f"bar = fig.colorbar({args})", f"bar.ax.tick_params(labelsize={self.font_size})"] + ([f"bar.ax.yaxis.label.set_size({self.font_size})"] if label else [])

    def fit_label(self, text, length: float, size: float | None = None, axis: str | None = None):
        """An axis label that is longer than its axis is broken into lines, after a space, an underscore or a hyphen. When one word of it is wider
        than the axis, the text gets smaller first (down to 80 %, for the `axis` named, such as "ax.xaxis") and is broken inside the word only then."""
        scale = (size / self.pt) if size else 1.0
        if not isinstance(text, str) or "\n" in text or self.text_width(text, scale) <= 0.92 * length:
            return text
        room = 0.92 * max(length, 0.5)
        parts = re.findall(r"[^ _-]+[ _-]*|[ _-]+", text)
        for shrink in (1.0, 0.9, 0.8) if axis else (1.0,):
            if all(self.text_width(p.strip(), scale * shrink) <= room for p in parts):
                lines, line = [], ""
                for part in parts:
                    if line and self.text_width((line + part).strip(), scale * shrink) > room:
                        lines.append(line.strip())
                        line = ""
                    line += part
                if shrink < 1:
                    self.late.append(f"{axis}.label.set_size({self.pt * shrink:.1f})")
                return "\n".join(lines + [line.strip()])
        n = max(2, -(-int(100 * self.text_width(text, scale)) // int(100 * room)))
        return "\n".join(textwrap.wrap(text, max(12, -(-len(text) // n) + 2)))

    def plot_width(self) -> float:
        """About how wide the axes get, in inches."""
        return max((self.width - 1.1 * self.pt / 10 - self.side_room) / self.pcols, 0.5)

    def legend_names(self) -> list[str]:
        if self.group is not None:
            names = [str(v) for v in self.series(self.group).dropna().unique()[:30]]
        elif self.xr is not None:
            names = list(self.axis_names().values())
        elif self.rows:
            names = [f"row {self.row_name(r)}" for r in self.rows]
        else:
            names = [self.name(i) for i in self.ys[:30]]
        if self.group is None:
            names = [self.series_names.get(n, n) for n in names] + [f"{self.name(i)} (right)" for i in self.y2]
        if self.trend == "moving":
            names += [f"{n} ({self.trend_window or 3}-point average)" for n in names]
        elif self.trend == "linear":
            names.append("y = 0.00249 x^1.97 (R² of the logged values = 0.00012)" if "log" in (self.scale["x"], self.scale["y"]) else "y = 0.00249x + 29.1 (R² = 0.00012)")
        return names or [""]

    def wrap(self, text: str, room: float, scale: float = 1.0) -> str:
        """The text broken at spaces into lines no wider than room (inches), when it does not fit on one."""
        if not text or self.text_width(text, scale) <= room:
            return text
        lines, line = [], ""
        for word in text.split(" "):
            more = f"{line} {word}" if line else word
            if line and self.text_width(more, scale) > room:
                lines.append(line)
                line = word
            else:
                line = more
        return "\n".join(lines + [line])

    # ---- parameters
    def row_list(self) -> list[int]:
        raw = self.p.get("row")
        if raw is None:
            return []
        raw = raw if isinstance(raw, (list, tuple)) else [raw]
        n = len(self.df)
        for v in raw:
            if isinstance(v, bool) or not isinstance(v, (int, np.integer)) or not 0 <= v < n:
                shown = v + 1 if isinstance(v, (int, np.integer)) and not isinstance(v, bool) else v
                raise OpError(f"Row {shown} does not exist. The sheet has {n} rows.")
        if len(raw) > MAX_GROUPS and self.p.get("x_row") is None:
            raise OpError(f"Choose up to {MAX_GROUPS} rows to draw.")
        return list(dict.fromkeys(int(v) for v in raw))

    def setup_axis(self) -> None:
        """`x_row`: the row that holds the positions. The columns drawn are one part (`All Gages[...]`), the rows against it."""
        v = self.p.get("x_row")
        self.axis: dict = {}
        if v is None:
            return
        n = len(self.df)
        if isinstance(v, bool) or not isinstance(v, (int, np.integer)) or not 0 <= v < n:
            raise OpError(f"Row {v + 1 if isinstance(v, (int, np.integer)) and not isinstance(v, bool) else v} does not exist. The sheet has {n} rows.")
        if self.kind not in ("line", "heatmap"):
            return  # left over from another kind: ignored
        self.xr = int(v)
        self.step = 1
        self._dtypes = None
        numeric = rowaxis.numeric_mask(self.df, [d for d in self.df.dtypes] if self._dtypes is None else self._dtypes)
        found = rowaxis.scan(self.df.columns, numeric)
        label = self.p.get("part") or None
        if label is not None and label not in {f["label"] for f in found}:
            raise OpError(f'There is no part called "{label}". The parts are: {", ".join(f["label"] for f in found) or "none"}.')
        chosen = label if label is not None else rowaxis.default_part(found)
        pos = rowaxis.part_positions(self.df.columns, chosen, numeric, found)
        if label is None and self.ys:
            mine = [i for i in self.ys if numeric[i]]
            inside = [i for i in mine if chosen is not None and i in set(pos.tolist())]
            pos = np.asarray(inside if len(inside) >= 2 else mine, dtype=int)
            if len(inside) < 2:
                chosen = None
        if len(pos) < 2:
            raise OpError("The positions need two or more number columns to be drawn across. Choose a part or the columns.")
        if len(set(self.df.columns[pos])) < len(pos) and self.df.columns.duplicated().any():
            pass  # duplicate names: the code then picks the columns by position
        self.ys = [int(i) for i in pos]
        self.rows = [r for r in self.rows if r != self.xr]
        if not self.rows:
            raise OpError("Choose the rows to draw besides the row that holds the positions.")
        texts = rowaxis.text_columns(self.df, numeric)
        self.axis = {"part": chosen, "texts": texts, "numeric": numeric}
        xl, yl = rowaxis.axis_labels(self.df, self.xr, self.rows, self.p.get("notes") if isinstance(self.p.get("notes"), dict) else None, texts)
        self.axis["xlabel"] = self.p.get("xlabel") or xl or "position"
        self.axis["ylabel"] = self.p.get("ylabel") or yl or "value"

    def row_name(self, r: int) -> str:
        """What a drawn row is called: its number as the grid shows it (counted from 1), or its index label."""
        return str(r + 1) if self.row_labels == "number" else str(self.df.index[r])

    def axis_names(self) -> dict[int, str]:
        """How the drawn rows are called (time of day when they are all of one day)."""
        if "names" not in self.axis:
            full = rowaxis.labels(self.df, self.rows, self.axis["texts"])
            day, short = rowaxis.split_day(full)
            self.axis["names"], self.axis["day"] = short, day
        return self.axis["names"]

    def check(self, v) -> int:
        n = self.df.shape[1]
        if isinstance(v, bool) or not isinstance(v, (int, np.integer)) or not 0 <= v < n:
            raise OpError(f"Column {v} does not exist. The sheet has {n} columns.")
        return int(v)

    def col(self, key) -> int | None:
        v = self.p.get(key)
        return None if v is None else self.check(v)

    def whole(self, key, low) -> int | None:
        v = self.p.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v or v < low:
            raise OpError(f'"{key}" must be a whole number of at least {low}.')
        return int(v)

    def option(self, key, allowed, default, aliases=None):
        v = self.p.get(key)
        if v is None:
            return default
        if aliases and isinstance(v, bool):
            return aliases[v]
        if v not in allowed or isinstance(v, bool):
            raise OpError(f'"{key}" must be one of {", ".join(map(str, allowed))}.')
        return v

    def number(self, key, default, low=None):
        v = self.p.get(key)
        if v is None:
            return default
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v) or (low is not None and v < low):
            raise OpError(f'"{key}" must be a number' + (f" of at least {low:g}." if low is not None else "."))
        return float(v)

    def reference(self):
        v = self.p.get("ref_line")
        if v is None or v in ("mean", "median"):
            return v
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v):
            raise OpError('"ref_line" must be a number, "mean" or "median".')
        return v

    def colour_list(self) -> list[str]:
        given = self.p.get("colors")
        if given:
            if not isinstance(given, (list, tuple)) or not all(isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) for v in given):
                raise OpError('"colors" must be a list of colours written like #257de0.')
            return [v.lower() for v in given]
        name = self.option("palette", tuple(PALETTES), "default")
        if name == "default" and self.group is not None and self.ckind(self.group) == "text":
            values = self.series(self.group).dropna().unique()
            if 2 <= len(values) <= MAX_GROUPS and word_scale(values):  # a scale of answers: negative, grey, positive
                return diverging_colors(len(values))
        return PALETTES[name]

    def limit(self, key):
        """A number, or a date written as text when that axis shows dates."""
        v = self.p.get(key)
        if v is None or v == "":
            return None
        if isinstance(v, str):
            try:
                v = float(v)
            except ValueError:
                try:
                    stamp = pd.Timestamp(v)
                except (ValueError, TypeError):
                    raise OpError(f'"{key}" is not a number or a date: {v}.') from None
                if pd.isna(stamp):
                    raise OpError(f'"{key}" is not a number or a date: {v}.')
                return stamp
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v):
            raise OpError(f'"{key}" must be a number.')
        return v

    def draws_dollars(self) -> bool:
        """Does a text of the chart hold two or more $ signs? Matplotlib would draw the part between them as math text."""
        def many(text) -> bool:
            return isinstance(text, str) and text.count("$") >= 2

        used = [i for i in (self.x, self.group, *(self.ys if self.xr is None else ()), *self.error_cols) if i is not None]
        texts = [self.title, self.subtitle, self.p.get("xlabel"), self.p.get("ylabel"), self.ref_label, *(self.name(i) for i in used)]
        if any(many(t) for t in texts):
            return True
        for i in (self.x, self.group):  # category names, legend entries and pie labels
            if i is not None and self.ckind(i) == "text":
                values = self.series(i).head(200_000).dropna().astype(str)
                if values.str.count(r"\$").ge(2).any():
                    return True
        return False

    def square_table(self) -> bool:
        """Are the rows named by the same names as the number columns (a correlation or distance table)?"""
        ids = self.ys or [i for i in range(self.df.shape[1]) if self.ckind(i) in ("number", "bool")]
        if len(ids) < 2 or len(ids) != len(self.df):
            return False
        label = self.x if self.x is not None else next((i for i in range(self.df.shape[1]) if self.ckind(i) == "text" and i not in ids), None)
        if label is not None:
            rows = self.df.iloc[:, label]
        elif not isinstance(self.df.index, pd.RangeIndex) and self.df.index.is_unique:
            rows = self.df.index.to_series()
        else:
            return False
        names = [str(self.df.columns[i]) for i in ids]
        return not rows.isna().any() and len(set(names)) == len(names) and sorted(rows.astype(str)) == sorted(names)

    def read_numbers(self) -> None:
        """Columns the chart reads as numbers are made ready: object columns of numbers go through pd.to_numeric, infinite
        values become blank (drawn as gaps), and a column with nothing in it is refused in plain words."""
        numbers = [*self.ys, *self.y2, *self.error_cols] + ([self.x] if self.x is not None and self.kind in ("scatter", "hist") else [])
        if self.xr is not None:
            return  # a row across positions: looked at when the picture is made
        if self.kind == "heatmap" and not self.ys:
            numbers = [i for i in range(self.df.shape[1]) if i != self.x and self.ckind(i) != "date"] if self.matrix else list(range(self.df.shape[1]))
        # settings left over from another chart kind are ignored when drawing, so they must not be refused here
        x = None if self.kind == "heatmap" or (self.kind == "hist" and self.ys) else self.x
        group = None if self.kind == "heatmap" else self.group
        errors = self.error_cols if self.kind in ("line", "bar", "barh", "scatter") else []
        used = list(dict.fromkeys(i for i in (x, *self.ys, *self.y2, group, *errors) if i is not None))
        block = self.group is None and (
            (self.kind == "heatmap" and self.matrix) or (self.kind == "line" and (bool(self.rows) or len(self.ys) > MAX_LINES))
        )  # a picture of many columns: an empty column is a gap
        self._arr = None  # the numbers of a value picture, read once
        self.block_inf = False  # infinite values in the block drawn: the code turns them into gaps in one step
        drawn: set[int] = set()
        if block:  # whole-block work: only the columns and rows that are drawn are looked at
            ids = self.ys[:: self.step] if self.ys else [i for i in numbers if self.plain_kinds([i], "fib")]
            if ids and self.plain_kinds(ids, "fib"):
                part = self.df.iloc[self.rows, ids] if self.rows else self.df.iloc[:, ids]
                arr = part.to_numpy("float64", na_value=np.nan)
                inf = np.isinf(arr)
                if inf.any():
                    self.block_inf = True
                    arr = np.where(inf, np.nan, arr)
                if np.isnan(arr).all():
                    raise OpError("The chosen columns hold no numbers, so there is nothing to draw.")
                drawn = set(self.ys or ids)
                if self.kind == "heatmap":
                    self._arr = arr
            elif ids and not self.df.iloc[:, ids].notna().to_numpy().any():
                raise OpError("The chosen columns hold no numbers, so there is nothing to draw.")
        empty_ok = set(self.ys) if block else set()
        for i in used:  # nothing to draw from an empty column
            if block and i in empty_ok:
                continue
            if not has_values(self.series(i)):
                if i == self.group:
                    raise OpError(f'"{self.name(i)}" is empty, so there is nothing to split by. Pick another column, or none.')
                raise OpError(f'"{self.name(i)}" is empty. Pick another column.')
        if drawn:  # plain numbers read as a block need no repair column by column
            numbers = [i for i in numbers if i not in drawn]
        plain = not any(self._dups[i] or isinstance(self.df.columns[i], tuple) for i in numbers)
        fixes: dict[int, str] = {}
        if plain:
            for i in dict.fromkeys(numbers):
                series = self.series(i)
                text = f"pd.to_numeric({self.s}[{lit(self.df.columns[i])}])" if numeric_object(series) else None
                if text:
                    series = pd.to_numeric(series)
                if has_inf(series):
                    text = (text or f"{self.s}[{lit(self.df.columns[i])}]") + ".replace([np.inf, -np.inf], np.nan)"
                    series = series.replace([np.inf, -np.inf], np.nan)
                    if not has_values(series):
                        raise OpError(f'"{self.name(i)}" holds only infinite values. Pick another column.')
                if text:
                    if not fixes:
                        self.df = self.df.copy()
                    fixes[i] = text
                    self.df.isetitem(i, series)
                    self._dtypes = None
        if fixes:
            parts = [(self.df.columns[i], text) for i, text in fixes.items()]
            base = self.src  # the sheet, or its rows without the totals
            self.src = "clean" if any("np.inf" in t for _, t in parts) else "numbers"
            self.prelude = [*self.prelude, *assign_lines(self.src, base, parts)]
        self.check_rows()

    def find_totals(self) -> None:
        """A category or a value column called Total (a pivot table's last row and column) is drawn like the others and dwarfs them:
        the sentence under the picture says so, and `skip_totals` leaves them out."""
        if self.kind not in ("bar", "barh", "pie", "line", "area") or self.rows or self.xr is not None or self.many():
            return
        names: list = []
        if self.x is not None and self.ckind(self.x) == "text" and not self.x_by:
            names = [v for v in self.series(self.x).dropna().unique() if isinstance(v, str) and TOTAL_NAME.fullmatch(v)]
        cols = [i for i in self.ys + self.y2 if TOTAL_NAME.fullmatch(self.name(i))] if len(self.ys + self.y2) > 1 else []
        self.total_rows, self.total_cols = names, cols
        if not (names or cols):
            return
        what = [f'the {"rows" if len(names) > 1 else "row"} "{", ".join(names)}"'] if names else []
        what += [f'the {"columns" if len(cols) > 1 else "column"} "{", ".join(self.name(i) for i in cols)}"'] if cols else []
        if not self.skip_totals:
            one = len(names) + len(cols) == 1
            self.more.append(f"{upper(' and '.join(what))} look{'s' if one else ''} like {'a total' if one else 'totals'}, not one more value, "
                             f"so {'it dwarfs' if one else 'they dwarf'} the others. {'It is' if one else 'They are'} drawn like the rest. Tick \"Leave out a row or column that is a total\" to leave {'it' if one else 'them'} out.")
            return
        one = len(names) + len(cols) == 1
        self.more.append(f"{upper(' and '.join(what))} {'is' if one else 'are'} left out, because {'it looks like a total' if one else 'they look like totals'}.")
        if cols:
            self.ys = [i for i in self.ys if i not in cols]
            self.y2 = [i for i in self.y2 if i not in cols]
            if not self.ys:
                raise OpError("The only value column left would be a total. Choose the columns to draw, or untick \"Leave out a row or column that is a total\".")
        if names:
            key = self.key(self.x)
            keep = ~self.series(self.x).isin(names)
            if not keep.any():
                raise OpError("Every row is a total, so there is nothing left to draw. Untick \"Leave out a row or column that is a total\".")
            has_na = bool(self.series(self.x).isna().any())
            test = f"{self.s}[{key}] != {lit(names[0])}" if len(names) == 1 and not has_na else f"~{self.s}[{key}].isin({lit(names)})"
            self.df = self.df[keep.to_numpy()]
            self.prelude = [*self.prelude, f"rows = {self.s}[{test}]"]
            self.src = "rows"

    def second_axis_setup(self) -> None:
        """`y2`: columns drawn against their own axis on the right. Only where one axis for each makes sense; what cannot go with it is named."""
        if not self.y2:
            return
        if self.kind not in ("line", "bar", "scatter"):
            raise OpError("A second y axis can be used on line, bar and scatter charts.")
        if set(self.y2) & {*self.ys, self.x}:
            raise OpError("Use different columns for the second axis than for the first axis and for x.")
        if self.x is None:
            raise OpError("A second axis needs a column for x. Choose one, or draw the columns on one axis.")
        if self.agg == "count":
            raise OpError("Counting rows has no value columns to put on a second axis. Choose another summary, or draw one axis.")
        if not self.ys:
            raise OpError("Choose the value columns of the left axis too: a second axis is the right one of two.")
        for what, on in (("a group", self.group is not None), ("rows across columns", bool(self.rows) or self.xr is not None), ("panels", self.p.get("panels") not in (None, False)),
                         ("error bars", bool(self.errors)), ("numbers on the chart", self.labels), ("a trend line", bool(self.trend)), ("many lines", self.many()),
                         ("a stacked chart", bool(self.stacked)), ("density", self.density)):
            if on:
                raise OpError(f"A second axis cannot be combined with {what} yet. Remove one of them.")
        for i in self.y2:
            self.need_numbers(i)
        chosen = self.p.get("agg_y2") or None
        if chosen not in (None, *AGGS):
            raise OpError(f'"{chosen}" is not a summary I know. Use one of {", ".join(AGGS)}.')
        if chosen is None and self.agg == "sum" and all(INTENSIVE.search(self.name(i)) for i in self.y2):
            chosen = "mean"  # a temperature, a rate, a price... is not added up over the rows of a period
            self.more.append(f"The right axis shows the average of {', '.join(self.name(i) for i in self.y2[:3])} (values like these are not added up).")
        self.agg_y2 = chosen or self.agg

    def check_rows(self) -> None:
        """Something has to be drawn: some row needs both an x and a y."""
        if self.x is None or not self.ys or self.kind not in ("bar", "barh", "line", "area", "pie", "scatter") or self.agg == "count" or (self.rows and self.kind == "line"):
            return
        x = self.series(self.x).notna()
        if len(self.ys) > MAX_LINES:
            seen = self.df.iloc[:, self.ys[:: self.step]].notna().any(axis=1)
        else:
            seen = pd.Series(False, index=self.df.index)
            for i in self.ys:
                seen |= self.series(i).notna()
        if not (x & seen).any():
            names = " and ".join(f'"{self.name(i)}"' for i in (self.x, *self.ys[:1]))
            raise OpError(f"{names} are never filled in the same row, so there is nothing to draw. Pick other columns.")
        if self.kind == "pie":
            if self.group is not None:
                raise OpError(f'A pie chart cannot be split by "{self.name(self.group)}". Remove the split, or use a bar chart.')
            for i in self.ys:
                if self.agg != "count":
                    self.need_numbers(i)
                values = self.series(i)
                if self.agg != "count" and values.min() < 0:
                    raise OpError(f'A pie chart cannot show negative values, and "{self.name(i)}" has some. Try a bar chart instead.')
                if values.notna().any() and (values.abs().max() == 0):
                    raise OpError(f'All values of "{self.name(i)}" are zero, so there is nothing to draw as a pie. Pick another column.')

    # ---- columns
    def name(self, i: int) -> str:
        label = self.df.columns[i]
        text = " / ".join(str(part) for part in label if str(part)) if isinstance(label, tuple) else str(label)
        return " ".join(text.split()) or text  # shown without the stray spaces of "Customer " (the code keeps the real name)

    def x_text(self) -> str:
        """The name of x, with the period when x is grouped by one ("date (month)"), unless the name says it already ("month")."""
        name = self.name(self.x)
        return f"{name} ({self.x_by})" if self.x_by and self.x_by.lower() not in name.lower() else name

    def pretty(self, i: int) -> str:
        """A column's name for a title: "Profit_sum" (made by Summarize by group) is Profit, and underscores are spaces."""
        name = self.name(i)
        short = re.sub(r"[_ ](?:sum|mean|median|min|max|count|nunique|std|first|last)$", "", name)
        return (short if short and not name.isdigit() else name).replace("_", " ")

    def key(self, i: int) -> str:
        if i in self.var:
            return self.var[i]
        if self._dups[i]:
            raise OpError(f'Two columns are called "{self.name(i)}". Rename one of them first.')
        if isinstance(self.df.columns[i], tuple):
            raise OpError(f'Column "{self.name(i)}" has a two-level name. Rename it first, then chart it.')
        return lit(self.df.columns[i])

    def keys(self, idx) -> str:
        return "[" + ", ".join(self.key(i) for i in idx) + "]"

    def columns_code(self, idx: list[int], frame: str | None = None, step: int = 1) -> str:
        """The chosen columns as code: a list of names, or for many a slice of a run of columns ("a":"b")."""
        frame = frame or self.src
        if step > 1:
            runs = np.split(np.asarray(idx), np.flatnonzero(np.diff(idx) != 1) + 1)
            if len(runs) == 1:
                return f"{frame}.iloc[:, {idx[0]}:{idx[-1] + 1}:{step}]"
            return f"{frame}.iloc[:, np.r_[{', '.join(f'{r[0]}:{r[-1] + 1}' for r in runs)}][::{step}]]"
        if len(idx) <= MAX_NAMES:
            return f"{frame}[{self.keys(idx)}]"
        runs = np.split(np.asarray(idx), np.flatnonzero(np.diff(idx) != 1) + 1)
        names = self.df.columns
        if len(runs) == 1:
            first, last = names[idx[0]], names[idx[-1]]
            if not self._dups.any() and isinstance(first, str) and isinstance(last, str):
                return f"{frame}.loc[:, {lit(first)}:{lit(last)}]"
            return f"{frame}.iloc[:, {idx[0]}:{idx[-1] + 1}]"
        return f"{frame}.iloc[:, np.r_[{', '.join(f'{r[0]}:{r[-1] + 1}' for r in runs)}]]"

    def plain_kinds(self, idx: list[int], kinds: str) -> bool:
        """Are all these columns plain numpy columns of one of these kinds? Read from the dtypes, not column by column."""
        if self._dtypes is None:
            self._dtypes = list(self.df.dtypes)
        return all(isinstance(d, np.dtype) and d.kind in kinds for d in map(self._dtypes.__getitem__, idx))

    def floats(self, idx: list[int]) -> str:
        """".astype(float)" when the columns are not plain numbers of one kind (true/false or nullable ones mixed in)."""
        return "" if self.plain_kinds(idx, "fi") else ".astype(float)"

    def many(self) -> bool:
        return self.kind == "line" and len(self.ys) > MAX_LINES and self.group is None

    def ref(self, i: int) -> str:
        return f"{self.src}[{self.key(i)}]"

    def series(self, i: int) -> pd.Series:
        return self.df.iloc[:, i]

    def ckind(self, i: int) -> str:
        if self._dtypes is None:
            self._dtypes = list(self.df.dtypes)
        k = kind_of(self._dtypes[i])
        return {"int": "number", "float": "number", "bool": "bool", "date": "date"}.get(k, "text")

    def need_numbers(self, i: int) -> None:
        if self.ckind(i) != "number":
            raise OpError(
                f'"{self.name(i)}" does not hold numbers, so it cannot be plotted. Change its type to number, or use count.'
            )

    def distinct(self, i: int) -> int:
        if i == self.x and self.x_by:
            return int(self.xseries().nunique())
        return int(self.series(i).nunique())

    # ---- x made from a date column
    @property
    def time_axis(self) -> bool:
        """Line and area charts keep real dates on the axis when x is a period."""
        return self.kind in ("line", "area") and self.x_by not in (None, "weekday")

    def xseries(self) -> pd.Series:
        """The x values as they are drawn (periods already made)."""
        raw = self.series(self.x)
        if not self.x_by:
            return raw
        return eval(period_code("raw", self.x_by, raw, self.time_axis), {"raw": raw, "pd": pd})

    def xkey(self) -> str:
        return self.key(self.x) if not self.x_by else period_code(self.ref(self.x), self.x_by, self.series(self.x), self.time_axis)

    def xkind(self) -> str:
        """number text date bool, for x as drawn."""
        if not self.x_by:
            return self.ckind(self.x)
        if self.time_axis or self.x_by in ("week", "day"):
            return "date"
        return "number" if self.x_by == "year" else "text"

    def colors(self, n: int, other: bool = False, as_list: bool = False) -> str:
        """One colour as a string literal, or a list of n colours (the last one grey for "Other")."""
        if n == 1 and not other and not as_list:
            return lit(self.palette[0])
        picked = [self.palette[k % len(self.palette)] for k in range(n)]
        if other:
            picked[-1] = OTHER_COLOR
        return lit(picked)

    # ---- text
    def default_title(self) -> str:
        if self.xr is not None:
            y = re.sub(r"\s*\(.*\)$", "", self.axis["ylabel"])
            x = re.sub(r"\s*\(.*\)$", "", self.axis["xlabel"]).lower()
            y = y[:1].upper() + y[1:]
            return f"{y} over {x} and time" if self.kind == "heatmap" or self.p.get("heatmap") else f"{y} against {x}"
        names = [self.pretty(i) for i in self.ys + self.y2]
        what = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else "rows"
        if len(names) > 4:  # two of them and the number of the rest: "5 columns" says nothing; a crowd of columns is counted
            what = f"{names[0]}, {names[1]} and {len(names) - 2} more" if len(names) <= MAX_LINES else f"{len(names):,} columns"
            if self.step > 1:
                what = f"{len(self.ys[:: self.step]):,} of {what}"
        if self.kind == "line" and self.rows:
            return f"{'Row ' + ', '.join(self.row_name(r) for r in self.rows) if len(self.rows) < 4 else str(len(self.rows)) + ' rows'} across {what}"
        agg = {None: "", "count": "number of "}.get(self.agg, f"{self.agg} of ")
        x, g, k = self.x, self.group, self.kind
        if self.x_time and x is not None and k in ("line", "area", "scatter") and not self.rows:
            text = f"{what} over time"
        elif k == "scatter" and x is not None:
            text = f"{what} vs {self.name(x)}"
        elif k == "hist":
            text = f"Distribution of {names[0] if names else self.name(x) if x is not None else 'values'}"
        elif k == "box":
            by = g if g is not None else x
            text = what + (f" by {self.name(by)}" if by is not None else "")
        elif k == "heatmap":
            text = (f"Values of {what}" if names else "Values of the number columns") if self.matrix else "Correlation between columns"
        else:
            by = "" if x is None else f" by {self.x_text()}" + ("" if g is None else f" and {self.name(g)}")
            text = (f"Number of rows{by}" if self.agg == "count" and not names else f"{agg}{what}{by}")
        return text[:1].upper() + text[1:]

    def finish(self, x: str | None, y: str | None, *, grid: str | None = "y", below: bool = False,
               big: float = 0, horizontal: bool = False, counts: bool = False, ref: str | None = None,
               ref_axis: str | None = None, dates: bool = False, scalable: tuple[str, ...] = ("x", "y")) -> list[str]:
        """Labels, title, scale, limits, grid, spines and reference line: the same for every chart with axes.

        `horizontal`: the values run along the x axis (barh). `ref`: code for the numbers the reference line is taken from.
        """
        out = []
        xl, yl = self.p.get("xlabel"), self.p.get("ylabel")
        shown = (("xlabel", x if xl is None else xl), ("ylabel", y if yl is None else yl))
        if not self.panel:
            long_axis = self.plot_width() if not horizontal else max(self.height - 1.3 * self.pt / 10, 0.5)
            tall_axis = max(self.height - 1.3 * self.pt / 10 - 0.4, 0.5) if not horizontal else self.plot_width()
            shown = (("xlabel", self.fit_label(shown[0][1], long_axis, axis="ax.xaxis")), ("ylabel", self.fit_label(shown[1][1], tall_axis, axis="ax.yaxis")))
        parts = [f"{k}={lit(v)}" for k, v in shown if v is not None]
        if self.panel:  # panels share their labels: written once for the figure
            self.axis_texts = tuple(v for _, v in shown)
            out.append('ax.set(xlabel="", ylabel="")')  # pandas names the axes of a table: the figure has the names
        elif parts:
            out.append(f"ax.set({', '.join(parts)})")
        out += self.title_lines()
        value, other = ("x", "y") if horizontal else ("y", "x")
        out += self.scale_lines(value, other, ref_axis or value, scalable)
        if self.scale["y"] == "linear" and not self.diverging:
            fmt = {"1,234": "{x:,.0f}", "percent": "{x:.0%}", "$": "${x:,.%df}" % self.dollar_decimals()}.get(self.number_format)
            if self.percent and not self.diverging:  # (set only when the bars are drawn as shares)
                fmt = "{x:.0f}%"
            if self.number_format == "1.2k":
                out.append(f'ax.{value}axis.set_major_formatter(lambda v, pos: f"{{v / 1e6:g}}M" if abs(v) >= 1e6 else f"{{v / 1e3:g}}k" if abs(v) >= 1e3 else f"{{v:g}}")')
            elif fmt:
                out.append(f'ax.{value}axis.set_major_formatter("{fmt}")')
            elif big >= 1000 and not counts:
                out.append(f'ax.{value}axis.set_major_formatter("{{x:,.10g}}")')
            elif big >= 1000:
                out.append(f'ax.{value}axis.set_major_formatter("{{x:,.0f}}")')
            if horizontal and (fmt or big >= 1000):  # the wide labels would run into each other
                bins = 5
                if self.sized:
                    bins = max(2, min(8, int(self.plot_width() / (1.5 * self.text_width(f"{big * 1.2:,.0f}")))))
                out.append(f'ax.locator_params(axis="x", nbins={bins})')
        if counts and self.scale["y"] == "linear":
            out.append(f'ax.locator_params(axis="{value}", integer=True)')
        out += self.limit_lines(value, other, dates)
        shown_grid = self.grid or grid
        if shown_grid and shown_grid != "none":
            out.append("ax.grid(alpha=0.3)" if shown_grid == "both" else f'ax.grid(axis="{shown_grid}", alpha=0.3)')
        if below:
            out.append("ax.set_axisbelow(True)")
        out.append('ax.spines[["top", "right"]].set_visible(False)')
        out += self.reference_lines(ref, ref_axis or value)
        return out

    def scale_lines(self, value: str, other: str, ref_axis: str, scalable: tuple[str, ...]) -> list[str]:
        """The scale of each axis ("log", "symlog") and readable ticks on it; the numbers of the axis are looked at first: values of 0 or below
        are counted (and said in `drawn`), and settings that cannot work on a logarithmic axis are refused in a sentence."""
        out: list[str] = []
        if "linear" != self.scale["x"] or "linear" != self.scale["y"]:
            if any(self.scale[w] != "linear" and w in scalable for w in ("x", "y")):
                out.append(POWER)
        user = {value: "y", other: "x"}  # the screen axis each setting belongs to (y: the values, also when they run along x)
        for screen in (value, other):
            who = user[screen]
            mode = self.scale[who]
            if mode == "linear":
                continue
            name = "x" if who == "x" else "y"
            if who not in scalable:
                what = {"x": "a column of categories, dates or times (or the bars sit at fixed places)", "y": "no numbers"}[who]
                raise OpError(f"The {name} axis holds {what}, so it cannot have a {'logarithmic' if mode == 'log' else 'symmetric logarithmic'} scale. "
                              "Choose a number column for it, or turn the scale off.")
            arr = self.numbers.get(who)
            finite = arr[np.isfinite(arr)] if arr is not None else None
            both = self.scale["x"] != "linear" and self.scale["y"] != "linear"
            where = f"{name} axis" if both else "axis"
            if finite is not None and not finite.size:
                raise OpError(f"The {name} axis holds no numbers, so it cannot have a {'logarithmic' if mode == 'log' else 'symmetric logarithmic'} scale.")
            if mode == "log":
                if finite is not None and finite.size:
                    bad = int((finite <= 0).sum())
                    if not (finite > 0).any():
                        raise OpError(f"None of the {finite.size:,} values on the {name} axis is above 0, so a logarithmic scale cannot show them. "
                                      "Try the symmetric log scale (symlog), which handles zero and negative values.")
                    if bad:
                        self.more.append(f"{bad:,} value{'s' if bad != 1 else ''} of 0 or below cannot be shown on a logarithmic {where}.")
                lo = self.limits["ymin" if who == "y" else "xmin"]
                hi = self.limits["ymax" if who == "y" else "xmax"]
                for v in (lo, hi):
                    if v is not None and not isinstance(v, pd.Timestamp) and v <= 0:
                        raise OpError(f"The limit {v:g} cannot be used on a logarithmic {name} axis, which only has numbers above 0. Choose a limit above 0, or use the symmetric log scale.")
                if self.ref_line is not None and screen == ref_axis:
                    ref = self.ref_line
                    if ref in ("mean", "median") and finite is not None and finite.size:
                        ref = float(np.mean(finite) if ref == "mean" else np.median(finite))
                    if not isinstance(ref, str) and ref <= 0:
                        raise OpError("A reference line at 0 or below cannot be drawn on a logarithmic axis. Choose a value above 0, or use the symmetric log scale.")
                if self.errors and who == "y":
                    raise OpError("Error bars cannot be drawn on a logarithmic axis, because their lower ends can reach 0 or below. Turn off the error bars, or use the symmetric log scale.")
                out.append(f'ax.set_{screen}scale("log")')
                out += self.log_ticks(screen, finite)
            else:
                thresh = self.threshold(finite)
                out.append(f'ax.set_{screen}scale("symlog", linthresh={thresh:g})')
                # inside the linear part around 0 only 0 itself is labelled: -1, 0, 1 would run into each other
                edge = thresh if self.edge_apart(screen, finite, thresh) else thresh * (1 + 1e-9)  # the labels at the edge touch 0: leave them out
                out.append(f'ax.{screen}axis.set_major_formatter(lambda v, pos: "" if v != 0 and abs(v) < {edge:.10g} else ({LOG_LABEL})(v, pos))')
            if self.kind in ("bar", "barh", "hist") and who == "y" and mode == "log":
                note = "Bar lengths do not compare on a logarithmic axis: a bar twice as long is not twice the value."
                if note not in self.more:
                    self.more.append(note)
        return out

    def edge_apart(self, screen: str, finite: np.ndarray | None, thresh: float) -> bool:
        """Is the label at the edge of the linear part of a symlog axis (+-thresh) farther from the 0 than a text is high?"""
        if finite is None or not finite.size:
            return True
        decades = lambda m: max(0.0, float(np.log10(max(m, thresh) / thresh)))  # noqa: E731
        total = 2 * 1.11 + decades(float(finite.max())) + decades(float(-finite.min()))  # the linear part counts as 1.11 decades each side
        length = max(self.plot_width() if screen == "x" else self.height - 1.3 * self.pt / 10 - 0.4, 0.5)
        gap = 1.11 / total * length  # inches between 0 and the label at the edge
        return gap >= 1.5 * self.pt / 72

    def threshold(self, finite: np.ndarray | None) -> float:
        """The part around 0 of a symlog axis that stays linear: a round number near the 10th percentile of the magnitudes above 0."""
        if self.linthresh is not None:
            return self.linthresh
        if finite is None or not (finite != 0).any():
            return 1.0
        mags = np.abs(finite[finite != 0])
        return float(f"{np.percentile(mags, 10):.1g}")

    def log_ticks(self, screen: str, finite: np.ndarray | None) -> list[str]:
        """Labels people read: 1, 10, 100, 1,000 as plain numbers up to about 6 digits, powers beyond; with less than a decade or so
        in view, ticks at 1, 2, 5 (or more of them) so that at least two are labelled."""
        out: list[str] = []
        subs: tuple = (1,)
        fixed: list[float] | None = None
        pos = finite[finite > 0] if finite is not None else np.array([])
        if pos.size:
            lo, hi = float(pos.min()) / 1.07, float(pos.max()) * 1.07
            for subs in ((1,), (1, 2, 5), (1, 2, 3, 5), tuple(range(1, 10))):
                count = sum(lo <= m * 10.0**k <= hi for m in subs for k in range(int(np.floor(np.log10(lo))) - 1, int(np.ceil(np.log10(hi))) + 2))
                if count >= (3 if subs != tuple(range(1, 10)) else 2):
                    break
            else:
                count = 0
            if count < 2:  # a sliver of a decade: a few round numbers inside it
                ticks = sorted({float(f"{v:.2g}") for v in np.linspace(lo * 1.07, hi / 1.07, 4)})
                fixed = ticks if len(ticks) >= 2 else [float(f"{lo * 1.07:.3g}"), float(f"{hi / 1.07:.3g}")]
        if fixed:
            out.append(f"ax.{screen}axis.set_major_locator(plt.matplotlib.ticker.FixedLocator({fixed}))")
        elif subs != (1,):
            out.append(f"ax.{screen}axis.set_major_locator(plt.matplotlib.ticker.LogLocator(subs={subs}, numticks=20))")
        out.append(f"ax.{screen}axis.set_major_formatter({LOG_LABEL})")
        if fixed or subs != (1,):
            out.append(f"ax.{screen}axis.set_minor_formatter(plt.matplotlib.ticker.NullFormatter())")
        return out

    def dollar_decimals(self) -> int:
        """Decimals for $ ticks, enough for the tick values of the numbers drawn (2.5 must not read $2)."""
        if self.number_format != "$":
            return 0
        span = self.extent
        if span is None and self.kind in ("scatter", "box", "line", "area", "bar", "barh") and self.ys:
            cols = [pd.to_numeric(self.series(i), errors="coerce") for i in self.ys if self.ckind(i) == "number"]
            if cols:
                span = (min(float(x.min()) for x in cols), max(float(x.max()) for x in cols))
        if span is None or not all(np.isfinite(span)) or span[0] == span[1]:
            return 0
        return tick_decimals(*span)

    def title_lines(self) -> list[str]:
        if self.panel:
            return []
        fs = self.font_size
        note = " | ".join(t for t in (self.subtitle, self.caption) if t)
        left = self.title_align == "left"
        out = []
        title = self.title
        if self.sized and title and "\n" not in title:
            title = self.wrap(title, self.plot_width() if left else self.width - 0.4, self.title_scale)
        up = self.stacked_legend  # points taken by a legend in rows between title and plot
        if self.title:
            args = [lit(title)]
            if left:
                args.append('loc="left"')
            if self.sized and (note or up):
                args.append(f"pad={self.pt * (1.4 if note else 0) * 0.83 + up + 8:.0f}")
            elif note:
                args.append("pad=22")
            if fs or self.compact:
                args.append(f"fontsize={self.title_size:g}")
            out.append(f"ax.set_title({', '.join(args)})")
        if note:
            size = (fs - 1) if fs else 9
            align = "left" if left else "center"
            if self.sized:
                out.append(f'ax.annotate({lit(note)}, ({0 if left else 0.5}, 1), xytext=(0, {up + 4:.0f}), xycoords="axes fraction", '
                           f'textcoords="offset points", ha="{align}", fontsize={size}, alpha=0.7)')
            else:
                where = "0, 1.02" if left else "0.5, 1.02"
                out.append(f'ax.text({where}, {lit(note)}, transform=ax.transAxes, ha="{align}", fontsize={size}, alpha=0.7)')
        return out

    def limit_lines(self, value: str, other: str, dates: bool) -> list[str]:
        """ax.set_xlim / set_ylim for the limits that were given. `y` limits belong to the value axis."""
        out = []
        for axis, names in ((value, ("ymin", "ymax")), (other, ("xmin", "xmax"))):
            lo, hi = self.limits[names[0]], self.limits[names[1]]
            if lo is None and hi is None:
                continue
            args = []
            for arg, v in (("left" if axis == "x" else "bottom", lo), ("right" if axis == "x" else "top", hi)):
                if v is None:
                    continue
                if isinstance(v, pd.Timestamp):
                    if not (dates and axis == "x"):
                        raise OpError("Dates can only be used as limits on an axis that shows dates.")
                    args.append(f"{arg}=pd.Timestamp({lit(v.isoformat())})")
                else:
                    args.append(f"{arg}={v:g}")
            out.append(f"ax.set_{axis}lim({', '.join(args)})")
        return out

    def reference_lines(self, data: str | None, axis: str) -> list[str]:
        if self.ref_line is None:
            return []
        call = "axhline" if axis == "y" else "axvline"
        style = 'color="gray", linestyle="--", linewidth=1'
        fs = f", fontsize={self.font_size - 1}" if self.font_size else ""
        if self.ref_line in ("mean", "median"):
            if data is None:
                raise OpError("There is nothing to take the mean of for a reference line on this chart.")
            fn = "np.nanmean" if self.ref_line == "mean" else "np.nanmedian"
            label = self.ref_label if self.ref_label is not None else None
            out = [f"ref = {fn}({data})", f"ax.{call}(ref, {style})"]
            text = lit(label) if label is not None else f'f"{self.ref_line} {label_prefix(self)}{{ref:{label_spec(self)}}}"'
        else:
            out = [f"ax.{call}({self.ref_line:g}, {style})"]
            text = lit(self.ref_label) if self.ref_label else None
        if text and axis == "y":
            at = "ref" if self.ref_line in ("mean", "median") else f"{self.ref_line:g}"
            out.append(f'ax.text(1, {at}, {text}, transform=ax.get_yaxis_transform(), ha="right", va="bottom", bbox={WHITE}{fs})')
        elif text:
            at = "ref" if self.ref_line in ("mean", "median") else f"{self.ref_line:g}"
            out.append(f'ax.text({at}, 1, {text}, transform=ax.get_xaxis_transform(), ha="left", va="top", bbox={WHITE}{fs})')
        return out

    def fonts(self) -> list[str]:
        """The sizes of the axis texts when a font size was chosen (title, legend and notes get theirs where they are written)."""
        fs = self.font_size
        if not fs or self.kind == "pie":
            return []
        if self.kind == "heatmap" and not self.matrix and self.xr is None:
            return [f"ax.tick_params(labelsize={fs})"]
        if self.y2:  # the right axis has the same text sizes
            return [f"ax.tick_params(labelsize={fs})", "ax2.tick_params(labelsize={})".format(fs), "for label in (ax.xaxis.label, ax.yaxis.label, ax2.yaxis.label):", f"    label.set_size({fs})"]
        return [f"ax.tick_params(labelsize={fs})", "for label in (ax.xaxis.label, ax.yaxis.label):", f"    label.set_size({fs})"]

    def legend(self, count: int, title: str | None = None, force: bool = False) -> list[str]:
        """Few series: a row above the plot on the right. Many: a column beside it. Never on top of the data."""
        mode = self.legend_mode
        if mode == "none" or (count < 2 and mode == "auto" and not force):
            return []
        if self.panel:  # one legend for the figure, from the first panel
            self.panel_legend = count
            return []
        if mode == "auto":
            mode = "top" if count <= 3 else "right"
        fs = [f"fontsize={self.legend_size:g}"] if self.font_size or self.compact else []
        cols = min(count, 4)
        self.stacked_legend = 0.0
        if self.sized and mode in ("top", "right") and self.legend_mode == "auto":
            mode, cols = self.legend_place(mode, count)
        if self.compact > 1 and self.legend_mode == "auto" and mode in ("top", "right", "stack") and not self.y2:  # (two axes: no data-free corner inside)
            mode = "inside"
            self.stacked_legend = 0.0
            if self.percent or (self.kind in ("bar", "barh", "area") and self.stacked):  # bars that fill the plot: a legend inside would cover them
                shown = f", title={lit(title)}, title_fontsize={self.legend_size:g}" if title is not None else ""
                return [f'fig.legend(*ax.get_legend_handles_labels(), loc="outside lower center", ncols={min(count, 3)}, frameon=False{shown}{(", " + fs[0]) if fs else ""})']
        if mode == "stack":
            args = ["frameon=False", f"ncols={cols}", 'loc="lower left"', "bbox_to_anchor=(0, 1)"]
        elif mode == "top":
            args = ["frameon=False", f"ncols={cols}", 'loc="lower right"', "bbox_to_anchor=(1, 1)"]
        elif mode == "bottom":
            args = ["frameon=False", f"ncols={min(count, 4)}", 'loc="upper center"', "bbox_to_anchor=(0.5, -0.15)"]
        elif mode == "inside":
            args = ["frameon=False", 'loc="best"']
        else:
            args = ["frameon=False", 'loc="center left"', "bbox_to_anchor=(1, 0.5)"]
        if title is not None and mode in ("right", "inside"):
            args.insert(0, f"title={lit(title)}")
            fs = fs and [*fs, f"title_fontsize={self.legend_size:g}"]
        return [f"ax.legend({', '.join(args + fs)})"]

    def legend_place(self, mode: str, count: int) -> tuple[str, int]:
        """Where the legend goes in a picture of another size: beside the title, in a column, or in rows between title and plot."""
        names = self.legend_names()
        scale = self.legend_size / self.pt
        entry = max(self.text_width(n, scale) for n in names) + 2.8 * self.legend_size / 72  # the text and its line
        room = self.plot_width()
        title = self.text_width(self.title.split("\n")[0], self.title_scale) if self.title else 0.0
        if mode == "right":
            if entry + 0.2 <= 0.3 * self.width:
                return "right", 1
        else:
            cols = min(count, 4)
            if title + cols * entry + 0.3 <= room:
                return "top", cols
            if self.title and self.title.count("\n") == 0 and room - cols * entry - 0.3 > 0.45 * room and self.wrap(self.title, room - cols * entry - 0.3, self.title_scale).count("\n") <= 1:
                self.title = self.wrap(self.title, room - cols * entry - 0.3, self.title_scale)
                return "top", cols
        cols = max(1, min(count, int(room // entry)))
        rows = -(-count // cols)
        self.stacked_legend = self.legend_size * (1.5 * rows + 0.9)  # points the rows take above the plot
        return "stack", cols

    def magnitude(self, ys: list[int]) -> float:
        """Roughly how large the plotted numbers get: plain tick labels are used from a million up."""
        if len(ys) > MAX_LINES:  # thousands of columns: the largest number of the block will do
            part = self.df.iloc[self.rows, ys] if self.rows else self.df.iloc[:, ys[:: self.step]]
            arr = part.to_numpy("float64", na_value=np.nan)
            arr = arr[np.isfinite(arr)]
            return float(np.abs(arr).max()) if arr.size else 0.0
        cols = [self.series(i) for i in ys if self.ckind(i) == "number"]
        if not cols:
            return float(len(self.df))
        values = pd.concat([pd.to_numeric(s, errors="coerce").abs() for s in cols])
        return float(values.sum() if self.agg in ("sum", "count") else values.max())

    def orders(self, categories: bool = True) -> tuple[list | None, list | None]:
        """(order of the x categories, order of the groups) as lists of the values in the data, or None for the data's own order (or the
        order of a category column). From the `order` parameter (it names the values of the group when a group is chosen and it has more
        of them than x has, else of x), else a known scale of answers (strongly disagree ... strongly agree). Values not in the data are
        said in `drawn`; values that `order` does not name follow in the order of the data."""
        if self._orders is not None:
            return self._orders
        found: dict[str, list | None] = {"x": None, "g": None}
        cols = {"x": self.x if categories and not self.x_by else None, "g": self.group}
        values: dict[str, list] = {}
        for key, i in cols.items():
            if i is not None and self.ckind(i) in ("text", "bool") and not (key == "x" and self.kind in ("line", "area", "scatter", "hist")):
                values[key] = list(self.series(i).dropna().unique())
        raw = self.p.get("order")
        if raw is not None:
            raw = [v for v in (raw if isinstance(raw, (list, tuple)) else [raw])]
            named = [str(v) for v in raw]
            hits = {k: sum(n in {str(v) for v in vals} for n in named) for k, vals in values.items()}
            target = "g" if hits.get("g", 0) and hits.get("g", 0) >= hits.get("x", 0) else "x" if hits.get("x", 0) else None
            if target is None:
                if values:
                    self.more.append(f"None of the values in order is in the data ({', '.join(named[:4])}{'...' if len(named) > 4 else ''}), so the order is the data's.")
            else:
                have = {str(v): v for v in values[target]}
                lost = [n for n in dict.fromkeys(named) if n not in have]
                if lost:
                    self.more.append(f"{', '.join(lost[:5])}{' and more' if len(lost) > 5 else ''} {'is' if len(lost) == 1 else 'are'} in order but not in the data.")
                listed = [have[n] for n in dict.fromkeys(named) if n in have]
                found[target] = listed + [v for v in values[target] if str(v) not in {str(u) for u in listed}]
        for key, vals in values.items():
            i = cols[key]
            if found[key] is None and not isinstance(self.series(i).dtype, pd.CategoricalDtype) and self.sort is None:
                scale = word_scale(vals) if self.ckind(i) == "text" else None
                if scale is not None:
                    by = {str(v): v for v in vals}
                    found[key] = [by[v] for v in scale]
        self._orders = (found["x"], found["g"])
        return self._orders

    def one_value(self) -> None:
        if self.group is not None and len(self.ys) > 1:
            raise OpError("A chart split by group can show one value column. Remove a value column or the group.")


def tick_decimals(lo: float, hi: float) -> int:
    """The fewest decimals that write every tick matplotlib may choose for values from lo to hi."""
    from matplotlib.ticker import MaxNLocator

    most = 0
    for bins in (4, 6, 9):
        for tick in MaxNLocator(bins, steps=[1, 2, 2.5, 5, 10]).tick_values(lo, hi):
            for d in range(5):
                if abs(tick * 10**d - round(tick * 10**d)) < 1e-6 * max(1.0, abs(tick) * 10**d):
                    break
            most = max(most, d)
    return most


def fold_groups(c: Chart, g: int, lines: list[str]) -> tuple[str, int, str]:
    """(what to group by, number of groups, colour list) for scatter, hist and box.

    With more than 8 groups the small ones become "Other". groupby sorts its keys, so the grey colour
    goes where "Other" will be, not simply last.
    """
    n = c.distinct(g)
    if n <= MAX_GROUPS:
        return c.key(g), n, c.colors(n, as_list=True)
    ref, series = c.ref(g), c.series(g)
    label = "Other" if "Other" not in set(series.dropna().astype(str)) else "Other values"
    base = ref if c.ckind(g) == "text" and kind_of(series.dtype) != "category" else f"{ref}.astype(object)"
    lines.append(f"keep = {ref}.value_counts().index[:{MAX_GROUPS - 1}]")
    lines.append(f"groups = {base}.where({ref}.isin(keep) | {ref}.isna(), {lit(label)})")
    folded = series.astype(object).where(series.isin(series.value_counts().index[: MAX_GROUPS - 1]) | series.isna(), label)
    try:
        at = list(pd.factorize(folded, sort=True)[1]).index(label)
    except TypeError:
        at = MAX_GROUPS - 1
    picked = iter(c.palette[k % len(c.palette)] for k in range(MAX_GROUPS))
    colors = [OTHER_COLOR if k == at else next(picked) for k in range(MAX_GROUPS)]
    return "groups", MAX_GROUPS, lit(colors)


# --------------------------------------------------------------------------------------------------
# bar, barh, line, area, pie: a table with x down and one column per series, drawn by pandas


@dataclass
class Table:
    lines: list[str]
    series: int  # columns in `data`
    other: bool  # the last column is "Other"
    dates: bool
    frame: bool = False  # `data` is a DataFrame (several series), else a Series
    bars: int = 0  # categories along x
    err: str | None = None  # "sym": `err` holds the size of the bars; "asym": `lo` and `hi`
    gaps: int = 0  # months without rows: nothing is written over their empty places
    source: str = ""  # the rows the table is made of (the sheet, with a blank category called "(blank)")
    labels: str = ""  # how a row's category is written like the index of `data`: "" or a method such as .dt.strftime("%Y-%m-%d")


def check_errors(c: Chart) -> None:
    """Error bars that come from the spread of rows need an average; say so in plain words."""
    e = c.errors
    if e is None:
        return
    if c.kind not in ("bar", "barh", "line", "scatter"):
        raise OpError("Error bars can be shown on bar, line and scatter charts.")
    if c.kind == "scatter" and e not in ("percent", "column"):
        raise OpError("On a scatter chart, error bars can be a percentage of each value or come from a column.")
    given = c.p.get("agg") or None
    if e in ("std", "sem", "ci95") and given != "mean":
        raise OpError("This kind of error bar comes from the rows behind each average. Set the summary to mean, or choose percent.")
    if e == "minmax" and given not in ("mean", "median"):
        raise OpError("Lowest-to-highest error bars come from the rows behind each average. Set the summary to mean or median.")
    if e == "column":
        if len(c.error_cols) != max(len(c.ys), 1):
            raise OpError("Choose one error column for each value column.")
        if given is not None or c.agg is not None:
            raise OpError("Error bars from a column need one row per x value and no summary. Set the summary to none.")
    c.caption = {
        "percent": f"error bars: ±{c.error_value:g}% of each value",
        "column": "error bars: from column " + ", ".join(c.name(i) for i in c.error_cols),
    }.get(e, f"error bars: {ERROR_TEXT.get(e, '')}")


def tabulate(c: Chart, allow_short_dates: bool = True) -> Table:
    s, x, ys, g, agg = c.src, c.x, c.ys, c.group, c.agg
    if g is not None and x is None:
        raise OpError("Choose a column for the x axis to go with the group.")
    c.one_value()
    if not ys and agg != "count":
        raise OpError("Choose the column to plot as Y, or set the summary to count.")
    if x is not None and (x in ys or g in ys):
        raise OpError("Use different columns for the x axis and for the values.")
    if c.kind == "pie" and (x is None or len(ys) > 1):
        raise OpError("A pie chart needs a category column for x and one value column.")
    for i in ys:
        if agg == "count":
            continue
        if c.ckind(i) == "bool":
            if agg is None:
                raise OpError(f'"{c.name(i)}" is true/false. Choose sum or count as the summary to chart it.')
        else:
            c.need_numbers(i)
    if c.many():
        if agg is not None or c.errors or c.trend:
            raise OpError(f"{len(ys):,} value columns are drawn as they are. Remove the summary, error bars and trend, or choose up to {MAX_LINES} columns.")
        if x is not None and c.ckind(x) == "text":
            raise OpError("With this many columns the x axis has to be a date or a number column, or none (the row number).")
        tail = "" if x is None else f".set_index({c.ref(x)})"
        clean = ".replace([np.inf, -np.inf], np.nan)" if c.block_inf else ""
        return Table([f"data = {c.columns_code(ys, c.src, c.step)}{clean}{tail}"], len(ys[:: c.step]), False, x is not None and c.ckind(x) == "date", True, len(c.df))
    categories = c.kind in ("bar", "barh", "pie")
    if categories and x is not None and c.top is None and c.distinct(x) > MAX_BARS:
        raise OpError(f"{c.name(x)} has {c.distinct(x):,} different values. Set Show top to 20 or so.")
    check_errors(c)

    lines: list[str] = []
    other = False
    xkey = c.xkey() if x is not None else None
    # without a chosen order, text categories stay as they come in the data (dates and numbers are sorted by nature)
    asis = ", sort=False" if c.sort is None and not c.panel and x is not None and not c.x_by and c.xkind() == "text" and not isinstance(c.series(x).dtype, pd.CategoricalDtype) else ""
    blank = categories and x is not None and not c.x_by and c.xkind() == "text" and not isinstance(c.series(x).dtype, pd.CategoricalDtype) and bool(c.series(x).isna().any())
    if blank:  # an empty category is a bar of its own, as in a pivot table
        s = f'{s}.fillna({{{xkey}: "(blank)"}})'
    ysel = (c.key(ys[0]) if len(ys) == 1 else c.keys(ys)) if ys else None
    count = max(len(ys), 1)
    stat = None  # code that computes a statistic per x (and group) in the shape of `data`
    frame = False
    if g is not None:
        gkey = c.key(g)
        values = f", values={c.key(ys[0])}" if ys else ""
        if agg is None:
            keyed = s  # rows without an x or a group have no place in the table, and two of them would be one place twice
            if c.df.iloc[:, [x, g]].duplicated().any():
                keyed = f"{s}.dropna(subset=[{xkey}, {gkey}])"
            expr = f"{keyed}.pivot(index={xkey}, columns={gkey}{values})"
            if asis:
                expr += f".reindex(index={s}[{xkey}].dropna().unique(), columns={s}[{gkey}].dropna().unique())"
        elif agg == "count" and not ys:
            expr = f'{s}.pivot_table(index={xkey}, columns={gkey}, aggfunc="size", fill_value=0{asis})'
        else:
            fill = ", fill_value=0" if agg == "count" else ""
            how = "lambda v: v.sum(min_count=1)" if agg == "sum" and c.kind != "pie" else lit(agg)  # a group that holds only blanks stays blank, not 0
            expr = f"{s}.pivot_table(index={xkey}, columns={gkey}{values}, aggfunc={how}{fill}{asis})"
            stat = lambda f: f"{s}.pivot_table(index={xkey}, columns={gkey}{values}, aggfunc={lit(f)}{asis})"  # noqa: E731
        lines.append(f"data = {expr}")
        count, frame = c.distinct(g), True
        if count > MAX_GROUPS:
            if agg not in (None, "sum", "count"):
                raise OpError(
                    f"{c.name(g)} has {count} different values. Filter the sheet to 8 or fewer, or use sum or count "
                    "as the summary so that the small ones can be grouped as Other."
                )
            label = "Other" if "Other" not in set(c.series(g).dropna().astype(str)) else "Other values"
            new = "Other=" if label == "Other" else f"**{{{lit(label)}: "
            tail = ")" if label == "Other" else "})"
            lines.append(f"keep = data.sum().nlargest({MAX_GROUPS - 1}).index")
            lines.append(f"data = data[keep].assign({new}data.drop(columns=keep).sum(axis=1){tail}")
            count, other = MAX_GROUPS, True
    elif x is not None and agg is None:
        rows = f"{s}.dropna(subset=[{xkey}])" if c.series(x).isna().any() and not blank else s
        sort = ".sort_index()" if c.kind in ("line", "area") and not asis and not c.series(x).dropna().is_monotonic_increasing else ""
        lines.append(f"data = {rows}.set_index({xkey})[{ysel}]{sort}{'.dropna()' if c.kind == 'pie' else ''}")  # a blank value is no slice
        frame = len(ys) > 1
        if c.errors == "column":
            errsel = c.key(c.error_cols[0]) if len(c.error_cols) == 1 else c.keys(c.error_cols)
            stat = ("column", f"{rows}.set_index({xkey})[{errsel}]{sort}")
    elif x is not None:
        if not ys:
            lines.append(f"data = {s}.groupby({xkey}{asis}).size()")
        else:
            lines.append(f"data = {s}.groupby({xkey}{asis})[{ysel}].{'sum(min_count=1)' if agg == 'sum' else agg + '()'}{'.dropna()' if c.kind == 'pie' else ''}")  # a group of blanks is no slice
            stat = lambda f: f"{s}.groupby({xkey}{asis})[{ysel}].{f}()"  # noqa: E731
            frame = len(ys) > 1
    elif agg is not None:
        if len(ys) < 2:
            raise OpError("Choose an x column to summarise by, or two or more value columns.")
        lines.append(f"data = {s}[{ysel}].{'sum(min_count=1)' if agg == 'sum' else agg + '()'}")
        stat = lambda f: f"{s}[{ysel}].{f}()"  # noqa: E731
        count = 1
    else:
        lines.append(f"data = {s}[{ysel}]")
        frame = len(ys) > 1

    if c.panel and not c.many():
        same_places(c, lines, blank, frame)
    bars = c.distinct(x) + blank if x is not None else (len(ys) if agg is not None else len(c.df))
    gaps = missing_periods(c) if categories and c.kind != "pie" and c.top is None and c.sort is None and c.errors != "column" else 0
    if gaps:  # months without rows keep their place on the axis
        freq = {"month": "M", "quarter": "Q"}[c.x_by]
        reindex = f'data = data.reindex(pd.period_range(data.index[0], data.index[-1], freq="{freq}").astype(str))'
        lines.append(f"if len(data): {reindex}" if c.panel else reindex)
        bars += gaps
    ordered = False
    if not c.many():
        xo, go = c.orders(categories and c.kind in ("bar", "barh", "pie"))
        if xo is not None:
            lines.append(f"data = data.reindex({lit(xo + ['(blank)'] if blank else xo)}){'.dropna()' if c.kind == 'pie' and not frame and count == 1 else ''}")
            ordered = True
        if go is not None and g is not None and count <= MAX_GROUPS and not other:
            lines.append(f"data = data.reindex(columns={lit(go)})")
            ordered = True
    if c.top is not None and categories and c.kind != "pie":
        if g is not None or len(ys) > 1:
            lines.append(f"data = data.loc[data.sum(axis=1).nlargest({c.top}).index]")
        else:
            lines[-1] += f".nlargest({c.top})"
        bars = min(bars, c.top)
    reorder = bool(gaps) or ordered or (c.top is not None and categories and c.kind != "pie")
    if gap_lines(c, lines):
        reorder = True
    if c.sort and c.kind in ("bar", "barh") or (c.sort and c.kind == "pie" and c.distinct(x) <= (c.top or MAX_GROUPS)):
        if c.sort == "label":
            lines.append("data = data.sort_index()")
            reorder = True
        elif not (c.sort == "value_desc" and c.top is not None):
            asc = "True" if c.sort == "value_asc" else "False"
            if frame or count > 1:
                lines.append(f"data = data.loc[data.sum(axis=1).sort_values(ascending={asc}).index]")
            else:
                lines.append(f"data = data.sort_values(ascending={asc})" if asc == "True" else "data = data.sort_values(ascending=False)")
            reorder = True
    err = None
    labels = ""
    if c.errors:
        err = error_lines(c, lines, stat, frame or count > 1, reorder or other)
    dates = x is not None and c.xkind() == "date"
    if dates and categories:
        short, full = date_format(c.xseries())
        quarter = '.to_period("Q")' if "%q" in full else ""
        if allow_short_dates and short_dates(c) and short != full:  # the year only where it changes: Jan 2024, Feb, Mar ... Jan 2025
            lines += ["years = data.index.year",
                      f'data.index = np.where(years != np.r_[0, years[:-1]], data.index.strftime("{full}"), data.index.strftime("{short}"))']
        else:
            lines.append(f'data.index = data.index{quarter}.strftime("{full}")')
        labels = f'.dt{quarter}.strftime("{full}")'
        if err:
            lines.append("err.index = data.index" if err == "sym" else "lo.index = hi.index = data.index")
    if c.kind == "pie":
        count, other = pie_slices(c, lines)
    return Table(lines, count, other, dates, frame or count > 1, bars, err, gaps, s, labels)


MAX_FILLED = 5_000_000  # rows a series with open gaps may grow to


def regular_gaps(c: Chart) -> dict | None:
    """A line over dates that come at a regular step (every day, week, month, 15 minutes...) with some steps missing: {"freq", "step",
    "count"} for pandas' asfreq, the name of the step, and how many steps are missing. None when the dates are not regular or none is missing."""
    dates = pd.DatetimeIndex(c.xseries().dropna().unique()).sort_values()
    if len(dates) < 3:
        return None
    day = 86_400 * 10**9
    ns = np.diff(dates.as_unit("ns").asi8)  # whatever unit pandas keeps the dates in
    months = dates.year.to_numpy() * 12 + dates.month.to_numpy()
    for by, freq, size, word in (("month", "MS", 1, "month"), ("quarter", "QS", 3, "quarter")):
        step = np.diff(months)
        if (c.x_by == by or (c.x_by is None and by == "month")) and (dates.day == 1).all() and (ns >= 28 * day).all() and (step % size == 0).all():
            if by == "quarter" and not (dates.month % 3 == 1).all():
                continue
            count = int((step // size - 1).sum())
            return {"freq": freq, "step": word, "count": count} if count else None
    if c.x_by is None and (dates.is_month_end).all() and (ns >= 28 * day).all():
        count = int((np.diff(months) - 1).sum())
        return {"freq": "ME", "step": "month", "count": count} if count else None
    values, counts = np.unique(ns, return_counts=True)
    base = int(values[np.argmax(counts)])
    if base <= 0 or counts.max() < 0.5 * len(ns) or (ns % base).any():
        return None
    count = int((ns // base - 1).sum())
    if not count or len(dates) + count > MAX_FILLED:
        return None
    for unit, size, abbr in (("day", day, "D"), ("hour", 3600 * 10**9, "h"), ("minute", 60 * 10**9, "min"), ("second", 10**9, "s"), ("millisecond", 10**6, "ms")):
        if base % size == 0:
            n = base // size
            if unit == "day" and n % 7 == 0:
                return {"freq": f"{n // 7 * 7}D", "step": "week" if n == 7 else f"{n // 7} weeks", "count": count}
            return {"freq": abbr if n == 1 else f"{n}{abbr}", "step": unit if n == 1 else f"{n} {unit}s", "count": count}
    return None


def gap_lines(c: Chart, lines: list[str]) -> bool:
    """A line over regular dates with missing steps: said in a sentence, and with `gaps: "break"` the missing steps are written into
    the table as blanks (asfreq), so that the line is open there. True when the table changed."""
    if c.kind != "line" or c.x is None or c.xkind() != "date" or c.many():
        return False
    if c.agg is None and c.group is None and c.series(c.x).dropna().duplicated().any():
        return False  # the same date twice: not a series to fill
    info = regular_gaps(c)
    if info is None:
        return False
    n, step = info["count"], info["step"]
    them = "them" if n != 1 else "it"
    said = f"The dates come every {step}, and {n:,} {'are' if n != 1 else 'is'} missing between the first and the last"
    if c.gap_mode == "break":
        lines.append(f'data = data.asfreq("{info["freq"]}")')
        text, changed = f"{said}: the line is open there.", True
    else:
        text, changed = f'{said}: the line joins across {them}. Set gaps to "break" to leave {them} open.', False
    if text not in c.more:  # the second axis makes its table with the same rule
        c.more.append(text)
    return changed


def same_places(c: Chart, lines: list[str], blank: bool, frame: bool) -> None:
    """Panels share their categories and their groups: a panel without one leaves its place empty, so that bars and colours agree
    in every panel (the order is the whole sheet's, the way a group-by sorts)."""
    x, g, s = c.x, c.group, c.whole_src
    args = []
    if x is not None and c.kind in ("bar", "barh") and not c.x_by and c.sort in (None, "label") and c.top is None and c.xkind() in ("text", "number", "bool") \
            and not isinstance(c.series(x).dtype, pd.CategoricalDtype):
        fill = f".fillna({lit('(blank)')})" if blank else ""
        tail = "unique()" if c.xkind() == "text" else "sort_values().unique()"  # text as the data comes (like bars of one panel and boxes), numbers by size
        c.prelude.append(f"order = {s}[{c.key(x)}]{fill}.dropna().{tail}")
        args.append("index=order")
    if g is not None and not isinstance(c.series(g).dtype, pd.CategoricalDtype):
        c.prelude.append(f"groups = {s}[{c.key(g)}].dropna().{'unique()' if c.ckind(g) == 'text' else 'sort_values().unique()'}")
        args.append("columns=groups")
    if args:
        lines.append(f"data = data.reindex({', '.join(args)})")


def missing_periods(c: Chart) -> int:
    """How many months (or quarters) between the first and last row have no rows at all."""
    if c.x_by not in ("month", "quarter") or c.x is None:
        return 0
    seen = c.series(c.x).dropna()
    if seen.dt.tz is not None:
        seen = seen.dt.tz_localize(None)
    periods = seen.dt.to_period("M" if c.x_by == "month" else "Q").unique()
    return (periods.max() - periods.min()).n + 1 - len(periods) if len(periods) else 0


def error_lines(c: Chart, lines: list[str], stat, many: bool, reorder: bool) -> str:
    """Define `err` (or `lo` and `hi`) with the same shape as `data`. Returns "sym" or "asym"."""
    e = c.errors
    tail = ".reindex(data.index)" if reorder else ""
    if e == "percent":
        lines.append(f"err = data.abs() * {c.error_value / 100:g}")
        return "sym"
    if e == "column":
        expr = stat[1] + (".reindex(data.index)" if reorder else "")
        lines.append(f"err = {expr}" + (".set_axis(data.columns, axis=1)" if many else ""))
        return "sym"
    if stat is None:
        raise OpError("These error bars need the rows behind each average, so choose an x column to summarise by.")
    if e in ("std", "sem"):
        lines.append(f"err = {stat(e)}{tail}")
    elif e == "ci95":
        lines.append(f"err = 1.96 * {stat('sem')}{tail}")
    else:
        lines.append(f"lo = data - {stat('min')}{tail}")
        lines.append(f"hi = {stat('max')}{tail} - data")
        return "asym"
    return "sym"


def pie_slices(c: Chart, lines: list[str]) -> tuple[int, bool]:
    """Small slices are folded into "Other" so that the pie stays readable. Returns (slices, has Other)."""
    n = c.distinct(c.x)
    limit = c.top if c.top is not None else MAX_GROUPS
    if n <= limit:
        return n, False
    if c.agg not in (None, "sum", "count"):  # the others cannot be added up
        lines.append(f"data = data.nlargest({limit})")
        return limit, False
    keep = c.top if c.top is not None else limit - 1
    label = "Other" if "Other" not in set(c.xseries().dropna().astype(str)) else "Other values"
    lines.append(f"top = data.nlargest({keep})")
    if c.sort == "value_asc":
        lines.append("top = top.sort_values()")
    elif c.sort == "label":
        lines.append("top = top.sort_index()")
    lines += [f"top[{lit(label)}] = data.drop(top.index).sum()", "data = top"]
    return keep + 1, True


def g_sparse(c: Chart) -> bool:
    """Lines per group have gaps when not every x has every group; dots keep isolated points visible."""
    if c.group is None or c.x is None:
        return False
    pairs = c.df.iloc[:, [c.x, c.group]].dropna().drop_duplicates().shape[0]
    return pairs < c.distinct(c.x) * c.distinct(c.group)


def renamed(c: Chart, t: Table) -> list[str]:
    """`series_names`: the legend says what the user wrote for a value column (or a group). Written on the columns of the table and of its
    error tables, so that the bars, lines and their error bars still match."""
    wanted = c.series_names
    if not wanted:
        return []
    have = [str(v) for v in c.series(c.group).dropna().unique()] if c.group is not None else [str(c.df.columns[i]) for i in c.ys]
    used = {k: v for k, v in wanted.items() if k in have}
    for k in wanted:
        if k not in have:
            c.more.append(f'series_names: "{k}" is not a {"group" if c.group is not None else "value column"} of this chart.')
    if not used or not t.frame:
        return []
    real = {str(v): v for v in (c.series(c.group).dropna().unique() if c.group is not None else c.df.columns[c.ys])}
    mapping = {real[k]: v for k, v in used.items()}
    frames = ["data", *(["err"] if t.err == "sym" else ["lo", "hi"] if t.err == "asym" else [])]
    return ["names = {" + ", ".join(f"{lit(k)}: {lit(v)}" for k, v in mapping.items()) + "}", f'{" = ".join(f"{f}.columns" for f in frames)} = data.columns.map(lambda v: names.get(v, v))']


def tidy_legend(c: Chart, t: Table) -> list[str]:
    """Names with stray spaces ("Customer ", "a  b") are written without them in the legend of bars and lines."""
    names = [str(v) for v in c.series(c.group).dropna().unique()] if c.group is not None else [str(c.df.columns[i]) for i in c.ys]
    if all(" ".join(v.split()) == v for v in names):
        return []
    frames = ["data", *(["err"] if t.err == "sym" else ["lo", "hi"] if t.err == "asym" else [])]
    return [f'{" = ".join(f"{f}.columns" for f in frames)} = data.columns.astype(str).str.split().str.join(" ")']


DOT = 's=8, color="0.5", alpha=0.6, linewidths=0, zorder=3'


def point_sizes(c: Chart, values: int, by_group: bool) -> pd.Series:
    """How many values there are behind each bar (per category, and per group when the bars are split by one)."""
    cols = [c.x, values] + ([c.group] if by_group else [])
    have = c.df.iloc[:, cols]
    have = have[have.iloc[:, 1:].notna().all(axis=1)]
    cats = have.iloc[:, 0]
    if c.ckind(c.x) == "text":
        cats = cats.astype(object).fillna("(blank)")
    else:
        keep = cats.notna()
        have, cats = have[keep], cats[keep]
    keys = [cats] + ([have.iloc[:, 2]] if by_group else [])
    return pd.Series(1, index=have.index).groupby(keys, observed=True).size()


def bar_points(c: Chart, t: Table, horizontal: bool, stacked: bool) -> list[str]:
    """Every value beside the bar it belongs to, spread sideways by random numbers from a fixed seed."""
    if stacked:
        raise OpError("Points cannot be drawn on stacked bars. Turn off stacking, or the points.")
    if c.x is None or c.x_by:
        raise OpError("Points are drawn for each category, so choose a text or number column for x (not a period of a date).")
    if c.agg not in ("mean", "median", "min", "max"):
        raise OpError("Points show the rows behind each bar, so the bar has to be a mean, median, lowest or highest value of them. "
                      "A sum or a count is larger than any point it is made of.")
    if c.group is not None and c.distinct(c.group) > MAX_GROUPS or t.other:
        raise OpError(f"Points can be shown for up to {MAX_GROUPS} groups. Filter the sheet, or turn off the points.")
    x, src = c.xkey(), t.source
    sizes = [point_sizes(c, i, c.group is not None) for i in (c.ys[:1] if c.group is not None else c.ys)]
    seen = sum(int(z.sum()) for z in sizes)
    drawn = sum(int(np.minimum(z, POINTS_PER_GROUP).sum()) for z in sizes)
    sample = f".sample(frac=1, random_state=0).groupby({x}).head({POINTS_PER_GROUP})" if drawn < seen else ""
    lookup = "{name: i for i, name in enumerate(data.index)}"
    where = f"pts[{x}]{t.labels}.map({lookup})"
    spread, out = 0.25, ["rng = np.random.default_rng(0)"]

    def scatter(at: str, values: str) -> str:
        return f"ax.scatter({values}, {at}, {DOT})" if horizontal else f"ax.scatter({at}, {values}, {DOT})"

    if c.group is None and len(c.ys) == 1:
        y = c.key(c.ys[0])
        out += [f"pts = {src}.dropna(subset=[{x}, {y}]){sample}", f"at = {where}",
                scatter(f"at + rng.uniform(-{spread}, {spread}, len(pts))", f"pts[{y}]")]
    else:
        if c.group is None:
            count, y, group = len(c.ys), "y", None
            out += [f"for j, y in enumerate({c.keys(c.ys)}):", f"    pts = {src}.dropna(subset=[{x}, y]){sample}"]
        else:
            count, y, group = c.distinct(c.group), c.key(c.ys[0]), c.key(c.group)
            out += ["for j, group in enumerate(data.columns):", f"    pts = {src}[{src}[{group}] == group].dropna(subset=[{x}, {y}]){sample}"]
        out += [f"    at = {where} + (j - {(count - 1) / 2:g}) * 0.8 / {count}",
                "    " + scatter(f"at + rng.uniform(-{spread / count:.3g}, {spread / count:.3g}, len(pts))", f"pts[{y}]")]
    c.more.append(f"The dots are the {seen:,} values behind the bars" + (f": a random sample of {drawn:,}, at most {POINTS_PER_GROUP:,} for each bar." if sample else "."))
    return out


def date_format(times: pd.Series) -> tuple[str, str]:
    """How dates are written under bars, as (short, full) formats: months as Jan 2024, days as 05 Jan 2024, whole years and
    quarters (2024Q1) alone, a time of day in the ISO way. The short one leaves the year out (see `short_dates`)."""
    dates = times.dropna().drop_duplicates()
    if (dates.dt.normalize() != dates).any():
        return "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M"
    if len(dates) > 1 and (dates.dt.day == 1).all():
        if (dates.dt.month == 1).all():
            return "%Y", "%Y"
        if (dates.dt.month % 3 == 1).all():
            return "%YQ%q", "%YQ%q"
    return ("%b", "%b %Y") if len(dates) and (dates.dt.day == 1).all() else ("%d %b", "%d %b %Y")


def short_dates(c: Chart) -> bool:
    """Do the dates under the bars come in time order, so that the year can stand where it changes?"""
    return c.sort in (None, "label") and c.top is None and not c.points


def date_names(c: Chart, times: pd.Series) -> pd.Series:
    """The dates under the bars as they are written (the same as the code makes of them)."""
    dates = times.dropna().drop_duplicates().sort_values()
    short, full = date_format(times)
    stamp = (lambda f: dates.dt.to_period("Q").dt.strftime(f)) if "%q" in full else (lambda f: dates.dt.strftime(f))
    if short_dates(c) and short != full:
        first = dates.dt.year != dates.dt.year.shift(fill_value=0)
        return stamp(full).where(first, stamp(short))
    return stamp(full)


def tilted(c: Chart, shown: pd.Series) -> bool:
    """Long or many category labels are tilted so that they stay readable."""
    text = shown.dropna().astype(str).drop_duplicates()
    return int(text.str.len().sum()) > 60


def label_prefix(c: Chart) -> str:
    return "$" if c.label_format == "auto" and c.number_format == "$" else ""


def label_spec(c: Chart) -> str:
    """The format spec for numbers written on the chart, like ",.0f"."""
    fixed = {"0": ".0f", "0.0": ".1f", "0.00": ".2f", "1,234": ",.0f"}.get(c.label_format)
    if fixed:
        return fixed
    if c.label_format == "auto":  # the axis format carries over to the numbers on the chart unless they have their own
        carried = {"percent": ".0%", "1,234": ",.0f"}.get(c.number_format)
        if carried:
            return carried
    whole = c.agg == "count" or (c.agg in (None, "sum", "min", "max") and all(kind_of(c.series(i).dtype) in ("int", "bool") for i in c.ys) and c.ys)
    if whole:
        return ",.0f"
    big = c.magnitude(c.ys)
    return ",.0f" if big >= 1000 else ",.1f" if big >= 10 else ",.2f"


def rotation_lines(c: Chart, auto: bool = False) -> list[str]:
    turn = c.x_rotation if c.x_rotation is not None else c.tilt
    if turn is not None:
        return [f'plt.setp(ax.get_xticklabels(), rotation={turn}, ha="{"right" if turn == 45 else "center"}")']
    return [TILT] if auto else []


def _table_ns(c: Chart) -> dict:
    """Namespace for running a table's lines in-process (binds panel prelude names too)."""
    ns = {"pd": pd, "np": np, c.src: c.df}
    if c.panel:
        ns[c.whole_src] = c.df
        if c.panel_by is None and c.ys:
            ns["column"] = c.df.columns[c.ys[0]]
        for ln in c.prelude:
            if ln.startswith(("order = ", "groups = ")):
                exec(ln, ns)  # noqa: S102
    return ns


def _rename_ident(line: str, old: str, new: str) -> str:
    """Replace Python identifier `old` with `new` without touching string literals or comments."""
    out: list[str] = []
    pos = 0
    for tok in tokenize.generate_tokens(io.StringIO(line).readline):
        if tok.type == tokenize.NAME and tok.string == old:
            start, end = tok.start[1], tok.end[1]
            out.append(line[pos:start])
            out.append(new)
            pos = end
    out.append(line[pos:])
    return "".join(out)


def mixed_signs(c: Chart, t: Table) -> bool:
    """Does a column of the table hold numbers above and below 0? Found by running its lines once; False when that fails."""
    try:
        ns = _table_ns(c)
        exec("\n".join(l for l in t.lines if not l.startswith(("err", "lo", "hi"))), ns)  # noqa: S102
        values = np.asarray(pd.DataFrame(ns["data"]), dtype="float64")
        return bool(((values > 0).any(axis=0) & (values < 0).any(axis=0)).any())
    except Exception:
        return False


def drawn_extent(c: Chart, t: Table, stacked: bool, from_zero: bool) -> tuple[float, float] | None:
    """(lowest, highest) of the numbers the table draws, found by running its lines once. None when that fails."""
    try:
        ns = _table_ns(c)
        exec("\n".join(l for l in t.lines if not l.startswith(("err", "lo", "hi"))), ns)  # noqa: S102
        data = ns["data"]
        if stacked:
            data = data.sum(axis=1)
        values = np.asarray(data, dtype="float64")
        lo, hi = float(np.nanmin(values)), float(np.nanmax(values))
    except Exception:
        return None
    return (min(lo, 0.0), max(hi, 0.0)) if from_zero else (lo, hi)


def y2_label(c: Chart) -> str | None:
    return c.fit_label(y2_name(c), max(c.height - 1.3 * c.pt / 10 - 0.4, 0.5), axis="ax2.yaxis")


def y2_name(c: Chart) -> str | None:
    """What the right axis says: the column, with its summary in front when the rows are summed up and so on; two or three columns by name."""
    names = [c.name(i) for i in c.y2]
    if len(names) == 1:
        return f"{c.agg_y2} of {names[0]}" if c.agg_y2 else names[0]
    return ", ".join(names) if len(names) <= 3 else (f"{c.agg_y2} of values" if c.agg_y2 else "")


def y2_colors(c: Chart, used: int) -> str:
    """The colours after the ones of the left axis, so that every line of the chart has its own."""
    picked = [c.palette[(used + k) % len(c.palette)] for k in range(len(c.y2))]
    return lit(picked[0]) if len(picked) == 1 else lit(picked)


def y2_values(c: Chart, lines: list[str], frame: str) -> np.ndarray:
    """The numbers drawn on the right axis (found by running the lines that make them), or the raw numbers of the columns."""
    try:
        ns = _table_ns(c)
        exec("\n".join(lines), ns)  # noqa: S102
        return np.asarray(ns[frame], dtype="float64").reshape(-1)
    except Exception:
        return np.concatenate([nums(c.series(i)) for i in c.y2])


def y2_scale(c: Chart, values: np.ndarray) -> list[str]:
    """The scale of the right axis ("log", "symlog") with ticks people read; zero and negative numbers on a log axis are counted, not dropped."""
    mode = c.scale["y2"]
    finite = values[np.isfinite(values)]
    out: list[str] = []
    if mode == "linear":
        if c.magnitude(c.y2) >= 1000:
            out.append('ax2.yaxis.set_major_formatter("{x:,.10g}")')
        return out
    if not finite.size:
        raise OpError("The second axis holds no numbers, so it cannot have a logarithmic scale.")
    out.append(POWER)
    if mode == "log":
        if not (finite > 0).any():
            raise OpError(f"None of the {finite.size:,} values on the second axis is above 0, so a logarithmic scale cannot show them. Try the symmetric log scale (symlog).")
        bad = int((finite <= 0).sum())
        if bad:
            c.more.append(f"{bad:,} value{'s' if bad != 1 else ''} of 0 or below cannot be shown on the logarithmic right axis.")
        out.append('ax2.set_yscale("log")')
        out += [line.replace("ax.", "ax2.", 1) for line in c.log_ticks("y", finite)]
    else:
        thresh = c.threshold(finite)
        out.append(f'ax2.set_yscale("symlog", linthresh={thresh:g})')
        out.append(f'ax2.yaxis.set_major_formatter(lambda v, pos: "" if v != 0 and abs(v) < {thresh * (1 + 1e-9):.10g} else ({LOG_LABEL})(v, pos))')
    return out


def second_axis_prep(c: Chart, k: str) -> tuple[list[str], Table]:
    """Compute and align `data2` before category labels on `data.index` are wrapped."""
    allow_short = short_dates(c)
    saved = (c.ys, c.top, c.sort, c.errors, c.agg)
    c.ys, c.top, c.sort, c.errors, c.agg = c.y2, None, None, None, c.agg_y2
    try:
        t2 = tabulate(c, allow_short_dates=allow_short)
    finally:
        c.ys, c.top, c.sort, c.errors, c.agg = saved
    prep = [_rename_ident(ln, "data", "data2") for ln in t2.lines]
    if k == "bar":  # the categories of the bars, in their order
        prep.append("data2 = data2.reindex(data.index)")
    prep.append('data2 = data2.add_suffix(" (right)")' if t2.frame else 'data2.name = f"{data2.name} (right)"')
    return prep, t2


def second_axis(c: Chart, t: Table, k: str, used: int, prebuilt: tuple[list[str], Table] | None = None) -> list[str]:
    """Bar and line charts: the columns of `y2` summarised in the same way as the first ones, drawn against a twin axis on the right
    (as a line over bars, or as lines)."""
    prep, t2 = prebuilt if prebuilt is not None else second_axis_prep(c, k)
    color = y2_colors(c, used)
    lines = ([] if prebuilt is not None else prep) + ["ax2 = ax.twinx()"]
    marker = c.marker if c.marker is not None else (c.distinct(c.x) <= 40 or c.errors is not None)
    style = ", marker=" + lit("o") + ", markersize=4" if marker else ""
    width = f", linewidth={c.line_width:g}" if c.line_width else ""
    if c.line_style:
        style += f", linestyle={lit(c.line_style)}"
    if c.alpha is not None:
        style += f", alpha={c.alpha:g}"
    if k == "bar":  # at the places of the bars (pandas would put the line at the values of the index)
        if t2.frame:
            lines += [f"for name, color in zip(data2.columns, {color if isinstance(color, str) and color.startswith('[') else '[' + color + ']'}):",
                      f"    ax2.plot(range(len(data2)), data2[name], color=color, label=name{width}{style})"]
        else:
            lines.append(f"ax2.plot(range(len(data2)), data2, color={color}, label=data2.name{width}{style})")
    else:
        extra = ", x_compat=True" if "x_compat" in "".join(t.lines) else ""
        lines.append(f"data2.plot.line(ax=ax2, color={color}, legend=False{width}{style}{extra})")
    lines += y2_scale(c, y2_values(c, prep, "data2"))
    lines.append('ax2.spines["top"].set_visible(False)')
    label = y2_label(c)
    if label:
        lines.append(f"ax2.set_ylabel({lit(label)})")
    c.more.append(f"Right axis: {', '.join(c.name(i) for i in c.y2[:5])}{' and more' if len(c.y2) > 5 else ''}.")
    return lines


def both_axes(lines: list[str]) -> list[str]:
    """One legend for the two axes: the handles of both."""
    out = []
    for line in lines:
        if line.startswith("ax.legend("):
            out += ["handles = [a + b for a, b in zip(ax.get_legend_handles_labels(), ax2.get_legend_handles_labels())]"]
            line = line.replace("ax.legend(", "ax.legend(*handles, ", 1)
        out.append(line)
    return out


def x_room(c: Chart) -> list[str]:
    """Room left and right of a line chart with markers or error bars. The limits are set before the scale is, and pandas' limits already
    run below 0 on a positive axis, so on a logarithmic x axis the margin is a factor taken from the data (a linear one squeezed every point
    to the right)."""
    log = c.scale["x"] == "log" and c.x is not None and c.xkind() == "number" and not c.x_by
    return X_ROOM_LOG if log else X_ROOM


@kind("bar", "barh", "line", "area", "pie")
def category_chart(c: Chart) -> list[str]:
    if c.kind == "line" and (c.rows or c.xr is not None):
        return axis_profile(c) if c.xr is not None else profile(c)
    if c.x_time and c.kind in ("line", "area"):
        return time_chart(c)
    t = tabulate(c)
    c.numbers = {"y": table_numbers(c, t), "x": x_numbers(c) if c.kind in ("line", "area") else None}
    lines, n, other = t.lines, t.series, t.other
    k, ys, agg = c.kind, c.ys, c.agg
    many = c.many()
    color = c.colors(1) if many else c.colors(n, other)
    if k == "pie":
        return pie(c, t, color)
    stacked = n > 1 and (c.stacked if c.stacked is not None else k == "area") or (c.percent and k in ("bar", "barh") and n > 1)
    if c.errors and stacked and k in ("bar", "barh"):
        raise OpError("Error bars cannot be shown on stacked bars. Turn off stacking or the error bars.")
    percent = c.percent and k in ("bar", "barh") and n > 1
    if c.percent and not percent:
        c.more.append('"percent" is for stacked bars with several parts (a group or several value columns): the bars are drawn as chosen.')
    diverging = c.diverging and (percent or stacked) and n > 1 and horizontal_kind(k)
    if c.diverging and not diverging:
        c.more.append('"diverging" is for stacked horizontal bars with several parts: the bars are drawn as chosen.')
    c.percent, c.diverging = percent, diverging  # from here on: what is really drawn
    horizontal = k == "barh"
    if c.number_format == "$":
        c.extent = drawn_extent(c, t, stacked, k in ("bar", "barh", "area"))

    args = ["ax=ax", f"color={color}"]
    if k in ("bar", "barh"):
        args += [f"width={c.bar_width or 0.8:g}", "rot=0"]
        if stacked:
            args.append("stacked=True")
    if k == "area" and (stacked or n == 1) and mixed_signs(c, t):  # pandas refuses to stack numbers above and below 0
        stacked = False
        args.append("stacked=False")
        c.more.append("The numbers are above and below 0, which cannot be stacked: the areas are drawn over each other instead of on top of each other.")
    elif k == "area" and n > 1:
        args.append(f"stacked={stacked}")
    if k in ("line", "area"):
        if c.line_width:
            args.append(f"linewidth={c.line_width:g}")
        if c.line_style and k == "line":
            args.append(f"linestyle={lit(c.line_style)}")
    if c.alpha is not None:
        args.append(f"alpha={c.alpha:g}")
    sparse = g_sparse(c)
    if k == "line":
        points = c.distinct(c.x) if c.x is not None else len(c.df)
        marker = c.marker if c.marker is not None else (points <= 40 or sparse or c.errors is not None)
        if marker:
            args += ['marker="o"', "markersize=4"]
    if t.err:
        side = "xerr" if horizontal else "yerr"
        if t.err == "sym":
            args.append(f"{side}=err")
        elif t.frame:
            args.append(f"{side}={{name: [lo[name], hi[name]] for name in data}}")
        else:
            args.append(f"{side}=[lo, hi]")
        args.append("capsize=4" if k != "line" else "capsize=3")
    if n > 1 and (not c.show_legend or c.panel):
        args.append("legend=False")
    narrow_dates = c.sized and k in ("line", "area") and t.dates and c.plot_width() < 8 * (c.text_width("2023-01-01") + 0.8 * c.pt / 72)
    if narrow_dates:  # pandas picks the same dates for any width: its own date axis is replaced by matplotlib's, with the dates tilted
        args.append("x_compat=True")
    if percent:
        stacked = True
        lines.append("data = data.div(data.sum(axis=1), axis=0) * 100")
        c.more.append("The bars are shares: every bar adds up to 100 %." if not diverging else
                      "The bars are shares, every bar adds up to 100 %, from the middle of the scale: the answers on its low side go left.")
    elif diverging:
        c.more.append("The bars start at the middle of the scale: the answers on its low side go left.")
    if c.points and k in ("bar", "barh"):
        lines += bar_points(c, t, k == "barh", stacked)
    lines += tidy_legend(c, t) if n > 1 and not many and c.show_legend else []
    lines += renamed(c, t) if not many else []
    prebuilt_y2 = None
    if many:  # thousands of lines: one call, thin and see-through so that the crowd shows its shape
        lines.append(f"ax.plot(data.index, data, color={color}, linewidth={c.line_width or 0.5:g}, alpha={c.alpha or 0.4:g})")
    else:
        if c.y2 and k == "bar":  # align data2 to data.index before wrapping inserts newlines into data.index
            prebuilt_y2 = second_axis_prep(c, k)
            lines += prebuilt_y2[0]
        if k in ("bar", "barh") and not many and not c.panel:
            wrap_category_names(c, lines, k == "barh", t.bars)
        if diverging:
            lines += diverging_bars(c, color, percent)
        else:
            lines.append(f"data.plot.{k}({', '.join(args)})")
    if c.y2:
        lines += second_axis(c, t, k, n, prebuilt=prebuilt_y2)
    if t.err and k == "line" and not c.labels:
        lines += x_room(c) + ["ax.margins(y=0.1)"]
    if c.labels and k in ("bar", "barh", "line"):
        lines += number_labels(c, t, k, stacked)
    extra = 0
    if c.trend == "moving":
        if k != "line":
            raise OpError("A moving average can be shown on a line chart.")
        lines += moving_average(c, t, color, n)
        extra = n
    elif c.trend == "linear" and k != "scatter":
        raise OpError("A fitted line can be shown on a scatter chart. For a line chart, use the moving average.")
    if not many:
        legend = c.legend(n + extra + len(c.y2), c.name(c.group) if c.group is not None else None, force=bool(extra))
        lines += both_axes(legend) if c.y2 else legend

    x_name = None if c.x is None else c.x_text()
    if percent:
        y_name = "share of rows (%)" if agg == "count" else "share of the total (%)"
    elif len(ys) == 1:
        own = c.series_names.get(c.name(ys[0]))  # the one series has the name the user gave it, also on the axis
        y_name = own or (f"{agg} of {c.name(ys[0])}" if agg else c.name(ys[0]))
    else:
        y_name = "count" if agg == "count" else f"{agg} of values" if agg else None
    if percent and not diverging:
        lines.append(f"ax.set_{'x' if horizontal else 'y'}lim(0, 100)")
    lines += c.finish(
        y_name if horizontal else x_name,
        x_name if horizontal else y_name,
        grid="x" if horizontal else "y",
        below=k in ("bar", "barh", "area"),
        big=c.magnitude(ys),
        horizontal=horizontal,
        counts=agg == "count",
        ref="data",
        dates=k != "barh" and t.dates and not (k in ("bar",)),
        scalable=("x", "y") if k in ("line", "area") and (c.x is None or (c.xkind() == "number" and not c.x_by)) else ("y",),
    )
    if narrow_dates and c.x_rotation is None:
        lines.append(TILT)
    elif horizontal:
        lines.append("ax.invert_yaxis()")
        lines += rotation_lines(c)
    elif k in ("bar", "line", "area") and c.x is not None and c.xkind() in ("text", "date", "bool", "number"):
        if c.x_rotation is not None or c.xkind() in ("text", "bool") or (k == "bar" and c.xkind() in ("date", "number")):
            lines += tick_labels(c)
    return lines


TIME_WORDS = re.compile(r"time|date|stamp|when|clock|hour|zeit|datum", re.I)


def time_second(c: Chart, k: str, when_name: str, used: int, marker: bool, width: float, alpha: str, dots: str) -> list[str]:
    """The `y2` columns of a chart against times, on a twin axis on the right."""
    when2 = when_name.replace("data.index", "data2.index")
    color = y2_colors(c, used)
    names = [c.name(i) for i in c.y2]
    lines = ["ax2 = ax.twinx()"]
    if len(c.y2) == 1:
        key = c.key(c.y2[0])
        if k == "scatter":
            lines.append(f"ax2.scatter({when2}, data2[{key}], color={color}, label={lit(names[0])}{dots}{alpha or ', alpha=0.7'})")
        else:
            lines.append(f'ax2.plot({when2}, data2[{key}], color={color}, label={lit(names[0])}, linewidth={width:g}{", marker=" + chr(34) + "o" + chr(34) + ", markersize=4" if marker else ""}{alpha})')
    else:
        lines.append(f"for name, color in zip({c.keys(c.y2)}, {color}):")
        if k == "scatter":
            lines.append(f"    ax2.scatter({when2}, data2[name], color=color, label=name{dots}{alpha or ', alpha=0.7'})")
        else:
            lines.append(f'    ax2.plot({when2}, data2[name], color=color, label=name, linewidth={width:g}{", marker=" + chr(34) + "o" + chr(34) + ", markersize=4" if marker else ""}{alpha})')
    lines += y2_scale(c, np.concatenate([nums(c.series(i)) for i in c.y2]))
    lines.append('ax2.spines["top"].set_visible(False)')
    if y2_name(c):
        lines.append(f"ax2.set_ylabel({lit(y2_label(c))})")
    c.more.append(f"Right axis: {', '.join(names[:5])}{' and more' if len(names) > 5 else ''}.")
    return lines


def time_chart(c: Chart) -> list[str]:
    """Values against a text column of times (line, area, scatter): the times are parsed once with a format fixed from the values,
    rows without a time (Tare, x-axis...) are left out and said so, and the values are drawn as they are: never summed."""
    k, x = c.kind, c.x
    if x is None:
        raise OpError("Choose the column that holds the times as x.")
    if c.group is not None or c.agg or c.errors or c.trend:
        raise OpError("Values against time are drawn as they are. Remove the group, the summary, the error bars and the trend.")
    if not c.ys:
        raise OpError("Choose the column to plot as Y.")
    if x in c.ys:
        raise OpError("Use different columns for the x axis and for the values.")
    for i in c.ys:
        c.need_numbers(i)
    info = rowaxis.time_like(c.series(x))
    if not info["time"]:
        raise OpError(f'"{c.name(x)}" does not hold times (like 2026-07-31 15:00:48), so it cannot be the time axis. Pick a column of times, or turn off "x is time".')
    ys = c.ys[:: c.step]
    parse = c.series(x) if info["format"] is None else pd.to_datetime(c.series(x), format=info["format"], dayfirst=info["dayfirst"], errors="coerce")
    when_ok = parse.dropna()
    if when_ok.empty:
        raise OpError(f'"{c.name(x)}" has no row with a time, so there is nothing to draw.')
    left = int(parse.isna().sum())
    gone = ""
    if left:  # said in `drawn`, not in the picture (the picture is exported)
        names = info["skipped"]
        what = f": {', '.join(names[:5])}{' and more' if len(names) > 5 else ''}" if names else ""
        gone = f" {left:,} row{'s' if left != 1 else ''} without a time {'are' if left != 1 else 'is'} left out{what}."
    shown = parse.notna()
    counts = [int((shown & c.series(i).notna()).sum()) for i in ys[:30]]
    c.drawn = f"Every row: {points_text(counts)}.{gone}" if len(ys) <= 30 else f"{len(ys):,} lines of {int(shown.sum()):,} points.{gone}"
    lines: list[str] = []
    key = c.key(x)
    if info["format"] is None:
        lines.append(f"when = {c.src}[{key}]")
    else:
        args = f'format={lit(info["format"])}' + (", dayfirst=True" if info["format"] == "mixed" and info["dayfirst"] else "") + ', errors="coerce"'
        lines.append(f"when = pd.to_datetime({c.src}[{key}], {args})")
    many = len(c.ys) > MAX_LINES
    mask = ".loc[when.notna()]" if left else ""
    if many:
        lines.append(f"data = {c.columns_code(c.ys, c.src, c.step)}{mask}")
    elif left:
        lines.append(f"data = {c.src}.loc[when.notna(), {c.keys(ys)}]")
    else:
        lines.append(f"data = {c.src}[{c.keys(ys)}]")
    when_name = "when.dropna()" if left else "when"
    ordered = k == "scatter" or when_ok.is_monotonic_increasing
    second = ""  # the columns of the right axis, in the same rows
    if c.y2:
        second = f"{c.src}.loc[when.notna(), {c.keys(c.y2)}]" if left else f"{c.src}[{c.keys(c.y2)}]"
        lines.append(f"data2 = {second}")
    if not ordered:
        lines.append(f"data = data.set_index({when_name}).sort_index()")
        if c.y2:
            lines.append(f"data2 = data2.set_index({when_name}).sort_index()")
        when_name = "data.index"
    names = [c.name(i) for i in ys] if not many else list(c.df.columns[ys])
    colors = c.colors(len(ys), as_list=True)
    marker = c.marker if c.marker is not None else (len(when_ok) <= 40)
    width = c.line_width or (0.5 if many else 1)
    named = f", label={lit(c.name(ys[0]))}" if c.y2 and len(ys) == 1 else ""
    alpha = f", alpha={c.alpha or 0.4:g}" if many else (f", alpha={c.alpha:g}" if c.alpha is not None else "")
    style = f", linestyle={lit(c.line_style)}" if c.line_style and k == "line" else ""
    if many:
        if k == "scatter":
            lines.append(f'ax.plot({when_name}, data, linestyle="none", marker="o", markersize=2, color={c.colors(1)}{alpha})')
        else:
            lines.append(f"ax.plot({when_name}, data, color={c.colors(1)}, linewidth={width:g}{alpha})")
    else:
        keys = [c.key(i) for i in ys]
        dots = ", s=10" if len(when_ok) > 2000 else ""
        if len(ys) == 1:
            first = keys[0]
            if k == "scatter":
                lines.append(f"ax.scatter({when_name}, data[{first}], color={c.colors(1)}{named}{dots}{alpha or ', alpha=0.7'})")
            elif k == "area":
                lines.append(f"ax.fill_between({when_name}, data[{first}], color={c.colors(1)}, alpha={c.alpha or 0.3:g}, linewidth=0)")
                lines.append(f"ax.plot({when_name}, data[{first}], color={c.colors(1)}, linewidth={width:g}{style})")
            else:
                lines.append(f'ax.plot({when_name}, data[{first}], color={c.colors(1)}{named}, linewidth={width:g}{style}{", marker=" + chr(34) + "o" + chr(34) + ", markersize=4" if marker else ""}{alpha})')
        else:
            if names != [str(c.df.columns[i]) for i in ys]:  # names with stray spaces are shown without them
                lines.append(f"for name, label, color in zip({c.keys(ys)}, {lit(names)}, {colors}):")
            else:
                lines.append(f"for name, color in zip({c.keys(ys)}, {colors}):")
            label = "label" if names != [str(c.df.columns[i]) for i in ys] else "name"
            if k == "scatter":
                lines.append(f"    ax.scatter({when_name}, data[name], color=color, label={label}{dots}{alpha or ', alpha=0.7'})")
            elif k == "area":
                lines.append(f"    ax.fill_between({when_name}, data[name], color=color, alpha={c.alpha or 0.25:g}, linewidth=0)")
                lines.append(f"    ax.plot({when_name}, data[name], color=color, linewidth={width:g}{style}, label={label})")
            else:
                lines.append(f'    ax.plot({when_name}, data[name], color=color, linewidth={width:g}{style}, label={label}{", marker=" + chr(34) + "o" + chr(34) + ", markersize=4" if marker else ""}{alpha})')
            if not c.y2:
                lines += c.legend(len(ys))
    if c.y2:
        lines += time_second(c, k, when_name, len(ys), marker, width, alpha, dots)
        lines += both_axes(c.legend(len(ys) + len(c.y2)))
    lines.append("ax.xaxis.set_major_formatter(plt.matplotlib.dates.ConciseDateFormatter(ax.xaxis.get_major_locator()))  # readable times, also at 0.4 s steps")
    name = c.name(x)
    xlabel = name if TIME_WORDS.search(name) else "time"
    ylabel = None
    if not many:  # a text all the drawn rows share ("strain") with its unit, else the column's name when there is just one
        numeric = rowaxis.numeric_mask(c.df)
        texts = [i for i in rowaxis.text_columns(c.df, numeric) if i != x]
        rows = list(np.flatnonzero(shown.to_numpy())[:200])
        word = rowaxis.shared_text(c.df, rows, texts) if rows else None
        notes = c.p.get("notes") if isinstance(c.p.get("notes"), dict) else None
        unit = rowaxis.unit_of(notes, axis=False)
        ylabel = f"{word} ({unit})" if word and unit else word or (names[0] if len(ys) == 1 else unit)
    if not many:
        c.numbers = {"y": np.concatenate([nums(c.series(i))[shown.to_numpy()] for i in ys])}
    lines += c.finish(xlabel, ylabel, grid="both" if k == "scatter" else "y",
                      big=c.magnitude(ys), ref="data", dates=True, scalable=("y",))
    return lines


MAX_PROFILES = 200  # more rows than this: every n-th is drawn (as lines)
MESH_CELLS = 5_000_000  # a heatmap draws every cell up to about this many; above, neighbours are joined by the largest magnitude
SMALL = 12  # up to this many rows are lines with a legend; more run through the colours of a colour bar
LOOK = 2000  # columns read when the picture is made, to see the size of the numbers


def ordinal(n: int) -> str:
    return f"{n}th" if n % 100 in (11, 12, 13) or n % 10 not in (1, 2, 3) else f"{n}{('st', 'nd', 'rd')[n % 10 - 1]}"


def rows_expr(rows: list[int]) -> str:
    """Row numbers as code: a range when they run evenly, else the list."""
    if len(rows) > 2 and (step := rows[1] - rows[0]) > 0 and all(b - a == step for a, b in zip(rows, rows[1:])):
        return f"range({rows[0]}, {rows[-1] + 1}{f', {step}' if step != 1 else ''})"
    return str(rows)


def picked(xr: int, rows: list[int]) -> str:
    """The rows read: the row of positions first, then the drawn rows."""
    expr = rows_expr(rows)
    return f"[{xr}, *{expr}]" if expr.startswith("range") else str([xr, *rows])


def runs_of(pos: list[int]) -> str:
    runs = np.split(np.asarray(pos), np.flatnonzero(np.diff(pos) != 1) + 1)
    return f"{pos[0]}:{pos[-1] + 1}" if len(runs) == 1 else f"np.r_[{', '.join(f'{r[0]}:{r[-1] + 1}' for r in runs)}]"


def mesh_times(c: Chart, rows: list[int]) -> tuple[list[int], list[str], int | None]:
    """For a heatmap: the rows that have a time (the others are left out and said), the lines that read the times, the text column."""
    for i in c.axis["texts"]:
        cells = c.df.iloc[rows, i]
        info = rowaxis.time_like(cells)
        if info["time"]:
            parsed = cells if info["format"] is None else pd.to_datetime(cells, format=info["format"], dayfirst=info["dayfirst"], errors="coerce")
            keep = [r for r, ok in zip(rows, parsed.notna()) if ok]
            read = f"{c.src}[{c.key(i)}].iloc[{rows_expr(keep)}]"
            if info["format"] is None:
                return keep, [f"when = {read}"], i
            extra = ", dayfirst=True" if info["format"] == "mixed" and info["dayfirst"] else ""
            return keep, [f"when = pd.to_datetime({read}, format={lit(info['format'])}{extra}, errors=\"coerce\")"], i
    return rows, [f"when = np.array({rows}) + 1"], None


def tick_names(c: Chart, rows: list[int]) -> list[str]:
    """Names for a few rows of a colour bar: the time of day to the second when that tells them apart."""
    names = rowaxis.labels(c.df, rows, c.axis["texts"])
    return list(rowaxis.split_day(names)[1].values()) if c.axis["day"] else list(names.values())


def columns_of(c: Chart, pos: list[int]) -> str:
    """The columns drawn as the second part of `.loc[rows, ...]` / `.iloc[rows, ...]`: named by their prefix when they are a part
    (`lambda d: d.columns.str.startswith("All Gages[")`, so the sheet's name is written only once), else by position."""
    names = c.df.columns
    plain = isinstance(c.df.index, pd.RangeIndex) and c.df.index.start == 0 and c.df.index.step == 1
    part = c.axis.get("part")
    if plain and not c.df.columns.duplicated().any() and all(isinstance(n, str) for n in names) and part and part != "Other":
        m = rowaxis.BRACKET.fullmatch(names[pos[0]])
        prefix = f"{part}["
        if m and m.group(1) == part and [i for i, n in enumerate(names) if n.startswith(prefix)] == pos:
            return f"lambda d: d.columns.str.startswith({lit(prefix)})"
    return runs_of(pos)


def spike_sentence(values: np.ndarray, columns: int) -> str:
    """When a few values lie far outside the rest: "Most values lie between -20 and 120; the axis goes to 7,300 because of 1 position."
    The range stays complete: the page can offer to fit the axis to most values."""
    finite = values[np.isfinite(values)]
    if finite.size < 20:
        return ""
    lo, hi = np.percentile(finite, [1, 99])
    span = max(hi - lo, 1e-12)
    low_fence, high_fence = lo - 2 * span, hi + 2 * span
    outside = (values < low_fence) | (values > high_fence)
    far = int(outside.any(axis=0).sum())
    if not far or far > max(3, columns // 500):
        return ""
    extreme = float(finite.min()) if lo - finite.min() > finite.max() - hi else float(finite.max())

    def nice(v: float) -> str:
        return f"{v:,.0f}" if abs(v) >= 100 else f"{v:.3g}"

    return f"Most values lie between {nice(lo)} and {nice(hi)}; the axis goes to {nice(extreme)} because of {far:,} position{'s' if far != 1 else ''}."


def reduce_code(name: str, axis: int, factor: int) -> list[str]:
    """Code that joins every `factor` neighbours along an axis of an array into one value: the one with the largest magnitude (never a skip)."""
    cut = "[:, {}]" if axis == 1 else "[{}]"
    first = cut.format(f"::{factor}") if axis == 1 else f"[::{factor}]"
    part_k = cut.format(f"k::{factor}") if axis == 1 else f"[k::{factor}]"
    mine = cut.format(": part.shape[%d]" % axis) if axis == 1 else "[: part.shape[0]]"
    return [f"joined = {name}{first}.copy()", f"for k in range(1, {factor}):",
            f"    part = {name}{part_k}", f"    mine = joined{mine}",
            "    take = (np.abs(part) > np.abs(mine)) | np.isnan(mine)", "    mine[take] = part[take]", f"{name} = joined"]


def axis_profile(c: Chart) -> list[str]:
    """Rows against a row of positions (fibre sensor files, spectra): a few rows as lines, many as lines coloured along time with a
    colour bar, or as a heatmap with the positions across and the times down (`pcolormesh`, real axes). Blank values are gaps; positions
    out of order are sorted first. Every cell is drawn up to about 5 million; above that neighbours are joined by the value with the
    largest magnitude (never skipped), and it is said."""
    heat = c.kind == "heatmap" or bool(c.p.get("heatmap"))
    if c.group is not None or c.agg or c.errors or c.trend:
        raise OpError("Rows against positions take no group, summary, error bars or trend.")
    xr, pos = c.xr, c.ys
    rows = list(c.rows)
    notes: list[str] = []
    if not heat and len(rows) > MAX_PROFILES:
        n = -(-len(rows) // MAX_PROFILES)
        notes.append(f"every {ordinal(n)} of {len(rows):,} rows drawn")
        rows = rows[::n]
    when: list[str] = []
    tcol = None
    if heat:
        before = len(rows)
        rows, when, tcol = mesh_times(c, rows)
        if len(rows) < before:
            notes.append(f"{before - len(rows):,} rows without a time left out")
        if not rows:
            raise OpError("None of the chosen rows has a time, so there is nothing to put down the side.")
        if len(rows) * len(pos) > MAX_CELLS:
            raise OpError(f"This picture would have {len(rows) * len(pos) / 1e6:,.0f} million cells, more than the {MAX_CELLS // 1_000_000} million I can draw. "
                          "Choose fewer rows or a narrower part.")
    drawn = pos
    sorted_all = False
    if heat:
        look = np.asarray(drawn[:: max(1, len(drawn) // LOOK)])
        both = rowaxis.block(c.df, [xr, *rows], look)  # a sample: the order, the blanks and the size of the numbers
        values = both[1:]
        xs = both[0]
    else:
        both = rowaxis.block(c.df, [xr, *rows], np.asarray(drawn))  # every value drawn: the order, the blanks, the size, the spikes
        values, xs = both[1:], both[0]
    if not np.isfinite(values).any():
        raise OpError("The chosen rows hold no numbers in these columns, so there is nothing to draw.")
    inf = bool(np.isinf(values).any())
    top = float(np.abs(values[np.isfinite(values)]).max())
    if not np.isfinite(xs).any():
        raise OpError(f"Row {xr + 1} holds no numbers in these columns, so it cannot be the row of positions.")
    blank_x = int(round((~np.isfinite(xs)).mean() * len(drawn)))
    unsorted = bool((np.diff(xs[np.isfinite(xs)]) < 0).any())
    if blank_x:
        notes.append(f"{blank_x:,} columns without a position left out")
    floats = c.floats(pos) or ""
    clean = ".replace([np.inf, -np.inf], np.nan)" if inf else ""
    cols = columns_of(c, pos)
    lines = [f"data = {c.src}.{'loc' if cols.startswith('lambda') else 'iloc'}[{picked(xr, rows)}, {cols}]{floats}{clean}"]
    if blank_x or heat:
        lines.append("data = data.loc[:, data.iloc[0].notna()]  # columns without a position")
    if unsorted or heat:
        lines.append("data = data.iloc[:, np.argsort(data.iloc[0].to_numpy())]  # positions out of order")
    lines.append("x = data.iloc[0]")
    names = c.axis_names()
    day = c.axis["day"]
    shown = [names.get(r, f"row {r + 1}") for r in rows]
    xlabel, ylabel = c.axis["xlabel"], c.axis["ylabel"]
    count = len(rows)
    at = len(drawn) - blank_x
    fr = fc = 1
    if heat and count * at > MESH_CELLS:
        f = int(np.ceil(np.sqrt(count * at / MESH_CELLS)))
        fr = min(f, count)
        fc = int(np.ceil(at / (MESH_CELLS / -(-count // fr))))
        notes.append(f"neighbours joined by the value with the largest magnitude: {fc} position{'s' if fc != 1 else ''} and {fr} "
                     f"time{'s' if fr != 1 else ''} per cell ({-(-count // fr) * -(-at // fc):,} cells)")
    if notes:
        c.caption = f"{c.caption} | {'; '.join(notes)}" if c.caption else "; ".join(notes)
    extra = (" " + "; ".join(notes)[:1].upper() + "; ".join(notes)[1:] + ".") if notes else ""
    if heat:
        c.drawn = f"Heatmap of {count:,} {'times' if tcol is not None else 'rows'} at {at:,} positions.{extra}"
        c.subtitle = c.subtitle or day
        lines += when
        lines.append("z = data.iloc[1:].to_numpy()")
        lines.append("x = x.to_numpy()")
        if fc > 1:
            lines += reduce_code("z", 1, fc) + [f"x = x[::{fc}]"]
        if fr > 1:
            lines += reduce_code("z", 0, fr) + [f"when = when[::{fr}]" if tcol is not None else f"when = when[::{fr}]"]
        # the colours stop at the 5th and 95th percentile: the ends of a fibre, where it is cut off, must not wash out the rest
        finite = values[np.isfinite(values)]
        if c.scale_color != "linear":
            more, args = color_norm(c, finite, "z", (5, 95))
            lines += more + [f"mesh = ax.pcolormesh(x, when, z, shading=\"nearest\", {args}, rasterized=True)"]
            c.drawn += f" Colours stop at the 5th and 95th percentile ({'logarithmic' if c.scale_color == 'log' else 'symmetric logarithmic'} scale)."
        else:
            lines.append("low, high = np.nanpercentile(z, [5, 95])")
            if bool(finite.min() < 0 < finite.max()):
                lines += ["limit = max(abs(low), abs(high))",
                          'mesh = ax.pcolormesh(x, when, z, shading="nearest", cmap="RdBu_r", vmin=-limit, vmax=limit, rasterized=True)']
                reach = float(max(abs(v) for v in np.percentile(finite, [5, 95])))
                c.drawn += f" Colours stop at ±{reach:.3g} (5th to 95th percentile)."
            else:
                lines.append('mesh = ax.pcolormesh(x, when, z, shading="nearest", cmap="viridis", vmin=low, vmax=high, rasterized=True)')
                c.drawn += " Colours stop at the 5th and 95th percentile."
        lines += c.colorbar("mesh", ylabel, ', extend="both"')
        lines.append("ax.invert_yaxis()  # earliest at the top")
        if tcol is not None:
            stamp = "%H:%M:%S" if day else "%m-%d %H:%M"
            lines.append(f'ax.yaxis.set_major_formatter(plt.matplotlib.dates.DateFormatter("{stamp}"))')
        c.numbers = {"x": xs}
        lines += c.finish(xlabel, "time" if tcol is not None else "row", grid="none", big=0, ref=None, scalable=("x",))
        return lines
    spike = spike_sentence(values, len(drawn))
    if count == 1:
        exact = rowaxis.shorten(rowaxis.row_name(c.df, rows[0], c.axis["texts"]), 3)
        if exact.endswith(".000") or "." not in exact:
            exact = shown[0] if not day else exact
        shown[0] = exact[len(day) + 1:] if day and exact.startswith(day) else exact
        c.drawn = f"Row {day + ' ' if day else ''}{shown[0]} at {at:,} positions.{extra}"
        lines.append(f"ax.plot(x, data.iloc[1], color={c.colors(1)}, linewidth={c.line_width or 1:g})")
        c.subtitle = c.subtitle or (f"{day} {shown[0]}" if day else shown[0])
    elif count <= SMALL:
        c.drawn = f"{count:,} rows at {at:,} positions.{extra}"
        c.subtitle = c.subtitle or day
        lines.append(f"for k, label, color in zip(range(1, {count + 1}), {lit(shown)}, {c.colors(count, as_list=True)}):")
        lines.append(f"    ax.plot(x, data.iloc[k], color=color, label=label, linewidth={c.line_width or 1:g})")
        lines += c.legend(count, None, force=True)
    else:
        c.drawn = f"{count:,} rows at {at:,} positions.{extra}"
        c.subtitle = c.subtitle or day
        ticks = sorted({int(round(v)) for v in np.linspace(0, count - 1, 6)})
        lines += ["values = data.iloc[1:].to_numpy().T", f"ax.set_prop_cycle(color=plt.cm.viridis(np.linspace(0, 1, {count})))",
                  f"ax.plot(x, values, linewidth={c.line_width or 0.8:g})",
                  'bar = fig.colorbar(plt.cm.ScalarMappable(norm=plt.Normalize(0, %d), cmap="viridis"), ax=ax, label="time")' % (count - 1),
                  *([f"bar.ax.tick_params(labelsize={c.font_size})", f"bar.ax.yaxis.label.set_size({c.font_size})"] if c.font_size else []),
                  f"bar.set_ticks({ticks})", f"bar.set_ticklabels({lit(tick_names(c, [rows[i] for i in ticks]))})",
                  "bar.ax.invert_yaxis()  # earliest at the top"]
    if spike and c.limits["ymin"] is None and c.limits["ymax"] is None:
        c.drawn += " " + spike
    c.numbers = {"x": xs, "y": values.ravel()}
    lines += c.finish(xlabel, ylabel, grid="both", big=top, ref=None)
    return lines


def color_norm(c: Chart, finite: np.ndarray, z: str, pcts: tuple[int, int]) -> tuple[list[str], str]:
    """For a colour scale that is not linear: (lines, the colour arguments of imshow / pcolormesh). `finite` are the numbers (to look at
    before drawing), `z` the name of the array in the code. Cells of 0 or below stay blank on a log scale, and it is said."""
    mode = c.scale_color
    both = bool(finite.min() < 0 < finite.max())
    if mode == "log":
        if not (finite > 0).any():
            raise OpError("None of the values is above 0, so a logarithmic colour scale cannot show them. Try the symmetric log scale (symlog), which handles zero and negative values.")
        bad = int((finite <= 0).sum())
        if bad:
            c.more.append(f"{bad:,} value{'s' if bad != 1 else ''} of 0 or below cannot be shown on a logarithmic colour scale (left blank).")
        return ([f"low, high = np.nanpercentile({z}[{z} > 0], {list(pcts)})",
                 "if low == high: low, high = low / 2, high * 2"],
                'norm=plt.matplotlib.colors.LogNorm(vmin=low, vmax=high), cmap="viridis"')
    thresh = c.threshold(finite)
    lines = [f"low, high = np.nanpercentile({z}, {list(pcts)})"]
    if both:
        lines.append("limit = max(abs(low), abs(high)) or 1.0")
        return lines, f'norm=plt.matplotlib.colors.SymLogNorm(linthresh={thresh:g}, vmin=-limit, vmax=limit), cmap="RdBu_r"'
    lines.append("if low == high: low, high = low - 1, high + 1")
    return lines, f'norm=plt.matplotlib.colors.SymLogNorm(linthresh={thresh:g}, vmin=low, vmax=high), cmap="viridis"'


def table_numbers(c: Chart, t: "Table") -> np.ndarray | None:
    """The numbers a category chart draws (the lines of its table run once); None when that is too slow or fails."""
    if c.many() or (len(c.df) > 200_000 and all(v == "linear" for v in c.scale.values())):
        return None
    try:
        ns = _table_ns(c)
        exec("\n".join(l for l in t.lines if not l.startswith(("err", "lo", "hi"))), ns)  # noqa: S102
        return np.asarray(ns["data"], dtype="float64").ravel()
    except Exception:
        return None


def x_numbers(c: Chart) -> np.ndarray | None:
    if c.x is None or c.x_by or c.ckind(c.x) != "number":
        return None
    return nums(c.series(c.x))


def nums(series: pd.Series) -> np.ndarray:
    """The values of a column as floats (what is not a number is blank)."""
    return pd.to_numeric(series, errors="coerce").to_numpy("float64", na_value=np.nan)


def thinned(c: Chart, names: str, size: str, axis: str = "x", rotate: bool = True) -> list[str]:
    """Tick labels for a picture of many columns: about ten names, evenly spread (all of them when there are few)."""
    spread = f"np.linspace(0, {size} - 1, {MAX_TICKS}).astype(int)"
    look = ', rotation=45, ha="right"' if rotate else ""
    return [f"ticks = {spread}", f"ax.set_{axis}ticks(ticks, {names}[ticks]{look})"]


def profile(c: Chart) -> list[str]:
    """One or a few rows drawn across the chosen columns: the shape along a fibre, a spectrum, a profile."""
    ys = c.ys
    if len(ys) < 2:
        raise OpError("A row drawn across columns needs two or more value columns. Choose the range of columns as Y.")
    if c.group is not None or c.agg or c.errors or c.trend:
        raise OpError("A row drawn across columns takes no group, summary, error bars or trend.")
    for i in ys:
        if c.ckind(i) not in ("number", "bool"):
            raise OpError(f'"{c.name(i)}" does not hold numbers, so it cannot be drawn. Choose number columns as Y.')
    rows = c.rows
    block = c.columns_code(ys)
    pick = f"[{', '.join(map(str, rows))}]" if len(rows) > 1 else str(rows[0])
    clean = ".replace([np.inf, -np.inf], np.nan)" if c.block_inf else ""
    lines = [f"profile = {block}.iloc[{pick}]{c.floats(ys)}{clean}"]
    names = [f"row {c.row_name(r)}" for r in rows]
    if c.x is not None and len(rows) > 1:
        lines.append(f"labels = {c.ref(c.x)}.iloc[{pick}].astype(str)")
    colors = c.colors(len(rows), as_list=True)
    labels_are_series = len(ys) > 12 or all(not np.isnan(pd.to_numeric(pd.Series([str(c.df.columns[i])]), errors="coerce").iloc[0])
                                            or not pd.isna(pd.to_datetime(str(c.df.columns[i]), errors="coerce", format="mixed")) for i in ys)
    dots = ', marker="o", linestyle="none"' if c.marker is None and c.line_style is None and not labels_are_series else ""
    if len(rows) == 1:
        lines.append(f"ax.plot(profile.to_numpy(), color={c.colors(1)}, linewidth={c.line_width or 1:g}{dots})")
        if c.x is not None:
            c.subtitle = c.subtitle or f"{c.name(c.x)}: {c.series(c.x).iloc[rows[0]]}"
    else:
        lines.append(f"ax.set_prop_cycle(color={colors})")
        label = "labels" if c.x is not None else lit(names)
        lines.append(f"ax.plot(profile.to_numpy().T, linewidth={c.line_width or 1:g}, label={label}{dots})")
        lines += c.legend(len(rows), c.name(c.x) if c.x is not None else None, force=True)
    across = "profile.columns" if len(rows) > 1 else "profile.index"
    if len(ys) > MAX_TICKS:
        lines += thinned(c, across, "profile.shape[-1]")
    else:
        lines.append(f'ax.set_xticks(range(profile.shape[-1]), {across}, rotation=45, ha="right")')
    c.numbers = {"y": np.concatenate([nums(c.series(i))[rows] for i in ys])}
    lines += c.finish("column", "value", grid="y", big=c.magnitude(ys), ref="profile", scalable=("y",))
    return lines


def number_labels(c: Chart, t: Table, k: str, stacked: bool) -> list[str]:
    """Numbers on bars, stacked segments (and their total) and line points."""
    spec = label_spec(c)
    fs = f", fontsize={c.font_size - 1}" if c.font_size else ""
    share = c.label_format == "percent"
    pre_ = label_prefix(c)
    point = f"{{v / total:.0%}}" if share else f"{pre_}{{v:{spec}}}"
    pre = ["total = np.nansum(data)"] if share else []
    horizontal = k == "barh"
    if t.bars * max(t.series, 1) > MAX_LABELLED:
        raise OpError(
            f"There are {t.bars * max(t.series, 1)} {'points' if k == 'line' else 'bars'}, too many to write numbers on. "
            "Show the top 10 or 20, or filter the sheet."
        )
    if k == "line":
        return pre + line_labels(c, t, point, fs) + x_room(c) + ["ax.margins(y=0.15)"]
    room = 0.0
    if c.sized and k == "bar":  # numbers wider than their bar stand upright
        try:
            sample = "100%" if share else f"{pre_}{c.magnitude(c.ys):{spec}}"
        except (TypeError, ValueError):
            sample = "0" * 6
        slot = c.plot_width() / (t.bars * (1 if stacked else max(t.series, 1)))
        if slot < 1.2 * c.pt / 72:
            raise OpError(f"There are {t.bars * max(t.series, 1)} bars, too many to write numbers on at this size. Make the picture larger, or turn the numbers off.")
        if c.text_width(sample) + 0.3 * c.pt / 72 > slot:
            fs += ", rotation=90"
            room = round(0.12 + c.text_width(sample) / max(c.height - 1.5 * c.pt / 10, 1), 2)
    margin = f"ax.margins({'x' if horizontal else 'y'}={room if room else 0.18 if t.err else 0.12})"
    if t.err:
        return pre + bar_labels_with_errors(c, t, horizontal, point, fs) + [margin]
    if stacked:
        small = "small = 0.06 * data.sum(axis=1).max()"
        pre += ["totals = data.sum(axis=1)", small] + ([] if not share else [])
        inner = f"{{v / total:.0%}}" if share else f"{pre_}{{v:{spec}}}"
        top = f"{{v / total:.0%}}" if share else f"{pre_}{{v:{spec}}}"
        if c.percent:  # every bar is 100: only the parts get their share
            return ["small = 6", "for part in ax.containers:",
                    f'    ax.bar_label(part, labels=[f"{{abs(v):.0f}}%" if abs(v) >= small else "" for v in part.datavalues], label_type="center"{fs})', margin]
        return pre + [
            "for part in ax.containers:",
            f'    ax.bar_label(part, labels=[f"{inner}" if abs(v) >= small else "" for v in part.datavalues], label_type="center"{fs})',
            f'ax.bar_label(ax.containers[-1], labels=[f"{top}" for v in totals], padding=3{fs})',
            margin,
        ]
    if t.gaps:  # pandas draws an empty month as a bar of height 0: write nothing over it
        return pre + [
            "for part, values in zip(ax.containers, np.atleast_2d(data.to_numpy().T)):",
            f'    ax.bar_label(part, labels=[f"{point}" if v == v else "" for v in values], padding=3{fs})',
            margin,
        ]
    if share:
        return pre + [
            "for part in ax.containers:",
            f'    ax.bar_label(part, labels=[f"{point}" for v in part.datavalues], padding=3{fs})',
            margin,
        ]
    return ["for part in ax.containers:", f'    ax.bar_label(part, fmt="{pre_}{{:{spec}}}", padding=3{fs})', margin]


def bar_labels_with_errors(c: Chart, t: Table, horizontal: bool, point: str, fs: str) -> list[str]:
    """Write each number beyond the end of its error bar, so that the two never overlap."""
    if t.err == "sym":
        ends = "ends = (data + err).where(data >= 0, data - err).fillna(data)"
    else:
        ends = "ends = (data + hi).where(data >= 0, data - lo).fillna(data)"
    if horizontal:
        place = (
            '    ax.annotate(f"%s", (end, bar.get_y() + bar.get_height() / 2), xytext=(4 if v >= 0 else -4, 0), '
            'textcoords="offset points", ha="left" if v >= 0 else "right", va="center"%s)'
        )
        loop = ["for bar, end in zip(ax.patches, ends.to_numpy().ravel(order=\"F\")):", "    v = bar.get_width()"]
    else:
        place = (
            '    ax.annotate(f"%s", (bar.get_x() + bar.get_width() / 2, end), xytext=(0, 4 if v >= 0 else -4), '
            'textcoords="offset points", ha="center", va="bottom" if v >= 0 else "top"%s)'
        )
        loop = ["for bar, end in zip(ax.patches, ends.to_numpy().ravel(order=\"F\")):", "    v = bar.get_height()"]
    skip = ["    if end != end:", "        continue"] if t.gaps else []
    return [ends] + loop + skip + [place % (point, fs)]


def line_labels(c: Chart, t: Table, point: str, fs: str) -> list[str]:
    every = ""
    if c.sized:  # where the numbers would touch, every few-th point gets one
        try:
            sample = f"{label_prefix(c)}{c.magnitude(c.ys):{label_spec(c)}}"
        except (TypeError, ValueError):
            sample = "0" * 6
        step = -(-int((c.text_width(sample) + 0.5 * c.pt / 72) * 1000) // int(1000 * c.plot_width() / max(t.bars, 1)))
        every = f"[::{step}]" if step > 1 else ""
    if t.err:
        up = "err" if t.err == "sym" else "hi"
        return [
            f"ends = (data + {up}).fillna(data)",
            "points = [(x, y) for line in (box.lines[0] for box in ax.containers) for x, y in zip(line.get_xdata(), line.get_ydata())]",
            "for (x, v), end in zip(points, ends.to_numpy().ravel(order=\"F\")):",
            "    if v != v or end != end:  # a blank value gets no number",
            "        continue",
            f'    ax.annotate(f"{point}", (x, end), xytext=(0, 6), textcoords="offset points", ha="center"{fs})',
        ]
    return [
        "for line in ax.get_lines():",
        f"    for x, v in zip(line.get_xdata(){every}, line.get_ydata(){every}):",
        "        if not np.isfinite(v):  # a blank value gets no number",
        "            continue",
        f'        ax.annotate(f"{point}", (x, v), xytext=(0, 6), textcoords="offset points", ha="center"{fs})',
    ]


def moving_average(c: Chart, t: Table, color: str, n: int) -> list[str]:
    window = c.trend_window or 3
    points = c.distinct(c.x) if c.x is not None else len(c.df)
    if window > points:
        raise OpError(f"The moving average needs {window} points, but the chart has {points}. Use a smaller window.")
    text = f"{window}-point average"
    if t.frame:
        smooth = f'data.rolling({window}).mean().add_suffix(" ({text})")'
    else:
        smooth = f'data.rolling({window}).mean().rename(f"{{data.name}} ({text})")'
    return [f'{smooth}.plot.line(ax=ax, color={color}, linestyle="--", linewidth=1.5)']


def pie_sentence(c: Chart, lines: list[str]) -> str | None:
    """The slices as they are drawn: found by running the lines that make `data`. A group whose values are all blank is no slice (it is
    named), a blank category is one ("(blank)"). None when the lines cannot be run here."""
    if not c.agg:
        return None
    try:
        ns = {"pd": pd, "np": np, c.src: c.df}
        exec("\n".join(lines), ns)  # noqa: S102
        data = ns["data"]
    except Exception:
        return None
    x = c.series(c.x)
    rows = x.notna() | (x.isna() & (c.xkind() == "text" and not c.x_by))  # a blank text category is a slice of its own
    if c.agg != "count" or c.ys:
        rows &= pd.concat([c.series(i).notna() for i in c.ys], axis=1).any(axis=1) if c.ys else rows
    word = AGG_WORD.get(c.agg, c.agg.title())
    text = f"{word} of {int(rows.sum()):,} rows in {len(data):,} group{'s' if len(data) != 1 else ''}."
    if c.agg != "count" and c.ys and not c.x_by and c.top is None:
        has = pd.Series(c.series(c.ys[0]).notna().to_numpy(), index=x.to_numpy()).groupby(level=0).any()
        empty = [str(k) for k, v in has.items() if not v and pd.notna(k)]
        if empty:
            text += f" {len(empty):,} group{'s' if len(empty) != 1 else ''} with only blank values {'are' if len(empty) != 1 else 'is'} not drawn: {', '.join(empty[:5])}{' and more' if len(empty) > 5 else ''}."
    return text


def pie(c: Chart, t: Table, color: str) -> list[str]:
    n, other = t.series, t.other
    lines = t.lines
    c.drawn = pie_sentence(c, lines) or c.drawn
    fs = {"textprops": f'{{"fontsize": {c.font_size}}}'} if c.font_size else {}
    names = [str(v) for v in c.xseries().dropna().astype(str).drop_duplicates()][: c.top or MAX_GROUPS + 1]
    found = wrap_width(c, names, 0.22 * c.width, 4) if c.x is not None and c.xkind() == "text" and not c.x_by else None
    if found is not None:
        lines.append(f"data.index = data.index.str.wrap({found[0]})")
    args = ["data", "labels=data.index", f"colors={c.colors(n, other, as_list=True)}"]
    mode = c.p.get("labels")
    if mode is None or (mode is True and c.label_format == "percent"):
        args.append('autopct="%1.0f%%"')
    elif mode:
        spec = label_spec(c)
        lines.append("total = data.sum()")
        args.append(f'autopct=lambda p: f"{label_prefix(c)}{{p * total / 100:{spec}}}\\n({{p:.0f}}%)"')
        args.append("pctdistance=0.7")
    args += ["startangle=90", "counterclock=False", 'wedgeprops={"edgecolor": "white"}']
    args += [f"{k}={v}" for k, v in fs.items()]
    lines.append(f"ax.pie({', '.join(args)})")
    lines += c.title_lines()
    return lines


def wrap_width(c: Chart, names: list[str], room: float, most: int = 3, scale: float = 1.0) -> tuple[int, bool] | None:
    """Characters per line (for pandas' str.wrap) that bring every name within `room` inches in at most `most` lines, and whether that works;
    None when the names fit as they are."""
    if not names or max(c.text_width(n, scale) for n in names) <= room:
        return None
    for width in range(max(len(n) for n in names), 5, -1):
        broken = [textwrap.fill(n, width) for n in names]
        if max(c.text_width(n, scale) for n in broken) <= room and max(n.count("\n") for n in broken) < most:
            return width, True
    return max(8, int(20 * room / max(c.text_width("n" * 20, scale), 1e-6))), False


def wrap_category_names(c: Chart, lines: list[str], horizontal: bool, bars: int) -> None:
    """Long category names (and group names in the legend) are broken into lines before they are drawn, so that no label runs out of the
    picture or squeezes the plot: `data.index = data.index.str.wrap(n)`. The broken names are kept in `c.wrapped` for the tick labels."""
    c.wrapped = c.tilt = c.tick_size = None
    if c.x is not None and c.xkind() == "text" and not c.x_by:
        names = c.xseries().dropna().astype(str).drop_duplicates().tolist()
        if c.top is not None:
            names = names[: c.top]
        if horizontal:
            slot_h = 0.72 * c.height / max(bars * (1 if c.group is None else 1), 1)
            for size in (c.pt, c.pt - 1, c.pt - 2, c.pt - 3):  # as narrow a column of names as the height between the bars allows, smaller text if need be
                allowed = max(int(0.95 * slot_h * 72 / (1.25 * size)), 1)
                for share in (0.3, 0.4, 0.5):
                    found = wrap_width(c, names, share * c.width, allowed, size / c.pt)
                    if found is None or found[1]:
                        break
                else:
                    continue
                if size != c.pt:
                    c.late.append(f'ax.tick_params(axis="y", labelsize={size:g})')
                break
        else:
            slot = c.plot_width() / max(bars, 1)
            found = wrap_width(c, names, 0.92 * slot, max(3, int(0.3 * c.height * 72 / (1.3 * c.pt))))
            if found is not None and not found[1]:  # not even in many lines side by side: they stand upright, in as many lines as fit between the bars,
                for size in (c.pt, c.pt - 1, c.pt - 2, c.pt - 3):  # in a smaller size when they do not fit otherwise
                    allowed = int(0.92 * slot * 72 / (1.25 * size))
                    again = wrap_width(c, names, max(1.1, 0.45 * c.height), allowed, size / c.pt) if allowed else None
                    if again is not None and again[1]:
                        found, c.tilt, c.tick_size = again, 90, size if size != c.pt else None
                        break
                else:
                    found = wrap_width(c, names, max(1.1, 0.3 * c.height), 2)
        if found is not None:
            lines.append(f"data.index = data.index.str.wrap({found[0]})")
            names = [textwrap.fill(n, found[0]) for n in names]
            c.wrapped = names
        if horizontal:
            c.side_room = min(0.5 * c.width, max((c.text_width(n) for n in names), default=0.0)) + 0.4
    if c.group is not None and c.ckind(c.group) == "text":
        groups = [str(v) for v in c.series(c.group).dropna().unique()[:MAX_GROUPS]]
        found = wrap_width(c, groups, 0.28 * c.width, 3)
        if found is not None:
            lines.append(f"data.columns = data.columns.str.wrap({found[0]})")


def horizontal_kind(k: str) -> bool:
    return k == "barh"


def diverging_bars(c: Chart, color: str, percent: bool) -> list[str]:
    """Stacked horizontal bars of a scale of answers: the middle of the scale (the middle answer, or the line between the two middle ones)
    stands on zero, the answers below it go to the left. The colours are the chosen ones, else (for a scale of answers) from orange
    through grey to blue, else from red to blue."""
    chosen = c.palette != PALETTES["default"]  # (also the colours of a scale of answers, see `diverging_colors`)
    colors = color if chosen else "plt.cm.RdYlBu(np.linspace(0.1, 0.9, len(data.columns)))"
    shown = '"{abs(v):.0f}%"' if percent else '"{abs(v):,.0f}"'
    return [
        "half = len(data.columns) // 2",
        "left = data.iloc[:, :half].sum(axis=1) + (data.iloc[:, half].fillna(0) / 2 if len(data.columns) % 2 else 0)",
        "start = -left",
        f"for name, color in zip(data, {colors}):",
        "    vals = data[name].fillna(0)",
        "    ax.barh(data.index, vals, left=start, color=color, height=0.8, label=name)",
        "    start = start + vals",
        'ax.axvline(0, color="0.3", linewidth=0.8)',
        f"ax.xaxis.set_major_formatter(lambda v, pos: f{shown})",
    ]


def tick_labels(c: Chart) -> list[str]:
    """Keep category labels readable: tilt them, and show every few-th one when there are many."""
    shown = c.xseries().dropna()
    if c.xkind() == "date":
        shown = date_names(c, shown)
    shown = shown.astype(str).drop_duplicates()
    if c.top is not None:
        shown = shown.head(c.top)
    if c.wrapped:
        shown = pd.Series(c.wrapped)
    if c.tilt == 90 and c.x_rotation is None:
        c.late += [f'ax.tick_params(axis="x", labelsize={c.tick_size:g})'] if c.tick_size else []
        return rotation_lines(c)
    if c.sized or c.wrapped:
        return fitted_labels(c, shown.tolist())
    n = len(shown)
    long = int(shown.str.len().sum()) > 60
    if not long and c.x_rotation is None:
        return []
    out = []
    if long and n > 25:
        step = -(-n // 20)
        out.append(f"ax.set_xticks(ax.get_xticks()[::{step}], ax.get_xticklabels()[::{step}])")
    return out + rotation_lines(c, auto=long)


def fitted_labels(c: Chart, names: list[str]) -> list[str]:
    """Category labels in a picture of another size: broken into two lines when that makes them fit, tilted when they still do
    not fit side by side, every few-th one when even tilted they would touch."""
    room = c.plot_width()
    gap = 1.0 * c.pt / 72

    def fit(texts: list[str]) -> bool:
        widths = [c.text_width(n) + gap for n in texts]
        slot = room / max(len(texts), 1)
        return not (any((a + b) / 2 > slot for a, b in zip(widths, widths[1:])) or (len(widths) == 1 and widths[0] > room))

    out = []
    if fit(names):
        return rotation_lines(c)
    two = [n.replace(" ", "\n", 1) for n in names]
    if max(c.text_width(n) for n in two) < 0.8 * max(c.text_width(n) for n in names) and c.x_rotation is None:
        out.append('ax.set_xticks(ax.get_xticks(), [t.get_text().replace(" ", "\\n", 1) for t in ax.get_xticklabels()])')
        names = two
        if fit(names):
            return out
    lines = 2 if out else 1  # tilted, a label takes this many text heights across
    step = max(1, -(-len(names) // max(2, int(room / (lines * 1.9 * c.pt / 72)))))
    if step > 1:
        out.append(f"ax.set_xticks(ax.get_xticks()[::{step}], ax.get_xticklabels()[::{step}])")
    return out + rotation_lines(c, auto=True)


# --------------------------------------------------------------------------------------------------
# scatter, hist, box


@kind("scatter")
def scatter(c: Chart) -> list[str]:
    if c.x_time:
        return time_chart(c)
    if c.x is None or not c.ys:
        raise OpError("A scatter chart needs a column for x and a column for y.")
    c.one_value()
    for i in c.ys:
        c.need_numbers(i)
    check_errors(c)
    if c.density:
        if c.panel:
            raise OpError("Density cannot be drawn in panels yet, because each panel would count on its own scale. Turn off the density or the panels.")
        return density(c)
    alpha = c.alpha if c.alpha is not None else (0.5 if c.biggest > 2000 else 0.7)
    style = f"s=10, alpha={alpha:g}" if c.biggest > 2000 else f"alpha={alpha:g}"
    lines: list[str] = []
    if c.biggest > MAX_POINTS:  # every point would take minutes: draw a fixed random sample and say so
        size = f"min(len({c.src}), {MAX_POINTS:_})" if c.panel else f"{MAX_POINTS:_}"
        lines.append(f"points = {c.src}.sample({size}, random_state=0)")
        c.src = "points"
        note = f"random sample of {MAX_POINTS:,} of {c.biggest:,} points" + (" in a panel" if c.panel else "")
        c.caption = f"{c.caption} | {note}" if c.caption else note
        c.sample = {"shown": MAX_POINTS, "of": c.biggest, "offer": "density"}
    xs = c.series(c.x)
    if c.group is None and xs.isna().any() and not pd.api.types.is_numeric_dtype(xs):  # a blank text x cannot be placed on the axis
        lines.append(f"points = {c.src}.dropna(subset=[{c.key(c.x)}])")
        c.src = "points"
    s = c.src
    xkey = c.key(c.x)
    errs = c.errors
    marks = f"fmt=\"o\", markersize=4, capsize=3, alpha={alpha:g}"

    def yerr(frame: str, y: int, k: int = 0) -> str:
        if errs == "percent":
            return f"{frame}[{c.key(y)}].abs() * {c.error_value / 100:g}"
        return f"{frame}[{c.key(c.error_cols[k])}]"

    if c.group is not None:
        by, n, colors = fold_groups(c, c.group, lines)
        lines.append(f"colors = {colors}")
        gaps = c.series(c.x).isna().any() or c.series(c.ys[0]).isna().any()
        rows = f"{s}.dropna(subset=[{xkey}, {c.key(c.ys[0])}])" if gaps else s  # a group without a single point is not drawn
        lines.append(f"for (name, part), color in zip({rows}.groupby({by}), colors):")
        if errs:
            lines.append(f"    ax.errorbar(part[{xkey}], part[{c.key(c.ys[0])}], yerr={yerr('part', c.ys[0])}, label=name, color=color, {marks})")
        else:
            lines.append(f"    ax.scatter(part[{xkey}], part[{c.key(c.ys[0])}], label=name, color=color, {style})")
        count = n
    elif len(c.ys) > 1:
        if errs == "column":
            lines.append(f"for y, err, color in zip({c.keys(c.ys)}, {c.keys(c.error_cols)}, {c.colors(len(c.ys))}):")
            lines.append(f"    ax.errorbar({s}[{xkey}], {s}[y], yerr={s}[err], label=y, color=color, {marks})")
        elif errs:
            lines.append(f"for y, color in zip({c.keys(c.ys)}, {c.colors(len(c.ys))}):")
            lines.append(f"    ax.errorbar({s}[{xkey}], {s}[y], yerr={s}[y].abs() * {c.error_value / 100:g}, label=y, color=color, {marks})")
        else:
            lines.append(f"for y, color in zip({c.keys(c.ys)}, {c.colors(len(c.ys))}):")
            lines.append(f"    ax.scatter({s}[{xkey}], {s}[y], label=y, color=color, {style})")
        count = len(c.ys)
    elif errs:
        lines.append(f"ax.errorbar({c.ref(c.x)}, {c.ref(c.ys[0])}, yerr={yerr(s, c.ys[0])}, color={c.colors(1)}, {marks})")
        count = 1
    else:
        label = f", label={lit(c.name(c.ys[0]))}" if c.y2 else ""
        lines.append(f"ax.scatter({c.ref(c.x)}, {c.ref(c.ys[0])}, color={c.colors(1)}{label}, {style})")
        count = 1
    if c.label_col is not None:
        lines += point_labels(c, s)
    if c.y2:
        lines += scatter_second(c, style, count)
    if c.trend == "linear":
        lines += trend_line(c)
        count += len(c.ys) if c.group is None else 1
    elif c.trend == "moving":
        raise OpError("A moving average can be shown on a line chart. For a scatter chart, use the fitted line.")
    legend = c.legend(count + len(c.y2), c.name(c.group) if c.group is not None else None, force=c.trend == "linear")
    lines += both_axes(legend) if c.y2 else legend
    c.numbers = {"x": nums(c.series(c.x)),
                 "y": np.concatenate([nums(c.series(i)) for i in c.ys])}
    is_date = c.ckind(c.x) == "date"
    lines += c.finish(c.name(c.x), c.name(c.ys[0]) if len(c.ys) == 1 else None, grid="both",
                      ref=c.ref(c.ys[0]), dates=is_date,
                      scalable=("y",) if is_date else ("x", "y"))
    lines += rotation_lines(c)
    return lines


MAX_POINT_LABELS = 50  # more points than this are not labelled one by one: the names would cover each other


def point_labels(c: Chart, s: str) -> list[str]:
    """The value of the `label_col` column written next to each point (of the first y column), for up to MAX_POINT_LABELS points."""
    y = c.ys[0]
    points = int((c.series(c.x).notna() & c.series(y).notna()).sum())
    name = c.name(c.label_col)
    if points > MAX_POINT_LABELS:
        c.more.append(f'The points are not labelled by "{name}": there are {points:,}, and up to {MAX_POINT_LABELS} can be labelled.')
        return []
    c.more.append(f'Each of the {points:,} points is labelled with "{name}"' + (" (the first value column only)." if len(c.ys) > 1 else "."))
    size = f", fontsize={max(c.pt - 2, 6):g}"
    return [f"for name, x, y in zip({s}[{c.key(c.label_col)}].astype(\"string\").fillna(\"\"), {s}[{c.key(c.x)}], {s}[{c.key(y)}]):",
            "    if pd.notna(x) and pd.notna(y):",
            f'        ax.annotate(name, (x, y), xytext=(4, 4), textcoords="offset points"{size})']


def scatter_second(c: Chart, style: str, used: int) -> list[str]:
    """The points of the `y2` columns against a twin axis on the right."""
    s, x = c.src, c.key(c.x)
    color = y2_colors(c, used)
    lines = ["ax2 = ax.twinx()"]
    if len(c.y2) == 1:
        lines.append(f"ax2.scatter({s}[{x}], {c.ref(c.y2[0])}, color={color}, label={lit(c.name(c.y2[0]) + ' (right)')}, {style})")
    else:
        lines += [f"for y, color in zip({c.keys(c.y2)}, {color}):", f'    ax2.scatter({s}[{x}], {s}[y], color=color, label=f"{{y}} (right)", {style})']
    lines += y2_scale(c, np.concatenate([nums(c.series(i)) for i in c.y2]))
    lines.append('ax2.spines["top"].set_visible(False)')
    if y2_name(c):
        lines.append(f"ax2.set_ylabel({lit(y2_label(c))})")
    c.more.append(f"Right axis: {', '.join(c.name(i) for i in c.y2[:5])}{' and more' if len(c.y2) > 5 else ''}.")
    return lines


def density(c: Chart) -> list[str]:
    """Every row counted in hexagons, the colour is the number of points on a log scale: nothing is sampled."""
    if c.group is not None or len(c.ys) != 1 or c.errors:
        raise OpError("Density counts all points together, so it needs one x and one y column, without a split or error bars. Turn density off to split.")
    if c.ckind(c.x) != "number":
        raise OpError(f'"{c.name(c.x)}" does not hold numbers, so the points cannot be counted in hexagons. Choose a number column for x.')
    if "symlog" in (c.scale["x"], c.scale["y"]):
        raise OpError("Density works on a linear or a logarithmic axis, not the symmetric one. Choose one of those, or turn density off.")
    s, x, y = c.src, c.key(c.x), c.key(c.ys[0])
    both = c.series(c.x).notna() & c.series(c.ys[0]).notna()
    for axis, i in (("x", c.x), ("y", c.ys[0])):
        if c.scale[axis] == "log":
            both &= c.series(i) > 0
    points = int(both.sum())
    if not points:
        raise OpError("No row has a number in both columns, so there is nothing to count.")
    size = max(20, min(100, round(7.5 * c.plot_width())))
    args = [f"gridsize={size}", "mincnt=1", "norm=plt.matplotlib.colors.LogNorm()", 'cmap="viridis"']
    args += [f'{a}scale="log"' for a in "xy" if c.scale[a] == "log"]
    lines = [f"hb = ax.hexbin({s}[{x}], {s}[{y}], {', '.join(args)})", *c.colorbar("hb", "points")]
    if c.trend == "linear":
        lines += trend_line(c)
        lines += c.legend(1, force=True)
    elif c.trend == "moving":
        raise OpError("A moving average can be shown on a line chart. For a scatter chart, use the fitted line.")
    c.numbers = {"x": nums(c.series(c.x)), "y": nums(c.series(c.ys[0]))}
    lines += c.finish(c.name(c.x), c.name(c.ys[0]), grid=None, ref=c.ref(c.ys[0]))
    c.drawn = f"Every row: {points:,} points counted in hexagons; the colour is the number of points, on a log scale."
    lines += rotation_lines(c)
    return lines


def trend_line(c: Chart) -> list[str]:
    """A straight line fitted through the points (least squares), with its equation and R2 in the legend. On a log axis the fit is made in
    the logged values and is straight on that axis: a power law (both axes log), an exponential (log y) or a logarithm (log x)."""
    s, xkey = c.src, c.key(c.x)
    c.need_numbers(c.x)
    ys = c.ys[:1] if c.group is not None else c.ys
    lx, ly = c.scale["x"] == "log", c.scale["y"] == "log"
    for y in ys:
        both = c.df.iloc[:, [c.x, y]].dropna()
        if lx:
            both = both[both.iloc[:, 0] > 0]
        if ly:
            both = both[both.iloc[:, 1] > 0]
        if len(both) < 2 or both.iloc[:, 0].nunique() < 2:
            raise OpError("A fitted line needs at least two points with different x values" + (" above 0 on a logarithmic axis." if lx or ly else "."))

    def fit(y: str, x: str, color: str) -> list[str]:
        if x == y:  # a column against itself is taken once: taken twice, fit[x] would be a table
            keep = f"fit = {s}[[{x}]].dropna()"
        elif x in [c.key(i) for i in ys]:  # one round of the loop over the columns is x itself
            keep = f"fit = {s}[list(dict.fromkeys([{x}, {y}]))].dropna()"
        else:
            keep = f"fit = {s}[[{x}, {y}]].dropna()"
        if lx or ly:
            mask = " & ".join(f"(fit[{k}] > 0)" for k, on in ((x, lx), (y, ly)) if on)
            keep = [keep, f"fit = fit[{mask}]"]
        else:
            keep = [keep]
        style = f'color={color}, linestyle="--"'
        if lx and ly:
            body = [
                f"slope, intercept = np.polyfit(np.log(fit[{x}]), np.log(fit[{y}]), 1)",
                f"r2 = np.corrcoef(np.log(fit[{x}]), np.log(fit[{y}]))[0, 1] ** 2",
                MINUS,
                f"xs = np.geomspace(fit[{x}].min(), fit[{x}].max(), 50)",
                f'ax.plot(xs, np.exp(intercept) * xs**slope, {style}, label=f"y = {{np.exp(intercept):.3g}} x^{{slope_text}} (R² of the logged values = {{r2 if r2 < 0.99 else np.floor(r2 * 1000) / 1000:.3g}})")',
            ]
        elif ly:
            body = [
                f"slope, intercept = np.polyfit(fit[{x}], np.log(fit[{y}]), 1)",
                f"r2 = np.corrcoef(fit[{x}], np.log(fit[{y}]))[0, 1] ** 2",
                MINUS,
                f"xs = np.linspace(fit[{x}].min(), fit[{x}].max(), 50)",
                f'ax.plot(xs, np.exp(intercept + slope * xs), {style}, label=f"y = {{np.exp(intercept):.3g}} e^({{slope_text}}x) (R² of the logged values = {{r2 if r2 < 0.99 else np.floor(r2 * 1000) / 1000:.3g}})")',
            ]
        elif lx:
            body = [
                f"slope, intercept = np.polyfit(np.log(fit[{x}]), fit[{y}], 1)",
                f"r2 = np.corrcoef(np.log(fit[{x}]), fit[{y}])[0, 1] ** 2",
                f"xs = np.geomspace(fit[{x}].min(), fit[{x}].max(), 50)",
                'sign = "+" if slope >= 0 else "−"',
                f'ax.plot(xs, intercept + slope * np.log(xs), {style}, label=f"y = {{intercept:.3g}} {{sign}} {{abs(slope):.3g}} ln x (R² of the logged values = {{r2 if r2 < 0.99 else np.floor(r2 * 1000) / 1000:.3g}})")',
            ]
        else:
            body = [
                f"slope, intercept = np.polyfit(fit[{x}], fit[{y}], 1)",
                f"r2 = fit[{x}].corr(fit[{y}]) ** 2",
                MINUS,
                f"xs = np.array([fit[{x}].min(), fit[{x}].max()])",
                'sign = "+" if intercept >= 0 else "−"',
                f'ax.plot(xs, slope * xs + intercept, {style}, label=f"y = {{slope_text}}x {{sign}} {{abs(intercept):.3g}} (R² = {{r2 if r2 < 0.99 else np.floor(r2 * 1000) / 1000:.3g}})")',
            ]
        if c.panel:
            return keep + [f"if len(fit) >= 2 and fit[{x}].nunique() >= 2:", *("    " + ln for ln in body)]
        return keep + body

    if len(ys) == 1:
        return fit(c.key(ys[0]), xkey, lit("gray"))
    first = fit("y", xkey, "color")
    return [f"for y, color in zip({c.keys(ys)}, {c.colors(len(ys))}):"] + ["    " + ln for ln in first]


@kind("hist")
def hist(c: Chart) -> list[str]:
    s = c.src
    check_errors(c)
    ys = c.ys or ([c.x] if c.x is not None and c.ckind(c.x) == "number" else [])
    if not ys:
        raise OpError("Choose a number column to count in a histogram.")
    if c.group is not None and len(ys) > 1:
        c.one_value()
    for i in ys:
        c.need_numbers(i)
    bins = f"bins={c.bins}, " if c.bins else ""
    extra = f", alpha={c.alpha:g}" if c.alpha is not None else ""
    if c.hist_density:
        if c.stacked:
            raise OpError("Stacked bars add the groups up, which does not work with density (every group has its own area of 1). Turn off one of them.")
        if c.labels:
            raise OpError("The numbers on the bars count rows, but with density the bars show shares of the area. Turn off the numbers or the density.")
        extra += ", density=True"
        count_what = "each group" if c.group is not None or len(ys) > 1 else "the whole histogram"
        c.more.append(f"Density: the bars of {count_what} have the total area 1, so groups of different size can be compared; the height is not a number of rows.")
    lines: list[str] = []
    stacked = c.stacked is True
    c.numbers = {"x": np.concatenate([nums(c.series(i)) for i in ys])}
    if c.scale["x"] == "log":  # bins of equal width on the log axis: the bars look even
        if not (c.numbers["x"] > 0).any():
            raise OpError("None of the values is above 0, so a logarithmic scale cannot show them. Try the symmetric log scale (symlog), which handles zero and negative values.")
        every = f"{s}[{c.key(ys[0])}]" if c.group is not None else f"pd.concat([{s}[y] for y in {c.keys(ys)}])" if len(ys) > 1 else c.ref(ys[0])
        lines += [f"values = {every}.dropna()",
                  "lo, hi = values[values > 0].min(), values.max()",
                  "if lo == hi: lo, hi = lo / 2, hi * 2",
                  f"edges = np.geomspace(lo, hi, {(c.bins or 10) + 1})"]
        bins = "bins=edges, "
    if c.group is not None:
        by, n, colors = fold_groups(c, c.group, lines)
        stack = ", stacked=True" if stacked and n > 1 else ""
        lines.append(f"parts = {s}.groupby({by})[{c.key(ys[0])}]")
        lines.append(
            f"ax.hist([part.dropna() for _, part in parts], {bins}label=[name for name, _ in parts], "
            f"color={colors}{stack}{extra})"
        )
        count = n
    elif len(ys) > 1:
        stack = ", stacked=True" if stacked else ""
        lines.append(
            f"ax.hist([{s}[y].dropna() for y in {c.keys(ys)}], {bins}label={lit([c.name(i) for i in ys])}, "
            f"color={c.colors(len(ys))}{stack}{extra})"
        )
        count = len(ys)
    else:
        lines.append(f"ax.hist({c.ref(ys[0])}.dropna(), {bins}color={c.colors(1)}{extra})")
        count = 1
    if c.labels:
        bars = (c.bins or 10) * count
        if bars > MAX_LABELLED:
            raise OpError(f"{bars} bars are too many to write numbers on. Use 20 bins or fewer.")
        fs = f", fontsize={c.font_size - 1}" if c.font_size else ""
        lines += [
            "for part in ax.containers:",
            f'    ax.bar_label(part, labels=[f"{{v:,.0f}}" if v else "" for v in part.datavalues]{fs})',
            "ax.margins(y=0.1)",
        ]
    lines += c.legend(count, c.name(c.group) if c.group is not None else None)
    lines += c.finish(c.name(ys[0]) if len(ys) == 1 else None, "density" if c.hist_density else "count", below=True, counts=not c.hist_density, ref_axis="x",
                      ref=f"np.concatenate([{s}[y].dropna() for y in {c.keys(ys)}])" if len(ys) > 1 else f"{c.ref(ys[0])}")
    lines += rotation_lines(c)
    return lines


def box_sample(c: Chart, group: int | None) -> bool:
    """Does some box have more values than are drawn as points?"""
    cols = [c.ys[0]] if group is not None else c.ys
    if group is not None:
        have = c.series(c.ys[0]).notna()
        return bool((c.series(group)[have].value_counts() > POINTS_PER_GROUP).any())
    return any(int(c.series(i).notna().sum()) > POINTS_PER_GROUP for i in cols)


def box_points(c: Chart, group: int | None, parts: str, order: str | None = None) -> list[str]:
    """Every value over its box, spread sideways by random numbers from a fixed seed (a random sample when a box holds a lot)."""
    sample = box_sample(c, group)
    cap = [f"    values = values.sample(min(len(values), {POINTS_PER_GROUP}), random_state=0)"] if sample else []
    if group is not None and order:
        loop = [f"for i, name in enumerate({order}, start=1):", f"    values = {parts}.get(name, pd.Series(dtype=float))", *cap]
        total = int(c.series(c.ys[0]).notna().sum())
    elif group is not None:
        loop = [f"for i, (name, part) in enumerate({parts}, start=1):", "    values = part.dropna()", *cap]
        total = int(c.series(c.ys[0]).notna().sum())
    else:
        loop = [f"for i, y in enumerate({c.keys(c.ys)}, start=1):", f"    values = {parts}[y].dropna()", *cap]
        total = int(sum(c.series(i).notna().sum() for i in c.ys))
    c.more.append(f"The dots are the {total:,} values in the boxes" + (f": a random sample, at most {POINTS_PER_GROUP:,} for each box." if sample else "."))
    return ["rng = np.random.default_rng(0)", *loop, f"    ax.scatter(i + rng.uniform(-0.15, 0.15, len(values)), values, {DOT})"]


@kind("box")
def box(c: Chart) -> list[str]:
    s = c.src
    check_errors(c)
    if not c.ys:
        raise OpError("Choose the number column to draw as a box plot.")
    c.one_value()
    for i in c.ys:
        c.need_numbers(i)
    group = c.group
    if group is None and c.x is not None and c.ckind(c.x) in ("text", "bool") and len(c.ys) == 1:
        group = c.x
    lines: list[str] = []
    fliers = ""
    if c.points:  # every value is drawn, so the outliers need no marks of their own (unless a sample leaves some out)
        fliers = "" if box_sample(c, group) else "showfliers=False, "
    if group is not None:
        if len(c.ys) > 1:
            raise OpError("A box plot split by group can show one value column. Remove a value column or the group.")
        by, n, colors = fold_groups(c, group, lines)
        xo, go = c.orders(True)
        listed = (go if c.group is not None else xo) if by == c.key(group) else None  # the order of the boxes, when it was chosen or is a scale of answers
        series = c.series(group)
        asis = ", sort=False" if c.ckind(group) == "text" and not isinstance(series.dtype, pd.CategoricalDtype) else ""  # text: as the data comes, like bars
        if c.panel and by == c.key(group):  # every panel has a box for every value: an empty place where a panel has none
            c.prelude.append(f"order = {lit(listed)}" if listed is not None else f"order = {c.whole_src}[{by}].dropna().{'unique()' if asis else 'sort_values().unique()'}")
            lines.append(f"parts = {{name: part.dropna() for name, part in {s}.groupby({by})[{c.key(c.ys[0])}]}}")
            lines.append(f"bp = ax.boxplot([parts.get(name, []) for name in order], tick_labels=order, {fliers}patch_artist=True)")
            if c.points:
                lines += box_points(c, group, "parts", "order")
        elif listed is not None:
            lines.append(f"order = {lit(listed)}")
            lines.append(f"parts = {{name: part.dropna() for name, part in {s}.groupby({by})[{c.key(c.ys[0])}]}}")
            lines.append(f"bp = ax.boxplot([parts[name] for name in order], tick_labels=order, {fliers}patch_artist=True)")
            if c.points:
                lines += box_points(c, group, "parts", "order")
        else:
            lines.append(f"parts = {s}.groupby({by}{asis})[{c.key(c.ys[0])}]")
            lines.append(
                f"bp = ax.boxplot([part.dropna() for _, part in parts], tick_labels=[name for name, _ in parts], {fliers}patch_artist=True)"
            )
            if c.points:
                lines += box_points(c, group, "parts")
        xlabel = c.name(group)
    else:
        lines.append(
            f"bp = ax.boxplot([{s}[y].dropna() for y in {c.keys(c.ys)}], "
            f"tick_labels={'[column]' if c.var else lit([c.name(i) for i in c.ys])}, {fliers}patch_artist=True)"
        )
        if c.points:
            lines += box_points(c, None, s)
        colors = c.colors(len(c.ys), as_list=True)
        xlabel = None
    lines += [
        f'for patch, color in zip(bp["boxes"], {colors}):',
        f'    patch.set(facecolor=color, edgecolor="gray", alpha={c.alpha if c.alpha is not None else 0.8:g})',
        'for key in ("whiskers", "caps", "fliers", "medians"):',
        '    plt.setp(bp[key], color="gray", markeredgecolor="gray")',
        'plt.setp(bp["medians"], linewidth=2)',
    ]
    ref = f"np.concatenate([{s}[y].dropna() for y in {c.keys(c.ys)}])" if len(c.ys) > 1 else c.ref(c.ys[0])
    c.numbers = {"y": np.concatenate([nums(c.series(i)) for i in c.ys])}
    lines += c.finish(xlabel, c.name(c.ys[0]) if len(c.ys) == 1 else None, below=True, ref=ref, scalable=("y",))
    if c.sized and c.x_rotation is None:
        lines += fitted_labels(c, [str(v) for v in c.series(group).dropna().unique()] if group is not None else [c.name(i) for i in c.ys])
    else:
        lines += rotation_lines(c)
    return lines


# --------------------------------------------------------------------------------------------------
# heatmap: correlation of number columns, or the values themselves as a picture


def value_matrix(c: Chart) -> list[str]:
    """Rows down, the chosen columns across, one coloured cell per value. A scale with both signs is centred on 0;
    the colours stop at the 1st and 99th percentile so that a few extreme cells do not wash out the rest."""
    label = c.x
    by_index = False
    if label is None:  # the rows are named by the first text or date column that is not drawn, else by a named index
        if c.p.get("values") is True and c.df.shape[1] > 1 and c.ckind(0) in ("text", "date") and 0 not in c.ys:
            label = 0  # a pivot-like table: the first column names the rows
        label = label if label is not None else next((i for i in range(c.df.shape[1]) if c.ckind(i) == "text" and i not in c.ys), None)
        by_index = label is None and not isinstance(c.df.index, pd.RangeIndex) and c.df.index.is_unique
    ids = c.ys or [i for i in range(c.df.shape[1]) if c.ckind(i) in ("number", "bool") and i != label]
    if not ids:
        raise OpError("A heatmap of values needs number columns. Choose the range of columns as Y.")
    c.matrix_cols = len(ids)
    for i in ids:
        if c.ckind(i) not in ("number", "bool"):
            raise OpError(f'"{c.name(i)}" does not hold numbers, so it cannot be drawn. Choose number columns as Y.')
    arr, c._arr = c._arr, None
    if arr is None or arr.shape[1] != len(ids):
        arr = c.df.iloc[:, ids].to_numpy("float64", na_value=np.nan)
        inf = np.isinf(arr)
        if inf.any():
            c.block_inf = True
            arr = np.where(inf, np.nan, arr)
    if np.isnan(arr).all():
        raise OpError("There are no numbers to draw in these columns.")
    lo, hi = np.nanmin(arr), np.nanmax(arr)
    cells = arr.size
    if cells > MAX_CELLS:
        raise OpError(
            f"This picture would have {cells / 1e6:,.0f} million cells, more than the {MAX_CELLS // 1_000_000} million I can draw. "
            "Choose a narrower range of columns, or filter the sheet to fewer rows."
        )
    seen = arr[:: max(1, arr.shape[0] // 1000), :: max(1, arr.shape[1] // 1000)]  # a sample of the numbers, for the colour scale
    cut = ""
    fixed = c.square and c.scale_color == "linear" and lo >= -1.0001 and hi <= 1.0001  # a correlation table keeps its natural scale, -1 to 1
    if c.scale_color == "linear" and not fixed and np.isfinite(seen).any():
        low, high = np.nanpercentile(seen, [1, 99])
        if lo < low or hi > high:  # the extremes take the colour of the ends: said in the sentence and on the colour bar
            shown_low, shown_high = (-max(abs(low), abs(high)), max(abs(low), abs(high))) if lo < 0 < hi else (low, high)
            c.more.append(f"The colours run from {shown_low:.3g} to {shown_high:.3g} (1st to 99th percentile of the values); "
                          f"values beyond (lowest {lo:.3g}, highest {hi:.3g}) have the end colour.")
            cut = ', extend="both"'
    seen_finite = seen[np.isfinite(seen)]
    if not seen_finite.size:
        seen_finite = arr[np.isfinite(arr)]
    del arr
    code = c.columns_code(ids)
    clean = ".replace([np.inf, -np.inf], np.nan)" if c.block_inf else ""
    # the colours stop at percentiles of a sample (every a-th row and b-th column); the picture itself shows every cell
    a_, b_ = (-(-len(c.df) // 1000), -(-len(ids) // 1000)) if cells > 4_000_000 else (1, 1)
    sample = f".iloc[::{a_}, ::{b_}]" if cells > 4_000_000 else ""
    lines = [f"matrix = {code}{c.floats(ids)}{clean}"]
    if c.scale_color != "linear":
        more, args = color_norm(c, seen_finite, "matrix", (1, 99))
        lines += more + [f'im = ax.imshow(matrix, aspect="auto", {args})']
    elif fixed:
        lines.append('im = ax.imshow(matrix, aspect="auto", cmap="RdBu_r", vmin=-1, vmax=1)')
    else:
        lines.append(f"low, high = np.nanpercentile(matrix{sample}, [1, 99])")
        if lo < 0 < hi:
            lines += ["limit = max(abs(low), abs(high))", 'im = ax.imshow(matrix, aspect="auto", cmap="RdBu_r", vmin=-limit, vmax=limit)']
        else:
            lines.append('im = ax.imshow(matrix, aspect="auto", cmap="viridis", vmin=low, vmax=high)')
    n = len(ids)
    col_w = c.plot_width() / n
    if n > MAX_TICKS:
        lines += thinned(c, "matrix.columns", "matrix.shape[1]")
    else:
        longest = max((c.text_width(str(c.df.columns[i])) for i in ids), default=0)
        if 0.7 * longest > 0.25 * c.height and col_w >= 0.45:  # long names under few columns: broken into lines, upright, instead of a slanted stripe that eats the picture
            chars = max(int(col_w * 72 / (0.62 * c.pt)), 6)
            lines.append(f"ax.set_xticks(range(matrix.shape[1]), matrix.columns.astype(str).str.wrap({chars}))")
        elif 0.7 * longest > 0.25 * c.height:  # no room beside each other: smaller, and as upright as the plot allows
            lines.append('ax.set_xticks(range(matrix.shape[1]), matrix.columns, rotation=90)')
        else:
            lines.append('ax.set_xticks(range(matrix.shape[1]), matrix.columns, rotation=45, ha="right")')
    names = f"{c.src}.index" if by_index else c.ref(label) if label is not None else None
    if names is not None and len(c.df) <= MAX_ROW_NAMES:  # a small table: every row is named
        lines.append(f"ax.set_yticks(range(len(matrix)), {names}.astype(str))")
        ylabel = c.name(label) if label is not None else (str(c.df.index.name) if c.df.index.name is not None else "row")
    elif names is not None:
        pick = f"{names}[rows]" if by_index else f"{names}.iloc[rows]"
        lines += [f"rows = np.linspace(0, len(matrix) - 1, {MAX_TICKS}).astype(int)", f"ax.set_yticks(rows, {pick}.astype(str))"]
        ylabel = c.name(label) if label is not None else (str(c.df.index.name) if c.df.index.name is not None else "row")
    else:
        ylabel = "row"
        lines.append('ax.yaxis.set_major_locator(plt.MaxNLocator(integer=True))  # whole row numbers')
    if cells <= MAX_WRITTEN:  # few cells: each one has its number written in it, dark or light as the cell is
        size = ", fontsize=7" if n > 8 or len(c.df) > 12 else ""
        cell_h = max(c.height - 1.3, 0.3) / max(len(c.df), 1)  # inches of a row, about
        fit = min(cell_h * 72 / 1.5, col_w * 72 / 3.6 if n <= MAX_TICKS else 99, 10)
        if fit < 7:  # a small picture: the numbers have the size of their cell, none when that is unreadable
            size = f", fontsize={fit:.0f}"
        written = fit >= 4
        lines += (["for (i, j), v in np.ndenumerate(matrix.to_numpy()):",
                  "    if v == v:",
                  "        r, g, b = np.asarray(im.cmap(im.norm(v))).reshape(-1)[:3]",
                  f'        ax.text(j, i, f"{{v:,.3g}}", ha="center", va="center", color="white" if 0.299 * r + 0.587 * g + 0.114 * b < 0.5 else "black"{size})'] if written else [])
        if not written:
            c.more.append("The numbers are not written in the cells: they would be too small to read.")
    lines += [*c.colorbar("im", None, cut), f"ax.set(xlabel={lit('column')}, ylabel={lit(ylabel)})"]
    lines += c.title_lines()
    return lines


@kind("heatmap")
def heatmap(c: Chart) -> list[str]:
    if c.xr is not None:
        return axis_profile(c)
    check_errors(c)
    if c.matrix:
        return value_matrix(c)
    if c.ys:
        if len(c.ys) < 2:
            raise OpError("A heatmap compares columns: choose at least two number columns, or none to use all of them.")
        for i in c.ys:
            if c.ckind(i) not in ("number", "bool"):
                raise OpError(f'"{c.name(i)}" does not hold numbers, so it cannot be correlated.')
        n = len(c.ys)
        corr = f"{c.src}[{c.keys(c.ys)}].corr()"
    else:
        cols = [i for i in range(c.df.shape[1]) if c.ckind(i) in ("number", "bool")]
        if len(cols) < 2:
            raise OpError("A heatmap needs at least two number columns.")
        if len({c.df.columns[i] for i in cols}) < len(cols):
            raise OpError("Two number columns have the same name. Rename one of them first.")
        n = len(cols)
        corr = f"{c.src}.corr(numeric_only=True)"
    if n > 30:
        raise OpError(f"A heatmap of {n} columns is too crowded to read. Choose up to 30 columns as Y.")
    lines = [
        f"corr = {corr}",
        f'im = ax.imshow(corr, {"aspect=" + chr(34) + "auto" + chr(34) + ", " if c.sized else ""}cmap="RdBu_r", vmin=-1, vmax=1)',
        'ax.set_xticks(range(len(corr)), corr.columns, rotation=45, ha="right")',
        "ax.set_yticks(range(len(corr)), corr.columns)",
    ]
    if c.sized:  # all the names, as large as they go: broken into two lines, then smaller (down to 6 points); every second one only when even that is too crowded
        names = [str(v) for v in c.df.columns[c.ys or [i for i in range(c.df.shape[1]) if c.ckind(i) in ("number", "bool")]]]
        wrapped = [textwrap.fill(v, 12) for v in names]
        sizes = range(int(c.pt), 4, -1)
        tries = [(c.pt, False, 45)] + [(size, w, 45) for size in sizes if size > 5 for w in (True, False)] + [(size, w, 90) for size in sizes for w in (False, True)]
        for size, wrap, turn in tries:  # (upright names need only a line's height of room for each column)
            scale = size / c.pt
            wide = max(c.text_width(v, scale) for v in (wrapped if wrap else names))
            room_w = max(c.plot_width() - wide - 0.75, 0.5)
            room_h = max(c.height - 0.75 - (0.7 if turn == 45 else 1.0) * max(c.text_width(v, scale) for v in names), 0.5)
            sx, sy = (max(1, -(-int(k * size / 72 * 100) // int(100 * room / n))) for k, room in ((1.5 if turn == 45 else 1.15, room_w), (2.2 if wrap and any(a != b for a, b in zip(names, wrapped)) else 1.1, room_h)))
            if sx == sy == 1:
                break
        if turn == 90:
            lines[2] = 'ax.set_xticks(range(len(corr)), corr.columns, rotation=90)'
        if wrap and any(a != b for a, b in zip(names, wrapped)):
            lines[3] = f"ax.set_yticks(range(len(corr)), corr.columns.astype(str).str.wrap(12))"
        if size != c.pt:
            c.late.append(f"ax.tick_params(labelsize={size})")
        if sx > 1 or sy > 1:
            lines[2:4] = [f'ax.set_xticks(range(0, len(corr), {sx}), corr.columns[::{sx}], rotation=45, ha="right")' if turn == 45 else f"ax.set_xticks(range(0, len(corr), {sx}), corr.columns[::{sx}], rotation=90)",
                          f"ax.set_yticks(range(0, len(corr), {sy}), corr.columns[::{sy}])"]
            said = [f"every {ordinal(n)} {w}" for n, w in ((sx, "column"), (sy, "row")) if n > 1]
            c.more.append(f"Only {' and '.join(said)} is named: the names do not all fit at this size.")
    size = "" if n <= 8 else ", fontsize=7"
    numbers = n <= 15
    if c.sized:  # the numbers take the largest size that fits a cell, none when that is too small to read
        fit = min(room_w / n / 1.15 / (c.text_width("-0.00") / c.pt), room_h / n * 72 / 1.4)
        size = f", fontsize={c.font_size}" if fit >= c.pt else f", fontsize={fit:.1f}"
        numbers = n <= 15 and fit >= 4
        if not numbers and n <= 15:
            c.more.append("The numbers are not written in the cells: they would be too small to read.")
    if numbers:
        lines += [
            "for (i, j), r in np.ndenumerate(corr.values):",
            f'    ax.text(j, i, f"{{r:.2f}}", ha="center", va="center", color="white" if abs(r) > 0.6 else "black"{size})',
        ]
    lines += c.colorbar("im")
    lines += c.title_lines()
    return lines
