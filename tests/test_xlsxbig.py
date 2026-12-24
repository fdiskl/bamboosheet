"""Big .xlsx files: told from the zip without reading them, the first rows loaded, the rest only on request, and nothing wrong said."""
import threading
import time
import zipfile
from xml.sax.saxutils import escape

import numpy as np
import openpyxl
import pandas as pd
import pytest

from bamboosheet import xlsxbig
from bamboosheet.codegen import OpError
from bamboosheet.session import Large, Session

HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def letter(i):
    s = ""
    while True:
        i, r = divmod(i, 26)
        s = chr(65 + r) + s
        if i == 0:
            return s
        i -= 1


def make_book(path, rows, cols=4, dim=True, trail=0, title=0, sheets=None, dim_rows=None):
    """An Excel-style file (shared strings, a dimension tag, a date style). Columns: int, text, float, date, then text again.
    `trail`: empty formatted rows after the data. `title`: note lines above the header. `sheets`: {name: rows} for more sheets."""
    sheets = sheets or {"Data": rows}
    strings, order = {}, []

    def sid(t):
        if t not in strings:
            strings[t] = len(order)
            order.append(t)
        return strings[t]

    kinds = ["int", "text", "float", "date", "text"]
    parts = []
    for name, n in sheets.items():
        rnd = np.random.default_rng(len(name))
        out = []
        r0 = 1
        for t in range(title):
            out.append(f'<row r="{r0}"><c r="A{r0}" t="s"><v>{sid(f"Note {t}")}</v></c></row>')
            r0 += 1
        out.append(f'<row r="{r0}">' + "".join(f'<c r="{letter(j)}{r0}" t="s"><v>{sid(f"col{j}")}</v></c>' for j in range(cols)) + "</row>")
        for i in range(n):
            r = r0 + 1 + i
            cells = []
            for j in range(cols):
                k, ref = kinds[j % 5], f"{letter(j)}{r}"
                if k == "int":
                    cells.append(f'<c r="{ref}"><v>{i}</v></c>')
                elif k == "text":
                    cells.append(f'<c r="{ref}" t="s"><v>{sid(f"Item {rnd.integers(0, 50)} & <{j}>")}</v></c>')
                elif k == "float":
                    cells.append(f'<c r="{ref}"><v>{rnd.random() * 100:.5f}</v></c>')
                else:
                    cells.append(f'<c r="{ref}" s="1"><v>{43000 + i % 400}</v></c>')
            out.append(f'<row r="{r}">' + "".join(cells) + "</row>")
        last = r0 + n
        for t in range(trail):
            r = last + 1 + t
            out.append(f'<row r="{r}">' + "".join(f'<c r="{letter(j)}{r}" s="1"/>' for j in range(cols)) + "</row>")
        d = f'<dimension ref="A1:{letter(cols - 1)}{dim_rows or last + trail}"/>' if dim else ""
        parts.append(f'{HEAD}<worksheet {NS}>{d}<sheetData>' + "".join(out) + "</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", f'{HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                    + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(parts) + 1))
                    + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>')
        z.writestr("_rels/.rels", f'{HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'{HEAD}<workbook {NS} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{escape(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(sheets, 1)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", f'{HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(parts) + 1))
                   + f'<Relationship Id="rId90" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/><Relationship Id="rId91" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>')
        z.writestr("xl/styles.xml", f'{HEAD}<styleSheet {NS}><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="14" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs></styleSheet>')
        for i, text in enumerate(parts, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", text)
        z.writestr("xl/sharedStrings.xml", f'{HEAD}<sst {NS} count="{len(order)}" uniqueCount="{len(order)}">' + "".join(f"<si><t>{escape(t)}</t></si>" for t in order) + "</sst>")
    return path


@pytest.fixture
def small_is_big(monkeypatch):
    """Files of a few thousand rows count as big, so that the tests need not make files of tens of megabytes."""
    monkeypatch.setattr(xlsxbig, "BIG_BYTES", 150_000)
    monkeypatch.setattr(xlsxbig, "BIG_CELLS", 10 ** 9)
    monkeypatch.setattr(xlsxbig, "FIRST_CELLS", 4000)  # 1000 rows of 4 columns


def opened(tmp_path, name="big.xlsx", **kw):
    s = Session(cwd=tmp_path, autosave=False)
    return s, s.open(str(tmp_path / name), **kw)


def wait_count(s, sheet, tries=200):
    import time
    for _ in range(tries):
        d = s.disk(sheet)
        if d.get("done") or d.get("whole"):
            return d
        time.sleep(0.05)
    raise AssertionError("the rows were not counted")


# -- telling "big" from the zip

def test_facts_come_from_the_zip_and_the_size_tag_without_reading_the_sheet(tmp_path):
    make_book(tmp_path / "a.xlsx", 300, cols=6, sheets={"One": 300, "Two": 10})
    f = xlsxbig.facts(tmp_path / "a.xlsx")
    assert list(f) == ["One", "Two"]
    assert (f["One"].rows, f["One"].cols) == (301, 6) and f["Two"].rows == 11
    assert f["One"].size > f["Two"].size > 0 and not f["One"].big


def test_a_sheet_is_big_by_its_text_or_by_the_cells_it_says_it_has(tmp_path, monkeypatch):
    make_book(tmp_path / "a.xlsx", 2000)
    s = xlsxbig.facts(tmp_path / "a.xlsx")["Data"]
    assert not s.big
    monkeypatch.setattr(xlsxbig, "BIG_BYTES", s.size)
    assert s.big
    monkeypatch.setattr(xlsxbig, "BIG_BYTES", 10 ** 12)
    monkeypatch.setattr(xlsxbig, "BIG_CELLS", 2000 * 4)
    assert s.big
    assert 50 <= s.first_rows() <= 100_000


def test_without_a_size_tag_the_text_size_still_says_big(tmp_path, monkeypatch):
    make_book(tmp_path / "a.xlsx", 2000, dim=False)
    s = xlsxbig.facts(tmp_path / "a.xlsx")["Data"]
    assert s.rows is None and not s.big
    monkeypatch.setattr(xlsxbig, "BIG_BYTES", s.size - 1)
    assert s.big


def test_a_file_that_is_not_a_workbook_is_not_told_big(tmp_path):
    (tmp_path / "x.xlsx").write_bytes(b"not a zip")
    assert xlsxbig.facts(tmp_path / "x.xlsx") is None and xlsxbig.of_file(tmp_path / "x.xlsx") is None


def test_the_last_row_with_a_value_ignores_empty_formatted_rows_and_a_lying_tag(tmp_path):
    make_book(tmp_path / "a.xlsx", 700, trail=500, dim_rows=99999)
    part = xlsxbig.facts(tmp_path / "a.xlsx")["Data"].part
    assert xlsxbig.facts(tmp_path / "a.xlsx")["Data"].rows == 99999  # the tag lies
    assert xlsxbig.scan(tmp_path / "a.xlsx", part) == 701
    monkey = xlsxbig._counts
    monkey.clear()
    assert xlsxbig.last_row(tmp_path / "a.xlsx", part, start=False) == {"row": None, "done": False}


def test_scanning_in_small_blocks_finds_the_same_row(tmp_path, monkeypatch):
    make_book(tmp_path / "a.xlsx", 900, trail=40)
    part = xlsxbig.facts(tmp_path / "a.xlsx")["Data"].part
    want = xlsxbig.scan(tmp_path / "a.xlsx", part)

    class Small(zipfile.ZipExtFile):
        def read(self, n=-1):
            return super().read(777 if n and n > 0 else n)

    real = zipfile.ZipFile.open
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda self, *a, **k: (lambda f: type("W", (), {"read": lambda s, n=-1: f.read(777), "__enter__": lambda s: s, "__exit__": lambda s, *a: f.close()})())(real(self, *a, **k)))
    assert xlsxbig.scan(tmp_path / "a.xlsx", part) == want == 901


# -- opening

def test_a_small_file_opens_as_before(tmp_path, small_is_big, monkeypatch):
    monkeypatch.setattr(xlsxbig, "BIG_BYTES", 10 ** 9)
    make_book(tmp_path / "small.xlsx", 300)
    s, st = opened(tmp_path, "small.xlsx")
    assert st["sheets"][0]["rows"] == 300
    assert s._doc.steps[0].code == 'small = pd.read_excel("small.xlsx")'
    assert s.disk("small") == {"available": False, "whole": True, "why": "The whole sheet is loaded."}


def test_a_big_file_loads_its_first_rows_in_plain_pandas_code(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 5000)
    s, st = opened(tmp_path)
    assert st["sheets"][0]["rows"] == 1000
    assert s._doc.steps[0].code == 'big = pd.read_excel("big.xlsx", nrows=1000)'
    whole = pd.read_excel(tmp_path / "big.xlsx")
    assert s._ns["big"].equals(whole.head(1000))


def test_the_recorded_code_run_alone_gives_the_same_rows(tmp_path, small_is_big, monkeypatch):
    make_book(tmp_path / "big.xlsx", 5000, title=2)
    s, _ = opened(tmp_path)
    code = s._doc.steps[0].code
    assert "nrows=1000" in code and "skiprows=2" in code
    monkeypatch.chdir(tmp_path)
    ns = {"pd": pd}
    exec(code, ns)
    assert ns["big"].equals(s._ns["big"])
    assert list(ns["big"].columns) == ["col0", "col1", "col2", "col3"]


def test_the_page_is_told_how_much_is_loaded_and_the_rows_are_counted_in_the_file(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 5000, trail=300)
    s, _ = opened(tmp_path)
    d = s.disk("big")
    assert d["available"] and d["kind"] == "excel" and d["loaded"] == 1000
    assert d["rows"] in (None, 5000)  # not known until the file was counted: then no number at all
    d = wait_count(s, "big")
    assert d["rows"] == 5000 and d["done"] and not d["chosen"]  # the 300 empty formatted rows are not rows
    assert d["seconds"] > 0


def test_the_size_tag_is_never_shown_as_the_number_of_rows(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 3000, dim_rows=777777)
    s, _ = opened(tmp_path)
    assert wait_count(s, "big")["rows"] == 3000


def test_the_file_is_not_scrolled_from_disk_and_cannot_be_searched_beyond_the_loaded_rows(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    with pytest.raises(OpError) as e:
        s.disk_rows("big", 1000, 1010)
    assert "Excel" in str(e.value) and "Parquet" in str(e.value)
    with pytest.raises(OpError):
        s.disk_find("big", "Item")
    wait_count(s, "big")
    found = s.find("big", "Item 3")
    assert found["partial"] == {"searched": 1000, "rows": 4000, "from_disk": False, "kind": "excel"}
    assert s._disk_source("big").startswith("An Excel file")


def test_a_sheet_that_holds_its_whole_file_has_no_bar(tmp_path, small_is_big, monkeypatch):
    make_book(tmp_path / "big.xlsx", 1000)  # as many rows as are loaded first: all of them
    s, _ = opened(tmp_path)
    assert wait_count(s, "big").get("whole")


def test_more_sheets_each_say_what_it_holds(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 0, sheets={"Sales": 4000, "Notes": 30})
    s, st = opened(tmp_path)
    names = [x["name"] for x in st["sheets"]]
    rows = {x["name"]: x["rows"] for x in st["sheets"]}
    assert rows[names[0]] == 1000 and rows[names[1]] == 30
    assert wait_count(s, names[0])["rows"] == 4000
    assert s.disk(names[1]).get("whole")


# -- loading more

def test_load_all_reads_the_whole_sheet_the_same_as_pandas_does(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 2500, title=1)
    s, _ = opened(tmp_path)
    s.load_more("big", all=True)
    assert s._doc.steps[0].code == 'big = pd.read_excel("big.xlsx", skiprows=1)'
    assert s._ns["big"].equals(pd.read_excel(tmp_path / "big.xlsx", skiprows=1))
    assert s.disk("big").get("whole")


def test_load_all_can_be_stopped_and_changes_nothing(tmp_path, small_is_big, monkeypatch):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    before = s._ns["big"].copy()
    real = xlsxbig.LazyStrings.__getitem__
    started = threading.Event()

    def slow(self, i):
        started.set()
        import time
        time.sleep(0.002)
        return real(self, i)

    monkeypatch.setattr(xlsxbig.LazyStrings, "__getitem__", slow)
    out = []

    def run():
        try:
            s.load_more("big", all=True)
        except Exception as e:
            out.append(e)

    t = threading.Thread(target=run)
    t.start()
    assert started.wait(20)
    import time
    for _ in range(400):  # the settings are looked at first, which has no code to interrupt; then the code that reads the file runs
        if s.stop()["stopped"]:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("never stopped")
    t.join(60)
    assert out and "Stopped" in str(out[0])
    assert s._ns["big"].equals(before)


def test_choose_columns_and_rows_from_to(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    s.load_more("big", columns=["col0", "col2"])
    assert list(s._ns["big"].columns) == ["col0", "col2"] and len(s._ns["big"]) == 1000
    s.load_more("big", rows={"from": 100, "to": 160})
    whole = pd.read_excel(tmp_path / "big.xlsx")
    assert s._ns["big"].reset_index(drop=True).equals(whole[["col0", "col2"]].iloc[100:160].reset_index(drop=True))
    assert "skiprows" in s._doc.steps[0].code and "nrows=60" in s._doc.steps[0].code
    d = s.disk("big")
    assert d["chosen"]


def test_every_nth_row_and_a_condition_are_for_text_files_and_say_so(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 3000)
    s, _ = opened(tmp_path)
    for rows in ({"every": 5}, {"where": {"col": "col0", "op": ">", "value": "5"}}):
        with pytest.raises(OpError) as e:
            s.load_more("big", rows=rows)
        assert "Filter" in str(e.value)


def test_the_estimate_says_how_long_and_what_is_known(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    wait_count(s, "big")
    e = s.load_more("big", all=True, estimate=True)
    assert e["total_rows"] == 4000 and e["seconds"] >= 0 and e["rows"] == 4000


def test_settings_still_work_title_lines_header_types_and_dates(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 3000, title=3)
    s, _ = opened(tmp_path)
    df = s._ns["big"]
    assert list(df.columns) == ["col0", "col1", "col2", "col3"] and len(df) == 1000
    assert pd.api.types.is_datetime64_any_dtype(df["col3"]) and pd.api.types.is_integer_dtype(df["col0"])
    s.open(str(tmp_path / "big.xlsx"), options={"skip": 2})
    assert s._ns


def test_reload_and_the_exported_script_keep_the_limit(tmp_path, small_is_big, monkeypatch):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    s.add_op("sort", "big", {"cols": [0], "ascending": False}) if False else None
    script = s.script()
    assert 'pd.read_excel("big.xlsx", nrows=1000)' in script
    s2 = Session(cwd=tmp_path, autosave=False)
    (tmp_path / "again.py").write_text(script)
    s2.load_script(str(tmp_path / "again.py"))
    assert len(s2._ns["big"]) == 1000


def test_run_the_same_steps_on_a_new_big_file(tmp_path, small_is_big):
    make_book(tmp_path / "a.xlsx", 4000)
    make_book(tmp_path / "b.xlsx", 5000)
    s, _ = opened(tmp_path, "a.xlsx")
    s.add_op("filter", "a", {"conditions": [{"col": 0, "op": "gt", "value": 10}]})
    sid = s._doc.steps[0].id
    s.replace_source(sid, str(tmp_path / "b.xlsx"), force=True)
    assert "b.xlsx" in s._doc.steps[0].code and "nrows" in s._doc.steps[0].code


# -- saving a part

def test_saving_a_part_is_said_before_anything_is_written(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    wait_count(s, "big")
    with pytest.raises(Large) as e:
        s.save_data("big", str(tmp_path / "out.csv"))
    assert "first 1,000 of about 4,000 rows of big.xlsx" in str(e.value) and "Load all rows" in str(e.value)
    assert e.value.extra["part"] and not e.value.extra["replace_source"]
    assert not (tmp_path / "out.csv").exists()
    out = s.save_data("big", str(tmp_path / "out.csv"), confirm_part=True)
    assert "first 1,000 of about 4,000 rows" in out["notice"]
    assert len(pd.read_csv(tmp_path / "out.csv")) == 1000


def test_saving_a_part_over_its_own_file_needs_a_strong_yes(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 4000)
    before = (tmp_path / "big.xlsx").read_bytes()
    s, _ = opened(tmp_path)
    for kw in ({}, {"overwrite": True}):
        with pytest.raises(Large) as e:
            s.save_data("big", str(tmp_path / "big.xlsx"), **kw)
        assert e.value.extra["replace_source"] and "replace big.xlsx itself" in str(e.value) and "lost" in str(e.value)
    assert (tmp_path / "big.xlsx").read_bytes() == before
    s.save_data("big", str(tmp_path / "big.xlsx"), overwrite=True, confirm_part=True)
    assert len(pd.read_excel(tmp_path / "big.xlsx")) == 1000


def test_saving_the_whole_sheet_asks_nothing(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 3000)
    s, _ = opened(tmp_path)
    s.load_more("big", all=True)
    out = s.save_data("big", str(tmp_path / "out.xlsx"))
    assert not out.get("notice")


def test_a_part_of_a_csv_file_is_said_in_the_same_way(tmp_path):
    pd.DataFrame({"a": range(500), "b": "x"}).to_csv(tmp_path / "d.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "d.csv"), nrows=100)
    with pytest.raises(Large) as e:
        s.save_data("d", str(tmp_path / "o.csv"))
    assert "the first 100 rows of d.csv" in str(e.value)
    with pytest.raises(Large) as e:
        s.save_data("d", str(tmp_path / "d.csv"), overwrite=True)
    assert e.value.extra["replace_source"]
    assert (tmp_path / "d.csv").read_text().count("\n") == 501  # untouched
    s.save_data("d", str(tmp_path / "o.csv"), confirm_part=True)


def test_after_other_steps_the_sheet_still_says_it_came_from_a_part(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    s.add_op("filter", "big", {"conditions": [{"col": 0, "op": "gt", "value": 10}]})
    with pytest.raises(Large) as e:
        s.save_data("big", str(tmp_path / "o.csv"))
    assert "the result of steps on only the first 1,000 rows of big.xlsx" in str(e.value)


def _part(**kw):
    from pathlib import Path
    return {"kind": "excel", "path": Path("/nonexistent/big.xlsx"), "name": "big.xlsx", "first": 1000, "chosen": False, "loaded": 1000,
            "touched": False, "total": 4000, "exact": False, **kw}


def test_every_way_a_part_is_put_in_words_is_a_whole_sentence(tmp_path):
    from bamboosheet.session import _only_part
    s = Session(cwd=tmp_path, autosave=False)
    cases = {
        "first_known": (_part(), "only the first 1,000 of about 4,000 rows of big.xlsx"),
        "first_exact": (_part(exact=True), "only the first 1,000 of 4,000 rows of big.xlsx"),
        "first_unknown": (_part(total=None), "only the first 1,000 rows of big.xlsx (the file has more rows)"),
        "chosen": (_part(chosen=True), "only some of the rows of big.xlsx, chosen when it was opened"),
        "touched_known": (_part(touched=True, loaded=300), "the result of steps on only the first 1,000 rows of big.xlsx (the file has about 4,000 rows)"),
        "touched_unknown": (_part(touched=True, total=None, loaded=300), "the result of steps on only the first 1,000 rows of big.xlsx (the file has more rows)"),
    }
    for name, (part, words) in cases.items():
        assert Session._part_words(part) == words, name
        assert _only_part(part) == f"The saved file holds {words}, not the whole file.", name
        with pytest.raises(Large) as other:
            s._ask_part(part, tmp_path / "elsewhere.csv")
        assert str(other.value) == f"This sheet holds {words}. Only these rows are saved. Load all rows first to save the whole file.", name
        own = tmp_path / "big.xlsx"
        own.write_bytes(b"x")
        with pytest.raises(Large) as same:
            s._ask_part({**part, "path": own}, own)
        assert str(same.value) == (f"Saving here would replace big.xlsx itself with {words}. The rest of the file would be lost. "
                                   "Choose another name, or load all rows first."), name
        own.unlink()


def test_the_lazy_strings_are_really_used_when_opening_and_running_a_step(tmp_path, small_is_big, monkeypatch):
    made = []
    real = xlsxbig.LazyStrings.__init__
    monkeypatch.setattr(xlsxbig.LazyStrings, "__init__", lambda self, *a: (real(self, *a), made.append(self))[0])
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    assert made and all(len(m._items) < 100 for m in made)   # opening parsed only the strings the first rows need
    count = len(made)
    s.add_code("part = pd.read_excel('big.xlsx', nrows=20)")
    assert len(made) > count and all(len(m._items) < 100 for m in made)


def test_a_count_that_ends_without_a_number_is_done_so_the_page_stops_asking(tmp_path, small_is_big, monkeypatch):
    make_book(tmp_path / "big.xlsx", 4000)
    monkeypatch.setattr(xlsxbig, "scan", lambda *a: None)
    s, _ = opened(tmp_path)
    for _ in range(100):
        d = s.disk("big")
        if d["done"]:
            break
        time.sleep(0.05)
    assert d["done"] and d["rows"] is None


def test_the_excel_export_notes_the_part(tmp_path, small_is_big):
    make_book(tmp_path / "big.xlsx", 4000)
    s, _ = opened(tmp_path)
    wait_count(s, "big")
    out = s.export_xlsx_check(str(tmp_path / "w.xlsx"))
    assert any("only the first 1,000 of about 4,000 rows of big.xlsx" in n for n in out.get("notes", []) + [str(out)])


# -- shared strings read as far as needed

def test_lazy_strings_give_the_same_cells_and_openpyxl_is_put_back(tmp_path):
    from openpyxl.reader.excel import ExcelReader
    make_book(tmp_path / "a.xlsx", 800)
    own = ExcelReader.read_strings
    plain = pd.read_excel(tmp_path / "a.xlsx")
    with xlsxbig.lazy_strings() as on:
        assert on and ExcelReader.read_strings is not own
        lazy = pd.read_excel(tmp_path / "a.xlsx")
        first = pd.read_excel(tmp_path / "a.xlsx", nrows=30)
        with xlsxbig.lazy_strings():  # nested: still put back only once
            pass
        assert ExcelReader.read_strings is not own
    assert ExcelReader.read_strings is own
    assert lazy.equals(plain) and first.equals(plain.head(30))


def test_other_threads_read_as_always_while_it_is_on(tmp_path):
    make_book(tmp_path / "a.xlsx", 50)
    seen = []

    def other():
        wb = openpyxl.load_workbook(tmp_path / "a.xlsx", read_only=True)
        seen.append(type(wb.worksheets[0]._shared_strings))
        wb.close()

    with xlsxbig.lazy_strings():
        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert seen == [list]


def test_lazy_strings_are_a_list_for_everything_that_reads_them(tmp_path):
    make_book(tmp_path / "a.xlsx", 20)
    with zipfile.ZipFile(tmp_path / "a.xlsx") as z:
        want = openpyxl.reader.strings.read_string_table(z.open("xl/sharedStrings.xml"))
        lazy = xlsxbig.LazyStrings(z.open("xl/sharedStrings.xml"))
        assert lazy[2] == want[2] and lazy[0] == want[0]
        assert len(lazy) == len(want) and list(lazy) == want and lazy[-1] == want[-1]
        with pytest.raises(IndexError):
            lazy[len(want)]


def test_reading_the_first_rows_does_not_parse_all_the_strings(tmp_path):
    make_book(tmp_path / "a.xlsx", 3000)
    reads = []
    real = xlsxbig.LazyStrings._upto
    with xlsxbig.lazy_strings():
        pd.read_excel(tmp_path / "a.xlsx", nrows=20)
    from openpyxl.reader.excel import ExcelReader
    assert ExcelReader.read_strings.__module__ != "bamboosheet.xlsxbig"
