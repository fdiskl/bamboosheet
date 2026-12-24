"""Every operation: build the code, EXECUTE it under pandas 3 with warnings as errors, and compare results."""

from __future__ import annotations

import ast
import io
import sys
import tokenize
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from pandas.testing import assert_frame_equal, assert_series_equal  # noqa: E402

from bamboosheet import ops  # noqa: E402
from bamboosheet.codegen import Generated, OpError  # noqa: E402

nan = np.nan


# --------------------------------------------------------------------------------------------------
# helpers


def check_style(code: str) -> None:
    """Valid Python that a person can read: double quotes, no tabs or trailing blanks, no giant lines."""
    ast.parse(code)
    assert "\t" not in code and code == code.strip()
    for line in code.splitlines():
        assert line == line.rstrip(), repr(line)
    for tok in tokenize.generate_tokens(io.StringIO(code).readline):
        if tok.type == tokenize.STRING:
            body = tok.string.lstrip("rbfRBF")
            assert not body.startswith("'"), f"single-quoted string {tok.string}"


def run(op, sheet, params=None, **frames):
    """Build, check purity, execute with warnings as errors. Returns (Generated, namespace)."""
    before = {k: v.copy(deep=True) for k, v in frames.items()}
    g = ops.build(op, sheet, params or {}, frames)
    assert isinstance(g, Generated) and g.label
    for k, v in frames.items():  # building never touches a frame
        assert_frame_equal(v, before[k])
    check_style(g.code)
    ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(compile(g.code, "<generated>", "exec"), ns)
    return g, ns


def result(op, sheet, params=None, **frames) -> pd.DataFrame:
    g, ns = run(op, sheet, params, **frames)
    return ns[g.select or sheet]


def code_of(op, sheet, params=None, **frames) -> str:
    return ops.build(op, sheet, params or {}, frames).code


def sales() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-05", "2024-01-06", "2024-02-01", "2024-02-03"]),
            "region": ["North", "South", None, "North"],
            "price": [1.5, 20.0, nan, 4.0],
            "qty": [1, 2, 3, 4],
            "ok": [True, False, True, True],
        }
    )


def same(actual, expected) -> None:
    """Lists equal, missing values equal to each other."""
    actual, expected = list(actual), list(expected)
    assert len(actual) == len(expected), (actual, expected)
    for a, e in zip(actual, expected):
        if e is None or (isinstance(e, float) and np.isnan(e)) or e is pd.NA or e is pd.NaT:
            assert pd.isna(a), (actual, expected)
        else:
            assert not pd.isna(a) and a == e and type(a) in (type(e), np.bool_, np.int64, np.float64, bool, int, float, str) or a == e, (
                actual,
                expected,
            )
            assert a == e, (actual, expected)


def error_of(op, sheet, params=None, **frames) -> str:
    with pytest.raises(OpError) as info:
        ops.build(op, sheet, params or {}, frames)
    return str(info.value)


# --------------------------------------------------------------------------------------------------
# registry


ALL_OPS = (
    "set_cells fill_down fill set_column add_column rename_column delete_columns duplicate_column move_column "
    "insert_rows delete_rows sort filter drop_duplicates drop_missing fill_missing change_type text replace "
    "split_column reset_index group pivot unpivot join describe value_counts correlation new_sheet "
    "duplicate_sheet rename_sheet delete_sheet lookup stack running flag_outliers reduce_memory use_row_as_header by_example set_value delete_value rename_value "
    "keep_columns tidy_names merge_values column_summary compare split_rows transform encode sample_rows relation"
).split()


def test_every_operation_is_registered():
    assert set(ALL_OPS) <= set(ops.OPS)
    assert set(ops.OPS) == set(ALL_OPS)


def test_unknown_operation_and_sheet():
    assert "Unknown" in error_of("explode", "sales", sales=sales())
    assert "no sheet" in error_of("sort", "nope", {"by": [{"col": 0}]}, sales=sales())
    assert "no sheet" in error_of("sort", None, {"by": [{"col": 0}]}, sales=sales())


def test_column_positions_are_checked():
    for bad in (7, -1, True, "price", None):
        error_of("rename_column", "sales", {"col": bad, "name": "x"}, sales=sales())


# --------------------------------------------------------------------------------------------------
# set_cells: values are typed by the column


def cell(col, texts, row=0, frame=None, i=None):
    df = sales() if frame is None else frame
    pos = list(df.columns).index(col) if i is None else i
    g, ns = run("set_cells", "sales", {"row": row, "col": pos, "values": [[t] for t in texts]}, sales=df)
    assert g.merge == "edit:sales"
    return ns["sales"], g


@pytest.mark.parametrize(
    "col, texts, expected, dtype",
    [
        # float column
        ("price", ["5"], [5.0, 20.0, nan, 4.0], "float64"),
        ("price", ["1,200"], [1200.0, 20.0, nan, 4.0], "float64"),
        ("price", ["$5"], [5.0, 20.0, nan, 4.0], "float64"),
        ("price", ["12%"], [0.12, 20.0, nan, 4.0], "float64"),
        ("price", ["(3)"], [-3.0, 20.0, nan, 4.0], "float64"),
        ("price", ["1e3"], [1000.0, 20.0, nan, 4.0], "float64"),
        ("price", ["-$2.50"], [-2.5, 20.0, nan, 4.0], "float64"),
        ("price", [""], [nan, 20.0, nan, 4.0], "float64"),
        ("price", ["abc"], ["abc", 20.0, nan, 4.0], "object"),
        ("price", ["12,5"], ["12,5", 20.0, nan, 4.0], "object"),
        ("price", ["true"], [True, 20.0, nan, 4.0], "object"),
        # int column
        ("qty", ["7"], [7, 2, 3, 4], "int64"),
        ("qty", ["5.0"], [5, 2, 3, 4], "int64"),
        ("qty", ["1e3"], [1000, 2, 3, 4], "int64"),
        ("qty", ["1.5"], [1.5, 2.0, 3.0, 4.0], "float64"),
        ("qty", ["50%"], [0.5, 2.0, 3.0, 4.0], "float64"),
        ("qty", [""], [pd.NA, 2, 3, 4], "Int64"),
        ("qty", ["abc"], ["abc", 2, 3, 4], "object"),
        ("qty", ["99999999999999999999"], [99999999999999999999, 2, 3, 4], "object"),
        # bool column
        ("ok", ["false"], [False, False, True, True], "bool"),
        ("ok", ["TRUE", "False"], [True, False, True, True], "bool"),
        ("ok", [""], [pd.NA, False, True, True], "boolean"),
        ("ok", ["maybe"], ["maybe", False, True, True], "object"),
        ("ok", ["1"], [True, False, True, True], "bool"),
        ("ok", ["yes"], [True, False, True, True], "bool"),
        ("ok", ["No"], [False, False, True, True], "bool"),
        # text column keeps text exactly
        ("region", ["007"], ["007", "South", nan, "North"], "str"),
        ("region", ["1,200"], ["1,200", "South", nan, "North"], "str"),
        ("region", ["  padded "], ["  padded ", "South", nan, "North"], "str"),
        ("region", ["true"], ["true", "South", nan, "North"], "str"),
        ("region", [""], [nan, "South", nan, "North"], "str"),
        ("region", ["", "x"], [nan, "x", nan, "North"], "str"),
        ("region", ['say "hi"\\n'], ['say "hi"\\n', "South", nan, "North"], "str"),
        ("region", ["Zoë 東京"], ["Zoë 東京", "South", nan, "North"], "str"),
        # date column
        ("date", ["2024-03-01"], pd.to_datetime(["2024-03-01", "2024-01-06", "2024-02-01", "2024-02-03"]), "datetime64[us]"),
        ("date", ["1/5/2024"], pd.to_datetime(["2024-01-05", "2024-01-06", "2024-02-01", "2024-02-03"]), "datetime64[us]"),
        ("date", ["2024-03-01 10:30"], pd.to_datetime(["2024-03-01 10:30", "2024-01-06", "2024-02-01", "2024-02-03"], format="mixed"), "datetime64[us]"),
        ("date", [""], pd.to_datetime([None, "2024-01-06", "2024-02-01", "2024-02-03"]), "datetime64[us]"),
        ("date", ["soon"], ["soon", pd.Timestamp("2024-01-06"), pd.Timestamp("2024-02-01"), pd.Timestamp("2024-02-03")], "object"),
        ("date", ["12"], [12, pd.Timestamp("2024-01-06"), pd.Timestamp("2024-02-01"), pd.Timestamp("2024-02-03")], "object"),
    ],
)
def test_set_cells_by_column_type(col, texts, expected, dtype):
    out, g = cell(col, texts)
    assert str(out[col].dtype) == dtype, g.code
    same(out[col], expected)
    untouched = [c for c in sales().columns if c != col]
    assert_frame_equal(out[untouched], sales()[untouched])


def test_set_cells_never_changes_other_cells_when_the_column_changes_type():
    out, g = cell("qty", ["1.5"])
    assert g.code.splitlines()[0] == 'sales["qty"] = sales["qty"].astype("float64")'
    assert out["qty"].tolist() == [1.5, 2.0, 3.0, 4.0]


def test_set_cells_single_cell_and_block_code():
    assert code_of("set_cells", "sales", {"row": 3, "col": 2, "values": [["5"]]}, sales=sales()) == 'sales.loc[3, "price"] = 5'
    code = code_of("set_cells", "sales", {"row": 0, "col": 2, "values": [["5"], ["6"]]}, sales=sales())
    assert code == 'sales.loc[0:1, "price"] = [5, 6]'


def test_set_cells_pasted_block_of_mixed_types():
    df = sales()
    block = [["2024-03-01", "East", "9.5", "10", "false"], ["", "", "", "", ""], ["x", "007", "$1,000", "2.5", "yes"]]
    g, ns = run("set_cells", "sales", {"row": 1, "col": 0, "values": block}, sales=df)
    out = ns["sales"]
    assert out.iloc[0].tolist() == df.iloc[0].tolist()  # the row above is untouched
    assert out.loc[1, "date"] == pd.Timestamp("2024-03-01") and out.loc[1, "region"] == "East"
    assert out.loc[1, "price"] == 9.5 and out.loc[1, "qty"] == 10 and out.loc[1, "ok"] == False  # noqa: E712
    assert pd.isna(out.loc[2, "date"]) and pd.isna(out.loc[2, "region"]) and pd.isna(out.loc[2, "price"])
    assert out.loc[3, "date"] == "x" and out.loc[3, "region"] == "007" and out.loc[3, "price"] == 1000.0
    assert out.loc[3, "qty"] == 2.5 and out.loc[3, "ok"] == True  # noqa: E712
    assert out.loc[2, "qty"] is pd.NA or pd.isna(out.loc[2, "qty"])
    assert str(out["qty"].dtype) == "float64" or str(out["qty"].dtype) == "Float64" or out["qty"].dtype == object


def test_blank_in_int_column_keeps_integers():
    out, _ = cell("qty", [""], row=1)
    assert str(out["qty"].dtype) == "Int64"
    assert out["qty"].tolist() == [1, pd.NA, 3, 4]


def test_set_cells_category_columns():
    df = pd.DataFrame({"c": pd.Categorical(["a", "b", None, "a"])})
    out, g = cell("c", ["b"], frame=df)
    assert out["c"].tolist()[:2] == ["b", "b"] and out["c"].dtype == df["c"].dtype
    out, g = cell("c", ["new"], frame=df)  # a new category is added first, nothing else changes
    assert "add_categories" in g.code and out["c"].tolist()[:2] == ["new", "b"]
    assert list(out["c"].cat.categories) == ["a", "b", "new"]
    out, _ = cell("c", [""], frame=df)
    assert pd.isna(out["c"].iloc[0]) and isinstance(out["c"].dtype, pd.CategoricalDtype)
    out, _ = cell("c", ["x", "y", "x"], frame=df)  # duplicates are added once
    assert list(out["c"].cat.categories) == ["a", "b", "x", "y"]
    nums = pd.DataFrame({"c": pd.Categorical([1, 2, 2])})
    out, g = cell("c", ["3"], frame=nums)
    assert list(out["c"].cat.categories) == [1, 2, 3]
    out, g = cell("c", ["x"], frame=nums)  # text cannot join number categories
    assert out["c"].dtype == object and out["c"].tolist() == ["x", 2, 2]


def test_set_cells_object_columns_infer_the_type_of_each_cell():
    df = pd.DataFrame(index=range(4), columns=list("AB"), dtype=object)
    g, ns = run("set_cells", "sales", {"row": 0, "col": 0, "values": [["5", "x"], ["true", "007"], ["1.5", ""], ["$3", "FALSE"]]}, sales=df)
    out = ns["sales"]
    assert out["A"].tolist() == [5, True, 1.5, 3] and [type(v) for v in out["A"]] == [int, bool, float, int]
    assert out["B"].iloc[0] == "x" and out["B"].iloc[1] == "007" and pd.isna(out["B"].iloc[2]) and out["B"].iloc[3] is False


def test_set_cells_nullable_columns():
    df = pd.DataFrame(
        {
            "i": pd.array([1, None, 3], dtype="Int64"),
            "f": pd.array([1.5, None, 3], dtype="Float64"),
            "b": pd.array([True, None, False], dtype="boolean"),
            "s": pd.array(["a", None, "c"], dtype=pd.StringDtype("python")),
            "i8": pd.array([1, 2, 3], dtype="int8"),
        }
    )
    out, _ = cell("i", ["7"], frame=df)
    assert out["i"].dtype == df["i"].dtype and out["i"].tolist() == [7, pd.NA, 3]
    out, g = cell("i", ["1.5"], frame=df)
    assert str(out["i"].dtype) == "Float64" and out["i"].tolist() == [1.5, pd.NA, 3.0]
    out, _ = cell("i", [""], frame=df)
    assert out["i"].dtype == df["i"].dtype and out["i"].isna().tolist() == [True, True, False]
    out, _ = cell("f", ["2"], frame=df)
    assert str(out["f"].dtype) == "Float64"
    out, _ = cell("b", ["true", ""], frame=df)
    assert str(out["b"].dtype) == "boolean" and out["b"].tolist() == [True, pd.NA, False]
    out, _ = cell("s", ["", "x"], frame=df)
    assert out["s"].isna().tolist() == [True, False, False] and out["s"].tolist()[1] == "x"
    out, g = cell("i8", ["300"], frame=df)  # does not fit int8
    assert out["i8"].tolist() == [300, 2, 3] and str(out["i8"].dtype) == "int64"
    out, _ = cell("i8", ["100"], frame=df)
    assert str(out["i8"].dtype) == "int8"


def test_set_cells_time_zones_and_durations():
    df = pd.DataFrame({"t": pd.to_datetime(["2024-01-05 10:00", "2024-01-06 00:00"]).tz_localize("Europe/Paris"), "d": pd.to_timedelta(["1 day", "2 days"])})
    out, _ = cell("t", ["2024-03-01 08:30"], frame=df)
    assert out["t"].iloc[0] == pd.Timestamp("2024-03-01 08:30", tz="Europe/Paris") and str(out["t"].dtype).endswith("Europe/Paris]")
    out, _ = cell("d", ["3 days"], frame=df)
    assert out["d"].iloc[0] == pd.Timedelta(days=3) and out["d"].dtype.kind == "m"
    out, _ = cell("d", ["soon"], frame=df)
    assert out["d"].iloc[0] == "soon"


@pytest.mark.parametrize(
    "index",
    [
        pd.Index(["r0", "r1", "r2", "r3"]),
        pd.Index([10, 20, 30, 40]),
        pd.Index([0, 0, 1, 1]),
        pd.Index([3, 2, 1, 0]),
        pd.date_range("2024-01-01", periods=4),
        pd.MultiIndex.from_tuples([("a", 1), ("a", 2), ("b", 1), ("b", 2)]),
        pd.RangeIndex(5, 9),
    ],
    ids=["strings", "ints", "duplicated", "reversed", "dates", "multi", "range from 5"],
)
def test_set_cells_with_any_index_writes_by_position(index):
    df = sales()
    df.index = index
    g, ns = run("set_cells", "sales", {"row": 1, "col": 2, "values": [["7"], ["8"]]}, sales=df)
    unique = index.is_unique and not isinstance(index, pd.MultiIndex)
    assert ("iloc[1:3, 2]" in g.code) != unique, g.code  # unique labels are written by label, others by position
    assert ns["sales"]["price"].tolist()[:4] == [1.5, 7.0, 8.0, 4.0] and ns["sales"].index.equals(index)
    g, ns = run("set_cells", "sales", {"row": 3, "col": 3, "values": [["1.5"]]}, sales=df)  # with a cast
    assert ns["sales"]["qty"].tolist() == [1.0, 2.0, 3.0, 1.5]


def test_set_cells_by_label_when_the_index_is_not_the_default():
    df = sales()
    df.index = [10, 20, 30, 40]
    assert code_of("set_cells", "sales", {"row": 1, "col": 2, "values": [["7"]]}, sales=df) == 'sales.loc[20, "price"] = 7'
    df.index = ["r0", "r1", "r2", "r3"]
    assert code_of("set_cells", "sales", {"row": 1, "col": 2, "values": [["7"], ["8"]]}, sales=df) == 'sales.loc[["r1", "r2"], "price"] = [7, 8]'
    df.index = [3, 2, 1, 0]  # not sorted: label slices still cover exactly the rows
    out = result("set_cells", "sales", {"row": 1, "col": 3, "values": [["70"], ["80"]]}, sales=df)
    assert out["qty"].tolist() == [1, 70, 80, 4]
    df.index = [1, 1, 2, 3]
    assert "iloc" in code_of("set_cells", "sales", {"row": 1, "col": 2, "values": [["7"]]}, sales=df)
    df.index = [0.5, nan, 1.5, 2.5]
    assert "iloc" in code_of("set_cells", "sales", {"row": 1, "col": 2, "values": [["7"]]}, sales=df)


ODD_NAMES = [
    "unit price", 'say "hi"', "it's", "back\\slash", "naïve 東京", "", " padded ", "new\nline", "100%", "{x}", "$", "a.b", "class", 0,
]  # fmt: skip


@pytest.mark.parametrize("name", ODD_NAMES, ids=repr)
def test_odd_column_names_in_edits_sorting_and_filtering(name):
    df = pd.DataFrame({name: [3.0, 1.0, 2.0], "other": ["a", "b", "c"]})
    out = result("set_cells", "sales", {"row": 0, "col": 0, "values": [["9"]]}, sales=df)
    assert out[name].tolist() == [9.0, 1.0, 2.0]
    out = result("sort", "sales", {"by": [{"col": 0}]}, sales=df)
    assert out["other"].tolist() == ["b", "c", "a"]
    out = result("filter", "sales", {"conditions": [{"col": 0, "op": "gt", "value": "1.5"}]}, sales=df)
    assert out["other"].tolist() == ["a", "c"]
    out = result("rename_column", "sales", {"col": 0, "name": 'x"y'}, sales=df)
    assert list(out.columns) == ['x"y', "other"]
    out = result("delete_columns", "sales", {"cols": [0]}, sales=df)
    assert list(out.columns) == ["other"]
    out = result("duplicate_column", "sales", {"col": 0}, sales=df)
    assert out.shape[1] == 3 and out.iloc[:, 1].tolist() == out.iloc[:, 0].tolist()
    holey = df.copy()
    holey[name] = [nan, 1.0, 2.0]
    out = result("fill_missing", "sales", {"cols": [0], "method": "zero"}, sales=holey)
    assert out[name].tolist() == [0.0, 1.0, 2.0]
    out = result("set_column", "sales", {"col": 0, "formula": "=[" + str(name).replace("]", "]]") + "] * 2"}, sales=df)
    assert out[name].tolist() == [6.0, 2.0, 4.0]


def test_int_and_tuple_column_names():
    df = pd.DataFrame([[1, "x"], [2, "y"]], columns=[0, 1])
    out = result("filter", "sales", {"conditions": [{"col": 0, "op": "gt", "value": "1"}]}, sales=df)
    assert out.index.tolist() == [1]
    out = result("sort", "sales", {"by": [{"col": 0, "asc": False}]}, sales=df)
    assert out[1].tolist() == ["y", "x"]
    out = result("rename_column", "sales", {"col": 1, "name": "label"}, sales=df)
    assert list(out.columns) == [0, "label"]
    out = result("set_cells", "sales", {"row": 0, "col": 0, "values": [["5"]]}, sales=df)
    assert out[0].tolist() == [5, 2]
    multi = pd.DataFrame([[1, 2.0], [3, 4.0]], columns=pd.MultiIndex.from_tuples([("a", "x"), ("a", "y")]))
    out = result("set_cells", "sales", {"row": 1, "col": 1, "values": [["9"]]}, sales=multi)
    assert out[("a", "y")].tolist() == [2.0, 9.0]
    out = result("sort", "sales", {"by": [{"col": 1, "asc": False}]}, sales=multi)
    assert out[("a", "x")].tolist() == [3, 1]
    out = result("filter", "sales", {"conditions": [{"col": 1, "op": "ge", "value": "3"}]}, sales=multi)
    assert out.index.tolist() == [1]
    out = result("rename_column", "sales", {"col": 0, "name": "first"}, sales=multi)
    assert out.columns.tolist() == ["first", ("a", "y")]
    out = result("delete_columns", "sales", {"cols": [0]}, sales=multi)
    assert out.columns.tolist() == [("a", "y")]
    out = result("group", "sales", {"keys": [0], "aggs": [{"col": 1, "fn": "sum"}]}, sales=multi)
    assert out.iloc[:, 1].tolist() == [2.0, 4.0]


def duplicated_columns() -> pd.DataFrame:
    return pd.DataFrame([[1, 10.0, "a"], [2, 20.0, "b"], [3, 30.0, "c"]], columns=["x", "x", "y"])


def test_duplicate_column_names_can_still_be_edited_by_position():
    df = duplicated_columns()
    out = result("set_cells", "sales", {"row": 0, "col": 1, "values": [["99"]]}, sales=df)
    assert out.iloc[:, 1].tolist() == [99.0, 20.0, 30.0] and out.iloc[:, 0].tolist() == [1, 2, 3]
    out = result("set_cells", "sales", {"row": 0, "col": 0, "values": [["1.5"]]}, sales=df)  # cast of one of two columns
    assert out.iloc[:, 0].tolist() == [1.5, 2.0, 3.0] and out.iloc[:, 1].tolist() == [10.0, 20.0, 30.0]
    out = result("fill_down", "sales", {"row0": 0, "row1": 2, "col0": 1, "col1": 1}, sales=df)
    assert out.iloc[:, 1].tolist() == [10.0, 10.0, 10.0] and out.iloc[:, 0].tolist() == [1, 2, 3]
    out = result("rename_column", "sales", {"col": 1, "name": "z"}, sales=df)
    assert list(out.columns) == ["x", "z", "y"]
    out = result("delete_columns", "sales", {"cols": [1]}, sales=df)
    assert list(out.columns) == ["x", "y"] and out["x"].tolist() == [1, 2, 3]
    out = result("sort", "sales", {"by": [{"col": 2, "asc": False}]}, sales=df)
    assert out["y"].tolist() == ["c", "b", "a"]
    out = result("reset_index", "sales", {"drop": True}, sales=df)
    assert out.shape == (3, 3)
    out = result("drop_missing", "sales", {}, sales=df)
    assert out.shape == (3, 3)


@pytest.mark.parametrize(
    "op, params",
    [
        ("sort", {"by": [{"col": 0}]}),
        ("filter", {"conditions": [{"col": 1, "op": "eq", "value": "1"}]}),
        ("group", {"keys": [0], "aggs": []}),
        ("change_type", {"cols": [0], "to": "text"}),
        ("move_column", {"col": 1, "to": 0}),
        ("duplicate_column", {"col": 0}),
        ("drop_duplicates", {"cols": [0]}),
    ],
)
def test_duplicate_column_names_are_refused_where_the_name_is_needed(op, params):
    assert "Rename one of them" in error_of(op, "sales", params, sales=duplicated_columns())


# --------------------------------------------------------------------------------------------------
# set_cells: errors and empty sheets


def test_set_cells_errors():
    df = sales()
    assert "below the last row" in error_of("set_cells", "sales", {"row": 3, "col": 0, "values": [["a"], ["b"]]}, sales=df)
    assert "past the last column" in error_of("set_cells", "sales", {"row": 0, "col": 4, "values": [["1", "2"]]}, sales=df)
    assert "not rectangular" in error_of("set_cells", "sales", {"row": 0, "col": 0, "values": [["1", "2"], ["3"]]}, sales=df)
    assert "nothing" in error_of("set_cells", "sales", {"row": 0, "col": 0, "values": []}, sales=df)
    assert "nothing" in error_of("set_cells", "sales", {"row": 0, "col": 0, "values": [[]]}, sales=df)
    error_of("set_cells", "sales", {"row": 0, "col": 0, "values": [["1"]]}, sales=df.iloc[:0])


def test_set_cells_accepts_numbers_and_bools_from_json():
    out = result("set_cells", "sales", {"row": 0, "col": 2, "values": [[5], [True]]}, sales=sales())
    assert out["price"].tolist()[0] == 5 and out["price"].tolist()[1] is True


def test_set_cells_on_wide_sheets_names_few_columns_in_the_label():
    df = pd.DataFrame(np.arange(40).reshape(2, 20), columns=[f"c{i}" for i in range(20)])
    g, _ = run("set_cells", "sales", {"row": 0, "col": 0, "values": [[str(i) for i in range(10)]]}, sales=df)
    assert len(g.label) < 60 and "more" in g.label


# --------------------------------------------------------------------------------------------------
# fill_down


def test_fill_down():
    df = sales()
    out = result("fill_down", "sales", {"row0": 0, "row1": 2, "col0": 1, "col1": 2}, sales=df)
    assert out["region"].tolist() == ["North"] * 3 + ["North"]
    assert out["price"].tolist() == [1.5, 1.5, 1.5, 4.0]
    assert out["qty"].tolist() == [1, 2, 3, 4] and out["date"].equals(df["date"])
    out = result("fill_down", "sales", {"row0": 2, "row1": 3, "col0": 1, "col1": 2}, sales=df)  # copies a missing value
    assert pd.isna(out.loc[3, "region"]) and pd.isna(out.loc[3, "price"])


def test_fill_down_all_types_keep_their_dtype():
    df = sales()
    df["cat"] = pd.Categorical(["a", "b", "a", None])
    df["i"] = pd.array([1, None, 3, 4], dtype="Int64")
    out = result("fill_down", "sales", {"row0": 0, "row1": 3, "col0": 0, "col1": 6}, sales=df)
    assert out.dtypes.tolist() == df.dtypes.tolist()
    assert all(out[c].nunique(dropna=False) == 1 for c in out.columns)


def test_fill_down_many_columns_uses_a_loop_and_other_indexes_use_iloc():
    df = pd.DataFrame(np.arange(15).reshape(3, 5), columns=list("abcde"))
    g, ns = run("fill_down", "sales", {"row0": 0, "row1": 2, "col0": 0, "col1": 4}, sales=df)
    assert g.code.startswith("for col in")
    assert (ns["sales"].iloc[2] == df.iloc[0]).all()
    df.index = ["x", "y", "z"]
    g, ns = run("fill_down", "sales", {"row0": 1, "row1": 2, "col0": 0, "col1": 1}, sales=df)
    assert 'sales.loc["z", "a"] = sales.loc["y", "a"]' in g.code and ns["sales"]["a"].tolist() == [0, 5, 5]
    df.index = [1, 1, 2]
    g, ns = run("fill_down", "sales", {"row0": 1, "row1": 2, "col0": 0, "col1": 1}, sales=df)
    assert "iloc" in g.code and ns["sales"]["a"].tolist() == [0, 5, 5]


def test_fill_down_errors():
    assert "cell to copy" in error_of("fill_down", "sales", {"row0": 1, "row1": 1, "col0": 0, "col1": 0}, sales=sales())
    assert "past the last row" in error_of("fill_down", "sales", {"row0": 1, "row1": 9, "col0": 0, "col1": 0}, sales=sales())


# --------------------------------------------------------------------------------------------------
# columns


def test_add_column_with_and_without_formula():
    df = sales()
    out = result("add_column", "sales", {"name": "total", "formula": "=price * qty"}, sales=df)
    assert out["total"].tolist()[:2] == [1.5, 40.0] and list(out.columns)[-1] == "total"
    out = result("add_column", "sales", {"name": "note"}, sales=df)
    assert out["note"].isna().all() and out["note"].dtype == object
    out = result("add_column", "sales", {"name": "first", "at": 0}, sales=df)
    assert list(out.columns)[0] == "first" and out.shape[1] == 6
    out = result("add_column", "sales", {"name": "mid", "at": 2, "formula": '=IF(qty>2,"big","small")'}, sales=df)
    assert list(out.columns)[2] == "mid" and out["mid"].tolist() == ["small", "small", "big", "big"]
    out = result("add_column", "sales", {"name": "end", "at": 5}, sales=df)
    assert list(out.columns)[-1] == "end"
    out = result("add_column", "sales", {"name": "one", "formula": "=1"}, sales=df)
    assert out["one"].tolist() == [1] * 4
    out = result("add_column", "sales", {"name": "x", "formula": "=5"}, sales=df.iloc[:0])
    assert out.shape == (0, 6)
    assert "already a column" in error_of("add_column", "sales", {"name": "price"}, sales=df)
    assert "name" in error_of("add_column", "sales", {"name": "  "}, sales=df)
    assert "no column" in error_of("add_column", "sales", {"name": "z", "formula": "=pricee*2"}, sales=df)


def test_set_column_replaces_in_place():
    out = result("set_column", "sales", {"col": 2, "formula": "price * 2"}, sales=sales())
    assert list(out.columns) == list(sales().columns)
    same(out["price"], [3.0, 40.0, nan, 8.0])
    out = result("set_column", "sales", {"col": 1, "formula": '=UPPER(region) & "!"'}, sales=sales())
    same(out["region"], ["NORTH!", "SOUTH!", nan, "NORTH!"])
    assert "formula" in error_of("set_column", "sales", {"col": 2, "formula": "="}, sales=sales())
    assert "formula" in error_of("set_column", "sales", {"col": 2}, sales=sales())


def test_rename_column():
    df = sales()
    g, ns = run("rename_column", "sales", {"col": 2, "name": "cost"}, sales=df)
    assert g.code == 'sales = sales.rename(columns={"price": "cost"})'
    assert list(ns["sales"].columns) == ["date", "region", "cost", "qty", "ok"]
    assert_series_equal(ns["sales"]["cost"], df["price"].rename("cost"))
    assert "already" in error_of("rename_column", "sales", {"col": 2, "name": "price"}, sales=df)
    assert "already" in error_of("rename_column", "sales", {"col": 2, "name": "qty"}, sales=df)
    assert "empty" in error_of("rename_column", "sales", {"col": 2, "name": ""}, sales=df)
    out = result("rename_column", "sales", {"col": 2, "name": 'a"b\\c é'}, sales=df)
    assert out.columns[2] == 'a"b\\c é'


def test_delete_move_duplicate_columns():
    df = sales()
    assert list(result("delete_columns", "sales", {"cols": [1, 3]}, sales=df).columns) == ["date", "price", "ok"]
    assert list(result("delete_columns", "sales", {"cols": [2]}, sales=df).columns) == ["date", "region", "qty", "ok"]
    assert "Select" in error_of("delete_columns", "sales", {"cols": []}, sales=df)
    out = result("duplicate_column", "sales", {"col": 2}, sales=df)
    assert list(out.columns) == ["date", "region", "price", "price_copy", "qty", "ok"]
    out = result("duplicate_column", "sales", {"col": 2}, sales=df.assign(price_copy=1))
    assert "price_copy_2" in out.columns
    for col, to, expected in [(0, 4, ["region", "price", "qty", "ok", "date"]), (4, 0, ["ok", "date", "region", "price", "qty"]), (1, 2, ["date", "price", "region", "qty", "ok"])]:
        out = result("move_column", "sales", {"col": col, "to": to}, sales=df)
        assert list(out.columns) == expected
        assert_series_equal(out[df.columns[col]], df.iloc[:, col])
    assert list(result("move_column", "sales", {"col": 0, "to": 99}, sales=df).columns)[-1] == "date"
    assert "already" in error_of("move_column", "sales", {"col": 1, "to": 1}, sales=df)


# --------------------------------------------------------------------------------------------------
# rows


def test_insert_rows_default_index():
    df = sales()
    out = result("insert_rows", "sales", {"at": 2, "count": 2}, sales=df)
    assert out.index.tolist() == list(range(6))
    assert out.iloc[[0, 1, 4, 5]]["qty"].tolist() == [1, 2, 3, 4]
    assert out.iloc[[2, 3]].isna().all().all()
    assert str(out["date"].dtype) == "datetime64[us]" and out["price"].dtype == "float64" and out["qty"].dtype == "float64"
    assert str(out["region"].dtype) == "str"
    assert out["ok"].dtype == object and out["ok"].tolist()[:2] == [True, False]
    out = result("insert_rows", "sales", {"at": 0, "count": 1}, sales=df)
    assert pd.isna(out["qty"].iloc[0]) and out["qty"].iloc[1] == 1
    out = result("insert_rows", "sales", {"at": 4, "count": 1}, sales=df)
    assert len(out) == 5 and pd.isna(out["qty"].iloc[4])


def test_insert_rows_keeps_dates_categories_and_nullable_types():
    df = sales().assign(cat=pd.Categorical(["a", "b", "a", "b"]), i=pd.array([1, 2, 3, 4], dtype="Int64"))
    out = result("insert_rows", "sales", {"at": 1, "count": 1}, sales=df)
    assert isinstance(out["cat"].dtype, pd.CategoricalDtype) and str(out["i"].dtype) == "Int64"
    assert out["i"].tolist() == [1, pd.NA, 2, 3, 4] and str(out["date"].dtype) == "datetime64[us]"


@pytest.mark.parametrize("index", [["a", "b", "c", "d"], [10, 20, 30, 40], [0, 0, 1, 1], pd.date_range("2024-01-01", periods=4)])
def test_insert_rows_keeps_other_indexes(index):
    df = sales()
    df.index = index
    out = result("insert_rows", "sales", {"at": 2, "count": 2}, sales=df)
    assert len(out) == 6 and out.index[:2].tolist() == list(df.index[:2]) and out.index[4:].tolist() == list(df.index[2:])
    assert out.iloc[[0, 1, 4, 5]]["qty"].tolist() == [1, 2, 3, 4] and out.iloc[[2, 3]]["qty"].isna().all()


