"""The Excel export: what is written (read back with openpyxl and pandas), what is refused, what is said."""
import datetime
import os
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd
import pytest

from bamboosheet import report
from bamboosheet.codegen import OpError
from bamboosheet.server import routes
from bamboosheet.session import Exists, Session

ROOT = Path(__file__).resolve().parent.parent
SALES = ROOT / "examples" / "sales.csv"


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def session(tmp_path, **frames):
    s = Session(cwd=tmp_path, autosave=False)
    if frames:
        s.add_frames(frames)
    return s


def book(path, **kw):
    return openpyxl.load_workbook(path, **kw)


def mixed():
    return pd.DataFrame({
        "i": [1, 2, 3],
        "f": [1.5, np.nan, np.inf],
        "b": [True, False, True],
        "d": pd.to_datetime(["2024-01-01", "2024-02-01", None]),
        "dt": pd.to_datetime(["2024-01-01 10:30:00", "2024-02-01 00:00:00", "2024-03-01 23:59:59"]),
        "t": ["=1+1", "plain", None],
        "big": [12345678901234567, 5, 6],
        "td": pd.to_timedelta([1, 2, 3], unit="h"),
    })


# -- the data

def test_types_values_and_formats_read_back(tmp_path):
    s = session(tmp_path, data=mixed())
    answer = s.export_xlsx("out.xlsx")
    assert answer["sheets"] == [{"name": "data", "rows": 3, "columns": 8, "from": "data"}]
    assert answer["bytes"] == (tmp_path / "out.xlsx").stat().st_size
    ws = book(tmp_path / "out.xlsx")["data"]
    rows = [[c.value for c in r] for r in ws.iter_rows(min_row=1, max_row=4)]
    assert rows[0] == ["i", "f", "b", "d", "dt", "t", "big", "td"]
    assert rows[1][:3] == [1, 1.5, True] and isinstance(rows[1][0], int)
    assert rows[2][1] is None  # NaN is blank
    assert rows[3][1] == "inf" and ws.cell(4, 2).data_type == "s"
    assert rows[1][3] == datetime.datetime(2024, 1, 1) and ws.cell(2, 4).number_format == "yyyy-mm-dd"
    assert rows[3][3] is None
    assert rows[1][4] == datetime.datetime(2024, 1, 1, 10, 30) and ws.cell(2, 5).number_format == "yyyy-mm-dd hh:mm:ss"
    assert rows[1][6] == "12345678901234567" and rows[2][6] == 5  # more than 15 digits: text
    assert rows[1][7] == datetime.timedelta(hours=1)
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:H4"
    assert all(c.font.bold for c in ws[1])
    notes = " ".join(answer["notes"])
    assert "more than 15 digits" in notes and "infinite" in notes and "starting with =" in notes


def test_text_that_starts_with_equals_stays_text(tmp_path):
    evil = ["=1+1", "=HYPERLINK(\"http://x\")", "+cmd", "-1+1", "@SUM(1)", " =no", "=" + "A" * 40]
    s = session(tmp_path, data=pd.DataFrame({"t": evil, "n": range(len(evil))}))
    s.export_xlsx("out.xlsx")
    ws = book(tmp_path / "out.xlsx")["data"]
    for i, text in enumerate(evil, 2):
        c = ws.cell(i, 1)
        assert c.value == text and c.data_type == "s", text
    assert ws.cell(2, 1).quotePrefix
    raw = openpyxl.load_workbook(tmp_path / "out.xlsx", data_only=False)["data"]
    assert not any(c.data_type == "f" for r in raw.iter_rows() for c in r)
    back = pd.read_excel(tmp_path / "out.xlsx")
    assert back["t"].tolist() == evil


def test_text_limits_and_odd_characters(tmp_path):
    df = pd.DataFrame({"t": ["a" * 40_000, "tab\there", "bell\x07gone", "ünï ✓ 你好", None, ""]})
    s = session(tmp_path, data=df)
    answer = s.export_xlsx("out.xlsx")
    ws = book(tmp_path / "out.xlsx")["data"]
    assert len(ws.cell(2, 1).value) == 32_767
    assert ws.cell(3, 1).value == "tab\there"
    assert ws.cell(4, 1).value == "bellgone"
    assert ws.cell(5, 1).value == "ünï ✓ 你好" and ws.cell(6, 1).value is None
    notes = " ".join(answer["notes"])
    assert "32,767" in notes and "control characters" in notes


