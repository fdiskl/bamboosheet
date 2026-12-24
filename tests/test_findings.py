"""Problems found by trying the app as a real user: each test failed before the fix."""

import numpy as np
import pandas as pd
import pytest

from bamboosheet.codegen import OpError
from bamboosheet.session import Session



@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def _plants(tmp_path):
    pd.DataFrame({"a": [1, 2, 3], "b": [3, 1, 2], "plants": ["x", "y", "x"]}).to_csv(tmp_path / "plants.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "plants.csv"))
    return s


# ---- 1. a sheet renamed: charts, saves and their settings follow

def test_sheet_rename_charts_follow_and_undo_redo(tmp_path):
    s = _plants(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "plants", "x": 0, "y": 1})
    s.add_chart({"kind": "bar", "sheet": "plants", "x": 2, "y": [0]})  # a column and a text called plants stay
    cid = s.state()["charts"][0]["id"]
    st = s.add_op("rename_sheet", "plants", {"name": "plants_april"})
    for c in st["charts"]:
        assert "plants_april" in c["code"] and "plants[" not in c["code"].replace("plants_april[", "") and "plants.groupby" not in c["code"]
        assert c["params"]["sheet"] == "plants_april"
        assert "image" in s.render_chart(c["id"])
    assert 'groupby("plants"' in st["charts"][1]["code"]  # the column called plants is untouched
    s.update_chart(cid, st["charts"][0]["params"])  # the settings still build the chart
    assert "image" in s.render_chart(cid)
    st = s.undo()
    st = s.undo()  # the chart update, then the rename
    assert all("plants_april" not in c["code"] for c in st["charts"]) and "image" in s.render_chart(cid)
    st = s.redo()
    st = s.redo()
    assert all("plants_april" in c["code"] for c in st["charts"]) and "image" in s.render_chart(cid)
    out = tmp_path / "x.xlsx"
    s.export_xlsx(str(out))
    # the script as written runs, charts included
    script = s.script()
    s2 = Session(cwd=tmp_path, autosave=False)
    p = tmp_path / "doc.py"
    p.write_text(script)
    s2.open(str(p))
    assert all("image" in s2.render_chart(c["id"]) for c in s2.state()["charts"])


def test_sheet_rename_leaves_strings_and_other_names_alone():
    from bamboosheet.session import _rename_in_code

    code = 'ax.scatter(plants["plants"], plants.plants, plants_2["a"], label="plants")\nplants = 3\nprint(plants_x)'
    out = _rename_in_code(code, "plants", "april")
    assert out == 'ax.scatter(april["plants"], april.plants, plants_2["a"], label="plants")\napril = 3\nprint(plants_x)'
    assert _rename_in_code("this is not python (", "plants", "april") == "this is not python ("


def test_new_file_with_a_new_sheet_name_keeps_the_chart_working(tmp_path):
    s = _plants(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "plants", "x": 0, "y": 1})
    pd.DataFrame({"a": [4, 5], "b": [1, 2], "plants": ["q", "r"]}).to_csv(tmp_path / "plants_april.csv", index=False)
    sid = s.state()["steps"][0]["id"]
    s.replace_source(sid, str(tmp_path / "plants_april.csv"))
    st = s.add_op("rename_sheet", "plants", {"name": "plants_april"})
    assert "image" in s.render_chart(st["charts"][0]["id"])
    assert list(s.frames()) == ["plants_april"] and len(s.frames()["plants_april"]) == 2


def test_formulas_and_views_follow_a_sheet_rename(tmp_path):
    s = _plants(tmp_path)
    s.add_op("add_column", "plants", {"name": "c", "formula": "=a + b"})
    st = s.add_op("rename_sheet", "plants", {"name": "april"})
    s.add_op("set_cells", "april", {"row": 0, "col": 0, "values": [["10"]]})
    assert s.frames()["april"]["c"].tolist() == [13, 3, 5]
    s.undo(); s.undo()
    assert "plants" in s.frames() and s.frames()["plants"]["c"].tolist() == [4, 3, 5]


