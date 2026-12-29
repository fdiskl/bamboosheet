"""The engine. A document is steps + charts + saves; running its steps gives a namespace whose DataFrames are the sheets."""

from __future__ import annotations

import ast
import base64
import contextlib
import copy
import datetime
import functools
import ctypes
import hashlib
import importlib
import importlib.metadata
import io
import json
import math
import os
import pickle
import re
import sys
import shutil
import tempfile
import threading
import tokenize
import time
import traceback
import types
import warnings
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

import matplotlib

if "matplotlib.pyplot" not in sys.modules:  # never start a GUI toolkit; inside Jupyter the backend is swapped per run instead
    matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from . import complete as completion
from . import columns as columns_view, disk, editor, grid, live, loaders, memory, reuse, same, xlsxbig
from .codegen import Generated, OpError, lit

if int(pd.__version__.split(".")[0]) < 3:  # snapshots rely on copy-on-write
    pd.options.mode.copy_on_write = True

OUTPUT_LIMIT = 20_000
KEEP_SNAPSHOTS = 32
XLSX_ROWS, XLSX_COLS = 1_048_576, 16_384
OPEN_SHARE = 0.6  # opening a file may take this much of the free memory
KEEP_DOCS = 1000
_FILE = "<cell>"
_MODULE = "bamboosheet_sheet"  # __name__ of the namespace; marks functions that must follow a cloned namespace
DERIVING = {"group", "pivot", "unpivot", "join", "describe", "value_counts", "correlation", "filter", "compare", "column_summary", "relation"}
_IMPORTS = {"np": "import numpy as np", "pd": "import pandas as pd", "plt": "import matplotlib.pyplot as plt"}


def state_dir() -> Path:
    """Where the last session is kept: $XDG_STATE_HOME/bamboosheet, else ~/.local/state/bamboosheet. The app was called
    pandasexcel before: what it kept there is copied once."""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    new, old = base / "bamboosheet", base / "pandasexcel"
    if old.is_dir() and not new.exists():
        with contextlib.suppress(OSError):  # the old folder stays as it is
            shutil.copytree(old, new)
    return new


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _safe_name(name: str) -> str:
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "", str(name).replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    stem, ext = os.path.splitext(name)
    stem = stem[:100].strip(" .") or "upload"
    first, dot, rest = stem.partition(".")
    if first.upper() in _RESERVED:  # Windows cannot make a file with these names, with or without an extension
        stem = first + "_" + dot + rest
    return stem + ext.lower()[:12]


DRIVES = "::drives"  # the path `ls` uses for the list of drives (Windows)


def _drives() -> list[str] | None:
    """Drive roots such as 'C:\\' on Windows, None elsewhere."""
    if os.name != "nt":
        return None
    try:
        return list(os.listdrives())
    except AttributeError:  # Python before 3.12
        return [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]


def _excel_reads(code: str) -> dict:
    """{sheet variable: {"sheet": name of the sheet in the file or None, "kw": the literal arguments}} of the `x = pd.read_excel(...)` lines."""
    out = {}
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return out
    for node in tree.body:
        call = node.value if isinstance(node, ast.Assign) else None
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "read_excel"
                and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)):
            kw = {}
            for k in call.keywords:
                if k.arg:
                    try:
                        kw[k.arg] = ast.literal_eval(k.value)
                    except Exception:
                        kw[k.arg] = None  # such as skiprows=[*range(3)]
            out[node.targets[0].id] = {"sheet": kw.get("sheet_name"), "kw": kw}
    return out


def _only_part(part: dict | None) -> str | None:
    """The sentence after a save of a sheet that holds a part of its file."""
    if not part:
        return None
    words = Session._part_words(part)
    return f"The saved file holds {words}, not the whole file."


class Exists(OpError):
    """The target file exists and `overwrite` was not given."""


class Large(OpError):
    """The file would not fit comfortably in memory. `extra` goes to the client with the message."""

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.extra = extra


class Unusual(Large):
    """The file is not a plain table (notes above it, no header...): the client shows the import window instead of opening it."""


class Stopped(OpError):
    """The user stopped running code."""


class _StepFailed(OpError):
    """A step failed while the steps were replayed: where, and what Python said."""

    def __init__(self, j: int, label: str, detail: str):
        super().__init__(f"Step {j + 1} ({label}): {detail}")
        self.j, self.label, self.detail = j, label, detail


class _NoInput:
    """stdin of user code: there is nobody to type, so input() would wait for ever."""

    def readline(self, *_):
        raise EOFError("input() cannot ask anything here, there is no keyboard to type on. Put the value in the code.")

    read = readline


class _Stop(BaseException):
    """Raised inside the thread that runs user code when stop() is called. Not an Exception: user `except Exception` cannot eat it."""


class _Guard:
    """Lets another thread interrupt user code, without any lock the running request holds.

    The interrupt is armed only while user code runs. Disarming happens under the same mutex as stop(), and clears a
    pending interrupt that was never delivered, so a late stop() can never hit whatever the thread does next.
    """

    def __init__(self):
        self.mutex = threading.Lock()
        self.tid = None

    def run(self, fn):
        tid, hit, result = threading.get_ident(), False, None
        try:
            with self.mutex:
                self.tid = tid
            result = fn()
        except _Stop:
            hit = True
        finally:
            while True:
                try:
                    with self.mutex:
                        self.tid = None
                        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), None)
                    break
                except _Stop:  # delivered while waiting for the mutex
                    hit = True
        if hit:
            raise Stopped("Stopped.")
        return result

    def stop(self) -> bool:
        with self.mutex:
            if self.tid is None:
                return False
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(self.tid), ctypes.py_object(_Stop))
            return True


@dataclass(frozen=True)
class Info:
    """What an op step was made from. Kept in memory only, never written to scripts."""

    op: str
    sheet: str | None
    params: dict | None  # None once edits were folded in: the settings no longer describe the code
    made: str | None = None  # the sheet the op selected afterwards
    fcol: str | None = None  # filter: label of the one column all conditions test
    paths: tuple = ()  # (relative, absolute) data paths written in the code
    moved: tuple = ()  # tidy_names: ((old label, new label)...) of the columns it renamed, so views and filters follow


@dataclass(frozen=True)
class Step:
    id: int
    label: str
    code: str
    merge: str | None = None
    output: str = ""
    n: int = 1  # edits folded into this step
    calc: tuple = ()  # ((sheet, label), line, {(sheet, label)} read) of the formula recalculations at the end of the code
    info: Info | None = None
    off: bool = False  # switched off: skipped everywhere, kept in the script as a commented block


@dataclass(frozen=True)
class Chart:
    id: int
    label: str
    code: str
    params: dict | None = None  # what the chart dialog built it from; None once the code was edited by hand
    log_hint: tuple | None = None  # axes that would read better on a log scale (from charts.build)
    drawn: str | None = None  # one plain sentence on what the chart really shows (from charts.build), None for a chart of hand-written code
    sample: dict | None = None  # {"shown", "of", "offer"} when a scatter chart draws a sample of the rows (from charts.build)


@dataclass(frozen=True)
class Save:
    label: str
    code: str
    paths: tuple = ()


@dataclass(frozen=True)
class Doc:
    steps: tuple = ()
    charts: tuple = ()
    saves: tuple = ()
    cursor: int | None = None  # the timeline marker: steps before it are applied. None = after the last step

    @property
    def at(self) -> int:
        return len(self.steps) if self.cursor is None else min(self.cursor, len(self.steps))

    @property
    def head(self) -> tuple:
        """The steps before the marker."""
        return self.steps if self.cursor is None else self.steps[: self.at]

    def moved(self, steps: tuple, at: int) -> "Doc":
        """This document with other steps and the marker after the first `at` of them."""
        return replace(self, steps=steps, cursor=None if at >= len(steps) else at)

    def with_head(self, head: tuple) -> "Doc":
        """This document with a new head: what comes after the marker stays after it."""
        return self.moved(head + self.steps[self.at:], len(head))


class _Edited(NamedTuple):
    """The script this document belongs to: opened from it, or saved as it next to the data. It is the one the code editor gets."""
    path: Path
    data: bytes  # what is in the file, as far as we know; anything else was written by the person
    doc: Doc  # the document it stands for
    base: Doc | None = None  # the document last loaded from it: only what was built on that may be written over the file
    keep: bool = False  # it holds text that is not part of the document (markdown cells, say): never written over


def _next_copy_base(stem: str) -> tuple[str, int]:
    """Return (base_stem, first_n) for fallback copies so analysis_3_2 becomes analysis_3_3 instead of analysis_3_2_2."""
    m = re.fullmatch(r"(.+)_(\d+)", stem)
    if m and 2 <= int(m[2]) < 1000:
        return m[1], int(m[2]) + 1
    return stem, 2


def _loses_text(data: bytes, script: str) -> bool:
    """Would writing `script` over a file that holds `data` drop a line of it? Line breaks, the settings of the view and the usual
    imports do not count."""
    def lines(text):
        found = ("".join(x.split()) for x in text.splitlines())
        return Counter(x for x in found if x and x != "#%%")
    def own(text):  # without the settings lines this program writes; a comment that merely starts like one counts
        return "\n".join(x for x in text.splitlines() if not (_VIEW_LINE.match(x.rstrip()) or _XROW_LINE.match(x.rstrip())))
    usual = {"".join(x.split()) for x in _IMPORTS.values()}
    return any(x not in usual for x in lines(own(data.decode("utf-8-sig", "replace"))) - lines(own(script)))


def _digest(path: Path) -> bytes:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha1").digest()


def _registry(steps) -> dict:
    return live.registry([s for s in steps if not s.off])


@functools.lru_cache(maxsize=512)
def _assigns(code: str) -> tuple:
    """((sheet, column, statement, first line, last line)) of top-level `sheet["column"] = ...` and `sheet.insert(pos, "column", ...)` statements."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ()
    lines, out = code.split("\n"), []
    for n in tree.body:
        t = n.targets[0] if isinstance(n, ast.Assign) and len(n.targets) == 1 else None
        if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and isinstance(t.slice, ast.Constant) and isinstance(t.slice.value, str):
            out.append((t.value.id, t.slice.value, "\n".join(lines[n.lineno - 1:n.end_lineno]), n.lineno, n.end_lineno))
        elif (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute)
              and n.value.func.attr == "insert" and isinstance(n.value.func.value, ast.Name)
              and len(n.value.args) == 3 and isinstance(n.value.args[1], ast.Constant) and isinstance(n.value.args[1].value, str)):
            out.append((n.value.func.value.id, n.value.args[1].value, "\n".join(lines[n.lineno - 1:n.end_lineno]), n.lineno, n.end_lineno))
    return tuple(out)


def _name_assigns(code: str) -> dict:
    """name -> (statement, first line, last line) of the top-level `name = ...` statements of code."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {}
    lines = code.split("\n")
    return {n.targets[0].id: ("\n".join(lines[n.lineno - 1:n.end_lineno]), n.lineno, n.end_lineno) for n in tree.body
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)}


def _in_style_of(old: str, new: str) -> str:
    """A formula written the way the old one was: no spaces around operators (and commas) if the old one had none."""
    tight = lambda chars: not re.search(rf"\s[{chars}]\s|[{chars}]\s", old)
    parts = re.split(r'("(?:[^"]|"")*"|\[(?:[^\[\]]|\[[^\[\]]*\]|\]\])*\])', new)
    for chars in (r"-+*/^&<>=", ","):
        if tight(re.escape(chars) if chars == "," else "-+*/^&<>="):
            parts = [p if k % 2 else re.sub(rf"\s*([{re.escape(chars) if chars == ',' else '-+*/^&<>='}])\s*", r"\1", p) for k, p in enumerate(parts)]
    return "".join(parts)


def _fx_lines(code: str) -> dict:
    """(sheet, column) -> (line number, formula text) of the `# fx` lines of code."""
    out = {}
    for k, line in enumerate(code.split("\n")):
        probe = types.SimpleNamespace(info=None, code=line)
        reg: dict = {}
        live.extend(reg, probe)
        for key, text in reg.items():
            out[key] = (k, text)
    return out


def _written_by(steps) -> dict:
    """sheet -> column -> {id, code}: the step and the statement of the last simple assignment that wrote each column by hand."""
    out: dict = {}
    for s in steps:
        if s.off:
            continue
        own = live.registry([s]) if s.info or s.calc else {}  # an op's step: only the formulas it made (its recalculations are not it)
        for sheet, label, text, _, _ in _assigns(s.code):
            if not (s.info or s.calc) or (sheet, label) in own:
                out.setdefault(sheet, {})[label] = {"id": s.id, "code": text, **({"was": own[sheet, label]} if (sheet, label) in own else {})}
    return out


def _missing_names(detail: str) -> list[str]:
    """The names a KeyError, NameError or AttributeError says are missing: `KeyError: 'z'`, `name 'z' is not defined`,
    `KeyError: "Label(s) ['z', 'y'] do not exist"`, `"['z'] not in index"`."""
    found = re.search(r"(?:KeyError|NameError|AttributeError):\s*(.*)", detail, re.S)
    if not found:
        return []
    text = found[1]
    listed = re.search(r"\[(.*?)\]", text, re.S)
    if listed:
        names = re.findall(r"'([^']*)'|\"([^\"]*)\"", listed[1])
        got = [a or b for a, b in names]
        if got:
            return got
    first = re.search(r"""(?:name )?['"]([^'"]+)['"]""", text)
    return [first[1]] if first and not text.lstrip().startswith(("Label(s)", "Column(s)")) else []


_FORMAT_KINDS = ("number", "percent", "scientific", "currency")


def _number_format(f) -> dict | None:
    """A checked copy of a number format (`None` is plain)."""
    if f is None:
        return None
    if not isinstance(f, dict) or set(f) - {"kind", "decimals", "thousands", "symbol"}:
        raise OpError('A format is {"kind", "decimals", "thousands", "symbol"}, or null for plain numbers.')
    if f.get("kind") not in _FORMAT_KINDS:
        raise OpError(f'The kind of a format must be one of {", ".join(_FORMAT_KINDS)}.')
    d = f.get("decimals")
    if d is not None and (isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 15):
        raise OpError("The decimals of a format are a whole number from 0 to 15.")
    if f.get("thousands") is not None and not isinstance(f["thousands"], bool):
        raise OpError('"thousands" of a format must be true or false.')
    sym = f.get("symbol")
    if sym is not None and (not isinstance(sym, str) or len(sym) > 8):
        raise OpError("The symbol of a format is a short text, such as $ or EUR.")
    return {k: v for k, v in f.items() if v is not None}


def _import_notice(report: dict) -> str | None:
    """What an import says in words: values that were not readable (now blank) and dates that could be read two ways."""
    said = [loaders.import_notice(report)]
    names = report.get("ambiguous_dates") or []
    if names:
        shown = ", ".join(f'"{n}"' for n in names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        said.append(f"The dates in {shown} could be day first or month first; they are read month first. Choose Day first in the import settings if they are not.")
    utc = report.get("utc") or []
    if utc:
        shown = ", ".join(f'"{n}"' for n in utc[:3]) + (f" and {len(utc) - 3} more" if len(utc) > 3 else "")
        said.append(f"The times in {shown} are written with different offsets from UTC, so they were all converted to UTC.")
    said += report.get("notes") or []
    return " ".join(x for x in said if x) or None


_DAY_FIRST = re.compile(r"dayfirst=True|%d[./-]%m")


def _locale_of(steps, sheet: str) -> dict:
    """How the file a sheet comes from writes numbers and dates: {decimal, thousands, day_first}, only what differs from the default
    (a decimal point, a thousands comma, month first). Read from the code of the steps that made the sheet: the load step (`decimal=","`,
    day-first dates), the sheets made from it, and `change type` steps that made a date column day first."""
    known: dict[str, dict] = {}
    for st in steps:
        if st.off or not st.info:
            continue
        info = st.info
        if info.op == "open":
            for line in st.code.splitlines():
                m = re.match(r"(\w+)(?:\[.*?\])?\s*=", line)
                if not m or m[1].startswith("_"):
                    continue
                here = known.setdefault(m[1], {})
                for key in ("decimal", "thousands"):
                    found = re.search(rf'\b{key}=("(?:[^"\\]|\\.)*")', line)
                    if found:
                        here[key] = json.loads(found[1])
                if _DAY_FIRST.search(line):
                    here["day_first"] = True
            continue
        src, dst = info.sheet, info.made or info.sheet
        if dst and src and dst != src and src in known and dst not in known:
            known[dst] = dict(known[src])
        if info.op == "change_type" and src and _DAY_FIRST.search(st.code):
            known.setdefault(src, {})["day_first"] = True
    here = known.get(sheet, {})
    decimal = here.get("decimal") or "."
    out = {}
    if decimal != ".":
        out["decimal"] = decimal
    thousands = here.get("thousands")
    if thousands and thousands != ("," if decimal == "." else "."):
        out["thousands"] = thousands
    if here.get("day_first"):
        out["day_first"] = True
    return out


def _with_values(params: dict | None, ns: dict) -> dict:
    """The settings of an op with the single values of the document, which formulas may use. Not kept in the step."""
    return {"values": live.scalars(ns), **(params or {})}  # an op that has settings of that name (set_cells) keeps its own


def _used_by(name: str, reg: dict) -> list:
    """Names of the formulas (columns and values) that use the value `name`."""
    found = []
    for (sheet, label), text in reg.items():
        if label == "$" + name:
            continue
        outside = "".join(re.split(r'("(?:[^"]|"")*"|\[(?:[^\[\]]|\[[^\[\]]*\]|\]\])*\])', text)[::2])
        if re.search(rf"(?<![\w.])\${re.escape(name)}(?!\w)", outside):
            found.append(label if label.startswith("$") else f'{label}')
    return found


def _parses(code: str) -> bool:
    try:
        ast.parse(code)
        return True
    except SyntaxError:
        return False


def _value_kind(v) -> str | None:
    """"number", "text", "date" or "bool" for a variable that is a single value, else None."""
    if v is pd.NaT or v is pd.NA:
        return None
    if isinstance(v, (bool, np.bool_)):
        return "bool"
    if isinstance(v, (int, float, np.integer, np.floating)):
        return "number"
    if isinstance(v, str):
        return "text"
    if isinstance(v, (pd.Timestamp, datetime.date)):
        return "date"
    return None


def _value_text(v) -> str:
    """The value shown in full: a float with all its digits, a date as in ISO."""
    if v is pd.NaT:
        return "NaT"
    if isinstance(v, (pd.Timestamp, datetime.date)):
        return v.isoformat()
    return repr(v.item() if isinstance(v, np.generic) else v) if not isinstance(v, str) else v


def _lost(old: dict, new: dict) -> str | None:
    """A sentence for the columns or sheets of the end result that are gone or have turned empty, or None."""
    gone, empty = [], []
    for name, a in _frames(old).items():
        b = new.get(name)
        if not isinstance(b, pd.DataFrame):
            gone.append(f"{name}")
        elif a.size < 20_000_000 and b.size < 20_000_000 and len(b) and a.columns.is_unique and b.columns.is_unique:
            if a is b:
                continue
            same = a.columns.equals(b.columns)
            here = np.ones(len(a.columns), dtype=bool) if same else b.columns.get_indexer(a.columns) >= 0
            blank = b.isna().all().reindex(a.columns, fill_value=False).to_numpy() if not same else b.isna().all().to_numpy()  # every column at once: a wide sheet has thousands
            for c, kept, empty_now in zip(a.columns, here, blank):
                if not kept:
                    gone.append(f"{c}")
                elif empty_now and not a[c].isna().all():
                    empty.append(f"{c}")
    def said(names, what):
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        return f"{shown} {what[0] if len(names) == 1 else what[1]}"
    out = [said(empty, ("is empty now.", "are empty now.")) if empty else "", said(gone, ("is gone now.", "are gone now.")) if gone else ""]
    out = [x for x in out if x]
    return " ".join(out + ["Undo brings it back." if len(empty) + len(gone) == 1 else "Undo brings them back."]) if out else None


def _signature(doc: "Doc | None"):
    """What makes two documents the same script, whatever the marker and the outputs."""
    return doc and (tuple((s.id, s.code, s.off) for s in doc.steps), doc.charts, doc.saves)


# ---------------------------------------------------------------- running code


def _module(name: str):
    full = f"{__package__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as e:
        if e.name == full:
            raise OpError(f"The {name} part of bamboosheet is not installed.") from None
        raise


def _new_ns(script: Path | None = None) -> dict:
    """The namespace a document starts from. That of a loaded script is what `python script.py` would give."""
    ns = {"__name__": "__main__" if script else _MODULE, "pd": pd, "np": np, "plt": plt}
    if script:
        ns["__file__"] = str(script)
    return ns


def _copy_value(v):
    if isinstance(v, (pd.DataFrame, pd.Series)):
        return v.copy(deep=False)
    if isinstance(v, np.ndarray):
        return v.copy()
    if isinstance(v, (types.ModuleType, type, types.FunctionType, types.BuiltinFunctionType)) or type(v).__module__.startswith("matplotlib"):
        return v
    try:
        return copy.deepcopy(v)
    except Exception:
        return v


def _clone(ns: dict) -> dict:
    """A namespace the next step may mutate freely: frames are lazy copies, other values deep copies."""
    out = {k: (v if k.startswith("__") else _copy_value(v)) for k, v in ns.items()}
    if "__derived__" in ns:
        out["__derived__"] = dict(ns["__derived__"])
    for k, f in out.items():  # functions defined by earlier code must see the new namespace, not the old one
        if isinstance(f, types.FunctionType) and f.__module__ in (_MODULE, "__main__") and f.__globals__ is not out:
            g = types.FunctionType(f.__code__, out, f.__name__, f.__defaults__, f.__closure__)
            g.__kwdefaults__, g.__dict__, g.__doc__, g.__qualname__ = f.__kwdefaults__, dict(f.__dict__), f.__doc__, f.__qualname__
            g.__annotations__, g.__module__ = f.__annotations__, f.__module__
            out[k] = g
    return out


def _by_sheet(rename) -> bool:
    """Is it {sheet: {new name: old name}}, not the plain {new name: old name} that holds for every sheet?"""
    return bool(rename) and isinstance(rename, dict) and all(isinstance(v, dict) for v in rename.values())


def _renames_of(rename, sheets: list, only: str | None = None) -> dict:
    """{sheet: {name in the file: name the steps use}} of either way to write `rename`, for these sheets. `only`: the file makes just
    this sheet, so the names are for it even if it was called something else when they were chosen."""
    by_sheet = _by_sheet(rename)
    for pairs in rename.values() if by_sheet else [rename]:
        if not (isinstance(pairs, dict) and all(isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in pairs.items())):
            raise OpError('"rename" must map each column name of the new file to the name the steps use.')
        if by_sheet and len(set(pairs.values())) < len(pairs):
            raise OpError("Two columns of the new file cannot stand for the same column.")
    if by_sheet and only and only not in rename and len(rename) == 1:
        rename = {only: next(iter(rename.values()))}
    out = {n: {k: v for k, v in (rename.get(n, {}) if by_sheet else rename).items() if k != v} for n in sheets}
    return {n: pairs for n, pairs in out.items() if pairs}


def _sources(info: Info) -> list:
    """Names of the sheets an op read."""
    other = (info.params or {}).get("other")
    return [n for n in (info.sheet, other if info.op in ("join", "compare") else None) if isinstance(n, str)]


def _plain(df: pd.DataFrame) -> bool:
    return type(df.index) is pd.RangeIndex and df.index.start == 0 and df.index.step == 1


def _index_kind(df: pd.DataFrame, plain: bool) -> str:
    """'range' (the default 0, 1, 2...), 'int' (unnamed whole numbers in any order), 'other' (named, text, dates, floats, MultiIndex)."""
    if df.index.name is not None or df.index.nlevels > 1:
        return "other"
    if plain:
        return "range"
    return "int" if pd.api.types.is_integer_dtype(df.index.dtype) else "other"


def _frames(ns: dict) -> dict:
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")}


def _same_frames(a: dict, b: dict) -> bool:
    fa, fb = _frames(a), _frames(b)
    if fa.keys() != fb.keys():
        return False
    for k, x in fa.items():
        if x is not fb[k]:
            try:
                if not same.equal_frames(x, fb[k]):
                    return False
            except Exception:
                return False
    return True


@contextlib.contextmanager
def mock_stdin():
    prev, sys.stdin = sys.stdin, _NoInput()
    try:
        yield
    finally:
        sys.stdin = prev


def _describe(e: BaseException) -> str:
    if isinstance(e, SystemExit):
        code = e.code
        if code in (None, 0):
            return "The code called exit()."
        if isinstance(code, int):
            return f"The code called exit() with the code {code}, which means it did not finish well."
        return f"The code stopped with exit(): {str(code)[:300]}"
    line = e.lineno if isinstance(e, SyntaxError) and e.filename == _FILE else None
    for frame in traceback.extract_tb(e.__traceback__):
        if frame.filename == _FILE:
            line = frame.lineno  # the innermost line of the user's own code
    msg = e.msg if isinstance(e, SyntaxError) else str(e)
    text = f"{type(e).__name__}: {msg}" if msg else type(e).__name__
    if len(text) > 800:
        text = text[:800] + "…"
    return f"{text} (line {line})" if line else text


@contextlib.contextmanager
def _agg():
    prev = matplotlib.get_backend()
    if prev.lower() == "agg":
        yield
        return
    plt.switch_backend("agg")  # in Jupyter plt.show() would otherwise display the figure there
    try:
        yield
    finally:
        plt.switch_backend(prev)


class _Ran(NamedTuple):
    output: str
    figs: int
    title: str
    image: str | None
    exited: bool = False  # a script ended with sys.exit(0): it finished
    kept: bytes | None = None  # the figure pickled (only when asked for): it can be laid out again without running the code


_KEEP_ALL_FIGURES = 200_000_000  # ... and all of them together
_KEEP_FIGURE = 50_000_000  # bytes of a pickled figure of a script that are kept in memory, at most
_DARK = {  # a chart drawn for a dark page: the same code, other default colours (colours the code sets itself stay)
    "figure.facecolor": "#1b1b1b", "axes.facecolor": "#1b1b1b", "savefig.facecolor": "#1b1b1b", "savefig.edgecolor": "#1b1b1b",
    "text.color": "#e0e0e0", "axes.labelcolor": "#e0e0e0", "axes.titlecolor": "#e0e0e0", "xtick.color": "#c8c8c8", "ytick.color": "#c8c8c8",
    "axes.edgecolor": "#6a6a6a", "grid.color": "#3d3d3d", "legend.facecolor": "#262626", "legend.edgecolor": "#4a4a4a",
    "legend.labelcolor": "#e0e0e0", "patch.edgecolor": "#1b1b1b",
}


def _theme(theme) -> bool:
    """True for "dark". Anything but "light" and "dark" is refused."""
    if theme not in ("light", "dark", None):
        raise OpError('The theme is "light" or "dark".')
    return theme == "dark"


def _figure(fig, fmt: str = "png", dpi: float = 144, transparent: bool = False) -> str:
    """The figure as base64 text."""
    buf = io.BytesIO()
    fig.savefig(buf, format=fmt, dpi=dpi, **({"transparent": True} if transparent else {}))
    return base64.b64encode(buf.getvalue()).decode()


def _png(fig) -> str:
    return "data:image/png;base64," + _figure(fig)


@contextlib.contextmanager
def _chdir(path):
    prev = os.getcwd()
    try:
        os.chdir(path)
    except OSError:  # the folder is gone: relative paths will fail with their own message
        yield
        return
    try:
        yield
    finally:
        os.chdir(prev)


def _rc_now() -> dict:
    return {k: v for k, v in matplotlib.rcParams.items() if k != "backend"}


def _rc_diff(base: dict) -> dict:
    """The settings that differ from `base` (the program's own) now: what a step sets in plt.rcParams stays for the steps after it."""
    out = {}
    for k, v in _rc_now().items():
        try:
            same_as_base = bool(base[k] == v)
        except Exception:
            same_as_base = False
        if not same_as_base:
            out[k] = v
    return out


def _future_flags(tree: ast.AST) -> int:
    import __future__

    flags = 0
    for node in getattr(tree, "body", ()):
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            flags |= sum(getattr(getattr(__future__, a.name, None), "compiler_flag", 0) for a in node.names)
    return flags


def _execute(ns: dict, code: str, render: bool | tuple = False, cwd=None, guard: _Guard | None = None, edit: bool = False,
             notes: bool = False, dark: bool = False, resize: tuple | None = None, transparent: bool = False, keep: bool = False) -> _Ran:
    """Run code in ns (mutating it). The last expression is shown like in a notebook. Figures are closed.
    `edit`: the code is a cell edit made by an op. One that names a row that is gone makes pandas grow the frame, with a
    warning about the new blanks, before the engine refuses it; the warning would only confuse.
    `notes`: the code was written by the user, so its warnings are added to the output."""
    try:
        tree = ast.parse(code, _FILE)
    except (SyntaxError, ValueError) as e:
        if isinstance(e, SyntaxError) and any(x.lstrip().startswith(("%", "!")) for x in code.splitlines()):
            raise OpError("Commands starting with % or ! only work in Jupyter.") from None
        raise OpError(_describe(e) if isinstance(e, SyntaxError) else f"ValueError: {e}") from None
    last = ast.Expression(tree.body.pop().value) if tree.body and isinstance(tree.body[-1], ast.Expr) else None
    out = io.StringIO()
    flags = ns.get("__future_flags__", 0) | _future_flags(tree)  # `from __future__ import x` in one step holds for the steps after it

    def run():
        exec(compile(tree, _FILE, "exec", flags, True), ns)
        ns["__future_flags__"] = flags
        value = eval(compile(last, _FILE, "eval", flags, True), ns) if last else None
        if value is not None:
            print(repr(value))

    carried, base = ns.get("__rc__") or {}, _rc_now()
    with _agg(), matplotlib.rc_context({**(_DARK if dark else {}), **carried}), _chdir(cwd or os.getcwd()):
        before = set(plt.get_fignums())
        new, title, image, exited, kept = [], "", None, False, None
        try:
            with contextlib.redirect_stdout(out), mock_stdin(), warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                warnings.filterwarnings("ignore", message=".*non-interactive.*")
                if edit:
                    warnings.filterwarnings("ignore", message=".*incompatible dtype.*")
                try:
                    guard.run(run) if guard else run()
                except SystemExit as e:  # a script that ends with sys.exit(0) has finished, which is not a failure
                    if ns.get("__name__") != "__main__" or e.code not in (None, 0):
                        raise
                    exited = True
            ns["__rc__"] = _rc_diff(base)  # what the code set in plt.rcParams holds in the steps after it
            new = [n for n in plt.get_fignums() if n not in before]
            if new:
                fig = plt.figure(new[-1])
                sup = getattr(fig, "_suptitle", None)
                title = (sup.get_text() if sup else "") or (fig.axes[0].get_title() if fig.axes else "")
                if resize:  # (width, height, tight): the figure is laid out again at this size in inches, as fig.set_size_inches would
                    fig.set_size_inches(resize[0], resize[1])
                    if resize[2]:
                        fig.tight_layout()
                image = (_figure(fig, *render, transparent) if isinstance(render, tuple) else _png(fig)) if render else None
                if keep:
                    try:
                        blob = pickle.dumps(fig)
                        kept = blob if len(blob) <= _KEEP_FIGURE else None  # one that holds big arrays is not worth the memory
                    except Exception:
                        kept = None
        except Stopped:
            raise
        except (Exception, SystemExit, KeyboardInterrupt, GeneratorExit) as e:  # a raised Ctrl-C is a mistake in the code, not a stop
            err = OpError(_describe(e))
            err.missing = e.name if isinstance(e, ModuleNotFoundError) else None
            raise err from None
        finally:
            for n in plt.get_fignums():
                if n not in before:
                    plt.close(n)
    text = out.getvalue()
    if notes:
        text += "".join(f"{n}\n" for n in _warned(caught))
    if len(text) > OUTPUT_LIMIT:
        text = text[: OUTPUT_LIMIT - 1] + "…"
    return _Ran(text, len(new), title.strip(), image, exited, kept)


_QUIET = (DeprecationWarning, PendingDeprecationWarning, ResourceWarning, ImportWarning)


def _warned(caught) -> list[str]:
    """'UserWarning: careful (line 3)', once each. Warnings from inside libraries that only matter to their authors are left out."""
    seen: dict = {}
    for w in caught:
        mine = w.filename == _FILE
        if mine or not issubclass(w.category, _QUIET):
            seen.setdefault(f"{w.category.__name__}: {w.message}" + (f" (line {w.lineno})" if mine else ""))
    return list(seen)


def _plain_label(label: str, tag: str) -> str:
    """A chart's label starts with 'Chart: ', which the marker already says."""
    return label[len("Chart: "):] if tag in ("[chart] ", "Chart: ") and label.startswith("Chart: ") and len(label) > 7 else label


TYPED_OPS = frozenset({"set_cells", "fill_missing", "replace", "filter"})  # ops that read text the person typed: the locale of the file goes with them
COUNTED_LABELS = frozenset({"compare", "tidy_names", "drop_missing"})  # ops whose label says how many (see Session._recounted)
VIEW_LIMIT = 20_000  # characters of JSON per sheet
_VIEW_LINE = re.compile(r"^# view (\w+) ([{\[].*)$")  # the bracket: "# view the result" is the person's comment
_XROW_LINE = re.compile(r"^# xrow (\w+) (\d+)$")
_DROP = object()


def _view_ok(view) -> bool:
    try:
        return isinstance(view, dict) and len(json.dumps(view, allow_nan=False)) <= VIEW_LIMIT
    except (TypeError, ValueError):
        return False


def all_str(items) -> bool:
    return all(isinstance(c, str) for c in items)


def split_xrows(text: str) -> tuple[str, dict]:
    """A script without its trailing `# xrow <sheet> <row>` lines (the marked x axis row of a sheet), and those rows."""
    lines = text.replace("\r\n", "\n").split("\n")
    rows: dict = {}
    while lines and (not lines[-1].strip() or _XROW_LINE.match(lines[-1])):
        m = _XROW_LINE.match(lines.pop())
        if m:
            rows.setdefault(m[1], int(m[2]))
    return "\n".join(lines) + "\n", dict(reversed(list(rows.items())))


def split_views(text: str) -> tuple[str, dict]:
    """A script without its trailing `# view <sheet> {json}` lines, and those views. A damaged line is dropped."""
    lines = text.replace("\r\n", "\n").split("\n")
    views: dict = {}
    while lines and (not lines[-1].strip() or _VIEW_LINE.match(lines[-1])):
        m = _VIEW_LINE.match(lines.pop())
        if m:
            try:
                view = json.loads(m[2])
            except ValueError:
                continue
            if _view_ok(view) and view and m[1] not in views:  # the last line of a sheet wins
                views[m[1]] = view
    return "\n".join(lines) + "\n", dict(reversed(list(views.items())))


def _rename_in_code(code: str, old: str, new: str) -> str:
    """The code with the variable `old` called `new`. Only the name itself changes: a text "old", a column called old (`df.old`), a
    longer name that starts with it and a keyword argument stay. Code that is not valid Python, or that already uses `new`, is returned as it is."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return code
    names = [n for n in ast.walk(tree) if isinstance(n, ast.Name)]
    if any(n.id == new for n in names):
        return code
    hits = sorted(((n.lineno, n.col_offset, n.end_col_offset) for n in names if n.id == old), reverse=True)
    if not hits:
        return code
    lines = code.split("\n")
    for line, a, b in hits:
        raw = lines[line - 1].encode("utf-8")
        lines[line - 1] = (raw[:a] + new.encode("utf-8") + raw[b:]).decode("utf-8")
    return "\n".join(lines)


_KEEPS_COLUMNS = {"copy", "dropna", "sort_values", "drop_duplicates", "head", "tail", "fillna"}  # a frame with these called on it has the same columns
_NAMING = {"groupby": (0, ("by",)), "sort_values": (0, ("by",)), "drop_duplicates": (0, ("subset",)), "dropna": (None, ("subset",)),
           "value_counts": (0, ("subset",)), "nlargest": (1, ("columns",)), "nsmallest": (1, ("columns",)), "drop": (None, ("columns",)),
           "pivot_table": (None, ("index", "columns", "values"))}  # method -> (position of the argument that names columns, keyword arguments that do)


def _rename_columns_in_code(code: str, sheet: str, mapping: dict) -> str:
    """The code with columns of the sheet `sheet` called something else (mapping old -> new, all at once). Only places that are sure to name a column
    of that sheet change: `sheet["a"]`, `sheet[["a", "b"]]`, `sheet.loc[rows, "a"]`, `sheet.groupby("a")`, `sort_values`, `subset=`, `columns=`... A text
    that is a title, a label or a value of the data stays, even when it reads the same. Code that is not valid Python is returned as it is."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return code

    def strs(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node]
        if isinstance(node, (ast.List, ast.Tuple)):
            return [e for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return []

    def is_frame(n) -> bool:
        if isinstance(n, ast.Name):
            return n.id == sheet
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            return n.func.attr in _KEEPS_COLUMNS and is_frame(n.func.value)
        if isinstance(n, ast.Subscript):  # rows picked by a condition, or several columns
            return is_frame(n.value) and not isinstance(n.slice, (ast.Constant, ast.Slice, ast.Tuple))
        return False

    def is_groups(n) -> bool:
        return isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "groupby" and is_frame(n.func.value)

    hit: list = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript):
            if is_frame(n.value) or is_groups(n.value):
                hit += strs(n.slice)
            elif isinstance(n.value, ast.Attribute) and n.value.attr == "loc" and is_frame(n.value.value) and isinstance(n.slice, ast.Tuple):
                for e in n.slice.elts[1:]:
                    hit += strs(e)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _NAMING and is_frame(n.func.value):
            where, words = _NAMING[n.func.attr]
            if where is not None and len(n.args) > where:
                hit += strs(n.args[where])
            for k in n.keywords:
                if k.arg in words:
                    hit += strs(k.value)
    spots = sorted({(n.lineno, n.col_offset, n.end_col_offset, n.value) for n in hit if n.value in mapping and n.end_lineno == n.lineno}, reverse=True)
    if not spots:
        return code
    lines = code.split("\n")
    for line, a, b, old in spots:
        raw = lines[line - 1].encode("utf-8")
        lines[line - 1] = (raw[:a] + lit(mapping[old]).encode("utf-8") + raw[b:]).decode("utf-8")
    return "\n".join(lines)


def _rename_events(steps) -> list:
    """The renames the steps made, in order: ("sheet", old, new) and ("cols", sheet, ((old, new)...)). Steps that are off made none."""
    out = []
    for s in steps:
        i = s.info
        if s.off or not i or i.params is None or not i.sheet:
            continue
        if i.op == "rename_sheet" and i.made:
            out.append(("sheet", i.sheet, i.made))
        elif i.op == "rename_column" and i.fcol and i.params.get("name") is not None and str(i.params["name"]) != i.fcol:
            out.append(("cols", i.sheet, ((i.fcol, str(i.params["name"])),)))
        elif i.op == "tidy_names" and i.moved:
            out.append(("cols", i.sheet, tuple(i.moved)))
    return out


def _undone(event: tuple) -> tuple:
    if event[0] == "sheet":
        return ("sheet", event[2], event[1])
    return ("cols", event[1], tuple((b, a) for a, b in event[2]))


def _follow_code(code: str, events: list) -> str:
    if code.startswith(_FIGURE):
        return code
    for e in events:
        code = _rename_in_code(code, e[1], e[2]) if e[0] == "sheet" else _rename_columns_in_code(code, e[1], dict(e[2]))
    return code


def _relabel(view, mapping: dict, gone: set):
    """The view with column labels renamed (mapping: old -> new) and everything that names a gone column dropped.
    Labels are found in `widths` / `col_widths` (keys), in `col` (one label) and in `cols` (a list of labels)."""
    def walk(x, key=None):
        if isinstance(x, list):
            out = [walk(v) for v in x]
            return [v for v in out if v is not _DROP]
        if not isinstance(x, dict):
            return x
        if key in ("widths", "col_widths"):
            return {mapping.get(k, k): v for k, v in x.items() if k not in gone}
        if isinstance(x.get("col"), str) and x["col"] in gone:
            return _DROP
        if isinstance(x.get("cols"), list) and x["cols"] and all(isinstance(c, str) for c in x["cols"]):
            keep = [mapping.get(c, c) for c in x["cols"] if c not in gone]
            if not keep:
                return _DROP
            x = {**x, "cols": keep}
        out = {k: walk(v, k) for k, v in x.items()}
        if isinstance(out.get("col"), str):
            out["col"] = mapping.get(out["col"], out["col"])
        return {k: v for k, v in out.items() if v is not _DROP}

    return walk(view)


def _view_labels(view) -> set:
    """The column labels a view names (see _relabel for where they sit)."""
    out: set = set()

    def walk(x, key=None):
        if isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, dict):
            if key in ("widths", "col_widths"):
                out.update(k for k in x if isinstance(k, str))
            if isinstance(x.get("col"), str):
                out.add(x["col"])
            if isinstance(x.get("cols"), list):
                out.update(c for c in x["cols"] if isinstance(c, str))
            for k, v in x.items():
                walk(v, k)

    walk(view)
    return out


