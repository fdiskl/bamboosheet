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
    assert sh["renamed"] == [{"old": "income", "new": "Income ($)"}] and check["rename"] == {"march": {"Income ($)": "income"}} and check["problems"] == 1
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
        assert names["a_Two"]["renamed"] == [{"old": "c", "new": "cx"}] and names["a_One"]["problems"] == 0 and check["rename"] == {"a_Two": {"cx": "c"}}
        out = c.ok("replace_source", {"id": sid, "path": str(second), "rename": check["rename"]})
        assert out["steps"][0]["code"].count(".rename(columns=") == 1  # only the sheet that has the column
        assert list(s.frames()["a_Two"].columns) == ["c"] and len(s.frames()["a_One"]) == 30 and "d" in s.frames()["a_One"].columns
        st, err, _ = c.api("replace_source", {"id": sid})
        assert st == 400 and "path" in err["error"]
    finally:
        c.conn.close()
        s.close()


def test_missing_columns_come_with_their_kind_the_steps_that_use_them_and_the_guess():
    old = pd.DataFrame({"quantity": [1, 2], "note": ["a", "b"], "region": ["x", "y"]})
    new = pd.DataFrame({"qty": [1, 2], "member": ["a", "b"], "region": ["x", "y"]})
    steps = [(2, 'sheet["total"] = sheet["quantity"] * 2'), (3, 'sheet = sheet.sort_values("region")')]
    got = newfile.compare(old, new, "\n".join(c for _, c in steps), steps)
    g = {x["name"]: x for x in got["gone"]}
    assert g["quantity"] == {"name": "quantity", "kind": "number", "guess": "qty", "used_in": [2]}
    assert g["note"]["guess"] is None and g["note"]["used_in"] == []
    assert [x["name"] for x in got["came"]] == ["qty", "member"] and got["came"][0]["kind"] == "number"
    assert got["problems"] == 1 + 0   # "note" is gone but no step uses it: no problem; the guess is one to look at
    left = newfile.compare(old, new.rename(columns={"qty": "z1"}), "\n".join(c for _, c in steps), steps)
    assert left["gone"][0]["guess"] is None and left["problems"] == 1


@pytest.mark.parametrize("was,now", [("qty", "quantity"), ("cust_id", "customer_id")] + [pytest.param(*p, marks=pytest.mark.full) for p in (
    ("Amt", "amount"), ("Cust No", "customer_number"), ("desc", "Description"), ("addr", "Address"), ("dept", "Department"), ("tel", "Phone"), ("order_nr", "OrderNumber"))])
def test_common_short_forms_are_guessed_in_both_directions_when_the_kind_fits(was, now):
    for a, b in ((was, now), (now, was)):
        got = newfile.compare(pd.DataFrame({a: [1, 2], "keep": [1, 2]}), pd.DataFrame({b: [1, 2], "keep": [1, 2]}), "")
        assert got["renamed"] == [{"old": a, "new": b}], (a, b)
    text_old = pd.DataFrame({was: ["a", "b"]})
    assert newfile.compare(text_old, pd.DataFrame({now: [1, 2]}), "")["renamed"] == []   # a number cannot stand for text


def test_a_short_form_is_not_guessed_when_two_columns_could_be_meant():
    old = pd.DataFrame({"tel": [1, 2]})
    new = pd.DataFrame({"phone": [1, 2], "telephone": [3, 4]})
    got = newfile.compare(old, new, "")
    assert got["renamed"] == [] and got["gone"][0]["guess"] is None and [x["name"] for x in got["came"]] == ["phone", "telephone"]   # the person chooses
    far = newfile.compare(pd.DataFrame({"no": [1]}), pd.DataFrame({"north": [1]}), "")
    assert far["renamed"] == []


