"""Rows of a worksheet written as ready-made XML text instead of one openpyxl cell at a time.

openpyxl without lxml turns every cell into an element and serialises it, about ten microseconds each: a 200,000 x 20 sheet
takes twenty seconds. Here a whole column of a slice of rows is turned into text with one comprehension, the rows are joined,
and openpyxl's own writer only copies them into the file. The file is the same one openpyxl would write (the tests compare the
XML byte by byte); what is not simple (dates as Python objects, formulas, hyperlinks, strings that look like errors, ...) is
left to openpyxl, row by row. Everything stays optional: `attach` says no when the installed openpyxl or et_xmlfile is not the
kind that can take text (lxml is installed: openpyxl is fast enough then), and the caller writes the old way.
"""

from __future__ import annotations

import contextlib
import datetime
import io
import re
import threading

enabled = True  # the tests switch it off to get the old file to compare with
_ERRORS = frozenset(("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A"))
_SPECIAL = re.compile("[&<>]")
_EDGE_SPACE = re.compile(r"(?:^|\x00)\s|\s(?:\x00|$)")
_PRESERVE = ' xml:space="preserve"'
_ok: bool | None = None
_plain = None  # openpyxl's own write_cell, while ours is in its place
_users = 0  # how many saves use ours now
_lock = threading.Lock()  # a save and an export may start together
_here = threading.local()


class Raw(list):
    """Rows as text, `[xml of complete rows, how many]`. Appended to a write-only worksheet that `attach` has prepared."""


def _escape(v: str) -> str:
    return v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") if _SPECIAL.search(v) else v


def attach(ws) -> bool:
    """Make a write-only worksheet take `Raw` rows (after its first, ordinary row was appended). False: not possible here."""
    if not enabled or not _works():
        return False
    _prepare(ws)
    return True


def _prepare(ws):
    plain, to_row, next_row = ws._writer.write_row, ws._values_to_row, [2]  # the head, row 1, was written the ordinary way

    def write_row(xf, row, row_idx):
        if type(row) is Raw:
            xf._file(row[0])  # complete rows, `row[1]` of them
            next_row[0] += row[1]
        else:
            plain(xf, row, next_row[0])
            next_row[0] += 1

    ws._writer.write_row = write_row  # this worksheet only
    ws._values_to_row = lambda values, i: values if type(values) is Raw else to_row(values, next_row[0])  # the number of its cells' row


def _works() -> bool:
    """Once per process: does a worksheet of this openpyxl take a row of text, and read back as it should?"""
    global _ok
    if _ok is None:
        with _lock:
            if _ok is None:
                try:
                    _ok = _probe()
                except Exception:
                    _ok = False
    return _ok