def test_editing_the_rename_step_moves_the_chart_and_the_export_keeps_it(tmp_path):
    import openpyxl

    s = _plants(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "plants", "x": 0, "y": 1})
    s.add_op("rename_sheet", "plants", {"name": "april"})
    sid = s.state()["steps"][-1]["id"]
    st = s.update_step(sid, {"name": "may"})
    assert "may[" in st["charts"][0]["code"] and st["charts"][0]["params"]["sheet"] == "may"
    assert "image" in s.render_chart(st["charts"][0]["id"])
    out = tmp_path / "c.xlsx"
    answer = s.export_xlsx(str(out))
    assert [c["as"] for c in answer["charts"]] == ["excel"]  # drawn, not left out
    assert len(openpyxl.load_workbook(out)["Charts"]._charts) == 1


# ---- 9. spelling variants: the most frequent, on a tie the capitalised one

def test_best_spelling_is_the_most_frequent_then_the_capitalised():
    from bamboosheet import messy

    assert messy._best([("schulz", 3), ("Schulz", 3)]) == "Schulz"
    assert messy._best([("Schulz", 2), ("schulz", 30)]) == "schulz"  # the lowercase one is the common one: kept
    sure = {"Schulz", "schulz"}
    assert messy._best([("Schulz", 5), ("schulze", 5), ("schulz", 1)], sure) == "Schulz"  # not the longer lowercase one
    s = pd.Series(["Schulz"] * 5 + ["schulze"] * 5 + ["Schultz"] * 2 + ["schulz"])
    assert [g["best"] for g in messy.similar_groups(s)] == ["Schulz"]


# ---- 2. a total line under the data

def _ids(df, **kw):
    from bamboosheet import messy

    return [x["id"] for x in messy.suggest(df, **kw)]


def test_footer_with_blank_keys_numbers_as_text_and_empty_lines_after_it_is_found():
    base = pd.DataFrame({"Customer": ["A", "B", "C", "D"], "Region": ["N", "S", "E", "N"], "Qty": [1, 2, 3, 4]})
    foot = pd.concat([base, pd.DataFrame({"Customer": ["Total"], "Region": [None], "Qty": [10]})], ignore_index=True)
    assert "total_row" in _ids(foot)
    texty = foot.assign(Qty=["1", "2", "3", "4", "1.010,50"])  # an export that writes every number as text
    assert "total_row" in _ids(texty)
    blank_after = pd.concat([foot, pd.DataFrame({"Customer": [None, None], "Region": [None, None], "Qty": [None, None]})], ignore_index=True)
    from bamboosheet import messy

    sug = [x for x in messy.suggest(blank_after) if x["id"] == "total_row"][0]
    assert sug["params"] == {"row0": 4, "row1": 4} and sug["op"] == "delete_rows"
    assert "total_row" in _ids(foot.assign(Customer=foot["Customer"].str.upper().where(foot["Customer"] == "Total", foot["Customer"])).rename(columns={"Customer": "Kunde"}))


def test_no_false_alarm_for_ordinary_data():
    people = pd.DataFrame({"name": ["Ann", "Bob", "Totally", "Total Recall"], "n": [1, 2, 3, 4]})  # words that only start with it
    assert "total_row" not in _ids(people)
    mid = pd.DataFrame({"name": ["A", "Total", "C", "D"], "n": [1, 2, 3, 4]})  # a total in the middle is data
    assert "total_row" not in _ids(mid)
    only_text = pd.DataFrame({"name": ["A", "B", "C", "Total"], "note": ["x", "y", "z", "w"]})
    assert "total_row" not in _ids(only_text)
    short = pd.DataFrame({"name": ["A", "Total"], "n": [1, 1]})
    assert "total_row" not in _ids(short)
    assert "total_row" not in _ids(pd.DataFrame({"name": ["A", "B", "C", None], "n": [1, 2, 3, None]}))


