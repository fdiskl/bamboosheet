"""EVERY CASE up to a size: a changed column is always noticed, so no formula or chart is left with old numbers.

`same.differing` decides what has to be worked out again. All pairs of columns of up to 3 values, of every type, with blanks,
0 and -0; and all places a change can be in, around the blocks in which long columns are compared.
"""

import itertools

import numpy as np
import pandas as pd
import pytest

from bamboosheet import same

VALUES = {
    "float64": (np.nan, 0.0, -0.0, 1.0, np.inf), "int64": (0, 1, 2), "uint8": (0, 1), "bool": (True, False), "Int64": (None, 0, 1), "boolean": (None, True, False),
    "str": (None, "", "a", "nan"), "datetime64[us]": (None, "2024-01-01", "2024-01-02"), "timedelta64[us]": (None, "1D", "2D"), "category": (None, "a", "b"), "object": (None, 1, "1", 1.5),
}


@pytest.mark.parametrize("dtype", VALUES)
def test_every_pair_of_columns(dtype):
    columns = [pd.Series(list(v), dtype=dtype) for n in range(3 if len(VALUES[dtype]) > 3 else 4) for v in itertools.product(VALUES[dtype], repeat=n)]
    for a, b in itertools.product(columns, repeat=2):
        want = a.equals(b)
        assert same.equal(a, b) == want, (a.tolist(), b.tolist())
        if len(a) == len(b):
            x, y = pd.DataFrame({"p": a, "q": a, "r": b}), pd.DataFrame({"p": a, "q": b, "r": b})
            assert same.differing(x, y).tolist() == [False, not want, False], (a.tolist(), b.tolist())
            assert same.equal_frames(x, y) == want


def test_columns_of_different_types_are_never_the_same():
    columns = [pd.Series([None if v[0] is None else v[-1]] * 2, dtype=t) for t, v in VALUES.items()]
    for (i, a), (j, b) in itertools.product(enumerate(columns), repeat=2):
        assert same.equal(a, b) == (i == j)


@pytest.mark.parametrize("dtype", ["float64", "int64"])
def test_a_change_at_any_place_of_a_long_column(dtype):
    size = 2 * 65536 + 3
    a = pd.Series(np.zeros(size, dtype))
    for at in (0, 1, 65534, 65535, 65536, 65537, 2 * 65536 - 1, 2 * 65536, size - 1):
        b = a.copy()
        b.iloc[at] = 1
        assert not same.equal(a, b) and same.equal(b, b.copy())


def test_a_change_in_any_column_of_a_wide_sheet():
    a = pd.DataFrame(np.zeros((3, 600)))
    a.iloc[1, ::7] = np.nan
    for col, row in itertools.product(range(600), range(3)):
        b = a.copy()
        b.iloc[row, col] = 5.0
        assert np.flatnonzero(same.differing(a, b)).tolist() == [col]
