"""The columns table: exact numbers per column, checked against plain pandas, sorted fast, remembered per piece of memory."""

import json
import math
import time

import numpy as np
import pandas as pd
import pytest

from bamboosheet import columns, same


def _sheet(seed: int, rows: int = 300) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    data = {}
    f = rng.normal(5, 3, rows)
    f[rng.random(rows) < 0.2] = np.nan
    data["floats"] = f
    g = rng.normal(0, 1, rows)
    g[rng.integers(0, rows, 3)] = np.inf
    g[rng.integers(0, rows, 2)] = -np.inf
    g[rng.integers(0, rows, 4)] = np.nan
    data["infinite"] = g
    data["whole"] = rng.integers(-5, 5, rows).astype(float)
    data["whole_gaps"] = np.where(rng.random(rows) < 0.3, np.nan, rng.integers(0, 50, rows).astype(float))
    data["ints"] = rng.integers(-10**12, 10**12, rows)
    data["big_ints"] = rng.integers(2**60, 2**61, rows)
    data["bool"] = rng.random(rows) < 0.4
    data["text"] = pd.Series(rng.choice(["a", "b", "c", "dd", None], rows))
    data["dates"] = pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 400, rows), unit="D")
    data["constant"] = np.full(rows, 7.5)
    data["empty"] = np.full(rows, np.nan)
    data["outlier"] = np.concatenate([rng.normal(0, 1, rows - 1), [80.0]])
    data["flat_with_one"] = np.concatenate([np.zeros(rows - 1), [3.0]])
    data["nullable"] = pd.array(np.where(rng.random(rows) < 0.2, None, rng.integers(0, 9, rows)), dtype="Int64")
    data["category"] = pd.Categorical(rng.choice(["x", "y", "z"], rows))
    df = pd.DataFrame(data)
    df.insert(3, "floats", rng.normal(size=rows), allow_duplicates=True)  # a second column with the same name
    return df


def _close(a, b, tol=1e-9):
    if isinstance(a, str):
        try:
            a = float(a)  # "inf" and whole numbers beyond 2**53 travel as text
        except ValueError:
            pass
    if a is None or b is None:
        return a is None and (b is None or (isinstance(b, float) and math.isnan(b)))
    if isinstance(a, str) or isinstance(b, str):
        return str(a) == str(b)
    if math.isinf(float(a)) or math.isinf(float(b)):
        return float(a) == float(b)
    return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(a)), abs(float(b)))


def _reference(s: pd.Series) -> dict:
    with np.errstate(all="ignore"):
        return _reference_of(s)


def _reference_of(s: pd.Series) -> dict:
    ref = {"blanks": int(s.isna().sum()), "distinct": int(s.nunique())}
    kind = columns._kind(s.array)
    if kind == "number":
        v = pd.to_numeric(s, errors="coerce").astype("float64")
        ref["infinite"] = int(np.isinf(v).sum())
        v = v.where(~np.isinf(v))  # the figures are worked out from the finite values
        ok = v.notna()
        if ok.any():
            ref["mean"], ref["min"], ref["max"] = v.mean(), v.min(), v.max()
            ref["std"] = v.std() if ok.sum() > 1 else None
            ref["median"] = v.median()
            x = v[ok]
            med = x.median()
            q1, q3 = x.quantile(0.25), x.quantile(0.75)
            iqr = (q3 - q1) / 1.349
            dev = max(abs(x.max() - med), abs(x.min() - med))
            if iqr > 0:
                ref["spike"] = dev / iqr
            else:
                ref["spike"] = float("inf") if dev > 0 else None
    elif kind == "date":
        ref["min"], ref["max"], ref["median"] = s.min(), s.max(), s.median()
    return ref


def _table(df, **kw):
    out = columns.columns_table(df, limit=500, wait=20, **kw)
    assert out["ready"], out
    return out


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_numbers_are_those_of_plain_pandas(seed):
    df = _sheet(seed)
    out = _table(df)
    assert out["total"] == df.shape[1] and [r["c"] for r in out["rows"]] == list(range(df.shape[1]))
    for r in out["rows"]:
        s = df.iloc[:, r["c"]]
        want = _reference(s)
        assert r["name"] == str(df.columns[r["c"]])
        for stat in columns.STATS:
            got, exp = r[stat], want.get(stat)
            if isinstance(exp, (pd.Timestamp,)):
                assert abs(pd.Timestamp(got) - exp) <= pd.Timedelta(1, "s") * 86400, (r["name"], stat)
            elif stat in ("blanks", "distinct", "infinite"):
                assert got == (exp if exp is not None or stat != "infinite" else None), (r["name"], stat, got, exp)
            else:
                assert _close(got, exp), (r["name"], stat, got, exp)
    json.dumps(out, allow_nan=False)


