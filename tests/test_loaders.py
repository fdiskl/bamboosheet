"""Files as people really have them. Everything goes through Session.open, so the code is executed."""

import os

import pandas as pd
import pytest

from bamboosheet import loaders
from bamboosheet.codegen import OpError
from bamboosheet.session import Session


@pytest.fixture
def load(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    def run(content, name="f.csv", encoding="utf-8"):
        (tmp_path / name).write_bytes(content.encode(encoding))
        s = Session(cwd=tmp_path)
        s.open(name)
        return s["f"], s._doc.steps[0].code

    return run


def test_leading_zeros_are_kept(load):
    df, code = load("zip,qty\n01234,1\n99999,2\n")
    assert df["zip"].tolist() == ["01234", "99999"] and df["qty"].tolist() == [1, 2]
    assert 'dtype={"zip": "str"}' in code


def test_leading_zeros_far_down_a_big_file(load):
    rows = [f"{90000 + i % 9999},{i},some more text to fill the line" for i in range(200_000)]
    rows += [f"0{1000 + i % 9000},{i},x" for i in range(60_000)]
    df, _ = load("zip,n,t\n" + "\n".join(rows) + "\n")
    assert df["zip"].iloc[-1].startswith("0") and pd.api.types.is_integer_dtype(df["n"])


def test_ordinary_numbers_stay_numbers(load):
    df, code = load("a,b,c\n0,0.5,10\n12,1.25,\n")
    assert [str(t) for t in df.dtypes] == ["int64", "float64", "float64"] and "dtype" not in code


def test_long_ids_keep_every_digit(load):
    df, _ = load("id,x\n1234567890123456789012,1\n1234567890123456789013,2\n")
    assert df["id"].iloc[1] == "1234567890123456789013"
    df, _ = load("id,x\n9007199254740993,1\n,2\n")
    assert df["id"].iloc[0] == "9007199254740993"


def test_german_file(load):
    df, _ = load("Datum;Kunde;Betrag;IP\n01.02.2025;Müller;1.234,50;1.2.3.4\n31.12.2024;Groß;99,90;1.2.3.5\n", encoding="cp1252")
    assert df["Betrag"].tolist() == [1234.5, 99.9]
    assert df["Datum"].tolist() == [pd.Timestamp("2025-02-01"), pd.Timestamp("2024-12-31")]
    assert df["Kunde"].tolist() == ["Müller", "Groß"] and df["IP"].tolist() == ["1.2.3.4", "1.2.3.5"]


def test_semicolons_with_point_decimals(load):
    df, code = load("a;b\n1.234;x\n2.5;y\n")
    assert df["a"].tolist() == [1.234, 2.5] and "decimal" not in code


@pytest.mark.parametrize("top", ["Report for 2024,,\n,,\n", "Report for 2024\n\n", "Report,,\nMade by me,,\n"])
def test_title_above_the_table(load, top):
    df, _ = load(top + "name,amount,when\nA,1,2024-01-01\nB,2,2024-01-02\nC,3,2024-01-03\n")
    assert list(df.columns) == ["name", "amount", "when"] and len(df) == 3
    assert df["amount"].sum() == 6 and df["when"].dt.year.eq(2024).all()


def test_sparse_first_row_is_not_a_title(load):
    df, code = load("a,b,c\n1,,\n2,3,4\n5,6,7\n")
    assert "skiprows" not in code and len(df) == 3
    df, code = load("a,,\n1,2,3\n4,5,6\n7,8,9\n")
    assert "skiprows" not in code


def test_errors_in_plain_words(load):
    with pytest.raises(OpError, match="is empty"):
        load("")
    with pytest.raises(OpError, match="line 3 has 3 values"):
        load("a,b\n1,2\n3,4,5\n")


def test_excel_workbook(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    with pd.ExcelWriter(tmp_path / "b.xlsx") as x:
        pd.DataFrame({"zip": ["01234", "55555"], "n": [1, 2]}).to_excel(x, sheet_name="Codes", index=False)
        pd.DataFrame([["Prices 2024", None, None], [None] * 3, ["id", "price", "note"], [1, 2.5, "a"], [2, 3.5, "b"]]).to_excel(
            x, sheet_name="With title", index=False, header=False)
        pd.DataFrame().to_excel(x, sheet_name="Empty")
    s = Session(cwd=tmp_path)
    s.open("b.xlsx")
    assert list(s.frames()) == ["b_Codes", "b_With_title"]
    assert s["b_Codes"]["zip"].tolist() == ["01234", "55555"]
    assert s["b_With_title"]["price"].sum() == 6


def test_relative_paths_use_forward_slashes(tmp_path):
    from bamboosheet import loaders

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "s.csv").write_text("a\n1\n")
    assert loaders.shown(tmp_path / "data" / "s.csv", tmp_path) == "data/s.csv"


def test_free_memory_from_macos_vm_stat():
    from bamboosheet.memory import _vm_stat

    text = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               12345.
Pages active:                            400000.
Pages inactive:                          300000.
Pages speculative:                         1000.
Pages throttled:                              0.
Pages wired down:                        150000.
Pages purgeable:                           2000.
"Translation faults":                1234567890.
"""
    assert _vm_stat(text) == 16384 * (12345 + 300000 + 1000 + 2000)
    assert _vm_stat("") is None and _vm_stat("garbage") is None


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_na_and_none_stay_text_unless_the_file_uses_them_for_missing_numbers(load, tmp_path, monkeypatch, ext):
    def read(rows):
        monkeypatch.chdir(tmp_path)
        df = pd.DataFrame(rows[1:], columns=rows[0])
        df.to_csv("n.csv", index=False) if ext == "csv" else df.to_excel("n.xlsx", index=False)
        s = Session(cwd=tmp_path)
        s.open(f"n.{ext}")
        return s["n"], s.state()["steps"][-1]["code"]

    # a word between other texts is a text; an empty cell is still empty
    df, code = read([["region", "kind", "rev"], ["NA", "None", "1"], ["EMEA", "Gift", "2"], ["n/a", None, None]])
    assert df["region"].tolist() == ["NA", "EMEA", "n/a"] and df["kind"].tolist()[:2] == ["None", "Gift"] and df["kind"].isna().tolist() == [False, False, True]
    assert "keep_default_na=False" in code and (ext == "xlsx" or df["rev"].dtype == "float64")
    # as R writes it: NA in the numbers too, so it means missing everywhere
    df, code = read([["region", "rev"], ["NA", "1"], ["EMEA", "NA"], ["APAC", "3"]])
    assert df["region"].isna().tolist() == [True, False, False] and "keep_default_na" not in code
    # nothing special: the code stays short
    assert "na_values" not in read([["a", "b"], ["x", "1"], ["y", None]])[1]
    # NaN and NULL are never words
    assert read([["a", "b"], ["x", "1"], ["NULL", "2"], ["NaN", "3"]])[0]["a"].isna().tolist() == [False, True, True]


def read(tmp_path, file, data, **opts):
    f = tmp_path / file
    f.write_bytes(data if isinstance(data, bytes) else data.encode())
    ns = {"pd": pd}
    code = "\n".join(g.code for g in loaders.open_code(f, {}, tmp_path, **opts))
    here = os.getcwd()
    os.chdir(tmp_path)
    try:
        exec(code, ns)
    finally:
        os.chdir(here)
    return next(v for v in reversed(ns.values()) if isinstance(v, pd.DataFrame)), code


def test_header_with_missing_names_is_no_title(tmp_path):
    df, code = read(tmp_path, "h.csv", "name,,,note\nbob,NY,USA,yes\nann,LA,USA,no\njoe,SF,USA,no\n")
    assert "skiprows" not in code and len(df) == 3 and df.columns[0] == "name" and df.columns[3] == "note"


def test_words_and_codes_far_down_are_found(tmp_path):
    rows = [f"{90000 - i},{'SE' if i < 2900 else 'NA'},x" for i in range(2999)] + ["00501,NA,x"]
    df, _ = read(tmp_path, "f.csv", "zip,country,t\n" + "\n".join(rows) + "\n")
    assert df["zip"].iloc[-1] == "00501" and (df["country"] == "NA").sum() == 100
    rows = [f"{10000 + i % 5000},{'y' * 30}" for i in range(200_000)]
    rows[123_456] = "01234," + "y" * 30
    df, _ = read(tmp_path, "g.csv", "zip,t\n" + "\n".join(rows) + "\n")
    assert df["zip"].iloc[123_456] == "01234"


def test_phone_numbers_keep_the_plus(tmp_path):
    df, _ = read(tmp_path, "p.csv", "name,phone,change\nA,+358401234567,+5\nB,+358401234568,-3\n")
    assert df["phone"].tolist() == ["+358401234567", "+358401234568"] and df["change"].tolist() == [5, -3]


def test_encodings_without_a_mark(tmp_path):
    df, _ = read(tmp_path, "u.csv", "a,b\n1,é\n2,ö\n".encode("utf-16-le"))
    assert df["b"].tolist() == ["é", "ö"]
    df, _ = read(tmp_path, "late.csv", b"id,name\n" + b"1,abcdefghijklmnopqrstuvwxyz\n" * 160_000 + "2,café\n".encode("cp1252"))
    assert df["name"].iloc[-1] == "café"


def test_wide_measurement_file(tmp_path):
    head = ["time", "Start", "id"] + [f"All Gages[{i}]" for i in range(20_000)]
    row = "nan," * 10 + ",".join(["1.5"] * 19_990)
    text = ",".join(head) + "\r\n" + "".join(f"2026-07-30 08:49:{i:02}.602903,64.6,0{i},{row}\r\n" for i in range(12))
    df, code = read(tmp_path, "wide.csv", text)
    assert df.shape == (12, 20_003) and str(df["time"].dtype).startswith("datetime64") and df["id"].iloc[3] == "03"
    assert "low_memory=False" in code and len(code) < 300


@pytest.mark.parametrize("named", [True, False])
def test_notes_above_a_wide_table(tmp_path, named):
    notes = "".join(f"Key {i}:\tvalue\n" for i in range(31))
    names = "Gage/Segment Name\t\t\t" + "\t".join(f"J{i}" for i in range(3000)) + "\n" if named else ""
    tare = "Tare\t\tstrain\t" + "\t".join(["317.2"] * 3000) + "\n"
    rows = "".join(f"2026-07-31 14:57:{i % 60:02}\tmeasurement\tstrain\t" + "\t".join(["0.5"] * 3000) + "\n" for i in range(400))
    df, code = read(tmp_path, "raw.tsv", notes + names + tare + rows)
    assert "skiprows=31" in code and ("header=None" in code) is not named
    assert df.shape == (401, 3003) and df.iloc[0, 0] == "Tare" and df.iloc[0, 3] == 317.2


def test_json_kinds(tmp_path):
    df, _ = read(tmp_path, "t.json", '[{"zip":"01234","id":"12345678901234567890","n":1},{"zip":"99999","id":null,"n":2}]')
    assert df["zip"].tolist() == ["01234", "99999"] and df["id"][0] == "12345678901234567890" and df["n"].sum() == 3
    df, _ = read(tmp_path, "bom.json", b"\xef\xbb\xbf" + b'[{"a":1}]')
    assert df["a"].tolist() == [1]
    df, _ = read(tmp_path, "u.json", '[{"a":"é"}]'.encode("utf-16"))
    assert df["a"].tolist() == ["é"]
    df, _ = read(tmp_path, "rows.json", '{"meta":{"v":1},"rows":[{"a":1,"b":{"c":2}},{"a":3,"b":{"c":4}}]}')
    assert df["a"].tolist() == [1, 3] and df["b.c"].tolist() == [2, 4]
    df, _ = read(tmp_path, "lines.json", '{"a":"007"}\n{"a":"008"}\n')
    assert df["a"].tolist() == ["007", "008"]
    for text, message in (('{"a":1}', "single record"), ("[]", "no rows"), ("", "empty"), ("[{", "not valid JSON")):
        with pytest.raises(OpError, match=message):
            read(tmp_path, "x.json", text)


def test_json_round_trip_keeps_digits_and_microseconds(tmp_path):
    df = pd.DataFrame({"x": [1 / 3, 1e-7], "t": pd.to_datetime(["2026-01-02 03:04:05.123456", None]), "zip": ["012", "345"]})
    exec(loaders.save_code("df", df, tmp_path / "o.json", None), {"df": df})
    back, _ = read(tmp_path, "o.json", (tmp_path / "o.json").read_bytes())
    assert abs(back["x"][0] - 1 / 3) < 1e-15 and back["t"].equals(df["t"]) and back["zip"].tolist() == ["012", "345"]


def test_estimate_ignores_the_notes_above_the_table(tmp_path):
    notes = "".join(f"Key {i}:\tvalue\n" for i in range(31))
    row = "Tare\t\tstrain\t" + "\t".join(["317.2"] * 30_000) + "\n"
    (tmp_path / "raw.tsv").write_text(notes + row * 60)
    e = loaders.estimate("raw.tsv", tmp_path)
    assert 55 <= e.rows <= 65 and e.total < 60 * 30_003 * 8 * 1.4


def test_same_file_name_in_two_folders_takes_the_folder_name(tmp_path):
    for d in ("j1", "j2"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "crossings.csv").write_text("a\n1\n")
    first = loaders.open_code("j1/crossings.csv", {}, tmp_path)[0].select
    assert first == "crossings"
    assert loaders.open_code("j2/crossings.csv", {first: None}, tmp_path)[0].select == "crossings_j2"


NOTES = "Device: X\nRate: 5\n\nid;when;value;note\n;;kN;\n007;03/04/2024;1.234,5;-\n008;13/04/2024;2,5;ok\n"


def preview(tmp_path, content, file="f.csv", **options):
    (tmp_path / file).write_bytes(content if isinstance(content, bytes) else content.encode())
    return loaders.import_preview(file, tmp_path, options)


def test_import_preview_shows_lines_settings_and_result(tmp_path):
    out = preview(tmp_path, NOTES)
    assert out["kind"] == "text" and out["raw"][0] == {"n": 1, "text": "Device: X"} and out["lines_above"] == 3
    assert out["unusual"] and out["why"] == "3 lines stand above the table."
    assert out["options"]["sep"] == ";" and out["options"]["skip"] == 3 and out["options"]["header"] is True
    assert [c["name"] for c in out["columns"]] == ["id", "when", "value", "note"] and len(out["rows"]) == 3 and "skiprows=3" in out["code"]
    plain = preview(tmp_path, "a,b\n1,x\n")
    assert not plain["unusual"] and plain["why"] == "" and plain["rows"] == [["1", "x"]] and plain["code"] == 'f = pd.read_csv("f.csv")'


def test_import_with_chosen_settings_gives_what_the_preview_shows(tmp_path):
    options = dict(drop=[5], missing=["-"], kinds={"when": "date", "id": "text"}, day_first=True, name="loads")
    out = preview(tmp_path, NOTES, **options)
    assert [c["kind"] for c in out["columns"]] == ["text", "date", "number", "text"] and "error" not in out
    df, code = read(tmp_path, "f.csv", NOTES, **options)
    assert code == out["code"] and "skiprows=[0, 1, 2, 4]" in code and code.startswith("loads = ")
    assert df["id"].tolist() == ["007", "008"] and df["value"].tolist() == [1234.5, 2.5] and df["note"].isna().tolist() == [True, False]
    assert df["when"].dt.strftime("%Y-%m-%d").tolist() == ["2024-04-03", "2024-04-13"]


def test_import_without_header_and_with_other_choices(tmp_path):
    text = "1|x|5 kN\n2|y|7\n"
    df, _ = read(tmp_path, "f.csv", text, sep="|", header=False, kinds={"2": "number", "0": "text"})
    assert df[0].tolist() == ["1", "2"] and df[2].isna().tolist() == [True, False] and df[2][1] == 7
    df, code = read(tmp_path, "f.csv", "a,b,c\n1,2,3\n4,5,6\n", columns=["c", "a"], nrows=1)
    assert df.columns.tolist() == ["a", "c"] and len(df) == 1
    many = "\n".join(["note"] * 31 + ["a,b", "1,2", "x,y", "3,4"]) + "\n"
    _, code = read(tmp_path, "f.csv", many, drop=[34])
    assert "skiprows=[*range(31), 33]" in code
    assert not preview(tmp_path, "a,b\n1,2\n", header=True)["unusual"]
    assert "a" in preview(tmp_path, "a,b\n1,2\n", header=False)["rows"][0]


@pytest.mark.parametrize("options, message", [
    ({"encoding": "nope"}, "no encoding"), ({"skip": 900}, "Nothing is left"), ({"decimal": ",", "thousands": ","}, "must be different"),
    ({"kinds": {"zzz": "text"}}, "no column"), ({"columns": ["zzz"]}, "not in this file"), ({"sep": "ab"}, "one character"), ({"skip": -1}, "below 0")])
def test_import_settings_that_do_not_work(tmp_path, options, message):
    out = preview(tmp_path, NOTES, **options)
    assert message in out["error"] and out["raw"] and "code" not in out
    with pytest.raises(OpError, match=message):
        loaders.open_code("f.csv", {}, tmp_path, **options)


def test_import_excel(tmp_path):
    with pd.ExcelWriter(tmp_path / "b.xlsx") as w:
        pd.DataFrame([["Report", None], ["id", "n"], ["007", "5"], ["008", "x"]]).to_excel(w, sheet_name="One", index=False, header=False)
        pd.DataFrame({"q": [1]}).to_excel(w, sheet_name="Two", index=False)
        pd.DataFrame({"r": [1]}).to_excel(w, sheet_name="Three", index=False)
    data = (tmp_path / "b.xlsx").read_bytes()
    out = preview(tmp_path, data, "b.xlsx")
    assert out["kind"] == "excel" and out["sheets"] == ["One", "Two", "Three"] and out["lines_above"] == 1 and out["raw"][0]["text"].startswith("Report")
    out = preview(tmp_path, data, "b.xlsx", sheets=["One"], kinds={"n": "number"})
    df, code = read(tmp_path, "b.xlsx", data, sheets=["One"], kinds={"n": "number"})
    assert code == out["code"] and df["n"].tolist()[0] == 5 and df["n"].isna()[1] and df["id"][0] == "007"
    gen = loaders.open_code("b.xlsx", {}, tmp_path, sheets=["Two", "Three"])[0]
    assert "b_Two" in gen.code and "b_Three" in gen.code and "One" not in gen.code
    with pytest.raises(OpError, match="no sheet called Nope"):
        loaders.open_code("b.xlsx", {}, tmp_path, sheets=["Nope"])


def test_long_file_names_lose_their_dates_and_times(tmp_path):
    from bamboosheet.loaders import sheet_name

    p = tmp_path / "i3" / "31.07.2026_i3_2026-07-31_14-56-59_ch2_gages.tsv"
    assert sheet_name(p, set()) == "i3_ch2_gages"
    assert sheet_name(tmp_path / "j2" / "30.07.2026_j2_2026-07-31_09-12-59_ch1_full-003.tsv", set()) == "j2_ch1_full_003"
    assert sheet_name(tmp_path / "sales.csv", set()) == "sales"  # up to 24 characters: as it is
    assert sheet_name(tmp_path / "2024-01-05_export.csv", set()) == "sheet_2024_01_05_export"
    assert sheet_name(tmp_path / "20260731.csv", set()) == "sheet_20260731"  # nothing would be left
    assert sheet_name(p, {"i3_ch2_gages"}) == "i3_ch2_gages_145659"  # what tells the files apart
    other = tmp_path / "k9" / "31.07.2026_i3_2026-07-31_15-56-59_ch2_gages.tsv"
    assert sheet_name(other, {"i3_ch2_gages"}) == "i3_ch2_gages_k9"
    assert sheet_name(p, {"i3_ch2_gages"}, again=True) == "i3_ch2_gages_2"


def test_two_long_named_files_open_as_two_short_sheets(tmp_path):
    from bamboosheet.session import Session

    for sub, t in (("a", "14-56-59"), ("b", "15-00-00")):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / f"31.07.2026_i3_2026-07-31_{t}_ch2_gages.csv").write_text("x,y\n1,2\n")
    s = Session(autosave=False)
    s.open(str(tmp_path / "a" / "31.07.2026_i3_2026-07-31_14-56-59_ch2_gages.csv"))
    st = s.open(str(tmp_path / "b" / "31.07.2026_i3_2026-07-31_15-00-00_ch2_gages.csv"))
    assert [x["name"] for x in st["sheets"]] == ["i3_ch2_gages", "i3_ch2_gages_b"]
    assert 'i3_ch2_gages = pd.read_csv("' in st["steps"][0]["code"]


# -- per sheet, dates read one way, values that could not be read, time zones

def _book(tmp_path):
    with pd.ExcelWriter(tmp_path / "book.xlsx") as w:
        pd.DataFrame([["Report title", None], ["by finance", None], [None, None], ["name", "v"], ["x", 1], ["y", 2]]).to_excel(w, sheet_name="A", index=False, header=False)
        pd.DataFrame({"name": ["p", "q", "r"], "v": [10, 20, 30]}).to_excel(w, sheet_name="B", index=False)
    return (tmp_path / "book.xlsx").read_bytes()


def test_excel_options_per_sheet_and_title_lines_found_for_each_sheet(tmp_path):
    data = _book(tmp_path)
    s = Session(cwd=tmp_path, autosave=False)
    s.open("book.xlsx")  # plain Open: every sheet is looked at on its own
    assert s["book_A"].columns.tolist() == ["name", "v"] and len(s["book_A"]) == 2 and len(s["book_B"]) == 3
    # a common number of lines to skip must not destroy the sheet that has no title lines when that sheet says otherwise
    _, code = read(tmp_path, "book.xlsx", data, skip=3, by_sheet={"B": {"skip": 0}})
    assert 'sheet_name="A", skiprows=3' in code and 'sheet_name="B")' in code
    out = preview(tmp_path, data, "book.xlsx", sheet="B")
    assert out["options"]["sheet"] == "B" and out["lines_above"] == 0 and not out["unusual"] and out["options"]["by_sheet"]["B"]["skip"] == 0
    assert "skip" not in out["options"] and out["raw"][0]["text"] == "name\tv"
    out = preview(tmp_path, data, "book.xlsx", sheet="A")
    assert out["lines_above"] == 3 and out["unusual"] and out["options"]["by_sheet"]["A"] == {"skip": 3, "header": True}
    assert [c["name"] for c in out["columns"]] == ["name", "v"] and out["rows"] == [["x", "1"], ["y", "2"]]
    out = preview(tmp_path, data, "book.xlsx", sheet="B", by_sheet={"B": {"skip": 1}})  # what is chosen for the sheet wins over detection
    assert out["lines_above"] == 1 and out["options"]["by_sheet"]["B"]["skip"] == 1
    assert "no sheet called Nope" in preview(tmp_path, data, "book.xlsx", sheet="Nope")["error"]
    with pytest.raises(OpError, match="no sheet called Nope"):
        loaders.open_code("book.xlsx", {}, tmp_path, by_sheet={"Nope": {"skip": 1}})
    with pytest.raises(OpError, match="by_sheet"):
        loaders.open_code("book.xlsx", {}, tmp_path, by_sheet={"A": 3})
    df, _ = read(tmp_path, "book.xlsx", data, sheets=["B"], by_sheet={"B": {"kinds": {"v": "text"}}})
    assert df["v"].tolist() == ["10", "20", "30"]


def test_a_blank_line_after_short_notes_ends_them_also_in_excel(tmp_path):
    with pd.ExcelWriter(tmp_path / "n.xlsx") as w:
        pd.DataFrame([["Report", "2024", None], [None] * 3, ["name", "v", "w"], ["x", 1, 2], ["y", 2, 3]]).to_excel(w, index=False, header=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open("n.xlsx")
    assert s["n"].columns.tolist() == ["name", "v", "w"] and len(s["n"]) == 2


def test_dates_chosen_by_hand_are_read_one_way_and_ambiguous_ones_are_said(tmp_path):
    text = "Date,Amt\n03/04/2024,1\n05/04/2024,2\n13/04/2024,3\n20/04/2024,4\n"
    df, code = read(tmp_path, "f.csv", text, kinds={"Date": "date"})  # one 13th: the whole column is day first
    assert 'format="%d/%m/%Y"' in code and "mixed" not in code and df["Date"].dt.month.tolist() == [4, 4, 4, 4]
    out = preview(tmp_path, "Date,Amt\n03/04/2024,1\n05/04/2024,2\n", kinds={"Date": "date"})
    assert out["ambiguous_dates"] == ["Date"] and 'format="%m/%d/%Y"' in out["code"]
    out = preview(tmp_path, "Date,Amt\n03/04/2024,1\n05/04/2024,2\n", kinds={"Date": "date"}, day_first=True)
    assert out["ambiguous_dates"] == [] and 'format="%d/%m/%Y"' in out["code"]
    s = Session(cwd=tmp_path, autosave=False)
    (tmp_path / "a.csv").write_text("Date,Amt\n03/04/2024,1\n05/04/2024,2\n")
    st = s.open("a.csv", options={"kinds": {"Date": "date"}})
    assert st["ambiguous_dates"] == ["Date"] and "month first" in st["notice"] and "Day first" in st["notice"]


def test_text_that_cannot_be_read_is_counted_and_shown_in_the_notice(tmp_path):
    (tmp_path / "t.csv").write_text("Date,Amt\n13/04/2024,1\n14/04/2024,2\nTotals,3\nTotals,4\n")
    s = Session(cwd=tmp_path, autosave=False)
    st = s.open("t.csv", options={"kinds": {"Date": "date"}})
    assert '2 values in "Date" (for example "Totals") could not be read as dates and are blank now' in st["notice"]
    (tmp_path / "n.csv").write_text("a;b\n1,5;x\n2,5;y\nTotals;z\n")
    st = s.open("n.csv", options={"kinds": {"a": "number"}})
    assert s["n"]["a"].tolist()[:2] == [1.5, 2.5] and s["n"]["a"].isna().tolist() == [False, False, True]  # a decimal comma is not lost
    assert '1 value in "a" (for example "Totals") could not be read as numbers and is blank now' in st["notice"]
    (tmp_path / "ok.csv").write_text("a,b\n1,x\n2,y\n")
    assert s.open("ok.csv", options={"kinds": {"a": "number"}})["notice"] is None


def test_iso_timestamps_with_an_offset_are_dates_on_a_plain_open(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    (tmp_path / "z.csv").write_text("ts,v\n2024-03-28T00:00:00Z,1\n2024-03-29T00:00:00Z,2\n")
    (tmp_path / "o.csv").write_text("ts,v\n2024-03-28 00:00:00+01:00,1\n2024-03-29 00:00:00+01:00,2\n")
    (tmp_path / "m.csv").write_text("ts,v\n2024-03-28 00:00:00+01:00,1\n2024-07-28 00:00:00+02:00,2\n")
    assert s.open("z.csv")["notice"] is None and str(s["z"]["ts"].dtype).endswith("UTC]")
    assert s.open("o.csv")["notice"] is None and str(s["o"]["ts"].dtype) == "datetime64[us, UTC+01:00]"
    st = s.open("m.csv")
    assert str(s["m"]["ts"].dtype).endswith("UTC]") and "different offsets" in st["notice"]
    assert s["m"]["ts"].dt.hour.tolist() == [23, 22]
    assert 'pd.to_datetime(m["ts"], errors="coerce", utc=True)' in s.script()


def test_saving_leaves_out_an_index_that_is_only_row_numbers(tmp_path):
    df = pd.DataFrame({"k": ["b", "a", "c"], "v": [2, 1, 3]}).sort_values("v", ascending=False)
    for ext in ("csv", "xlsx", "parquet"):
        code = loaders.save_code("df", df, tmp_path / f"o.{ext}", None)
        assert "index=False" in code
        exec(code, {"df": df})
        back = {"csv": pd.read_csv, "xlsx": pd.read_excel, "parquet": pd.read_parquet}[ext](tmp_path / f"o.{ext}")
        assert list(back.columns) == ["k", "v"] and back["v"].tolist() == [3, 2, 1]
    exec(loaders.save_code("df", df, tmp_path / "o.json", None), {"df": df})
    assert list(pd.read_json(tmp_path / "o.json").columns) == ["k", "v"]
    kept = {"named": df.rename_axis("id"), "text": df.set_axis(["x", "y", "z"]), "multi": df.set_index("k", append=True)}
    for name, frame in kept.items():
        assert "index=False" not in loaders.save_code("df", frame, tmp_path / "o.csv", None), name


def test_csv_with_decimal_comma_also_converts_floats_inside_general_columns(tmp_path):
    df = pd.DataFrame({"a": [1.5, 2.25, 3.0], "b": [1.5, "n/a", None], "c": ["x", "y", "z"], "d": [1, 2, 3]}).astype({"b": object})
    code = loaders.save_code("df", df, tmp_path / "o.csv", None, {"sep": ";", "decimal": ","})
    exec(code, {"df": df, "pd": pd})
    assert (tmp_path / "o.csv").read_text().splitlines() == ["a;b;c;d", "1,5;1,5;x;1", "2,25;n/a;y;2", "3,0;;z;3"]
    assert df["b"][0] == 1.5  # the sheet itself is not changed
    plain = loaders.save_code("df", df, tmp_path / "o.csv", None)
    assert "df_csv" not in plain


@pytest.mark.full
def test_the_estimate_of_loading_says_the_peak_not_only_what_stays(tmp_path):
    import subprocess
    import sys

    import numpy as np

    rng = np.random.default_rng(3)
    p = tmp_path / "wide.tsv"
    pd.DataFrame(rng.normal(300, 5, (1500, 3000)).round(1), columns=[f"g[{j}]" for j in range(3000)]).to_csv(p, sep="\t", index=False)
    est = loaders.estimate(p)
    assert est.peak() > 2.3 * est.need()  # the tokens of a wide file take as much as the frame
    code = ("import sys, pandas as pd\n"
            "hwm = lambda: int(next(l for l in open('/proc/self/status') if l.startswith('VmHWM')).split()[1]) * 1024\n"
            "open('/proc/self/clear_refs', 'w').write('5')  # the high-water mark starts again here (a child keeps its parent's)\n"
            "base = hwm()\n"
            "df = pd.read_csv(sys.argv[1], sep='\\t', low_memory=False)\n"
            "print(hwm() - base)\n")
    measured = float(subprocess.run([sys.executable, "-c", code, str(p)], capture_output=True, text=True, check=True).stdout)
    assert 0.8 * measured <= est.peak() <= 1.3 * measured, (est.peak() / 2**20, measured / 2**20)
    assert est.peak(nrows=150) < est.peak() / 5 and est.peak(columns=["g[1]"]) > 0.5 * est.peak() * 0.9  # the tokens are of every column


def test_xlsx_import_preview_names_the_other_sheets_that_are_not_plain_tables(tmp_path):
    p = tmp_path / "book.xlsx"
    with pd.ExcelWriter(p) as w:
        pd.DataFrame({"a": [1, 2], "b": [3, 4]}).to_excel(w, sheet_name="plain", index=False)
        pd.DataFrame({"a": [1, 2], "b": [3, 4]}).to_excel(w, sheet_name="notes", index=False, startrow=3)
        pd.DataFrame({"a": [5, 6], "b": [7, 8]}).to_excel(w, sheet_name="also plain", index=False)
    out = loaders.import_preview("book.xlsx", tmp_path, {})
    assert out["sheets"] == ["plain", "notes", "also plain"]
    assert out["unusual_sheets"] == ["notes"] and not out["unusual"]  # the first sheet is a plain table
    one = loaders.import_preview("book.xlsx", tmp_path, {"sheet": "notes"})
    assert one["unusual"] and "notes" not in one.get("unusual_sheets", [])  # it is the one shown, not an other


def test_the_quick_look_for_codes_agrees_with_looking_at_each_value():
    import random
    rnd = random.Random(7)
    pieces = ["0", "1", "007", "1.50", "01234", "+358401234567", "+12", "12345678901234567890", "9223372036854775808", "1234567890123456",
              "-5", "1e5", " 1", "1 ", "12\n", "١٢", "", "x", "00", "0.5", "+0", "1.", ".5", "99999999999999999999", "123456789012345678"]
    for _ in range(400):
        vals = [rnd.choice(pieces) for _ in range(rnd.randint(0, 6))] + ([None] * rnd.randint(0, 2))
        for dtype in ("str", "string[python]"):
            col = pd.Series(vals, dtype=dtype)
            assert loaders._is_code(col) == loaders._is_code_each(col.dropna(), len(col)), vals
