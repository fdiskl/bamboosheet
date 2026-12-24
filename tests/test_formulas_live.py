"""Formula columns that stay live, and the ways to see and stop it: freezing, `recalculated`, keeping old values, `effect`."""

import json
import subprocess
import sys
import time

import numpy as np
import pandas as pd
import pytest

from bamboosheet import server as srv
from bamboosheet.codegen import OpError
from bamboosheet.server import make_server
from bamboosheet.session import Session


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def _churn(tmp_path, rows=40):
    rng = np.random.default_rng(5)
    income = np.where(rng.random(rows) < 0.3, np.nan, rng.integers(10, 99, rows).astype(float))
    path = tmp_path / "churn.csv"
    pd.DataFrame({"id": range(rows), "income": income, "age": rng.integers(18, 80, rows)}).to_csv(path, index=False)
    return path, income


def _open(tmp_path, rows=40):
    path, income = _churn(tmp_path, rows)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(path))
    return s, income


def _flag(s):
    return s.add_op("add_column", "churn", {"name": "income_missing", "formula": "=IF(ISBLANK(income),1,0)"})


def _run(script, tmp_path):
    f = tmp_path / "run.py"
    f.write_text(script)
    r = subprocess.run([sys.executable, str(f)], capture_output=True, text=True, cwd=tmp_path, env={"MPLBACKEND": "Agg", "PATH": ""})
    assert r.returncode == 0, r.stderr


def test_filling_a_column_says_which_formula_columns_were_worked_out_again(tmp_path):
    s, income = _open(tmp_path)
    out = _flag(s)
    assert "recalculated" not in out
    gaps = int(np.isnan(income).sum())
    out = s.add_op("fill_missing", "churn", {"cols": [1], "method": "median"})
    assert s.frames()["churn"]["income_missing"].sum() == 0  # live, as designed
    assert out["recalculated"] == [{"sheet": "churn", "col": 3, "name": "income_missing", "changed": gaps}]
    assert out["notice"].startswith(f"income_missing was worked out again: {gaps:,} values changed.")
    s.undo()
    out = s.add_op("set_cells", "churn", {"row": 0, "col": 1, "values": [["50"]]})  # a typed cell is the point of live formulas: not said
    assert "recalculated" not in out and "worked out again" not in (out["notice"] or "")


def test_keep_the_old_values_is_one_action_and_the_script_has_the_formula_at_its_place(tmp_path):
    s, income = _open(tmp_path)
    _flag(s)
    before = len(s.state()["steps"])
    s.add_op("fill_missing", "churn", {"cols": [1], "method": "median"})
    out = s.keep_formula_values()
    df = s.frames()["churn"]
    assert df["income_missing"].tolist() == np.isnan(income).astype(int).tolist() and df["income"].isna().sum() == 0
    assert out["notice"].startswith("income_missing keeps the old values.") and "recalculated" not in out
    assert [x["label"] for x in out["steps"]][before:] == ["Replace formula with values in income_missing", "Fill missing in income with median"]
    text = s.script()
    assert text.index('# fx churn "income_missing" =IF(ISBLANK(income),1,0)') < text.index('# fx churn "income_missing" frozen') < text.index("fillna")
    _run(text, tmp_path)  # standalone: the flag is the real one, there is nothing to recalculate
    out = s.undo()  # one undo goes back to before the fill
    assert len(out["steps"]) == before and s.frames()["churn"]["income"].isna().sum() == int(np.isnan(income).sum())
    out = s.redo()
    assert s.frames()["churn"]["income_missing"].sum() == int(np.isnan(income).sum())
    with pytest.raises(OpError, match="Nothing was worked out again"):
        s.keep_formula_values()