def test_dates_out_of_range_and_time_zones(tmp_path):
    df = pd.DataFrame({
        "old": pd.to_datetime(["1850-05-01", "2024-01-01"]).astype("datetime64[s]"),
        "tz": pd.to_datetime(["2024-06-01 12:00", "2024-12-01 12:00"]).tz_localize("Europe/Berlin"),
        "when": [datetime.time(9, 30), datetime.time(17, 0, 5)],
    })
    s = session(tmp_path, data=df)
    answer = s.export_xlsx("out.xlsx")
    ws = book(tmp_path / "out.xlsx")["data"]
    assert ws.cell(2, 1).value == "1850-05-01 00:00:00" and ws.cell(3, 1).value == datetime.datetime(2024, 1, 1)
    assert ws.cell(2, 2).value == datetime.datetime(2024, 6, 1, 12, 0)  # the wall clock, Excel has no zones
    assert ws.cell(3, 2).value == datetime.datetime(2024, 12, 1, 12, 0)
    assert ws.cell(2, 3).value == datetime.time(9, 30)
    notes = " ".join(answer["notes"])
    assert "Europe/Berlin" in notes and "time zones" in notes and "before 1900" in notes
    assert 'tz_localize(None)' in s.state()["saves"][0]["code"]


def test_values_equal_pandas_readback(tmp_path):
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"a": rng.integers(0, 100, 500), "b": rng.normal(size=500), "c": rng.choice(["x", "y", "z"], 500),
                       "d": pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 300, 500), unit="D"),
                       "e": rng.random(500) > 0.5})
    df.loc[::9, "b"] = np.nan
    s = session(tmp_path, data=df)
    s.export_xlsx("out.xlsx")
    back = pd.read_excel(tmp_path / "out.xlsx")
    pd.testing.assert_frame_equal(back, df, check_dtype=False)
    assert str(back["a"].dtype).startswith("int") and str(back["d"].dtype).startswith("datetime") and back["e"].dtype == bool


def test_categorical_nullable_and_object_columns(tmp_path):
    df = pd.DataFrame({
        "cat": pd.Categorical(["a", "b", None, "a"]),
        "i64": pd.array([1, None, 3, 4], dtype="Int64"),
        "str": pd.array(["x", None, "z", "w"], dtype="string"),
        "boo": pd.array([True, None, False, True], dtype="boolean"),
        "mix": [1, "two", 3.5, None],
        "dec": [__import__("decimal").Decimal("1.25"), None, __import__("decimal").Decimal("2"), None],
        "lst": [[1, 2], None, (3,), {"k": 1}],
    })
    s = session(tmp_path, data=df)
    answer = s.export_xlsx("out.xlsx")
    ws = book(tmp_path / "out.xlsx")["data"]
    col = lambda j: [ws.cell(r, j).value for r in range(2, 6)]  # noqa: E731
    assert col(1) == ["a", "b", None, "a"]
    assert col(2) == [1, None, 3, 4]
    assert col(3) == ["x", None, "z", "w"]
    assert col(4) == [True, None, False, True]
    assert col(5) == [1, "two", 3.5, None]
    assert col(6) == [1.25, None, 2, None]
    assert col(7) == ["[1, 2]", None, "(3,)", "{'k': 1}"]
    assert "neither numbers, texts nor dates" in " ".join(answer["notes"])


def test_view_looks_formats_hidden_highlights(tmp_path):
    df = pd.DataFrame({"name": ["a", "b", "c", "d"], "share": [0.1234, 0.5, 0.25, 0.9], "price": [1234.5, 99.0, 5000.0, 12.25],
                       "qty": [3, 9, 12, 1], "when": pd.to_datetime(["2024-01-01"] * 4)})
    s = session(tmp_path, sales=df)
    s.set_format("sales", [1], {"kind": "percent", "decimals": 1})
    s.set_format("sales", [2], {"kind": "currency", "decimals": 2, "symbol": "€", "thousands": True})
    s.set_format("sales", [3], {"kind": "number", "decimals": 0, "thousands": True})
    view = {**s._views.get("sales", {}), "hidden": ["when"], "freeze_cols": 1, "widths": {"name": 140},
            "highlight": [{"col": "qty", "rule": "gt", "a": "8", "color": 1}, {"col": "name", "rule": "eq", "a": "B", "color": 2},
                          {"col": "name", "rule": "contains", "a": "c", "color": 3}, {"col": "price", "rule": "top", "color": 1},
                          {"col": "qty", "rule": "empty", "color": 2}, {"col": "name", "rule": "dups", "color": 3}]}
    s.view_set("sales", view)
    s.export_xlsx("out.xlsx")
    ws = book(tmp_path / "out.xlsx")["sales"]
    assert ws.cell(2, 2).number_format == "0.0%" and ws.cell(2, 2).value == 0.1234  # display only: the value keeps every digit
    assert ws.cell(2, 3).number_format == '"€"#,##0.00'
    assert ws.cell(2, 4).number_format == "#,##0"
    assert ws.column_dimensions["E"].hidden and not ws.column_dimensions["A"].hidden
    assert ws.freeze_panes == "B2"
    assert ws.column_dimensions["A"].width == pytest.approx(21, abs=0.1)
    rules = {str(r.sqref): [x.type for x in r.rules] for r in ws.conditional_formatting}
    assert rules["D2:D5"] == ["cellIs", "expression"]  # greater than 8; empty
    assert set(rules["A2:A5"]) == {"cellIs", "expression", "duplicateValues"}
    assert rules["C2:C5"] == ["top10"]
    cell_is = next(x for r in ws.conditional_formatting if str(r.sqref) == "D2:D5" for x in r.rules if x.type == "cellIs")
    assert cell_is.operator == "greaterThan" and cell_is.formula == ["8.0"]
    assert cell_is.dxf.fill.bgColor.rgb.endswith("FDEEB0")


