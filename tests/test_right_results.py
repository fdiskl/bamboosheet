"""Wrong results and crashes found by comparing the engine with plain Python: each test failed before its fix."""

import io
import math
import time

import numpy as np
import pandas as pd
import pytest

from bamboosheet import formula, loaders, ops
from bamboosheet.codegen import OpError
from bamboosheet.session import Session


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def run(op, sheet, params, frames):
    """The op's code run on copies, the way the session does: (Generated, frames after)."""
    g = ops.build(op, sheet, params, {k: v.copy() for k, v in frames.items()})
    ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}}
    exec(g.code, ns)
    return g, {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame)}


def column(formula, df, name="r"):
    g, out = run("add_column", "t", dict(name=name, formula=formula), {"t": df})
    return g, out["t"][name].tolist()


def opened(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(p))
    return s, s[list(s.frames())[0]]


# ---- 1. one column with decimal commas

def test_one_column_with_decimal_commas_is_one_column(tmp_path):
    s, df = opened(tmp_path, "one.csv", "x\n1,5\n2,5\n3,25\n")
    assert list(df.columns) == ["x"] and df["x"].tolist() == [1.5, 2.5, 3.25]


@pytest.mark.full
def test_one_column_decimal_commas_on_the_from_disk_path(tmp_path, monkeypatch):
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    (tmp_path / "big.csv").write_text("x\n" + "".join(f"{i},{i % 10}\n" for i in range(5000)))
    s = Session(cwd=tmp_path, autosave=False)
    st = s.open(str(tmp_path / "big.csv"))
    df = s[st["sheets"][0]["name"]]
    assert list(df.columns) == ["x"] and df["x"].iloc[3] == 3.3
    assert loaders.disk_plan(tmp_path / "big.csv", None, {})["sep"] == ";"