def test_keep_formula_values_only_right_after_the_answer_and_for_chosen_columns(tmp_path):
    s, income = _open(tmp_path)
    with pytest.raises(OpError, match="Nothing was worked out again"):
        s.keep_formula_values()
    _flag(s)
    s.add_op("add_column", "churn", {"name": "old", "formula": "=age + 1"})
    out = s.add_op("replace", "churn", {"cols": [2], "find": "5", "replace": "6", "whole_cell": True})
    assert [r["name"] for r in out.get("recalculated", [])] in ([], ["old"])
    s.undo()
    out = s.add_op("fill_missing", "churn", {"cols": [1], "method": "zero"})
    assert [r["name"] for r in out["recalculated"]] == ["income_missing"]
    s.add_op("sort", "churn", {"by": [0]})
    with pytest.raises(OpError, match="Nothing was worked out again"):
        s.keep_formula_values()  # a later change came in between
    s.undo()
    s.undo()
    out = s.add_op("fill_missing", "churn", {"cols": [1], "method": "zero"})
    with pytest.raises(OpError, match="None of these columns"):
        s.keep_formula_values(cols=[0])
    s.keep_formula_values(cols=[out["recalculated"][0]["col"]])
    assert s.frames()["churn"]["income_missing"].sum() == int(np.isnan(income).sum())


def test_freeze_columns_op_call_undo_and_errors(tmp_path):
    s, income = _open(tmp_path)
    _flag(s)
    with pytest.raises(OpError, match='"income" is not a live formula column'):
        s.add_op("freeze_columns", "churn", {"cols": [1]})
    with pytest.raises(OpError, match="Choose the columns"):
        s.add_op("freeze_columns", "churn", {"cols": []})
    pre = s.op_preview("freeze_columns", "churn", {"cols": [3]})
    assert pre["code"] == '# fx churn "income_missing" frozen' and pre["label"] == "Replace formula with values in income_missing"
    out = s.add_op("freeze_columns", "churn", {"cols": [3]})
    assert [c["formula"] for c in out["sheets"][0]["columns"]] == [None] * 4  # no formula any more
    assert out["effect"]["columns_added"] == [] and out["effect"]["rows_after"] == 40
    with pytest.raises(OpError, match="not a live formula column"):
        s.add_op("freeze_columns", "churn", {"cols": [3]})
    s.add_op("fill_missing", "churn", {"cols": [1], "method": "median"})
    assert s.frames()["churn"]["income_missing"].sum() == int(np.isnan(income).sum())  # the later step did not touch it
    s.undo()
    s.undo()
    assert s.state()["sheets"][0]["columns"][3]["formula"] == "=IF(ISBLANK(income),1,0)"  # back to live
    s.redo()
    # the script reads back as the same document
    text = s.script()
    s2 = Session(cwd=tmp_path, autosave=False)
    path = tmp_path / "doc.py"
    path.write_text(text)
    s2.load_script(path)
    assert s2.script() == text
    s2.add_op("fill_missing", "churn", {"cols": [1], "method": "median"})
    assert s2.frames()["churn"]["income_missing"].sum() == int(np.isnan(income).sum())


def test_frozen_formula_survives_edits_and_replay_of_earlier_steps(tmp_path):
    s, income = _open(tmp_path)
    _flag(s)
    s.add_op("freeze_columns", "churn", {"cols": [3]})
    s.add_op("fill_missing", "churn", {"cols": [1], "method": "median"})
    first = s.state()["steps"][0]["id"]
    s.update_step(first, {"path": str(tmp_path / "churn.csv"), "options": {}})  # the file is read again, all steps run again
    assert s.frames()["churn"]["income_missing"].sum() == int(np.isnan(income).sum())
    s.step_off(s.state()["steps"][2]["id"], True)  # switching the freeze off: the formula is live again, the fill works it out again
    assert s.frames()["churn"]["income_missing"].sum() == 0


def test_set_cells_over_many_rows_says_it(tmp_path):
    s, income = _open(tmp_path, rows=60)
    s.add_op("add_column", "churn", {"name": "twice", "formula": "=age * 2"})
    out = s.add_op("set_cells", "churn", {"row": 0, "col": 2, "values": [[str(30 + i)] for i in range(30)]})
    rec = out["recalculated"]
    assert [r["name"] for r in rec] == ["twice"] and 20 <= rec[0]["changed"] <= 30
    assert "twice was worked out again" in out["notice"]