def test_index_columns(tmp_path):
    plain = pd.DataFrame({"a": [1, 2]})
    sorted_ = plain.sort_values("a", ascending=False)  # still only row numbers
    named = pd.DataFrame({"v": [1.0, 2.0]}, index=pd.Index(["x", "y"], name="key"))
    unnamed_text = pd.DataFrame({"v": [1.0, 2.0]}, index=["x", "y"])
    multi = pd.DataFrame({"v": [1, 2]}, index=pd.MultiIndex.from_tuples([("a", 1), ("a", 2)], names=["g", "n"]))
    s = session(tmp_path, plain=plain, sorted_=sorted_, named=named, unnamed_text=unnamed_text, multi=multi)
    s.export_xlsx("out.xlsx")
    wb = book(tmp_path / "out.xlsx")
    head = lambda n: [c.value for c in wb[n][1]]  # noqa: E731
    assert head("plain") == ["a"] and head("sorted_") == ["a"]
    assert head("named") == ["key", "v"] and wb["named"].cell(2, 1).value == "x"
    assert head("unnamed_text") == ["index", "v"]
    assert head("multi") == ["g", "n", "v"]
    assert wb["named"].freeze_panes == "B2"  # the key stays in view when scrolling right
    assert wb["multi"].freeze_panes == "C2"
    back = pd.read_excel(tmp_path / "out.xlsx", sheet_name="plain")
    assert back["a"].tolist() == [1, 2] and list(back.columns) == ["a"]


def test_sheet_names_odd_and_duplicated(tmp_path):
    names = ["a/b:c", "x" * 40, "X" * 40, "Report", "report", "History", "'quoted'", "Steps", "Charts", "[x]"]
    frames = {}
    for n in names:
        frames[n] = pd.DataFrame({"v": [1]})
    s = session(tmp_path)
    s.add_code("start = 1")  # one step, so that there is a Steps sheet
    for n, f in frames.items():  # names that are not identifiers: put them in directly
        s._ns[n] = f
    answer = s.export_xlsx("out.xlsx", charts="none")
    got = [x["name"] for x in answer["sheets"]]
    assert len(set(g.lower() for g in got)) == len(got)
    assert all(1 <= len(g) <= 31 and not set("[]:*?/\\") & set(g) and not g.startswith("'") and not g.endswith("'") for g in got)
    assert got[0] == "a_b_c" and got[3] == "Report" and got[4] == "report (2)"
    assert "History" not in got and got[7] == "Steps" and got[8] == "Charts"  # the user's sheets keep their names ...
    wb = book(tmp_path / "out.xlsx")
    assert wb.sheetnames[:len(got)] == got
    assert wb.sheetnames[-1] == "Steps (2)"  # ... and ours move out of the way
    said = " ".join(answer["notes"])
    assert '"a/b:c" is called "a_b_c"' in said and "longer than 31" in said and "same name" in said


def test_sheet_names_function():
    out, notes = report.sheet_names(["a", "A", "a" * 31, "a" * 31, "?", "", "History"])
    assert out[0] == "a" and out[1] == "A (2)" and out[2] == "a" * 31 and out[3] == "a" * 27 + " (2)"
    assert out[4] == "_" and out[5] == "Sheet" and out[6] != "History"
    assert len(notes) == 5


def test_zero_rows_zero_columns_and_duplicate_headers(tmp_path):
    empty = pd.DataFrame({"a": pd.Series(dtype="int64"), "b": pd.Series(dtype="object")})
    nocols = pd.DataFrame(index=range(3))
    dup = pd.DataFrame([[1, 2]], columns=["x", "x"])
    wide = pd.DataFrame([[1, 2]], columns=pd.MultiIndex.from_tuples([("a", "b"), ("a", "c")]))
    s = session(tmp_path, empty=empty, nocols=nocols, dup=dup, wide=wide)
    answer = s.export_xlsx("out.xlsx")
    wb = book(tmp_path / "out.xlsx")
    assert [c.value for c in wb["empty"][1]] == ["a", "b"] and wb["empty"].max_row == 1
    assert wb["nocols"].max_row <= 1
    assert [c.value for c in wb["dup"][1]] == ["x", "x"]
    assert [c.value for c in wb["wide"][1]] == ["a / b", "a / c"]
    said = " ".join(answer["notes"])
    assert "no columns" in said and "several levels" in said


# -- Excel's limits

def test_row_limit_refuses_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "XLSX_ROWS", 11)
    s = session(tmp_path, small=pd.DataFrame({"a": range(10)}), big=pd.DataFrame({"a": range(25)}))
    check = s.export_xlsx_check("out.xlsx")
    assert len(check["problems"]) == 1 and '"big"' in check["problems"][0] and "25 rows" in check["problems"][0]
    assert not (tmp_path / "out.xlsx").exists()
    with pytest.raises(OpError, match='"big" has 25 rows'):
        s.export_xlsx("out.xlsx")
    assert not (tmp_path / "out.xlsx").exists() and not s.state()["saves"]
    assert s.export_xlsx("out.xlsx", sheets=["small"])["sheets"][0]["rows"] == 10  # exactly at the limit is fine
    assert [x["name"] for x in s.export_xlsx_check("out.xlsx", sheets=["small"])["sheets"]] == ["small"]


