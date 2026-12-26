"""`df.to_excel(path)` without building a cell object for every value: the same file, written as ready-made XML text.

pandas makes a formatting object, then an openpyxl cell, for every value (about ten microseconds each; 200,000 x 20 values take
twenty seconds). Here a column of a slice of rows becomes text with one comprehension, and openpyxl only writes what is around
the rows (workbook, styles, sheet properties). The file is the one `to_excel` gives: same cells, types, number formats, styles
numbers, blanks, `inf`/`nan` as pandas writes them. The tests compare the XML byte by byte over a broad random frame.

Only frames this module handles completely are written here: numbers, truth values, text, dates and times (as pandas writes
them), durations, categories, one level of names. For anything else `save` says no (False) and the caller runs the ordinary
code. A check on a small frame decides once per process whether this openpyxl and pandas still agree with it; if not, the
answer is always no. Nothing of openpyxl or pandas is replaced: the worksheet writer used is a subclass for this one file.
"""

from __future__ import annotations

import contextlib
import datetime
import re
import threading
import zipfile

import numpy as np
import pandas as pd

from . import xlsxfast

CHUNK = 20_000  # rows made into text at a time, at most
CELLS = 400_000  # cells made into text at a time: a wide frame takes fewer rows per block
_ILLEGAL = None
_SURROGATE = re.compile("[\ud800-\udfff]")
_ok: bool | None = None
_lock = threading.RLock()
_MAX_TEXT = 32_767  # what a cell holds; pandas cuts longer text and warns, so those frames are left to it
_NA = (type(None), type(pd.NA), type(pd.NaT))
_EPOCH_DAYS = 25_569  # days from 1899-12-30 (Excel's day 0) to 1970-01-01
_DAY_US = 86_400_000_000
_TO_US = {"s": 1_000_000, "ms": 1_000, "us": 1}


class Fallback(Exception):
    """This frame is not one that is written here."""


def save(df: pd.DataFrame, path, index: bool, text_formulas: bool = False) -> bool:
    """Write `df.to_excel(path, index=index)` (with `text_formulas`: the same, text that starts with = kept as text). True: done.
    False: not possible for this frame or here, and the file may be half written: write it the ordinary way."""
    if not xlsxfast.enabled or not xlsxfast._works() or not _agrees():
        return False
    try:
        with open(path, "wb") as handle:
            _write(df, handle, index, text_formulas)
    except Fallback:
        return False
    return True


# ---------------------------------------------------------------------------------------------------------------------------
# what is written

class _Col:
    """One column of the file: its kind, its values, the value of its header cell (`skip`: no header cell, the unnamed index)."""
    __slots__ = ("kind", "series", "head", "skip", "style", "first")

    def __init__(self, kind, series, head, skip=False):
        self.kind, self.series, self.head, self.skip, self.style, self.first = kind, series, head, skip, None, None


def _kind(s: pd.Series) -> str:
    t = s.dtype
    if isinstance(t, (pd.CategoricalDtype, pd.StringDtype)) or t == object:
        return "obj"
    if pd.api.types.is_bool_dtype(t):
        return "bool"
    if pd.api.types.is_integer_dtype(t):
        return "int"
    if pd.api.types.is_float_dtype(t):
        return "float"
    if isinstance(t, np.dtype) and t.kind == "M":
        return "dt"
    if isinstance(t, np.dtype) and t.kind == "m":
        return "td"
    raise Fallback  # a time zone, periods, intervals, complex numbers, ...


def _head(name, text_formulas: bool):
    """The value of a header cell, or Fallback for a name that is not plain."""
    t = type(name)
    if t is str:
        _check_text(name, text_formulas)
        return name
    if t is int:
        return name
    if name is None or (t is float and name != name):
        return None
    raise Fallback


