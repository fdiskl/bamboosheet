"""Operations on random sheets, each compared with the plain pandas answer."""

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal, assert_series_equal

from tests.test_ops import result, run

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
def test_row_operations(seed):
    df = sheet(seed)
    r = np.random.default_rng(seed + 100)
    a, b = sorted(int(v) for v in r.integers(0, len(df), 2))
    assert_frame_equal(result("delete_rows", "d", {"row0": a, "row1": b}, d=df), df.drop(index=df.index[a : b + 1]))
    assert_frame_equal(result("drop_duplicates", "d", {"cols": [0, 2]}, d=df), df.drop_duplicates(subset=["k", "s"]))
    assert_frame_equal(result("drop_missing", "d", {"cols": [1, 2]}, d=df), df.dropna(subset=["x", "s"]))
    for asc in (True, False):
        got = result("sort", "d", {"by": [{"col": 1, "asc": asc}]}, d=df)
        assert_frame_equal(got, df.sort_values("x", ascending=asc, kind="stable"))
    value = float(r.integers(-3, 3))
    for op, keep in (("gt", df.x > value), ("le", df.x <= value), ("eq", df.x == value), ("ne", df.x != value)):
        got = result("filter", "d", {"conditions": [{"col": 1, "op": op, "value": str(value)}]}, d=df)
        assert_frame_equal(got, df[keep])


@pytest.mark.parametrize("seed", SEEDS)
def test_column_operations(seed):
    df = sheet(seed)
    for i in range(4):
        for to in range(4):
            if i == to:
                continue
            names = list(df.columns)
            names.insert(to, names.pop(i))
            assert_frame_equal(result("move_column", "d", {"col": i, "to": to}, d=df), df[names])
    got = result("unpivot", "d", {"ids": [0], "values": [1, 3]}, d=df)
    assert_frame_equal(got, df.melt(id_vars=["k"], value_vars=["x", "y"]))


@pytest.mark.parametrize("seed", SEEDS)
def test_group_join_and_stack(seed):
    df = sheet(seed)
    g, ns = run("group", "d", {"keys": [0], "aggs": [{"col": 1, "fn": "sum"}, {"col": 3, "fn": "max"}]}, d=df)
    want = df.groupby("k", as_index=False).agg(x_sum=("x", "sum"), y_max=("y", "max"))
    assert_frame_equal(ns[g.select], want)
    other = pd.DataFrame({"k": [0, 1, 1, 7], "w": [1, 2, 3, 4]})
    for how in ("inner", "left", "right", "outer"):
        g, ns = run("join", "d", {"other": "o", "left_on": [0], "right_on": [0], "how": how}, d=df, o=other)
        assert_frame_equal(ns[g.select], df.merge(other, on="k", how=how))
    b = sheet(seed + 50)[["s", "k"]]
    g, ns = run("stack", "d", {"others": ["b"], "source_column": "from"}, d=df, b=b)
    want = pd.concat([df.assign(**{"from": "d"}), b.assign(**{"from": "b"})], ignore_index=True)
    assert_frame_equal(ns[g.select], want)


@pytest.mark.parametrize("seed", SEEDS)
def test_transform_and_encode(seed):
    df = sheet(seed, rows=30)
    x = df["x"]
    for how, want in (("standardize", (x - x.mean()) / x.std()), ("minmax", (x - x.min()) / (x.max() - x.min())), ("rank", x.rank(pct=True))):
        out = result("transform", "d", {"cols": [1], "how": how}, d=df)
        [new] = [c for c in out.columns if c not in df.columns]
        assert_series_equal(out[new], want, check_names=False)
    out = result("encode", "d", {"cols": [2], "how": "frequency"}, d=df)
    new = [c for c in out.columns if c not in df.columns]
    assert_series_equal(out[new[0]], df["s"].map(df["s"].value_counts(normalize=True)), check_names=False, check_dtype=False)
    out = result("encode", "d", {"cols": [2], "how": "onehot"}, d=df)
    for c in out.columns:
        if c not in df.columns:
            level = c.removeprefix("s_").replace("_", " ")
            assert (out[c].fillna(0).astype(int) == (df["s"] == level).astype(int)).all(), c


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