def _probe() -> bool:
    import openpyxl
    from openpyxl import Workbook
    if openpyxl.LXML:
        return False
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("t")
    ws.append(["head"])
    _prepare(ws)
    ws.append(Raw(['<row r="2"><c r="A2" t="inlineStr"><is><t>caf\u00e9 &amp; \u4e2d</t></is></c><c r="B2" t="n"><v>1.5</v></c></row>', 1]))
    ws.append(["plain"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    got = openpyxl.load_workbook(buf)["t"]
    return [[c.value for c in r] for r in got.iter_rows()] == [["head", None], ["café & 中", 1.5], ["plain", None]]


@contextlib.contextmanager
def faster_cells():
    """While this is open, cells that openpyxl writes (also those pandas' to_excel makes) are turned into text here when they are
    plain: a number, a text, a truth value, a date. The others (formulas, links, rich text, errors, ...) go the old way. The file is
    the same to the byte. openpyxl is put back as it was afterwards: it also belongs to the notebook the app may run in."""
    global _plain, _users
    if not enabled or not _works():
        yield False
        return
    import openpyxl.worksheet._writer as module
    with _lock:
        _users += 1
        if _users == 1:
            _plain = module.write_cell
            module.write_cell = _quick(_plain)
    _here.on = getattr(_here, "on", 0) + 1
    try:
        yield True
    finally:
        _here.on -= 1
        with _lock:
            _users -= 1
            if not _users:
                module.write_cell, _plain = _plain, None


def _quick(plain):
    from openpyxl.utils.datetime import to_excel

    def write_cell(xf, worksheet, cell, styled=None):
        if not getattr(_here, "on", 0):
            return plain(xf, worksheet, cell, styled)
        kind, v = cell.data_type, cell._value
        if cell.hyperlink is None:
            t = type(v)
            if kind == "n" and (t is float or t is int) and v - v == 0:
                s = f' s="{cell.style_id}"' if styled else ""
                return xf._file(f'<c r="{cell.coordinate}"{s} t="n"><v>{v:.16g}</v></c>')
            if kind == "s" and t is str and v:
                s = f' s="{cell.style_id}"' if styled else ""
                keep = _PRESERVE if (stripped := v.strip()) and stripped != v else ""
                return xf._file(f'<c r="{cell.coordinate}"{s} t="inlineStr"><is><t{keep}>{_escape(v)}</t></is></c>')
            if kind == "b" and t is bool:
                s = f' s="{cell.style_id}"' if styled else ""
                return xf._file(f'<c r="{cell.coordinate}"{s} t="b"><v>{"1" if v else "0"}</v></c>')
            if kind == "d" and isinstance(v, datetime.datetime) and v.tzinfo is None and not worksheet.parent.iso_dates:
                day = to_excel(v, worksheet.parent.epoch)  # as openpyxl does: the number of days
                if day is not None and day - day == 0:
                    s = f' s="{cell.style_id}"' if styled else ""
                    return xf._file(f'<c r="{cell.coordinate}"{s} t="n"><v>{day:.16g}</v></c>')
        plain(xf, worksheet, cell, styled)

    return write_cell


def column(vals: list, letter: str, rows: list, style: int | None, quoted: set, quote_style: int | None) -> list | None:
    """The cells of one column for the given rows as text ('' where there is no cell), or None when something in it is not
    simple. `rows`: the row numbers as text. `style`: the style id of the numbers of this column. `quoted`: positions of texts
    that get the quote prefix, whose style is `quote_style`."""
    kinds = set(map(type, vals))
    kinds.discard(type(None))
    s = f' s="{style}"' if style is not None else ""
    if not kinds:
        return [""] * len(vals)
    if kinds <= {float, int}:
        if float in kinds and any(type(v) is float and v - v != 0 for v in vals):
            return None
        out = [f'<c r="{letter}{r}"{s} t="n"><v>{v:.16g}</v></c>' if v is not None else "" for r, v in zip(rows, vals)]
    elif kinds == {bool}:
        out = [f'<c r="{letter}{r}"{s} t="b"><v>{"1" if v else "0"}</v></c>' if v is not None else "" for r, v in zip(rows, vals)]
    elif kinds == {str}:
        out = _texts(vals, letter, rows)
    else:
        out = _mixed(vals, letter, rows, s)
    if out is not None and quoted:
        q = f' s="{quote_style}"' if quote_style is not None else ""
        for i in quoted:
            out[i] = _text(vals[i], f"{letter}{rows[i]}", q)
    return out


def _text(v: str, ref: str, s: str = "") -> str:
    if v == "":
        return f'<c r="{ref}"{s} t="inlineStr" />'
    keep = _PRESERVE if (stripped := v.strip()) and stripped != v else ""
    return f'<c r="{ref}"{s} t="inlineStr"><is><t{keep}>{_escape(v)}</t></is></c>'


def _texts(vals: list, letter: str, rows: list) -> list | None:
    present = {v for v in vals if v is not None}
    if not present.isdisjoint(_ERRORS) or "" in present:
        return None
    joined = "\x00".join(present)
    if _EDGE_SPACE.search(joined) or _SPECIAL.search(joined):
        return [_text(v, f"{letter}{r}") if v is not None else "" for r, v in zip(rows, vals)]
    return [f'<c r="{letter}{r}" t="inlineStr"><is><t>{v}</t></is></c>' if v is not None else "" for r, v in zip(rows, vals)]


def _mixed(vals: list, letter: str, rows: list, s: str) -> list | None:
    out = []
    for r, v in zip(rows, vals):
        t = type(v)
        if v is None:
            out.append("")
        elif t is str:
            if v in _ERRORS:
                return None
            out.append(_text(v, f"{letter}{r}"))
        elif t is float or t is int:
            if t is float and v - v != 0:  # nan or infinity: openpyxl writes nothing for them
                return None
            out.append(f'<c r="{letter}{r}"{s} t="n"><v>{v:.16g}</v></c>')
        elif t is bool:
            out.append(f'<c r="{letter}{r}"{s} t="b"><v>{"1" if v else "0"}</v></c>')
        else:
            return None
    return out


def rows(cells: list, first: int) -> Raw:
    """The rows of text from the columns' cells (what `column` gave), the first one being row number `first`."""
    return Raw(("".join(f'<row r="{i}">{"".join(t)}</row>' for i, t in enumerate(zip(*cells), first)), len(cells[0])))
