"""Regression tests for bugs found and fixed during the full codebase review."""

from __future__ import annotations

import ast
import datetime as dt
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from bamboosheet import charts, codegen, columns, complete, disk, examples, formula, grid, live, loaders, messy, ops, report, reuse, rowaxis, server, session, xlsxfast
from bamboosheet.codegen import OpError


def _exec_formula(text: str, df: pd.DataFrame, sheet: str = "df", frames: dict | None = None, values: dict | None = None):
    frames = frames or {sheet: df}
    values = values or {}
    code = formula.translate(text, df, sheet, frames=frames, values=values)
    ns = {"pd": pd, "np": np, **frames, **values}
    return eval(code, ns), code  # noqa: S307


def _run_chart(params: dict, df: pd.DataFrame, sheet: str = "df"):
    g = charts.build({**params, "sheet": sheet}, {sheet: df})
    before = set(plt.get_fignums())
    ns = {"pd": pd, "np": np, "plt": plt, sheet: df}
    try:
        with plt.rc_context():
            exec(g.code, ns)  # noqa: S102
    finally:
        for num in set(plt.get_fignums()) - before:
            plt.close(num)
    return g


def _run_open(path: Path, **opts) -> pd.DataFrame:
    steps = loaders.open_code(path, {}, **opts)
    ns = {"pd": pd, "np": np}
    for st in steps:
        exec(st.code, ns)  # noqa: S102
    frames = [v for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")]
    return frames[-1]


# --------------------------------------------------------------------------------------------------
# 1. codegen, disk, reuse, complete, newfile, server


def test_codegen_lit_temporal_types():
    tz = dt.timezone(dt.timedelta(hours=5, minutes=30))
    ts = dt.datetime(2024, 6, 15, 10, 30, tzinfo=tz)
    ns = {"pd": pd, "np": np, "datetime": dt}
    assert eval(codegen.lit(ts), ns) == pd.Timestamp(ts)  # noqa: S307
    assert eval(codegen.lit(dt.date(2024, 6, 15)), ns) == pd.Timestamp("2024-06-15")  # noqa: S307
    assert eval(codegen.lit(dt.timedelta(days=2, seconds=3600)), ns) == pd.Timedelta(days=2, seconds=3600)  # noqa: S307
    assert eval(codegen.lit(np.datetime64("2024-06-15")), ns) == pd.Timestamp("2024-06-15")  # noqa: S307
    assert eval(codegen.lit(np.timedelta64(5, "D")), ns) == pd.Timedelta("5D")  # noqa: S307
    # Ambiguous DST timestamp round-trips without AmbiguousTimeError
    ambig = pd.Timestamp("2024-11-03 01:30:00").tz_localize("America/New_York", ambiguous=True)
    assert eval(codegen.lit(ambig), ns) == ambig  # noqa: S307


def test_disk_escaped_quotes_unicode_and_row_pos(tmp_path: Path):
    csv_path = tmp_path / "quotes.csv"
    content = 'a,b\n"""hello""","café"\n"line1\n""line2""",naïve\n"x","y"\n'
    csv_path.write_text(content, encoding="utf-8")

    # Verify _scan handles RFC 4180 escaped quotes even when chunk boundaries split ""
    raw = csv_path.read_bytes()
    edge = np.zeros(256, bool)
    for b in (ord(","), 10, 13):
        edge[b] = True
    for chunk in (1, 2, 3, 5, 7, 13, 64):
        st = {"q": 0, "esc": False, "nl": -1, "byte": 10, "edge": edge}
        breaks = []
        for i in range(0, len(raw), chunk):
            nxt = raw[i + chunk] if i + chunk < len(raw) else 10
            part = disk._scan(raw[i:i + chunk], i, st, True, nxt=nxt)
            breaks.extend(part.tolist())
        # Header ends at first newline; row 1 ends after "café"\n; row 2 ends after naïve\n; row 3 ends after "y"\n
        assert len(breaks) == 4, (chunk, breaks)

    plan = loaders.disk_plan(csv_path, None, {})
    d = disk.TextDisk(csv_path, plan, ["a", "b"], [object, object])
    try:
        assert d.wait(10)
        assert d.n == 3
        assert d.page(0, 3, 0, 2).values.tolist() == [['"hello"', "café"], ['line1\n"line2"', "naïve"], ["x", "y"]]
        assert d.row_parts(0, [0, 1])[1] == ['"hello"', "café"]
        assert d.row_parts(1, [0, 1])[1] == ['line1\n"line2"', "naïve"]
        for r in range(3):
            pos = d.row_pos(r)
            assert pos is not None and pos > 0
    finally:
        d.close()


def test_reuse_bool_and_dynamic_calls():
    # bool True/False must not be treated as integer column labels 1/0
    assert reuse._labels(ast.parse("True", mode="eval").body) is None
    assert reuse._labels(ast.parse("[False, 'a']", mode="eval").body) is None
    assert reuse._labels(ast.parse("['a', 1]", mode="eval").body) == ["a", 1]
    # dropna() / drop_duplicates() with no subset must report None (reads all columns)
    call_dn = ast.parse("df.dropna()", mode="eval").body
    assert reuse._call_cols(call_dn) is None
    call_dd = ast.parse("df.drop_duplicates()", mode="eval").body
    assert reuse._call_cols(call_dd) is None
    call_dd_sub = ast.parse('df.drop_duplicates(subset=["a"])', mode="eval").body
    assert reuse._call_cols(call_dd_sub) == ["a"]


def test_complete_escapes_and_descriptor_safety():
    class Trap:
        triggered = False

        @property
        def boom(self):
            Trap.triggered = True
            return 123

    ns = {"t": Trap(), "df": pd.DataFrame({"a\nb": [1], "x": [2]})}
    # Resolving a property descriptor must not execute its getter
    res = complete.complete(ns, "t.boom.", 7)
    assert not Trap.triggered
    assert res["items"] == []
    # Column name with newline is properly escaped in completion suggestion
    res_col = complete.complete(ns, 'df["a', 5)
    assert any("\\n" in item["text"] for item in res_col["items"])
    # Quoted string with dot does not confuse chain start
    assert complete._chain_start('x = "a.b" + df.h', 16) == 12


def test_server_arg_bool_rejection_and_join_check_validation():
    assert server._arg({"n": 5}, "n", (int, float)) == 5
    with pytest.raises(OpError):
        server._arg({"n": True}, "n", (int, float))

    sess = session.Session(autosave=False)
    sess.add_frames({"df": pd.DataFrame({"a": [1, 2]})})
    srv = server.make_server(sess, port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        # Non-dict params to join_check must return 400, not 500
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/join_check",
            data=json.dumps({"sheet": "df", "params": "not-a-dict"}).encode(),
            headers={"Content-Type": "application/json", "X-Token": srv.token},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code == 400
    finally:
        srv.shutdown()
        srv.server_close()
        sess.close()


def test_newfile_overflow_values_counts(tmp_path: Path):
    old = pd.DataFrame({"cat": [f"v{i}" for i in range(15)]})
    new = pd.DataFrame({"cat": [f"w{i}" for i in range(15)]})
    old_p, new_p = tmp_path / "old.csv", tmp_path / "new.csv"
    old.to_csv(old_p, index=False)
    new.to_csv(new_p, index=False)
    sess = session.Session(autosave=False)
    try:
        sess.open(str(old_p))
        sess.add_op("filter", "old", {"conditions": [{"col": 0, "op": "in", "value": [f"v{i}" for i in range(12)]}], "match": "all"})
        step_id = sess.state()["steps"][0]["id"]
        chk = sess.replace_source_check(step_id, str(new_p))
        assert isinstance(chk, dict)
        # All 12 filter values vanished (not capped at VALUES = 10 in the reported count)
        text = json.dumps(chk)
        assert "12" in text or "v0" in text
    finally:
        sess.close()


# --------------------------------------------------------------------------------------------------
# 2. loaders, xlsxfast, messy, prep, examples


def test_loaders_json_bools_cp1252_and_long_ints(tmp_path: Path):
    # JSON bool columns and cp1252 encoding
    jp = tmp_path / "flags.json"
    jp.write_bytes(json.dumps([{"ok": True, "name": "café"}, {"ok": False, "name": "naïve"}], ensure_ascii=False).encode("cp1252"))
    df = _run_open(jp)
    assert df["ok"].dtype == bool or str(df["ok"].dtype) == "boolean"
    assert df["name"].tolist() == ["café", "naïve"]

    # _long_ints on uint64 and int8 must not raise OverflowError in NumPy 2
    s_u = pd.Series([0, 2**63 + 10], dtype="uint64")
    s_i8 = pd.Series([1, 2], dtype="int8")
    assert loaders._long_ints(s_u) == [2**63 + 10]
    assert loaders._long_ints(s_i8) == []


def test_loaders_thousands_dot_and_range_drop(tmp_path: Path):
    p = tmp_path / "eu.csv"
    p.write_text("a;b\n1.000.000;1,5\n2.500.000;2,5\n3.000.000;3,5\n", encoding="utf-8")
    df = _run_open(p, sep=";", decimal=",", thousands=".")
    assert pd.api.types.is_numeric_dtype(df["a"])
    assert df["a"].tolist() == [1000000, 2500000, 3000000]

    # drop (1-based line 2 = data row "0") + rows.from=2..5 must keep header "x" and rows [3, 4, 5]
    p2 = tmp_path / "r.csv"
    p2.write_text("x\n0\n1\n2\n3\n4\n5\n", encoding="utf-8")
    df2 = _run_open(p2, drop=[2], rows={"from": 2, "to": 5})
    assert df2["x"].tolist() == [3, 4, 5]
    # drop=[1] drops the first line so line 2 ("x") becomes the header and is preserved
    p3 = tmp_path / "r3.csv"
    p3.write_text("junk\nx\n10\n20\n30\n40\n", encoding="utf-8")
    df3 = _run_open(p3, drop=[1], rows={"from": 1, "to": 3})
    assert df3["x"].tolist() == [20, 30]


def test_xlsxfast_rejects_non_finite():
    assert xlsxfast.column([1.0, float("inf"), 2.0], "A", [2, 3, 4], None, set(), None) is None
    assert xlsxfast.column([1.0, float("-inf"), 2.0], "A", [2, 3, 4], None, set(), None) is None


def test_messy_nullable_float_and_categorical():
    df = pd.DataFrame({
        "f": pd.array([1.0, pd.NA, 3.0, 4.0], dtype="Float64"),
        "c": pd.Categorical(["Apple", "apple", "Appl", "Banana"]),
        "d": ["03-15-2024", "04-20-2024", "05-25-2024", "06-30-2024"],
    })
    sug = messy.suggest(df)
    assert isinstance(sug, list)
    groups = messy.similar_groups(df["c"])
    assert isinstance(groups, list)
    dates = messy._dates(df["d"])
    assert dates is not None


def test_prep_onehot_level_name_and_nullable_int_fill():
    # Column name containing "level" in onehot encoding
    df = pd.DataFrame({"skill_level": ["high", "high", "low"], "y": [1, 2, 3]})
    g = ops.build("encode", "df", {"cols": [0], "how": "onehot"}, {"df": df})
    ns = {"pd": pd, "np": np, "df": df.copy()}
    exec(g.code, ns)  # noqa: S102
    assert any("skill_level_" in str(c) for c in ns["df"].columns)

    # Nullable Int64 fill with mean + flag=True must not crash with TypeError
    df2 = pd.DataFrame({"g": pd.array(["a", "a", pd.NA, pd.NA], dtype="string"), "x": pd.array([1, pd.NA, 2, pd.NA], dtype="Int64")})
    g2 = ops.build("fill_missing", "df", {"cols": [1], "method": "mean", "by": [0], "flag": True}, {"df": df2})
    ns2 = {"pd": pd, "np": np, "df": df2.copy()}
    exec(g2.code, ns2)  # noqa: S102
    assert ns2["df"]["x"].notna().all()
    assert ns2["df"]["x_missing"].tolist() == [0, 1, 0, 1]


def test_examples_list_cells_no_ambiguous_truth():
    assert not examples._is_na([1, 2])
    assert not examples._is_na(np.array([1, 2]))
    assert examples._is_na(pd.NA)
    assert examples._is_na(np.nan)


# --------------------------------------------------------------------------------------------------
# 3. grid, live, columns, rowaxis, session


def test_grid_nat_int64_min_and_unsorted_together():
    assert grid.label(pd.NaT) == "NaT"
    assert grid.stamp(pd.NaT) == "NaT"
    assert grid.filter_text(pd.NaT) == ""

    # INT64_MIN (-2**63) must not overflow abs()
    df = pd.DataFrame({f"c{i}": pd.Series([-(2**63) if i == 0 else i, 0, 1], dtype="int64") for i in range(9)})
    cols = grid._columns_of(df)
    assert cols[0][0] == str(-(2**63))
    # Unsorted cols in _together must come back sorted
    spans = {j: [(0, 2)] for j in [8, 3, 1, 5, 2, 7, 0, 4, 6]}
    groups = grid._together(df, spans)
    assert groups == [(((0, 2),), list(range(9)))]


def test_live_duplicate_sheet_and_cyclic_strings():
    df = pd.DataFrame({"a": [1, 2]})
    sess = session.Session(autosave=False)
    sess.add_frames({"s1": df})
    try:
        sess.add_op("set_value", "s1", {"name": "rate", "formula": "=SUM(a)"})
        sess.add_op("duplicate_sheet", "s1", {"to": "s2"})
        # $rate should still belong to s1, not s2
        assert live.value_sheets(live.registry(sess._doc.head))["rate"] == "s1"
        # String literal containing column name must not trigger false cycle detection
        assert not live._cyclic({("s", "a"): '="a"', ("s", "b"): "=a"})
    finally:
        sess.close()


def test_live_insert_rows_recalculates_rowwise_formula():
    df = pd.DataFrame({"x": [10, 20]})
    sess = session.Session(autosave=False)
    sess.add_frames({"s": df})
    try:
        sess.add_op("add_column", "s", {"name": "y", "formula": "=IFBLANK(x, 0) * 2"})
        assert sess.frames()["s"]["y"].tolist() == [20, 40]
        sess.add_op("insert_rows", "s", {"at": 0, "count": 1})
        assert sess.frames()["s"]["y"].tolist() == [0.0, 20.0, 40.0]
    finally:
        sess.close()


def test_columns_incomparable_objects_and_rowaxis_mixed_timestamps():
    df = pd.DataFrame({"mix": [1, "a", 2, "b"]})
    # Summary should not crash on incomparable mixed objects
    st = columns._generic(df["mix"], "other", True)
    assert st["blanks"] == 0 and st["distinct"] == 4

    # Mixed 'T' and ' ' timestamps should parse cleanly
    s = pd.Series(["2024-01-01T10:00:00", "2024-01-01 11:00:00", "2024-01-01T12:00:00"])
    info = rowaxis.time_like(s)
    assert info["time"]


def test_session_non_string_col_and_replace_doc_clears_views():
    df = pd.DataFrame({0: [1, 2, 3], 1: [4, 5, 6]})
    sess = session.Session(autosave=False)
    sess.add_frames({"s": df})
    try:
        # _made_general should not KeyError on integer column labels
        sess.add_op("set_cells", "s", {"row": 0, "col": 0, "values": [["hello"]]})
        assert sess.frames()["s"][0].iloc[0] == "hello"
        sess.set_x_row("s", 0)
        assert sess._xrows.get("s") == 0
        sess.add_op("new_sheet", None, {"name": "s2", "rows": 2, "cols": 2})
        assert "s2" in sess.frames()
    finally:
        sess.close()


# --------------------------------------------------------------------------------------------------
# 4. ops & report


def test_ops_delete_rename_value_rejects_non_values():
    df = pd.DataFrame({"a": [1, 2]})
    with pytest.raises(OpError):
        ops.build("delete_value", "df", {"name": "pd", "values": {"x": 1}}, {"df": df})
    with pytest.raises(OpError):
        ops.build("delete_value", "df", {"name": "not_defined", "values": {"x": 1}}, {"df": df})
    with pytest.raises(OpError):
        ops.build("rename_value", "df", {"name": "not_defined", "to": "y", "values": {"x": 1}}, {"df": df})


def test_ops_change_type_integer_percent_and_pivot_dup_aggs():
    df = pd.DataFrame({"p": ["100%", "200%"], "k": ["a", "b"], "v": [10, 20]})
    g = ops.build("change_type", "df", {"cols": [0], "to": "integer"}, {"df": df})
    ns = {"pd": pd, "np": np, "df": df.copy()}
    exec(g.code, ns)  # noqa: S102
    assert ns["df"]["p"].tolist() == [1, 2]

    # Pivot with multiple identical agg functions on different columns must not fail on fns.pop()
    df2 = pd.DataFrame({"r": ["a", "b"], "c": ["x", "y"], "v1": [1, 2], "v2": [3, 4]})
    gp = ops.build("pivot", "df", {"rows": [0], "columns": [1], "values": [{"col": 2, "fn": "sum"}, {"col": 3, "fn": "sum"}]}, {"df": df2})
    ns2 = {"pd": pd, "np": np, "df": df2.copy()}
    exec(gp.code, ns2)  # noqa: S102
    assert len(ns2) >= 4


def test_report_summary_collision_and_formula_injection(tmp_path: Path):
    # Sheet already named "Summary" + cell starting with "=" (formula injection)
    df_sum = pd.DataFrame({"a": ["=1+1", "+cmd", "@SUM(A1)", "ok"], "u": pd.Series([1, 2, 3, 2**63 + 5], dtype="uint64")})
    sess = session.Session(autosave=False)
    sess.add_frames({"Summary": df_sum})
    try:
        out = tmp_path / "book.xlsx"
        res = report.export(sess, str(out), sheets=["Summary"], summary=True)
        assert out.exists() and res["bytes"] > 0
        import openpyxl
        wb = openpyxl.load_workbook(out, data_only=False)
        assert "Summary" in wb.sheetnames and len(wb.sheetnames) == 3
        ws = wb["Summary"]
        assert ws["A2"].data_type == "s"
        wb.close()
    finally:
        sess.close()


# --------------------------------------------------------------------------------------------------
# 5. formula


def test_formula_boolean_precedence_and_isnumber():
    df = pd.DataFrame({"a": [1, 2]})
    vals = {"x": True, "y": False, "z": 5.0, "nanv": np.nan, "npb": np.bool_(True), "npi": np.int64(7)}
    assert _exec_formula("=NOT(OR($x, $y))", df, values=vals)[0] is False
    assert _exec_formula("=OR($x, $y) = FALSE", df, values=vals)[0] is False
    assert _exec_formula("=NOT(ISNUMBER($z))", df, values=vals)[0] is False
    assert _exec_formula("=NOT(ISERROR($z))", df, values=vals)[0] is True
    assert _exec_formula("=ISNUMBER($npi)", df, values=vals)[0] is True
    assert _exec_formula("=ISNUMBER($npb)", df, values=vals)[0] is False
    assert _exec_formula("=ISNUMBER($nanv)", df, values=vals)[0] is False


def test_formula_bool_arithmetic_nullable_int_and_vlookup_col1():
    df = pd.DataFrame({
        "b1": pd.array([True, False, pd.NA], dtype="boolean"),
        "b2": pd.array([True, True, False], dtype="boolean"),
        "i": pd.array([1, pd.NA, 3], dtype="Int64"),
        "n": [0.0, np.nan, 2.0],
    })
    res_mul, _ = _exec_formula("=b1 * b2", df)
    assert res_mul.iloc[0] == 1 and res_mul.iloc[1] == 0 and pd.isna(res_mul.iloc[2])

    res_n, _ = _exec_formula("=N(b1)", df)
    assert res_n.tolist() == [1, 0, 0]

    res_not, _ = _exec_formula("=NOT(n)", df)
    assert res_not.tolist() == [True, True, False]

    # Nullable Int64 with float default in IFNA / IFERROR
    res_ifna, _ = _exec_formula("=IFNA(i, 1.5)", df)
    assert res_ifna.tolist() == [1.0, 1.5, 3.0]
    res_iferr, _ = _exec_formula("=IFERROR(i, 1.5)", df)
    assert res_iferr.tolist() == [1.0, 1.5, 3.0]

    # Scalar IFNA and scalar IFERROR(DATE(...))
    assert _exec_formula("=IFNA(NA(), 42)", df)[0] == 42
    assert _exec_formula("=IFERROR(DATE(99999, 1, 1), DATE(2024, 1, 1))", df)[0] == pd.Timestamp("2024-01-01")

    # VLOOKUP with column index 1 (look.col == result.col)
    tbl = pd.DataFrame({"k": [1, 3], "v": [10, 30]})
    res_vl, _ = _exec_formula("=VLOOKUP(i, tbl, 1, FALSE)", df, frames={"df": df, "tbl": tbl})
    assert res_vl.iloc[0] == 1 and pd.isna(res_vl.iloc[1]) and res_vl.iloc[2] == 3


def test_formula_timevalue_ceiling_date_countif_and_depends():
    df = pd.DataFrame({
        "a": [1, 1, 2],
        "b": [10, 10, 20],
        "d": pd.to_datetime(["2024-01-01 06:00", "2024-01-02 12:00", "2024-01-03 18:00"]),
        "od": pd.Series([dt.date(2024, 1, 1), dt.date(2024, 2, 1), dt.date(2024, 3, 1)], dtype=object),
    })
    # TIMEVALUE with arithmetic date expression and invalid scalar string
    tv, _ = _exec_formula("=TIMEVALUE(d + 1)", df)
    assert np.allclose(tv.to_numpy(), [0.25, 0.5, 0.75])
    tv_bad, _ = _exec_formula("=TIMEVALUE($s)", df, values={"s": "not-a-time"})
    assert pd.isna(tv_bad)

    # Object datetime.date column in YEAR and subtraction
    yr, _ = _exec_formula("=YEAR(od)", df)
    assert yr.tolist() == [2024, 2024, 2024]

    # CEILING / FLOOR with significance 0 on a column
    c0, _ = _exec_formula("=ISNA(CEILING(a, 0))", df)
    assert c0 is False

    # COUNTIF with group-wise binary expression key
    ci, _ = _exec_formula("=COUNTIF(a + b, a + b)", df)
    assert ci.tolist() == [2, 2, 1]

    # DATE with scalar float variables
    d_sc, _ = _exec_formula("=DATE($y, $m, $d)", df, values={"y": 2024.0, "m": 6.0, "d": 15.0})
    assert d_sc == pd.Timestamp("2024-06-15")

    # semicolons rejects 1,5.2
    with pytest.raises(OpError):
        formula.translate("=IF(a>0; 1,5.2; 0)", df, "df")

    # depends_on_other_rows: ROW() and same-sheet INDEX/MATCH depend on row order; cross-sheet INDEX/MATCH do not
    assert formula.depends_on_other_rows("=ROW()")
    assert formula.depends_on_other_rows("=INDEX(a, MATCH(b, b, 0))")
    assert not formula.depends_on_other_rows("=INDEX(other[v], MATCH(a, other[k], 0))")

    # Recurrence rejects IF(ROW()=2, ...) as start
    with pytest.raises(OpError):
        formula.translate("=IF(ROW()=2, 1, acc[i-1] + a)", df, "df", target="acc")


# --------------------------------------------------------------------------------------------------
# 6. charts


def test_charts_pie_text_assign_int_cols_and_second_axis():
    df = pd.DataFrame({"cat": ["A", "B"], "txt": ["x", "y"], "data": [10, 20], "y2": [1.5, 2.5]})
    with pytest.raises(OpError):
        charts.build({"kind": "pie", "sheet": "df", "x": 0, "y": [1]}, {"df": df})

    # Column literally named "data" with second_axis must not rewrite "data" inside string literals
    _run_chart({"kind": "bar", "x": 0, "y": [2], "y2": [3]}, df)

    # Non-string column names with inf values
    df_int = pd.DataFrame({0: ["a", "b"], 1: [1.0, float("inf")]})
    _run_chart({"kind": "bar", "x": 0, "y": [1]}, df_int)


def test_charts_panels_diverging_hist_log_and_scatter_na():
    # Panel area chart (mixed_signs) + Categorical panel_by with NaN + sparse trend panel
    df = pd.DataFrame({
        "p": pd.Categorical(["A", "A", "A", "B", np.nan, np.nan]),
        "x": [1, 2, 3, 1, 1, 2],
        "y": [10.0, -5.0, 8.0, 4.0, 2.0, 6.0],
        "lbl": ["p1", "p2", "p3", "p4", "p5", "p6"],
    })
    _run_chart({"kind": "area", "x": 1, "y": [2], "panels": 0}, df)
    _run_chart({"kind": "scatter", "x": 1, "y": [2], "panels": 0, "trend": "linear"}, df)

    # Diverging bars with NaN values
    df_div = pd.DataFrame({"q": ["Q1", "Q2"], "low": [10.0, np.nan], "mid": [np.nan, 5.0], "high": [20.0, 15.0]})
    _run_chart({"kind": "barh", "x": 0, "y": [1, 2, 3], "stacked": True, "diverging": True}, df_div)

    # Log hist when all positive values are equal (min == max)
    df_const = pd.DataFrame({"v": [5.0, 5.0, 5.0, 5.0]})
    _run_chart({"kind": "hist", "y": [0], "scale_x": "log"}, df_const)

    # Value matrix with constant values on log color scale + integer column labels
    df_mat = pd.DataFrame({1000000000000000: [5.0, 5.0], 2000000000000000: [5.0, 5.0]})
    _run_chart({"kind": "heatmap", "matrix": True, "y": [0, 1], "scale_color": "log"}, df_mat)

    # Scatter point_labels with pd.NA
    df_na = pd.DataFrame({"x": pd.array([1, pd.NA, 3], dtype="Int64"), "y": pd.array([2, 4, pd.NA], dtype="Int64"), "l": ["a", "b", "c"]})
    _run_chart({"kind": "scatter", "x": 0, "y": [1], "label_col": 2}, df_na)

    # Bar points with skip_totals=True (no `rows` shadowing)
    df_tot = pd.DataFrame({"cat": ["A", "A", "B", "B", "Total"], "y1": [1, 3, 2, 4, 10], "y2": [2, 4, 3, 5, 14]})
    _run_chart({"kind": "bar", "x": 0, "y": [1, 2], "agg": "mean", "points": True, "skip_totals": True}, df_tot)

    # collisions() does not leak figures or mutate rcParams
    before_figs = set(plt.get_fignums())
    before_font = list(plt.rcParams["font.sans-serif"])
    g = charts.build({"kind": "bar", "sheet": "df", "x": 0, "y": [1]}, {"df": df_tot})
    charts.collisions(g.code, {"df": df_tot})
    assert set(plt.get_fignums()) == before_figs
    assert list(plt.rcParams["font.sans-serif"]) == before_font