def one_column(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    s = Session(cwd=tmp_path, autosave=False)
    out = s.open(str(p))
    df = s[out["sheets"][0]["name"]]
    return df, out.get("notice") or ""


def test_one_column_with_a_stray_comma_value_opens_as_text(tmp_path):
    df, notice = one_column(tmp_path, "w.csv", "c0\n007\ntrue\n1,200\nnull\n5\n")
    assert list(df.columns) == ["c0"] and df["c0"].tolist()[:3] == ["007", "true", "1,200"]
    assert "one column of text" in notice and "Open with settings" in notice


def test_one_column_of_names_with_commas_stays_one_column(tmp_path):
    df, _ = one_column(tmp_path, "n.csv", "name\nSmith, J\nDoe, A\nLee\n")
    assert df["name"].tolist() == ["Smith, J", "Doe, A", "Lee"]


def test_one_column_with_thousands_separators_is_numbers(tmp_path):
    df, notice = one_column(tmp_path, "t.csv", "x\n1,234,567\n12\n1,000.5\n")
    assert df["x"].tolist() == [1234567.0, 12.0, 1000.5] and "thousands" in notice and "could also" not in notice


def test_one_column_where_every_comma_has_three_digits_is_thousands_and_says_so(tmp_path):
    df, notice = one_column(tmp_path, "a.csv", "x\n1,234\n5,678\n")
    assert df["x"].tolist() == [1234, 5678]
    assert "thousands" in notice and "decimal commas" in notice and "Open with settings" in notice


def test_one_column_with_other_digit_counts_is_decimal_commas(tmp_path):
    df, _ = one_column(tmp_path, "d.csv", "x\n1,234\n2,5\n")
    assert df["x"].tolist() == [1.234, 2.5]


@pytest.mark.full
def test_a_stray_comma_value_far_down_a_big_one_column_file(tmp_path, monkeypatch):
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    (tmp_path / "big.csv").write_text("x\n" + "".join(f"w{i}\n" for i in range(3000)) + "a,b\n" + "".join(f"w{i}\n" for i in range(3000)))
    df, _ = one_column(tmp_path, "big.csv", (tmp_path / "big.csv").read_text())
    assert list(df.columns) == ["x"] and df["x"].iloc[0] == "w0"
    assert loaders.disk_plan(tmp_path / "big.csv", None, {})["sep"] != ","  # the line far down is a value, not a second column


def test_a_single_column_saved_in_european_form_opens_again(tmp_path):
    pd.DataFrame({"x": [1.5, 2.5, 3.5]}).to_csv(tmp_path / "eu.csv", sep=";", decimal=",", index=False)
    s, df = opened(tmp_path, "eu2.csv", (tmp_path / "eu.csv").read_text())
    assert df["x"].tolist() == [1.5, 2.5, 3.5]


def test_real_comma_files_stay_comma_files(tmp_path):
    _, df = opened(tmp_path, "a.csv", "a,b\n1,5\n2,5\n3,5\n")
    assert list(df.columns) == ["a", "b"]
    _, df = opened(tmp_path, "b.csv", "a,b\nx,5\ny,5\nz,5\n")
    assert list(df.columns) == ["a", "b"]
    _, df = opened(tmp_path, "c.csv", "Report\na,b\n1,5\n2,5\n3,5\n")  # a title line above a two-column table
    assert list(df.columns) == ["a", "b"]
    _, df = opened(tmp_path, "d.csv", "id,x,y\n1,5\n2,5,6\n3,5,7\n")  # ragged: no header with one field
    assert df.shape[1] >= 2


# ---- 2. whole numbers that would wrap around

def test_date_parts_are_64_bits_and_a_year_cubed_does_not_wrap():
    d = pd.DataFrame({"d": pd.to_datetime(["2020-01-31"])})
    g, got = column("=YEAR(d)^3", d)
    assert got == [2020**3] and '.astype("int64")' in g.code
    assert column("=YEAR(d)", d)[1] == [2020]
    out = run("add_column", "t", dict(name="r", formula="=MONTH(d)"), {"t": d})[1]["t"]["r"]
    assert out.dtype == np.int64


def test_small_whole_number_types_are_widened_only_when_they_need_it():
    u = pd.DataFrame({"u": pd.array([200, 100], dtype="uint8")})
    g, got = column("=u-250", u)
    assert got == [-50, -150] and 'astype("int64")' in g.code
    g, got = column("=u+1", u)  # fits: the code stays plain
    assert got == [201, 101] and "astype" not in g.code
    assert column("=-u", u)[1] == [-200, -100]
    i = pd.DataFrame({"i": pd.array([2**30, 5], dtype="int32")})
    assert column("=i*4", i)[1] == [2**32, 20]
    n = pd.DataFrame({"n": pd.array([200, None], dtype="UInt8")})
    assert column("=n*2", n)[1][0] == 400


def test_int64_results_that_overflow_are_worked_out_as_decimals_with_a_note():
    d = pd.DataFrame({"b": pd.array([2**62, 5], dtype="int64")})
    g, got = column("=b+b", d)
    assert got == [2.0**63, 10.0] and g.code == 't["r"] = t["b"].astype(float) + t["b"]' and "64 bits" in g.notice
    g, got = column("=b+1", d)  # fits: plain integers, no note
    assert got == [2**62 + 1, 6] and g.code == 't["r"] = t["b"] + 1' and not g.notice
    assert column("=3^b", pd.DataFrame({"b": [1, 50]}))[1][1] == pytest.approx(3.0**50)
    assert column("=b*b", pd.DataFrame({"b": [3, 4]}))[1] == [9, 16]


def test_totals_and_running_totals_that_overflow_are_decimals():
    d = pd.DataFrame({"b": [2**62, 2**62, 5]})
    g, got = column("=SUM(b)", d)
    assert got[0] == pytest.approx(2.0**63) and g.notice and "astype(float)" in g.code
    g, got = column("=CUMSUM(b)", d)
    assert got[1] == pytest.approx(2.0**63) and g.notice
    u = pd.DataFrame({"u": pd.array([200, 100], dtype="uint8")})
    assert column("=CUMSUM(u)", u)[1] == [200, 300]
    assert column("=CUMSUM(b)", pd.DataFrame({"b": [1, 2]}))[0].code == 't["r"] = t["b"].cumsum()'


def test_the_years_of_a_date_column_are_read_back_as_a_formula():
    from bamboosheet import formula

    d = pd.DataFrame({"d": pd.to_datetime(["2020-01-31"])})
    g, _ = column("=YEAR(d)", d)
    assert formula.from_code(g.code, d, "t") == "=YEAR(d)"


# ---- 3. a pivot keeps groups whose values are all blank

@pytest.mark.parametrize("fn", ["mean", "sum"] + [pytest.param(f, marks=pytest.mark.full) for f in ("median", "min", "max", "count")])
def test_pivot_keeps_rows_and_columns_whose_values_are_blank(fn):
    t = pd.DataFrame({"r": ["a", "b", "c"], "c": ["x", "x", None], "v": [1.0, None, None]})
    for totals in (False, True):
        _, out = run("pivot", "t", dict(rows=[0], columns=[1], value=2, fn=fn, totals=totals), {"t": t})
        pv = out["r_by_c"]
        assert list(pv["r"])[:3] == ["a", "b", "c"] and "(blank)" in pv.columns and "x" in pv.columns


def test_pivot_with_several_keys_has_no_combinations_the_data_never_has():
    t = pd.DataFrame({"r1": ["a", "a", "b"], "r2": ["x", "y", "x"], "c": ["p", "q", "p"], "v": [1.0, None, 3.0]})
    for totals in (False, True):
        _, out = run("pivot", "t", dict(rows=[0, 1], columns=[2], value=3, fn="mean", totals=totals), {"t": t})
        pv = out["r1_r2_by_c"]
        assert [tuple(r) for r in pv[["r1", "r2"]].itertuples(index=False)][:3] == [("a", "x"), ("a", "y"), ("b", "x")]
        assert len(pv) == 3 + totals  # no (b, y)
    c2 = t.assign(c2=["u", "u", "v"])
    _, out = run("pivot", "t", dict(rows=[0], columns=[2, 4], value=3, fn="mean", totals=True), {"t": c2})
    assert "q v" not in out["r1_by_c_c2"].columns and "p v" in out["r1_by_c_c2"].columns


def test_pivot_totals_do_not_change_the_cells_and_shares_are_the_same():
    t = pd.DataFrame({"r": ["a", "b", "b"], "c": ["x", "x", "y"], "v": [1.0, None, 3.0]})
    for fn in ("sum", "mean"):
        plain = run("pivot", "t", dict(rows=[0], columns=[1], value=2, fn=fn), {"t": t})[1]["r_by_c"]
        total = run("pivot", "t", dict(rows=[0], columns=[1], value=2, fn=fn, totals=True), {"t": t})[1]["r_by_c"]
        pd.testing.assert_frame_equal(plain, total.iloc[: len(plain)][["r", "x", "y"]], check_dtype=False)
        a = run("pivot", "t", dict(rows=[0], columns=[1], value=2, fn=fn, show_as="percent_total"), {"t": t})[1]["r_by_c"]
        b = run("pivot", "t", dict(rows=[0], columns=[1], value=2, fn=fn, show_as="percent_total", totals=True), {"t": t})[1]["r_by_c"]
        pd.testing.assert_frame_equal(a, b.iloc[: len(a)][["r", "x", "y"]], check_dtype=False)


# ---- 4. encode rare levels

def test_rare_levels_leave_blanks_alone_in_nullable_and_category_columns():
    d = pd.DataFrame({"k": pd.array([None, 2, 2, 3], dtype="Int64"), "c": pd.Series(["a", "b", "a", None], dtype="category")})
    _, out = run("encode", "t", dict(cols=[0, 1], how="rare", min_count=2), {"t": d})
    got = out["t"]
    assert got["k_rare"].isna().tolist() == [True, False, False, False] and got["k_rare"].tolist()[1:] == [2, 2, "Other"]
    assert got["c_rare"].tolist()[:3] == ["a", "Other", "a"] and pd.isna(got["c_rare"].iloc[3])


# ---- 5. text that starts with = is saved as text

def test_xlsx_keeps_text_that_starts_with_equals_as_text(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    pd.DataFrame({"t": ["=1+1", "ok", "=HYPERLINK(\"x\")"], "n": [1, 2, 3]}).to_parquet(tmp_path / "a.parquet", index=False)
    s.open(str(tmp_path / "a.parquet"))
    name = list(s.frames())[0]
    s.save_data(name, str(tmp_path / "o.xlsx"))
    import openpyxl

    cells = [c for row in openpyxl.load_workbook(tmp_path / "o.xlsx").active.iter_rows(min_row=2) for c in row]
    assert not any(c.data_type == "f" for c in cells)
    assert pd.read_excel(tmp_path / "o.xlsx")["t"].tolist() == ["=1+1", "ok", '=HYPERLINK("x")']
    assert "ExcelWriter" in s.script() and 'cell.data_type = "s"' in s.script()
    plain = pd.DataFrame({"t": ["a"], "n": [1]})
    from bamboosheet.loaders import save_code

    assert save_code("a", plain, tmp_path / "x.xlsx") == 'a.to_excel("' + str(tmp_path / "x.xlsx") + '", index=False)'


# ---- 6. blank keys match nothing in a join

L = pd.DataFrame({"k": ["a", None, None, "c"], "x": [1, 2, 3, 4]})
R = pd.DataFrame({"k": ["a", None, "d"], "y": [10, 20, 30]})


@pytest.mark.parametrize("how", ["inner", "left", "right", "outer"])
def test_join_does_not_match_blank_keys(how):
    g, out = run("join", "L", dict(other="R", left_on=[0], right_on=[0], how=how), {"L": L, "R": R})
    got = out["L_R"]
    both = got[got["x"].notna() & got["y"].notna()]
    assert both["k"].tolist() == ["a"], got
    blank = got[got["k"].isna()]
    assert not (blank["x"].notna() & blank["y"].notna()).any()
    assert "blank key" in g.notice
    rows = {"inner": 1, "left": 4, "right": 3, "outer": 6}[how]
    assert len(got) == rows
    checked = run("join", "L", dict(other="R", left_on=[0], right_on=[0], how=how, validate="many_to_one"), {"L": L, "R": R})[1]["L_R"]
    assert len(checked) == rows  # blank keys on both sides are not "repeated keys" for the match check


def test_join_leaves_the_code_alone_when_only_one_side_has_blank_keys():
    g, _ = run("join", "L", dict(other="R", left_on=[0], right_on=[0], how="left"), {"L": L, "R": R.dropna()})
    assert g.code == 'L_R = L.merge(R, on="k", how="left")' and not g.notice


def test_join_check_counts_what_a_join_does():
    s = Session(autosave=False)
    s._ns["L"], s._ns["R"] = L, R
    got = s.join_check("L", dict(other="R", left_on=[0], right_on=[0]))
    assert (got["matched"], got["left_only"], got["right_only"]) == (1, 3, 2)
    _, out = run("join", "L", dict(other="R", left_on=[0], right_on=[0], how="outer", indicator=True), {"L": L, "R": R})
    assert out["L_R"]["_merge"].value_counts().to_dict() == {"left_only": 3, "right_only": 2, "both": 1}


# ---- 7. saving says what a file cannot keep

def test_json_and_xlsx_say_what_they_lose_and_read_booleans_back(tmp_path):
    d = pd.DataFrame({"b": pd.array([True, None, False], dtype="boolean"), "f": [1.0, np.inf, 2.0], "i": pd.array([2**60 + 1, 5, 6], dtype="Int64")})
    d.to_parquet(tmp_path / "a.parquet", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "a.parquet"))
    name = list(s.frames())[0]
    assert "infinite" in s.save_data(name, str(tmp_path / "o.json"))["notice"]
    assert '"i" has more than 15 digits' in s.save_data(name, str(tmp_path / "o.xlsx"))["notice"]
    assert s.save_data(name, str(tmp_path / "o.parquet"))["notice"] is None
    for ext in ("json", "xlsx"):
        s2 = Session(cwd=tmp_path, autosave=False)
        s2.open(str(tmp_path / f"o.{ext}"))
        got = s2[list(s2.frames())[0]]["b"]
        assert got.isna().tolist() == [False, True, False]
        assert got.dropna().tolist() == [True, False] and str(got.dtype) == "boolean"


# ---- 8. -0

def test_text_of_a_rounded_negative_number_has_no_minus_zero():
    d = pd.DataFrame({"a": [-0.4, 2.0, 1.5]})
    assert column('=ROUND(a, 0) & ""', d)[1] == ["0", "2", "2"]
    assert column('="x" & ROUND(-0.4, 0)', d)[1][0] == "x0"
    assert column('=TEXT(a * 0, "0%")', d)[1] == ["0%", "0%", "0%"]


# ---- 9. crashes

def test_negative_and_variable_powers_of_whole_numbers():
    assert column("=b^-1", pd.DataFrame({"b": [1, 2]}))[1] == [1.0, 0.5]
    assert column("=2^b", pd.DataFrame({"b": [-1, 2]}))[1] == [0.5, 4.0]
    assert column("=b^2", pd.DataFrame({"b": [-3, 2]}))[1] == [9, 4]


def test_countif_with_a_number_criterion_on_text_counts_nothing():
    d = pd.DataFrame({"s": ["x", "y", None], "v": [1, 2, 3]})
    assert column('=COUNTIF(s, ">1")', d)[1] == [0, 0, 0]
    assert column('=SUMIF(s, "<=5", v)', d)[1] == [0, 0, 0]


def test_split_rows_on_awkward_columns():
    cat = pd.DataFrame({"g": pd.Series(["a", "b", "a", "c"], dtype="category")})
    out = run("split_rows", "t", dict(method="group", col=0, parts={"a": 0.5, "b": 0.5}), {"t": cat})[1]["t"]
    assert out["split"].notna().all() and out.groupby("g", observed=True)["split"].nunique().max() == 1
    ints = pd.DataFrame({"t": pd.array([3, None, 1, 2], dtype="Int64")})
    out = run("split_rows", "t", dict(method="time", col=0, parts={"a": 0.5, "b": 0.5}), {"t": ints})[1]["t"]
    assert out["split"].tolist()[0] == "b" and pd.isna(out["split"].iloc[1]) and out["split"].tolist()[2:] == ["a", "a"]
    ids = pd.DataFrame({"k": pd.array([None, 2, 2, 3, None, 3], dtype="Int64")})
    got = run("split_rows", "t", dict(method="group", col=0, parts={"a": 0.5, "b": 0.5}), {"t": ids})[1]["t"]
    assert got["split"].isna().tolist() == [True, False, False, False, True, False]
    blank = pd.DataFrame({"g": pd.Series([None, None], dtype="str")})
    g, out = run("split_rows", "t", dict(method="stratified", col=0, parts={"a": 0.5, "b": 0.5}), {"t": blank})
    assert sorted(out["t"]["split"]) == ["a", "b"] and "blank in every row" in g.notice
    mixed = pd.DataFrame({"m": pd.Series([1, "a", 1, "a"], dtype=object)})
    assert len(run("split_rows", "t", dict(method="stratified", col=0, parts={"a": 0.5, "b": 0.5}), {"t": mixed})[1]["t"]) == 4


@pytest.mark.parametrize("col", ["g", "gn", "dt"])
def test_sample_rows_by_a_column_with_blanks(col):
    d = pd.DataFrame({"g": ["a", None, "a", None], "gn": [1.0, None, 1.0, None], "dt": pd.to_datetime(["2020-01-01", None, "2020-01-01", None])})
    i = list(d.columns).index(col)
    for extra in ({}, {"shuffle": True}):
        _, out = run("sample_rows", "t", dict(n=1, by=[i], **extra), {"t": d})
        got = out["t"]
        assert len(got) == 2 and got[col].isna().sum() == 1


def test_use_row_as_header_on_the_last_row():
    for dtype in ("datetime", "category"):
        d = pd.DataFrame({"a": ["x"], "b": pd.to_datetime([None]) if dtype == "datetime" else pd.Series([None], dtype="category")})
        out = run("use_row_as_header", "t", dict(row=0), {"t": d})[1]["t"]
        assert list(out.columns) == ["x"] and len(out) == 0


def test_running_and_clip_by_a_key_with_blanks_in_a_nullable_column():
    d = pd.DataFrame({"g": pd.array([1, None, 1], dtype="Int64"), "v": [1.0, 2, 3]})
    _, out = run("running", "t", dict(col=1, how="sum", window=2, by=[0]), {"t": d})
    assert out["t"].iloc[:, 2].tolist()[2] == 4.0 and out["t"].iloc[:, 2].isna().tolist()[:2] == [True, True]
    e = pd.DataFrame({"g": pd.array(["a", "a", "b", None], dtype="string"), "d": pd.array([1, 2, None, 4], dtype="Int64")})
    _, out = run("transform", "t", dict(cols=[1], how="clip", by=[0], into="same"), {"t": e})
    assert out["t"]["d"].iloc[3] == 4 and pd.isna(out["t"]["d"].iloc[2])


def test_compare_with_a_nullable_true_false_key():
    a = pd.DataFrame({"k": pd.array([True, None, False], dtype="boolean"), "v": [1, 2, 3]})
    _, out = run("compare", "A", dict(other="B", keys=["k"]), {"A": a, "B": a.assign(v=[1, 5, 3])})
    got = out["A_vs_B"]
    assert got["change"].tolist() == ["changed"] and got["old"].tolist() == [2] and got["new"].tolist() == [5]


def test_an_area_chart_with_numbers_above_and_below_zero_is_drawn_unstacked():
    import matplotlib

    matplotlib.use("Agg")
    from bamboosheet import charts

    d = pd.DataFrame({"x": [1, 2, 3], "y": [1.0, -2.0, 3.0]})
    g = charts.build({"kind": "area", "sheet": "t", "x": 0, "y": [1]}, {"t": d})
    assert "stacked=False" in g.code and "above and below 0" in g.drawn
    import matplotlib.pyplot as plt

    exec(g.code, {"pd": pd, "np": np, "plt": plt, "t": d})
    plt.close("all")  # a figure left open would be taken for the picture of a later test


def test_a_script_that_fills_down_a_category_from_parquet_runs(tmp_path, monkeypatch):
    pd.DataFrame({"c": pd.Series(["a", "b", "a", "c"], dtype="category"), "n": range(4)}).to_parquet(tmp_path / "a.parquet", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "a.parquet"))
    name = list(s.frames())[0]
    s.add_op("fill_down", name, dict(row0=0, row1=2, col0=0, col1=0))
    monkeypatch.chdir(tmp_path)
    ns = {"__name__": "__main__"}
    exec(compile(s.script(), "script", "exec"), ns)
    assert ns[name]["c"].tolist() == ["a", "a", "a", "c"]


