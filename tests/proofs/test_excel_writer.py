"""EVERY CASE up to a size: the quick ways to write an Excel file give the file that openpyxl and pandas give.

All columns of 1 to 3 cells out of values of every kind there is a rule for, and every character up to U+3000 as the first, the only, a
middle and the last one of a text (what the writer treats apart, spaces and signs of XML, is all below that).
The files are the same to the byte, but for one thing in the export: the styles may be numbered in another order. There every cell is
compared with the style it points to.
"""

import io
import itertools
import re
import zipfile

import numpy as np
import pandas as pd
import pytest
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import column_index_from_string

from bamboosheet import xlsxfast, xlsxsave
from bamboosheet.session import Session

pytestmark = pytest.mark.skipif(not xlsxfast._works(), reason="this openpyxl cannot take rows as text (lxml is installed)")

VALUES = [None, 0, -7, 10**16, 1.5, -0.0, 0.1 + 0.2, 1e300, float("inf"), float("nan"), True, False, "", " ", "a", " a", "a\n", "a & b", "<b>", "=1+1", "=", "#N/A", "007",
          pd.Timestamp("2024-02-29"), pd.Timestamp("2024-02-29 12:30:45.5"), pd.Timedelta("1h")]
CHARACTERS = [chr(i) for i in range(1, 0x3000) if not ILLEGAL_CHARACTERS_RE.match(chr(i))]


def parts(path):
    z = zipfile.ZipFile(path)
    return {n: z.read(n) for n in z.namelist() if n != "docProps/core.xml"}  # that one has the time in it


def with_styles(files):
    """The files with each cell's style written out in place of its number."""
    styles = files.pop("xl/styles.xml").decode()
    formats = dict(re.findall(r'<numFmt numFmtId="(\d+)" formatCode="([^"]*)"', styles))
    look = re.findall(r"<xf .*?(?:/>(?!<alignment|<protection)|</xf>)", re.search(r"<cellXfs.*?</cellXfs>", styles, re.S)[0])
    look = [re.sub(r'numFmtId="(\d+)"', lambda m: "format " + formats.get(m[1], m[1]), x) for x in look]
    return {n: re.sub(r'(<c r="\w+") s="(\d+)"', lambda m: f"{m[1]} {look[int(m[2])]}", x.decode()) if "worksheets/" in n else x for n, x in files.items()}


def tables(size):
    """Every column of that many values, side by side in tables of 500 columns."""
    columns = list(itertools.product(VALUES if size < 3 else VALUES[::2], repeat=size))
    for i in range(0, len(columns), 500):
        yield pd.DataFrame({f"c{j}": pd.Series(list(c), dtype=object) for j, c in enumerate(columns[i:i + 500])})


def characters():
    return pd.DataFrame({"alone": CHARACTERS, "first": [c + "x" for c in CHARACTERS], "last": ["x" + c for c in CHARACTERS], "middle": [f"x{c}x" for c in CHARACTERS]})


def export(df, tmp_path, monkeypatch, quick):
    """The file, and the columns that the quick writer left to openpyxl."""
    left, column = set(), xlsxfast.column

    def spy(vals, letter, *rest):
        got = column(vals, letter, *rest)
        if got is None:
            left.add(column_index_from_string(letter) - 1)
        return got

    with monkeypatch.context() as m:
        m.setattr(xlsxfast, "enabled", quick)
        m.setattr(xlsxfast, "column", spy)
        s = Session(cwd=tmp_path, autosave=False)
        s.add_frames({"data": df})
        s.export_xlsx("x.xlsx", steps=False, overwrite=True)
    return with_styles(parts(tmp_path / "x.xlsx")), left


def same_export(df, tmp_path, monkeypatch):
    """One column with an odd cell sends all of them the old way: those are taken out first. How many columns went the quick way."""
    odd = export(df, tmp_path, monkeypatch, True)[1]
    simple = df.iloc[:, [i for i in range(df.shape[1]) if i not in odd]]
    quick, left = export(simple, tmp_path, monkeypatch, True)
    assert not left and quick == export(simple, tmp_path, monkeypatch, False)[0]
    return simple.shape[1]


@pytest.mark.parametrize("size", [1, 2, 3])
def test_the_export_of_every_small_column(size, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    done = [(same_export(df, tmp_path, monkeypatch), df.shape[1]) for df in tables(size)]
    assert sum(q for q, _ in done) > sum(n for _, n in done) / 3, done


def test_the_export_of_every_character(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert same_export(characters(), tmp_path, monkeypatch) == 4


def same_save(df, tmp_path, index=False):
    """True when it was written the quick way; then the file is that of pandas."""
    if not xlsxsave.save(df, tmp_path / "quick.xlsx", index):
        return False
    plain = io.BytesIO()
    df.to_excel(plain, index=index)
    assert parts(tmp_path / "quick.xlsx") == parts(plain), df
    return True


def test_saving_every_small_column(tmp_path):
    quick = 0
    for size in (1, 2):
        kept = []
        for df in tables(size):
            for c in df:  # one cell that is not handled leaves the whole sheet to pandas: such columns are taken out first
                if xlsxsave.save(df[[c]], tmp_path / "one.xlsx", False):
                    kept.append(df[c].rename(f"{len(kept)}"))
        quick += len(kept)
        assert same_save(pd.concat(kept, axis=1), tmp_path) and same_save(pd.concat(kept, axis=1), tmp_path, index=True)
    assert quick > 300


def test_saving_every_character(tmp_path):
    df = characters()
    fine = df[df["first"].ne("=x")]  # a formula is left to pandas
    assert same_save(fine, tmp_path)


@pytest.mark.parametrize("dtype", ["int8", "uint8", "int64", "uint64", "float32", "float64", "Int64", "Float64", "bool", "boolean", "str", "category", "datetime64[s]", "datetime64[ms]",
                                   "datetime64[us]", "datetime64[ns]", "timedelta64[s]", "timedelta64[ns]"])
def test_saving_every_type_of_column(dtype, tmp_path):
    values = {"i": [0, 1, 127], "u": [0, 1, 127], "I": [0, None, -5], "f": [0.0, np.nan, 1.5, -np.inf], "F": [0.5, None], "b": [True, False], "s": [None, "a", " a"], "c": [None, "a", "b"],
              "d": [None, "2024-02-29", "1900-01-01", "1999-12-31 23:59:59"], "t": [None, 0, 86399, -1]}["b" if dtype.startswith("bool") else dtype[0]]
    if dtype == "boolean":
        values = [*values, None]
    for column in lists_of_three(values):
        a = pd.to_datetime(pd.Series(column), format="ISO8601") if dtype[0] == "d" else pd.to_timedelta(pd.Series(column, dtype="float64"), unit="s") if dtype[0] == "t" else pd.Series(column, dtype=object if dtype == "category" else None)
        try:
            df = pd.DataFrame({"a": a.astype(dtype)})
        except (TypeError, ValueError):
            continue
        assert same_save(df, tmp_path), column


def lists_of_three(values):
    return [list(c) for n in (1, 2, 3) for c in itertools.product(values, repeat=n)]
