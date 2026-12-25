"""All small tables: used by the proofs that go through every case up to a size."""

import itertools
import os

import numpy as np
import pandas as pd

from bamboosheet import ops

FULL = os.environ.get("PROOFS_FULL") == "1"  # `pytest --full` (tests/conftest.py): larger sizes, and nothing left out
KEYS = (None, "a", "b")
NUMBERS = (None, 1.0, 2.0)


def run(op, params, sheet="t", **frames):
    """The sheet an operation makes (or changes), by running the code it writes on copies."""
    g = ops.build(op, sheet, params, {k: v.copy() for k, v in frames.items()})
    ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}}
    exec(g.code, ns)
    return ns[g.select or sheet]


def plain(v):
    return None if pd.isna(v) else v


def rows(df):
    return [tuple(plain(v) for v in r) for r in df.itertuples(index=False, name=None)]


def lists_of(values, longest, shortest=0):
    """Every list of these values with at most so many of them."""
    return [c for n in range(shortest, longest + 1) for c in itertools.product(values, repeat=n)]


def named_first(keys):
    """May this table be run without --full? Every table of up to 2 rows is. A longer one only when "a" is its first key: with a and b
    swapped it differs in nothing but the order of the names, and 2 rows are enough to see where names are sorted that should not be
    (or the other way round). With --full all are run."""
    return FULL or len(keys) <= 2 or next((k for k in keys if k is not None), "a") == "a"


def key_number_tables(longest, numbers=NUMBERS):
    """Every table of a text column k and a number column v: (its rows, the sheet). The labels of its rows are not their numbers."""
    for cells in lists_of(list(itertools.product(KEYS, numbers)), longest, 1):
        if not named_first([k for k, _ in cells]):
            continue
        t = pd.DataFrame({"k": pd.Series([k for k, _ in cells], dtype="str"), "v": pd.Series([v for _, v in cells], dtype="float64")})
        yield cells, t.set_axis(range(10 * len(cells), 0, -10))
