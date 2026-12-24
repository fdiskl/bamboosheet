"""What is remembered about columns must never outlive the data, and the fast ways must give what the plain ones give."""

import gc
import math
import threading

import numpy as np
import pandas as pd
import pytest

from bamboosheet import grid, live, same
from bamboosheet import session as sess
from bamboosheet.session import Session


@pytest.fixture(autouse=True)
def fresh():
    same.clear()
    yield
    same.clear()


@pytest.fixture
def s():
    s = Session(autosave=False)
    s.add_code('d = pd.DataFrame({"a": [3.0, 1.0, 2.0, 5.0], "b": [1, 2, 3, 4], "t": list("wxyz")})')
    return s


def formula(s, name, text):
    s.add_op("add_column", "d", {"name": name, "formula": text})


def edit(s, row, col, value):
    return s.add_op("set_cells", "d", {"row": row, "col": col, "values": [[value]]})


def values(s, name):
    return s._ns["d"][name].tolist()


def formulas(st):
    return {c["name"]: c["formula"] for c in st["sheets"][0]["columns"] if c["formula"]}


# ---- tokens


def test_untouched_columns_keep_their_token_and_changed_ones_do_not():
    df = pd.DataFrame({"a": np.arange(5.0), "b": np.arange(5.0), "t": list("abcde"), "i": pd.array([1, 2, None, 4, 5], dtype="Int64"),
                       "d": pd.date_range("2020", periods=5), "c": pd.Categorical(list("aabbc"))})
    new = df.copy(deep=False)
    new.loc[2, "a"] = 9
    for c in df:
        assert (same.token(df[c])[0] == same.token(new[c])[0]) == (c != "a"), c
    for c, v in {"t": "z", "i": 7, "d": pd.Timestamp("2021-01-01"), "c": "b"}.items():
        new = df.copy(deep=False)
        new.loc[0, c] = v
        assert same.token(df[c])[0] != same.token(new[c])[0], c
    assert same.token(df["a"])[0] != same.token(df["a"].iloc[1:])[0]
    assert same.token(pd.MultiIndex.from_tuples([(1, 2)])) is None


def test_a_fact_dies_with_its_memory():
    x = pd.Series(np.arange(1000.0))
    sealed = same.seal(("n",), [x])
    same.note(sealed, 5)
    assert same.recall(sealed) == 5
    del x
    gc.collect()
    assert same.recall(sealed) is None  # another array could sit at this address by now


def test_facts_are_bounded(monkeypatch):
    monkeypatch.setattr(same, "KEEP", 10)
    monkeypatch.setattr(same, "BYTES", 1000)
    keep = [pd.Series([float(i)]) for i in range(40)]
    for x in keep:
        same.note(same.seal(("n",), [x]), 1, 200)
    assert len(same._facts) <= 5 and same._held <= 1000
    for x in keep:
        same.note(same.seal(("n",), [x]), 1)
    assert len(same._facts) == 10
    same.note(same.seal(("big",), [keep[0]]), 1, 900)
    assert same.recall(same.seal(("big",), [keep[0]])) is None


def test_remembered_values_are_private():
    x = pd.Series([1.0, 2.0])
    same.remember(("p",), x, lambda: {"bars": [1]})["bars"].append(2)
    assert same.remember(("p",), x, lambda: 0) == {"bars": [1]}


# ---- invalidation


def everything(s):
    n = len(s._ns["d"])
    return s.profile("d", [0, 1, 2]), s.unique("d", 0), s.stats("d", 0, n - 1, 0, 1), s.find("d", "9"), formulas(s.state())


@pytest.mark.parametrize("code", [
    'd["a"].array[0] = 99.0', 'd.loc[0, "a"] = 99.0', "x = d['a'].to_numpy()\nx.flags.writeable = True\nx[0] = 99.0",
])
def test_user_code_that_changes_data_in_place(s, code):
    formula(s, "x", "=a*2")
    before = everything(s)
    s.add_code(code)
    after = everything(s)
    got = s._ns["d"]["a"].tolist()
    assert after[0]["profiles"][0]["max"] == max(got) and after[2]["max"] == max(got) and got[0] == 99.0
    assert {v["value"] for v in after[1]["values"]} == set(got)
    assert before[4] == {"x": "=a*2"} and after[4] == {}  # x still holds the old doubles