# ---- 10. constants

def test_constant_division_by_zero_says_blank_not_inf():
    g, got = column("=1/0", pd.DataFrame({"x": [1, 2]}))
    assert got[0] != got[0] and "inf" not in g.notice and "blank" in g.notice
    assert "inf" in column("=x/0", pd.DataFrame({"x": [1, 2]}))[0].notice


def test_times_of_now():
    d = pd.DataFrame({"x": [1]})
    assert abs(column("=NOW()-NOW()", d)[1][0]) < 1e-3
    got = column("=NOW()-TODAY()", d)[1][0]
    assert 0 <= got < 1 and got != int(got)


def test_sample_rows_by_a_column_of_different_kinds():
    d = pd.DataFrame({"m": pd.Series([pd.Timestamp("2020-01-01"), np.int64(3), pd.Timestamp("2020-01-01"), np.int64(3)], dtype=object), "v": range(4)})
    for extra in ({}, {"shuffle": True}):
        assert len(run("sample_rows", "t", dict(n=1, by=[0], **extra), {"t": d})[1]["t"]) == 2


# ---- what a saved file gives back

def saved_and_opened(tmp_path, df, name, options=None):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"t": df})
    out = s.save_data("t", str(tmp_path / name), options=options)
    s2 = Session(cwd=tmp_path, autosave=False)
    opened_ = s2.open(str(tmp_path / name))
    return s2[opened_["sheets"][0]["name"]], out.get("notice") or ""


