"""Run these steps on a new file: compared before, run as one action, renames written as code, a failing step changes nothing."""

import numpy as np
import pandas as pd
import pytest

from bamboosheet import newfile
from bamboosheet.codegen import OpError
from bamboosheet.server import make_server
from bamboosheet.session import Session


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def _month(tmp_path, name, rows, seed, income="income", regions=("North", "South", "West"), blanks=0.2, age_text=False):
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "id": np.arange(rows),
        income: np.where(rng.random(rows) < blanks, np.nan, rng.integers(1000, 9000, rows).astype(float)),
        "region": rng.choice(list(regions), rows),
        "age": rng.integers(18, 80, rows),
    })
    if age_text:
        df["age"] = df["age"].astype(str) + " y"
    path = tmp_path / name
    df.to_csv(path, index=False)
    return path, df


def _steps(s):
    s.add_op("fill_missing", "march", {"cols": [1], "method": "median"})
    s.add_op("replace", "march", {"cols": [2], "find": "West", "replace": "Western", "whole_cell": True})
    s.add_op("add_column", "march", {"name": "rich", "formula": "=IF(income > 5000, 1, 0)"})
    s.add_op("filter", "march", {"conditions": [{"col": 3, "op": "gt", "value": 30}]})


def _doc(tmp_path):
    path, df = _month(tmp_path, "march.csv", 200, 1)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(path))
    _steps(s)
    return s, path, df


def test_compare_names_missing_new_renamed_changed_kinds_and_values():
    old = pd.DataFrame({"income": [1.0, 2.0], "Region": ["West", "North"], "age": [3, 4], "gone": [1, 2], "kept": ["a", "b"]})
    new = pd.DataFrame({"Income ($)": [1.0, 2.0, 3.0], "Region": ["Western", "North", "East"], "age": ["3 y", "4 y", "5 y"], "extra": [1, 2, 3], "kept": ["a", "b", "c"]})
    got = newfile.compare(old, new, 'march["Region"] = march["Region"].replace("West", "Western")')
    assert got["rows_before"] == 2 and got["rows_after"] == 3
    assert got["renamed"] == [{"old": "income", "new": "Income ($)"}] and got["missing"] == ["gone"] and got["new"] == ["extra"]
    assert got["kind_changed"] == [{"name": "age", "was": "number", "now": "text"}]
    v = {x["name"]: x for x in got["values"]}
    assert list(v) == ["Region"]  # "kept" is not named by a later step
    assert v["Region"]["vanished"] == ["West"] and v["Region"]["appeared"] == ["Western", "East"] and v["Region"]["used"] == ["West"]
    assert got["problems"] == 1 + 1 + 1 + 1 and "Probably renamed" in got["text"] and "3 rows now, 2 before" in got["text"]
    same = newfile.compare(old, old, "")
    assert same["problems"] == 0 and "same" in same["text"]
    other = newfile.compare(pd.DataFrame({"a": [1]}), pd.DataFrame({"a": [1]}).rename(columns={"a": "b"}), "")
    assert other["renamed"] == [{"old": "a", "new": "b"}] or other["missing"] == ["a"]  # one letter alone is not a likeness worth guessing


def test_check_changes_nothing_and_a_replace_runs_all_steps_on_the_new_file(tmp_path):
    s, march, old = _doc(tmp_path)
    april, new = _month(tmp_path, "april.csv", 300, 2)
    sid = s.state()["steps"][0]["id"]
    rev, was = s.rev, s.frames()["march"].copy()
    check = s.replace_source_check(sid, str(april))
    assert s.rev == rev and s.frames()["march"].equals(was)
    assert check["problems"] == 0 and check["sheets"][0]["rows_before"] == 200 and check["sheets"][0]["rows_after"] == 300 and check["rename"] == {}
    n_steps = len(s.state()["steps"])
    out = s.replace_source(sid, str(april))
    assert len(out["steps"]) == n_steps and out["can_undo"]
    got = s.frames()["march"]
    want = new.copy()
    want["income"] = want["income"].fillna(want["income"].median())  # worked out again from the new file
    want["region"] = want["region"].replace("West", "Western")
    want["rich"] = (want["income"] > 5000).astype(int)
    want = want[want["age"] > 30]
    pd.testing.assert_frame_equal(got.reset_index(drop=True), want.reset_index(drop=True), check_dtype=False)
    assert out["source"]["rows"] == {"march": {"before": 200, "after": 300}} and [x["label"] for x in out["source"]["recomputed"]] == [out["steps"][1]["label"]]
    assert "april.csv" in out["notice"] and "300" in out["notice"] and "Medians" in out["notice"]
    assert "april.csv" in s.script() and "march.csv" not in s.script()
    s.undo()  # one action
    assert len(s.frames()["march"]) == len(was) and s.frames()["march"].equals(was)


def test_running_on_a_new_file_with_a_new_sheet_name_is_one_undo(tmp_path):
    s, march, old = _doc(tmp_path)
    april, new = _month(tmp_path, "april.csv", 300, 2)
    sid = s.state()["steps"][0]["id"]
    was = s.frames()["march"].copy()
    out = s.replace_source(sid, str(april), sheet_name="april")
    assert [x["name"] for x in out["sheets"]] == ["april"] and "april" in s.frames() and "march" not in s.frames()
    assert "april.csv" in s.script()
    s.undo()   # the run and the rename are one action
    assert list(s.frames()) == ["march"] and s.frames()["march"].equals(was) and "march.csv" in s.script()
    s.redo()
    assert list(s.frames()) == ["april"]
    # a name that is taken is said, and the run still stands
    s.undo()
    s.add_op("new_sheet", None, {"name": "april", "rows": 2, "cols": 2})
    sid = s.state()["steps"][0]["id"]
    out = s.replace_source(sid, str(april), sheet_name="april")
    assert "keeps the name march" in out["notice"] and "march" in s.frames()