def test_kinds_and_special_columns():
    df = _sheet(4)
    rows = {r["name"]: r for r in _table(df)["rows"] if r["name"] != "floats"}
    assert rows["bool"]["type"] == "bool" and rows["bool"]["mean"] is None and rows["bool"]["distinct"] == 2
    assert rows["text"]["type"] == "text" and rows["text"]["distinct"] == 4 and rows["text"]["mean"] is None
    assert rows["dates"]["type"] == "date" and rows["dates"]["min"] < rows["dates"]["median"] < rows["dates"]["max"]
    assert rows["constant"]["std"] == 0 and rows["constant"]["spike"] is None and rows["constant"]["distinct"] == 1
    e = rows["empty"]
    assert e["blanks"] == 300 and e["distinct"] == 0 and e["mean"] is None and e["min"] is None and e["spike"] is None
    inf = rows["infinite"]  # infinite values are counted, and the figures come from the finite ones
    assert inf["infinite"] == int(np.isinf(df["infinite"]).sum()) > 0 and inf["blanks"] == int(df["infinite"].isna().sum())
    fin = df["infinite"].where(~np.isinf(df["infinite"]))
    assert _close(inf["max"], fin.max()) and _close(inf["min"], fin.min()) and _close(inf["mean"], fin.mean()) and _close(inf["median"], fin.median())
    assert inf["spike"] is not None and inf["spike"] != "inf"
    assert rows["whole"]["infinite"] == 0 and rows["text"]["infinite"] is None and rows["ints"]["infinite"] == 0
    assert rows["flat_with_one"]["spike"] == "inf"  # the interquartile range is 0 and one value differs
    assert 50 < rows["outlier"]["spike"] < 100
    assert isinstance(rows["big_ints"]["min"], str)  # beyond 2**53 numbers travel as text, as in the grid
    assert int(rows["big_ints"]["min"]) == int(df["big_ints"].min()) and int(rows["big_ints"]["max"]) == int(df["big_ints"].max())
    assert rows["category"]["type"] == "category" and rows["category"]["distinct"] == 3
    assert sum(r["name"] == "floats" for r in _table(df)["rows"]) == 2  # same-named columns are two rows


def test_sorting_search_kind_and_paging():
    df = _sheet(5)
    full = _table(df)["rows"]
    by_mean = _table(df, sort="mean", desc=True)["rows"]
    means = [r["mean"] for r in by_mean]
    shown = [m for m in means if m is not None and m != "inf" and m != "-inf"]
    assert shown == sorted(shown, reverse=True)
    assert means[-1] is None and [m for m in means if m is None] == [None] * means.count(None)  # blank last, either way
    asc = _table(df, sort="mean")["rows"]
    assert asc[-1]["mean"] is None
    spikes = _table(df, sort="spike", desc=True)["rows"]
    assert spikes[0]["spike"] == "inf"  # inf first
    byname = [r["name"] for r in _table(df, sort="name")["rows"]]
    assert byname == sorted(byname, key=str.casefold)
    assert [r["c"] for r in _table(df, sort="c", desc=True)["rows"]] == list(reversed(range(df.shape[1])))
    assert {r["name"] for r in _table(df, search="INF")["rows"]} == {"infinite"}
    assert {r["type"] for r in _table(df, kind="date")["rows"]} == {"date"}
    page = columns.columns_table(df, sort="name", offset=3, limit=4, wait=20)
    assert [r["name"] for r in page["rows"]] == byname[3:7] and page["total"] == df.shape[1]
    ties = _table(df, sort="blanks")["rows"]
    zero = [r["c"] for r in ties if r["blanks"] == 0]
    assert zero == sorted(zero)  # equal numbers stay in the order of the sheet
    with pytest.raises(ValueError):
        columns.columns_table(df, sort="nope")
    assert {r["name"] for r in full} >= {"floats", "text"}


def test_the_first_screen_comes_at_once_and_the_rest_follows():
    rng = np.random.default_rng(0)
    df = pd.DataFrame(rng.normal(size=(200, 3000)), columns=[f"c{i}" for i in range(3000)])
    first = columns.columns_table(df, limit=50)
    assert len(first["rows"]) == 50 and first["ready"] and all(r["distinct"] == 200 for r in first["rows"])
    done = columns.columns_table(df, sort="std", desc=True, wait=20)
    assert done["sorted"] and done["ready"]
    stds = [r["std"] for r in done["rows"]]
    assert stds == sorted(stds, reverse=True)