def test_split_only_when_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "XLSX_ROWS", 11)
    s = session(tmp_path, big=pd.DataFrame({"a": range(25), "b": range(25)}))
    check = s.export_xlsx_check("out.xlsx", split=True)
    assert check["problems"] == [] and [(x["name"], x["rows"]) for x in check["sheets"]] == [("big (1)", 10), ("big (2)", 10), ("big (3)", 5)]
    answer = s.export_xlsx("out.xlsx", split=True)
    assert "split over 3 worksheets" in " ".join(answer["notes"])
    wb = book(tmp_path / "out.xlsx")
    assert wb.sheetnames[:3] == ["big (1)", "big (2)", "big (3)"]
    seen = [wb[n].cell(r, 1).value for n in wb.sheetnames[:3] for r in range(2, wb[n].max_row + 1)]
    assert seen == list(range(25))
    assert all([c.value for c in wb[n][1]] == ["a", "b"] for n in wb.sheetnames[:3])
    code = s.state()["saves"][0]["code"]
    assert "big.iloc[10:20" in code


def test_column_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "XLSX_COLS", 5)
    df = pd.DataFrame({f"c{j}": [j] for j in range(12)})
    s = session(tmp_path, wide=df)
    assert "12 columns" in s.export_xlsx_check("out.xlsx")["problems"][0]
    with pytest.raises(OpError, match="12 columns"):
        s.export_xlsx("out.xlsx")
    answer = s.export_xlsx("out.xlsx", split=True)
    assert [(x["name"], x["columns"]) for x in answer["sheets"]] == [("wide (1)", 5), ("wide (2)", 5), ("wide (3)", 2)]
    wb = book(tmp_path / "out.xlsx")
    assert [c.value for c in wb["wide (3)"][1]] == ["c10", "c11"]


def test_first_rows_of_a_bigger_file_are_said(tmp_path):
    df = pd.DataFrame({"a": range(5000), "b": np.arange(5000) * 0.5})
    df.to_csv(tmp_path / "long.csv", index=False)
    s = session(tmp_path)
    s.open(str(tmp_path / "long.csv"), nrows=100)
    answer = s.export_xlsx_check("out.xlsx", charts="none")
    said = " ".join(answer["notes"])
    assert "first 100 rows of" in said and "long.csv" in said
    assert answer["sheets"][0]["rows"] == 100


# -- charts

def sales_session(tmp_path):
    s = session(tmp_path)
    s.open(str(SALES))
    return s


def test_native_charts_have_the_drawn_numbers(tmp_path):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4]})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4, 5]})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "group": 2, "stacked": True})
    s.add_chart({"kind": "barh", "sheet": "sales", "x": 1, "y": [4]})
    s.add_chart({"kind": "line", "sheet": "sales", "x": 0, "y": [4]})
    s.add_chart({"kind": "scatter", "sheet": "sales", "x": 4, "y": [5], "group": 1})
    s.add_chart({"kind": "pie", "sheet": "sales", "x": 1, "y": [4]})
    answer = s.export_xlsx("out.xlsx")
    assert [c["as"] for c in answer["charts"]] == ["excel"] * 7
    assert "why" not in answer["charts"][0]
    wb = book(tmp_path / "out.xlsx")
    assert wb.sheetnames == ["sales", "Charts", "Charts data", "Steps"]
    ws, data = wb["Charts"], wb["Charts data"]
    assert len(ws._charts) == 7 and not ws._images
    frame = s["sales"]
    sums = frame.groupby("region", sort=False)["price"].sum()
    first = ws._charts[0]
    assert first.type == "col" and first.grouping == "clustered"
    cats = [c.value for c in data["A"] if c.value in list(sums.index) + ["(blank)"]][: len(sums)]
    assert cats == list(sums.index)
    # the block of chart 1: title row, header row, then category and value
    assert data["A3"].value.startswith("Chart 1: Sum of price by region")
    assert [data.cell(4, j).value for j in (1, 2)] == ["region", "price"]
    values = [data.cell(r, 2).value for r in range(5, 5 + len(sums))]
    assert values == pytest.approx(sums.tolist())
    assert first.series[0].graphicalProperties.solidFill.srgbClr == "257DE0"
    assert [first.x_axis.title is not None, first.y_axis.title is not None] == [True, True]
    assert ws._charts[2].grouping == "stacked" and len(ws._charts[2].series) == 5
    assert ws._charts[3].type == "bar"
    assert type(ws._charts[4]).__name__ == "ScatterChart" and len(ws._charts[4].series[0].yVal.numRef.f) > 0  # dates on a number axis
    assert type(ws._charts[5]).__name__ == "ScatterChart" and len(ws._charts[5].series) == 4
    assert type(ws._charts[6]).__name__ == "PieChart"
    ch = ws._charts[1]  # title, axis names and colours follow the drawn chart
    title = "".join(r.t for p in ch.title.tx.rich.p for r in (p.r or []))
    assert title == "Sum of price and quantity by region"
    assert "".join(r.t for p in ch.x_axis.title.tx.rich.p for r in p.r) == "region"
    assert "".join(r.t for p in ch.y_axis.title.tx.rich.p for r in p.r) == "sum of values"
    assert [x.graphicalProperties.solidFill.srgbClr for x in ch.series] == ["257DE0", "F47230"]
    assert ch.legend is not None
    pie_values = [c.value for c in data["B"] if isinstance(c.value, (int, float))]
    assert any(abs(v - sums.iloc[0]) < 1e-6 for v in pie_values)