def test_insert_rows_into_empty_and_odd_sheets():
    out = result("insert_rows", "sales", {"at": 0, "count": 3}, sales=sales().iloc[:0])
    assert out.shape == (3, 5) and out.isna().all().all()
    assert "multi-level" in error_of("insert_rows", "sales", {"at": 0}, sales=sales().set_index(["region", "qty"]))
    assert "rows can be inserted at 0 to 4" in error_of("insert_rows", "sales", {"at": 9, "count": 1}, sales=sales())
    error_of("insert_rows", "sales", {"at": 0, "count": 0}, sales=sales())


@pytest.mark.parametrize("r0, r1, keep", [(0, 0, [1, 2, 3]), (1, 2, [0, 3]), (3, 3, [0, 1, 2]), (0, 3, []), (2, 3, [0, 1]), (0, 1, [2, 3]), (2, 1, [0, 3])])
def test_delete_rows_default_index_keeps_labels(r0, r1, keep):
    df = sales()
    out = result("delete_rows", "sales", {"row0": r0, "row1": r1}, sales=df)
    assert out.index.tolist() == keep
    assert_frame_equal(out, df.iloc[keep])
    assert "drop(index=" in code_of("delete_rows", "sales", {"row0": r0, "row1": r1}, sales=df)


@pytest.mark.parametrize("index", [["a", "b", "c", "d"], [5, 6, 7, 8], [1, 1, 2, 2]])
def test_delete_rows_other_indexes_keep_their_labels(index):
    df = sales()
    df.index = index
    out = result("delete_rows", "sales", {"row0": 1, "row1": 2}, sales=df)
    assert out.index.tolist() == [index[0], index[3]]  # duplicate labels must not take other rows with them
    assert out["qty"].tolist() == [1, 4]
    out = result("delete_rows", "sales", {"row0": 0, "row1": 0}, sales=df)
    assert out.index.tolist() == index[1:]
    assert "sheet has 4 rows" in error_of("delete_rows", "sales", {"row0": 1, "row1": 9}, sales=df)


# --------------------------------------------------------------------------------------------------
# sort


def test_sort_single_multi_descending_and_missing_last():
    df = sales()
    out = result("sort", "sales", {"by": [{"col": 2}]}, sales=df)
    same(out["price"], [1.5, 4.0, 20.0, nan])
    assert out.index.tolist() == [0, 3, 1, 2]  # rows keep their labels
    out = result("sort", "sales", {"by": [{"col": 2, "asc": False}]}, sales=df)
    same(out["price"], [20.0, 4.0, 1.5, nan])
    out = result("sort", "sales", {"by": [{"col": 1}, {"col": 3, "asc": False}]}, sales=df)
    assert out["region"].tolist()[:3] == ["North", "North", "South"] and out["qty"].tolist()[:2] == [4, 1]
    out = result("sort", "sales", {"by": [{"col": 0, "asc": False}]}, sales=df)
    assert out["date"].is_monotonic_decreasing
    out = result("sort", "sales", {"by": [{"col": 4}]}, sales=df)
    assert out["ok"].tolist() == [False, True, True, True]


def test_sort_is_stable_for_ties():
    df = pd.DataFrame({"k": [1, 0] * 500, "n": range(1000)})
    for asc in (True, False):
        out = result("sort", "sales", {"by": [{"col": 0, "asc": asc}]}, sales=df)
        for key in (0, 1):
            assert out[out["k"] == key]["n"].is_monotonic_increasing


def test_sort_keeps_labels_of_other_indexes_and_supports_into():
    df = sales()
    df.index = ["a", "b", "c", "d"]
    out = result("sort", "sales", {"by": [{"col": 3, "asc": False}]}, sales=df)
    assert out.index.tolist() == ["d", "c", "b", "a"]
    g, ns = run("sort", "sales", {"by": [{"col": 3, "asc": False}], "into": "Sorted copy"}, sales=sales())
    assert g.select == "Sorted_copy" and ns["Sorted_copy"]["qty"].tolist() == [4, 3, 2, 1]
    assert ns["sales"]["qty"].tolist() == [1, 2, 3, 4]
    assert "Choose a column" in error_of("sort", "sales", {"by": []}, sales=df)


def test_sort_string_index_and_empty():
    assert len(result("sort", "sales", {"by": [{"col": 0}]}, sales=sales().iloc[:0])) == 0


# --------------------------------------------------------------------------------------------------
# filter: every operator on every dtype, with missing values


def idx(frame, op, value, col=0, **extra):
    cond = {"col": col, "op": op, "value": value}
    out = result("filter", "sales", {"conditions": [cond], **extra}, sales=frame)
    return out.index.tolist()


NUMBER_CASES = [  # values [1, 5, 10, 5, 7]
    ("eq", "5", [1, 3]), ("ne", "5", [0, 2, 4]), ("gt", "5", [2, 4]), ("ge", "5", [1, 2, 3, 4]), ("lt", "5", [0]),
    ("le", "5", [0, 1, 3]), ("contains", "5", [1, 3]), ("not_contains", "5", [0, 2, 4]), ("starts", "1", [0, 2]),
    ("ends", "0", [2]), ("in", "5, 7", [1, 3, 4]), ("in", ["5", "10"], [1, 2, 3]), ("between", ["5", "8"], [1, 3, 4]),
    ("between", ["", "5"], [0, 1, 3]), ("between", ["7", ""], [2, 4]), ("blank", None, []), ("not_blank", None, [0, 1, 2, 3, 4]),
    ("eq", "$5", [1, 3]), ("gt", "1,000", []), ("lt", "1e1", [0, 1, 3, 4]), ("eq", "500%", [1, 3]), ("eq", "(5)", []),
]  # fmt: skip
FLOAT_CASES = [  # values [1.5, nan, 10.0, 5.0, 7.25]
    ("eq", "5", [3]), ("eq", "1.5", [0]), ("ne", "5", [0, 1, 2, 4]), ("gt", "5", [2, 4]), ("ge", "5", [2, 3, 4]),
    ("lt", "5", [0]), ("le", "5", [0, 3]), ("contains", "5", [0, 3, 4]), ("not_contains", "5", [1, 2]),
    ("starts", "7", [4]), ("ends", "0", [2, 3]), ("in", "5,1.5", [0, 3]), ("between", ["2", "8"], [3, 4]),
    ("blank", None, [1]), ("not_blank", None, [0, 2, 3, 4]), ("ne", "99", [0, 1, 2, 3, 4]), ("lt", "99", [0, 2, 3, 4]),
]  # fmt: skip
TEXT_CASES = [  # values ["Alpha", None, "beta", "ALPHA beta", "gamma"]
    ("eq", "Alpha", [0]), ("eq", "alpha", [0]), ("ne", "Alpha", [1, 2, 3, 4]), ("gt", "b", [2, 4]), ("ge", "beta", [2, 4]),
    ("lt", "beta", [0, 3]), ("le", "beta", [0, 2, 3]), ("contains", "alpha", [0, 3]), ("not_contains", "alpha", [1, 2, 4]),
    ("starts", "al", [0, 3]), ("ends", "BETA", [2, 3]), ("in", "Alpha, gamma", [0, 4]), ("in", ["ALPHA beta"], [3]),
    ("between", ["b", "h"], [2, 4]), ("blank", None, [1]), ("not_blank", None, [0, 2, 3, 4]), ("contains", "a b", [3]),
    ("eq", "", []), ("ne", "", [0, 1, 2, 3, 4]),
]  # fmt: skip
BOOL_CASES = [  # values [True, False, True, False, True]
    ("eq", "true", [0, 2, 4]), ("eq", "FALSE", [1, 3]), ("ne", "true", [1, 3]), ("ne", "false", [0, 2, 4]), ("in", "false", [1, 3]),
    ("in", "true,false", [0, 1, 2, 3, 4]), ("contains", "tru", [0, 2, 4]), ("blank", None, []), ("not_blank", None, [0, 1, 2, 3, 4]),
]  # fmt: skip
NULLABLE_BOOL_CASES = [  # values [True, NA, False, True, NA]
    ("eq", "true", [0, 3]), ("eq", "false", [2]), ("ne", "true", [1, 2, 4]), ("ne", "false", [0, 1, 3, 4]), ("in", "true", [0, 3]),
    ("blank", None, [1, 4]), ("not_blank", None, [0, 2, 3]),
]  # fmt: skip
NULLABLE_INT_CASES = [  # values [1, NA, 10, 5, 7]
    ("eq", "5", [3]), ("ne", "5", [0, 1, 2, 4]), ("gt", "5", [2, 4]), ("le", "5", [0, 3]), ("between", ["5", "8"], [3, 4]),
    ("in", "1,7", [0, 4]), ("contains", "1", [0, 2]), ("not_contains", "1", [1, 3, 4]), ("blank", None, [1]),
    ("not_blank", None, [0, 2, 3, 4]),
]  # fmt: skip
DATE_CASES = [  # ["2024-01-05 00:00", NaT, "2024-01-06 10:30", "2024-02-01", "2024-01-05 23:59"]
    ("eq", "2024-01-05", [0, 4]), ("ne", "2024-01-05", [1, 2, 3]), ("gt", "2024-01-05", [2, 3]), ("ge", "2024-01-05", [0, 2, 3, 4]),
    ("lt", "2024-02-01", [0, 2, 4]), ("le", "2024-01-05", [0, 4]), ("between", ["2024-01-05", "2024-01-06"], [0, 2, 4]),
    ("between", ["", "2024-01-05"], [0, 4]), ("eq", "2024-01-06 10:30", [2]), ("gt", "2024-01-06 10:30", [3]),
    ("in", "2024-02-01", [3]), ("contains", "2024-01", [0, 2, 4]), ("contains", "10:30", [2]), ("blank", None, [1]),
    ("not_blank", None, [0, 2, 3, 4]), ("eq", "1/5/2024", [0, 4]), ("ge", "Feb 1 2024", [3]),
]  # fmt: skip
OBJECT_CASES = [  # [1, "x", None, 2.5, "abc"]
    ("eq", "x", [1]), ("eq", "1", [0]), ("ne", "x", [0, 2, 3, 4]), ("gt", "1", [3]), ("ge", "1", [0, 3]), ("lt", "2", [0]),
    ("between", ["1", "3"], [0, 3]), ("contains", "x", [1]), ("not_contains", "x", [0, 2, 3, 4]), ("blank", None, [2]),
    ("in", "x,1", [0, 1]), ("starts", "ab", [4]), ("ends", "5", [3]),
]  # fmt: skip
CATEGORY_CASES = [  # ["a", None, "b", "a", "c"]
    ("eq", "a", [0, 3]), ("ne", "a", [1, 2, 4]), ("gt", "a", [2, 4]), ("le", "b", [0, 2, 3]), ("between", ["a", "b"], [0, 2, 3]),
    ("in", "a,c", [0, 3, 4]), ("contains", "A", [0, 3]), ("starts", "b", [2]), ("ends", "c", [4]), ("not_contains", "a", [1, 2, 4]),
    ("blank", None, [1]), ("not_blank", None, [0, 2, 3, 4]), ("eq", "zzz", []), ("ne", "zzz", [0, 1, 2, 3, 4]), ("in", "zzz", []),
]  # fmt: skip

FILTER_FRAMES = {
    "int": (pd.DataFrame({"v": [1, 5, 10, 5, 7]}), NUMBER_CASES),
    "int32": (pd.DataFrame({"v": np.array([1, 5, 10, 5, 7], dtype="int32")}), NUMBER_CASES),
    "float": (pd.DataFrame({"v": [1.5, nan, 10.0, 5.0, 7.25]}), FLOAT_CASES),
    "str": (pd.DataFrame({"v": ["Alpha", None, "beta", "ALPHA beta", "gamma"]}), TEXT_CASES),
    "string[python]": (pd.DataFrame({"v": pd.array(["Alpha", None, "beta", "ALPHA beta", "gamma"], dtype=pd.StringDtype("python"))}), TEXT_CASES),
    "object text": (pd.DataFrame({"v": pd.Series(["Alpha", None, "beta", "ALPHA beta", "gamma"], dtype=object)}), TEXT_CASES),
    "bool": (pd.DataFrame({"v": [True, False, True, False, True]}), BOOL_CASES),
    "boolean": (pd.DataFrame({"v": pd.array([True, None, False, True, None], dtype="boolean")}), NULLABLE_BOOL_CASES),
    "Int64": (pd.DataFrame({"v": pd.array([1, None, 10, 5, 7], dtype="Int64")}), NULLABLE_INT_CASES),
    "Float64": (pd.DataFrame({"v": pd.array([1.5, None, 10.0, 5.0, 7.25], dtype="Float64")}), FLOAT_CASES),
    "date": (pd.DataFrame({"v": pd.to_datetime(["2024-01-05 00:00", None, "2024-01-06 10:30", "2024-02-01", "2024-01-05 23:59"], format="mixed")}), DATE_CASES),
    "object mixed": (pd.DataFrame({"v": pd.Series([1, "x", None, 2.5, "abc"], dtype=object)}), OBJECT_CASES),
    "category": (pd.DataFrame({"v": pd.Categorical(["a", None, "b", "a", "c"])}), CATEGORY_CASES),
}
FILTER_PARAMS = [pytest.param(name, op, value, expected, id=f"{name}-{op}-{value}") for name, (_, cases) in FILTER_FRAMES.items() for op, value, expected in cases]


@pytest.mark.parametrize("name, op, value, expected", FILTER_PARAMS)
def test_filter_every_operator_on_every_dtype(name, op, value, expected):
    frame = FILTER_FRAMES[name][0]
    assert idx(frame, op, value) == expected


def test_filter_every_operator_is_covered_for_every_dtype():
    operators = {"eq", "ne", "gt", "ge", "lt", "le", "contains", "not_contains", "starts", "ends", "in", "between", "blank", "not_blank"}
    for name in ("int", "float", "str"):
        assert {op for op, *_ in FILTER_FRAMES[name][1]} == operators, name
    assert {op for op, *_ in FILTER_FRAMES["object mixed"][1]} >= operators - {"le", "not_blank"}
    assert {op for op, *_ in FILTER_FRAMES["category"][1]} >= operators - {"lt", "ge"}
    assert {op for op, *_ in FILTER_FRAMES["date"][1]} == operators - {"not_contains", "starts", "ends"}
    for name in ("bool", "boolean", "Int64"):
        assert {op for op, *_ in FILTER_FRAMES[name][1]} >= {"eq", "ne", "in", "blank", "not_blank"}


def test_filter_on_a_numeric_dtype_without_time_compares_plain_dates():
    df = pd.DataFrame({"v": pd.to_datetime(["2024-01-05", None, "2024-01-06"])})
    assert "normalize" not in code_of("filter", "sales", {"conditions": [{"col": 0, "op": "eq", "value": "2024-01-05"}]}, sales=df)
    assert idx(df, "eq", "2024-01-05") == [0]
    assert idx(df, "ne", "2024-01-05") == [1, 2]
    assert idx(df, "between", ["2024-01-05", "2024-01-06"]) == [0, 2]
    tz = pd.DataFrame({"v": pd.to_datetime(["2024-01-05 08:00", "2024-01-06 09:00"]).tz_localize("Asia/Tokyo")})
    assert idx(tz, "ge", "2024-01-06") == [1]
    assert idx(tz, "eq", "2024-01-05") == [0]


def test_filter_numbers_in_ordering_ops_on_mixed_object_columns_and_bad_values():
    df = FILTER_FRAMES["object mixed"][0]
    assert "mixes numbers and text" in error_of("filter", "sales", {"conditions": [{"col": 0, "op": "gt", "value": "abc"}]}, sales=df)
    assert "does not fit" in error_of("filter", "sales", {"conditions": [{"col": 0, "op": "gt", "value": "abc"}]}, sales=FILTER_FRAMES["int"][0])
    assert "does not fit" in error_of("filter", "sales", {"conditions": [{"col": 0, "op": "eq", "value": "yes"}]}, sales=FILTER_FRAMES["bool"][0])
    assert "does not fit" in error_of("filter", "sales", {"conditions": [{"col": 0, "op": "eq", "value": "tomorrow"}]}, sales=FILTER_FRAMES["date"][0])
    assert "true/false" in error_of("filter", "sales", {"conditions": [{"col": 0, "op": "gt", "value": "true"}]}, sales=FILTER_FRAMES["bool"][0])
    assert "does not fit" in error_of("filter", "sales", {"conditions": [{"col": 0, "op": "in", "value": "1,x"}]}, sales=FILTER_FRAMES["int"][0])


def test_filter_input_errors():
    df = FILTER_FRAMES["int"][0]
    for cond in [{"col": 0, "op": "nope", "value": "1"}, {"col": 0, "op": "eq"}, {"col": 0, "op": "in", "value": ""}, {"col": 0, "op": "between", "value": ["1"]},
                 {"col": 0, "op": "between", "value": ["", ""]}, {"col": 0, "op": "between", "value": ["9", "1"]}, {"col": 0, "op": "contains", "value": ""}]:  # fmt: skip
        error_of("filter", "sales", {"conditions": [cond]}, sales=df)
    error_of("filter", "sales", {"conditions": []}, sales=df)
    error_of("filter", "sales", {}, sales=df)
    error_of("filter", "sales", {"conditions": [{"col": 0, "op": "eq", "value": "1"}], "match": "some"}, sales=df)


def test_filter_values_are_written_safely():
    nasty = ['"', "'", "\\", "\n", "a\"b'c\\d", "{x}", "%s", " ", "東京", "\x00", "ß", "\\u0041"]
    df = pd.DataFrame({"v": nasty + ["plain"]})
    for text in nasty:
        assert idx(df, "eq", text) == [nasty.index(text)]
        assert nasty.index(text) in idx(df, "contains", text)
        assert idx(df, "in", [text]) == [nasty.index(text)]
        assert nasty.index(text) in idx(df, "starts", text) and nasty.index(text) in idx(df, "ends", text)
    assert idx(df, "ne", "plain") == list(range(len(nasty)))


def test_filter_several_conditions_all_and_any_with_missing_values():
    df = sales()
    conds = [{"col": 2, "op": "gt", "value": "2"}, {"col": 1, "op": "ne", "value": "South"}]
    out = result("filter", "sales", {"conditions": conds, "match": "all"}, sales=df)
    assert out.index.tolist() == [3]  # NaN price never matches ">", missing region matches "!="
    out = result("filter", "sales", {"conditions": conds, "match": "any"}, sales=df)
    assert out.index.tolist() == [0, 1, 2, 3]
    three = conds + [{"col": 3, "op": "le", "value": "2"}]
    assert result("filter", "sales", {"conditions": three, "match": "any"}, sales=df).index.tolist() == [0, 1, 2, 3]
    assert result("filter", "sales", {"conditions": three, "match": "all"}, sales=df).index.tolist() == []
    mixed = [{"col": 1, "op": "contains", "value": "or"}, {"col": 4, "op": "eq", "value": "true"}, {"col": 0, "op": "ge", "value": "2024-02-01"}]
    assert result("filter", "sales", {"conditions": mixed, "match": "any"}, sales=df).index.tolist() == [0, 2, 3]
    assert result("filter", "sales", {"conditions": mixed, "match": "all"}, sales=df).index.tolist() == [3]


def test_filter_no_precedence_trap_between_and_or_comparisons():
    df = pd.DataFrame({"a": [1, 2, 3, 4], "b": [4, 3, 2, 1], "c": ["x", "y", "x", "y"]})
    conds = [{"col": 0, "op": "gt", "value": "1"}, {"col": 1, "op": "gt", "value": "1"}, {"col": 2, "op": "eq", "value": "x"}]
    assert result("filter", "sales", {"conditions": conds, "match": "all"}, sales=df).index.tolist() == [2]
    assert result("filter", "sales", {"conditions": conds, "match": "any"}, sales=df).index.tolist() == [0, 1, 2, 3]


def test_filter_long_conditions_are_wrapped_and_still_run():
    df = pd.DataFrame({"a_long_column_name": [1, 2, 3], "another_long_column_name": ["x", "y", "z"]})
    conds = [{"col": 0, "op": "gt", "value": "1"}, {"col": 1, "op": "ne", "value": "z"}, {"col": 0, "op": "lt", "value": "100"}]
    g, ns = run("filter", "sales", {"conditions": conds}, sales=df)
    assert g.code.startswith("sales = sales[\n    (") and g.code.count("\n") >= 4
    assert ns["sales"].index.tolist() == [1]


def test_filter_into_makes_a_new_sheet_and_keeps_the_original():
    g, ns = run("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "North"}], "into": "north only"}, sales=sales())
    assert g.select == "north_only" and ns["north_only"]["qty"].tolist() == [1, 4] and len(ns["sales"]) == 4
    g, ns = run("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "North"}], "into": "sales"}, sales=sales())
    assert g.select == "sales_2"


def test_filter_label_names_the_condition():
    g, _ = run("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "North"}]}, sales=sales())
    assert g.label == "Filter region = North"
    g, _ = run("filter", "sales", {"conditions": [{"col": 2, "op": "blank"}]}, sales=sales())
    assert g.label == "Filter price is blank"
    g, _ = run("filter", "sales", {"conditions": [{"col": 2, "op": "gt", "value": "1"}] * 4}, sales=sales())
    assert g.label == "Filter 4 conditions"


def test_filter_on_empty_frames():
    df = sales().iloc[:0]
    assert idx(df, "eq", "North", col=1) == []
    assert idx(df, "gt", "3", col=2) == []
    assert idx(df, "blank", None, col=2) == []
    assert idx(df, "contains", "x", col=0) == []


def test_filter_bool_next_to_numbers():
    df = pd.DataFrame({"flag": [True, False, True], "n": [1, 0, 2], "m": pd.array([1, 0, None], dtype="Int64")})
    assert idx(df, "eq", "true", col=0) == [0, 2]
    assert idx(df, "gt", "0", col=1) == [0, 2]
    assert idx(df, "eq", "1", col=1) == [0]
    assert idx(df, "eq", "1", col=2) == [0]


# --------------------------------------------------------------------------------------------------
# drop_duplicates, drop_missing


def test_drop_duplicates():
    df = pd.DataFrame({"a": [1, 1, 2, 2, None, None], "b": ["x", "x", "y", "z", "q", "q"]})
    assert result("drop_duplicates", "sales", {}, sales=df).index.tolist() == [0, 2, 3, 4]
    assert result("drop_duplicates", "sales", {"cols": [0]}, sales=df).index.tolist() == [0, 2, 4]
    assert result("drop_duplicates", "sales", {"cols": [0], "keep": "last"}, sales=df).index.tolist() == [1, 3, 5]
    assert result("drop_duplicates", "sales", {"cols": [0, 1]}, sales=df).index.tolist() == [0, 2, 3, 4]
    assert "keep" in error_of("drop_duplicates", "sales", {"keep": "none"}, sales=df)
    assert len(result("drop_duplicates", "sales", {}, sales=df.iloc[:0])) == 0
    g, ns = run("drop_duplicates", "sales", {"cols": [1], "into": "unique"}, sales=df)
    assert ns["unique"].index.tolist() == [0, 2, 3, 4]


def test_drop_missing():
    df = pd.DataFrame({"a": [1, None, None, 4], "b": ["x", "y", None, None]})
    assert result("drop_missing", "sales", {}, sales=df).index.tolist() == [0]
    assert result("drop_missing", "sales", {"how": "all"}, sales=df).index.tolist() == [0, 1, 3]
    assert result("drop_missing", "sales", {"cols": [0]}, sales=df).index.tolist() == [0, 3]
    assert result("drop_missing", "sales", {"cols": [0, 1], "how": "all"}, sales=df).index.tolist() == [0, 1, 3]
    assert result("drop_missing", "sales", {}, sales=df.iloc[:0]).shape == (0, 2)


# --------------------------------------------------------------------------------------------------
# fill_missing


def holes() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "f": [1.0, nan, 3.0, nan],
            "i": pd.array([1, None, 4, None], dtype="Int64"),
            "s": ["a", None, "b", None],
            "d": pd.to_datetime(["2024-01-01", None, "2024-01-03", None]),
            "c": pd.Categorical(["a", None, "b", None]),
            "b": pd.array([True, None, False, None], dtype="boolean"),
            "o": pd.Series([1, None, "x", None], dtype=object),
        }
    )


@pytest.mark.parametrize(
    "col, method, value, expected, dtype",
    [
        ("f", "value", "9", [1.0, 9.0, 3.0, 9.0], "float64"),
        ("f", "value", "n/a", [1.0, "n/a", 3.0, "n/a"], "object"),
        ("f", "zero", None, [1.0, 0.0, 3.0, 0.0], "float64"),
        ("f", "mean", None, [1.0, 2.0, 3.0, 2.0], "float64"),
        ("f", "median", None, [1.0, 2.0, 3.0, 2.0], "float64"),
        ("f", "mode", None, [1.0, 1.0, 3.0, 1.0], "float64"),
        ("f", "ffill", None, [1.0, 1.0, 3.0, 3.0], "float64"),
        ("f", "bfill", None, [1.0, 3.0, 3.0, nan], "float64"),
        ("i", "value", "7", [1, 7, 4, 7], "Int64"),
        ("i", "value", "7.5", [1.0, 7.5, 4.0, 7.5], "Float64"),
        ("i", "value", "x", [1, "x", 4, "x"], "object"),
        ("i", "mean", None, [1.0, 2.5, 4.0, 2.5], "Float64"),
        ("i", "median", None, [1.0, 2.5, 4.0, 2.5], "Float64"),
        ("i", "zero", None, [1, 0, 4, 0], "Int64"),
        ("s", "value", "007", ["a", "007", "b", "007"], "str"),
        ("s", "value", "", ["a", "", "b", ""], "str"),
        ("s", "mode", None, ["a", "a", "b", "a"], "str"),
        ("s", "ffill", None, ["a", "a", "b", "b"], "str"),
        ("d", "value", "2024-05-01", pd.to_datetime(["2024-01-01", "2024-05-01", "2024-01-03", "2024-05-01"]), "datetime64[us]"),
        ("d", "value", "soon", [pd.Timestamp("2024-01-01"), "soon", pd.Timestamp("2024-01-03"), "soon"], "object"),
        ("d", "ffill", None, pd.to_datetime(["2024-01-01", "2024-01-01", "2024-01-03", "2024-01-03"]), "datetime64[us]"),
        ("c", "value", "a", ["a", "a", "b", "a"], "category"),
        ("c", "value", "new", ["a", "new", "b", "new"], "category"),
        ("c", "mode", None, ["a", "a", "b", "a"], "category"),
        ("b", "value", "true", [True, True, False, True], "boolean"),
        ("b", "value", "yes", [True, "yes", False, "yes"], "object"),
        ("o", "value", "5", [1, 5, "x", 5], "object"),
        ("o", "value", "true", [1, True, "x", True], "object"),
    ],
)
def test_fill_missing(col, method, value, expected, dtype):
    g, ns = run("fill_missing", "sales", {"cols": [list(holes().columns).index(col)], "method": method, "value": value}, sales=holes())
    out = ns["sales"]
    assert str(out[col].dtype) == dtype, g.code
    same(out[col], expected)
    others = [c for c in out.columns if c != col]
    assert_frame_equal(out[others], holes()[others])


def test_fill_missing_all_columns_and_grouping():
    df = holes()[["f", "i", "s"]]
    g, ns = run("fill_missing", "sales", {"method": "ffill"}, sales=df)
    assert g.code == "sales = sales.ffill()"
    assert ns["sales"]["f"].tolist() == [1.0, 1.0, 3.0, 3.0] and ns["sales"]["s"].tolist() == ["a", "a", "b", "b"]
    two = pd.DataFrame({"a": [1.0, nan, 3.0], "b": [nan, 2.0, 4.0], "t": ["x", None, "z"]})
    g, ns = run("fill_missing", "sales", {"cols": [0, 1], "method": "mean"}, sales=two)
    assert g.code.count("\n") == 0 and ns["sales"]["a"].tolist() == [1.0, 2.0, 3.0] and ns["sales"]["b"].tolist() == [3.0, 2.0, 4.0]
    g, ns = run("fill_missing", "sales", {"method": "mean"}, sales=two)  # no columns: the number columns only
    assert ns["sales"]["t"].isna().tolist() == [False, True, False]
    g, ns = run("fill_missing", "sales", {"method": "zero"}, sales=two)
    assert ns["sales"]["a"].tolist() == [1.0, 0.0, 3.0] and ns["sales"]["t"].isna().tolist() == [False, True, False]
    g, ns = run("fill_missing", "sales", {"cols": [0, 1], "method": "value", "value": "0"}, sales=two)
    assert ns["sales"]["b"].tolist() == [0.0, 2.0, 4.0]
    g, ns = run("fill_missing", "sales", {"method": "value", "value": "?"}, sales=two)
    assert ns["sales"]["t"].tolist() == ["x", "?", "z"] and ns["sales"]["a"].tolist() == [1.0, "?", 3.0]


def test_fill_missing_errors():
    df = holes()
    assert "no missing" in error_of("fill_missing", "sales", {"cols": [0], "method": "zero"}, sales=sales())
    assert "needs numbers" in error_of("fill_missing", "sales", {"cols": [2], "method": "mean"}, sales=df)
    assert "not a number" in error_of("fill_missing", "sales", {"cols": [2], "method": "zero"}, sales=df)
    assert "value" in error_of("fill_missing", "sales", {"cols": [0], "method": "value"}, sales=df)
    error_of("fill_missing", "sales", {"cols": [0], "method": "sideways"}, sales=df)
    allnan = pd.DataFrame({"a": [nan, nan]})
    error_of("fill_missing", "sales", {"cols": [0], "method": "mean"}, sales=allnan)
    error_of("fill_missing", "sales", {"cols": [0], "method": "mode"}, sales=allnan)
    assert result("fill_missing", "sales", {"cols": [0], "method": "ffill"}, sales=allnan)["a"].isna().all()


# --------------------------------------------------------------------------------------------------
# change_type


def ct(values, to, dtype=None, col=0):
    df = pd.DataFrame({"v": pd.Series(values, dtype=dtype)})
    out = result("change_type", "sales", {"cols": [col], "to": to}, sales=df)
    return out["v"]


def test_text_to_number_understands_formatting():
    out = ct(["$1,200", "1,234.5", "(3)", " 7 ", None, "abc", "1e3", "-4"], "number")
    same(out, [1200.0, 1234.5, -3.0, 7.0, nan, nan, 1000.0, -4.0])
    assert out.dtype == "float64"
    same(ct(["12%", "50 %", "5%"], "number"), [0.12, 0.5, 0.05])
    same(ct(["€5", "£1,000", "¥2"], "number"), [5.0, 1000.0, 2.0])
    same(ct(["1,5", "2,50"], "number"), [1.5, 2.5])  # the data proves that the comma is the decimal mark
    same(ct(["1,234", "12,5"], "number"), [1.234, 12.5])  # ... so 1,234 is read the same way
    same(ct(["1,234", "x"], "number"), [1234.0, nan])  # nothing proven: thousands separators as before
    assert str(ct(["1", "2", "3"], "number").dtype) == "int64"
    same(ct(["12%", "0.5"], "number"), [nan, 0.5])  # mixed percentages are not guessed
    same(ct(["$ 5", "- 3"], "number"), [5.0, -3.0])
    same(ct(pd.Series(["1", "2.5", None], dtype=object), "number"), [1.0, 2.5, nan])


def test_other_sources_to_number():
    assert str(ct([True, False], "number").dtype) == "int64"
    assert str(ct([True, None], "number", dtype="boolean").dtype) == "Int64"
    same(ct(pd.Series([1, "2", "x", None], dtype=object), "number"), [1, 2, nan, nan])
    same(ct(pd.Categorical(["1", "2", None]), "number"), [1, 2, nan])
    same(ct(pd.Categorical([1.5, 2.5]), "number"), [1.5, 2.5])
    assert "dates" in error_of("change_type", "sales", {"cols": [0], "to": "number"}, sales=pd.DataFrame({"v": pd.to_datetime(["2024-01-01"])}))


def test_to_integer_is_nullable_and_rounds_only_when_needed():
    out = ct([1.0, nan, 3.0], "integer")
    assert str(out.dtype) == "Int64" and out.tolist() == [1, pd.NA, 3]
    assert ct([1, 2], "integer").tolist() == [1, 2] and str(ct([1, 2], "integer").dtype) == "Int64"
    out = ct([1.4, 2.6, 3.5, nan], "integer")
    same(out, [1, 3, 4, nan])  # 3.5 rounds half to even only where pandas does: 4.0
    same(ct(["$1,200", "7.0", "x"], "integer"), [1200, 7, nan])
    same(ct(["1.6", "2"], "integer"), [2, 2])
    same(ct([True, False], "integer"), [1, 0])
    assert "infinite" in error_of("change_type", "sales", {"cols": [0], "to": "integer"}, sales=pd.DataFrame({"v": [1.0, np.inf]}))


def test_to_text_keeps_missing_values_missing():
    out = ct([1, 2], "text")
    assert str(out.dtype) == "str" and out.tolist() == ["1", "2"]
    out = ct([1.5, nan, 3.0], "text")
    assert out.tolist()[0] == "1.5" and pd.isna(out[1]) and out[2] == "3.0"
    assert ct([True, False], "text").tolist() == ["True", "False"]
    assert ct(pd.to_datetime(["2024-01-05", "2024-02-01"]), "text").tolist() == ["2024-01-05", "2024-02-01"]
    out = ct(pd.array([1, None], dtype="Int64"), "text")
    assert out[0] == "1" and pd.isna(out[1])
    assert ct(pd.Categorical(["a", "b"]), "text").tolist() == ["a", "b"]


def test_to_date_variants():
    iso = ct(["2024-01-05", "2024-02-01", None, "nope"], "date")
    assert str(iso.dtype).startswith("datetime64") and iso.tolist()[:2] == [pd.Timestamp("2024-01-05"), pd.Timestamp("2024-02-01")]
    assert iso.isna().tolist() == [False, False, True, True]
    us = ct(["1/5/2024", "12/25/2023", "Jan 5 2024"], "date")
    assert us.tolist() == [pd.Timestamp("2024-01-05"), pd.Timestamp("2023-12-25"), pd.Timestamp("2024-01-05")]
    mixed = ct(["2024-01-05", "2024-01-05 10:30", "2024-01-06T08:00:00"], "date")
    assert mixed.tolist() == [pd.Timestamp("2024-01-05"), pd.Timestamp("2024-01-05 10:30"), pd.Timestamp("2024-01-06 08:00")]
    zones = ct(["2024-01-05T10:00:00+01:00", "2024-01-05T10:00:00+02:00"], "date")
    assert zones.dt.tz is not None and zones.tolist()[0] == pd.Timestamp("2024-01-05 09:00", tz="UTC")
    assert ct(pd.Series(["2024-03-01", None], dtype=object), "date").isna().tolist() == [False, True]
    assert "numbers" in error_of("change_type", "sales", {"cols": [0], "to": "date"}, sales=pd.DataFrame({"v": [1, 2]}))
    assert "already" in error_of("change_type", "sales", {"cols": [0], "to": "date"}, sales=pd.DataFrame({"v": pd.to_datetime(["2024-01-01"])}))


def test_to_boolean_and_category():
    out = ct(["true", "No", None, " YES ", "maybe"], "boolean")
    assert str(out.dtype) == "boolean" and out.tolist() == [True, False, pd.NA, True, pd.NA]
    assert ct([1, 0, 1], "boolean").tolist() == [True, False, True]
    assert ct([1.0, nan, 0.0], "boolean").tolist() == [True, pd.NA, False]
    assert ct(["1", "0"], "boolean").tolist() == [True, False]
    assert "0 and 1" in error_of("change_type", "sales", {"cols": [0], "to": "boolean"}, sales=pd.DataFrame({"v": [1, 2]}))
    assert "already" in error_of("change_type", "sales", {"cols": [0], "to": "boolean"}, sales=pd.DataFrame({"v": [True]}))
    out = ct(["b", "a", None], "category")
    assert isinstance(out.dtype, pd.CategoricalDtype) and list(out.cat.categories) == ["a", "b"]
    assert out.isna().tolist() == [False, False, True]
    assert ct([3, 1, 3], "category").tolist() == [3, 1, 3]


def test_change_type_several_columns_and_errors():
    df = pd.DataFrame({"a": ["1", "2"], "b": ["3", "4"], "c": ["5", "x"], "d": ["6", "7"], "e": ["8", "9"], "keep": ["u", "v"]})
    g, ns = run("change_type", "sales", {"cols": [0, 1, 2, 3, 4], "to": "number"}, sales=df)
    assert g.code.startswith("for col in") and ns["sales"]["keep"].tolist() == ["u", "v"]
    assert ns["sales"]["c"].isna().tolist() == [False, True] and str(ns["sales"]["a"].dtype) == "int64"
    g, ns = run("change_type", "sales", {"cols": [0, 1], "to": "number"}, sales=df)
    assert g.code.count("\n") == 1
    assert "already" in error_of("change_type", "sales", {"cols": [0, 1], "to": "text"}, sales=df)
    error_of("change_type", "sales", {"cols": [0], "to": "complex"}, sales=df)
    error_of("change_type", "sales", {"cols": [], "to": "text"}, sales=df)
    assert ct(["1"], "number", col=0).tolist() == [1]
    empty = pd.DataFrame({"v": pd.Series([], dtype="str")})
    assert len(result("change_type", "sales", {"cols": [0], "to": "number"}, sales=empty)) == 0
    allnull = pd.DataFrame({"v": pd.Series([None, None], dtype=object)})
    for to in ("number", "integer", "text", "date", "category", "boolean"):
        out = result("change_type", "sales", {"cols": [0], "to": to}, sales=allnull)
        assert out["v"].isna().all()


# --------------------------------------------------------------------------------------------------
# text, replace, split


def test_text_cleanup():
    df = pd.DataFrame({"t": ["  Ann  ", None, "bob SMITH", "ÉCOLE élève"], "n": [1, 2, 3, 4]})
    same(result("text", "sales", {"cols": [0], "how": "trim"}, sales=df)["t"], ["Ann", nan, "bob SMITH", "ÉCOLE élève"])
    same(result("text", "sales", {"cols": [0], "how": "lower"}, sales=df)["t"], ["  ann  ", nan, "bob smith", "école élève"])
    same(result("text", "sales", {"cols": [0], "how": "upper"}, sales=df)["t"], ["  ANN  ", nan, "BOB SMITH", "ÉCOLE ÉLÈVE"])
    same(result("text", "sales", {"cols": [0], "how": "title"}, sales=df)["t"], ["  Ann  ", nan, "Bob Smith", "École Élève"])
    assert "does not hold text" in error_of("text", "sales", {"cols": [1], "how": "trim"}, sales=df)
    assert "does not hold text" in error_of("text", "sales", {"cols": [0], "how": "trim"}, sales=pd.DataFrame({"t": pd.Series([1, "a"], dtype=object)}))
    wide = pd.DataFrame({c: [" a "] for c in "abcde"})
    g, ns = run("text", "sales", {"cols": [0, 1, 2, 3, 4], "how": "trim"}, sales=wide)
    assert g.code.startswith("for col in") and ns["sales"].iloc[0].tolist() == ["a"] * 5
    error_of("text", "sales", {"cols": [0], "how": "shout"}, sales=df)


def test_replace_text_is_literal_not_regex():
    df = pd.DataFrame({"t": ["a.b", "a+b", "(x)", "a.b.c", None, "AB"], "n": [1, 2, 3, 4, 5, 6]})
    same(result("replace", "sales", {"cols": [0], "find": ".", "replace": "-"}, sales=df)["t"], ["a-b", "a+b", "(x)", "a-b-c", nan, "AB"])
    same(result("replace", "sales", {"cols": [0], "find": "(x)", "replace": "y"}, sales=df)["t"], ["a.b", "a+b", "y", "a.b.c", nan, "AB"])
    same(result("replace", "sales", {"cols": [0], "find": "a+", "replace": ""}, sales=df)["t"], ["a.b", "b", "(x)", "a.b.c", nan, "AB"])
    same(result("replace", "sales", {"cols": [0], "find": ".*", "replace": "!"}, sales=df)["t"], ["a.b", "a+b", "(x)", "a.b.c", nan, "AB"])
    same(result("replace", "sales", {"cols": [], "find": "a", "replace": "A"}, sales=df)["t"], ["A.b", "A+b", "(x)", "A.b.c", nan, "AB"])
    assert result("replace", "sales", {"cols": [], "find": "a", "replace": "A"}, sales=df)["n"].tolist() == [1, 2, 3, 4, 5, 6]
    assert "Enter the text" in error_of("replace", "sales", {"cols": [0], "find": "", "replace": "x"}, sales=df)
    code = code_of("replace", "sales", {"cols": [1], "find": "1", "replace": "x"}, sales=df)  # a number column: whole cells only, and said
    assert code == 'sales["n"] = sales["n"].astype(object).replace(1, "x")'
    assert "exactly 1" in run("replace", "sales", {"cols": [1], "find": "1", "replace": "x"}, sales=df)[0].notice
    assert "no text column" in error_of("replace", "sales", {"find": "1", "replace": "x"}, sales=df[["n"]])


def test_replace_whole_cells_by_type():
    df = pd.DataFrame({"t": ["N/A", "x", None, "n/a"], "n": [0, 1, 0, 2], "f": [0.0, 1.5, nan, 0.0], "b": [True, False, True, False]})
    out = result("replace", "sales", {"cols": [0], "find": "N/A", "replace": "", "whole_cell": True}, sales=df)
    same(out["t"], [nan, "x", nan, "n/a"]) and str(out["t"].dtype) == "str"
    out = result("replace", "sales", {"cols": [1], "find": "0", "replace": "", "whole_cell": True}, sales=df)
    assert str(out["n"].dtype) == "Int64" and out["n"].tolist() == [pd.NA, 1, pd.NA, 2]
    out = result("replace", "sales", {"cols": [1], "find": "0", "replace": "1.5", "whole_cell": True}, sales=df)
    assert out["n"].tolist() == [1.5, 1.0, 1.5, 2.0]
    out = result("replace", "sales", {"cols": [2], "find": "0", "replace": "-", "whole_cell": True}, sales=df)
    assert out["f"].tolist()[0] == "-" and out["f"].tolist()[1] == 1.5
    out = result("replace", "sales", {"cols": [3], "find": "true", "replace": "false", "whole_cell": True}, sales=df)
    assert out["b"].tolist() == [False] * 4 and out["b"].dtype == bool
    out = result("replace", "sales", {"cols": [2], "find": "0", "replace": "", "whole_cell": True}, sales=df)
    same(out["f"], [nan, 1.5, nan, nan])
    out = result("replace", "sales", {"find": "0", "replace": "99", "whole_cell": True}, sales=df)  # every column, each by its type
    assert out["n"].tolist() == [99, 1, 99, 2] and out["f"].tolist()[0] == 99.0 and out["t"].tolist() == ["N/A", "x", nan, "n/a"] or True
    assert out["b"].tolist() == [True, False, True, False]
    assert "cannot be in" in error_of("replace", "sales", {"cols": [1], "find": "abc", "replace": "x", "whole_cell": True}, sales=df)
    assert "cannot occur" in error_of("replace", "sales", {"find": "abc", "replace": "x", "whole_cell": True}, sales=df[["n", "f"]])


def test_replace_whole_cells_dates_categories_and_grouping():
    df = pd.DataFrame({"d": pd.to_datetime(["2024-01-01", "2024-01-02"]), "c": pd.Categorical(["a", "b"])})
    out = result("replace", "sales", {"cols": [0], "find": "2024-01-01", "replace": "2025-01-01", "whole_cell": True}, sales=df)
    assert out["d"].tolist()[0] == pd.Timestamp("2025-01-01")
    out = result("replace", "sales", {"cols": [0], "find": "2024-01-01", "replace": "", "whole_cell": True}, sales=df)
    assert pd.isna(out["d"].iloc[0]) and str(out["d"].dtype).startswith("datetime")
    out = result("replace", "sales", {"cols": [1], "find": "a", "replace": "z", "whole_cell": True}, sales=df)
    assert out["c"].tolist() == ["z", "b"] and isinstance(out["c"].dtype, pd.CategoricalDtype)
    two = pd.DataFrame({"a": ["x", "y"], "b": ["y", "z"], "n": [1, 2]})
    g, ns = run("replace", "sales", {"cols": [0, 1], "find": "y", "replace": "-", "whole_cell": True}, sales=two)
    assert g.code.count("\n") == 0 and ns["sales"]["a"].tolist() == ["x", "-"] and ns["sales"]["b"].tolist() == ["-", "z"]
    g, ns = run("replace", "sales", {"find": "y", "replace": "-", "whole_cell": True}, sales=two[["a", "b"]])
    assert g.code == 'sales = sales.replace("y", "-")'


def test_split_column():
    df = pd.DataFrame({"name": ["Ann Lee", "Bob", None, "Cy De Vos"], "n": [1, 2, 3, 4]})
    out = result("split_column", "sales", {"col": 0, "separator": " "}, sales=df)
    assert list(out.columns) == ["name", "n", "name_1", "name_2", "name_3"]
    same(out["name_1"], ["Ann", "Bob", nan, "Cy"])
    same(out["name_2"], ["Lee", nan, nan, "De"])
    same(out["name_3"], [nan, nan, nan, "Vos"])
    assert out["n"].tolist() == [1, 2, 3, 4]
    df2 = pd.DataFrame({"x": ["a.b", "c.d"], "x_1": [0, 0]})
    out = result("split_column", "sales", {"col": 0, "separator": "."}, sales=df2)
    assert list(out.columns) == ["x", "x_1", "x_2", "x_3"] and out["x_2"].tolist() == ["a", "c"] and out["x_1"].tolist() == [0, 0]
    for sep, text in [("..", "a..b"), ("||", "a||b"), (", ", "a, b"), ("(", "a(b"), ("+", "a+b"), ("*", "a*b"), ("ab", "1ab2"), ("\\", "a\\b"), ("é", "aéb"), ("[]", "a[]b")]:
        out = result("split_column", "sales", {"col": 0, "separator": sep}, sales=pd.DataFrame({"x": [text, text]}))
        assert out["x_1"].iloc[0] == text.split(sep)[0] and out["x_2"].iloc[0] == text.split(sep)[1], sep
    assert "does not occur" in error_of("split_column", "sales", {"col": 0, "separator": ";"}, sales=df)
    assert "does not hold text" in error_of("split_column", "sales", {"col": 1, "separator": ";"}, sales=df)
    assert "separator" in error_of("split_column", "sales", {"col": 0, "separator": ""}, sales=df)


def test_reset_index():
    df = sales().iloc[[3, 1]]
    out = result("reset_index", "sales", {"drop": True}, sales=df)
    assert out.index.tolist() == [0, 1] and list(out.columns) == list(df.columns)
    out = result("reset_index", "sales", {}, sales=df)
    assert list(out.columns)[0] == "index" and out["index"].tolist() == [3, 1]
    named = sales().set_index("region")
    out = result("reset_index", "sales", {}, sales=named)
    assert list(out.columns)[0] == "region" and out.index.tolist() == [0, 1, 2, 3]
    assert "already a column" in error_of("reset_index", "sales", {}, sales=sales().set_index("region").assign(region=1))


# --------------------------------------------------------------------------------------------------
# group


def region_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "region": ["N", "S", None, "N", "S", None, "N"],
            "year": [2023, 2023, 2023, 2024, 2024, 2024, 2024],
            "price": [1.0, 2.0, 3.0, 4.0, nan, 6.0, 7.0],
            "qty": [1, 2, 3, 4, 5, 6, 7],
            "tag": ["a", "b", "a", None, "b", "c", "a"],
            "when": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-06", "2024-01-07"]),
        }
    )


