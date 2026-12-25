"""EVERY CASE up to a size: a number or a date typed into a cell is read as what it says, or not at all.

All texts of up to 5 of the characters numbers are written with (177,155 texts). A comma may only stand between groups of
three digits: 1,5 is never read as 15. Dates: every day of a year with 29 February and of one without, in the ways people write them.
"""

import itertools
import re

import pandas as pd
import pytest

from bamboosheet.ops import comma_number, parse_date, parse_number

TEXTS = ["".join(t) for n in range(1, 6) for t in itertools.product("01,.-+()%$e", repeat=n)]


def says(text):
    """The number the text says by the rules of writing numbers, None when it is none."""
    sign = 1
    if text[0] == "(" and text[-1] == ")" and len(text) > 1:  # (3) is -3 in bookkeeping
        text, sign = text[1:-1], -1
    share = text.endswith("%")
    text = (text[:-1] if share else text).replace("$", "")
    m = re.match(r"([+-]?)([0-9,]*)(\.[0-9]*)?(e[+-]?[0-9]+)?$", text)
    if not m or not re.search("[0-9]", m[2] + (m[3] or "")):
        return None
    groups = m[2].split(",")
    if len(groups) > 1 and (not 1 <= len(groups[0]) <= 3 or any(len(g) != 3 for g in groups[1:])):
        return None
    return sign * float(m[1] + "".join(groups) + (m[3] or "") + (m[4] or "")) / (100 if share else 1)


def test_every_short_text():
    wrong = []
    for text in TEXTS:
        got, want = parse_number(text), says(text)
        if (got is None) != (want is None) or got is not None and got != pytest.approx(want, rel=1e-12):
            wrong.append((text, got, want))
    assert not wrong, (len(wrong), wrong[:20])


def test_with_a_decimal_comma_it_is_the_same_with_the_signs_changed_over():
    swap = str.maketrans(",.", ".,")
    for text in TEXTS:
        assert parse_number(text.translate(swap), {"decimal": ",", "thousands": "."}) == parse_number(text), text


def test_a_decimal_comma_is_offered_only_when_there_is_one_way_to_read_it():
    """"3,50" can only be 3.50 and gets the offer; "1,234" may be 1234 or 1.234 and never does."""
    offered = 0
    for text in ["".join(t) for n in range(1, 8) for t in itertools.product("05,.-", repeat=n)]:
        use = comma_number(text)
        m = re.fullmatch(r"(-?)([05]+|[05]{1,3}(?:\.[05]{3})+),([05]+)|(-?)([05]{1,3}(?:\.[05]{3}){2,})", text)
        unclear = re.fullmatch(r"-?[05]{1,3},[05]{3}", text)
        want = None if not m or unclear else m[1] + m[2].replace(".", "") + "." + m[3] if m[3] else m[4] + m[5].replace(".", "")
        assert use == want, (text, use, want)
        offered += use is not None
    assert offered > 100


@pytest.mark.parametrize("year", [2023, 2024])
def test_every_day_typed_in_every_way(year):
    for month, day in itertools.product(range(1, 13), range(1, 32)):
        try:
            want = pd.Timestamp(year, month, day)
        except ValueError:
            want = None  # 31 February is no date
        for text in (f"{year}-{month:02}-{day:02}", f" {year}/{month:02}/{day:02} "):
            assert parse_date(text) == want and parse_date(text, None, {"day_first": True}) == want, text
        for text in (f"{day:02}/{month:02}/{year}", f"{day}.{month}.{year}", f"{day}-{month}-{year}"):
            assert parse_date(text, None, {"day_first": True}) == want, text
        assert parse_date(f"{month:02}/{day:02}/{year}") == want, (month, day)
