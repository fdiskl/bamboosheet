"""EVERY CASE up to a size: a big file looked at from disk shows the cells that loading it would give.

Rows of 2 cells out of the ones below: quotes, line breaks, separators and quote marks inside a cell, blanks, letters
of more than one byte; with both kinds of line ends. That the index is right wherever blocks are cut is proved in test_line_index.py.
"""

import csv
import io
import itertools

import pandas as pd
import pytest

from bamboosheet import disk, grid, loaders

from small import FULL

CELLS = ["1", "", "x", "a,b", "l\nm", '"', "ä€", "007"]
ROWS = list(itertools.product(CELLS, repeat=2))


def test_every_two_rows_after_each_other(tmp_path):
    """One long file in which every row stands before every other one. What the index carries from row to row is only whether a quote is
    open and where the last row ended (test_line_index.py), so what comes before the row before does not matter. The columns are text
    here; what kind of column a file has is looked at in the files of one row (two with --full)."""
    order = []
    for i, row in enumerate(ROWS):  # i i+1 i i+2 ... : every pair, in both orders
        for other in ROWS[i:]:
            order += [row, other]
    for end in ("\n", "\r\n"):
        got, full, d = both(tmp_path / "f.csv", order, end)
        assert d.n == len(full) == len(order) and got.fillna("").equals(full.fillna(""))
        for start in range(len(order)):
            page, want = d.cells(start, start + 2, None, None), grid.rows(full, start, 2)
            assert page["rows"] == want["rows"] and page["index"] == want["index"], (order[start:start + 2], page["rows"])
        d.close()


def both(p, rows, end):
    """(the whole columns read from disk, the normal load, the file on disk)"""
    text = io.StringIO()
    csv.writer(text, lineterminator=end).writerows([("p", "q"), *rows])
    p.write_bytes(text.getvalue().encode())
    plan = loaders.disk_plan(p, None, {"nrows": 100})
    loaded = loaders._after_do(pd.read_csv(p, **plan["args"]), plan["after"])
    args, after, _ = loaders._text_settings(p, ".csv", {})
    d = disk.TextDisk(p, plan, list(loaded.columns), list(loaded.dtypes), stride=1)
    assert d.wait(20)
    return d.read_columns([0, 1]), loaders._after_do(pd.read_csv(p, **args), after), d  # read_columns: as a chart of the whole file does


@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("first", CELLS)
def test_every_small_file(first, end, tmp_path):
    """Files of one row, and with --full of two."""
    wrong = []
    for row in [r for r in ROWS if r[0] == first]:
        for rest in [[], *([r] for r in ROWS if FULL)]:
            whole, full, d = both(tmp_path / "f.csv", [row, *rest], end)
            for start in range(len(full)):  # every page of one row, and the whole
                for stop in {start + 1, len(full)}:
                    got, want = d.cells(start, stop, None, None), grid.rows(full, start, stop - start)
                    if d.n != len(full) or got["rows"] != want["rows"] or got["index"] != want["index"]:
                        wrong.append(((row, *rest), start, d.n, got["rows"], want["rows"]))
            if grid.rows(whole, 0, 9)["rows"] != grid.rows(full, 0, 9)["rows"]:
                wrong.append(((row, *rest), "whole columns", whole.values.tolist()))
            d.close()
    assert not wrong, (len(wrong), wrong[:8])