def test_csv_whole_numbers_above_2_53_with_blanks_and_negatives_keep_their_digits(tmp_path):
    back, _ = saved_and_opened(tmp_path, pd.DataFrame({"x": pd.array([9007199254740993, None, -7], dtype="Int64")}), "a.csv")
    assert back["x"].tolist()[0] == 9007199254740993 and back["x"].isna().tolist() == [False, True, False]


def test_a_19_digit_whole_number_that_fits_int64_is_a_number(tmp_path):
    back, _ = saved_and_opened(tmp_path, pd.DataFrame({"x": [4611686018427387905, 1]}), "b.csv")
    assert back["x"].dtype == "int64" and back["x"].iloc[0] == 4611686018427387905


def test_european_csv_with_infinity_and_exponents_is_numbers(tmp_path):
    df = pd.DataFrame({"x": [0.5, float("inf"), 1e21, None]})
    back, _ = saved_and_opened(tmp_path, df, "c.csv", {"sep": ";", "decimal": ",", "encoding": "utf-8-sig"})
    assert back["x"].tolist()[:3] == [0.5, float("inf"), 1e21]


def test_a_text_column_with_a_leading_zero_among_decimals_stays_text(tmp_path):
    back, _ = saved_and_opened(tmp_path, pd.DataFrame({"x": ["007", "007", "1.50"]}), "d.csv")
    assert back["x"].tolist() == ["007", "007", "1.50"]


