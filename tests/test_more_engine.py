"""Things a person does in the grid, checked against the script run on its own."""

import contextlib
import io
import os

import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from bamboosheet.session import Session


def script_frames(s: Session) -> dict:
    """The sheets `python script.py` would end with. Nothing of the session is shared with it."""
    ns: dict = {}
    old = os.getcwd()
    os.chdir(s.cwd)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(s.script(), ns)
    finally:
        os.chdir(old)
    return ns


def assert_script_matches(s: Session):
    ns = script_frames(s)
    for name, df in s.frames().items():
        assert_frame_equal(ns[name], df)


def book(tmp_path, **frames) -> Session:
    s = Session(cwd=tmp_path, autosave=False)
    for name, df in frames.items():
        df.to_csv(tmp_path / f"{name}.csv", index=False)
        s.open(str(tmp_path / f"{name}.csv"))
    return s


@pytest.mark.parametrize("values", [["7"], [""]])
def test_editing_a_count_gives_a_script_that_runs(tmp_path, values):
    s = book(tmp_path, sales=pd.DataFrame({"shop": ["a", "b", "a"]}))
    s.add_op("value_counts", "sales", {"col": 0})
    s.add_op("set_cells", "shop_counts", {"row": 0, "col": 1, "values": [values]})
    assert_script_matches(s)


def test_dragging_a_pattern_down_by_one_row(tmp_path):
    s = book(tmp_path, t=pd.DataFrame({"c": list("abcde")}))
    s.add_op("fill", "t", {"src0": 0, "src1": 1, "row1": 2, "col0": 0, "col1": 0})
    assert s["t"]["c"].tolist() == ["a", "b", "a", "d", "e"]
    assert_script_matches(s)


def test_compare_blank_in_a_mixed_column_with_a_number_column():
    s = Session(autosave=False)
    s.add_frames({"a": pd.DataFrame({"k": [1, 2], "v": pd.Series(["x", pd.NA], dtype=object)}),
                  "b": pd.DataFrame({"k": [1, 2], "v": pd.array([1, None], dtype="Int64")})})
    s.add_op("compare", "a", {"other": "b", "keys": ["k"]})
    assert s["a_vs_b"]["k"].tolist() == [1]  # blank against blank is not a change


def test_between_and_stratified_split_on_a_column_of_mixed_kinds():
    s = Session(autosave=False)
    mixed = ["a", 1, pd.Timestamp("2021-01-01"), 7] * 3
    s.add_frames({"d": pd.DataFrame({"m": pd.Series(mixed, dtype=object)})})
    s.add_op("split_rows", "d", {"method": "stratified", "col": 0, "parts": {"a": 0.5, "b": 0.5}})
    assert s["d"]["split"].notna().all()
    s.add_op("filter", "d", {"conditions": [{"col": 0, "op": "between", "value": ["0", "5"]}]})
    assert s["d"]["m"].tolist() == [1, 1, 1]
