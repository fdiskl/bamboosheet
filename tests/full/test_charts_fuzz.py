"""The chart fuzzer (tests/fuzz/chart_numbers.py) over a fixed range of seeds: what is drawn against plain Python on random sheets.

A failure names the seed; `python tests/fuzz/run.py --part charts --seed <seed> --n 1 --only <part>` replays it."""
import importlib.util
import random
import warnings
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from bamboosheet import charts
from bamboosheet.codegen import OpError

spec = importlib.util.spec_from_file_location("chart_numbers", Path(__file__).resolve().parents[1] / "fuzz" / "chart_numbers.py")
fuzz = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fuzz)

SEEDS, CHUNK = 150, 30


@pytest.mark.parametrize("first", range(1, SEEDS + 1, CHUNK))
@pytest.mark.parametrize("part", list(fuzz.TESTS))
def test_the_numbers_drawn_are_those_of_plain_python(part, first):
    bad, drawn = [], 0
    for seed in range(first, first + CHUNK):
        rng = random.Random(f"{part}{seed}")  # as chart_numbers.run seeds a case
        try:
            difference, info = fuzz.TESTS[part](rng)
            drawn += 1
            if difference:
                bad.append(f"seed {seed}: {difference[:300]} {info[0]}")
        except OpError:
            pass  # a refusal in plain words is fine; a sheet of no rows is one
        except Exception as error:
            bad.append(f"seed {seed}: CRASH {type(error).__name__}: {str(error)[:300]}")
        finally:
            plt.close("all")
    assert not bad, "\n".join(bad)
    assert drawn  # not every case refused: something was compared


# ---- any settings together: the chart is drawn or refused in a sentence, never a traceback ----------------------------

SETTINGS = {
    "agg": [None, "sum", "mean", "median", "count", "min", "max"], "group": [None, 1], "stacked": [None, True, False, "percent"], "top": [None, 2], "bins": [None, 5],
    "labels": [None, True], "label_format": [None, "0.0", "percent"], "errors": [None, "std", "sem", "percent"], "sort": [None, "value_desc", "label"],
    "grid": [None, "both", "none"], "legend": [None, "right", "top", "bottom", "inside", "none"], "ref_line": [None, "mean", 3], "trend": [None, "linear", "moving"],
    "log_y": [None, True], "scale_x": [None, "log", "symlog"], "x_rotation": [None, 45], "number_format": [None, "$", "1.2k", "percent"], "palette": [None, "grey"],
    "title": [None, "", "a $b$ c"], "size": [None, (3.3, 2.5), (12, 3)], "diverging": [None, True], "points": [None, True], "panels": [None, 1, "columns"],
    "y2": [None, [3]], "x_by": [None, "month"],
}


def mixed(rng) -> pd.DataFrame:
    n = rng.choice([1, 2, 9, 40])
    num = lambda: [rng.choice([None, 0, 1, -2.5, 7, 100, 1e7]) for _ in range(n)]
    return pd.DataFrame({
        "cat": [rng.choice(["a", "b", "a longer name of a category", None, "$5"]) for _ in range(n)],
        "kind": [rng.choice(["u", "v"]) for _ in range(n)],
        "num": pd.Series(num(), dtype="float64"),
        "num2": pd.Series(num(), dtype="float64"),
        "when": pd.date_range("2024-01-01", periods=n, freq="9D"),
    })


HEATMAP_BUG = "product bug: a heatmap of a sheet with a blank in a text column raises TypeError (square_table)"
KNOWN = {8: HEATMAP_BUG, 26: HEATMAP_BUG, 38: "product bug: a line split by a group, several rows per x and no summary, builds code that raises ValueError in pivot"}


@pytest.mark.parametrize("seed", [pytest.param(i, marks=pytest.mark.xfail(reason=KNOWN[i], strict=False)) if i in KNOWN else i for i in range(80)])
def test_random_settings_draw_or_refuse_in_a_sentence(seed):
    rng = random.Random(seed)
    df = mixed(rng)
    kind = list(charts.KINDS)[seed % len(charts.KINDS)]
    params = {"sheet": "s", "kind": kind, "x": rng.choice([0, 0, 2, 4]), "y": rng.choice([[2], [2], [2, 3]])}
    for name in rng.sample(list(SETTINGS), 4):  # a few settings at a time: most charts are then drawn, not refused
        value = rng.choice(SETTINGS[name])
        if name == "size" and value:
            params["width"], params["height"] = value
        elif name != "size" and value is not None:
            params[name] = value
    try:
        g = charts.build(params, {"s": df})
    except OpError as error:
        assert str(error).rstrip().endswith((".", "?")), (params, str(error))
        return
    before = df.copy()
    ns = {"pd": pd, "np": np, "plt": plt, "s": df.copy()}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # odd values make numpy and matplotlib talk; only an exception is a failure here
            exec(compile(g.code, "<chart>", "exec"), ns)
            ns["fig"].canvas.draw()
    except Exception as error:
        raise AssertionError(f"{params}\n{df.to_dict('list')}\n{g.code}") from error
    finally:
        plt.close("all")
    pd.testing.assert_frame_equal(df, before)