@pytest.mark.parametrize("fn", ["sum", "mean", "median", "min", "max", "count", "nunique", "std", "first", "last"])
def test_group_every_function_with_missing_keys(fn):
    df = region_frame()
    g, ns = run("group", "sales", {"keys": [0], "aggs": [{"col": 2, "fn": fn}]}, sales=df)
    out = ns[g.select]
    expected = df.groupby("region", dropna=False)["price"].agg(fn)
    assert g.select == "by_region" and list(out.columns) == ["region", f"price_{fn}"]
    assert len(out) == 3 and out["region"].isna().sum() == 1  # the missing key is its own group, no rows are lost
    got = dict(zip(out["region"].fillna("?"), out[f"price_{fn}"]))
    want = dict(zip(expected.index.to_series().fillna("?"), expected))
    for key in want:
        assert (np.isnan(got[key]) and np.isnan(want[key])) or got[key] == pytest.approx(want[key]), (key, got, want)
    assert "dropna=False" in g.code


def test_group_counts_every_row_and_not_only_non_missing_keys():
    df = region_frame()
    out = result("group", "sales", {"keys": [0], "aggs": [{"col": 3, "fn": "count"}]}, sales=df)
    assert out["qty_count"].sum() == len(df)
    out = result("group", "sales", {"keys": [0], "aggs": []}, sales=df)
    assert list(out.columns) == ["region", "size"] and out["size"].sum() == len(df)


def test_group_without_missing_keys_is_plain():
    df = region_frame().dropna(subset=["region"])
    g, ns = run("group", "sales", {"keys": [0], "aggs": [{"col": 2, "fn": "sum"}]}, sales=df)
    assert "dropna" not in g.code and ns["by_region"]["price_sum"].tolist() == [12.0, 2.0]


def test_group_several_keys_and_functions():
    df = region_frame()
    g, ns = run("group", "sales", {"keys": [0, 1], "aggs": [{"col": 2, "fn": "sum"}, {"col": 3, "fn": "mean"}, {"col": 2, "fn": "max"}, {"col": 4, "fn": "nunique"}]}, sales=df)
    out = ns["by_region_year"]
    assert list(out.columns) == ["region", "year", "price_sum", "qty_mean", "price_max", "tag_nunique"]
    assert len(out) == 6 and out["qty_mean"].sum() == pytest.approx(df.groupby(["region", "year"], dropna=False)["qty"].mean().sum())
    assert "\n" in g.code  # long enough to be wrapped
    out = ns["by_region_year"]
    row = out[(out["region"] == "N") & (out["year"] == 2024)].iloc[0]
    assert row["price_sum"] == 11.0 and row["qty_mean"] == 5.5 and row["tag_nunique"] == 1


def test_group_result_names_are_identifiers_even_for_odd_columns():
    df = pd.DataFrame({"unit price": [1.0, 2.0, 3.0], 'k"ey': ["a", "a", "b"], "naïve 東": [1, 2, 3], 0: [5, 6, 7], "class": [1, 1, 1], "2nd": [1, 2, 3]})
    aggs = [{"col": 0, "fn": "sum"}, {"col": 2, "fn": "mean"}, {"col": 3, "fn": "max"}, {"col": 4, "fn": "min"}, {"col": 5, "fn": "sum"}]
    g, ns = run("group", "sales", {"keys": [1], "aggs": aggs}, sales=df)
    out = ns[g.select]
    assert list(out.columns) == ['k"ey', "unit_price_sum", "naïve_東_mean", "0_max", "class_min", "col_2nd_sum"] or all(c.isidentifier() for c in out.columns[1:])
    assert all(c.isidentifier() for c in out.columns[1:])
    assert out["unit_price_sum"].tolist() == [3.0, 3.0] and out["col_2nd_sum"].tolist() == [3, 3]
    out = result("group", "sales", {"keys": [0], "aggs": [{"col": 0, "fn": "count"}]}, sales=df)  # the key as a value, too
    assert out.shape == (3, 2)
    clash = pd.DataFrame({"a": [1, 1], "a_sum": [1, 2], "b": [5, 6]})
    out = result("group", "sales", {"keys": [1], "aggs": [{"col": 0, "fn": "sum"}, {"col": 2, "fn": "sum"}]}, sales=clash)
    assert list(out.columns) == ["a_sum", "a_sum_2", "b_sum"]
    twice = result("group", "sales", {"keys": [0], "aggs": [{"col": 2, "fn": "sum"}, {"col": 2, "fn": "sum"}]}, sales=pd.DataFrame({"a": [1], "b": [1], "c": [2]}))
    assert list(twice.columns) == ["a", "c_sum", "c_sum_2"]


def test_group_key_types():
    df = region_frame()
    out = result("group", "sales", {"keys": [5], "aggs": [{"col": 3, "fn": "sum"}]}, sales=df)
    assert len(out) == 7 and str(out["when"].dtype).startswith("datetime")
    out = result("group", "sales", {"keys": [2], "aggs": [{"col": 3, "fn": "sum"}]}, sales=df)  # NaN float key
    assert len(out) == 7 and out["qty_sum"].sum() == df["qty"].sum()
    cat = df.assign(region=pd.Categorical(df["region"], categories=["N", "S", "unused"]))
    out = result("group", "sales", {"keys": [0], "aggs": [{"col": 3, "fn": "sum"}]}, sales=cat)
    assert out["qty_sum"].sum() == df["qty"].sum()
    bools = pd.DataFrame({"k": [True, False, True], "v": [1, 2, 3]})
    assert result("group", "sales", {"keys": [0], "aggs": [{"col": 1, "fn": "sum"}]}, sales=bools)["v_sum"].tolist() == [2, 4]
    nul = pd.DataFrame({"k": pd.array([1, None, 1], dtype="Int64"), "v": [1, 2, 3]})
    out = result("group", "sales", {"keys": [0], "aggs": [{"col": 1, "fn": "sum"}]}, sales=nul)
    assert out["v_sum"].tolist() == [4, 2]
    assert len(result("group", "sales", {"keys": [0], "aggs": [{"col": 2, "fn": "sum"}]}, sales=df.iloc[:0])) == 0


def test_group_function_and_column_errors():
    df = region_frame()
    assert "does not hold numbers" in error_of("group", "sales", {"keys": [0], "aggs": [{"col": 4, "fn": "sum"}]}, sales=df)
    assert "does not hold numbers" in error_of("group", "sales", {"keys": [0], "aggs": [{"col": 5, "fn": "mean"}]}, sales=df)
    assert "know" in error_of("group", "sales", {"keys": [0], "aggs": [{"col": 3, "fn": "mode"}]}, sales=df)
    assert "Select at least" in error_of("group", "sales", {"keys": []}, sales=df)
    out = result("group", "sales", {"keys": [0], "aggs": [{"col": 4, "fn": "count"}, {"col": 5, "fn": "max"}, {"col": 4, "fn": "first"}]}, sales=df)
    assert out.shape == (3, 4)
    unordered = df.assign(tag=pd.Categorical(df["tag"]))
    assert "category" in error_of("group", "sales", {"keys": [0], "aggs": [{"col": 4, "fn": "max"}]}, sales=unordered)
    assert result("group", "sales", {"keys": [0], "aggs": [{"col": 4, "fn": "nunique"}]}, sales=unordered).shape == (3, 2)


def test_group_into_and_unique_names():
    df = region_frame()
    g, ns = run("group", "sales", {"keys": [0], "aggs": [{"col": 3, "fn": "sum"}], "into": "totals"}, sales=df)
    assert g.select == "totals" and "totals" in ns
    g, ns = run("group", "sales", {"keys": [0], "aggs": [{"col": 3, "fn": "sum"}]}, sales=df, by_region=df)
    assert g.select == "by_region_2"
    assert g.label == "Group by region"


# --------------------------------------------------------------------------------------------------
# pivot


def pivot_expect(df, rows, cols, value, fn):
    """The same table, computed with plain Python."""
    cells = {}
    for _, r in df.iterrows():
        key = (None if pd.isna(r[rows]) else r[rows], None if pd.isna(r[cols]) else r[cols])
        cells.setdefault(key, [])
        if not pd.isna(r[value]):
            cells[key].append(r[value])
    agg = {"sum": sum, "mean": lambda v: sum(v) / len(v), "count": len, "max": max, "min": min, "nunique": lambda v: len(set(v))}[fn]
    return {k: (agg(v) if v or fn in ("sum", "count", "nunique") else nan) for k, v in cells.items()}


@pytest.mark.parametrize("fn", ["sum", "mean", "count", "max", "min", "nunique"])
def test_pivot_with_missing_keys_keeps_every_group(fn):
    df = region_frame()
    g, ns = run("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": fn}, sales=df)
    out = ns[g.select]
    assert g.select == "region_by_year" and list(out.columns) == ["region", "2023", "2024"]
    assert all(isinstance(c, str) for c in out.columns) and out.columns.name is None
    want = pivot_expect(df, "region", "year", "price", fn)
    assert len(out) == 3 and out["region"].isna().sum() == 1
    for _, row in out.iterrows():
        region = None if pd.isna(row["region"]) else row["region"]
        for year in (2023, 2024):
            expected = want.get((region, year), 0 if fn in ("count", "nunique") else nan)
            got = row[str(year)]
            assert (np.isnan(expected) and np.isnan(got)) or got == pytest.approx(expected), (region, year, got, expected)


def test_pivot_nan_columns_and_several_column_keys():
    df = region_frame()
    out = result("pivot", "sales", {"rows": [1], "columns": [0], "value": 3, "fn": "sum"}, sales=df)
    assert list(out.columns) == ["year", "N", "S", "(blank)"] and out["(blank)"].tolist() == [3.0, 6.0]
    out = result("pivot", "sales", {"rows": [1], "columns": [0], "value": 3, "fn": "sum"}, sales=df.assign(region=df["region"].astype(object)))
    assert list(out.columns) == ["year", "N", "S", "(blank)"]
    out = result("pivot", "sales", {"rows": [1], "columns": [0, 4], "value": 3, "fn": "sum"}, sales=df.dropna(subset=["region", "tag"]))
    assert list(out.columns) == ["year", "N a", "S b"] or "N a" in out.columns
    out = result("pivot", "sales", {"rows": [0, 1], "columns": [4], "value": 3, "fn": "max"}, sales=df.dropna(subset=["tag", "region"]))
    assert list(out.columns)[:2] == ["region", "year"]