def test_effect_of_every_op(tmp_path):
    s, income = _open(tmp_path)
    gaps = int(np.isnan(income).sum())
    out = s.add_op("fill_missing", "churn", {"cols": [1], "method": "median"})
    assert out["effect"] == {"sheet": "churn", "rows_before": 40, "rows_after": 40, "columns_added": [], "columns_removed": [],
                             "blanks_before": gaps, "blanks_after": 0}
    out = s.add_op("filter", "churn", {"conditions": [{"col": 2, "op": "gt", "value": 40}]})
    e = out["effect"]
    assert e["rows_before"] == 40 and e["rows_after"] == int((s.frames()["churn"]["age"] > 0).sum()) < 40 and e["blanks_after"] == 0
    out = s.add_op("add_column", "churn", {"name": "x", "formula": "=age/2"})
    assert out["effect"]["columns_added"] == ["x"] and out["effect"]["columns_removed"] == []
    out = s.add_op("delete_columns", "churn", {"cols": [0]})
    assert out["effect"]["columns_removed"] == ["id"]
    out = s.add_op("group", "churn", {"keys": [{"col": 0}], "aggs": [{"col": 1, "fn": "count"}]})
    assert out["effect"]["sheet"] != "churn" and out["effect"]["new_sheet"] is True and out["effect"]["rows_before"] == len(s.frames()["churn"])
    assert out["effect"]["columns_added"] == ["age_count"] and out["effect"]["columns_removed"] == ["age", "x"]
    out = s.add_op("new_sheet", None, {"name": "other"})
    assert out["effect"]["sheet"] == "other" and out["effect"]["new_sheet"] is True and out["effect"]["rows_before"] == 0
    json.dumps(out, allow_nan=False)


@pytest.mark.full
def test_effect_is_cheap_on_a_million_rows(tmp_path):
    rng = np.random.default_rng(1)
    n = 1_000_000
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code('big = pd.DataFrame({"a": np.arange(1_000_000) * 1.5, "b": np.arange(1_000_000) % 7, "c": np.where(np.arange(1_000_000) % 5 == 0, np.nan, 1.0)})')
    s.add_op("fill_missing", "big", {"cols": [2], "method": "zero"})
    for _ in range(2):  # the counts of what did not change are remembered
        df, ns = s.frames()["big"], s._ns
        began = time.perf_counter()
        eff = s._effect(ns, {**ns, "big": df.assign(a=df["a"] + 1)}, "big", None)
        took = time.perf_counter() - began
    assert eff["blanks_before"] == 0 and eff["blanks_after"] == 0 and eff["rows_after"] == n
    assert took < 0.03, took


def test_server_routes_for_freeze_and_keep(tmp_path):
    from tests.test_server import Client  # the same client the server tests use

    s, income = _open(tmp_path)
    server = make_server(s).start()
    c = Client(server)
    try:
        c.ok("op", {"op": "add_column", "sheet": "churn", "params": {"name": "income_missing", "formula": "=IF(ISBLANK(income),1,0)"}})
        out = c.ok("op", {"op": "fill_missing", "sheet": "churn", "params": {"cols": [1], "method": "mean"}})
        assert out["recalculated"][0]["name"] == "income_missing" and out["effect"]["rows_after"] == 40
        out = c.ok("keep_formula_values", {})
        assert s.frames()["churn"]["income_missing"].sum() > 0 and "effect" in out
        st, err, _ = c.api("freeze_columns", {"sheet": "churn", "cols": [3]})
        assert st == 400 and "not a live formula column" in err["error"]
        c.ok("undo", {})
        out = c.ok("freeze_columns", {"sheet": "churn", "cols": [3]})
        assert out["effect"]["rows_before"] == 40
    finally:
        c.conn.close()
        s.close()


def test_effect_blank_counts_are_right_when_a_formula_column_is_worked_out_again(tmp_path):
    # the counts of untouched columns are remembered; a changed or recalculated column must never inherit an old count
    s, income = _open(tmp_path)
    gaps = int(np.isnan(income).sum())
    s.add_op("add_column", "churn", {"name": "twice", "formula": "=income * 2"})
    out = s.add_op("transform", "churn", {"cols": [1], "how": "standardize", "into": "same"})
    assert out["effect"]["blanks_before"] == out["effect"]["blanks_after"] == 2 * gaps
    assert [r["name"] for r in out["recalculated"]] == ["twice"]


