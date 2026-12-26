"""Big .xlsx sheets: telling that one is big without reading it, how many rows to load first, and how many rows it really has.

An Excel file is a zip of XML text. Reading a sheet takes about a second for every 13 MB of its XML (a cell is about 36 bytes: 50,000 rows
of 20 columns take 2.7 s, a million rows of ten columns more than a minute), and pandas reads all of it. Without opening the sheet:

* `facts` finds each sheet's XML in the zip, its uncompressed size (the zip's own table) and the size the sheet says it has (the
  `<dimension>` tag, which can be missing or wrong: Excel keeps empty formatted rows long after the data was deleted).
* `is_big` says a sheet is big when reading it would make a person wait about five seconds: XML of 64 MB or more, or a dimension
  of two million cells or more.
* `first_rows` is how many rows to read first: about 400,000 cells, a second or so.
* `last_row` finds the last row that holds a value by running through the XML as bytes (no parsing: 150 MB in about a second),
  in the background, once for each file. Only that count may be shown as the size of the sheet; the dimension is not believed.
"""

from __future__ import annotations

import contextlib
import posixpath
import re
import threading
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

BIG_BYTES = 64 << 20  # XML of a sheet from this on: about five seconds to read
BIG_CELLS = 2_000_000  # cells a sheet says it has, from this on
FIRST_CELLS = 400_000  # cells read first: about a second
RATE = 13e6  # bytes of sheet XML read by pandas in a second
_DIM = re.compile(rb'<dimension\s+ref="([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?"')
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
_ROW = re.compile(rb'\sr="(\d+)"')


