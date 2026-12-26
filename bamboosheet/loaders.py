"""Code that opens and saves data files. Nothing is loaded here beyond small samples used to choose arguments."""

from __future__ import annotations

import ast
import codecs
import copy
import csv
import datetime
import io
import json
import mmap
import os
import re
import threading
from collections import Counter
from itertools import islice
from pathlib import Path

import numpy as np
import pandas as pd

from . import xlsxbig
from .codegen import Generated, OpError, lit, unique_name

EXTENSIONS = (".csv", ".tsv", ".txt", ".xlsx", ".xls", ".json", ".parquet", ".feather")
SAVE_EXTENSIONS = (".csv", ".xlsx", ".parquet", ".json")

csv.field_size_limit(1 << 30)  # a very wide line is one field when it is read with the wrong separator
_HEAD = 4 << 20  # bytes looked at to choose encoding and delimiter
_WIDE = 500  # columns from which a file is checked in a cheaper way
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$")
_ISO_ZONE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$")


def absolute(path, cwd=None) -> Path:
    p = Path(os.path.expanduser(str(path)))
    return Path(os.path.abspath(p if p.is_absolute() else Path(cwd or os.getcwd()) / p))


def shown(p: Path, cwd) -> str:
    """The path as written in code: relative when the file is under the session folder, else absolute. A relative path
    gets forward slashes, which work everywhere, so a script made on Windows also runs on a Mac or Linux."""
    if cwd:
        for q in (p, p.resolve()):
            try:
                return q.relative_to(Path(cwd).resolve()).as_posix()
            except ValueError:
                pass
    return str(p)


NAME_LENGTH = 24  # a sheet name up to this long is the file name as it is
_DATE_IN_NAME = re.compile(r"(?<!\d)(?:\d{4}[-._]\d{1,2}[-._]\d{1,2}|\d{1,2}[-._]\d{1,2}[-._]\d{4}|(?:19|20)\d{6})(?!\d)")
_TIME_IN_NAME = re.compile(r"(?<!\d)\d{1,2}[-.:_]\d{2}[-.:_]\d{2}(?:[.,]\d+)?(?!\d)")


def sheet_name(p: Path, taken, again: bool = False) -> str:
    """The name of the sheet a file becomes. A long file name (over NAME_LENGTH characters) loses the dates and times in it and
    the rest is joined: `31.07.2026_i3_2026-07-31_14-56-59_ch2_gages` -> `i3_ch2_gages`. A name that is taken gets what tells the
    files apart: the folder, then the time, then the date (else the long name, else a number)."""
    taken = set(taken)
    full = unique_name(p.stem, set())
    dates = _DATE_IN_NAME.findall(p.stem)
    times = _TIME_IN_NAME.findall(_DATE_IN_NAME.sub(" ", p.stem))
    rest = re.findall(r"[A-Za-z0-9]+", _TIME_IN_NAME.sub(" ", _DATE_IN_NAME.sub(" ", p.stem))) if len(full) > NAME_LENGTH else []
    base = unique_name("_".join(rest), set()) if rest else full
    if base in taken and again:
        return unique_name(base, taken)
    digits = lambda x: re.sub(r"\D", "", x)  # noqa: E731
    options = [base]
    if p.parent.name and p.parent.name.lower() not in base.lower():
        options.append(f"{base}_{p.parent.name}")
    if times:
        options.append(f"{base}_{digits(times[0])}")
    if dates and times:
        options.append(f"{base}_{digits(dates[0])}_{digits(times[0])}")
    options.append(full)
    for name in options:
        name = unique_name(name, set())
        if name not in taken:
            return name
    return unique_name(full, taken)


def open_code(path, frames, cwd=None, report: dict | None = None, **opts) -> list[Generated]:
    """Code that loads one file. `frames` are the existing sheets (names to avoid).
    Options: see `_text_settings`; again (this same file is open already); columns and nrows (csv, parquet, feather) to load only part of it.
    `report` (a dict) gets what the answer says about the import: ambiguous_dates (columns whose dates could be read two ways) and
    what import_notice needs to find values that could not be read."""
    p = absolute(path, cwd)
    ext = p.suffix.lower()
    if p.is_dir():
        raise OpError(f"{p.name} is a folder. Pick a file inside it.")
    if not p.is_file():
        raise OpError(f"There is no file at {p}.")
    if ext not in EXTENSIONS:
        raise OpError(f"Cannot open {ext or 'this kind of'} files. Supported: {', '.join(EXTENSIONS)}.")
    taken = set(frames)
    name = unique_name(opts["name"], set()) if opts.get("name") else sheet_name(p, taken, bool(opts.get("again")))
    try:
        if ext in (".xlsx", ".xls"):
            code, names = _excel(p, name, taken, shown(p, cwd), opts, report)
        elif ext in (".csv", ".tsv", ".txt"):
            code, names = _delimited(p, ext, name, opts, shown(p, cwd), report), [name]
        elif ext == ".json":
            code, names = _json(p, name, shown(p, cwd)), [name]
        else:
            args = [lit(shown(p, cwd))] + ([f"columns={lit(list(opts['columns']))}"] if opts.get("columns") else [])
            if opts.get("nrows") and ext == ".parquet":  # only the row groups that hold the first rows are read
                import pyarrow.parquet as pq

                meta, groups, got = pq.ParquetFile(p).metadata, [], 0
                for i in range(meta.num_row_groups):
                    if got >= int(opts["nrows"]):
                        break
                    groups.append(i)
                    got += meta.row_group(i).num_rows
                cols = f", columns={lit(list(opts['columns']))}" if opts.get("columns") else ""
                code = f"import pyarrow.parquet as pq\n\n{name} = pq.ParquetFile({lit(shown(p, cwd))}).read_row_groups({lit(groups)}{cols}).to_pandas().head({int(opts['nrows'])}){_copy_note(p, ext)}"
                names = [name]
            elif opts.get("nrows") and ext == ".feather":
                cols = f", columns={lit(list(opts['columns']))}" if opts.get("columns") else ""
                code = (f"import pyarrow.feather as feather\n\n{name} = feather.read_table({lit(shown(p, cwd))}{cols}, memory_map=True)"
                        f".slice(0, {int(opts['nrows'])}).to_pandas()")
                names = [name]
            else:
                tail = f".head({int(opts['nrows'])})" if opts.get("nrows") else ""
                code, names = f"{name} = pd.read_{ext[1:]}({', '.join(args)}){tail}{_copy_note(p, ext)}", [name]
    except OpError:
        raise
    except ImportError as e:
        raise OpError(f"Reading {ext} files needs the package {e.name or ('xlrd' if ext == '.xls' else 'openpyxl' if ext == '.xlsx' else 'pyarrow')}. Install it or save the file as .csv.") from None
    except Exception as e:  # unreadable file, bad zip, parser errors
        raise OpError(f"Could not read {p.name}: {_first_line(e)}") from None
    return [Generated(f"Load {p.name}", code, select=names[0])]


def _copy_note(p: Path, ext: str) -> str:
    """The category columns of a parquet file are read-only until copied: a script that fills one in would stop with "assignment destination is read-only"."""
    if ext != ".parquet":
        return ""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq

        if any(pa.types.is_dictionary(f.type) for f in pq.read_schema(p)):
            return ".copy()  # a copy, because the category columns of a parquet file are read-only"
    except Exception:
        pass
    return ""


BIG_TEXT = 200 << 20  # a text file over this is looked at from disk
FIRST_BYTES = 16 << 20  # about this much text is loaded of a big file at first
TEXT = (".csv", ".tsv", ".txt")


def is_big_text(path, cwd=None) -> bool:
    p = absolute(path, cwd)
    try:
        return p.suffix.lower() in TEXT and p.stat().st_size > BIG_TEXT
    except OSError:
        return False