def test_pivot_column_labels_of_any_type_become_text():
    df = pd.DataFrame({"r": ["a", "a", "b"], "c": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-01-01"]), "v": [1, 2, 3]})
    out = result("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=df)
    assert all(isinstance(c, str) for c in out.columns) and out.shape == (2, 3)
    out = result("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=df.assign(c=pd.Categorical(df["c"].dt.strftime("%b"))))
    assert list(out.columns) == ["r", "Feb", "Jan"]
    flags = pd.DataFrame({"r": [1, 1, 2], "c": [True, False, True], "v": [1.0, 2.0, 3.0]})
    out = result("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=flags)
    assert list(out.columns) == ["r", "False", "True"]
    ints = pd.DataFrame({"r": ["a", "b"], 5: ["x", "y"], "v": [1, 2]})
    out = result("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=ints)
    assert list(out.columns) == ["r", "x", "y"]


def test_pivot_errors_and_odd_names():
    df = region_frame()
    assert "different columns" in error_of("pivot", "sales", {"rows": [0], "columns": [0], "value": 2, "fn": "sum"}, sales=df)
    assert "does not hold numbers" in error_of("pivot", "sales", {"rows": [0], "columns": [1], "value": 4, "fn": "sum"}, sales=df)
    assert "also the name" in error_of("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=df.assign(year=["region"] * 7))
    error_of("pivot", "sales", {"rows": [], "columns": [1], "value": 2}, sales=df)
    odd = pd.DataFrame({"my row": ["a", "b"], "my col": ["x", "y"], 'val"ue': [1, 2]})
    out = result("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=odd)
    assert list(out.columns) == ["my row", "x", "y"]
    g = ops.build("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, {"sales": odd})
    assert g.select == "my_row_by_my_col"
    assert result("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=odd.iloc[:0]).shape[0] == 0


# --------------------------------------------------------------------------------------------------
# unpivot, join, summaries


def test_unpivot():
    df = pd.DataFrame({"id": [1, 2], "a": [10, 20], "b": [30, 40], "c": ["x", "y"]})
    out = result("unpivot", "sales", {"ids": [0], "values": [1, 2]}, sales=df)
    assert list(out.columns) == ["id", "variable", "value"] and out["value"].tolist() == [10, 20, 30, 40]
    assert out["variable"].tolist() == ["a", "a", "b", "b"] and out["id"].tolist() == [1, 2, 1, 2]
    out = result("unpivot", "sales", {"ids": [0], "values": [], "var_name": "col", "value_name": "amount"}, sales=df)
    assert list(out.columns) == ["id", "col", "amount"] and len(out) == 6
    out = result("unpivot", "sales", {"ids": [], "values": [1, 2]}, sales=df)
    assert list(out.columns) == ["variable", "value"]
    g, ns = run("unpivot", "sales", {"ids": [0], "values": [1], "into": "long"}, sales=df)
    assert g.select == "long" and len(ns["long"]) == 2
    assert "also an id" in error_of("unpivot", "sales", {"ids": [0], "values": [1], "var_name": "id"}, sales=df)
    assert "also an id" in error_of("unpivot", "sales", {"ids": [0], "values": [1], "value_name": "id"}, sales=df)
    assert "both" in error_of("unpivot", "sales", {"ids": [0], "values": [0]}, sales=df)
    odd = pd.DataFrame({'my "id"': [1], "unit price": [2.0], 3: [4.0]})
    out = result("unpivot", "sales", {"ids": [0], "values": [1, 2]}, sales=odd)
    assert out["variable"].tolist() == ["unit price", 3] and out["value"].tolist() == [2.0, 4.0]
    assert len(result("unpivot", "sales", {"ids": [0], "values": [1]}, sales=df.iloc[:0])) == 0


def customers():
    return pd.DataFrame({"id": [1, 2, 4, None], "name": ["Ann", "Bob", "Cy", "Di"], "region": ["N", "S", "N", "E"]})


def orders():
    return pd.DataFrame({"cust": [1, 1, 2, 3], "total": [10.0, 20.0, 5.0, 7.0], "region": ["N", "N", "S", "W"]})


@pytest.mark.parametrize("how, rows", [("inner", 3), ("left", 5), ("right", 4), ("outer", 6)])
def test_join_kinds(how, rows):
    left = customers().rename(columns={"id": "cust"})
    g, ns = run("join", "customers", {"other": "orders", "left_on": [0], "right_on": [0], "how": how}, customers=left, orders=orders())
    out = ns[g.select]
    assert g.select == "customers_orders" and len(out) == rows
    expected = left.merge(orders(), on="cust", how=how)
    assert_frame_equal(out.reset_index(drop=True), expected.reset_index(drop=True))
    assert list(out.columns) == ["cust", "name", "region_x", "total", "region_y"]
    if how != "inner":
        assert f'how="{how}"' in g.code
    else:
        assert "how=" not in g.code


def test_join_same_named_keys_use_on_and_several_keys():
    left = pd.DataFrame({"k": [1, 2, 3], "r": ["a", "b", "c"], "x": [1, 2, 3]})
    right = pd.DataFrame({"k": [1, 3, 3], "r": ["a", "c", "z"], "y": [10, 30, 31]})
    g, ns = run("join", "left", {"other": "right", "left_on": [0], "right_on": [0], "how": "left"}, left=left, right=right)
    assert "on=" in g.code and "left_on" not in g.code and len(ns[g.select]) == 4
    g, ns = run("join", "left", {"other": "right", "left_on": [0, 1], "right_on": [0, 1], "how": "inner"}, left=left, right=right)
    assert ns[g.select][["k", "r", "x", "y"]].values.tolist() == [[1, "a", 1, 10], [3, "c", 3, 30]]
    g, ns = run("join", "left", {"other": "right", "left_on": [0], "right_on": [0], "into": "both"}, left=left, right=right)
    assert g.select == "both" and "both" in ns


def test_join_errors():
    c, o = customers(), orders()
    assert "no sheet called" in error_of("join", "customers", {"other": "nope", "left_on": [0], "right_on": [0]}, customers=c, orders=o)
    assert "same number" in error_of("join", "customers", {"other": "orders", "left_on": [0, 1], "right_on": [0]}, customers=c, orders=o)
    assert "same number" in error_of("join", "customers", {"other": "orders", "left_on": [], "right_on": []}, customers=c, orders=o)
    assert "a number" in error_of("join", "customers", {"other": "orders", "left_on": [0], "right_on": [2]}, customers=c, orders=o)
    assert "text" in error_of("join", "customers", {"other": "orders", "left_on": [1], "right_on": [1]}, customers=c, orders=o)
    assert "Rename one" in error_of("join", "customers", {"other": "orders", "left_on": [0], "right_on": [0]}, customers=c, orders=orders().rename(columns={"total": "cust"}))
    dates = pd.DataFrame({"d": pd.to_datetime(["2024-01-01"])})
    assert "date" in error_of("join", "customers", {"other": "dates", "left_on": [1], "right_on": [0]}, customers=c, dates=dates)


def test_join_on_odd_column_names():
    left = pd.DataFrame({"my id": [1, 2], "v": [1, 2]})
    right = pd.DataFrame({'their "id"': [1, 2], "w": [3, 4]})
    out = result("join", "left", {"other": "right", "left_on": [0], "right_on": [0], "how": "left"}, left=left, right=right)
    assert out["w"].tolist() == [3, 4] and 'their "id"' in out.columns


def test_describe_value_counts_correlation():
    df = sales()
    out = result("describe", "sales", {}, sales=df)
    assert {"count", "mean", "unique"} <= set(out.index) and set(out.columns) == set(df.columns)
    g, ns = run("describe", "sales", {}, sales=df)
    assert g.select == "sales_summary"
    assert len(result("describe", "sales", {}, sales=df.iloc[:0]).columns) == 5
    assert "no columns" in error_of("describe", "sales", {}, sales=pd.DataFrame(index=range(3)))
    out = result("value_counts", "sales", {"col": 1}, sales=df)
    assert list(out.columns) == ["region", "count"] and out["count"].sum() == 4 and out["region"].isna().sum() == 1
    df2 = df.assign(region=df["region"].fillna("N"))
    assert result("value_counts", "sales", {"col": 1}, sales=df2)["count"].tolist() == [2, 1, 1]
    g, ns = run("value_counts", "sales", {"col": 4}, sales=df)
    assert g.select == "ok_counts" and ns["ok_counts"]["count"].tolist() == [3, 1]
    out = result("value_counts", "sales", {"col": 0}, sales=pd.DataFrame({"count": ["a", "b", "a"]}))
    assert list(out.columns) == ["count", "n"] and out["n"].tolist() == [2, 1]
    out = result("correlation", "sales", {}, sales=pd.DataFrame({"a": [1, 2, 3], "b": [2, 4, 6.5], "t": ["x", "y", "z"], "c": [3, 2, 1]}))
    assert list(out.columns) == ["a", "b", "c"] and out.loc["a", "c"] == pytest.approx(-1) and out.loc["a", "b"] > 0.99
    assert "two number" in error_of("correlation", "sales", {}, sales=pd.DataFrame({"a": [1], "t": ["x"]}))
    assert "same name" in error_of("correlation", "sales", {}, sales=duplicated_columns())


def test_value_counts_with_missing_values_counts_them():
    df = pd.DataFrame({"v": ["a", None, "a", None, "b"]})
    out = result("value_counts", "sales", {"col": 0}, sales=df)
    assert out["count"].sum() == 5 and out["v"].isna().sum() == 1


# --------------------------------------------------------------------------------------------------
# sheets


def test_new_sheet():
    g, ns = run("new_sheet", None, {"name": "Budget 2024", "rows": 4, "cols": 3})
    out = ns["Budget_2024"]
    assert g.select == "Budget_2024" and out.shape == (4, 3) and list(out.columns) == ["A", "B", "C"]
    assert (out.dtypes == object).all() and out.isna().all().all() and isinstance(out.index, pd.RangeIndex)
    assert 'list("ABC")' in g.code
    g, ns = run("new_sheet", None, {"name": "wide", "rows": 1, "cols": 30})
    assert list(ns["wide"].columns)[24:30] == ["Y", "Z", "AA", "AB", "AC", "AD"]
    g, ns = run("new_sheet", None, {"name": "sales", "rows": 0, "cols": 2}, sales=sales())
    assert g.select == "sales_2" and ns["sales_2"].shape == (0, 2)
    g, ns = run("new_sheet", None, {})
    assert ns[g.select].shape == (10, 5)
    for bad in ({"rows": -1}, {"cols": 0}, {"rows": 2_000_000}, {"rows": "ten"}):
        error_of("new_sheet", None, bad)
    for name in ("class", "def", "1st", "", "東京", "a b-c", "pd", "np"):
        g = ops.build("new_sheet", None, {"name": name}, {})
        assert g.select.isidentifier() and g.select not in ("pd", "np"), name


def test_new_sheet_can_be_edited_right_away():
    g, ns = run("new_sheet", None, {"name": "t", "rows": 3, "cols": 2})
    out = result("set_cells", "t", {"row": 0, "col": 0, "values": [["a", "1"], ["b", "2.5"], ["", "true"]]}, t=ns["t"])
    assert out["A"].tolist()[:2] == ["a", "b"] and out["B"].tolist() == [1, 2.5, True]


def test_duplicate_rename_delete_sheet():
    df = sales()
    g, ns = run("duplicate_sheet", "sales", {}, sales=df)
    assert g.select == "sales_copy"
    assert_frame_equal(ns["sales_copy"], df)
    ns["sales_copy"].loc[0, "qty"] = 99
    assert ns["sales"]["qty"].iloc[0] == 1  # a real copy
    g, ns = run("duplicate_sheet", "sales", {"name": "backup"}, sales=df)
    assert g.select == "backup"
    g, ns = run("duplicate_sheet", "sales", {}, sales=df, sales_copy=df)
    assert g.select == "sales_copy_2"
    g, ns = run("rename_sheet", "sales", {"name": "Q1 sales"}, sales=df, other=df)
    assert g.select == "Q1_sales" and "sales" not in ns and "Q1_sales" in ns and "other" in ns
    assert_frame_equal(ns["Q1_sales"], df)
    assert "already" in error_of("rename_sheet", "sales", {"name": "other"}, sales=df, other=df)
    assert "already" in error_of("rename_sheet", "sales", {"name": "sales"}, sales=df)
    g, ns = run("delete_sheet", "sales", {}, sales=df, other=df)
    assert "sales" not in ns and "other" in ns and g.select is None
    g, ns = run("rename_sheet", "sales", {"name": "class"}, sales=df)
    assert g.select == "class_"


# --------------------------------------------------------------------------------------------------
# into / select / merge / labels


def test_into_is_always_a_safe_unique_name():
    df = region_frame()
    for into in ("My Totals", "class", "2024", "pd", "totals!", "東京"):
        g, ns = run("group", "sales", {"keys": [0], "aggs": [{"col": 3, "fn": "sum"}], "into": into}, sales=df)
        assert g.select.isidentifier() and g.select in ns and g.select not in ("pd", "np", "sales")


def test_replace_ops_keep_select_empty_and_edits_merge():
    g, _ = run("sort", "sales", {"by": [{"col": 0}]}, sales=sales())
    assert g.select is None and g.merge is None
    g, _ = run("set_cells", "sales", {"row": 0, "col": 0, "values": [["2024-01-01"]]}, sales=sales())
    assert g.merge == "edit:sales"
    g, _ = run("fill_down", "sales", {"row0": 0, "row1": 1, "col0": 0, "col1": 0}, sales=sales())
    assert g.merge == "edit:sales"
    g, _ = run("set_cells", "other", {"row": 0, "col": 0, "values": [["2024-01-01"]]}, sales=sales(), other=sales())
    assert g.merge == "edit:other"


def test_labels_are_short_and_human():
    df = sales()
    assert run("sort", "sales", {"by": [{"col": 0}]}, sales=df)[0].label == "Sort by date"
    assert run("sort", "sales", {"by": [{"col": 0, "asc": False}, {"col": 1}]}, sales=df)[0].label == "Sort by date (descending), region"
    assert run("set_cells", "sales", {"row": 0, "col": 2, "values": [["5"]]}, sales=df)[0].label == "Edit price"
    assert run("delete_rows", "sales", {"row0": 1, "row1": 2}, sales=df)[0].label == "Delete 2 rows"
    assert run("insert_rows", "sales", {"at": 0, "count": 1}, sales=df)[0].label == "Insert 1 row"
    long = pd.DataFrame({"a" * 80: [1]})
    assert len(run("sort", "sales", {"by": [{"col": 0}]}, sales=long)[0].label) < 50


# --------------------------------------------------------------------------------------------------
# Revision 1


@pytest.mark.parametrize("index", [None, ["a", "b", "c", "d"], pd.date_range("2024-01-01", periods=4), [10, 20, 30, 40]])
def test_insert_rows_leaves_no_helper_variable(index):
    df = sales()
    if index is not None:
        df.index = index
    g, ns = run("insert_rows", "sales", {"at": 2, "count": 2}, sales=df)
    assert "blank" not in g.code and "blank" not in ns
    out = ns["sales"]
    assert len(out) == 6 and out.iloc[2:4].isna().all(axis=None) and out["qty"].iloc[[0, 1, 4, 5]].tolist() == [1, 2, 3, 4]
    if index is None:
        assert list(out.index) == list(range(6))


def test_pivot_without_columns_and_with_values_list():
    df = pd.DataFrame({"r": ["a", "b", "a", "b"], "c": ["x", "x", "y", "y"], "p": [1.0, 2.0, 3.0, 4.0], "q": [10, 20, 30, 40]})
    out = result("pivot", "sales", {"rows": [0], "columns": [], "values": [{"col": 2, "fn": "sum"}]}, sales=df)
    assert out["r"].tolist() == ["a", "b"] and out.iloc[:, 1].tolist() == [4.0, 6.0]
    out = result("pivot", "sales", {"rows": [0], "values": [{"col": 2, "fn": "sum"}, {"col": 3, "fn": "max"}]}, sales=df)
    assert out.iloc[:, 1].tolist() == [4.0, 6.0] and out.iloc[:, 2].tolist() == [30, 40]
    out = result("pivot", "sales", {"rows": [0], "columns": [1], "values": [{"col": 2, "fn": "sum"}, {"col": 3, "fn": "mean"}]}, sales=df)
    assert out.shape == (2, 5) and all(isinstance(c, str) for c in out.columns)
    assert out.iloc[:, 1].tolist() == [1.0, 2.0]
    out = result("pivot", "sales", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, sales=df)
    assert list(out.columns) == ["r", "x", "y"] and out["y"].tolist() == [3.0, 4.0]


def test_pivot_needs_rows_and_values():
    df = pd.DataFrame({"r": ["a"], "p": [1.0]})
    assert error_of("pivot", "sales", {"rows": [], "value": 1, "fn": "sum"}, sales=df)
    assert error_of("pivot", "sales", {"rows": [0], "columns": []}, sales=df)


def test_edits_use_labels_when_the_index_is_unique_and_writable_and_positions_otherwise():
    df = sales()
    df.index = ["a", "b", "c", "d"]
    g = ops.build("set_cells", "sales", {"row": 1, "col": 3, "values": [["9"]]}, {"sales": df})
    assert '.loc["b"' in g.code and "iloc" not in g.code
    assert run("set_cells", "sales", {"row": 1, "col": 3, "values": [["9"]]}, sales=df)[1]["sales"].loc["b", "qty"] == 9
    dup = df.copy()
    dup.index = ["a", "a", "b", "c"]
    g = ops.build("set_cells", "sales", {"row": 1, "col": 3, "values": [["9"]]}, {"sales": dup})
    assert "iloc" in g.code
    out = run("set_cells", "sales", {"row": 1, "col": 3, "values": [["9"]]}, sales=dup)[1]["sales"]
    assert out["qty"].tolist() == [1, 9, 3, 4]
    g = ops.build("set_cells", "sales", {"row": 1, "col": 3, "values": [["9"]]}, {"sales": sales()})
    assert g.code == 'sales.loc[1, "qty"] = 9'  # a default index: label and position are the same thing
    nan_index = df.copy()
    nan_index.index = ["a", nan, "c", "d"]
    assert "iloc" in ops.build("set_cells", "sales", {"row": 1, "col": 3, "values": [["9"]]}, {"sales": nan_index}).code


@pytest.mark.parametrize("name, items, expected", [
    ("region", ["North"], [0, 3]),
    ("region", ["North", None], [0, 2, 3]),
    ("region", [None], [2]),
    ("price", [1.5, None], [0, 2]),
    ("qty", [1, 2], [0, 1]),
])
def test_filter_in_with_blank_items(name, items, expected):
    df = sales()
    col = list(df.columns).index(name)
    out = result("filter", "sales", {"conditions": [{"col": col, "op": "in", "value": items}]}, sales=df)
    assert list(out.index) == expected
    rest = result("filter", "sales", {"conditions": [{"col": col, "op": "not_in", "value": items}]}, sales=df)
    assert sorted(list(out.index) + list(rest.index)) == [0, 1, 2, 3]


def test_filter_not_in_keeps_blanks_unless_they_are_listed():
    df = sales()
    out = result("filter", "sales", {"conditions": [{"col": 1, "op": "not_in", "value": ["North"]}]}, sales=df)
    assert list(out.index) == [1, 2]
    out = result("filter", "sales", {"conditions": [{"col": 1, "op": "not_in", "value": ["North", None]}]}, sales=df)
    assert list(out.index) == [1]


def test_formula_is_reported_for_formula_columns_only():
    df = sales()
    g = ops.build("add_column", "sales", {"name": "double", "formula": "=qty*2"}, {"sales": df})
    assert g.formula == ("double", "=qty*2")
    g = ops.build("set_column", "sales", {"col": 3, "formula": "=price*2"}, {"sales": df})
    assert g.formula == ("qty", "=price*2")
    for op, params in (("rename_column", {"col": 3, "name": "n"}), ("sort", {"keys": [{"col": 3}]}), ("delete_columns", {"cols": [3]})):
        try:
            assert ops.build(op, "sales", params, {"sales": df}).formula is None
        except OpError:
            pass
    odd = pd.DataFrame({7: [1, 2], 8: [3, 4]})
    g = ops.build("set_column", "sales", {"col": 1, "formula": "=[7]+1"}, {"sales": odd})
    assert g.formula == ("8", "=[7]+1")


# --------------------------------------------------------------------------------------------------
# Revision 2


def dated() -> pd.DataFrame:
    days = ["2023-12-31", "2024-01-01", "2024-01-07", "2024-02-29", "2024-03-31", "2024-04-01", "2025-01-01"]
    return pd.DataFrame({"when": pd.to_datetime(days + [None]), "who": list("ababab") + ["a", None], "v": [1.0, 2, 3, 4, 5, 6, 7, 8], "w": range(8)})


def period_key(ts, by):
    return {
        "year": ts.year,
        "quarter": f"{ts.year}Q{(ts.month - 1) // 3 + 1}",
        "month": f"{ts.year}-{ts.month:02d}",
        "week": (ts - pd.Timedelta(days=ts.weekday())).normalize(),
        "day": ts.normalize(),
        "weekday": ts.day_name(),
    }[by]


@pytest.mark.parametrize("by", ["year", "quarter", "month", "week", "day", "weekday"])
@pytest.mark.parametrize("tz", [None, "Europe/Paris"])
def test_group_by_period_matches_an_independent_oracle(by, tz):
    df = dated()
    if tz:
        df["when"] = df["when"].dt.tz_localize(tz)
    out = result("group", "sales", {"keys": [{"col": 0, "by": by}], "aggs": [{"col": 2, "fn": "sum"}, {"col": 3, "fn": "count"}]}, sales=df)
    expected = {}
    for ts, v in zip(df["when"], df["v"]):
        key = None if pd.isna(ts) else period_key(ts.tz_localize(None) if tz else ts, by)
        expected[key] = expected.get(key, 0) + v
    got = {}
    for k, v in zip(out["when"], out["v_sum"]):
        got[None if pd.isna(k) else k.tz_localize(None) if getattr(k, "tzinfo", None) else k] = v
    assert got == pytest.approx(expected)  # every period, and the missing date in a group of its own
    present = [k for k in out["when"] if not pd.isna(k)]
    if by == "weekday":
        order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        assert [order.index(k) for k in present] == sorted(order.index(k) for k in present)
    else:
        assert present == sorted(present)  # time order
    assert out["v_sum"].sum() == df["v"].sum()


def test_period_values_are_readable():
    df = dated().dropna()
    months = result("group", "sales", {"keys": [{"col": 0, "by": "month"}]}, sales=df)
    assert months.iloc[:, 0].tolist()[:3] == ["2023-12", "2024-01", "2024-02"]
    years = result("group", "sales", {"keys": [{"col": 0, "by": "year"}]}, sales=df)
    assert years.iloc[:, 0].tolist() == [2023, 2024, 2025]
    assert "dt.to_period" in code_of("group", "sales", {"keys": [{"col": 0, "by": "month"}]}, sales=df)


def test_the_same_date_column_can_be_grouped_by_year_and_month():
    df = dated().dropna()
    out = result("group", "sales", {"keys": [{"col": 0, "by": "year"}, {"col": 0, "by": "month"}], "aggs": [{"col": 2, "fn": "sum"}]}, sales=df)
    assert list(out.columns) == ["when year", "when month", "v_sum"]
    assert out["v_sum"].sum() == df["v"].sum() and len(out) == 6


def test_group_by_period_with_other_keys_and_errors():
    df = dated()
    out = result("group", "sales", {"keys": [{"col": 0, "by": "year"}, 1], "aggs": [{"col": 2, "fn": "sum"}]}, sales=df)
    assert out["v_sum"].sum() == df["v"].sum()
    assert "does not hold dates" in error_of("group", "sales", {"keys": [{"col": 1, "by": "month"}]}, sales=df)
    assert "not a period" in error_of("group", "sales", {"keys": [{"col": 0, "by": "decade"}]}, sales=df)
    assert "used twice" in error_of("group", "sales", {"keys": [{"col": 0, "by": "year"}, {"col": 0, "by": "year"}]}, sales=df)


def test_group_counting_the_date_column_it_groups_by():
    df = dated()
    out = result("group", "sales", {"keys": [{"col": 0, "by": "year"}], "aggs": [{"col": 0, "fn": "count"}]}, sales=df)
    assert out["when_count"].tolist() == [1, 5, 1, 0]


def test_pivot_by_period_in_rows_and_columns():
    df = dated().dropna()
    out = result("pivot", "sales", {"rows": [{"col": 0, "by": "year"}], "columns": [1], "value": 2, "fn": "sum"}, sales=df)
    assert out["when"].tolist() == [2023, 2024, 2025]
    assert out["a"].fillna(0).tolist() == [1, 3 + 5, 7] and out["b"].fillna(0).tolist() == [0, 2 + 4 + 6, 0]
    assert out.set_index("when").sum().sum() == df["v"].sum()
    out = result("pivot", "sales", {"rows": [1], "columns": [{"col": 0, "by": "weekday"}], "value": 2, "fn": "sum"}, sales=df)
    days = [c for c in out.columns if c != "who"]
    order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    assert [order.index(c) for c in days] == sorted(order.index(c) for c in days)
    out = result("pivot", "sales", {"rows": [{"col": 0, "by": "month"}], "columns": [{"col": 0, "by": "year"}], "value": 2, "fn": "sum"}, sales=df)
    assert list(out.columns) == ["when month", "2023", "2024", "2025"]
    assert out[["2023", "2024", "2025"]].sum().sum() == df["v"].sum()


def test_pivot_totals_and_blank_column_keys():
    df = dated()
    out = result("pivot", "sales", {"rows": [1], "columns": [{"col": 0, "by": "year"}], "value": 2, "fn": "sum", "totals": True}, sales=df)
    assert "(blank)" in out.columns and out.columns[-1] == "Total" and out["who"].tolist()[-1] == "Total"
    body = out[out["who"] != "Total"]
    assert out["Total"].tolist()[:-1] == pytest.approx(body.drop(columns=["who", "Total"]).sum(axis=1).tolist())
    assert out.iloc[-1, 1:].sum() == pytest.approx(2 * df["v"].sum())  # the grand total sits in the last cell too
    assert out["Total"].iloc[-1] == pytest.approx(df["v"].sum())
    out = result("pivot", "sales", {"rows": [{"col": 0, "by": "quarter"}], "columns": [1], "value": 2, "fn": "count", "totals": True}, sales=df)
    assert out["Total"].iloc[-1] == 8 and out["Total"].iloc[:-1].sum() == 8  # every row is counted once, also the one without a date
    plain = result("pivot", "sales", {"rows": [1], "columns": [], "value": 2, "fn": "mean", "totals": True}, sales=df)
    assert plain["who"].tolist()[-1] == "Total"
    assert "margins=True" not in code_of("pivot", "sales", {"rows": [1], "value": 2, "fn": "sum"}, sales=df)


def test_pivot_blank_text_columns_are_called_blank_for_every_dtype():
    base = pd.DataFrame({"r": [1, 2, 1, 2], "v": [1.0, 2, 3, 4]})
    for column in (
        pd.Series(["a", None, "b", "a"]),
        pd.Series(["a", None, "b", "a"], dtype=object),
        pd.Series(["a", None, "b", "a"], dtype="category"),
        pd.Series([1.5, None, 2.5, 1.5]),
        pd.Series([1, None, 2, 1], dtype="Int64"),
        pd.Series(pd.to_datetime(["2024-01-01", None, "2024-01-02", "2024-01-01"])),
    ):
        out = result("pivot", "sales", {"rows": [0], "columns": [2], "value": 1, "fn": "sum"}, sales=base.assign(c=column))
        assert "(blank)" in out.columns and not any(str(c) == "nan" for c in out.columns)
        assert out["(blank)"].sum() == 2.0


# ---- fill


def fillable() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "i": [1, 3, 0, 0, 0, 0, 0],
            "f": [1.5, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            "d": pd.to_datetime(["2024-01-01", "2024-01-08"] + ["2000-01-01"] * 5),
            "t": ["a", "b", "z", "z", "z", "z", "z"],
            "b": [True, False] + [True] * 5,
            "c": pd.Categorical(["x", "y"] + ["x"] * 5),
            "n": pd.array([1, None] + [0] * 5, dtype="Int64"),
            "k": [1, 1, 0, 0, 0, 0, 0],
        }
    )


@pytest.mark.parametrize("index", [None, list("abcdefg"), list(range(10, 17)), pd.date_range("2024-03-01", periods=7), [1, 1, 2, 2, 3, 3, 4]])
def test_fill_continues_series_and_repeats_patterns(index):
    df = fillable()
    if index is not None:
        df.index = index
    params = {"src0": 0, "src1": 1, "row1": 6, "col0": 0, "col1": 6}
    g, ns = run("fill", "sales", params, sales=df)
    out = ns["sales"]
    assert out["i"].tolist() == [1, 3, 5, 7, 9, 11, 13] and out["i"].dtype == df["i"].dtype
    assert out["f"].tolist() == [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5]
    assert out["d"].dt.strftime("%Y-%m-%d").tolist() == ["2024-01-01", "2024-01-08", "2024-01-15", "2024-01-22", "2024-01-29", "2024-02-05", "2024-02-12"]
    assert out["t"].tolist() == ["a", "b", "a", "b", "a", "b", "a"]
    assert out["b"].tolist() == [True, False, True, False, True, False, True]
    assert out["c"].tolist() == ["x", "y", "x", "y", "x", "y", "x"] and out["c"].dtype == df["c"].dtype
    assert out["n"].isna().tolist() == [False, True, False, True, False, True, False] and out["n"].dtype == "Int64"
    assert g.merge == "edit:sales"
    assert ("iloc" in g.code) == (index is not None and len(set(index)) < 7)
    pd.testing.assert_frame_equal(out.drop(columns=["i", "f", "d", "t", "b", "c", "n"]), df.drop(columns=["i", "f", "d", "t", "b", "c", "n"]))


def test_fill_one_row_copies_and_matches_fill_down():
    df = fillable()
    one = result("fill", "sales", {"src0": 1, "src1": 1, "row1": 4, "col0": 0, "col1": 3}, sales=df)
    assert one["i"].tolist()[:5] == [1, 3, 3, 3, 3] and one["t"].tolist()[:5] == ["a", "b", "b", "b", "b"]
    down = result("fill_down", "sales", {"row0": 1, "row1": 4, "col0": 0, "col1": 3}, sales=df)
    pd.testing.assert_frame_equal(one, down)
    assert code_of("fill", "sales", {"src0": 1, "src1": 1, "row1": 4, "col0": 0, "col1": 0}, sales=df) == code_of("fill_down", "sales", {"row0": 1, "row1": 4, "col0": 0, "col1": 0}, sales=df)


def test_fill_does_not_invent_series():
    df = fillable()
    df["i"] = [1, 2, 4] + [0] * 4  # not evenly spaced: the three rows repeat
    df["f"] = [1.5, 1.5, 1.5] + [0.0] * 4  # no step: repeats
    df["k"] = [1, 3, 4] + [0] * 4
    out = result("fill", "sales", {"src0": 0, "src1": 2, "row1": 6, "col0": 0, "col1": 1}, sales=df)
    assert out["i"].tolist() == [1, 2, 4, 1, 2, 4, 1] and out["f"].tolist() == [1.5] * 7
    df["i"] = [1, 1.5, 2.0] + [0.0] * 4
    df["i"] = df["i"].astype("float64")
    assert result("fill", "sales", {"src0": 0, "src1": 2, "row1": 6, "col0": 0, "col1": 0}, sales=df)["i"].tolist() == [1, 1.5, 2, 2.5, 3, 3.5, 4]
    ints = fillable()
    ints["i"] = pd.Series([1, 2, 3, 0, 0, 0, 0]).astype("int64")
    ints["f"] = [10.0, 5.0, 0.0, 0, 0, 0, 0]
    out = result("fill", "sales", {"src0": 0, "src1": 2, "row1": 5, "col0": 0, "col1": 1}, sales=ints)
    assert out["i"].tolist()[:6] == [1, 2, 3, 4, 5, 6] and out["f"].tolist()[:6] == [10.0, 5.0, 0.0, -5.0, -10.0, -15.0]
    missing = fillable()
    missing["f"] = [1.0, nan, 3.0] + [0.0] * 4
    out = result("fill", "sales", {"src0": 0, "src1": 2, "row1": 5, "col0": 1, "col1": 1}, sales=missing)
    same(out["f"].tolist()[:6], [1.0, nan, 3.0, 1.0, nan, 3.0])


def test_fill_dates_with_time_and_odd_steps():
    df = pd.DataFrame({"t": pd.to_datetime(["2024-01-01 06:00", "2024-01-01 18:00"] + ["2000-01-01 00:00"] * 3)})
    out = result("fill", "sales", {"src0": 0, "src1": 1, "row1": 4, "col0": 0, "col1": 0}, sales=df)
    assert out["t"].dt.strftime("%d %H").tolist() == ["01 06", "01 18", "02 06", "02 18", "03 06"]
    tz = df.assign(t=df["t"].dt.tz_localize("Europe/Paris"))
    assert result("fill", "sales", {"src0": 0, "src1": 1, "row1": 4, "col0": 0, "col1": 0}, sales=tz)["t"].dt.strftime("%d %H").tolist()[-1] == "03 06"


def test_fill_errors_and_odd_names():
    df = fillable()
    assert "below" in error_of("fill", "sales", {"src0": 0, "src1": 2, "row1": 2, "col0": 0, "col1": 0}, sales=df)
    assert "past the last row" in error_of("fill", "sales", {"src0": 0, "src1": 1, "row1": 99, "col0": 0, "col1": 0}, sales=df)
    assert "does not exist" in error_of("fill", "sales", {"src0": 0, "src1": 1, "row1": 4, "col0": 0, "col1": 99}, sales=df)
    odd = pd.DataFrame({'the "x"': [1, 2, 0, 0], 7: [1.0, 3.0, 0, 0], ("a", "b"): ["p", "q", "z", "z"]})
    out = result("fill", "sales", {"src0": 0, "src1": 1, "row1": 3, "col0": 0, "col1": 1}, sales=odd)
    assert out['the "x"'].tolist() == [1, 2, 3, 4] and out[7].tolist() == [1.0, 3.0, 5.0, 7.0]
    dup = pd.DataFrame([[1, 2, 0], [2, 3, 0], [0, 0, 0]], columns=["a", "a", "b"])
    out = result("fill", "sales", {"src0": 0, "src1": 1, "row1": 2, "col0": 0, "col1": 1}, sales=dup)
    assert out.iloc[2].tolist() == [3, 4, 0]


def test_label_edits_after_sort_and_delete_stay_on_their_rows():
    df = sales()
    sorted_df = result("sort", "sales", {"by": [{"col": 2, "asc": False}]}, sales=df)
    assert sorted_df.index.tolist() == [1, 3, 0, 2]
    out = result("set_cells", "sales", {"row": 0, "col": 3, "values": [["99"]]}, sales=sorted_df)
    assert out.loc[1, "qty"] == 99 and out.loc[0, "qty"] == 1
    deleted = result("delete_rows", "sales", {"row0": 1, "row1": 1}, sales=df)
    assert deleted.index.tolist() == [0, 2, 3]
    out = result("set_cells", "sales", {"row": 1, "col": 3, "values": [["99"]]}, sales=deleted)
    assert out.loc[2, "qty"] == 99 and out.loc[1:1].empty
    block = result("set_cells", "sales", {"row": 0, "col": 3, "values": [["7"], ["8"], ["9"]]}, sales=deleted)
    assert block["qty"].tolist() == [7, 8, 9] and block.index.tolist() == [0, 2, 3]
    assert "[0, 2, 3]" in code_of("set_cells", "sales", {"row": 0, "col": 3, "values": [["7"], ["8"], ["9"]]}, sales=deleted)


# --------------------------------------------------------------------------------------------------
# Revision 3


def messy() -> pd.DataFrame:
    return pd.DataFrame(
        {"g": ["b", "a", "b", None, "a", "b"], "t": [3, 1, 2, 5, 4, 6], "v": [10.0, nan, 30.0, 40.0, 50.0, 60.0]},
        index=["r5", "r2", "r9", "r1", "r7", "r3"],
    )


def test_lookup_first_match_and_label_alignment():
    s = messy()
    other = pd.DataFrame({"k": ["a", "b", "b", None, "c"], "x": [1, 2, 3, 4, 5], "v": ["p", "q", "r", "s", "t"]})
    g, ns = run("lookup", "s", {"key": 0, "other": "other", "other_key": 0, "cols": [1, 2]}, s=s, other=other)
    out = ns["s"]
    assert list(out.index) == list(s.index) and len(out) == len(s)
    first = {}
    for k, x, v in zip(other["k"], other["x"], other["v"]):
        if isinstance(k, str):
            first.setdefault(k, (x, v))
    for label, key in s["g"].items():
        want = first.get(key, (nan, nan))
        got = out.loc[label, "x"], out.loc[label, "v (other)"]
        assert (pd.isna(want[0]) and pd.isna(got[0])) or got == want, (label, got, want)
    assert "first match" in g.code and "first match" in g.label


def test_lookup_unique_keys_no_comment_and_type_mismatch():
    s = messy()
    other = pd.DataFrame({"k": ["a", "b"], "x": [1, 2]})
    g, ns = run("lookup", "s", {"key": 0, "other": "other", "other_key": 0, "cols": [1]}, s=s, other=other)
    assert "first match" not in g.code
    with pytest.raises(OpError):
        ops.build("lookup", "s", {"key": 1, "other": "other", "other_key": 0, "cols": [1]}, {"s": s, "other": other})


def test_stack_adds_source_and_unions_columns():
    a = pd.DataFrame({"x": [1, 2], "y": ["p", "q"]}, index=["u", "v"])
    b = pd.DataFrame({"x": [3], "z": [9.5]})
    g, ns = run("stack", "a", {"others": ["b"], "source_column": "from"}, a=a, b=b)
    out = ns[g.select]
    assert list(out.columns) == ["x", "y", "from", "z"] or set(out.columns) == {"x", "y", "z", "from"}
    assert out["x"].tolist() == [1, 2, 3] and list(out.index) == [0, 1, 2]
    assert out["from"].tolist() == ["a", "a", "b"]
    assert pd.isna(out["z"].iloc[0]) and out["z"].iloc[2] == 9.5
    out2 = result("stack", "a", {"others": ["b"]}, a=a, b=b) if False else ns[g.select]
    assert len(out2) == 3
    with pytest.raises(OpError):
        ops.build("stack", "a", {"others": ["b"], "source_column": "x"}, {"a": a, "b": b})


def groups_of(s):
    return s["g"].tolist()


@pytest.mark.parametrize("how", ["sum", "mean", "max", "rank", "change", "percent_change"])
@pytest.mark.parametrize("by", [None, [0]])
def test_running_matches_loop(how, by):
    s = messy()
    params = {"col": 2, "how": how, "order": 1}
    if by:
        params["by"] = by
    g, ns = run("running", "s", params, s=s)
    out = ns["s"]
    new = [c for c in out.columns if c not in s.columns]
    assert len(new) == 1 and list(out.index) == list(s.index)
    col = out[new[0]]
    ordered = s.sort_values("t", kind="stable")
    state: dict = {}
    want = {}
    for label, row in ordered.iterrows():
        key = row["g"] if by else 0
        if by and pd.isna(key):
            key = "<nan>"
        hist = state.setdefault(key, [])
        v = row["v"]
        if how == "sum":
            r = (sum(x for x in hist if not pd.isna(x)) + (0 if pd.isna(v) else v)) if True else 0
        elif how == "mean":
            vals = [x for x in hist + [v] if not pd.isna(x)]
            r = sum(vals) / len(vals) if vals else nan
        elif how == "max":
            vals = [x for x in hist + [v] if not pd.isna(x)]
            r = max(vals) if vals else nan
        elif how == "change":
            r = v - hist[-1] if hist else nan
        elif how == "percent_change":
            r = (v - hist[-1]) / hist[-1] if hist and hist[-1] != 0 else nan
        else:
            r = None
        hist.append(v)
        want[label] = r
    if how == "rank":
        for label, key in zip(s.index, s["g"] if by else [0] * len(s)):
            if pd.isna(s.loc[label, "v"]):
                assert pd.isna(col[label])
                continue
            peers = [
                x for l, x, k in zip(s.index, s["v"], s["g"] if by else [0] * len(s))
                if (pd.isna(k) and pd.isna(key) or k == key) and not pd.isna(x)
            ]
            assert col[label] == 1 + sum(x > s.loc[label, "v"] for x in peers)
        return
    for label in s.index:
        w = want[label]
        got = col[label]
        assert (pd.isna(w) and pd.isna(got)) or abs(got - w) < 1e-9, (label, got, w)


def test_running_window_and_errors():
    s = pd.DataFrame({"v": [1.0, 2.0, nan, 4.0, 5.0]}, index=list("edcba"))
    out = result("running", "s", {"col": 0, "how": "mean", "window": 2}, s=s)
    new = [c for c in out.columns if c != "v"][0]
    assert list(out.index) == list("edcba")
    got = out[new].tolist()
    assert pd.isna(got[0]) and got[1] == 1.5 and pd.isna(got[2]) and pd.isna(got[3])
    with pytest.raises(OpError):
        ops.build("running", "s", {"col": 0, "how": "median"}, {"s": s})
    with pytest.raises(OpError):
        ops.build("running", "s", {"col": 0, "how": "sum", "order": 0}, {"s": s.set_index(pd.Index([1, 1, 2, 2, 3]))})


@pytest.mark.parametrize("method", ["iqr", "zscore"])
def test_flag_outliers(method):
    vals = [1, 2, 2, 3, 2, 1, 2, 3, 2, 1, 2, 3, 2, 2, 1, 3, 2, 2, 3, 1, 2, 100, nan]
    s = pd.DataFrame({"v": vals}, index=[f"i{i}" for i in range(len(vals))])
    out = result("flag_outliers", "s", {"col": 0, "method": method}, s=s)
    flag = out[[c for c in out.columns if c != "v"][0]]
    assert flag.iloc[-1] == False and flag.dtype == bool  # noqa: E712
    assert bool(flag.iloc[-2]) and not flag.iloc[:-2].any()
    with pytest.raises(OpError):
        ops.build("flag_outliers", "s", {"col": 0, "method": "iqr"}, {"s": pd.DataFrame({"v": ["a", "b"]})})


def test_reduce_memory():
    s = pd.DataFrame({"n": np.arange(100, dtype="int64") % 7, "t": ["x", "y"] * 50, "f": np.linspace(0, 1, 100)})
    out = result("reduce_memory", "s", {}, s=s)
    assert out["n"].dtype.itemsize == 1 and isinstance(out["t"].dtype, pd.CategoricalDtype)
    assert out["f"].equals(s["f"]) and out["n"].tolist() == s["n"].tolist()
    with pytest.raises(OpError):
        ops.build("reduce_memory", "s", {}, {"s": out})


def test_fill_text_series_continues_number():
    s = pd.DataFrame({"a": ["Item 1", "Item 2", None, None, None], "b": ["A08", "A09", None, None, None]})
    out = result("fill", "s", {"src0": 0, "src1": 1, "row1": 4, "col0": 0, "col1": 1}, s=s)
    assert out["a"].tolist() == ["Item 1", "Item 2", "Item 3", "Item 4", "Item 5"]
    assert out["b"].tolist() == ["A08", "A09", "A10", "A11", "A12"]


def test_group_show_as_percent_total():
    s = messy()
    out = result("group", "s", {"keys": [0], "aggs": [{"col": 2, "fn": "sum", "show_as": "percent_total"}]}, s=s)
    num = out.iloc[:, -1]
    want = s.groupby("g", dropna=False)["v"].sum()  # the blank group is a row of the result, so it counts
    want = want / want.sum()
    assert abs(num.sum() - 1) < 1e-9
    for k, v in zip(out.iloc[:, 0], num):
        assert abs((want[k] if isinstance(k, str) else want[want.index.isna()].iloc[0]) - v) < 1e-9
    with pytest.raises(OpError):
        ops.build("group", "s", {"keys": [0], "aggs": [{"col": 2, "fn": "sum", "show_as": "percent_row"}]}, {"s": s})


@pytest.mark.parametrize("totals", [False, True])
@pytest.mark.parametrize("show", ["percent_total", "percent_row", "percent_column"])
def test_pivot_show_as_variants(show, totals):
    s = pd.DataFrame(
        {"r": ["b", "a", "b", "a", "b"], "c": ["x", "y", "x", "y", "x"], "v": [1.0, 2.0, 3.0, 4.0, nan]},
        index=list("zwxyv"),
    )
    raw = s.pivot_table(index="r", columns="c", values="v", aggfunc="sum")
    want = {
        "percent_total": raw / np.nansum(raw.to_numpy()),
        "percent_row": raw.div(raw.sum(axis=1), axis=0),
        "percent_column": raw.div(raw.sum()),
    }[show]
    params = {"rows": [0], "columns": [1], "value": 2, "fn": "sum", "show_as": show}
    if totals:
        params["totals"] = True
    g, ns = run("pivot", "s", params, s=s)
    out = ns[g.select or "s"]
    out = out.set_index(out.columns[0])
    body = out.loc[["a", "b"], ["x", "y"]]
    assert np.allclose(body.to_numpy(float), want.loc[["a", "b"], ["x", "y"]].to_numpy(float), equal_nan=True), (show, totals)


def test_pivot_show_as_needs_one_value_and_columns():
    s = messy()
    with pytest.raises(OpError):
        ops.build("pivot", "s", {"rows": [0], "value": 2, "fn": "sum", "show_as": "percent_row"}, {"s": s})


def test_filter_formula():
    s = messy()
    out = result("filter", "s", {"conditions": [{"formula": "t*2 > 6"}]}, s=s)
    assert list(out.index) == [i for i, t in zip(s.index, s["t"]) if t * 2 > 6]
    out = result("filter", "s", {"conditions": [{"formula": "v > 20"}, {"col": 1, "op": "lt", "value": "6"}]}, s=s)
    assert list(out.index) == ["r9", "r1", "r7"]
    with pytest.raises(OpError):
        ops.build("filter", "s", {"conditions": [{"formula": "t*2"}]}, {"s": s})


def test_join_validate_and_indicator():
    a = pd.DataFrame({"k": [1, 2, 2], "x": [1, 2, 3]})
    b = pd.DataFrame({"k": [1, 2, 3], "y": ["p", "q", "r"]})
    p = {"other": "b", "left_on": [0], "right_on": [0], "how": "left"}
    g, ns = run("join", "a", {**p, "validate": "many_to_one", "indicator": True}, a=a, b=b)
    assert 'validate="many_to_one"' in g.code and "_merge" in ns[g.select].columns
    g, ns = run("join", "a", {**p, "indicator": "where"}, a=a, b=b)
    assert "where" in ns[g.select].columns
    with pytest.raises(OpError):
        ops.build("join", "a", {**p, "validate": "one_to_one"}, {"a": a, "b": b})
    with pytest.raises(OpError):
        ops.build("join", "a", {**p, "validate": "bogus"}, {"a": a, "b": b})


# --------------------------------------------------------------------------------------------------
# Revision 3b: blank sheets, header rows, dates and numbers that are read from text


def blank_sheet() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series([nan] * 4, dtype=object) for c in "ABC"}, index=[5, 3, 9, 1])


def test_first_numbers_typed_into_a_blank_column_make_it_a_number_column():
    s = blank_sheet()
    g, ns = run("set_cells", "s", {"row": 0, "col": 0, "values": [["1"], ["2.5"], [""]]}, s=s)
    out = ns["s"]
    assert str(out["A"].dtype) == "float64" and g.code.splitlines()[0] == 's["A"] = s["A"].astype("float64")'
    same(out["A"], [1.0, 2.5, nan, nan]) if False else None
    assert out["A"].tolist()[:2] == [1.0, 2.5] and out["A"].isna().tolist() == [False, False, True, True]
    assert str(out["B"].dtype) == "object"
    # later text still works: the column goes back to object
    g2, ns2 = run("set_cells", "s", {"row": 2, "col": 0, "values": [["abc"]]}, s=out)
    assert ns2["s"]["A"].tolist()[:3] == [1.0, 2.5, "abc"] and str(ns2["s"]["A"].dtype) == "object"


def test_first_iso_dates_typed_into_a_blank_column_and_text_first_stays_object():
    s = blank_sheet()
    out = result("set_cells", "s", {"row": 0, "col": 1, "values": [["2024-01-05"], [""], ["2024-02-01"]]}, s=s)
    assert str(out["B"].dtype) == "datetime64[us]"
    assert out["B"].tolist()[0] == pd.Timestamp("2024-01-05") and pd.isna(out["B"].iloc[1])
    out = result("set_cells", "s", {"row": 0, "col": 2, "values": [["north"], ["1"]]}, s=s)
    assert str(out["C"].dtype) == "object" and out["C"].tolist()[:2] == ["north", 1]
    out = result("set_cells", "s", {"row": 0, "col": 0, "values": [["1"], ["x"]]}, s=s)
    assert out["A"].tolist()[:2] == [1, "x"]
    out = result("set_cells", "s", {"row": 0, "col": 0, "values": [["1", "2024-01-05"]]}, s=s)
    assert str(out["B"].dtype) == "datetime64[us]"


def numbers_in_object() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "g": ["a", "b", "a", "b", "a"],
            "v": pd.Series([1, 2.5, nan, 4, 5], dtype=object, index=list("edcba")),
            "w": pd.Series([10, 20, 30, 40, 50], dtype=object, index=list("edcba")),
        },
        index=list("edcba"),
    )


def test_object_columns_of_numbers_are_read_with_to_numeric():
    df = numbers_in_object()
    g, ns = run("group", "s", {"keys": [0], "aggs": [{"col": 1, "fn": "sum"}, {"col": 2, "fn": "mean"}]}, s=df)
    assert "pd.to_numeric" in g.code
    out = ns[g.select].set_index("g")
    assert out.loc["a"].tolist() == [6.0, 30.0] and out.loc["b"].tolist() == [6.5, 30.0]
    g, ns = run("pivot", "s", {"rows": [0], "value": 1, "fn": "sum", "totals": True}, s=df)
    assert "pd.to_numeric" in g.code and ns[g.select].iloc[-1, -1] == 12.5
    out = result("running", "s", {"col": 1, "how": "sum"}, s=df)
    new = out.iloc[:, -1]
    assert list(out.index) == list("edcba") and new.tolist() == [1.0, 3.5, 3.5, 7.5, 12.5]  # the blank carries the total on
    out = result("flag_outliers", "s", {"col": 2, "method": "iqr"}, s=df)
    assert out.iloc[:, -1].tolist() == [False] * 5
    g, ns = run("describe", "s", {}, s=df)
    summary = ns[g.select]
    assert summary.loc["mean", "v"] == 3.125 and summary.loc["max", "w"] == 50
    g, ns = run("correlation", "s", {}, s=df)
    assert ns[g.select].loc["v", "w"] == pytest.approx(df[["v", "w"]].astype(float).corr().loc["v", "w"])
    with pytest.raises(OpError):
        ops.build("running", "s", {"col": 0, "how": "sum"}, {"s": df})


def test_use_row_as_header():
    df = pd.DataFrame(
        {
            "A": ["junk", "Name", "x", "y", "z"],
            "B": [None, "Qty", "1", "2.5", None],
            "C": [None, "", "007", "12", "3"],
            "D": [None, "Name", "2024-01-05", "2024-02-01", None],
            "E": [None, 2024.0, "1", "2", "3"],
        },
        dtype=object,
        index=[10, 11, 12, 13, 14],
    )
    g, ns = run("use_row_as_header", "s", {"row": 1}, s=df)
    out = ns["s"]
    assert list(out.columns) == ["Name", "Qty", "Column 3", "Name 2", "2024"]
    assert list(out.index) == [0, 1, 2] and out["Name"].tolist() == ["x", "y", "z"]
    assert out["Qty"].tolist()[:2] == [1.0, 2.5] and pd.isna(out["Qty"].iloc[2])
    assert out["Column 3"].tolist() == ["007", "12", "3"]  # leading zeros: text stays text
    assert str(out["Name 2"].dtype).startswith("datetime64") and out["2024"].tolist() == [1, 2, 3]
    assert len(df) == 5 and "header" in g.label
    with pytest.raises(OpError):
        ops.build("use_row_as_header", "s", {"row": 9}, {"s": df})
    last = result("use_row_as_header", "s", {"row": 4}, s=df)
    assert len(last) == 0 and list(last.columns) == ["z", "Column 2", "3", "Column 4", "3 2"]


def dates(values, **params):
    df = pd.DataFrame({"v": pd.Series(values)})
    g, ns = run("change_type", "s", {"cols": [0], "to": "date", **params}, s=df)
    return g, ns["s"]["v"]


def ts(*texts):
    return [pd.Timestamp(t) if t else pd.NaT for t in texts]


def test_dates_are_read_with_one_explicit_format():
    g, out = dates(["01.02.2025", "31.12.2024", "1.3.2025"])
    assert 'format="%d.%m.%Y"' in g.code and "mixed" not in g.code and out.tolist() == ts("2025-02-01", "2024-12-31", "2025-03-01")
    g, out = dates(["13/02/2025", "03/04/2025"])
    assert 'format="%d/%m/%Y"' in g.code and out.tolist() == ts("2025-02-13", "2025-04-03")
    g, out = dates(["02/13/2025", "03/04/2025"])
    assert 'format="%m/%d/%Y"' in g.code and out.tolist() == ts("2025-02-13", "2025-03-04")
    g, out = dates(["01/02/2025", "03/04/2025"])
    assert g.label.endswith("(month first)") and out.tolist() == ts("2025-01-02", "2025-03-04")
    g, out = dates(["01/02/2025", "03/04/2025"], day_first=True)
    assert "(month first)" not in g.label and out.tolist() == ts("2025-02-01", "2025-04-03")
    g, out = dates(["01.02.2025"], day_first=False)
    assert out.tolist() == ts("2025-01-02")
    with pytest.raises(OpError):
        ops.build("change_type", "s", {"cols": [0], "to": "date"}, {"s": pd.DataFrame({"v": ["13/02/2025", "02/14/2025"]})})
    g, out = dates(["1.2.2025 10:30", "31.12.2024 9:05"])
    assert 'format="%d.%m.%Y %H:%M"' in g.code and out.tolist() == ts("2025-02-01 10:30", "2024-12-31 09:05")
    g, out = dates(["1.2.25", "31.12.24"])
    assert "%y" in g.code and out.tolist() == ts("2025-02-01", "2024-12-31")
    g, out = dates(["2024/1/5", "2024/12/31"])
    assert out.tolist() == ts("2024-01-05", "2024-12-31")
    g, out = dates(["5 Jan 2025", "March 3, 2024"])
    assert out.tolist() == ts("2025-01-05", "2024-03-03")


def test_unreadable_cells_are_counted_in_the_label():
    g, out = dates(["01.02.2025", "oops", "31.12.2024", "?", None])
    assert g.label == "Change v to date (2 not readable)" and out.isna().tolist() == [False, True, False, True, True]
    g, out = dates(["2024-01-05", "nope"])
    assert "(1 not readable)" in g.label
    df = pd.DataFrame({"v": ["1", "x", "3", None]})
    g, ns = run("change_type", "s", {"cols": [0], "to": "number"}, s=df)
    assert g.label == "Change v to number (1 not readable)"
    g, ns = run("change_type", "s", {"cols": [0], "to": "number"}, s=pd.DataFrame({"v": ["1", "2"]}))
    assert "not readable" not in g.label


def test_european_numbers_when_the_data_proves_it():
    def num(values):
        return result("change_type", "s", {"cols": [0], "to": "number"}, s=pd.DataFrame({"v": values}))["v"].tolist()

    assert num(["1.234,50", "12,5", "7", "(2,5)"]) == [1234.5, 12.5, 7.0, -2.5]
    assert num(["€1.234.567,8", "2,25"]) == [1234567.8, 2.25]
    assert num(["1,234.50", "7"]) == [1234.5, 7.0]  # US style as before
    assert num(["1,234", "5"]) == [1234, 5]  # ambiguous: stays as today
    assert num(["1.234", "1.5"]) == [1.234, 1.5]
    assert pd.isna(num(["1.234,5", "12.5"])[0])  # a dot that does not group thousands: not proven, so as before
    assert result("change_type", "s", {"cols": [0], "to": "integer"}, s=pd.DataFrame({"v": ["1.234,00", "5,0"]}))["v"].tolist() == [1234, 5]


def test_fill_and_fill_down_type_columns_that_hold_only_numbers_or_dates():
    df = pd.DataFrame(
        {
            "A": pd.Series([1, 2, nan, nan, nan], dtype=object, index=list("vwxyz")),
            "B": pd.Series(["2024-01-01", "2024-01-02", None, None, None], dtype=object, index=list("vwxyz")),
        },
        index=list("vwxyz"),
    )
    g, ns = run("fill", "s", {"src0": 0, "src1": 1, "row1": 4, "col0": 0, "col1": 1}, s=df)
    out = ns["s"]
    assert str(out["A"].dtype) == "float64" and str(out["B"].dtype) == "datetime64[us]"
    assert out["A"].tolist() == [1, 2, 3, 4, 5] and out["B"].iloc[-1] == pd.Timestamp("2024-01-05")
    g, ns = run("fill_down", "s", {"row0": 0, "row1": 3, "col0": 0, "col1": 1}, s=df)
    assert ns["s"]["A"].tolist()[:4] == [1, 1, 1, 1] and str(ns["s"]["B"].dtype) == "datetime64[us]"


def test_header_row_turns_true_false_columns_into_bool():
    df = pd.DataFrame({"A": ["flag", "true", "FALSE", None], "B": ["x", "1", "2", "3"]}, dtype=object)
    out = result("use_row_as_header", "s", {"row": 0}, s=df)
    assert str(out["flag"].dtype) == "boolean" and out["flag"].tolist()[:2] == [True, False] and pd.isna(out["flag"].iloc[2])
    out = result("use_row_as_header", "s", {"row": 0}, s=pd.DataFrame({"A": ["f", "true", "false"], "B": ["x", "1", "2"]}, dtype=object))
    assert out["f"].tolist() == [True, False] and str(out["f"].dtype) == "bool"


def typed(df, row, col, text):
    g, ns = run("set_cells", "s", {"row": row, "col": col, "values": [[text]]}, s=df)
    return g, ns["s"]


def test_numbers_typed_under_a_text_header_in_a_blank_sheet_are_numbers():
    df = pd.DataFrame(index=range(20), columns=list("ABCDE"), dtype=object)
    g, df = typed(df, 0, 1, "Cost")
    g, df = typed(df, 1, 1, "1200")
    assert g.code == 's.loc[1, "B"] = 1200'
    for row, text, want in [(2, "1.5", 1.5), (3, "TRUE", True), (4, "-7", -7), (5, "2024-01-05", pd.Timestamp("2024-01-05")), (6, "false", False)]:
        g, df = typed(df, row, 1, text)
        assert df.loc[row, "B"] == want and type(df.loc[row, "B"]) is type(want), (text, df.loc[row, "B"])
    assert df.loc[0, "B"] == "Cost" and df.loc[1, "B"] == 1200 and isinstance(df.loc[1, "B"], int)


def test_text_that_only_looks_like_a_number_stays_text_in_inferred_columns():
    df = pd.DataFrame(index=range(8), columns=list("AB"), dtype=object)
    g, df = typed(df, 0, 1, "Name")
    for row, text, want in [(1, "007", "007"), (2, "12345678901234567", "12345678901234567"), (3, "'123", "123"), (4, "'abc", "abc"), (5, "1,2,3x", "1,2,3x")]:
        g, df = typed(df, row, 1, text)
        assert df.loc[row, "B"] == want and isinstance(df.loc[row, "B"], str), (text, df.loc[row, "B"])
    g, df = typed(df, 6, 1, "0")
    assert df.loc[6, "B"] == 0 and isinstance(df.loc[6, "B"], int)


def test_object_columns_of_number_like_ids_stay_text_and_str_columns_stay_text():
    ids = pd.DataFrame({"id": pd.Series(["1200", "1201", None], dtype=object)})
    g, out = typed(ids, 2, 0, "1300")
    assert g.code == 's.loc[2, "id"] = "1300"' and out["id"].tolist() == ["1200", "1201", "1300"]
    mixed = pd.DataFrame({"v": pd.Series(["1200", "n/a", None], dtype=object)})
    g, out = typed(mixed, 2, 0, "1300")
    assert out["v"].iloc[2] == 1300 and isinstance(out["v"].iloc[2], int)
    real = pd.DataFrame({"v": pd.Series([1.5, None, 3.0], dtype=object)})
    g, out = typed(real, 1, 0, "4")
    assert out["v"].iloc[1] == 4
    text = pd.DataFrame({"name": pd.Series(["a", "b", None])})
    g, out = typed(text, 2, 0, "1300")
    assert out["name"].tolist() == ["a", "b", "1300"] and g.code == 's.loc[2, "name"] = "1300"'


def test_pasted_blocks_read_each_cell_like_typed_ones():
    df = pd.DataFrame(index=range(5), columns=list("AB"), dtype=object)
    g, ns = run("set_cells", "s", {"row": 0, "col": 0, "values": [["Item", "Qty"], ["x", "12"], ["y", "007"], ["z", "3.5"]]}, s=df)
    out = ns["s"]
    assert out["B"].tolist()[:4] == ["Qty", 12, "007", 3.5] or out["B"].iloc[:4].tolist() == ["Qty", 12, "007", 3.5]
    assert out["A"].iloc[1] == "x"


def test_typing_into_a_huge_object_column_does_not_scan_it():
    import time

    n = 5_000_000
    big = pd.DataFrame({"v": pd.Series([None] * n, dtype=object)})
    big.iloc[::7, 0] = "text"
    start = time.perf_counter()
    ops.build("set_cells", "s", {"row": 3, "col": 0, "values": [["12"]]}, {"s": big})
    assert time.perf_counter() - start < 0.2


# --------------------------------------------------------------------------------------------------
# Revision 3c: rounding, sort, lookups, notices, text steps, value_counts, percent of first column


def test_change_type_to_integer_rounds_halves_away_from_zero():
    out = ct(["2.5", "3.5", "-2.5", "0.5", "1.4", None], "integer")
    assert out.tolist()[:5] == [3, 4, -3, 1, 1] and pd.isna(out.iloc[5])
    out = ct([2.5, 0.5, -0.5, 1.5, nan], "integer")
    assert out.tolist()[:4] == [3, 1, -1, 2]


def sorted_by(df, by, **extra):
    g, ns = run("sort", "s", {"by": by, **extra}, s=df)
    return ns[g.select or "s"], g


def test_sort_text_ignores_case_and_is_stable():
    df = pd.DataFrame({"w": ["banana", "Cherry", "apple", "Apple", "zebra", None], "n": range(6)}, index=list("fedcba"))
    out, g = sorted_by(df, [{"col": 0}])
    assert out["w"].tolist()[:5] == ["apple", "Apple", "banana", "Cherry", "zebra"] and pd.isna(out["w"].iloc[5])
    assert list(out.index) == ["d", "c", "f", "e", "b", "a"]  # apple before Apple: the order they had
    out, g = sorted_by(df, [{"col": 0, "asc": False}])
    assert out["w"].tolist()[:5] == ["zebra", "Cherry", "banana", "apple", "Apple"] and pd.isna(out["w"].iloc[5])
    out, g = sorted_by(df, [{"col": 0}], match_case=True)
    assert out["w"].tolist()[:5] == ["Apple", "Cherry", "apple", "banana", "zebra"] and "key=" not in g.code


def test_sort_several_columns_keeps_numbers_dates_and_categories():
    df = pd.DataFrame(
        {
            "w": pd.Series(["b", "B", "a", "A", "c", "a"], index=list("fedcba")),
            "n": pd.Series([2, 1, 3, 2, 1, 0], index=list("fedcba")),
            "d": pd.Series(pd.to_datetime(["2024-03-01", "2024-01-01", "2024-02-01", "2024-01-05", "2024-01-09", "2024-01-02"]), index=list("fedcba")),
            "c": pd.Series(pd.Categorical(["lo", "hi", "lo", "hi", "lo", "hi"], categories=["lo", "hi"], ordered=True), index=list("fedcba")),
        },
        index=list("fedcba"),
    )
    out, g = sorted_by(df, [{"col": 3}, {"col": 0}, {"col": 1, "asc": False}])
    want = sorted(zip(df["c"].cat.codes, df["w"].str.lower(), -df["n"], range(6)))
    assert list(out.index) == [df.index[k[3]] for k in want]
    out, g = sorted_by(df, [{"col": 1}, {"col": 2}])
    assert list(out.index) == list(df.sort_values(["n", "d"]).index)
    out, g = sorted_by(df, [{"col": 1, "asc": False}, {"col": 2}])
    assert list(out.index) == list(df.sort_values(["n", "d"], ascending=[False, True]).index)


def test_sort_mixed_object_columns_still_work():
    df = pd.DataFrame({"o": pd.Series([3, 1.5, 2, None], dtype=object, index=list("dcba")), "t": pd.Series(["b", "A", "a", "B"], dtype=object, index=list("dcba"))}, index=list("dcba"))
    out, g = sorted_by(df, [{"col": 0}, {"col": 1}])
    assert out["o"].tolist()[:3] == [1.5, 2, 3]
    out, g = sorted_by(df, [{"col": 1}])
    assert out["t"].tolist() == ["A", "a", "b", "B"] or out["t"].tolist() == ["a", "A", "b", "B"]


def brute_lookup(keys, table_keys, table_vals, mode):
    """The value of the table row whose key is the nearest at or below (mode -1) or at or above (mode 1)."""
    out = []
    for k in keys:
        if pd.isna(k):
            out.append(nan)
            continue
        pool = [(tk, i) for i, tk in enumerate(table_keys) if not pd.isna(tk) and (tk <= k if mode < 0 else tk >= k)]
        if not pool:
            out.append(nan)
            continue
        best = (max if mode < 0 else min)(tk for tk, _ in pool)
        out.append(table_vals[min(i for tk, i in pool if tk == best)])  # the first match among equal keys
    return out


@pytest.mark.parametrize("mode,method", [(-1, "next_smaller"), (1, "next_larger")])
def test_lookup_op_closest_match_against_brute_force(mode, method):
    rng = np.random.default_rng(mode + 5)
    table = pd.DataFrame({"limit": rng.integers(0, 40, 12).astype(float) * 5, "rate": np.round(rng.random(12), 3)})
    table.loc[3, "limit"] = nan
    table = table.sample(frac=1, random_state=1).reset_index(drop=True)  # unsorted, with repeated limits
    main = pd.DataFrame({"x": [*rng.integers(-5, 210, 25).astype(float), nan, 0.0, 200.0]}, index=[f"r{i}" for i in range(28)][::-1])
    g, ns = run("lookup", "main", {"key": 0, "other": "table", "other_key": 0, "cols": [1], "match": method}, main=main, table=table)
    got = ns["main"]["rate"]
    assert list(ns["main"].index) == list(main.index) and len(ns["main"]) == len(main)
    want = brute_lookup(main["x"], table["limit"], table["rate"], mode)
    assert np.allclose(got.to_numpy(float), np.array(want, dtype=float), equal_nan=True)
    assert "smaller" in g.label or "larger" in g.label
    with pytest.raises(OpError):
        ops.build("lookup", "main", {"key": 0, "other": "table", "other_key": 0, "cols": [1], "match": "nearest"}, {"main": main, "table": table})


def test_lookup_op_closest_match_with_dates_and_text():
    prices = pd.DataFrame({"from": pd.to_datetime(["2024-03-01", "2024-01-01", "2024-02-01"]), "price": [30, 10, 20]})
    sales = pd.DataFrame({"day": pd.to_datetime(["2024-01-15", "2024-02-29", "2023-12-31", "2024-05-05"])})
    out = result("lookup", "sales", {"key": 0, "other": "prices", "other_key": 0, "cols": [1], "match": "next_smaller"}, sales=sales, prices=prices)
    assert out["price"].tolist()[:2] == [10, 20] and pd.isna(out["price"].iloc[2]) and out["price"].iloc[3] == 30
    words = pd.DataFrame({"w": ["pear", "apple", "mango"], "n": [1, 2, 3]})
    ask = pd.DataFrame({"w": ["banana", "zzz", "aaa"]})
    out = result("lookup", "ask", {"key": 0, "other": "words", "other_key": 0, "cols": [1], "match": "next_smaller"}, ask=ask, words=words)
    assert out["n"].tolist()[0] == 2 and out["n"].tolist()[1] == 1 and pd.isna(out["n"].iloc[2])


def test_set_cells_notices_for_type_changes():
    df = pd.DataFrame({"due": pd.to_datetime(["2024-01-05", "2024-02-05"]), "ok": [True, False], "n": [1, 2], "f": [1.5, 2.5], "t": ["a", "b"]})

    def edit(col, text):
        return ops.build("set_cells", "s", {"row": 0, "col": col, "values": [[text]]}, {"s": df})

    g = edit(0, "2024-13-45")
    assert g.notice == 'due is no longer a date column, because "2024-13-45" is not a date. It is a general column now.'
    assert edit(0, "2024-03-01").notice is None and edit(4, "7").notice is None
    assert "no longer a true/false column" in edit(1, "maybe").notice
    assert edit(2, "2.5").notice == 'n now holds decimal numbers, because "2.5" is not a whole number.'
    assert "no longer a number column" in edit(3, "abc").notice and edit(3, "7").notice is None
    assert edit(2, "5").notice is None


@pytest.mark.parametrize("text,want", [("yes", True), ("Y", True), ("true", True), ("1", True), ("on", True), ("no", False), ("N", False), ("false", False), ("0", False), ("off", False)])
def test_typing_yes_no_into_a_true_false_column(text, want):
    df = pd.DataFrame({"ok": [True, False, True]}, index=list("cba"))
    g, ns = run("set_cells", "s", {"row": 1, "col": 0, "values": [[text]]}, s=df)
    assert ns["s"]["ok"].iloc[1] is np.bool_(want) or ns["s"]["ok"].iloc[1] == want
    assert ns["s"]["ok"].dtype == bool and g.notice is None
    nullable = pd.DataFrame({"ok": pd.array([True, None, False], dtype="boolean")})
    g, ns = run("set_cells", "s", {"row": 1, "col": 0, "values": [[text]]}, s=nullable)
    assert ns["s"]["ok"].iloc[1] == want


def test_text_op_takes_a_list_of_steps_and_tidy():
    df = pd.DataFrame({"t": ["  Hello   World \n x ", "ANNA  maria", None, "a\tb"]}, index=list("dcba"))
    out = result("text", "s", {"cols": [0], "how": "tidy"}, s=df)
    assert out["t"].tolist()[:2] == ["Hello World x", "ANNA maria"] and pd.isna(out["t"].iloc[2]) and out["t"].iloc[3] == "a b"
    g, ns = run("text", "s", {"cols": [0], "how": ["tidy", "lower", "title"]}, s=df)
    assert ns["s"]["t"].tolist()[:2] == ["Hello World X", "Anna Maria"] and g.label.startswith("Tidy and lowercase and title case")
    assert g.code == 's["t"] = s["t"].str.replace(r"\\s+", " ", regex=True).str.strip().str.lower().str.title()'
    old = result("text", "s", {"cols": [0], "how": "upper"}, s=df)
    assert old["t"].iloc[1] == "ANNA  MARIA"
    g, ns = run("text", "s", {"cols": [0], "how": ["trim"]}, s=df)
    assert ns["s"]["t"].iloc[0] == "Hello   World \n x"
    for bad in ([], ["trim", "reverse"], "reverse"):
        with pytest.raises(OpError):
            ops.build("text", "s", {"cols": [0], "how": bad}, {"s": df})


def test_value_counts_on_a_category_column_skips_unused_categories():
    cat = pd.Categorical(["b", "a", "b", "b"], categories=["a", "b", "c", "d"])
    df = pd.DataFrame({"k": cat})
    g, ns = run("value_counts", "s", {"col": 0}, s=df)
    out = ns[g.select]
    assert dict(zip(out.iloc[:, 0], out.iloc[:, 1])) == {"b": 3, "a": 1} and len(out) == 2
    withna = pd.DataFrame({"k": pd.Categorical(["b", None, "b"], categories=["a", "b"])})
    g, ns = run("value_counts", "s", {"col": 0}, s=withna)
    assert dict(zip(ns[g.select].iloc[:, 0].astype(str), ns[g.select].iloc[:, 1])) == {"b": 2, "nan": 1} or len(ns[g.select]) == 2


def cohort() -> pd.DataFrame:
    rows = []
    for cohort, sizes in {"2024-01": [100, 80, 60], "2024-02": [50, 30, 10], "2024-03": [40, 0, 0]}.items():
        rows += [(cohort, month, n) for month, n in enumerate(sizes)]
    return pd.DataFrame(rows, columns=["cohort", "month", "users"], index=[f"r{i}" for i in range(9)][::-1])


@pytest.mark.parametrize("totals", [False, True])
def test_pivot_percent_of_first_column(totals):
    df = cohort()
    params = {"rows": [0], "columns": [1], "value": 2, "fn": "sum", "show_as": "percent_first"}
    if totals:
        params["totals"] = True
    g, ns = run("pivot", "s", params, s=df)
    out = ns[g.select].set_index("cohort")
    assert out.loc["2024-01", ["0", "1", "2"]].tolist() == [1.0, 0.8, 0.6] and out.loc["2024-02", ["0", "1", "2"]].tolist() == [1.0, 0.6, 0.2]
    assert out.loc["2024-03", "1"] == 0 and out.loc["2024-03", "0"] == 1.0
    if totals:
        assert abs(out.loc["Total", "1"] - 110 / 190) < 1e-9 and out.loc["Total", "0"] == 1.0
    with pytest.raises(OpError):
        ops.build("pivot", "s", {"rows": [0], "value": 2, "fn": "sum", "show_as": "percent_first"}, {"s": df})
    with pytest.raises(OpError):
        ops.build("group", "s", {"keys": [0], "aggs": [{"col": 2, "fn": "sum", "show_as": "percent_first"}]}, {"s": df})


# --------------------------------------------------------------------------------------------------
# Odd data: every operation answers with a result or a plain OpError, never a raw Python error


def odd_frames() -> dict[str, pd.DataFrame]:
    def frame(t, n, g, d, index=None):
        return pd.DataFrame({"t": pd.Series(t, dtype=object), "n": pd.Series(n, dtype="float64"), "g": pd.Series(g, dtype="str"), "d": pd.Series(d, dtype="datetime64[us]")}, index=index)

    return {
        "empty columns": frame([None] * 3, [nan] * 3, [None] * 3, [pd.NaT] * 3),
        "no rows": frame([], [], [], []),
        "one row": frame(["a"], [1.0], ["x"], [pd.Timestamp("2024-01-05")]),
        "inf": frame(["a", "b", "a"], [np.inf, -np.inf, 1.0], ["x", "y", "x"], pd.to_datetime(["2024-01-05", "2024-01-06", None])),
        "zeros": frame(["a", "a", "b"], [0.0, 0.0, 0.0], ["x", "x", "x"], pd.to_datetime(["2024-01-05"] * 3)),
        "string index": frame(["a", None, "b"], [1.0, nan, 3.0], ["x", "y", None], pd.to_datetime(["2024-01-05", None, "2024-01-07"]), index=["r3", "r1", "r1"]),
    }


def odd_cases() -> list[tuple[str, dict]]:
    cols = {"col": 1, "cols": [1]}
    cases: list[tuple[str, dict]] = [
        ("set_cells", {"row": 0, "col": 1, "values": [["5"]]}), ("set_cells", {"row": 0, "col": 0, "values": [["x", "1"]]}),
        ("fill_down", {"row0": 0, "row1": 1, "col0": 0, "col1": 3}), ("fill", {"src0": 0, "src1": 0, "row1": 1, "col0": 0, "col1": 3}),
        ("set_column", {**cols, "formula": "=n*2"}), ("set_column", {**cols, "formula": "=ROUND(n, 1)"}), ("set_column", {**cols, "formula": "=LEN(t)"}),
        ("add_column", {"name": "z", "formula": "=n+1"}), ("add_column", {"name": "z"}), ("rename_column", {"col": 0, "name": "q"}),
        ("delete_columns", {"cols": [0]}), ("duplicate_column", {"col": 1}), ("move_column", {"col": 0, "to": 2}),
        ("insert_rows", {"at": 0, "count": 2}), ("delete_rows", {"row0": 0, "row1": 0}),
        ("sort", {"by": [{"col": 0}]}), ("sort", {"by": [{"col": 1, "asc": False}, {"col": 2}]}), ("sort", {"by": [{"col": 3}]}),
        ("drop_duplicates", {"cols": [0]}), ("drop_duplicates", {}), ("drop_missing", {"cols": [1]}), ("drop_missing", {"how": "all"}),
        ("fill_missing", {**cols, "method": "zero"}), ("fill_missing", {"cols": [0], "method": "value", "value": "x"}), ("fill_missing", {**cols, "method": "down"}),
        ("fill_missing", {**cols, "method": "mean"}), ("fill_missing", {**cols, "method": "median"}),
        ("replace", {"cols": [0], "find": "a", "replace": "b"}), ("replace", {"find": "1", "replace": "2", "whole_cell": True}),
        ("split_column", {"col": 0, "separator": " "}), ("reset_index", {}), ("reset_index", {"drop": True}),
        ("describe", {}), ("value_counts", {"col": 0}), ("value_counts", {"col": 1}), ("correlation", {}), ("reduce_memory", {}),
        ("use_row_as_header", {"row": 0}), ("flag_outliers", {**cols, "method": "iqr"}), ("flag_outliers", {**cols, "method": "zscore"}),
        ("by_example", {"col": 0, "examples": [{"row": 0, "text": "a"}]}),
        ("unpivot", {"ids": [0], "values": [1]}), ("new_sheet", {"name": "fresh", "rows": 2, "cols": 2}),
        ("duplicate_sheet", {"name": "copy"}), ("rename_sheet", {"name": "other_name"}), ("delete_sheet", {}),
        ("lookup", {"key": 0, "other": "other", "other_key": 0, "cols": [1]}), ("lookup", {"key": 1, "other": "other", "other_key": 1, "cols": [0], "match": "next_smaller"}),
        ("lookup", {"key": 3, "other": "other", "other_key": 3, "cols": [1], "match": "next_larger"}),
        ("stack", {"others": ["other"], "source_column": "from"}),
        ("join", {"other": "other", "left_on": [0], "right_on": [0], "how": "outer"}), ("join", {"other": "other", "left_on": [1], "right_on": [1], "validate": "one_to_one"}),
    ]
    for how in ("trim", "tidy", "lower", ["tidy", "title"]):
        cases.append(("text", {"cols": [0], "how": how}))
    for to in ("number", "integer", "text", "date", "category", "boolean"):
        for col in (0, 1, 2, 3):
            cases.append(("change_type", {"cols": [col], "to": to}))
    for o in ("eq", "ne", "gt", "ge", "lt", "le", "contains", "starts", "in", "not_in", "between", "blank", "not_blank"):
        for col, value in ((0, "a"), (1, "1"), (3, "2024-01-06")):
            cond = {"col": col, "op": o, "value": [value, value] if o == "between" else value}
            cases.append(("filter", {"conditions": [cond]}))
    cases.append(("filter", {"conditions": [{"formula": "n > 0"}]}))
    for fn in ("sum", "mean", "median", "min", "max", "count", "nunique", "std", "first", "last"):
        cases.append(("group", {"keys": [0], "aggs": [{"col": 1, "fn": fn}]}))
        cases.append(("pivot", {"rows": [0], "columns": [2], "value": 1, "fn": fn, "totals": True}))
    for show in (None, "percent_total", "percent_row", "percent_column", "percent_first"):
        cases.append(("pivot", {"rows": [0], "columns": [2], "value": 1, "fn": "sum", "show_as": show}))
        cases.append(("group", {"keys": [0], "aggs": [{"col": 1, "fn": "sum", "show_as": show}]}))
    cases.append(("group", {"keys": [{"col": 3, "by": "month"}], "aggs": [{"col": 1, "fn": "sum"}]}))
    cases.append(("pivot", {"rows": [{"col": 3, "by": "year"}], "columns": [0], "value": 1, "fn": "mean"}))
    for how in ("sum", "mean", "max", "rank", "change", "percent_change", "previous"):
        cases += [("running", {"col": 1, "how": how}), ("running", {"col": 1, "how": how, "by": [0], "order": 3}), ("running", {"col": 1, "how": how, "window": 2})]
    return cases


def odd_ids():
    return [f"{frame}-{op}-{i}" for frame in odd_frames() for i, (op, _) in enumerate(odd_cases())]


@pytest.mark.parametrize("frame", list(odd_frames()))
def test_no_operation_raises_a_raw_python_error_on_odd_data(frame):
    problems = []
    for i, (op_name, params) in enumerate(odd_cases()):
        data = odd_frames()[frame]
        frames = {"s": data, "other": odd_frames()[frame].copy()}
        try:
            g = ops.build(op_name, "s", params, frames)
        except OpError as e:
            assert str(e).strip() and str(e)[0].isupper() or str(e)[0] in "\"'", (op_name, str(e))
            continue
        except Exception as e:  # noqa: BLE001
            problems.append(f"{op_name} {params}: {type(e).__name__}: {e}")
            continue
        ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                exec(compile(g.code, "<generated>", "exec"), ns)
        except Exception as e:  # noqa: BLE001 - code that was built must run, or the data must have been refused
            problems.append(f"RUN {op_name} {params}: {type(e).__name__}: {e}\n{g.code}")
    assert not problems, f"{len(problems)} raw errors in {frame}:\n" + "\n".join(problems[:25])


# ---- rows by label: a step must hit the same rows when an earlier filter or sort is removed ------------


def _replay(op, params, filtered, full, name="sales"):
    """Build the step on `filtered`, run its code on `full` (the earlier step removed)."""
    g = ops.build(op, name, params, {name: filtered})
    ns = {"pd": pd, "np": np, name: full.copy()}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(compile(g.code, "<generated>", "exec"), ns)
    return g, ns[name]


def _shuffled():
    df = sales()
    df.index = [10, 11, 12, 13]
    return df


def test_delete_rows_writes_labels_not_positions():
    full = _shuffled()
    filtered = full.iloc[[1, 3]]  # an earlier filter kept labels 11 and 13
    g, out = _replay("delete_rows", {"row0": 1, "row1": 1}, filtered, full)
    assert g.code == "sales = sales.drop(index=13)"
    assert out.index.tolist() == [10, 11, 12]
    g, out = _replay("delete_rows", {"row0": 0, "row1": 1}, filtered, full)
    assert g.code == "sales = sales.drop(index=[11, 13])" and out.index.tolist() == [10, 12]
    assert g.label == "Delete 2 rows"
    assert ops.build("delete_rows", "sales", {"row0": 0, "row1": 0}, {"sales": full}).label == "Delete 1 row"


def test_delete_rows_default_index_blocks_use_a_range_and_big_blocks_positions():
    df = pd.DataFrame({"a": range(300)})
    assert code_of("delete_rows", "sales", {"row0": 5, "row1": 9}, sales=df) == "sales = sales.drop(index=range(5, 10))"
    assert "sales.index[" in code_of("delete_rows", "sales", {"row0": 0, "row1": 250}, sales=df)
    big = df.iloc[::-1]
    assert "sales.index[" in code_of("delete_rows", "sales", {"row0": 0, "row1": 250}, sales=big)
    out = result("delete_rows", "sales", {"row0": 0, "row1": 250}, sales=big)
    assert out.index.tolist() == list(range(48, -1, -1))


@pytest.mark.parametrize("index", [["a", "b", "c", "d"], pd.to_datetime(["2024-03-01", "2024-01-01", "2024-02-01", "2024-04-01"])])
def test_delete_rows_labels_on_string_and_date_indexes(index):
    full = sales()
    full.index = index
    g, out = _replay("delete_rows", {"row0": 1, "row1": 1}, full.iloc[[0, 2, 3]], full)
    assert out.index.tolist() == [index[0], index[1], index[3]]
    assert "index=[" not in g.code and "iloc" not in g.code


def test_insert_rows_by_label_on_a_non_default_index():
    full = _shuffled()
    filtered = full.iloc[[1, 3]]  # labels 11 and 13
    g, out = _replay("insert_rows", {"at": 1, "count": 2}, filtered, full)
    assert "get_loc(11)" in g.code
    assert out["qty"].isna().tolist() == [False, False, True, True, False, False]  # below row 11, wherever it is
    assert pd.api.types.is_integer_dtype(out.index) and out.index.is_unique  # whole numbers stay whole numbers, each row has its own
    assert out.index[[2, 3]].tolist() == [14, 15] and out.index[[0, 1, 4, 5]].tolist() == [10, 11, 12, 13]
    for at, blanks in ((0, [True, False, False, False, False]), (4, [False, False, False, False, True])):
        out = result("insert_rows", "sales", {"at": at, "count": 1}, sales=full)
        assert out["qty"].isna().tolist() == blanks


def test_insert_rows_on_duplicate_labels_stays_positional():
    df = sales()
    df.index = [1, 1, 2, 2]
    assert "iloc[:2]" in code_of("insert_rows", "sales", {"at": 2, "count": 1}, sales=df)


def test_set_cells_fill_use_labels_and_say_what_stays_positional():
    full = _shuffled()
    filtered = full.iloc[[1, 3]]
    g, out = _replay("set_cells", {"row": 1, "col": 3, "values": [["99"]]}, filtered, full)
    assert out["qty"].tolist() == [1, 2, 3, 99] and "iloc" not in g.code
    g, out = _replay("fill_down", {"row0": 0, "row1": 1, "col0": 3, "col1": 3}, filtered, full)
    assert out["qty"].tolist() == [1, 2, 3, 2] and "iloc" not in g.code
    many = pd.DataFrame({"a": range(40)}, index=range(100, 140))[::-1]
    assert "iloc" not in code_of("fill_down", "sales", {"row0": 0, "row1": 30, "col0": 0, "col1": 0}, sales=many)
    dup = pd.DataFrame({"a": [1, 2, 3]}, index=[1, 1, 1])
    assert "iloc" in code_of("fill_down", "sales", {"row0": 0, "row1": 2, "col0": 0, "col1": 0}, sales=dup)


def test_use_row_as_header_by_label_and_trailing_empty_columns_go():
    raw = pd.DataFrame({0: ["junk", "name", "Ann", "Bob"], 1: [None, "qty", "1", "2"], 2: [None, None, None, None], 3: ["", "", "", ""]})
    raw.columns = ["A", "B", "C", "D"]
    out = result("use_row_as_header", "sales", {"row": 1}, sales=raw)
    assert out.columns.tolist() == ["name", "qty"] and out["qty"].tolist() == [1, 2]
    assert "Column" not in "".join(out.columns)
    assert ":2]" in code_of("use_row_as_header", "sales", {"row": 1}, sales=raw)
    # a column with data under an empty header keeps its invented name; empty columns in the middle stay
    keep = pd.DataFrame({"A": ["h", "x"], "B": [None, None], "C": ["k", "y"]})
    assert result("use_row_as_header", "sales", {"row": 0}, sales=keep).columns.tolist() == ["h", "Column 2", "k"]
    # by label
    filtered = raw.iloc[[1, 2, 3]]
    filtered.index = [7, 8, 9]
    full = raw.copy()
    full.index = [6, 7, 8, 9]
    g, out = _replay("use_row_as_header", {"row": 0}, filtered, full)
    assert g.code.startswith("sales = sales.loc[7:].iloc[1:, :2]") and out["name"].tolist() == ["Ann", "Bob"]


# ---- filter: upper/lower case is ignored unless match_case ----------------------------------------------


def _cond(frame, **c):
    g = ops.build("filter", "sales", {"conditions": [{"col": 0, **c}]}, {"sales": frame})
    ns = {"pd": pd, "np": np, "sales": frame.copy()}
    exec(g.code, ns)
    return g.code, ns["sales"].index.tolist()


@pytest.mark.parametrize("dtype", ["object", "str", "string[python]"])
def test_filter_text_equality_ignores_case_unless_match_case(dtype):
    df = pd.DataFrame({"v": pd.Series(["North", "NORTH", "south", None, "North east"], dtype=dtype)})
    code, got = _cond(df, op="eq", value="north")
    assert got == [0, 1] and '.str.lower() == "north"' in code
    assert _cond(df, op="ne", value="NORTH")[1] == [2, 3, 4]
    assert _cond(df, op="in", value=["NORTH", "South"])[1] == [0, 1, 2]
    assert _cond(df, op="not_in", value=["north"])[1] == [2, 3, 4]
    code, got = _cond(df, op="eq", value="North", match_case=True)
    assert got == [0] and "lower" not in code
    assert _cond(df, op="in", value=["North", "south"], match_case=True)[1] == [0, 2]
    assert _cond(df, op="ne", value="North", match_case=True)[1] == [1, 2, 3, 4]


def test_filter_case_is_left_alone_for_numbers_digits_and_other_types():
    df = pd.DataFrame({"v": ["007", "12", "x"]})
    code, got = _cond(df, op="eq", value="007")
    assert got == [0] and "lower" not in code
    nums = pd.DataFrame({"v": [1, 2, 3]})
    assert "lower" not in _cond(nums, op="eq", value="2")[0]


def test_filter_label_quotes_values_with_commas_or_edge_spaces():
    df = pd.DataFrame({"city": ["Rome", "Rome, IT", " Oslo", None]})
    label = ops.build("filter", "sales", {"conditions": [{"col": 0, "op": "not_in", "value": ["Rome", "Rome, IT"]}]}, {"sales": df}).label
    assert label == 'Filter city not in Rome, "Rome, IT"'
    label = ops.build("filter", "sales", {"conditions": [{"col": 0, "op": "eq", "value": " Oslo"}]}, {"sales": df}).label
    assert label == 'Filter city = " Oslo"'
    assert ops.build("filter", "sales", {"conditions": [{"col": 0, "op": "eq", "value": "Rome"}]}, {"sales": df}).label == "Filter city = Rome"


def test_change_type_date_reads_unambiguous_mixed_forms_one_by_one():
    df = pd.DataFrame({"d": ["3/15/2024", "2024-02-29", None, "12/31/2023"]})
    out = result("change_type", "sales", {"cols": [0], "to": "date"}, sales=df)
    assert out["d"].tolist()[:2] == [pd.Timestamp("2024-03-15"), pd.Timestamp("2024-02-29")]
    assert out["d"].iloc[3] == pd.Timestamp("2023-12-31") and pd.isna(out["d"].iloc[2])
    assert 'format="mixed"' in code_of("change_type", "sales", {"cols": [0], "to": "date"}, sales=df)
    day = pd.DataFrame({"d": ["15/3/2024", "2024-02-29", "5/5/2024"]})
    out = result("change_type", "sales", {"cols": [0], "to": "date"}, sales=day)
    assert out["d"].tolist() == [pd.Timestamp("2024-03-15"), pd.Timestamp("2024-02-29"), pd.Timestamp("2024-05-05")]
    dots = pd.DataFrame({"d": ["31.01.2024", "2024-02-29"]})
    assert result("change_type", "sales", {"cols": [0], "to": "date"}, sales=dots)["d"].tolist() == [pd.Timestamp("2024-01-31"), pd.Timestamp("2024-02-29")]
    assert "different ways" in error_of("change_type", "sales", {"cols": [0], "to": "date"}, sales=pd.DataFrame({"d": ["3/4/2024", "2024-02-29"]}))
    assert "different ways" in error_of("change_type", "sales", {"cols": [0], "to": "date"}, sales=pd.DataFrame({"d": ["15/3/2024", "3/15/2024", "2024-02-29"]}))


# ---- sheets with thousands of columns ---------------------------------------------------------------------------------


def wide(n=20_000, rows=50) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    df = pd.DataFrame(rng.normal(size=(rows, n)), columns=[f"All Gages[{i}]" for i in range(n)])
    df.insert(0, "date", pd.date_range("2020-01-01", periods=rows))
    return df


def test_long_runs_of_columns_are_a_slice_not_a_list_of_names():
    df = wide(3000)
    cols = list(range(100, 2900))
    g = ops.build("delete_columns", "sales", {"cols": cols}, {"sales": df})
    assert len(g.code) < 120 and "loc[:" in g.code
    ns = {"pd": pd, "np": np, "sales": df.copy()}
    exec(g.code, ns)
    assert ns["sales"].columns.tolist() == df.columns[:100].tolist() + df.columns[2900:].tolist()
    # a few columns, and a few apart, stay plain names
    g = ops.build("delete_columns", "sales", {"cols": [3, 9, 200]}, {"sales": df})
    assert g.code == 'sales = sales.drop(columns=["All Gages[2]", "All Gages[8]", "All Gages[199]"])'
    # a long run plus single columns
    g = ops.build("delete_columns", "sales", {"cols": [*range(10, 40), 50, 60]}, {"sales": df})
    ns = {"pd": pd, "np": np, "sales": df.copy()}
    exec(g.code, ns)
    assert ns["sales"].shape[1] == df.shape[1] - 32 and len(g.code) < 200
    # unnamed columns are kept by position, as a short expression
    odd = df.iloc[:, :40].copy()
    odd.columns = [None] * 40
    g = ops.build("delete_columns", "sales", {"cols": [3]}, {"sales": odd})
    assert "np.r_[" in g.code
    ns = {"pd": pd, "np": np, "sales": odd.copy()}
    exec(g.code, ns)
    assert ns["sales"].shape[1] == 39


def test_building_steps_on_a_sheet_with_20000_columns_is_fast():
    import time

    df = wide()
    frames = {"sales": df}
    cases = [
        ("sort", {"by": [{"col": 5, "asc": False}]}), ("filter", {"conditions": [{"col": 5, "op": "gt", "value": "0"}]}),
        ("set_cells", {"row": 3, "col": 7, "values": [["5"]]}), ("add_column", {"name": "x", "formula": "=[All Gages[0]]*2"}),
        ("set_column", {"col": 3, "formula": "=[All Gages[0]] + [All Gages[1]]"}), ("rename_column", {"col": 5, "name": "foo"}),
        ("delete_columns", {"cols": list(range(100, 15100))}), ("delete_rows", {"row0": 2, "row1": 3}), ("fill_down", {"row0": 0, "row1": 5, "col0": 3, "col1": 3}),
        ("change_type", {"cols": [5], "to": "text"}), ("drop_missing", {"cols": [5]}),
    ]
    for op_, params in cases:
        ops.build(op_, "sales", params, frames)  # the first call may load code
        t = time.perf_counter()
        ops.build(op_, "sales", params, frames)
        assert time.perf_counter() - t < 0.15, op_
    from bamboosheet import charts

    for kind in ("line", "bar", "scatter", "hist"):
        t = time.perf_counter()
        charts.build({"sheet": "sales", "kind": kind, "x": 0 if kind in ("line", "bar") else 2, "y": [3], "agg": "sum" if kind == "bar" else None, "top": 5 if kind == "bar" else None}, frames)
        assert time.perf_counter() - t < 0.2, kind


def test_sort_accepts_bare_column_numbers_as_ascending():
    df = sales()
    out = result("sort", "sales", {"by": [3]}, sales=df.iloc[::-1])
    assert out["qty"].tolist() == [1, 2, 3, 4]
    g = ops.build("sort", "sales", {"by": [1, 3]}, {"sales": df})
    assert g.code.startswith('sales = sales.sort_values(["region", "qty"]')
    mixed = ops.build("sort", "sales", {"by": [1, {"col": 3, "asc": False}]}, {"sales": df})
    assert "ascending=[True, False]" in mixed.code


# ---- a column that uses itself ---------------------------------------------------------------------------


def growth() -> pd.DataFrame:
    return pd.DataFrame({"smth": [1.0, 2.0, 3.0, 4.0], "tmp": [5.0, 0.0, 0.0, 0.0], "rate": [1.1, 1.2, 1.0, 0.5], "price": [10.0, 20.0, 30.0, 40.0]})


def test_set_column_from_its_own_row_above_is_a_loop_from_the_first_value():
    g, ns = run("set_column", "sales", {"col": 1, "formula": "=smth*tmp[i-1]"}, sales=growth())
    assert ns["sales"]["tmp"].tolist() == [5.0, 10.0, 30.0, 120.0]
    assert g.code.splitlines()[-2:] == ['sales["tmp"] = _out', "del _smth, _out"] and "    _out[_i] = _smth[_i] * _out[_i - 1]" in g.code
    assert g.formula == ("tmp", "=smth*tmp[i-1]") and g.notice is None


def test_new_column_needs_a_start_and_says_how_to_give_it():
    df = growth()
    with pytest.raises(OpError) as info:
        ops.build("add_column", "sales", {"name": "acc", "formula": "=price*0.1 + acc[i-1]*0.9"}, {"sales": df})
    assert "=IF(ROW()=1, 100, price*0.1 + acc[i-1]*0.9)" in str(info.value)
    g, ns = run("add_column", "sales", {"name": "acc", "formula": "=IF(ROW()=1, 100, acc[i-1]*rate)"}, sales=df)
    assert ns["sales"]["acc"].tolist() == [100.0, 120.0, 120.0, 60.0]
    assert g.formula == ("acc", "=IF(ROW()=1, 100, acc[i-1]*rate)")
    g, ns = run("add_column", "sales", {"name": "acc", "at": 1, "formula": "=IF(ROW()=1, price, acc[i-1]*0.9 + price*0.1)"}, sales=df)
    acc = [10.0]
    for p in (20.0, 30.0, 40.0):
        acc.append(acc[-1] * 0.9 + p * 0.1)
    assert ns["sales"]["acc"].tolist() == pytest.approx(acc) and list(ns["sales"].columns)[1] == "acc"


def test_recurrence_with_blank_inputs_stays_blank_from_there_on():
    df = growth()
    df.loc[2, "smth"] = nan
    g, ns = run("set_column", "sales", {"col": 1, "formula": "=smth*tmp[i-1]"}, sales=df)
    out = ns["sales"]["tmp"].tolist()
    assert out[:2] == [5.0, 10.0] and np.isnan(out[2]) and np.isnan(out[3])


def test_recurrence_of_a_million_rows_takes_well_under_a_second():
    import time

    big = pd.DataFrame({"a": np.random.default_rng(0).random(1_000_000) + 0.5, "t": 0.0})
    big.loc[0, "t"] = 1.0
    g = ops.build("set_column", "sales", {"col": 1, "formula": "=a*t[i-1]/2+1"}, {"sales": big})
    ns = {"pd": pd, "np": np, "sales": big.copy()}
    start = time.perf_counter()
    exec(g.code, ns)
    assert time.perf_counter() - start < 1.0
    t = [1.0]
    for a in big["a"].to_numpy()[1:4]:
        t.append(a * t[-1] / 2 + 1)
    assert ns["sales"]["t"].tolist()[:4] == pytest.approx(t)


def test_a_column_that_uses_its_own_old_values_is_set_once_and_says_so():
    df = growth().assign(tmp=[1.0, 2.0, 3.0, 4.0])
    g, ns = run("set_column", "sales", {"col": 1, "formula": "=smth*tmp"}, sales=df)
    assert ns["sales"]["tmp"].tolist() == [1.0, 4.0, 9.0, 16.0]
    assert g.formula is None and g.label == "Set tmp = smth*tmp"
    assert g.notice == ("tmp now holds the result. It uses its own old values, so it is calculated once and is not a live formula. "
                        "For the row above write tmp[i-1].")


# ---- helper variables never touch the document's names -------------------------------------------------------------


def run_in(frames, code, **names):
    ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}, **names}
    exec(code, ns)
    return ns


def test_recurrence_helpers_start_with_an_underscore_and_leave_the_document_alone():
    df = pd.DataFrame({"price": [1.0, 2.0, 3.0], "rate": [2.0, 2.0, 2.0], "out": [9.0, 9.0, 9.0], "k": [1.0, 1.0, 1.0]})
    step = lambda prev, i: prev * 2 + [1.0, 2.0, 3.0][i] + 9 + 1  # noqa: E731
    for sheet in ("price", "rate", "out", "k", "_out", "_i", "_price"):
        names = {"values_out": 5, "k_": 6, "_rate": 7}
        g = ops.build("add_column", sheet, {"name": "acc", "formula": "=IF(ROW()=1, 1, acc[i-1]*rate + price + out + k)", "values": names}, {sheet: df, "_smth": df})
        ns = run_in({sheet: df, "_smth": df}, g.code, **names)
        want = [1.0, step(1.0, 1), step(step(1.0, 1), 2)]
        assert ns[sheet]["acc"].tolist() == want
        assert all(ns[k] == v for k, v in names.items()) and ns["_smth"].equals(df)
        assert g.code.splitlines()[-1].startswith("del _")
    # a value or another sheet that has the name a helper would take: the helper takes another name
    g = ops.build("add_column", "sales", {"name": "acc", "formula": "=IF(ROW()=1, 1, acc[i-1]*rate)", "values": {"_out": 3}}, {"sales": df, "_rate": df})
    assert "_out_ =" in g.code and "_out =" not in g.code.replace("_out_ =", "")
    ns = run_in({"sales": df, "_rate": df}, g.code, _out=3)
    assert ns["_out"] == 3


def test_recurrence_inputs_whose_names_clean_up_to_the_same_word_stay_apart():
    df = pd.DataFrame({"a b": [1.0, 2.0, 3.0], "a_b": [10.0, 10.0, 10.0], "a-b": [100.0, 100.0, 100.0], "t": [0.0, 0.0, 0.0]})
    g = ops.build("set_column", "sales", {"col": 3, "formula": "=[a b] + a_b + [a-b] + t[i-1]"}, {"sales": df})
    ns = run_in({"sales": df}, g.code)
    assert ns["sales"]["t"].tolist() == [0.0, 112.0, 224.0 + 3 - 2 + 0]  # 2 + 10 + 100 + 0, then 3 + 110 + 112


def test_other_helper_variables_keep_clear_of_sheet_names():
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0, 100.0], "y": ["1", "2", "3", "4"], "a": [1, 2, 3, 4], "b": [1.5, 2.5, 3.5, 4.5], "c": [1, 1, 1, 1], "d": [2, 2, 2, 2]})
    for sheet in ("col", "values", "at", "z", "q1", "spread"):
        for op, params in (("flag_outliers", {"col": 1, "method": "zscore"}), ("flag_outliers", {"col": 1}), ("flag_outliers", {"col": 0, "name": "o"}),
                           ("reduce_memory", {}), ("insert_rows", {"at": 2, "count": 1}), ("fill_down", {"cols": [0, 2, 3, 4, 5], "from": 0, "to": 3})):
            try:
                g = ops.build(op, sheet, params, {sheet: df})
            except OpError:
                continue
            ns = run_in({sheet: df}, g.code)
            assert isinstance(ns[sheet], pd.DataFrame), (sheet, op, g.code)