def test_pictures_when_excel_cannot_say_the_same(tmp_path):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "agg": "mean", "errors": "std"})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "scale_y": "log"})
    s.add_chart({"kind": "line", "sheet": "sales", "x": 0, "y": [4], "trend": "moving"})
    s.add_chart({"kind": "hist", "sheet": "sales", "x": 4})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4]})
    answer = s.export_xlsx("out.xlsx")
    kinds = [(c["as"], c.get("why", "")) for c in answer["charts"]]
    assert [k for k, _ in kinds] == ["picture", "picture", "picture", "picture", "excel"]
    assert "error bars" in kinds[0][1] and "logarithmic" in kinds[1][1] and "trend" in kinds[2][1] and "no Excel chart" in kinds[3][1]
    assert sum("is a picture in the Excel file" in n for n in answer["notes"]) == 4
    ws = book(tmp_path / "out.xlsx")["Charts"]
    assert len(ws._images) == 4 and len(ws._charts) == 1
    img = ws._images[0]
    pixels = img._data()
    assert pixels[:4] == b"\x89PNG"
    from PIL import Image
    import io
    pic = Image.open(io.BytesIO(pixels)).convert("RGB")
    assert pic.getpixel((2, 2)) == (255, 255, 255) and pic.size[0] >= 1400  # sharp and on white


def test_pictures_mode_and_none_mode(tmp_path):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4]})
    s.add_chart({"kind": "pie", "sheet": "sales", "x": 1, "y": [4]})
    pics = s.export_xlsx("pics.xlsx", charts="pictures")
    assert [c["as"] for c in pics["charts"]] == ["picture", "picture"] and not any("why" in c for c in pics["charts"])
    wb = book(tmp_path / "pics.xlsx")
    assert len(wb["Charts"]._images) == 2 and "Charts data" not in wb.sheetnames
    none = s.export_xlsx("none.xlsx", charts="none")
    assert none["charts"] == [] and "left out, as asked" in " ".join(none["notes"])
    assert book(tmp_path / "none.xlsx").sheetnames == ["sales", "Steps"]
    with pytest.raises(OpError, match="excel"):
        s.export_xlsx("bad.xlsx", charts="gif")


@pytest.mark.parametrize("bars", [3, pytest.param(7, marks=pytest.mark.full)])
def test_charts_do_not_overlap(tmp_path, bars):
    s = sales_session(tmp_path)
    for i in range(bars):
        s.add_chart({"kind": "bar" if i % 2 else "scatter", "sheet": "sales", "x": 1 if i % 2 else 4, "y": [4] if i % 2 else [5]})
    s.add_chart({"kind": "hist", "sheet": "sales", "x": 4})
    s.export_xlsx("out.xlsx")
    ws = book(tmp_path / "out.xlsx")["Charts"]
    boxes = []
    for ch in ws._charts:
        a = ch.anchor
        boxes.append((a._from.col, a._from.row, a._from.col + ch.width * 37.8 / 64, a._from.row + ch.height * 37.8 / 20))
    for im in ws._images:
        a = im.anchor
        boxes.append((a._from.col, a._from.row, a._from.col + im.width / 64, a._from.row + im.height / 20))
    assert len(boxes) == bars + 1 and ws._charts and ws._images
    for i, p in enumerate(boxes):
        for q in boxes[i + 1:]:
            assert p[2] <= q[0] or q[2] <= p[0] or p[3] <= q[1] or q[3] <= p[1], (p, q)


def test_check_runs_the_charts_but_writes_and_records_nothing(tmp_path):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "scale_y": "log"})
    rev = s.rev
    check = s.export_xlsx_check("out.xlsx")
    assert check["charts"][0]["as"] == "picture" and check["bytes"] is None and check["exists"] is False
    assert not (tmp_path / "out.xlsx").exists() and not s.state()["saves"] and s.rev == rev
    s.export_xlsx("out.xlsx")
    assert s.export_xlsx_check("out.xlsx")["exists"] is True