def test_a_step_that_ignores_capitals_does_not_call_a_value_gone_that_is_there_in_other_letters(tmp_path):
    s, march, _ = _doc(tmp_path)
    s.add_op("filter", "march", {"conditions": [{"col": 2, "op": "eq", "value": "North"}]})   # no match_case: compares in lower case
    code = s.script()
    assert '.str.lower() == "north"' in code
    sid = s.state()["steps"][0]["id"]
    old = pd.DataFrame({"region": ["North", "South", "West"]})
    folded = 'march = march[march["region"].str.lower() == "north"]'
    got = newfile.compare(old, pd.DataFrame({"region": ["north", "South", "West"]}), folded)
    assert got["problems"] == 0 and not got["values"]                    # "north" still finds the rows
    gone = newfile.compare(old, pd.DataFrame({"region": ["Nord", "South", "West"]}), folded)
    assert gone["values"][0]["used"] == ["North"] and gone["problems"] == 1   # the code says "north": the value in the file is "North"
    exact = newfile.compare(old, pd.DataFrame({"region": ["north", "South", "West"]}), 'march = march[march["region"] == "North"]')
    assert exact["values"][0]["used"] == ["North"]                       # a step that tells capitals apart does
    both = newfile.compare(old, pd.DataFrame({"region": ["NORTH", "South", "West"]}), 'x = march["region"].str.contains("North", case=False)')
    assert both["problems"] == 0
    # through the session as well: a new file with another spelling
    june = tmp_path / "june.csv"
    df = pd.read_csv(tmp_path / "march.csv")
    df["region"] = df["region"].str.lower()
    df.to_csv(june, index=False)
    check = s.replace_source_check(sid, str(june))
    said = [v for v in check["sheets"][0]["values"] if v["name"] == "region"]
    assert all("North" not in v["used"] for v in said)


@pytest.mark.full
def test_a_second_run_on_a_third_file_works_with_the_name_the_steps_use(tmp_path):
    def sheet(name, qty):
        df = pd.DataFrame({"id": [1, 2, 3], qty: [5, 6, 7], "region": ["a", "b", "c"]})
        df.to_csv(tmp_path / name, index=False)
        return tmp_path / name

    jan, feb, mar, apr = sheet("jan.csv", "quantity"), sheet("feb.csv", "qty"), sheet("mar.csv", "quantity"), sheet("apr.csv", "Qty")
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(jan))
    s.add_op("add_column", "jan", {"name": "double", "formula": "=quantity * 2"})
    sid = s.state()["steps"][0]["id"]
    check = s.replace_source_check(sid, str(feb))
    assert check["rename"] == {"jan": {"qty": "quantity"}}
    s.replace_source(sid, str(feb), rename=check["rename"])
    assert 'rename(columns={"qty": "quantity"})' in s.state()["steps"][0]["code"]
    third = s.replace_source_check(sid, str(mar))     # "quantity" again: nothing to do
    assert third["rename"] == {} and third["problems"] == 0
    s.replace_source(sid, str(mar))
    assert "rename" not in s.state()["steps"][0]["code"] and list(s.frames()["jan"]["double"]) == [10, 12, 14]
    fourth = s.replace_source_check(sid, str(apr))
    assert fourth["rename"] == {"jan": {"Qty": "quantity"}}    # only another spelling
    s.replace_source(sid, str(apr), rename=fourth["rename"])
    f = tmp_path / "out.py"
    f.write_text(s.script())
    s2 = Session(cwd=tmp_path, autosave=False)
    s2.load_script(f)
    pd.testing.assert_frame_equal(s2.frames()["jan"], s.frames()["jan"])
    s.undo()
    assert "rename" not in s.state()["steps"][0]["code"] and "mar.csv" in s.script()


def _two_sheets(tmp_path, name, one, two):
    with pd.ExcelWriter(tmp_path / name) as w:
        pd.DataFrame({"id": [1, 2], one: [10, 20]}).to_excel(w, sheet_name="Orders", index=False)
        pd.DataFrame({"id": [1, 2, 3], two: [7, 8, 9]}).to_excel(w, sheet_name="Boxes", index=False)
    return tmp_path / name