def first_rows(path, cwd=None, options=None) -> int:
    """How many rows of a big text file are loaded at first: as many as fit in FIRST_BYTES of text, 50 to 100,000."""
    p = absolute(path, cwd)
    raw = _head(p)
    lines = raw.split(b"\n")[:-1]
    skip = (options or {}).get("skip")
    if skip is None:
        try:
            skip = _title_lines(_decode(raw, True)[1], _sniff_sep(_decode(raw, True)[1], p.suffix.lower()))
        except Exception:
            skip = 0
    body = lines[skip + 1:] or lines
    body = [len(x) + 1 for x in body[1:]] or [len(x) + 1 for x in body]  # the line under the header may be a name row: still counts
    avg = sum(body) / max(1, len(body))
    return int(min(100_000, max(50, FIRST_BYTES // max(avg, 1))))


def note_lines(path, cwd=None, skip: int | None = None) -> dict:
    """The note lines above the table of a text file as {name: value} (`Units:\tmicrostrain` -> {"Units": "microstrain"}).
    Reads the head of the file only. `skip`: how many lines stand above the header (found by itself when left out)."""
    p = absolute(path, cwd)
    if p.suffix.lower() not in TEXT or not p.is_file():
        return {}
    raw = _head(p)
    text = _decode(raw, p.stat().st_size > len(raw))[1]
    sep = _sniff_sep(text, p.suffix.lower())
    if skip is None:
        skip = _title_lines(text, sep)
    out = {}
    for line in text.split("\n")[:skip]:
        line = line.rstrip("\r")
        if len(sep) == 1 and sep in line:
            key, *rest = line.split(sep)
            value = next((v.strip() for v in rest if v.strip()), "")
        elif ":" in line:
            key, _, value = line.partition(":")
        else:
            continue
        key = key.strip().rstrip(":").strip()
        if key and key not in out:
            out[key] = value.strip()[:200]
    return out


def file_read_args(args: dict, names) -> dict:
    """The reader arguments of a load step, for reading only these columns (all rows): no row limit, dtype and dates only for them."""
    names = list(names)
    out = {k: v for k, v in args.items() if k not in ("nrows", "chunksize", "usecols", "dtype", "parse_dates", "date_format", "skiprows")}
    if "skiprows" in args:
        out["skiprows"] = args["skiprows"]
    dtype = {c: d for c, d in (args.get("dtype") or {}).items() if c in names}
    if dtype:
        out["dtype"] = dtype
    dates = [c for c in args.get("parse_dates") or [] if c in names]
    if dates:
        out["parse_dates"] = dates
        fmt = args.get("date_format")
        out["date_format"] = {c: f for c, f in fmt.items() if c in dates} if isinstance(fmt, dict) else fmt
    out["usecols"] = names
    return out


def disk_plan(path, cwd, opts) -> dict:
    """How a text file is read, for looking at its later rows from disk: sep, encoding, skip, header, the reader's arguments."""
    p = absolute(path, cwd)
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime_ns, json.dumps(opts, sort_keys=True, default=str))
    with _PLANS_LOCK:
        if key in _PLANS:
            return copy.deepcopy(_PLANS[key])
    args, after, facts = _text_settings(p, p.suffix.lower(), opts)
    plan = {k: facts[k] for k in ("sep", "encoding", "skip", "header", "columns")}
    entry = {**plan, "args": args, "after": after, "rows": args.get("skiprows")}
    with _PLANS_LOCK:
        _PLANS[key] = entry
        while len(_PLANS) > 8:
            _PLANS.pop(next(iter(_PLANS)))
    return copy.deepcopy(entry)


_PLANS: dict = {}
_PLANS_LOCK = threading.Lock()


def _first_line(e) -> str:
    text = (str(e).strip().splitlines() or [type(e).__name__])[0][:300]
    m = re.search(r"Expected (\d+) fields in line (\d+), saw (\d+)", text)
    return f"line {m[2]} has {m[3]} values, but the lines above have {m[1]}." if m else text


def _head(p: Path) -> bytes:
    with p.open("rb") as f:
        return f.read(_HEAD)


def _decode(raw: bytes, more: bool) -> tuple[str, str]:
    """(encoding to pass to pandas, decoded text). `more` says the data is cut off, so a split character is fine."""
    for bom, enc in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(bom):
            return enc, codecs.getincrementaldecoder(enc)().decode(raw, final=not more).lstrip("﻿")
    if raw.count(0) > len(raw) // 5:  # UTF-16 without a mark: every second byte of ordinary text is zero
        enc = "utf-16-le" if raw[1::2].count(0) >= raw[::2].count(0) else "utf-16-be"
        return enc, codecs.getincrementaldecoder(enc)("replace").decode(raw)
    for enc in ("utf-8", "cp1252"):
        try:
            return enc, codecs.getincrementaldecoder(enc)().decode(raw, final=not more)
        except UnicodeDecodeError:
            pass
    return "latin-1", raw.decode("latin-1")


def _whole_encoding(p: Path) -> str:
    """"utf-8", "cp1252", or "latin-1" when a byte far down in a big file is not valid in the earlier encoding."""
    for enc in ("utf-8", "cp1252"):
        check = codecs.getincrementaldecoder(enc)()
        with p.open("rb") as f:
            try:
                while piece := f.read(16 << 20):
                    check.decode(piece)
                check.decode(b"", final=True)
                return enc
            except UnicodeDecodeError:
                pass
    return "latin-1"


_THOUSANDS_NUMBER = re.compile(r"\s*[-+]?[1-9]\d{0,2}(,\d{3})+(\.\d+)?\s*")
_DECIMAL_NUMBER = re.compile(r"\s*[-+]?\d+,\d+([eE][+-]?\d+)?\s*")


def _lone_column(rows: list, text: str) -> dict | None:
    """One column whose values hold commas that are not separators ("x" above "1,5" or "1,200" or "Smith, J"): None when the file is
    not like that. Else {sep: a character that is not in the file, so that the line is one value, kind: "decimal", "thousands" or
    "text", ambiguous: the commas could be read both ways}. Three digits after the only comma ("1,234") are read as thousands."""
    rows = [r for r in rows if r]
    if len(rows) < 2 or len(rows[0]) != 1:
        return None
    body = rows[1:]
    with_comma = [",".join(r) for r in body if len(r) > 1]
    if not with_comma:
        return None
    sep = next((c for c in (";", "\t", "|") if c not in text), None)
    if sep is None:
        return None
    plain = [r[0] for r in body if len(r) == 1 and r[0].strip()]
    ints = all(re.fullmatch(r"\s*[-+]?(\d+([eE][+-]?\d+)?|inf)\s*", v) for v in plain)  # also what pandas writes for 1e21 and infinity
    points = all(re.fullmatch(r"\s*[-+]?(\d+(\.\d+)?([eE][+-]?\d+)?|inf)\s*", v) for v in plain)
    thousands = all(_THOUSANDS_NUMBER.fullmatch(v) for v in with_comma) and points
    decimal = all(_DECIMAL_NUMBER.fullmatch(v) for v in with_comma) and ints
    kind = "thousands" if thousands else "decimal" if decimal else "text"
    if kind == "text" and _under_notes(rows):  # a title above a table of words
        return None
    return {"sep": sep, "kind": kind, "ambiguous": thousands and decimal and not any(v.count(",") > 1 for v in with_comma)}


def _extra_empty(rows: list) -> bool:
    """Does every line under the header end in one empty field more than the header has ("a,b" above "1,2,")?"""
    rows = [r for r in rows if r and (len(r) > 1 or r[0].strip())]
    return len(rows) > 1 and all(len(r) == len(rows[0]) + 1 and not r[-1] for r in rows[1:])


def _trailing_sep(text: str, sep: str, skip, more: bool) -> bool:
    """A separator at the end of the data lines only. pandas would silently take the first field of each as the index, and every
    value would move one column to the left: index_col=False stops that. `skip`: lines above the header, or the lines left out."""
    if len(sep) > 1:
        return False
    lines = (_whole_lines(text) if more else text).splitlines()
    lines = lines[skip:] if isinstance(skip, int) else [x for i, x in enumerate(lines) if i not in set(skip)]
    return _extra_empty(list(islice(csv.reader(lines, delimiter=sep), 2001)))


def _sniff_sep(text: str, ext: str) -> str:
    lines = text.splitlines()[:40]
    if len(text) >= _HEAD:
        lines = lines[:-1]  # last line is cut off
    best, best_n, best_share = None, 1, 0.0
    lone = _lone_column([r for r in csv.reader(text.splitlines()[:5000 if len(text) < _HEAD else 4999], delimiter=",")], text)
    for sep in (",", ";", "\t", "|"):
        rows = [r for r in csv.reader(lines, delimiter=sep) if r]
        if rows and len(rows[0]) > 1 and _extra_empty(rows):  # the header has one field less than the lines under it
            rows = rows[1:]
        counts = Counter(len(r) for r in rows)
        if not counts:
            continue
        if sep == "," and lone:
            continue
        n, freq = counts.most_common(1)[0]
        share = freq / sum(counts.values())
        if n > 1 and share >= 0.8 and (share, n) > (best_share, best_n):  # the character that splits the most lines the same way
            best, best_n, best_share = sep, n, share
    if best:
        return best
    for sep in (";", "\t", "|"):  # a short table under many lines of notes
        if _under_notes([r for r in csv.reader(lines, delimiter=sep)]):
            return sep
    if lone:
        return lone["sep"]  # no such character in the file, so it is one column; the commas are part of the values
    if _under_notes([r for r in csv.reader(lines)]):
        return ","
    return "\t" if ext == ".tsv" else r"\s+" if ext == ".txt" and re.search(r"\S\s+\S", text) else ","


def _delimited(p: Path, ext: str, name: str, opts, shown_path: str, report: dict | None = None) -> str:
    args, after, facts = _text_settings(p, ext, opts)
    if report is not None:
        report["ambiguous_dates"] = list(facts["ambiguous"])
        report["utc"] = list(facts["utc"])
        report["notes"] = list(facts["notes"])
        report["reads"] = [] if facts.get("chunk") else [("text", p, None, args, after)]
    if facts.get("chunk"):
        read = _call(f"pd.read_csv({lit(shown_path)}", args)
        first = f"{name} = pd.concat([c[{_mask(facts['chunk'])}] for c in {read}], ignore_index=True)"
        return "\n".join([first, *_after_code(name, after)])
    return "\n".join([_call(f"{name} = pd.read_csv({lit(shown_path)}", args), *_after_code(name, after)])


def _call(start: str, args: dict) -> str:
    """The call with its arguments, `args` being the values themselves so that the preview can use them too."""
    def show(k, v):
        if k == "skiprows" and isinstance(v, list):  # lines above the header, then single lines or runs of lines
            parts, i = [], 0
            while i < len(v):
                j = i
                while j + 1 < len(v) and v[j + 1] == v[j] + 1:
                    j += 1
                if j - i >= 3 and (i or j >= 3):
                    parts.append(f"*range({v[j] + 1})" if v[i] == 0 else f"*range({v[i]}, {v[j] + 1})")
                else:
                    parts += [str(x) for x in v[i:j + 1]]
                i = j + 1
            return "[" + ", ".join(parts) + "]" if any(p.startswith("*") for p in parts) else lit(v)
        return "{" + ", ".join(f"{lit(a)}: {lit(b)}" for a, b in v.items()) + "}" if isinstance(v, dict) else lit(v)

    return ", ".join([start, *(f"{k}={show(k, v)}" for k, v in args.items())]) + ")"


def _expr(ref: str, kind) -> str:
    """The code that reads column `ref` as the kind a person chose. `kind`: "number", "date", "day_first" (older ways of writing it),
    ("number", decimal, thousands), ("date", (("format", "%d/%m/%Y"),)) or ("utc",)."""
    if kind == "number":
        return f'pd.to_numeric({ref}, errors="coerce")'
    if kind == "boolean":  # true/false with blanks: the reader makes 1.0 and 0.0 of them
        return f'{ref}.astype("boolean")'
    if kind in ("date", "day_first"):
        return f'pd.to_datetime({ref}, errors="coerce", format="mixed"{", dayfirst=True" if kind == "day_first" else ""})'
    if kind[0] == "number":
        text = ref
        if kind[2]:
            text += f".str.replace({lit(kind[2])}, \"\")"
        if kind[1] != ".":
            text += f'.str.replace({lit(kind[1])}, ".")'
        return f'pd.to_numeric({text}, errors="coerce")'
    if kind[0] == "utc":
        return f'pd.to_datetime({ref}, errors="coerce", utc=True)'
    return f'pd.to_datetime({ref}, errors="coerce"' + "".join(f", {k}={lit(v)}" for k, v in kind[1]) + ")"


def _convert(col: pd.Series, kind) -> pd.Series:
    """What `_expr` does, run here."""
    if kind == "number":
        return pd.to_numeric(col, errors="coerce")
    if kind == "boolean":
        return col.astype("boolean")
    if kind in ("date", "day_first"):
        return pd.to_datetime(col, errors="coerce", format="mixed", dayfirst=kind == "day_first")
    if kind[0] == "number":
        text = col if pd.api.types.is_string_dtype(col) or col.dtype == object else col.astype("string")
        if kind[2]:
            text = text.str.replace(kind[2], "", regex=False)
        return pd.to_numeric(text.str.replace(kind[1], ".", regex=False) if kind[1] != "." else text, errors="coerce")
    if kind[0] == "utc":
        return pd.to_datetime(col, errors="coerce", utc=True)
    return pd.to_datetime(col, errors="coerce", **dict(kind[1]))


def _after_code(name: str, after: list) -> list[str]:
    """Lines for the columns whose kind was chosen by hand and that the reader itself cannot turn into it."""
    return [f"{name}[{lit(c)}] = " + _expr(f"{name}[{lit(c)}]", kind) for c, kind in after]


def _after_do(df: pd.DataFrame, after: list) -> pd.DataFrame:
    for c, kind in after:
        df[c] = _convert(df[c], kind)
    return df


class _Args:
    """The little part of an op's context that ops._date_args uses."""

    def __init__(self, day_first):
        self.day_first, self.notes = day_first, []

    def get(self, key, default=None):
        return self.day_first if key == "day_first" else default


def _date_kind(values: pd.Series, day_first, ambiguous: list, name) -> tuple:
    """How to read a column of date texts that a person called a date: the way `change type` reads it, one format for the
    whole column. A column that cannot be told (03/04/2024 only) is read month first and its name added to `ambiguous`."""
    from .ops import _date_args

    text = values.dropna().astype(str).str.strip().drop_duplicates()
    ctx = _Args(True if day_first else None)
    try:
        args = _date_args(ctx, text) or ', format="mixed"'
    except OpError:
        args, ctx.notes = ', format="mixed"', ["month first"]
    if "month first" in ctx.notes:
        ambiguous.append(name)
    call = ast.parse(f"f({args[2:]})", mode="eval").body
    return ("date", tuple((k.arg, ast.literal_eval(k.value)) for k in call.keywords))


def _number_kind(values: pd.Series, decimal: str, thousands: str):
    """How to read a column of number texts: "number" when plain, else with the decimal sign and thousands sign it is written in."""
    vals = values.dropna().astype(str)
    if decimal == "." and not thousands:
        comma = vals.map(lambda v: bool(_COMMA_NUMBER.fullmatch(v)) and "," in v)
        point = vals.map(lambda v: bool(_POINT_NUMBER.fullmatch(v)) and "." in v)
        if comma.any() and not point.any():
            return ("number", ",", "." if vals.str.contains(".", regex=False).any() else "")
        return "number"
    return ("number", decimal, thousands) if (decimal, thousands) != (".", "") else "number"


def _skiprows(skip: int, drop) -> int | list:
    drop = sorted({int(n) - 1 for n in drop or [] if int(n) > skip})
    return [*range(skip), *drop] if drop else skip


def _by_column(kinds, columns) -> dict:
    """{column: kind} from {name or position: kind}."""
    out = {}
    for k, kind in (kinds or {}).items():
        if kind not in ("text", "number", "date"):
            raise OpError('The type of a column must be "text", "number" or "date".')
        if k not in columns:
            if not str(k).isdigit() or int(k) >= len(columns):
                raise OpError(f'There is no column "{k}".')
            k = columns[int(k)]
        out[k] = kind
    return out


def _text_settings(p: Path, ext: str, opts, quick: bool = False) -> tuple[dict, list, dict]:
    """How to read a text file: (arguments for read_csv, [(column, kind)] to convert afterwards, facts for the import window).
    Everything in `opts` is taken as it is, the rest is detected. `quick` looks at the start of the file only."""
    raw = _head(p)
    if not raw.strip():
        raise OpError(f"{p.name} is empty.")
    more = p.stat().st_size > len(raw)
    chosen_rows = opts.get("nrows") or ((opts.get("rows") or opts.get("keep_rows")) and p.stat().st_size > BIG_TEXT)
    if more and chosen_rows and not quick and raw.count(b"\n") >= 40:
        quick = True  # only the start of the file is loaded: the rest is neither scanned nor decoded now, the types are settled when more is loaded
    if opts.get("encoding"):
        enc = opts["encoding"]
        try:
            text = codecs.getincrementaldecoder(enc)().decode(raw, final=not more).lstrip("\ufeff")
        except LookupError:
            raise OpError(f'There is no encoding called "{enc}".') from None
        except UnicodeDecodeError:
            raise OpError(f"This file is not written in {enc}.") from None
    else:
        enc, text = _decode(raw, more)
        if enc == "utf-8" and more and not quick:
            enc = _whole_encoding(p)
    sep = opts.get("sep") or _sniff_sep(text, ext)
    if len(sep) > 1 and sep != r"\s+":
        raise OpError("The separator must be one character.")
    skip = int(opts["skip"]) if opts.get("skip") is not None else _title_lines(text, sep)
    if skip < 0:
        raise OpError("The number of lines to skip cannot be below 0.")
    header = opts["header"] if opts.get("header") is not None else not _no_header(text, sep, skip)
    rows = _skiprows(skip, opts.get("drop"))
    facts = {"text": text, "more": more, "encoding": enc, "sep": sep, "skip": skip, "header": bool(header)}

    args = {}
    if enc != "utf-8":  # a UTF-8 mark at the start is dropped by pandas itself
        args["encoding"] = enc
    if sep != ",":
        args["sep"] = sep
    if rows:
        args["skiprows"] = rows
    if not header:
        args["header"] = None
    trailing = bool(header) and _trailing_sep(text, sep, rows, more)
    if trailing:
        args["index_col"] = False
    kw = dict(sep=sep, encoding=enc, skiprows=rows, engine="python" if len(sep) > 1 else "c", **({} if header else {"header": None}),
              **({"index_col": False} if trailing else {}))

    def read(**more_args):
        return pd.read_csv(io.StringIO(_whole_lines(text)) if quick and more else p, **{**kw, **more_args})

    fast = _head_names(text, sep, skip, header, rows) if quick and more else None  # a very wide header: pandas would build a frame of every column to say it
    try:
        names = pd.Index(fast[0]) if fast else read(nrows=0 if header else 1).columns
    except pd.errors.EmptyDataError:
        raise OpError("Nothing is left to read. Skip fewer lines.") from None
    use = [c for c in names if c in set(opts["columns"])] if opts.get("columns") else None
    if opts.get("columns"):
        if not use:
            raise OpError("The chosen columns are not in this file.")
        args["usecols"] = use
    chosen = _by_column(opts.get("kinds"), names)
    if use:
        chosen = {c: k for c, k in chosen.items() if c in use}
    wide = len(names) > _WIDE
    look = names
    if wide:  # decimals need no closer look, so only the few other columns are read as text
        if fast:
            look = [i for i in fast[1] if (names[i] in chosen or fast[1][i]) and (not use or names[i] in use)][:_WIDE]
            look = sorted(set(look) | {i for i, c in enumerate(names) if c in chosen and (not use or c in use)})[:_WIDE]
        else:
            typed = read(nrows=100, low_memory=False)
            look = [i for i, d in enumerate(typed.dtypes) if (d != "float64" or names[i] in chosen) and (not use or names[i] in use)][:_WIDE]
        sample = read(nrows=2000 if len(look) < 50 else 200, dtype=str, usecols=look, **_RAW)
    else:
        sample = read(nrows=2000, dtype=str, **_RAW)
        if use:
            sample = sample[[c for c in sample.columns if c in use]]
    if len(sep) == 1 and not wide and header and not quick:
        sample = _with_later_rows(p, enc, sep, rows, sample, use, trailing)
    sample, missing = _split_missing(sample)
    extra = [str(x) for x in opts.get("missing") or []]
    if extra:
        sample = sample.mask(sample.isin(extra))
        missing = {**missing, "na_values": [*missing.get("na_values", []), *extra]}
    ids = [c for c in sample.columns if _is_code(sample[c]) and c not in chosen]
    ids += [c for c in sample.columns if chosen.get(c) == "text"]
    free = [c for c in sample.columns if chosen.get(c, "date") == "date"]  # may be a date
    dates = [c for c in free if _is_iso_dates(sample[c])]
    dotted = [c for c in free if _is_dotted_dates(sample[c])]
    decimal, thousands = opts.get("decimal"), opts.get("thousands")
    notes = []
    lone = _lone_column(list(csv.reader(text.splitlines()[:5000], delimiter=",")), text) if not opts.get("sep") and sep != "," else None
    if lone and lone["sep"] == sep and decimal is None and thousands is None:  # one column with commas in its values: said, whatever the reading
        decimal, thousands = {"thousands": (".", ","), "decimal": (",", None)}.get(lone["kind"], (".", None))
        name = names[0] if len(names) else "the column"
        if lone["kind"] == "thousands":
            how = (f'The commas in "{name}" are read as thousands separators (1,234 is 1234)' + (", but they could also be decimal commas (1,234 as 1.234)" if lone["ambiguous"] else ""))
        elif lone["kind"] == "decimal":
            how = f'The commas in "{name}" are read as decimal commas (1,5 is 1.5)'
        else:
            how = f'The values of "{name}" hold commas that are not read as separators: the file is one column of text'
        notes.append(how + ". Open with settings changes how the file is read.")
    if sep != "," and decimal is None:
        comma = [c for c in sample.columns if _all(sample[c], _COMMA_NUMBER) and sample[c].str.contains(",", regex=False).any()]
        point = any(_all(sample[c], _POINT_NUMBER) and sample[c].str.contains(".", regex=False).any() for c in sample.columns if c not in dotted) or (
            wide and len(look) < len(names))
        if comma:
            decimal = ","
            if thousands is None and any(sample[c].str.contains(".", regex=False).any() for c in comma) and not point:
                thousands = "."
                # "1.2.3" and the like would lose their dots (valid grouped whole numbers like "1.000.000" stay numbers)
                grouped = re.compile(r"\s*[+-]?\d{1,3}(\.\d{3})+\s*")
                ids += [c for c in sample.columns if c not in comma + dates + dotted + ids and chosen.get(c) != "number"
                        and not _all(sample[c], grouped) and sample[c].str.contains(r"^[\d.]*\.[\d.]*$", na=False).any()]
    decimal, thousands = decimal or ".", thousands or ""
    if decimal == thousands:
        raise OpError("The decimal sign and the thousands sign must be different.")
    if decimal != ".":
        args["decimal"] = decimal
    if thousands:
        args["thousands"] = thousands
    after, ambiguous = [], []
    mixed = [c for c in dates if len(_offsets(sample[c])) > 1]  # different offsets in one column: pandas leaves it as text
    dates = [c for c in dates if c not in mixed]
    after += [(c, ("utc",)) for c in mixed]
    for c, kind in chosen.items():
        if kind == "date" and c not in dates + dotted + mixed:
            after.append((c, _date_kind(sample[c], opts.get("day_first"), ambiguous, c)))
        elif kind == "number":
            sign = re.escape(decimal)
            if not thousands:
                plain = re.compile(rf"\s*[+-]?(\d+({sign}\d*)?|{sign}\d+)([eE][+-]?\d+)?\s*")
            else:
                plain = re.compile(rf"\s*[+-]?([\d{re.escape(thousands)}]+({sign}\d*)?|{sign}\d+)([eE][+-]?\d+)?\s*")
            if not sample[c].dropna().empty and not _all(sample[c], plain):
                nk = _number_kind(sample[c], decimal, thousands)
                after.append((c, nk))
                if isinstance(nk, tuple) and c not in ids:
                    ids.append(c)  # keep as text while reading so .str.replace always sees strings
    if ids:
        args["dtype"] = {c: "str" for c in ids}
    big = [c for c in sample.columns if c not in ids and c not in chosen and _big_whole_numbers_with_blanks(sample[c])]
    if big:  # whole numbers (some negative: not codes) that a decimal number would round, because of the blanks: nullable whole numbers keep every digit
        args["dtype"] = {**args.get("dtype", {}), **{c: "Int64" for c in big}}
    if dates or dotted:
        args["parse_dates"] = [c for c in sample.columns if c in dates + dotted]
    if dotted:
        args["date_format"] = "%d.%m.%Y" if not dates else {c: "%d.%m.%Y" for c in dotted}
    args.update(missing)
    if opts.get("nrows"):
        args["nrows"] = int(opts["nrows"])
    chunk = _select(opts, args, rows, skip, header, list(names), list(use) if use else None, raw, p, sep)
    if wide and len(sep) == 1:  # pandas reads wide files in many small pieces otherwise, which takes about 8 times as long
        args["low_memory"] = False
    facts.update(decimal=decimal, thousands=thousands, notes=notes, columns=names, wide=wide, chunk=chunk, ambiguous=ambiguous, utc=mixed)
    return args, after, facts


def _head_names(text: str, sep: str, skip, header: bool, rows) -> tuple | None:
    """(column names, {position: True for the columns that are not plain decimal numbers in the lines at hand}) of a wide
    file, found without pandas. None when the file needs pandas' own care (quotes, no header, lines dropped, few columns)."""
    if not header or len(sep) != 1 or not isinstance(rows, int):
        return None
    lines = text.split("\n")
    if len(lines) < skip + 4 or '"' in lines[skip] or lines[skip].count(sep) < _WIDE:
        return None
    names, seen = [], {}
    for i, n in enumerate(lines[skip].rstrip("\r").split(sep)):
        n = n if n.strip() else f"Unnamed: {i}"
        k = seen.get(n, 0)
        seen[n] = k + 1
        names.append(n if not k else f"{n}.{k}")
    body = [x.rstrip("\r").split(sep) for x in lines[skip + 1:-1][:40] if x.strip()]
    if not body or any(len(r) != len(names) or any('"' in v for v in r[:3]) for r in body):
        return None
    odd = {}
    for j in range(len(names)):
        col = [r[j] for r in body]
        try:
            for v in col:
                float(v) if v else 0.0
        except ValueError:
            odd[j] = True
            continue
        if all(v.lstrip("+-").isdigit() for v in col):  # whole numbers without a gap: pandas reads an integer column
            odd[j] = True
    return names, odd


_WHERE = {"==": "==", "!=": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}


def _lines_not_rows(p: Path, above: int, lines: int, sep: str) -> bool:
    """Can a line and a row differ in the first `lines` lines of the file? A line break inside quotes (any quote mark counts)
    or a blank line, which pandas does not count, after the `above` lines over the table."""
    blank = re.compile(b"\n[%s]*\n" % re.escape(" \t\r".replace(sep, "")).encode())
    seen, last = 0, b"\n"  # last: the start of the line that goes on in the next block
    with p.open("rb") as f:
        while lines > seen and (block := f.read(16 << 20)):
            block = block.replace(b"\0", b"")  # UTF-16
            n = block.count(b"\n")
            if n > lines - seen:
                n = lines - seen
                block = block[:len(block) - len(block.split(b"\n", n)[-1])]
            if b'"' in block:
                return True
            if seen + n > above:
                if blank.search(last + block if seen >= above else b"\n" + block.split(b"\n", above - seen)[-1]):
                    return True
            last = b"\n" + block[block.rfind(b"\n") + 1:]
            seen += n
    return False


def _range_skiprows(rows, skip: int, header: bool, keep: int, lo: int) -> list:
    """Line numbers to skip so data rows `keep..lo-1` (counting after already-dropped rows) are left out."""
    base = list(range(rows)) if isinstance(rows, int) else list(rows)
    base_set = set(base)
    idx = skip
    if header:
        while idx in base_set:
            idx += 1
        idx += 1  # the header line itself stays
    seen, extra = 0, []
    while seen < lo:
        if idx not in base_set:
            if seen >= keep:
                extra.append(idx)
            seen += 1
        idx += 1
    return sorted(base_set | set(extra))


def _select(opts, args: dict, rows, skip: int, header: bool, names: list, use, raw: bytes, p: Path, sep: str) -> dict | None:
    """Rows from-to, every nth, a condition on one column, head rows kept (`rows` and `keep_rows` of the options). A plain range
    becomes skiprows and nrows; the rest a loop over chunks, which is returned for the code ({lo, hi, every, where, keep, size})."""
    sel, keep = opts.get("rows"), opts.get("keep_rows")
    if not sel and not keep:
        return None
    sel = sel or {}
    if not isinstance(sel, dict):
        raise OpError("The rows to load must be given as from, to and every.")
    try:
        lo, every, keep = int(sel.get("from") or 0), int(sel.get("every") or 1), int(keep or 0)
        hi = int(sel["to"]) if sel.get("to") is not None else None
    except (TypeError, ValueError):
        raise OpError("The rows to load must be whole numbers.") from None
    where = sel.get("where")
    if lo < 0 or every < 1 or keep < 0 or (hi is not None and hi <= lo):
        raise OpError("The rows must go from 0 up, \"to\" must be above \"from\", and \"every\" at least 1.")
    if where is not None:
        if not isinstance(where, dict) or where.get("op") not in (*_WHERE, "contains", "empty", "filled"):
            raise OpError("A condition is a column, one of == != < <= > >= contains empty filled, and a value.")
        raw_col = where.get("col")
        matched = next((n for n in names if n == raw_col), None)
        if matched is None:
            matched = next((n for n in names if str(n) == str(raw_col)), None)
        if matched is None:
            raise OpError(f'There is no column "{raw_col}".')
        if use and matched not in use and str(matched) not in [str(u) for u in use]:
            raise OpError("The column of the condition must be one of the chosen columns.")
        where = {**where, "col": matched}
    chunk = every > 1 or where is not None
    if not chunk and lo > keep and _lines_not_rows(p, skip, skip + bool(header) + lo, sep):
        chunk = True  # lines are not rows here: pandas counts the rows itself, from the start of the file
    if not chunk:
        if lo > keep:
            args["skiprows"] = _range_skiprows(rows, skip, bool(header), keep, lo)
        if hi is not None:
            args["nrows"] = keep + hi - lo if lo > keep else hi
        else:
            args.pop("nrows", None)
        return None
    if hi is not None:
        args["nrows"] = hi
    else:
        args.pop("nrows", None)
    lines = raw.split(b"\n")[skip + 1:-1] or [b"x" * 100]
    avg = max(1, sum(map(len, lines)) // len(lines) + 1)
    size = max(every, (min(100_000, max(100, (16 << 20) // avg)) // every) * every)
    args["chunksize"] = size
    return {"lo": lo, "hi": hi, "every": every, "where": where, "keep": keep}


def _mask(ch: dict) -> str:
    """The test of a chunk `c` in the code of a chunked load."""
    conds = []
    if ch["lo"]:
        conds.append(f"c.index >= {ch['lo']}")
    if ch["every"] > 1:
        conds.append(f"(c.index - {ch['lo']}) % {ch['every']} == 0" if ch["lo"] else f"c.index % {ch['every']} == 0")
    w = ch["where"]
    if w:
        col, op, val = f"c[{lit(w['col'])}]", w["op"], w.get("value")
        if op in _WHERE:
            if isinstance(val, bool) or not isinstance(val, (int, float, str)):
                raise OpError("The value of a condition is a number or a text.")
            conds.append(f"({col} {_WHERE[op]} {lit(val)}).fillna(False)")
        elif op == "contains":
            conds.append(f"{col}.notna() & {col}.astype(str).str.contains({lit(str(val))}, case=False, regex=False, na=False)")
        else:
            conds.append(f"{col}.{'isna' if op == 'empty' else 'notna'}()")
    body = " & ".join(f"({x})" for x in conds) if len(conds) > 1 else conds[0]
    return f"(c.index < {ch['keep']}) | ({body})" if ch["keep"] else body


def _whole_lines(text: str) -> str:
    """Without the last line, which is cut off."""
    end = text.rfind("\n")
    return text[:end + 1] if end > 0 else text


_COMMA_NUMBER = re.compile(r"\s*([+-]?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?([eE][+-]?\d+)?|[+-]?inf)\s*")
_POINT_NUMBER = re.compile(r"\s*[+-]?\d+(\.\d+)?\s*")
_DIGITS = re.compile(r"\+?[0-9]+")
_DOTTED = re.compile(r"\d{1,2}\.\d{1,2}\.\d{4}")


# pandas reads all of these as empty cells. The first four are also ordinary words: the region NA (North America), "None".
_WORDS = ("NA", "N/A", "n/a", "None")
_MISSING = ("", *_WORDS, "NaN", "nan", "NULL", "null", "#N/A")
_RAW = {"keep_default_na": False, "na_values": [""]}


def _split_missing(sample: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Decide what NA, n/a and None mean in this file. `sample` was read with _RAW. A word that also stands in a column of
    numbers or dates marks missing values; one found only between other texts is a text, and stays. Returns the sample with
    the missing values blank, and the arguments for pandas (none for its own rule)."""
    kept, marks = set(), set()
    for i in range(sample.shape[1]):
        vals = sample.iloc[:, i].dropna()
        found = set(vals[vals.isin(_WORDS)])
        if not found:
            continue
        rest = vals[~vals.isin(_MISSING)].astype(str)
        if not len(rest):
            continue
        plain = rest.str.fullmatch(r"\s*[+-]?[\d.,]+([eE][+-]?\d+)?\s*%?|\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}([ T].*)?|(?i:true|false)")
        (marks if plain.all() else kept).update(found)
    kept -= marks
    blank = [w for w in _MISSING if w not in kept]
    args = {"keep_default_na": False, "na_values": blank} if kept else {}
    return sample.mask(sample.isin(blank)), args


def _all(col: pd.Series, pattern) -> bool:
    vals = col.dropna()
    return bool(len(vals)) and all(pattern.fullmatch(v) for v in vals)


def _is_dotted_dates(col: pd.Series) -> bool:
    return _all(col, _DOTTED) and bool(pd.to_datetime(col.dropna(), format="%d.%m.%Y", errors="coerce").notna().all())


def _big_whole_numbers_with_blanks(col: pd.Series) -> bool:
    vals = col.dropna()
    if len(vals) == len(col) or not len(vals) or not all(isinstance(v, str) and re.fullmatch(r"\s*[+-]?(0|[1-9]\d{0,18})\s*", v) for v in vals):
        return False
    nums = [int(v) for v in vals]
    return any(abs(n) > 2**53 for n in nums) and all(-(2**63) <= n < 2**63 for n in nums) and any(n < 0 for n in nums)


def _is_code(col: pd.Series) -> bool:
    """Digits that are a name, not an amount: 01234, +358401234567, or so long that a number would lose digits."""
    vals = col.dropna()
    if isinstance(vals.dtype, pd.StringDtype):  # text from read_csv: looked at as a whole, not value by value (ten times quicker)
        return _is_code_text(vals, len(col))
    return _is_code_each(vals, len(col))


def _is_code_text(vals: pd.Series, total: int) -> bool:
    """`_is_code_each` on a column of text, with the string methods of pandas. [0-9] and not \\d: only ASCII digits count."""
    if not len(vals) or not vals.str.fullmatch(r"[+-]?[0-9]+(\.[0-9]+)?").all():
        return False
    minus = vals.str.startswith("-")
    zero = vals.str.match(r"[+-]?0[0-9]")
    if (zero & ~minus).any() and not (zero & minus).any():  # 007 is a code, unless -007 shows that zeros are only padding
        return True
    point = vals.str.contains(".", regex=False)
    size = vals.str.len()
    if (vals.str.startswith("+") & (size > 7)).any() and not minus.any() and not point.any():  # phone numbers
        return True
    whole = vals[(size >= 16) & ~point]
    if point.any():  # a decimal number is a float: whole numbers beside it must be exact as one
        return any(float(v) != int(v) for v in whole)
    longest = int(size.max())
    too_big = longest >= 19 and any(not -(2**63) <= int(v) < 2**63 for v in whole)  # what int64 holds is read as a number
    return too_big or (longest >= 16 and len(vals) < total and not minus.any())  # with minus and blanks: `_big_whole_numbers_with_blanks`


def _is_code_each(vals: pd.Series, total: int) -> bool:
    """The same, value by value: for values of any kind (and what the tests compare the quick one with)."""
    if not len(vals) or not all(isinstance(v, str) and v.isascii() and re.fullmatch(r"[+-]?\d+(\.\d+)?", v) for v in vals):
        return False
    zero = [bool(re.match(r"[+-]?0\d", v)) for v in vals]
    if any(z and v[0] != "-" for z, v in zip(zero, vals)) and not any(z and v[0] == "-" for z, v in zip(zero, vals)):
        return True
    minus = any(v[0] == "-" for v in vals)
    if "." in "".join(vals):  # a decimal number is a float: whole numbers beside it must be exact as one
        return any(float(v) != int(v) for v in vals if "." not in v)
    if any(len(v) > 7 and v[0] == "+" for v in vals) and not minus:  # phone numbers
        return True
    longest = max(len(v) for v in vals)
    too_big = longest >= 19 and any(not -(2**63) <= int(v) < 2**63 for v in vals)
    return too_big or (longest >= 16 and len(vals) < total and not minus)


_MARKED = r'[%s\n]"?(?:[+-]?0\d+|N/?A|n/a|None|\+\d{7,})"?(?=[%s\r\n]|\Z)'


def _with_later_rows(p: Path, enc: str, sep: str, skip, sample: pd.DataFrame, use, trailing: bool = False) -> pd.DataFrame:
    """The sample plus rows from the rest of the file: every row with a code such as 01234 or a word such as NA, which may
    start far down, and in a big file some pieces from all over it."""
    if len(sample) < 2000 or enc.startswith("utf-16"):  # the sample is the whole file
        return sample
    lines = []
    with p.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        size = len(m)
        cut = re.escape(sep).encode()
        # start after the skipped lines and header so a header/dropped line is never read as a data row
        skip_lines = (max(skip) + 1 if skip else 0) if isinstance(skip, list) else int(skip or 0)
        data_start = 0
        for _ in range(skip_lines + 1):
            nl = m.find(b"\n", data_start)
            if nl < 0:
                data_start = size
                break
            data_start = nl + 1
        for i in range(1, 65):  # the last piece is the end of the file
            at = max(data_start, size - (1 << 15)) * i // 64
            if at < data_start:
                at = data_start
            lines += m[at:at + (1 << 15)].split(b"\n")[1:-1]
        at, found = data_start, 0
        for hit in re.compile(_MARKED.encode() % (cut, cut)).finditer(m, max(0, data_start - 1)):
            if hit.start() < at:
                continue  # in a line that is already taken
            start = hit.start() + 1 if m[hit.start()] == 10 else m.rfind(b"\n", 0, hit.start()) + 1
            if start < data_start:
                continue
            at = m.find(b"\n", hit.end())
            at = size if at < 0 else at
            lines.append(m[start:at])
            found += 1
            if found == 20000:
                break
    try:
        full = pd.read_csv(p, sep=sep, encoding=enc, nrows=0, skiprows=skip).columns
        text = (x.rstrip(b"\r").decode(enc, "replace") for x in lines)
        rows = [r[:len(full)] for r in csv.reader(text, delimiter=sep) if len(r) == len(full) + trailing]
        more = pd.DataFrame(rows, columns=full, dtype="str").replace({"": None})
        return pd.concat([sample, more[list(sample.columns)]], ignore_index=True)
    except (ValueError, csv.Error, KeyError):
        return sample


def _header_row(rows: list) -> int:
    """Index of the header when a title or notes stand above the table, else 0. rows: lists of cell values."""
    def count(r):
        try:
            return sum(map(bool, map(str.strip, r)))  # a row of text, the usual case: ten times quicker in a wide file
        except TypeError:
            return sum(bool(v.strip()) if isinstance(v, str) else (v is not None and v == v and str(v).strip() != "") for v in r)
    filled = [count(r) for r in rows]
    if len(rows) < 3:
        return 0
    width = Counter(n for n in filled if n).most_common(1)
    width = width[0][0] if width else 0
    wide = max(filled)
    if wide > 20 and wide > 5 * width and min(filled[-4:-1]) >= 0.5 * wide:  # an instrument file: notes, then a wide table
        return next(i for i, n in enumerate(filled) if n >= 0.5 * wide)
    if width < 2:
        return 0
    gap = next((i for i, n in enumerate(filled) if not n), 0)  # a blank line after notes that are narrower than the table
    if gap and all(n < width for n in filled[:gap]) and len(rows) - gap > 3 and filled[gap + 1] >= width:
        names = [str(v).strip() for v in rows[gap + 1] if v is not None and v == v and str(v).strip()]
        if len(set(names)) == len(names) and not any(_POINT_NUMBER.fullmatch(n) for n in names):
            return gap + 1
    if filled[0] >= width or filled[0] > max(1, width // 2):
        return 0
    last = [max((i for i, v in enumerate(r) if v is not None and v == v and str(v).strip()), default=-1) for r in rows[:2]]
    if filled[0] > 1 and last[0] >= last[1] > 0:
        return 0  # it reaches the last column, so it is a header with some names missing
    for i, r in enumerate(rows):
        if filled[i] >= width:
            names = [str(v).strip() for v in r if v is not None and v == v and str(v).strip()]
            return i if len(set(names)) == len(names) and not any(_POINT_NUMBER.fullmatch(n) for n in names) else 0
        if filled[i] > max(1, width // 2):
            return 0
    return 0


def _under_notes(rows: list) -> int:
    """Index of the header when lines without any separator stand above lines that all have the same number of fields."""
    while rows and len(rows[-1]) < 1:
        rows = rows[:-1]
    start = next((i for i in range(len(rows), 0, -1) if len(rows[i - 1]) <= 1), 0)
    table = rows[start:]
    return start if start and len(table) >= 3 and len(table[0]) > 1 and len({len(r) for r in table}) == 1 and all(len(r) <= 1 for r in rows[:start]) else 0


def _title_lines(text: str, sep: str) -> int:
    """Lines to skip above the header."""
    if len(sep) > 1:
        return 0
    reader, rows, ends = csv.reader(text.splitlines()[:60], delimiter=sep), [], []
    try:
        for r in reader:
            rows.append(r)
            ends.append(reader.line_num)
    except csv.Error:
        return 0
    if sep == "," and _lone_column([r for r in rows if r], text):
        return 0
    i = _header_row(rows) or _under_notes(rows)
    return ends[i - 1] if i else 0


def _no_header(text: str, sep: str, skip: int) -> bool:
    """Under a block of notes, a first line that is mostly numbers is data, not column names."""
    if not skip or len(sep) > 1:
        return False
    for r in csv.reader(text.splitlines()[skip:skip + 1], delimiter=sep):
        full = [v for v in r if v.strip()]
        return len(full) > 20 and sum(bool(_POINT_NUMBER.fullmatch(v)) for v in full[:200]) > 0.8 * min(len(full), 200)
    return False


_OFFSET = re.compile(r"(Z|[+-]\d{2}:?\d{2})$")


def _offsets(col: pd.Series) -> set:
    """The different time zone offsets written in a column of ISO timestamps (Z is +00:00)."""
    return {"+00:00" if (m := _OFFSET.search(v.strip())) and m[1] == "Z" else m[1] for v in col.dropna().head(2000) if (m := _OFFSET.search(v.strip()))}


def _is_iso_dates(col: pd.Series) -> bool:
    vals = col.dropna().head(200)
    return bool(len(vals)) and all(_ISO_ZONE.match(v) for v in vals) and bool(pd.to_datetime(vals, format="ISO8601", errors="coerce", utc=True).notna().all())


def _for_sheet(opts, sheet: str) -> dict:
    """The options of one sheet of an Excel file: the common ones, over which `by_sheet[sheet]` wins."""
    by = opts.get("by_sheet") or {}
    if not isinstance(by, dict) or not all(isinstance(v, dict) for v in by.values()):
        raise OpError('"by_sheet" must be an object with the options of each sheet: {"Sheet1": {"skip": 2}}.')
    return {**{k: v for k, v in opts.items() if k not in ("by_sheet", "sheet")}, **{k: v for k, v in by.get(sheet, {}).items() if v is not None}}


def _excel(p: Path, name: str, taken: set, shown_path: str, opts, report: dict | None = None) -> tuple[str, list[str]]:
    args, after, ambiguous = {}, {}, {}
    with xlsxbig.lazy_strings(), pd.ExcelFile(p) as book:
        sheets = list(book.sheet_names)
        wanted = opts.get("sheets")
        if wanted and not set(wanted) <= set(sheets):
            raise OpError(f"This file has no sheet called {next(x for x in wanted if x not in sheets)}.")
        by = opts.get("by_sheet") or {}
        if isinstance(by, dict) and any(x not in sheets for x in by):
            raise OpError(f"This file has no sheet called {next(x for x in by if x not in sheets)}.")
        for s in sheets:
            if wanted and s not in wanted:
                continue
            found = _sheet_settings(book, s, _for_sheet(opts, s))
            if found:
                args[s], after[s], facts = found
                ambiguous[s] = facts["ambiguous"]
    used = list(args) or (wanted or sheets)[:1]  # sheets without any cell are left out
    if report is not None:
        report["ambiguous_dates"] = [c if len(used) == 1 else f"{s}: {c}" for s in used for c in ambiguous.get(s, [])]
        report["utc"] = []
        report["reads"] = [("excel", p, s, args[s], after[s]) for s in used if s in args]
    if len(used) == 1:
        start = f"{name} = pd.read_excel({lit(shown_path)}" + ("" if used[0] == sheets[0] else f", sheet_name={lit(used[0])}")
        return "\n".join([_call(start, args.get(used[0], {})), *_after_code(name, after.get(used[0], []))]), [name]
    taken = set(taken)
    names = []
    for s in used:
        names.append(unique_name(f"{name}_{s}", taken))
        taken.add(names[-1])
    if any(args.values()) or any(after.values()) or wanted:
        lines = []
        for n, s in zip(names, used):
            lines += [_call(f"{n} = pd.read_excel({lit(shown_path)}, sheet_name={lit(s)}", args[s]), *_after_code(n, after[s])]
        return "\n".join(lines), names
    lines = [f"_book = pd.read_excel({lit(shown_path)}, sheet_name=None)"]
    lines += [f"{n} = _book[{lit(s)}]" for n, s in zip(names, used)]
    return "\n".join([*lines, "del _book"]), names


def _sheet_settings(book, s: str, opts) -> tuple[dict, list, dict] | None:
    """Like _text_settings, for one sheet of an Excel file. None for an empty sheet."""
    top = pd.read_excel(book, sheet_name=s, header=None, nrows=60, dtype=object)
    if top.empty:
        return None
    skip = int(opts["skip"]) if opts.get("skip") is not None else _header_row(top.values.tolist())
    header = opts["header"] if opts.get("header") is not None else True
    rows = _skiprows(skip, opts.get("drop"))
    kw = {**({"skiprows": rows} if rows else {}), **({} if header else {"header": None})}
    sample = pd.read_excel(book, sheet_name=s, nrows=2000, dtype=object, **kw, **_RAW)
    names = list(sample.columns)
    args = dict(kw)
    if opts.get("columns"):
        use = [c for c in names if c in set(opts["columns"])]
        if not use:
            raise OpError("The chosen columns are not in this sheet.")
        args["usecols"] = use if all(isinstance(c, str) for c in use) else [names.index(c) for c in use]
        sample = sample[use]
    sample, missing = _split_missing(sample)
    extra = [str(x) for x in opts.get("missing") or []]
    if extra:
        sample = sample.mask(sample.isin(extra))
        missing = {**missing, "na_values": [*missing.get("na_values", []), *extra]}
    chosen = {c: k for c, k in _by_column(opts.get("kinds"), names).items() if c in sample.columns}
    codes = [c for c in sample.columns if chosen.get(c) == "text" or (isinstance(c, str) and c not in chosen and (
        _is_code(sample[c]) or all(isinstance(v, str) for v in sample[c].dropna()) and _written_unlike_a_number(sample[c].dropna().tolist())))]
    mixed = [c for c in sample.columns if c not in chosen and c not in codes and _code_beside_numbers(sample[c])]
    if len(sample) == 2000:  # the sample was cut: a column of digits so far may hold 00042 further down
        digits = [c for c in sample.columns if isinstance(c, str) and c not in chosen and c not in codes
                  and _all(sample[c].map(lambda v: v if isinstance(v, str) else "-", na_action="ignore"), _DIGITS)]
        loaded = {**kw, **({"nrows": int(opts["nrows"])} if opts.get("nrows") else {})}
        _excel_rows(opts, loaded, skip, bool(header), rows)
        if digits and (loaded.get("nrows", 2001) > 2000 or loaded.get("skiprows") != kw.get("skiprows")):
            codes += _later_codes(book, s, sorted(names.index(c) for c in digits), {**loaded, **missing})
    if codes or mixed:
        args["dtype"] = {**{c: "str" for c in codes}, **{c: "object" for c in mixed}}  # object: the numbers stay numbers beside the codes
    args.update(missing)
    if opts.get("nrows"):
        args["nrows"] = int(opts["nrows"])
    _excel_rows(opts, args, skip, bool(header), rows)
    after, ambiguous = [], []
    for c in sample.columns:  # cells that are true/false with some blank: read_excel would make 1.0, 0.0 and blank of them
        if c not in chosen and c not in codes and sample[c].isna().any() and pd.api.types.infer_dtype(sample[c], skipna=True) == "boolean":
            after.append((c, "boolean"))
    for c, kind in chosen.items():
        inferred = sample[c].infer_objects()
        if kind == "number" and not (pd.api.types.is_numeric_dtype(inferred) and not pd.api.types.is_bool_dtype(inferred)):
            strings = sample[c][sample[c].map(lambda v: isinstance(v, str))]
            nk = _number_kind(strings, opts.get("decimal") or ".", opts.get("thousands") or "") if len(strings) else "number"
            after.append((c, nk))
        elif kind == "date" and not pd.api.types.is_datetime64_any_dtype(inferred):
            after.append((c, _date_kind(sample[c][sample[c].map(lambda v: isinstance(v, str))], opts.get("day_first"), ambiguous, c)))
    return args, after, {"skip": skip, "header": bool(header), "columns": names, "top": top, "ambiguous": ambiguous}


def _code_beside_numbers(col: pd.Series) -> bool:
    """A column of an Excel sheet with numbers and texts that are all digits, of which some are a code ("007"): read_excel would make a
    number of each text and lose the zeros. (A column with other words is left as it is by pandas.)"""
    vals = col.dropna()
    text = vals[vals.map(lambda v: isinstance(v, str))]
    return bool(len(text)) and len(text) < len(vals) and any(isinstance(v, (int, float, np.number)) for v in vals) and (_is_code_each(text, len(col)) or any(re.fullmatch(r"[+-]?0\d+", v) for v in text))


def _later_codes(book, s: str, positions: list, kw: dict) -> list:
    """Which of these columns (digits in the sample) hold a code in the rows that are loaded: read_excel would make 42 of the text "00042".
    Reads the sheet again, these columns only."""
    full = pd.read_excel(book, sheet_name=s, usecols=positions, dtype=object, **kw)
    out = []
    for c in full.columns:
        vals = full[c].dropna().tolist()
        if _is_code(full[c].map(str, na_action="ignore")) or all(isinstance(v, str) for v in vals) and _written_unlike_a_number(vals):
            out.append(c)
    return out


def _excel_rows(opts, args: dict, skip: int, header: bool, rows):
    """Rows from-to of a sheet (`rows` and `keep_rows` of the options) as skiprows and nrows, like a plain range of a text file. Every nth
    row and rows by a value are for text files: an Excel file has to be read whole to find them, so that is left to Filter."""
    sel, keep = opts.get("rows"), opts.get("keep_rows")
    if not sel and not keep:
        return
    if not isinstance(sel, dict) and sel is not None:
        raise OpError("The rows to load must be given as from and to.")
    sel = sel or {}
    if int(sel.get("every") or 1) > 1 or sel.get("where"):
        raise OpError("Every nth row, or the rows where a column has a value, can be chosen for text and Parquet files. "
                      "In an Excel file load the rows you need (or all of them), then use Filter.")
    try:
        lo, keep = int(sel.get("from") or 0), int(keep or 0)
        hi = int(sel["to"]) if sel.get("to") is not None else None
    except (TypeError, ValueError):
        raise OpError("The rows to load must be whole numbers.") from None
    if lo < 0 or keep < 0 or (hi is not None and hi <= lo):
        raise OpError('The rows must go from 0 up, and "to" must be above "from".')
    if lo > keep:
        args["skiprows"] = _range_skiprows(rows, skip, bool(header), keep, lo)
    if hi is not None:
        args["nrows"] = keep + hi - lo if lo > keep else hi
    else:
        args.pop("nrows", None)


def import_preview(path, cwd=None, options=None) -> dict:
    """What the import window shows: the first lines of a file, how it would be read, and the first rows of the result.
    `options` are the ones of open_code. Reads the start of the file only."""
    p = absolute(path, cwd)
    if not p.is_file():
        raise OpError(f"There is no file at {p}.")
    ext, opts = p.suffix.lower(), {k: v for k, v in (options or {}).items() if v is not None}
    kind = "text" if ext in (".csv", ".tsv", ".txt") else "excel" if ext in (".xlsx", ".xls") else "other"
    out = {"kind": kind, "path": str(p), "options": opts, "raw": [], "lines_above": 0, "unusual": False, "why": ""}
    if kind == "other":
        return out
    if kind == "text":
        raw = _head(p)
        text = _decode(raw, p.stat().st_size > len(raw))[1]
        if opts.get("encoding"):
            try:
                text = codecs.getincrementaldecoder(opts["encoding"])("replace").decode(raw)
            except LookupError:
                pass
        out["raw"] = [{"n": i + 1, "text": x[:400]} for i, x in enumerate(text.split("\n", 60)[:60])]
        if out["raw"] and not out["raw"][-1]["text"]:
            out["raw"].pop()
    try:
        if kind == "text":
            args, after, facts = _text_settings(p, ext, opts, quick=True)
            src = _whole_lines(facts["text"]) if facts["more"] else facts["text"]
            count = 100 if facts["wide"] else 2000

            def read(a, f):
                a = {**a, "nrows": min(count, a.get("nrows", count))}
                a.pop("encoding", None)
                a.pop("chunksize", None)
                return _after_do(pd.read_csv(io.StringIO(src), **({"engine": "python"} if len(facts["sep"]) > 1 else {}), **a), f)

            df = read(args, after)
            free = {**opts, "kinds": None}
            base = df if not opts.get("kinds") else read(*_text_settings(p, ext, free, quick=True)[:2])
            out["options"] = {**opts, **{k: facts[k] for k in ("encoding", "sep", "skip", "header", "decimal", "thousands")}}
            nm = _name_of(p, opts)
            if facts.get("chunk"):
                read_code = _call(f"pd.read_csv({lit(shown(p, cwd))}", args)
                first_line = f"{nm} = pd.concat([c[{_mask(facts['chunk'])}] for c in {read_code}], ignore_index=True)"
                code = "\n".join([first_line, *_after_code(nm, after)])
            else:
                code = "\n".join([_call(f"{nm} = pd.read_csv({lit(shown(p, cwd))}", args), *_after_code(nm, after)])
        else:
            with xlsxbig.lazy_strings(), pd.ExcelFile(p) as book:
                sheets = list(book.sheet_names)
                out["sheets"] = sheets
                if opts.get("sheet") is not None and opts["sheet"] not in sheets:
                    raise OpError(f"This file has no sheet called {opts['sheet']}.")
                first = opts["sheet"] if opts.get("sheet") is not None else next(
                    (s for s in opts.get("sheets") or sheets if s in sheets and _sheet_settings(book, s, {})), None)
                if first is None:
                    raise OpError("This file has no cells with values.")
                mine = _for_sheet(opts, first)
                found = _sheet_settings(book, first, mine)
                if found is None:
                    raise OpError(f"The sheet {first} has no cells with values.")
                args, after, facts = found
                top = facts["top"].head(60)
                out["raw"] = [{"n": i + 1, "text": "\t".join("" if v is None or v != v else str(v) for v in row)[:400]} for i, row in enumerate(top.values.tolist())]
                read = lambda a, f: _after_do(pd.read_excel(book, sheet_name=first, **{**a, "nrows": min(200, a.get("nrows", 200))}), f)  # noqa: E731
                df = read(args, after)
                base = df if not mine.get("kinds") else read(*_sheet_settings(book, first, {**mine, "kinds": None})[:2])
                for other in (s for s in sheets[:30] if s != first and s in (opts.get("sheets") or sheets)):  # the other sheets that are not a plain table either
                    seen = _sheet_settings(book, other, _for_sheet(opts, other))
                    if seen and (seen[2]["skip"] or not seen[2]["header"]):
                        out.setdefault("unusual_sheets", []).append(other)
            detected = {**(opts.get("by_sheet") or {}).get(first, {}), "skip": facts["skip"], "header": facts["header"]}
            out["options"] = {**opts, "sheet": first, "sheets": opts.get("sheets") or sheets,
                              "by_sheet": {**(opts.get("by_sheet") or {}), first: detected}}
            code, _ = _excel(p, _name_of(p, opts), set(), shown(p, cwd), opts)
    except OpError as e:
        return {**out, "error": str(e)}
    except Exception as e:  # parser errors
        return {**out, "error": f"It cannot be read like this: {_first_line(e)}"}
    skip, header = facts["skip"], facts["header"]
    out["ambiguous_dates"] = list(facts.get("ambiguous", []))
    out["lines_above"] = skip
    unnamed = sum(str(c).startswith("Unnamed: ") for c in df.columns)
    why = []
    if skip:
        why.append(f"{skip} {'line stands' if skip == 1 else 'lines stand'} above the table")
    if not header:
        why.append("the file has no column names")
    elif unnamed > max(1, df.shape[1] // 2):
        why.append("most columns have no name")
    out["unusual"] = bool(why)
    out["why"] = (" and ".join(why)[:1].upper() + " and ".join(why)[1:] + ".") if why else ""
    shown_cols = df.iloc[:50, :200]
    out["n_columns"] = df.shape[1]
    out["columns"] = [{"name": str(c), "kind": _kind(df.iloc[:, i]), "found": _kind(base.iloc[:, i]) if i < base.shape[1] else ""}
                      for i, c in enumerate(shown_cols.columns)]
    out["rows"] = [[None if v is None or v is pd.NA or v is pd.NaT or (isinstance(v, (float, np.floating)) and v != v) else str(v) for v in row]
                   for row in shown_cols.astype(object).values.tolist()]
    out["code"] = code
    return out


def _name_of(p: Path, opts) -> str:
    return unique_name(opts.get("name") or p.stem, set())


def _kind(col: pd.Series) -> str:
    t = pd.api.types
    return "boolean" if t.is_bool_dtype(col) else "number" if t.is_numeric_dtype(col) else "date" if t.is_datetime64_any_dtype(col) else "text"


def _written_unlike_a_number(values: list) -> bool:
    """Texts that are all numbers but not as a number is written ("+1", "0.10", "1e5"): read as numbers they would change."""
    vals = [v for v in values if isinstance(v, str) and v.strip()]
    try:
        for v in vals:
            float(v)
    except ValueError:
        return False
    return bool(vals) and any(not re.fullmatch(r"-?(0|[1-9]\d*)(\.\d*[1-9])?", v) for v in vals)


# the names of the columns that read_json turns into dates
_JSON_DATE_NAME = re.compile(r".*(_at|_time)|modified|date|datetime|timestamp.*", re.I | re.S)


def _json(p: Path, name: str, shown_path: str) -> str:
    args, after, columns = [], [], {}
    if p.stat().st_size <= 64 << 20:
        raw = p.read_bytes()
        enc = "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else _decode(raw, False)[0]
        if enc != "utf-8":
            args.append(f"encoding={lit(enc)}")
        text = raw.decode(enc, "replace")
        if not text.strip():
            raise OpError(f"{p.name} is empty.")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            try:  # several records, one per line
                data = [json.loads(x) for x in text.splitlines() if x.strip()]
            except json.JSONDecodeError as e:
                raise OpError(f"{p.name} is not valid JSON: line {e.lineno}, {e.msg.lower()}.") from None
            args.append("lines=True")
        if data == [] or data == {}:
            raise OpError(f"{p.name} holds no rows.")
        if isinstance(data, dict):
            lists = [k for k, v in data.items() if isinstance(v, list) and v and isinstance(v[0], dict)]
            if lists:  # {"meta": ..., "rows": [...]}
                code = f'{name} = pd.json_normalize(json.loads(Path({lit(shown_path)}).read_text(encoding={lit(enc)}))[{lit(lists[0])}])'
                return f"import json\nfrom pathlib import Path\n\n{code}"
            if not any(isinstance(v, (list, dict)) for v in data.values()):  # one record
                raise OpError(f"{p.name} holds a single record, not a table. A table is a list of records: [{{...}}, {{...}}].")
            index = dict.fromkeys(i for v in data.values() if isinstance(v, dict) for i in v)  # {column: {row: value}} or {column: [values]}
            columns = {k: [v.get(i) for i in index] if isinstance(v, dict) else v if isinstance(v, list) else [v] for k, v in data.items()}
        elif isinstance(data, list) and all(isinstance(r, dict) for r in data):
            columns = {k: [r.get(k) for r in data] for k in dict.fromkeys(k for r in data for k in r)}
        if columns and all(re.fullmatch(r"-?\d+", k) for k in columns):  # read_json makes numbers of such column names
            columns = {int(k): v for k, v in columns.items()}
        texts = [k for k, vals in columns.items() if any(isinstance(v, str) and v[:1] in tuple("0123456789+-.") for v in vals)]
        # numbers written as texts, such as "01234", stay as they are
        ids = [k for k in texts if all(isinstance(v, (str, type(None))) for v in columns[k]) and (
            _is_code(pd.Series(columns[k], dtype=object)) or _written_unlike_a_number(columns[k]))]
        dates = [k for k in texts if k not in ids and _all(pd.Series(columns[k], dtype=object).astype("str"), _ISO)
                 and bool(pd.to_datetime(pd.Series(columns[k], dtype=object).dropna(), format="ISO8601", errors="coerce").notna().all())]
        after = [f'{name}[{lit(c)}] = pd.to_datetime({name}[{lit(c)}], format="ISO8601")' for c in dates]
        flags = [k for k, vals in columns.items()  # true/false with a null: read_json makes 1.0, 0.0 and blank of them
                 if any(isinstance(v, bool) for v in vals) and all(isinstance(v, (bool, type(None))) for v in vals) and any(v is None for v in vals)]
        after += [f'{name}[{lit(c)}] = {name}[{lit(c)}].astype("boolean")' for c in flags]
        # read_json makes dates of the texts in columns with names like "date", month first when they could be read two ways
        unclear = [k for k, vals in columns.items() if isinstance(k, str) and _JSON_DATE_NAME.fullmatch(k) and any(map(_not_iso, vals))]
        if unclear:
            lines = "lines=True" in args
            now = pd.read_json(io.StringIO(text), lines=lines)
            unclear = [k for k in unclear if k in now and pd.api.types.is_datetime64_any_dtype(now[k])]
        if unclear:  # dtype=False keeps the text, and also turns off what read_json does to the other columns: that is written out
            raw = pd.read_json(io.StringIO(text), lines=lines, dtype=False)
            done = {*unclear, *ids, *dates, *flags}
            after = [*(x for c in now.columns if c not in done and (x := _as_read(f"{name}[{lit(c)}]", now[c], raw[c]))), *after]
            args.append("dtype=False")
        elif ids:
            args.append("dtype={" + ", ".join(f'{lit(c)}: "str"' for c in ids) + "}")
    return "\n".join([f"{name} = pd.read_json({', '.join([lit(shown_path), *args])})", *after])


def _not_iso(v) -> bool:
    """A text that is neither an ISO date nor a number."""
    if not isinstance(v, str) or v in ("", "NaT") or _ISO_ZONE.match(v):
        return False
    try:
        float(v)
    except ValueError:
        return True
    return False


def _as_read(ref: str, now: pd.Series, raw: pd.Series) -> str | None:
    """The line that turns a column of read_json(dtype=False) (`raw`) into what plain read_json gives (`now`)."""
    if now.dtype == raw.dtype:
        return None
    if now.dtype.kind in "ifb":
        return f'{ref} = {ref}.astype("{now.dtype}")'
    if not pd.api.types.is_datetime64_any_dtype(now):
        return None
    if all(isinstance(v, str) and _ISO_ZONE.match(v) for v in raw.dropna()):
        return f'{ref} = pd.to_datetime({ref}, format="ISO8601")'
    numbers = pd.to_numeric(raw, errors="coerce")  # epoch numbers: find their unit
    for unit in ("s", "ms", "us", "ns"):
        try:
            if ((pd.to_datetime(numbers, unit=unit) == now) | now.isna()).all():
                return f'{ref} = pd.to_datetime(pd.to_numeric({ref}), unit="{unit}")'
        except (ValueError, OverflowError, TypeError):
            pass
    return None


def import_notice(report: dict) -> str | None:
    """A sentence on the values of the columns read as numbers or dates that were not readable and became blank (errors="coerce"
    would hide them), found by reading those columns again as text. None when nothing was lost."""
    found = []
    for how, p, sheet, args, after in report.get("reads") or []:
        if not after:
            continue
        for c, kind in after:
            try:
                if how == "text":
                    keep = {k: v for k, v in args.items() if k in ("sep", "encoding", "skiprows", "header", "index_col", "nrows", "keep_default_na", "na_values")}
                    engine = {"engine": "python"} if len(args.get("sep", ",")) > 1 else {}
                    raw = pd.read_csv(p, usecols=[c], dtype=str, **keep, **engine)[c]
                else:
                    keep = {k: v for k, v in args.items() if k not in ("usecols", "dtype")}
                    raw = pd.read_excel(p, sheet_name=sheet, dtype=object, **keep)[c]
                    raw = raw[raw.map(lambda v: isinstance(v, str))]
                lost = raw.notna() & _convert(raw, kind).isna()
            except Exception:  # the notice is a courtesy: a column that cannot be looked at again is not worth failing the import for
                continue
            if lost.any():
                where = f"{sheet}: " if sheet and len(report["reads"]) > 1 else ""
                found.append((f'{where}{c}', int(lost.sum()), str(raw[lost].iloc[0]), "dates" if kind in ("date", "day_first") or kind[0] in ("date", "utc") else "numbers"))
    if not found:
        return None
    parts = [f'{n:,} {"value" if n == 1 else "values"} in "{c}" (for example "{ex[:30]}")' for c, n, ex, _ in found[:3]]
    what = {w for *_, w in found}
    return (", ".join(parts) + (f" and {len(found) - 3} more columns" if len(found) > 3 else "") +
            f" could not be read as {' or '.join(sorted(what))} and {'is' if len(found) == 1 and found[0][1] == 1 else 'are'} blank now.")


CSV_ENCODINGS = ("utf-8", "utf-8-sig", "cp1252")


def csv_options(options) -> dict:
    """The csv save options that differ from the defaults ({sep, decimal, encoding}), checked."""
    if options is None or options == {}:
        return {}
    if not isinstance(options, dict) or set(options) - {"sep", "decimal", "encoding"}:
        raise OpError('The save options are "sep", "decimal" and "encoding".')
    sep, decimal, enc = options.get("sep") or ",", options.get("decimal") or ".", options.get("encoding") or "utf-8"
    if not isinstance(sep, str) or len(sep) != 1 or sep in "\"\r\n":
        raise OpError('The separator must be one character, such as "," ";" or a tab.')
    if decimal not in (".", ","):
        raise OpError('The decimal sign must be "." or ",".')
    if sep == decimal:
        raise OpError("The separator and the decimal sign must be different.")
    if enc not in CSV_ENCODINGS:
        raise OpError(f'The encoding must be one of {", ".join(CSV_ENCODINGS)}.')
    return {k: v for k, v in (("sep", sep), ("decimal", decimal), ("encoding", enc)) if v != {"sep": ",", "decimal": ".", "encoding": "utf-8"}[k]}


def row_numbers_only(df: pd.DataFrame) -> bool:
    """True when the index is only row numbers (the default 0, 1, 2... or what a sort or filter left of it: unnamed whole numbers),
    so a file does not need it. A named, text, date or multi-level index means something and is saved."""
    return df.index.nlevels == 1 and df.index.name is None and pd.api.types.is_integer_dtype(df.index.dtype)


def save_code(sheet: str, df: pd.DataFrame, path: Path, cwd=None, options: dict | None = None) -> str:
    ext = path.suffix.lower()
    if ext not in SAVE_EXTENSIONS:
        raise OpError(f"Cannot save as {ext or 'this kind of file'}. Use {', '.join(SAVE_EXTENSIONS)}.")
    if options and ext != ".csv":
        raise OpError("Separator, decimal sign and encoding are for .csv files only.")
    extra = "".join(f", {k}={lit(v)}" for k, v in csv_options(options).items()) if ext == ".csv" else ""
    target = lit(shown(path, cwd))
    plain = row_numbers_only(df)
    if ext == ".json":  # to_json cannot leave the index out of records, so move a real index into a column
        if plain:
            frame = sheet
        else:
            existing = set(df.columns)
            defaults = [n if n is not None else ("index" if df.index.nlevels == 1 else f"level_{i}") for i, n in enumerate(df.index.names)]
            if any(d in existing for d in defaults):
                used, renamed = set(existing), []
                for d in defaults:
                    cand, k = str(d), 2
                    while cand in used:
                        cand, k = f"{d}_{k}", k + 1
                    used.add(cand)
                    renamed.append(cand)
                frame = f"{sheet}.reset_index(names={lit(renamed)})"
            else:
                frame = f"{sheet}.reset_index()"
        dates = ', date_format="iso", date_unit="us"' if _has_dates(df) or (not plain and _has_dates(df.index.to_frame())) else ""
        if any(str(t).lower().startswith("float") for t in df.dtypes):
            dates += ", double_precision=15"  # pandas keeps 10 digits otherwise
        return f'{frame}.to_json({target}, orient="records", indent=2{dates})'
    method = {".csv": "to_csv", ".xlsx": "to_excel", ".parquet": "to_parquet"}[ext]
    frame, lines = sheet, []
    if ext == ".csv" and csv_options(options).get("decimal") == ",":
        # to_csv(decimal=",") only touches float columns: floats inside a general (object) column would still be written with "."
        loose = [j for j, t in enumerate(df.dtypes) if t == object and _has_floats(df.iloc[:, j])]
        if loose:
            frame = f"{sheet}_csv"
            lines.append(f"{frame} = {sheet}.copy()")
            unique = df.columns.is_unique
            for j in loose:
                col = f"{frame}[{lit(df.columns[j])}]" if unique else f"{frame}.iloc[:, {j}]"
                lines.append(f'{col} = {col}.map(lambda v: str(v).replace(".", ",") if isinstance(v, float) and pd.notna(v) else v)')
    if ext == ".xlsx" and _has_formula_text(df):  # openpyxl writes text that starts with = as a formula: Excel would calculate it
        return "\n".join([*lines, f"with pd.ExcelWriter({target}) as writer:", f"    {frame}.to_excel(writer{', index=False' if plain else ''})",
                          '    for row in writer.sheets["Sheet1"].iter_rows():', "        for cell in row:", '            if cell.data_type == "f":',
                          '                cell.data_type = "s"  # text that starts with = stays text'])
    return "\n".join([*lines, f"{frame}.{method}({target}{', index=False' if plain else ''}{extra})"])


def _has_dates(df: pd.DataFrame) -> bool:
    """Dates anywhere, also plain date objects (what .dt.date gives): to_json writes epoch numbers unless told otherwise."""
    for j, t in enumerate(df.dtypes):
        if str(t).startswith("datetime"):
            return True
        if t == object or isinstance(t, pd.CategoricalDtype):
            values = t.categories if isinstance(t, pd.CategoricalDtype) else df.iloc[:, j]
            if any(isinstance(v, datetime.date) for v in values):
                return True
    return False


def _has_formula_text(df: pd.DataFrame) -> bool:
    """Does a cell, a column name or the index hold text that starts with =?"""
    def starts(values) -> bool:
        return any(isinstance(v, str) and v.startswith("=") for v in values)

    if starts(df.columns) or starts(df.index.names) or (not row_numbers_only(df) and starts(df.index)):
        return True
    for j, t in enumerate(df.dtypes):
        if t == object or pd.api.types.is_string_dtype(t) or isinstance(t, pd.CategoricalDtype):
            col = df.iloc[:, j]
            if starts(col.astype(object).dropna().unique()):
                return True
    return False


def _long_ints(col: pd.Series) -> list:
    """The whole numbers of a column that have 16 digits or more, as Python ints. Numbers held as text or as floats are not looked at."""
    t = col.dtype
    if isinstance(t, pd.CategoricalDtype):
        col = col.astype(object)
        t = col.dtype
    if pd.api.types.is_integer_dtype(t):
        a = col.dropna().to_numpy()
        if not len(a) or a.dtype.itemsize < 8:
            return []
        if a.dtype.kind == "u":
            return a[a >= np.uint64(10**15)].tolist()
        return a[(a >= np.int64(10**15)) | (a <= np.int64(-10**15))].tolist()
    if t != object or pd.api.types.infer_dtype(col, skipna=True) not in ("integer", "mixed", "mixed-integer"):
        return []
    return [int(v) for v in col if isinstance(v, (int, np.integer)) and not isinstance(v, bool) and abs(int(v)) >= 10**15]


def save_notice(df: pd.DataFrame, ext: str) -> str | None:
    """What a file type cannot keep of this sheet, said in plain words (None when it keeps everything)."""
    said = []
    columns = [(df.columns[j], df.iloc[:, j]) for j in range(df.shape[1])]
    if ext in (".xlsx", ".json") and not row_numbers_only(df):  # a real index is written too
        columns = [(n if n is not None else "index", pd.Series(df.index.get_level_values(i))) for i, n in enumerate(df.index.names)] + columns
    for name, col in columns:
        t = col.dtype
        if ext == ".json" and pd.api.types.is_float_dtype(t):
            n = int(np.isinf(col.to_numpy(dtype="float64", na_value=np.nan)).sum())
            if n:
                said.append(f'{n} infinite {"value" if n == 1 else "values"} in "{name}" {"is" if n == 1 else "are"} written as null, because JSON has no infinity, '
                            "so they come back blank. Save as .csv or .parquet to keep them.")
        if ext in (".xlsx", ".json") and pd.api.types.is_timedelta64_dtype(t):
            said.append(f'The durations in "{name}" are written as numbers ({"days" if ext == ".xlsx" else "milliseconds"}), so they come back as numbers, not durations. '
                        "Save as .parquet or .csv to keep them.")
        if ext == ".json" and col.isna().any() and (pd.api.types.is_integer_dtype(t) or (t == object and pd.api.types.infer_dtype(col, skipna=True) == "integer")):
            if any(float(v) != v for v in _long_ints(col)):  # read back as floats: only numbers a float cannot hold change
                said.append(f'"{name}" has blanks and very long numbers, so when this JSON file is opened again they are read as decimal numbers, '
                            "which lose the last digits. Save as .csv or .parquet to keep them.")
        if ext == ".xlsx":
            # Excel keeps 15 digits (zeros at the end do not count), in a number that holds about 16
            n = sum(len(str(abs(v)).rstrip("0")) > 15 or float(v) != v for v in _long_ints(col))
            if n:
                said.append(f'{n:,} {"number" if n == 1 else "numbers"} in "{name}" {"has" if n == 1 else "have"} more than 15 digits. Excel keeps only 15, so the last digits '
                            'are changed in this file. To keep them, save as .csv or .parquet, or use "Excel workbook", which writes them as text.')
    return " ".join(said) or None


def _has_floats(col: pd.Series) -> bool:
    """Does a general (object) column hold a float (not a blank) among other things?"""
    if pd.api.types.infer_dtype(col, skipna=True) in ("string", "integer", "boolean", "datetime", "date", "bytes", "empty"):
        return False
    return bool(col.map(lambda v: isinstance(v, float) and v == v).any())


class Estimate:
    """What opening a file would take: `columns` maps name -> bytes (None when parts cannot be chosen), `rows` the row count."""

    def __init__(self, columns: dict | None, rows: int | None, total: int | None = None):
        self.columns, self.rows = columns, rows
        self.total = int(sum(columns.values())) if columns is not None else int(total or 0)
        self.text_bytes = 0  # the size of the text file this is for (0: not a text file)

    def need(self, columns=None, nrows=None) -> int:
        part = self.total if not columns or self.columns is None else sum(self.columns[c] for c in columns)
        return int(part * min(1, nrows / self.rows)) if nrows and self.rows else int(part)

    def peak(self, columns=None, nrows=None) -> int:
        """The most memory loading takes, which is more than what stays: pandas holds the text it is reading and a pointer (8 bytes)
        for every cell of every column of the file, also those left out with `columns`, next to the frame it makes. Measured on
        files of 130 to 390 MB (narrow, wide, text, numbers): frame + file + 8 bytes a cell, within 7 percent."""
        need = self.need(columns, nrows)
        if not self.text_bytes or not self.rows or not self.columns:
            return need
        share = min(1, nrows / self.rows) if nrows else 1
        return int(need + share * self.text_bytes + 8 * share * self.rows * len(self.columns))


def estimate(path, cwd=None) -> Estimate | None:
    """Memory the file would take once loaded, from a sample (about 1.2 times, as reading needs room to work). None for small files."""
    p = absolute(path, cwd)
    ext = p.suffix.lower()
    try:
        size = p.stat().st_size
    except OSError:
        return None
    if size < SMALL:
        return None
    try:
        if ext in (".csv", ".tsv", ".txt"):
            raw = _head(p)
            enc, text = _decode(raw, size > len(raw))
            sep = _sniff_sep(text, ext)
            skip = _title_lines(text, sep)
            top = 0  # the notes and the header are not counted: their lines are shorter or longer than the rows
            for _ in range(skip + 1):
                top = raw.find(b"\n", top) + 1 or top
            body = raw[top:] or raw
            index = {"index_col": False} if not _no_header(text, sep, skip) and _trailing_sep(text, sep, skip, size > len(raw)) else {}
            rows = max(1, round((size - top) * max(1, body.count(b"\n")) / len(body)))
            if _no_header(text, sep, skip) or len(next(csv.reader(text.splitlines()[skip:skip + 1], delimiter=sep[-1]), [])) > _WIDE:
                kw = dict(header=None) if _no_header(text, sep, skip) else {}
                engine = {"low_memory": False} if len(sep) == 1 else {"engine": "python"}
                sample = pd.read_csv(p, sep=sep, encoding=enc, skiprows=skip, nrows=50, **engine, **kw, **index)
                return _text_estimate(_scaled(sample.memory_usage(deep=True, index=False), len(sample), rows), size)
            kw = dict(sep=sep, encoding=enc, skiprows=skip, nrows=20000, engine="python" if len(sep) > 1 else "c", **index)
            probe = pd.read_csv(p, dtype=str, **{**kw, "nrows": 2000})
            dates = [c for c in probe.columns if _is_iso_dates(probe[c])]
            sample = pd.read_csv(p, parse_dates=dates, **kw)
            return _text_estimate(_scaled(sample.memory_usage(deep=True, index=False), len(sample), rows), size)
        if ext in (".parquet", ".feather"):
            import pyarrow.parquet as pq

            if ext == ".feather":
                import pyarrow.feather as feather

                table = feather.read_table(p, memory_map=True)
                return Estimate({n: table[n].nbytes for n in table.column_names}, table.num_rows)
            pf = pq.ParquetFile(p)
            sample = next(pf.iter_batches(batch_size=20000)).to_pandas()
            return _scaled(sample.memory_usage(deep=True, index=False), len(sample), pf.metadata.num_rows)
        if ext in (".xlsx", ".xls", ".json"):
            return Estimate(None, None, size * (8 if ext != ".json" else 5))
    except Exception:  # an unreadable file reports its own error when it is opened
        return None
    return None


def _text_estimate(est: Estimate, size: int) -> Estimate:
    est.text_bytes = size
    return est


SMALL = 1 << 20  # smaller files are never worth an estimate


def _scaled(per_col: pd.Series, sampled: int, rows: int) -> Estimate:
    rows = max(rows, sampled)
    return Estimate({str(c): int(v * rows / max(sampled, 1) * 1.2) for c, v in per_col.items()}, rows)