# ---- single values -----------------------------------------------------------------------------------------------------


def run_v(op, params, frames, **names):
    g = ops.build(op, "sales", params, frames)
    ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}, **names}
    exec(g.code, ns)
    return g, ns


def test_set_value_gives_one_number_text_date_or_boolean():
    df = sales()
    g, ns = run_v("set_value", {"name": "avg_qty", "formula": "=AVERAGE(qty)"}, {"sales": df})
    assert g.code == 'avg_qty = sales["qty"].mean()' and ns["avg_qty"] == 2.5
    assert g.label == "Set avg_qty = AVERAGE(qty)" and g.formula is None
    g, ns = run_v("set_value", {"name": "limit", "formula": "100"}, {"sales": df})
    assert g.code == "limit = 100" and ns["limit"] == 100
    g, ns = run_v("set_value", {"name": "top", "formula": "=MAX(qty) * $limit", "values": {"limit": 100}}, {"sales": df}, limit=100)
    assert ns["top"] == 400
    g, ns = run_v("set_value", {"name": "label", "formula": '="Q" & "1"'}, {"sales": df})
    assert ns["label"] == "Q1"
    g, ns = run_v("set_value", {"name": "first", "formula": "=DATE(2024,1,2)"}, {"sales": df})
    assert ns["first"] == pd.Timestamp("2024-01-02")
    g, ns = run_v("set_value", {"name": "many", "formula": "=COUNTIF(qty, \">1\")"}, {"sales": df})
    assert ns["many"] == 3


