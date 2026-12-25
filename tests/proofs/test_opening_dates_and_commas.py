"""EVERY CASE up to a size: dates and decimal commas in a CSV file are read as what they say, all cells of a column by one rule.

All columns of up to 3 cells out of the ones below. A column may be left as text; if it is read, there must be one way of writing
(day first or month first; a comma or a point for decimals) that gives every value in it, and a blank stays blank. In quotes: up to 2
cells, 3 with --full.
"""

import pandas as pd
import pytest

from bamboosheet.session import Session

from small import FULL, lists_of

DATES = {"": None, "2024-02-29": [(2024, 2, 29)] * 2, "01/02/2024": [(2024, 2, 1), (2024, 1, 2)], "13/02/2024": [(2024, 2, 13), None], "02/13/2024": [None, (2024, 2, 13)],
         "2.1.2024": [(2024, 1, 2), (2024, 2, 1)], "2024-02-30": [None] * 2, "2024-02-29 12:30": [(2024, 2, 29, 12, 30)] * 2, "x": [None] * 2}
#         the text: with a decimal comma, with a decimal point
COMMAS = {"": None, "7": [7, 7], "1,5": [1.5, None], "-2,25": [-2.25, None], "1.234,5": [1234.5, None], "1,234": [1.234, 1234], "1.234": [1234, 1.234], "0.5": [None, 0.5],
          "1,234.5": [None, 1234.5], "1.234.567": [1234567, None], "x": [None, None]}


def opened(tmp_path, cells, quote):
    cell = (lambda c: f'"{c}"' if c else "") if quote else str
    (tmp_path / "f.csv").write_text("row;c\n" + "".join(f"{i};{cell(c)}\n" for i, c in enumerate(cells)))
    s = Session(cwd=tmp_path, autosave=False)
    s.open("f.csv")
    return s["f"]["c"].tolist()


def fits(cells, got, rules):
    """Is there one rule by which every cell says what it became (or did every cell stay the text it was)?"""
    if len(cells) != len(got) or any((c == "") != bool(pd.isna(v)) for c, v in zip(cells, got)):
        return False
    full = [(c, v) for c, v in zip(cells, got) if c]
    if all(isinstance(v, str) and v == c for c, v in full):
        return True
    return any(all(not isinstance(v, str) and rules[c][way] is not None and same(v, rules[c][way]) for c, v in full) for way in (0, 1))


def same(v, want):
    return v == pd.Timestamp(*want) if isinstance(want, tuple) else not isinstance(v, pd.Timestamp) and v == pytest.approx(want, rel=1e-15)


@pytest.mark.parametrize("quote", [False, True], ids=["bare", "quoted"])
@pytest.mark.parametrize("rules, first", [(r, c) for r in ("dates", "commas") for c in {"dates": DATES, "commas": COMMAS}[r]])
def test_every_small_column(rules, first, quote, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    table, wrong, read = {"dates": DATES, "commas": COMMAS}[rules], [], 0
    for rest in lists_of(list(table), 1 if quote and not FULL else 2):
        cells = (first, *rest)
        got = opened(tmp_path, cells, quote)
        read += any(not isinstance(v, str) for v in got)
        if not fits(cells, got, table):
            wrong.append((cells, got))
    assert not wrong, (len(wrong), wrong[:10])
    assert read or first in ("x", "2024-02-30")  # not everything was left as text
