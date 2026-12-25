"""EVERY CASE up to a size: operations that go down the rows or move cells do what their name says, to each cell.

All tables of up to 3 or 4 rows with a key that is blank, a or b and a number that is blank, 1 or 2. The rows have labels that
are not their numbers, as after a sort or a filter. Of the 3-row tables, those where the key b comes before a are run only with --full
(small.named_first).
"""

import itertools
import statistics

import pandas as pd
import pytest

from small import KEYS, key_number_tables, lists_of, plain, rows, run

BY = pytest.mark.parametrize("by", [False, True], ids=["all", "by group"])


def groups(cells, by):
    """The row numbers that belong together, for each row."""
    return [[j for j, (k, _) in enumerate(cells) if not by or k == own] for own, _ in cells]


def near(got, want):
    return [plain(v) for v in got] == [None if v is None else pytest.approx(v) for v in want]


@BY
@pytest.mark.parametrize("how", ["sum", "mean", "max", "rank", "change", "previous"])
def test_running(how, by):
    for cells, t in key_number_tables(3):
        v = [x for _, x in cells]
        want = []
        for i, rows_ in enumerate(groups(cells, by)):
            before = [j for j in rows_ if j < i]
            so_far = [v[j] for j in (*before, i) if v[j] is not None]
            last = v[before[-1]] if before else None
            want.append({
                "sum": lambda: sum(so_far),
                "mean": lambda: sum(so_far) / len(so_far) if so_far else None,
                "max": lambda: max(so_far) if v[i] is not None else None,
                "rank": lambda: None if v[i] is None else 1 + sum(v[j] is not None and v[j] > v[i] for j in rows_),
                "change": lambda: None if last is None or v[i] is None else v[i] - last,
                "previous": lambda: last,
            }[how]())
        got = run("running", {"col": 1, "how": how, **({"by": [0]} if by else {})}, t=t)
        assert near(got.iloc[:, -1], want) and rows(got.iloc[:, :2]) == list(cells) and got.index.equals(t.index), (cells, how)


@BY
@pytest.mark.parametrize("method", ["mean", "median", "ffill", "bfill"])
def test_fill_blanks(method, by):
    """Only blanks change, and only to what their own group says."""
    for cells, t in key_number_tables(3):
        v = [x for _, x in cells]
        want = []
        for i, rows_ in enumerate(groups(cells, by)):
            have = [v[j] for j in rows_ if v[j] is not None]
            above, below = [v[j] for j in rows_ if j < i and v[j] is not None], [v[j] for j in rows_ if j > i and v[j] is not None]
            fill = {"mean": lambda: sum(have) / len(have) if have else None, "median": lambda: statistics.median(have) if have else None,
                    "ffill": lambda: above[-1] if above else None, "bfill": lambda: below[0] if below else None}[method]
            want.append(fill() if v[i] is None else v[i])
        if None not in v or v.count(None) == len(v):  # nothing to fill, or nothing to fill with
            continue
        got = run("fill_missing", {"cols": [1], "method": method, **({"by": [0]} if by else {})}, t=t)
        assert near(got["v"], want) and got["k"].equals(t["k"]), (cells, method)


@BY
@pytest.mark.parametrize("how", ["minmax", "standardize", "rank"])
def test_scale(how, by):
    for cells, t in key_number_tables(3, (None, 1.0, 2.0, 4.0)):
        v, want = [x for _, x in cells], []
        for i, rows_ in enumerate(groups(cells, by)):
            have, x = [v[j] for j in rows_ if v[j] is not None], v[i]
            want.append(None if x is None else {
                "minmax": lambda: (x - min(have)) / (max(have) - min(have)) if len(set(have)) > 1 else None,
                "standardize": lambda: (x - statistics.mean(have)) / statistics.stdev(have) if len(set(have)) > 1 else None,
                "rank": lambda: (sum(y < x for y in have) + (1 + have.count(x)) / 2) / len(have),
            }[how]())
        if len(set(v) - {None}) < 2 and not by:
            continue  # a column of one value has no scale: refused in a sentence
        got = run("transform", {"cols": [1], "how": how, "into": "new", **({"by": [0]} if by else {})}, t=t)
        if got.shape[1] == 2:  # left out, with a notice: a column of one value has no scale
            assert all(w is None for w in want), cells
        else:
            assert near(got.iloc[:, -1], want), (cells, how)


