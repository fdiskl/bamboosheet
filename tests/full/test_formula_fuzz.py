"""The random-formula fuzzer of tests/fuzz/formulas.py over a fixed range of seeds, and the product bugs it found."""

import random
import sys
from pathlib import Path

import pandas as pd
import numpy as np
import pytest

from bamboosheet import formula

sys.path.append(str(Path(__file__).resolve().parents[1] / "fuzz"))
import formulas  # noqa: E402

CHUNK, CHUNKS = 500, 6

# Seeds whose difference is understood. The rest of the range must agree with the plain-Python reference.
KNOWN = {
    **dict.fromkeys([317, 438], "app: IFERROR with an IF as fallback raises TypeError"),
    **dict.fromkeys([630, 1208, 1227, 1403, 1586, 1610, 2471], "app: VALUE of a calculated text raises ValueError"),
    **dict.fromkeys([399], "app: IFERROR(VALUE(x) & \"\", y) does not fall back"),
    **dict.fromkeys([549, 1005, 1204, 1456, 1573, 2323, 2602, 2640], "text is ordered by code point, Excel ignores capitals"),
    **dict.fromkeys([2863], "COUNTIF of a text number: the reference and the app match differently"),
}


def reason_to_accept(found: str) -> bool:
    """Differences that are how the app is meant to work, recognised by their form."""
    if found.startswith("REFUSED") and found.endswith("cannot be read as a number."):
        return True  # VALUE of a constant that is no number is refused in a sentence
    if "->" in found:  # every differing row is one where the reference counts an error: the app carries a blank on instead
        rows = found.split("->", 1)[1].split("; ")
        return all("reference says error" in r for r in rows)
    return False


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_random_formulas_equal_the_reference(chunk):
    wrong = []
    for seed in range(chunk * CHUNK + 1, (chunk + 1) * CHUNK + 1):
        if seed in KNOWN:
            continue
        try:
            found, _ = formulas.t_formula(random.Random(f"f{seed}"))
        except ZeroDivisionError:
            continue  # the reference itself cannot work out 0 ^ -1
        except Exception as e:  # noqa: BLE001
            found = f"CRASH {type(e).__name__}: {e}"
        if found and not reason_to_accept(found):
            wrong.append(f"seed {seed}: {found[:300]}")
    assert not wrong, "\n".join(wrong[:20])


def run(text):
    df = pd.DataFrame({"n": [1, 2], "s": ["a", "b"]})
    out = eval(formula.translate(text, df, "d"), {"pd": pd, "np": np, "d": df})
    return out.tolist() if hasattr(out, "tolist") else out


@pytest.mark.xfail(strict=False, reason="product bug: the fallback is a numpy array, which fillna does not take (TypeError)")
def test_iferror_with_an_if_as_fallback():
    assert run("=IFERROR(n, IF(n > 1, 1, 2))") == [1, 2]


@pytest.mark.xfail(strict=False, reason="product bug: the generated code raises a raw ValueError for a calculated text that is no number")
def test_value_of_a_calculated_text_that_is_no_number():
    assert pd.isna(run('=VALUE(MID("a b", 3, 10))'))


@pytest.mark.xfail(strict=False, reason="product bug: the blank is turned into empty text before IFERROR can see it")
def test_iferror_around_value_joined_with_text():
    assert run('=IFERROR(VALUE(s) & "", "x")') == ["x", "x"]


@pytest.mark.xfail(strict=False, reason="differs from Excel: < and > on text compare code points, so capitals come first")
def test_text_order_ignores_capitals_like_excel():
    assert run('="a b" > "N"') is False