def notebook_to_script(text: str) -> str:
    """The code cells of a Jupyter notebook as a `# %%` script (markdown and raw cells are dropped). Cells we wrote carry
    the same markers as scripts; for other notebooks the marker is made from the code."""
    try:
        nb = json.loads(text)
    except ValueError:
        nb = None
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        raise OpError("This file is not a Jupyter notebook.")
    meta = nb.get("metadata") if isinstance(nb.get("metadata"), dict) else {}
    lang = (meta.get("kernelspec") or {}).get("language") or (meta.get("language_info") or {}).get("name") or "python"
    if str(lang).lower() != "python":
        raise OpError(f"This notebook is written in {lang}. Only Python notebooks can be opened.")
    ours, known, parts = bool(meta.get("bamboosheet") or meta.get("pandasexcel")), set(_IMPORTS.values()), []
    for n, cell in enumerate(nb["cells"], 1):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        src = cell.get("source", "")
        code = _clean("".join(src) if isinstance(src, list) else src)
        if not code:
            continue
        lines = code.splitlines()
        try:
            ast.parse(code)
        except SyntaxError:
            magic = next((x.strip() for x in lines if x.lstrip().startswith(("%", "!")) and not re.match(r"\s*#\s?%%", x)), None)
            if magic:
                raise OpError(f"Cell {n} uses the command {magic[:40]!r}, which only works in Jupyter. Take it out, "
                              "then open the notebook again.") from None
        if re.match(r"#\s?%%", lines[0]):
            parts.append(code)
            continue
        legacy = None if ours else re.match(r"# (Chart|Save): (.*)$", lines[0])
        if legacy:  # notebooks written before the markers
            parts.append(f"# %% [{legacy[1].lower()}] {legacy[2]}\n" + "\n".join(lines[1:]))
        elif all(x.strip() in known for x in lines if x.strip()):
            parts.append("# %%\n" + code)
        else:
            parts.append(f"# %% {_label(code)}\n{code}")
    kept = meta.get("bamboosheet") or meta.get("pandasexcel")  # the second: the name of the app before
    views = kept.get("views") if isinstance(kept, dict) else None
    tail = "".join(f"\n# view {k} {json.dumps(v)}" for k, v in views.items() if re.fullmatch(r"\w+", str(k)) and _view_ok(v)) if isinstance(views, dict) else ""
    xrows = kept.get("xrows") if isinstance(kept, dict) else None
    if isinstance(xrows, dict):
        tail += "".join(f"\n# xrow {k} {v}" for k, v in xrows.items() if re.fullmatch(r"\w+", str(k)) and isinstance(v, int) and v >= 0)
    return "\n\n".join(parts) + "\n" + tail + ("\n" if tail else "")


def _clean(code) -> str:
    return str(code).replace("\r\n", "\n").strip("\n").rstrip()


def _label(code: str) -> str:
    for line in code.splitlines():
        line = line.strip()
        if line.startswith("# fx "):  # a remembered formula, not a description
            continue
        if line.startswith("#!") or (line.startswith("#") and re.search(r"coding[:=]", line)):  # the interpreter and encoding lines
            continue
        if line.startswith("#"):
            return line.lstrip("# ").strip()[:60] or "Code"
        if line:
            return "Code: " + line[:50]
    return "Code"


# ---------------------------------------------------------------- scripts


_FIGURE = "# The figure drawn by step "  # code of a chart that shows a figure a script drew while it loaded
_SECTION = re.compile(r"#\s*(?:[-=#*~_]{3,}|\d+[.)]\s)")


def _declarative(node: ast.stmt, first: bool) -> bool:
    """Imports, defs, constants and a leading docstring: these stay together in one step."""
    if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return True
    if first and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
        return True
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if all(isinstance(x, ast.Name) for x in targets):
            if all(x.id.isupper() or x.id.startswith("__") for x in targets):
                return True
            try:
                ast.literal_eval(node.value)
                return True
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                pass
    return False


def _section_label(lines: list) -> str | None:
    """The text of the first comment line with words in it, without the dashes and hashes around it."""
    for line in lines:
        s = line.strip()
        if s.startswith("#") and not s.startswith("#!") and not re.search(r"coding[:=]", s):
            text = re.sub(r"^[#\s=\-_*~]+|[#\s=\-_*~]+$", "", s)
            if re.search(r"\w", text):
                return text[:60]
    return None


