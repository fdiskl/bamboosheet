"""EVERY CASE up to a size: a big file looked at from disk shows the cells that loading it would give.

All files of up to 2 rows with 2 cells out of the ones below: quotes, line breaks, separators and quote marks inside a cell, blanks, letters
of more than one byte; with both kinds of line ends. That the index is right wherever blocks are cut is proved in test_line_index.py.
"""

import csv
import io
import itertools

import pandas as pd
import pytest

from bamboosheet import disk, grid, loaders

CELLS = ["1", "", "x", "a,b", "l\nm", '"', "ä€", "007"]
ROWS = list(itertools.product(CELLS, repeat=2))


@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("first", CELLS)
def test_every_small_file(first, end, tmp_path):
    p, wrong = tmp_path / "f.csv", []
    for row in [r for r in ROWS if r[0] == first]:
        for rest in [[], *([r] for r in ROWS)]:
            text = io.StringIO()
            csv.writer(text, lineterminator=end).writerows([("p", "q"), row, *rest])
            p.write_bytes(text.getvalue().encode())
            plan = loaders.disk_plan(p, None, {"nrows": 100})
            loaded = loaders._after_do(pd.read_csv(p, **plan["args"]), plan["after"])
            args, after, _ = loaders._text_settings(p, ".csv", {})
            full = loaders._after_do(pd.read_csv(p, **args), after)
            d = disk.TextDisk(p, plan, list(loaded.columns), list(loaded.dtypes), stride=1)
            assert d.wait(20)
            for start in range(len(full)):  # every page of one row, and the whole
                for stop in {start + 1, len(full)}:
                    got, want = d.cells(start, stop, None, None), grid.rows(full, start, stop - start)
                    if d.n != len(full) or got["rows"] != want["rows"] or got["index"] != want["index"]:
                        wrong.append(((row, *rest), start, d.n, got["rows"], want["rows"]))
            whole = d.read_columns([0, 1])  # as a chart of the whole file reads them
            if grid.rows(whole, 0, 9)["rows"] != grid.rows(full, 0, 9)["rows"]:
                wrong.append(((row, *rest), "whole columns", whole.values.tolist()))
            d.close()
    assert not wrong, (len(wrong), wrong[:8])