def _check_text(v: str, text_formulas: bool):
    """Text that openpyxl treats as more than text (an error value, a formula) or refuses (control characters) is left to it."""
    global _ILLEGAL
    if _ILLEGAL is None:
        with _lock:
            if _ILLEGAL is None:
                from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
                _ILLEGAL = ILLEGAL_CHARACTERS_RE
    if v in xlsxfast._ERRORS or len(v) > _MAX_TEXT or _ILLEGAL.search(v) or _SURROGATE.search(v) or (len(v) > 1 and v[0] == "=" and not text_formulas):
        raise Fallback


def _plan(df: pd.DataFrame, index: bool, text_formulas: bool) -> list[_Col]:
    if not len(df) or not df.shape[1] or isinstance(df.columns, pd.MultiIndex) or df.index.nlevels != 1 \
            or len(df) + 1 > 1_048_576 or df.shape[1] + int(index) > 16_384:
        raise Fallback
    cols = []
    if index:
        label = df.index.names[0]
        if label is not None and type(label) is not str:
            raise Fallback
        if label:
            _check_text(label, text_formulas)
        s = pd.Series(df.index.array, copy=False)
        cols.append(_Col(_kind(s), s, label, skip=not label))
    heads = list(df.columns)
    for j in range(df.shape[1]):
        s = df.iloc[:, j]
        cols.append(_Col(_kind(s), s, _head(heads[j], text_formulas)))
    return cols


def _write(df: pd.DataFrame, handle, index: bool, text_formulas: bool):
    from openpyxl import Workbook
    cols = _plan(df, index, text_formulas)
    n = len(df)
    wb = Workbook()
    wb.remove(wb.worksheets[0])  # as pandas' writer does
    ws = wb.create_sheet()
    ws.title = "Sheet1"
    _styles(wb, ws, cols)
    letters = [_letter(i) for i in range(1, len(cols) + 1)]
    ws.calculate_dimension = lambda: f"A1:{letters[-1]}{n + 1}"
    ws._bamboo_rows = lambda: _rows(cols, letters, n, text_formulas)
    wb.properties.modified = datetime.datetime.now(tz=datetime.timezone.utc).replace(tzinfo=None)
    with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:  # closed before the file is, whatever happens
        _book(wb, archive).save()


def _letter(i: int) -> str:
    from openpyxl.utils import get_column_letter
    return get_column_letter(i)


def _styles(wb, ws, cols: list[_Col]):
    """Give the number formats and cell styles the numbers pandas' cells would have: formats in the order the cells are made (column
    by column), styles in the order the cells are written (row by row). The cells here are never put in the sheet."""
    from openpyxl.cell import Cell
    styled = []
    for j, c in enumerate(cols):
        if c.kind in ("dt", "td"):
            ok = c.series.notna().to_numpy()
            if ok.any():
                c.first = int(ok.argmax())
                styled.append((c, j))
    made = {}
    for c, _ in styled:  # column by column: numFmt numbers
        if c.kind not in made:
            cell = Cell(ws)
            if c.kind == "dt":
                cell.value = pd.Timestamp("2000-01-01")
                cell.number_format = "YYYY-MM-DD HH:MM:SS"
            else:
                cell.value = 0.5
                cell.number_format = "0"
            made[c.kind] = cell
    ids = {}
    for c, j in sorted(styled, key=lambda cj: (cj[0].first, cj[1])):  # row by row: style numbers
        if c.kind not in ids:
            ids[c.kind] = made[c.kind].style_id
    for c, _ in styled:
        c.style = ids[c.kind]


# ---------------------------------------------------------------------------------------------------------------------------
# the rows

