"""Sampling rows and splitting a column on random sheets. The other operations are in tests/proofs."""

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal, assert_series_equal

from tests.test_ops import result

SEEDS = range(8)


def sheet(seed, rows=None):
    """Numbers with blanks and ties, text with blanks, and sometimes an index that is not the default."""
    r = np.random.default_rng(seed)
    n = rows if rows is not None else int(r.integers(1, 40))
    df = pd.DataFrame(
        {
            "k": r.integers(0, 4, n),
            "x": np.where(r.random(n) < 0.2, np.nan, r.integers(-9, 9, n) / 2),
            "s": pd.Series(r.choice(np.array(["a", "b", "c d", None], dtype=object), n), dtype="str"),
            "y": r.normal(size=n),
        }
    )
    if seed % 2:
        df.index = r.permutation(n) + 100
    return df


@pytest.mark.parametrize("seed", SEEDS)
def test_sample_rows_and_split_column(seed):
    df = sheet(seed, rows=25)
    got = result("sample_rows", "d", {"n": 7, "seed": seed}, d=df)
    assert len(got) == 7 and got.index.is_unique and df.index.get_indexer(got.index).tolist() == sorted(df.index.get_indexer(got.index))
    assert_frame_equal(got, df.loc[got.index])
    assert_frame_equal(result("sample_rows", "d", {"n": 7, "seed": seed}, d=df), got)
    if df["s"].str.contains(" ", na=False).any():
        out = result("split_column", "d", {"col": 2, "separator": " "}, d=df)
        for i in (1, 2):
            assert_series_equal(out[f"s_{i}"], df["s"].str.split(" ").str[i - 1], check_names=False, check_dtype=False)
