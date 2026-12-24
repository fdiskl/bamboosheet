"""Wider versions of tests/test_more_engine.py, and the timeline under cell edits."""

import pandas as pd
import pytest

from bamboosheet.codegen import OpError
from tests.test_more_engine import assert_script_matches, book

COLUMNS = {
    "text": list("abcde"),
    "category": pd.Categorical(list("abcab")),
    "mixed": pd.Series([1, "a", "b", None, None], dtype=object),
    "bool": [True, False, False, True, True],
    "numbers": [4, 4, 5, 0, 0],
    "series": [1, 2, 0, 0, 0],
    "dates": pd.to_datetime(["2021-01-01", "2021-01-02", "2000-01-01", "2000-01-01", "2000-01-01"]),
    "numbered": ["Item 1", "Item 2", "x", "y", "z"],
}


@pytest.mark.parametrize("name", COLUMNS)
@pytest.mark.parametrize("added", [1, 2])
def test_fill_handle_writes_plain_cells(tmp_path, name, added):
    s = book(tmp_path, t=pd.DataFrame({"n": range(5)}))
    s.add_frames({"d": pd.DataFrame({"c": COLUMNS[name]})})
    before = s["d"]["c"].tolist()
    s.add_op("fill", "d", {"src0": 0, "src1": 1, "row1": 1 + added, "col0": 0, "col1": 0})
    got = s["d"]["c"].tolist()
    assert not any(hasattr(v, "shape") and v.shape == () and type(v).__name__ == "ndarray" for v in got)
    want = {"series": [3, 4], "dates": list(pd.to_datetime(["2021-01-03", "2021-01-04"])), "numbered": ["Item 3", "Item 4"]}.get(name, before[:2])
    assert got[2 : 2 + added] == want[:added] and got[2 + added :] == before[2 + added :]
    assert s["d"]["c"].dtype == pd.Series(COLUMNS[name]).dtype


@pytest.mark.parametrize("op, params", [
    ("set_cells", {"row": 0, "col": 1, "values": [["7"], [""]]}),
    ("fill_down", {"row0": 0, "row1": 1, "col0": 1, "col1": 1}),
    ("fill", {"src0": 0, "src1": 0, "row1": 1, "col0": 1, "col1": 1}),
    ("replace", {"cols": [1], "find": "2", "replace": "9"}),
])
@pytest.mark.parametrize("source", ["op", "code"])
def test_in_place_changes_of_a_count_column(tmp_path, source, op, params):
    s = book(tmp_path, sales=pd.DataFrame({"shop": ["a", "b", "a"]}))
    if source == "op":
        s.add_op("value_counts", "sales", {"col": 0})
    else:
        s.add_code('shop_counts = sales["shop"].value_counts().reset_index()')
    s.add_op(op, "shop_counts", params)
    assert_script_matches(s)


def test_editing_a_category_of_a_feather_file(tmp_path):
    pd.DataFrame({"g": pd.Categorical(["a", "b", "a"])}).to_feather(tmp_path / "f.feather")
    s = book(tmp_path)
    s.open(str(tmp_path / "f.feather"))
    s.add_op("set_cells", "f", {"row": 0, "col": 0, "values": [["b"]]})
    assert_script_matches(s)


@pytest.mark.parametrize("other", [
    pd.array([1, None, 3], dtype="Int64"), pd.array([1.0, None, 3.0], dtype="Float64"), pd.array([True, None, False], dtype="boolean"),
    [1, 2, 3], pd.to_datetime(["2021-01-01", None, "2021-01-03"]), pd.Categorical(["x", None, "q"]),
])
@pytest.mark.parametrize("flip", [False, True])
def test_compare_blanks_across_column_types(tmp_path, other, flip):
    mixed = pd.DataFrame({"k": [1, 2, 3], "v": pd.Series(["x", pd.NA, pd.NA], dtype=object)})
    frames = [mixed, pd.DataFrame({"k": [1, 2, 3], "v": other})]
    if flip:
        frames.reverse()
    s = book(tmp_path)
    s.add_frames({"a": frames[0], "b": frames[1]})
    s.add_op("compare", "a", {"other": "b", "keys": ["k"]})
    same = [(pd.isna(x) and pd.isna(y)) or (not pd.isna(x) and not pd.isna(y) and x == y) for x, y in zip(frames[0]["v"], frames[1]["v"])]
    assert s["a_vs_b"]["k"].tolist() == [k for k, unchanged in zip([1, 2, 3], same) if not unchanged]


def sales():
    return pd.DataFrame({"shop": ["a", "b", "a", "c"], "qty": [1, 2, 3, 4], "price": [10, 20, 30, 40]})


def test_switching_off_a_sort_leaves_edits_on_the_rows_they_were_made_on(tmp_path):
    s = book(tmp_path, sales=sales())
    s.add_op("sort", "sales", {"by": [{"col": 1, "asc": False}]})
    s.add_op("set_cells", "sales", {"row": 0, "col": 1, "values": [["50"]]})  # shop c
    s.add_op("delete_rows", "sales", {"row0": 1, "row1": 1})  # the a with 3
    s.add_op("set_cells", "sales", {"row": 1, "col": 1, "values": [["60"]]})  # b
    sort = s.state()["steps"][1]["id"]
    s.step_off(sort, True)
    assert s["sales"][["shop", "qty"]].values.tolist() == [["a", 1], ["b", 60], ["c", 50]]
    assert_script_matches(s)
    s.undo()
    assert s["sales"]["qty"].tolist() == [50, 60, 1]
    assert_script_matches(s)


def test_a_new_file_with_renamed_columns_runs_every_step_and_undoes(tmp_path):
    s = book(tmp_path, sales=sales())
    s.add_op("add_column", "sales", {"name": "rev", "formula": "=qty*price"})
    s.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "gt", "value": "1"}]})
    s.add_op("group", "sales", {"keys": [0], "aggs": [{"col": 3, "fn": "sum"}]})
    sales().rename(columns={"qty": "Qty ", "price": "Price"}).to_csv(tmp_path / "feb.csv", index=False)
    load = s.state()["steps"][0]["id"]
    found = s.replace_source_check(load, str(tmp_path / "feb.csv"))
    s.replace_source(load, str(tmp_path / "feb.csv"), rename=found["rename"])
    assert s["sales"]["rev"].tolist() == [40, 90, 160]
    assert_script_matches(s)
    s.undo()
    assert_script_matches(s)
    assert "feb.csv" not in s.script()


def test_a_new_file_too_short_for_an_edit_changes_nothing(tmp_path):
    s = book(tmp_path, sales=sales())
    s.add_op("set_cells", "sales", {"row": 2, "col": 1, "values": [["9"]]})
    sales().iloc[:1].to_csv(tmp_path / "short.csv", index=False)
    code = s.script()
    with pytest.raises(OpError, match="row that is gone"):
        s.replace_source(s.state()["steps"][0]["id"], str(tmp_path / "short.csv"))
    assert s.script() == code and s["sales"]["qty"].tolist() == [1, 2, 9, 4]
