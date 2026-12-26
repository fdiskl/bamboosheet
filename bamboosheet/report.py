"""The document as one Excel workbook: the sheets as worksheets with the looks of the view, the charts as Excel charts (or
pictures), and a "Steps" worksheet that tells a colleague what was done.

`export(session, path, ...)` is the one entry point (the session's `export_xlsx` and `export_xlsx_check` call it). It works in three
parts: `_plan` (under the session's lock: what goes in, what is converted, what is refused, the charts drawn), `_write` (no lock: a
big sheet takes seconds) and the recording of the save (under the lock again).
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import io
import math
import os
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import matplotlib.colors as mcolors
import numpy as np
import pandas as pd

from . import loaders, xlsxfast
from .codegen import OpError, lit

XLSX_ROWS, XLSX_COLS = 1_048_576, 16_384  # what an Excel worksheet holds (the header row counts)
MAX_TEXT = 32_767  # characters in one cell
BIG = 10 ** 15  # Excel keeps 15 significant digits: whole numbers from here on are written as text
CHUNK = 20_000  # rows written at once ...
CELLS = 400_000  # ... and cells: every one is a string in memory until its block is written, so a wide sheet goes in fewer rows
NATIVE_POINTS = 25_000  # points of one Excel chart: more are left to a picture, which stays readable
NATIVE_CHARTS = ("bar", "barh", "line", "scatter", "pie")
PROJECT_URL = "https://github.com/fdiskl/bamboosheet"  # where "Made with BambooSheet" points to
QUOTED = ("=", "+", "-", "@")  # text that starts like this gets a quote prefix: it stays text even when someone edits the cell
RESERVED = ("Summary", "Charts", "Charts data", "Steps")
HIGHLIGHTS = {1: "FDEEB0", 2: "CFEED8", 3: "F9D3E3"}  # the colours of the highlight rules of the page (light theme)
EPOCH = pd.Timestamp("1899-12-30")
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")  # characters an xlsx file cannot hold
_BAD_NAME = re.compile(r"[\[\]:*?/\\\x00-\x1f]")


# ---------------------------------------------------------------------------------------------------------------------------
# names

def sheet_names(wanted: list[str], extra: tuple = ()) -> tuple[list[str], list[str]]:
    """(the worksheet name of each wanted name, notes). Excel: 1 to 31 characters, none of [ ] : * ? / \\, no apostrophe at either
    end, no two the same (capitals do not count), and "History" is taken. The `extra` names (ours) are reserved for later."""
    taken, out, notes = set(), [], []
    for name in wanted:
        text = str(name)
        base = _BAD_NAME.sub("_", text).strip().strip("'").strip() or "Sheet"
        base = base[:31].rstrip().strip("'") or "Sheet"
        new, n = base, 1
        while new.lower() in taken or new.lower() == "history" or (new.lower() in {e.lower() for e in extra} and text != new):
            n += 1
            tail = f" ({n})"
            new = base[:31 - len(tail)].rstrip() + tail
        taken.add(new.lower())
        out.append(new)
        if new != text:
            if len(text) > 31:
                why = "it is longer than 31 characters"
            elif _BAD_NAME.search(text):
                why = "Excel does not allow [ ] : * ? / \\ in names"
            elif text.lower() == "history":
                why = "Excel keeps that name for itself"
            elif text.lower() in {o.lower() for o in out[:-1]} or text.lower() in {e.lower() for e in extra}:
                why = "another worksheet has the same name"
            else:
                why = "Excel does not allow it"
            notes.append(f'The sheet "{text}" is called "{new}" in the Excel file: {why}.')
    return out, notes


def _own_name(base: str, taken: set) -> str:
    new, n = base, 1
    while new.lower() in taken:
        n += 1
        new = f"{base} ({n})"
    taken.add(new.lower())
    return new


# ---------------------------------------------------------------------------------------------------------------------------
# number formats and columns

def _number_format(f: dict | None, is_int: bool, decimals_seen: int) -> str | None:
    """The Excel format code of a number format of the view ({kind, decimals?, thousands?, symbol?}), None for General."""
    if not isinstance(f, dict):
        return None
    kind, d, th = f.get("kind"), f.get("decimals"), f.get("thousands")
    d = d if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 15 else None
    if kind == "number":
        if d is None:
            if not th:
                return None
            d = 0 if is_int else decimals_seen
        return ("#,##0" if th else "0") + ("." + "0" * d if d else "")
    if kind == "percent":
        d = 1 if d is None else d
        return ("#,##0" if th else "0") + ("." + "0" * d if d else "") + "%"
    if kind == "currency":
        d = 2 if d is None else d
        sym = str(f.get("symbol") if f.get("symbol") is not None else "$").replace('"', "")
        return (f'"{sym}"' if sym else "") + ("#,##0" if th is not False else "0") + ("." + "0" * d if d else "")
    if kind == "scientific":
        d = 2 if d is None else d
        return "0" + ("." + "0" * d if d else "") + "E+00"
    return None


def _plain_format(arr: np.ndarray) -> str | None:
    """The look of decimals nobody chose a format for: as many digits as the numbers need, two for long ones such as averages
    (the cell keeps the full value). Small long numbers (0.000123) stay General, so that nothing looks like 0.00."""
    seen = _decimals_seen(arr)
    if seen <= 4:
        return "0." + "0" * max(seen, 2) if seen else None
    a = np.abs(arr[:500])
    a = a[np.isfinite(a) & (a > 0)]
    return "0.00" if a.size and np.quantile(a, 0.1) >= 1 else None


def _decimals_seen(arr: np.ndarray) -> int:
    """The digits after the point that the first values need (at most 6)."""
    seen = 0
    for v in arr[:500]:
        if v == v and math.isfinite(v) and v != int(v):
            text = repr(round(float(v), 6))
            if "e" not in text and "." in text:
                seen = max(seen, len(text.split(".")[1]))
    return min(seen, 6)


def _serial(values: pd.Series) -> np.ndarray:
    """Excel serial numbers (days since 1899-12-30, adjusted for Excel's 1900 leap-year bug); NaN for NaT."""
    if isinstance(values.dtype, pd.DatetimeTZDtype):
        values = values.dt.tz_localize(None)
    vals = values.astype("datetime64[us]")
    days = ((vals - EPOCH) / pd.Timedelta(days=1)).to_numpy(dtype="float64", na_value=np.nan)
    return np.where((days >= 0) & (days < 61), days - 1, days)


class Col:
    """One column of a worksheet: what it is, how it is written, and what had to be changed on the way (`counts`)."""

    def __init__(self, header, s: pd.Series, fmt: dict | None = None):
        self.header = _ILLEGAL.sub("", str(header))[:MAX_TEXT]
        self.s, self.fmt = s, fmt
        self.counts: Counter = Counter()
        self.numfmt: str | None = None
        self.kind = "text"
        self.tz: str | None = None
        self.pos = np.zeros(0, dtype=np.int64)  # rows whose value is replaced (a blank, a text for inf...), sorted
        self.rep: list = []  # ... and what they get
        self.quote = np.zeros(0, dtype=np.int64)  # rows of texts that need the quote prefix
        self.arr: np.ndarray | list | None = None
        self.hidden = False
        self.width: float | None = None
        self.n = len(s)
        self._analyse()

    # -- analysis (whole column, vectorised: also what the check reports)

    def _replace(self, mask: np.ndarray, rep):
        """Rows in `mask` get `rep` (a value, or a list of values one per row of the mask)."""
        idx = np.flatnonzero(mask)
        if not len(idx):
            return
        reps = rep if isinstance(rep, list) else [rep] * len(idx)
        merged = dict(zip(self.pos.tolist(), self.rep))
        merged.update(zip(idx.tolist(), reps))
        order = sorted(merged)
        self.pos, self.rep = np.asarray(order, dtype=np.int64), [merged[k] for k in order]

    def _analyse(self):
        s = self.s
        if isinstance(s.dtype, pd.CategoricalDtype):
            s = s.astype(object)
        if isinstance(s.dtype, pd.DatetimeTZDtype):
            self.tz = str(s.dtype.tz)
            s = s.dt.tz_localize(None)  # the wall clock of the zone: Excel has no time zones
        dt = s.dtype
        if dt == np.dtype(bool) or isinstance(dt, pd.BooleanDtype):
            self._bool(s)
        elif pd.api.types.is_integer_dtype(dt):
            self._int(s)
        elif pd.api.types.is_float_dtype(dt):
            self._float(s)
        elif pd.api.types.is_datetime64_any_dtype(dt):
            self._date(s)
        elif pd.api.types.is_timedelta64_dtype(dt):
            self._duration(s)
        elif isinstance(dt, (pd.PeriodDtype, pd.IntervalDtype)) or pd.api.types.is_complex_dtype(dt):
            self._text(s.astype(object).map(lambda v: None if pd.isna(v) else str(v)))
        else:
            self._object(s.astype(object))

    def _blank(self, s: pd.Series) -> np.ndarray:
        return s.isna().to_numpy()

    def _bool(self, s):
        self.kind = "bool"
        self.arr = s.astype(object).tolist() if not (s.dtype == np.dtype(bool)) else s.to_numpy()
        self._replace(self._blank(s), None)

    def _int(self, s):
        self.kind = "int"
        blank = self._blank(s)
        unsigned_big = s.dtype in (np.dtype("uint64"), pd.UInt64Dtype()) and bool((s.dropna() >= 2**63).any())
        if unsigned_big:
            arr = s.fillna(0).to_numpy(dtype=object)
            big = np.array([abs(int(v)) >= BIG for v in arr], dtype=bool)
        else:
            try:
                arr = s.fillna(0).to_numpy(dtype="int64") if blank.any() else s.to_numpy(dtype="int64")
                big = (arr >= BIG) | (arr <= -BIG)
            except OverflowError:  # uint64 beyond what int64 holds
                arr = s.fillna(0).to_numpy(dtype=object)
                big = np.array([abs(int(v)) >= BIG for v in arr], dtype=bool)
        self.arr = arr
        self._replace(blank, None)
        if big.any():
            self.counts["big"] = int(big.sum())
            self._replace(big, [str(arr[i]) for i in np.flatnonzero(big)])
        self._format(arr, True)

    def _float(self, s):
        self.kind = "float"
        arr = s.to_numpy(dtype="float64", na_value=np.nan)
        if s.dtype == np.dtype("float32") or s.dtype == np.dtype("float16"):  # the shortest text that reads back as the same float32
            arr = np.array([float(str(np.float32(v))) if v == v else v for v in s.to_numpy()], dtype="float64")
        self.arr = arr
        nan = np.isnan(arr)
        self._replace(nan, None)
        inf = np.isinf(arr)
        if inf.any():
            self.counts["inf"] = int(inf.sum())
            self._replace(inf, ["inf" if arr[i] > 0 else "-inf" for i in np.flatnonzero(inf)])
        self._format(arr, False)

    def _format(self, arr, is_int: bool):
        if self.fmt:
            seen = 0 if is_int else _decimals_seen(arr.astype("float64", copy=False) if isinstance(arr, np.ndarray) and arr.dtype != object else np.asarray(arr[:500], dtype="float64"))
            self.numfmt = _number_format(self.fmt, is_int, seen)
        elif not is_int:
            self.numfmt = _plain_format(arr)

    def _date(self, s):
        self.kind = "date"
        ser = _serial(s)
        self.arr = ser
        blank = np.isnan(ser)
        self._replace(blank, None)
        bad = ~blank & ((ser < 1) | (ser >= 2_958_466))  # before 1900-01-01 or after 9999-12-31
        if bad.any():
            self.counts["early"] = int(bad.sum())
            self._replace(bad, [str(s.iloc[i]) for i in np.flatnonzero(bad)])
        ok = ~blank & ~bad
        whole = ser[ok]
        if len(whole) and np.all(np.round(whole % 1, 6) == 0):
            self.numfmt = "yyyy-mm-dd"
        elif len(whole) and np.all(np.round(whole * 86400 % 1, 3) == 0):
            self.numfmt = "yyyy-mm-dd hh:mm:ss"
        else:
            self.numfmt = "yyyy-mm-dd hh:mm:ss.000"
        if not len(whole):
            self.numfmt = "yyyy-mm-dd"

    def _duration(self, s):
        self.kind = "duration"
        days = (s / pd.Timedelta(days=1)).to_numpy(dtype="float64", na_value=np.nan)
        self.arr = days
        self._replace(np.isnan(days), None)
        if (days[~np.isnan(days)] < 0).any():
            self.counts["negative"] = int((days < 0).sum())  # Excel cannot show a negative time: the days are written as plain numbers
        else:
            self.numfmt = "[h]:mm:ss"

    def _text(self, s: pd.Series):
        """Texts: blanks stay blank, illegal characters go, over-long texts are cut, texts that look like a formula get a quote prefix."""
        self.kind = "text"
        blank = self._blank(s)
        arr = s.to_numpy(dtype=object)
        self.arr = arr
        self._replace(blank, None)
        if not (~blank).any():
            return
        text = pd.Series(arr, dtype=object).where(~blank, "")
        codes, uniques = pd.factorize(text)  # the checks look at each different text once: a column has far fewer than it has rows
        words = pd.Series(uniques, dtype=object)
        ctrl_u = words.str.contains(_ILLEGAL, regex=True).to_numpy()
        ctrl = ctrl_u[codes]
        cleaned_u = words.str.replace(_ILLEGAL, "", regex=True) if ctrl_u.any() else words
        if ctrl.any():
            self.counts["control"] = int(ctrl.sum())
            self._replace(ctrl, [_ILLEGAL.sub("", arr[i])[:MAX_TEXT] for i in np.flatnonzero(ctrl)])
        size = cleaned_u.str.len().to_numpy()
        if len(text) and int(size.max()) > MAX_TEXT:
            long = (size > MAX_TEXT)[codes]
            self.counts["long"] = int(long.sum())
            fixed = [_ILLEGAL.sub("", arr[i])[:MAX_TEXT] for i in np.flatnonzero(long)]
            self._replace(long, fixed)
        q = cleaned_u.str.startswith(QUOTED).to_numpy()[codes]
        if q.any():
            self.quote = np.flatnonzero(q)
            self.counts["formula"] = int(cleaned_u.str.startswith("=").to_numpy()[codes].sum())

    def _object(self, s: pd.Series):
        kind = pd.api.types.infer_dtype(s, skipna=True)
        if kind == "string":
            return self._text(s)
        if kind == "empty":
            self.kind = "text"
            self.arr = s.to_numpy(dtype=object)
            self._replace(self._blank(s), None)
            return
        if kind == "boolean":
            return self._bool(s)
        if kind == "integer":
            if _huge(s):
                return self._generic(s)
            try:
                return self._int(s.astype("Int64"))
            except (TypeError, ValueError, OverflowError):
                return self._generic(s)
        if kind in ("floating", "mixed-integer-float", "decimal"):
            try:
                return self._float(s.map(lambda v: np.nan if pd.isna(v) else float(v)).astype("float64"))
            except (TypeError, ValueError, OverflowError):
                return self._generic(s)
        if kind in ("datetime64", "datetime", "date"):
            try:
                naive = s.map(lambda v: v if pd.isna(v) else (v.replace(tzinfo=None) if getattr(v, "tzinfo", None) else v))
                if any(getattr(v, "tzinfo", None) for v in s.dropna().head(2000)):
                    self.tz = "mixed"
                conv = pd.to_datetime(naive)
                if conv.isna().sum() == s.isna().sum():
                    return self._date(conv)
            except (ValueError, TypeError, OverflowError):
                pass
            self.tz = None
            return self._generic(s)
        if kind in ("timedelta", "timedelta64"):
            try:
                return self._duration(pd.to_timedelta(s))
            except (ValueError, TypeError, OverflowError):
                return self._generic(s)
        if kind == "time":
            self.kind = "time"
            vals = [np.nan if pd.isna(v) else (v.hour * 3600 + v.minute * 60 + v.second + v.microsecond / 1e6) / 86400 for v in s]
            self.arr = np.asarray(vals, dtype="float64")
            self._replace(np.isnan(self.arr), None)
            self.numfmt = "hh:mm:ss"
            return
        return self._generic(s)

    def _generic(self, s: pd.Series):
        """Mixed values: numbers and texts stay what they are, anything else is written as its text."""
        self.kind = "mixed"
        out, other = [], 0
        for v in s:
            if v is None or v is pd.NA or v is pd.NaT or (isinstance(v, (float, np.floating)) and v != v):
                out.append(None)
            elif isinstance(v, (bool, np.bool_)):
                out.append(bool(v))
            elif isinstance(v, (int, np.integer)):
                v = int(v)
                if abs(v) >= BIG:
                    self.counts["big"] += 1
                    v = str(v)
                out.append(v)
            elif isinstance(v, (float, np.floating)):
                v = float(v)
                if math.isinf(v):
                    self.counts["inf"] += 1
                    v = "inf" if v > 0 else "-inf"
                out.append(v)
            elif isinstance(v, str):
                out.append(_clean_text(v, self.counts))
            else:
                other += 1
                out.append(_clean_text(str(v), self.counts))
        if other:
            self.counts["other"] = other
        self.arr = out
        self._replace(np.zeros(len(out), dtype=bool), None)
        q = [i for i, v in enumerate(out) if isinstance(v, str) and v.startswith(QUOTED)]
        self.quote = np.asarray(q, dtype=np.int64)
        self.counts["formula"] = sum(1 for i in q if out[i].startswith("="))

    # -- values of a slice of rows

    def values(self, a: int, b: int) -> list:
        arr = self.arr
        out = arr[a:b].tolist() if isinstance(arr, np.ndarray) else list(arr[a:b])
        i0, i1 = np.searchsorted(self.pos, a), np.searchsorted(self.pos, b)
        for k in range(i0, i1):
            out[self.pos[k] - a] = self.rep[k]
        return out

    def quoted(self, a: int, b: int) -> set:
        if not len(self.quote):
            return set()
        i0, i1 = np.searchsorted(self.quote, a), np.searchsorted(self.quote, b)
        return set((self.quote[i0:i1] - a).tolist())

    def sample_width(self) -> float:
        """Characters wide enough for the header and the first values."""
        w = len(self.header) + 3
        head = self.values(0, min(self.n, 500))
        for v in head:
            if v is None:
                continue
            if isinstance(v, bool):
                n = 5
            elif isinstance(v, str):
                n = max((len(x) for x in v.split("\n")), default=0) if len(v) < 200 else 60
            elif self.numfmt and self.kind in ("date", "time", "duration"):
                n = len(self.numfmt.replace(".000", "")) if self.kind == "date" else 8
            elif isinstance(v, float):
                n = min(len(repr(round(v, 6))), 14) if not self.numfmt else min(len(repr(round(v, 6))) + 4, 16)
            else:
                n = len(str(v)) + (4 if self.numfmt else 0)
            w = max(w, n + 2)
        return float(min(max(w, 8), 60))


def _huge(s: pd.Series) -> bool:
    return any(not (isinstance(v, (int, np.integer)) and not isinstance(v, bool) and abs(int(v)) < 2 ** 62) for v in s.dropna().head(1000))


def _clean_text(v: str, counts: Counter) -> str:
    if _ILLEGAL.search(v):
        counts["control"] += 1
        v = _ILLEGAL.sub("", v)
    if len(v) > MAX_TEXT:
        counts["long"] += 1
        v = v[:MAX_TEXT]
    return v


# ---------------------------------------------------------------------------------------------------------------------------
# sheets

@dataclass
class Part:
    """One worksheet of the file: rows r0..r1 and the columns `cols` of a document sheet."""
    name: str
    r0: int
    r1: int
    cols: list
    rules: list = field(default_factory=list)  # (cell range, openpyxl rule): the highlights of the view as conditional formats


@dataclass
class SheetPlan:
    sheet: str  # the name in the document
    frame: pd.DataFrame
    view: dict
    cols: list = field(default_factory=list)  # Col, the index columns first
    index_cols: int = 0
    plain_index: bool = True
    parts: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    problems: list = field(default_factory=list)


def _columns(df: pd.DataFrame, view: dict) -> tuple[list, int, list]:
    """(the Cols of a sheet, how many of them are index columns, notes)."""
    notes, cols, formats = [], [], {}
    for e in view.get("formats") or []:
        if isinstance(e, dict) and isinstance(e.get("col"), str) and isinstance(e.get("format"), dict):
            formats[e["col"]] = e["format"]
    hidden = {c for c in view.get("hidden") or [] if isinstance(c, str)}
    widths = {k: v for k, v in (view.get("widths") or {}).items() if isinstance(k, str)}
    index = []
    if not loaders.row_numbers_only(df):
        frame = df.index.to_frame(index=False)
        for j in range(df.index.nlevels):
            name = df.index.names[j]
            index.append(Col(name if name is not None else ("index" if df.index.nlevels == 1 else f"level_{j}"), frame.iloc[:, j]))
    flat = df.columns.nlevels > 1
    for j in range(df.shape[1]):
        label = df.columns[j]
        header = " / ".join(str(x) for x in label) if flat and isinstance(label, tuple) else str(label)
        c = Col(header, df.iloc[:, j], formats.get(str(label)))
        c.hidden = str(label) in hidden
        if str(label) in widths:
            try:
                c.width = max(4.0, min(float(widths[str(label)]) / 7 + 1, 100.0))
            except (TypeError, ValueError):
                pass
        cols.append(c)
    if flat:
        notes.append("The column names had several levels; they are joined with / in the header.")
    return index + cols, len(index), notes


def _col_notes(sheet: str, c: Col) -> list:
    """The sentences for what was changed in one column."""
    n, k, name = [], c.counts, f'"{c.header}" of {sheet}'
    if c.tz:
        n.append(f"Column {name} has times in {'several time zones' if c.tz == 'mixed' else 'the time zone ' + c.tz}; "
                 "they are written as the local clock time of each, because Excel has no time zones.")
    if k["big"]:
        n.append(f"Column {name}: {k['big']:,} whole number{'s' * (k['big'] != 1)} with more than 15 digits "
                 f"{'are' if k['big'] != 1 else 'is'} written as text, because Excel keeps only 15 digits.")
    if k["inf"]:
        n.append(f"Column {name}: {k['inf']:,} infinite value{'s' * (k['inf'] != 1)} written as the text inf (Excel has no infinity).")
    if k["early"]:
        n.append(f"Column {name}: {k['early']:,} date{'s' * (k['early'] != 1)} before 1900 or after 9999 written as text, because Excel cannot hold them.")
    if k["negative"]:
        n.append(f"Column {name} has negative durations, which Excel cannot show as a time; the days are written as numbers.")
    if k["long"]:
        n.append(f"Column {name}: {k['long']:,} text{'s' * (k['long'] != 1)} longer than {MAX_TEXT:,} characters cut to that length (the most a cell holds).")
    if k["control"]:
        n.append(f"Column {name}: control characters were removed from {k['control']:,} text{'s' * (k['control'] != 1)} (a file cannot hold them).")
    if k["formula"]:
        n.append(f"Column {name}: {k['formula']:,} text{'s' * (k['formula'] != 1)} starting with = kept as text, not as formulas.")
    if k["other"]:
        n.append(f"Column {name} mixes kinds of values; {k['other']:,} that are neither numbers, texts nor dates are written as text.")
    return n


def _plan_sheet(session, name: str, df: pd.DataFrame, view: dict, split: bool, xname: str, taken: set | None = None) -> SheetPlan:
    plan = SheetPlan(name, df, view)
    plan.plain_index = loaders.row_numbers_only(df)
    cols, plan.index_cols, notes = _columns(df, view)
    plan.cols = cols
    plan.notes += notes
    for c in cols:
        plan.notes += _col_notes(name, c)
    rows, ncols = len(df), len(cols)
    per_sheet = XLSX_ROWS - 1
    r_parts = [(0, rows)] if rows <= per_sheet or not split else [(a, min(a + per_sheet, rows)) for a in range(0, rows, per_sheet)]
    if rows > per_sheet and not split:
        plan.problems.append(f'The sheet "{name}" has {rows:,} rows and an Excel worksheet holds at most {per_sheet:,} (and a header row). '
                             "Nothing is cut: choose to split it over several worksheets, or save it as .csv or .parquet instead.")
    keep = plan.index_cols
    if ncols > XLSX_COLS and not split:
        plan.problems.append(f'The sheet "{name}" has {ncols:,} columns and an Excel worksheet holds at most {XLSX_COLS:,}. '
                             "Nothing is cut: choose to split it over several worksheets, or save it as .csv or .parquet instead.")
    if ncols > XLSX_COLS and split and keep >= XLSX_COLS:
        plan.problems.append(f'The index of "{name}" alone has more than {XLSX_COLS:,} columns.')
    c_parts = [list(range(ncols))]
    if ncols > XLSX_COLS and split and keep < XLSX_COLS:
        room = XLSX_COLS - keep
        body = list(range(keep, ncols))
        c_parts = [list(range(keep)) + body[a:a + room] for a in range(0, len(body), room)]
    count = len(r_parts) * len(c_parts)
    n = 0
    for (a, b) in r_parts:
        for cp in c_parts:
            n += 1
            if count == 1:
                pname = xname
            else:
                tail = f" ({n})"
                base = (xname[:31 - len(tail)].rstrip(" '") or "Sheet") + tail
                pname = _own_name(base, taken) if taken is not None else base
            plan.parts.append(Part(pname, a, b, cp))
    if count > 1:
        plan.notes.append(f'The sheet "{name}" is split over {count} worksheets ({", ".join(p.name for p in plan.parts[:3])}'
                          f'{", ..." if count > 3 else ""}), because it is longer or wider than Excel allows.')
    if not ncols:
        plan.notes.append(f'The sheet "{name}" has no columns; its worksheet is empty.')
    for part in plan.parts:
        _highlights(plan, part, [plan.cols[j] for j in part.cols], part.r1 - part.r0)
    start = _start_of_file(session, name)
    if start:
        plan.notes.append(start)
    return plan


def _start_of_file(session, name: str) -> str | None:
    """'first N rows of M' for a sheet that is only a part of the file it was read from (text, Parquet or Excel)."""
    try:
        part = session._file_part(name)
    except Exception:
        return None
    if not part:
        return None
    return f'The sheet "{name}" holds {session._part_words(part)}.'


# ---------------------------------------------------------------------------------------------------------------------------
# charts

@dataclass
class Native:
    """What an Excel chart is made of, read back from the figure that the chart code drew."""
    kind: str  # bar barh line scatter pie
    title: str = ""
    xlabel: str = ""
    ylabel: str = ""
    categories: list = field(default_factory=list)
    series: list = field(default_factory=list)  # {name, color, y, x?, point_colors?, line?, marker?, width?}
    grouping: str = "clustered"  # clustered stacked percent
    legend: str | None = None  # None, "r", "t", "b"
    labels: bool = False
    inverted: bool = False
    xdate: bool = False
    grid: bool = True
    grid_x: bool = False
    gap: int = 25
    numfmt: str | None = None
    size: tuple = (8.0, 4.5)
    pct_labels: bool = False
    percent_axis: bool = False


@dataclass
class ChartPlan:
    title: str
    chart: object  # the session's Chart
    native: Native | None = None
    why: str | None = None
    png: bytes | None = None
    size: tuple = (8.0, 4.5)


def _hex(c) -> str:
    try:
        return mcolors.to_hex(c, keep_alpha=False)[1:].upper()
    except (ValueError, TypeError):
        return "257DE0"


def _title_of(fig, ax) -> str:
    sup = getattr(fig, "_suptitle", None)
    for t in (ax.get_title("left"), ax.get_title("center"), ax.get_title("right"), sup.get_text() if sup else ""):
        if t:
            return t
    return ""


def _as_frame(ns: dict) -> pd.DataFrame | None:
    d = ns.get("data")
    if isinstance(d, pd.Series):
        return d.to_frame()
    return d if isinstance(d, pd.DataFrame) else None


def _agree(frame: pd.DataFrame | None, ys: list) -> bool:
    """Does the frame the chart code made hold exactly the numbers that were drawn?"""
    if frame is None or frame.shape[1] != len(ys):
        return False
    try:
        for j, y in enumerate(ys):
            col = pd.to_numeric(frame.iloc[:, j], errors="coerce").to_numpy(dtype="float64")
            if len(col) != len(y) or not np.allclose(col, np.asarray(y, dtype="float64"), equal_nan=True, rtol=1e-9, atol=1e-12):
                return False
    except (TypeError, ValueError):
        return False
    return True


def _label_text(v) -> str:
    if isinstance(v, (pd.Timestamp, datetime.datetime, datetime.date)):
        t = pd.Timestamp(v)
        return str(t.date()) if t == t.normalize() else str(t)
    if isinstance(v, (pd.Period, pd.Interval)):
        return str(v)
    if isinstance(v, (float, np.floating)) and math.isfinite(v) and abs(v) < 1e15 and v == int(v):
        return str(int(v))
    return str(v)


def _legend_place(fig, ax) -> str | None:
    leg = ax.get_legend()
    if leg is None or not leg.get_visible():
        return None
    try:
        bb, ab = leg.get_window_extent(), ax.get_window_extent()
        cx, cy = (bb.x0 + bb.x1) / 2, (bb.y0 + bb.y1) / 2
        if cy > ab.y1 and ab.x0 < cx < ab.x1:
            return "t"
        if cy < ab.y0:
            return "b"
    except Exception:
        pass
    return "r"


def _number_axis_format(ticks: list) -> str | None:
    texts = [t for t in ticks if t]
    if texts and all(re.fullmatch(r"[−-]?\d+(\.\d+)?%", t) for t in texts):
        return '0"%"'
    if texts and all(re.fullmatch(r"[−-]?\d{1,3}(,\d{3})+", t) or re.fullmatch(r"[−-]?\d+", t) for t in texts) and any("," in t for t in texts):
        return "#,##0"
    return None


def _native(fig, ns: dict, params: dict | None) -> tuple[Native | None, str | None]:
    """An Excel chart from the figure, or (None, the reason in one sentence)."""
    from matplotlib.container import BarContainer, ErrorbarContainer
    from matplotlib.collections import PathCollection
    from matplotlib.patches import Wedge
    import matplotlib.dates as mdates

    p = params or {}
    blockers = [("errors", "error bars"), ("trend", "a trend line"), ("y2", "a second axis"), ("diverging", "a scale centred on its middle"),
                ("ref_line", "a reference line"), ("density", "a density plot"), ("points", "the single values drawn beside the bars"),
                ("panels", "several small charts in one picture"), ("label_col", "labels written at the points")]
    for key, what in blockers:
        if p.get(key):
            return None, f"it has {what}, which an Excel chart cannot show the same way"
    if any(p.get(k) not in (None, "linear") for k in ("scale_x", "scale_y")) or p.get("log_x") or p.get("log_y"):
        return None, "it has a logarithmic axis, which would read differently in an Excel chart"
    axes = [a for a in fig.axes if a.get_visible()]
    if len(axes) != 1:
        return None, "it has more than one plot (small charts side by side or a second axis)"
    ax = axes[0]
    if ax.get_xscale() != "linear" or ax.get_yscale() != "linear":
        return None, "it has a logarithmic axis, which would read differently in an Excel chart"
    fig.canvas.draw()
    n = Native("bar", _title_of(fig, ax), ax.get_xlabel(), ax.get_ylabel(), size=tuple(float(x) for x in fig.get_size_inches()))
    n.legend = _legend_place(fig, ax)
    conts = list(ax.containers)
    if any(isinstance(c, ErrorbarContainer) for c in conts):
        return None, "it has error bars, which an Excel chart cannot show the same way"
    wedges = [x for x in ax.patches if isinstance(x, Wedge)]
    others = [x for x in ax.collections]
    frame = _as_frame(ns)
    ticks = lambda axis: [t.get_text() for t in axis.get_ticklabels()]  # noqa: E731

    if wedges and len(wedges) == len(ax.patches) and not conts and not ax.lines and not others:
        return _pie(n, ax, wedges, frame)
    if conts and all(isinstance(c, BarContainer) for c in conts):
        if ax.lines or others:
            return None, "it has more than bars (lines or dots), which an Excel chart cannot show the same way"
        return _bars(n, ax, conts, frame, ticks, p)
    if conts:
        return None, "it is not a plain bar chart"
    if ax.lines and not others and not ax.patches:
        return _lines(n, ax, frame, ticks, mdates)
    if others and not ax.lines and not ax.patches:
        if not all(isinstance(c, PathCollection) for c in others):
            return None, "it draws areas or grids of cells (a density plot or heat map), which an Excel chart cannot show"
        return _points(n, ax, others, mdates)
    if ax.images:
        return None, "it is a heat map, which Excel has no chart for"
    return None, "it is a kind of chart that has no Excel chart with the same meaning (box plot, histogram, area...)"


def _bars(n: Native, ax, conts, frame, ticks, p: dict):
    horizontal = getattr(conts[0], "orientation", "vertical") == "horizontal"
    n.kind = "barh" if horizontal else "bar"
    k, m = len(conts), len(conts[0])
    if any(len(c) != m for c in conts) or m == 0:
        return None, "its bars are not the same in every series"
    ys, bases, colors = [], [], []
    for c in conts:
        if horizontal:
            ys.append([float(p.get_width()) for p in c])
            bases.append([float(p.get_x()) for p in c])
        else:
            ys.append([float(p.get_height()) for p in c])
            bases.append([float(p.get_y()) for p in c])
        colors.append([_hex(p.get_facecolor()) for p in c])
    if any(abs(b) > 1e-9 for b in bases[0]):
        return None, "its bars do not start at zero (a centred scale), which an Excel chart cannot show the same way"
    stacked = k > 1 and any(abs(b) > 1e-9 for base in bases[1:] for b in base)
    n.grouping = ("percent" if p.get("stacked") == "percent" else "stacked") if stacked else "clustered"
    texts = [t.get_text() for t in ax.texts]
    if texts:
        if len(texts) == k * m:
            n.labels = True
        else:
            return None, "it has texts written on it, which an Excel chart cannot show the same way"
    cats = None
    if frame is not None and len(frame) == m and _agree(frame, ys):
        cats = [_label_text(v) for v in frame.index]
    if cats is None:
        axis = ax.yaxis if horizontal else ax.xaxis
        names = ticks(axis)
        pos = list(axis.get_ticklocs())
        if len(names) == m and all(abs(pos[i] - i) < 1e-6 for i in range(m)) and all(names):
            cats = names
    if cats is None:
        return None, "its category names could not be read back exactly (the axis is a number scale)"
    n.categories = cats
    for j, c in enumerate(conts):
        label = c.get_label()
        name = label if label and not label.startswith("_") else (n.xlabel if horizontal else n.ylabel) or f"Series {j + 1}"
        s = {"name": name, "color": colors[j][0], "y": ys[j]}
        if len(set(colors[j])) > 1:
            s["point_colors"] = colors[j]
        n.series.append(s)
    n.legend = n.legend if k > 1 or n.legend else None
    if k == 1:
        n.legend = None
    width = abs(float(conts[0].patches[0].get_height() if horizontal else conts[0].patches[0].get_width()))
    group = width * (k if not stacked else 1)
    n.gap = int(max(0, min(500, round((1 - min(group, 0.95)) / max(min(group, 0.95), 0.05) * 100))))
    n.inverted = bool(ax.yaxis_inverted()) if horizontal else False
    value_axis = ax.xaxis if horizontal else ax.yaxis
    n.numfmt = _number_axis_format(ticks(value_axis))
    n.grid = any(g.get_visible() for g in value_axis.get_gridlines())
    return n, None


def _lines(n: Native, ax, frame, ticks, mdates):
    lines = list(ax.lines)
    named = [ln for ln in lines if not str(ln.get_label()).startswith("_")]
    if len(named) != len(lines) and len(lines) > 1:
        return None, "it has lines that are not data (a reference or trend line), which an Excel chart cannot show the same way"
    if any(re.search(r"trend|average|fit\b|regression", str(ln.get_label()), re.I) for ln in lines):
        return None, "it has a trend line or moving average, which an Excel chart cannot show the same way"
    if ax.texts:
        return None, "it has texts written on it, which an Excel chart cannot show the same way"
    n.kind = "line"
    xs = [np.asarray(ln.get_xdata()) for ln in lines]
    ys = [np.asarray(ln.get_ydata(), dtype="float64") for ln in lines]
    if sum(len(y) for y in ys) == 0:
        return None, "it has no data points"
    if sum(len(y) for y in ys) > NATIVE_POINTS:
        return None, f"it has {sum(len(y) for y in ys):,} points, which is more than an Excel chart reads well"
    labels = [str(ln.get_label()) for ln in lines]
    n.legend = n.legend if len(lines) > 1 else None
    one_x = all(len(x) == len(xs[0]) and (x == xs[0]).all() for x in xs)
    date_axis = type(ax.xaxis.get_converter()).__name__ in ("DatetimeConverter", "DateConverter", "ConciseDateConverter") or \
        any(isinstance(x.dtype, np.dtype) and x.dtype.kind == "M" for x in xs) or any(len(x) and isinstance(x[0], (pd.Timestamp, datetime.date, datetime.datetime)) for x in xs)
    period = type(ax.xaxis.get_converter()).__name__ == "PeriodConverter"
    series = [{"name": labels[i] if not labels[i].startswith("_") else (n.ylabel or f"Series {i + 1}"), "color": _hex(ln.get_color()), "y": ys[i].tolist(),
               "line": ln.get_linestyle(), "marker": ln.get_marker() not in (None, "None", "", " "), "width": float(ln.get_linewidth())} for i, ln in enumerate(lines)]
    n.series = series
    if period:  # pandas draws regular dates by period number: the frame the code made has the real dates
        if frame is not None and len(frame) == len(ys[0]) and _agree(frame, ys) and isinstance(frame.index, (pd.PeriodIndex, pd.DatetimeIndex)):
            dates = frame.index.to_timestamp() if isinstance(frame.index, pd.PeriodIndex) else frame.index
            for s in series:
                s["x"] = _serial(pd.Series(dates)).tolist()
            n.xdate = True
        else:
            return None, "its dates are drawn by period, which could not be read back exactly"
    elif date_axis:
        for i, s in enumerate(series):
            s["x"] = _serial(pd.Series(pd.to_datetime(xs[i]))).tolist()
        n.xdate = True
    else:
        cat = None
        if one_x and len(xs[0]) and np.issubdtype(np.asarray(xs[0]).dtype, np.number) and np.allclose(xs[0].astype(float), np.arange(len(xs[0]))):
            names = ticks(ax.xaxis)
            if frame is not None and len(frame) == len(xs[0]) and _agree(frame, ys) and not isinstance(frame.index, (pd.RangeIndex, pd.DatetimeIndex)):
                cat = [_label_text(v) for v in frame.index]
            elif names and len(names) == len(xs[0]) and any(re.search(r"[^\d.\-−,]", t) for t in names):
                pos = list(ax.xaxis.get_ticklocs())
                if all(abs(pos[i] - i) < 1e-6 for i in range(len(names))):
                    cat = names
        if cat is not None:
            n.categories = cat
        elif all(np.issubdtype(np.asarray(x).dtype, np.number) for x in xs):
            for i, s in enumerate(series):
                s["x"] = np.asarray(xs[i], dtype="float64").tolist()
            if isinstance(ax.xaxis.get_major_formatter(), (mdates.DateFormatter, mdates.AutoDateFormatter, mdates.ConciseDateFormatter)):
                for s in series:
                    s["x"] = [v + 25569 for v in s["x"]]  # days since 1970 -> since 1899-12-30
                n.xdate = True
        else:
            return None, "its x values are not numbers, dates or the names of categories"
    n.grid = any(g.get_visible() for g in ax.yaxis.get_gridlines())
    n.grid_x = any(g.get_visible() for g in ax.xaxis.get_gridlines())
    n.numfmt = _number_axis_format(ticks(ax.yaxis))
    return n, None


def _points(n: Native, ax, colls, mdates):
    n.kind = "scatter"
    n.series = []
    total = 0
    for j, c in enumerate(colls):
        if c.get_array() is not None:
            return None, "its points are coloured by a value (a colour scale), which an Excel chart cannot show the same way"
        off = np.ma.filled(np.ma.asarray(c.get_offsets()).astype("float64"), np.nan)
        if len(np.unique(np.round(np.asarray(c.get_sizes(), dtype=float), 6))) > 1:
            return None, "its points have different sizes, which an Excel chart cannot show the same way"
        total += len(off)
        faces = c.get_facecolor()
        color = _hex(faces[0]) if len(faces) else "257DE0"
        label = c.get_label()
        n.series.append({"name": label if label and not label.startswith("_") else (n.ylabel or f"Series {j + 1}"), "color": color,
                         "x": off[:, 0].tolist(), "y": off[:, 1].tolist()})
    if total == 0:
        return None, "it has no data points"
    if total > NATIVE_POINTS:
        return None, f"it has {total:,} points, which is more than an Excel chart reads well"
    if ax.texts:
        return None, "it has texts written at the points, which an Excel chart cannot show the same way"
    n.xdate = isinstance(ax.xaxis.get_major_formatter(), (mdates.DateFormatter, mdates.AutoDateFormatter, mdates.ConciseDateFormatter))
    if n.xdate:
        for s in n.series:
            s["x"] = [v + 25569 for v in s["x"]]
    n.legend = n.legend if len(colls) > 1 else None
    n.grid = any(g.get_visible() for g in ax.yaxis.get_gridlines())
    n.grid_x = any(g.get_visible() for g in ax.xaxis.get_gridlines())
    return n, None


def _pie(n: Native, ax, wedges, frame):
    n.kind = "pie"
    fr = [1.0 if abs(abs(w.theta2 - w.theta1) - 360) < 1e-6 else (w.theta2 - w.theta1) % 360 / 360 for w in wedges]
    first = wedges[0]
    # the app draws pies from 12 o'clock, clockwise (the Excel default)
    if abs((first.theta1 % 360) - 90) > 1e-6 and abs((first.theta2 % 360) - 90) > 1e-6:
        return None, "its first slice does not start at the top, which an Excel chart draws differently"
    texts = [t.get_text() for t in ax.texts]
    m = len(wedges)
    if len(texts) not in (m, 2 * m):
        return None, "its slices have no names or percentages that could be read back"
    names = texts[::2] if len(texts) == 2 * m else texts
    n.pct_labels = len(texts) == 2 * m
    values = [f * 100 for f in fr]
    if frame is not None and frame.shape[1] == 1 and len(frame) == m:
        col = pd.to_numeric(frame.iloc[:, 0], errors="coerce").to_numpy(dtype="float64")
        tot = np.nansum(col)
        if tot and np.allclose(col / tot, fr, atol=1e-6):
            values = col.tolist()
            names = [_label_text(v) for v in frame.index] if [str(v) for v in frame.index] == names else names
    n.categories = names
    n.series = [{"name": n.title or "Share", "color": "257DE0", "y": values, "point_colors": [_hex(w.get_facecolor()) for w in wedges]}]
    n.legend = None
    return n, None


# ---------------------------------------------------------------------------------------------------------------------------
# the plan

@dataclass
class Plan:
    sheets: list
    charts: list
    notes: list
    problems: list
    steps: list
    names: dict
    extras: dict  # worksheet names of Summary, Charts, Charts data, Steps
    path: Path
    summary: bool
    chart_mode: str


def _check_args(session, sheets, charts, steps, summary, split):
    if charts not in ("excel", "pictures", "none"):
        raise OpError('"charts" is "excel", "pictures" or "none".')
    for key, v in (("steps", steps), ("summary", summary), ("split", split)):
        if not isinstance(v, bool):
            raise OpError(f'"{key}" must be true or false.')
    if sheets is not None and (not isinstance(sheets, list) or not all(isinstance(x, str) for x in sheets)):
        raise OpError('"sheets" must be a list of sheet names.')


def _destination(session, path) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise OpError("Say where to save the Excel file.")
    p = session._path(path)
    if p.suffix.lower() != ".xlsx":
        raise OpError("The Excel file name must end in .xlsx.")
    if p.is_dir():
        raise OpError(f"{p.name} is a folder. Add a file name.")
    if not p.parent.is_dir():
        raise OpError(f"The folder {p.parent} does not exist.")
    return p


def _plan(session, path, sheets, charts, steps, summary, split, render: bool) -> Plan:
    """Everything that goes into the file and everything that is changed on the way. Run with the session's lock."""
    from . import same
    frames = session._frames()
    if not frames:
        raise OpError("There is nothing to export: the document has no sheets.")
    want = list(dict.fromkeys(sheets)) if sheets is not None else list(frames)
    if not want:
        raise OpError("Choose at least one sheet to export.")
    for w in want:
        if w not in frames:
            raise OpError(f'There is no sheet called "{w}". The sheets are: {", ".join(frames)}.')
    want = [w for w in frames if w in want]  # tab order
    p = _destination(session, path)
    same.expose(frames.values())
    names, notes = sheet_names(want, RESERVED)
    taken = {x.lower() for x in names} | {"history"}
    plans, problems = [], []
    for w, xname in zip(want, names):
        sp = _plan_sheet(session, w, frames[w], session._shown_view(w) if hasattr(session, "_shown_view") else {}, split, xname, taken)
        plans.append(sp)
        notes += sp.notes
        problems += sp.problems
    extras = {k: _own_name(k, taken) for k in RESERVED}
    chart_plans, chart_notes = ([], [])
    if charts != "none":
        chart_plans, chart_notes = _plan_charts(session, charts, render)
    elif session._doc.charts:
        n = len(session._doc.charts)
        notes.append(f"{n} chart{'s' * (n != 1)} left out, as asked.")
    notes += chart_notes
    for cp in chart_plans:
        if cp.native is None and charts == "excel" and cp.why:
            notes.append(f'The chart "{cp.title}" is a picture in the Excel file: {cp.why}.')
    if p.exists() and any((p.parent / f).exists() for f in (f".~lock.{p.name}#", f"~${p.name}")):
        notes.append(f"{p.name} seems to be open in Excel or LibreOffice (a lock file is next to it). Close it there, or what you see on screen will not match the saved file.")
    step_rows = _steps(session) if steps else []
    return Plan(plans, chart_plans, notes, problems, step_rows, dict(zip(want, names)), extras, p, summary, charts)


def _plan_charts(session, mode: str, render: bool) -> tuple[list, list]:
    out, notes = [], []
    from . import session as S
    for chart in session._doc.charts:
        title = chart.label[len("Chart: "):] if chart.label.startswith("Chart: ") else chart.label
        cp = ChartPlan(title, chart)
        params = chart.params
        if chart.code.startswith(S._FIGURE):
            cp.why = "it was drawn by a step of a script"
            _picture_export(session, cp, render)
        elif isinstance(params, dict) and params.get("from_file"):
            cp.why = "it is drawn from the whole file, not from the rows of the sheet"
            _picture_export(session, cp, render)
        else:
            try:
                ns = S._clone(session._ns)
                ran = session._exec(ns, S._clean(chart.code) + "\n__fig__ = plt.gcf()", render=("png", 200) if render else False)
                fig = ns.get("__fig__")
                cp.title = ran.title or title
                if ran.image:
                    cp.png = base64.b64decode(ran.image)
                if fig is not None:
                    cp.size = tuple(float(x) for x in fig.get_size_inches())
                if mode == "excel" and fig is not None and (params is None or params.get("kind") in NATIVE_CHARTS or params.get("kind") is None):
                    try:
                        cp.native, cp.why = _native(fig, ns, params)
                    except Exception:
                        cp.native, cp.why = None, "its numbers could not be turned into an Excel chart"
                elif mode == "excel":
                    name = {"hist": "a histogram", "box": "a box plot", "heatmap": "a heat map", "area": "an area chart"}.get(params.get("kind"), "this kind of chart") if isinstance(params, dict) else "this kind of chart"
                    cp.why = f"{name} has no Excel chart with the same meaning here"
            except OpError as e:
                notes.append(f'The chart "{title}" could not be drawn and is left out: {e}')
                continue
            except Exception as e:  # a chart must never take the whole export down
                notes.append(f'The chart "{title}" could not be read back and is left out: {type(e).__name__}: {e}')
                continue
        if mode == "pictures":
            cp.native, cp.why = None, None
        out.append(cp)
    return out, notes


def _picture_export(session, cp: ChartPlan, render: bool):
    if not render:
        return
    try:
        res = session.export_chart(cp.chart.id, "png", "light")
        cp.png = base64.b64decode(res["data"])
    except OpError as e:
        cp.why = f"{cp.why}, and it could not be drawn again: {e}"


# -- steps

_PATH = re.compile(r"(?<![\w.])(?:[A-Za-z]:[\\/]|/|~[\\/])(?:[^\s\"'`<>|:*?\\/]+[\\/])+([^\s\"'`<>|:*?\\/]+)")
_STRING = re.compile(r"""(?P<q>['"])(?P<body>(?:\\.|(?!(?P=q))[^\\\n])*)(?P=q)""")


def _roots(roots) -> list:
    """Folders to take out first, longest first, each with its separator."""
    out = []
    for r in roots or ():
        r = str(r).rstrip("\\/")
        if len(r) > 1:
            out += [r + "/", r + "\\"]
    return sorted(set(out), key=len, reverse=True)


def public_text(text: str, roots=()) -> str:
    """Free text with the folders of file paths taken out: only the file names stay. `roots`: folders known to be private."""
    for r in _roots(roots):
        text = text.replace(r, "")
    return _PATH.sub(lambda m: m.group(1), text or "")


def public_code(code: str, roots=()) -> str:
    """Code with the folders of absolute paths in its string literals taken out (`"/home/me/data/x.csv"` -> `"x.csv"`)."""
    def one(m):
        body = m.group("body")
        if re.match(r"^(?:[A-Za-z]:[\\/]|/|~[\\/]|\\\\)", body) and not re.search(r"[()\[\]{}*+?^$|]", body):
            name = re.split(r"[\\/]", body.rstrip("\\/"))[-1]
            if name:
                return m.group("q") + name + m.group("q")
        return m.group(0)
    code = _STRING.sub(one, code or "")
    for r in _roots(roots):
        code = code.replace(r, "")
    return code


def _steps(session) -> list:
    """[{n, what, before, after, code, off}] for the steps that were applied. Row counts come from the snapshots the session still holds."""
    doc = session._doc
    head = doc.head
    roots = {str(session.cwd), str(Path.home())}
    for s in head:
        for rel, absolute in (s.info.paths if s.info else ()):
            roots.add(str(Path(absolute).parent))
    try:
        keys = session._keys(head)
    except Exception:
        keys = []
    out = []
    for k, s in enumerate(head):
        rows = [None, None]
        i = s.info
        sheet = (i.made or i.sheet) if i is not None else None
        after = session._snaps.get(keys[k + 1]) if k + 1 < len(keys) else None
        if sheet is None and after is not None:  # a step of hand-written code: the one sheet it assigns, when there is just one
            from . import session as S
            made = [n for n in S._name_assigns(s.code) if isinstance(after.get(n), pd.DataFrame) and not n.startswith("_")]
            sheet = made[0] if len(made) == 1 else None
        for slot, key in ((0, keys[k] if k < len(keys) else None), (1, keys[k + 1] if k + 1 < len(keys) else None)):
            snap = session._snaps.get(key) if key is not None else None
            if snap is not None and sheet and isinstance(snap.get(sheet), pd.DataFrame):
                rows[slot] = len(snap[sheet])
        out.append({"n": k + 1, "what": public_text(s.label, roots), "before": rows[0], "after": rows[1], "code": public_code(s.code, roots), "off": bool(s.off)})
    return out


# ---------------------------------------------------------------------------------------------------------------------------
# the answer

def _answer(plan: Plan, written: int | None, exists: bool) -> dict:
    sheets = [{"name": part.name, "rows": part.r1 - part.r0, "columns": len(part.cols), "from": sp.sheet} for sp in plan.sheets for part in sp.parts]
    charts = [{"title": cp.title, "as": "excel" if cp.native else "picture", **({"why": cp.why} if cp.why and plan.chart_mode == "excel" else {})} for cp in plan.charts]
    return {"path": str(plan.path), "exists": exists, "bytes": written, "sheets": sheets, "charts": charts, "notes": list(plan.notes), "problems": list(plan.problems)}


def export(session, path, overwrite: bool = False, sheets=None, charts: str = "excel", steps: bool = True, summary: bool = False,
           split: bool = False, write: bool = True) -> dict:
    """The document as an .xlsx file (`write`), or only what that would do (`write=False`, the check)."""
    _check_args(session, sheets, charts, steps, summary, split)
    from . import session as S
    with session._lock:
        if write:
            session._at_end()
        plan = _plan(session, path, sheets, charts, steps, summary, split, render=write)
        exists = plan.path.exists()
        if not write:
            return _answer(plan, None, exists)
        if plan.problems:
            raise OpError(plan.problems[0] + (f" ({len(plan.problems) - 1} more problems.)" if len(plan.problems) > 1 else ""))
        if exists and not overwrite:
            raise S.Exists(f"{plan.path.name} already exists.")
        frames = {sp.sheet: sp.frame for sp in plan.sheets}
        code = save_code(session, plan, frames)
    size = _write(plan, overwrite)
    from dataclasses import replace
    with session._lock:
        doc = session._doc
        names = [sp.sheet for sp in plan.sheets]
        label = f"Save {', '.join(names[:3])}{' and ' + str(len(names) - 3) + ' more' if len(names) > 3 else ''} to {plan.path.name}"
        session._commit(replace(doc, saves=doc.saves + (S.Save(label, code, session._paths(plan.path)),)), session._ns)
        state = session.state()
    return {**_answer(plan, size, True), "state": state}


def save_code(session, plan: Plan, frames: dict) -> str:
    """Plain pandas that writes the same data: one to_excel per worksheet. The looks are the app's."""
    target = lit(loaders.shown(plan.path, session.cwd))
    lines, body = [], []
    for sp in plan.sheets:
        df, var = sp.frame, sp.sheet
        tz = [j for j, t in enumerate(df.dtypes) if isinstance(t, pd.DatetimeTZDtype)]
        idx_tz = (not sp.plain_index) and (
            isinstance(df.index.dtype, pd.DatetimeTZDtype)
            or (isinstance(df.index, pd.MultiIndex) and any(isinstance(df.index.get_level_values(k).dtype, pd.DatetimeTZDtype) for k in range(df.index.nlevels)))
        )
        if (tz or idx_tz) and var.isidentifier():
            lines.append(f"{var}_xlsx = {var}.copy()")
            for j in tz:
                if df.columns.is_unique:
                    col = f"{var}_xlsx[{lit(df.columns[j])}]"
                    lines.append(f"{col} = {col}.dt.tz_localize(None)  # Excel has no time zones")
                else:
                    lines.append(f"{var}_xlsx.isetitem({j}, {var}_xlsx.iloc[:, {j}].dt.tz_localize(None))  # Excel has no time zones")
            if idx_tz:
                if isinstance(df.index, pd.MultiIndex):
                    for k in range(df.index.nlevels):
                        if isinstance(df.index.get_level_values(k).dtype, pd.DatetimeTZDtype):
                            lines.append(f"{var}_xlsx.index = {var}_xlsx.index.set_levels({var}_xlsx.index.levels[{k}].tz_localize(None), level={k})")
                else:
                    lines.append(f"{var}_xlsx.index = {var}_xlsx.index.tz_localize(None)  # Excel has no time zones")
            var = f"{var}_xlsx"
        for part in sp.parts:
            frame = var
            whole = part.r0 == 0 and part.r1 == len(df) and len(part.cols) == len(sp.cols)
            if not whole:
                keep = [c - sp.index_cols for c in part.cols if c >= sp.index_cols]
                cols = f"{keep[0]}:{keep[-1] + 1}" if keep and keep == list(range(keep[0], keep[-1] + 1)) else ":"
                frame = f"{var}.iloc[{part.r0}:{part.r1}, {cols}]"
            extra = ", index=False" if sp.plain_index else (', index_label="index"' if df.index.name is None and df.index.nlevels == 1 else "")
            body.append(f"    {frame}.to_excel(writer, sheet_name={lit(part.name)}{extra})")
    head = [*lines, f"with pd.ExcelWriter({target}) as writer:", *body,
            "# bamboosheet adds the looks to this file (bold header, widths, number formats, charts, a Steps sheet); this code writes the data."]
    return "\n".join(head)


# ---------------------------------------------------------------------------------------------------------------------------
# writing

def _write(plan: Plan, overwrite: bool) -> int:
    """Write the workbook to a temporary file next to the target and move it over. A failure leaves the old file as it was."""
    p = plan.path
    tmp = str(p.parent / f".bamboosheet-{uuid.uuid4().hex[:10]}.tmp")
    try:
        os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))  # the file gets the permissions the user's umask gives, not 0600
    except OSError as e:
        raise OpError(f"Could not write in the folder {p.parent}: {e.strerror or e}") from None
    try:
        try:
            with xlsxfast.faster_cells():
                wb = build_workbook(plan)
                try:
                    wb.save(tmp)
                finally:
                    wb.close()
        except OSError as e:
            raise OpError(f"Could not write the file: {e.strerror or e}") from None
        try:
            if p.exists() and not os.access(p, os.W_OK):
                raise OpError(f"{p.name} cannot be changed (it is read-only). Choose another name or make it writable.")
            if p.exists():
                with contextlib.suppress(OSError):
                    os.chmod(tmp, p.stat().st_mode & 0o777)  # an overwritten file keeps its permissions
            os.replace(tmp, p)
        except PermissionError:
            raise OpError(f"{p.name} is open in another program (Excel?) or cannot be changed. Close it and try again, or choose another name. Nothing was written.") from None
        except OSError as e:
            raise OpError(f"Could not save {p.name}: {e.strerror or e}") from None
        return p.stat().st_size
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _text_cell(ws, text, bold: bool = False, **style):
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    text = _ILLEGAL.sub("", str(text))
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT - 12] + " ... (cut)"
    c = WriteOnlyCell(ws, value=text)
    c.data_type = "s"  # never a formula, whatever the text starts with
    if bold or style.get("size") or style.get("color") or style.get("italic"):
        c.font = Font(bold=bold, size=style.get("size"), color=style.get("color"), italic=style.get("italic", False))
    if style.get("wrap") or style.get("top"):
        from openpyxl.styles import Alignment
        c.alignment = Alignment(wrap_text=bool(style.get("wrap")), vertical="top" if style.get("top") else None)
    return c