def test_a_chart_that_cannot_be_drawn_is_said(tmp_path, monkeypatch):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4]})
    real = s._exec

    def broken(ns, code, *a, **k):
        if "__fig__" in code:
            raise OpError("KeyError: 'price'")
        return real(ns, code, *a, **k)

    monkeypatch.setattr(s, "_exec", broken)
    answer = s.export_xlsx("out.xlsx")
    assert answer["charts"] == [] and "could not be drawn and is left out" in " ".join(answer["notes"])


# -- the Steps sheet and the recorded save

def test_steps_sheet_for_a_colleague(tmp_path):
    folder = tmp_path / "private" / "folder"
    folder.mkdir(parents=True)
    shutil.copy(SALES, folder / "sales.csv")
    work = tmp_path / "work"
    work.mkdir()
    s = Session(cwd=work, autosave=False)
    s.open(str(folder / "sales.csv"))
    s.add_code("top = sales[sales['price'] > 10]")
    s.add_code("by_region = top.groupby('region')['price'].sum().reset_index()")
    s.export_xlsx("out.xlsx", charts="none")
    wb = book(work / "out.xlsx")
    ws = wb["Steps"]
    cells = [[c.value for c in r] for r in ws.iter_rows()]
    flat = "\n".join(str(v) for r in cells for v in r if v is not None)
    assert "Made with BambooSheet" in flat and "private" not in flat and str(tmp_path) not in flat
    assert "sales.csv" in flat
    header = next(i for i, r in enumerate(cells) if r[:5] == ["Step", "What was done", "Rows before", "Rows after", "Code"])
    rows = cells[header + 1: header + 4]
    assert [r[0] for r in rows] == [1, 2, 3]
    assert rows[0][3] == 1200 and rows[0][2] is None  # loading: rows after
    assert rows[1][3] == len(s["top"]) and rows[2][3] == 4
    assert "read_csv" in rows[0][4] and "sales.csv" in rows[0][4] and "groupby" in rows[2][4]
    assert wb.sheetnames == ["sales", "top", "by_region", "Steps"]
    assert ws.freeze_panes is None
    # steps=False leaves the sheet out
    s.export_xlsx("nosteps.xlsx", charts="none", steps=False)
    assert "Steps" not in book(work / "nosteps.xlsx").sheetnames


def test_public_text_and_code():
    assert report.public_code('df = pd.read_csv("/home/me/secret/data.csv")') == 'df = pd.read_csv("data.csv")'
    assert report.public_code("df = pd.read_csv('C:\\\\Users\\\\me\\\\x.csv')") == "df = pd.read_csv('x.csv')"
    assert report.public_code('df["a"] = df["b"] / 2  # "/" is divide') == 'df["a"] = df["b"] / 2  # "/" is divide'
    assert report.public_code('x = "~/mine/file.parquet"') == 'x = "file.parquet"'
    assert report.public_code('rel = "data/x.csv"') == 'rel = "data/x.csv"'
    assert report.public_text("Load /home/me/data/data.csv and /tmp/x.csv") == "Load data.csv and x.csv"
    assert report.public_text("Load /home/Jane Doe/data/data.csv", roots=["/home/Jane Doe"]) == "Load data/data.csv"
    assert report.public_text("price / quantity") == "price / quantity"


def test_summary_sheet(tmp_path):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4]})
    s.export_xlsx("out.xlsx", summary=True)
    wb = book(tmp_path / "out.xlsx")
    assert wb.sheetnames == ["Summary", "sales", "Charts", "Charts data", "Steps"]
    flat = [c.value for r in wb["Summary"].iter_rows() for c in r if c.value is not None]
    assert "sales" in flat and 1200 in flat and "Excel chart" in flat


def test_the_save_is_recorded_as_plain_pandas(tmp_path):
    s = sales_session(tmp_path)
    s.add_code("small = sales.head(3)")
    s.set_format("sales", [4], {"kind": "number", "decimals": 1})
    state = s.export_xlsx("out.xlsx", charts="none")["state"]
    save = state["saves"][0]
    assert save["label"] == "Save sales, small to out.xlsx"
    assert 'with pd.ExcelWriter("out.xlsx") as writer:' in save["code"]
    assert save["code"].count(".to_excel(") == 2 and "looks" in save["code"]
    assert "openpyxl" not in save["code"] and "report" not in save["code"]
    script = s.script()
    assert "# %% [save] Save sales, small to out.xlsx" in script
    # the code, run elsewhere, writes the same data
    other = tmp_path / "again"
    other.mkdir()
    ns = {"pd": pd, "sales": s["sales"], "small": s["small"]}
    cwd = os.getcwd()
    os.chdir(other)
    try:
        exec(save["code"], ns)
    finally:
        os.chdir(cwd)
    for name in ("sales", "small"):
        a = pd.read_excel(other / "out.xlsx", sheet_name=name)
        b = pd.read_excel(tmp_path / "out.xlsx", sheet_name=name)
        pd.testing.assert_frame_equal(a, b, check_dtype=False)
    # undo takes the record away, like any save
    s.undo()
    assert not s.state()["saves"]


# -- writing safely