class Sheet:
    """What the file says of one sheet, without reading it: `size` (bytes of XML), `rows` and `cols` of the dimension tag (None when
    the tag is missing), `strings` (bytes of the shared strings of the whole file)."""

    def __init__(self, name: str, part: str, size: int, rows: int | None, cols: int | None, strings: int):
        self.name, self.part, self.size, self.rows, self.cols, self.strings = name, part, size, rows, cols, strings

    @property
    def big(self) -> bool:
        return self.size >= BIG_BYTES or (self.rows is not None and self.cols is not None and self.rows * self.cols >= BIG_CELLS)

    def first_rows(self) -> int:
        return int(min(100_000, max(50, FIRST_CELLS // max(1, self.cols or 20))))

    def seconds(self) -> float:
        """About how long reading the whole sheet takes."""
        return (self.size + self.strings) / RATE


def _column_number(letters: bytes) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ch - 64
    return n


def facts(path) -> dict[str, Sheet] | None:
    """{sheet name: Sheet} of an .xlsx file, or None when it cannot be told (not a zip, an unusual layout): then it is read as before."""
    try:
        with zipfile.ZipFile(path) as z:
            book = ET.fromstring(z.read("xl/workbook.xml"))
            rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("p:Relationship", _NS)}
            strings = next((i.file_size for i in z.infolist() if i.filename.lower() == "xl/sharedstrings.xml"), 0)
            names = set(z.namelist())
            out = {}
            for s in book.findall("m:sheets/m:sheet", _NS):
                target = rels.get(s.get(f"{{{_NS['r']}}}id"))
                if not target:
                    continue
                target = target.replace("\\", "/")
                part = posixpath.normpath(target.lstrip("/") if target.startswith("/") else "xl/" + target).lstrip("/")
                if part not in names:
                    continue
                with z.open(part) as f:
                    head = f.read(8192)
                m = _DIM.search(head)
                rows = cols = None
                if m:
                    last = (m.group(3), m.group(4)) if m.group(3) else (m.group(1), m.group(2))
                    rows, cols = int(last[1]) - int(m.group(2)) + 1, _column_number(last[0]) - _column_number(m.group(1)) + 1
                out[s.get("name")] = Sheet(s.get("name"), part, z.getinfo(part).file_size, rows, cols, strings)
            return out or None
    except Exception:
        return None


def of_file(path) -> Sheet | None:
    """The biggest sheet of a file that is big, else None."""
    found = facts(path)
    big = [s for s in (found or {}).values() if s.big]
    return max(big, key=lambda s: s.size) if big else None


# ---------------------------------------------------------------------------------------------------------------------------
# the last row with a value

_counts: dict = {}  # (path, size, mtime, part) -> {"row": last row | None, "done": bool}
_lock = threading.Lock()


def _key(path, part):
    st = Path(path).stat()
    return (str(path), st.st_size, st.st_mtime_ns, part)


def last_row(path, part: str, start: bool = True) -> dict:
    """{'row': number of the last row that holds a value (None while it is not known), 'done': bool}. The count runs in the
    background and is asked again later; `start=False` only looks at what is known."""
    key = _key(path, part)
    with _lock:
        have = _counts.get(key)
        if have is None:
            if not start:
                return {"row": None, "done": False}
            have = _counts[key] = {"row": None, "done": False}
            threading.Thread(target=_run, args=(path, part, have), daemon=True, name="bamboosheet-xlsx-rows").start()
            while len(_counts) > 16:
                _counts.pop(next(iter(_counts)))
        return dict(have)


def _run(path, part, have):
    try:
        have["row"] = scan(path, part)
    except Exception:
        have["row"] = None
    have["done"] = True


def _last_value(data: bytes, start: int) -> int:
    """Rightmost non-empty `<v>...</v>` or `<is>` at or after `start`."""
    hit_is = data.rfind(b"<is>", start)
    hi = len(data)
    while hi > start:
        p = data.rfind(b"<v>", start, hi)
        if p < 0 or p < hit_is:
            return hit_is
        if data[p : p + 7] != b"<v></v>":
            return p
        hi = p
    return hit_is


def scan(path, part: str) -> int | None:
    """The number of the last row of the sheet that holds a value, found in the bytes of its XML."""
    CARRY = 512
    last, carry_cur, carry = None, None, b""
    with zipfile.ZipFile(path) as z, z.open(part) as f:
        while block := f.read(8 << 20):
            data = carry + block
            scan_from = max(0, len(carry) - 4)  # only new value tags in `block` or spanning the boundary
            hit = _last_value(data, scan_from)
            if hit >= 0:
                at = data.rfind(b"<row ", 0, hit)
                row = _row_at(data, at) if at >= 0 else carry_cur
                if row is not None:
                    last = row
            cut = max(0, len(data) - CARRY)
            at = data.rfind(b"<row ", 0, cut)
            if at >= 0 and (seen := _row_at(data, at)) is not None:
                carry_cur = seen
            carry = data[cut:]
    return last


def _row_at(data: bytes, at: int) -> int | None:
    end = data.find(b">", at)
    m = _ROW.search(data, at, end if end > 0 else at + 200)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------------------------------------------------------------------
# shared strings read as far as they are needed

class LazyStrings:
    """The shared strings of a workbook, read from the XML only as far as a cell asks for one (a sheet's first rows use the first
    strings), the same texts the whole list has. Only what a sheet reader needs of a list: indexing, length, iteration."""

    def __init__(self, source):
        from openpyxl.cell.text import Text
        from openpyxl.xml.constants import SHEET_MAIN_NS
        from openpyxl.xml.functions import iterparse
        self._items, self._source = [], source
        tag = "{%s}si" % SHEET_MAIN_NS

        def read():
            try:
                for _, node in iterparse(source):
                    if node.tag == tag:
                        text = Text.from_tree(node).content.replace("x005F_", "")  # as openpyxl's read_string_table does
                        node.clear()
                        yield text
            finally:
                source.close()

        self._more = read()

    def close(self):
        try:
            self._more.close()
        except Exception:
            pass
        try:
            self._source.close()
        except Exception:
            pass

    def __del__(self):
        self.close()

    def _upto(self, i: int):
        while len(self._items) <= i:
            try:
                self._items.append(next(self._more))
            except StopIteration:
                raise IndexError(i) from None

    def __getitem__(self, i):
        if not isinstance(i, int) or i < 0:
            self._all()
            return self._items[i]
        self._upto(i)
        return self._items[i]

    def _all(self):
        self._items.extend(self._more)
        self._more = iter(())

    def __len__(self):
        self._all()
        return len(self._items)

    def __iter__(self):
        self._all()
        return iter(self._items)


_here = threading.local()
_users = 0
_plain = None


def _reader():
    from openpyxl.reader.excel import ExcelReader
    return ExcelReader


@contextlib.contextmanager
def lazy_strings():
    """While this is open, the Excel files this thread reads with openpyxl (pandas' read_excel) read their shared strings only as far as
    the cells need them: the same cells, much sooner when the first rows of a big sheet are wanted. Other threads read as always, and
    openpyxl is put back as it was when the last user leaves."""
    global _users, _plain
    try:
        cls = _reader()
        with _lock:
            _users += 1
            if _users == 1:
                _plain = cls.read_strings
                cls.read_strings = _gated(_plain)
    except Exception:
        yield False
        return
    _here.on = getattr(_here, "on", 0) + 1
    opened = []
    stack = getattr(_here, "opened", None)
    if stack is None:
        _here.opened = stack = []
    stack.append(opened)
    try:
        yield True
    finally:
        stack.pop()
        for ls in opened:
            ls.close()
        _here.on -= 1
        with _lock:
            _users -= 1
            if not _users:
                cls.read_strings, _plain = _plain, None


def _gated(plain):
    def read_strings(self):
        if not getattr(_here, "on", 0) or self.rich_text:
            return plain(self)
        from openpyxl.reader.excel import SHARED_STRINGS
        ct = self.package.find(SHARED_STRINGS)
        if ct is not None:
            ls = LazyStrings(self.archive.open(ct.PartName[1:]))
            self.shared_strings = ls
            stack = getattr(_here, "opened", None)
            if stack:
                stack[-1].append(ls)

    return read_strings