def test_texts_written_unlike_numbers_stay_texts_in_json_and_xlsx(tmp_path):
    df = pd.DataFrame({"x": ["+1", "1e5", "0.10"]})
    for name in ("e.json", "e.xlsx"):
        back, _ = saved_and_opened(tmp_path, df, name)
        assert back["x"].tolist() == ["+1", "1e5", "0.10"], name


def test_durations_in_json_and_excel_are_said_to_become_numbers(tmp_path):
    df = pd.DataFrame({"d": pd.to_timedelta([1, 2], unit="h")})
    for name, unit in (("f.json", "milliseconds"), ("f.xlsx", "days")):
        _, notice = saved_and_opened(tmp_path, df, name)
        assert "durations" in notice and unit in notice, name


def test_json_whole_numbers_with_blanks_above_2_53_say_what_is_lost(tmp_path):
    _, notice = saved_and_opened(tmp_path, pd.DataFrame({"x": pd.array([2**62 + 1, None], dtype="Int64")}), "g.json")
    assert "lose the last digits" in notice


def test_excel_save_says_which_long_numbers_lose_digits(tmp_path):
    df = pd.DataFrame({"account": [4611686018427387905, 1234567890123456], "round": [10**18, 999_999_999_999_999]})
    _, notice = saved_and_opened(tmp_path, df, "h.xlsx")
    assert '2 numbers in "account" have more than 15 digits' in notice and '"round"' not in notice
    for name in ("h.csv", "h.parquet", "h.json"):
        assert not saved_and_opened(tmp_path, df, name)[1], name


@pytest.mark.full
def test_long_numbers_in_other_kinds_of_columns_are_said(tmp_path):
    df = pd.DataFrame({"mixed": np.array([2**62 + 1, "x"], dtype=object), "low": [-(2**63), 0], "cat": pd.Categorical([2**53 + 1, 1])},
                      index=pd.Index([2**60 + 1, 2], name="id"))
    notice = loaders.save_notice(df, ".xlsx")
    for name in ("id", "mixed", "low", "cat"):
        assert f'1 number in "{name}"' in notice, name
    assert loaders.save_notice(pd.DataFrame({"x": pd.array([2**62, None], dtype="Int64")}), ".json") is None  # a float holds 2**62 exactly