def test_an_edit_of_one_column_works_out_only_that_one(monkeypatch):
    same.clear()
    columns.forget()
    rng = np.random.default_rng(1)
    df = pd.DataFrame(rng.normal(size=(100, 400)), columns=[f"c{i}" for i in range(400)])
    df["t"] = ["x"] * 100
    _table(df)
    worked = []
    real = columns.block_stats
    monkeypatch.setattr(columns, "block_stats", lambda a, slow=True: (worked.append((a.shape[0], slow)) if a.shape[1] == 100 else None, real(a, slow))[1])  # other tests' threads may run
    generic = []
    real_generic = columns._generic
    monkeypatch.setattr(columns, "_generic", lambda a, kind, slow: (generic.append(kind) if len(a) == 100 else None, real_generic(a, kind, slow))[1])
    df2 = df.copy(deep=False)
    df2["c7"] = df2["c7"] * 2
    out = _table(df2)
    assert sum(n for n, _ in worked) == 2 and {n for n, _ in worked} == {1}  # one column, once for each phase
    assert generic == []
    row = out["rows"][7]
    assert _close(row["mean"], df2["c7"].mean()) and _close(out["rows"][8]["mean"], df["c8"].mean())
    same.clear()  # code that may write into memory ran: nothing is trusted any more
    worked.clear()
    _table(df2.copy(deep=False))
    assert sum(n for n, _ in worked) >= 400


@pytest.mark.full
def test_a_wide_sheet_is_fast(monkeypatch):
    rng = np.random.default_rng(2)
    df = pd.DataFrame(rng.normal(size=(500, 35000)), columns=[f"c{i}" for i in range(35000)])
    df.iloc[:, ::97] = df.iloc[:, ::97].mask(rng.random((500, len(range(0, 35000, 97)))) < 0.1)
    columns.forget()
    t = time.time()
    first = columns.columns_table(df, limit=50)
    assert time.time() - t < 2 and first["ready"] and len(first["rows"]) == 50
    columns.columns_table(df, sort="mean", wait=60)
    t = time.time()
    out = columns.columns_table(df, sort="mean", desc=True, limit=50)
    assert time.time() - t < 0.05 and out["sorted"]
    t = time.time()
    columns.columns_table(df, sort="median", limit=50, wait=60)
    t = time.time()
    again = columns.columns_table(df, sort="median", desc=True, limit=50)
    assert time.time() - t < 0.05 and again["ready"]
    means = df.mean().to_numpy()
    assert out["rows"][0]["c"] == int(np.nanargmax(means))


def test_the_session_answers_without_waiting_and_the_page_asks_again(tmp_path):
    from bamboosheet.session import Session

    p = tmp_path / "w.csv"
    pd.DataFrame(np.random.default_rng(0).normal(size=(50, 600)), columns=[f"v{i}" for i in range(600)]).to_csv(p, index=False)
    s = Session(autosave=False)
    name = s.open(str(p))["sheets"][0]["name"]
    out = s.columns_table(name, sort="std", desc=True, limit=20)
    for _ in range(400):
        if out["sorted"] and out["ready"]:
            break
        time.sleep(0.02)
        out = s.columns_table(name, sort="std", desc=True, limit=20)
    assert out["sorted"] and out["ready"] and out["total"] == 600 and len(out["rows"]) == 20 and out["rev"] == s.state()["rev"]
    stds = [r["std"] for r in out["rows"]]
    assert stds == sorted(stds, reverse=True)
    from bamboosheet.codegen import OpError
    with pytest.raises(OpError):
        s.columns_table(name, sort="nope")
    with pytest.raises(OpError):
        s.columns_table("nothing")


# ---- rules --------------------------------------------------------------------------------------------------------------


def _rule_sheet(rows: int = 400) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    a = rng.normal(size=rows)
    data = {
        "id": np.arange(rows),
        "flat": np.full(rows, 3.0),
        "nothing": np.full(rows, np.nan),
        "word": ["x"] * rows,
        "almost": ["No"] * (rows - 1) + ["Yes"],
        "gaps": np.where(rng.random(rows) < 0.8, np.nan, rng.normal(size=rows)),
        "height": a,
        "height_ft": a * 3.28084 + 1,  # follows height exactly
        "noise": rng.normal(size=rows),
        "half": np.where(rng.random(rows) < 0.5, np.nan, a * 2),  # follows height, but less complete
        "dates": pd.date_range("2024-01-01", periods=rows),
    }
    return pd.DataFrame(data)