# ---- the ops that prepare data for models -----------------------------------------------------------------------------


def _model_doc(tmp_path, rows=300):
    rng = np.random.default_rng(7)
    f = pd.DataFrame({"income": np.where(rng.random(rows) < 0.2, np.nan, rng.normal(50, 10, rows)), "age": rng.integers(18, 80, rows),
                      "city": rng.choice(["a", "b", "c"], rows), "churn": rng.integers(0, 2, rows)})
    f["spend"] = f["age"] * 3 + rng.normal(0, 5, rows)
    f.to_csv(tmp_path / "model.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "model.csv"))
    return s, f


def _model_steps(s):
    s.add_op("add_column", "model", {"name": "twice", "formula": "=income * 2"})
    s.add_op("transform", "model", {"cols": [0], "how": "standardize", "into": "same"})
    s.add_op("transform", "model", {"cols": [1], "how": "rank", "into": "new"})
    s.add_op("encode", "model", {"cols": [2], "how": "frequency"})
    s.add_op("encode", "model", {"cols": [2], "how": "onehot"})
    s.add_op("split_rows", "model", {"method": "random", "parts": {"train": 0.7, "val": 0.15, "test": 0.15}, "seed": 42, "name": "split"})
    s.add_op("sample_rows", "model", {"n": 120, "seed": 1})
    return s.add_op("relation", "model", {"target": 3})


def test_transform_into_the_same_column_works_formulas_out_again_and_can_keep_the_old_values(tmp_path):
    s, f = _model_doc(tmp_path)
    s.add_op("add_column", "model", {"name": "twice", "formula": "=income * 2"})
    out = s.add_op("transform", "model", {"cols": [0], "how": "standardize", "into": "same"})
    got = out["recalculated"]
    assert [r["name"] for r in got] == ["twice"] and got[0]["changed"] == int(f["income"].notna().sum()) and "twice was worked out again" in out["notice"]
    df = s.frames()["model"]
    assert abs(df["income"].mean()) < 1e-9 and df["twice"].equals(df["income"] * 2)
    out = s.keep_formula_values()
    df = s.frames()["model"]
    assert abs(df["income"].mean()) < 1e-9 and np.allclose(df["twice"].dropna(), f["income"].dropna() * 2)  # the old values stayed
    assert [x["label"] for x in out["steps"]][-2].startswith("Replace formula with values")
    out = s.add_op("transform", "model", {"cols": [1], "how": "rank", "into": "new"})  # new columns: nothing is worked out again
    assert "recalculated" not in out and out["effect"]["columns_added"] == ["age_rank"]


def test_new_columns_of_the_model_ops_read_as_percents_and_the_relation_sheet_is_derived(tmp_path):
    s, f = _model_doc(tmp_path)
    out = _model_steps(s)
    view = lambda sheet: {e["col"]: e["format"] for e in s._views.get(sheet, {}).get("formats", [])}
    assert view("model")["age_rank"] == {"kind": "percent", "decimals": 1} and view("model")["city_freq"] == {"kind": "percent", "decimals": 1}
    assert "strength" in view("model_vs_churn") and out["effect"]["sheet"] == "model_vs_churn" and out["effect"]["new_sheet"] is True
    assert out["effect"]["rows_before"] == 120 and out["effect"]["rows_after"] == len(s.frames()["model_vs_churn"])
    assert out["select"] == "model_vs_churn" and [x["name"] for x in out["sheets"]] == ["model", "model_vs_churn"]
    assert next(x for x in out["sheets"] if x["name"] == "model_vs_churn")["stale"] is False
    s.add_op("set_cells", "model", {"row": 0, "col": 1, "values": [["99"]]})  # the source changed: the derived sheet says it is out of date
    assert next(x for x in s.state()["sheets"] if x["name"] == "model_vs_churn")["stale"] is True
    s.refresh("model_vs_churn")
    assert next(x for x in s.state()["sheets"] if x["name"] == "model_vs_churn")["stale"] is False
    assert s.frames()["model_vs_churn"]["column"].tolist()[0] in s.frames()["model"].columns


def test_sample_rows_keeps_row_by_row_formulas_live_and_says_what_stops(tmp_path):
    s, f = _model_doc(tmp_path)
    s.add_op("add_column", "model", {"name": "twice", "formula": "=age * 2"})
    s.add_op("add_column", "model", {"name": "share", "formula": "=age / SUM(age)"})
    out = s.add_op("sample_rows", "model", {"n": 100, "seed": 3})
    cols = {c["name"]: c["formula"] for c in out["sheets"][0]["columns"]}
    assert cols["twice"] == "=age * 2" and cols["share"] is None  # the whole-column formula keeps its values: said, not silent
    assert "share" in out["notice"] and "keeps its values" in out["notice"]
    assert out["effect"]["rows_before"] == 300 and out["effect"]["rows_after"] == 100
    out = s.add_op("sample_rows", "model", {"frac": 0.5, "seed": 3, "shuffle": True})
    assert [c["formula"] for c in out["sheets"][0]["columns"] if c["name"] == "twice"] == ["=age * 2"]


@pytest.mark.full
def test_the_model_steps_run_again_on_a_new_file_and_give_what_the_same_steps_give_there(tmp_path):
    s, f = _model_doc(tmp_path)
    _model_steps(s)
    rng = np.random.default_rng(99)
    rows = 500
    g = pd.DataFrame({"income": np.where(rng.random(rows) < 0.1, np.nan, rng.normal(80, 25, rows)), "age": rng.integers(18, 80, rows),
                      "city": rng.choice(["a", "b", "d"], rows), "churn": rng.integers(0, 2, rows)})  # a new level "d", no "c"
    g["spend"] = g["age"] * 3
    g.to_csv(tmp_path / "next.csv", index=False)
    sid = s.state()["steps"][0]["id"]
    check = s.replace_source_check(sid, str(tmp_path / "next.csv"))
    v = {x["name"]: x for x in check["sheets"][0]["values"]}["city"]  # the one-hot step spells out the levels it saw
    assert check["sheets"][0]["rows_after"] == 500 and v["vanished"] == ["c"] and v["appeared"] == ["d"] and v["used"] == ["c"] and check["problems"] == 1
    out = s.replace_source(sid, str(tmp_path / "next.csv"))
    (tmp_path / "x").mkdir()
    fresh = Session(cwd=tmp_path / "x", autosave=False)
    g.to_csv(tmp_path / "x" / "model.csv", index=False)
    fresh.open(str(tmp_path / "x" / "model.csv"))
    _model_steps(fresh)
    levels = ["city_a", "city_b", "city_c", "city_d"]  # the code of the one-hot step names the levels it saw: "c", not the new "d"
    pd.testing.assert_frame_equal(s.frames()["model"].drop(columns=levels, errors="ignore"), fresh.frames()["model"].drop(columns=levels, errors="ignore"))
    pd.testing.assert_frame_equal(s.frames()["model"][["city_a", "city_b"]], fresh.frames()["model"][["city_a", "city_b"]])
    assert (s.frames()["model"]["city_c"] == 0).all()
    assert list(s.frames()["model_vs_churn"]["column"]) != [] and set(s.frames()["model_vs_churn"]["column"]) <= set(s.frames()["model"].columns)
    z = (g["income"] - g["income"].mean()) / g["income"].std()  # statistics come from the new data, not from the old file
    assert len(s.frames()["model"]) == 120 and np.allclose(s.frames()["model"]["income"], z.loc[s.frames()["model"].index], equal_nan=True)
    assert out["source"]["rows"]["model"] == {"before": 300, "after": 500}
    assert "city_a" in s.frames()["model"].columns and "city_d" not in s.frames()["model"].columns  # the levels it was made for; "d" is said in the notice
    s.undo()
    assert len(s.frames()["model"]) == 120 and "model.csv" in s.script()
