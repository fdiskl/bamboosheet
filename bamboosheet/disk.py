"""Big files looked at from disk: a line index made by a background thread, and pages of rows read with a seek.

Nothing here holds more than a few blocks of the file. A page of rows is turned into cells by pandas itself (the same
reader arguments as the open step), so the cells look exactly like the ones of loaded rows.
"""

from __future__ import annotations

import csv
import io
import mmap
import os
import re
import threading
import time
from array import array
from bisect import bisect_right
from pathlib import Path

import numpy as np
import pandas as pd

from . import grid
from .codegen import OpError

csv.field_size_limit(1 << 30)

BLOCK = 4 << 20  # bytes read at a time by the index
TARGET = 1 << 20  # bytes between two notes of the index
MAX_STRIDE = 4096
MAX_PAGE = 500
HEAD = 64 << 20  # bytes the one-thread index reads before several threads take over
WIDE = 8000  # lines longer than this (bytes) are counted and cut by several threads at once
FAR = 2000  # a field further out than this is found among the separators of its line, not by cutting the line


def _encodable(c: str, enc: str) -> bool:
    try:
        c.encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _scan(block: bytes, pos: int, st: dict, quote: bool, nxt: int = 10) -> np.ndarray:
    """Global positions of the line ends in `block` (which starts at `pos`) that end a row with something in it: not in
    quotes, not an empty line. `st` carries what the end of the last block left: quote state, last line end, last byte.
    A quote mark counts only where the reader counts it: it opens a quoted field right after a separator or line end, and
    closes it right before one (a doubled one inside is not seen), so a stray `5" pipe` in an unquoted field is just text.
    `nxt` is the byte after the block (10 at the end of the file)."""
    a = np.frombuffer(block, np.uint8)
    nl = np.flatnonzero(a == 10)
    if quote and b'"' in block:
        st["seen"] = True
        q = np.flatnonzero(a == 34)
        edge = st["edge"]
        before = np.where(q > 0, a[np.maximum(q - 1, 0)], st["byte"])
        after = np.where(q < len(a) - 1, a[np.minimum(q + 1, len(a) - 1)], nxt)
        opens, closes = edge[before], edge[after]
        inside = st["q"]
        esc = st.get("esc", False)
        doubled = esc or (q.size > 1 and bool((q[1:] == q[:-1] + 1).any())) or (q.size > 0 and int(q[-1]) == len(a) - 1 and nxt == 34)
        if doubled:
            tog = np.zeros(q.size, bool)
            qs, os_, cs_ = q.tolist(), opens.tolist(), closes.tolist()
            i, nq, end = 0, len(qs), len(a) - 1
            while i < nq:
                if esc:
                    esc = False
                    i += 1
                elif not inside:
                    if os_[i]:
                        tog[i], inside = True, 1
                    i += 1
                elif i + 1 < nq and qs[i + 1] == qs[i] + 1:
                    i += 2  # doubled "" inside a quoted field is a literal quote, not a closing mark
                elif i == nq - 1 and qs[i] == end and nxt == 34:
                    esc = True
                    i += 1
                elif cs_[i]:
                    tog[i], inside = True, 0
                    i += 1
                else:
                    i += 1
            st["esc"] = esc
        else:
            use = opens | closes
            q, opens, closes = q[use], opens[use], closes[use]
            want = (np.arange(q.size) + inside) & 1  # 0: outside before this one, so it must open; 1: it must close
            if q.size and not np.where(want == 0, opens, closes).all():  # a mark that cannot open or close here is text
                tog = np.zeros(q.size, bool)
                for i, (o, c) in enumerate(zip(opens.tolist(), closes.tolist())):
                    if o if not inside else c:
                        tog[i], inside = True, 1 - inside
            else:
                tog = np.ones(q.size, bool)
                inside = (inside + q.size) & 1
        if nl.size:
            run = np.concatenate(([0], np.cumsum(tog)))
            nl = nl[((run[np.searchsorted(q, nl)] + st["q"]) & 1) == 0]
        st["q"] = inside
    elif nl.size and st["q"]:
        nl = nl[:0]
    nl = nl + pos
    last = st["byte"]
    st["byte"] = block[-1] if block else last
    if not nl.size:
        return nl
    prev = np.empty_like(nl)
    prev[0] = st["nl"]
    prev[1:] = nl[:-1]
    ln = nl - prev - 1
    blank = ln == 0
    one = np.flatnonzero(ln == 1)
    if one.size:  # a lone carriage return is an empty line too
        at = nl[one] - 1 - pos
        vals = np.where(at >= 0, a[np.clip(at, 0, None)], last)
        blank[one] = vals == 13
    st["nl"] = int(nl[-1])
    return nl[~blank]