def test_a_chart_written_by_hand_that_changes_data_in_place(s):
    everything(s)
    s.add_op("add_column", "d", {"name": "x", "formula": "=a*2"})
    s.add_chart({"kind": "bar", "sheet": "d", "x": 2, "y": [0]})
    s.edit_chart(s.state()["charts"][0]["id"], 'd["a"].array[0] = 99.0\nplt.plot(d["a"])')
    assert s.profile("d", [0])["profiles"][0]["max"] == s._ns["d"]["a"].max()


def test_frames_shared_with_a_program_are_never_trusted(s):
    everything(s)
    mine = s["d"]
    everything(s)
    mine["a"].array[0] = 77.0  # writes into the memory both share
    assert s.profile("d", [0])["profiles"][0]["max"] == s._ns["d"]["a"].max()
    given = pd.DataFrame({"q": np.arange(4.0)})
    s.add_frames({"g": given})
    s.profile("g", [0])
    given["q"].array[0] = 55.0
    assert s.profile("g", [0])["profiles"][0]["max"] == s._ns["g"]["q"].max()


# ---- live formulas


def test_an_edit_evaluates_only_formulas_that_read_the_changed_column(s, monkeypatch):
    formula(s, "x", "=a*2")
    formula(s, "y", "=b+1")
    formula(s, "z", "=x+y")
    formula(s, "r", "=RANK(b)")
    seen = []
    real = live._value
    monkeypatch.setattr(live, "_value", lambda f, sh, expr: seen.append(expr) or real(f, sh, expr))
    edit(s, 0, 0, "10")
    assert seen == ['d["a"] * 2', 'd["x"] + d["y"]']
    assert values(s, "x") == [20, 2, 4, 10] and values(s, "z") == [22, 5, 8, 15]
    seen.clear()
    edit(s, 0, 2, "other")
    s.undo(); s.redo()
    assert seen == []
    st = s.add_op("sort", "d", {"by": [{"col": 0, "asc": True}]})
    assert seen == ['d["b"].rank(ascending=False, method="min")'] or len(seen) == 1  # only RANK has to be looked at
    assert set(formulas(st)) == {"x", "y", "z", "r"}
    seen.clear()
    st = s.add_op("filter", "d", {"conditions": [{"col": 0, "op": "gt", "value": "1"}]})
    assert {"x", "y", "z"} <= set(formulas(st)) and len(seen) == 1


def test_typing_over_a_result_ends_the_formula(s):
    formula(s, "x", "=a*2")
    assert "x" in formulas(s.state())
    assert formulas(edit(s, 1, 3, "100")) == {}
    assert formulas(edit(s, 1, 3, "2")) == {"x": "=a*2"}  # the same numbers again: live again


@pytest.mark.parametrize("expr", ["pd.Timestamp.today().normalize()", "pd.Timestamp.now()"])
def test_a_formula_with_the_time_is_never_remembered(s, expr):
    assert live._sealed({"d": s._ns["d"]}, "d", "a", expr, set(), {}) is None
    assert live._sealed({"d": s._ns["d"]}, "d", "a", 'd["b"]', {("d", "b")}, {}) is not None


@pytest.mark.parametrize("name", ["Gages[0]", "a]b", "x [m] [s]"])
def test_a_formula_follows_a_column_renamed_to_a_name_with_brackets(s, name):
    formula(s, "x", "=a*2")
    st = s.add_op("rename_column", "d", {"col": 0, "name": name})
    assert "x" in formulas(st)
    edit(s, 0, 0, "10")
    assert values(s, "x")[0] == 20


def test_lines_put_in_without_running_them_equal_the_script(s):
    formula(s, "x", "=a/b")
    formula(s, "w", '=IF(a>2,"high","low")')
    formula(s, "c", "=CUMSUM(x)")
    edit(s, 2, 0, "9")
    s.add_op("sort", "d", {"by": [{"col": 1, "asc": False}]})
    edit(s, 1, 1, "8")
    s.add_op("delete_rows", "d", {"row0": 0, "row1": 0})
    ns: dict = {}
    exec(s.script(), ns)
    pd.testing.assert_frame_equal(ns["d"], s._ns["d"])


# ---- the fast ways