def test_total_row_of_a_pivot_with_totals_is_not_offered_for_removal(tmp_path):
    pd.DataFrame({"Region": list("NSEWNSEW"), "Item": list("aabbaabb"), "Qty": range(1, 9)}).to_csv(tmp_path / "d.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "d.csv"))
    s.add_op("pivot", "d", {"rows": [{"col": 0}], "values": [{"col": 2, "fn": "sum"}], "totals": True})
    made = [n for n in s.frames() if n != "d"][0]
    assert s.frames()[made].iloc[-1, 0] == "Total"
    assert "total_row" not in [x["id"] for x in s.suggestions(made)["suggestions"]]
    s.add_op("pivot", "d", {"rows": [{"col": 0}], "values": [{"col": 2, "fn": "sum"}], "totals": False})
    plain = [n for n in s.frames() if n not in ("d", made)][0]
    assert "total_row" not in [x["id"] for x in s.suggestions(plain)["suggestions"]]  # it has no total row at all
    # the same data written as a source file with a footer is flagged on the source sheet
    (tmp_path / "e.csv").write_text("Region,Item,Qty\nN,a,1\nS,a,2\nE,b,3\nW,b,4\nTotal,,10\n")
    s.open(str(tmp_path / "e.csv"))
    assert "total_row" in [x["id"] for x in s.suggestions("e")["suggestions"]]


# ---- 3. inserted rows keep whole-number row labels; a formula column fills in when its cells are typed

def _menge(tmp_path):
    pd.DataFrame({"Artikel": list("abcdefghi"), "Menge": range(1, 10), "Preis": [1.5] * 9}).to_csv(tmp_path / "m.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "m.csv"))
    s.add_op("add_column", "m", {"name": "Summe", "formula": "=Menge * Preis"})
    return s


def test_inserted_row_after_a_filter_gets_a_new_whole_number_and_formula_fills_in_when_typed(tmp_path):
    s = _menge(tmp_path)
    s.add_op("filter", "m", {"conditions": [{"col": 1, "op": "gt", "value": 2}]})
    st = s.add_op("insert_rows", "m", {"at": 2, "count": 2})
    m = s.frames()["m"]
    assert m.index.tolist() == [2, 3, 9, 10, 4, 5, 6, 7, 8] and pd.api.types.is_integer_dtype(m.index)
    assert m["Summe"].isna().tolist()[2:4] == [True, True]  # honest: nothing to multiply yet
    assert st["steps"][-1]["code"].count("index.max()") == 2 and "set_axis" not in st["steps"][-1]["code"]
    s.add_op("set_cells", "m", {"row": 2, "col": 1, "values": [["4", "2"]]})
    m = s.frames()["m"]
    assert m.loc[9, "Summe"] == 8 and pd.isna(m.loc[10, "Summe"]) and m.index.tolist() == [2, 3, 9, 10, 4, 5, 6, 7, 8]
    s.undo(); s.undo()
    assert s.frames()["m"].index.tolist() == [2, 3, 4, 5, 6, 7, 8]
    s.redo(); s.redo()
    assert s.frames()["m"].loc[9, "Summe"] == 8
    again = Session(cwd=tmp_path, autosave=False)  # the script runs as written
    (tmp_path / "doc.py").write_text(s.script())
    again.open(str(tmp_path / "doc.py"))
    pd.testing.assert_frame_equal(again.frames()["m"], s.frames()["m"])



# ---- 4. "3,50" typed into a number column: the warning carries what to offer instead

def test_comma_number_is_read_only_when_unambiguous():
    from bamboosheet.ops import comma_number

    assert comma_number("3,50") == "3.50" and comma_number(" 0,5 ") == "0.5" and comma_number("-3,5") == "-3.5"
    assert comma_number("1.234,56") == "1234.56" and comma_number("1 234,50") == "1234.50" and comma_number("1.234.567") == "1234567"
    for no in ("1,234", "12,345", "3.50", "abc", "3,5,0", "", "3,", ",5", "1,2345,6", None):
        assert comma_number(no) is None, no


def test_typed_decimal_comma_gets_an_offer_and_nothing_is_converted_by_itself(tmp_path):
    s = _menge(tmp_path)
    st = s.add_op("set_cells", "m", {"row": 1, "col": 2, "values": [["3,50"]]})
    assert st["notice"] and "no longer a number column" in st["notice"]
    assert s.frames()["m"]["Preis"].tolist()[1] == "3,50"  # stored as typed
    offer = st["offer"]
    assert offer["kind"] == "decimal_comma" and offer["label"] == "Use 3.50 instead" and offer["sheet"] == "m" and offer["undo_first"] is True
    assert offer["cells"] == [{"row": 1, "col": 2, "typed": "3,50", "use": "3.50", "number": 3.5}]
    assert offer["op"] == "set_cells" and offer["params"] == {"row": 1, "col": 2, "values": [["3.50"]]}
    s.undo()  # what the page does: take the text back and do the edit again with the point
    st = s.add_op(offer["op"], offer["sheet"], offer["params"])
    assert "offer" not in st and not st["notice"]
    assert s.frames()["m"]["Preis"].tolist()[1] == 3.5 and s.frames()["m"]["Summe"].tolist()[1] == 7.0
    assert str(s.frames()["m"]["Preis"].dtype) == "float64"


def test_ambiguous_or_ordinary_edits_get_no_offer(tmp_path):
    s = _menge(tmp_path)
    st = s.add_op("set_cells", "m", {"row": 0, "col": 2, "values": [["1,234"]]})
    assert s.frames()["m"]["Preis"].tolist()[0] == 1234 and "offer" not in st  # read as a thousand separator, like Excel, and not warned about
    st = s.add_op("set_cells", "m", {"row": 1, "col": 2, "values": [["abc"]]})
    assert st["notice"] and "offer" not in st
    st = s.add_op("set_cells", "m", {"row": 2, "col": 0, "values": [["3,50"]]})  # a text column: nothing is wrong
    assert "offer" not in st
    st = s.add_op("set_cells", "m", {"row": 3, "col": 2, "values": [["5"]]})
    assert "offer" not in st


# ---- 5. find and replace in number columns matches whole cells, and says so

def test_replace_minus_999_in_a_number_column_and_in_a_mixed_selection(tmp_path):
    pd.DataFrame({"t": [-999.0, 2.5, -999.0], "name": ["a-999b", "-999", "x"], "n": [1, -999, 3]}).to_csv(tmp_path / "w.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "w.csv"))
    pre = s.op_preview("replace", "w", {"cols": [0], "find": "-999", "replace": ""}, result=True)
    assert pre["code"] == 'w["t"] = w["t"].replace(-999, np.nan)' and "exactly -999" in pre["notice"]
    s.add_op("replace", "w", {"cols": [0], "find": "-999", "replace": ""})
    assert s.frames()["w"]["t"].isna().tolist() == [True, False, True]
    # a mixed selection: the text column is still searched for the part, the number column by whole cells
    st = s.add_op("replace", "w", {"cols": [1, 2], "find": "-999", "replace": "0"})
    w = s.frames()["w"]
    assert w["name"].tolist() == ["a0b", "0", "x"] and w["n"].tolist() == [1, 0, 3]
    assert "exactly -999" in st["notice"] and "text in the other columns" in st["notice"]
    # without a selection only the text columns are searched, as before
    s.add_op("replace", "w", {"find": "x", "replace": "y"})
    assert s.frames()["w"]["name"].tolist() == ["a0b", "0", "y"]
    st = s.add_op("replace", "w", {"cols": [1], "find": "0", "replace": "z"})
    assert not st["notice"]
    with pytest.raises(OpError, match="cannot"):
        s.add_op("replace", "w", {"cols": [0], "find": "abc", "replace": "1"})  # text that is no number cannot be in a number column


# ---- 6. a column name with a space in a formula

def test_formula_names_the_column_when_brackets_are_missing_or_quotes_are_used():
    from bamboosheet import formula

    df = pd.DataFrame({"Qty": [1, 2], "Unit Price": [1.5, 2.5], "Preis (EUR)": [1, 2], "Name": ["a", "b"]})
    asked = {
        "=Qty * Unit Price": "Column names with spaces go in square brackets: [Unit Price].",
        "=Qty * unit price": "Column names with spaces go in square brackets: [Unit Price].",
        "=Qty * Preis (EUR)": "[Preis (EUR)]",
        '=Qty * "Unit Price"': "[Unit Price]",
        "=Qty * `Unit Price`": "[Unit Price]",
        "=Qty * 'Unit Price'": "[Unit Price]",
        "=Qty * Unit Prise": "Did you mean [Unit Price]?",
    }
    for text, said in asked.items():
        for fn in (formula.translate, formula.translate_value):
            with pytest.raises(OpError) as e:
                fn(text, df, "d")
            assert said in str(e.value), (text, str(e.value))
    assert formula.translate("=Qty * [Unit Price]", df, "d") == 'd["Qty"] * d["Unit Price"]'
    assert formula.translate('=IF(Name = "Unit Price", 1, 0)', df, "d")  # a text that happens to be a column name is fine
    with pytest.raises(OpError, match="Did not expect"):  # nothing to name: the old words
        formula.translate("=Qty Name2", df, "d")


# ---- 7. no code words in what a person reads

def test_messages_use_the_words_on_the_screen():
    import re

    from bamboosheet import charts

    df = pd.DataFrame({"city": ["Rome", "Oslo", "Total"], "n": [1, 2, 3]})
    g = charts.build({"kind": "bar", "sheet": "d", "x": 0, "y": [1], "agg": "sum"}, {"d": df})
    assert 'Tick "Leave out a row or column that is a total"' in (g.drawn or "")
    only = pd.DataFrame({"city": ["Total", "Total"], "n": [1, 2]})
    with pytest.raises(OpError) as e:
        charts.build({"kind": "bar", "sheet": "d", "x": 0, "y": [1], "agg": "sum", "skip_totals": True}, {"d": only})
    assert 'Untick "Leave out a row or column that is a total"' in str(e.value) and "skip_totals" not in str(e.value)
    window = pd.DataFrame({"a": [1.0, 2, 3, 4]})
    from bamboosheet import ops

    g = ops.build("running", "d", {"col": 0, "how": "mean", "window": 3}, {"d": window})
    assert g.notice and not re.search(r"[a-z]+_[a-z]+", g.notice)


# ---- 8. the check before running on a new file: dates and ids are not "gone" one by one

def test_compare_does_not_report_every_date_but_keeps_named_values_prominent():
    from bamboosheet import newfile

    march = pd.DataFrame({"Day": [f"2024-03-{d:02d}" for d in range(1, 29)], "Id": [f"A{i}" for i in range(28)],
                          "Status": ["open", "done", "late", "done"] * 7, "Region": ["North", "South", "West", "East"] * 7})
    april = pd.DataFrame({"Day": [f"2024-04-{d:02d}" for d in range(1, 29)], "Id": [f"B{i}" for i in range(28)],
                          "Status": ["open", "done", "closed", "done"] * 7, "Region": ["North", "South", "Central", "East"] * 7})
    later = 'x = d[d["Day"] == "2024-03-05"]\nd = d[d["Id"] != "A3"]\nd["Status"] = d["Status"].replace("late", "slow")\nd[d["Region"] == "West"]'
    got = newfile.compare(march, april, later)
    by = {v["name"]: v for v in got["values"]}
    assert by["Day"]["vanished"] == ["2024-03-05"] and by["Day"]["appeared"] == [] and by["Day"]["used"] == ["2024-03-05"]
    assert by["Id"]["vanished"] == ["A3"] and by["Id"]["appeared"] == [] and by["Id"]["n_vanished"] == 1
    assert by["Status"]["vanished"] == ["late"] and by["Status"]["appeared"] == ["closed"]  # a short list of kinds: told in full
    assert by["Region"]["used"] == ["West"] and by["Region"]["appeared"] == ["Central"]
    assert "2024-03-05" in got["text"] and "2024-03-17" not in got["text"] and "B7" not in got["text"] and "a step names it" in got["text"]
    assert got["problems"] == 4  # the four values that steps name
    quiet = newfile.compare(march, april, 'x = d["Day"].str.slice(0, 4)\ny = d["Id"].str.len()')  # nothing names a value
    assert quiet["values"] == [] and quiet["problems"] == 0


def test_formula_on_another_sheet_and_a_derived_sheet_follow_a_rename(tmp_path):
    pd.DataFrame({"r": ["N", "S"], "mult": [2, 3]}).to_csv(tmp_path / "rates.csv", index=False)
    pd.DataFrame({"region": ["S", "N", "S"], "q": [1, 2, 3]}).to_csv(tmp_path / "sales.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "rates.csv"))
    s.open(str(tmp_path / "sales.csv"))
    s.add_op("add_column", "sales", {"name": "x", "formula": "=q * XLOOKUP(region, rates[r], rates[mult], 0)"})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 0, "y": [1], "agg": "sum"})
    s.add_op("rename_sheet", "rates", {"name": "factors"})
    st = s.add_op("set_cells", "sales", {"row": 0, "col": 1, "values": [["10"]]})
    assert s.frames()["sales"]["x"].tolist() == [30, 4, 9]  # the formula still finds its table under the new name
    s.add_op("rename_sheet", "sales", {"name": "orders"})
    st = s.state()
    assert "orders" in st["charts"][0]["code"] and "image" in s.render_chart(st["charts"][0]["id"])
    (tmp_path / "doc.py").write_text(s.script())
    again = Session(cwd=tmp_path, autosave=False)
    again.open(str(tmp_path / "doc.py"))
    assert list(again.frames()) == ["factors", "orders"] and again.frames()["orders"]["x"].tolist() == [30, 4, 9]
    again.add_op("set_cells", "orders", {"row": 1, "col": 1, "values": [["5"]]})  # the formula is still alive after the reload
    assert again.frames()["orders"]["x"].tolist() == [30, 10, 9]


# ---- charts follow a column rename (and a sheet rename, through every way a rename can change)

def _sales(tmp_path):
    pd.DataFrame({"Region": ["N", "S", "N", "S"], "Unit Price": [1.5, 2.5, 3.5, 4.5], "Qty": [1, 2, 3, 4]}).to_csv(tmp_path / "sales.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "sales.csv"))
    return s


def _draws(s):
    return all("image" in s.render_chart(c["id"]) for c in s.state()["charts"])


def _reloaded(s, tmp_path):
    (tmp_path / "again.py").write_text(s.script())
    other = Session(cwd=tmp_path, autosave=False)
    other.open(str(tmp_path / "again.py"))
    return other


@pytest.mark.full
def test_a_column_rename_remakes_charts_from_their_settings_and_every_way_back_agrees(tmp_path):
    import openpyxl

    s = _sales(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "sales", "x": 2, "y": [1], "title": "Unit Price"})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 0, "y": [1], "agg": "sum"})
    first = [c["code"] for c in s.state()["charts"]]
    s.add_op("rename_column", "sales", {"col": 1, "name": "Price"})
    st = s.state()
    assert all("Unit Price" not in c["code"].replace('set_title("Unit Price"', "") for c in st["charts"]) and 'sales["Price"]' in st["charts"][0]["code"]
    assert 'set_title("Unit Price"' in st["charts"][0]["code"]  # a title typed by the person stays
    assert st["charts"][0]["params"]["y"] == [1] and _draws(s)
    out = tmp_path / "r.xlsx"
    assert [c["as"] for c in s.export_xlsx(str(out))["charts"]] == ["excel", "excel"]
    s.undo()  # the export is a step of its own
    s.undo()
    assert [c["code"] for c in s.state()["charts"]] == first and _draws(s)
    s.redo(); s.redo()
    assert 'sales["Price"]' in s.state()["charts"][0]["code"] and _draws(s)
    again = _reloaded(s, tmp_path)
    assert _draws(again) and list(again.frames()["sales"].columns) == ["Region", "Price", "Qty"]