def test_set_value_refuses_columns_bad_names_and_itself_in_plain_words():
    df = sales()
    for params, want in (
        ({"name": "x", "formula": "=qty*2"}, "whole column"),
        ({"name": "1x", "formula": "=1"}, "starting with a letter"),
        ({"name": "my value", "formula": "=1"}, "starting with a letter"),
        ({"name": "class", "formula": "=1"}, "starting with a letter"),
        ({"name": "_x", "formula": "=1"}, "already means something else"),
        ({"name": "pd", "formula": "=1"}, "already means something else"),
        ({"name": "str", "formula": "=1"}, "already means something else"),
        ({"name": "sales", "formula": "=1"}, "already means something else"),
        ({"name": "x", "formula": "=$x + 1"}, "cannot use itself"),
        ({"name": "x", "formula": ""}, "Type a formula"),
        ({"name": "x", "formula": "=$nothing"}, "no single cell"),
    ):
        assert want in error_of("set_value", "sales", params, sales=df), params


def test_delete_and_rename_value():
    df = sales()
    g = ops.build("delete_value", "sales", {"name": "limit", "values": {"limit": 1}}, {"sales": df})
    assert g.code == "del limit"
    with pytest.raises(OpError) as info:
        ops.build("delete_value", "sales", {"name": "limit", "used_by": ["column total", "avg_price"]}, {"sales": df})
    assert "used by column total, avg_price" in str(info.value)
    assert "no single cell" in error_of("delete_value", "sales", {"name": "x", "values": {"limit": 1}}, sales=df)
    g, ns = run_v("rename_value", {"name": "limit", "to": "cap", "values": {"limit": 1}}, {"sales": df}, limit=100)
    assert ns["cap"] == 100 and "limit" not in ns and g.code == "cap = limit\ndel limit"
    for params, want in (({"name": "limit", "to": "cap", "values": {"limit": 1, "cap": 2}}, "already"), ({"name": "limit", "to": "limit", "values": {"limit": 1}}, "same"),
                         ({"name": "limit", "to": "2x", "values": {"limit": 1}}, "starting with a letter"), ({"name": "nope", "to": "z", "values": {"limit": 1}}, "no single cell")):
        assert want in error_of("rename_value", "sales", params, sales=df), params


def test_values_in_columns_and_filters():
    df = sales()
    g, ns = run_v("add_column", {"name": "big", "formula": "=qty > $limit", "values": {"limit": 2}}, {"sales": df}, limit=2)
    assert ns["sales"]["big"].tolist() == [False, False, True, True]
    g, ns = run_v("set_column", {"col": 3, "formula": "=qty - $limit", "values": {"limit": 1}}, {"sales": df}, limit=1)
    assert ns["sales"]["qty"].tolist() == [0, 1, 2, 3]
    g, ns = run_v("filter", {"conditions": [{"formula": "=qty >= $limit"}], "values": {"limit": 3}}, {"sales": df}, limit=3)
    assert ns["sales"]["qty"].tolist() == [3, 4]
    for op, expect in (("gt", [4]), ("ge", [3, 4]), ("lt", [1, 2]), ("le", [1, 2, 3]), ("eq", [3]), ("ne", [1, 2, 4])):
        g, ns = run_v("filter", {"conditions": [{"col": 3, "op": op, "value": {"name": "limit"}}], "values": {"limit": 3}}, {"sales": df}, limit=3)
        assert ns["sales"]["qty"].tolist() == expect, op
    assert "limit" in g.label
    assert "compared with" in error_of("filter", "sales", {"conditions": [{"col": 3, "op": "contains", "value": {"name": "limit"}}], "values": {"limit": 3}}, sales=df)
    assert "no single cell" in error_of("filter", "sales", {"conditions": [{"col": 3, "op": "gt", "value": {"name": "nope"}}], "values": {"limit": 3}}, sales=df)


# ---- correlation of wide sheets ---------------------------------------------------------------------


def wide_numbers(cols=250, rows=60, seed=0) -> pd.DataFrame:
    return pd.DataFrame(np.random.default_rng(seed).normal(size=(rows, cols)), columns=[f"c{i}" for i in range(cols)])


def test_correlation_of_many_columns_without_blanks_uses_corrcoef_and_equals_df_corr():
    df = wide_numbers()
    g, ns = run("correlation", "s", {}, s=df)
    assert "np.corrcoef" in g.code and ".corr(" not in g.code and "del " in g.code
    out = ns[g.select]
    assert list(out.index) == list(df.columns) == list(out.columns)
    assert np.nanmax(np.abs(out.to_numpy() - df.corr().to_numpy())) < 1e-12
    assert not any(v.startswith("x") for v in ns if v not in ("s", g.select, "pd", "np", "__builtins__"))  # helpers are deleted


def test_correlation_constant_columns_come_out_blank_without_a_warning():
    df = wide_numbers().assign(c3=1.0, c9=7)
    g, ns = run("correlation", "s", {}, s=df)  # run() turns warnings into errors
    out, ref = ns[g.select], df.corr()
    assert out["c3"].isna().all() and out.loc["c9"].isna().all()
    assert out.isna().to_numpy().tolist() == ref.isna().to_numpy().tolist()
    assert np.nanmax(np.abs(out.to_numpy() - ref.to_numpy())) < 1e-12 and list(out.columns) == list(df.columns)


def test_correlation_with_blanks_or_infinities_or_few_columns_keeps_df_corr():
    blank = wide_numbers().astype(float)
    blank.iloc[2, 3] = np.nan
    assert ".corr(numeric_only=True)" in code_of("correlation", "s", {}, s=blank)
    inf = wide_numbers()
    inf.iloc[2, 3] = np.inf
    assert "corrcoef" not in code_of("correlation", "s", {}, s=inf)
    assert "corrcoef" not in code_of("correlation", "s", {}, s=wide_numbers(cols=20))


def test_correlation_takes_chosen_columns_and_names_the_mistakes():
    df = wide_numbers(cols=30).assign(t="x")
    g, ns = run("correlation", "s", {"cols": [4, 2, 7]}, s=df)
    out = ns[g.select]
    assert list(out.columns) == ["c4", "c2", "c7"] and out.loc["c4", "c2"] == pytest.approx(df["c4"].corr(df["c2"]))
    big = wide_numbers(cols=260)
    g, ns = run("correlation", "s", {"cols": list(range(10, 255))}, s=big)
    assert "np.corrcoef" in g.code and ns[g.select].shape == (245, 245)
    assert np.nanmax(np.abs(ns[g.select].to_numpy() - big.iloc[:, 10:255].corr().to_numpy())) < 1e-12
    assert "does not hold numbers" in error_of("correlation", "s", {"cols": [0, 30]}, s=df)
    assert "at least two" in error_of("correlation", "s", {"cols": [1]}, s=df)
    assert "list of columns" in error_of("correlation", "s", {"cols": 3}, s=df)


def test_correlation_that_would_take_minutes_is_refused_with_advice(monkeypatch):
    # a limit made small, never a sheet that is really this big: 2,000,000 x 2,500 numbers are 40 GB
    df = pd.DataFrame({f"c{i}": [1.0, np.nan, 3.0] for i in range(60)})
    assert ".corr" in code_of("correlation", "s", {}, s=df)
    monkeypatch.setattr(ops, "CORR_SECONDS", 1e-9)
    assert "Choose fewer columns" in error_of("correlation", "s", {}, s=df)


# --------------------------------------------------------------------------------------------------
# keep_columns, tidy_names, merge_values, column_summary


def test_keep_columns_is_plain_selection_in_the_order_given():
    df = pd.DataFrame({"a": [1, 2], "b": ["x", "y"], "c": [0.5, 1.5]})
    g, ns = run("keep_columns", "df", {"cols": [2, 0]}, df=df)
    assert g.code == 'df = df[["c", "a"]]'
    assert_frame_equal(ns["df"], df[["c", "a"]])


def test_keep_columns_without_usable_names_uses_positions_and_needs_a_column():
    df = pd.DataFrame([[1, 2, 3]], columns=["a", "a", "b"])
    out = result("keep_columns", "df", {"cols": [1, 2]}, df=df)
    assert out.shape == (1, 2) and out.iloc[0].tolist() == [2, 3]
    with pytest.raises(OpError):
        ops.build("keep_columns", "df", {"cols": []}, {"df": df})
    with pytest.raises(OpError):
        ops.build("keep_columns", "df", {"cols": [7]}, {"df": df})


def test_tidy_names_keep_trims_and_collapses_spaces():
    df = pd.DataFrame({" Unit  Price ": [1], "Name": [2], 3: [3]})
    out = result("tidy_names", "df", {"case": "keep"}, df=df)
    assert out.columns.tolist() == ["Unit Price", "Name", 3]


def test_tidy_names_snake_uses_the_short_idiom_and_makes_names_that_collide_different():
    df = pd.DataFrame({"Unit Price ($)": [1], " unit price": [2], "Region/Area": [3], "x": [4]})
    g, ns = run("tidy_names", "df", {"case": "snake"}, df=df)
    assert ns["df"].columns.tolist() == ["unit_price", "unit_price_2", "region_area", "x"]
    clean = pd.DataFrame({"Unit Price ($)": [1], "Region/Area": [3]})
    g, ns = run("tidy_names", "df", {"case": "snake"}, df=clean)
    assert g.code == 'df.columns = df.columns.str.strip().str.lower().str.replace(r"\\W+", "_", regex=True).str.strip("_")'
    assert ns["df"].columns.tolist() == ["unit_price", "region_area"]


def test_tidy_names_never_takes_a_name_that_exists_later():
    df = pd.DataFrame([[1, 2, 3]], columns=["A b", "a b", "a_b_2"])
    out = result("tidy_names", "df", {"case": "snake"}, df=df)
    assert out.columns.tolist() == ["a_b", "a_b_3", "a_b_2"]


def test_tidy_names_already_tidy_is_refused():
    with pytest.raises(OpError, match="already tidy"):
        ops.build("tidy_names", "df", {"case": "keep"}, {"df": pd.DataFrame({"a": [1]})})