def test_equal_agrees_with_pandas():
    r = np.random.default_rng(0)
    base = {"f": np.where(r.random(200_000) < 0.1, np.nan, r.random(200_000)), "i": r.integers(0, 9, 200_000), "t": ["ab", None] * 100_000,
            "d": pd.date_range("2020", periods=200_000, freq="min"), "b": r.random(200_000) < 0.5, "o": pd.Series([1, "x"] * 100_000, dtype=object)}
    a = pd.DataFrame(base)
    b = pd.DataFrame({k: (v.copy() if hasattr(v, "copy") else v) for k, v in base.items()})
    assert not same.differing(a, b).any() and same.equal_frames(a, b) and a.equals(b)
    for c, v in {"f": np.nan, "i": -1, "t": "zz", "d": pd.NaT, "b": None, "o": 5}.items():
        n = b.copy()
        n.loc[n["f"].notna().to_numpy().nonzero()[0][-1], c] = v if v is not None else not n["b"].iloc[-1]
        assert same.differing(a, n).tolist() == [not a[k].equals(n[k]) for k in a], c
        assert same.equal(a[c], n[c]) == a[c].equals(n[c]) and same.equal_frames(a, n) == a.equals(n)
    assert not same.equal(a["i"], a["i"].astype(float))


def test_differing_finds_columns_of_one_block():
    a = pd.DataFrame(np.random.default_rng(0).random((30, 1000)))
    a.iloc[3, 7] = np.nan
    b = a.copy()
    b.iloc[29, 999] = 0
    b.iloc[0, 500] = np.nan
    assert np.flatnonzero(same.differing(a, b)).tolist() == [500, 999]
    c = a.copy(deep=False)
    c.loc[1, 3] = 5.0
    assert np.flatnonzero(same.differing(a, c)).tolist() == [3]


@pytest.mark.parametrize("v", [
    np.random.default_rng(1).random(100_003) * 500, np.random.default_rng(2).standard_normal(50_000) * 10.0 ** np.random.default_rng(3).integers(-300, 299, 50_000),
    np.tile([1e16, 1.0, -1e16], 20_000), np.full(40_000, 5e-324), np.full(9000, 1e303), np.zeros(9000),
])
def test_fast_sum_is_the_exact_sum(v):
    assert grid._fsum(v) == math.fsum(v)


def test_stats_of_many_columns_equal_stats_of_each():
    r = np.random.default_rng(4)
    m = np.where(r.random((50, 700)) < 0.1, np.nan, r.standard_normal((50, 700)) * 1e6)
    m[4, 9] = np.inf
    df = pd.DataFrame(m)
    df["n"] = 5
    parts = [grid.stats(df, 0, 49, j, j) for j in range(701)]
    got = grid.stats(df, 0, 49, 0, 700)
    assert got["count"] == sum(p["count"] for p in parts) and got["blank"] == sum(p["blank"] for p in parts)
    assert got["min"] == min(p["min"] for p in parts) and got["max"] == max(p["max"] for p in parts)
    assert got["sum"] == math.fsum(p["sum"] for p in parts)


def test_find_sees_the_shown_text():
    r = np.random.default_rng(6)
    df = pd.DataFrame({"x": r.standard_normal(5000) * 10.0 ** r.integers(-9, 17, 5000), "y": r.integers(0, 99999, 5000), "z": (r.random(5000) * 99).round(2),
                       "day": np.datetime64("2019-12-25") + r.integers(0, 90, 5000).astype("timedelta64[D]")})
    df.loc[::9, ["x", "day"]] = None
    for needle in ("5", "e-0", "E+1", "-1", "12.", "2020-01", "-31", "0"):
        by_text = []
        for j in range(4):
            t = grid.search_strings(df.iloc[:, j], needle)
            if t is not None:
                by_text += (np.flatnonzero(t.str.contains(needle, case=False, regex=False, na=False).to_numpy(dtype=bool)) * 4 + j).tolist()
        assert grid.find_cells(df, needle).tolist() == sorted(by_text)


