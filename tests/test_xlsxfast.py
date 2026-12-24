"""The Excel export writes rows as ready-made text (xlsxfast): the file must be the one openpyxl would have written."""
import datetime
import decimal
import zipfile

import numpy as np
import openpyxl
import pandas as pd
import pytest

from bamboosheet import report, xlsxfast
from bamboosheet.session import Session

pytestmark = pytest.mark.skipif(not xlsxfast._works(), reason="this openpyxl cannot take rows as text (lxml is installed)")


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def frame(n=300):
    r = np.random.default_rng(5)
    spaces = [" lead", "trail ", "  ", " nb", "x ", "tab\t", "\nnl", "ok", "a&b", "<tag>", "q\"'", "café 中", "r\rr", "#N/A", "#DIV/0!",
              "=1+1", "+5", "-x", "@me", "", "plain"]
    return pd.DataFrame({
        "int": r.integers(-10**6, 10**6, n), "int_gap": pd.array(np.where(r.random(n) < .2, None, r.integers(0, 99, n)), dtype="Int64"),
        "big": r.integers(0, 10**17, n),
        "float": r.random(n) * 1000, "float_odd": np.where(r.random(n) < .3, np.nan, r.choice([0.1 + 0.2, 1e-20, 1e300, -0.0, 123456789.123456789, np.inf, -np.inf], n)),
        "text": r.choice(spaces, n), "plain": r.choice(["a", "b", "c d"], n), "text_gap": np.where(r.random(n) < .3, None, r.choice(["x", "y y"], n)),
        "bool": r.random(n) < .5, "bool_gap": pd.array(np.where(r.random(n) < .2, None, r.random(n) < .5), dtype="boolean"),
        "date": pd.to_datetime("2020-01-01") + pd.to_timedelta(r.integers(0, 2000, n), unit="D"),
        "datetime": pd.to_datetime("2020-01-01") + pd.to_timedelta(r.integers(0, 10**7, n), unit="s"),
        "date_gap": pd.to_datetime(np.where(r.random(n) < .3, None, "2021-05-05")),
        "dur": pd.to_timedelta(r.integers(0, 10**5, n), unit="s"),
        "mixed": r.choice(np.array([1, 2.5, "x", True, None, "#REF!", " y", 10**16], dtype=object), n),
        "obj_other": [decimal.Decimal(str(i)) if i % 5 else datetime.time(1, 2, 3) for i in range(n)],
        "cat": pd.Categorical(r.choice(["u", "v"], n)),
        "empty": [None] * n,
    })


def written(tmp_path, df, name, fast, chunk=None, monkeypatch=None):
    monkeypatch.setattr(xlsxfast, "enabled", fast)
    if chunk:
        monkeypatch.setattr(report, "CHUNK", chunk)
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"data": df})
    s.export_xlsx(name, steps=False)
    return tmp_path / name


def cells(path):
    ws = openpyxl.load_workbook(path)["data"]
    return [[(c.value, c.data_type, c.number_format, c.font.b, c.quotePrefix, c.alignment.horizontal) for c in row] for row in ws.iter_rows()]


@pytest.mark.parametrize("chunk", [None, 7])
def test_same_cells_and_same_sheet_text_as_openpyxl(tmp_path, monkeypatch, chunk):
    df = frame()
    new = written(tmp_path, df, "new.xlsx", True, chunk, monkeypatch)
    old = written(tmp_path, df, "old.xlsx", False, chunk, monkeypatch)
    assert cells(new) == cells(old)
    a, b = zipfile.ZipFile(new), zipfile.ZipFile(old)
    assert a.namelist() == b.namelist()
    assert a.read("xl/worksheets/sheet1.xml") == b.read("xl/worksheets/sheet1.xml")
    assert a.read("xl/styles.xml") == b.read("xl/styles.xml")


def test_the_text_path_was_really_used(tmp_path, monkeypatch):
    calls = []
    real = xlsxfast.column
    monkeypatch.setattr(xlsxfast, "column", lambda *a: calls.append(1) or real(*a))
    written(tmp_path, pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}), "n.xlsx", True, None, monkeypatch)
    assert calls


def test_a_column_it_cannot_write_goes_the_old_way_and_the_rest_stays(tmp_path, monkeypatch):
    df = pd.DataFrame({"a": range(50), "b": [decimal.Decimal(i) for i in range(50)], "c": ["#NAME?"] * 50})
    new = written(tmp_path, df, "new.xlsx", True, 20, monkeypatch)
    old = written(tmp_path, df, "old.xlsx", False, 20, monkeypatch)
    assert cells(new) == cells(old)


def test_without_support_the_old_way_is_used(tmp_path, monkeypatch):
    monkeypatch.setattr(xlsxfast, "_ok", False)
    df = frame(30)
    new = written(tmp_path, df, "new.xlsx", True, None, monkeypatch)
    monkeypatch.setattr(xlsxfast, "_ok", None)
    old = written(tmp_path, df, "old.xlsx", False, None, monkeypatch)
    assert cells(new) == cells(old)


def test_openpyxl_is_put_back_after_a_save_that_fails():
    import openpyxl.worksheet._writer as module
    own = module.write_cell
    with pytest.raises(ZeroDivisionError), xlsxfast.faster_cells():
        1 / 0
    assert module.write_cell is own


def test_to_excel_writes_the_same_file_with_the_quick_cells(tmp_path):
    df = frame(200).drop(columns=["obj_other", "dur", "empty", "mixed"])
    df["when"] = df["datetime"].dt.tz_localize(None)
    import openpyxl.worksheet._writer as module
    own = module.write_cell
    df.to_excel(tmp_path / "old.xlsx")
    with xlsxfast.faster_cells() as on, xlsxfast.faster_cells():  # two saves at once
        assert on and module.write_cell is not own
        df.to_excel(tmp_path / "new.xlsx")
    assert module.write_cell is own  # openpyxl is left as it was: a notebook uses it too
    old, new = zipfile.ZipFile(tmp_path / "old.xlsx"), zipfile.ZipFile(tmp_path / "new.xlsx")
    assert old.namelist() == new.namelist()
    for name in old.namelist():
        if name != "docProps/core.xml":  # has the time it was written
            assert old.read(name) == new.read(name), name


def test_a_wide_sheet_is_written_in_blocks_of_a_limited_number_of_cells(tmp_path, monkeypatch):
    """Every cell of a block is a string in memory: 20,000 rows of 15,000 columns at once would need tens of gigabytes."""
    df = pd.DataFrame(np.arange(60 * 50).reshape(60, 50), columns=[f"c{i}" for i in range(50)])
    df["c3"] = "a & b"
    old = written(tmp_path, df, "old.xlsx", False, None, monkeypatch)
    blocks, real = [], xlsxfast.rows
    monkeypatch.setattr(xlsxfast, "rows", lambda cells, first: blocks.append((len(cells[0]), len(cells))) or real(cells, first))
    monkeypatch.setattr(report, "CELLS", 400)
    new = written(tmp_path, df, "new.xlsx", True, None, monkeypatch)
    assert len(blocks) == 8 and sum(r for r, _ in blocks) == 60 and max(r * c for r, c in blocks) <= 400
    assert zipfile.ZipFile(new).read("xl/worksheets/sheet1.xml") == zipfile.ZipFile(old).read("xl/worksheets/sheet1.xml")
    blocks.clear()
    monkeypatch.setattr(report, "CELLS", 10)  # fewer than one row has: still a row at a time
    written(tmp_path, df, "rows.xlsx", True, None, monkeypatch)
    assert [r for r, _ in blocks] == [1] * 60
