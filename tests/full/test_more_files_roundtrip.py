"""Save and open again, and run the recorded script by itself: nothing may change on the way."""
import itertools
import json
import os

import openpyxl
import pandas as pd
import pytest

from bamboosheet.loaders import CSV_ENCODINGS
from bamboosheet.session import Large, Session

TEXTS = ["plain", "a,b;c\td", 'say "hi"', "two\nlines", "cr\ronly", "  padded  ", "Äiti €", "NA", "None", "=1+1", "00123", "-"]


@pytest.fixture
def session(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    yield s
    s.close()


def again(folder, name) -> pd.DataFrame:
    s = Session(cwd=folder, autosave=False)
    try:
        s.open(name)
        return s[next(iter(s.frames()))]
    finally:
        s.close()


def table(session):
    session.add_code(f"t = pd.DataFrame({{'text': {TEXTS!r}, 'num': [i + 0.5 for i in range({len(TEXTS)})], "
                     f"'when': pd.date_range('2024-03-30 23:30', periods={len(TEXTS)}, freq='h')}})")
    return session["t"]


@pytest.mark.parametrize("sep, decimal, encoding", [c for c in itertools.product([",", ";", "\t", "|"], [".", ","], CSV_ENCODINGS) if c[0] != c[1]])
def test_csv_save_options_round_trip(session, sep, decimal, encoding):
    want = table(session)
    session.save_data("t", "o.csv", options={"sep": sep, "decimal": decimal, "encoding": encoding})
    got = again(session.cwd, "o.csv")
    assert got["text"].tolist() == TEXTS
    assert got["num"].tolist() == want["num"].tolist()
    assert got["when"].tolist() == want["when"].tolist()


@pytest.mark.parametrize("ext", [".json", ".parquet", ".xlsx"])
def test_other_formats_round_trip(session, ext):
    want = table(session)
    session.save_data("t", "o" + ext)
    got = again(session.cwd, "o" + ext)
    texts = [t.replace("\r", "\n") if ext == ".xlsx" else t for t in TEXTS]  # Excel files hold \n for a line break
    assert got["text"].tolist() == texts
    assert got["num"].tolist() == want["num"].tolist()
    assert got["when"].tolist() == want["when"].tolist()


FILES = {
    "trailing.csv": "id;value;\n1;2,5;\n2;3,5;\n",
    "trailing_all.tsv": "a\tb\n1\t2\t\n3\t4\t\n",
    "notes.csv": "Measured by: me\nUnits: mm\n\na,b\n1,2\n\n3,4\n",
    "quoted.csv": 'a,b\n"x\ny",1\n\nz,2\n',
    "epoch.json": json.dumps([{"date": "31/01/2020", "start_time": 1600000000, "ok": True}, {"date": "01/02/2020", "start_time": 1600000001, "ok": None}]),
    "lines.json": '{"date": "01/02/2020", "zip": "007"}\n{"date": "02/02/2020", "zip": "010"}\n',
    "numbered.json": '{"1": ["01", "02"], "2": [1, 2]}',
}


@pytest.mark.parametrize("name", FILES)
def test_the_script_alone_gives_the_sheet(session, monkeypatch, name):
    (session.cwd / name).write_text(FILES[name], encoding="utf-8")
    session.open(name)
    sheet = next(iter(session.frames()))
    monkeypatch.chdir(session.cwd)
    ns: dict = {}
    exec(session.script(), ns)
    pd.testing.assert_frame_equal(ns[sheet], session[sheet])


def test_estimate_and_preview_of_a_file_with_trailing_separators(session, monkeypatch):
    from bamboosheet import loaders

    path = session.cwd / "t.csv"
    path.write_text("a,b\n" + "1,2,\n" * 500)
    monkeypatch.setattr(loaders, "SMALL", 1)
    assert set(loaders.estimate(path).columns) == {"a", "b"}
    preview = session.import_preview("t.csv")
    assert [c["name"] for c in preview["columns"]] == ["a", "b"] and preview["rows"][0] == ["1", "2"]


def test_rows_on_disk_of_a_file_with_trailing_separators_are_the_loaded_cells(session, monkeypatch):
    from bamboosheet import loaders

    (session.cwd / "big.csv").write_text("a,b\n" + "".join(f"{i},v{i},\n" for i in range(500)))
    monkeypatch.setattr(loaders, "BIG_TEXT", 100)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 100)
    session.open("big.csv")
    assert 0 < len(session["big"]) < 500
    d, _ = session._disk("big")
    assert d.wait(10)
    got = session.disk_rows("big", 400, 402)
    assert "v400" in json.dumps(got) and "v401" in json.dumps(got)
    assert session["big"].iloc[0].tolist() == [0, "v0"]


def test_excel_codes_far_down_in_the_loaded_rows_of_a_part(session):
    book = openpyxl.Workbook()
    book.active.append(["code"])
    for i in range(2200):
        book.active.append([str(10000 + i) if i != 2150 else "00042"])
    book.save(session.cwd / "x.xlsx")
    session.open("x.xlsx", nrows=2180)
    assert session["x"]["code"].iloc[2150] == "00042"
    with pytest.raises(Large):
        session.save_data("x", "x.xlsx", overwrite=True)
    session.load_more("x", rows={"from": 2100, "to": 2200})
    assert session["x"]["code"].iloc[50] == "00042"


def test_a_utf8_script_opened_and_changed_keeps_the_persons_file_when_text_would_be_lost(session):
    text = "# %%\nimport pandas as pd\n\n# %% Data\nt = pd.DataFrame({'a': [1]})\n\n# %% [markdown] Why\n# Ähem, keep me\n"
    path = session.cwd / "mine.py"
    path.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode())
    session.load_script(path)
    session.add_code("t['b'] = 2")
    out = session._save_for_editor()
    assert os.path.basename(out["path"]) != "mine.py"
    assert path.read_bytes() == b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode()