@pytest.mark.full
def test_find_in_many_columns_equals_find_in_each():
    r = np.random.default_rng(7)
    words = np.array(["alpha", "Beta", "STRASSE 5", "\u00dcber", "a.b", None, "5"], dtype=object)
    df = pd.DataFrame(words[r.integers(0, 7, (300, 12))]).astype("str")
    df[3] = pd.Series([1, "Beta", 2.5, True, None] * 60, dtype=object)
    df[8] = pd.concat([df[8][:100], df[8][100:]])  # in two pieces
    for needle in ("beta", "5", ".", "\u00fcb", "zz"):
        each = [grid.find_cells(df.iloc[:, [j]], needle) * 12 + j for j in range(12)]
        assert grid.find_cells(df, needle).tolist() == sorted(np.concatenate(each).tolist())
        whole = pd.concat([df] * 1000, ignore_index=True)[[3]]  # one long column, cut into pieces
        one = grid.find_cells(df[[3]], needle).tolist()
        assert grid.find_cells(whole, needle).tolist() == [i * 300 + k for i in range(1000) for k in one]


def test_a_search_holds_no_lock_and_ends_when_a_newer_one_starts(s, monkeypatch):
    started, go, real, answers = threading.Event(), threading.Event(), grid.find_cells, {}

    def slow(df, needle, stopped=None):
        if needle == "1":
            started.set()
            while not stopped() and not go.wait(0.005):
                pass
        return real(df, needle, stopped)

    def ask(k, text):
        try:
            answers[k] = s.find("d", text)["total"]
        except sess.OpError as e:
            answers[k] = str(e)

    monkeypatch.setattr(grid, "find_cells", slow)
    first = [threading.Thread(target=ask, args=(k, "1")) for k in "ab"]
    first[0].start()
    assert started.wait(5)
    first[1].start()  # the same search waits for the one that runs
    assert s.rows("d", 0, 1)["rows"]
    edit(s, 0, 1, "5")  # not even an edit has to wait
    ask("c", "2")
    [t.join(5) for t in first]
    assert not any(t.is_alive() for t in first) and "newer search" in answers["a"] and "newer search" in answers["b"]
    go.set()
    ask("d", "1")
    assert answers["c"] == s.find("d", "2")["total"] and answers["d"] == s.find("d", "1")["total"] == len(real(s._ns["d"], "1"))


def test_sampled_rows_are_those_of_pandas():
    n = 300_000
    x = pd.Series(np.random.default_rng(0).random(n))
    assert x.take(grid._sampled(n)).equals(x.sample(grid.SAMPLE, random_state=0))


def test_a_long_column_edited_after_find_and_profile():
    s = Session(autosave=False)
    s.add_code('d = pd.DataFrame({"a": np.arange(300_000) % 1000, "t": ["ab", "cd"] * 150_000})')
    first = s.find("d", "999")["total"], s.profile("d", [0, 1])["profiles"], s.stats("d", 0, 299_999, 0, 0)["sum"], s.unique("d", 1)["values"][0]["n"]
    edit(s, 0, 0, "999")
    edit(s, 0, 1, "cd")
    second = s.find("d", "999")["total"], s.profile("d", [0, 1])["profiles"], s.stats("d", 0, 299_999, 0, 0)["sum"], s.unique("d", 1)["values"][0]["n"]
    assert second[0] == first[0] + 1 and second[2] == first[2] + 999 and second[3] == first[3] + 1
    assert second[1][0]["mean"] == s._ns["d"]["a"].mean()
    s.undo(); s.undo()
    assert s.find("d", "999")["total"] == first[0] and s.profile("d", [0, 1])["profiles"] == first[1]


# ---- column windows


def test_rows_of_some_columns():
    df = pd.DataFrame({f"c{i}": range(i, i + 5) for i in range(10)})
    whole = grid.rows(df, 1, 3)
    assert "c0" not in whole
    part = grid.rows(df, 1, 3, 4, 7)
    assert (part["c0"], part["c1"], part["index"]) == (4, 7, whole["index"])
    assert part["rows"] == [r[4:7] for r in whole["rows"]]
    assert grid.rows(df, 0, 2, 8, 50)["c1"] == 10 and grid.rows(df, 0, 2, 50, 60)["rows"] == [[], []]
    assert grid.rows(df, 0, 1, -5, 2)["rows"] == [[0, 1]] and grid.rows(df, 0, 1, 5, 2)["rows"] == [[]]
    s = Session(autosave=False)
    s.add_frames({"d": df})
    from bamboosheet.server import routes

    assert routes(s)["rows"]({"sheet": "d", "start": 1, "count": 3, "c0": 4, "c1": 7})["rows"] == part["rows"]
    assert sess.KEEP_SNAPSHOTS >= 12