def test_rule_constant_nearly_constant_and_mostly_blank():
    df = _rule_sheet()
    names = lambda r: [c["name"] for c in columns.columns_rule(df, r)["cols"]]
    assert names("constant") == ["flat", "nothing", "word"]
    got = {c["name"]: c for c in columns.columns_rule(df, "constant")["cols"]}
    assert got["nothing"]["why"] == "Every row is blank" and got["flat"]["why"] == "Every row is 3.0" and got["flat"]["c"] == 1
    assert names("nearly_constant") == ["almost"]  # not "word": that one is constant
    assert columns.columns_rule(df, "nearly_constant")["cols"][0]["why"] == '"No" in 99.7 % of the rows'
    assert names("nearly_constant") == ["almost"] and "almost" not in [c["name"] for c in columns.columns_rule(df, "nearly_constant", share=1.0)["cols"]]
    assert [c["name"] for c in columns.columns_rule(df, "mostly_blank", blank=0.7)["cols"]] == ["nothing", "gaps"]
    assert [c["name"] for c in columns.columns_rule(df, "mostly_blank", blank=0.9)["cols"]] == ["nothing"]
    assert [c["why"] for c in columns.columns_rule(df, "mostly_blank")["cols"]][0] == "100 % blank"


def test_rule_correlated_keeps_the_more_complete_one_then_the_first():
    df = _rule_sheet()
    out = columns.columns_rule(df, "correlated")["cols"]
    by = {c["name"]: c for c in out}
    assert "height_ft" in by and "half" in by and "height" not in by and "noise" not in by
    assert by["height_ft"]["why"].startswith('r = 1.000 with "height"') and by["half"]["why"].startswith('r = 1.000 with "height"') and "more blanks" in by["half"]["why"]
    assert [c["c"] for c in out] == sorted(c["c"] for c in out)
    flip = df[["height_ft", "height"]]  # equally complete: the first stays
    assert [c["name"] for c in columns.columns_rule(flip, "correlated")["cols"]] == ["height"]
    assert columns.columns_rule(df, "correlated", corr=1.0)["cols"][0]["name"] == "height_ft"  # r of 1.000 is 1 to the rounding
    with pytest.raises(ValueError):
        columns.columns_rule(df, "nonsense")
    with pytest.raises(ValueError):
        columns.columns_rule(df, "constant", share=2)


def test_rule_correlated_equals_pandas_with_blanks_and_infinite_values():
    rng = np.random.default_rng(3)
    base = rng.normal(size=300)
    cols = {f"c{i}": base * (i + 1) + rng.normal(scale=0.01 * (i + 1), size=300) if i % 2 else rng.normal(size=300) for i in range(12)}
    df = pd.DataFrame(cols)
    df.iloc[rng.integers(0, 300, 40), 1] = np.nan
    df.iloc[rng.integers(0, 300, 30), 3] = np.nan
    df.iloc[5, 5] = np.inf
    ok = df.replace([np.inf, -np.inf], np.nan)
    r = ok.corr(min_periods=5)
    want = {(i, j) for i in range(12) for j in range(i + 1, 12) if abs(r.iloc[i, j]) >= 0.98}
    got = columns.columns_rule(df, "correlated", corr=0.98)["cols"]
    assert want
    gone = {c["c"] for c in got}
    for i, j in want:  # every correlated pair has lost one of its two
        assert i in gone or j in gone


@pytest.mark.full
def test_rule_wide_sheet_is_quick_and_remembered():
    rng = np.random.default_rng(1)
    df = pd.DataFrame(rng.normal(size=(500, 2000)), columns=[f"v{i}" for i in range(2000)])
    df["v1999"] = df["v0"] * 2
    began = time.time()
    out = columns.columns_rule(df, "correlated")
    assert time.time() - began < 2.5 and [c["name"] for c in out["cols"]] == ["v1999"]
    began = time.time()
    for rule in ("constant", "nearly_constant", "mostly_blank"):
        columns.columns_rule(df, rule)
    assert time.time() - began < 2.5
    began = time.time()
    again = columns.columns_rule(df, "correlated")
    assert again == out and time.time() - began < 0.5  # remembered