def build_workbook(plan: Plan):
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    wb.properties.creator = "BambooSheet"
    wb.properties.title = "BambooSheet export"
    summary_ws = wb.create_sheet(plan.extras["Summary"]) if plan.summary else None
    part_ws = {}
    for sp in plan.sheets:
        for part in sp.parts:
            part_ws[id(part)] = wb.create_sheet(part.name)
    charts_ws = data_ws = None
    if plan.charts:
        charts_ws = wb.create_sheet(plan.extras["Charts"])
        if any(cp.native for cp in plan.charts):
            data_ws = wb.create_sheet(plan.extras["Charts data"])
    steps_ws = wb.create_sheet(plan.extras["Steps"]) if plan.steps else None
    if summary_ws is not None:
        _write_summary(summary_ws, plan)
    for sp in plan.sheets:
        for part in sp.parts:
            _write_part(part_ws[id(part)], sp, part)
    if charts_ws is not None:
        blocks = _write_chart_data(data_ws, plan) if data_ws is not None else {}
        _write_charts(charts_ws, plan, data_ws, blocks)
    if steps_ws is not None:
        _write_steps(steps_ws, plan)
    return wb


def _write_part(ws, sp: SheetPlan, part: Part):
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter as L
    cols = [sp.cols[j] for j in part.cols]
    n = part.r1 - part.r0
    if not cols:
        return
    try:
        asked = max(0, int(sp.view.get("freeze_cols") or 0))
    except (TypeError, ValueError):
        asked = 0
    freeze = min(len(cols) - 1, sp.index_cols + asked) if len(cols) > 1 else 0
    ws.freeze_panes = f"{L(freeze + 1)}2" if freeze else "A2"
    ws.auto_filter.ref = f"A1:{L(len(cols))}{n + 1}"
    for i, c in enumerate(cols, 1):
        d = ws.column_dimensions[L(i)]
        d.width = c.width or c.sample_width()
        if c.hidden:
            d.hidden = True
    for ref, rule in part.rules:
        ws.conditional_formatting.add(ref, rule)
    _page(ws, landscape=len(cols) > 7, titles="1:1")
    bold, fill = Font(bold=True), PatternFill("solid", start_color="F2F2F2", end_color="F2F2F2")
    edge = Border(bottom=Side(style="thin", color="999999"))
    head = []
    for c in cols:
        h = WriteOnlyCell(ws, value=c.header)
        h.data_type = "s"
        h.font, h.fill, h.border = bold, fill, edge
        h.alignment = Alignment(vertical="center", horizontal="right" if c.kind in ("int", "float", "date", "duration", "time") else None)
        head.append(h)
    ws.append(head)
    styled = [(j, c) for j, c in enumerate(cols) if c.numfmt]
    shared = {}
    for j, c in styled:
        cell = WriteOnlyCell(ws)
        cell.number_format = c.numfmt
        shared[j] = cell
    quoted_cols = [j for j, c in enumerate(cols) if len(c.quote)]
    fast = xlsxfast.attach(ws)  # rows as ready-made text (the same file, far quicker); else openpyxl's cells
    if fast:
        letters = [L(i) for i in range(1, len(cols) + 1)]
        styles = {j: shared[j].style_id for j in shared}
        qstyle = _quoted_cell(ws, "x").style_id if quoted_cols else None
    step = max(1, min(CHUNK, CELLS // max(1, len(cols))))
    for a in range(part.r0, part.r1, step):
        b = min(a + step, part.r1)
        lists = [c.values(a, b) for c in cols]
        quote = {j: cols[j].quoted(a, b) for j in quoted_cols}
        if fast:
            numbers = [str(i) for i in range(a - part.r0 + 2, b - part.r0 + 2)]
            cells = [xlsxfast.column(v, letters[j], numbers, styles.get(j), quote.get(j, ()), qstyle) for j, v in enumerate(lists)]
            if None not in cells:
                ws.append(xlsxfast.rows(cells, a - part.r0 + 2))
                continue
        for i, row in enumerate(zip(*lists)):
            if styled or quoted_cols:
                row = list(row)
                for j, _ in styled:
                    v = row[j]
                    if v is not None and not isinstance(v, str):
                        cell = shared[j]
                        cell.value = v
                        row[j] = cell
                for j in quoted_cols:
                    if i in quote[j]:
                        row[j] = _quoted_cell(ws, row[j])
            ws.append(row)


def _page(ws, landscape: bool = True, titles: str | None = None):
    """What a printout looks like: one page wide, the header row on every page."""
    from openpyxl.worksheet.properties import PageSetupProperties
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    if titles:
        ws.print_title_rows = titles


def _quoted_cell(ws, text):
    from openpyxl.cell import WriteOnlyCell
    c = WriteOnlyCell(ws, value=text)
    c.data_type = "s"
    c.quotePrefix = True
    return c


def _highlights(sp: SheetPlan, part: Part, cols: list, n: int):
    """The highlight rules of the view as conditional formats: fills `part.rules`, says what could not be written."""
    from openpyxl.formatting.rule import CellIsRule, FormulaRule, Rule
    from openpyxl.styles import PatternFill
    from openpyxl.styles.differential import DifferentialStyle
    from openpyxl.utils import get_column_letter as L
    rules = [e for e in sp.view.get("highlight") or [] if isinstance(e, dict) and isinstance(e.get("col"), str)]
    if not rules or n < 1:
        return
    by_header = {}
    for i, c in enumerate(cols[sp.index_cols:], sp.index_cols + 1):
        by_header.setdefault(c.header, (i, c))
    for r in rules:
        hit = by_header.get(r["col"])
        if hit is None:
            continue
        i, c = hit
        letter, ref, top = L(i), f"{L(i)}2:{L(i)}{n + 1}", f"{L(i)}2"
        colour = HIGHLIGHTS.get(r.get("color"), HIGHLIGHTS[1])
        fill = PatternFill(start_color=colour, end_color=colour, fill_type="solid")
        dxf = DifferentialStyle(fill=fill)
        rule, kind = r.get("rule"), ("number" if c.kind in ("int", "float") else "date" if c.kind == "date" else "text")
        a, b = r.get("a"), r.get("b")
        made = None
        try:
            if rule == "empty":
                made = FormulaRule(formula=[f"ISBLANK({top})"], fill=fill)
            elif rule == "dups":
                made = Rule(type="duplicateValues", dxf=dxf)
            elif rule in ("top", "bottom") and kind == "number":
                made = Rule(type="top10", rank=10, bottom=rule == "bottom", dxf=dxf)
            elif rule == "contains" and a not in (None, ""):
                made = FormulaRule(formula=[f'NOT(ISERROR(SEARCH("{_q(a)}",{top})))'], fill=fill)
            elif kind == "number" and rule in ("gt", "lt", "eq", "between"):
                x = float(a)
                y = float(b) if b not in (None, "") else None
                if math.isfinite(x) and (rule != "between" or (y is not None and math.isfinite(y))):
                    op = {"gt": "greaterThan", "lt": "lessThan", "eq": "equal", "between": "between"}[rule]
                    made = CellIsRule(operator=op, formula=[repr(x)] + ([repr(y)] if rule == "between" else []), fill=fill)
            elif kind == "date" and rule in ("gt", "lt", "eq", "between"):
                ta = pd.Timestamp(a) if a not in (None, "") else pd.NaT
                tb = pd.Timestamp(b) if rule == "between" and b not in (None, "") else pd.NaT
                if pd.notna(ta) and (rule != "between" or pd.notna(tb)):
                    x = float(_serial(pd.Series([ta]))[0])
                    y = float(_serial(pd.Series([tb]))[0]) if rule == "between" else None
                    if math.isfinite(x) and (y is None or math.isfinite(y)):
                        made = {"gt": CellIsRule(operator="greaterThan", formula=[repr(x)], fill=fill),
                                "lt": CellIsRule(operator="lessThan", formula=[repr(x)], fill=fill),
                                "eq": FormulaRule(formula=[f"AND({top}>={x!r},{top}<{x + 1!r})"], fill=fill),
                                "between": FormulaRule(formula=[f"AND({top}>={min(x, y)!r},{top}<{max(x, y) + 1!r})"], fill=fill) if y is not None else None}[rule]
            elif kind == "text" and rule in ("gt", "lt", "eq", "between"):
                if a is not None and (rule != "between" or b is not None):
                    op = {"gt": "greaterThan", "lt": "lessThan", "eq": "equal", "between": "between"}[rule]
                    made = CellIsRule(operator=op, formula=[f'"{_q(a)}"'] + ([f'"{_q(b)}"'] if rule == "between" else []), fill=fill)
        except (TypeError, ValueError):
            made = None
        if made is None:
            note = f'The highlight of column "{r["col"]}" in {sp.sheet} could not be written as an Excel rule and is left out.'
            if note not in sp.notes:
                sp.notes.append(note)
            continue
        part.rules.append((ref, made))


def _q(text) -> str:
    return _ILLEGAL.sub("", str(text)).replace('"', '""')


# -- chart data, charts

def _write_chart_data(ws, plan: Plan) -> dict:
    """Blocks of numbers for the native charts, one under the other. Returns {chart index: block info}."""
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    ws.column_dimensions["A"].width = 24
    blocks, row = {}, 1
    ws.append([_text_cell(ws, "The numbers behind the charts. Each Excel chart reads its block; change a number and the chart follows.", italic=True, color="666666")])
    ws.append([])
    row = 3
    for k, cp in enumerate(plan.charts):
        n = cp.native
        if n is None:
            continue
        ws.append([_text_cell(ws, f"Chart {k + 1}: {cp.title}", bold=True)])
        head_row = row + 1
        if n.kind in ("bar", "barh", "pie") or (n.kind == "line" and n.categories):
            xname = n.xlabel if n.kind in ("bar", "line") else n.ylabel if n.kind == "barh" else "category"
            header = [_text_cell(ws, xname or "category", bold=True)] + [_text_cell(ws, s["name"], bold=True) for s in n.series]
            ws.append(header)
            for i, cat in enumerate(n.categories):
                ws.append([_text_cell(ws, cat)] + [s["y"][i] if isinstance(s["y"][i], (int, float)) and math.isfinite(s["y"][i]) else None for s in n.series])
            rows = len(n.categories)
            blocks[k] = {"head": head_row, "rows": rows, "cols": 1 + len(n.series)}
            row = head_row + rows + 2
        else:  # numbers or dates on x: a pair of columns per series
            header = []
            for s in n.series:
                header += [_text_cell(ws, n.xlabel or "x", bold=True), _text_cell(ws, s["name"], bold=True)]
            ws.append(header)
            rows = max(len(s["y"]) for s in n.series)
            date = None
            if n.xdate:
                date = WriteOnlyCell(ws)
                date.number_format = "yyyy-mm-dd"
            for i in range(rows):
                line = []
                for s in n.series:
                    if i < len(s["y"]):
                        x = s["x"][i]
                        x_ok = not (isinstance(x, (float, np.floating)) and not math.isfinite(x))
                        if date is not None and x_ok:
                            c = WriteOnlyCell(ws, value=x)
                            c.number_format = "yyyy-mm-dd"
                            x = c
                        y = s["y"][i]
                        y_ok = isinstance(y, (int, float, np.number)) and math.isfinite(float(y))
                        line += [x if x_ok else None, y if y_ok else None]
                    else:
                        line += [None, None]
                ws.append(line)
            blocks[k] = {"head": head_row, "rows": rows, "cols": 2 * len(n.series)}
            row = head_row + rows + 2
        ws.append([])
    return blocks


CAPTION_ROWS = 2  # a line with the number and title, a line with what kind it is
IMG_BOX = (680, 460)  # pixels a picture may take
CHART_CM = 17.0  # width of an Excel chart
PX_PER_CM = 37.8
CELL_PX = (64, 20)  # a default worksheet cell


def _chart_px(cp: ChartPlan, img_size=None) -> tuple:
    """(width, height) in pixels of what is shown for a chart."""
    if cp.native is not None:
        w, h = cp.native.size
        return int(CHART_CM * PX_PER_CM), int(_chart_height(w, h) * PX_PER_CM)
    w, h = img_size or (1600, 900)
    scale = min(IMG_BOX[0] / w, IMG_BOX[1] / h, 1.0)
    return int(w * scale), int(h * scale)


def _chart_height(w: float, h: float) -> float:
    return max(7.0, min(CHART_CM * h / w, 11.5))


def _write_charts(ws, plan: Plan, data_ws, blocks: dict):
    """The charts in a grid of equal places, two across: a place is as big as the biggest chart, so nothing overlaps."""
    from openpyxl.drawing.image import Image
    from openpyxl.utils import get_column_letter as L
    ws.sheet_view.showGridLines = False
    _page(ws)
    count = len(plan.charts)
    sizes = []
    for k, cp in enumerate(plan.charts):
        sizes.append(_chart_px(cp, _png_size(cp.png) if cp.png else None))
    slot_cols = -(-max(w for w, _ in sizes) // CELL_PX[0]) + 1
    slot_rows = CAPTION_ROWS + -(-max(h for _, h in sizes) // CELL_PX[1]) + 2
    layout = {k: (1 + (k // 2) * slot_rows, 1 + (k % 2) * slot_cols) for k in range(count)}
    for r in range(((count + 1) // 2) * slot_rows):
        line = [None] * (2 * slot_cols)
        for k, (row, col) in layout.items():
            cp = plan.charts[k]
            if row == r + 1:
                line[col - 1] = _text_cell(ws, f"{k + 1}. {cp.title}", bold=True)
            elif row + 1 == r + 1:
                kind = "Excel chart (the numbers are in the worksheet Charts data)" if cp.native else "Picture" + (f": {cp.why}" if cp.why and plan.chart_mode == "excel" else "")
                line[col - 1] = _text_cell(ws, kind, italic=True, color="666666")
        ws.append(line)
    for k, cp in enumerate(plan.charts):
        row, col = layout[k]
        anchor = f"{L(col)}{row + CAPTION_ROWS}"
        if cp.native is not None and k in blocks:
            ws.add_chart(_excel_chart(cp.native, data_ws, blocks[k]), anchor)
        elif cp.png:
            img = Image(io.BytesIO(cp.png))
            img.width, img.height = sizes[k]
            ws.add_image(img, anchor)


def _png_size(png: bytes) -> tuple:
    import struct
    return struct.unpack(">II", png[16:24]) if png[:8] == b"\x89PNG\r\n\x1a\n" else (1600, 900)


def _excel_chart(n: Native, ws, blk: dict):
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference, ScatterChart, Series
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.marker import DataPoint, Marker
    first, rows = blk["head"], blk["rows"]
    if n.kind in ("bar", "barh"):
        ch = BarChart()
        ch.type = "bar" if n.kind == "barh" else "col"
        ch.grouping = {"clustered": "clustered", "stacked": "stacked", "percent": "percentStacked"}[n.grouping]
        if n.grouping != "clustered":
            ch.overlap = 100
        ch.gapWidth = n.gap
        data = Reference(ws, min_col=2, max_col=1 + len(n.series), min_row=first, max_row=first + rows)
        ch.add_data(data, titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=first + 1, max_row=first + rows))
        for s, spec in zip(ch.series, n.series):
            s.graphicalProperties.solidFill = spec["color"]
            s.graphicalProperties.line.solidFill = spec["color"]
            if spec.get("point_colors"):
                for i, col in enumerate(spec["point_colors"]):
                    pt = DataPoint(idx=i)
                    pt.graphicalProperties.solidFill = col
                    pt.graphicalProperties.line.solidFill = col
                    s.dPt.append(pt)
        if n.inverted:
            ch.x_axis.scaling.orientation = "maxMin"
            ch.x_axis.crosses = "max"
        if n.labels:
            ch.dataLabels = DataLabelList()
            ch.dataLabels.showVal = True
            ch.dataLabels.showSerName = ch.dataLabels.showCatName = ch.dataLabels.showLegendKey = ch.dataLabels.showPercent = False
            ch.dataLabels.numFmt = n.numfmt or "#,##0.##"
    elif n.kind == "pie":
        ch = PieChart()
        ch.add_data(Reference(ws, min_col=2, min_row=first, max_row=first + rows), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=first + 1, max_row=first + rows))
        s = ch.series[0]
        for i, col in enumerate(n.series[0].get("point_colors") or []):
            pt = DataPoint(idx=i)
            pt.graphicalProperties.solidFill = col
            pt.graphicalProperties.line.solidFill = "FFFFFF"
            s.dPt.append(pt)
        ch.dataLabels = DataLabelList()
        ch.dataLabels.showCatName = True
        ch.dataLabels.showPercent = n.pct_labels
        ch.dataLabels.showVal = False
        ch.dataLabels.showSerName = False
        ch.dataLabels.showLegendKey = False
        ch.firstSliceAng = 0
    elif n.kind == "line" and n.categories:
        ch = LineChart()
        ch.add_data(Reference(ws, min_col=2, max_col=1 + len(n.series), min_row=first, max_row=first + rows), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=first + 1, max_row=first + rows))
        for s, spec in zip(ch.series, n.series):
            _line_look(s, spec)
    else:
        ch = ScatterChart()
        ch.scatterStyle = "lineMarker"
        for j, spec in enumerate(n.series):
            xs = Reference(ws, min_col=1 + 2 * j, min_row=first + 1, max_row=first + rows)
            ys = Reference(ws, min_col=2 + 2 * j, min_row=first, max_row=first + rows)
            s = Series(ys, xs, title_from_data=True)
            if n.kind == "line":
                _line_look(s, spec)
            else:
                s.marker = Marker(symbol="circle", size=5)
                s.marker.graphicalProperties.solidFill = spec["color"]
                s.marker.graphicalProperties.line.solidFill = spec["color"]
                s.graphicalProperties.line.noFill = True
            ch.series.append(s)
        if n.xdate:
            ch.x_axis.number_format = "yyyy-mm-dd"
    if n.kind != "pie":
        ch.x_axis.title = (n.ylabel if n.kind == "barh" else n.xlabel) or None
        ch.y_axis.title = (n.xlabel if n.kind == "barh" else n.ylabel) or None
        ch.x_axis.delete = False
        ch.y_axis.delete = False
        if not n.grid:
            ch.y_axis.majorGridlines = None
        else:
            from openpyxl.chart.shapes import GraphicalProperties
            from openpyxl.drawing.line import LineProperties
            ch.y_axis.majorGridlines.spPr = GraphicalProperties(ln=LineProperties(solidFill="D9D9D9", w=9525))
        if getattr(ch.x_axis, "majorGridlines", None) is not None or n.grid_x:
            if n.grid_x and n.kind in ("scatter", "line"):
                from openpyxl.chart.axis import ChartLines
                from openpyxl.chart.shapes import GraphicalProperties
                from openpyxl.drawing.line import LineProperties
                ch.x_axis.majorGridlines = ChartLines(spPr=GraphicalProperties(ln=LineProperties(solidFill="D9D9D9", w=9525)))
            else:
                ch.x_axis.majorGridlines = None
        if n.numfmt and n.grouping != "percent":  # a 100 % chart has its own percent axis
            ch.y_axis.number_format = n.numfmt
    ch.title = n.title or None
    if n.title:
        ch.title.overlay = False
    if n.legend is None:
        ch.legend = None
    else:
        ch.legend.position = n.legend
    w, h = n.size
    ch.width = CHART_CM
    ch.height = _chart_height(w, h)
    return ch


def _line_look(s, spec: dict):
    from openpyxl.chart.marker import Marker
    s.graphicalProperties.line.solidFill = spec["color"]
    s.graphicalProperties.line.width = int(max(0.75, spec.get("width", 1.5)) * 12700)
    dash = {"--": "dash", ":": "sysDot", "-.": "dashDot"}.get(spec.get("line"))
    if dash:
        s.graphicalProperties.line.dashStyle = dash
    s.smooth = False
    s.marker = Marker(symbol="circle" if spec.get("marker") else "none", size=5)
    if spec.get("marker"):
        s.marker.graphicalProperties.solidFill = spec["color"]
        s.marker.graphicalProperties.line.solidFill = spec["color"]


# -- Steps and Summary

def _write_steps(ws, plan: Plan):
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter as L
    from . import __version__
    for col, w in zip("ABCDE", (7, 52, 12, 12, 110)):
        ws.column_dimensions[col].width = w
    ws.sheet_view.showGridLines = False
    _page(ws)
    ws.append([_text_cell(ws, "How this workbook was made", bold=True, size=14)])
    line = f"Made with BambooSheet {__version__} on {datetime.date.today().isoformat()}"
    if PROJECT_URL:
        c = WriteOnlyCell(ws, value=f'=HYPERLINK("{PROJECT_URL}","{line}")')
        c.font = Font(color="0563C1", underline="single")
        ws.append([c])
    else:
        ws.append([_text_cell(ws, line)])
    ws.append([_text_cell(ws, "Each step ran on the result of the one before it. The code is plain Python with pandas; to repeat the work, run it from the top.", italic=True, color="666666")])
    ws.append([])
    heads = []
    for h in ("Step", "What was done", "Rows before", "Rows after", "Code"):
        c = _text_cell(ws, h, bold=True)
        c.fill = PatternFill("solid", start_color="F2F2F2", end_color="F2F2F2")
        c.border = Border(bottom=Side(style="thin", color="999999"))
        heads.append(c)
    ws.append(heads)
    for s in plan.steps:
        what = s["what"] + ("  (switched off, not run)" if s["off"] else "")
        num = WriteOnlyCell(ws, value=s["n"])
        num.alignment = Alignment(horizontal="center", vertical="top")
        before, after = (WriteOnlyCell(ws, value=s[k]) for k in ("before", "after"))
        for c in (before, after):
            c.alignment = Alignment(vertical="top")
            c.number_format = "#,##0"
        ws.append([num, _text_cell(ws, what, wrap=True, top=True), before, after, _text_cell(ws, s["code"], wrap=True, top=True)])
    ws.append([])
    files = sorted({Path(str(public_text(x))).name for x in _loaded_files(plan)})
    if files:
        ws.append([_text_cell(ws, "Data files read: " + ", ".join(files))])
    if plan.notes:
        ws.append([])
        ws.append([_text_cell(ws, "Notes about this file", bold=True)])
        for note in plan.notes:
            ws.append([_text_cell(ws, public_text(note))])


def _loaded_files(plan: Plan) -> list:
    """File names that the steps open (found in their code, folders taken out already)."""
    found = []
    for s in plan.steps:
        found += re.findall(r"""read_\w+\(\s*[rRbBuUfF]?['"]([^'"\n]+)['"]""", s["code"])
    return found


def _write_summary(ws, plan: Plan):
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 14
    ws.column_dimensions["C"].width = 14
    ws.sheet_view.showGridLines = False
    ws.append([_text_cell(ws, "Summary", bold=True, size=14)])
    ws.append([])
    from openpyxl.styles import Alignment
    heads = [_text_cell(ws, "Worksheet", bold=True), _text_cell(ws, "Rows", bold=True), _text_cell(ws, "Columns", bold=True)]
    for c in heads[1:]:
        c.alignment = Alignment(horizontal="right")
    ws.append(heads)
    for sp in plan.sheets:
        for part in sp.parts:
            ws.append([_text_cell(ws, part.name), part.r1 - part.r0, len(part.cols)])
    if plan.charts:
        ws.append([])
        ws.append([_text_cell(ws, "Charts", bold=True), _text_cell(ws, "As", bold=True)])
        for cp in plan.charts:
            ws.append([_text_cell(ws, cp.title), _text_cell(ws, "Excel chart" if cp.native else "picture")])
    if plan.notes:
        ws.append([])
        ws.append([_text_cell(ws, "Notes", bold=True)])
        for note in plan.notes:
            ws.append([_text_cell(ws, public_text(note))])