def test_exists_overwrite_and_errors(tmp_path):
    s = session(tmp_path, a=pd.DataFrame({"x": [1]}))
    s.export_xlsx("out.xlsx")
    with pytest.raises(Exists, match="out.xlsx already exists"):
        s.export_xlsx("out.xlsx")
    assert s.export_xlsx("out.xlsx", overwrite=True)["bytes"] > 0
    with pytest.raises(OpError, match="does not exist"):
        s.export_xlsx("nowhere/out.xlsx")
    (tmp_path / "folder.xlsx").mkdir()
    with pytest.raises(OpError, match="is a folder"):
        s.export_xlsx("folder.xlsx")
    with pytest.raises(OpError, match="end in .xlsx"):
        s.export_xlsx("out.csv")
    with pytest.raises(OpError, match='no sheet called "zzz"'):
        s.export_xlsx("o2.xlsx", sheets=["zzz"])
    with pytest.raises(OpError, match="at least one"):
        s.export_xlsx("o2.xlsx", sheets=[])
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".tmp" or p.name.startswith(".bamboosheet")) == []


def test_a_failed_write_leaves_the_old_file_and_no_litter(tmp_path, monkeypatch):
    s = session(tmp_path, a=pd.DataFrame({"x": [1, 2]}))
    s.export_xlsx("out.xlsx")
    before = (tmp_path / "out.xlsx").read_bytes()

    def boom(plan):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(report, "build_workbook", boom)
    with pytest.raises(OpError, match="Could not write the file: No space left"):
        s.export_xlsx("out.xlsx", overwrite=True)
    assert (tmp_path / "out.xlsx").read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["out.xlsx"]
    assert len(s.state()["saves"]) == 1  # the failed one was not recorded


def test_a_file_open_in_another_program_is_said_in_words(tmp_path, monkeypatch):
    s = session(tmp_path, a=pd.DataFrame({"x": [1]}))
    s.export_xlsx("out.xlsx")

    def locked(src, dst):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(OpError, match="out.xlsx is open in another program"):
        s.export_xlsx("out.xlsx", overwrite=True)
    assert [p.name for p in tmp_path.iterdir()] == ["out.xlsx"]


def test_empty_session_and_bad_arguments(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    with pytest.raises(OpError, match="nothing to export"):
        s.export_xlsx("out.xlsx")
    with pytest.raises(OpError, match="nothing to export"):
        s.export_xlsx_check("out.xlsx")
    s = session(tmp_path, a=pd.DataFrame({"x": [1]}))
    with pytest.raises(OpError, match="true or false"):
        s.export_xlsx("out.xlsx", steps="yes")
    with pytest.raises(OpError, match="list of sheet names"):
        s.export_xlsx("out.xlsx", sheets="a")
    with pytest.raises(OpError, match="Say where"):
        s.export_xlsx("")


def test_only_the_chosen_sheets_in_tab_order(tmp_path):
    s = session(tmp_path, a=pd.DataFrame({"x": [1]}), b=pd.DataFrame({"x": [2]}), c=pd.DataFrame({"x": [3]}))
    answer = s.export_xlsx("out.xlsx", sheets=["c", "a"], charts="none")
    assert [x["name"] for x in answer["sheets"]] == ["a", "c"]
    assert book(tmp_path / "out.xlsx").sheetnames == ["a", "c", "Steps"]


def test_http_routes(tmp_path):
    s = session(tmp_path, a=pd.DataFrame({"x": [1, 2]}))
    r = routes(s)
    check = r["export_xlsx_check"]({"path": "out.xlsx", "charts": "none"})
    assert check["sheets"][0]["rows"] == 2 and not (tmp_path / "out.xlsx").exists()
    done = r["export_xlsx"]({"path": "out.xlsx", "charts": "none", "steps": False})
    assert done["path"] == str(tmp_path / "out.xlsx") and done["state"]["saves"]
    with pytest.raises(OpError, match='"path"'):
        r["export_xlsx"]({})
    with pytest.raises(Exists):
        r["export_xlsx"]({"path": "out.xlsx"})


# -- size and speed

@pytest.mark.parametrize("n", [6_000, pytest.param(30_000, marks=pytest.mark.full)])
def test_a_big_sheet_is_written_in_write_only_mode_in_good_time(tmp_path, monkeypatch, n):
    monkeypatch.setattr(report, "CHUNK", n // 3 * 2)  # more than one block of rows, as a big sheet has
    rng = np.random.default_rng(0)
    df = pd.DataFrame({f"c{j}": rng.normal(size=n) if j % 2 else rng.integers(0, 1000, n) for j in range(20)})
    df["c0"] = pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 400, n), unit="D")
    df["c2"] = rng.choice(["alpha", "beta", "=gamma"], n)
    df.loc[::7, "c3"] = np.nan
    s = session(tmp_path, big=df)
    t = time.perf_counter()
    answer = s.export_xlsx("out.xlsx", charts="none")
    took = time.perf_counter() - t
    assert took < 20, took
    assert answer["sheets"][0]["rows"] == n
    ws = book(tmp_path / "out.xlsx", read_only=True)["big"]
    rows = list(ws.iter_rows(min_row=1, max_row=n + 1, values_only=True))
    assert len(rows) == n + 1 and rows[-1][1] == pytest.approx(df.iloc[-1, 1]) and rows[1][2] in ("alpha", "beta", "=gamma")
    assert rows[1][3] is None  # c3 NaN on row 0 (::7)
    assert isinstance(rows[1][0], datetime.datetime)