def test_renamed_columns_are_written_as_a_rename_and_the_steps_keep_working(tmp_path):
    s, march, old = _doc(tmp_path)
    may, new = _month(tmp_path, "may.csv", 150, 3, income="Income ($)")
    sid = s.state()["steps"][0]["id"]
    check = s.replace_source_check(sid, str(may))
    sh = check["sheets"][0]
    assert sh["renamed"] == [{"old": "income", "new": "Income ($)"}] and check["rename"] == {"Income ($)": "income"} and check["problems"] == 1
    assert "Probably renamed" in check["text"]
    before = s.state()["steps"]
    with pytest.raises(OpError) as e:  # without the rename step 2 cannot find income: said by step, nothing changed
        s.replace_source(sid, str(may))
    assert "Step 2" in str(e.value) and "does not work on the new file" in str(e.value) and "nothing was changed" in str(e.value)
    assert s.state()["steps"] == before and len(s.frames()["march"]) == int((old["age"] > 30).sum())
    out = s.replace_source(sid, str(may), rename=check["rename"])
    assert 'march = march.rename(columns={"Income ($)": "income"})' in out["steps"][0]["code"]
    df = s.frames()["march"]
    assert "income" in df.columns and "Income ($)" not in df.columns and df["income"].isna().sum() == 0 and len(df) == int((new["age"] > 30).sum())
    again = s.update_step(sid, {"path": str(may), "options": {}, "rename": check["rename"]})  # the settings carry the rename
    assert 'rename(columns={"Income ($)": "income"})' in again["steps"][0]["code"]
    s2 = Session(cwd=tmp_path, autosave=False)  # the script runs as written
    f = tmp_path / "doc.py"
    f.write_text(s.script())
    s2.load_script(f)
    pd.testing.assert_frame_equal(s2.frames()["march"], s.frames()["march"])


def test_errors_are_sentences_and_leave_the_document_alone(tmp_path):
    s, march, old = _doc(tmp_path)
    sid, second = s.state()["steps"][0]["id"], s.state()["steps"][1]["id"]
    april, _ = _month(tmp_path, "april.csv", 50, 4)
    with pytest.raises(OpError, match="did not open a file"):
        s.replace_source_check(second, str(april))
    with pytest.raises(OpError, match="There is no file"):
        s.replace_source(sid, str(tmp_path / "none.csv"))
    with pytest.raises(OpError, match="Choose the new file"):
        s.replace_source_check(sid, "")
    with pytest.raises(OpError, match='no column "zip"'):
        s.replace_source(sid, str(april), rename={"zip": "income"})
    with pytest.raises(OpError, match='already has a column "age"'):
        s.replace_source(sid, str(april), rename={"id": "age"})
    with pytest.raises(OpError, match="must map each"):
        s.replace_source(sid, str(april), rename={"id": 3})
    assert len(s.frames()["march"]) == int((old["age"] > 30).sum()) and "march.csv" in s.script()
    s.goto(1)
    with pytest.raises(OpError):
        s.replace_source(second, str(april))


def test_values_and_kinds_of_the_new_file_are_named_before_anything_runs(tmp_path):
    s, march, old = _doc(tmp_path)
    sid = s.state()["steps"][0]["id"]
    june, _ = _month(tmp_path, "june.csv", 120, 5, regions=("North", "South", "Westside"), age_text=True)
    check = s.replace_source_check(sid, str(june))
    sh = check["sheets"][0]
    assert sh["kind_changed"] == [{"name": "age", "was": "number", "now": "text"}]
    v = {x["name"]: x for x in sh["values"]}
    assert v["region"]["vanished"] == ["West"] and v["region"]["appeared"] == ["Westside"] and v["region"]["used"] == ["West"]
    assert check["problems"] == 2 and "was number, now text" in check["text"] and '"West" is gone' in check["text"]


def test_excel_with_two_sheets_and_the_server_routes(tmp_path):
    from tests.test_server import Client

    def book(name, seed, shift):
        rng = np.random.default_rng(seed)
        with pd.ExcelWriter(tmp_path / name) as w:
            pd.DataFrame({"a": rng.integers(0, 9, 30), "b": rng.integers(0, 9, 30)}).to_excel(w, sheet_name="One", index=False)
            pd.DataFrame({"c" + shift: rng.integers(0, 9, 20)}).to_excel(w, sheet_name="Two", index=False)
        return tmp_path / name

    first, second = book("a.xlsx", 1, ""), book("b.xlsx", 2, "x")
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(first))
    s.add_op("add_column", "a_One", {"name": "d", "formula": "=a + b"})
    sid = s.state()["steps"][0]["id"]
    server = make_server(s).start()
    c = Client(server)
    try:
        check = c.ok("replace_source_check", {"id": sid, "path": str(second)})
        names = {x["sheet"]: x for x in check["sheets"]}
        assert names["a_Two"]["renamed"] == [{"old": "c", "new": "cx"}] and names["a_One"]["problems"] == 0 and check["rename"] == {"cx": "c"}
        out = c.ok("replace_source", {"id": sid, "path": str(second), "rename": check["rename"]})
        assert out["steps"][0]["code"].count(".rename(columns=") == 1  # only the sheet that has the column
        assert list(s.frames()["a_Two"].columns) == ["c"] and len(s.frames()["a_One"]) == 30 and "d" in s.frames()["a_One"].columns
        st, err, _ = c.api("replace_source", {"id": sid})
        assert st == 400 and "path" in err["error"]
    finally:
        c.conn.close()
        s.close()