def _rows(cols: list[_Col], letters: list[str], n: int, text_formulas: bool):
    """The sheet's rows as text, the head first, then pieces of CHUNK rows."""
    head = "".join(_one(c.head, f"{L}1") for c, L in zip(cols, letters) if not c.skip)
    yield f'<row r="1">{head}</row>'
    step = max(1, min(CHUNK, CELLS // max(1, len(cols))))
    for a in range(0, n, step):
        b = min(a + step, n)
        numbers = [str(i) for i in range(a + 2, b + 2)]
        cells = [_column(c, a, b, L, numbers, text_formulas) for c, L in zip(cols, letters)]
        yield "".join(f'<row r="{i}">{"".join(t)}</row>' for i, t in enumerate(zip(*cells), a + 2))


def _one(v, ref: str) -> str:
    """One header cell."""
    if v is None:
        return f'<c r="{ref}" t="inlineStr" />'
    if type(v) is str:
        return xlsxfast._text(v, ref)
    return f'<c r="{ref}" t="n"><v>{v:.16g}</v></c>'



def _empty(L: str, r: str) -> str:
    return f'<c r="{L}{r}" t="inlineStr" />'


def _column(c: _Col, a: int, b: int, L: str, rows: list, text_formulas: bool) -> list:
    s = c.series.iloc[a:b]
    kind = c.kind
    if kind == "int":
        vals = s.tolist()
        if s.hasnans:
            return [f'<c r="{L}{r}" t="n"><v>{v:.16g}</v></c>' if v is not pd.NA else _empty(L, r) for r, v in zip(rows, vals)]
        return [f'<c r="{L}{r}" t="n"><v>{v:.16g}</v></c>' for r, v in zip(rows, vals)]
    if kind == "float":
        vals = s.to_numpy(dtype="float64", na_value=np.nan).tolist()
        return [f'<c r="{L}{r}" t="n"><v>{v:.16g}</v></c>' if v - v == 0 else _odd(v, L, r) for r, v in zip(rows, vals)]
    if kind == "bool":
        return [_empty(L, r) if v is pd.NA else f'<c r="{L}{r}" t="b"><v>{"1" if v else "0"}</v></c>' for r, v in zip(rows, s.tolist())]
    if kind in ("dt", "td"):
        return _times(c, s, L, rows)
    return _objects(s.tolist(), L, rows, text_formulas)


def _odd(v: float, L: str, r: str) -> str:
    """nan is a blank cell; infinity is the text pandas writes for it."""
    if v != v:
        return _empty(L, r)
    return xlsxfast._text("inf" if v > 0 else "-inf", f"{L}{r}")


def _objects(vals: list, L: str, rows: list, text_formulas: bool) -> list:
    kinds = set(map(type, vals))
    if kinds == {str}:
        present = set(vals)
        for v in present:
            _check_text(v, text_formulas)
        joined = "\x00".join(present)
        if "" not in present and not xlsxfast._EDGE_SPACE.search(joined) and not xlsxfast._SPECIAL.search(joined):
            return [f'<c r="{L}{r}" t="inlineStr"><is><t>{v}</t></is></c>' for r, v in zip(rows, vals)]
    if not kinds <= {str, int, float, bool, *_NA}:
        raise Fallback
    out = []
    for r, v in zip(rows, vals):
        t = type(v)
        ref = f"{L}{r}"
        if t is str:
            _check_text(v, text_formulas)
            out.append(xlsxfast._text(v, ref))
        elif t is bool:
            out.append(f'<c r="{ref}" t="b"><v>{"1" if v else "0"}</v></c>')
        elif t is int:
            out.append(f'<c r="{ref}" t="n"><v>{v:.16g}</v></c>')
        elif t is float:
            out.append(f'<c r="{ref}" t="n"><v>{v:.16g}</v></c>' if v - v == 0 else _odd(v, L, r))
        else:
            out.append(_empty(L, r))
    return out


def _times(c: _Col, s: pd.Series, L: str, rows: list) -> list:
    """Dates and times as Excel's day numbers, and durations as days, worked out the way openpyxl and pandas do it."""
    arr = s.to_numpy()
    unit = np.datetime_data(arr.dtype)[0]
    if unit != "ns" and unit not in _TO_US:
        raise Fallback
    gap = np.isnat(arr)
    if c.kind == "td" and unit == "ns":
        # Timedelta.total_seconds of whole nanoseconds is not days, seconds and microseconds added up the way it is for the
        # other units (it differs in the last digit now and then): ask it, the 1 in 100,000 that would differ is not left to chance
        nat = pd.NaT
        value = np.array([0.0 if v is nat else v.total_seconds() for v in s.tolist()]) / 86_400
        return _timed(c, value, gap, L, rows)
    raw = np.where(gap, 0, arr.view("i8"))
    if unit == "ns":
        us = raw // 1000  # a Timestamp's microsecond is the nanoseconds cut off, rounded down
    else:
        k = _TO_US[unit]
        if k > 1 and np.abs(raw).max(initial=0) > (1 << 62) // k:
            raise Fallback
        us = raw * k
    days, rest = np.divmod(us, _DAY_US)
    secs, micro = np.divmod(rest, 1_000_000)
    if c.kind == "dt":
        days = days + _EPOCH_DAYS
        days = np.where((days > 0) & (days <= 60), days - 1, days)  # Excel's day 60 does not exist (1900 is not a leap year)
        value = days + (secs + micro / 10 ** 6) / 86_400
    else:
        value = (days * 86_400 + secs + micro / 1_000_000) / 86_400
    return _timed(c, value, gap, L, rows)


def _timed(c: _Col, value, gap, L: str, rows: list) -> list:
    style = f' s="{c.style}"'
    return [_empty(L, r) if g else f'<c r="{L}{r}"{style} t="n"><v>{v:.16g}</v></c>' for r, v, g in zip(rows, value.tolist(), gap.tolist())]


# ---------------------------------------------------------------------------------------------------------------------------
# the zip around it: openpyxl's own, with the rows taken from here

def _book(wb, archive):
    from openpyxl.drawing.spreadsheet_drawing import SpreadsheetDrawing
    from openpyxl.worksheet._writer import WorksheetWriter
    from openpyxl.writer.excel import ExcelWriter

    class Rows(WorksheetWriter):
        def write_rows(self):
            xf = self.xf.send(True)
            with xf.element("sheetData"):
                for text in self.ws._bamboo_rows():
                    xf._file(text)
            self.xf.send(None)

    class Book(ExcelWriter):
        def write_worksheet(self, ws):
            if not hasattr(ws, "_bamboo_rows"):
                return super().write_worksheet(ws)
            ws._drawing = SpreadsheetDrawing()
            ws._drawing.charts = ws._charts
            ws._drawing.images = ws._images
            with self._archive.open(ws.path[1:], "w", force_zip64=True) as out:
                writer = Rows(ws, out)
                try:
                    writer.write()
                except BaseException:
                    with contextlib.suppress(Exception):
                        writer.close()  # its closing tags go into the entry that is still open, not into a closed file later
                    raise
            ws._rels = writer._rels
            self.manifest.append(ws)

    return Book(wb, archive)


# ---------------------------------------------------------------------------------------------------------------------------
# does it still agree with pandas?

def _agrees() -> bool:
    """Once per process: the same small frame written both ways must give the same parts of the file (the time stamp aside)."""
    global _ok
    if _ok is None:
        with _lock:
            if _ok is None:
                try:
                    _ok = _compare()
                except Exception:
                    _ok = False
    return _ok


def _compare() -> bool:
    import io
    df = pd.DataFrame({
        "i": [1, 2, 3], "f": [1.5, float("nan"), float("inf")], "s": ["a", " b", "c&d"], "b": [True, False, True],
        "d": pd.to_datetime(["2020-01-01", None, "2021-06-30 12:30:45.5"], format="ISO8601"), "t": pd.to_timedelta([1, 2, None], unit="h"),
        "m": pd.Series([1, "x", None], dtype=object)})
    df.index = pd.Index([5, 6, 7], name="k")
    ordinary, mine = io.BytesIO(), io.BytesIO()
    with xlsxfast.faster_cells():
        df.to_excel(ordinary)
    _write(df, mine, True, False)
    return _same_parts(ordinary.getvalue(), mine.getvalue())


def _same_parts(a: bytes, b: bytes) -> bool:
    import io
    za, zb = zipfile.ZipFile(io.BytesIO(a)), zipfile.ZipFile(io.BytesIO(b))
    if za.namelist() != zb.namelist():
        return False
    return all(za.read(n) == zb.read(n) for n in za.namelist() if n != "docProps/core.xml")
