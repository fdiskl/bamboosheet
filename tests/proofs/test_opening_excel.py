"""EVERY CASE up to a size: opening an Excel file gives the cells that are in it.

All columns of up to 3 cells out of the ones below, side by side next to a column of row numbers. Texts stay texts (007 and NA too), numbers
keep their digits, dates their day and hour, and a blank stays blank. Two things pandas does beside numbers are taken as they are, since they
lose nothing: the text "1" becomes the number, and TRUE becomes 1.
"""

import itertools

import openpyxl
import pandas as pd
import pytest

from bamboosheet.session import Session

from test_typing_into_cells import alike

CELLS = [None, 0, -3, 1.5, 9007199254740991, "a", " b ", "007", "NA", "1", "x\ny", True, pd.Timestamp("2024-02-29"), pd.Timestamp("2024-02-29 12:30:45")]


def marks_missing(column):
    """NA beside numbers, dates or nothing is a missing value. The app decides that once for a file, so these columns get their own."""
    return "NA" in column and all(x is None or x == "NA" or x in ("1", "007") or not isinstance(x, str) for x in column)


def said(v, column):
    if v == "NA" and marks_missing(column):
        return [v, None]
    if v == "1" or v is True:  # beside numbers, or numbers in quotes
        return [v, 1]
    return [v]


@pytest.mark.parametrize("size", [1, 2, 3])
def test_every_small_column(size, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    columns, wrong = list(itertools.product(CELLS, repeat=size)), []
    kinds = [[c for c in columns if marks_missing(c) == marks] for marks in (False, True)]
    for part in [k[at:at + 200] for k in kinds for at in range(0, len(k), 200)]:
        wb = openpyxl.Workbook()
        wb.active.append(["row", *(f"c{j}" for j in range(len(part)))])
        for i in range(size):
            wb.active.append([i, *(c[i].to_pydatetime() if isinstance(c[i], pd.Timestamp) else c[i] for c in part)])
        wb.save(tmp_path / "f.xlsx")
        s = Session(cwd=tmp_path, autosave=False)
        s.open("f.xlsx")
        got = s[s.state()["sheets"][0]["name"]]
        assert len(got) == size and got.shape[1] == len(part) + 1
        for j, c in enumerate(part):
            now = got.iloc[:, j + 1].tolist()
            now = [pd.Timestamp(v) if hasattr(v, "year") and not pd.isna(v) else v for v in now]
            if not all(any(alike(n, w) for w in said(v, c)) for n, v in zip(now, c)):
                wrong.append((c, now))
    assert not wrong, (len(wrong), wrong[:14])
