"""EVERY CASE up to a size: typing or pasting into cells changes those cells to what was typed, and no other cell.

Every type of column with ordinary and extreme contents, and every sort of text typed into each of its rows, alone and in pairs. The
type of the column may change; what the other cells say may not, to the last digit. The cell typed into may hold the nearest decimal number
there is (Excel does the same with more than 15 digits).
"""

import itertools
import re

import numpy as np
import pandas as pd
import pytest

from bamboosheet.codegen import OpError

from small import run

COLUMNS = {
    "int64": [[1, 2, 3], [2**53 + 1, 0, -(2**63)]], "int8": [[1, -128, 127]], "uint8": [[0, 255, 3]], "uint64": [[2**64 - 1, 0, 3]],
    "float64": [[1.5, None, -0.25], [None, None, None], [1.0, 1e300, 2.0]], "float32": [[1.5, None, 2.0]],
    "Int64": [[1, None, 2**53 + 1]], "Float64": [[1.5, None, 2.0]], "bool": [[True, False, True]], "boolean": [[True, None, False]],
    "str": [["a", None, "007"], ["1", "2", "3"], [None, None, None]], "object": [["a", 1, None], ["x", True, 2.5], ["1200", "7", None], [None, None, None]],
    "category": [["a", "b", None]], "datetime64[us]": [["2024-02-29", None, "2024-01-01 12:30"]], "timedelta64[us]": [["1h", None, "2h"]],
}
TYPED = ["", "5", "-3", "1.5", "300", "1e3", "007", "12%", "1,200", "abc", " a ", "true", "2024-03-01", "9007199254740993", "9223372036854775808", "12345678901234567890", "NA", "=1", "'5", "3h"]
NUMBERS = {"5": 5, "-3": -3, "1.5": 1.5, "300": 300, "1e3": 1000, "007": 7, "12%": 0.12, "1,200": 1200, "9007199254740993": 9007199254740993,
           "9223372036854775808": 9223372036854775808, "12345678901234567890": 12345678901234567890}


def column(dtype, values):
    return pd.Series(values).astype(dtype) if dtype[0] in "dt" else pd.Series(values, dtype=dtype)


def alike(a, b):
    """The same content: a blank is a blank, 1 is 1.0, but True is not 1 and no digit may differ."""
    if pd.isna(a) or pd.isna(b):
        return bool(pd.isna(a) and pd.isna(b))
    number = (int, float, np.number)
    truth = (bool, np.bool_)
    if isinstance(a, truth) != isinstance(b, truth) or isinstance(a, str) != isinstance(b, str):
        return False
    if isinstance(a, number) and isinstance(b, number):
        a, b = (x.item() if isinstance(x, np.generic) else x for x in (a, b))
    return bool(a == b)  # Python compares whole numbers and decimals exactly


def says(text, dtype, before):
    """What may stand in the cell after `text` was typed into it."""
    held = [v for v in before if not pd.isna(v)]
    words = dtype == "str" or dtype == "category" or dtype == "object" and held and all(isinstance(v, str) and re.fullmatch("[0-9]+", v) for v in held)
    if text == "":
        return [None]
    if words:
        return [text]
    if text == "007" and dtype == "object":
        return [text]  # a column of mixed things keeps a code
    if text in NUMBERS:
        n = NUMBERS[text]
        plain = [text] if n >= 2**53 or dtype[0] in "dt" else []
        # a column of decimals holds the nearest one there is, as in Excel; that is said of the cell typed into, never of the others
        return [n, *plain, float(n), float(np.float32(n))] if dtype.lower().startswith("float") else [n, *plain, float(n)]
    if text == "2024-03-01":
        return [pd.Timestamp(text), text]
    if text == "3h":
        return [pd.Timedelta(text), text]
    if text == "'5":
        return ["5", text]
    return [True, text] if text == "true" else [text]


CASES = [(dtype, values) for dtype, all_values in COLUMNS.items() for values in all_values]


@pytest.mark.parametrize("dtype, values", CASES, ids=[f"{d}-{i}" for i, (d, _) in enumerate(CASES)])
def test_only_the_cells_typed_into_change(dtype, values):
    wrong, done = [], 0
    before = column(dtype, values)
    t = pd.DataFrame({"a": [1, 2, 3], "v": before})
    for typed in [(x,) for x in TYPED] + list(itertools.product(TYPED, repeat=2)):
        for row in range(3 - len(typed) + 1):
            try:
                got = run("set_cells", {"row": row, "col": 1, "values": [[x] for x in typed]}, t=t)
            except OpError:
                continue
            except Exception as e:
                wrong.append((typed, row, f"CRASH {type(e).__name__}: {e}"[:150]))
                continue
            done += 1
            for i in range(3):
                new = got["v"].iloc[i]
                k = i - row
                if not (any(alike(new, w) for w in says(typed[k], dtype, values)) if 0 <= k < len(typed) else alike(new, before.iloc[i])):
                    wrong.append((typed, row, i, before.iloc[i], new, str(got["v"].dtype)))
            if list(got["a"]) != [1, 2, 3]:
                wrong.append((typed, row, "the other column"))
    assert not wrong, (len(wrong), wrong[:14])
    assert done > 500
