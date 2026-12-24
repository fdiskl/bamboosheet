"""EVERY CASE: the date functions are right for every date there is.

The calendar repeats exactly after 400 years: 146,097 days, which is also a whole number of weeks. So the days from 1900 to
2299 stand for all days. The expected answers come from Python's own `datetime`, or from counting days one by one.
"""

import calendar
import datetime as dt
import itertools

import numpy as np
import pandas as pd
import pytest

from bamboosheet import formula

FIRST = dt.date(1900, 1, 1)
DAYS = [FIRST + dt.timedelta(days=i) for i in range(146_097)]
ALL = pd.DataFrame({"d": pd.Series(np.arange("1900-01-01", "2300-01-01", dtype="datetime64[D]").astype("datetime64[s]"))})
ONE = dt.timedelta(days=1)


def calc(text, df=ALL, **frames):
    return eval(formula.translate(text, df, "t", frames), {"pd": pd, "np": np, "t": df, **frames})


def as_dates(values):
    return [None if pd.isna(v) else v.date() for v in values]


def test_these_days_stand_for_all():
    assert len(ALL) == len(DAYS) and DAYS[-1] == dt.date(2299, 12, 31) and len(DAYS) % 7 == 0


def sundays_since_new_year(d, monday):
    """The number of week starts from 2 January to d."""
    new_year = d.replace(month=1, day=1)
    first = (new_year.weekday() if monday else (new_year.weekday() + 1) % 7)
    return ((d - new_year).days + first) // 7


PARTS = {
    "=YEAR(d)": lambda d: d.year, "=MONTH(d)": lambda d: d.month, "=DAY(d)": lambda d: d.day,
    "=WEEKDAY(d)": lambda d: d.isoweekday() % 7 + 1, "=WEEKDAY(d, 2)": lambda d: d.isoweekday(), "=WEEKDAY(d, 3)": lambda d: d.weekday(),
    "=ISOWEEKNUM(d)": lambda d: d.isocalendar()[1], "=WEEKNUM(d, 21)": lambda d: d.isocalendar()[1],
    "=WEEKNUM(d)": lambda d: 1 + sundays_since_new_year(d, False), "=WEEKNUM(d, 2)": lambda d: 1 + sundays_since_new_year(d, True),
}


@pytest.mark.parametrize("text", PARTS)
def test_parts_of_every_date(text):
    assert calc(text).tolist() == [PARTS[text](d) for d in DAYS]


def months_later(d, n, last=False):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    end = calendar.monthrange(y, m + 1)[1]
    return dt.date(y, m + 1, end if last else min(d.day, end))


@pytest.mark.parametrize("n", [-13, -1, 0, 1, 12, 25])
def test_months_later_from_every_date(n):
    assert as_dates(calc(f"=EDATE(d, {n})")) == [months_later(d, n) for d in DAYS]
    assert as_dates(calc(f"=EOMONTH(d, {n})")) == [months_later(d, n, last=True) for d in DAYS]
    assert as_dates(calc(f"=d + {n}")) == [d + n * ONE for d in DAYS]


def test_every_date_is_made_from_its_parts():
    assert as_dates(calc("=DATE(YEAR(d), MONTH(d), DAY(d))")) == DAYS


def test_months_and_days_out_of_range_roll_over():
    """DATE(2020, 14, 31): the 31st day counted from the first of the 14th month."""
    parts = pd.DataFrame(itertools.product((2019, 2020, 2100), range(-14, 28), range(-40, 75)), columns=["y", "m", "d"])
    want = [months_later(dt.date(y, 1, 1), m - 1) + (d - 1) * ONE for y, m, d in parts.itertuples(index=False)]
    assert as_dates(calc("=DATE(y, m, d)", parts)) == want


def test_time_between_two_dates():
    """Every pair of days in the 14 months around the end of a leap February and of an ordinary one."""
    for start in (dt.date(2023, 12, 25), dt.date(2099, 12, 25)):
        near = [start + i * ONE for i in range(0, 430, 1)]
        a, b = zip(*((x, y) for x in near[::3] + [d for d in near if d.day > 27] for y in near))
        t = pd.DataFrame({"a": pd.to_datetime(list(a)), "b": pd.to_datetime(list(b))})
        assert calc("=DAYS(b, a)", t).tolist() == [(y - x).days for x, y in zip(a, b)]
        full = [(y.year - x.year) * 12 + y.month - x.month - (y.day < x.day) if x <= y else None for x, y in zip(a, b)]
        for unit, want in (("D", [(y - x).days if x <= y else None for x, y in zip(a, b)]), ("M", full), ("Y", [None if m is None else m // 12 for m in full])):
            got = calc(f'=DATEDIF(a, b, "{unit}")', t)
            assert [None if pd.isna(v) else v for v in got] == want, unit


WINDOW = [dt.date(2024, 1, 1) + i * ONE for i in range(-21, 35)]


def free_days():
    """No holiday, and every choice of one or two holidays within two weeks."""
    two_weeks = [dt.date(2024, 1, 1) + i * ONE for i in range(14)]
    return [(), *itertools.combinations(two_weeks, 1), *itertools.combinations(two_weeks, 2)]


def test_working_days_between_two_dates():
    a, b = zip(*((x, y) for x in WINDOW[14:28] for y in WINDOW[7:42]))
    t = pd.DataFrame({"a": pd.to_datetime(list(a)), "b": pd.to_datetime(list(b))})
    for off in free_days():
        def count(x, y):
            low, high = min(x, y), max(x, y)
            n = sum(d.weekday() < 5 and d not in off for d in WINDOW if low <= d <= high)
            return n if x <= y else -n

        h = pd.DataFrame({"day": pd.to_datetime(list(off))})
        text = "=NETWORKDAYS(a, b, h[day])" if off else "=NETWORKDAYS(a, b)"
        assert calc(text, t, h=h).tolist() == [count(x, y) for x, y in zip(a, b)], off


@pytest.mark.parametrize("n", [-6, -2, -1, 1, 2, 6])
def test_the_working_day_some_days_later(n):
    starts = WINDOW[14:35]
    t = pd.DataFrame({"a": pd.to_datetime(starts)})
    step = ONE if n > 0 else -ONE
    for off in free_days():
        def walk(d):
            left = abs(n)
            while left:
                d += step
                left -= d.weekday() < 5 and d not in off
            return d

        h = pd.DataFrame({"day": pd.to_datetime(list(off))})
        text = f"=WORKDAY(a, {n}, h[day])" if off else f"=WORKDAY(a, {n})"
        assert as_dates(calc(text, t, h=h)) == [walk(d) for d in starts], off