@pytest.mark.full
def test_editing_switching_off_and_deleting_the_rename_step_move_the_charts(tmp_path):
    s = _sales(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "sales", "x": 2, "y": [1]})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 0, "y": [1], "agg": "sum"})
    s.add_op("rename_column", "sales", {"col": 1, "name": "Price"})
    sid = s.state()["steps"][-1]["id"]
    st = s.update_step(sid, {"col": 1, "name": "Cost"})
    assert 'sales["Cost"]' in st["charts"][0]["code"] and "Price" not in st["charts"][0]["code"] and _draws(s)
    st = s.step_off(sid, True)
    assert 'sales["Unit Price"]' in st["charts"][0]["code"] and "Cost" not in st["charts"][0]["code"] and _draws(s)
    st = s.step_off(sid, False)
    assert 'sales["Cost"]' in st["charts"][0]["code"] and _draws(s)
    st = s.delete_step(sid)
    assert 'sales["Unit Price"]' in st["charts"][0]["code"] and _draws(s)
    s.undo()
    assert 'sales["Cost"]' in s.state()["charts"][0]["code"] and _draws(s)


def test_tidy_names_and_a_swap_carry_over(tmp_path):
    pd.DataFrame({" Region ": ["N", "S"], "Unit  Price": [1.5, 2.5]}).to_csv(tmp_path / "t.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "t.csv"))
    s.add_chart({"kind": "scatter", "sheet": "t", "x": 1, "y": [1]})
    s.add_op("tidy_names", "t", {"case": "keep"})
    code = s.state()["charts"][0]["code"]
    assert list(s.frames()["t"].columns) == ["Region", "Unit Price"] and 't["Unit Price"]' in code and "Unit  Price" not in code and _draws(s)
    s.undo()
    assert 't["Unit  Price"]' in s.state()["charts"][0]["code"] and _draws(s)


def test_hand_edited_chart_code_changes_only_where_a_column_is_meant():
    from bamboosheet.session import _rename_columns_in_code as fix

    code = ('fig, ax = plt.subplots()\nd = sales.groupby("Price")["Price"].sum()\nax.bar(d.index, d.values, label="Price")\n'
            'ax.scatter(sales["Price"], sales.loc[sales["Qty"] > 1, "Price"], color="Price")\nax.set_title("Price")\nother["Price"]\n'
            'x = sales[["Price", "Qty"]].sort_values("Price")\nm = d["Price"]\nprint(sales.drop(columns=["Price"]).shape)')
    out = fix(code, "sales", {"Price": "Cost"})
    assert 'sales.groupby("Cost")["Cost"].sum()' in out and 'ax.scatter(sales["Cost"], sales.loc[sales["Qty"] > 1, "Cost"], color="Price")' in out
    assert 'label="Price"' in out and 'ax.set_title("Price")' in out and 'other["Price"]' in out and 'm = d["Price"]' in out  # titles, data and other names stay
    assert 'sales[["Cost", "Qty"]].sort_values("Cost")' in out and 'sales.drop(columns=["Cost"])' in out
    assert fix(code, "sales", {"Price": "Qty", "Qty": "Price"}).count('"Qty"') >= 3  # a swap is read all at once
    assert fix("not python (", "sales", {"a": "b"}) == "not python ("


@pytest.mark.full
def test_hand_edited_chart_follows_a_rename_and_a_chart_of_the_whole_file_keeps_working(tmp_path):
    s = _sales(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "sales", "x": 2, "y": [1]})
    cid = s.state()["charts"][0]["id"]
    code = s.state()["charts"][0]["code"].replace("plt.show()", 'ax.set_title("Unit Price")\nplt.show()')
    s.edit_chart(cid, code)
    assert s.state()["charts"][0]["params"] is None
    s.add_op("rename_column", "sales", {"col": 1, "name": "Price"})
    got = s.state()["charts"][0]["code"]
    assert 'sales["Price"]' in got and 'set_title("Unit Price")' in got and "Unit Price\"]" not in got and _draws(s)
    s.undo()
    assert 'sales["Unit Price"]' in s.state()["charts"][0]["code"]