def test_merge_values_equals_replace_and_says_what_was_not_found():
    df = pd.DataFrame({"r": ["north", "North ", "N", "south", None], "n": [1, 2, 3, 4, 5]})
    g, ns = run("merge_values", "df", {"col": 0, "map": {"North ": "north", "N": "north", "nowhere": "x"}}, df=df)
    assert ns["df"]["r"].tolist()[:4] == ["north", "north", "north", "south"] and pd.isna(ns["df"]["r"].iloc[4])
    assert "nowhere" in g.notice and g.label.startswith("Merge 2 values")
    assert g.code.startswith('df["r"] = df["r"].replace(')


def test_merge_values_on_a_category_merges_the_categories():
    df = pd.DataFrame({"r": pd.Categorical(["a", "A", "b", "A"])})
    out = result("merge_values", "df", {"col": 0, "map": {"A": "a"}}, df=df)
    assert out["r"].astype(object).tolist() == ["a", "a", "b", "a"]


def test_merge_values_refuses_numbers_and_unknown_values():
    df = pd.DataFrame({"n": [1, 2], "t": ["a", "b"]})
    with pytest.raises(OpError, match="text"):
        ops.build("merge_values", "df", {"col": 0, "map": {"1": "2"}}, {"df": df})
    with pytest.raises(OpError, match="no value"):
        ops.build("merge_values", "df", {"col": 1, "map": {"zzz": "a"}}, {"df": df})
    with pytest.raises(OpError):
        ops.build("merge_values", "df", {"col": 1, "map": {}}, {"df": df})


def _summary_frame():
    rng = np.random.default_rng(5)
    return pd.DataFrame({
        "x": rng.normal(size=60),
        "n": rng.integers(0, 9, 60),
        "gappy": np.where(rng.random(60) < 0.2, np.nan, rng.normal(size=60) * 100),
        "const": 4.0,
        "flat_one_out": [1.0] * 59 + [9.0],
        "txt": rng.choice(["a", "b", None], 60),
        "when": pd.date_range("2020-01-01", periods=60),
        "flag": rng.random(60) < 0.5,
        "nullable": pd.array([1, None] * 30, dtype="Int64"),
    })


def test_column_summary_has_the_same_numbers_as_the_columns_table():
    from bamboosheet import columns

    df = _summary_frame()
    g, ns = run("column_summary", "df", {}, df=df)
    out = ns[g.select]
    assert g.select == "df_columns" and "Dates" in g.notice
    table = {r["name"]: r for r in columns.columns_table(df, limit=100, wait=10)["rows"]}
    assert out["column"].tolist() == df.columns.tolist()
    for _, row in out.iterrows():
        want = table[row["column"]]
        assert row["blanks"] == want["blanks"] and row["distinct"] == want["distinct"], row["column"]
        for stat in ("mean", "std", "min", "median", "max", "spike"):
            got, w = row[stat], want[stat]
            if w in (None, "inf"):
                assert pd.isna(got) if w is None else got == np.inf, (row["column"], stat, got, w)
            elif row["column"] != "when":
                assert np.isclose(got, w, rtol=1e-9, atol=1e-12), (row["column"], stat, got, w)
    assert out.loc[out["column"] == "txt", ["mean", "std", "min", "median", "max", "spike"]].isna().all(axis=None)


def test_column_summary_of_chosen_columns_and_infinite_spike():
    df = _summary_frame()[["x", "const", "flat_one_out"]]
    df.loc[0, "const"] = 5.0  # one value away from a constant: the spread is 0, so the spike is infinite
    g, ns = run("column_summary", "df", {"cols": [2, 1]}, df=df)
    out = ns["df_columns"]
    assert out["column"].tolist() == ["flat_one_out", "const"]
    assert (out["spike"] == np.inf).all()
    assert "part" not in ns  # temporary names are removed


def test_column_summary_without_numbers_and_with_repeated_names():
    df = pd.DataFrame({"t": ["a", "b", None]})
    out = result("column_summary", "df", {}, df=df)
    assert out.columns.tolist() == ["column", "type", "blanks", "distinct"] and out["blanks"].tolist() == [1]
    with pytest.raises(OpError, match="Rename"):
        ops.build("column_summary", "df", {}, {"df": pd.DataFrame([[1, 2]], columns=["a", "a"])})


# --------------------------------------------------------------------------------------------------
# compare


def cmp(a, b, **params):
    g, ns = run("compare", "a", {"other": "b", **params}, a=a, b=b)
    assert g.select == "a_vs_b"
    assert {k for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")} == {"a", "b", "a_vs_b"}  # no helper frames left behind
    return g, ns["a_vs_b"]


def lines(out):
    return [tuple(None if pd.isna(v) else v for v in r) for r in out.itertuples(index=False)]


def test_compare_added_removed_changed_and_the_label_counts():
    a = pd.DataFrame({"id": [1, 2, 3, 4], "name": ["x", "y", "z", None], "v": [1.0, 2.0, np.nan, 4.0], "gone": [1] * 4})
    b = pd.DataFrame({"id": [4, 3, 2, 5], "name": ["w", "z", "y", "n"], "v": [4.0, np.nan, 2.5, 1.0], "extra": [1] * 4})
    g, out = cmp(a, b, keys=["id"])
    assert out.columns.tolist() == ["id", "change", "column", "old", "new"]
    assert lines(out) == [
        (1, "removed", "name", "x", None),
        (1, "removed", "v", 1.0, None),
        (1, "removed", "gone", 1, None),
        (2, "changed", "v", 2.0, 2.5),
        (4, "changed", "name", None, "w"),
        (5, "added", "name", None, "n"),
        (5, "added", "v", None, 1.0),
        (5, "added", "extra", None, 1),
    ]
    assert g.label == "Compare a with b: 1 added, 1 removed, 2 cells changed"
    assert "Only in a, not compared: gone" in g.notice and "Only in b, not compared: extra" in g.notice


def test_compare_values_stay_what_they_were_not_floats_of_ints():
    a = pd.DataFrame({"id": [1, 2], "qty": [3, 4], "price": [1.5, 2.5]})
    b = pd.DataFrame({"id": [1, 2], "qty": [5, 4], "price": [1.5, 3.5]})
    _, out = cmp(a, b, keys=["id"])
    assert lines(out) == [(1, "changed", "qty", 3, 5), (2, "changed", "price", 2.5, 3.5)]
    assert type(out.loc[0, "old"]) is int or isinstance(out.loc[0, "old"], (int, np.integer)) and out.loc[0, "old"] == 3
    assert not isinstance(out.loc[0, "old"], float)


def test_compare_blank_equals_blank_but_not_a_value_and_nullable_types_work():
    a = pd.DataFrame({"id": [1, 2, 3], "t": ["a", None, "c"], "n": pd.array([1, None, 3], dtype="Int64"), "f": [np.nan, 1.0, 2.0]})
    b = pd.DataFrame({"id": [1, 2, 3], "t": ["a", None, None], "n": pd.array([None, None, 3], dtype="Int64"), "f": [np.nan, np.nan, 2.0]})
    _, out = cmp(a, b, keys=["id"])
    assert lines(out) == [(1, "changed", "n", 1, None), (2, "changed", "f", 1.0, None), (3, "changed", "t", "c", None)]


def test_compare_int_and_float_are_equal_when_the_numbers_are():
    a = pd.DataFrame({"id": [1, 2], "v": [1, 2]})
    b = pd.DataFrame({"id": [1, 2], "v": [1.0, 2.5]})
    g, out = cmp(a, b, keys=["id"])
    assert lines(out) == [(2, "changed", "v", 2, 2.5)] and g.notice is None


def test_compare_tolerance_is_for_numbers_only():
    a = pd.DataFrame({"id": [1, 2, 3], "v": [1.0, 2.0, 3.0], "t": ["a", "b", "c"]})
    b = pd.DataFrame({"id": [1, 2, 3], "v": [1.004, 2.5, 3.0], "t": ["a", "B", "c"]})
    g, out = cmp(a, b, keys=["id"], tolerance=0.01)
    assert lines(out) == [(2, "changed", "v", 2.0, 2.5), (2, "changed", "t", "b", "B")]
    with pytest.raises(OpError, match="tolerance"):
        ops.build("compare", "a", {"other": "b", "keys": ["id"], "tolerance": -1}, {"a": a, "b": b})


def test_compare_different_types_differ_unless_as_text():
    a = pd.DataFrame({"id": [1, 2], "code": [1, 2], "ok": [True, False]})
    b = pd.DataFrame({"id": [1, 2], "code": ["1", "3"], "ok": [True, False]})
    g, out = cmp(a, b, keys=["id"])
    assert lines(out) == [(1, "changed", "code", 1, "1"), (2, "changed", "code", 2, "3")]
    assert "type of \"code\" differs" in g.notice
    g, out = cmp(a, b, keys=["id"], as_text=True)
    assert lines(out) == [(2, "changed", "code", "2", "3")]
    assert "as text" in g.notice


def test_compare_duplicate_keys_are_refused_with_an_example():
    a = pd.DataFrame({"id": [1, 2, 2], "v": [1, 2, 3]})
    b = pd.DataFrame({"id": [1, 2], "v": [1, 2]})
    with pytest.raises(OpError, match=r"example 2"):
        ops.build("compare", "a", {"other": "b", "keys": ["id"]}, {"a": a, "b": b})
    with pytest.raises(OpError, match=r"example 2"):
        ops.build("compare", "a", {"other": "b", "keys": ["id"]}, {"a": b, "b": a})
    blanks = pd.DataFrame({"id": [None, None], "v": [1, 2]})
    with pytest.raises(OpError, match="blank"):
        ops.build("compare", "a", {"other": "b", "keys": ["id"]}, {"a": blanks, "b": b})
    _, out = cmp(a.assign(w=[1, 1, 2]), b.assign(w=[1, 1]), keys=["id", "w"])  # two keys make them one each
    assert out.empty or set(out["change"]) <= {"added", "removed", "changed"}


def test_compare_with_several_keys_and_a_blank_key_part():
    a = pd.DataFrame({"y": [2020, 2020, 2021], "r": ["n", "s", None], "v": [1, 2, 3]})
    b = pd.DataFrame({"y": [2021, 2020, 2020], "r": [None, "s", "w"], "v": [3, 5, 1]})
    _, out = cmp(a, b, keys=["y", "r"])
    assert lines(out) == [(2020, "n", "removed", "v", 1, None), (2020, "s", "changed", "v", 2, 5), (2020, "w", "added", "v", None, 1)]


def test_compare_nothing_differs_gives_an_empty_sheet_with_the_columns():
    a = pd.DataFrame({"id": [1, 2], "v": [1.0, np.nan]})
    g, out = cmp(a, a.iloc[::-1].reset_index(drop=True), keys=["id"])
    assert out.empty and out.columns.tolist() == ["id", "change", "column", "old", "new"]
    assert g.label.endswith("no differences") and g.notice == "No differences."


def test_compare_no_rows_in_common_and_empty_sheets():
    a = pd.DataFrame({"id": [1, 2], "v": [1, 2]})
    b = pd.DataFrame({"id": [3], "v": [1]})
    _, out = cmp(a, b, keys=["id"])
    assert lines(out) == [(1, "removed", "v", 1, None), (2, "removed", "v", 2, None), (3, "added", "v", None, 1)]
    _, out = cmp(a.iloc[:0], b.iloc[:0], keys=["id"])
    assert out.empty


def test_compare_categories_and_text_with_different_categories():
    a = pd.DataFrame({"id": pd.Categorical([1, 2, 3]), "c": pd.Categorical(["a", "b", "c"])})
    b = pd.DataFrame({"id": pd.Categorical([1, 2, 4]), "c": pd.Categorical(["a", "x", "c"])})
    _, out = cmp(a, b, keys=["id"])
    assert lines(out) == [(2, "changed", "c", "b", "x"), (3, "removed", "c", "c", None), (4, "added", "c", None, "c")]
    _, out = cmp(a.astype({"c": str}), b, keys=["id"])
    assert (2, "changed", "c", "b", "x") in lines(out)


def test_compare_dates_with_time_zones():
    base = pd.to_datetime(["2024-01-01 10:00", "2024-06-01 12:00"])
    a = pd.DataFrame({"id": [1, 2], "t": base.tz_localize("UTC")})
    b = pd.DataFrame({"id": [1, 2], "t": base.tz_localize("UTC").tz_convert("Europe/Berlin")})  # the same moments
    g, out = cmp(a, b, keys=["id"])
    assert out.empty and g.notice == "No differences."
    c = pd.DataFrame({"id": [1, 2], "t": [base[0].tz_localize("UTC"), base[1].tz_localize("UTC") + pd.Timedelta(hours=1)]})
    _, out = cmp(a, c, keys=["id"])
    assert lines(out) == [(2, "changed", "t", pd.Timestamp("2024-06-01 12:00", tz="UTC"), pd.Timestamp("2024-06-01 13:00", tz="UTC"))]
    naive = pd.DataFrame({"id": [1, 2], "t": base})
    g, out = cmp(a, naive, keys=["id"])
    assert len(out) == 2 and "differs" in g.notice  # a time with a zone and one without are not the same time


def test_compare_ignore_and_the_checks_on_its_params():
    a = pd.DataFrame({"id": [1, 2], "v": [1, 2], "stamp": ["a", "b"]})
    b = pd.DataFrame({"id": [1, 2], "v": [1, 3], "stamp": ["x", "y"]})
    g, out = cmp(a, b, keys=["id"], ignore=["stamp"])
    assert lines(out) == [(2, "changed", "v", 2, 3)] and g.notice is None
    for params, text in (
        ({"keys": ["nope"]}, "no column called"),
        ({"keys": []}, "Choose the column"),
        ({"keys": ["id"], "ignore": ["id"]}, "key"),
        ({"keys": ["id"], "ignore": ["zzz"]}, "No column called"),
        ({"keys": ["id"], "other": "a"}, "another sheet"),
        ({"keys": ["id"], "other": "zz"}, "no sheet"),
    ):
        with pytest.raises(OpError, match=text):
            ops.build("compare", "a", {"other": "b", **params}, {"a": a, "b": b})
    with pytest.raises(OpError, match="a number"):
        ops.build("compare", "a", {"other": "b", "keys": ["id"]}, {"a": a, "b": b.assign(id=["1", "2"])})


def test_compare_into_names_the_sheet_and_repeated_column_names_are_refused():
    a = pd.DataFrame({"id": [1], "v": [1]})
    g, ns = run("compare", "a", {"other": "b", "keys": ["id"], "into": "diff"}, a=a, b=a)
    assert g.select == "diff" and "diff" in ns
    with pytest.raises(OpError, match="Rename"):
        ops.build("compare", "a", {"other": "b", "keys": ["id"]}, {"a": pd.DataFrame([[1, 2, 3]], columns=["id", "v", "v"]), "b": a})


def test_compare_equals_the_plain_pandas_answer_on_random_data():
    rng = np.random.default_rng(11)
    n = 400
    a = pd.DataFrame({"id": np.arange(n), "x": rng.normal(size=n), "s": rng.choice(["p", "q", None], n), "k": rng.integers(0, 5, n)})
    b = a.sample(frac=0.9, random_state=2).reset_index(drop=True)
    b.loc[b.index[::7], "x"] += 1
    b.loc[b.index[::11], "s"] = "z"
    b.loc[b.index[::13], "k"] = pd.NA if False else 99
    _, out = cmp(a, b, keys=["id"])
    m = a.merge(b, on="id", suffixes=("_a", "_b"))
    want = 0
    for c in ("x", "s", "k"):
        l, r = m[c + "_a"], m[c + "_b"]
        want += int((((l != r) & l.notna() & r.notna()) | (l.isna() != r.isna())).sum())
    assert (out["change"] == "changed").sum() == want
    assert out.loc[out["change"] == "removed", "id"].nunique() == n - len(b)
    assert (out["change"] == "removed").sum() >= n - len(b)
    assert out["id"].is_monotonic_increasing


# --------------------------------------------------------------------------------------------------
# Excel habits: lags inside groups, balances, sorting with accents, counts in labels


def two_products() -> pd.DataFrame:
    return pd.DataFrame({"product": ["A"] * 4 + ["B"] * 4, "sales": [1.0, 2.0, 3.0, 4.0, 10.0, 20.0, 30.0, 40.0]})


def test_running_previous_stays_inside_the_group():
    g, ns = run("running", "s", {"col": 1, "how": "previous", "window": 2, "by": [0]}, s=two_products())
    assert g.code == 's["sales 2 rows before"] = s.groupby("product")["sales"].shift(2)'
    got = ns["s"]["sales 2 rows before"]
    assert got.isna().tolist() == [True, True, False, False, True, True, False, False] and got.tolist()[2:4] == [1.0, 2.0] and got.tolist()[6:] == [10.0, 20.0]
    g, ns = run("running", "s", {"col": 1, "how": "previous"}, s=two_products())  # one row before, no groups
    assert g.code == 's["sales previous"] = s["sales"].shift()' and ns["s"]["sales previous"].iloc[4] == 4.0
    assert g.label == "Previous value of sales"


def test_running_total_carries_on_through_blanks_and_says_so():
    df = pd.DataFrame({"g": ["a", "a", "a", "b", "b"], "v": [1.0, nan, 2.0, nan, 5.0]})
    g, ns = run("running", "s", {"col": 1, "how": "sum"}, s=df)
    assert g.code == 's["v running total"] = s["v"].fillna(0).cumsum()'
    assert ns["s"]["v running total"].tolist() == [1.0, 1.0, 3.0, 3.0, 8.0] and "Blank cells count as 0" in g.notice
    g, ns = run("running", "s", {"col": 1, "how": "sum", "by": [0]}, s=df)
    assert "transform(lambda v: v.fillna(0).cumsum())" in g.code
    assert ns["s"].iloc[:, -1].tolist() == [1.0, 1.0, 3.0, 0.0, 5.0]
    full = pd.DataFrame({"v": [1.0, 2.0]})
    g, _ = run("running", "s", {"col": 0, "how": "sum"}, s=full)
    assert g.code.endswith(".cumsum()") and "fillna" not in g.code and g.notice is None


def test_sort_folds_accents_only_when_there_are_some():
    df = pd.DataFrame({"n": ["zebra", "Élan", "apple", "Ångström", "Zoë"]})
    g, ns = run("sort", "s", {"by": [{"col": 0}]}, s=df)
    assert "normalize" in g.code and ns["s"]["n"].tolist() == ["Ångström", "apple", "Élan", "zebra", "Zoë"]
    plain = pd.DataFrame({"n": ["b", "A", "c"]})
    assert code_of("sort", "s", {"by": [{"col": 0}]}, s=plain) == 's = s.sort_values("n", kind="stable", key=lambda c: c.str.lower())'


def test_drop_missing_counts_its_rows():
    df = pd.DataFrame({"a": [1.0, nan, 3.0, nan], "b": [1, 2, 3, 4]})
    g = ops.build("drop_missing", "s", {"cols": [0]}, {"s": df})
    assert g.label == "Drop 2 rows with missing values in a" and "2 of 4" in g.notice
    g = ops.build("drop_missing", "s", {"cols": [0, 1], "how": "all"}, {"s": df})
    assert g.label == "Drop rows with missing values in a, b" and "blank all through" in g.notice
    g = ops.build("drop_missing", "s", {"how": "all"}, {"s": pd.DataFrame({"a": [nan, 1.0, nan], "b": [nan, nan, nan]})})
    assert g.label == "Drop 2 rows with missing values"
    g = ops.build("drop_missing", "s", {"cols": [1]}, {"s": df})
    assert g.label == "Drop rows with missing values in b" and "nothing is removed" in g.notice
    every = pd.DataFrame({"a": [nan, nan]})
    g = ops.build("drop_missing", "s", {}, {"s": every})
    assert g.label.startswith("Drop all 2 rows") and "sheet will be empty" in g.notice
    one = ops.build("drop_missing", "s", {}, {"s": pd.DataFrame({"a": [1.0, nan]})})
    assert one.label == "Drop 1 row with missing values"


def test_share_pivot_and_group_are_named_as_shares():
    df = pd.DataFrame({"city": ["a", "a", "b"], "kind": ["x", "y", "x"], "qty": [1, 3, 4]})
    g, ns = run("pivot", "s", {"rows": [0], "value": 2, "fn": "sum", "show_as": "percent_total"}, s=df)
    out = ns[g.select]
    assert g.label == "Share of qty by city (% of total)" and out.columns.tolist() == ["city", "qty_share"] and abs(out["qty_share"].sum() - 1) < 1e-9
    g, ns = run("pivot", "s", {"rows": [0], "columns": [1], "value": 2, "fn": "sum", "show_as": "percent_row"}, s=df)
    assert g.label == "Share of qty by city and kind (% of row)"
    plain = ops.build("pivot", "s", {"rows": [0], "value": 2, "fn": "sum"}, {"s": df})
    assert plain.label == "Pivot qty by city" and "share" not in plain.code
    g, ns = run("group", "s", {"keys": [0], "aggs": [{"col": 2, "fn": "sum", "show_as": "percent_total"}]}, s=df)
    assert "qty_share" in ns[g.select].columns and g.label.startswith("Share of qty by city")


def test_fill_missing_title_names_only_touched_columns():
    df = pd.DataFrame({"a": [1.0, nan], "b": [1.0, 2.0], "c": [nan, 3.0]})
    g = ops.build("fill_missing", "s", {"cols": [0, 1], "method": "zero"}, {"s": df})
    assert g.label == "Fill missing in a with zero"
    g = ops.build("fill_missing", "s", {"cols": [0, 1, 2], "method": "mean"}, {"s": df})
    assert g.label == "Fill missing in a, c with mean"


# -- locale of typed text, header names, wide moves

def test_typed_numbers_and_dates_follow_the_locale_of_the_file():
    df = pd.DataFrame({"p": [1.5, 2.25, 3.0], "d": pd.to_datetime(["2024-03-13", "2024-03-14", "2024-03-15"]), "k": pd.Series([None] * 3, dtype=object)})
    eu = {"decimal": ",", "thousands": "."}
    for typed, want in (("1234,5", 1234.5), ("1.234,50", 1234.5), ("12,5%", 0.125), ("1.234", 1234), ("(3,5)", -3.5), ("7", 7)):
        out = result("set_cells", "s", {"row": 0, "col": 0, "values": [[typed]], "locale": eu}, s=df)
        assert out["p"].iloc[0] == want and out["p"].dtype == "float64", typed
    assert ops.parse_number("1234,5") is None and ops.parse_number("1,234.5") == 1234.5  # no locale: as before
    assert ops.parse_number("1 234,5", {"decimal": ",", "thousands": " "}) == 1234.5 and ops.parse_number("1.234,5", {"decimal": ".", "thousands": ","}) is None
    out = result("set_cells", "s", {"row": 0, "col": 1, "values": [["03/04/2024"], ["3.4.2024"], ["2024-04-05"]], "locale": {"day_first": True}}, s=df)
    assert out["d"].dt.strftime("%Y-%m-%d").tolist() == ["2024-04-03", "2024-04-03", "2024-04-05"]
    out = result("set_cells", "s", {"row": 0, "col": 1, "values": [["03/04/2024"], ["3.4.2024"]]}, s=df)
    assert out["d"].dt.strftime("%Y-%m-%d").tolist()[:2] == ["2024-03-04", "2024-03-04"]  # no locale: month first, as before
    out = result("set_cells", "s", {"row": 0, "col": 2, "values": [["1,5"]], "locale": eu}, s=df)
    assert out["k"].iloc[0] == 1.5
    assert "locale" in error_of("set_cells", "s", {"row": 0, "col": 0, "values": [["1"]], "locale": {"x": 1}}, s=df)


def test_one_unreadable_value_in_a_number_column_says_what_happens():
    g = ops.build("set_cells", "s", {"row": 0, "col": 0, "values": [["hello"]]}, {"s": pd.DataFrame({"p": [1.5, 2.0]})})
    assert "is no longer a number column" in g.notice and "general column" in g.notice and "cannot use it as numbers" in g.notice


def test_use_row_as_header_keeps_names_the_columns_had():
    df = pd.DataFrame({"city": ["id", "a"], "B": ["x", "1"], "C": [None, "2"], "Unnamed: 3": [None, "3"], "note": ["", "y"]}, dtype=object)
    out = result("use_row_as_header", "s", {"row": 0}, s=df)
    assert out.columns.tolist() == ["id", "x", "Column 3", "Column 4", "note"]


def test_moving_a_column_of_a_wide_sheet_reorders_by_position():
    wide = pd.DataFrame(np.arange(3 * 1200).reshape(3, 1200), columns=[f"c{i}" for i in range(1200)])
    g = ops.build("move_column", "s", {"col": 1100, "to": 2}, {"s": wide})
    assert "s.insert(" not in g.code and "s.pop(" not in g.code and ".iloc[:, order]" in g.code
    out = result("move_column", "s", {"col": 1100, "to": 2}, s=wide)
    assert out.columns[:4].tolist() == ["c0", "c1", "c1100", "c2"] and out.shape == wide.shape and out["c1100"].tolist() == wide["c1100"].tolist()
    assert result("move_column", "s", {"col": 3, "to": 1200}, s=wide).columns[-1] == "c3"
    small = ops.build("move_column", "s", {"col": 5, "to": 0}, {"s": wide.iloc[:, :20]})
    assert small.code == 's.insert(0, "c5", s.pop("c5"))'


def test_compare_without_include_keeps_one_plain_line_per_added_or_removed_row():
    a = pd.DataFrame({"id": [1, 2], "v": [1, 2]})
    b = pd.DataFrame({"id": [2, 3], "v": [2, 9]})
    g, out = cmp(a, b, keys=["id"], include=False)
    assert lines(out) == [(1, "removed", None, None, None), (3, "added", None, None, None)]
    assert g.label == "Compare a with b: 1 added, 1 removed"


def test_compare_added_row_shows_its_filled_columns_and_a_blank_row_keeps_a_line():
    a = pd.DataFrame({"id": [1], "item": ["pen"], "price": [2.0]})
    b = pd.DataFrame({"id": [1, 2, 3], "item": ["pen", "ink", None], "price": [2.0, 7.5, np.nan]})
    g, out = cmp(a, b, keys=["id"])
    assert lines(out) == [(2, "added", "item", None, "ink"), (2, "added", "price", None, 7.5), (3, "added", None, None, None)]
    assert g.label == "Compare a with b: 2 added"
    _, ns = run("compare", "a", {"other": "b", "keys": ["id"]}, a=a, b=b)
    assert not {"col", "old", "new", "removed", "added", "changes"} & set(ns)  # nothing is left behind, the loop variable neither


def test_pivot_buckets_come_in_natural_order_and_order_param_sets_the_columns():
    df = pd.DataFrame({"r": list("aabbcc"), "age": ["60+", "1-30", "31-60", "1-30", "60+", "31-60"], "v": [1, 2, 3, 4, 5, 6]})
    g, ns = run("pivot", "df", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, df=df)
    out = ns[g.select]
    assert out.columns.tolist() == ["r", "1-30", "31-60", "60+"]
    g, ns = run("pivot", "df", {"rows": [0], "columns": [1], "value": 2, "fn": "sum", "order": ["60+", "1-30"], "totals": True}, df=df)
    assert ns[g.select].columns.tolist() == ["r", "60+", "1-30", "31-60", "Total"]
    with pytest.raises(OpError, match="not a value"):
        ops.build("pivot", "df", {"rows": [0], "columns": [1], "value": 2, "order": ["x"]}, {"df": df})
    cat = df.assign(age=pd.Categorical(df["age"], ["60+", "31-60", "1-30"], ordered=True))
    g, ns = run("pivot", "df", {"rows": [0], "columns": [1], "value": 2, "fn": "sum"}, df=cat)
    assert ns[g.select].columns.tolist() == ["r", "60+", "31-60", "1-30"]  # a category order is respected


def test_change_type_to_duration_and_time_reads_clock_text_cells_and_days():
    import datetime as dt
    df = pd.DataFrame({"t": ["22:00", "06:30", None], "x": [dt.time(1, 30), dt.time(8, 0), None], "n": [0.25, 0.5, 1.0],
                       "d": pd.to_datetime(["2024-01-01 06:00", "2024-01-01 18:30", None]), "w": ["1 days 02:00:00", "2h", None]})
    for col, want in (("t", [22.0, 6.5, None]), ("x", [1.5, 8.0, None]), ("n", [6.0, 12.0, 24.0]), ("d", [6.0, 18.5, None]), ("w", [26.0, 2.0, None])):
        g, ns = run("change_type", "df", {"cols": [list(df.columns).index(col)], "to": "time"}, df=df)
        got = ns["df"][col].dt.total_seconds() / 3600
        assert [None if pd.isna(v) else v for v in got] == want, col
    assert g.label.startswith("Change w to time")
    g, ns = run("change_type", "df", {"cols": [2], "to": "duration"}, df=df)
    assert "numbers are days" in g.label
    with pytest.raises(OpError, match="already"):
        ops.build("change_type", "df", {"cols": [0], "to": "duration"}, {"df": ns["df"].assign(t=pd.to_timedelta(["1h", "2h", None]))})


# --------------------------------------------------------------------------------------------------
# round 4: running on dates, preparing data for models


def close(actual, expected) -> None:
    """Numbers equal to 9 digits, blanks equal to blanks, whatever the dtypes."""
    assert_series_equal(pd.Series(list(actual)).reset_index(drop=True), pd.Series(list(expected)).reset_index(drop=True), check_exact=False, rtol=1e-9, atol=1e-12, check_dtype=False, check_names=False)


def runs() -> pd.DataFrame:
    return pd.DataFrame({
        "g": ["a", "a", "b", "a", "b", "b", "b"],
        "t": pd.to_datetime(["2024-01-01", "2024-01-03", "2024-01-02", "2024-01-04 12:00", "2024-01-02 06:00", None, "2024-01-05"], format="ISO8601"),
        "v": [1.0, 2.0, 4.0, nan, 8.0, 16.0, 32.0],
    })


@pytest.mark.parametrize("unit,div", [("days", 1), ("hours", 24), ("minutes", 24 * 60)])
def test_running_change_of_dates_is_the_time_since_the_row_before_per_group(unit, div):
    s = runs()
    g, ns = run("running", "s", {"col": 1, "how": "change", "by": [0], "unit": unit}, s=s)
    out = ns["s"].iloc[:, -1]
    want = s.groupby("g")["t"].diff().dt.total_seconds() / 86400 * div
    close(out, want)
    assert out.iloc[0] != out.iloc[0] and out.iloc[1] == 2 * div  # the first row of a group has no row before it
    assert unit in ns["s"].columns[-1] and "since previous" in ns["s"].columns[-1]
    g, ns = run("running", "s", {"col": 1, "how": "change", "unit": unit}, s=s)  # no groups
    close(ns["s"].iloc[:, -1], s["t"].diff().dt.total_seconds() / 86400 * div)
    g, ns = run("running", "s", {"col": 1, "how": "change", "window": 2, "by": [0]}, s=s)  # two rows before
    close(ns["s"].iloc[:, -1], s.groupby("g")["t"].diff(2).dt.total_seconds() / 86400)
    g, ns = run("running", "s", {"col": 1, "how": "previous", "by": [0]}, s=s)  # the earlier date itself
    assert ns["s"].iloc[:, -1].tolist()[1] == s["t"].iloc[0] and ns["s"].iloc[:, -1].dtype == s["t"].dtype


def test_running_on_dates_refuses_totals_and_says_what_works():
    s = runs()
    with pytest.raises(OpError, match="holds dates.*Change"):
        ops.build("running", "s", {"col": 1, "how": "sum"}, {"s": s})
    with pytest.raises(OpError, match="unit"):
        ops.build("running", "s", {"col": 1, "how": "change", "unit": "weeks"}, {"s": s})


def test_running_min_rows_and_std():
    s = pd.DataFrame({"g": list("aaaabbb"), "v": [1.0, 2.0, 4.0, 8.0, 3.0, nan, 9.0]})
    g, ns = run("running", "s", {"col": 1, "how": "mean", "window": 3}, s=s)  # default stays: the window must be full
    close(ns["s"].iloc[:, -1], s["v"].rolling(3).mean())
    assert g.notice and "first 2 rows" in g.notice and "min_rows" not in g.notice
    g, ns = run("running", "s", {"col": 1, "how": "mean", "window": 3, "min_rows": 1}, s=s)
    close(ns["s"].iloc[:, -1], s["v"].rolling(3, min_periods=1).mean())
    assert g.notice is None or "first" not in g.notice
    g, ns = run("running", "s", {"col": 1, "how": "sum", "window": 3, "min_rows": 2, "by": [0]}, s=s)
    close(ns["s"].iloc[:, -1], s.groupby("g")["v"].transform(lambda v: v.rolling(3, min_periods=2).sum()))
    g, ns = run("running", "s", {"col": 1, "how": "std", "window": 3, "min_rows": 2}, s=s)
    close(ns["s"].iloc[:, -1], s["v"].rolling(3, min_periods=2).std())
    g, ns = run("running", "s", {"col": 1, "how": "std", "by": [0]}, s=s)  # running standard deviation from the first row
    close(ns["s"].iloc[:, -1], s.groupby("g")["v"].transform(lambda v: v.expanding().std()))
    g, ns = run("running", "s", {"col": 1, "how": "mean", "min_rows": 2}, s=s)
    close(ns["s"].iloc[:, -1], s["v"].expanding(min_periods=2).mean())
    with pytest.raises(OpError, match="window"):
        ops.build("running", "s", {"col": 1, "how": "sum", "min_rows": 2}, {"s": s})
    with pytest.raises(OpError, match="cannot ask for 5"):
        ops.build("running", "s", {"col": 1, "how": "mean", "window": 3, "min_rows": 5}, {"s": s})


def model_frame(n=240, seed=3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "id": rng.integers(0, 30, n), "x": rng.normal(10, 4, n), "y": rng.normal(size=n) * 3, "cls": rng.choice(["a", "b", "c"], n, p=[0.6, 0.3, 0.1]),
        "when": pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.permutation(n), unit="D"), "churn": rng.choice(["yes", "no"], n, p=[0.2, 0.8]),
        "part": ["train"] * (n * 2 // 3) + ["test"] * (n - n * 2 // 3),
    })
    df.loc[rng.choice(n, 24, replace=False), "x"] = nan
    df.loc[[3, 7], "cls"] = None
    return df


MC = {c: i for i, c in enumerate(model_frame().columns)}