def test_unpivot_and_stack_keep_every_cell():
    for cells, t in key_number_tables(3):
        wide = t.assign(w=t["v"] * 10)
        got = run("unpivot", {"ids": [0], "values": [1, 2]}, t=wide)
        assert rows(got) == [(k, "v", v) for k, v in cells] + [(k, "w", None if v is None else v * 10) for k, v in cells], cells
        got = run("stack", {"others": ["u"], "source_column": "from"}, t=t, u=t[["v", "k"]])  # columns find each other by name
        assert rows(got) == [(k, v, name) for name in "tu" for k, v in cells], cells


def test_rows_and_columns_are_moved_deleted_and_inserted_where_asked():
    t = pd.DataFrame({c: [f"{c}{i}" for i in range(5)] for c in "abcde"}, index=[7, 3, 3, 9, 1])
    for i, to in itertools.product(range(5), repeat=2):
        if i != to:
            names = list("abcde")
            names.insert(to, names.pop(i))
            assert run("move_column", {"col": i, "to": to}, t=t).equals(t[names])
        if i <= to:
            got = run("delete_rows", {"row0": i, "row1": to}, t=t)
            assert rows(got) == [r for n, r in enumerate(rows(t)) if not i <= n <= to]
    for at, count in itertools.product(range(6), (1, 2, 3)):
        got = rows(run("insert_rows", {"at": at, "count": count}, t=t))
        assert got == rows(t)[:at] + [(None,) * 5] * count + rows(t)[at:]


def test_drop_rows_with_blanks():
    for cells, t in key_number_tables(3):
        for cols in ([0], [1], [0, 1]):
            assert rows(run("drop_missing", {"cols": cols}, t=t)) == [r for r in cells if all(r[c] is not None for c in cols)], (cells, cols)


@pytest.mark.parametrize("how", ["frequency", "onehot"])
def test_encode(how):
    for keys in lists_of(KEYS, 4, 1):
        have = [k for k in keys if k]
        if not have:
            continue
        t = pd.DataFrame({"k": pd.Series(keys, dtype="str")})
        got = run("encode", {"cols": [0], "how": how}, t=t).iloc[:, 1:]
        if how == "frequency":
            assert near(got.iloc[:, 0], [None if k is None else have.count(k) / len(have) for k in keys]), keys
        else:
            assert set(got.columns) == {f"k_{k}" for k in have}
            for k in set(have):
                assert [int(x) for x in got[f"k_{k}"]] == [int(x == k) for x in keys], keys


def test_compare_two_sheets():
    """Every pair of sheets with one or two of the keys a, b, c: each key and cell that differs is said once, and nothing else."""
    sheets = [dict(zip(ks, vs)) for n in (1, 2) for ks in itertools.permutations("abc", n) for vs in itertools.product((None, 1.0, 2.0), repeat=n)]
    for a, b in itertools.product(sheets, repeat=2):
        if list(a) not in (["a"], ["a", "b"]) or a.get("b") == 2.0:
            continue  # the same pair with other letters
        A, B = (pd.DataFrame({"k": list(d), "v": pd.Series(list(d.values()), dtype="float64")}) for d in (a, b))
        got = rows(run("compare", {"other": "B", "keys": ["k"], "include": True}, sheet="A", A=A, B=B))
        assert {r[0] for r in got if r[1] == "removed"} == set(a) - set(b) and {r[0] for r in got if r[1] == "added"} == set(b) - set(a), (a, b)
        assert sorted(((r[0], r[3], r[4]) for r in got if r[1] == "changed"), key=str) == sorted(((k, a[k], b[k]) for k in a if k in b and a[k] != b[k]), key=str), (a, b)