def split_code(code: str, at: int | None = None) -> list[tuple[str | None, str]]:
    """The code cut into (label or None, text) parts, so that "\n".join(texts) == code. Cuts go at section comments
    (`# ---- 1. Load`, `# === ...`), at a comment line after a blank line, and otherwise at blank lines between top-level
    statements; imports, constants and defs in a row are not cut apart. With `at` (a 1-based line) there is one cut, there."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise OpError(f"The code cannot be split, because it has a mistake in line {e.lineno}.") from None
    lines, nodes = code.split("\n"), tree.body
    spans = [(min([n.lineno, *(d.lineno for d in getattr(n, "decorator_list", ()))]), n.end_lineno) for n in nodes]
    if at is not None:
        if isinstance(at, bool) or not isinstance(at, int) or not 1 < at <= len(lines):
            raise OpError(f"There is no line {at} to split at.")
        if any(a < at <= b for a, b in spans):
            raise OpError(f"Line {at} is in the middle of a statement. Choose the line where a statement or a comment starts.")
        if not any(b < at for _, b in spans) or not any(a >= at for a, _ in spans):
            raise OpError("Each part needs some code. Choose a line between two statements.")
        cuts = [at]
    else:
        cuts = []
        for k in range(len(nodes) - 1):
            gap = range(spans[k][1] + 1, spans[k + 1][0])  # the lines between two statements
            sect = next((n for n in gap if lines[n - 1].startswith("#") and _SECTION.match(lines[n - 1])), None)
            if sect is None and _declarative(nodes[k], k == 0) and _declarative(nodes[k + 1], False):
                continue
            blank = lambda n: not lines[n - 1].strip()  # noqa: E731
            after = next((n for n in gap if lines[n - 1].startswith("#") and n > gap[0] and blank(n - 1)), None)
            first = next((n for n in gap if blank(n)), None)
            cut = sect or after or (next((n for n in range(first, spans[k + 1][0] + 1) if not blank(n)), None) if first else None)
            if cut:
                cuts.append(cut)
    marks = [1, *cuts, len(lines) + 1]
    out = []
    for a, b in zip(marks, marks[1:]):
        first_stmt = next((s for s, _ in spans if s >= a), b)
        out.append((_section_label(lines[a - 1:first_stmt - 1]), "\n".join(lines[a - 1:b - 1])))
    return out


def _used_imports(codes) -> list[str]:
    used = set()
    for code in codes:
        try:
            used |= {n.id for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Name)}
        except SyntaxError:
            used |= {m for m in _IMPORTS if re.search(rf"\b{m}\b", code)}
    return [_IMPORTS[m] for m in ("np", "pd", "plt") if m in used]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _hoist_future(code: str, found: list) -> str:
    """The code without its `from __future__ import ...` statements, which are added to `found`."""
    try:
        spans = [(n.lineno, n.end_lineno) for n in ast.parse(code).body if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
    except SyntaxError:
        return code
    if not spans:
        return code
    lines = code.split("\n")
    drop = {k for a, b in spans for k in range(a, b + 1)}
    found += ["\n".join(lines[a - 1:b]) for a, b in spans]
    return "\n".join(x for k, x in enumerate(lines, 1) if k not in drop)


def _cell_lines(text: str) -> set:
    """Numbers of the lines that start a `# %%` cell: real comments, not text inside a string. If the code cannot be read
    token by token, every line that looks like one counts."""
    text = text.replace("\r\n", "\n")
    looks = {n for n, line in enumerate(text.split("\n"), 1) if re.match(r"#\s?%%", line)}
    if not looks:
        return looks
    try:
        return {tok.start[0] for tok in tokenize.generate_tokens(io.StringIO(text).readline)
                if tok.type == tokenize.COMMENT and tok.start[1] == 0 and tok.start[0] in looks}
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return looks


def parse_script(text: str, default: str = "Script", offs: set | None = None) -> tuple[list, list, list]:
    """Cells of a `# %%` script -> (steps, charts, saves) as (label, code) pairs. No markers: one step.
    A `[off]` cell (every line commented) is a step that is switched off; with `offs` its index among the steps is added to it."""
    cells, cur = [], ["step", "", []]
    marker = re.compile(r"^#\s?%%(.*)$")
    found = False
    text = text.replace("\r\n", "\n")
    real = _cell_lines(text)
    for n, line in enumerate(text.split("\n"), 1):
        m = marker.match(line) if n in real else None
        if not m:
            cur[2].append(line)
            continue
        found = True
        cells.append(cur)
        head = m[1].strip()
        k = re.match(r"\[(chart|save|markdown|off)\]\s*(.*)$", head)
        cur = [k[1], k[2], []] if k else ["step", head, []]
    cells.append(cur)
    if not found:
        code = _clean(text)
        return ([(default, code)] if code else []), [], []
    known = set(_IMPORTS.values())
    out = ([], [], [])
    for i, (kind, label, lines) in enumerate(cells):
        if kind == "off":
            lines = [re.sub(r"^# ?", "", x) for x in lines]
        code = _clean("\n".join(lines))
        body = [x.strip() for x in code.splitlines() if x.strip() and not x.strip().startswith("#")]
        if not code or kind == "markdown" or (kind == "step" and not label and all(x in known for x in body)):
            continue  # empty, markdown, or the imports cell this program writes itself
        if kind in ("step", "off"):
            out[0].append((label or ("Code" if i else "Setup"), code))
            if kind == "off" and offs is not None:
                offs.add(len(out[0]) - 1)
        else:
            out[1 if kind == "chart" else 2].append((label or kind.capitalize(), code))
    return out


# ---------------------------------------------------------------- the session


class Session:
    def __init__(self, title: str = "bamboosheet", cwd: str | os.PathLike | None = None, autosave: bool = True):
        self._lock = threading.RLock()
        self._disk_lock = threading.Lock()  # one line index is made at a time
        self._dfinding = None
        self._cread = None
        self._file_cache: OrderedDict = OrderedDict()  # file -> what charts of the whole file read from it
        self._disks: dict = {}  # sheet -> (key, disk object): the line index of a big file behind the sheet
        self._guard = _Guard()
        self.autosave = autosave
        self.title = title
        self._edited: _Edited | None = None
        self._wrote: dict[Path, bytes] = {}  # data file written next to a script -> digest of what we put in it
        self.cwd = Path(cwd or os.getcwd()).resolve()
        self.rev = 0
        self.url = None
        self.server = None
        self._next = 1
        self._inputs: dict[int, dict] = {}  # step id -> frames passed in from Python
        self._hist = [Doc()]
        self._saved: Doc | None = self._hist[0]  # the document at the last script save or load
        self._pos = 0
        self._snaps: OrderedDict[bytes, dict] = OrderedDict()
        self._colcache: dict[str, tuple] = {}  # sheet -> (columns, dtypes, what else the entries depend on, entries, key)
        self._colseq, self._token = 0, os.urandom(3).hex()
        self._ambiguous: list = []
        self._pieces: dict[bytes, list] = {}  # snapshot key -> the pieces of memory it stands on
        self._refs: dict = {}  # piece -> [bytes, snapshots that use it]
        self._held = 0  # bytes the snapshots hold, shared data counted once; kept up to date as snapshots come and go
        self._cost: dict[bytes, float] = {}  # snapshot key -> seconds the step took, to keep the dear ones
        self._sure: dict[bytes, int] = {}  # snapshot key -> same.epoch when its last step ran on the snapshot before it
        self._failed: dict[int, tuple] = {}  # step id -> (code, message): a step the marker could not pass
        self._pin: bytes | None = None
        self._images: OrderedDict = OrderedDict()
        self._finds: OrderedDict = OrderedDict()
        self._finding: types.SimpleNamespace | None = None  # the newest search: key, done, flat
        self._exfound: OrderedDict = OrderedDict()  # rules found by `examples`, per rev and examples
        self._exvalues: OrderedDict = OrderedDict()  # their texts for a window of rows
        self._xrows: dict[str, int] = {}  # sheet -> the row marked as its x axis, saved with the script like the views
        self._notes: dict = {}  # (sheet, path, lines above) -> the note lines above the table of that file
        self._views: dict[str, dict] = {}  # sheet -> view settings (the interface's own business), saved with the script
        self._sheet_cache: tuple | None = None
        self._values_memo: tuple = (-1, [])
        self._chart_last: dict = {}  # chart id -> the last picture it drew
        self._carry_notice: str | None = None
        self._recalc: list = []  # what the op being applied made work out again: (sheet, label, changed)
        self._keep: dict | None = None  # the last answer that said `recalculated`: what keep_formula_values needs
        self._made_memo: tuple = (-1, {})
        self._alive_memo: tuple = (-1, {})  # (rev, sheet -> live formulas of the current namespace)
        self._base = _new_ns()
        self._script: Path | None = None  # the script this document was loaded from: it gives __file__ and the import folder
        self._mods_before: set = set()  # modules there were before that script ran, to forget what it imported from its folder
        self._fig_lost: dict = {}  # code of a figure chart -> "big" (no copy: too big or not copyable) or "cap" (copy dropped for memory)
        self._fig_blobs: OrderedDict = OrderedDict()  # code of a figure chart of a script -> (the figure pickled, did the step use tight_layout)
        self._fig_images: dict = {}  # code of a figure chart of a script -> (image, title)
        self._exited, self._loading = False, False  # a script being loaded ended with sys.exit(0)
        self._grab: list | None = None  # while a script is loaded: the figures its steps draw
        self._ns = self._base
        self._tip = self._keys(())[0]

    # -- plumbing

    def _exec(self, ns: dict, code: str, render: bool | tuple = False, edit: bool = False, notes: bool = False, dark: bool = False,
              resize: tuple | None = None, transparent: bool = False, keep: bool = False) -> _Ran:
        unsafe = notes and not reuse.harmless(ns, code)
        if unsafe:
            same.part(ns, code)
        with self._as_script(), (xlsxbig.lazy_strings() if "read_excel" in code else contextlib.nullcontext()):  # a big sheet's first rows need not all its strings
            try:
                return _execute(ns, code, render, cwd=self.cwd, guard=self._guard, edit=edit, notes=notes, dark=dark, resize=resize, transparent=transparent, keep=keep)
            except OpError as e:
                if getattr(e, "missing", None):
                    raise self._missing(e) from None
                raise
            finally:
                if unsafe:  # code written by the user may have changed data in place
                    same.clear()

    @contextlib.contextmanager
    def _as_script(self):
        """While code runs, a loaded script sees what it would see run by `python script.py`: its folder first on the import
        path and nothing but its own name in sys.argv."""
        if self._script is None:
            yield
            return
        folder, argv = str(self._script.parent), sys.argv
        added = not sys.path or sys.path[0] != folder
        if added:
            sys.path.insert(0, folder)
        sys.argv = [str(self._script)]
        try:
            yield
        finally:
            sys.argv = argv
            if added and folder in sys.path:
                sys.path.remove(folder)

    def _forget_modules(self, folder: Path | None = None):
        """Drop the modules the last script imported from its own folder (or, given a folder, any module found there), so a
        script with neighbours of the same names as another one's gets its own."""
        if folder is None and self._script is None:
            return
        where = str(folder or self._script.parent)
        try:
            near = {f.stem if f.suffix == ".py" else f.name for f in Path(where).iterdir()} if folder is not None else set()
        except OSError:
            near = set()
        for name, mod in list(sys.modules.items()):
            path = getattr(mod, "__file__", None)
            if name.startswith("bamboosheet") or name.split(".")[0] in sys.stdlib_module_names or (isinstance(path, str) and "-packages" in path):
                continue
            ours = isinstance(path, str) and path.startswith(where + os.sep) and (folder is not None or name not in self._mods_before)
            if ours or name.split(".")[0] in near:  # a module of that name from somewhere else would hide the neighbour of this script
                del sys.modules[name]
        importlib.invalidate_caches()

    def _missing(self, e: OpError) -> OpError:
        """A missing package in plain words. A module that sits near the script is left to Python's own message."""
        top = e.missing.split(".")[0]
        near = (self._script.parent, *self._script.parent.parents) if self._script else (self.cwd,)
        if any((d / top).is_dir() or (d / f"{top}.py").is_file() for d in near):
            return e
        pip = {"cv2": "opencv-python", "sklearn": "scikit-learn", "PIL": "pillow", "yaml": "pyyaml", "bs4": "beautifulsoup4",
               "skimage": "scikit-image"}.get(top, top)
        what = "script" if self._script else "code"
        return OpError(f'This {what} needs the package "{top}", which is not installed for the Python that runs bamboosheet '
                       f"({sys.executable}). Install it with: {sys.executable} -m pip install {pip}")

    def stop(self) -> dict:
        """Interrupt the user code that is running now. Takes no session lock, so it works while one is held."""
        self._dfinding = None  # a search through the file ends too
        self._cread = None  # and so does the reading of a chart of the whole file
        return {"stopped": self._guard.stop()}

    @property
    def _doc(self) -> Doc:
        return self._hist[self._pos]

    def _id(self) -> int:
        self._next += 1
        return self._next - 1

    @staticmethod
    def _keys(steps, d: bytes = b"base") -> list[bytes]:
        """Digest of every prefix of the steps. Equal digest = same code from the same start = same namespace."""
        keys = [d]
        for s in steps:
            if not s.off:  # a step that is off leaves the data as it was
                d = hashlib.blake2b(d + repr((s.id, s.code, s.info is None)).encode(), digest_size=16).digest()
            keys.append(d)
        return keys

    def _hold(self, key: bytes, ns: dict | None):
        """Account for the memory of a snapshot that is added (ns) or dropped (None): the work is per column, so only once each."""
        for piece, size in self._pieces.pop(key, ()):
            ref = self._refs[piece]
            ref[1] -= 1
            if not ref[1]:
                del self._refs[piece]
                self._held -= size
        if ns is not None:
            found = memory.pieces(ns)
            for piece, size in found:
                ref = self._refs.setdefault(piece, [size, 0])
                if not ref[1]:
                    self._held += size
                ref[1] += 1
            self._pieces[key] = found

    def _put(self, key: bytes, ns: dict, pin: bool = False, cost: float = 0.0):
        if self._snaps.get(key) is not ns:
            self._hold(key, ns)
        self._snaps[key] = ns
        self._snaps.move_to_end(key)
        if cost:
            self._cost[key] = cost
        if pin:
            self._pin = key
        while len(self._snaps) - (self._pin in self._snaps) > KEEP_SNAPSHOTS:
            self._forget(self._dearest_to_lose())
        self._trim(key)

    def _dearest_to_lose(self) -> bytes:
        """Of the older half of the snapshots the one that is quickest to make again: slow steps keep their snapshot."""
        old = [k for k in self._snaps if k != self._pin]
        return min(old[: max(1, len(old) // 2)], key=lambda k: self._cost.get(k, 0.0))

    def _forget(self, key: bytes):
        self._snaps.pop(key, None)
        self._cost.pop(key, None)
        self._sure.pop(key, None)
        self._hold(key, None)

    def _trim(self, newest: bytes):
        """While the snapshots hold more than a quarter of the memory they and the machine have, drop the oldest one that
        holds data of its own. One that only holds what the first or the newest needs anyway costs nothing and stays."""
        free = memory.available()
        if free is None or len(self._snaps) < 3:
            return
        budget = (free + self._held) // 4
        if self._held <= budget:
            return
        stay = {p for k in (self._pin, newest) for p, _ in self._pieces.get(k, ())}
        while self._held > budget:
            old = next((k for k in self._snaps if k not in (self._pin, newest)
                        and sum(n for p, n in self._pieces.get(k, ()) if p not in stay) > self._held // 1000), None)
            if old is None:
                return
            self._forget(old)

    @staticmethod
    def _tail(calc: tuple) -> str:
        return "\n".join(line for _, line, _ in calc)

    def _body(self, step: Step) -> str:
        """The code of a step without its trailing formula recalculations."""
        return step.code[: -len(self._tail(step.calc)) - 1] if step.calc else step.code

    @staticmethod
    def _check_rows(name, before: dict, after: dict, op: str | None):
        """Cell edits never add or remove rows. One that does referred to a row label that is no longer there."""
        old, new = before.get(name), after.get(name)
        if op != "insert_rows" and isinstance(old, pd.DataFrame) and isinstance(new, pd.DataFrame) and len(old) != len(new):
            raise OpError("This edit refers to a row that is gone, so it would add or remove rows. Nothing was changed.")

    @staticmethod
    def _record(before: dict, after: dict, step: Step):
        """Remember what a derived sheet (group, pivot, join...) was made from, to tell later if it is out of date."""
        i = step.info
        if not i or i.op not in DERIVING or not i.made or i.made == i.sheet or not isinstance(after.get(i.made), pd.DataFrame):
            return
        srcs = {n: before[n].copy(deep=False) for n in _sources(i) if isinstance(before.get(n), pd.DataFrame)}
        if srcs:
            after.setdefault("__derived__", {})[i.made] = (step, srcs, after[i.made].copy(deep=False))

    @staticmethod
    def _renamed(op: str, sheet: str, params: dict | None, before: dict, after: dict, made: str | None) -> dict | None:
        """What a rename op renamed, as the arguments of live.rename_lines."""
        if op == "rename_sheet" and made:
            return {"sheet": (sheet, made)}
        if op == "rename_value" and params and params.get("name") and params.get("to"):
            return {"value": (str(params["name"]), str(params["to"]))}
        old, new = before.get(sheet), after.get(sheet)
        if op == "tidy_names" and isinstance(old, pd.DataFrame) and isinstance(new, pd.DataFrame) and old.shape[1] == new.shape[1]:
            pairs = [(sheet, str(a), str(b)) for a, b in zip(old.columns, new.columns) if str(a) != str(b)]
            return {"cols": pairs} if pairs else None
        at = (params or {}).get("col")
        if op == "rename_column" and isinstance(old, pd.DataFrame) and isinstance(new, pd.DataFrame) and isinstance(at, int) \
                and 0 <= at < min(old.shape[1], new.shape[1]):
            return {"col": (sheet, str(old.columns[at]), str(new.columns[at]))}
        return None

    def _last_runs(self) -> dict:
        """step id -> (step, namespace before it, namespace after it, epoch) of its last run, as far as there are snapshots."""
        steps, out = self._doc.steps, {}
        keys = self._keys(steps)
        for k, s in enumerate(steps):
            before, after = self._snaps.get(keys[k]), self._snaps.get(keys[k + 1])
            if not s.off and s.info and before is not None and after is not None and keys[k + 1] in self._sure:
                out[s.id] = (s, before, after, self._sure[keys[k + 1]])
        return out

    def _run_step(self, ns: dict, step: Step, reg: dict, last: tuple | None = None) -> tuple[dict, Step]:
        """Run one step on a copy of ns. Steps made by in-place ops get their formula recalculations worked out
        again, so a change earlier in the document cannot leave stale recalculation lines behind. `last`: the last run of
        the step; when nothing it reads is different now, it gives what it gave then."""
        out = _clone(ns)
        if step.id in self._inputs:
            same.expose(self._inputs[step.id].values())  # the program that passed them in holds them too
            out.update({k: v.copy(deep=False) for k, v in self._inputs[step.id].items()})
            return out, step
        i, body, got = step.info, self._body(step), None
        if not (i and last and last[3] == same.epoch and self._body(last[0]) == body):
            last = None
        elif i.op != "open" and (got := reuse.again(body, last[1], last[2], ns, {k for k, _, _ in last[0].calc if len(k) == 2})) is not None:
            out.update(got)
        kept = _Ran(last[0].output, 0, "", None) if got is not None else None
        prev = (last[2], last[0].calc) if last else None
        if i and i.sheet and i.op in live.INPLACE | live.REORDER | live.RENAMES:
            ran = kept or self._exec(out, body, edit=True)
            if i.op in live.INPLACE:
                self._check_rows(i.sheet, ns, out, i.op)
                lines, _ = live.recalc(i.sheet, ns, out, reg, self._exec, force=bool(step.calc), prev=prev)
            elif i.op in live.REORDER:
                lines = live.reflow(i.sheet, out, live.alive_map(ns, reg, i.sheet))
            else:
                moved = self._renamed(i.op, i.sheet, i.params, ns, out, i.made)
                lines = live.rename_lines(reg, **moved) if moved else []
            calc = tuple(lines)
            return out, replace(step, output=ran.output, calc=calc, code=body + (f"\n{self._tail(calc)}" if calc else ""))
        ran = kept or self._exec(out, step.code, render=self._grab is not None and not i, notes=not i, keep=self._grab is not None and not i)
        if ran.exited and self._loading:  # loading a script that ended with sys.exit(0): the steps after this one are not run
            self._exited = True
        if ran.figs and self._grab is not None and not i:
            self._grab.append((step, ran))
        step = replace(step, output=ran.output)
        if i and i.op == "add_column":
            live.made(out, step.code)
        elif i and i.op == "filter" and i.sheet:
            live.carry(i.sheet, live.alive_map(ns, reg, i.sheet), out)
        self._record(ns, out, step)
        return out, step

    def _recounted(self, step: Step, before: dict) -> Step:
        """The label of a generated step whose words hold counts ("Compare a with b: 1 added", "Tidy 3 column names"), made again for the
        data it runs on now. Only when the settings build exactly this code again; the code is never changed here."""
        i = step.info
        try:
            g = _module("ops").build(i.op, i.sheet, _with_values(i.params, before), {k: v.copy(deep=False) for k, v in _frames(before).items()})
        except Exception:  # the label is a courtesy: whatever the build refuses, the step keeps the words it has
            return step
        return replace(step, label=g.label) if self._marked(g, i.sheet) == self._body(step) and g.label != step.label else step

    def _replay(self, steps: tuple) -> tuple[tuple, dict]:
        """Namespace after the steps, running only what is not in a snapshot. Raises naming the failing step."""
        keys = self._keys(steps)
        # a script being loaded is run from its start, as `python script.py` would: its files and modules may have changed
        i = 0 if self._loading else len(steps)
        while i and (keys[i] == b"base" or keys[i] not in self._snaps):
            i -= 1
        ns = self._snaps[keys[i]] if i else self._base
        if i:
            self._snaps.move_to_end(keys[i])
        done, reg = list(steps[:i]), _registry(steps[:i]) if i < len(steps) else {}
        key, last = keys[i], self._last_runs() if i < len(steps) and not self._loading else {}
        later: list = []  # snapshots that would replace ones of the document before: only kept when the whole script ran
        for j in range(i, len(steps)):
            step = steps[j]
            if self._exited and self._loading:  # the script said it was finished: keep the rest, switched off
                done.append(replace(step, off=True))
                continue
            if step.off:
                done.append(step)
                continue
            began = time.perf_counter()
            try:
                before = ns
                ns, step = self._run_step(ns, step, reg, last.pop(step.id, None))
                if self._loading and "# fx " in step.code:
                    synced = live.sync_marker(step.code, ns)
                    if synced != step.code:
                        step = replace(step, code=synced)
                if step.info and step.info.op in COUNTED_LABELS and step.info.params is not None:
                    step = self._recounted(step, before)
            except Stopped:
                raise
            except OpError as e:
                raise _StepFailed(j, step.label, str(e)) from None
            live.extend(reg, step)
            done.append(step)
            key = self._keys((step,), key)[-1]  # by the code it has now: its recalculation lines may have changed
            put = (key, ns, j == 0, time.perf_counter() - began)
            if self._loading and key in self._snaps:
                later.append(put)
            else:
                self._sure[key] = same.epoch
                self._put(*put)
        for put in later:
            self._sure[put[0]] = same.epoch
            self._put(*put)
        return tuple(done), ns

    def _replay_changed(self, steps: tuple, i: int, removed: bool = False, new_file: bool = False) -> tuple[tuple, dict]:
        """_replay after step i was edited or (removed) deleted. When a later step breaks, say so plainly: nothing was changed."""
        try:
            return self._replay(steps)
        except _StepFailed as e:
            if e.j < i or (e.j == i and not removed):
                raise
            if new_file:
                raise OpError(f"Step {e.j + 1} ({e.label}) does not work on the new file, so nothing was changed. {e.detail}") from None
            n = e.j + 1 + removed  # the number the step has in the document the person sees
            names = _missing_names(e.detail)
            what = f'needs something this step made ({", ".join(f"{n!r}" if '"' in n else f'"{n}"' for n in names[:3])})' if names else "stops working after this change"
            raise OpError(f"Step {n} {what}, so nothing was changed. {e.detail}") from None

    def _set(self, doc: Doc, ns: dict, save: bool = True):
        self._ns, self.rev = ns, self.rev + 1
        head = doc.head
        self._tip = self._keys(head)[-1]
        if self._tip != b"base":
            if self._tip in self._snaps:
                self._snaps.move_to_end(self._tip)
            else:
                self._put(self._tip, ns, pin=len(head) == 1)
        if self._disks:
            self._sweep_disks()
        if save:
            self._autosave(doc)

    def _follow_renames(self, old: Doc, new: Doc, ns: dict) -> Doc:
        """The charts and saves of `new` after the renames of sheets and columns its steps make (instead of the ones the steps of `old` made): a
        rename that is added, edited, switched off or deleted moves them. A chart that still has its settings is made again from them; code
        written by hand (or a chart of the whole file) changes only where a name is sure to be meant (see _rename_columns_in_code)."""
        a, b = _rename_events(old.steps), _rename_events(new.steps)
        p = 0
        while p < min(len(a), len(b)) and a[p] == b[p]:
            p += 1
        if p == len(a) == len(b) or not (new.charts or new.saves):
            return new
        seq = [_undone(e) for e in reversed(a[p:])] + b[p:]
        whole = new.at == len(new.steps)

        def chart(c: Chart) -> Chart:
            if c.code.startswith(_FIGURE):
                return c
            params, code, sheet, touched = c.params, _follow_code(c.code, seq), (c.params or {}).get("sheet"), False
            first = sheet
            for e in seq:
                if e[0] == "sheet" and sheet == e[1]:
                    sheet = e[2]
                elif e[0] == "cols" and sheet == e[1]:
                    touched = True
            if isinstance(params, dict) and sheet != params.get("sheet"):
                params = {**params, "sheet": sheet}
            if touched and whole and isinstance(params, dict) and not params.get("from_file"):
                try:
                    built = {**params, **({"notes": notes} if (notes := self._notes_of(first)) and not isinstance(params.get("notes"), dict) else {})}
                    g = _module("charts").build(built, _frames(ns))
                    return replace(c, label=g.label, code=g.code, params=params, log_hint=tuple(g.log_hint or ()) or None, drawn=g.drawn, sample=copy.deepcopy(g.sample))
                except OpError:
                    pass  # the settings no longer give a chart: the code is only renamed
            return replace(c, code=code, params=params)

        saves = tuple(replace(v, code=_follow_code(v.code, seq)) for v in new.saves)
        return replace(new, charts=tuple(chart(c) for c in new.charts), saves=saves)

    def _commit(self, doc: Doc, ns: dict, select: str | None = None, notice: str | None = None, follow: bool = True) -> dict:
        if follow:
            doc = self._follow_renames(self._doc, doc, ns)
        gone = self._hist[self._pos + 1: self._pos + 1 + KEEP_SNAPSHOTS]
        if gone:  # the undone changes cannot be redone any more: free what was kept for them
            keep = {self._pin}.union(*(self._keys(d.steps) for d in (*self._hist[max(0, self._pos - 5): self._pos + 1], doc)))
            for k in {k for d in gone for k in self._keys(d.steps)} - keep:
                self._forget(k)
        self._hist = (self._hist[: self._pos + 1] + [doc])[-KEEP_DOCS:]
        self._pos = len(self._hist) - 1
        self._prune_figures()
        self._set(doc, ns)
        return self.state(select, notice)

    def _prune_figures(self):
        """Nothing of a figure that no chart of the document or of its undo history shows any more stays in memory."""
        if self._fig_images:
            keep = {c.code for d in self._hist for c in d.charts if c.code.startswith(_FIGURE)}
            for store in (self._fig_images, self._fig_blobs, self._fig_lost):
                for k in [k for k in store if k not in keep]:
                    del store[k]

    def _last_file(self) -> Path:
        return state_dir() / "last.py"

    def _autosave(self, doc: Doc):
        """Keep the document as a script so a crashed session can be reopened. Silent: never worth an error."""
        if not self.autosave or not (doc.steps or doc.charts) or any(s.id in self._inputs for s in doc.steps):
            return
        try:
            path = self._last_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(f"# bamboosheet folder: {json.dumps(str(self.cwd))}\n"
                           + (f"# bamboosheet script: {json.dumps(str(self._script))}\n" if self._script else "")
                           + ("# bamboosheet stale: later steps were not run since the last change\n" if doc.at < len(doc.steps) else "")
                           + f"\n{self.script(doc)}", encoding="utf-8", newline="\n")
            os.replace(tmp, path)
        except Exception:
            pass

    def _frames(self) -> dict:
        return {k: v.copy(deep=False) for k, v in _frames(self._ns).items()}

    def _frame(self, sheet) -> pd.DataFrame:
        df = self._ns.get(sheet) if isinstance(sheet, str) else None
        if not isinstance(df, pd.DataFrame):
            raise OpError(f"There is no sheet called {sheet}.")
        return df

    def _path(self, path) -> Path:
        return loaders.absolute(path, self.cwd)

    def __getitem__(self, name: str) -> pd.DataFrame:
        with self._lock:
            if not isinstance(self._ns.get(name), pd.DataFrame):
                raise KeyError(name)
            same.expose([self._ns[name]])
            return self._ns[name].copy(deep=False)

    def frames(self) -> dict:
        with self._lock:
            same.expose(_frames(self._ns).values())
            return self._frames()

    def forget_history(self):
        with self._lock:
            self._hist, self._pos = [self._doc], 0
            self._saved = self._doc
            self._prune_figures()

    def close(self):
        for _, d in list(self._disks.values()):
            d.close()
        self._disks.clear()
        if self.server is not None:
            self.server.stop()
            self.server = None

    # -- state

    @staticmethod
    def _step_json(s: Step) -> dict:
        i = s.info
        known = i is not None and i.params is not None
        return {"id": s.id, "label": s.label, "code": s.code, "output": s.output, "op": i.op if known else None,
                "sheet": i.sheet if known else None, "params": copy.deepcopy(i.params) if known else None}

    def _filters(self) -> dict:
        """sheet -> [(step, column label now)] for the in-place filter steps still acting on it. Follows renames of
        sheets and of columns; stops at deletes and rebuilds."""
        out: dict = {}
        for s in self._doc.head:
            i = s.info
            if not i or s.off:
                continue
            if i.op == "filter" and i.params is not None and i.made in (None, i.sheet) and i.sheet:
                out.setdefault(i.sheet, []).append([s, i.fcol])
            elif i.op == "rename_column" and i.sheet in out and i.params and i.fcol:
                for f in out[i.sheet]:
                    if f[1] == i.fcol:
                        f[1] = str(i.params.get("name"))
            elif i.op == "tidy_names" and i.sheet in out and i.moved:
                now = dict(i.moved)
                for f in out[i.sheet]:
                    f[1] = now.get(f[1], f[1])
            elif i.op == "rename_sheet" and i.sheet in out and i.made:
                out[i.made] = out.pop(i.sheet)
            elif i.op == "delete_sheet" or (i.made and i.made != i.sheet and i.op != "duplicate_sheet"):
                out.pop(i.sheet if i.op == "delete_sheet" else i.made, None)
        return out

    def _stale(self, name: str) -> bool:
        entry = self._ns.get("__derived__", {}).get(name)
        if entry is None:
            return False
        _, srcs, result = entry
        try:
            if not same.equal_frames(self._ns[name], result):
                return False  # someone changed the derived sheet itself
            return any(isinstance(self._ns.get(n), pd.DataFrame) and not same.equal_frames(self._ns[n], f) for n, f in srcs.items())
        except Exception:
            return False

    def _alive_of(self, ns: dict, reg: dict, sheet: str) -> dict:
        """live.live, remembered for the current namespace: the state just worked it out, so the next edit need not."""
        if ns is not self._ns:
            return live.live(ns, reg, sheet)
        rev, known = self._alive_memo
        if rev != self.rev:
            known = {}
        if sheet not in known:
            known = {**known, sheet: live.live(ns, reg, sheet)}
            self._alive_memo = (self.rev, known)
        return known[sheet]

    def _alive_map(self, ns: dict, reg: dict, sheet: str | None, extra_values=()) -> dict:
        return live.alive_map(ns, reg, sheet, lambda sh: self._alive_of(ns, reg, sh), extra_values=extra_values)

    def _made_by(self, steps=None) -> dict:
        if steps is not None:
            return _written_by(steps)
        if self._made_memo[0] != self.rev:
            self._made_memo = (self.rev, _written_by(self._doc.head))
        return self._made_memo[1]

    def _columns(self, df: pd.DataFrame, name: str, reg: dict, ns: dict, steps=None) -> list:
        alive, cols = self._alive_of(ns, reg, name), []
        made = self._made_by(steps).get(name, {})
        names = list(df.columns)  # once: on a very wide sheet every pass over the columns costs
        labels = [str(c) for c in names]
        counts = Counter(labels)
        formats = self._formats_of(name)
        seen: dict = {}  # dtype -> (kind or None, text): there are only a few different ones
        for j, (c, label, d) in enumerate(zip(names, labels, df.dtypes.tolist())):
            if d not in seen:
                seen[d] = (grid.kind_of(d), str(d))
            kind, dtype = seen[d]
            text = alive.get(label)[0] if label in alive and counts[label] == 1 else None
            cols.append({"name": label, "label": grid.label(c), "kind": kind or grid.kind(df.iloc[:, j]), "dtype": dtype,
                         "formula": text and (text if text.startswith("=") else "=" + text),
                         "format": formats.get(label) if counts[label] == 1 else None})
            if text is None and label in made and counts[label] == 1:
                cols[-1]["code_from"] = {k: v for k, v in made[label].items() if k != "was"}  # the formula bar can show the code that made it
                if "was" in made[label]:
                    cols[-1]["was_formula"] = made[label]["was"]  # a formula that kept its values: it can be entered again
        return cols

    def _sheet_columns(self, df: pd.DataFrame, name: str, reg: dict) -> tuple[list, str]:
        """(`columns` entries, their key). The key changes only when an entry does, so a page that has the list can be told it is
        still right. The test is a few vectorised comparisons, not a pass over every column in Python."""
        alive = self._alive_of(self._ns, reg, name)
        dtypes = df.dtypes
        tagged = tuple(sorted((k, v[0]) for k, v in alive.items())) + tuple(sorted((k, v["id"], v["code"], v.get("was")) for k, v in self._made_by().get(name, {}).items()))
        looked = tuple(grid.kind(df.iloc[:, j]) for j, d in enumerate(dtypes.tolist()) if d == object)  # kinds that depend on the values
        shown = tuple(sorted((k, json.dumps(v, sort_keys=True)) for k, v in self._formats_of(name).items()))  # number formats are not in the history
        old = self._colcache.get(name)
        if old and old[0].equals(df.columns) and old[1].equals(dtypes) and old[2] == (tagged, looked, shown):
            return old[3], old[4]
        self._colseq += 1
        cols, key = self._columns(df, name, reg, self._ns), f"{self._token}.{self._colseq}"
        self._colcache[name] = (df.columns, dtypes, (tagged, looked, shown), cols, key)
        return cols, key

    def _sheets(self) -> list:
        if self._sheet_cache and self._sheet_cache[0] == self.rev:
            return self._sheet_cache[1]
        sheets, reg, filters = [], _registry(self._doc.head), self._filters()
        for name, df in _frames(self._ns).items():
            cols, key = self._sheet_columns(df, name, reg)
            plain = type(df.index) is pd.RangeIndex and df.index.start == 0 and df.index.step == 1
            chips = []
            if filters.get(name):  # the column of a chip is looked up only when there are chips
                counts = Counter(c["name"] for c in cols)
                where = {c["name"]: j for j, c in enumerate(cols) if counts[c["name"]] == 1}
                chips = [{"id": f.id, "label": f.label, "col": where.get(label)} for f, label in filters[name]]
            sheets.append({"name": name, "rows": len(df), "columns_key": key, "columns": cols, "range_index": plain, "index_name": grid.index_name(df),
                           "index_kind": _index_kind(df, plain),
                           "filters": chips, "stale": self._stale(name)})
        self._sheet_cache = (self.rev, sheets)
        return sheets

    def state(self, select: str | None = None, notice: str | None = None) -> dict:
        with self._lock:
            d = self._doc
            return {
                "rev": self.rev,
                "sheets": [{**s, "view": self._shown_view(s["name"]), "x_row": self._x_row(s["name"], s["rows"])} for s in self._sheets()],
                "values": self._values(),
                "steps": [{**self._step_json(s), **self._status(d, k)} for k, s in enumerate(d.steps)],
                "cursor": d.at,
                "at_end": d.at == len(d.steps),
                "charts": [{"id": c.id, "label": c.label, "code": c.code, "params": copy.deepcopy(c.params), "drawn": c.drawn,
                            "log_hint": list(c.log_hint) if c.log_hint else None, "sample": copy.deepcopy(c.sample)} for c in d.charts],
                "saves": [{"label": s.label, "code": s.code} for s in d.saves],
                "can_undo": self._pos > 0,
                "can_redo": self._pos < len(self._hist) - 1,
                "select": select if select in _frames(self._ns) else None,
                "cwd": str(self.cwd),
                "title": self.title,
                "notice": notice,
                "unsaved": self._doc is not self._saved and _signature(self._doc) != _signature(self._saved),
                "has_inputs": any(s.id in self._inputs for s in d.steps),
                "recoverable": not d.steps and not d.charts and self._last_file().is_file(),
            }

    def view_set(self, sheet: str, view) -> dict:
        """Remember how the interface shows a sheet. Not part of the document: no step, no undo entry, no replay."""
        with self._lock:
            self._frame(sheet)
            formats = (self._views.get(sheet) or {}).get("formats")  # number formats are set with set_format: a view without them leaves them
            if view in (None, {}):
                self._views.pop(sheet, None)
            elif not _view_ok(view):
                raise OpError(f"The view settings must be a JSON object under {VIEW_LIMIT // 1000} kB.")
            else:
                self._views[sheet] = json.loads(json.dumps(view))  # a private copy
            if formats and "formats" not in (self._views.get(sheet) or {}):
                self._views[sheet] = {**(self._views.get(sheet) or {}), "formats": formats}
            self._sheet_cache = None
            self._autosave(self._doc)
            return {"sheet": sheet, "view": self._shown_view(sheet)}

    def _formats_of(self, sheet: str) -> dict:
        """{column label: number format} of a sheet, from its view."""
        out = {}
        for e in (self._views.get(sheet) or {}).get("formats") or []:
            if isinstance(e, dict) and isinstance(e.get("col"), str) and isinstance(e.get("format"), dict):
                out[e["col"]] = e["format"]
        return out

    def _put_formats(self, sheet: str, labels: list, fmt: dict | None):
        view = dict(self._views.get(sheet) or {})
        kept = [e for e in view.get("formats") or [] if not (isinstance(e, dict) and e.get("col") in labels)]
        kept += [{"col": c, "format": dict(fmt)} for c in labels] if fmt else []
        if kept:
            view["formats"] = kept
        else:
            view.pop("formats", None)
        if view:
            self._views[sheet] = view
        else:
            self._views.pop(sheet, None)
        self._sheet_cache = None

    def set_format(self, sheet: str, cols: list, format) -> dict:
        """How the numbers of some columns are shown (never what they are): `format` None for plain, or {kind: number|percent|scientific|
        currency, decimals?, thousands?, symbol?}. Kept in the view of the sheet: not a step, not an undo entry, no new rev."""
        with self._lock:
            df = self._frame(sheet)
            if not isinstance(cols, list) or not cols or not all(isinstance(c, int) and not isinstance(c, bool) for c in cols):
                raise OpError("Choose the columns by their positions.")
            gone = [c for c in cols if not 0 <= c < df.shape[1]]
            if gone:
                raise OpError(f"Column {gone[0]} does not exist. The sheet has {df.shape[1]} columns.")
            fmt = _number_format(format)
            labels = [str(df.columns[c]) for c in dict.fromkeys(cols)]
            twice = next((x for x in labels if sum(str(c) == x for c in df.columns) > 1), None)
            if twice is not None:
                raise OpError(f'Two columns are called "{twice}". Rename one of them first.')
            was = self._views.get(sheet)
            self._put_formats(sheet, labels, fmt)
            if not _view_ok(self._views.get(sheet, {})):
                if was is None:
                    self._views.pop(sheet, None)
                else:
                    self._views[sheet] = was
                raise OpError(f"The view settings must be a JSON object under {VIEW_LIMIT // 1000} kB.")
            self._autosave(self._doc)
            now = next(x for x in self._sheets() if x["name"] == sheet)
            return {"sheet": sheet, "view": self._shown_view(sheet), "columns": now["columns"], "columns_key": now["columns_key"]}

    def _x_row(self, sheet: str, rows: int) -> int | None:
        r = self._xrows.get(sheet)
        return r if r is not None and r < rows else None

    def set_x_row(self, sheet: str, row: int | None) -> dict:
        """Mark a row as the x axis of a sheet (or take the mark off with None). Not a step, not an undo entry."""
        with self._lock:
            df = self._frame(sheet)
            if row is None:
                self._xrows.pop(sheet, None)
            elif isinstance(row, bool) or not isinstance(row, int) or not 0 <= row < len(df):
                raise OpError(f"There is no row {row + 1 if isinstance(row, int) and not isinstance(row, bool) else row} in {sheet}. It has {len(df):,} rows.")
            else:
                self._xrows[sheet] = row
            self._autosave(self._doc)
            return {"sheet": sheet, "x_row": self._x_row(sheet, len(df))}

    def _notes_of(self, sheet: str) -> dict:
        """The note lines above the table of the file a sheet was read from: found from the code that made it, kept with the sheet."""
        for step in reversed(self._doc.head):
            if step.off or not _parses(step.code):
                continue
            for n in ast.parse(step.code).body:
                if not (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and n.targets[0].id == sheet):
                    continue
                call = n.value
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in ("read_csv", "read_table")
                        and call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)):
                    return {}
                skip = 0
                for kw in call.keywords:
                    if kw.arg == "skiprows":
                        v = kw.value
                        if isinstance(v, ast.Constant) and isinstance(v.value, int):
                            skip = v.value
                        elif isinstance(v, ast.List) and v.elts and isinstance(v.elts[0], ast.Starred) and isinstance(v.elts[0].value, ast.Call) \
                                and v.elts[0].value.args and isinstance(v.elts[0].value.args[0], ast.Constant):
                            skip = int(v.elts[0].value.args[0].value)
                key = (sheet, call.args[0].value, skip)
                if key not in self._notes:
                    try:
                        self._notes[key] = loaders.note_lines(call.args[0].value, self.cwd, skip) if skip else {}
                    except Exception:
                        self._notes[key] = {}
                    while len(self._notes) > 50:
                        self._notes.pop(next(iter(self._notes)))
                return self._notes[key]
        return {}

    def columns_table(self, sheet: str, sort: str | None = None, desc: bool = False, search: str | None = None, kind: str | None = None,
                      offset: int = 0, limit: int = 50) -> dict:
        """One row per column with its type, blanks, distinct values, mean, std, min, median, max and spike (see columns.py). A view: no
        step. The numbers are worked out without the lock (a version of a sheet never changes); what is not there yet comes
        later: `ready: false`, ask again."""
        with self._lock:
            df, rev = self._frame(sheet), self.rev
        try:
            out = columns_view.columns_table(df, sort, bool(desc), search, kind, offset, limit)
        except ValueError as e:
            raise OpError(str(e)) from None
        return {"rev": rev, **out}

    def columns_rule(self, sheet: str, rule: str, share: float = 0.995, blank: float = 0.5, corr: float = 0.98) -> dict:
        """The columns a rule would take away, `{rev, sheet, rule, cols: [{c, name, why}], note?}` (see columns.columns_rule). A view: no
        step, nothing changed; the work is done without the lock and remembered for as long as the columns live."""
        with self._lock:
            df, rev = self._frame(sheet), self.rev
        try:
            out = columns_view.columns_rule(df, rule, share, blank, corr)
        except ValueError as e:
            raise OpError(str(e)) from None
        return {"rev": rev, "sheet": sheet, "rule": rule, **out}

    def suggestions(self, sheet: str, dismissed: list | None = None) -> dict:
        """Up to five things worth doing to a sheet, found from its data (see messy.py): `{rev, sheet, suggestions: [{id, text, op, params,
        examples}]}`. Each is an op with params for `op`; none is applied. `dismissed`: ids the person has hidden. Never blocks the table:
        the work is done without the lock, and remembered for as long as the columns live."""
        from . import messy

        if dismissed is not None and not (isinstance(dismissed, list) and all(isinstance(x, str) for x in dismissed)):
            raise OpError('"dismissed" must be a list of ids.')
        with self._lock:
            df, rev = self._frame(sheet), self.rev
            skip = [*(dismissed or ()), *(["total_row"] if self._has_totals(sheet) else [])]  # the Total row of a pivot table that asked for totals is wanted
        return {"rev": rev, "sheet": sheet, "suggestions": messy.suggest(df, skip)}

    def _has_totals(self, sheet: str) -> bool:
        """Was the sheet made by a pivot table that was asked for its totals? Then the last row (and column) called Total is wanted."""
        for s in reversed(self._doc.head):
            i = s.info
            if i and not s.off and i.made == sheet and i.op in DERIVING and i.made != i.sheet:
                return i.op == "pivot" and bool(isinstance(i.params, dict) and i.params.get("totals"))
        return False

    def similar_values(self, sheet: str, col: int) -> dict:
        """Values of a text column that mean the same, written differently: `{rev, sheet, col, groups: [{values: [[text, count]...], best,
        certain, ticked}]}`. The certain ones differ in case, spaces, punctuation or word order; the others are close spellings."""
        from . import messy

        with self._lock:
            df, rev = self._frame(sheet), self.rev
        if not isinstance(col, int) or isinstance(col, bool) or not 0 <= col < df.shape[1]:
            raise OpError(f"Column {col} does not exist. The sheet has {df.shape[1]} columns.")
        groups = same.remember(("similar",), df.iloc[:, col], lambda: messy.similar_groups(df.iloc[:, col]))
        return {"rev": rev, "sheet": sheet, "col": col, "name": str(df.columns[col]), "groups": groups}

    def row_axis(self, sheet: str, rows: list | None = None, part: str | None = None) -> dict:
        """Which row of a sheet holds the positions, the parts of its columns, the names of rows and the two axes (see rowaxis.py).
        `rows`: the selected rows. The note lines above the table (Units, X-Axis Units) give the units."""
        from . import rowaxis

        with self._lock:
            df = self._frame(sheet)
            if rows is not None and not (isinstance(rows, list) and all(isinstance(r, int) and not isinstance(r, bool) for r in rows)):
                raise OpError('"rows" must be a list of row positions.')
            if part is not None and not isinstance(part, str):
                raise OpError('"part" must be text.')
            notes = self._notes_of(sheet)
            try:
                out = rowaxis.row_axis(df, rows, notes, part)
            except KeyError:
                raise OpError(f'There is no part called "{part}".') from None
            return {"rev": self.rev, **out, "marked": self._x_row(sheet, len(df)), "notes": notes}

    def _values(self) -> list:
        """The single numbers, texts, dates and true/false variables of the document at the marker, in the order they were made:
        [{name, text, kind, formula?, sheet?, step, code_from?}]. `formula` only when it still gives the value."""
        if self._values_memo[0] == self.rev:
            return self._values_memo[1]
        head, ns = self._doc.head, self._ns
        marked, hand, order, codes, loops = {}, {}, [], {}, set()
        for s in head:
            if s.off:
                continue
            if s.info and _parses(s.code):  # the variable of a `for` loop in a step the app made is not a value of the document
                loops |= {t.id for n in ast.walk(ast.parse(s.code)) if isinstance(n, ast.For) for t in ast.walk(n.target) if isinstance(t, ast.Name)}
            for (sh, label), text in live.registry([s]).items():
                if label.startswith("$"):
                    marked[label[1:]] = (sh, text, s.id)
                    codes[label[1:]] = _name_assigns(s.code).get(label[1:], ("",))[0]
            params = s.info.params if s.info and isinstance(s.info.params, dict) else {}
            if s.info and s.info.op == "rename_value" and params.get("name") in order:
                order[order.index(params["name"])] = params.get("to")  # a renamed value keeps its place
                continue
            if s.info and s.info.op == "delete_value":
                order = [n for n in order if n != params.get("name")]
                continue
            for n in ast.parse(s.code).body if _parses(s.code) else ():
                if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    name = n.targets[0].id
                    order.append(name) if name not in order else None
                    if not s.info:
                        hand[name] = {"id": s.id, "code": "\n".join(s.code.split("\n")[n.lineno - 1:n.end_lineno])}
        known, out = {}, []
        rank = {n: k for k, n in enumerate(order)}
        for name, v in sorted(ns.items(), key=lambda kv: rank.get(kv[0], len(rank))):  # in the order they were made
            kind = _value_kind(v)
            if kind and not name.startswith("_") and name not in ("pd", "np", "plt") and (name not in loops or name in order or name in marked):
                known[name] = v
                out.append({"name": name, "text": _value_text(v), "kind": kind})
        reg = _registry(head)
        alive: dict = {}
        for sheet in {sh for sh, _, _ in marked.values()}:
            alive.update(self._alive_map(ns, reg, sheet))
        for item in out[:200]:
            name = item["name"]
            if name in marked:
                sheet, text, sid = marked[name]
                item.update(sheet=sheet, step=sid)
                if ("$", name) in alive:
                    item["formula"] = text
                else:  # it kept the number it had (rows changed since, or the formula was written over): it can be entered again
                    item.update(was_formula=text, code_from={"id": sid, "code": codes.get(name) or f"{name} = ..."})
            elif name in hand:
                item.update(step=hand[name]["id"], code_from=hand[name])
        self._values_memo = (self.rev, out[:200])
        return out[:200]

    def _shown_view(self, sheet: str) -> dict:
        """The view of a sheet without what names a column that is not there now. The rest is kept, so an undo brings it back."""
        view, df = self._views.get(sheet), self._ns.get(sheet)
        if not view or not isinstance(df, pd.DataFrame):
            return {}
        gone = _view_labels(view) - {str(c) for c in df.columns}
        return _relabel(view, {}, gone) if gone else view

    def _percent_formats(self, op, sheet, params, before: dict, after: dict, select):
        """Columns that hold shares (a "% of" pivot or group, a percent change) start with the percent format, so 0.123 reads 12.3%."""
        try:
            params, then, was = params or {}, _frames(after), _frames(before)
            made = select if select in then else sheet
            if op == "group" and sheet in was and made in then:
                names = [str(was[sheet].columns[a["col"]]) for a in params.get("aggs") or [] if a.get("show_as")]
                labels = [str(c) for c in then[made].columns if any(str(c).startswith(f"{n}_share") for n in names)]
            elif op == "pivot" and made in then and (params.get("show_as") or any(v.get("show_as") for v in params.get("values") or [] if isinstance(v, dict))):
                keys = len(params.get("rows") or [])
                labels = [str(c) for c in then[made].columns[keys:] if pd.api.types.is_numeric_dtype(then[made][c])]
            elif op == "running" and params.get("how") == "percent_change" and sheet in was and sheet in then:
                labels = [str(c) for c in then[sheet].columns if c not in set(was[sheet].columns)]
                made = sheet
            elif op in ("transform", "encode") and sheet in was and sheet in then and params.get("how") == ("rank" if op == "transform" else "frequency"):
                made = sheet  # a rank (0 to 1) and the share of rows of a level read as percents
                chosen = {str(was[sheet].columns[c]) for c in params.get("cols") or [] if isinstance(c, int) and 0 <= c < was[sheet].shape[1]}
                labels = [str(c) for c in then[sheet].columns if c not in set(was[sheet].columns)] + ([x for x in chosen if x in map(str, then[sheet].columns)] if params.get("into") == "same" else [])
            elif op == "relation" and sheet in was and made in then and made != sheet:
                target = was[sheet].iloc[:, params["target"]] if isinstance(params.get("target"), int) and 0 <= params["target"] < was[sheet].shape[1] else None
                self._put_formats(made, ["strength"], {"kind": "number", "decimals": 2})
                if target is not None and (pd.api.types.is_bool_dtype(target) or (not pd.api.types.is_numeric_dtype(target) and target.nunique() == 2)):
                    labels = ["target_mean_blank", "target_mean_filled"]  # the share of rows with the class
                else:
                    return
            else:
                return
            if labels:
                self._put_formats(made, [x for x in labels if sum(str(c) == x for c in then[made].columns) == 1], {"kind": "percent", "decimals": 1})
        except (KeyError, IndexError, TypeError, AttributeError):
            pass  # a default format is a courtesy: whatever the settings look like, the step itself already worked

    def _rename_views(self, op: str, sheet: str, old: str, new: str):
        """A rename done (old -> new) or taken back (new -> old): views follow."""
        if op == "rename_sheet":
            if old in self._xrows and old != new:
                self._xrows[new] = self._xrows.pop(old)
            if old in self._views and old != new:
                self._views[new] = self._views.pop(old)
        elif sheet in self._views:
            self._views[sheet] = _relabel(self._views[sheet], {old: new}, set())

    def _relabel_views(self, sheet: str, pairs, back: bool = False):
        """Several columns renamed at once (or taken back): the view names them as they are now."""
        if sheet in self._views:
            self._views[sheet] = _relabel(self._views[sheet], {(b if back else a): (a if back else b) for a, b in pairs}, set())

    def _follow_views(self, op, sheet, params, before: dict, after: dict, select):
        if op in ("sort", "filter", "delete_rows", "insert_rows", "drop_duplicates", "drop_missing", "sample_rows", "transpose") and sheet in self._xrows:
            del self._xrows[sheet]  # the rows are other rows now
        if not (self._views or self._xrows) or not op:
            return
        if op == "rename_sheet" and select:
            self._rename_views(op, sheet, sheet, select)
        else:
            moved = self._renamed(op, sheet, params, before, after, None)
            if moved and "cols" in moved:
                self._relabel_views(sheet, [(a, b) for _, a, b in moved["cols"]])
            elif moved and "col" in moved:  # a renamed value or sheet leaves the columns alone
                self._rename_views(op, sheet, moved["col"][1], moved["col"][2])

    def _follow_history(self, was: Doc, now: Doc):
        """Undo or redo of one appended rename step: views follow the rename, or its reverse."""
        if not (self._views or self._xrows):
            return
        if len(now.steps) == len(was.steps) + 1 and now.steps[:-1] == was.steps:
            step, forward = now.steps[-1], True
        elif len(was.steps) == len(now.steps) + 1 and was.steps[:-1] == now.steps:
            step, forward = was.steps[-1], False
        else:
            return
        i = step.info
        if i and i.op == "tidy_names" and i.sheet and i.moved:
            self._relabel_views(i.sheet, i.moved, back=not forward)
            return
        if not (i and i.params is not None and i.sheet and i.op in ("rename_sheet", "rename_column")):
            return
        old, new = (i.fcol, str(i.params.get("name"))) if i.op == "rename_column" else (i.sheet, i.made)
        if old and new:
            self._rename_views(i.op, i.sheet, *((old, new) if forward else (new, old)))

    def undo(self) -> dict:
        return self._move(-1, "Nothing to undo.")

    def redo(self) -> dict:
        return self._move(1, "Nothing to redo.")

    def _move(self, delta: int, empty: str) -> dict:
        with self._lock:
            j = self._pos + delta
            if not 0 <= j < len(self._hist):
                raise OpError(empty)
            doc = self._hist[j]
            _, ns = self._replay(doc.head)
            self._follow_history(self._doc, doc)
            self._pos = j
            self._set(doc, ns)
            return self.state()

    # -- changing the document

    @staticmethod
    def _marked(g: Generated, sheet: str | None) -> str:
        """The code of g, led by the comment that makes a formula column remembered."""
        made = getattr(g, "formula", None)
        if made and sheet:
            return live.marker(sheet, made[0], made[1]) + "\n" + g.code
        return g.code

    def _apply(self, gens: list[Generated], steps: tuple, ns: dict, op: str | None = None, sheet: str | None = None,
               params: dict | None = None, fold: bool = True, sid: int | None = None, paths: tuple = ()) -> tuple[tuple, dict]:
        """Run generated code on top of (steps, ns).

        In-place ops also recompute the live formulas that read what they changed; consecutive edits with the same
        merge key become one step, with each recalculation once, at the end. `sid` keeps the id of a step being rebuilt.
        """
        for g in gens:
            before, ns = ns, _clone(ns)
            code = self._marked(g, sheet)
            if op == "set_value" and sheet and not g.formula and not code.startswith("# fx "):
                text, name = str((params or {}).get("formula") or "").strip(), g.code.split(" = ")[0].strip()
                if text.startswith("=") and name.isidentifier():  # a formula, not a constant: remembered, so the value stays live
                    code = live.marker(sheet, "$" + name, text) + "\n" + code
            if g.formula and sheet:
                self._refuse_circle(before, steps, sheet, *g.formula)
            elif sheet:  # an op that writes the marker line of a value itself
                for (_, label), text in live.registry([types.SimpleNamespace(info=None, code=code)]).items():
                    if label.startswith("$"):
                        self._refuse_circle(before, steps, sheet, label, text)
            ran = self._exec(ns, code, edit=op in live.INPLACE)
            last = steps[-1] if steps else None
            calc, edited = (), set()
            if op in live.INPLACE and (sheet or op == "set_value"):
                if sheet and isinstance(before.get(sheet), pd.DataFrame) and isinstance(ns.get(sheet), pd.DataFrame):
                    self._check_rows(sheet, before, ns, op)
                reg = _registry(steps)
                extra_vals = {label for sh, label in live.changed_values(before, ns) if sh == "$"}
                lines, edited = live.recalc(sheet, before, ns, reg, self._exec, force=bool(last and last.calc),
                                            alive=self._alive_map(before, reg, sheet, extra_values=extra_vals))
                calc = tuple(lines)
                self._told_recalc(op, before, ns, calc)
                if op == "insert_rows" and sheet:
                    self._kept(op, sheet, reg, before, ns)
            elif op in live.REORDER and sheet:
                reg = _registry(steps)
                calc = tuple(live.reflow(sheet, ns, self._alive_map(before, reg, sheet)))
                self._kept(op, sheet, reg, before, ns)
            elif op in live.RENAMES and sheet:
                moved = self._renamed(op, sheet, params, before, ns, g.select)
                calc = tuple(live.rename_lines(_registry(steps), **moved)) if moved else ()
            elif op == "add_column":
                live.made(ns, code)
            elif op == "filter" and sheet:
                live.carry(sheet, self._alive_map(before, _registry(steps), sheet), ns)
                self._kept(op, sheet, _registry(steps), before, ns)
            info = None
            if op:
                fcol = None
                if op == "filter" and params and isinstance(before.get(sheet), pd.DataFrame):
                    cols = {c.get("col") for c in params.get("conditions") or [] if isinstance(c, dict)}
                    only = next(iter(cols)) if len(cols) == 1 else None
                    if isinstance(only, int) and 0 <= only < before[sheet].shape[1]:
                        fcol = str(before[sheet].columns[only])
                elif op == "rename_column" and params and isinstance(before.get(sheet), pd.DataFrame):
                    at = params.get("col")  # the old label, so filters on this column can follow it
                    if isinstance(at, int) and 0 <= at < before[sheet].shape[1]:
                        fcol = str(before[sheet].columns[at])
                moved = ()
                if op == "tidy_names":
                    found = self._renamed(op, sheet, params, before, ns, None)
                    moved = tuple((a, b) for _, a, b in (found or {}).get("cols", ()))
                info = Info(op, sheet, copy.deepcopy(params), g.select, fcol, paths, moved)
            folds = bool(fold and g.merge and last and last.merge == g.merge and last.id not in self._inputs and not last.off)
            if folds and edited & {key for key, _, _ in last.calc}:
                folds = False  # the edit typed over a recalculated column: the order of the lines matters
            if folds and last.calc:
                now_keys = {key for key, _, _ in calc}
                if any(set(reads) & edited and key not in now_keys for key, _, reads in last.calc):
                    folds = False  # a previously recalculated formula did not recalculate after this edit
            if folds:
                n = last.n + 1
                merged = live.merge(last.calc, list(calc))
                full = f"{self._body(last)}\n{code}" + (f"\n{self._tail(merged)}" if merged else "")
                kept = replace(last.info, params=None) if last.info else None
                steps = steps[:-1] + (replace(last, code=full, label=f"Edit {n} cells", output="", n=n, calc=merged, info=kept),)
            else:
                full = code + (f"\n{self._tail(calc)}" if calc else "")
                step = Step(sid if sid is not None else self._id(), g.label, full, g.merge, ran.output, calc=calc, info=info)
                self._record(before, ns, step)
                steps += (step,)
        return steps, ns

    _ROWS_WORD = {"sort": "sort", "filter": "filter", "delete_rows": "delete of rows", "drop_duplicates": "removal of duplicates",
                  "drop_missing": "removal of empty rows", "insert_rows": "insert of rows", "sample_rows": "sample of rows"}

    def _kept(self, op: str, sheet: str, reg: dict, before: dict, after: dict):
        """Rows were sorted, removed or added: the formulas and values that read other rows or the whole column are not calculated
        again (as in pandas), so they keep what they had. Say so, once, in the notice of this step."""
        was, now = self._alive_map(before, reg, sheet), live.alive_map(after, reg, sheet)
        lost = [k[1].lstrip("$") for k in was if k not in now and (k[0] in (sheet, "$"))]
        if not lost:
            return
        many, shown = len(lost) > 1, ", ".join(lost[:4]) + (f" and {len(lost) - 4} more" if len(lost) > 4 else "")
        self._carry_notice = (f"{shown} {'were' if many else 'was'} calculated before this {self._ROWS_WORD.get(op, 'change')} and "
                              f"{'keep their values' if many else 'keeps its values'}. Enter the formula{'s' if many else ''} again to "
                              f"calculate {'them' if many else 'it'} on the rows as they are now.")

    def _circles(self, ns: dict, steps: tuple, code: str, sheet: str | None = None) -> str | None:
        """Code of the user's that writes the marker of a value which would read itself in a circle is run all the same; this is the
        sentence for it (the value is then not live), or None."""
        told = []
        for (sh, label), text in live.registry([types.SimpleNamespace(info=None, code=code)]).items():
            if label.startswith("$") and sh in _frames(ns):
                try:
                    self._refuse_circle(ns, steps, sh, label, text)
                except OpError as e:
                    told.append(f"{e} {label[1:]} is not a live formula.")
        return " ".join(told) or None

    def _refuse_circle(self, ns: dict, steps: tuple, sheet: str, label: str, text: str):
        """A formula that reads, through other live formulas, the column it is going to fill would never settle."""
        try:
            reads = live.evaluate(ns, sheet, text, label)[1]
        except Exception:
            return  # the step itself reports what is wrong with the formula
        alive = self._alive_map(ns, _registry(steps), sheet)
        me, seen, path = ("$", str(label)[1:]) if str(label).startswith("$") else (sheet, str(label)), set(), []

        def walk(key):
            if key == me:
                return True
            if key in seen or key not in alive:
                return False
            seen.add(key)
            path.append(key)
            if any(walk(k) for k in sorted(alive[key][1])):
                return True
            path.pop()
            return False

        if any(walk(k) for k in sorted(reads - {me})):  # reading itself directly is already handled: it just is not live
            names = " and ".join(f'"{c.lstrip("$")}"' for c in dict.fromkeys([me[1], *(k[1] for k in path)]))
            raise OpError(f"This formula would read itself in a circle through {names}. Change one of them.")

    def _extend(self, gens: list[Generated], op: str | None = None, sheet: str | None = None, params: dict | None = None,
                paths: tuple = ()) -> dict:
        doc = self._doc
        self._carry_notice = None
        self._recalc = []
        before = self._ns
        steps, ns = self._apply(gens, doc.head, self._ns, op, sheet, params, paths=paths)
        if len(steps) == len(doc.head) + 1 or self._sure.get(self._tip) == same.epoch:
            self._sure[self._keys(steps)[-1]] = same.epoch
        self._follow_views(op, sheet, params, self._ns, ns, gens[0].select)
        self._percent_formats(op, sheet, params, self._ns, ns, gens[0].select)
        told, self._recalc = self._recalc, []
        said = self._recalc_words(told, ns)
        out = self._commit(doc.with_head(steps), ns, gens[0].select, " ".join(x for x in (getattr(gens[0], "notice", None), self._carry_notice, said) if x) or None)
        out = self._answer(out, op, sheet, before, ns, gens[0].select, told, params)
        offer = getattr(gens[0], "offer", None)
        if offer:  # what the notice can offer instead (see ops.decimal_comma_offer): never done by itself
            out["offer"] = {**copy.deepcopy(offer), "sheet": sheet, "undo_first": True}
        return out

    def _answer(self, out: dict, op: str | None, sheet: str | None, before: dict, after: dict, select: str | None, told: list, params: dict | None) -> dict:
        """The answer of an op: `recalculated` (formula columns that were worked out again, and what to ask to keep their old values) and
        `effect` (what happened to the rows and columns of its sheet)."""
        if told:
            at = {sh: live._positions(after[sh]) for sh in {t[0] for t in told} if isinstance(after.get(sh), pd.DataFrame)}
            out["recalculated"] = [{"sheet": sh, "col": at[sh][label], "name": label, "changed": n} for sh, label, n in told if label in at.get(sh, {})]
            self._keep = {"doc": self._doc, "pos": self._pos, "op": op, "sheet": sheet, "params": params, "told": told} if out["recalculated"] else None
        else:
            self._keep = None
        found = self._effect(before, after, sheet, select)
        if found:
            out["effect"] = found
        return out

    @staticmethod
    def _differing(a: pd.Series, b: pd.Series) -> int:
        """How many rows hold another value in b than in a (a blank equals a blank)."""
        if len(a) != len(b):
            return max(len(a), len(b))
        rows = live._changed_rows(a, b)
        if rows is not None:
            return len(rows)
        x, y = np.asarray(a.astype(object)), np.asarray(b.astype(object))
        try:
            return int((~((x == y) | (pd.isna(x) & pd.isna(y)))).sum())
        except (TypeError, ValueError):
            return int((x.astype(str) != y.astype(str)).sum())

    CELL_OPS = frozenset({"set_value", "set_cells", "insert_rows"})
    TYPED_MANY = 20  # values of a formula column a typed edit must change before it is said

    def _told_recalc(self, op: str, before: dict, after: dict, calc: tuple):
        """Note which formula columns an in-place op worked out again, and how many of their values are now different."""
        for (sh, label), _, _ in calc:
            old, new = before.get(sh), after.get(sh)
            if sh == "$" or not (isinstance(old, pd.DataFrame) and isinstance(new, pd.DataFrame)):
                continue
            a, b = live._positions(old), live._positions(new)
            if label not in a or label not in b:
                continue
            n = self._differing(old.iloc[:, a[label]], new.iloc[:, b[label]])
            if n and (op not in self.CELL_OPS or n >= self.TYPED_MANY):
                self._recalc.append((sh, label, n))

    @staticmethod
    def _recalc_words(told: list, after: dict) -> str | None:
        if not told:
            return None
        if len(told) == 1:
            _, label, n = told[0]
            return f"{label} was worked out again: {n:,} {'value' if n == 1 else 'values'} changed."
        parts = [f"{label} ({n:,} {'value' if n == 1 else 'values'})" for _, label, n in told]
        shown = ", ".join(parts[:3]) if len(parts) <= 4 else ", ".join(parts[:3]) + f" and {len(parts) - 3} more"
        return (shown.rsplit(", ", 1)[0] + " and " + shown.rsplit(", ", 1)[1] if len(parts) <= 4 else shown) + " were worked out again."

    BLANK_TIME = 0.012  # seconds the blank cells of a sheet may take to count when they are not remembered

    def _blank_cells(self, df: pd.DataFrame, stop: float) -> int | None:
        """The number of blank cells of a sheet from the counts remembered for its columns; columns not yet counted are counted until
        `stop` (a time of time.perf_counter), then None."""
        total = 0
        try:
            arrays = list(df._iter_column_arrays())
        except AttributeError:
            arrays = [df.iloc[:, j].array for j in range(df.shape[1])]
        for k, a in enumerate(arrays):
            tok = same._behind(a)  # None for memory somebody else may write to: counted, not remembered
            n = same.recall((("blank-cells", tok[0]), tok[1])) if tok else None
            if n is None and tok:
                facts = columns_view._recall(tok)
                n = facts["facts"].get("blanks") if facts else None
            if n is None:
                if time.perf_counter() > stop:
                    return None
                n = int(pd.isna(a).sum())
                if tok:
                    same.note((("blank-cells", tok[0]), tok[1]), n)
            total += int(n)
            if not k % 256 and time.perf_counter() > stop:
                return None
        return total

    def _effect(self, before: dict, after: dict, sheet: str | None, select: str | None) -> dict | None:
        """`{sheet, rows_before, rows_after, columns_added, columns_removed, blanks_before?, blanks_after?}` for the sheet an op worked on (the
        one it selected; a new sheet is compared with the sheet it was made from)."""
        target = select if isinstance(after.get(select), pd.DataFrame) else sheet
        new = after.get(target)
        if not isinstance(new, pd.DataFrame):
            return None
        fresh = not isinstance(before.get(target), pd.DataFrame)
        old = before.get(sheet) if fresh else before.get(target)
        old = old if isinstance(old, pd.DataFrame) else None
        names_old = [grid.label(c) for c in old.columns] if old is not None else []
        names_new = [grid.label(c) for c in new.columns]
        gone, came = Counter(names_old) - Counter(names_new), Counter(names_new) - Counter(names_old)
        out = {"sheet": target, "rows_before": len(old) if old is not None else 0, "rows_after": len(new),
               "columns_added": [n for n in dict.fromkeys(names_new) if n in came], "columns_removed": [n for n in dict.fromkeys(names_old) if n in gone]}
        if fresh:
            out["new_sheet"] = True
        stop = time.perf_counter() + self.BLANK_TIME
        a = self._blank_cells(old, stop) if old is not None else 0
        b = self._blank_cells(new, stop) if a is not None else None
        if a is not None and b is not None:
            out["blanks_before"], out["blanks_after"] = a, b
        return out

    def add_op(self, op: str, sheet: str | None, params: dict) -> dict:
        with self._lock:
            if op in TYPED_OPS and sheet and "locale" not in (params or {}):  # typed and pasted text is read the way the file writes numbers and dates
                found = _locale_of(self._doc.head, sheet)
                if found:
                    params = {**params, "locale": found}
            if op == "set_cells" and sheet and "restore" not in (params or {}):
                found = self._made_general(sheet, params or {})
                if found:
                    params = {**params, "restore": found}
            g = self._build(op, sheet, self._op_params(op, params, self._ns, self._doc.head), self._ns, self._doc.head, self._frames())
            return self._extend([g], op, sheet, params or {})

    def _build(self, op: str, sheet: str | None, params: dict, ns: dict, steps: tuple, frames: dict) -> Generated:
        """The code of an op: ops.build, and the ops that only the document can do (they need to know which formulas are alive)."""
        if op == "freeze_columns":
            return self._freeze(sheet, params, ns, steps)
        return _module("ops").build(op, sheet, params, frames)

    def _freeze(self, sheet: str | None, params: dict, ns: dict, steps: tuple) -> Generated:
        """"Replace formula with values": a comment line for each column that ends its formula. The values are already there."""
        df = ns.get(sheet) if isinstance(sheet, str) else None
        if not isinstance(df, pd.DataFrame):
            raise OpError(f"There is no sheet called {sheet}.")
        cols = params.get("cols")
        if not isinstance(cols, list) or not cols or any(not isinstance(c, int) or isinstance(c, bool) or not 0 <= c < df.shape[1] for c in cols):
            raise OpError("Choose the columns whose formulas become values.")
        alive = self._alive_map(ns, _registry(steps), sheet)
        labels = list(dict.fromkeys(str(df.columns[c]) for c in cols))
        dead = [n for n in labels if (sheet, n) not in alive]
        if dead:
            raise OpError(", ".join(f'"{n}"' for n in dead[:3]) + (" is" if len(dead) == 1 else " are") + " not a live formula column, so there is no formula to replace.")
        names = ", ".join(labels[:3]) + (f" and {len(labels) - 3} more" if len(labels) > 3 else "")
        return Generated(f"Replace formula with values in {names}", "\n".join(live.frozen(sheet, n) for n in labels), select=sheet)

    def keep_formula_values(self, sheet: str | None = None, cols: list | None = None) -> dict:
        """Right after an answer with `recalculated`: undo that change, freeze the formula columns it worked out again (`cols`: positions
        as the answer gave them; all by default) and do the change again, as one action."""
        with self._lock:
            keep, doc = self._keep, self._doc
            if not keep or keep["doc"] is not doc or keep["pos"] != self._pos or self._pos < 1 or doc.cursor is not None:
                raise OpError("Nothing was worked out again by the last change, so there are no old values to keep.")
            told = [t for t in keep["told"] if sheet in (None, t[0])]
            if cols is not None:
                if not isinstance(cols, list) or any(not isinstance(c, int) or isinstance(c, bool) for c in cols):
                    raise OpError('"cols" must be a list of column positions.')
                at = {sh: live._positions(self._ns[sh]) for sh in {t[0] for t in told}}
                told = [t for t in told if at[t[0]].get(t[1]) in cols]
            if not told:
                raise OpError("None of these columns was worked out again by the last change.")
            prev = self._hist[self._pos - 1]
            ns0 = self._replay(prev.head)[1]
            steps, ns, self._recalc, self._carry_notice = prev.head, ns0, [], None
            for sh in dict.fromkeys(t[0] for t in told):
                pos = live._positions(ns0[sh])
                g = self._freeze(sh, {"cols": [pos[label] for s2, label, _ in told if s2 == sh and label in pos]}, ns, steps)
                steps, ns = self._apply([g], steps, ns, "freeze_columns", sh, {"cols": [pos[label] for s2, label, _ in told if s2 == sh and label in pos]})
            op, osheet, params = keep["op"], keep["sheet"], keep["params"] or {}
            g = self._build(op, osheet, self._op_params(op, params, ns, steps), ns, steps, {k: v.copy(deep=False) for k, v in _frames(ns).items()})
            frozen_ns = ns
            steps, ns = self._apply([g], steps, ns, op, osheet, params)
            self._follow_views(op, osheet, params, frozen_ns, ns, g.select)
            self._percent_formats(op, osheet, params, frozen_ns, ns, g.select)
            told2, self._recalc = self._recalc, []
            said = self._recalc_words(told2, ns)
            self._pos -= 1
            names = ", ".join(label for _, label, _ in told)
            out = self._commit(prev.with_head(steps), ns, g.select, " ".join(x for x in (f"{names} keep{'s' if len(told) == 1 else ''} the old values.", getattr(g, "notice", None), said) if x))
            return self._answer(out, op, osheet, ns0, ns, g.select, told2, params)

    def _made_general(self, sheet: str, params: dict) -> dict:
        """{column label: the type it had} for the columns of a cell edit that the step just before it made general (object), so that
        the edit which removes the last text can give the type back. The step before is a cell edit with `.astype(object)`."""
        head = self._doc.head
        last = head[-1] if head else None
        df = self._ns.get(sheet)
        if not (last and not last.off and last.info and last.info.op == "set_cells" and last.info.sheet == sheet and isinstance(df, pd.DataFrame)
                and ".astype(object)" in last.code):
            return {}
        before = self._replay(head[:-1])[1].get(sheet)
        if not isinstance(before, pd.DataFrame):
            return {}
        c0, width = params.get("col"), len(params["values"][0]) if params.get("values") and isinstance(params["values"][0], list) else 0
        if not isinstance(c0, int) or isinstance(c0, bool):
            return {}
        out = {}
        for i in range(max(c0, 0), min(c0 + width, df.shape[1])):
            orig = df.columns[i]
            label = str(orig)
            was = before.columns.get_loc(orig) if orig in before.columns and before.columns.is_unique else None
            if isinstance(was, int) and df.dtypes.iloc[i] == object and pd.api.types.is_numeric_dtype(before.dtypes.iloc[was]):
                out[label] = str(before.dtypes.iloc[was])
        return out

    @staticmethod
    def _op_params(op: str, params: dict | None, ns: dict, steps: tuple) -> dict:
        """The settings an op is built from: the single values of the document, and for delete_value what uses the value."""
        out = {**(params or {}), "values": live.scalars(ns)} if op in ("delete_value", "rename_value") else _with_values(params, ns)
        if op == "delete_value":
            out["used_by"] = _used_by(str(out.get("name")), _registry(steps))
        return out

    def update_step(self, sid: int, params: dict, force: bool = False, _source: dict | None = None) -> dict:
        """Rebuild an op step from new settings, using the sheets as they were just before it, and replay the rest."""
        with self._lock:
            i, doc = self._step_index(sid), self._doc
            step = doc.steps[i]
            if not step.info or step.info.params is None:
                raise OpError("This step was written by hand or combines several edits, so it has no settings. Edit its code instead.")
            if i >= doc.at:
                raise OpError("Go to this step first.")
            _, before = self._replay(doc.steps[:i])
            paths = step.info.paths
            if step.info.op == "open":
                g, params, paths = self._rebuilt_open(doc.steps[:i + 1], before, params or {}, force, (_source or {}).get("sheets"))
            else:
                g = self._build(step.info.op, step.info.sheet, _with_values(params, before), before, doc.steps[:i], {k: v.copy(deep=False) for k, v in _frames(before).items()})
            built, ns = self._apply([g], doc.steps[:i], before, step.info.op, step.info.sheet, params or {}, fold=False, sid=sid, paths=paths)
            steps, at = built + doc.steps[i + 1:], doc.at
            key = self._keys(steps)[i + 1]
            self._sure[key] = same.epoch
            self._put(key, ns)  # the rebuilt step already ran
            head, ns = self._replay_changed(steps[:at], i, new_file=bool(_source))
            notice = self._notice(doc.head[i + 1:], doc.head, head, i) if i < at else None
            out = self._commit(doc.moved(head + steps[at:], at), ns, g.select, getattr(g, "notice", None) or notice)
            if step.info.op == "open":
                out["ambiguous_dates"] = self._ambiguous
            return out

    def _rebuilt_open(self, upto: tuple, before: dict, params: dict, force: bool = False, sheets: list | None = None) -> tuple:
        """The load step made again from new import settings: (code, its params, its paths). The sheets keep the names the old step
        gave them where the file still makes them, so the steps after it still fit."""
        old = self._replay(upto)[1]
        names = [n for n in _frames(old) if n not in before]  # what the old step made
        p = self._path(params.get("path") or "")
        options = params.get("options") or {}
        if not isinstance(options, dict):
            raise OpError("The import settings must be an object.")
        if len(names) == 1 and not options.get("name"):
            options = {**options, "name": names[0]}
        if not force:
            self._fits(p, options.get("columns"), options.get("nrows"))  # taking the limit off a file must be asked about as well
        report: dict = {}
        g = self._reading(p, lambda: loaders.open_code(p, _frames(before), self.cwd, report, again=True, **options))[0]
        self._ambiguous = report.get("ambiguous_dates", [])
        g = replace(g, notice=_import_notice(report))
        made = list(dict.fromkeys(n.id for s in ast.parse(g.code).body if isinstance(s, ast.Assign) for n in s.targets
                                  if isinstance(n, ast.Name) and n.id != "_book"))
        if len(names) > 1 and len(made) == len(names) and made != names and not options.get("name"):  # the same sheets of a workbook keep their names, by position
            rename_map = dict(zip(made, names))
            raw = g.code.encode("utf-8")
            starts = [0]
            for ln in raw.splitlines(keepends=True):
                starts.append(starts[-1] + len(ln))
            spans = []
            for node in ast.walk(ast.parse(g.code)):
                if isinstance(node, ast.Name) and node.id in rename_map:
                    a = starts[node.lineno - 1] + node.col_offset
                    b = starts[node.end_lineno - 1] + node.end_col_offset
                    spans.append((a, b, rename_map[node.id].encode("utf-8")))
            for a, b, rep in sorted(spans, reverse=True):
                raw = raw[:a] + rep + raw[b:]
            g = replace(g, code=raw.decode("utf-8"), select=names[0])
        rename = params.get("rename") or {}
        if rename:  # the new file calls columns what the steps do not: written where the file is read, so later steps need not change
            here = names or made
            lines = []
            for n, pairs in _renames_of(rename, here if sheets is None else sheets, only=here[0] if len(here) == 1 else None).items():
                lines.append(f"{n} = {n}.rename(columns={{" + ", ".join(f"{lit(k)}: {lit(v)}" for k, v in pairs.items()) + "})")
            g = replace(g, code=g.code.rstrip("\n") + "\n" + "\n".join(lines))
        return g, {"path": str(p), "options": copy.deepcopy(params.get("options") or {}), **({"rename": copy.deepcopy(rename)} if rename else {})}, self._paths(p)

    # -- run these steps on a new file

    def _source_step(self, sid: int) -> tuple:
        i, doc = self._step_index(sid), self._doc
        step = doc.steps[i]
        if not (step.info and step.info.op == "open" and isinstance(step.info.params, dict)) or step.off:
            raise OpError("This step did not open a file, so there is no file to replace.")
        if i >= doc.at:
            raise OpError("Go to this step first.")
        return i, doc, step

    def _source_frames(self, i: int, doc: Doc, step: Step, path: str, rename: dict | None, force: bool) -> tuple:
        """(settings of the load step for the new file, the sheets before it, the sheets it made before, the sheets it makes now) read on a copy."""
        if not isinstance(path, str) or not path.strip():
            raise OpError("Choose the new file.")
        params = {**copy.deepcopy(step.info.params), "path": path}
        params.pop("rename", None)
        before = self._replay(doc.steps[:i])[1]
        old = self._replay(doc.steps[:i + 1])[1]
        g, _, _ = self._rebuilt_open(doc.steps[:i + 1], before, params, force)
        ns = _clone(before)
        try:
            self._exec(ns, g.code)
        except OpError as e:
            raise OpError(f"The new file could not be read with the settings of the old one: {e}") from None
        made_old = {n: v for n, v in _frames(old).items() if n not in before}
        made_new = {n: v for n, v in _frames(ns).items() if n not in before}
        return params, before, made_old, made_new

    def replace_source_check(self, sid: int, path: str, force: bool = False) -> dict:
        """What a new file would change for the steps of the document, before anything is changed: `{path, old_path, sheets: [{sheet, rows_before,
        rows_after, missing, new, renamed: [{old, new}], kind_changed, values}], rename, problems, text}` (see newfile.py). `rename`, {sheet: {new
        name: old name}}, is what `replace_source` takes to give the probably renamed columns the names the steps use."""
        from . import newfile

        with self._lock:
            i, doc, step = self._source_step(sid)
            params, _, old, new = self._source_frames(i, doc, step, path, None, force)
            later = "\n".join(s.code for s in doc.head[i + 1:] if not s.off)
            used_by = [(k + 1, s.code) for k, s in enumerate(doc.head) if k > i and not s.off]  # (step number, code)
            sheets, rename, problems, lines = [], {}, 0, []
            for name, df in old.items():
                if name not in new:
                    sheets.append({"sheet": name, "missing_sheet": True, "rows_before": len(df), "rows_after": None})
                    problems += 1
                    lines.append(f'The new file has no sheet "{name}".')
                    continue
                got = newfile.compare(df, new[name], later, used_by)
                sheets.append({"sheet": name, **got})
                problems += got["problems"]
                if got["renamed"]:
                    rename[name] = {r["new"]: r["old"] for r in got["renamed"]}
                lines.append((f"{name}: " if len(old) > 1 else "") + got["text"])
            lines += [f'The new file also has the sheet "{n}", which no step uses.' for n in new if n not in old]
            return {"path": params["path"], "old_path": step.info.params.get("path"), "sheets": sheets, "rename": rename, "problems": problems,
                    "text": " ".join(lines)}

    def replace_source(self, sid: int, path: str, rename: dict | None = None, force: bool = False, sheet_name: str | None = None) -> dict:
        """Run every step on a new file: the load step is made again for it (same import settings) and the steps after it run on the result, as
        one action. `rename` {sheet: {name in the new file: name the steps use}} is written as `.rename(columns=...)` after the file is read. Each
        sheet has its own names: "qty" can be the quantity in one and the pieces in another. Without the sheets, {new name: name the steps
        use} holds for every sheet that has the column. If a step does not work on the new file nothing is changed, and the answer says which.
        `sheet_name` also renames the sheet that was named after the old file: the run and the rename are one Undo."""
        with self._lock:
            i, doc, step = self._source_step(sid)
            params, _, old, new = self._source_frames(i, doc, step, path, rename, force)
            have = {name: {grid.label(c) for c in df.columns} for name, df in new.items()}
            per_sheet = _renames_of(rename or {}, list(new))
            by_sheet = _by_sheet(rename)
            if by_sheet and (lost := [n for n in rename if n not in new]):
                raise OpError(f'The new file has no sheet "{lost[0]}" to rename columns in.')
            for name, pairs in per_sheet.items():
                for k, v in pairs.items():
                    if k in have[name] and v in have[name]:
                        raise OpError(f'The new file already has a column "{v}", so "{k}" cannot be renamed to it.')
                    if k not in have[name] if by_sheet else not any(k in h for h in have.values()):
                        raise OpError(f'The new file has no column "{k}" to rename.')
            sheets = [n for n, pairs in per_sheet.items() if any(k in have[n] for k in pairs)]
            if sheet_name is not None and (not isinstance(sheet_name, str) or not sheet_name.strip()):
                raise OpError('"sheet_name" must be the new name of the sheet.')
            if per_sheet:
                params["rename"] = per_sheet if by_sheet else next(iter(per_sheet.values()))
            out = self.update_step(sid, params, force, _source={"sheets": sheets})
            if sheet_name is not None:
                old_name = next(iter(old)) if len(old) == 1 else Path(step.info.params.get("path", "")).stem
                try:
                    out = self.add_op("rename_sheet", old_name, {"name": sheet_name})
                    hist = self._hist[:self._pos - 1] + [self._hist[self._pos]]
                    self._pos, self._hist = self._pos - 1, hist   # the run and the rename are one action: one Undo goes back to before both
                except OpError as e:
                    out["notice"] = f"The sheet keeps the name {old_name}: {e}"
            stat = re.compile(r"\.(median|mean|mode|quantile|std|var|mad)\(|\bpct_change\(|\.rank\(")
            figures = [s for s in self._doc.head[i + 1:] if not s.off and stat.search(s.code)]
            rows = {n: (len(old[n]), len(new[n])) for n in new if n in old}
            out["source"] = {"path": params["path"], "rows": {n: {"before": a, "after": b} for n, (a, b) in rows.items()},
                             "recomputed": [{"id": s.id, "label": s.label} for s in figures]}
            said = [f"The steps ran on {Path(params['path']).name}: " + ", ".join(f"{n} has {b:,} rows (was {a:,})" for n, (a, b) in rows.items()) + "."] if rows else []
            if figures:
                said.append(f"Medians, means and other figures worked out from the data (step{'s' if len(figures) > 1 else ''} "
                            f"{', '.join(str(self._step_index(s.id) + 1) for s in figures[:5])}) now come from the new file.")
            out["notice"] = " ".join(x for x in [out.get("notice"), *said] if x) or None
            return out

    def refresh(self, sheet: str) -> dict:
        """Run the code that made a derived sheet again, as a new step, on the data as it is now."""
        with self._lock:
            entry = self._ns.get("__derived__", {}).get(sheet)
            if entry is None or sheet not in _frames(self._ns):
                raise OpError(f"{sheet} was not made from another sheet, so there is nothing to refresh.")
            origin = entry[0]
            key, last = f"refresh:{sheet}", (self._doc.head[-1] if self._doc.head else None)
            if last and last.merge == key:
                return self.state()  # refreshed just now
            g = Generated(f"Refresh {sheet}", origin.code, select=sheet, merge=key)
            return self._extend([g], origin.info.op, origin.info.sheet, origin.info.params)

    def _ns_before(self, before_step: int | None) -> dict:
        """The namespace just before a step (or now, without one)."""
        if before_step is None:
            return self._ns
        return self._replay(self._doc.steps[: self._step_index(before_step)])[1]

    def columns(self, sheet: str, before_step: int | None = None) -> dict:
        """The `columns` entries of a sheet as the document had it just before a step."""
        with self._lock:
            ns = self._ns_before(before_step)
            df = ns.get(sheet)
            if not isinstance(df, pd.DataFrame):
                raise OpError(f"There {'is' if before_step is None else 'was'} no sheet called {sheet}{'' if before_step is None else ' before that step'}.")
            steps = self._doc.head if before_step is None else self._doc.steps[: self._step_index(before_step)]
            return {"columns": self._columns(df, sheet, _registry(steps), ns, steps)}

    def op_preview(self, op: str, sheet: str | None, params: dict, result: bool = False, before_step: int | None = None) -> dict:
        """Label and code of an op without applying it; with result=True also the first rows of what it would make.
        With before_step it is built from the sheets as they were just before that step."""
        with self._lock:
            ns = self._ns_before(before_step)
            steps = self._doc.head if before_step is None else self._doc.steps[: self._step_index(before_step)]
            g = self._build(op, sheet, _with_values(params, ns), ns, steps, {k: v.copy(deep=False) for k, v in _frames(ns).items()})
            out = {"label": g.label, "code": self._marked(g, sheet)}
            if getattr(g, "notice", None):  # what the step will do to blank cells, divisions by zero...: said before it is applied
                out["notice"] = g.notice
            if result:
                try:
                    out["result"] = self._preview_result(g, sheet, ns)
                except OpError as e:
                    out["result_error"] = str(e)
            return out

    def _preview_result(self, g: Generated, sheet: str | None, base: dict) -> dict:
        ns = _clone(base)
        self._exec(ns, self._marked(g, sheet))
        frames = _frames(ns)
        name = next((n for n in (g.select, sheet) if n in frames), None)
        name = name or next((n for n in frames if n not in base or frames[n] is not base.get(n)), None)
        if name is None:
            raise OpError("This does not make a table to show.")
        df = frames[name]
        out = {
            "columns": [grid.label(c) for c in df.columns],
            "kinds": [grid.kind(df.iloc[:, j]) for j in range(df.shape[1])],
            "rows": grid.rows(df, 0, 8)["rows"],
            "total_rows": len(df),
            "decimals": [grid.decimals(df.iloc[:, j]) for j in range(df.shape[1])],  # of the whole result: the last row is shown with the same digits
        }
        if len(df) > 8:  # a pivot's totals sit in the last row, out of sight of the first eight
            out["last_row"] = grid.rows(df, len(df) - 1, 1)["rows"][0]
        return out

    def formula(self, sheet: str, text: str) -> dict:
        with self._lock:
            return {"code": _module("formula").translate(text, self._frame(sheet), sheet, self._frames(), values=live.scalars(self._ns))}

    def functions(self) -> dict:
        return {"functions": _module("formula").FUNCTIONS}

    def add_frames(self, frames: dict) -> dict:
        """Frames passed in from Python: one step whose code is only a comment (the data cannot be written as code)."""
        with self._lock:
            sid = self._id()
            self._inputs[sid] = {k: v.copy(deep=False) for k, v in frames.items()}
            code = "\n".join(f"# {k} was passed in from Python" for k in frames)
            doc = self._doc
            steps, ns = self._replay(doc.head + (Step(sid, "Data passed in from Python", code),))
            return self._commit(doc.with_head(steps), ns, next(iter(frames), None))

    def add_code(self, code: str) -> dict:
        with self._lock:
            code = _clean(code)
            if not code:
                raise OpError("Write some code first.")
            doc, ns = self._doc, _clone(self._ns)
            ran = self._exec(ns, code, render=True, notes=True)
            if ran.figs:
                self._at_end()
                if not _same_frames(self._ns, ns):
                    raise OpError("Run the data change and the chart as two separate pieces of code.")
                self._remember(self._tip, code, (ran.image, ran.title))
                chart = Chart(self._id(), ran.title or "Chart", code)
                return self._commit(replace(doc, charts=doc.charts + (chart,)), self._ns)
            step = Step(self._id(), _label(code), code, None, ran.output)
            return self._commit(doc.with_head(doc.head + (step,)), ns, notice=self._circles(self._ns, doc.head, code) if "# fx " in code else None)

    def _step_index(self, sid: int) -> int:
        for i, s in enumerate(self._doc.steps):
            if s.id == sid:
                return i
        raise OpError("That step no longer exists.")

    def edit_step(self, sid: int, code: str) -> dict:
        with self._lock:
            i, code = self._step_index(sid), _clean(code)
            if sid in self._inputs:
                raise OpError("This step holds data passed in from Python. It cannot be edited, only deleted.")
            if not code:
                raise OpError("The step is empty. Delete it instead.")
            doc = self._doc
            old = doc.steps[i]
            code, mine = self._keep_formulas(doc, i, old.code, code)
            label = old.label if code == old.code else _label(code)
            steps = doc.steps[:i] + (replace(old, label=label, code=code, merge=None, n=1, calc=(), info=None),) + doc.steps[i + 1:]
            at = doc.at
            head, ns = self._replay_changed(steps[:at], i)  # a step after the marker is only checked when the marker passes it
            notice = self._notice(doc.head[i + 1:], doc.head, head, i) if i < at else None
            circle = self._circles(self._replay(doc.steps[:i])[1], doc.steps[:i], code) if "# fx " in code else None
            notice = " ".join(x for x in (mine, circle, notice) if x) or None
            return self._commit(doc.moved(head + steps[at:], at), ns, notice=notice)

    def _keep_formulas(self, doc: Doc, i: int, old: str, code: str) -> tuple[str, str | None]:
        """The edited code of a step that held `# fx` formulas, with its formula lines made to fit: the code wins when it changed, the
        formula wins when only its line changed. Values (`# fx sheet name =...`, `name = expression`) are handled alike. (code, notice)"""
        was, now = _fx_lines(old), _fx_lines(code)
        if not was:
            return code, None
        old_as, new_as = ({**{(s, c): (t, a, b) for s, c, t, a, b in _assigns(x)}, **{("", "$" + n): v for n, v in _name_assigns(x).items()}}
                          for x in (old, code))
        lines, told, ns0 = code.split("\n"), [], None
        body_changed = [x for x in old.split("\n") if not x.startswith("# fx ")] != [x for x in lines if not x.startswith("# fx ")]
        from_code = getattr(_module("formula"), "from_code", None)
        for key, (_, text) in was.items():
            sheet, label = key
            slot = ("", label) if label.startswith("$") else key  # where its statement is looked up
            if slot not in old_as:
                continue
            typed = now.get(key, (None, None))[1]
            changed = new_as.get(slot, (None,))[0] != old_as[slot][0]
            if not changed and typed == text and not body_changed:
                continue
            ns0 = ns0 if ns0 is not None else self._replay(doc.steps[:i])[1]
            frames, known = _frames(ns0), live.scalars(ns0)
            if sheet not in frames:
                continue
            at = now.get(key, (None,))[0]
            name = label[1:] if label.startswith("$") else ""
            if not changed and typed != text:  # only the formula line was edited (or removed): the code is made from it
                if typed is None:
                    continue
                if label.startswith("$"):
                    expr = _module("formula").translate_value(typed, frames[sheet], sheet, frames, {k: v for k, v in known.items() if k != name})
                    new = f"{name} = {expr}"
                else:
                    expr = _module("formula").translate(typed, frames[sheet], sheet, frames, values=known, target=label)
                    *pre, tail_expr = expr.split("\n")
                    old_stmt = new_as[slot][0]
                    if not pre and re.match(rf"^{re.escape(sheet)}\.insert\(", old_stmt):
                        call = ast.parse(old_stmt).body[0].value
                        pos_src = ast.get_source_segment(old_stmt, call.args[0]) or "0"
                        new = f"{sheet}.insert({pos_src}, {lit(label)}, {tail_expr})"
                    else:
                        new = "\n".join([*pre, f"{sheet}[{lit(label)}] = {tail_expr}"])
                a, b = new_as[slot][1:]
                lines[a - 1] = new
                lines[a:b] = [None] * (b - a)
                continue
            if slot not in new_as or from_code is None:
                continue
            stmt = new_as[slot][0]
            try:  # `was`: the formula this code came from, so that a formula the code only writes differently comes back as typed
                found = from_code(stmt, frames[sheet], sheet, known, text)
            except Exception:
                found = None
            if found and not changed and typed == text:
                continue  # its own statement is the same and still says the formula; the edit was elsewhere
            if found:
                found = _in_style_of(text, found)
                line = live.marker(sheet, label, found)
                if at is None:
                    lines[new_as[slot][1] - 1] = line + "\n" + lines[new_as[slot][1] - 1]
                else:
                    lines[at] = line
            else:
                if at is not None:
                    lines[at] = None
                told.append(f'{name or label} is no longer a live {"value" if name else "formula"}: this code has no formula for it. It keeps '
                            f'the {"value" if name else "values"} the code gives.')
        return "\n".join(x for x in lines if x is not None), " ".join(told) or None

    def delete_step(self, sid: int) -> dict:
        with self._lock:
            i, doc = self._step_index(sid), self._doc
            steps, at = doc.steps[:i] + doc.steps[i + 1:], doc.at - (i < doc.at)
            head, ns = self._replay_changed(steps[:at], i, removed=True)
            notice = self._notice(doc.head[i + 1:], doc.head, head, i) if i < doc.at else None
            return self._commit(doc.moved(head + steps[at:], at), ns, notice=notice)

    # -- the timeline: a marker among the steps; what is before it is applied, what is after it waits

    def _plain(self, steps) -> None:
        for s in steps:
            if s.id in self._inputs or s.info or s.calc or s.code.startswith("# fx "):
                raise OpError("This step was made by an operation of the program, so it cannot be split or joined. Edit its code instead.")

    def _restep(self, doc: Doc, i: int, count: int, new: tuple) -> dict:
        """Replace the `count` steps from i by `new` (the same code in other pieces): one undo entry. The figures a script drew in
        the old steps are drawn again by the new ones."""
        old, at = doc.steps[i:i + count], doc.at
        steps = doc.steps[:i] + new + doc.steps[i + count:]
        at = at if at <= i else (i if at < i + count else at - count + len(new))
        ids, ran = {s.id for s in old}, i < doc.at
        figured = ran and any(c.code.startswith(_FIGURE) and int(c.code[len(_FIGURE):].split(" ", 1)[0]) in ids for c in doc.charts)
        self._grab = [] if figured else None
        try:
            head, ns = self._replay(steps[:at])
        except _StepFailed as e:
            raise OpError(f'Step {e.j + 1} ("{steps[e.j].label}") would stop working, so nothing was changed. {e.detail}') from None
        finally:
            drawn, self._grab = self._grab, None
        charts = doc.charts
        if figured:
            new_ids = {s.id for s in new}
            charts = tuple(c for c in charts if not (c.code.startswith(_FIGURE) and int(c.code[len(_FIGURE):].split(" ", 1)[0]) in ids))
            charts += self._figure_charts([(s, r) for s, r in drawn if s.id in new_ids])
        return self._commit(replace(doc, charts=charts).moved(self._unmerged(head + steps[at:]), at), ns)

    def step_split(self, sid: int, at: int | None = None) -> dict:
        """Cut a hand-written step into several, at its sections (or, with `at`, at that line only). The text is kept exactly."""
        with self._lock:
            i, doc = self._step_index(sid), self._doc
            step = doc.steps[i]
            self._plain([step])
            parts = split_code(step.code, at)
            if len(parts) < 2:
                raise OpError("There is only one part in this step, so there is nothing to split. Choose a line to split at.")
            new = tuple(Step(step.id if k == 0 else self._id(), label or _label(text), text, off=step.off) for k, (label, text) in enumerate(parts))
            return self._restep(doc, i, 1, new)

    def step_join(self, sid: int) -> dict:
        """Join a step with the next one into one step."""
        with self._lock:
            i, doc = self._step_index(sid), self._doc
            if i + 1 >= len(doc.steps):
                raise OpError("There is no step after this one to join it with.")
            a, b = doc.steps[i:i + 2]
            self._plain([a, b])
            if a.off != b.off:
                raise OpError("One of the two steps is off and the other is not. Switch both alike first.")
            if i + 1 == doc.at:
                raise OpError("The marker is between the two steps. Move it past both, or before both, first.")
            return self._restep(doc, i, 2, (Step(a.id, a.label, a.code + "\n" + b.code, off=a.off),))

    @staticmethod
    def _unmerged(steps: tuple) -> tuple:
        """The steps with no cell edit open for more edits: after the marker moved, the next edit is a step of its own."""
        return tuple(replace(s, merge=None) if s.merge else s for s in steps)

    def _at_end(self):
        if self._doc.at < len(self._doc.steps):
            raise OpError("Go to the end of the timeline first.")

    def _status(self, d: Doc, k: int) -> dict:
        s = d.steps[k]
        if s.off:
            return {"status": "off"}
        if k < d.at:
            return {"status": "done"}
        failed = self._failed.get(s.id)
        if failed and failed[0] == s.code:
            return {"status": "failed", "error": failed[1]}
        return {"status": "later"}

    def goto(self, to: int) -> dict:
        """Put the marker after the first `to` steps. Not an undo entry. Going forward runs the steps in between (snapshots
        are used when they exist); if one fails the marker stops before it and the reply says which."""
        with self._lock:
            doc = self._doc
            if isinstance(to, bool) or not isinstance(to, int) or not 0 <= to <= len(doc.steps):
                raise OpError("There is no such point in the timeline.")
            steps, stopped = doc.steps, None
            while True:
                try:
                    head, ns = self._replay(steps[:to])
                    break
                except _StepFailed as e:
                    step = steps[e.j]
                    self._failed[step.id] = (step.code, str(e))
                    stopped, to = {"id": step.id, "message": str(e)}, e.j
            for s in steps[:to]:
                self._failed.pop(s.id, None)
            now = doc.moved(self._unmerged(head + steps[to:]), to)
            prev = self._hist[self._pos]
            self._hist[self._pos] = now
            if self._edited and self._edited.base is prev:
                self._edited = self._edited._replace(base=now)
            self._set(now, ns, save=False)
            return {**self.state(), **({"stopped": stopped} if stopped else {})}

    def _reorder(self, doc: Doc, steps: tuple, at: int, lo: int, moved: bool) -> dict:
        """Commit `steps` with the marker after `at` of them. `lo`: the first place that changed."""
        try:
            head, ns = self._replay(steps[:at]) if moved else self._replay_changed(steps[:at], lo)
        except _StepFailed as e:  # only a move gets here: the others say it in their own words
            raise OpError(f'Step {e.j + 1} ("{steps[e.j].label}") would stop working, so nothing was moved. {e.detail}') from None
        notice = self._notice(doc.head[lo + 1:], doc.head, head, lo) if lo < doc.at else None
        notice = " ".join(x for x in (_lost(self._ns, ns), self._breaks(doc, steps, at), notice) if x) or None
        return self._commit(doc.moved(self._unmerged(head + steps[at:]), at), ns, notice=notice)

    @staticmethod
    def _breaks(doc: Doc, steps: tuple, at: int) -> str | None:
        """With the marker before the end, the steps after it are not run: say which of them read a name that only a later step makes
        now. A cheap look at the code, so it can miss things."""
        def names(s):
            try:
                tree = ast.parse(s.code)
            except SyntaxError:
                return set(), set()
            made = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
            return made, used

        def broken(order):
            seen, out = set(), {}
            for s in order:
                made, used = names(s)
                out[s.id] = {u for u in used - seen if u in later} if s.id in out_ids else set()
                seen |= made
            return out
        out_ids = {s.id for s in steps[at:]}
        later = {n for s in steps[at:] for n in names(s)[0]}
        old, new = broken(doc.steps), broken(steps)
        for s in steps[at:]:
            if new[s.id] - old.get(s.id, set()):
                return f'Step "{s.label}" comes after the marker and now uses {", ".join(sorted(new[s.id] - old.get(s.id, set())))} before the step that makes it, so it will fail when it runs.'
        return None

    def step_move(self, sid: int, to: int) -> dict:
        """Move a step to place `to` (0-based, counted without the step itself). It stays on its side of the marker, unless it
        is dropped across it."""
        with self._lock:
            i, doc = self._step_index(sid), self._doc
            if isinstance(to, bool) or not isinstance(to, int) or not 0 <= to < len(doc.steps):
                raise OpError("There is no such place in the timeline.")
            if to == i:
                return self.state()
            rest, c = doc.steps[:i] + doc.steps[i + 1:], doc.at
            m = c - (i < c)  # steps before the marker, not counting this one
            at = (m + 1 if to <= m else m) if i < c else (m if to >= m else m + 1)
            steps = rest[:to] + (doc.steps[i],) + rest[to:]
            return self._reorder(doc, steps, at, min(i, to), moved=True)

    def step_off(self, sid: int, off: bool) -> dict:
        """Switch a step off (skipped everywhere) or on again."""
        with self._lock:
            i, doc = self._step_index(sid), self._doc
            off = bool(off)
            if doc.steps[i].off == off:
                return self.state()
            steps = doc.steps[:i] + (replace(doc.steps[i], off=off),) + doc.steps[i + 1:]
            return self._reorder(doc, steps, doc.at, i, moved=False)

    def _settle(self) -> tuple[Doc, dict]:
        """The document with every step run, so each holds the code it would write now (recalculation lines follow the
        steps before them). A step that fails stops it: nothing should be written then."""
        doc = self._doc
        if doc.at == len(doc.steps):
            return doc, self._ns
        try:
            steps, ns = self._replay(doc.steps)
        except _StepFailed as e:
            raise OpError(f'Step {e.j + 1} ("{doc.steps[e.j].label}") does not run, so nothing was written. {e.detail}') from None
        if steps != doc.steps:
            prev = doc
            doc = self._hist[self._pos] = doc.moved(steps, doc.at)
            if self._edited and self._edited.base is prev:
                self._edited = self._edited._replace(base=doc)
        return doc, ns

    _POSITIONAL = re.compile(r"\.iloc\[|\.index\[|\.iat\[")
    _COMPARE_ROWS = 3_000_000  # above this many rows in the sheets a step touches, do not compare: warn instead

    @staticmethod
    def _with_rows(rows: pd.DataFrame) -> frozenset:
        """(label, what the row held before) - the same label over other content means another row was hit."""
        return frozenset(zip(rows.index, rows.astype(str).agg("\x1f".join, axis=1))) if len(rows) else frozenset()

    def _touched(self, before: dict, after: dict, names) -> dict | None:
        """sheet -> the row labels (and columns) a step changed, added or removed. None when that cannot be told cheaply."""
        out = {}
        for name in names:
            b, a = before.get(name), after.get(name)
            if not isinstance(b, pd.DataFrame) and not isinstance(a, pd.DataFrame):
                continue
            if not (isinstance(b, pd.DataFrame) and isinstance(a, pd.DataFrame)):
                out[name] = "made or removed"
                continue
            if len(b) + len(a) > self._COMPARE_ROWS or not (b.index.is_unique and a.index.is_unique):
                return None
            try:
                same_cols = [c for c in b.columns if c in a.columns and (b.columns == c).sum() == 1 == (a.columns == c).sum()]
                both = b.index.intersection(a.index, sort=False)
                x, y = b.loc[both, same_cols], a.loc[both, same_cols]
                diff = ~((x == y) | (x.isna() & y.isna())).all(axis=1)
                out[name] = (frozenset(b.index.difference(a.index)), frozenset(a.index.difference(b.index)),
                             self._with_rows(x[np.asarray(diff)]), frozenset(map(str, b.columns)) ^ frozenset(map(str, a.columns)))
            except Exception:
                return None
        return out

    def _moved(self, old: tuple, new: tuple, i: int) -> tuple[str | None, bool]:
        """(warning, checked): the first later step that works by position (iloc, .index[...]) and now touches other rows than it
        did before; `checked` is true when every such step was compared and none moved."""
        ids = {s.id for s in new}
        for k, s in enumerate(old[i + 1:], i + 1):
            if s.id not in ids or not self._POSITIONAL.search(self._body(s)):
                continue
            n = next(j for j, x in enumerate(new) if x.id == s.id)
            names = [s.info.sheet] if s.info and s.info.sheet else None
            try:
                runs = [self._replay(steps[:m])[1] for steps, m in ((old, k), (old, k + 1), (new, n), (new, n + 1))]
            except OpError:
                return None, False
            if all(set(_frames(a)) == set(_frames(b)) and all(same.equal_frames(a[n], b[n]) for n in _frames(a)) for a, b in (runs[::2], runs[1::2])):
                continue  # it got and gave the very same data
            pool = names or sorted({*_frames(runs[0]), *_frames(runs[1]), *_frames(runs[2]), *_frames(runs[3])})
            was, now = self._touched(runs[0], runs[1], pool), self._touched(runs[2], runs[3], pool)
            if was is None or now is None:
                return f'"{s.label}" works by position, and rows may have moved because of this change. Check it, or undo.', False
            if was != now:
                return f'"{s.label}" works by position, so after this change it touches other rows than before. Check it, or undo.', False
        return None, True

    _UNSEEDED = re.compile(r"np\.random\.(?!seed\b|RandomState\b|default_rng\b)\w+\(|default_rng\(\s*\)|(?<![\w.])random\.(?!seed\b)\w+\("
                           r"|\.sample\((?![^)]*random_state)")
    _SEED = re.compile(r"\.seed\(|RandomState\(\s*\d|default_rng\(\s*[^\s)]")

    def _unseeded(self, rerun: tuple, i: int) -> str | None:
        """A notice for the first step that runs again and draws random numbers without a seed (a text check, no more)."""
        for k, s in enumerate(rerun, i + 1):
            code = "\n".join(x for x in self._body(s).splitlines() if not x.lstrip().startswith("#"))
            if self._UNSEEDED.search(code) and not self._SEED.search(code):
                return (f'Step {k} ("{s.label}") uses random numbers without a seed, so its values changed when the steps ran again. '
                        "Add a seed, such as np.random.seed(0) or random_state=0, to keep them.")
        return None

    def _notice(self, later: tuple, old: tuple = (), new: tuple = (), i: int = 0) -> str | None:
        """A warning for when a middle step changed and later steps may now land on other rows."""
        compared = False
        if old:
            moved, compared = self._moved(old, new, i)
            if moved:
                return moved
            unseeded = self._unseeded(new[i:], i + (len(old) > len(new)))
            if unseeded:
                return unseeded
        renumbers = re.compile(r"ignore_index\s*=\s*True|reset_index\(|\.index\s*=")
        by_label = re.compile(r"\.loc\[")
        by_place = re.compile(r"\.iloc\[")
        edits = {"set_cells", "fill_down", "fill"}

        def edited(step, pattern):
            return bool(pattern.search(step.code)) and bool(step.info and step.info.op in edits or "] =" in step.code)

        for r, step in enumerate(later):
            if (step.info and step.info.op in ("reset_index", "insert_rows")) or renumbers.search(step.code):
                if any(edited(t, by_label) for t in later[r + 1:]):
                    return "Rows were renumbered after this step, so later cell edits may now sit on other rows. Check them, or undo."
        if not compared and any(edited(t, by_place) for t in later):
            return "Later cell edits address rows by position, and rows may have moved because of this change. Check them, or undo."
        return None

    def _paths(self, p: Path) -> tuple:
        """(as written in code, absolute) for a data file, when the two differ."""
        rel = loaders.shown(p, self.cwd)
        return ((rel, str(p)),) if rel != str(p) else ()

    def save_data(self, sheet: str, path: str, overwrite: bool = False, options: dict | None = None, confirm_part: bool = False) -> dict:
        with self._lock:
            self._at_end()
            df, p = self._frame(sheet), self._path(path)
            code = loaders.save_code(sheet, df, p, self.cwd, options)
            if p.is_dir():
                raise OpError(f"{p.name} is a folder. Add a file name.")
            if not p.parent.is_dir():
                raise OpError(f"The folder {p.parent} does not exist.")
            part = self._file_part(sheet)
            if part and not confirm_part:
                self._ask_part(part, p)
            if p.exists() and not overwrite:
                raise Exists(f"{p.name} already exists.")
            if p.suffix.lower() == ".xlsx" and (len(df) + 1 > XLSX_ROWS or df.shape[1] + (not loaders.row_numbers_only(df)) > XLSX_COLS):
                raise OpError(f"An xlsx file holds at most {XLSX_ROWS:,} rows and {XLSX_COLS:,} columns, and {sheet} has "
                              f"{len(df):,} rows and {df.shape[1]:,} columns. Save it as .csv or .parquet instead.")
            self._write_safely(df, p, code, ours=True)
            doc = self._doc
            return self._commit(replace(doc, saves=doc.saves + (Save(f"Save {sheet} to {p.name}", code, self._paths(p)),)), self._ns,
                                notice=" ".join(x for x in (loaders.save_notice(df, p.suffix.lower()), _only_part(part)) if x) or None)

    def _ask_part(self, part: dict, target: Path):
        """A sheet that holds only a part of its file is saved only when that was said first (and said again, more strongly, when the
        file to write is the file the part came from: it would be replaced by the part)."""
        words = self._part_words(part)
        try:
            same = target.exists() and part["path"].exists() and os.path.samefile(target, part["path"])
        except OSError:
            same = False
        if same:
            raise Large(f"Saving here would replace {part['name']} itself with {words}. The rest of the file would be lost. "
                        "Choose another name, or load all rows first.", part=True, replace_source=True, loaded=part["loaded"], total=part["total"])
        raise Large(f"This sheet holds {words}. Only these rows are saved. Load all rows first to save the whole file.",
                    part=True, replace_source=False, loaded=part["loaded"], total=part["total"])

    def export_xlsx(self, path: str, overwrite: bool = False, sheets: list | None = None, charts: str = "excel", steps: bool = True,
                    summary: bool = False, split: bool = False) -> dict:
        """The document as one Excel file (see report.py). Recorded among the saves."""
        return _module("report").export(self, path, overwrite, sheets, charts, steps, summary, split, write=True)

    def export_xlsx_check(self, path: str, overwrite: bool = False, sheets: list | None = None, charts: str = "excel", steps: bool = True,
                          summary: bool = False, split: bool = False) -> dict:
        """What `export_xlsx` would put in the file and change on the way, and what it would refuse. Writes nothing."""
        return _module("report").export(self, path, overwrite, sheets, charts, steps, summary, split, write=False)

    _ASIDE_LIMIT = 200 << 20  # an older file up to this size is copied aside while saving, to be put back if the save fails

    @staticmethod
    def _bad_column(df: pd.DataFrame, ext: str):
        """The first column the file type cannot hold, found by trying them one by one. Only used after a failure."""
        write = {".xlsx": lambda f, b: f.to_excel(b), ".parquet": lambda f, b: f.to_parquet(b),
                 ".json": lambda f, b: f.to_json(b, orient="records")}.get(ext)
        if write is None:
            return None, None
        for j, c in enumerate(df.columns):
            try:
                write(df.iloc[:, [j]], io.StringIO() if ext == ".json" else io.BytesIO())
            except Exception:
                return j, c
        return None, None

    def _save_words(self, df: pd.DataFrame, ext: str, error: str) -> str:
        """A failed save in plain words: which column, and what to do about it."""
        if ext == ".csv" and "encode" in error:  # a letter the chosen encoding does not have
            return "Some text in the sheet cannot be written in this encoding (cp1252 has no letters beyond Western European ones). Save it as utf-8 instead."
        j, c = self._bad_column(df, ext)
        if j is None:
            return f"Could not save the file: {error}"
        dtype = df.dtypes.iloc[j]
        if "complex" in str(dtype):
            return f'Column "{c}" holds complex numbers, which {ext} files cannot hold. Convert it to text first, or save as .csv.'
        if ext == ".parquet" and dtype == object:
            return (f'Column "{c}" mixes different kinds of values (such as numbers and text), which parquet cannot hold. '
                    "Make them all text or all numbers first, or save as .csv.")
        return f'Column "{c}" ({dtype}) cannot be saved as {ext}: {error} Change or remove it first, or save as .csv.'

    def _write_quickly(self, df: pd.DataFrame, p: Path) -> bool:
        """The .xlsx file written by xlsxsave, in the thread that can be stopped. False: it does not handle this frame (or fails: the
        code then runs and says why in its own words), and the file is to be written by the code."""
        from . import xlsxsave
        plain = loaders.row_numbers_only(df)
        try:
            return self._guard.run(lambda: xlsxsave.save(df, p, index=not plain, text_formulas=loaders._has_formula_text(df)))
        except Stopped:
            raise
        except Exception:
            return False

    def _write_safely(self, df: pd.DataFrame, p: Path, code: str, ours: bool = False):
        """Run the code that writes the file. A failed save leaves no half-written file: a new file is removed again, and an
        older one that is being overwritten is put back (when it is up to 200 MB; a bigger one cannot be kept aside).
        `ours`: the code is exactly what the app made (not edited), so an .xlsx file can be written without running it, quicker,
        when xlsxsave handles the frame; it is the same file the code gives. Else the code runs."""
        ext = p.suffix.lower()
        if ext == ".xlsx":
            tz = next((c for j, c in enumerate(df.columns) if isinstance(df.dtypes.iloc[j], pd.DatetimeTZDtype)), None)
            if tz is not None:
                raise OpError(f'Column "{tz}" has a time zone, which Excel files cannot hold. Remove the time zone first '
                              "(for example with a formula that drops it), or save as .csv or .parquet.")
        existed, aside = p.exists(), None
        try:
            if existed and p.is_file() and p.stat().st_size <= self._ASIDE_LIMIT:
                fd, aside = tempfile.mkstemp(dir=p.parent, prefix=".bamboosheet-", suffix=".old")
                os.close(fd)
                shutil.copyfile(p, aside)
        except OSError:
            if aside:
                Path(aside).unlink(missing_ok=True)
            aside = None
        try:
            from . import xlsxfast
            if not (ours and ext == ".xlsx" and self._write_quickly(df, p)):
                with xlsxfast.faster_cells() if ext == ".xlsx" else contextlib.nullcontext():  # to_excel writes the same file, quicker
                    self._exec(_clone(self._ns), code)
        except BaseException as e:
            if aside:
                os.replace(aside, p)
                aside = None
            elif not existed:
                p.unlink(missing_ok=True)
            if isinstance(e, Stopped) or not isinstance(e, OpError):
                raise
            raise OpError(self._save_words(df, ext, str(e))) from None
        finally:
            if aside:
                Path(aside).unlink(missing_ok=True)

    # -- charts

    def _remember(self, tip: bytes, code: str, drawn, theme: str = "light"):
        self._images[(tip, code) if theme == "light" else (tip, code, theme)] = drawn
        while len(self._images) > 32:
            self._images.popitem(last=False)

    def _render(self, code: str, ours: bool = False, theme: str = "light", patch=None) -> tuple[str, str]:
        """(image, figure title) of chart code on the current data. Cached until data or code changes. `patch`: what a chart of the
        whole file read from the file (its frames replace the sheet's)."""
        if patch is not None:
            return self._render_patched(code, ours, theme, patch)
        if code.startswith(_FIGURE):
            if code not in self._fig_images:
                raise OpError("This figure was drawn by a step of the script, and that step has not run in this session.")
            return self._fig_images[code]
        dark = _theme(theme)
        key = (self._tip, code, "dark") if dark else (self._tip, code)
        if key not in self._images:
            ran = self._exec(_clone(self._ns), _clean(code), render=True, notes=not ours, dark=dark)
            if not ran.figs:
                raise OpError("This code did not draw a figure. Draw one with plt.plot(...) or ax.plot(...).")
            self._remember(self._tip, code, (ran.image, ran.title), "dark" if dark else "light")
        self._images.move_to_end(key)
        return self._images[key]

    # -- charts of the whole file (a sheet that holds only the first rows of a big file)

    def _file_data(self, params) -> types.SimpleNamespace | None:
        """For a chart with `from_file`: {params, frames, patch, prefix, rows}. `frames` has the sheet with only what the chart uses
        (the columns it names with all rows of the file, or the rows it names with all columns), `patch` is the same for running the
        chart, `prefix` the lines that read it from the file, so that the code of the chart runs alone. What was read is kept, so a new
        setting reads nothing again. The file is read without the lock; `stop` ends the reading. None for any other chart."""
        if not isinstance(params, dict) or not params.get("from_file"):
            return None
        sheet = params.get("sheet")
        with self._lock:
            src = self._disk_source(sheet) if isinstance(sheet, str) else "There is no sheet called that."
            if isinstance(src, str):
                raise OpError(f"{src} A chart of the whole file needs the sheet to be just the first rows of the file. Load all rows of "
                              "the file instead, or draw the chart without 'whole file'.")
            _, p, opts = src
            n_cols = self._ns[sheet].shape[1]
        token = self._cread = object()

        def stopped():
            return self._cread is not token

        columns_only = not (params.get("x_row") is not None or params.get("row") is not None or params.get("rows") is not None)
        d, loaded = self._disk(sheet, start=not columns_only)
        if d.changed():
            raise OpError("The file has changed on disk since it was opened. Open it again to chart it.")
        shown = loaders.shown(p, self.cwd)
        rows_asked = params.get("row") if params.get("row") is not None else params.get("rows")
        by_rows = params.get("x_row") is not None or rows_asked is not None
        key = (str(p), d.size, d.mtime)
        with self._lock:
            store = self._file_cache.setdefault(key, {})
            self._file_cache.move_to_end(key)
            while len(self._file_cache) > 4:
                self._file_cache.popitem(last=False)
        try:
            data = self._file_rows(params, d, p, shown, store, stopped, n_cols) if by_rows else self._file_columns(params, d, p, shown, store, stopped, n_cols)
        except InterruptedError:
            raise Stopped("Stopped.") from None
        except MemoryError:
            raise OpError("These columns of the whole file do not fit in memory. Choose fewer columns, or load only some rows.") from None
        except (OpError, KeyboardInterrupt):
            raise
        except OSError as e:
            raise OpError(f"The file could not be read: {e.strerror or e}") from None
        except Exception as e:
            raise OpError(f"Reading the whole file failed: {loaders._first_line(e)}") from None
        data.token = hashlib.sha1(repr((key, data.cols if hasattr(data, "cols") else data.rowset)).encode()).hexdigest()[:12]
        return data

    @staticmethod
    def _ints(v) -> list:
        raw = [] if v is None else v if isinstance(v, (list, tuple)) else [v]
        return [c for c in raw if isinstance(c, int) and not isinstance(c, bool)]

    def _chart_frame_name(self, sheet: str) -> str:
        """The name the chart's own frame has in its code: `fibre_all`, never one a sheet or a value of the document already has."""
        with self._lock:
            taken = set(self._ns)
        name, n = f"{sheet}_all", 2
        while name in taken:
            name, n = f"{sheet}_all{n}", n + 1
        return name

    def _file_columns(self, params, d, p, shown, store, stopped, n_cols):
        sheet = self._chart_frame_name(params["sheet"])
        wanted = list(dict.fromkeys([*self._ints(params.get("x")), *self._ints(params.get("y")), *self._ints(params.get("group")),
                                     *self._ints(params.get("error_cols"))]))
        bad = [c for c in wanted if not 0 <= c < n_cols]
        if bad:
            raise OpError(f"Column {bad[0]} does not exist. The sheet has {n_cols} columns.")
        if not wanted:
            raise OpError("Choose the columns the chart uses first.")
        cols = sorted(wanted)
        new = {c: i for i, c in enumerate(cols)}
        missing = [c for c in cols if ("c", c) not in store]
        if missing:
            names = [d.columns[c] for c in missing]
            if getattr(d, "kind", "") == "table" or d.avg >= disk.WIDE:
                part = d.read_columns(missing, stopped, limit=1 << 31)
            else:
                part = self._pandas_columns(d, p, names, stopped)
            for i, c in enumerate(missing):
                store[("c", c)] = part.iloc[:, i].reset_index(drop=True)
        frame = pd.concat([store[("c", c)] for c in cols], axis=1)
        frame.columns = [d.columns[c] for c in cols]
        bp = {**params, "sheet": sheet}
        for k in ("x", "group"):
            if isinstance(bp.get(k), int) and not isinstance(bp.get(k), bool):
                bp[k] = new[bp[k]]
        for k in ("y", "error_cols"):
            if bp.get(k) is not None:
                bp[k] = [new[c] for c in self._ints(bp[k])]
        names = [d.columns[c] for c in cols]
        if getattr(d, "kind", "") == "table":
            ext = p.suffix.lower()
            read = (f"pd.read_{ext[1:]}({lit(shown)}, columns={lit([str(n) for n in names])})")
            lines = [f"{sheet} = {read}"]
        else:
            args = loaders.file_read_args(d.args, names)
            lines = [loaders._call(f"{sheet} = pd.read_csv({lit(shown)}", args),
                     *loaders._after_code(sheet, [(c, k) for c, k in d.after if c in names])]
        prefix = "# the whole file, only the columns this chart uses\n" + "\n".join(lines) + "\n\n"
        return types.SimpleNamespace(params=bp, frames={sheet: frame}, patch={sheet: frame}, prefix=prefix, cols=tuple(cols), rows=len(frame))

    def _pandas_columns(self, d, p, names, stopped) -> pd.DataFrame:
        args = loaders.file_read_args(d.args, names)
        args["chunksize"] = int(min(200_000, max(500, (48 << 20) // max(d.avg, 1))))  # about 48 MB of text a chunk, however wide
        parts = []
        for chunk in pd.read_csv(p, **args):
            if stopped():
                raise InterruptedError
            parts.append(chunk)
        out = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame({n: [] for n in names})
        return loaders._after_do(out, [(c, k) for c, k in d.after if c in names])

    def _file_rows(self, params, d, p, shown, store, stopped, n_cols):
        sheet = self._chart_frame_name(params["sheet"])
        original = params["sheet"]
        if getattr(d, "kind", "") != "text":
            raise OpError("Rows of the whole file can be drawn from text files. Load all rows of this file to draw them.")
        raw = params.get("row") if params.get("row") is not None else params.get("rows")
        asked = self._ints(raw)
        xr = params.get("x_row") if isinstance(params.get("x_row"), int) and not isinstance(params.get("x_row"), bool) else None
        rows = sorted(set(asked) | ({xr} if xr is not None else set()))
        if not rows or rows[0] < 0:
            raise OpError("Choose the rows to draw.")
        if not isinstance(d.skip, int):
            raise OpError("This file has single lines left out, so its rows cannot be read one by one.")
        if ("q", rows[-1]) not in store:
            if loaders._lines_not_rows(p, d.skip, d.skip + int(bool(d.header)) + rows[-1] + 1, d.sep):
                raise OpError("This file has blank lines or quoted text with line breaks before these rows, so its lines are not its rows. "
                              "Load all rows of the file to draw them.")
            store[("q", rows[-1])] = True
        for r in rows:
            if ("r", r) not in store:
                store[("r", r)] = d.row_parts(r, stopped)
        frame = d.assemble([store[("r", r)] for r in rows], [r + 1 for r in rows])
        new = {r: i for i, r in enumerate(rows)}
        bp = {**params, "sheet": sheet, "row_labels": "index"}
        bp.pop("rows", None)
        if raw is not None:
            bp["row"] = [new[r] for r in asked]
        if xr is not None:
            bp["x_row"] = new[xr]
        if not isinstance(bp.get("notes"), dict):
            with self._lock:
                notes = self._notes_of(original)
            if notes:
                bp["notes"] = notes
        head = d.skip + int(bool(d.header))
        lines_at = {head - 1 + 1 + r for r in rows} if False else {d.skip + int(bool(d.header)) + r for r in rows}
        args = {k: v for k, v in d.args.items() if k not in ("nrows", "chunksize", "skiprows")}
        keep_header = f"i != {d.skip} and " if d.header else ""
        body = loaders._call(f"{sheet} = pd.read_csv({lit(shown)}", args)
        read = body[:-1] + f", skiprows=lambda i: {keep_header}i not in {{{', '.join(map(str, sorted(lines_at)))}}})"
        lines = [read, f"{sheet}.index = {lit([r + 1 for r in rows])}", *loaders._after_code(sheet, list(d.after))]
        prefix = "# the whole file, only the rows this chart uses (the row numbers are as the grid shows them)\n" + "\n".join(lines) + "\n\n"
        return types.SimpleNamespace(params=bp, frames={sheet: frame}, patch={sheet: frame}, prefix=prefix, rowset=tuple(rows), rows=len(frame))

    def _build_chart(self, params: dict, data=None, adapt: bool = True):
        """The chart as the page asked for it: (generated chart, code to show and keep, namespace additions to run it with)."""
        charts = _module("charts")
        if data is None:
            params = dict(params or {})
            if not isinstance(params.get("notes"), dict) and isinstance(params.get("sheet"), str):
                notes = self._notes_of(params["sheet"])
                if notes:
                    params["notes"] = notes
            g = charts.build(params, self._frames())
            return g, g.code, None
        g = charts.build(data.params, data.frames)
        note = f"Read from the whole file: {data.rows:,} {'row' if data.rows == 1 else 'rows'}."
        g = replace(g, drawn=" ".join(t for t in (g.drawn, note) if t))
        return g, data.prefix + g.code, data

    def _run_data(self, code: str, data, params=None):
        """(code to run, patch) for kept chart code: what the file gives is already in memory, so its first lines are not run."""
        if data is not None and code.startswith(data.prefix):
            return code[len(data.prefix):], data
        return code, None

    def _render_patched(self, code: str, ours: bool, theme: str, patch) -> tuple[str, str]:
        dark = _theme(theme)
        tip = self._tip + patch.token.encode()
        key = (tip, code, "dark") if dark else (tip, code)
        if key not in self._images:
            ns = _clone(self._ns)
            ns.update({k: v.copy(deep=False) for k, v in patch.patch.items()})
            ran = self._exec(ns, _clean(code), render=True, notes=not ours, dark=dark)
            if not ran.figs:
                raise OpError("This code did not draw a figure. Draw one with plt.plot(...) or ax.plot(...).")
            self._remember(tip, code, (ran.image, ran.title), "dark" if dark else "light")
        self._images.move_to_end(key)
        return self._images[key]

    def preview_chart(self, params: dict, theme: str = "light") -> dict:
        data = self._file_data(params)
        with self._lock:
            g, code, extra = self._build_chart(params, data)
            run, patch = self._run_data(code, extra)
            return {"code": code, "image": self._render(run, True, theme, patch)[0], "drawn": g.drawn, "log_hint": list(g.log_hint) if g.log_hint else None,
                    "sample": copy.deepcopy(g.sample)}

    def add_chart(self, params: dict) -> dict:
        data = self._file_data(params)
        with self._lock:
            self._at_end()
            g, code, extra = self._build_chart(params, data)
            run, patch = self._run_data(code, extra)
            self._render(run, True, "light", patch)  # a chart that cannot draw is not added
            doc = self._doc
            chart = Chart(self._id(), g.label, code, copy.deepcopy(params), tuple(g.log_hint or ()) or None, g.drawn, copy.deepcopy(g.sample))
            return self._commit(replace(doc, charts=doc.charts + (chart,)), self._ns)

    def _chart_index(self, cid: int) -> int:
        for i, c in enumerate(self._doc.charts):
            if c.id == cid:
                return i
        raise OpError("That chart no longer exists.")

    def _swap_chart(self, i: int, chart: Chart) -> dict:
        doc = self._doc
        return self._commit(replace(doc, charts=doc.charts[:i] + (chart,) + doc.charts[i + 1:]), self._ns)

    def edit_chart(self, cid: int, code: str) -> dict:
        """Hand-edited chart code: the params are gone and the label follows the figure's title."""
        with self._lock:
            self._at_end()
            i, code = self._chart_index(cid), _clean(code)
            title = self._render(code)[1]
            return self._swap_chart(i, Chart(cid, title or self._doc.charts[i].label, code, None))

    def update_chart(self, cid: int, params: dict) -> dict:
        """Rebuild a chart from new dialog params."""
        data = self._file_data(params)
        with self._lock:
            self._at_end()
            i = self._chart_index(cid)
            g, code, extra = self._build_chart(params, data)
            run, patch = self._run_data(code, extra)
            self._render(run, True, "light", patch)
            return self._swap_chart(i, Chart(cid, g.label, code, copy.deepcopy(params), tuple(g.log_hint or ()) or None, g.drawn, copy.deepcopy(g.sample)))

    def delete_chart(self, cid: int) -> dict:
        with self._lock:
            i, doc = self._chart_index(cid), self._doc
            return self._commit(replace(doc, charts=doc.charts[:i] + doc.charts[i + 1:]), self._ns)

    def render_chart(self, cid: int, theme: str = "light") -> dict:
        with self._lock:
            try:
                known = self._doc.charts[self._chart_index(cid)].params
            except OpError:
                known = None  # reported below, as before
        data = None
        if isinstance(known, dict) and known.get("from_file"):
            try:
                data = self._file_data(known)  # kept from the first time: nothing is read again
            except Stopped:
                raise
            except OpError:
                data = None  # the sheet changed: the chart's own first lines read what it needs
        with self._lock:
            _theme(theme)
            try:
                chart = self._doc.charts[self._chart_index(cid)]
                run, patch = self._run_data(chart.code, data)
                self._chart_last[cid, theme] = image = self._render(run, chart.params is not None, theme, patch)[0]
                return {"image": image}
            except Stopped:
                raise
            except OpError as e:
                if self._doc.at < len(self._doc.steps):  # the marker is earlier: what the chart reads may not exist yet
                    last = self._chart_last.get((cid, theme))
                    return {"image": last, "stale": True} if last else {"error": "This chart belongs to the end of the timeline."}
                return {"error": str(e)}

    # -- reading data

    def rows(self, sheet: str, start: int, count: int, c0: int | None = None, c1: int | None = None) -> dict:
        with self._lock:
            return {"rev": self.rev, **grid.rows(self._frame(sheet), start, count, c0, c1)}

    def _frame_before(self, sheet: str, before_step: int | None) -> pd.DataFrame:
        """The sheet as the document had it just before a step (or now, without one)."""
        if before_step is None:
            return self._frame(sheet)
        i = self._step_index(before_step)
        _, ns = self._replay(self._doc.steps[:i])
        df = ns.get(sheet)
        if not isinstance(df, pd.DataFrame):
            raise OpError(f"There was no sheet called {sheet} before that step.")
        return df

    def profile(self, sheet: str, cols: list, before_step: int | None = None) -> dict:
        with self._lock:
            df = self._frame_before(sheet, before_step)
            bad = [c for c in cols if not isinstance(c, int) or not 0 <= c < df.shape[1]]
            if bad:
                raise OpError(f"There is no column {bad[0]}.")
            return {"rev": self.rev, "profiles": grid.profiles(df, cols)}

    def join_check(self, sheet: str, params: dict) -> dict:
        """How a join would match, without doing it: rows of the left sheet with a partner, without one, rows of the other sheet
        nobody uses, and whether a key repeats in the other sheet (the left rows would be repeated)."""
        with self._lock:
            left = self._frame(sheet)
            other = params.get("other")
            right = self._ns.get(other) if isinstance(other, str) else None
            if not isinstance(right, pd.DataFrame):
                raise OpError(f'There is no sheet called "{other}".')
            lon, ron = params.get("left_on"), params.get("right_on")
            if not (isinstance(lon, list) and isinstance(ron, list) and lon and len(lon) == len(ron)):
                raise OpError("Choose the same number of columns to match in both sheets.")
            for frame, cols in ((left, lon), (right, ron)):
                for c in cols:
                    if not isinstance(c, int) or isinstance(c, bool) or not 0 <= c < frame.shape[1]:
                        raise OpError(f"There is no column {c}.")
            match = params.get("match", "exact")
            if match not in ("exact", "next_smaller", "next_larger"):
                raise OpError('"match" must be exact, next_smaller or next_larger.')
            lk, rk = (pd.MultiIndex.from_arrays([f.iloc[:, c] for c in cols]) if len(cols) > 1 else pd.Index(f.iloc[:, cols[0]])
                      for f, cols in ((left, lon), (right, ron)))
            if match == "exact":  # a blank key matches nothing (a join of two sheets with blank keys leaves them apart, a lookup always did)
                lgap, rgap = (np.asarray(f.iloc[:, cols].isna().any(axis=1)) for f, cols in ((left, lon), (right, ron)))
                hit, used = np.asarray(lk.isin(rk)) & ~lgap, np.asarray(rk.isin(lk)) & ~rgap
            else:  # a look-up with a closest match: the nearest key below (or above) is the partner
                if len(lon) > 1:
                    raise OpError("A closest match works with one key column.")
                hit, used = self._closest(lk, rk, match == "next_smaller")
            repeats = bool((np.asarray(rk.duplicated(keep=False)) & used).any())
            return {"matched": int(hit.sum()), "left_only": int((~hit).sum()), "right_only": int((~used).sum()),
                    "repeats_left_rows": repeats, "left_rows": len(left), "right_rows": len(right)}

    @staticmethod
    def _closest(lk: pd.Index, rk: pd.Index, below: bool) -> tuple:
        """(left rows that find a key at or below / above, right rows whose key is the partner of some left row)."""
        try:
            keys = pd.Index(rk.dropna().unique()).sort_values()
            where = keys.get_indexer(lk, method="ffill" if below else "bfill")
            where = np.where(np.asarray(lk.isna()), -1, where)  # a blank key finds nothing
            hit = where >= 0
            chosen = pd.Index(keys[np.unique(where[hit])])
            return hit, np.asarray(rk.isin(chosen))
        except TypeError:
            raise OpError("The keys cannot be put in order. Use numbers, dates or text in both sheets.") from None

    def overview(self, sheet: str) -> dict:
        """Per column: missing, distinct, memory; and the groups of columns that are missing in exactly the same rows."""
        with self._lock:
            df = self._frame(sheet)
            mem = df.memory_usage(deep=True, index=False)
            cols, masks = [], {}
            for j in range(df.shape[1]):
                s = df.iloc[:, j]
                gone = s.isna()
                n = int(gone.sum())
                try:
                    distinct = int(s.nunique(dropna=True))
                except TypeError:  # unhashable cells (lists)
                    distinct = int(s.astype(str).nunique())
                cols.append({"col": j, "name": str(df.columns[j]), "missing": n, "distinct": distinct, "memory": int(mem.iloc[j])})
                if 0 < n:
                    key = (n, hashlib.blake2b(np.packbits(gone.to_numpy()).tobytes(), digest_size=16).digest())
                    masks.setdefault(key, []).append(j)
            return {"rows": len(df), "memory": int(sum(c["memory"] for c in cols)), "columns": cols,
                    "missing_together": [g for g in masks.values() if len(g) > 1]}

    def _ranges(self, sheet, box, ranges):
        df = self._frame(sheet)
        if ranges is None:
            r0, r1, c0, c1 = box
            return df, [(min(r0, r1), max(r0, r1), min(c0, c1), max(c0, c1))]
        try:
            return df, [tuple(int(r[k]) for k in ("row0", "row1", "col0", "col1")) for r in ranges]
        except (KeyError, TypeError, ValueError):
            raise OpError('Each range needs "row0", "row1", "col0" and "col1" as whole numbers.') from None

    def stats(self, sheet, r0=0, r1=0, c0=0, c1=0, ranges=None) -> dict:
        with self._lock:
            df, rs = self._ranges(sheet, (r0, r1, c0, c1), ranges)
            return grid.stats(df, 0, 0, 0, 0, rs)

    def copy(self, sheet, r0=0, r1=0, c0=0, c1=0, ranges=None) -> dict:
        with self._lock:
            df, rs = self._ranges(sheet, (r0, r1, c0, c1), ranges)
            return {"text": grid.copy_text(df, 0, 0, 0, 0, rs)}

    # -- files

    def ls(self, path: str | None = None) -> dict:
        with self._lock:
            if path == DRIVES:
                drives = _drives()
                if not drives:
                    raise OpError("There are no drives to list on this system.")
                return {"path": DRIVES, "parent": None, "drives": True,
                        "entries": [{"name": d, "path": d, "dir": True, "size": None, "openable": False} for d in drives]}
            p = self._path(path) if path else self.cwd
            if p.is_file():
                p = p.parent
            if not p.is_dir():
                raise OpError(f"There is no folder {p}.")
            openable = {*loaders.EXTENSIONS, ".py", ".ipynb"}
            entries = []
            try:
                items = sorted(os.scandir(p), key=lambda e: (not e.is_dir(), e.name.lower()))
            except OSError as e:
                raise OpError(f"Cannot read {p}: {e.strerror or e}") from None
            for e in items:
                if e.name.startswith("."):
                    continue
                try:
                    is_dir = e.is_dir()
                    size = None if is_dir else e.stat().st_size
                except OSError:
                    continue
                entries.append({"name": e.name, "path": e.path, "dir": is_dir, "size": size,
                                "openable": not is_dir and Path(e.name).suffix.lower() in openable})
            parent = str(p.parent) if p.parent != p else (DRIVES if _drives() else None)  # above a drive root: the drives
            return {"path": str(p), "parent": parent, "entries": entries[:5000]}

    def open(self, path: str, replace_doc: bool = False, columns: list | None = None, nrows: int | None = None,
             force: bool = False, split: bool = True, options: dict | None = None, ask: bool = False) -> dict:
        with self._lock:
            p = self._path(path)
            if p.suffix.lower() in (".py", ".ipynb"):
                return self.load_script(p, split=split)
            if options is not None and not isinstance(options, dict):
                raise OpError("The import settings must be an object.")
            if ask and not options:
                self._ask_unusual(p)  # before the memory check: the settings may well make the file smaller
            if columns is not None and not (isinstance(columns, list) and columns and all(isinstance(c, str) for c in columns)):
                raise OpError("Choose at least one column to open.")
            if nrows is not None and (not isinstance(nrows, int) or isinstance(nrows, bool) or nrows < 1):
                raise OpError("The number of rows must be a whole number above 0.")
            opts = {**(options or {}), **({"columns": columns} if columns is not None else {}), **({"nrows": nrows} if nrows is not None else {})}
            if not opts.get("nrows") and not opts.get("all") and not opts.get("rows") and not opts.get("keep_rows"):
                first = self._first_rows(p, opts)  # a big file: its first rows are loaded, the rest is looked at from disk
                if first:
                    opts["nrows"] = first
                    force = True
            opts.pop("all", None)
            opts.pop("sheet", None)  # only the preview looks at one sheet
            if not force:
                self._fits(p, opts.get("columns"), opts.get("nrows"))
            doc = self._doc if not replace_doc else Doc()
            frames = {} if replace_doc else _frames(self._ns)
            report: dict = {}
            gens = self._reading(p, lambda: loaders.open_code(p, frames, self.cwd, report, **opts,
                                                              again=any(lit(loaders.shown(Path(p), self.cwd)) in x.code for x in self._doc.steps)))
            base = _new_ns()
            settings = {"path": str(p), "options": copy.deepcopy(opts)}  # what the load step is made from: Edit opens the window with it
            steps, ns = self._apply(gens, doc.head, base if replace_doc else self._ns, "open", None, settings, paths=self._paths(p))
            if replace_doc:
                self.title = p.name
                self._forget_modules()
                self._script, self._base, self._edited = None, base, None
                self._views.clear()
                self._xrows.clear()
                self._failed.clear()
            out = self._commit(doc.with_head(steps), ns, gens[0].select, _import_notice(report))
            out["ambiguous_dates"] = report.get("ambiguous_dates", [])
            return out

    # -- big files looked at from disk

    def _disk_source(self, sheet: str):
        """(open step, path, options) when `sheet` is the loaded start of a file and nothing was done to it since; else a sentence."""
        df = self._ns.get(sheet)
        if not isinstance(df, pd.DataFrame):
            return f"There is no sheet called {sheet}."
        head = [s for s in self._doc.head if not s.off]
        made = [s for s in head if s.info and s.info.op == "open" and s.info.made == sheet]
        step = made[0] if len(made) == 1 else None
        if step is None or not isinstance(step.info.params, dict):
            return "This sheet was not opened from a file in pieces."
        params = step.info.params
        opts = params.get("options") or {}
        p = Path(str(params.get("path") or ""))
        if p.suffix.lower() == ".xlsx":
            return ("An Excel file cannot be looked at from disk, only loaded. Load all rows, or save the data as Parquet or CSV to scroll "
                    "through it without loading it.")
        if p.suffix.lower() not in (*loaders.TEXT, ".parquet", ".feather"):
            return "Only text, parquet and feather files can be looked at from disk."
        if opts.get("rows") or opts.get("every") or opts.get("where") or opts.get("drop"):
            return "The loaded rows are a choice from the file, so the rows after them cannot be shown."
        if not opts.get("nrows"):
            return "The whole file is loaded."
        mark = re.compile(rf"(?<![\w]){re.escape(sheet)}(?![\w])")
        for other in head:
            if other is not step and (other.info and other.info.sheet == sheet or mark.search(other.code)):
                return "Rows after the loaded ones are shown only while the file load is the only step of the sheet."
        return step, p, opts

    def _sweep_disks(self):
        """Close the line index of a sheet that is no longer the plain start of its file (or no longer there)."""
        for sheet, (key, d) in list(self._disks.items()):
            src = self._disk_source(sheet)
            if isinstance(src, str) or self._disk_key(sheet, src) != key:
                d.close()
                self._disks.pop(sheet, None)

    def _disk_key(self, sheet: str, src) -> tuple:
        step, p, opts = src
        return (str(p), json.dumps(opts, sort_keys=True, default=str), step.id, tuple(map(str, self._ns[sheet].columns)))

    def _disk(self, sheet: str, start: bool = True):
        """(disk object, loaded rows). The file is not read while the lock is held."""
        with self._lock:
            src = self._disk_source(sheet)
            if isinstance(src, str):
                raise OpError(src)
            key = self._disk_key(sheet, src)
            have = self._disks.get(sheet)
            df = self._ns[sheet]
            if have and have[0] == key:
                if start:
                    self._start_disk(have[1])
                return have[1], len(df)
            columns, dtypes, loaded = list(df.columns), list(df.dtypes), len(df)
        _, p, opts = src
        with self._disk_lock:
            with self._lock:
                have = self._disks.get(sheet)
                if have and have[0] == key:
                    if start:
                        self._start_disk(have[1])
                    return have[1], loaded
            ext = p.suffix.lower()
            if ext in loaders.TEXT:
                d = disk.TextDisk(p, loaders.disk_plan(p, self.cwd, opts), columns, dtypes, autostart=False)
            else:
                d = disk.TableDisk(p, columns)
            d.estimate_gb, d.wide = None, len(columns) > 500
            d.estimated = False

            def work():
                try:
                    est = loaders.estimate(p)
                    d.estimate_gb = est.peak(opts.get("columns")) / (1 << 30) if est else None
                except Exception:
                    d.estimate_gb = None

            d.work = work
            with self._lock:
                cur_src = self._disk_source(sheet)
                if isinstance(cur_src, str) or self._disk_key(sheet, cur_src) != key:
                    d.close()
                    raise OpError(cur_src if isinstance(cur_src, str) else "The sheet changed while opening the file.")
                old = self._disks.get(sheet)
                if old:
                    old[1].close()
                self._disks[sheet] = (key, d)
            if start:
                self._start_disk(d)
            return d, loaded

    @staticmethod
    def _start_disk(d):
        """The line index and the memory estimate of a file run in the background, started once."""
        d.ensure_started()
        if not d.estimated and getattr(d, "work", None):
            d.estimated = True
            threading.Thread(target=d.work, daemon=True, name="bamboosheet-estimate").start()

    def disk(self, sheet: str) -> dict:
        """What is known of the file behind a sheet: `{path, bytes, loaded, rows, rows_known, done, estimate_gb, seconds, ...}`.
        `rows` is the best figure (a guess while the index is still running), `rows_known` the rows counted so far."""
        with self._lock:
            src = self._disk_source(sheet)
            excel = self._excel_sheet(sheet)
            part = self._file_part(sheet) if excel else None
            if excel and part is None:
                return {"available": False, "whole": True, "why": "The whole sheet is loaded."}
            if part:
                return self._excel_disk(part)
        if isinstance(src, str):
            return {"available": False, "why": src}
        try:
            d, loaded = self._disk(sheet)
        except OpError as e:
            return {"available": False, "why": str(e)}
        known = int(d.n)
        out = {"available": True, "path": str(src[1]), "bytes": d.size, "loaded": loaded, "rows": max(loaded, d.rows_estimate()),
               "rows_known": max(loaded, known), "done": bool(d.done), "estimate_gb": getattr(d, "estimate_gb", None),
               "seconds": round(d.size / disk.rate(getattr(d, "wide", False)), 1), "changed": d.changed(), "kind": d.kind}
        if d.error:
            out["error"] = d.error
        if out["changed"]:
            out["why"] = "The file has changed on disk since it was opened. Open it again to see the new rows."
        return out

    def _excel_sheet(self, sheet) -> bool:
        """Was this sheet read from an Excel file by an open step?"""
        return any(s.info and s.info.op == "open" and not s.off and isinstance(s.info.params, dict)
                   and str(s.info.params.get("path") or "").lower().endswith(".xlsx") and sheet in _excel_reads(s.code) for s in self._doc.head)

    def _excel_disk(self, part: dict) -> dict:
        """The answer of `disk` for a sheet that holds a part of an Excel file. Such a file cannot be scrolled through from disk:
        `kind: "excel"` tells the page to say how much is loaded and to offer loading, not to extend the grid."""
        p, found = part["path"], xlsxbig.facts(part["path"]) or {}
        read = part["read"]
        name = read["sheet"] if isinstance(read["sheet"], str) else next(iter(found), None)
        counted = part["chosen"] or self._excel_counted(p, read)   # asked first: a count that ends in between is then seen only by the next answer
        total = self._excel_total(p, read) if not part["chosen"] else None  # starts the count, which the page asks about again
        info = found.get(name)
        try:
            fsize = p.stat().st_size
        except OSError:
            return {"available": False, "why": "The file is no longer at its path."}
        out = {"available": True, "kind": "excel", "path": str(p), "bytes": fsize, "loaded": part["loaded"],
               "rows": total, "rows_known": part["loaded"], "done": counted, "chosen": part["chosen"],
               "touched": part["touched"], "first": part["first"], "estimate_gb": None, "changed": False,
               "seconds": round(info.seconds(), 1) if info else None}
        if total is not None and total <= part["loaded"] and not part["touched"] and not part["chosen"]:
            return {"available": False, "whole": True, "why": "The whole sheet is loaded."}
        return out

    def disk_rows(self, sheet: str, start: int, stop: int, c0: int | None = None, c1: int | None = None) -> dict:
        """Rows start..stop-1 of the file, the same cells as `rows`, read from disk (only the columns c0..c1)."""
        d, loaded = self._disk(sheet)
        if d.changed():
            raise OpError("The file has changed on disk since it was opened. Open it again to see its rows.")
        if start < 0 or stop < start:
            raise OpError("The rows to read must be given from-to, from 0 on.")
        out = d.cells(start, stop, c0, c1)
        return {"rev": self.rev, "rows_known": max(loaded, int(d.n)), "done": bool(d.done), **out}

    def _open_step(self, sheet: str) -> tuple:
        """(the load step that made `sheet`, its path, its options)."""
        made = [s for s in self._doc.steps if s.info and s.info.op == "open" and s.info.made == sheet and not s.off]
        if not made:  # a sheet of a workbook that is not the one shown first
            made = [s for s in self._doc.steps if s.info and s.info.op == "open" and not s.off and isinstance(s.info.params, dict)
                    and str(s.info.params.get("path") or "").lower().endswith(".xlsx") and sheet in _excel_reads(s.code)]
        if len(made) != 1 or not isinstance(made[0].info.params, dict):
            raise OpError("This sheet was not opened from a file in one piece of settings, so there is nothing to choose.")
        params = made[0].info.params
        return made[0], self._path(params.get("path") or ""), dict(params.get("options") or {})

    def load_more(self, sheet: str, rows: dict | None = None, columns: list | None = None, all: bool = False,
                  keep_rows: int | None = None, estimate: bool = False, force: bool = False) -> dict:
        """Change what the load step of a sheet loads, so that every later step runs again on the new rows: `all` (the whole file),
        `rows` {from, to, every, where: {col, op, value}} (0-based, `to` not included), `columns` (names), `keep_rows` (this many head
        rows are kept when only later rows are chosen, such as an axis row). With `estimate` nothing is loaded: the reply says what it
        would take {rows, estimate_gb (the most memory it takes while reading), result_gb (what stays), total_rows, free_gb, seconds, exact, fits}."""
        with self._lock:
            step, p, opts = self._open_step(sheet)
            if p.suffix.lower() not in (*loaders.TEXT, ".parquet", ".feather", ".xlsx"):
                raise OpError("Only text, parquet, feather and Excel files can be loaded in parts.")
            if columns is not None and not (isinstance(columns, list) and columns and all_str(columns)):
                raise OpError("Choose at least one column to load.")
            if keep_rows is not None and (isinstance(keep_rows, bool) or not isinstance(keep_rows, int) or keep_rows < 0):
                raise OpError("The head rows to keep must be a whole number.")
            if rows is not None and not isinstance(rows, dict):
                raise OpError("The rows to load are {from, to, every, where}.")
            new = {k: v for k, v in opts.items() if k not in ("nrows", "rows", "keep_rows", "all", "columns")}
            if columns is not None:
                new["columns"] = list(columns)
            elif not all and "columns" in opts:
                new["columns"] = opts["columns"]
            sel = {k: v for k, v in (rows or {}).items() if v is not None}
            if not all:
                if not sel and not keep_rows and not rows and columns is None:
                    raise OpError("Say what to load: all, rows or columns.")
                try:
                    every_v = int(sel.get("every") or 1)
                    lo_v = int(sel.get("from") or 0)
                    hi_v = int(sel["to"]) if sel.get("to") is not None else None
                except (TypeError, ValueError):
                    raise OpError("The rows to load must be whole numbers.") from None
                if every_v < 1 or lo_v < 0 or (hi_v is not None and hi_v <= lo_v):
                    raise OpError('The rows must go from 0 up, "to" must be above "from", and "every" at least 1.')
                plain = every_v == 1 and not sel.get("where") and not lo_v
                if plain and hi_v is not None:
                    new["nrows"] = hi_v
                elif sel:
                    new["rows"] = sel
                    if keep_rows:
                        new["keep_rows"] = keep_rows
                elif "columns" in new and keep_rows is None and opts.get("nrows"):
                    new["nrows"] = opts["nrows"]
            if estimate:
                return self._load_estimate(p, new, sel if not all else {})
            rename = step.info.params.get("rename")
            upd = {"path": str(p), "options": new, **({"rename": copy.deepcopy(rename)} if rename else {})}
            return self.update_step(step.id, upd, force)

    def _load_estimate(self, p: Path, opts: dict, sel: dict) -> dict:
        try:
            fsize = p.stat().st_size
        except OSError as e:
            raise OpError(f"Cannot read {p}: {e.strerror or e}") from None
        est = loaders.estimate(p)
        free = memory.available()
        gb = 1 << 30
        if est is None:  # a small file: about four times its size
            est = loaders.Estimate(None, None, fsize * 4)
        total = est.rows
        d = self._disks_for(p)
        if d is not None and d.done:
            total = d.n
        if p.suffix.lower() == ".xlsx":  # the rows of the first sheet, once they have been counted in the file
            total = self._excel_total(p, {"sheet": None, "kw": {}})
        count = total
        exact = not sel.get("where")
        if opts.get("nrows"):
            count = min(total or opts["nrows"], int(opts["nrows"]))
        if sel:
            try:
                lo, hi, every = int(sel.get("from") or 0), sel.get("to"), int(sel.get("every") or 1)
                top = min(total, int(hi)) if hi is not None and total else int(hi) if hi is not None else total
            except (TypeError, ValueError):
                raise OpError("The rows to load must be whole numbers.") from None
            if every < 1:
                raise OpError('"every" must be at least 1.')
            count = max(0, (top - lo + every - 1) // every) if top is not None else None
        rows_read = count if exact and total else None
        need, peak = est.need(opts.get("columns"), rows_read), est.peak(opts.get("columns"), rows_read)
        reads = min(1.0, (int(sel["to"]) / total) if sel.get("to") and total else 1.0)
        seconds = round(fsize * reads / disk.rate(len(est.columns or []) > 500), 1)
        if p.suffix.lower() == ".xlsx":  # Excel is read at about 13 MB of sheet text a second, whatever the disk
            sheets = xlsxbig.facts(p) or {}
            first = next(iter(sheets.values()), None)
            if first is not None:
                seconds = round(first.seconds() * (min(1.0, count / total) if total and count else 1.0), 1)
        return {"rows": count if exact else None, "total_rows": total, "estimate_gb": peak / gb, "result_gb": need / gb,
                "free_gb": free / gb if free else None, "seconds": seconds, "exact": exact, "fits": not free or peak <= OPEN_SHARE * free}

    def _disks_for(self, p: Path):
        for _, d in self._disks.values():
            if getattr(d, "path", None) == p:
                return d
        return None

    def disk_find(self, sheet: str, text: str, from_row: int | None = None, col: int | None = None, direction: int = 1) -> dict:
        """Look for text in the rows of the file after the loaded ones (the loaded rows are `find`'s), reading it from disk. Returns
        {found: true, row, col, rows} for the next cell after (from_row, col) whose text contains `text` (capitals ignored), going
        on (direction 1) or back (-1), or {found: false, done: true} when the end of the file (or of the loaded rows) is reached.
        The file is read in blocks of 8 MB as bytes; only places where the text is are looked at as cells, so quoted fields and
        the file's encoding are right. A newer search or `stop` ends it: {found: false, stopped: true, done: false}."""
        text = str(text)
        d, loaded = self._disk(sheet)
        if d.changed():
            raise OpError("The file has changed on disk since it was opened. Open it again to search it.")
        if getattr(d, "kind", "") != "text":
            raise OpError("Finding text in the rest of the file works for text files.")
        rows = lambda: max(loaded, d.rows_estimate())  # noqa: E731
        if not text or from_row is not None and (not isinstance(from_row, int) or isinstance(from_row, bool)):
            return {"found": False, "done": True, "rows": rows()}
        token = self._dfinding = object()
        step, needle = (1 if direction >= 0 else -1), text.lower()
        stopped = lambda: self._dfinding is not token or d.stop.is_set()  # noqa: E731
        end = lambda: {"found": False, "done": True, "rows": rows()}  # noqa: E731

        def wait_for(ok) -> bool:  # the line index runs on its own: wait until it has passed what we need
            while not ok() and not d.done and not stopped():
                time.sleep(0.01)
            return ok()

        try:
            if step > 0:
                first = max(loaded, 0 if from_row is None else from_row)
                if not wait_for(lambda: d.n > first):
                    return end() if not stopped() else {"found": False, "done": False, "stopped": True}
                lo, hi = d.row_pos(first), d.size
            else:
                last = None if from_row is None else from_row
                if last is not None and last < loaded:
                    return end()
                if last is not None and not wait_for(lambda: d.n > last):
                    return end() if not stopped() else {"found": False, "done": False, "stopped": True}
                lo = d.row_pos(loaded) if wait_for(lambda: d.n > loaded) else d.size
                k = None if last is None else max(0, last // d.stride + 1)
                hi = d.size if k is None or (k >= len(d.offsets) and d.done) else d.offsets[k] if k < len(d.offsets) else d.covered
            seen, memo = -1, {}
            for pos in d.hits(text, lo, hi, step, stopped):
                if stopped():
                    raise InterruptedError
                if not wait_for(lambda: pos < d.covered):
                    return end() if not stopped() else {"found": False, "done": False, "stopped": True}
                row = d.row_at(pos, memo if step > 0 else None)
                if row == seen:
                    continue
                seen = row
                if step > 0 and row < first or step < 0 and from_row is not None and row > from_row:
                    continue
                if step < 0 and row < loaded:
                    break
                line = d._lines(row, row + 1)
                hit = self._disk_cell(d, line[0], needle, col if row == from_row else None, step) if line else None
                if hit is not None:
                    return {"found": True, "row": row, "col": hit, "rows": rows()}
        except InterruptedError:
            return {"found": False, "done": False, "stopped": True}
        except OSError as e:
            raise OpError(f"The file could not be read: {e.strerror or e}") from None
        return end()

    @staticmethod
    def _disk_cell(d, line: bytes, needle: str, after: int | None, step: int) -> int | None:
        """The sheet column of the first (or last) cell of a line that holds `needle`."""
        fields = d._row_fields(line, d.at)
        hits = [j for j, v in enumerate(fields) if needle in v.lower()]
        if after is not None:
            hits = [j for j in hits if (j > after if step == 1 else j < after)]
        return (hits[0] if step == 1 else hits[-1]) if hits else None

    def _reading(self, p: Path, read):
        """Look at the settings of a file (`read` does it). An Excel sheet is looked at by reading some thousands of its rows, which takes
        seconds for a big one: that can be stopped as well."""
        if p.suffix.lower() != ".xlsx":
            return read()
        return self._guard.run(read)

    def _file_part(self, sheet) -> dict | None:
        """When `sheet` holds only a part of the file it was read from: {kind, path, name, first, chosen, loaded, touched, total, exact}.
        `first`: rows asked for from the top, `chosen`: rows picked in another way, `loaded`: rows in the sheet now, `touched`: other steps
        have worked on the sheet since, `total`: rows of the file as far as it is known from the file (None while it is not), `exact`:
        it was counted. None for a sheet that holds its whole file (or did not come from one). Reads nothing."""
        df = self._ns.get(sheet) if isinstance(sheet, str) else None
        if not isinstance(df, pd.DataFrame):
            return None
        head = [s for s in self._doc.head if not s.off]
        for st in head:
            if not (st.info and st.info.op == "open" and isinstance(st.info.params, dict)):
                continue
            opts = st.info.params.get("options") or {}
            p = Path(str(st.info.params.get("path") or ""))
            ext = p.suffix.lower()
            read = None
            if ext == ".xlsx":
                read = _excel_reads(st.code).get(sheet)
                if not read:
                    continue
            elif not (st.info.made == sheet and ext in (*loaders.TEXT, ".parquet", ".feather")):
                continue
            first, chosen = opts.get("nrows"), bool(opts.get("rows") or opts.get("keep_rows"))
            if not first and not chosen:
                return None
            mark = re.compile(rf"(?<![\w]){re.escape(sheet)}(?![\w])")
            touched = any(o is not st and (o.info and o.info.sheet == sheet or mark.search(o.code)) for o in head)
            if first and not chosen and not touched and len(df) < int(first):
                return None  # the file had fewer rows than were asked for
            total, exact = None, False
            if ext == ".xlsx":
                total = self._excel_total(p, read, start=False)  # found in the file, but "about": blank rows and formulas may make it differ
            else:
                have = self._disks.get(sheet)
                if have:
                    try:
                        total, exact = (int(have[1].n), True) if have[1].done else (int(have[1].rows_estimate()), False)
                    except Exception:
                        total = None
            if first and not chosen and total is not None and total <= int(first) and (exact or ext == ".xlsx"):
                return None
            return {"kind": "excel" if ext == ".xlsx" else "text" if ext in loaders.TEXT else "parquet", "path": p, "name": p.name, "first": int(first or 0),
                    "chosen": chosen, "loaded": len(df), "touched": touched, "total": total or None, "exact": exact, "read": read}
        return None

    @staticmethod
    def _excel_counted(p: Path, read: dict) -> bool:
        """The count of a sheet's rows has ended, with a number or without (then the page stops asking and says "more rows")."""
        found = xlsxbig.facts(p) or {}
        name = read["sheet"] if isinstance(read["sheet"], str) else next(iter(found), None)
        return name not in found or xlsxbig.last_row(p, found[name].part, False)["done"]

    def _excel_total(self, p: Path, read: dict, start: bool = True) -> int | None:
        """Rows a sheet of an Excel file has below its header, counted in the file (in the background, asked again later); else None."""
        found = xlsxbig.facts(p) or {}
        name = read["sheet"] if isinstance(read["sheet"], str) else next(iter(found), None)
        if name not in found:
            return None
        got = xlsxbig.last_row(p, found[name].part, start)
        if not got["done"] or got["row"] is None:
            return None
        skip = read["kw"].get("skiprows")
        skip = skip if isinstance(skip, int) else len(skip) if isinstance(skip, list) else 0
        return max(0, got["row"] - skip - (0 if "header" in read["kw"] and read["kw"]["header"] is None else 1))

    @staticmethod
    def _part_words(part: dict, about: bool = True) -> str:
        """What a sheet holds of its file, as words that follow "holds", "with" or "is": 'only the first 20,000 of about 1,000,000 rows of data.xlsx'."""
        n, name, total = part["loaded"], part["name"], part["total"]
        count = f"{'' if part['exact'] else 'about '}{total:,}" if total else None
        if part["chosen"]:
            return f"only some of the rows of {name}, chosen when it was opened"
        if part["touched"]:
            first = part["first"]
            return (f"the result of steps on only the first {first:,} rows of {name}" +
                    (f" (the file has {count} rows)" if total and total > first else " (the file has more rows)"))
        if total and total > n:
            return f"only the first {n:,} of {count} rows of {name}"
        return f"only the first {n:,} rows of {name} (the file has more rows)"

    def _first_rows(self, p: Path, opts: dict) -> int | None:
        """How many rows to load first when the file is big, else None."""
        ext = p.suffix.lower()
        try:
            if loaders.is_big_text(p):
                return loaders.first_rows(p, options=opts)
            if ext == ".xlsx":  # decided from the zip's table and the sheet's own size tag: nothing is read
                wanted = opts.get("sheets")
                found = {n: x for n, x in (xlsxbig.facts(p) or {}).items() if not wanted or n in wanted}
                big = [x for x in found.values() if x.big]
                return min(x.first_rows() for x in big) if big else None
            if ext in (".parquet", ".feather") and p.stat().st_size > (64 << 20):
                est = loaders.estimate(p)
                free = memory.available()
                if est and est.rows and (est.total > (1 << 30) or (free and est.total > 0.15 * free)):
                    return int(min(100_000, max(50, (16 << 20) // max(1, est.total // est.rows))))
        except OSError:
            pass
        return None

    def import_preview(self, path: str, options: dict | None = None) -> dict:
        """What the import window shows: the raw lines, the settings in use, the table they would give. Changes nothing."""
        if options is not None and not isinstance(options, dict):
            raise OpError("The import settings must be an object.")
        return loaders.import_preview(self._path(path), self.cwd, options or {})

    def _ask_unusual(self, p: Path):
        """Refuse to open a file that is not a plain table, with the reason, so the client can show the import window."""
        if p.suffix.lower() not in (".csv", ".tsv", ".txt", ".xlsx", ".xls"):
            return
        prev = loaders.import_preview(p, self.cwd, {})
        if not prev.get("unusual") or prev.get("error"):
            return
        why = str(prev.get("why") or "This file needs settings to be read as a table.")
        raise Unusual(why, **{"import": True, "why": why, "path": str(p)})

    def _fits(self, p: Path, columns, nrows):
        """Refuse (with what the client needs to ask again) when loading the file would take most of the free memory."""
        free = memory.available()
        est = loaders.estimate(p) if free else None
        if not est:
            return
        if columns and est.columns is not None:
            gone = [c for c in columns if c not in est.columns]
            if gone:
                raise OpError(f'There is no column "{gone[0]}" in {p.name}.')
        need = est.peak(columns, nrows)  # what loading takes at its most, not only what stays
        if need > OPEN_SHARE * free:
            gb = 1 << 30
            names = list(est.columns or [])
            raise Large(f"{p.name} would need about {need / gb:.1f} GB and {free / gb:.1f} GB are free. "
                        "Open fewer columns or rows, or open it anyway.", large=True, columns=names,
                        sizes_gb=[est.columns[c] / gb for c in names], rows=est.rows,
                        estimate_gb=need / gb, free_gb=free / gb)

    def load_script(self, path, folder: Path | None = None, origin: Path | bool | None = None, split: bool = False, reuse: Doc | None = None) -> dict:
        """Replace the document with a script. Nothing changes if one of its steps fails. Steps and charts whose code is the same in
        `reuse` stay what they are there, with their settings."""
        with self._lock:
            p = self._path(path)
            try:
                data = p.read_bytes()
                text = p.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as e:
                raise OpError(f"Cannot read {p.name}: {e.strerror if isinstance(e, OSError) else 'it is not UTF-8 text'}.") from None
            if p.suffix.lower() == ".ipynb":
                text = notebook_to_script(text)
            text, xrows = split_xrows(text)
            text, views = split_views(text)
            offs: set = set()
            steps, charts, saves = parse_script(text, p.stem, offs)
            if split and len(steps) == 1 and not _cell_lines(text):  # a plain script: one step per section, cut once here
                try:
                    steps = [(label or _label(code), code) for label, code in split_code(steps[0][1])]
                except OpError:
                    pass  # a script with a mistake is reported when it runs
            old, was = self.cwd, (self._script, self._base, self._mods_before, self._grab)
            self._forget_modules()
            self._forget_modules(p.parent.resolve())
            self.cwd = folder or p.parent.resolve()  # a script's relative paths start at its own folder
            self._script = None if origin is False else (origin or p).resolve()  # recover: the script the last session came from
            self._base, self._mods_before, self._grab, self._exited = _new_ns(self._script), set(sys.modules), [], False
            self._loading = True
            try:
                known = list(reuse.steps) if reuse else []
                new = []
                for k, (label, code) in enumerate(steps):
                    was_step = next((s for s in known if _clean(s.code) == code), None)
                    if was_step:
                        known.remove(was_step)
                        same_label = _one_line(_plain_label(was_step.label, "[off] " if was_step.off else "")) == label
                        new.append(replace(was_step, off=k in offs, label=was_step.label if same_label else label))
                    else:
                        new.append(Step(self._id(), label, code, off=k in offs))
                steps, ns = self._replay(tuple(new))
            except BaseException:
                self._forget_modules()
                self.cwd, (self._script, self._base, self._mods_before, self._grab) = old, was
                raise
            finally:
                self._loading = False
            exited, self._exited = self._exited, False
            drawn, self._grab = self._grab, None
            figures = self._figure_charts(drawn)
            drawn_before = {_clean(c.code): c for c in reuse.charts} if reuse else {}
            pictures = tuple(drawn_before.pop(code, None) or Chart(self._id(), label, code) for label, code in charts)
            doc = Doc(steps, pictures + figures, tuple(Save(*s) for s in saves))
            self._edited = None
            own = reuse is not None or (folder is None and origin is None and p.suffix.lower() == ".py")  # not a copy of the script
            self.title = p.name
            self._saved = doc
            self._views = {k: v for k, v in views.items() if k in _frames(ns)}
            self._xrows = {k: v for k, v in xrows.items() if k in _frames(ns)}
            notice = None
            if not _frames(ns) and not doc.charts and any(isinstance(v, types.FunctionType) and v.__module__ == "__main__" for v in ns.values()):
                notice = ("The tables of this script live inside its functions, so there is nothing to show. Let a function return "
                          "its table and keep it in a variable at the end of the script, for example df = main().")
            if exited:
                notice = "The script ended with exit(), so the steps after that point were not run. They are kept, switched off."
            out = self._commit(doc, ns, next(iter(_frames(ns)), None), notice, follow=reuse is None)
            if own:  # saved again while it was loading: the next editor_check sees it
                self._edited = _Edited(p, data, self._doc, self._doc, _loses_text(data, self.script()))
            return out

    def _recalculated(self) -> dict:
        """After a recovery of a document that had steps after its marker: their recalculation lines may lack formulas that
        were added before them. Work out every live formula again, and add one step with the lines where a column is behind."""
        ns, reg = _clone(self._ns), _registry(self._doc.head)
        keys = {}
        for (sheet, label), text in reg.items():
            df = ns.get(sheet)
            if isinstance(df, pd.DataFrame) and [str(c) for c in df.columns].count(label) == 1:
                try:
                    keys[(sheet, label)] = (text, live.evaluate(ns, sheet, text, label)[1])
                except Exception:
                    continue
        lines = []
        for sheet, label in live.order(keys):
            try:
                expr, _, value = live.evaluate(ns, sheet, keys[(sheet, label)][0], label)
                df = ns[sheet]
                pos = [str(c) for c in df.columns].index(label)
                if not live._same(value, df.iloc[:, pos]):
                    *pre, tail_expr = expr.split("\n")
                    line = "\n".join([*pre, f"{sheet}[{lit(df.columns[pos])}] = {tail_expr}"])
                    self._exec(ns, line)
                    lines.append(line)
            except Exception:
                continue
        if lines:
            return self.add_code("# Recalculate formulas\n" + "\n".join(lines))
        return self.state()

    def _figure_charts(self, drawn: list) -> tuple:
        """Charts for the figures steps drew while a script ran. They are shown as they were drawn: a figure that came out of a
        whole script cannot be drawn again from a snippet."""
        out = []
        for step, ran in drawn:
            code = f"{_FIGURE}{step.id} ({step.label!r}), as it was when the script ran."
            self._fig_images[code] = (ran.image, ran.title)
            self._fig_blobs.pop(code, None)
            self._fig_lost.pop(code, None)
            if not ran.kept:
                self._fig_lost[code] = "big"
            if ran.kept:  # a copy of the figure, to lay it out at another size without running the script again
                self._fig_blobs[code] = (ran.kept, "tight_layout" in step.code)
                while len(self._fig_blobs) > 1 and sum(len(b) for b, _ in self._fig_blobs.values()) > _KEEP_ALL_FIGURES:
                    self._fig_lost[self._fig_blobs.popitem(last=False)[0]] = "cap"  # oldest out first
            out.append(Chart(self._id(), ran.title or "Figure", code))
        return tuple(out)

    def recover(self) -> dict:
        """Reopen the script kept from the last session."""
        with self._lock:
            path = self._last_file()
            try:
                head = path.read_text(encoding="utf-8").split("\n", 3)
            except OSError:
                raise OpError("There is no earlier session to reopen.") from None
            m = re.match(r"# (?:bamboosheet|pandasexcel) folder: (\".*\")$", head[0])
            folder = Path(json.loads(m[1])) if m else None
            o = re.match(r"# (?:bamboosheet|pandasexcel) script: (\".*\")$", head[1]) if len(head) > 1 else None
            stale = any(x.startswith(("# bamboosheet stale", "# pandasexcel stale")) for x in head[1:3])
            self.load_script(path, folder if folder and folder.is_dir() else self.cwd, Path(json.loads(o[1])) if o else False)
            self.title = "Last session"
            self._saved = None  # it was never saved under a name
            return self._recalculated() if stale else self.state()

    def upload(self, name: str, data: bytes, replace_doc: bool = False, ask: bool = False) -> dict:
        """Keep a file that was dropped on the window under <folder>/bamboosheet_files/ and open it."""
        with self._lock:
            clean = _safe_name(name)
            ext = os.path.splitext(clean)[1]
            if ext not in (*loaders.EXTENSIONS, ".py", ".ipynb"):
                raise OpError(f"Cannot open {ext or 'this kind of'} files. Supported: {', '.join((*loaders.EXTENSIONS, '.py', '.ipynb'))}.")
            folder = self.cwd / "bamboosheet_files"
            try:
                folder.mkdir(exist_ok=True)
            except OSError as e:
                raise OpError(f"Cannot keep the file in {folder}: {e.strerror or e}") from None
            stem, n = clean[: -len(ext)], 1
            while True:
                target = folder / (clean if n == 1 else f"{stem}_{n}{ext}")
                try:
                    with open(target, "xb") as f:
                        f.write(data)
                    break
                except FileExistsError:
                    n += 1
                except OSError as e:
                    raise OpError(f"Cannot keep the file in {folder}: {e.strerror or e}") from None
            try:
                return self.load_script(target, self.cwd) if ext in (".py", ".ipynb") else self.open(str(target), replace_doc, ask=ask)
            except Large as e:
                e.extra["path"] = str(target)  # kept: the client asks again with `columns`, `force` or import settings
                raise
            except BaseException:
                target.unlink(missing_ok=True)
                raise

    def sample(self, replace_doc: bool = False) -> dict:
        """Open the example data that comes with the program (1,200 sales rows). It is kept under bamboosheet_files/ like a
        dropped file, so the code reads a short relative path and the script runs next to that folder."""
        with self._lock:
            from importlib import resources

            data = resources.files(__package__).joinpath("data", "sales.csv").read_bytes()
            kept = self.cwd / "bamboosheet_files" / "sales.csv"
            try:
                same = kept.is_file() and kept.read_bytes() == data
            except OSError:
                same = False
            return self.open(str(kept), replace_doc) if same else self.upload("sales.csv", data, replace_doc)

    def unique(self, sheet: str, col: int, search: str | None = None, limit: int = 500, before_step: int | None = None) -> dict:
        with self._lock:
            df = self._frame_before(sheet, before_step)
            if not isinstance(col, int) or not 0 <= col < df.shape[1]:
                raise OpError(f"There is no column {col}.")
            return grid.unique(df.iloc[:, col], search or None, limit)

    def examples(self, sheet: str, col: int, examples: list | None = None, start: int | None = None, count: int | None = None) -> dict:
        """Fill by example: the ways to fill column `col` that give the examples ({row, text}, row = position). Without
        examples the cells the column already has are used, when there are at most 20. `ask` is true when there is nothing
        to go on yet, nothing fits, or two rules fit but fill other rows differently: one more example would help.
        With `start` (and `count`, at most 500) each candidate also gets `values`: the texts it would put in those rows."""
        with self._lock:
            df = self._frame(sheet)
            if not isinstance(col, int) or isinstance(col, bool) or not 0 <= col < df.shape[1]:
                raise OpError(f"There is no column {col}.")
            if examples is None:
                s = df.iloc[:, col]
                full = np.flatnonzero(s.notna().to_numpy())
                if len(full) <= 1000:  # blank text is no example either; a fuller column is not being filled by example
                    full = [r for r in full if str(s.iloc[int(r)]) != ""]
                examples = [{"row": int(r), "text": grid.example_text(s.iloc[int(r)])} for r in full] if len(full) <= 20 else []
            rows = {}
            for e in examples:
                if not (isinstance(e, dict) and isinstance(e.get("row"), int) and not isinstance(e.get("row"), bool)
                        and isinstance(e.get("text"), str)):
                    raise OpError('Each example needs a "row" number and its "text".')
                if not 0 <= e["row"] < len(df):
                    raise OpError(f"There is no row {e['row'] + 1}. The sheet has {len(df):,} rows.")
                rows[e["row"]] = e["text"]
            if not rows:
                return {"candidates": [], "ask": True}
            window = None
            if start is not None or count is not None:
                start, count = 0 if start is None else start, 200 if count is None else count
                if any(not isinstance(v, int) or isinstance(v, bool) for v in (start, count)) or start < 0 or count < 1:
                    raise OpError('"start" must be a whole number from 0 and "count" a whole number above 0.')
                window = (min(start, len(df)), min(start + min(count, 500), len(df)))
            key = (self.rev, sheet, col, tuple(sorted(rows.items())))
            if key not in self._exfound:  # scrolling asks again and again: the rules are worked out once
                self._exfound[key] = _module("examples").infer(df, col, [{"row": r, "text": x} for r, x in rows.items()], sheet)
                while len(self._exfound) > 4:
                    self._exfound.popitem(last=False)
            found = self._exfound[key]
            out = [{"expr": c.expr, "label": c.label, "preview": [grid.cell(x) for x in c.preview]} for c in found]
            if window:
                for item in out:
                    item["values"] = self._ghosts(key, df, sheet, item["expr"], window)
            return {"candidates": out, "ask": not out or bool(getattr(found[0], "differs", False))}

    def _ghosts(self, key: tuple, df: pd.DataFrame, sheet: str, expr: str, window: tuple) -> list | None:
        """Texts a rule would put in the rows of the window (None where it has no value), worked out on those rows only."""
        memo = (*key, expr, *window)
        if memo not in self._exvalues:
            a, b = window
            frames = {**_frames(self._ns), sheet: df.iloc[a:b]}
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    got = eval(expr, {"pd": pd, "np": np, **frames})  # the rule's code comes from our own examples module
                if not isinstance(got, pd.Series):
                    got = pd.Series([got] * (b - a))
                if len(got) != b - a:
                    raise ValueError("size")
                texts = [None if pd.isna(v) is True else grid.example_text(v)[: grid.LONG] for v in got.tolist()]  # shown only, so cut like cells
            except Exception:
                texts = None
            self._exvalues[memo] = texts
            while len(self._exvalues) > 24:
                self._exvalues.popitem(last=False)
        return self._exvalues[memo]

    def cell(self, sheet: str, row: int, col: int) -> dict:
        """The whole text of one cell, as an edit needs it: `rows` cuts long text and rounds nothing less than this."""
        with self._lock:
            df = self._frame(sheet)
            if not all(isinstance(v, int) and not isinstance(v, bool) for v in (row, col)):
                raise OpError("The row and the column must be whole numbers.")
            if not 0 <= row < len(df):
                raise OpError(f"There is no row {row + 1}. The sheet has {len(df):,} rows.")
            if not 0 <= col < df.shape[1]:
                raise OpError(f"There is no column {col}.")
            series = df.iloc[:, col]
            text = grid.edit_text(series.iloc[row])
            if len(text) > grid.EDIT_LIMIT:
                raise OpError(f"This cell holds {len(text):,} characters. Cells over {grid.EDIT_LIMIT:,} characters cannot be edited here.")
            return {"text": text, "cut": False, "kind": grid.kind(series), "rev": self.rev}

    def find(self, sheet: str, text: str, row: int | None = None, col: int | None = None, direction: int = 1) -> dict:
        """The next (1) or previous (-1) cell after (row, col) whose shown text contains `text`; wraps around.
        Use row -1 to include the first cell. For a sheet that holds only the first rows of a file on disk the answer is for the
        loaded rows and has `partial: {searched, rows, from_disk}` (rows searched, rows in the file, whether `disk_find` can look
        further), also when nothing matched ({total: 0, partial}). The positions of all matches are kept until the data changes.
        The search itself does not hold the lock (a version of a sheet never changes), and it stops when a newer one starts."""
        out = self._find_loaded(sheet, text, row, col, direction)
        with self._lock:
            src = self._disk_source(sheet) if isinstance(sheet, str) else "no sheet"
        with self._lock:
            part = self._file_part(sheet) if self._excel_sheet(sheet) else None
        if part and str(text) and not part["chosen"]:
            out["partial"] = {"searched": part["loaded"], "rows": part["total"], "from_disk": False, "kind": "excel"}
        if not isinstance(src, str) and str(text):
            try:
                d, loaded = self._disk(sheet, start=False)
            except OpError:
                return out
            rows = max(loaded, d.rows_estimate())
            if rows > loaded:
                out["partial"] = {"searched": loaded, "rows": rows, "from_disk": getattr(d, "kind", "") == "text"}
        return out

    def _find_loaded(self, sheet: str, text: str, row: int | None, col: int | None, direction: int) -> dict:
        with self._lock:
            df, text = self._frame(sheet), str(text)
            if not text or not df.shape[1]:
                return {"total": 0}
            key = (self.rev, sheet, text.casefold())
            flat, job = self._finds.get(key), self._finding
            first = job is None or job.key != key or job.done.is_set()
            if first:
                job = self._finding = types.SimpleNamespace(key=key, done=threading.Event(), flat=flat)
        if not first:  # the same search is running
            job.done.wait()
        else:
            try:
                if flat is None:
                    job.flat = grid.find_cells(df, text, lambda: self._finding is not job)
                    if job.flat is not None:
                        with self._lock:
                            self._finds[key] = job.flat
                            while len(self._finds) > 6:
                                self._finds.popitem(last=False)
            finally:
                job.done.set()
        flat = job.flat
        if flat is None:
            raise OpError("A newer search took its place.")
        if not len(flat):
            return {"total": 0}
        n, step = df.shape[1], 1 if direction >= 0 else -1
        here = (-1 if step == 1 else len(df) * n) if row is None else row * n + (col or 0)
        i = int(np.searchsorted(flat, here, side="right" if step == 1 else "left")) - (step == -1)
        i %= len(flat)
        return {"row": int(flat[i] // n), "col": int(flat[i] % n), "index": i + 1, "total": int(len(flat))}

    _MAX_SIDE, _MAX_PIXELS = 20_000, 150_000_000
    _TEXT = {"small": 1 / 1.35, "normal": 1.0, "large": 1.35}

    @classmethod
    def _layout(cls, size: dict) -> dict:
        """{inches: (w, h), dpi, pixels: (w, h)} of a picture size given as {width, height, unit, dpi?, text?}. Refuses in plain words."""
        if not isinstance(size, dict):
            raise OpError("The size is the width and the height, with a unit.")
        try:
            w, h = float(size.get("width")), float(size.get("height"))
        except (TypeError, ValueError):
            raise OpError("Give the width and the height as numbers.") from None
        unit, text = size.get("unit", "px"), size.get("text") or "normal"
        if unit not in ("px", "cm", "in"):
            raise OpError("The unit is px, cm or in.")
        if text not in cls._TEXT:
            raise OpError('The text size is "small", "normal" or "large".')
        if not (math.isfinite(w) and math.isfinite(h)) or min(w, h) <= 0:
            raise OpError("The width and the height must be more than zero.")
        if unit == "px":
            if min(w, h) < 50:
                raise OpError("The picture must be at least 50 pixels on each side.")
            dpi = round((w * h) ** 0.5 / (8 * 4.5) ** 0.5 * cls._TEXT[text], 2)  # the text keeps its share of the picture
            pixels = (round(w), round(h))
            dpi = min(dpi, math.floor((min(pixels) + 0.25) / 1.001 * 100) / 100)  # no side under 1 inch: a chart of the dialog needs that
            inches = (round((pixels[0] + 0.25) / dpi, 6), round((pixels[1] + 0.25) / dpi, 6))  # a quarter of a pixel more: rounding must not lose one
        else:
            if min(w, h) < (1 if unit == "cm" else 1 / 2.54):
                raise OpError("The picture must be at least 1 cm on each side.")
            dpi = size.get("dpi", 300)
            if isinstance(dpi, bool) or not isinstance(dpi, (int, float)) or not 72 <= dpi <= 1200:
                raise OpError("The resolution is between 72 and 1200 dpi.")
            inches = tuple(round((v / 2.54 if unit == "cm" else v) + 0.25 / dpi, 6) for v in (w, h))
            pixels = (int(inches[0] * dpi), int(inches[1] * dpi))
        if max(pixels) > cls._MAX_SIDE:
            raise OpError(f"The picture can be {cls._MAX_SIDE:,} pixels on a side at most; this would be {max(pixels):,}.")
        if pixels[0] * pixels[1] > cls._MAX_PIXELS:
            raise OpError(f"The picture can have {cls._MAX_PIXELS // 1_000_000} million pixels at most; this would be {pixels[0] * pixels[1] / 1e6:.0f} million.")
        return {"inches": inches, "dpi": dpi, "pixels": pixels}

    def export_chart(self, cid: int | None = None, fmt: str = "png", theme: str = "light", size: dict | None = None,
                     params: dict | None = None, preview: bool = False) -> dict:
        """The chart as a png (200 dpi), svg or pdf file: base64 data and a file name taken from the title. With `size` (see _layout)
        it is laid out again at that size, never stretched. `params`: the chart of the dialog, before it is added. `preview`: a small
        png of the same layout, with the pyplot code that gives it."""
        data = None
        if params is not None or cid is not None:
            with self._lock:
                known = params if params is not None else (self._doc.charts[self._chart_index(cid)].params if cid is not None else None)
            if isinstance(known, dict) and known.get("from_file"):
                data = self._file_data(known)
        with self._lock:
            if fmt not in ("png", "svg", "pdf"):
                raise OpError("Export a chart as png, svg or pdf.")
            if theme not in ("light", "dark", "transparent"):
                raise OpError('The theme is "light", "dark" or "transparent".')
            if params is not None:
                chart, label = None, ""
            elif cid is None:
                raise OpError("Say which chart to export.")
            else:
                chart = self._doc.charts[self._chart_index(cid)]
            lay = self._layout(size) if size else None
            if chart and chart.code.startswith(_FIGURE):
                return self._export_figure(chart, fmt, theme, lay, preview)
            code, ours, resize = (chart.code, chart.params is not None, None) if chart else (None, True, None)
            if params is not None or (chart and chart.params is not None):
                base = copy.deepcopy(params if params is not None else chart.params)
                if not isinstance(base.get("notes"), dict) and isinstance(base.get("sheet"), str):
                    notes = self._notes_of(base["sheet"])
                    if notes:
                        base["notes"] = notes
                if lay:
                    base["width"], base["height"] = lay["inches"]  # the templates choose their ticks and labels by the size
                try:
                    if data is not None:
                        code = _module("charts").build({**data.params, **{k: base[k] for k in ("width", "height") if k in base}}, data.frames).code
                    else:
                        code = _module("charts").build(base, self._frames()).code
                except OpError as e:
                    if lay and min(lay["inches"]) < 1:
                        raise OpError("A chart of the dialog needs at least 1 inch on each side at this text size. Make the short side "
                                      "longer, or choose smaller text.") from None
                    raise
            elif lay:
                resize = (*lay["inches"], "tight_layout" in code)
            shot = fmt if not preview else "png"
            dpi = (lay["dpi"] if lay else 200) if not preview else min(lay["dpi"] if lay else 200, 1200 / max(lay["inches"] if lay else (8, 4.5)))
            ns = _clone(self._ns)
            if data is not None:
                ns.update({k: v.copy(deep=False) for k, v in data.patch.items()})
            ran = self._exec(ns, code, render=(shot, dpi), notes=not ours, dark=theme == "dark", resize=resize,
                             transparent=theme == "transparent")
            if not ran.figs:
                raise OpError("This code did not draw a figure.")
            name = re.sub(r"[^\w\- ]+", "", ran.title or (chart.label if chart else "") or "chart").strip().replace(" ", "_") or "chart"
            out = {"data": ran.image, "filename": f"{name[:80]}.{fmt}"}
            if lay:
                out.update(inches=list(lay["inches"]), pixels=list(lay["pixels"]), dpi=lay["dpi"])
            if preview:
                steps = ([f"fig.set_size_inches({lay['inches'][0]!r}, {lay['inches'][1]!r})"] if lay else []) + (["fig.tight_layout()"] if resize and resize[2] else [])
                steps.append(f'fig.savefig("{out["filename"]}", dpi={(lay["dpi"] if lay else 200)!r}{", transparent=True" if theme == "transparent" else ""})')
                out.update(image="data:image/png;base64," + ran.image, code="\n".join(steps))
                del out["data"]
                if theme == "dark":
                    out["note"] = "The code gives the white version."
            return out

    def _export_figure(self, chart: Chart, fmt: str, theme: str, lay: dict | None, preview: bool) -> dict:
        """A figure that a step of a script drew: a copy of the one kept from that run is laid out at the size and saved. The script is
        not run again and what it shows or saves is not touched."""
        if theme == "dark":
            raise OpError("A figure drawn by a script cannot be drawn dark. Export it light or transparent.")
        kept = self._fig_blobs.get(chart.code)
        if kept is None:
            if not lay and fmt == "png" and chart.code in self._fig_images and not preview:  # as it was drawn
                return {"data": self._fig_images[chart.code][0].split(",", 1)[-1], "filename": "figure.png"}
            if self._fig_lost.get(chart.code) == "cap":  # only here does running the step again help: the copy is made then
                raise OpError("The copy of this figure was dropped to save memory. Load the script again to get it back; "
                              "it can still be exported as it was drawn (a png, without a size).")
            raise OpError("This figure is too big to keep a copy of, or cannot be copied, so it cannot be drawn at another size. "
                          "It can be exported as it was drawn (a png, without a size).")
        with _agg():
            try:
                fig = pickle.loads(kept[0])
            except Exception:
                raise OpError("This figure cannot be copied, so it cannot be drawn at another size. It can be exported as it was drawn "
                              "(a png, without a size).") from None
            try:
                if lay:
                    fig.set_size_inches(*lay["inches"])
                    if kept[1]:
                        fig.tight_layout()
                dpi = (lay["dpi"] if lay else 200) if not preview else min(lay["dpi"] if lay else 200, 1200 / max(fig.get_size_inches()))
                data = _figure(fig, "png" if preview else fmt, dpi, theme == "transparent")
                title = (fig._suptitle.get_text() if getattr(fig, "_suptitle", None) else "") or (fig.axes[0].get_title() if fig.axes else "")
            finally:
                plt.close(fig)  # unpickling puts a figure that was drawn with pyplot back among pyplot's figures
        name = re.sub(r"[^\w\- ]+", "", title or chart.label).strip().replace(" ", "_")[:80] or "figure"
        out = {"data": data, "filename": f"{name}.{fmt}"}
        if lay:
            out.update(inches=list(lay["inches"]), pixels=list(lay["pixels"]), dpi=lay["dpi"])
        if preview:
            steps = ([f"fig.set_size_inches({lay['inches'][0]!r}, {lay['inches'][1]!r})"] if lay else []) + (["fig.tight_layout()"] if lay and kept[1] else [])
            steps.append(f'fig.savefig("{out["filename"]}", dpi={(lay["dpi"] if lay else 200)!r}{", transparent=True" if theme == "transparent" else ""})')
            out.update(image="data:image/png;base64," + data, code="\n".join(steps))
            del out["data"]
        return out

    def complete(self, code: str, pos: int) -> dict:
        with self._lock:
            return completion.complete(self._ns, code, pos)

    def _portable(self, item, folder, loads=None) -> str:
        """The code of a step or save; data paths are written absolute when the script goes to another folder."""
        if loads and isinstance(item, Step) and item.id in loads:
            return loads[item.id]
        code = item.code
        if folder is not None and Path(folder).resolve() != self.cwd.resolve():
            for rel, absolute in (item.info.paths if isinstance(item, Step) and item.info else getattr(item, "paths", ())):
                code = code.replace(lit(rel), lit(absolute))
        return code

    def _cells(self, d: Doc, folder, loads) -> list:
        """The `# %%` cells of a document: imports first, then every step (also the ones after the marker), charts, saves.
        A step that is off is written as a block of comments."""
        cells, futures, body = [], [], []
        imports = _used_imports([*(c.code for c in (*(s for s in d.steps if not s.off), *d.charts, *d.saves)), *(loads or {}).values()])
        for tag, items in (("", d.steps), ("[chart] ", d.charts), ("[save] ", d.saves)):
            for i in items:
                if isinstance(i, Chart) and i.code.startswith(_FIGURE):
                    continue  # the script step draws it again
                code, mark = self._portable(i, folder, loads), tag
                if getattr(i, "off", False):
                    mark, code = "[off] ", "\n".join(f"# {x}" if x else "#" for x in code.split("\n"))
                elif isinstance(i, Step):
                    code = _hoist_future(code, futures)
                body.append(f"# %% {mark}{_one_line(_plain_label(i.label, mark))}\n{code}")
        head = [*dict.fromkeys(futures), *imports]  # `from __future__` must come before every other statement
        return ["# %%\n" + "\n".join(head)] * bool(head) + body

    def script(self, doc: Doc | None = None, folder=None, loads: dict | None = None) -> str:
        with self._lock:
            if doc is not None:
                d, ns = doc, self._ns
            else:
                d, ns = self._settle()
            parts = self._cells(d, folder, loads)
            text = "\n\n".join(parts) + "\n"
            views = self._saved_views(ns) if d is self._doc else {}
            text += "\n" + "\n".join(f"# view {k} {json.dumps(v)}" for k, v in views.items()) + "\n" if views else ""
            xrows = self._saved_xrows(ns) if d is self._doc else {}
            return text + ("\n" + "\n".join(f"# xrow {k} {v}" for k, v in xrows.items()) + "\n" if xrows else "")

    def _saved_xrows(self, ns: dict | None = None) -> dict:
        ns = self._ns if ns is None else ns
        return {k: r for k, r in self._xrows.items() if re.fullmatch(r"\w+", k) and isinstance(ns.get(k), pd.DataFrame) and r < len(ns[k])}

    def _saved_views(self, ns: dict | None = None) -> dict:
        """The views worth keeping: of sheets that exist, not empty. ASCII-only JSON, so a line stays one line."""
        ns = self._ns if ns is None else ns
        views = {}
        for k, view in self._views.items():
            df = ns.get(k)
            if not view or not isinstance(df, pd.DataFrame):
                continue
            gone = _view_labels(view) - {str(c) for c in df.columns}
            shown = _relabel(view, {}, gone) if gone else view
            if shown:
                views[k] = shown
        return views

    def notebook(self, folder=None, loads: dict | None = None) -> dict:
        with self._lock:
            d, ns = self._settle()
            cells = self._cells(d, folder, loads)
            views, xrows = self._saved_views(ns), self._saved_xrows(ns)
            return {
                "cells": [{"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": c.splitlines(True)} for c in cells],
                "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"},
                             "bamboosheet": {"format": 1, **({"views": views} if views else {}),
                                                  **({"xrows": xrows} if xrows else {})}},
                "nbformat": 4,
                "nbformat_minor": 4,
            }

    def export(self, fmt: str = "py", folder=None, loads: dict | None = None) -> dict:
        stem = Path(self.title).stem or "bamboosheet"
        if fmt == "ipynb":
            return {"text": json.dumps(self.notebook(folder, loads), indent=1) + "\n", "filename": f"{stem}.ipynb"}
        if fmt != "py":
            raise OpError("Export as py or ipynb.")
        return {"text": self.script(folder=folder, loads=loads), "filename": f"{stem}.py"}

    def save_script(self, path: str, overwrite: bool = False, with_data: bool = False, keep_data: bool = False) -> dict:
        """Write the script. With `with_data`, the frames passed in from Python are saved next to it (parquet, or pickle for
        what parquet cannot hold) and loaded by their cell, so the script runs on its own. `keep_data`: with `overwrite`, still
        refuse to replace a data file that is not as we wrote it."""
        with self._lock:
            p = self._path(path)
            if p.is_dir() or not p.parent.is_dir():
                raise OpError(f"{p.name} is a folder." if p.is_dir() else f"The folder {p.parent} does not exist.")
            if p.exists() and not overwrite:
                raise Exists(f"{p.name} already exists.")
            self._settle()  # check all steps before writing any data files
            loads, files = ({}, []) if not with_data else self._data_files(p, overwrite, keep_data)
            text = self.export("ipynb" if p.suffix.lower() == ".ipynb" else "py", p.parent, loads)["text"]
            try:
                p.write_text(text, encoding="utf-8", newline="\n")  # \n on every system
            except OSError as e:
                raise OpError(f"Could not save {p.name}: {e.strerror or e}") from None
            self._saved = self._doc
            if p.suffix.lower() == ".py" and p.parent.resolve() == self.cwd:  # elsewhere its paths are not the ones of the document
                was = self._edited
                self._edited = _Edited(p, text.encode(), self._doc, was.base if was and was.path == p else None)
            note = self._relative_names(p)
            return {"path": str(p), **({"data": [str(f) for f in files]} if with_data else {}), **({"notice": note} if note else {})}

    def _save_for_editor(self) -> dict:
        """Write the script next to the data, never over a file that is not ours or that was changed since we wrote it."""
        title = Path(self.title).stem
        if title == "bamboosheet":  # no name of its own: the first file that was opened gives one
            title = next((Path(paths[0][1]).stem for s in self._doc.steps if s.info and (paths := s.info.paths)), "analysis")
        stem = re.sub(r"[^\w-]+", "_", title).strip("_") or "analysis"
        if stem.lower() in sys.stdlib_module_names or stem.lower() in importlib.metadata.packages_distributions():
            stem += "_analysis"  # a pandas.py or statistics.py next to a script breaks the imports of the script
        old, data = self._edited, self._as_edited()
        kept, n = old.path.name if old and data is not None else None, 1
        if old and data is not None:
            if _signature(old.doc) == _signature(self._doc):
                return {"path": str(old.path)}  # nothing new here: the file stays as it is, also with changes that were not loaded yet
            if data == old.data and not old.keep and (old.base is None or any(d is old.base for d in self._hist[: self._pos + 1])):
                try:
                    return self.save_script(str(old.path), overwrite=True, with_data=True, keep_data=True)
                except Exists as e:  # a data file was changed, or is the person's own: all goes under a new name
                    kept = e.file
        same = None if any(s.id in self._inputs for s in self._doc.steps) else self.export("py", self.cwd)["text"].encode()
        copy_stem, copy_n = _next_copy_base(stem)
        while True:
            p = self.cwd / (f"{stem}.py" if n == 1 else f"{copy_stem}_{copy_n + n - 2}.py")
            if (old and p == old.path) or p.is_dir() or (p.is_file() and not os.access(p, os.R_OK)):  # already handled, or taken and unreadable
                kept, n = kept or p.name, n + 1
                continue
            if same and p.is_file() and p.read_bytes() == same:  # saved from the same work before, in another session
                self._edited = _Edited(p, same, self._doc)
                return {"path": str(p)}
            try:
                return {**self.save_script(str(p), with_data=True), **({"kept": kept} if kept else {})}
            except Exists:
                kept, n = kept or p.name, n + 1

    def open_editor(self) -> dict:
        """Save the script next to the data and open it in a code editor. The script is kept when no editor can be opened."""
        with self._lock:
            try:
                out = self._save_for_editor()
            except OSError as e:
                raise OpError(f"The script could not be saved in {self.cwd}: {e.strerror or e}.") from None
            p = Path(out["path"])
        name = problem = None
        try:
            found = editor.find()
            if found:
                editor.launch(*found, p)
                name = found[1]
            else:
                problem = "No code editor was found. Open the file yourself, or set BAMBOOSHEET_EDITOR to the command of your editor."
        except OpError as e:
            problem = str(e)
        return {**out, "editor": name, "problem": problem}

    def _as_edited(self) -> bytes | None:
        """What is in the script of the code editor now; None when it cannot be read (an editor may replace the file as it saves)."""
        try:
            return self._edited.path.read_bytes() if self._edited else None
        except OSError:
            return None

    def editor_check(self) -> dict:
        """Was the script changed in the code editor? Asked often, so it does not wait for a step that is running."""
        old, data = self._edited, self._as_edited()
        if old is None:
            return {"name": None, "changed": False}
        if data is None or data == old.data or not data.strip():  # empty: most likely in the middle of being saved
            return {"name": old.path.name, "changed": False}
        hist, pos = self._hist, self._pos
        cur = hist[min(pos, len(hist) - 1)]
        return {"name": old.path.name, "changed": True, "version": hashlib.sha1(data).hexdigest(),
                "newer": _signature(old.doc) != _signature(cur)}  # steps were changed here too: loading replaces them

    def editor_reload(self) -> dict:
        """Load the script as it was saved in the code editor. One undo brings back the document from before."""
        with self._lock:
            old, data = self._edited, self._as_edited()
            if old is None:
                raise OpError("No script is open in a code editor.")
            if data is None:
                raise OpError(f"Cannot read {old.path.name}.")
            if not data.strip():
                raise OpError(f"{old.path.name} is empty, so nothing was loaded.")
            return self.load_script(old.path, reuse=self._doc)

    def _relative_names(self, p: Path) -> str | None:
        """A sentence when hand-written code reads or writes files by relative name and the script now lives in another folder."""
        if p.parent.resolve() == self.cwd.resolve():
            return None
        calls = re.compile(r"read_\w+|open|to_\w+|savefig|load|loadtxt|save\w*")
        found: dict = {}
        for s in self._doc.steps:
            if s.off or s.info or s.id in self._inputs:
                continue
            try:
                tree = ast.parse(s.code)
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.Call) and calls.fullmatch(n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")):
                    for a in n.args[:1] + [k.value for k in n.keywords if k.arg in ("path", "filepath_or_buffer", "fname", "file")]:
                        if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value and not Path(a.value).is_absolute() \
                                and "://" not in a.value:
                            found[a.value] = None
        if not found:
            return None
        names = ", ".join(list(found)[:3]) + (", ..." if len(found) > 3 else "")
        return (f"The script reads or writes files by relative name ({names}), so it only finds them when run from {self.cwd}. "
                "Run it from there, or write the full paths.")

    _EXACT_ROWS = 2_000_000  # above this, compare dtypes, labels, counts and a sample of rows instead of every value

    @staticmethod
    def _same_frame(a: pd.DataFrame, b: pd.DataFrame) -> bool:
        """True when b is a (value, dtype, index and column label) exact copy of a."""
        if a.shape != b.shape or list(a.dtypes) != list(b.dtypes) or list(a.columns) != list(b.columns) or \
                [type(c) for c in a.columns] != [type(c) for c in b.columns] or a.columns.names != b.columns.names or \
                a.index.names != b.index.names or a.index.dtype != b.index.dtype:
            return False
        if len(a) > Session._EXACT_ROWS:  # too slow to compare it all: the index, the counts of blanks and 10,000 rows spread over it
            pick = np.linspace(0, len(a) - 1, 10_000).astype(int)
            if not a.index[pick].equals(b.index[pick]) or not a.isna().sum().equals(b.isna().sum()):
                return False
            a, b = a.iloc[pick], b.iloc[pick]
        try:
            pd.testing.assert_frame_equal(a, b, check_exact=True, check_flags=False)
            return a.index.equals(b.index) or a.index.isna().all()
        except (AssertionError, TypeError, ValueError):
            return False

    def _data_files(self, script: Path, overwrite: bool, keep_data: bool = False) -> tuple[dict, list]:
        """Write the data passed in from Python. Returns (step id -> code that loads its frames, files written). All are made
        under other names first, so a frame that cannot be saved leaves the files there were."""
        todo, taken = [], set()
        for s in self._doc.steps:
            for name, df in self._inputs.get(s.id, {}).items():
                stem = re.sub(r"[^\w.-]+", "_", f"{script.stem}_{name}")
                if stem in taken:
                    raise OpError(f"Two frames would be saved as {stem}. Rename one of them.")
                taken.add(stem)
                for ext in (".parquet", ".pkl"):
                    if (script.parent / (stem + ext)).exists() and not overwrite:
                        raise Exists(f"{stem + ext} already exists.")
                todo.append((s.id, name, df, script.parent / stem))
        made, loads, written = [], {}, []  # made: (step id, name, file under another name, file)
        try:
            for sid, name, df, base in todo:
                tmp = base.with_name(f".{base.name}.{os.getpid()}.parquet")
                try:
                    try:
                        df.to_parquet(tmp)
                        if not self._same_frame(df, pd.read_parquet(tmp)):
                            raise ValueError("parquet changes the data")
                        made.append((sid, name, tmp, base.with_name(base.name + ".parquet")))
                    except Exception:  # complex numbers, mixed kinds, Arrow lists, other dtypes: parquet cannot keep them exactly
                        tmp.unlink(missing_ok=True)
                        tmp = tmp.with_suffix(".pkl")
                        made.append((sid, name, tmp, base.with_name(base.name + ".pkl")))
                        df.to_pickle(tmp)
                except Exception as e:
                    raise OpError(f"Could not save the data of {name}: {e}") from None
            for _, _, tmp, target in made:
                if keep_data and target.exists() and not (target.is_file() and os.access(target, os.R_OK)
                                                           and _digest(target) in (self._wrote.get(target), _digest(tmp))):
                    e = Exists(f"{target.name} was changed, so it was not written over.")
                    e.file = target.name
                    raise e
            for sid, name, tmp, target in made:
                try:
                    digest = _digest(tmp)
                    if not target.exists() or _digest(target) != digest:
                        os.replace(tmp, target.resolve() if target.is_symlink() else target)
                except OSError as e:
                    raise OpError(f"Could not save the data of {name}: {e.strerror or e}") from None
                self._wrote[target] = digest
                written.append(target)
                shown = loaders.shown(target, self.cwd) if script.parent.resolve() == self.cwd.resolve() else str(target)
                loads.setdefault(sid, []).append(f"{name} = pd.read_{"pickle" if target.suffix == ".pkl" else "parquet"}({lit(shown)})")
        finally:
            for _, _, tmp, _ in made:
                tmp.unlink(missing_ok=True)
        return {k: "\n".join(v) for k, v in loads.items()}, written