def _state(start: int, sep: bytes | None = b",") -> dict:
    """Where a scan starts. `edge` tells which bytes stand beside a quote mark that opens or closes a field."""
    edge = np.zeros(256, bool)
    edge[[10, 13, *(sep or b" \t")]] = True
    return {"q": 0, "nl": start - 1, "byte": 10, "edge": edge}


_SAME_LOWER: dict | None = None


def _same_lower() -> dict:
    """For a letter in lower case, the single characters that become it in lower case (Kelvin sign for k, capital sharp s for
    the sharp s). Made once, on the first search for a text that is not ASCII."""
    global _SAME_LOWER
    if _SAME_LOWER is None:
        table: dict = {}
        for i in range(0x1F000):  # no letter with a capital form lies above this
            ch = chr(i)
            low = ch.lower()
            if low != ch:
                table.setdefault(low, set()).add(ch)  # (a few letters have a lower case of two characters: that is the key then)
        _SAME_LOWER = table
    return _SAME_LOWER


class TextDisk:
    """A delimited text file read from disk by rows."""

    kind = "text"

    def __init__(self, path: Path, plan: dict, columns: list, dtypes: list, autostart: bool = True, stride: int | None = None):
        self.path, self.size = path, path.stat().st_size
        self.mtime = path.stat().st_mtime_ns
        self.sep, self.enc, self.header = plan["sep"], plan["encoding"], plan["header"]
        if self.enc.lower().replace("_", "-").startswith(("utf-16", "utf-32")):
            raise OpError("This file is saved as UTF-16 text, so the rows after the loaded ones cannot be shown from disk. Load all rows, or save the file as UTF-8.")
        skip = plan["skip"]
        self.args, self.after = plan["args"], plan["after"]
        if isinstance(plan.get("rows"), list):
            raise OpError("A file with single lines left out cannot be shown from disk.")
        self.sepb = None if len(self.sep) > 1 else self.sep.encode(self.enc)
        self.quote = True
        names = list(plan["columns"])
        where = {c: i for i, c in enumerate(names)}
        self.columns = list(columns)
        self.at = [where.get(c, where.get(str(c), -1)) for c in self.columns]
        self.dtypes = {c: d for c, d in zip(self.columns, dtypes)}
        self.skip, self.n, self.done, self.error = skip, 0, False, None
        self.covered = 0  # the file up to this byte is in the line index (all of it when `done`)
        self.quoted = None  # whether the file has a quote mark at all: known when the index is complete
        self.data_start = None
        self.stride, self.offsets, self.avg = 1, array("q"), self._first_avg()
        self.fixed = stride
        self.stop = threading.Event()
        self._start_lock = threading.Lock()
        self.started = time.time()
        self.seconds = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="bamboosheet-index")
        self._began = bool(autostart)
        if autostart:
            self._thread.start()

    # -- the index

    def _first_avg(self) -> float:
        """Bytes per line, from the first megabytes (the index refines it): known before the index has run."""
        try:
            with open(self.path, "rb") as f:
                head = f.read(4 << 20)
        except OSError:
            return 1.0
        lines = head.count(b"\n")
        return float(len(head) / lines) if lines > 1 else float(max(len(head), 1))

    def _header_end(self, f) -> int:
        """Byte place where the rows start: after the lines above the table and the line of names."""
        buf, got, pos = b"", 0, 0
        lines_above = self.skip if isinstance(self.skip, int) else 0
        need = lines_above
        chunk = 4 << 20
        while True:
            f.seek(got)
            data = f.read(chunk)
            buf += data
            got += len(data)
            found, at = 0, 0
            while found < lines_above:
                i = buf.find(b"\n", at)
                if i < 0:
                    break
                at, found = i + 1, found + 1
            if found == lines_above:
                if not self.header:
                    return at
                st = _state(at, self.sepb)
                t = _scan(buf[at:], at, st, self.quote)
                if t.size:
                    return int(t[0]) + 1
            if not data:
                return len(buf)
            chunk = min(chunk * 2, 256 << 20)
        return need

    def start_at(self) -> int:
        """Byte place of the first row (found once)."""
        with self._start_lock:
            if self.data_start is None:
                with open(self.path, "rb") as f:
                    self.data_start = self._header_end(f)
        return self.data_start

    def _run(self):
        t0 = time.time()
        try:
            with open(self.path, "rb") as f:
                self.data_start = self.start_at()
                f.seek(self.data_start)
                st, n, last_t = _state(self.data_start, self.sepb), 0, self.data_start - 1
                pos, first, tried = self.data_start, True, False
                while not self.stop.is_set():
                    block = f.read(BLOCK + 1)  # one byte more: a quote mark at the end of the block needs to know what follows
                    nxt = 10
                    if len(block) > BLOCK:
                        nxt = block[BLOCK]
                        block = block[:BLOCK]
                        f.seek(-1, 1)
                    if not block:
                        break
                    if first:
                        lines = max(1, block.count(b"\n"))
                        self.avg = min(len(block) / lines, len(block))
                        self.stride = self.fixed or int(min(MAX_STRIDE, max(1, TARGET // max(self.avg, 1))))
                        self.offsets.append(self.data_start)
                        first = False
                    t = _scan(block, pos, st, self.quote, nxt)
                    m = int(t.size)
                    if m:
                        stride = self.stride
                        i0 = (-n) % stride
                        for i in range(i0, m, stride):
                            if n + i > 0:
                                self.offsets.append(int((t[i - 1] if i else last_t) + 1))
                        last_t = int(t[-1])
                        n += m
                        self.n = n
                        self.covered = last_t + 1
                    pos += len(block)
                    if len(block) < BLOCK:
                        break
                    if n > 0 and self.avg >= WIDE and not tried and not st["q"] and pos - self.data_start >= HEAD:
                        tried = True
                        if self._parallel(f, pos, last_t, n):
                            self.quoted = bool(st.get("seen"))
                            self.seconds = time.time() - t0
                            return
                if not self.stop.is_set():
                    tail = self._tail(f, last_t)
                    if tail:
                        if n % self.stride == 0 and n > 0:
                            self.offsets.append(last_t + 1)
                        n += 1
                    if first:
                        self.offsets.append(self.data_start)
                    self.quoted = bool(st.get("seen"))
                    self.n, self.done = n, True
                    self.covered = self.size
        except Exception as e:  # unreadable: the loaded rows stay usable
            self.error = str(e)
            self.done = True
        self.seconds = time.time() - t0

    def _parallel(self, f, begin: int, last_t: int, n: int) -> bool:
        """The rest of the line index of a file with long lines, made by several threads that each look at a part of the file. The
        head (rows 0..n-1, up to byte `begin`, last line end `last_t`) was made by the one-thread index. Only for a file without
        quote marks and without empty lines; else False, and the one-thread index goes on. True when the index is complete."""
        from concurrent.futures import ThreadPoolExecutor

        size = self.size
        if (size - begin) / max(self.avg, 1) > 20_000_000:
            return False
        parts = min(8, os.cpu_count() or 2)
        cuts = [begin + (size - begin) * i // parts for i in range(parts + 1)]

        def look(i):
            lo, hi = cuts[i], cuts[i + 1]
            found, at = [], lo
            with open(self.path, "rb") as g:
                while at < hi and not self.stop.is_set():
                    base = at - at % mmap.ALLOCATIONGRANULARITY  # a window at a time, searched in place (nothing is copied)
                    end = min(hi, base + (32 << 20))
                    with mmap.mmap(g.fileno(), end - base, access=mmap.ACCESS_READ, offset=base) as mm:
                        if mm.find(b'"', at - base, end - base) >= 0:
                            return None
                        while True:
                            e = mm.find(b"\n", at - base, end - base)
                            if e < 0:
                                break
                            found.append(base + e)
                            at = base + e + 1
                    at = end
            return np.array(found, np.int64)

        with ThreadPoolExecutor(parts) as pool:
            got = list(pool.map(look, range(parts)))
        if self.stop.is_set() or any(x is None for x in got):
            return False
        ends = np.concatenate(got)
        if ends.size and (np.diff(ends, prepend=last_t) - 1 < 2).any():
            return False
        last = int(ends[-1]) if ends.size else last_t
        tail = self._tail(f, last)
        starts = np.concatenate(([last_t + 1], ends[:-1] + 1)) if ends.size else np.zeros(0, np.int64)
        if tail:
            starts = np.append(starts, last + 1)
        first = (-n) % self.stride  # the rows whose number is a multiple of the stride are noted
        self.offsets.extend(starts[first::self.stride].tolist())
        self.n = n + int(starts.size)
        self.covered = size
        self.done = True
        return True

    def _tail(self, f, last_t: int) -> bool:
        f.seek(max(last_t + 1, 0))
        rest = f.read(1 << 20)
        return bool(rest.strip(b"\r\n")) if rest else False

    def close(self):
        self.stop.set()

    def changed(self) -> bool:
        try:
            st = self.path.stat()
        except OSError:
            return True
        return st.st_size != self.size or st.st_mtime_ns != self.mtime

    def rows_estimate(self) -> int:
        if self.done or not self.n:
            return self.n
        read = (self.offsets[-1] if self.offsets else self.data_start or 0) or 1
        return int(max(self.n, self.n * self.size / max(read, 1)))

    def wait(self, timeout: float | None = None) -> bool:
        self._thread.join(timeout)
        return self.done

    # -- reading rows

    def _lines(self, start: int, stop: int) -> list:
        """The raw bytes of rows start..stop-1, each without its line end."""
        k = start // self.stride
        base = k * self.stride
        skip, take = start - base, stop - start
        want = skip + take
        chunk = max(1 << 16, int(want * self.avg * 1.3) + 4096)
        with open(self.path, "rb") as f:
            f.seek(self.offsets[k])
            buf = b""
            while True:
                data = f.read(chunk)
                buf += data
                eof = len(data) < chunk
                t = _scan(buf, 0, _state(0, self.sepb), self.quote)
                if t.size >= want or eof:
                    break
                chunk *= 2
        ends = [int(x) for x in t[:want]]
        starts = [0] + [e + 1 for e in ends[:-1]]
        if eof and len(ends) < want:  # the last row has no line end
            tail_from = ends[-1] + 1 if ends else 0
            if buf[tail_from:].strip(b"\r\n"):
                ends.append(len(buf))
                starts.append(tail_from)
        return [buf[s:e].strip(b"\r\n") for s, e in zip(starts[skip:], ends[skip:])]

    def _row_fields(self, line: bytes, at: list) -> list:
        enc = self.enc
        if self.sepb is None:
            parts = line.split()
            return [parts[j].decode(enc, "replace") if 0 <= j < len(parts) else "" for j in at]
        if b'"' in line:
            r = next(csv.reader(io.StringIO(line.decode(enc, "replace")), delimiter=self.sep), [])
            return [r[j] if 0 <= j < len(r) else "" for j in at]
        if len(at) > 64 or len(self.sepb) != 1:
            parts = line.split(self.sepb)
            return [parts[j].decode(enc, "replace") if 0 <= j < len(parts) else "" for j in at]
        idx = np.flatnonzero(np.frombuffer(line, np.uint8) == self.sepb[0])
        out, cuts = [], len(idx)
        for j in at:
            if j < 0 or j > cuts:
                out.append("")
                continue
            s = int(idx[j - 1]) + 1 if j else 0
            e = int(idx[j]) if j < cuts else len(line)
            out.append(line[s:e].decode(enc, "replace"))
        return out

    def page(self, start: int, stop: int, c0: int, c1: int) -> pd.DataFrame:
        """Rows start..stop-1 and sheet columns c0..c1-1 as a frame of the same kinds as the loaded rows."""
        stop = min(stop, self.n)
        cols = self.columns[c0:c1]
        at = self.at[c0:c1]
        if start >= stop or not cols:
            return pd.DataFrame({c: [] for c in cols}, index=pd.RangeIndex(0))
        lines = self._lines(start, stop)
        out = io.StringIO()
        w = csv.writer(out, delimiter="\t" if self.sepb is None else self.sep, lineterminator="\n")
        for line in lines:
            w.writerow(self._row_fields(line, at))
        mini = "\t" if self.sepb is None else self.sep
        df = self._parse(out.getvalue(), mini, cols)
        df.index = pd.RangeIndex(start, start + len(df))
        return df

    def _parse(self, text: str, sep: str, cols: list) -> pd.DataFrame:
        from .loaders import _after_do

        a = self.args
        kw = {k: a[k] for k in ("decimal", "thousands", "na_values", "keep_default_na") if k in a}
        dtype = {c: d for c, d in (a.get("dtype") or {}).items() if c in cols}
        dates = [c for c in a.get("parse_dates") or [] if c in cols]
        fmt = a.get("date_format")
        if isinstance(fmt, dict):
            fmt = {c: f for c, f in fmt.items() if c in cols}
        extra = {"date_format": fmt} if fmt and dates else {}
        floats = {c: "float64" for c in cols if c not in dtype and c not in dates and str(self.dtypes.get(c)) == "float64"}
        floats.update({c: "str" for c in cols if c not in dtype and c not in dates and str(self.dtypes.get(c)) in ("object", "str", "string")})
        for forced in (floats, {}):
            try:
                df = pd.read_csv(io.StringIO(text), sep=sep, header=None, names=cols, dtype={**dtype, **forced} or None,
                                 parse_dates=dates or False, index_col=False, **extra, **kw)
                break
            except (ValueError, TypeError):
                if not forced:
                    raise
        return _after_do(df, [(c, k) for c, k in self.after if c in cols])

    def cells(self, start: int, stop: int, c0: int | None, c1: int | None) -> dict:
        """The same reply as `rows`, for rows that are not loaded."""
        n = len(self.columns)
        window = c0 is not None or c1 is not None
        c0, c1 = max(0, c0 or 0), min(n, n if c1 is None else c1)
        start = max(0, start)
        stop = min(stop, start + MAX_PAGE, self.n)
        df = self.page(start, stop, c0, max(c0, c1))
        part = grid.rows(df, 0, len(df))
        return {**({"c0": c0, "c1": max(c0, c1)} if window else {}), "start": start, "index": part["index"], "rows": part["rows"]}

    # -- the whole file, for a chart

    def ensure_started(self):
        """Start the line index (once)."""
        with self._start_lock:
            if not self._thread.is_alive() and not self.done and not self.stop.is_set() and not getattr(self, "_began", False):
                self._began = True
                self._thread.start()

    def _lines_of(self, data: bytes, eof: bool):
        """(lines of whole rows in `data`, what is left over). Without quote marks the line ends are found one by one, which
        is quicker than looking at every byte when the lines are long."""
        if self.quote and b'"' in data:
            t = _scan(data, 0, _state(0, self.sepb), True).tolist()
            lines = [data[b:e].strip(b"\r\n") for b, e in zip([0, *[x + 1 for x in t[:-1]]], t)]
            rest = data[t[-1] + 1:] if t else data
        else:
            lines, at, find = [], 0, data.find
            while (e := find(b"\n", at)) >= 0:
                if e > at + (data[e - 1:e] == b"\r"):
                    lines.append(data[at:e - 1] if data[e - 1:e] == b"\r" else data[at:e])
                at = e + 1
            rest = data[at:]
        if eof and rest.strip(b"\r\n"):
            lines.append(rest.strip(b"\r\n"))
            rest = b""
        return lines, rest

    def _cut(self, line: bytes, at: list, top: int) -> list:
        if self.sepb is None or b'"' in line:
            return self._row_fields(line, at)
        if top < FAR or len(line) < WIDE or len(self.sepb) != 1:  # the wanted fields are near the start: cut there
            cut = line.split(self.sepb, top + 1)
            return [cut[j].decode(self.enc, "replace") if 0 <= j < len(cut) else "" for j in at]
        ends = np.flatnonzero(np.frombuffer(line, np.uint8) == self.sepb[0])  # far out in a long line: only the separators are found
        out = []
        for j in at:
            if j < 0 or j > ends.size:
                out.append("")
                continue
            a = int(ends[j - 1]) + 1 if j else 0
            b = int(ends[j]) if j < ends.size else len(line)
            out.append(line[a:b].decode(self.enc, "replace"))
        return out

    def _cut_all(self, lines: list, at: list, top: int):
        """The wanted fields of every line, in order. Long lines are cut by several threads (numpy lets go of the interpreter)."""
        if len(lines) < 8 or len(lines[0]) < WIDE or top < FAR:
            return [self._cut(line, at, top) for line in lines]
        from concurrent.futures import ThreadPoolExecutor

        step = -(-len(lines) // 8)
        with ThreadPoolExecutor(min(8, os.cpu_count() or 2)) as pool:
            parts = pool.map(lambda i: [self._cut(x, at, top) for x in lines[i:i + step]], range(0, len(lines), step))
            return [f for part in parts for f in part]

    def read_columns(self, cols: list, stopped=None, limit: int = 1 << 31) -> pd.DataFrame:
        """All rows of some sheet columns. Wide lines are cut at their separators and only the wanted fields are kept, which is
        much faster than a reader that has to make a value of every field; the numbers are made by pandas, as for a page."""
        cols = list(cols)
        at = [self.at[c] for c in cols]
        names = [self.columns[c] for c in cols]
        mini = "\t" if self.sepb is None else self.sep
        parts, held, tail = [], 0, b""
        out = io.StringIO()
        w = csv.writer(out, delimiter=mini, lineterminator="\n")
        top = max(at, default=0)

        def flush():
            nonlocal out, w
            if out.tell():
                parts.append(self._parse(out.getvalue(), mini, names))
            out = io.StringIO()
            w = csv.writer(out, delimiter=mini, lineterminator="\n")

        with open(self.path, "rb") as f:
            f.seek(self.start_at())
            eof = False
            while not eof:
                if stopped and stopped():
                    raise InterruptedError
                block = f.read(64 << 20)
                eof = not block
                lines, tail = self._lines_of(tail + block, eof)
                before = out.tell()
                for fields in self._cut_all(lines, at, top):
                    w.writerow(fields)
                held += out.tell() - before
                if held > limit:
                    raise MemoryError
                if out.tell() > (8 << 20):
                    flush()
        flush()
        return pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0] if parts else pd.DataFrame({n: [] for n in names})

    def _float_columns(self) -> list:
        """Sheet columns that are plain float64 numbers (read with numpy, not through pandas, when whole rows are wanted)."""
        if getattr(self, "_floats", None) is None:
            a = self.args
            skip = {*(a.get("dtype") or {}), *(a.get("parse_dates") or []), *(c for c, _ in self.after)}
            plain = not any(k in a for k in ("decimal", "thousands", "na_values"))
            self._floats = [j for j, c in enumerate(self.columns) if plain and c not in skip and str(self.dtypes.get(c)) == "float64"]
        return self._floats

    def row_parts(self, r: int, stopped=None) -> tuple:
        """One row cut up: (its float columns as an array, the texts of the others)."""
        while r >= self.n and not self.done:  # the index has not got there yet
            if stopped and stopped():
                raise InterruptedError
            time.sleep(0.02)
        if r >= self.n:
            raise OpError(f"The file has no row {r + 1}.")
        line = self._lines(r, r + 1)[0]
        fl = self._float_columns()
        flset = set(fl)
        odd = [j for j in range(len(self.columns)) if j not in flset] if len(fl) != len(self.columns) else []
        if self.sepb is not None and b'"' not in line:
            parts = line.split(self.sepb)
            n_cut = len(parts)
            cut = np.array([*parts, b""], dtype="S")
            if self.at != list(range(n_cut)):
                fields = cut[[self.at[j] if 0 <= self.at[j] < n_cut else n_cut for j in range(len(self.columns))]]
            else:
                fields = cut[:n_cut]
            sub = fields[fl] if len(fl) else np.zeros(0, "S1")
            sub = np.where(sub == b"", b"nan", sub)
            try:
                nums = sub.astype(np.float64)
            except ValueError:
                nums = pd.to_numeric(pd.Series(sub.astype(str)), errors="coerce").to_numpy(np.float64)
            return nums, [fields[j].decode(self.enc, "replace") for j in odd]
        raw = self._row_fields(line, self.at)
        if len(fl):
            sub_s = [raw[j] if raw[j] != "" else "nan" for j in fl]
            try:
                nums = np.array(sub_s, dtype=np.float64)
            except ValueError:
                nums = pd.to_numeric(pd.Series(sub_s), errors="coerce").to_numpy(np.float64)
        else:
            nums = np.zeros(0, np.float64)
        return nums, [raw[j] for j in odd]

    def assemble(self, parts: list, index: list) -> pd.DataFrame:
        """The frame of rows made by row_parts (all columns, in their places, the kinds of the loaded rows)."""
        fl = self._float_columns()
        names = list(self.columns)
        frame = pd.DataFrame(np.vstack([p[0] for p in parts]) if len(fl) else np.zeros((len(parts), 0)), columns=[names[j] for j in fl])
        flset = set(fl)
        odd = [j for j in range(len(names)) if j not in flset] if len(fl) != len(names) else []
        if odd:
            out = io.StringIO()
            w = csv.writer(out, delimiter="\t", lineterminator="\n")
            for _, texts in parts:
                w.writerow(texts)
            others = self._parse(out.getvalue(), "\t", [names[j] for j in odd])
            for j in odd:  # in their places, from the left
                frame.insert(min(j, frame.shape[1]), names[j], others[names[j]].to_numpy() if len(others) == len(parts) else others[names[j]])
        frame.index = pd.Index(index)
        return frame

    def read_rows(self, rows: list, stopped=None) -> pd.DataFrame:
        """Some rows with all columns (the index holds the row numbers counted from 1, as the grid shows them)."""
        rows = list(rows)
        return self.assemble([self.row_parts(r, stopped) for r in rows], [r + 1 for r in rows])

    # -- looking through the file

    def _anchor(self, text: str):
        """What to look for in the bytes of the file to find a cell holding `text` (any capitals): (bytes, None) for a text of plain
        letters, compared in lower case, else (None, compiled pattern with the capitals of every letter). The bytes are only
        where a cell can be: the longest piece of the text without a quote mark or line end, since a quote mark is doubled in the
        file and a line end may be written differently. The cell itself is checked afterwards."""
        pieces = [p for p in re.split(r'["\r\n]', text) if p]
        piece = max(pieces, key=len) if pieces else ('"' if '"' in text else "")
        if not piece:
            return None, None
        if piece.isascii():
            return piece.lower().encode(self.enc), None
        alts, k, table = [], 0, _same_lower()
        while k < len(piece):
            c = piece[k]
            low = c.lower()
            forms = {c, low, c.upper(), c.title(), c.casefold()} | table.get(low, set())
            same = [re.escape(x.encode(self.enc)) for x in forms if len(x) == 1 and _encodable(x, self.enc)]
            two = {x for x in table.get(piece[k:k + 2].lower(), ()) if len(x) == 1 and _encodable(x, self.enc)} if k + 1 < len(piece) else set()
            if two:  # two characters that are one letter in lower case (I and the dot above, the capital I with a dot)
                nxt = [re.escape(y.encode(self.enc)) for y in {piece[k + 1], piece[k + 1].lower(), piece[k + 1].upper()} if _encodable(y, self.enc)]
                one = b"(?:" + (b"|".join(same) or b"(?!)") + b")(?:" + (b"|".join(nxt) or b"(?!)") + b")"
                alts.append(b"(?:" + one + b"|" + b"|".join(re.escape(x.encode(self.enc)) for x in two) + b")")
                k += 2
                continue
            alts.append(b"(?:" + (b"|".join(same) or b"(?!)") + b")")
            k += 1
        return None, re.compile(b"".join(alts))

    def hits(self, text: str, lo: int, hi: int, step: int = 1, stopped=None, block: int = 8 << 20):
        """Byte places between `lo` and `hi` where the text may be (see `_anchor`), in the order of the file (`step` 1) or against
        it (-1), read in blocks of 8 MB. May be places in a cell of another column, or across two cells: the caller checks the
        cell. Waits (so that `stopped` can end it) until the line index has passed what it reads."""
        raw, pattern = self._anchor(text)
        if raw is None and pattern is None:
            return
        m = len(raw) if raw is not None else 1
        with open(self.path, "rb") as f:
            at = lo if step > 0 else hi
            while (at < hi) if step > 0 else (at > lo):
                a, b = (at, min(hi, at + block)) if step > 0 else (max(lo, at - block), at)
                if stopped and stopped():
                    raise InterruptedError
                f.seek(a)
                data = f.read(b - a + (m - 1 if raw is not None else 4 * len(text)))  # a place that starts in this block may end after it (4 bytes a letter at most)
                if raw is not None:
                    low = data.lower()
                    found, k = [], low.find(raw)
                    while 0 <= k < b - a:
                        found.append(a + k)
                        k = low.find(raw, k + 1)
                else:
                    found = [a + x.start() for x in pattern.finditer(data) if x.start() < b - a]
                yield from (found if step > 0 else reversed(found))
                at = b if step > 0 else a

    def row_at(self, pos: int, memo: dict | None = None) -> int:
        """The number of the row that holds the byte at `pos` (counted as the index counts: quoted line breaks stay inside their row,
        empty lines are not rows). The index must have passed `pos`. `memo` (an empty dict the caller keeps) lets a series of
        places in the order of the file go on from the last one instead of from the note of the index."""
        if not self.offsets:
            return 0
        k = max(0, min(bisect_right(self.offsets, pos) - 1, len(self.offsets) - 1))
        if memo and memo["k"] == k and memo["at"] <= pos:
            a, rows, st = memo["at"], memo["rows"], dict(memo["st"])
        else:
            a, rows = self.offsets[k], 0
            st = _state(a, self.sepb)
        with open(self.path, "rb") as f:
            f.seek(a)
            while a < pos:
                want = min(BLOCK, pos - a)
                data = f.read(want + 1)
                block, nxt = data[:want], (data[want] if len(data) > want else 10)
                if not block:
                    break
                rows += int(_scan(block, a, st, self.quote, nxt).size)
                a += len(block)
                f.seek(a)
        if memo is not None:
            memo.update(k=k, at=a, rows=rows, st=dict(st))
        return k * self.stride + rows

    def row_pos(self, row: int) -> int:
        """The byte place where `row` starts (read from the note of the index before it)."""
        k = max(0, min(row // self.stride, len(self.offsets) - 1))
        a, skip = self.offsets[k], row - k * self.stride
        if skip <= 0:
            return a
        st, rows, chunk = _state(a, self.sepb), 0, max(1 << 16, int(skip * self.avg * 1.3))
        with open(self.path, "rb") as f:
            f.seek(a)
            at = a
            while True:
                raw = f.read(chunk + 1)
                nxt = 10
                if len(raw) > chunk:
                    nxt = raw[chunk]
                    block = raw[:chunk]
                    f.seek(-1, 1)
                else:
                    block = raw
                ends = _scan(block, at, st, self.quote, nxt)
                if rows + ends.size >= skip:
                    return int(ends[skip - rows - 1]) + 1
                rows += int(ends.size)
                at += len(block)
                if len(block) < chunk:
                    return self.size
    def scan_lines(self, first: int = 0, stopped=None, step: int = 2000):
        """Yield (row number, lines of the next `step` rows) from `first` to the end of what the index knows. For find and filters."""
        row = first
        while row < self.n and not (stopped and stopped()):
            end = min(self.n, row + step)
            yield row, self._lines(row, end)
            row = end


class TableDisk:
    """A parquet or feather file read by row groups."""

    def __init__(self, path: Path, columns: list):
        import pyarrow.parquet as pq

        self.path, self.size, self.mtime = path, path.stat().st_size, path.stat().st_mtime_ns
        self.columns, self.kind = list(columns), "table"
        self.feather = path.suffix.lower() == ".feather"
        if self.feather:
            import pyarrow.feather as feather

            self.table = feather.read_table(path, memory_map=True)
            self.bounds = [0, self.table.num_rows]
        else:
            self.file = pq.ParquetFile(path)
            rows = [self.file.metadata.row_group(i).num_rows for i in range(self.file.num_row_groups)]
            self.bounds = [0, *np.cumsum(rows).tolist()]
        self.n, self.done, self.error, self.seconds = self.bounds[-1], True, None, 0.0
        self.lock, self.last = threading.Lock(), None

    def close(self):
        with self.lock:
            self.last = None
            if hasattr(self, "file") and self.file is not None:
                if hasattr(self.file, "close"):
                    self.file.close()
                self.file = None
            if hasattr(self, "table"):
                self.table = None

    def changed(self) -> bool:
        try:
            st = self.path.stat()
        except OSError:
            return True
        return st.st_size != self.size or st.st_mtime_ns != self.mtime

    def rows_estimate(self) -> int:
        return self.n

    def ensure_started(self):
        pass

    def wait(self, timeout=None) -> bool:
        return True

    def page(self, start: int, stop: int, c0: int, c1: int) -> pd.DataFrame:
        cols = [str(c) for c in self.columns[c0:c1]]
        stop = min(stop, self.n)
        if start >= stop or not cols:
            return pd.DataFrame({c: [] for c in cols})
        if self.feather:
            df = self.table.slice(start, stop - start).select(cols).to_pandas()
            df.index = pd.RangeIndex(start, stop)
            return df
        parts = []
        for g in range(len(self.bounds) - 1):
            lo, hi = self.bounds[g], self.bounds[g + 1]
            if hi <= start or lo >= stop:
                continue
            with self.lock:
                if self.last and self.last[0] == (g, tuple(cols)):
                    df = self.last[1]
                else:
                    df = self.file.read_row_group(g, columns=cols).to_pandas()
                    self.last = ((g, tuple(cols)), df)
            parts.append(df.iloc[max(start, lo) - lo:min(stop, hi) - lo])
        df = pd.concat(parts) if len(parts) > 1 else parts[0]
        df = df.copy(deep=False)
        df.index = pd.RangeIndex(start, stop)
        return df

    def cells(self, start: int, stop: int, c0: int | None, c1: int | None) -> dict:
        n = len(self.columns)
        window = c0 is not None or c1 is not None
        c0, c1 = max(0, c0 or 0), min(n, n if c1 is None else c1)
        start = max(0, start)
        stop = min(stop, start + MAX_PAGE, self.n)
        df = self.page(start, stop, c0, max(c0, c1))
        part = grid.rows(df, 0, len(df))
        return {**({"c0": c0, "c1": max(c0, c1)} if window else {}), "start": start, "index": part["index"], "rows": part["rows"]}


def _table_columns(self, cols: list, stopped=None, limit: int = 0) -> pd.DataFrame:
    names = [str(self.columns[c]) for c in cols]
    if self.feather:
        return self.table.select(names).to_pandas().reset_index(drop=True)
    with self.lock:
        return self.file.read(columns=names).to_pandas().reset_index(drop=True)


TableDisk.read_columns = _table_columns


def rate(wide: bool) -> float:
    """Bytes of text pandas turns into a frame per second (a guess, wide files are slower)."""
    return (25 if wide else 80) * (1 << 20)