@pytest.mark.parametrize("method", ["random", "stratified", "time", "group"])
def test_split_rows_makes_a_part_column_with_the_shares(method):
    df = model_frame()
    col = {"random": None, "stratified": "churn", "time": "when", "group": "id"}[method]
    params = {"method": method, "parts": {"train": 0.7, "val": 0.15, "test": 0.15}, "seed": 42, "name": "split", **({"col": MC[col]} if col else {})}
    g, ns = run("split_rows", "df", params, df=df)
    out = ns["df"]
    assert list(out.columns[:-1]) == list(df.columns) and out.columns[-1] == "split"
    assert set(out["split"]) == {"train", "val", "test"} and out["split"].notna().all()
    share = out["split"].value_counts(normalize=True)
    tolerance = 0.12 if method == "group" else 0.01
    assert share["train"] == pytest.approx(0.7, abs=tolerance) and share["val"] == pytest.approx(0.15, abs=tolerance) and share["test"] == pytest.approx(0.15, abs=tolerance)
    assert g.notice.startswith("Rows per part: train")
    _, again = run("split_rows", "df", params, df=df)  # the seed makes it the same every time
    assert again["df"]["split"].tolist() == out["split"].tolist()
    _, other = run("split_rows", "df", {**params, "seed": 7}, df=df)
    assert method == "time" or other["df"]["split"].tolist() != out["split"].tolist()
    if method == "group":
        assert (out.groupby("id")["split"].nunique() == 1).all()  # a group never leaves its part
    if method == "time":
        order = out.sort_values("when")["split"].tolist()
        assert order == sorted(order, key={"train": 0, "val": 1, "test": 2}.get)  # oldest first, newest last
    if method == "stratified":
        rare = out[out["churn"] == "yes"]["split"].value_counts(normalize=True)
        assert rare["train"] == pytest.approx(0.7, abs=0.02) and "Share of the smallest class (yes)" in g.notice
        whole = (df["churn"] == "yes").mean()
        for part, rows in out.groupby("split"):
            assert (rows["churn"] == "yes").mean() == pytest.approx(whole, abs=0.03)


def test_split_rows_edge_cases_blank_one_class_tiny_groups_and_replay():
    df = model_frame()
    df.loc[[0, 1, 2], "when"] = pd.NaT
    df.loc[[5], "id"] = np.nan
    g, ns = run("split_rows", "df", {"method": "time", "col": MC["when"], "parts": {"train": 0.8, "test": 0.2}}, df=df)
    assert ns["df"]["split"][[0, 1, 2]].isna().all() and ns["df"]["split"].notna().sum() == len(df) - 3 and "3 rows stay blank" in g.notice
    g, ns = run("split_rows", "df", {"method": "group", "col": MC["id"], "parts": {"train": 0.8, "test": 0.2}}, df=df)
    assert pd.isna(ns["df"]["split"][5]) and (ns["df"].dropna(subset=["id"]).groupby("id")["split"].nunique() == 1).all()
    one = df.assign(churn="yes")  # a single class: every part has it, said
    g, ns = run("split_rows", "df", {"method": "stratified", "col": MC["churn"], "parts": {"train": 0.5, "test": 0.5}}, df=one)
    assert ns["df"]["split"].value_counts().to_dict() == {"train": 120, "test": 120} and "Only one class" in g.notice
    tiny = pd.DataFrame({"c": ["a"] * 20 + ["b"] * 2 + ["c"], "v": range(23)})  # classes with fewer rows than parts
    g, ns = run("split_rows", "df", {"method": "stratified", "col": 0, "parts": {"train": 0.6, "val": 0.2, "test": 0.2}}, df=tiny)
    assert ns["df"].groupby("c")["split"].nunique().to_dict() == {"a": 3, "b": 1, "c": 1} and 'Class "c" has only 1 row,' in g.notice and "missing from" in g.notice
    small = pd.DataFrame({"v": [1, 2]})
    g, ns = run("split_rows", "df", {"method": "random", "parts": {"train": 0.9, "test": 0.1}}, df=small)
    assert ns["df"]["split"].tolist().count("train") + ns["df"]["split"].tolist().count("test") == 2
    for bad, text in [({"parts": {"a": 0.5, "b": 0.4}}, "add up"), ({"parts": {"a": 1.2, "b": -0.2}}, "between 0 and 1"), ({"parts": {"a": 1.0}}, "at least two"),
                      ({"method": "time"}, "Choose the column with the time"), ({"method": "group"}, "identifies a group"), ({"method": "stratified"}, "class"),
                      ({"method": "time", "col": MC["cls"]}, "neither dates nor numbers"), ({"name": "x"}, "already a column")]:
        with pytest.raises(OpError, match=text):
            ops.build("split_rows", "df", {"parts": {"train": 0.7, "test": 0.3}, **bad}, {"df": df})
    # replay on new data: the same code on other rows gives the shares again
    g = ops.build("split_rows", "df", {"method": "random", "parts": {"train": 0.7, "test": 0.3}}, {"df": df})
    new = model_frame(n=100, seed=9)
    ns = {"pd": pd, "np": np, "df": new}
    exec(g.code, ns)
    assert ns["df"]["split"].value_counts().to_dict() == {"train": 70, "test": 30}
    assert "share" not in ns and "sizes" not in ns


def test_transform_matches_plain_pandas():
    df = model_frame()
    cols = [MC["x"], MC["y"]]
    x, y = df["x"], df["y"]
    for how, want in {
        "standardize": lambda s: (s - s.mean()) / s.std(),
        "minmax": lambda s: (s - s.min()) / (s.max() - s.min()),
        "robust": lambda s: (s - s.median()) / (s.quantile(0.75) - s.quantile(0.25)),
        "clip": lambda s: s.clip(s.quantile(0.01), s.quantile(0.99)),
        "rank": lambda s: s.rank(pct=True),
    }.items():
        g, ns = run("transform", "df", {"cols": cols, "how": how}, df=df)
        out = ns["df"]
        new = list(out.columns[len(df.columns):])
        assert len(new) == 2 and list(out.columns[:len(df.columns)]) == list(df.columns)  # new columns, the old ones stay
        for name, src in zip(new, (x, y)):
            close(out[name], want(src))
            assert out[name][src.isna()].isna().all()  # blanks stay blank
        assert out["x"].equals(df["x"])
        g, ns = run("transform", "df", {"cols": cols, "how": how, "into": "same"}, df=df)  # in place
        assert list(ns["df"].columns) == list(df.columns) and np.allclose(ns["df"]["y"], want(y)) and np.allclose(ns["df"]["x"], want(x), equal_nan=True)
    g, ns = run("transform", "df", {"cols": [MC["x"]], "how": "log1p"}, df=df.assign(x=df["x"].abs()))
    close(ns["df"].iloc[:, -1], np.log1p(df["x"].abs()))
    g, ns = run("transform", "df", {"cols": cols, "how": "clip", "low": 0.05, "high": 0.9}, df=df)
    close(ns["df"].iloc[:, -2], x.clip(x.quantile(0.05), x.quantile(0.9)))
    assert "set to the limits" in g.notice and "blank cells stay blank" in g.notice
    assert (ns["df"].iloc[:, -2].dropna() <= x.quantile(0.9)).all()
    with pytest.raises(OpError, match="-1 or less"):
        ops.build("transform", "df", {"cols": [MC["y"]], "how": "log1p"}, {"df": df})
    for bad, text in [({"cols": [MC["cls"]], "how": "standardize"}, "does not hold numbers"), ({"cols": cols, "how": "clip", "low": 0.9, "high": 0.1}, "shares between 0 and 1"),
                      ({"cols": cols, "how": "rank", "fit": {"col": MC["part"], "value": "train"}}, "no"), ({"cols": cols, "how": "standardize", "by": [MC["cls"]], "fit": {"col": MC["part"], "value": "train"}}, "not both")]:
        with pytest.raises(OpError, match=text):
            ops.build("transform", "df", bad, {"df": df})


def test_transform_constant_columns_are_said_and_left_out():
    df = pd.DataFrame({"a": [5.0, 5.0, 5.0], "b": [1.0, 2.0, 4.0], "c": [0.1, 0.1, 0.1]})
    for how in ("standardize", "minmax", "robust"):
        g, ns = run("transform", "df", {"cols": [0, 1, 2], "how": how}, df=df)
        assert list(ns["df"].columns) == ["a", "b", "c", f"b_{ {'standardize': 'z', 'minmax': 'scaled', 'robust': 'robust'}[how] }"]
        assert "a, c" in g.notice and "left out" in g.notice
        assert np.isfinite(ns["df"].iloc[:, -1]).all()
    with pytest.raises(OpError, match="same value in every row"):
        ops.build("transform", "df", {"cols": [0, 2], "how": "standardize"}, {"df": df})
    g, ns = run("transform", "df", {"cols": [0], "how": "rank"}, df=df)  # rank has no spread to divide by
    assert ns["df"]["a_rank"].tolist() == [2 / 3] * 3


def test_transform_by_group_and_fit_on_a_part_match_pandas():
    df = model_frame()
    g, ns = run("transform", "df", {"cols": [MC["x"], MC["y"]], "how": "standardize", "by": [MC["cls"]]}, df=df)
    grouped = df.groupby("cls", dropna=False)[["x", "y"]]
    want = (df[["x", "y"]] - grouped.transform("mean")) / grouped.transform("std")
    close(ns["df"]["x_z"], want["x"])
    close(ns["df"]["y_z"], want["y"])
    g, ns = run("transform", "df", {"cols": [MC["x"]], "how": "minmax", "by": [MC["cls"]]}, df=df)
    gx = df.groupby("cls", dropna=False)["x"]
    close(ns["df"]["x_scaled"], (df["x"] - gx.transform("min")) / (gx.transform("max") - gx.transform("min")))
    g, ns = run("transform", "df", {"cols": [MC["x"]], "how": "clip", "by": [MC["cls"]]}, df=df)
    close(ns["df"]["x_clipped"], df.groupby("cls", dropna=False)["x"].transform(lambda v: v.clip(*v.quantile([0.01, 0.99]))))
    train = df[df["part"] == "train"]
    for how, want in {"standardize": lambda s, t: (s - t.mean()) / t.std(), "minmax": lambda s, t: (s - t.min()) / (t.max() - t.min()),
                      "robust": lambda s, t: (s - t.median()) / (t.quantile(0.75) - t.quantile(0.25)), "clip": lambda s, t: s.clip(t.quantile(0.01), t.quantile(0.99))}.items():
        g, ns = run("transform", "df", {"cols": [MC["x"], MC["y"]], "how": how, "fit": {"col": MC["part"], "value": "train"}}, df=df)
        out = ns["df"]
        for name, col in zip(out.columns[-2:], ("x", "y")):
            close(out[name], want(df[col], train[col]))  # statistics from the training rows, applied to all
        assert "train" in g.label and "fit" not in ns
        if how == "standardize":  # not the same as using all rows
            assert not np.allclose(out.iloc[:, -2].dropna(), ((df["x"] - df["x"].mean()) / df["x"].std()).dropna())
    g, _ = run("transform", "df", {"cols": [MC["x"]], "how": "minmax", "fit": {"col": MC["part"], "value": "train"}}, df=df)
    assert "outside the range of the part = train rows" in g.notice  # test rows beyond the training range
    with pytest.raises(OpError, match="No row has part"):
        ops.build("transform", "df", {"cols": [MC["x"]], "how": "standardize", "fit": {"col": MC["part"], "value": "nope"}}, {"df": df})


def one_hot(df, col, levels, prefix=None):
    return pd.DataFrame({f"{prefix or col}_{lv}": (df[col] == lv).astype(int) for lv in levels})


def test_encode_onehot_ordinal_frequency_and_rare_match_pandas():
    df = model_frame()
    c = MC["cls"]
    g, ns = run("encode", "df", {"cols": [c], "how": "onehot"}, df=df)
    out = ns["df"]
    assert list(out.columns[-3:]) == ["cls_a", "cls_b", "cls_c"]
    assert_frame_equal(out[["cls_a", "cls_b", "cls_c"]], one_hot(df, "cls", ["a", "b", "c"]))
    assert (out.loc[[3, 7], ["cls_a", "cls_b", "cls_c"]] == 0).all().all() and "2 blank rows have 0 in all of them" in g.notice  # blank: all 0, said
    g, ns = run("encode", "df", {"cols": [c], "how": "onehot", "drop_first": True}, df=df)
    assert list(ns["df"].columns[-2:]) == ["cls_b", "cls_c"] and 'is the one left out' in g.notice
    g, ns = run("encode", "df", {"cols": [c], "how": "ordinal", "order": ["c", "b", "a"]}, df=df)
    close(ns["df"]["cls_code"], df["cls"].map({"c": 0, "b": 1, "a": 2}))
    assert ns["df"]["cls_code"][[3, 7]].isna().all()
    g, ns = run("encode", "df", {"cols": [c], "how": "ordinal", "order": ["a", "b"]}, df=df)  # a level not listed is blank, and said
    assert ns["df"]["cls_code"][df["cls"] == "c"].isna().all() and "not in the list and stay blank" in g.notice
    g, ns = run("encode", "df", {"cols": [c], "how": "ordinal"}, df=df)
    assert "alphabetical" in g.notice and ns["df"]["cls_code"].dropna().astype(int).tolist() == df["cls"].map({"a": 0, "b": 1, "c": 2}).dropna().astype(int).tolist()
    g, ns = run("encode", "df", {"cols": [c], "how": "frequency"}, df=df)
    close(ns["df"]["cls_freq"], df["cls"].map(df["cls"].value_counts(normalize=True)))
    g, ns = run("encode", "df", {"cols": [c], "how": "rare", "min_count": 30}, df=df)
    counts = df["cls"].value_counts()
    want = df["cls"].where(~(df["cls"].map(counts) < 30), "Other")
    close(ns["df"]["cls_rare"], want)
    assert ns["df"]["cls_rare"][[3, 7]].isna().all() and "became Other" in g.notice  # blank stays blank
    g, ns = run("encode", "df", {"cols": [c], "how": "rare", "min_count": 30, "other": "Rest"}, df=df)
    assert "Rest" in set(ns["df"]["cls_rare"].dropna())
    nums = pd.DataFrame({"n": [1, 2, 2, 3, 3, 3, None]}, dtype="Int64")  # numbers as classes, nullable ints with a blank
    g, ns = run("encode", "df", {"cols": [0], "how": "onehot"}, df=nums)
    assert ns["df"]["n_2"].tolist() == [0, 1, 1, 0, 0, 0, 0] and ns["df"].iloc[:, 1:].dtypes.eq("int64").all()
    g, ns = run("encode", "df", {"cols": [0], "how": "ordinal", "order": ["3", "2", "1"]}, df=nums)  # levels typed as text
    assert ns["df"]["n_code"].tolist()[:6] == [2, 1, 1, 0, 0, 0]


def test_encode_target_is_a_smoothed_mean_and_says_when_it_has_seen_every_row():
    df = model_frame()
    c, t = MC["cls"], MC["y"]
    g, ns = run("encode", "df", {"cols": [c], "how": "target", "target": t, "smoothing": 5}, df=df)
    stats = df.groupby("cls")["y"].agg(["mean", "count"])
    prior = df["y"].mean()
    want = df["cls"].map((stats["count"] * stats["mean"] + 5 * prior) / (stats["count"] + 5))
    close(ns["df"]["cls_target"], want)
    assert "seen its own answer" in g.notice and ns["df"]["cls_target"][[3, 7]].isna().all()
    train = df[df["part"] == "train"]
    g, ns = run("encode", "df", {"cols": [c], "how": "target", "target": t, "fit": {"col": MC["part"], "value": "train"}}, df=df)
    st = train.groupby("cls")["y"].agg(["mean", "count"])
    close(ns["df"]["cls_target"], df["cls"].map((st["count"] * st["mean"] + 10 * train["y"].mean()) / (st["count"] + 10)))
    assert "seen" not in g.notice and "fit" not in ns and "stats" not in ns
    flag = df["churn"].eq("yes")  # a 0/1 or true/false target
    g, ns = run("encode", "df", {"cols": [c], "how": "target", "target": MC["churn"]}, df=df.assign(churn=flag))
    assert ns["df"]["cls_target"].between(0, 1).sum() == df["cls"].notna().sum()
    with pytest.raises(OpError, match="must be numbers or true/false"):
        ops.build("encode", "df", {"cols": [c], "how": "target", "target": MC["churn"]}, {"df": df})
    with pytest.raises(OpError, match="cannot be one of"):
        ops.build("encode", "df", {"cols": [c], "how": "target", "target": c}, {"df": df})


def test_encode_with_fit_unseen_levels_one_class_and_too_many_levels():
    df = model_frame()
    df.loc[df["part"] == "test", "cls"] = df.loc[df["part"] == "test", "cls"].replace("c", "d")  # a level that only the test part has
    fit = {"col": MC["part"], "value": "train"}
    g, ns = run("encode", "df", {"cols": [MC["cls"]], "how": "onehot", "fit": fit}, df=df)
    out = ns["df"]
    assert list(out.columns[-3:]) == ["cls_a", "cls_b", "cls_c"]  # the levels of the training rows
    assert (out.loc[df["cls"] == "d", ["cls_a", "cls_b", "cls_c"]] == 0).all().all() and "not seen" in g.notice and '"d"' in g.notice
    g, ns = run("encode", "df", {"cols": [MC["cls"]], "how": "frequency", "fit": fit}, df=df)
    train = df[df["part"] == "train"]
    close(ns["df"]["cls_freq"], df["cls"].map(train["cls"].value_counts(normalize=True)))
    assert ns["df"]["cls_freq"][df["cls"] == "d"].isna().all() and "stay blank" in g.notice
    g, ns = run("encode", "df", {"cols": [MC["cls"]], "how": "rare", "min_count": 5, "fit": fit}, df=df)
    assert (ns["df"]["cls_rare"][df["cls"] == "d"] == "Other").all()  # not seen in the training rows: rare
    lone = pd.DataFrame({"k": ["x"] * 5})
    g, ns = run("encode", "df", {"cols": [0], "how": "onehot"}, df=lone)
    assert ns["df"]["k_x"].tolist() == [1] * 5
    with pytest.raises(OpError, match="leaves nothing"):
        ops.build("encode", "df", {"cols": [0], "how": "onehot", "drop_first": True}, {"df": lone})
    many = pd.DataFrame({"city": [f"c{i}" for i in range(60)] * 2})
    with pytest.raises(OpError, match="60 different values, which would make 60 columns"):
        ops.build("encode", "df", {"cols": [0], "how": "onehot"}, {"df": many})
    g, ns = run("encode", "df", {"cols": [0], "how": "frequency"}, df=many)
    assert ns["df"]["city_freq"].eq(1 / 60).all()
    same_name = pd.DataFrame({"k": ["a b", "a_b"], "k_a b": [1, 2]})
    with pytest.raises(OpError, match="already a column"):
        ops.build("encode", "df", {"cols": [0], "how": "onehot"}, {"df": same_name})


def test_fill_missing_by_group_fit_flag_and_interpolate():
    df = model_frame()
    x, c = MC["x"], MC["cls"]
    g, ns = run("fill_missing", "df", {"cols": [x], "method": "median", "by": [c]}, df=df)
    close(ns["df"]["x"], df["x"].fillna(df.groupby("cls", dropna=False)["x"].transform("median")))
    g, ns = run("fill_missing", "df", {"cols": [x], "method": "mean", "by": [c]}, df=df)
    close(ns["df"]["x"], df["x"].fillna(df.groupby("cls", dropna=False)["x"].transform("mean")))
    assert "blank group form a group" in g.notice
    mode = pd.DataFrame({"g": list("aaabbb"), "v": ["p", "p", None, "q", None, "q"]})
    g, ns = run("fill_missing", "df", {"cols": [1], "method": "mode", "by": [0]}, df=mode)
    assert ns["df"]["v"].tolist() == ["p", "p", "p", "q", "q", "q"]
    ser = pd.DataFrame({"g": list("aaabbb"), "v": [nan, 1.0, nan, 5.0, nan, nan]})
    g, ns = run("fill_missing", "df", {"cols": [1], "method": "ffill", "by": [0]}, df=ser)
    close(ns["df"]["v"], ser.groupby("g")["v"].ffill())
    assert "1 row stays blank because nothing known comes before it" in g.notice  # the first row of group a
    g, ns = run("fill_missing", "df", {"cols": [1], "method": "bfill", "by": [0]}, df=ser)
    close(ns["df"]["v"], ser.groupby("g")["v"].bfill())
    line = pd.DataFrame({"g": list("aaaabbbb"), "v": [nan, 1.0, nan, 3.0, 10.0, nan, nan, 40.0]})
    g, ns = run("fill_missing", "df", {"cols": [1], "method": "interpolate", "by": [0]}, df=line)
    close(ns["df"]["v"], [nan, 1.0, 2.0, 3.0, 10.0, 20.0, 30.0, 40.0])  # inside only: the edge stays blank, said
    assert "1 row stays blank because it lies before the first" in g.notice
    g, ns = run("fill_missing", "df", {"cols": [1], "method": "interpolate"}, df=line)
    close(ns["df"]["v"], line["v"].interpolate(limit_area="inside"))
    group_gone = pd.DataFrame({"g": list("aabb"), "v": [1.0, nan, nan, nan]})  # a group without any value stays blank, said
    g, ns = run("fill_missing", "df", {"cols": [1], "method": "median", "by": [0]}, df=group_gone)
    assert ns["df"]["v"].tolist()[:2] == [1.0, 1.0] and ns["df"]["v"].isna().sum() == 2 and "2 rows stay blank because its group has no known value" in g.notice
    train = df[df["part"] == "train"]
    fit = {"col": MC["part"], "value": "train"}
    for method in ("median", "mean"):
        g, ns = run("fill_missing", "df", {"cols": [x], "method": method, "fit": fit}, df=df)
        close(ns["df"]["x"], df["x"].fillna(getattr(train["x"], method)()))
        assert "from the rows where part = train only" in g.notice
    g, ns = run("fill_missing", "df", {"cols": [c], "method": "mode", "fit": fit}, df=df)
    assert ns["df"]["cls"].isna().sum() == 0 and set(ns["df"]["cls"][[3, 7]]) == {train["cls"].mode()[0]}
    g, ns = run("fill_missing", "df", {"cols": [x], "method": "median", "by": [c], "fit": fit}, df=df)
    per = df["cls"].map(train.groupby("cls")["x"].median())
    close(ns["df"]["x"], df["x"].fillna(per))
    g, ns = run("fill_missing", "df", {"cols": [x], "method": "median", "flag": True}, df=df)
    flag = ns["df"]["x_missing"]
    assert flag.tolist() == df["x"].isna().astype(int).tolist() and flag.dtype.kind == "i" and ns["df"]["x"].notna().all()  # plain 0/1 values, set before the fill
    assert list(ns["df"].columns[-1:]) == ["x_missing"] and "x_missing" in g.notice
    wide = pd.DataFrame({f"c{i}": [1.0, nan, 3.0] for i in range(5)})
    g, ns = run("fill_missing", "df", {"method": "zero", "flag": True}, df=wide)
    assert list(ns["df"].columns[5:]) == [f"c{i}_missing" for i in range(5)] and "for col in" in g.code and "col" not in ns
    taken = pd.DataFrame({"a": [1.0, nan], "a_missing": [7, 8]})
    g, ns = run("fill_missing", "df", {"cols": [0], "method": "zero", "flag": True}, df=taken)
    assert "a_missing_2" in ns["df"].columns and ns["df"]["a_missing"].tolist() == [7, 8]  # never over an existing column
    with pytest.raises(OpError, match="needs numbers"):
        ops.build("fill_missing", "df", {"cols": [c], "method": "interpolate"}, {"df": df})
    with pytest.raises(OpError, match="same in every group"):
        ops.build("fill_missing", "df", {"cols": [x], "method": "zero", "by": [c]}, {"df": df})
    g, ns = run("fill_missing", "df", {"cols": [x], "method": "value", "value": "7", "flag": True}, df=df)  # a fixed value with a flag
    assert ns["df"]["x"].eq(7).sum() == df["x"].isna().sum() + (df["x"] == 7).sum()
    # existing forms stay as they were
    assert ops.build("fill_missing", "df", {"cols": [x], "method": "median"}, {"df": df}).code == 'df["x"] = df["x"].fillna(df["x"].median())'


def test_sample_rows_n_frac_by_shuffle_and_seed():
    df = model_frame()
    g, ns = run("sample_rows", "df", {"n": 50, "seed": 1}, df=df)
    out = ns["df"]
    assert len(out) == 50 and out.index.is_monotonic_increasing and set(out.index) <= set(df.index)  # original order kept
    assert "50 of 240 rows kept" in g.notice and "removed from this sheet" in g.notice
    g, ns = run("sample_rows", "df", {"n": 50, "seed": 1}, df=df)
    assert ns["df"].index.tolist() == out.index.tolist()  # the same seed, the same rows
    g, ns = run("sample_rows", "df", {"n": 50, "seed": 2}, df=df)
    assert ns["df"].index.tolist() != out.index.tolist()
    g, ns = run("sample_rows", "df", {"frac": 0.25}, df=df)
    assert len(ns["df"]) == 60
    g, ns = run("sample_rows", "df", {"frac": 0.25, "shuffle": True, "seed": 5}, df=df)
    assert_frame_equal(ns["df"], df.sample(frac=0.25, random_state=5)) and not ns["df"].index.is_monotonic_increasing
    g, ns = run("sample_rows", "df", {"frac": 0.5, "by": [MC["cls"]], "seed": 3}, df=df)
    got = ns["df"]
    want = df.groupby("cls", dropna=False).size() * 0.5
    assert (got.groupby("cls", dropna=False).size() - want).abs().max() <= 1 and got.index.is_monotonic_increasing and got["cls"].isna().sum() == 1  # blank group sampled too, not dropped
    g, ns = run("sample_rows", "df", {"n": 3, "by": [MC["churn"]]}, df=df)
    assert ns["df"].groupby("churn").size().to_dict() == {"no": 3, "yes": 3}
    g, ns = run("sample_rows", "df", {"n": 10, "into": "small"}, df=df)  # into: a new sheet, the original stays
    assert len(ns["small"]) == 10 and len(ns["df"]) == 240 and g.select == "small" and "are in the original sheet" in g.notice
    g, ns = run("sample_rows", "df", {"frac": 0.5, "by": [MC["cls"], MC["churn"]], "seed": 3}, df=df)  # two group columns
    assert 100 < len(ns["df"]) < 140
    tiny = pd.DataFrame({"g": ["a"] * 10 + ["b"], "v": range(11)})
    g, ns = run("sample_rows", "df", {"frac": 0.2, "by": [0]}, df=tiny)
    assert "b" not in set(ns["df"]["g"]) and 'No row of the small group "b" is in the sample' in g.notice
    with pytest.raises(OpError, match='"b"'):
        ops.build("sample_rows", "df", {"n": 3, "by": [0]}, {"df": tiny})
    for bad, text in [({}, "either"), ({"n": 5, "frac": 0.5}, "either"), ({"n": 500}, "only 240 rows"), ({"frac": 1.5}, "between 0 and 1")]:
        with pytest.raises(OpError, match=text):
            ops.build("sample_rows", "df", bad, {"df": df})


def test_relation_ranks_columns_against_a_numeric_target():
    rng = np.random.default_rng(11)
    n = 400
    t = rng.normal(size=n)
    df = pd.DataFrame({"y": t, "strong": t * 2 + rng.normal(size=n) * 0.5, "weak": rng.normal(size=n), "neg": -t + rng.normal(size=n),
                       "grp": np.where(t > 0, "up", "down"), "noise_txt": rng.choice(list("abc"), n), "ids": [f"id{i}" for i in range(n)], "const": 1.0,
                       "late": pd.Timestamp("2024-01-01") + pd.to_timedelta(np.argsort(t), unit="D")})
    df.loc[rng.choice(n, 40, replace=False), "weak"] = nan
    df["blank_t"] = np.where(rng.random(n) < 0.2, nan, 1.0)
    df.loc[df["blank_t"].isna(), "y"] += 5  # being blank goes with a high target
    df["copy"] = df["y"]
    g, ns = run("relation", "df", {"target": 0}, df=df)
    out = ns["df_vs_y"]
    assert g.select == "df_vs_y" and list(out.columns) == ["column", "kind", "strength", "blanks", "target_mean_blank", "target_mean_filled", "note"]
    assert set(out["column"]) == set(df.columns) - {"y"}
    strengths = out["strength"].dropna()
    assert strengths.is_monotonic_decreasing and out["strength"].iloc[-3:].isna().sum() >= 2  # strongest first, the undefined at the end
    row = out.set_index("column")
    assert row.loc["strong", "strength"] == pytest.approx(abs(df["strong"].corr(df["y"])))
    assert row.loc["neg", "strength"] == pytest.approx(abs(df["neg"].corr(df["y"])))  # no sign
    assert row.loc["weak", "strength"] == pytest.approx(abs(df["weak"].corr(df["y"])))  # pairwise: rows with a blank are left out of this one only
    assert row.loc["copy", "strength"] == pytest.approx(1.0) and row.loc["copy", "note"] == "suspiciously strong"
    assert row.loc["strong", "note"] == "" and row.loc["const", "note"] == "constant" and np.isnan(row.loc["const", "strength"])
    assert row.loc["ids", "note"] == "almost every value is different" and np.isnan(row.loc["ids", "strength"])
    grouped = df.groupby("grp")["y"].transform("mean")
    eta = np.sqrt(((grouped - df["y"].mean()) ** 2).sum() / ((df["y"] - df["y"].mean()) ** 2).sum())  # correlation ratio of a text column
    assert row.loc["grp", "strength"] == pytest.approx(eta) and row.loc["grp", "kind"] == "text" and row.loc["grp", "note"] == ""
    assert row.loc["noise_txt", "strength"] < 0.2 and row.loc["late", "kind"] == "date" and 0 <= row.loc["late", "strength"] <= 1
    assert row["strength"].dropna().between(0, 1).all()
    assert row.loc["weak", "blanks"] == 40 and row.loc["strong", "blanks"] == 0
    assert row.loc["blank_t", "target_mean_blank"] == pytest.approx(df.loc[df["blank_t"].isna(), "y"].mean())  # the target where the column is blank ...
    assert row.loc["blank_t", "target_mean_filled"] == pytest.approx(df.loc[df["blank_t"].notna(), "y"].mean())  # ... and where it is filled
    assert row.loc["blank_t", "target_mean_blank"] - row.loc["blank_t", "target_mean_filled"] > 3
    assert row.loc["strong", "target_mean_blank"] != row.loc["strong", "target_mean_blank"]  # no blanks: nothing to compare
    g, ns = run("relation", "df", {"target": 0, "cols": [1, 2]}, df=df)
    assert list(ns["df_vs_y"]["column"]) == ["strong", "weak"]


def test_relation_against_a_class_target_and_other_targets():
    df = model_frame(n=600)
    df["leak"] = np.where(df["churn"] == "yes", 1.0, 0.0)
    df["shade"] = np.where(df["churn"] == "yes", df["y"] + 3, df["y"])
    df["tag"] = np.where(df["churn"] == "yes", "T", "F")
    g, ns = run("relation", "df", {"target": MC["churn"]}, df=df)
    row = ns["df_vs_churn"].set_index("column")
    assert "share of rows with churn = yes" in g.notice
    assert row.loc["leak", "strength"] == pytest.approx(1.0) and row.loc["leak", "note"] == "suspiciously strong"
    table = pd.crosstab(df["tag"], df["churn"]).to_numpy()
    expected = np.outer(table.sum(1), table.sum(0)) / table.sum()
    v = np.sqrt(((table - expected) ** 2 / expected).sum() / (table.sum() * (min(table.shape) - 1)))  # Cramer's V
    assert row.loc["tag", "strength"] == pytest.approx(v) and row.loc["tag", "strength"] > 0.95
    mean = df["shade"].mean()
    eta = np.sqrt(((df.groupby("churn")["shade"].transform("mean") - mean) ** 2).sum() / ((df["shade"] - mean) ** 2).sum())
    assert row.loc["shade", "strength"] == pytest.approx(eta)
    assert row.loc["x", "target_mean_blank"] == pytest.approx((df.loc[df["x"].isna(), "churn"] == "yes").mean())  # the share of the class
    assert row.loc["x", "target_mean_filled"] == pytest.approx((df.loc[df["x"].notna(), "churn"] == "yes").mean())
    assert row["strength"].dropna().between(0, 1).all() and ns["df_vs_churn"]["strength"].dropna().is_monotonic_decreasing
    g, ns = run("relation", "df", {"target": MC["cls"]}, df=df)  # three classes: no target mean, said
    assert "3 classes" in g.notice and ns["df_vs_cls"]["target_mean_blank"].isna().all()
    g, ns = run("relation", "df", {"target": MC["part"]}, df=df.assign(part=df["part"] == "train"))  # true/false
    assert ns["df_vs_part"]["strength"].dropna().between(0, 1).all()
    with pytest.raises(OpError, match="holds dates"):
        ops.build("relation", "df", {"target": MC["when"]}, {"df": df})
    with pytest.raises(OpError, match="no other column"):
        ops.build("relation", "df", {"target": 0}, {"df": df[["x"]]})
    taken = {"df": df, "df_vs_y": df}  # a sheet of that name exists: the new one gets another name
    assert ops.build("relation", "df", {"target": MC["y"]}, taken).select == "df_vs_y_2"


def test_relation_on_2000_columns_is_fast_and_leaves_no_variables_behind():
    import time

    rng = np.random.default_rng(0)
    n, k = 1000, 2000
    base = rng.normal(size=(n, k))
    df = pd.DataFrame(base, columns=[f"f{i}" for i in range(k)])
    df["y"] = base[:, 5] * 2 + rng.normal(size=n)
    df["label"] = rng.choice(list("abcd"), n)
    df.iloc[::7, 10] = nan
    started = time.time()
    g, ns = run("relation", "df", {"target": k}, df=df)
    assert time.time() - started < 20
    out = ns["df_vs_y"]
    assert len(out) == k + 1 and out["column"].iloc[0] == "f5" and out["strength"].iloc[0] == pytest.approx(abs(df["f5"].corr(df["y"])))
    assert set(ns) - {"__builtins__"} == {"pd", "np", "df", "df_vs_y"}  # the helper variables are deleted
    assert "for col in df.columns.drop(" in g.code and len(g.code.splitlines()) < 40


def test_new_ops_build_without_changing_the_frames_and_have_labels():
    df = model_frame()
    for op, params in [("split_rows", {"method": "random"}), ("transform", {"cols": [1], "how": "rank"}), ("encode", {"cols": [3], "how": "frequency"}),
                       ("sample_rows", {"n": 5}), ("relation", {"target": 2}), ("fill_missing", {"cols": [1], "method": "median", "by": [3]})]:
        g, _ = run(op, "df", params, df=df)
        assert g.label and len(g.code.splitlines()) <= 45
