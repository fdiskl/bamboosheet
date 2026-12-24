"""EVERY CASE up to a size: opening a CSV file loses no digit, no zero and no word.

All columns of up to 3 cells out of the ones below, next to a column of row numbers. Every cell must come back as the text in the
file, or as a number that is exactly the one written there. A code (007, a phone number) must stay a text, a blank a blank.
"""

import itertools
from decimal import Decimal

import pandas as pd
import pytest

from bamboosheet.loaders import _is_code, _is_code_each
from bamboosheet.session import Session

from small import lists_of

CELLS = ["", "0", "7", "-3", "007", "1.5", "+358401234567", "1234567890123", "12345678901234567", "9223372036854775808", "NA", "x"]


def is_number(text):
    try:
        return Decimal(text).is_finite()
    except ArithmeticError:
        return False


def is_name(text, cells):
    """Digits that name something: as a number they would lose the zeros or the plus. Among numbers with a minus or a point a plus is
    a sign, and nothing is lost without it."""
    return text == "007" or text == "+358401234567" and not {"-3", "1.5"} & set(cells)


@pytest.mark.parametrize("first", CELLS)
def test_every_small_column(first, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    wrong = []
    for rest in lists_of(CELLS, 2):
        cells = (first, *rest)
        (tmp_path / "f.csv").write_text("row,c\n" + "".join(f"{i},{c}\n" for i, c in enumerate(cells)))
        s = Session(cwd=tmp_path, autosave=False)
        s.open("f.csv")
        got = s["f"]["c"].tolist()
        others = [c for c in cells if c not in ("", "NA")]
        fine = len(got) == len(cells)
        for text, v in zip(cells, got):
            if text == "" or text == "NA" and all(is_number(c) for c in others):
                fine &= bool(pd.isna(v))  # NA among numbers is a missing number, among words it is a word
            elif isinstance(v, str):
                fine &= v == text
            else:
                fine &= bool(is_number(text) and not is_name(text, cells) and not pd.isna(v) and Decimal(str(v) if isinstance(v, float) and abs(v) < 1e15 else int(v)) == Decimal(text))
        if not fine:
            wrong.append((cells, got))
    assert not wrong, (len(wrong), wrong[:12])


def test_the_quick_look_for_codes_is_the_careful_one():
    pieces = ["0", "007", "1.50", "+358401234567", "+12", "+0", "00", "0.5", "1.", ".5", "-5", "1e5", " 1", "1 ", "12\n", "-007", "-0", "9" * 400, "-9223372036854775808", "0.1", "١٢", "", "x", "1234567890123456",
              "9223372036854775807", "9223372036854775808"]
    for vals in itertools.chain(lists_of(pieces, 2), itertools.product(pieces, pieces, [None]), itertools.product(pieces[:11], repeat=3)):
        col = pd.Series(list(vals), dtype="str")
        assert _is_code(col) == _is_code_each(col.dropna(), len(col)), vals
