"""Rows across positions (fibre sensors, spectra): the axis row, the parts, the labels, times in a text column."""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from bamboosheet import rowaxis  # noqa: E402

NOTES = {"Units": "microstrain", "X-Axis Units": "m"}


def fibre(positions=50, times=10, seed=1) -> pd.DataFrame:
    """Like the ODiSI files: Tare, x-axis, then one row per time; single gauges, then `All Gages[...]`."""
    rng = np.random.default_rng(seed)
    gages = [f"All Gages[{i}]" for i in range(positions)]
    cols = ["Gage/Segment Name", "Kind", "Type", "Start", "End", "N32", "N24", *gages]
    stamp = pd.date_range("2026-07-31 15:00:48", periods=times, freq="400ms").strftime("%Y-%m-%d %H:%M:%S.%f")
    rows = [["Tare", None, "strain", 1.0, 2.0, 5.0, 6.0, *rng.normal(0, 1, positions)],
            ["x-axis", None, None, 0.08, 100.5, 6.3, 10.2, *np.linspace(0.08, 100.5, positions)]]
    rows += [[t, "measurement", "strain", 90.0, np.nan, 0.9, 0.0, *rng.normal(0, 5, positions)] for t in stamp]
    return pd.DataFrame(rows, columns=cols)


def test_parts_are_found_and_the_largest_is_the_default():
    df = fibre()
    found = rowaxis.parts(df.columns, rowaxis.numeric_mask(df))
    assert found[0] == {"label": "All Gages", "first": 7, "last": 56, "count": 50}
    assert found[-1]["label"] == "Other" and found[-1]["count"] == 4
    assert rowaxis.default_part(found) == "All Gages"
    pos = rowaxis.part_positions(df.columns, "All Gages", rowaxis.numeric_mask(df))
    assert pos.tolist() == list(range(7, 57))


def test_numbered_names_make_a_part_but_only_in_a_run():
    cols = ["id", "ch_1", "ch_2", "ch_3", "N32", "N24", "O24"]
    found = rowaxis.parts(cols)
    assert [(p["label"], p["count"]) for p in found] == [("ch", 3), ("Other", 4)]
    assert rowaxis.parts(["a", "b", "c"]) == []  # no parts: all number columns are used
    assert rowaxis.default_part([]) is None


def test_two_parts_and_the_part_choice():
    cols = [f"A[{i}]" for i in range(3)] + [f"B[{i}]" for i in range(5)]
    df = pd.DataFrame(np.arange(16.0).reshape(2, 8), columns=cols)
    found = rowaxis.parts(df.columns)
    assert rowaxis.default_part(found) == "B"
    assert rowaxis.part_positions(df.columns, "A").tolist() == [0, 1, 2]
    assert rowaxis.row_axis(df, [0, 1], part="A")["part"] == "A"


def test_the_row_that_says_x_axis_is_the_axis_even_when_it_is_not_selected():
    df = fibre()
    r = rowaxis.row_axis(df, [3, 4], NOTES)
    assert r["x_row"] == 1 and r["sure"] and r["name"] == "x-axis"
    assert r["part"] == "All Gages"
    assert rowaxis.row_axis(df, [1, 3], NOTES)["x_row"] == 1
    assert rowaxis.row_axis(df, None, NOTES)["x_row"] == 1


def test_labels_and_units():
    df = fibre()
    r = rowaxis.row_axis(df, [1, 3, 5], NOTES)
    assert r["labels"] == {1: "x-axis", 3: "2026-07-31 15:00:48", 5: "2026-07-31 15:00:49"} or r["labels"][3].startswith("2026-07-31 15:00:48")
    assert r["xlabel"] == "Position (m)"
    assert r["ylabel"] == "strain (microstrain)"
    assert rowaxis.row_axis(df, [3, 4])["ylabel"] == "strain"  # no notes: no unit
    assert rowaxis.row_axis(df, [3, 4])["xlabel"] == "x-axis"


def test_rows_of_the_same_second_get_milliseconds():
    df = fibre()
    got = rowaxis.labels(df, [2 + 1, 2 + 2, 2 + 3])
    assert len(set(got.values())) == 3 and all("." in t for t in got.values())
    day, short = rowaxis.split_day(got)
    assert day == "2026-07-31" and all(t.startswith("15:00:") for t in short.values())


def test_an_axis_without_the_word_is_found_by_its_numbers_rising():
    df = pd.DataFrame(np.vstack([np.linspace(0, 9, 10), np.random.default_rng(0).normal(size=(3, 10))]), columns=[f"c{i}" for i in range(10)])
    r = rowaxis.row_axis(df)
    assert r["x_row"] == 0 and r["sure"]
    one = rowaxis.row_axis(df, [0])
    assert one["x_row"] == 0 and not one["sure"]  # nothing to compare it with