@pytest.mark.full
def test_the_same_new_name_can_stand_for_another_column_in_each_sheet(tmp_path):
    first, second = _two_sheets(tmp_path, "a.xlsx", "quantity", "pieces"), _two_sheets(tmp_path, "b.xlsx", "qty", "qty")
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(first))
    s.add_op("add_column", "a_Orders", {"name": "double", "formula": "=quantity * 2"})
    s.add_op("add_column", "a_Boxes", {"name": "half", "formula": "=pieces / 2"})
    sid, before = s.state()["steps"][0]["id"], s.script()
    chosen = {"a_Orders": {"qty": "quantity"}, "a_Boxes": {"qty": "pieces"}}
    out = s.replace_source(sid, str(second), rename=chosen)
    code = out["steps"][0]["code"]
    assert 'a_Orders = a_Orders.rename(columns={"qty": "quantity"})' in code and 'a_Boxes = a_Boxes.rename(columns={"qty": "pieces"})' in code
    assert list(s.frames()["a_Orders"]["double"]) == [20, 40] and list(s.frames()["a_Boxes"]["half"]) == [3.5, 4.0, 4.5]
    assert out["steps"][0]["params"]["rename"] == chosen  # what the settings of the step keep
    f = tmp_path / "out.py"
    f.write_text(s.script())
    s2 = Session(cwd=tmp_path, autosave=False)
    s2.load_script(f)
    for n in ("a_Orders", "a_Boxes"):
        pd.testing.assert_frame_equal(s2.frames()[n], s.frames()[n])
    s.undo()
    assert s.script() == before
    s.redo()
    again = s.update_step(sid, out["steps"][0]["params"])  # the settings of the step made again
    assert again["steps"][0]["code"] == code


def test_a_rename_for_one_sheet_leaves_the_same_name_in_the_other_alone(tmp_path):
    first, second = _two_sheets(tmp_path, "a.xlsx", "quantity", "qty"), _two_sheets(tmp_path, "b.xlsx", "qty", "qty")
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(first))
    sid = s.state()["steps"][0]["id"]
    check = s.replace_source_check(sid, str(second))
    assert check["rename"] == {"a_Orders": {"qty": "quantity"}}
    s.replace_source(sid, str(second), rename=check["rename"])
    assert list(s.frames()["a_Orders"].columns) == ["id", "quantity"] and list(s.frames()["a_Boxes"].columns) == ["id", "qty"]


def test_wrong_renames_per_sheet_are_said_and_nothing_changes(tmp_path):
    first, second = _two_sheets(tmp_path, "a.xlsx", "quantity", "pieces"), _two_sheets(tmp_path, "b.xlsx", "qty", "count")
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(first))
    sid, before = s.state()["steps"][0]["id"], s.script()
    for rename, words in [({"a_Nope": {"qty": "quantity"}}, 'no sheet "a_Nope"'), ({"a_Orders": {"count": "quantity"}}, 'no column "count"'),
                          ({"a_Orders": {"qty": "id"}}, 'already has a column "id"'), ({"a_Orders": {"qty": "x", "id": "x"}}, "cannot stand for the same"),
                          ({"a_Orders": {"qty": 3}}, "must map each"), ({"a_Orders": {"qty": "x"}, "id": "y"}, "must map each")]:
        with pytest.raises(OpError, match=words):
            s.replace_source(sid, str(second), rename=rename)
        assert s.script() == before


def test_a_rename_without_the_sheets_still_holds_for_every_sheet_that_has_the_column(tmp_path):
    first, second = _two_sheets(tmp_path, "a.xlsx", "quantity", "pieces"), _two_sheets(tmp_path, "b.xlsx", "qty", "count")
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(first))
    s.replace_source(s.state()["steps"][0]["id"], str(second), rename={"qty": "quantity", "count": "pieces"})  # steps saved before keep this form
    assert "quantity" in s.frames()["a_Orders"] and "pieces" in s.frames()["a_Boxes"]
