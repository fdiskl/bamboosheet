"""EVERY CASE up to a size: filling blanks changes the blanks only, replacing changes the cells that hold the value only.

Every type of column of test_typing_into_cells.py and every text there, plus fills worked out from the column itself. What the cells
that are not meant say may not change, to the last digit.
"""

import statistics

import pandas as pd
import pytest

from bamboosheet.codegen import OpError

from small import run
from test_typing_into_cells import CASES, NUMBERS, TYPED, alike, column

CASES = [*CASES, ("Int64", [3, None, 2**53 + 1, 2]), ("object", [1, True, None]), ("object", [0, False, "1"])]
IDS = [f"{d}-{i}" for i, (d, _) in enumerate(CASES)]


def readings(text):
    """What a text can say in a column; which one depends on the column."""
    out = [text]
    if text in NUMBERS:
        out += [NUMBERS[text], float(NUMBERS[text]), float(pd.Series([NUMBERS[text]], dtype="float32")[0])]
    if text == "true":
        out.append(True)
    if text == "1":
        out.append(1)  # not TRUE, though Python and pandas take them for equal
    if text == "2024-03-01":
        out.append(pd.Timestamp(text))
    if text in ("3h", "1h"):
        out.append(pd.Timedelta(text))
    return out


def attempt(op, params, t, wrong):
    try:
        return run(op, params, t=t)["v"]
    except OpError:
        return None
    except Exception as e:
        wrong.append((op, params, f"CRASH {type(e).__name__}: {e}"[:150]))
        return None


@pytest.mark.parametrize("dtype, values", CASES, ids=IDS)
def test_filling_with_a_value(dtype, values):
    wrong, before = [], column(dtype, values)
    for text in TYPED:
        got = attempt("fill_missing", {"cols": [0], "method": "value", "value": text}, pd.DataFrame({"v": before}), wrong)
        for old, new in zip(before, got if got is not None else []):
            if not (any(alike(new, w) for w in readings(text)) if pd.isna(old) else alike(old, new)):
                wrong.append((text, old, new, str(got.dtype)))
    assert not wrong, (len(wrong), wrong[:12])


@pytest.mark.parametrize("method", ["mean", "median", "mode", "ffill", "bfill"])
def test_filling_from_the_column(method):
    wrong, done = [], 0
    for dtype, values in CASES:
        before = column(dtype, values)
        got = attempt("fill_missing", {"cols": [0], "method": method}, pd.DataFrame({"v": before}), wrong)
        if got is None:
            continue
        done += 1
        held = [v for v in before if not pd.isna(v)]
        for i, (old, new) in enumerate(zip(before, got)):
            if not pd.isna(old):
                fine = alike(old, new)
            elif method in ("mean", "median"):
                fine = new == pytest.approx(float(getattr(statistics, method)([int(v) if dtype[0] in "iIuU" else float(v) for v in held])))
            elif method == "mode":
                fine = any(alike(new, v) for v in held)  # every value stands there once
            else:
                near = [v for v in (before[:i][::-1] if method == "ffill" else before[i + 1:]) if not pd.isna(v)]
                fine = alike(new, near[0]) if near else pd.isna(new)
            if not fine:
                wrong.append((dtype, values, i, old, new))
    assert not wrong, (len(wrong), wrong[:12])
    assert done > 3


@pytest.mark.parametrize("dtype, values", CASES, ids=IDS)
def test_replacing_whole_cells(dtype, values):
    """A cell is changed when it says what is looked for: the same text in a column of text, the same number in one of numbers."""
    wrong, before = [], column(dtype, values)
    finds = ["1", "0", "false", "3", "1.5", "a", "true", "1h", "2024-02-29", "9007199254740993", "18446744073709551615", "007", "1200"]
    says = {"3": 3, "0": 0, "false": False, "1200": 1200, "18446744073709551615": 2**64 - 1, "2024-02-29": pd.Timestamp("2024-02-29")}
    for find in finds:
        looked = [*readings(find), *([says[find]] if find in says else [])]
        for text in TYPED:
            got = attempt("replace", {"cols": [0], "find": find, "replace": text, "whole_cell": True}, pd.DataFrame({"v": before}), wrong)
            for old, new in zip(before, got if got is not None else []):
                meant = not pd.isna(old) and any(alike(old, w) for w in looked)
                blank = text == "" and pd.isna(new)
                if not (alike(old, new) or meant and (blank or any(alike(new, w) for w in readings(text)))):
                    wrong.append((find, text, old, new, str(got.dtype)))
                elif meant and not isinstance(old, bool) and not blank and alike(old, new) and not any(alike(new, w) for w in readings(text)):
                    wrong.append((find, text, old, "NOT REPLACED", str(got.dtype)))
    assert not wrong, (len(wrong), wrong[:12])


def test_replacing_a_part_of_a_text():
    """The text looked for is only text: no sign in it means anything else."""
    cells = ["a.b", "a*b", "", None, "aab", "$1", "\\1", "(a)", "A.B", "\n"]
    for dtype in ("str", "object"):
        t = pd.DataFrame({"v": pd.Series(cells, dtype=dtype)})
        for find in ["a", ".", "*", "a.", "$", "\\", "(", "aa", "\\1", "\n", "^", "a|b"]:
            for text in ["", "x", "\\1", "$1", "\\g<0>", "aa"]:
                got = run("replace", {"cols": [0], "find": find, "replace": text}, t=t)["v"]
                assert [None if pd.isna(v) else v for v in got] == [None if c is None else c.replace(find, text) for c in cells], (find, text)