def test_two_rising_rows_are_ambiguous_and_a_constant_row_is_no_axis():
    up = np.linspace(0, 9, 10)
    df = pd.DataFrame(np.vstack([up, up * 2, np.full(10, 3.0)]), columns=[f"c{i}" for i in range(10)])
    r = rowaxis.row_axis(df)
    assert r["x_row"] is None and "rise or fall" in r["why"]
    flat = pd.DataFrame(np.full((3, 10), 3.0))
    assert rowaxis.row_axis(flat)["x_row"] is None


def test_a_falling_axis_counts_and_blanks_are_skipped():
    row = np.linspace(9, 0, 10)
    row[4] = np.nan
    df = pd.DataFrame(np.vstack([row, np.random.default_rng(0).normal(size=(2, 10))]), columns=[f"c{i}" for i in range(10)])
    assert rowaxis.row_axis(df)["x_row"] == 0


def test_the_word_must_be_the_whole_cell():
    df = pd.DataFrame({"name": ["Position of the gauge on the left side", "Distance (m)", "other"], "a": [1.0, 2.0, 3.0], "b": [3.0, 1.0, 2.0], "c": [1.0, 5.0, 2.0]})
    r = rowaxis.row_axis(df)
    assert r["x_row"] == 1 and r["name"] == "Distance (m)"


@pytest.mark.full
def test_it_is_fast_on_a_wide_sheet():
    df = fibre(positions=38_654, times=300)
    rowaxis.row_axis(df, [3, 4], NOTES)
    start = time.perf_counter()
    r = rowaxis.row_axis(df, [3, 4], NOTES)
    assert time.perf_counter() - start < 0.1
    assert r["x_row"] == 1 and r["parts"][0]["count"] == 38_654
    start = time.perf_counter()
    rowaxis.row_axis(df, None, NOTES)
    assert time.perf_counter() - start < 0.1


# ---- time_like ---------------------------------------------------------------------------------------------------------


def test_time_like_on_a_column_with_tare_and_x_axis():
    df = fibre()
    got = rowaxis.time_like(df["Gage/Segment Name"])
    assert got["time"] and got["format"] == "%Y-%m-%d %H:%M:%S.%f"
    assert got["skipped"] == ["Tare", "x-axis"] and got["left_out"] == 2


def test_time_like_refuses_plain_text_numbers_and_few_times():
    assert not rowaxis.time_like(pd.Series(["a", "b", "c"]))["time"]
    assert not rowaxis.time_like(pd.Series([1.0, 2.0]))["time"]
    mostly_text = pd.Series(["2026-01-01 10:00:00"] + ["word"] * 9)
    assert not rowaxis.time_like(mostly_text)["time"]
    assert not rowaxis.time_like(pd.Series(["2026-01-01", "2026-01-02"]))["time"]  # dates without a time of day are not full times
    assert rowaxis.time_like(pd.Series([None, None], dtype=object))["time"] is False


def test_time_like_fixes_day_and_month_from_the_values():
    day_first = rowaxis.time_like(pd.Series(["13.02.2026 10:00:00", "01.03.2026 10:00:00"]))
    assert day_first["format"] == "%d.%m.%Y %H:%M:%S"
    assert pd.to_datetime(pd.Series(["01.03.2026 10:00:00"]), format=day_first["format"])[0] == pd.Timestamp("2026-03-01 10:00")
    month_first = rowaxis.time_like(pd.Series(["02/13/2026 10:00:00", "03/01/2026 10:00:00"]))
    assert month_first["format"] == "%m/%d/%Y %H:%M:%S"
    iso_t = rowaxis.time_like(pd.Series(["2026-01-01T10:00", "2026-01-01T10:01"]))
    assert iso_t["format"] == "%Y-%m-%dT%H:%M"
    assert rowaxis.time_like(pd.Series(["2026-01-01 10:00:00", "2026-01-01 10:00:01.5"]))["format"] == "ISO8601"


@pytest.mark.full
def test_time_like_accepts_real_dates_and_is_fast_on_many_times():
    assert rowaxis.time_like(pd.Series(pd.date_range("2026-01-01", periods=3, freq="D")))["time"]
    many = pd.Series(pd.date_range("2026-01-01", periods=200_000, freq="400ms").strftime("%Y-%m-%d %H:%M:%S.%f"))
    start = time.perf_counter()
    got = rowaxis.time_like(many)
    assert got["time"] and time.perf_counter() - start < 1.0
    small = many.iloc[:2000]
    start = time.perf_counter()
    rowaxis.time_like(small)
    assert time.perf_counter() - start < 0.1