def test_replace_source_with_a_dropped_date_column_gives_a_script_that_runs(tmp_path):
    pd.DataFrame({"id": [1, 2], "when": ["2021-01-05", "2021-02-06"]}).to_csv(tmp_path / "a.csv", index=False)
    pd.DataFrame({"id": [1, 2]}).to_csv(tmp_path / "b.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "a.csv"))
    s.replace_source(s.state()["steps"][0]["id"], str(tmp_path / "b.csv"))
    ns: dict = {}
    import os
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        exec(s.script(), ns)
    finally:
        os.chdir(cwd)
    assert [list(v.columns) for v in ns.values() if isinstance(v, pd.DataFrame)] == [["id"]]


def test_a_line_chart_says_which_groups_have_no_number_to_draw():
    from bamboosheet import charts
    df = pd.DataFrame({"d": pd.to_datetime(["2020-01-01", "2020-01-02", "2020-01-02"]), "n": [1.0, None, None]})
    for kind in ("line", "bar"):
        g = charts.build({"sheet": "t", "kind": kind, "x": 0, "y": [1], "agg": "sum"}, {"t": df})
        assert "1 group with only blank values has no number, so nothing is drawn for it: 2020-01-02" in g.drawn


def test_sum_across_columns_does_not_wrap_around():
    df = pd.DataFrame({"a": [2**62, 1], "b": [2**62, 1], "c": [2**62, 5]})
    g, got = column("=SUM(a, b, c)", df)
    assert got[0] > 0 and math.isclose(got[0], 3 * 2**62) and got[1] == 7
    assert "astype(float)" in g.code and "64 bits" in (g.notice or "")
    g, got = column("=SUM(a, 1)", df)
    assert got == [2**62 + 1, 2] and "astype" not in g.code and not g.notice


def test_a_semicolon_file_with_decimal_commas_is_not_read_with_the_comma(tmp_path):
    text = "a;b\n0,5;\n-2,25;2021-03-13 20:30:00-05:00\n0,3;2021-11-07 07:00:00-05:00\n1,5;x\n1000000,5;y\n"
    _, df = opened(tmp_path, "s.csv", text)
    assert list(df.columns) == ["a", "b"] and df["a"].tolist()[:2] == [0.5, -2.25]


@pytest.mark.parametrize("dtype", ["uint8", "UInt8", "int8", "Int8", "uint64"])
@pytest.mark.parametrize("formula, wanted", [  # what the formula gives for 5, 10 and a blank (a blank has no value in a column of plain whole numbers)
    ("=MOD(n, 300)", [5, 10, None]), ("=MOD(n, -3)", [-1, -2, None]),
    ("=IF(n > 5, n, -3)", [-3, 10, -3]), ("=IF(n > 5, 300, n)", [5, 300, None]),
    ("=MAX(n, 300)", [300, 300, None]), ("=MIN(n, -3)", [-3, -3, None]),
    ("=IFERROR(n, 300)", [5, 10, 300]), ("=IFBLANK(n, -3)", [5, 10, -3]), ("=IFNA(n, 300)", [5, 10, 300]),
])
def test_a_number_that_does_not_fit_a_small_column_type_gives_the_true_result(formula, wanted, dtype):
    """A whole number in the formula (300 beside 8 bits, -3 beside unsigned) raised OverflowError in numpy 2 for IF, MOD, MAX, MIN and the fills."""
    nullable = dtype[0] == "U" and dtype != "uint8" or dtype == "Int8"
    n = 3 if nullable else 2
    got = column(formula, pd.DataFrame({"n": pd.array([5, 10, None][:n], dtype=dtype)}))[1]
    assert [None if pd.isna(g) else g for g in got] == wanted[:n]


def test_a_negative_number_written_as_code_keeps_its_sign_in_a_power():
    df = pd.DataFrame({"p": [-4, 2]})
    for text, want in (("=(-3)%^2", [0.0009] * 2), ("=(-4)^p", [0.00390625, 16.0])):
        out = eval(formula.translate(text, df, "t"), {"pd": pd, "np": np, "t": df})
        assert (out.tolist() if np.ndim(out) else [out] * 2) == pytest.approx(want), text


@pytest.mark.parametrize("dtype", ["int8", "uint8", "UInt8", "uint64"])
def test_single_values_from_a_small_column_do_not_wrap(dtype):
    df = pd.DataFrame({"n": pd.array([100], dtype=dtype), "g": ["a"]})
    for text, want in (("=SUM(n) + n", 200), ("=MAX(n) + 300", 400), ("=MAX(n) * 256", 25600), ("=LARGE(n, 1) + 300", 400),
                       ("=INDEX(n, 1) + 300", 400), ("=-MAX(n)", -100), ("=SUM(n) - 300", -200), ('=MAXIFS(n, g, "a") + 300', 400), ('=SUMIFS(n, g, g) * n', 10000)):
        out = eval(formula.translate(text, df, "t"), {"pd": pd, "np": np, "t": df})
        assert (out.tolist() if np.ndim(out) else [out]) == [want], text


# ---- names that Python writes in another form, blank single values, group totals that wrap

def test_a_name_Python_rewrites_is_the_same_name_the_second_time():
    s = Session(cwd=None, autosave=False)
    for _ in range(2):
        s.add_op("new_sheet", None, {"name": "µm"})
    frames = s.frames()
    assert len(frames) == 2 and "μm" in frames and "μm_2" in frames  # the first sheet is not replaced without a word
    from bamboosheet.codegen import ident, unique_name
    assert ident("µm") == "μm" and ident("ｐｄ") == "pd_" and ident("½ m") == ident("1⁄2 m") and unique_name("µm", ["μm"]) == "μm_2"


def test_a_single_cell_name_is_written_the_way_Python_remembers_it():
    df = pd.DataFrame({"a": [1, 2]})
    g, out = run("set_value", "t", dict(name="µm", formula="=SUM(a)"), {"t": df})
    assert g.code.startswith("μm = ")


def test_the_largest_of_a_blank_column_stays_blank_next_to_a_big_number():
    n = pd.DataFrame({"n": pd.array([None, None], dtype="UInt8")})
    for f in ("=MAX(n) + 300", "=MIN(n) + 300", "=LARGE(n, 1) + 300", "=SMALL(n, 1) + 300", "=INDEX(n, 1) + 300"):
        assert all(pd.isna(v) for v in column(f, n)[1]), f
    assert column("=MAX(n) + 300", pd.DataFrame({"n": pd.array([5, None], dtype="UInt8")}))[1] == [305, 305]


def test_group_totals_that_do_not_fit_64_bits_are_decimals_with_a_note():
    big = 2**63 + 2**62
    u = pd.DataFrame({"u": pd.array([big, big, 5], dtype="uint64"), "g": ["a", "a", "b"]})
    g, got = column("=SUMIFS(u, g, g)", u)
    assert got == [pytest.approx(2.0 * big), pytest.approx(2.0 * big), 5.0] and g.notice
    i = pd.DataFrame({"b": [2**62, 2**62, 5, 7], "g": ["a", "a", "b", "b"]})
    g, got = column("=SUMIFS(b, g, g)", i)
    assert got == [pytest.approx(2.0**63), pytest.approx(2.0**63), 12.0, 12.0] and g.notice
    small = pd.DataFrame({"b": [2, 3, 5, 7], "g": ["a", "a", "b", "b"]})
    g, got = column("=SUMIFS(b, g, g)", small)  # fits: plain integers, no note
    assert got == [5, 5, 12, 12] and not g.notice


@pytest.mark.parametrize("mode", [-1, 1])
def test_closest_text_match_with_a_blank_key(mode):
    ref = pd.DataFrame({"k": ["a", "c", "e"], "price": [1.0, 2.0, 3.0]})
    t = pd.DataFrame({"k": ["b", None, "d"]})
    _, out = run("add_column", "t", dict(name="r", formula=f"XLOOKUP(k, ref[k], ref[price], 0, {mode})"), {"t": t, "ref": ref})
    want = [1.0, 0.0, 2.0] if mode < 0 else [2.0, 0.0, 3.0]
    assert out["t"]["r"].tolist() == want
    _, out = run("lookup", "t", dict(other="ref", key=0, other_key=0, cols=[1], match="next_smaller" if mode < 0 else "next_larger"), {"t": t, "ref": ref})
    got = out["t"].iloc[:, 1].tolist()
    assert math.isnan(got[1]) and [got[0], got[2]] == want[::2]


# ---- opening a CSV keeps the digits of codes and long numbers

@pytest.mark.parametrize("text, want", [
    ("c\n007\n-3\n", ["007", "-3"]),  # a minus sign (-1 for unknown) does not switch the zero check off
    ("c\n-007\n007\n", [-7, 7]),  # zeros that pad negative numbers too are only padding
    ("c\n1.5\n12345678901234567\n", ["1.5", "12345678901234567"]),  # a float would round the long number
    ("c\n+35840123456\n-1\n", [35840123456, -1]),  # a plus is a sign when a minus is there
    ("c,d\n-3,1\n,2\n9223372036854775808,3\n", ["-3", None, "9223372036854775808"]),  # blank is missing, not ''
    ("c,d\n-3,1\n,2\n9007199254740993,3\n", [-3, None, 9007199254740993]),  # whole numbers with blanks stay numbers
    ("c\n-3\n1.5\n12\n", [-3.0, 1.5, 12.0]),
])
def test_codes_with_minus_signs_and_long_numbers(tmp_path, text, want):
    _, df = opened(tmp_path, "c.csv", text)
    got = df["c"].tolist()
    assert [None if pd.isna(v) else v for v in got] == want


# ---- a pie of a mean, median, min or max has no slice for a group of blanks

@pytest.mark.parametrize("agg", ["sum", "mean", "median", "min", "max"])
@pytest.mark.parametrize("extra", [{}, {"top": 1}, {"sort": "value_desc"}, {"top": 2, "sort": "value_asc"}, {"order": ["a", "b"]}])
def test_a_pie_group_of_blanks_is_no_slice(agg, extra):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from bamboosheet import charts
    t = pd.DataFrame({"k": ["b", "a", "c"], "v": [None, 1.0, 2.0]})
    g = charts.build({"sheet": "t", "kind": "pie", "x": 0, "y": [1], "agg": agg, **extra}, {"t": t})
    exec(compile(g.code, "<chart>", "exec"), {"t": t, "pd": pd, "np": np, "plt": plt})
    plt.close("all")


# ---- typing into cells: whole numbers are not rounded, small ints take a pasted block, a bare number is not a duration

def _typed(df, rows):
    return run("set_cells", "t", {"row": 1, "col": 0, "values": [[x] for x in rows]}, {"t": df})[1]["t"]["a"]


@pytest.mark.parametrize("dtype, vals", [("int64", [2**53 + 1, 0, -(2**63)]), ("Int64", [2**53 + 1, 0, 3]), ("uint64", [2**64 - 1, 0, 3])])
def test_typing_a_decimal_does_not_round_a_big_whole_number(dtype, vals):
    got = _typed(pd.DataFrame({"a": pd.Series(vals, dtype=dtype)}), ["1.5"])
    assert got.tolist() == [vals[0], 1.5, vals[2]]


def test_unsigned_columns_take_blank_and_negative_numbers():
    t = pd.DataFrame({"a": pd.Series([2**64 - 1, 0, 3], dtype="uint64")})
    blank = _typed(t, [""])
    assert str(blank.dtype) == "UInt64" and blank[0] == 2**64 - 1 and pd.isna(blank[1])
    assert _typed(t, ["-3"]).tolist() == [2**64 - 1, -3, 3]


@pytest.mark.parametrize("dtype", ["int8", "uint8", "int16", "Int8", "float32"])
def test_two_cells_into_a_small_number_column(dtype):
    t = pd.DataFrame({"a": pd.Series([1, 2, 3, 4], dtype=dtype)})
    got = run("set_cells", "t", {"row": 0, "col": 0, "values": [["5"], ["5"]]}, {"t": t})[1]["t"]["a"]
    assert got.tolist() == [5, 5, 3, 4] and got.dtype == t["a"].dtype


def test_a_bare_number_is_not_a_duration_and_a_finer_one_does_not_crash():
    t = pd.DataFrame({"a": pd.to_timedelta([1, 2, 3], unit="s").astype("timedelta64[us]")})
    assert _typed(t, ["5"]).tolist()[1] == 5
    t = pd.DataFrame({"a": pd.to_timedelta([1, 2, 3], unit="s").astype("timedelta64[s]")})
    assert _typed(t, ["0:00:00.0005"]).tolist()[1] == pd.Timedelta(microseconds=500)


# ---- an Excel column of numbers and a text code keeps the code

@pytest.mark.parametrize("cells, code", [([0, "007"], "007"), ([-3, "007"], "007"), ([None, 0, "007"], "007"), ([5, "+358401234567", 6], "+358401234567")])
def test_excel_text_code_beside_numbers(tmp_path, cells, code):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.append(["h"])
    for v in cells:
        wb.active.append([v])
    wb.save(tmp_path / "c.xlsx")
    g = loaders.open_code(str(tmp_path / "c.xlsx"), {})
    ns = {"pd": pd, "np": np}
    exec("\n".join(x.code for x in g), ns)
    got = ns["c"]["h"].tolist()
    assert code in got and [v for v in got if not isinstance(v, str) and not pd.isna(v)] == [v for v in cells if v is not None and not isinstance(v, str)]


# ---- replace of a whole cell in a mixed column, mean of a big Int64, search of letters that are one letter in lower case

@pytest.mark.parametrize("cells, find, want", [
    ([True, 1, "1", 2, 1.0], "1", [True, 5, 5, 2, 5]),
    ([True, 1, 2], "true", [5, 1, 2]),
    ([True, 1.0, "true"], "true", [5, 1.0, 5]),
    ([True, "1", 2], "1", [True, 5, 2]),
    ([1, "1.5", 1.5, "a"], "1.5", [1, 5, 5, "a"]),
])
def test_whole_cell_replace_in_a_mixed_column_keeps_truth_and_number_apart(cells, find, want):
    t = pd.DataFrame({"a": pd.Series(cells, dtype=object)})
    got = run("replace", "t", dict(cols=[0], find=find, replace="5", whole_cell=True), {"t": t})[1]["t"]["a"].tolist()
    assert got == want and [type(x) is bool for x in got] == [type(x) is bool for x in want]


def test_whole_cell_replace_stays_short_without_a_mixed_cell():
    t = pd.DataFrame({"a": pd.Series([1, 2, "x"], dtype=object)})
    assert run("replace", "t", dict(cols=[0], find="1", replace="5", whole_cell=True), {"t": t})[0].code.endswith("replace(1, 5)")


def test_mean_of_a_big_int_column_keeps_the_number_that_is_not_blank():
    t = pd.DataFrame({"a": pd.array([1, None, 2**53 + 1, 2], dtype="Int64")})
    got = run("fill_missing", "t", dict(cols=[0], method="mean"), {"t": t})[1]["t"]["a"].tolist()
    assert got[2] == 2**53 + 1
    t["g"] = ["x", "x", "x", "x"]
    got = run("fill_missing", "t", dict(cols=[0], method="mean", by=[1]), {"t": t})[1]["t"]["a"].tolist()
    assert got[2] == 2**53 + 1


def test_search_in_a_file_finds_letters_equal_in_lower_case_and_a_long_text_over_a_block_end(tmp_path):
    from bamboosheet import disk
    p = tmp_path / "f.csv"
    long = "ж" * 33
    p.write_text("h\n" + "x\n" * 10 + long + "\n", encoding="utf-8")
    d = disk.TextDisk(p, dict(sep=",", encoding="utf-8", header=True, skip=0, args={}, after=0, columns=["h"]), ["h"], [object], autostart=False)
    at = p.read_bytes().index(long.encode())
    assert at in list(d.hits(long, 0, at + 1, block=at - 3))
    for typed, other in [("ß", "ẞ"), ("å", "Å"), ("ω", "Ω"), ("K", "k"), ("K", "K")]:
        raw, pattern = d._anchor(typed)
        assert pattern.search(other.encode()), (typed, other)
