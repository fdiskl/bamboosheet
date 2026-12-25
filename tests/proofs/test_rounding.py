"""EVERY CASE: every amount with three decimals up to 1,000 (up and down) is rounded as Excel and people do it, half away from zero.

Computers cannot store most decimals exactly (1.005 is a little less than 1.005), which is where rounding goes wrong. The
expected answers are worked out in whole thousandths, where nothing is lost.
"""

import numpy as np
import pandas as pd
import pytest

from bamboosheet import formula

THOUSANDTHS = np.arange(-1_000_000, 1_000_001)
T = pd.DataFrame({"x": THOUSANDTHS / 1000})


def calc(text, df=T):
    return eval(formula.translate(text, df, "t"), {"pd": pd, "np": np, "t": df})


def rounded(how, digits):
    """x in whole units of the last digit kept."""
    unit = 10 ** (3 - digits)
    size = np.abs(THOUSANDTHS)
    up = {"ROUND": (size + unit // 2) // unit, "ROUNDUP": (size + unit - 1) // unit, "ROUNDDOWN": size // unit}[how]
    return np.sign(THOUSANDTHS) * up


@pytest.mark.parametrize("how", ["ROUND", "ROUNDUP", "ROUNDDOWN"])
@pytest.mark.parametrize("digits", [-2, -1, 0, 1, 2])
def test_every_amount(how, digits):
    whole = rounded(how, digits)
    want = whole / 10**digits if digits >= 0 else whole * 10.0**-digits
    got = calc(f"={how}(x, {digits})").to_numpy(float)
    wrong = np.flatnonzero(got != want)
    assert not wrong.size, [(T["x"][i], got[i], want[i]) for i in wrong[:5]]


@pytest.mark.parametrize("digits", [0, 2])
def test_every_amount_as_text(digits):
    """A small negative amount is written -0.00, as Excel does."""
    part = slice(900_000, 1_100_001)  # -100 to 100
    whole = rounded("ROUND", digits)[part]
    got = calc('=TEXT(x, "' + {0: "0", 2: "0.00"}[digits] + '")', T.iloc[part])
    want = [("-" if x < 0 else "") + (f"{abs(n) // 100}.{abs(n) % 100:02d}" if digits else str(abs(n))) for x, n in zip(THOUSANDTHS[part], whole.tolist())]
    wrong = [(x, g, w) for x, g, w in zip(T["x"].iloc[part], got, want) if g != w]
    assert not wrong, wrong[:5]