@pytest.mark.full
def test_the_new_file_run_with_a_sheet_name_is_one_undo_and_the_chart_follows(tmp_path):
    s = _plants(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "plants", "x": 0, "y": 1})
    pd.DataFrame({"a": [4, 5], "b": [1, 2], "plants": ["q", "r"]}).to_csv(tmp_path / "plants_april.csv", index=False)
    sid = s.state()["steps"][0]["id"]
    before = [c["code"] for c in s.state()["charts"]]
    st = s.replace_source(sid, str(tmp_path / "plants_april.csv"), sheet_name="plants_april")
    assert list(s.frames()) == ["plants_april"] and "plants_april[" in st["charts"][0]["code"] and st["charts"][0]["params"]["sheet"] == "plants_april" and _draws(s)
    assert _draws(_reloaded(s, tmp_path))
    st = s.undo()  # one Undo goes back to before both
    assert list(s.frames()) == ["plants"] and [c["code"] for c in st["charts"]] == before and len(s.frames()["plants"]) == 3 and _draws(s)
    s.redo()
    assert list(s.frames()) == ["plants_april"] and _draws(s)


@pytest.mark.full
def test_sheet_rename_steps_off_and_deleted_move_charts_too(tmp_path):
    s = _plants(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "plants", "x": 0, "y": 1})
    s.add_op("rename_sheet", "plants", {"name": "april"})
    sid = s.state()["steps"][-1]["id"]
    st = s.step_off(sid, True)
    assert "plants[" in st["charts"][0]["code"] and st["charts"][0]["params"]["sheet"] == "plants" and _draws(s)
    st = s.step_off(sid, False)
    assert "april[" in st["charts"][0]["code"] and _draws(s)