@pytest.mark.full
def test_libreoffice_opens_it_and_prints(tmp_path):
    soffice = shutil.which("soffice")
    if not soffice:
        pytest.skip("LibreOffice is not installed")
    s = sales_session(tmp_path)
    s.add_code("small = sales.head(8)")
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4]})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "scale_y": "log"})
    s.export_xlsx("out.xlsx", sheets=["small"])
    out = tmp_path / "pdf"
    out.mkdir()
    run = subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", str(out), str(tmp_path / "out.xlsx")],
                         capture_output=True, timeout=180, env={**os.environ, "HOME": str(tmp_path)})
    assert (out / "out.pdf").exists() and (out / "out.pdf").stat().st_size > 5_000, run.stderr


def test_percent_stacked_labels_and_gaps(tmp_path):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "group": 2, "stacked": "percent"})
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "labels": True})
    s.add_chart({"kind": "barh", "sheet": "sales", "x": 1, "y": [4], "group": 2, "stacked": True, "diverging": True})
    answer = s.export_xlsx("out.xlsx")
    assert [c["as"] for c in answer["charts"]] == ["excel", "excel", "picture"]
    ws = book(tmp_path / "out.xlsx")["Charts"]
    assert ws._charts[0].grouping == "percentStacked" and ws._charts[0].overlap == 100
    assert ws._charts[1].dataLabels.showVal and not ws._charts[1].dataLabels.showSerName
    assert ws._charts[1].gapWidth == 25


def test_chart_data_block_has_the_numbers_of_the_scatter(tmp_path):
    s = sales_session(tmp_path)
    s.add_chart({"kind": "scatter", "sheet": "sales", "x": 4, "y": [5]})
    s.export_xlsx("out.xlsx")
    data = book(tmp_path / "out.xlsx")["Charts data"]
    frame = s["sales"]
    xs = [data.cell(r, 1).value for r in range(5, 5 + len(frame))]
    ys = [data.cell(r, 2).value for r in range(5, 5 + len(frame))]
    assert [data.cell(4, j).value for j in (1, 2)] == ["price", "quantity"]
    ok = frame["price"].notna() & frame["quantity"].notna()
    assert sorted(x for x in xs if x is not None) == pytest.approx(sorted(frame["price"][ok]))
    assert sorted(y for y in ys if y is not None) == pytest.approx(sorted(frame["quantity"][ok]))


def test_a_lock_file_and_permissions(tmp_path):
    s = session(tmp_path, a=pd.DataFrame({"x": [1]}))
    s.export_xlsx("out.xlsx")
    (tmp_path / ".~lock.out.xlsx#").write_text("x")
    answer = s.export_xlsx_check("out.xlsx", overwrite=True)
    assert "seems to be open in Excel or LibreOffice" in " ".join(answer["notes"])
    os.chmod(tmp_path / "out.xlsx", 0o640)
    s.export_xlsx("out.xlsx", overwrite=True)
    assert (tmp_path / "out.xlsx").stat().st_mode & 0o777 == 0o640  # an overwritten file keeps its permissions
    s.export_xlsx("new.xlsx")
    mask = os.umask(0)
    os.umask(mask)
    assert (tmp_path / "new.xlsx").stat().st_mode & 0o777 == 0o666 & ~mask  # a new one follows the umask, not 0600


def test_a_highlight_that_has_no_excel_rule_is_said(tmp_path):
    s = session(tmp_path, a=pd.DataFrame({"d": pd.to_datetime(["2024-01-01"]), "t": ["x"]}))
    s.view_set("a", {"highlight": [{"col": "d", "rule": "gt", "a": "not a date", "color": 1}, {"col": "t", "rule": "contains", "a": 'q"uote', "color": 2}]})
    answer = s.export_xlsx_check("out.xlsx", charts="none")
    assert sum("could not be written as an Excel rule" in n for n in answer["notes"]) == 1
    s.export_xlsx("out.xlsx")
    ws = book(tmp_path / "out.xlsx")["a"]
    formulas = [r.formula for cf in ws.conditional_formatting for r in cf.rules]
    assert formulas == [['NOT(ISERROR(SEARCH("q""uote",B2)))']]


def test_decimals_without_a_chosen_format_line_up_and_small_numbers_are_not_shown_as_zero():
    fmt = lambda v: report._plain_format(np.array(v, dtype=float))  # noqa: E731
    assert fmt([204.4, 50.16]) == "0.00"
    assert fmt([6.07017543859649, 5.87]) == "0.00"
    assert fmt([1.0, 2.0]) is None
    assert fmt([1.125, 2.5]) == "0.000"
    assert fmt([0.000123456, 0.5]) is None
