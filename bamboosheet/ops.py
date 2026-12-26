"""Sheet operations: dialog parameters in, ordinary pandas code out.

Every operation is one function registered with ``@op("name")``. It receives a ``Ctx`` (the sheet, the
parameters and all frames), looks at the data where the code depends on it, and returns ``Generated``.
Nothing here changes a frame or runs the code it writes.
"""

from __future__ import annotations

import builtins
import dataclasses
import datetime as dt
import difflib
import functools
import keyword
import re
import unicodedata
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, Overflow

import numpy as np
import pandas as pd

from . import formula
from .codegen import Generated, OpError, ident, lit, unique_name

MISSING = object()  # a blank cell
BAD = object()  # text that does not fit the column
LINE = 88  # statements longer than this are wrapped

# --------------------------------------------------------------------------------------------------
# registry


@dataclass(frozen=True)
class Spec:
    fn: Callable[["Ctx"], Generated]
    needs_sheet: bool


OPS: dict[str, Spec] = {}


def op(name: str, needs_sheet: bool = True):
    def register(fn):
        OPS[name] = Spec(fn, needs_sheet)
        return fn

    return register


def build(op: str, sheet: str | None, params: dict | None, frames: dict[str, pd.DataFrame]) -> Generated:
    spec = OPS.get(op)
    if spec is None:
        raise OpError(f'Unknown action "{op}".')
    if spec.needs_sheet:
        if sheet not in frames:
            raise OpError(f'There is no sheet called "{sheet}".')
        if not str(sheet).isidentifier():
            raise OpError(f'"{sheet}" cannot be used as a variable name. Rename the sheet first.')
    return spec.fn(Ctx(sheet, params or {}, frames))


# --------------------------------------------------------------------------------------------------
# dtype helpers (charts.py and formula.py use these too)


def kind_of(dtype) -> str:
    """bool int float date timedelta str object category other"""
    if isinstance(dtype, pd.CategoricalDtype):
        return "category"
    if isinstance(dtype, pd.StringDtype):
        return "str"
    if isinstance(dtype, (pd.PeriodDtype, pd.IntervalDtype, pd.SparseDtype)):
        return "other"
    kind = getattr(dtype, "kind", "O")
    return {"b": "bool", "i": "int", "u": "int", "f": "float", "M": "date", "m": "timedelta", "O": "object"}.get(
        kind, "other"
    )


def is_nullable(dtype) -> bool:
    """Extension dtypes whose missing value is pd.NA (Int64, boolean, string[python]...)."""
    return getattr(dtype, "na_value", None) is pd.NA


def na_code(dtype) -> str:
    kind = kind_of(dtype)
    if kind in ("date", "timedelta"):
        return "pd.NaT"
    return "pd.NA" if is_nullable(dtype) else "np.nan"


def value_kind(series: pd.Series) -> str:
    """How typed text is read for this column: text number bool date timedelta infer other."""
    kind = kind_of(series.dtype)
    if kind == "category":
        return value_kind(pd.Series(series.cat.categories))
    if kind in ("int", "float"):
        return "number"
    if kind == "str":
        return "text"
    if kind in ("bool", "date", "timedelta", "other"):
        return kind
    inferred = pd.api.types.infer_dtype(series, skipna=True)
    return {
        "string": "text",
        "integer": "number",
        "floating": "number",
        "mixed-integer-float": "number",
        "decimal": "number",
        "boolean": "bool",
    }.get(inferred, "infer")


def numeric_object(series: pd.Series) -> bool:
    """An object column that holds only numbers (typed into a blank sheet, pasted under a header): pd.to_numeric reads it."""
    return kind_of(series.dtype) == "object" and pd.api.types.infer_dtype(series, skipna=True) in (
        "integer", "floating", "mixed-integer-float", "decimal",
    )  # fmt: skip


def numbers_of(sheet: str, labels: list) -> str:
    """`sheet.assign(B=pd.to_numeric(sheet["B"]))`: a copy of the sheet with those columns read as numbers."""
    parts = [(label, f"pd.to_numeric({sheet}[{lit(label)}])") for label in labels]
    if all(isinstance(k, str) and k.isidentifier() and not keyword.iskeyword(k) for k, _ in parts):
        return wrap(f"{sheet}.assign(", [f"{k}={v}" for k, v in parts], ")")
    return wrap(f"{sheet}.assign(**{{", [f"{lit(k)}: {v}" for k, v in parts], "})")


# --------------------------------------------------------------------------------------------------
# reading typed text

_NUMBER = re.compile(r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_DATE = re.compile(r"\d{4}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2}")


_SPACES = "[ \u00a0\u202f]"  # a space, a no-break space, a narrow no-break space


def _number_form(locale: dict | None, spaced: bool = False):
    """(pattern, thousands signs, decimal sign) for text typed by a person whose files write numbers like `locale` says
    ({decimal, thousands}): a decimal comma means 1.234,5 and 1234,5. `spaced`: a space between groups of three digits (1 000,5)
    also counts, as it does in a column that holds numbers."""
    decimal = (locale or {}).get("decimal") or "."
    if decimal == ".":
        thousands = (locale or {}).get("thousands")
        if not thousands or thousands == ",":
            return _number_pattern(".", ",", True) if spaced else (_NUMBER, ",", ".")
    else:
        thousands = (locale or {}).get("thousands") or "."
    return _number_pattern(decimal, thousands, spaced)


@functools.lru_cache(maxsize=32)
def _number_pattern(decimal: str, thousands: str, spaced: bool = False):
    d = re.escape(decimal)
    t = _SPACES if thousands == " " else re.escape(thousands)
    if spaced and thousands != " ":
        t = f"(?:{t}|{_SPACES})"
    return re.compile(rf"[+-]?(?:(?:\d{{1,3}}(?:{t}\d{{3}})+|\d+)(?:{d}\d*)?|{d}\d+)(?:[eE][+-]?\d+)?"), t, decimal


def parse_number(text: str, locale: dict | None = None, spaced: bool = False):
    """'1,200' '$5' '12%' '(3)' '1e3' -> int or float; None if it is not a number.
    `locale` ({decimal, thousands}): '1.234,5' and '1234,5' with a decimal comma. `spaced`: '1 000,5' too (groups of three only)."""
    pattern, thousands, decimal = _number_form(locale, spaced)
    t = text.strip()
    negative = len(t) > 1 and t.startswith("(") and t.endswith(")")
    if negative:
        t = t[1:-1].strip()
    percent = t.endswith("%")
    if percent:
        t = t[:-1].rstrip()
    t = re.sub(r"[$€£¥]\s*", "", t)
    if not pattern.fullmatch(t):
        return None
    t = re.sub(thousands, "", t).replace(decimal, ".") if decimal != "." else re.sub(thousands, "", t)
    try:
        if percent:
            value = float(Decimal(t) / 100)
        elif re.search(r"[.eE]", t):
            value = float(t)
        else:
            value = int(t)
    except (ValueError, OverflowError, InvalidOperation, Overflow):
        return None
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return -value if negative else value


def parse_bool(text: str):
    t = text.strip().lower()
    return True if t == "true" else False if t == "false" else None


def parse_flag(text: str):
    """What a true/false column accepts when typed into: true/false, yes/no, y/n, t/f, on/off, 1/0."""
    t = text.strip().lower()
    return True if t in _TRUE else False if t in _FALSE else None


def parse_date(text: str, tz=None, locale: dict | None = None):
    """A date typed as text. With `locale["day_first"]`, 03/04/2024 and 3.4.2024 are 3 April (dates that start with the year are not touched)."""
    t = text.strip()
    if not (_DATE.search(t) and not t.isdigit()):
        return None
    try:
        if (locale or {}).get("day_first") and not re.match(r"\d{4}", t):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                ts = pd.to_datetime(t, dayfirst=True)
        else:
            ts = pd.Timestamp(t)
        if pd.isna(ts):
            return None
        if tz is not None:
            ts = ts.tz_localize(tz) if ts.tz is None else ts.tz_convert(tz)
        elif ts.tz is not None:
            return None
    except Exception:
        return None
    return ts


def infer(text: str, locale: dict | None = None):
    """A cell in an untyped column: number, true/false or text."""
    number = parse_number(text, locale)
    if number is not None:
        return number
    flag = parse_bool(text)
    return text if flag is None else flag


def infer_cell(text: str, locale: dict | None = None):
    """A cell typed into an untyped (object) column, read like Excel does: a number, true/false, an ISO date, or text.
    Text stays text when it only looks like a number: 007, 16 digits or more, or a leading apostrophe ('123)."""
    if text.startswith("'"):
        return text[1:]
    t = text.strip()
    digits = re.sub(r"[^\d]", "", t)
    if re.fullmatch(r"[+-]?0\d+", t) or (t.isdigit() and len(digits) > 15):
        return text
    if _ISO.fullmatch(t):
        try:
            stamp = pd.Timestamp(t)
        except ValueError:
            return text
        if not pd.isna(stamp) and stamp.tz is None:
            return stamp
    return infer(text, locale)


_SAMPLE = 2000


def _sample(series: pd.Series) -> pd.Series:
    """At most a couple of thousand cells spread over the column: enough to see what it holds, cheap on 10M rows."""
    n = len(series)
    return series if n <= _SAMPLE else series.iloc[np.linspace(0, n - 1, _SAMPLE).astype(np.int64)]


def edit_kind(series: pd.Series, locale: dict | None = None) -> str:
    """Like value_kind, for typing into cells. An object column is not declared as text: values are read like Excel does
    ("infer") unless it holds only strings that look like numbers (ids such as "1200"), which stay text."""
    if kind_of(series.dtype) != "object":
        return value_kind(series)
    got = _sample(series).dropna()
    if len(got) and all(isinstance(v, str) and parse_number(v, locale) is not None for v in got):
        return "text"
    return "infer"


def read_cell(series: pd.Series, text: str, locale: dict | None = None):
    """Typed text for a cell of this column when it is typed or pasted. `locale`: see parse_number and parse_date."""
    kind = edit_kind(series, locale)
    if kind == "infer":
        return infer_cell(text, locale)
    if kind == "bool":  # yes, no, y, n, 1, 0 and so on fill a true/false column too
        flag = parse_flag(text)
        if flag is not None:
            return flag
    return read(series, text, locale)


def parse_as(vk: str, text: str, tz=None, locale: dict | None = None):
    """Text read as the given value kind; BAD when it does not fit."""
    if vk == "text":
        return text
    parsers = {"number": lambda t: parse_number(t, locale, spaced=True), "bool": parse_bool, "date": lambda t: parse_date(t, tz, locale)}
    if vk in parsers:
        value = parsers[vk](text)
        return BAD if value is None else value
    if vk == "timedelta":
        if parse_number(text, locale) is not None:  # a bare number is not a duration
            return BAD
        try:
            value = pd.Timedelta(text.strip())
        except ValueError:
            return BAD
        return BAD if pd.isna(value) else value
    return infer(text, locale)


def tz_of(series: pd.Series):
    if isinstance(series.dtype, pd.CategoricalDtype):
        return getattr(series.dtype.categories.dtype, "tz", None)
    return getattr(series.dtype, "tz", None)


def ts_lit(ts: pd.Timestamp) -> str:
    if ts.tz is None:
        text = ts.isoformat()
        if ts == ts.normalize():
            text = text[:10]
        return f'pd.Timestamp("{text}")'
    if isinstance(ts.tz, dt.timezone):
        return f"pd.Timestamp({lit(ts.isoformat())})"
    return f"pd.Timestamp({lit(ts.isoformat())}).tz_convert({lit(str(ts.tz))})"


def value_lit(value) -> str:
    if isinstance(value, pd.Timestamp):
        return ts_lit(value)
    return lit(value)


# --------------------------------------------------------------------------------------------------
# does a value fit a column? (set_cells, fill_missing, replace)


def _cls(v) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int" if -(2**63) <= v < 2**63 else "bigint"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, pd.Timestamp):
        return "ts"
    if isinstance(v, pd.Timedelta):
        return "td"
    return "other"


def _inexact(series: pd.Series | None, skip: tuple[int, int] | None) -> bool:
    """Is there a whole number in this integer column (not counting the rows about to be written) that float64 cannot hold exactly?"""
    if series is None or len(series) == 0 or getattr(series.dtype, "itemsize", 8) < 8:
        return False
    parts = [series] if skip is None else [series.iloc[: skip[0]], series.iloc[skip[1]:]]
    for part in parts:
        a = part.dropna().to_numpy(dtype=part.dtype.numpy_dtype) if is_nullable(part.dtype) else part.to_numpy()
        if not len(a) or (int(a.max()) <= 2**53 and int(a.min()) >= -(2**53)):  # quick: nothing that big
            continue
        big = a[(a > 2**53) | (a < -(2**53))] if a.dtype.kind == "i" else a[a > 2**53]
        f = big.astype("float64")
        within = f < (2.0**63 if a.dtype.kind == "i" else 2.0**64)
        with np.errstate(all="ignore"):
            if not within.all() or (f[within].astype(a.dtype) != big[within]).any():
                return True
    return False


def _range_of(series: pd.Series | None, info) -> tuple[int, int]:
    """Smallest and largest whole number in the column, also in the rows about to be written, which get the new type first (the type's
    own limits when the column is not known)."""
    if series is None:
        return int(info.min), int(info.max)
    got = [int(x) for x in (series.min(), series.max()) if not pd.isna(x)]
    return (min(got), max(got)) if got else (0, 0)


_UNITS = ("s", "ms", "us", "ns")


def fit(dtype, values: list, series: pd.Series | None = None, skip: tuple[int, int] | None = None) -> tuple[str | None, str]:
    """What must be done to a column of this dtype so that `values` can be written without loss.
    `series` is the column itself and `skip` the rows (first, after the last) that are written over: what stays is looked at too.

    Returns (method call to apply first or None, code for a missing value afterwards).
    """
    kind = kind_of(dtype)
    nullable = is_nullable(dtype)
    got = {_cls(v) for v in values if v is not MISSING}
    gap = any(v is MISSING for v in values)
    obj = ("astype(object)", "np.nan")
    if kind == "float":
        return (None, "pd.NA" if nullable else "np.nan") if got <= {"int", "float"} else obj
    if kind == "int":
        base = np.dtype(dtype.numpy_dtype if nullable else dtype)
        if got <= {"int", "bigint"}:
            info = np.iinfo(base)
            nums = [v for v in values if v is not MISSING]
            unsigned = base.kind == "u"
            if all(info.min <= v <= info.max for v in nums):
                if nullable or not gap:
                    return (None, "pd.NA" if nullable else "np.nan")
                return ('astype("UInt64")' if base == np.uint64 else 'astype("Int64")', "pd.NA")
            lo, hi = _range_of(series, info)
            lo, hi = min([lo, *nums]), max([hi, *nums])
            if -(2**63) <= lo and hi < 2**63:
                return ('astype("Int64")', "pd.NA") if nullable or gap else ('astype("int64")', "np.nan")
            if unsigned and lo >= 0 and hi < 2**64:
                return ('astype("UInt64")', "pd.NA") if nullable or gap else ('astype("uint64")', "np.nan")
            return obj
        if got <= {"int", "float"}:
            if not all(int(np.float64(v)) == v for v in values if _cls(v) == "int") or _inexact(series, skip):
                return obj
            return ('astype("Float64")', "pd.NA") if nullable else ('astype("float64")', "np.nan")
        return obj
    if kind == "bool":
        if got <= {"bool"}:
            if nullable:
                return (None, "pd.NA")
            return ('astype("boolean")', "pd.NA") if gap else (None, "np.nan")
        return obj
    if kind == "str":
        return (None, na_code(dtype))
    if kind == "object":
        return (None, "np.nan")
    if kind == "date":
        return (None, "pd.NaT") if got <= {"ts"} else obj
    if kind == "timedelta":
        if not got <= {"td"}:
            return obj
        have = np.datetime_data(dtype)[0]
        wanted = [v for v in values if v is not MISSING]
        for unit in _UNITS[_UNITS.index(have):]:  # a duration finer than the column's unit: the column gets the finer unit
            try:
                for v in wanted:
                    v.as_unit(unit, round_ok=False)
            except ValueError:
                continue
            return (None if unit == have else f'astype("timedelta64[{unit}]")', "pd.NaT")
        return obj
    if kind == "category":
        cats = dtype.categories
        base = value_kind(pd.Series(cats))
        allowed = {"number": {"int", "float"}, "text": {"str"}, "bool": {"bool"}, "date": {"ts"}}.get(base, set())
        if not got <= allowed:
            return obj
        known = set(cats)
        new = list(dict.fromkeys(v for v in values if v is not MISSING and v not in known))
        if not new:
            return (None, "np.nan")
        return (f"cat.add_categories([{', '.join(value_lit(v) for v in new)}])", "np.nan")
    raise OpError(f"Columns of type {dtype} cannot be edited here. Change the type first, or write code.")


def read(series: pd.Series, text: str, locale: dict | None = None):
    """Typed text for a cell of this column; text that does not fit is read as a number, true/false or text."""
    value = parse_as(value_kind(series), text, tz_of(series), locale)
    return infer(text, locale) if value is BAD else value


# --------------------------------------------------------------------------------------------------
# context


PERIODS = ("year", "quarter", "month", "week", "day", "weekday")
_WEEKDAYS = '["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]'


def period_code(ref: str, by: str, series: pd.Series, time: bool = False) -> str:
    """Code that turns the dates of `ref` into year, quarter, month, week (its Monday), day or weekday.
    Text periods ("2024-01") sort in time order; `time=True` gives real dates for a time axis instead."""
    tz = getattr(series.dtype, "tz", None) is not None
    plain = f"{ref}.dt.tz_localize(None)" if tz else ref
    holes = bool(series.isna().any())
    if by == "year" and not time:
        return f"{ref}.dt.year" + (".astype(\"Int64\")" if holes else "")
    if by == "day":
        return f"{ref}.dt.normalize()"
    if by == "weekday":
        return f"{ref}.dt.day_name().astype(pd.CategoricalDtype({_WEEKDAYS}, ordered=True))"
    freq = {"year": "Y", "quarter": "Q", "month": "M", "week": "W"}[by]
    period = f'{plain}.dt.to_period("{freq}")'
    return period + (".dt.start_time" if time or by == "week" else ".astype(str)")


class Ctx:
    def __init__(self, sheet: str | None, params: dict, frames: dict[str, pd.DataFrame]):
        self.sheet = sheet
        self.s = sheet
        self.p = params
        self.frames = frames
        self.df = frames[sheet] if sheet in frames else None
        self._dups = None
        self._kinds = None
        self.notes: list[str] = []  # short remarks for the label, such as "(month first)"

    # parameters
    def get(self, key, default=None):
        value = self.p.get(key)
        return default if value is None else value

    def tmp(self, name: str) -> str:
        """A helper variable of generated code: the plain name when no sheet or single value has it, else with underscores before."""
        taken = set(self.frames) | set(self.get("values", {}) if isinstance(self.get("values", {}), dict) else {})
        while name in taken:
            name = "_" + name
        return name

    def need(self, key):
        value = self.p.get(key)
        if value is None:
            raise OpError(f'The "{key}" setting is missing.')
        return value

    def num(self, key, default=None, minimum=None) -> int:
        value = self.get(key, default)
        if value is None:
            raise OpError(f'The "{key}" setting is missing.')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
            raise OpError(f'"{key}" must be a whole number.')
        value = int(value)
        if minimum is not None and value < minimum:
            raise OpError(f'"{key}" must be at least {minimum}.')
        return value

    def choice(self, key, options, default=None):
        value = self.get(key, default)
        if value not in options:
            raise OpError(f'"{key}" must be one of {", ".join(options)}.')
        return value

    def text(self, key, default=None) -> str:
        value = self.get(key, default)
        if value is None:
            raise OpError(f'The "{key}" setting is missing.')
        return value if isinstance(value, str) else str(value)

    def pos(self, key="col") -> int:
        return self.check(self.need(key))

    def poss(self, key="cols", required=False) -> list[int]:
        values = self.get(key, [])
        if not isinstance(values, (list, tuple)):
            raise OpError(f'"{key}" must be a list of columns.')
        out = list(dict.fromkeys(self.check(v) for v in values))
        if required and not out:
            raise OpError("Select at least one column.")
        return out

    def check(self, v) -> int:
        n = self.df.shape[1]
        if isinstance(v, bool) or not isinstance(v, (int, np.integer)) or not 0 <= v < n:
            raise OpError(f"Column {v} does not exist. The sheet has {n} columns.")
        return int(v)

    # columns
    def label(self, i):
        return self.df.columns[i]

    def name(self, i) -> str:
        label = self.label(i)
        return " / ".join(map(str, label)) if isinstance(label, tuple) else str(label)

    def series(self, i) -> pd.Series:
        return self.df.iloc[:, i]

    def kind(self, i) -> str:
        """kind_of the column's type, from one list of types made once: no series is cut out of a sheet with 30,000 columns."""
        if self._kinds is None:
            self._dtypes = self.df.dtypes.tolist()
            self._kinds = [kind_of(t) for t in self._dtypes]
        return self._kinds[i]

    def dtype(self, i):
        self.kind(i)
        return self._dtypes[i]

    @property
    def is_multi(self) -> bool:
        return isinstance(self.df.columns, pd.MultiIndex)

    def dup(self, i) -> bool:
        if self._dups is None:
            self._dups = np.asarray(self.df.columns.duplicated(keep=False))
        return bool(self._dups[i])

    def key(self, i) -> str:
        if self.dup(i):
            raise OpError(f'Two columns are called "{self.name(i)}". Rename one of them first.')
        return lit(self.label(i))

    def ref(self, i) -> str:
        return f"{self.s}[{self.key(i)}]"

    def keys(self, idx) -> str:
        """The columns as a list of names. Long runs of neighbouring columns become a slice of the names, so that a list of
        15,000 columns is one short expression: sheet.loc[:, "a":"b"].columns."""
        idx = list(idx)
        if len(idx) > 12 and not self.is_multi:
            runs: list[list[int]] = []
            for i in idx:
                if runs and i == runs[-1][-1] + 1:
                    runs[-1].append(i)
                else:
                    runs.append([i])
            if any(len(r) >= 8 for r in runs) and self.all_usable(idx):
                parts = [f"*{self.s}.loc[:, {self.key(r[0])}:{self.key(r[-1])}].columns" if len(r) >= 8 else ", ".join(self.key(i) for i in r) for r in runs]
                if len(runs) == 1:
                    return f"list({parts[0][1:]})"
                return "[" + ", ".join(parts) + "]"
        return "[" + ", ".join(self.key(i) for i in idx) + "]"

    def positions(self, idx) -> str:
        """Column positions as code: a list, or np.r_[:100, 200:300] when there are many."""
        idx = list(idx)
        if len(idx) <= 12:
            return repr(idx)
        runs: list[list[int]] = []
        for i in idx:
            if runs and i == runs[-1][-1] + 1:
                runs[-1].append(i)
            else:
                runs.append([i])
        parts = [f"{r[0]}:{r[-1] + 1}" if len(r) > 2 else ", ".join(map(str, r)) for r in runs]
        parts = [(":" + p.split(":")[1] if p.startswith("0:") else p) for p in parts]
        return "np.r_[" + ", ".join(parts) + "]"

    def all_usable(self, idx) -> bool:
        """Can every one of these columns be named in code? One vector check when the names are all text."""
        idx = list(idx)
        if not idx:
            return True
        if self.is_multi:
            return False
        if self._dups is None:
            self._dups = np.asarray(self.df.columns.duplicated(keep=False))
        if self._dups[idx].any():
            return False
        columns = self.df.columns
        if pd.api.types.is_string_dtype(columns.dtype) and (not columns.dtype == object or columns.inferred_type == "string"):
            return True
        return all(self.usable(i) for i in idx)

    def usable(self, i) -> bool:
        """Can column i be named in code?"""
        try:
            self.key(i)
        except OpError:
            return False
        return True

    def row_sel(self, row: int, n: int) -> str | None:
        """Row selector for `.loc` for rows row..row+n-1: a label, a label slice on a default index, else a short list of labels.
        None when the labels cannot be used (duplicated, missing, too many); the caller then uses positions."""
        index = self.df.index
        if isinstance(index, pd.MultiIndex) or not index.is_unique or pd.api.types.is_bool_dtype(index) or value_kind(pd.Series(index)) == "bool":
            return None
        block = index[row : row + n]
        if len(block) != n or block.isna().any():
            return None
        try:
            if n == 1:
                return lit(block[0])
            if self.default_index:
                return f"{block[0]}:{block[-1]}"
            if n > 200:
                return None
            return "[" + ", ".join(lit(v) for v in block) + "]"
        except OpError:
            return None

    @property
    def default_index(self) -> bool:
        index = self.df.index
        if isinstance(index, pd.RangeIndex):
            return index.start == 0 and index.step == 1
        return not isinstance(index, pd.MultiIndex) and index.equals(pd.RangeIndex(len(index)))

    # results
    def fresh(self, base: str) -> str:
        return unique_name(self.get("into") or base, self.frames)

    def out(self, expr: str, label: str) -> Generated:
        """Replace the sheet, or make a new one when `into` is given."""
        into = self.get("into")
        if into:
            name = self.fresh(into)
            return Generated(label, f"{name} = {expr}", select=name)
        return Generated(label, f"{self.s} = {expr}")

    def new(self, expr: str, label: str, base: str) -> Generated:
        name = self.fresh(base)
        return Generated(label, f"{name} = {expr}", select=name)

    def groupers(self, key: str, required: bool = False) -> list[tuple[int, str | None]]:
        """Columns to group by: a position, or {"col": position, "by": "year"|"quarter"|"month"|"week"|"day"|"weekday"}."""
        values = self.get(key, [])
        if not isinstance(values, (list, tuple)):
            raise OpError(f'"{key}" must be a list of columns.')
        out = []
        for v in values:
            if isinstance(v, dict):
                i, by = self.check(v.get("col")), v.get("by") or None
            else:
                i, by = self.check(v), None
            if by is not None:
                if by not in PERIODS:
                    raise OpError(f'"{by}" is not a period I know. Use one of {", ".join(PERIODS)}.')
                if kind_of(self.series(i).dtype) != "date":
                    raise OpError(f'"{self.name(i)}" does not hold dates, so it cannot be grouped by {by}.')
            if (i, by) in out:
                raise OpError(f'"{self.name(i)}" is used twice.')
            out.append((i, by))
        if required and not out:
            raise OpError("Select at least one column.")
        return out

    def grouper(self, i: int, by: str | None, rename: bool = False, time: bool = False) -> str:
        """Code for one group key: the column label, or a Series made from it."""
        if by is None:
            return self.key(i)
        expr = period_code(self.ref(i), by, self.series(i), time)
        return f"{expr}.rename({lit(f'{self.name(i)} {by}')})" if rename else expr

    def grouper_name(self, i: int, by: str | None, rename: bool) -> str:
        return f"{self.name(i)} {by}" if by and rename else str(self.label(i))

    def key_arg(self, idx) -> str:
        """'"a"' for one column, '["a", "b"]' for several."""
        return self.key(idx[0]) if len(idx) == 1 else self.keys(idx)

    def set_column(self, i: int, expr: str) -> str:
        """`sheet[col] = expr`, also for columns that have no usable name."""
        if self.usable(i):
            return f"{self.ref(i)} = {expr}"
        return f"{self.s}.isetitem({i}, {expr})"

    def col_expr(self, i: int) -> str:
        return self.ref(i) if self.usable(i) else f"{self.s}.iloc[:, {i}]"


def short(text, limit=24) -> str:
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def names(ctx: Ctx, idx, limit=3) -> str:
    shown = [short(ctx.name(i)) for i in idx[:limit]]
    return ", ".join(shown) + (f" and {len(idx) - limit} more" if len(idx) > limit else "")


def wrap(head: str, parts: list[str], tail: str) -> str:
    """head + parts + tail on one line when short, else one part per line."""
    one = head + ", ".join(parts) + tail
    if len(one) <= LINE or len(parts) < 2:
        return one
    return head + "\n" + "".join(f"    {p},\n" for p in parts) + tail


def per_column(ctx: Ctx, cols: list[int], make: Callable[[str, int], str | None], loop_from=4) -> str:
    """One `sheet[col] = expr` line per column; a for loop when four or more are identical."""
    todo = [(i, make(ctx.ref(i), i)) for i in cols]
    todo = [(i, e) for i, e in todo if e is not None]
    var = ctx.tmp("col")
    loops = [make(f"{ctx.s}[{var}]", i) for i, _ in todo]
    if len(todo) >= loop_from and len(set(loops)) == 1 and all(ctx.usable(i) for i, _ in todo):
        return f"for {var} in {ctx.keys([i for i, _ in todo])}:\n    {ctx.s}[{var}] = {loops[0]}"
    return "\n".join(f"{ctx.set_column(i, e)}" for i, e in todo)


# --------------------------------------------------------------------------------------------------
# editing cells


def _type_notice(name: str, dtype, cast: str, values: list, typed: list) -> str | None:
    """A remark when an edit takes a column from its type to general (mixed) or to decimal numbers."""
    kind = kind_of(dtype)
    wrong = next((t for v, t in zip(values, typed) if v is not MISSING and fit(dtype, [v])[0] == cast), None)
    shown = f'"{short(str(wrong), 30)}"' if wrong is not None else "a typed value"
    if cast == "astype(object)":
        what = {
            "date": ("a date column", "is not a date"), "bool": ("a true/false column", "is not true or false"),
            "int": ("a number column", "is not a number"), "float": ("a number column", "is not a number"),
            "timedelta": ("a duration column", "is not a duration"), "category": ("a category column", "is not one of its categories"),
        }.get(kind)
        if what is None:
            return None
        more = " Calculations and charts cannot use it as numbers until the text is gone and its type is set to number again." if kind in ("int", "float") else ""
        return f"{name} is no longer {what[0]}, because {shown} {what[1]}. It is a general column now.{more}"
    if kind == "int" and cast in ('astype("float64")', 'astype("Float64")'):
        return f"{name} now holds decimal numbers, because {shown} is not a whole number."
    return None


def _blank_cast(series: pd.Series, values: list):
    """(dtype name, dtype, values) when numbers or ISO dates go into an object column with nothing in it yet; text keeps object."""
    got = [v for v in values if v is not MISSING]
    if kind_of(series.dtype) != "object" or len(series) == 0 or not got:
        return None
    if _sample(series).notna().any() or not series.isna().all():  # the sample says "something is there" without a full scan
        return None
    if all(_cls(v) in ("int", "float") and abs(v) < 2**53 for v in got):
        return "float64", np.dtype("float64"), values
    if all(isinstance(v, pd.Timestamp) and v.tz is None for v in got):
        return "datetime64[us]", np.dtype("datetime64[us]"), values
    return None


_COMMA_FORMS = (
    re.compile(r"[+-]?\d+,\d+"),  # 3,50
    re.compile(r"[+-]?\d{1,3}(?:\.\d{3})+,\d+"),  # 1.234,56
    re.compile(r"[+-]?\d{1,3}(?:[ \u00a0\u202f]\d{3})+,\d+"),  # 1 234,56
    re.compile(r"[+-]?\d{1,3}(?:\.\d{3}){2,}"),  # 1.234.567
)
_THOUSANDS = re.compile(r"[+-]?\d{1,3},\d{3}")  # 1,234: a thousand separator or a decimal comma, nobody can tell


def comma_number(text) -> str | None:
    """The same number written with a decimal point, when `text` is unambiguously a number written with a decimal comma ("3,50" -> "3.50",
    "1.234,56" -> "1234.56"), else None. "1,234" is ambiguous (1234 or 1.234) and never gets an answer; it is read as 1234, as Excel does."""
    t = text.strip() if isinstance(text, str) else ""
    if not t or _THOUSANDS.fullmatch(t) or not any(f.fullmatch(t) for f in _COMMA_FORMS):
        return None
    return re.sub(r"[. \u00a0\u202f]", "", t).replace(",", ".")


def decimal_comma_offer(ctx: Ctx, row: int, col: int, block: list, found: list) -> dict | None:
    """After typed text turned a number column into a general one: what to offer instead. `found` = [(row, col, typed text)] of the cells
    that are numbers written with a decimal comma. The answer: `{kind: "decimal_comma", label: "Use 3.50 instead", op: "set_cells",
    params: {row, col, values} (the same edit with those cells written with a point; apply it after an Undo), cells: [{row, col, typed,
    use, number}]}`, or None. Nothing is converted by itself."""
    cells = []
    values = [list(r) for r in block]
    for r, c, typed in found:
        use = comma_number(typed)
        if use is None:
            continue
        number = float(use)
        cells.append({"row": r, "col": c, "typed": typed.strip(), "use": use, "number": int(number) if number.is_integer() and "." not in use else number})
        values[r - row][c - col] = use
    if not cells:
        return None
    uses = [c["use"] for c in cells]
    label = "Use " + ", ".join(uses[:3]) + (f" and {len(uses) - 3} more" if len(uses) > 3 else "") + " instead"
    return {"kind": "decimal_comma", "label": label, "op": "set_cells", "params": {"row": row, "col": col, "values": values}, "cells": cells}


def _writable_lines(ctx: Ctx, cols) -> list[str]:
    """Some frames hand out columns that cannot be written into (value_counts of text, the categories of a feather file). The app
    does not notice, because it keeps the frame from before the step and pandas copies then; the script on its own would stop."""
    for i in cols:
        a = ctx.series(i)._values
        a = getattr(a, "_ndarray", getattr(a, "_data", a))  # the array under categories, dates and nullable numbers
        if isinstance(a, np.ndarray) and not a.flags.writeable:
            return [f"{ctx.s} = {ctx.s}.copy()  # a copy, because pandas made a column here read-only"]
    return []


@op("set_cells")
def set_cells(ctx: Ctx) -> Generated:
    df = ctx.df
    row, col = ctx.num("row", minimum=0), ctx.num("col", minimum=0)
    block = ctx.get("values")
    if not isinstance(block, list) or not block or not all(isinstance(r, list) for r in block):
        raise OpError("There is nothing to put into the cells.")
    width = len(block[0])
    if width == 0:
        raise OpError("There is nothing to put into the cells.")
    if any(len(r) != width for r in block):
        raise OpError("The pasted block is not rectangular.")
    n = len(block)
    if row + n > len(df):
        raise OpError("The cells are below the last row. Add rows first." if row < len(df) else "There is no such row.")
    if col + width > df.shape[1]:
        raise OpError(f"The cells reach past the last column; the sheet has {df.shape[1]} columns.")

    locale = _locale(ctx)
    restore = ctx.get("restore") if isinstance(ctx.get("restore"), dict) else {}  # label -> type it had before an edit made it general
    sel = ctx.row_sel(row, n)
    lines, shown, notices, found = _writable_lines(ctx, range(col, col + width)), [], [], []
    for j in range(width):
        i = col + j
        series = ctx.series(i)
        vk = edit_kind(series, locale)
        values = []
        for r in block:
            text = r[j]
            if text is not None and not isinstance(text, str):
                text = ("true" if text else "false") if isinstance(text, bool) else str(text)
            blank = text is None or text == "" or (vk not in ("text", "infer") and not text.strip())
            if blank:
                values.append(MISSING)
            else:
                values.append(read_cell(series, text, locale))
        dtype = series.dtype
        cast0 = _blank_cast(series, values)
        if cast0:  # the first numbers or dates typed into an empty column give it a real type
            lines.append(ctx.set_column(i, f"{ctx.col_expr(i)}.astype({lit(cast0[0])})"))
            dtype, values = cast0[1], cast0[2]
        if kind_of(dtype) == "int":  # 5.0 and 1e3 are whole numbers
            values = [int(v) if isinstance(v, float) and v.is_integer() and abs(v) < 2**53 else v for v in values]
        cast, na = fit(dtype, values, series, (row, row + n))
        if cast:
            lines.append(ctx.set_column(i, f"{ctx.col_expr(i)}.{cast}"))
            notices.append(_type_notice(ctx.name(i), dtype, cast, values, [r[j] for r in block]))
            if cast == "astype(object)" and kind_of(dtype) in ("int", "float"):  # "3,50" typed where the file writes "3.5"
                found += [(row + k, i, r[j]) for k, (r, v) in enumerate(zip(block, values)) if isinstance(v, str) and comma_number(r[j])]
        codes = [na if v is MISSING else value_lit(v) for v in values]
        if sel and ctx.usable(i):
            target = f"{ctx.s}.loc[{sel}, {ctx.key(i)}]"
        else:
            rows = f"{row}" if n == 1 else f"{row}:{row + n}"
            target = f"{ctx.s}.iloc[{rows}, {i}]"
        many = "[" + ", ".join(codes) + "]"
        small = cast == 'astype("uint64")' or not cast and kind_of(dtype) == "int" and not is_nullable(dtype) and dtype != np.int64
        if n > 1 and small:  # a list of Python ints goes into int64 only
            many = f'np.array({many}, dtype="{"uint64" if cast else np.dtype(dtype)}")'
        lines.append(f"{target} = {codes[0] if n == 1 else many}")
        back = _number_again(ctx, i, series, row, values, restore)
        if back:  # the last text is gone: the column is the number column it was before an edit made it general
            lines.append(ctx.set_column(i, f"{ctx.col_expr(i)}.astype({lit(back)})"))
            notices.append(f"{ctx.name(i)} holds only numbers again, so it is a number column again.")
        shown.append(i)
    notice = " ".join(n for n in notices if n) or None
    return Generated(f"Edit {names(ctx, shown)}", "\n".join(lines), merge=f"edit:{ctx.s}", notice=notice, offer=decimal_comma_offer(ctx, row, col, block, found) if found else None)


def _locale(ctx: Ctx) -> dict | None:
    """How the file writes numbers and dates ({decimal, thousands, day_first}, only what differs from the default), as the session
    put it into the settings of an op that reads typed text; None for the default. Refused when it is not that shape."""
    locale = ctx.get("locale") or None
    if locale is not None and not (isinstance(locale, dict) and not set(locale) - {"decimal", "thousands", "day_first"}):
        raise OpError('"locale" must be an object with "decimal", "thousands" and "day_first".')
    return locale


def _number_again(ctx: Ctx, i: int, series: pd.Series, row: int, values: list, restore: dict) -> str | None:
    """The type name to give back to a general (object) column when the cells just written leave no text in it, for a column
    that an edit just before made general (`restore`: label -> the type it had; the session finds it out). Else None."""
    was = restore.get(str(ctx.name(i)))
    if not was or kind_of(series.dtype) != "object":
        return None
    left = pd.concat([series.iloc[:row], series.iloc[row + len(values):]]) if len(series) > len(values) else series.iloc[:0]
    written = [v for v in values if v is not MISSING]
    all_vals = [*left.tolist(), *(np.nan if v is MISSING else v for v in values)]
    if any(isinstance(v, (str, bool, np.bool_)) for v in (*left.tolist(), *written)):
        return None
    try:
        again = pd.Series(all_vals, dtype=object).astype(was)
    except (TypeError, ValueError, OverflowError):
        return None
    if kind_of(again.dtype) not in ("int", "float"):
        return None
    for orig, conv in zip(all_vals, again.tolist()):
        if pd.isna(orig):
            if not pd.isna(conv):
                return None
        elif pd.isna(conv) or conv != orig:
            return None
    return was


def _copy_code(ctx: Ctx, src: int, last: int, cols: list[int]) -> str:
    """Copy the cells of row `src` into the rows below it, down to row `last`."""
    n = last - src
    to, frm = ctx.row_sel(src + 1, n), ctx.row_sel(src, 1)
    loc_ok = bool(to and frm)

    def line(i, var=None):
        if loc_ok and ctx.usable(i):
            key = var or ctx.key(i)
            return f"{ctx.s}.loc[{to}, {key}] = {ctx.s}.loc[{frm}, {key}]"
        rows = f"{src + 1}" if n == 1 else f"{src + 1}:{last + 1}"
        return f"{ctx.s}.iloc[{rows}, {i}] = {ctx.s}.iloc[{src}, {i}]"

    if len(cols) >= 4 and loc_ok and all(ctx.usable(i) for i in cols):
        return f"for {ctx.tmp('col')} in {ctx.keys(cols)}:\n    {line(cols[0], ctx.tmp('col'))}"
    return "\n".join(line(i) for i in cols)


def _as_typed(series: pd.Series):
    """(series, dtype name or None): an object column holding only numbers or only ISO dates, as the type it should have."""
    if numeric_object(series):
        return pd.to_numeric(series), "float64"
    if kind_of(series.dtype) == "object" and series.notna().any():
        got = series.dropna()
        if got.map(lambda v: isinstance(v, str) and bool(_ISO.fullmatch(v.strip()))).all():
            return pd.to_datetime(got.str.strip()).reindex(series.index), "datetime64[us]"
    return series, None


def _typing_lines(ctx: Ctx, cols: list[int]) -> list[str]:
    out = []
    for i in cols:
        cast = _as_typed(ctx.series(i))[1]
        if cast:
            out.append(ctx.set_column(i, f"{ctx.col_expr(i)}.astype({lit(cast)})"))
    return out


@op("fill_down")
def fill_down(ctx: Ctx) -> Generated:
    r0, r1 = ctx.num("row0", minimum=0), ctx.num("row1", minimum=0)
    c0, c1 = ctx.num("col0", minimum=0), ctx.num("col1", minimum=0)
    r0, r1, c0, c1 = min(r0, r1), max(r0, r1), min(c0, c1), max(c0, c1)
    if r1 >= len(ctx.df):
        raise OpError("The selection reaches past the last row.")
    if r1 == r0:
        raise OpError("Select the cell to copy and the cells below it, then fill down.")
    cols = [ctx.check(i) for i in range(c0, c1 + 1)]
    code = "\n".join([*_writable_lines(ctx, cols), *_typing_lines(ctx, cols), _copy_code(ctx, r0, r1, cols)])
    return Generated(f"Fill down {names(ctx, cols)}", code, merge=f"edit:{ctx.s}")


def _step(series: pd.Series) -> object | None:
    """The constant step of evenly spaced numbers or dates, or None when the cells are not such a series."""
    if series.isna().any():
        return None
    kind = kind_of(series.dtype)
    if kind in ("int", "float"):
        diffs = np.diff(series.to_numpy(dtype="float64"))
        if not np.allclose(diffs, diffs[0], rtol=1e-9, atol=1e-12) or not np.isfinite(diffs[0]) or diffs[0] == 0:
            return None
        if kind == "int":
            step = (int(series.iloc[-1]) - int(series.iloc[0])) / (len(series) - 1)
            return int(step) if float(step).is_integer() else None
        step = (series.iloc[-1] - series.iloc[0]) / (len(series) - 1)
        return float(f"{step:.12g}")
    if kind == "date":
        diffs = series.diff().dropna()
        if (diffs != diffs.iloc[0]).any() or diffs.iloc[0] == pd.Timedelta(0):
            return None
        return diffs.iloc[0]
    return None


def _numbered(series: pd.Series):
    """("Item ", 2, 1, 3): text that ends in a number which counts up or down evenly (prefix, digits, step, last number)."""
    cells = [None if pd.isna(v) else str(v) for v in series]
    found = [re.fullmatch(r"(.*?)(\d+)", v, re.S) if v is not None else None for v in cells]
    if len(cells) < 2 or not all(found) or len({m[1] for m in found}) != 1:
        return None
    nums = [int(m[2]) for m in found]
    diffs = {b - a for a, b in zip(nums, nums[1:])}
    if len(diffs) != 1 or 0 in diffs:
        return None
    padded = any(len(m[2]) > 1 and m[2][0] == "0" for m in found)
    return found[0][1], len(found[0][2]) if padded else 0, diffs.pop(), nums[-1]


def _step_code(step) -> str:
    if isinstance(step, pd.Timedelta):
        days, rest = divmod(step, pd.Timedelta(days=1))
        return f"pd.Timedelta(days={days})" if rest == pd.Timedelta(0) else f"pd.Timedelta({lit(str(step))})"
    return repr(step)


@op("fill")
def fill(ctx: Ctx) -> Generated:
    """Excel's fill handle: copy one row down, continue numbers or dates that are evenly spaced, or repeat the rows."""
    s0, s1 = ctx.num("src0", minimum=0), ctx.num("src1", minimum=0)
    r1 = ctx.num("row1", minimum=0)
    c0, c1 = ctx.num("col0", minimum=0), ctx.num("col1", minimum=0)
    s0, s1, c0, c1 = min(s0, s1), max(s0, s1), min(c0, c1), max(c0, c1)
    if r1 >= len(ctx.df):
        raise OpError("The selection reaches past the last row.")
    if r1 <= s1:
        raise OpError("Drag the fill handle below the selected cells.")
    cols = [ctx.check(i) for i in range(c0, c1 + 1)]
    m, t = s1 - s0 + 1, r1 - s1
    label = f"Fill down {names(ctx, cols)}"
    if m == 1:
        return Generated(label, "\n".join([*_writable_lines(ctx, cols), _copy_code(ctx, s0, r1, cols)]), merge=f"edit:{ctx.s}")
    to, frm = ctx.row_sel(s1 + 1, t), ctx.row_sel(s0, m)
    last = ctx.row_sel(s1, 1)
    if t == 1 and to:  # the values come as an array or a list of one, which a single cell cannot take
        to = f"[{to}]"
    lines = [*_writable_lines(ctx, cols), *_typing_lines(ctx, cols)]
    for i in cols:
        use = ctx.usable(i) and to and frm and last
        target = f"{ctx.s}.loc[{to}, {ctx.key(i)}]" if use else f"{ctx.s}.iloc[{s1 + 1}:{r1 + 1}, {i}]"
        typed = _as_typed(ctx.series(i))[0]
        step = _step(typed.iloc[s0 : s1 + 1])
        text = _numbered(typed.iloc[s0 : s1 + 1]) if step is None and kind_of(typed.dtype) in ("str", "object") else None
        if text and text[3] + text[2] * t >= 0:  # "Item 1", "Item 2" go on with "Item 3"
            prefix, width, by, last_n = text
            number = f"str(n).zfill({width})" if width else "str(n)"
            numbers = f"range({last_n + by}, {last_n + by * (t + 1)}, {by})" if by != 1 else f"range({last_n + 1}, {last_n + t + 1})"
            head = f"{lit(prefix)} + " if prefix else ""
            lines.append(f"{target} = [{head}{number} for n in {numbers}]")
        elif step is None:  # repeat the pattern
            cells = f"{ctx.s}.loc[{frm}, {ctx.key(i)}]" if use else f"{ctx.s}.iloc[{s0}:{s1 + 1}, {i}]"
            lines.append(f"{target} = np.resize({cells}.to_numpy(), {t})")
        else:  # continue the series
            end = f"{ctx.s}.loc[{last}, {ctx.key(i)}]" if use else f"{ctx.s}.iloc[{s1}, {i}]"
            count = f"np.arange(1, {t + 1})"
            lines.append(f"{target} = {end} + {count}" if step == 1 else f"{target} = {end} + {_step_code(step)} * {count}")
    return Generated(label, "\n".join(lines), merge=f"edit:{ctx.s}")


# --------------------------------------------------------------------------------------------------
# columns


def _has_label(df: pd.DataFrame, text: str) -> bool:
    """Is there a column with this name (or one that reads as this text)? A hash lookup: sheets can have 30,000 columns."""
    if text in df.columns:
        return True
    if isinstance(df.columns, pd.MultiIndex) or pd.api.types.is_string_dtype(df.columns.dtype) and df.columns.inferred_type == "string":
        return False
    return text in {str(c) for c in df.columns.tolist()}


def _label_set(df: pd.DataFrame) -> set[str]:
    return {str(c) for c in df.columns.tolist()}


def _typed(ctx: Ctx) -> str:
    """The formula as the person typed it, with its leading =."""
    text = str(ctx.get("formula")).strip()
    return text if text.startswith("=") else "=" + text


def _after(pre: list[str], assign: str) -> str:
    """The statements that prepare a column, the assignment, and a `del` of the helper variables (all start with _)."""
    names = list(dict.fromkeys(m.group(1) for line in pre if (m := re.match(r"(_\w+) = ", line))))
    return "\n".join([*pre, assign, *([f"del {', '.join(names)}"] if names else [])])


def _values(ctx: Ctx) -> dict:
    """The single values of the document ({name: value}), given as the "values" setting."""
    v = ctx.get("values", {})
    return v if isinstance(v, dict) else {}


def _formula(ctx: Ctx, target: str | None = None, notes: list | None = None) -> tuple[list[str], str]:
    """(statements to run first, the expression to assign). A column that uses its own row above needs a loop: statements.
    `notes` receives what is worth telling about the code (a calculation done in decimals)."""
    text = ctx.get("formula")
    if text is None or not str(text).strip().lstrip("="):
        return [], ""
    *pre, expr = formula.translate(str(text), ctx.df, ctx.s, ctx.frames, target=target, values=_values(ctx), notes=notes).split("\n")
    return pre, expr


_RESERVED = {*dir(builtins), "pd", "np", "plt", "data", "fig", "ax"}  # a cell called str or max would break the code after it


def _value_name(ctx: Ctx, key: str = "name") -> str:
    name = unicodedata.normalize("NFKC", ctx.text(key).strip())  # Python remembers a name in this form (`µm` is `μm`)
    if not re.fullmatch(r"[^\W\d]\w*", name) or not name.isidentifier() or keyword.iskeyword(name) or name in ("True", "False", "None"):
        raise OpError("A name for a single cell is letters, digits and underscores, starting with a letter (like avg_price).")
    if name.startswith("_") or name in _RESERVED or name in ctx.frames:
        raise OpError(f'"{name}" already means something else in the code. Choose another name, like {name.strip("_") or "value"}_1.')
    return name


@op("set_value")
def set_value(ctx: Ctx) -> Generated:
    """A single value with a name: `avg_price = sales["price"].mean()`. The formula must give one number, text, date or true/false."""
    name = _value_name(ctx)
    text = str(ctx.get("formula", "")).strip()
    if re.search(rf"\${re.escape(name)}\b", text):
        raise OpError(f"A single cell cannot use itself. Use another name than ${name} inside the formula.")
    values = {k: v for k, v in _values(ctx).items() if k != name}
    expr = formula.translate_value(text, ctx.df, ctx.s, ctx.frames, values)
    return Generated(f"Set {name} = {short(text.lstrip('=').strip(), 40)}", f"{name} = {expr}")


def _existing_value_name(ctx: Ctx, key: str = "name") -> str:
    name = unicodedata.normalize("NFKC", ctx.text(key).strip())
    if not name.isidentifier() or keyword.iskeyword(name) or name in ("True", "False", "None") or name.startswith("_") or name in _RESERVED or name in ctx.frames:
        raise OpError(f'There is no single cell called "{name}".')
    return name


@op("delete_value")
def delete_value(ctx: Ctx) -> Generated:
    name = _existing_value_name(ctx, "name")
    if "values" in ctx.p and name not in _values(ctx):
        raise OpError(f'There is no single cell called "{name}".')
    used = ctx.get("used_by", [])
    if used:
        shown = ", ".join(str(u) for u in used[:4]) + (f" and {len(used) - 4} more" if len(used) > 4 else "")
        raise OpError(f"${name} is used by {shown}. Change those first, then delete it.")
    return Generated(f"Delete {name}", f"del {name}")


@op("rename_value")
def rename_value(ctx: Ctx) -> Generated:
    old, new = _existing_value_name(ctx, "name"), _value_name(ctx, "to")
    values = _values(ctx)
    if "values" in ctx.p and old not in values:
        raise OpError(f'There is no single cell called "{old}".')
    if new in values and new != old:
        raise OpError(f'There is already a single cell called "{new}".')
    if new == old:
        raise OpError("The new name is the same as the old one.")
    return Generated(f"Rename {old} to {new}", f"{new} = {old}\ndel {old}")


@op("set_column")
def set_column(ctx: Ctx) -> Generated:
    i = ctx.pos()
    notes: list = []
    pre, expr = _formula(ctx, ctx.name(i), notes)
    if not expr:
        raise OpError("Type a formula such as =price*2.")
    code = _after(pre, ctx.set_column(i, expr))
    if formula.own_column_use(str(ctx.get("formula")), ctx.df, ctx.name(i)) == "old values":
        name = ctx.name(i)
        body = _typed(ctx).lstrip("=").strip()
        notice = (f"{short(name, 40)} now holds the result. It uses its own old values, so it is calculated once and is not a live formula. "
                  f"For the row above write {name}[i-1].")
        return Generated(f"Set {short(name)} = {short(body, 40)}", code, notice=notice)
    return Generated(f"Set {short(ctx.name(i))} = formula", code, formula=(ctx.name(i), _typed(ctx)),
                     notice=" ".join([n for n in (formula.blank_notice(str(ctx.get("formula")), ctx.df), *notes) if n]) or None)


@op("add_column")
def add_column(ctx: Ctx) -> Generated:
    name = ctx.text("name")
    if not name.strip():
        raise OpError("Give the new column a name.")
    if _has_label(ctx.df, name):
        raise OpError(f'There is already a column called "{name}".')
    notes: list = []
    pre, expr = _formula(ctx, name, notes)
    expr = expr or "None"
    at = ctx.get("at")
    n = ctx.df.shape[1]
    label = f"Add column {short(name)}"
    typed = (name, _typed(ctx)) if expr != "None" else None
    notice = " ".join([n for n in (formula.blank_notice(str(ctx.get("formula")), ctx.df), *notes) if n]) or None if expr != "None" else None
    if at is None or ctx.num("at", minimum=0) >= n:
        return Generated(label, _after(pre, f"{ctx.s}[{lit(name)}] = {expr}"), formula=typed, notice=notice)
    return Generated(label, _after(pre, f"{ctx.s}.insert({ctx.num('at')}, {lit(name)}, {expr})"), formula=typed, notice=notice)


@op("rename_column")
def rename_column(ctx: Ctx) -> Generated:
    i = ctx.pos()
    new = ctx.text("name")
    if not new.strip():
        raise OpError("The column name cannot be empty.")
    if new == ctx.label(i):
        raise OpError(f'The column is already called "{new}".')
    if _has_label(ctx.df, new):
        raise OpError(f'There is already a column called "{new}".')
    label = f"Rename {short(ctx.name(i))} to {short(new)}"
    if not ctx.dup(i) and not ctx.is_multi and ctx.usable(i):
        return Generated(label, f"{ctx.s} = {ctx.s}.rename(columns={{{ctx.key(i)}: {lit(new)}}})")
    labels = ctx.df.columns.tolist()
    labels[i] = new
    return Generated(label, wrap(f"{ctx.s}.columns = [", [lit(x) for x in labels], "]"))


@op("delete_columns")
def delete_columns(ctx: Ctx) -> Generated:
    cols = ctx.poss(required=True)
    label = f"Delete {names(ctx, cols)}"
    if ctx.all_usable(cols):
        return Generated(label, f"{ctx.s} = {ctx.s}.drop(columns={ctx.key_arg(cols)})")
    keep = [i for i in range(ctx.df.shape[1]) if i not in cols]
    return Generated(label, f"{ctx.s} = {ctx.s}.iloc[:, {ctx.positions(keep)}]")


@op("duplicate_column")
def duplicate_column(ctx: Ctx) -> Generated:
    i = ctx.pos()
    taken = _label_set(ctx.df)
    base, n = f"{ctx.name(i)}_copy", 1
    new = base
    while new in taken:
        n += 1
        new = f"{base}_{n}"
    return Generated(f"Duplicate {short(ctx.name(i))}", f"{ctx.s}.insert({i + 1}, {lit(new)}, {ctx.ref(i)})")


WIDE_MOVE = 1000  # columns above which move_column reorders by position instead of insert/pop


@op("move_column")
def move_column(ctx: Ctx) -> Generated:
    i = ctx.pos()
    to = min(max(ctx.num("to"), 0), ctx.df.shape[1] - 1)
    if to == i:
        raise OpError("The column is already there.")
    if ctx.df.shape[1] > WIDE_MOVE:  # insert and pop split a wide table into thousands of blocks (half a second at 15,000 columns): one reorder by position does not
        order = ctx.tmp("order")
        code = f"{order} = list(range({ctx.s}.shape[1]))\n{order}.insert({to}, {order}.pop({i}))\n{ctx.s} = {ctx.s}.iloc[:, {order}]"
        return Generated(f"Move {short(ctx.name(i))}", code)
    key = ctx.key(i)
    return Generated(f"Move {short(ctx.name(i))}", f"{ctx.s}.insert({to}, {key}, {ctx.s}.pop({key}))")


# --------------------------------------------------------------------------------------------------
# rows


@op("insert_rows")
def insert_rows(ctx: Ctx) -> Generated:
    at, count = ctx.num("at", minimum=0), ctx.num("count", 1, minimum=1)
    n = len(ctx.df)
    if at > n:
        raise OpError(f"The sheet has {n} rows; rows can be inserted at 0 to {n}.")
    if isinstance(ctx.df.index, pd.MultiIndex):
        raise OpError("Rows cannot be inserted into a sheet with a multi-level index. Reset the index first.")
    if not ctx.df.columns.is_unique:
        raise OpError("Two columns have the same name. Rename one of them first.")
    s = ctx.s
    label = f"Insert {count} row{'s' if count > 1 else ''}"
    blank = f"{s}.iloc[:0].reindex(range({count}))"
    lines, cleanup = [], []
    if ctx.default_index:
        parts, tail = [f"{s}.iloc[:{at}]", blank, f"{s}.iloc[{at}:]"], ["ignore_index=True"]
    else:
        if pd.api.types.is_integer_dtype(ctx.df.index.dtype) and n and ctx.df.index.notna().any():  # row numbers stay whole numbers: the new rows go on after the highest one
            new = f"{s}.iloc[:0].reindex(range({s}.index.max() + 1, {s}.index.max() + {count + 1}))"
        elif isinstance(ctx.df.index, pd.DatetimeIndex) and ctx.df.index.tz is not None:
            new = f"{blank}.set_axis(pd.DatetimeIndex([pd.NaT] * {count}, tz={lit(str(ctx.df.index.tz))}))"
        else:  # text, dates, repeated labels: the new rows get no label
            new = f"{blank}.set_axis([{'pd.NaT' if isinstance(ctx.df.index, pd.DatetimeIndex) else 'None'}] * {count})"
        above = _row_labels(ctx, at - 1, 1) if 0 < at < n else None
        if above:  # below the row with this label, wherever it is by then
            at = ctx.tmp("at")
            lines = [f"{at} = {s}.index.get_loc({above}) + 1"]
            cleanup = [f"del {at}"]
            parts, tail = [f"{s}.iloc[:{at}]", new, f"{s}.iloc[{at}:]"], []
        else:
            parts, tail = [p for p in ((f"{s}.iloc[:{at}]" if at else None), new, (f"{s}.iloc[{at}:]" if at < n else None)) if p], []
    return Generated(label, "\n".join([*lines, wrap(f"{s} = pd.concat(", [f"[{', '.join(parts)}]", *tail], ")"), *cleanup]))


def _row_labels(ctx: Ctx, row: int, n: int, most: int = 200) -> str | None:
    """The labels of rows row..row+n-1 as code (a label, a range on a default index, or a list), so the step still
    hits the same rows when an earlier step changes which rows are there. None: use positions."""
    index = ctx.df.index
    if isinstance(index, pd.MultiIndex) or not index.is_unique or n > most:
        return None
    block = index[row : row + n]
    if len(block) != n or block.isna().any():
        return None
    try:
        if n == 1:
            return lit(block[0])
        if ctx.default_index:
            return f"range({block[0]}, {block[-1] + 1})"
        return "[" + ", ".join(lit(v) for v in block) + "]"
    except OpError:
        return None


@op("delete_rows")
def delete_rows(ctx: Ctx) -> Generated:
    r0, r1 = ctx.num("row0", minimum=0), ctx.num("row1", minimum=0)
    r0, r1 = min(r0, r1), max(r0, r1)
    n, s = len(ctx.df), ctx.s
    if r1 >= n:
        raise OpError(f"The sheet has {n} rows.")
    if ctx.df.index.is_unique:  # the other rows keep their labels
        labels = _row_labels(ctx, r0, r1 - r0 + 1)
        by_position = f"{s}.index[{r0}:{r1 + 1}]" if r0 != r1 else f"{s}.index[{r0}]"
        expr = f"{s}.drop(index={labels or by_position})"
    else:
        if r0 > 0 and r1 < n - 1 and not ctx.df.columns.is_unique:
            raise OpError("Two columns have the same name. Rename one of them first.")
        ignore = ", ignore_index=True" if ctx.default_index else ""
        expr = f"{s}.iloc[:0]" if (r0, r1) == (0, n - 1) else f"{s}.iloc[{r1 + 1}:]" if r0 == 0 else f"{s}.iloc[:{r0}]" if r1 == n - 1 else f"pd.concat([{s}.iloc[:{r0}], {s}.iloc[{r1 + 1}:]]{ignore})"
    count = r1 - r0 + 1
    label = f"Delete {count} row{'s' if count > 1 else ''}"
    return Generated(label, f"{s} = {expr}")


@op("sort")
def sort(ctx: Ctx) -> Generated:
    by = ctx.get("by", [])
    if not isinstance(by, list) or not by:
        raise OpError("Choose a column to sort by.")
    by = [b if isinstance(b, dict) else {"col": b} for b in by]  # a bare column number sorts ascending
    cols = [ctx.check(b.get("col")) for b in by]
    asc = [b.get("asc", True) is not False for b in by]
    keys = [ctx.key(i) for i in cols]
    args = [keys[0] if len(keys) == 1 else "[" + ", ".join(keys) + "]"]
    if not all(asc):
        args.append("ascending=" + ("False" if len(asc) == 1 else "[" + ", ".join(map(str, asc)) + "]"))
    if len(cols) == 1:
        args.append('kind="stable"')
    texts = [_plain_text(ctx.series(i)) for i in cols]
    if any(texts) and not ctx.get("match_case"):  # Excel ignores capitals: apple, Apple, banana, Cherry
        folded = "c.str.lower()"
        if any(_has_accents(ctx.series(i)) for i, t in zip(cols, texts) if t):  # Élan sorts with E, not after zebra
            folded += '.str.normalize("NFKD").str.replace("[\\u0300-\\u036f]", "", regex=True)'
        if all(texts):
            args.append(f"key=lambda c: {folded}")
        else:  # numbers, dates and categories keep their own order
            args.append(f'key=lambda c: {folded} if pd.api.types.infer_dtype(c) == "string" else c')
    label = "Sort by " + ", ".join(short(ctx.name(i)) + ("" if a else " (descending)") for i, a in zip(cols, asc))
    return ctx.out(f"{ctx.s}.sort_values({', '.join(args)})", label)


# --------------------------------------------------------------------------------------------------
# filter

_SYMBOL = {
    "eq": "=", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<=", "contains": "contains",
    "not_contains": "does not contain", "starts": "starts with", "ends": "ends with", "in": "in", "not_in": "not in",
    "between": "between", "blank": "is blank", "not_blank": "is not blank",
}  # fmt: skip
_COMPARE = {"eq": "==", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}


def _value(ctx: Ctx, i: int, vk: str, text, tz) -> object:
    text = text if isinstance(text, str) else str(text)
    value = parse_as(vk, text, tz, _locale(ctx))
    if value is BAD:
        hint = {
            "number": "Type a number such as 12 or 3.5.",
            "bool": "Type true or false.",
            "date": "Type a date such as 2024-01-31.",
            "timedelta": "Type a duration such as 2 days.",
        }[vk]
        kind = {"number": "numbers", "bool": "true/false", "date": "dates", "timedelta": "durations"}[vk]
        raise OpError(f'"{ctx.name(i)}" holds {kind}, so "{text}" does not fit. {hint}')
    return value


def _formula_condition(ctx: Ctx, text: str) -> tuple[str, bool, str]:
    """A yes/no formula such as `price * qty > 100` as a filter condition."""
    shown = text.strip().lstrip("=").strip()
    if not shown:
        raise OpError("The formula is empty. Try something like price * quantity > 100.")
    code = formula.translate(shown, ctx.df, ctx.s, ctx.frames, values=_values(ctx))
    try:  # run it on a few rows: it has to give a yes/no value for every row
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            env = {"pd": pd, "np": np, **_values(ctx), **{k: v for k, v in ctx.frames.items() if k != ctx.s}, ctx.s: ctx.df.head(200)}
            probe = eval(code, env)
    except Exception as e:
        raise OpError(f"This formula cannot be used as a filter: {e}") from None
    ok_bool = isinstance(probe, (pd.Series, np.ndarray)) and (
        pd.api.types.is_bool_dtype(probe) or (len(probe) > 0 and pd.api.types.infer_dtype(probe, skipna=True) == "boolean")
    )
    if not ok_bool:
        raise OpError("A filter formula must be a yes/no test, like price * quantity > 100 or AND(price > 5, region = \"North\").")
    return code, False, short(shown, 40)


def _quoted(text: str) -> str:
    """A value in a filter label: quoted when a comma or a space at the ends would make it read as two."""
    return f'"{text}"' if "," in text or text != text.strip() else text


def _condition(ctx: Ctx, c: dict) -> tuple[str, bool, str]:
    """(code, is a single call or negation so it needs no parentheses, label)"""
    if c.get("formula") is not None:
        return _formula_condition(ctx, str(c["formula"]))
    if isinstance(c.get("value"), dict) and c["value"].get("name"):  # compared with a single cell: {"value": {"name": "limit"}}
        symbol = {"eq": "=", "ne": "<>", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}.get(c.get("op"))
        if symbol is None:
            raise OpError("A single cell can be compared with =, <>, <, <=, > or >=.")
        column = ctx.name(ctx.check(c.get("col"))).replace("]", "]]")
        return _formula_condition(ctx, f"[{column}] {symbol} ${c['value']['name']}")
    i = ctx.check(c.get("col"))
    o = c.get("op")
    if o not in _SYMBOL:
        raise OpError(f'Unknown filter "{o}".')
    ref, series, name = ctx.ref(i), ctx.series(i), ctx.name(i)
    vk = value_kind(series)
    if vk == "other":
        raise OpError(f'"{name}" has a type that cannot be filtered here. Change its type first.')
    tz = tz_of(series)
    kind = kind_of(series.dtype)
    nullable = is_nullable(series.dtype)
    shown = short(name)

    if o == "blank":
        return f"{ref}.isna()", True, f"{shown} is blank"
    if o == "not_blank":
        return f"{ref}.notna()", True, f"{shown} is not blank"

    raw = c.get("value")
    if o == "between":
        pair = raw if isinstance(raw, (list, tuple)) else None
        if pair is None or len(pair) != 2:
            raise OpError("Between needs two values.")
        lo, hi = (None if v is None or str(v).strip() == "" else v for v in pair)
        if lo is None and hi is None:
            raise OpError("Enter a lower or an upper limit.")
    elif o in ("in", "not_in"):
        items = raw if isinstance(raw, (list, tuple)) else [x.strip() for x in str(raw or "").split(",")]
        blank_too = any(x is None for x in items)  # null in the list stands for the blank cells
        items = [x if isinstance(x, str) else str(x) for x in items if x is not None]
        items = [x for x in dict.fromkeys(items) if x != ""]
        if not items and not blank_too:
            raise OpError("Enter at least one value.")
    elif raw is None or (isinstance(raw, str) and raw == "" and o not in ("eq", "ne")):
        raise OpError(f'Enter a value to filter "{name}" by.')

    # text operators work on any column by reading it as text
    if o in ("contains", "not_contains", "starts", "ends"):
        text = raw if isinstance(raw, str) else str(raw)
        base = ref if vk == "text" else f'{ref}.astype("string")'
        if o in ("contains", "not_contains"):
            call = f"{base}.str.contains({lit(text)}, case=False, regex=False, na=False)"
        else:
            method = "startswith" if o == "starts" else "endswith"
            call = f"{base}.str.lower().str.{method}({lit(text.lower())}, na=False)"
        return (("~" if o == "not_contains" else "") + call), True, f"{shown} {_SYMBOL[o]} {short(text)}"

    if kind == "bool" and o not in ("eq", "ne", "in", "not_in"):
        raise OpError(f'"{name}" is true/false. Filter it with = or !=.')
    mixed = vk == "infer" and kind == "object" and pd.api.types.infer_dtype(series, skipna=True).startswith("mixed")

    # date columns that carry a time: compare days when the value is a day
    base = ref
    day_only = False
    if kind == "date":
        non_null = series.dropna()
        if len(non_null) and (non_null.dt.normalize() != non_null).any():
            day_only = True

    def one(text):
        return _value(ctx, i, vk, text, tz)

    def lit_of(v):
        return value_lit(v)

    def date_base(*values):
        nonlocal base
        if day_only and all(isinstance(v, pd.Timestamp) and v == v.normalize() for v in values):
            base = f"{ref}.dt.normalize()"

    fold = vk == "text" and not c.get("match_case") and o in ("eq", "ne", "in", "not_in")  # Excel ignores upper/lower case

    def cased(v) -> bool:
        return isinstance(v, str) and v.lower() != v.upper()

    if o in ("in", "not_in"):
        values = [one(x) for x in items]
        if fold and any(cased(v) for v in values):
            ref_, values = f"{ref}.str.lower()", list(dict.fromkeys(v.lower() for v in values))
        else:
            ref_ = ref
        shown_items = ", ".join([_quoted(x) for x in items] + (["(blank)"] if blank_too else []))
        label = f"{shown} {_SYMBOL[o]} {short(shown_items)}"
        test = f"{ref_}.isin([{', '.join(lit_of(v) for v in values)}])" if values else None
        if o == "in":
            if not values:
                return f"{ref}.isna()", True, label
            return (f"{test} | {ref}.isna()", False, label) if blank_too else (test, True, label)
        if not values:
            return f"{ref}.notna()", True, label
        return (f"~{test} & {ref}.notna()", False, label) if blank_too else (f"~{test}", True, label)

    if o == "between":
        values = [None if v is None else one(v) for v in (lo, hi)]
        present = [v for v in values if v is not None]
        try:
            swapped = len(present) == 2 and present[0] > present[1]
        except TypeError:  # a number and a text, from a column that mixes them: _orderable says so
            swapped = False
        if swapped:
            raise OpError("The lower limit is above the upper limit.")
        date_base(*present)
        # both limits must suit a column of different kinds, so a text among them is the one to check
        base = _orderable(base, series, kind, mixed, next((v for v in present if isinstance(v, (str, bool))), present[0]))
        if len(present) == 2:
            return f"{base}.between({lit_of(present[0])}, {lit_of(present[1])})", True, f"{shown} between {short(lo)} and {short(hi)}"
        op_ = ">=" if values[1] is None else "<="
        return f"{base} {op_} {lit_of(present[0])}", False, f"{shown} {op_} {short(lo if hi is None else hi)}"

    value = one(raw)
    text = raw if isinstance(raw, str) else str(raw)
    label = f"{shown} {_SYMBOL[o]} {short(_quoted(text))}"
    date_base(value)
    if o in ("gt", "ge", "lt", "le"):
        base = _orderable(base, series, kind, mixed, value)
    if kind == "bool" and o in ("eq", "ne") and isinstance(value, bool) and not nullable:
        return (ref if value == (o == "eq") else f"~{ref}"), True, label
    if fold and cased(value):
        base, value = f"{ref}.str.lower()", value.lower()
    code = f"{base} {_COMPARE[o]} {lit_of(value)}"
    if o == "ne" and nullable:
        return f"({code}) | {ref}.isna()", False, label
    return code, False, label


def _orderable(base: str, series: pd.Series, kind: str, mixed: bool, value) -> str:
    """The column expression to use with < > or between."""
    if kind == "category":
        if series.cat.ordered:
            return base
        categories = series.cat.categories
        base = f'{base}.astype("{categories.dtype}")'
        mixed = categories.dtype == object and pd.api.types.infer_dtype(categories).startswith("mixed")
    if mixed:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f'pd.to_numeric({base}, errors="coerce")'
        raise OpError(f'"{series.name}" mixes numbers and text. Change its type first.')
    return base


@op("filter")
def filter_rows(ctx: Ctx) -> Generated:
    conditions = ctx.get("conditions", [])
    if not isinstance(conditions, list) or not conditions:
        raise OpError("Add at least one condition.")
    parts = [_condition(ctx, c) for c in conditions]
    join = " | " if ctx.choice("match", ("all", "any"), "all") == "any" else " & "
    if len(parts) == 1:
        mask = parts[0][0]
    else:
        pieces = [code if single else f"({code})" for code, single, _ in parts]
        mask = join.join(pieces)
        if len(f"{ctx.s} = {ctx.s}[{mask}]") > LINE:
            sep = "\n   " + join
            mask = "\n    " + sep.join(pieces) + "\n"
    label = "Filter " + (f" {'and' if join == ' & ' else 'or'} ".join(l for *_, l in parts) if len(parts) <= 2 else f"{len(parts)} conditions")
    return ctx.out(f"{ctx.s}[{mask}]", label)


# --------------------------------------------------------------------------------------------------
# missing values, duplicates, types, text


@op("drop_duplicates")
def drop_duplicates(ctx: Ctx) -> Generated:
    cols = ctx.poss()
    keep = ctx.choice("keep", ("first", "last"), "first")
    args = []
    if cols:
        args.append("subset=" + ctx.key_arg(cols))
    if keep != "first":
        args.append(f'keep="{keep}"')
    label = "Drop duplicates" + (f" by {names(ctx, cols)}" if cols else "")
    return ctx.out(f"{ctx.s}.drop_duplicates({', '.join(args)})", label)


@op("drop_missing")
def drop_missing(ctx: Ctx) -> Generated:
    cols = ctx.poss()
    how = ctx.choice("how", ("any", "all"), "any")
    args = []
    if how == "all":
        args.append('how="all"')
    if cols:
        args.append("subset=" + ctx.key_arg(cols))
    where = f" in {names(ctx, cols)}" if cols else ""
    blank = ctx.df.iloc[:, cols].isna() if cols else ctx.df.isna()
    gone = int((blank.all(axis=1) if how == "all" else blank.any(axis=1)).sum()) if blank.shape[1] else 0
    total = len(ctx.df)
    notice = None
    if gone == 0:
        label, notice = "Drop rows with missing values" + where, ("No row has a missing value" if how == "any" else "No row is blank all through") + (f" in {names(ctx, cols)}" if cols else "") + ", so nothing is removed."
    elif gone == total:
        label = f"Drop all {total:,} rows with missing values{where}"
        notice = (f"Every one of the {total:,} rows has a missing value{where}, so the sheet will be empty. "
                  + ("Choose fewer columns, or remove only rows that are empty in all of them." if how == "any" else "Choose fewer columns."))
    else:
        label = f"Drop {gone:,} row{'s' if gone != 1 else ''} with missing values{where}"
        notice = f"{gone:,} of {total:,} rows are removed."
    return dataclasses.replace(ctx.out(f"{ctx.s}.dropna({', '.join(args)})", label), notice=notice)


def _group_lines(ctx: Ctx, items: list[tuple[int, str | None, str]]) -> str:
    """items: (column, cast or None, call after the cast, e.g. 'fillna(0)'). Identical calls share one statement."""
    lines, done = [], set()
    for i, cast, call in items:
        if i in done:
            continue
        same = [j for j, c2, call2 in items if call2 == call and c2 is None and cast is None and j not in done]
        if len(same) > 1 and (len(same) == ctx.df.shape[1] or ctx.all_usable(same)):
            if len(same) == ctx.df.shape[1]:
                lines.append(f"{ctx.s} = {ctx.s}.{call}")
            else:
                keys = ctx.keys(same)
                lines.append(f"{ctx.s}[{keys}] = {ctx.s}[{keys}].{call}")
            done.update(same)
            continue
        expr = ctx.col_expr(i)
        expr = f"{expr}.{cast}.{call}" if cast else f"{expr}.{call}"
        lines.append(ctx.set_column(i, expr))
        done.add(i)
    return "\n".join(lines)


@op("fill_missing")
def fill_missing(ctx: Ctx) -> Generated:
    explicit = ctx.poss()
    cols = explicit or list(range(ctx.df.shape[1]))
    method = ctx.choice("method", ("value", "mean", "median", "mode", "ffill", "bfill", "zero", "interpolate"), "value")
    if method == "interpolate" or any(ctx.get(k) for k in ("by", "fit", "flag")):
        return prep.fill_extended(ctx)  # per group, from one part, with a flag column, or interpolated
    having = [i for i in cols if ctx.series(i).isna().any()]
    if not having:
        raise OpError("There are no missing values to fill" + (f" in {names(ctx, cols)}." if explicit else "."))
    how = method if method != "value" else lit(ctx.get("value", ""))

    def title(touched: list[int]) -> str:  # only the columns that are changed: a chosen column without blanks is not named
        return f"Fill missing {'in ' + names(ctx, touched) + ' ' if explicit else ''}with {how}"

    items = []
    if method in ("ffill", "bfill"):
        items = [(i, None, f"{method}()") for i in having]
    elif method in ("mean", "median"):
        for i in having:
            series = ctx.series(i)
            if kind_of(series.dtype) not in ("int", "float"):
                if explicit:
                    raise OpError(f'The {method} needs numbers, but "{ctx.name(i)}" is not a number column.')
                continue
            stat = getattr(series, method)()
            if pd.isna(stat):
                continue
            cast = 'astype("Float64")' if kind_of(series.dtype) == "int" and is_nullable(series.dtype) and stat != int(stat) else None
            if cast and _inexact(series, None):  # float would change a number that is not blank: the column becomes general
                cast = "astype(object)"
            items.append((i, cast, f"fillna({ctx.ref(i)}.{method}())"))
        if not items:
            raise OpError(f"There are no numbers to take the {method} of.")
        # mean/median of several columns in one statement
        plain = [i for i, cast, _ in items if cast is None]
        if len(plain) > 1:
            keys = ctx.keys(plain)
            lines = [f"{ctx.s}[{keys}] = {ctx.s}[{keys}].fillna({ctx.s}[{keys}].{method}())"]
            lines += [ctx.set_column(i, f"{ctx.col_expr(i)}.{cast}.{call}") for i, cast, call in items if cast]
            return Generated(title([i for i, _, _ in items]), "\n".join(lines))
    elif method == "mode":
        for i in having:
            if ctx.series(i).notna().any():
                items.append((i, None, f"fillna({ctx.ref(i)}.mode()[0])"))
        if not items:
            raise OpError("There are no values to take the most common one from.")
    else:
        text = "0" if method == "zero" else ctx.get("value")
        if text is None:
            raise OpError("Enter the value to fill with.")
        text = text if isinstance(text, str) else str(text)
        for i in having:
            series = ctx.series(i)
            vk = value_kind(series)
            if method == "zero":
                if vk != "number":
                    if explicit:
                        raise OpError(f'"{ctx.name(i)}" is not a number column, so it cannot be filled with zero.')
                    continue
                value = 0
            else:
                if text == "" and vk != "text":
                    raise OpError("Enter the value to fill with.")
                value = read(series, text, _locale(ctx))
            cast, _ = fit(series.dtype, [value], series)
            items.append((i, cast, f"fillna({value_lit(value)})"))
        if not items:
            raise OpError("Nothing to fill with zero: there are no number columns with missing values.")
    return Generated(title([i for i, _, _ in items]), _group_lines(ctx, items))


@op("change_type")
def change_type(ctx: Ctx) -> Generated:
    cols = ctx.poss(required=True)
    to = ctx.choice("to", ("number", "integer", "text", "date", "category", "boolean", "duration", "time"))
    todo = []
    for i in cols:
        kind = kind_of(ctx.series(i).dtype)
        if kind == "other":
            raise OpError(f'"{ctx.name(i)}" has a type that cannot be converted here. Use code.')
        done = (
            (to == "number" and kind in ("int", "float"))
            or (to == "text" and kind == "str")
            or (to == "date" and kind == "date")
            or (to == "category" and kind == "category")
            or (to == "boolean" and kind == "bool")
            or (to in ("duration", "time") and kind == "timedelta")
        )
        if not done:
            todo.append(i)
    if not todo:
        raise OpError(f"{'That column is' if len(cols) == 1 else 'Those columns are'} already of that type.")
    builders = {
        "number": _to_number, "integer": _to_integer, "text": _to_text, "date": _to_date,
        "category": _to_category, "boolean": _to_boolean, "duration": _to_duration, "time": _to_duration,
    }  # fmt: skip
    build_expr = builders[to]
    code = per_column(ctx, todo, lambda ref, i: build_expr(ctx, ref, i))
    notes = list(dict.fromkeys(ctx.notes))
    lost = _unreadable(ctx, todo, build_expr) if to in ("number", "integer", "date", "duration", "time") else 0
    if lost:
        notes.append(f"{lost} not readable")
    return Generated(f"Change {names(ctx, todo)} to {to}" + "".join(f" ({n})" for n in notes), code)


def _unreadable(ctx: Ctx, todo: list[int], build_expr) -> int:
    """How many cells that hold something become missing by the conversion (checked by running it)."""
    total = 0
    for i in todo:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                out = eval(build_expr(ctx, ctx.ref(i), i), {"pd": pd, "np": np, ctx.s: ctx.df})
            total += int((ctx.series(i).notna().to_numpy() & pd.isna(np.asarray(out, dtype=object))).sum())
        except Exception:  # only a count for the label; the conversion itself reports real problems
            continue
    return total


def _plain_text(series: pd.Series) -> bool:
    """str dtype, or object holding only strings (so .str is safe)."""
    kind = kind_of(series.dtype)
    return kind == "str" or (kind == "object" and pd.api.types.infer_dtype(series, skipna=True) in ("string", "empty"))


def _has_accents(series: pd.Series) -> bool:
    """Does any text of the column have a letter outside ASCII (so that its order by code point is not the order a reader expects)?"""
    text = series.dropna()
    return bool(len(text)) and bool(text.astype(str).str.contains(r"[^\x00-\x7f]", regex=True).any())


def _base(series: pd.Series, ref: str) -> tuple[pd.Series, str]:
    """Categories are read as the type of their labels."""
    if kind_of(series.dtype) == "category":
        dtype = series.cat.categories.dtype
        return series.astype(dtype), f'{ref}.astype("{dtype}")'
    return series, ref


def _european(text: pd.Series) -> bool:
    """1.234,50 and 12,5: the data proves that a comma is the decimal mark (and a dot groups thousands)."""
    values = text.astype(str)
    proof = values.str.contains(r"\d,(?:\d{1,2}|\d{4,})(?!\d)(?!,)", regex=True) | values.str.contains(r"\d\.\d{3},\d", regex=True)
    if not proof.any():
        return False
    us = values.str.contains(r"\d,\d{3}(?:,\d{3})*\.\d", regex=True)  # 1,234.50 is the other way round
    dots = values[values.str.contains(".", regex=False)]
    return not us.any() and bool(dots.map(lambda t: bool(re.fullmatch(r"[^\d.,]*-?\d{1,3}(?:\.\d{3})+(?:,\d+)?[^\d.,]*", t.strip()))).all())


def _to_number(ctx: Ctx, ref: str, i: int) -> str:
    series, ref = _base(ctx.series(i), ref)
    kind = kind_of(series.dtype)
    if kind in ("int", "float"):
        return ref
    if kind == "bool":
        return f'{ref}.astype("{"Int64" if is_nullable(series.dtype) else "int64"}")'
    if kind in ("date", "timedelta"):
        raise OpError(f'"{ctx.name(i)}" holds dates, which cannot be turned into numbers directly.')
    expr, divide = ref, ""
    if _plain_text(series):
        text = series.dropna().astype(str)
        if text.str.contains(r"^\s*\(.*\)\s*$").any():
            expr += '.str.replace(r"^\\s*\\((.*)\\)\\s*$", r"-\\1", regex=True)'
        if len(text) and text.str.strip().str.endswith("%").all():
            expr += '.str.replace("%", "", regex=False)'
            divide = " / 100"
        chars = "".join(c for c in "$€£¥" if text.str.contains(c, regex=False).any())
        if _european(text):
            expr += '.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)'
        elif text.str.contains(",", regex=False).any():  # only thousands separators: 1,234 but not 1,5
            expr += '.str.replace(r"(?<=\\d),(?=\\d{3}(?!\\d))", "", regex=True)'
        if text.str.contains(r"\s").any() and chars:
            chars += r"\s"
        if chars:
            expr += f'.str.replace(r"[{chars}]", "", regex=True)'
    return f'pd.to_numeric({expr}, errors="coerce"){divide}'


def _numbers(series: pd.Series) -> pd.Series:
    """What 'number' would give, only for deciding whether rounding is needed."""
    if _plain_text(series):
        non_null = series.dropna().astype(str)
        if _european(non_null):
            pct = len(non_null) and non_null.str.strip().str.endswith("%").all()
            text = non_null.str.replace(r"[^\d.,+\-eE]", "", regex=True)
            got = pd.to_numeric(text.str.replace(".", "", regex=False).str.replace(",", ".", regex=False), errors="coerce").dropna()
            return got / 100 if pct else got
        parsed = non_null.drop_duplicates().map(lambda t: parse_number(str(t)))
        return pd.to_numeric(parsed.dropna(), errors="coerce")
    return pd.to_numeric(series, errors="coerce").dropna()


def _to_integer(ctx: Ctx, ref: str, i: int) -> str:
    series, _ = _base(ctx.series(i), ref)
    if kind_of(series.dtype) == "bool":
        return f'{ref}.astype("Int64")'
    number = _to_number(ctx, ref, i)
    numbers = _numbers(series) if kind_of(series.dtype) not in ("int", "float") else series.dropna()
    if np.isinf(numbers.astype(float)).any():
        raise OpError(f'"{ctx.name(i)}" has infinite values, which cannot be integers.')
    rounding = ".mul(1 + 4e-16).round()" if (numbers.astype(float) % 1 != 0).any() else ""  # halves go away from zero, like Excel
    if kind_of(series.dtype) == "int":
        return f'{number}.astype("Int64")'
    base_num = f"({number})" if number.endswith(" / 100") else number
    return f'{base_num}{rounding}.astype("Int64")'


def _to_text(ctx: Ctx, ref: str, i: int) -> str:
    return f'{ref}.astype("str")'


_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")
_OFFSET = re.compile(r"(?:Z|[+-]\d{2}:?\d{2})$")


_NUMERIC_DATE = re.compile(r"(\d{1,4})([./-])(\d{1,2})\2(\d{1,4})(?:([ T])(\d{1,2}):(\d{2})(?::(\d{2}))?)?")
_NAMED_DATE = re.compile(
    r"(?=.*\d)(?=.*\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b)[\w ,.:/-]+", re.I
)


def _unambiguous(found: list, flag: bool | None) -> bool | None:
    """Day first (True), month first (False) when every numeric date shows by itself which; None when one cannot tell."""
    day_first = flag
    for m in found:
        a, sep, b, c = m[1], m[2], m[3], m[4]
        if len(a) == 4:
            continue  # year first
        if flag is None and sep == "/" and a != b:
            here = True if int(a) > 12 else False if int(b) > 12 else None
            if here is None or (day_first is not None and here != day_first):
                return None
            day_first = here
        elif flag is None and sep != "/":
            if day_first is False:
                return None
            day_first = True
    return bool(day_first) if day_first is not None else False


def _date_args(ctx: Ctx, text: pd.Series) -> str:
    """The arguments after the column for pd.to_datetime. One explicit format read from the data, never a guess per cell:
    dots and dashes are day first, slashes are decided by the numbers (a first part above 12 means day first), and
    when the data cannot tell, month first (noted in the label)."""
    flag = ctx.get("day_first")
    if flag is not None and not isinstance(flag, bool):
        raise OpError('"day_first" must be true, false or empty.')
    iso, named, bad, found = [], [], [], []
    for t in text:
        m = _NUMERIC_DATE.fullmatch(t)
        if _ISO.fullmatch(t):
            iso.append(t)
        elif m:
            found.append(m)
        elif _NAMED_DATE.fullmatch(t):
            named.append(t)
        else:
            bad.append(t)
    if not found:
        if (iso or named) and not iso:
            return ', format="mixed"'
        if iso and named:
            return ', format="mixed"'
        return ""  # handled by the caller (ISO) or nothing readable at all
    if iso:
        day_first = _unambiguous(found, flag)
        if day_first is not None:  # every date says by itself which part is the day: read each one on its own
            return ', format="mixed"' + (", dayfirst=True" if day_first else "")
        raise OpError("The dates are written in different ways (some as 2024-01-31, some as 31.01.2024). Change them in separate steps.")
    shapes = set()
    slash = [m for m in found if m[2] == "/" and len(m[1]) <= 2 and len(m[4]) in (2, 4)]
    order = []  # True: day first
    for m in found:
        a, sep, b, c = m[1], m[2], m[3], m[4]
        time = (m[5], m[8] is not None) if m[6] else None
        if len(a) == 4 and len(c) <= 2:
            shapes.add(("ymd", sep, time))
        elif len(c) in (2, 4) and len(a) <= 2:
            shapes.add(("dmy" if len(c) == 4 else "dmy2", sep, time))
        else:
            bad.append(m[0])
    if not shapes:
        return ', format="mixed"'
    if len({(k, sep) for k, sep, _ in shapes}) > 1:
        raise OpError("The dates are written in different ways (for example 31.01.2024 and 31/01/2024). Change them in separate steps.")
    kind, sep, _ = next(iter(shapes))
    year = {"ymd": "%Y", "dmy": "%Y", "dmy2": "%y"}[kind]
    day_first = True
    if kind != "ymd":
        if flag is not None:
            day_first = flag
        elif sep == "/":
            first = any(int(m[1]) > 12 for m in found if len(m[1]) <= 2)
            second = any(int(m[3]) > 12 for m in found)
            if first and second:
                raise OpError("Some dates have a first number above 12 and others a second number above 12, so they mix day-first and month-first. Fix them first.")
            day_first = first
            if not first and not second:
                ctx.notes.append("month first")
        else:
            day_first = True
    d, mo = ("%d", "%m") if day_first else ("%m", "%d")
    date = f"{year}{sep}{mo}{sep}{d}" if kind == "ymd" else f"{d}{sep}{mo}{sep}{year}"
    times = {t for _, _, t in shapes}
    if named:  # month names are never ambiguous; the numbers keep the order decided above
        return ', format="mixed"' + (", dayfirst=True" if day_first and kind != "ymd" else "")
    if len(times) == 1:
        t = next(iter(times))
        fmt = date if t is None else f"{date}{t[0]}%H:%M" + (":%S" if t[1] else "")
        return f", format={lit(fmt)}"
    return f', format="mixed"' + (", dayfirst=True" if day_first and kind != "ymd" else "")


def _to_date(ctx: Ctx, ref: str, i: int) -> str:
    series, ref = _base(ctx.series(i), ref)
    kind = kind_of(series.dtype)
    if kind in ("int", "float", "bool", "timedelta"):
        raise OpError(f'"{ctx.name(i)}" holds {"durations" if kind == "timedelta" else "numbers"}, which cannot be turned into dates directly. Change it to text first.')
    if not _plain_text(series):
        return f'pd.to_datetime({ref}, errors="coerce")'
    raw = series.dropna().astype(str)
    padded = bool((raw != raw.str.strip()).any())
    text = raw.str.strip().drop_duplicates()
    extra = ""
    if text.map(lambda t: bool(_OFFSET.search(t))).any():
        extra = ", utc=True"
    shapes = text.str.replace(r"\d", "9", regex=True).nunique()
    if len(text) and text.map(lambda t: bool(_ISO.fullmatch(t))).all() and shapes <= 1:
        fmt = ""
    elif len(text) and text.map(lambda t: bool(_ISO.match(t))).all():
        fmt = ', format="ISO8601"'
    else:
        fmt = _date_args(ctx, text) or ', format="mixed"'
    src = f"{ref}.str.strip()" if padded else ref
    return f'pd.to_datetime({src}{fmt}{extra}, errors="coerce")'


def _to_category(ctx: Ctx, ref: str, i: int) -> str:
    return f'{ref}.astype("category")'


_TRUE = {"true", "yes", "y", "t", "1", "on"}
_FALSE = {"false", "no", "n", "f", "0", "off"}


def _to_duration(ctx: Ctx, ref: str, i: int) -> str:
    """A length of time (also a time of day, as the time since midnight): xlsx hh:mm cells, text such as 22:00, 1:30:15 or 2 days, a date's
    time part, or numbers as days (0.25 is 6 hours, like Excel)."""
    series, ref = _base(ctx.series(i), ref)
    kind = kind_of(series.dtype)
    shape = pd.api.types.infer_dtype(series, skipna=True)
    if kind in ("int", "float"):
        ctx.notes.append("numbers are days")
        return f'pd.to_timedelta({ref}, unit="D")'
    if kind == "date":
        ctx.notes.append("the time of day")
        return f"{ref} - {ref}.dt.normalize()"
    if shape == "time":
        return f"pd.to_timedelta({ref}.astype(str))"
    if kind in ("str", "object") and formula._clock_text(series) == "hm":
        return f'pd.to_timedelta({ref} + ":00", errors="coerce")'
    if kind in ("str", "object"):
        return f'pd.to_timedelta({ref}, errors="coerce")'
    raise OpError(f'"{ctx.name(i)}" cannot be read as a length of time. Use text such as 1:30, 22:00 or 2 days, or numbers of days.')


def _to_boolean(ctx: Ctx, ref: str, i: int) -> str:
    series, ref = _base(ctx.series(i), ref)
    kind = kind_of(series.dtype)
    if kind in ("int", "float"):
        if not series.dropna().isin([0, 1]).all():
            raise OpError(f'"{ctx.name(i)}" has numbers other than 0 and 1. Use a formula such as =qty > 0 instead.')
        return f'{ref}.astype("boolean")'
    if not _plain_text(series):
        raise OpError(f'"{ctx.name(i)}" cannot be turned into true/false directly.')
    raw = series.dropna().astype(str)
    clean = raw.str.strip().str.lower()
    seen = sorted(set(clean) & (_TRUE | _FALSE))
    mapping = ", ".join(f"{lit(k)}: {k in _TRUE}" for k in seen)
    padded = (raw != raw.str.strip()).any()
    chain = ref + (".str.strip()" if padded else "") + ".str.lower()"
    return f'{chain}.map({{{mapping}}}).astype("boolean")'


_TEXT_STEPS = {  # step: (code, words for the label)
    "trim": (".str.strip()", "Trim"), "tidy": (".str.replace(r\"\\s+\", \" \", regex=True).str.strip()", "Tidy"),
    "lower": (".str.lower()", "Lowercase"), "upper": (".str.upper()", "Uppercase"), "title": (".str.title()", "Title case"),
}  # fmt: skip


@op("text")
def text_clean(ctx: Ctx) -> Generated:
    cols = ctx.poss(required=True)
    hows = ctx.get("how")
    hows = hows if isinstance(hows, list) else [hows]  # one word, or several that are applied in this order
    if not hows or any(h not in _TEXT_STEPS for h in hows):
        raise OpError(f'"how" must be one of {", ".join(_TEXT_STEPS)}, or a list of them.')
    hows = list(dict.fromkeys(hows))
    chain = "".join(_TEXT_STEPS[h][0] for h in hows)
    for i in cols:
        series = ctx.series(i)
        if not (_plain_text(series) and series.notna().any()):
            raise OpError(f'"{ctx.name(i)}" does not hold text. Change its type to text first.')
    code = per_column(ctx, cols, lambda ref, i: f"{ref}{chain}")
    verb = " and ".join(_TEXT_STEPS[h][1].lower() if k else _TEXT_STEPS[h][1] for k, h in enumerate(hows))
    return Generated(f"{verb} {names(ctx, cols)}", code)


def _object_match(series: pd.Series, find: str, found) -> str | None:
    """Test of one cell (v) for a mixed column when pandas' own equality is not enough: a truth value is never a number, and a
    text that reads as `found` is the same thing to the reader. None when the column holds no such cell (plain replace is right)."""
    is_bool = lambda v: isinstance(v, (bool, np.bool_))  # noqa: E731
    cells = series.dropna().tolist()
    flag = "isinstance(v, (bool, np.bool_))"
    if is_bool(found):
        mixed = any(not is_bool(v) and isinstance(v, (int, float, np.number)) and v == found for v in cells)
        typed = f"{flag} and v == {value_lit(found)}" if mixed else f"v == {value_lit(found)}"
    elif isinstance(found, (int, float, np.number)):
        mixed = any(is_bool(v) and v == found for v in cells)
        typed = f"v == {value_lit(found)} and not {flag}" if mixed else f"v == {value_lit(found)}"
    else:
        mixed, typed = False, f"v == {value_lit(found)}"
    text = not isinstance(found, str) and any(isinstance(v, str) and v == find for v in cells)
    if not mixed and not text:
        return None
    return f"v is not pd.NA and (({typed})" + (f" or v == {lit(find)})" if text else ")")


def _whole_cell_items(ctx: Ctx, cols: list[int], find: str, new: str, explicit: bool) -> list:
    """[(column, cast, call)] that change the cells equal to `find` (read as the column's own kind of value) to `new`."""
    items = []
    shared: dict = {}  # columns of the same plain type (not object, category) are worked out once
    for i in cols:
        dtype = ctx.dtype(i)
        memo = ctx.kind(i) not in ("object", "category", "int") and not isinstance(dtype, pd.DatetimeTZDtype)
        if memo and dtype in shared:
            got = shared[dtype]
            if got is None:
                if explicit:
                    raise OpError(f'"{ctx.name(i)}" cannot hold "{find}".')
                continue
            items.append((i, *got))
            continue
        series = ctx.series(i)
        vk = value_kind(series)
        if vk == "other":
            if memo:
                shared[series.dtype] = None
            continue
        tz = tz_of(series)
        found = parse_as(vk, find, tz, _locale(ctx))
        if found is BAD:
            if explicit:
                raise OpError(f'"{ctx.name(i)}" holds {vk} values, so "{find}" cannot be in it.')
            if memo:
                shared[series.dtype] = None
            continue
        replacement = MISSING if new == "" else read(series, new, _locale(ctx))
        cast, na = fit(series.dtype, [replacement], series)
        code_new = na if replacement is MISSING else value_lit(replacement)
        test = _object_match(series, find, found) if ctx.kind(i) == "object" and vk == "infer" else None
        if test:
            items.append((i, cast, f"mask({ctx.col_expr(i)}.map(lambda v: {test}), {code_new})"))
            continue
        items.append((i, cast, f"replace({value_lit(found)}, {code_new})"))
        if memo:
            shared[series.dtype] = (cast, f"replace({value_lit(found)}, {code_new})")
    return items


@op("replace")
def replace(ctx: Ctx) -> Generated:
    explicit = ctx.poss()
    cols = explicit or list(range(ctx.df.shape[1]))
    find, new = ctx.text("find"), ctx.text("replace", "")
    whole = bool(ctx.get("whole_cell", False))
    if find == "":
        raise OpError("Enter the text to find.")
    label = f"Replace {short(find)} with {short(new) if new else 'nothing'}"
    if not whole:
        # Text is searched for the part; numbers, dates and the like have no part to find: only a cell that is exactly the value counts.
        todo = [i for i in cols if _plain_text(ctx.series(i))]
        other = [i for i in cols if i not in todo] if explicit else []  # chosen columns only: a replace over the whole sheet stays with the text
        items = _whole_cell_items(ctx, other, find, new, True) if other else []
        if not todo and not items:
            raise OpError("There is no text column to search.")
        lines = [per_column(ctx, todo, lambda ref, i: f"{ref}.str.replace({lit(find)}, {lit(new)}, regex=False)")] if todo else []
        if items:
            lines.append(_group_lines(ctx, items))
        hit = [i for i, _, _ in items]
        notice = None
        if hit:
            notice = (f"{names(ctx, hit)} {'holds' if len(hit) == 1 else 'hold'} numbers or other values that are not text, so only cells that are exactly "
                      f"{short(find, 30)} are replaced there" + (", and text in the other columns is replaced wherever it occurs." if todo else "."))
        return Generated(label, "\n".join(lines), notice=notice)
    items = _whole_cell_items(ctx, cols, find, new, bool(explicit))
    if not items:
        raise OpError(f'"{find}" cannot occur in {"those columns" if explicit else "this sheet"}.')
    return Generated(label, _group_lines(ctx, items))


@op("split_column")
def split_column(ctx: Ctx) -> Generated:
    i = ctx.pos()
    sep = ctx.text("separator")
    if sep == "":
        raise OpError("Enter the separator to split at.")
    series = ctx.series(i)
    if not _plain_text(series) or series.notna().sum() == 0:
        raise OpError(f'"{ctx.name(i)}" does not hold text. Change its type to text first.')
    literal = len(sep) > 1 and re.escape(sep) != sep
    parts = series.dropna().astype(str).str.split(sep, regex=False).str.len().max()
    if parts < 2:
        raise OpError(f'"{sep}" does not occur in {ctx.name(i)}.')
    taken = _label_set(ctx.df)
    new, k = [], 0
    while len(new) < parts:
        k += 1
        name = f"{ctx.name(i)}_{k}"
        if name not in taken:
            new.append(name)
    regex = ", regex=False" if literal else ""
    code = f"{ctx.s}[{lit(new)}] = {ctx.ref(i)}.str.split({lit(sep)}, expand=True{regex})"
    return Generated(f"Split {short(ctx.name(i))}", code)


@op("reset_index")
def reset_index(ctx: Ctx) -> Generated:
    drop = bool(ctx.get("drop", False))
    if drop:
        return Generated("Reset index", f"{ctx.s} = {ctx.s}.reset_index(drop=True)")
    index = ctx.df.index
    for n in index.names:
        if n is not None and n in ctx.df.columns:
            raise OpError(f'There is already a column called "{n}". Drop the index, or rename that column.')
    return Generated("Index to column", f"{ctx.s} = {ctx.s}.reset_index()")


# --------------------------------------------------------------------------------------------------
# summaries and reshaping

SHOW_AS = ("percent_total", "percent_row", "percent_column", "percent_first")
SHOW_WORDS = {"percent_total": "% of total", "percent_row": "% of row", "percent_column": "% of column", "percent_first": "% of first column"}
_FUNCS = ("sum", "mean", "median", "min", "max", "count", "nunique", "std", "first", "last")
_NUMERIC_ONLY = {"sum", "mean", "median", "std"}


def _check_fn(ctx: Ctx, i: int, fn: str) -> None:
    if fn not in _FUNCS:
        raise OpError(f'"{fn}" is not a summary I know. Use one of {", ".join(_FUNCS)}.')
    kind = kind_of(ctx.series(i).dtype)
    if fn in _NUMERIC_ONLY and kind not in ("int", "float", "bool") and not numeric_object(ctx.series(i)):
        raise OpError(f'Cannot take the {fn} of "{ctx.name(i)}": it does not hold numbers. Use count or nunique.')
    if fn in ("min", "max") and kind == "category" and not ctx.series(i).cat.ordered:
        raise OpError(f'Cannot take the {fn} of "{ctx.name(i)}": it is a category. Change its type first.')


def _to_read(ctx: Ctx, i: int) -> bool:
    """A number column stored as object: it is read with pd.to_numeric first."""
    return ctx.kind(i) == "object" and numeric_object(ctx.series(i)) and isinstance(ctx.df.columns[i], str) and ctx.usable(i)


def _by_name(parts) -> str:
    return "_".join(map(str, parts))


def _safe(text: str, taken: set[str]) -> str:
    name = re.sub(r"\W+", "_", unicodedata.normalize("NFKC", text)).strip("_") or "value"
    if name[0].isdigit():
        name = f"col_{name}"
    base, n = name, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


@op("group")
def group(ctx: Ctx) -> Generated:
    keys = ctx.groupers("keys", required=True)
    aggs = ctx.get("aggs", [])
    if not isinstance(aggs, list):
        raise OpError('"aggs" must be a list.')
    cols = [i for i, _ in keys]
    rename = len(set(cols)) < len(cols)  # a date column grouped twice (year and month): the keys need different names
    holes = any(ctx.series(i).isna().any() for i in cols)
    codes = [ctx.grouper(i, by, rename) for i, by in keys]
    inner = [codes[0] if len(codes) == 1 else "[" + ", ".join(codes) + "]", "as_index=False", *(["dropna=False"] if holes else [])]
    read = [i for i in dict.fromkeys(ctx.check(a.get("col")) for a in aggs) if i not in cols and _to_read(ctx, i)]
    head = wrap(f"{numbers_of(ctx.s, [ctx.df.columns[i] for i in read]) if read else ctx.s}.groupby(", inner, ")")
    taken = {ctx.grouper_name(i, by, rename) for i, by in keys}
    parts, shares = [], []
    for a in aggs:
        i, fn = ctx.check(a.get("col")), a.get("fn")
        _check_fn(ctx, i, fn)
        show = a.get("show_as")
        result = _safe(f"{ctx.name(i)}_{'share' if show else fn}", taken)
        parts.append(f"{result}=({ctx.key(i)}, {lit(fn)})")
        if show is not None:
            if show not in SHOW_AS:
                raise OpError(f'"show_as" must be one of {", ".join(SHOW_AS)}.')
            if show in ("percent_row", "percent_first"):
                raise OpError("Percent of row and of the first column need a pivot table with columns. Use percent of total here.")
            shares.append(result)
    shown = [f"{ctx.name(i)} ({by})" if by else ctx.name(i) for i, by in keys]
    base = "by_" + _by_name(ident(ctx.name(i)) + (f"_{by}" if by else "") for i, by in keys)
    label = "Group by " + ", ".join(short(t) for t in shown[:3]) + (f" and {len(shown) - 3} more" if len(shown) > 3 else "")
    if shares:
        what = ", ".join(short(ctx.name(ctx.check(a.get("col")))) for a in aggs if a.get("show_as"))
        label = f"Share of {what} by " + ", ".join(short(t) for t in shown[:3]) + (f" and {len(shown) - 3} more" if len(shown) > 3 else "") + f" ({SHOW_WORDS['percent_total']})"
    name = ctx.fresh(base)
    expr = wrap(f"{name} = {head}.agg(", parts, ")") if parts else f"{name} = {head}.size()"
    for result in shares:  # each value as its share of the column
        expr += f"\n{name}[{lit(result)}] = {name}[{lit(result)}] / {name}[{lit(result)}].sum()"
    return Generated(label, expr, select=name)


def _fill_blank(ctx: Ctx, code: str, i: int, by: str | None) -> str:
    """Blank column keys are called (blank) instead of nan."""
    if by == "weekday":  # stays in Monday-first order
        return f'{code}.cat.add_categories("(blank)").fillna("(blank)")'
    series = ctx.series(i)
    text = (by in ("month", "quarter")) or (by is None and kind_of(series.dtype) == "str" and not isinstance(series.dtype, pd.CategoricalDtype))
    return f'{code}{"" if text else ".astype(\"string\")"}.fillna("(blank)")'


def _show_as(name: str, show: str, columns: bool, totals: bool, additive: bool = True) -> str:
    """Each cell as a fraction of the grand total, of its row or of its column (the Total row and column are the divisors)."""
    if show in ("percent_row", "percent_first") and not columns:
        raise OpError("Percent of row and of the first column need a column field. Add one, or use percent of total.")
    if show == "percent_first":  # cohorts: every column as a share of the first one
        return f"{name} = {name}.div({name}.iloc[:, 0], axis=0)"
    if totals and not additive and show == "percent_total":  # the Total of a mean is not the sum of the means: the shares are those of the cells, as without Total
        return f"{name} = {name} / {name}.iloc[:-1, :-1].sum().sum()" if columns else f"{name} = {name}.div({name}.iloc[:-1].sum())"
    if totals:
        if columns:
            div = {"percent_total": f"{name} / {name}.iloc[-1, -1]", "percent_row": f"{name}.div({name}.iloc[:, -1], axis=0)", "percent_column": f"{name}.div({name}.iloc[-1])"}
            return f"{name} = {div[show]}"
        return f"{name} = {name}.div({name}.iloc[-1])"
    div = {"percent_total": f"{name} / {name}.sum().sum()", "percent_row": f"{name}.div({name}.sum(axis=1), axis=0)", "percent_column": f"{name}.div({name}.sum())"}
    return f"{name} = {div[show]}"


_NUMBER_START = re.compile(r"\D*?(-?\d+(?:[.,]\d+)?)")


def natural_order(values: list) -> list | None:
    """Text such as "1-30", "31-60", "60+" (or "Q1", "Q2", ..., "Q10") in the order of the number each starts with; None when they have no
    numbers, or when this is the order they already have."""
    texts = [str(v) for v in values]
    found = [_NUMBER_START.match(t) for t in texts]
    if len(texts) < 2 or not all(found):
        return None
    ordered = sorted(texts, key=lambda t: (float(_NUMBER_START.match(t)[1].replace(",", ".")), t))
    return None if ordered == sorted(texts) else ordered


def _column_order(ctx: Ctx, columns: list, one: bool, show) -> list | None:
    """The order of the columns of a pivot that differs from the alphabetical one: `order` (values first, the rest after them), or the
    natural order of buckets. None when pivot_table's own order is right. A category column keeps its categories' order."""
    if len(columns) != 1 or not one:
        return None
    i, by = columns[0]
    given = ctx.get("order")
    if given is not None and not isinstance(given, (list, tuple)):
        raise OpError('"order" must be a list of the values of the column field.')
    series = ctx.series(i)
    if by is not None or (given is None and (kind_of(series.dtype) == "category" or not _plain_text(series))):
        return None
    present = list(series.dropna().unique())
    shown = {str(v): v for v in present}
    if given is not None:
        wanted = [str(v) for v in given]
        missing = [v for v in wanted if v not in shown and v != "(blank)"]
        if missing:
            raise OpError(f'"{missing[0]}" is not a value of {ctx.name(i)}. The values are: {", ".join(sorted(shown)[:8])}{" ..." if len(shown) > 8 else ""}.')
        rest = [v for v in sorted(shown, key=lambda t: (shown[t] if isinstance(shown[t], (int, float)) else 0, t)) if v not in wanted]
        ordered = list(dict.fromkeys(wanted + rest))
    else:
        ordered = natural_order(present)
        if ordered is None:
            return None
    real = [shown[v] if v in shown else v for v in ordered if v != "(blank)"]
    if series.isna().any():
        return [str(v) for v in real] + ["(blank)"]
    return [v.item() if hasattr(v, "item") else v for v in real]


@op("pivot")
def pivot(ctx: Ctx) -> Generated:
    rows, columns = ctx.groupers("rows", required=True), ctx.groupers("columns")
    raw = ctx.get("values")
    if raw is None:
        raw = [{"col": ctx.need("value"), "fn": ctx.get("fn", "sum")}]
    if not isinstance(raw, list) or not raw:
        raise OpError("Choose the column to summarise.")
    values = [(ctx.check(v.get("col")), v.get("fn") or "sum") for v in raw]
    for i, fn in values:
        _check_fn(ctx, i, fn)
    show = {v.get("show_as") or ctx.get("show_as") for v in raw if isinstance(v, dict)} - {None}
    if show and (len(show) > 1 or show - set(SHOW_AS) or len(values) > 1):
        raise OpError(f'Show as works with one value at a time, and must be one of {", ".join(SHOW_AS)}.')
    show = show.pop() if show else None
    if show == "percent_first" and (len(ctx.df) == 0 or not columns):
        raise OpError("Percent of the first column needs rows of data and a column field to spread over.")
    value_cols = [i for i, _ in values]
    keys = rows + columns
    if len(set(keys)) < len(keys) or set(value_cols) & {i for i, _ in keys}:
        raise OpError("Use different columns for rows, columns and values.")
    key_cols = [i for i, _ in keys]
    rename = len(set(key_cols)) < len(key_cols)
    holes = any(ctx.series(i).isna().any() for i, _ in rows)
    fns = {fn for _, fn in values}
    additive = fns <= {"sum", "count"}  # a share of the total is a share of the sum of the cells for the others
    one = len(values) == 1

    derived = {}  # key name -> code, for keys that are made from a column

    def expr_of(i, by, blank):
        code = ctx.grouper(i, by, rename) if by else ctx.ref(i)
        return _fill_blank(ctx, code, i, by) if blank else code

    def make(i, by, blank):
        code = expr_of(i, by, blank)
        if not (by or blank):
            return ctx.key(i)
        if ctx.get("totals"):  # margins need real column names, so the keys go into a copy of the sheet first
            derived[ctx.grouper_name(i, by, rename)] = code
            return lit(ctx.grouper_name(i, by, rename))
        return code

    def arg(group, blank=False):
        codes = [make(i, by, blank and bool(ctx.series(i).isna().any())) for i, by in group]
        return codes[0] if len(codes) == 1 else "[" + ", ".join(codes) + "]"

    args = [f"index={arg(rows)}"]
    if columns:
        args.append(f"columns={arg(columns, blank=True)}")
    uniq_val_cols = list(dict.fromkeys(value_cols))
    args.append(f"values={ctx.key_arg(uniq_val_cols)}")
    if one:
        args.append(f"aggfunc={lit(values[0][1])}")
    elif len(fns) == 1:
        args.append(f"aggfunc={lit(next(iter(fns)))}")
    else:
        by_col: dict = {}
        for i, fn in values:
            by_col.setdefault(i, []).append(fn)
        agg_parts = [f"{ctx.key(i)}: {lit(fs[0] if len(fs) == 1 else fs)}" for i, fs in by_col.items()]
        args.append("aggfunc={" + ", ".join(agg_parts) + "}")
    if fns <= {"count", "nunique"} and fns:
        args.append("fill_value=0")
    if ctx.get("totals"):
        if fns & {"first", "last"}:
            raise OpError("Totals cannot be added to a first or last value. Use another summary, or turn the totals off.")
        args.append('margins=True, margins_name="Total"')
    args.append("dropna=False")  # a group whose values are all blank is still a row and a column (its mean is blank), as a blank key is
    parts = [ident(ctx.name(i)) + (f"_{by}" if by else "") for i, by in rows]
    by_part = "_by_" + "_".join(ident(ctx.name(i)) + (f"_{by}" if by else "") for i, by in columns) if columns else "_summary"
    name = ctx.fresh("_".join(parts) + by_part)
    source = ctx.s
    for i in dict.fromkeys(value_cols):
        if _to_read(ctx, i):
            derived[ctx.df.columns[i]] = f"pd.to_numeric({ctx.s}[{lit(ctx.df.columns[i])}])"
    if derived:
        plain = all(k.isidentifier() and not keyword.iskeyword(k) for k in derived)
        made = [f"{k}={v}" if plain else f"{lit(k)}: {v}" for k, v in derived.items()]
        source = wrap(f"{ctx.s}.assign(", made, ")") if plain else wrap(f"{ctx.s}.assign(**{{", made, "})")
    lines = [wrap(f"{name} = {source}.pivot_table(", args, ")")]
    totals = bool(ctx.get("totals"))

    def present(group, blank=False):
        return "pd.MultiIndex.from_arrays([" + ", ".join(expr_of(i, by, blank and bool(ctx.series(i).isna().any())) for i, by in group) + "])"

    # dropna=False makes every combination of the row keys (and of the column keys) a row (a column), also those the data never has
    if len(rows) > 1:
        lines.append(f"{name} = {name}[{name}.index.isin({present(rows)})" + (f' | ({name}.index.get_level_values(0) == "Total")' if totals else "") + "]")
    if len(columns) > 1:
        k = len(columns)
        keys_ = f"{name}.columns.droplevel(list(range({name}.columns.nlevels - {k})))"
        lines.append(f"{name} = {name}.loc[:, {keys_}.isin({present(columns, True)})" + (f' | ({name}.columns.get_level_values(-{k}) == "Total")' if totals else "") + "]")
    if show and show != "percent_first":
        lines.append(_show_as(name, show, bool(columns), totals, additive))
    wide_columns = bool(columns) and (len(columns) > 1 or not one)
    reorder = _column_order(ctx, columns, one, show) if columns else None
    if reorder:
        lines.append(f"{name} = {name}[{lit(reorder + (['Total'] if ctx.get('totals') else []))}]")
    if wide_columns:  # several levels: join them into one text label
        lines.append(f'{name}.columns = [" ".join(map(str, c)) for c in {name}.columns]')
    elif columns:
        i, by = columns[0]
        filled = bool(ctx.series(i).isna().any())
        if not ((filled and by != "weekday") or by in ("month", "quarter") or (by is None and _plain_text(ctx.series(i)))):
            lines.append(f"{name}.columns = {name}.columns.astype(str)")
    if len(columns) == 1 and not wide_columns and ctx.series(columns[0][0]).isna().any():  # (blank) goes last, before Total
        tail = ["(blank)"] + (["Total"] if ctx.get("totals") else [])
        lines.append(f"{name} = {name}[[c for c in {name}.columns if c not in {lit(tail)}] + {lit(tail)}]")
    if show == "percent_first":  # after the (blank) column has gone last
        lines.append(_show_as(name, show, bool(columns), totals, additive))
    lines.append(f"{name} = {name}.rename_axis(columns=None).reset_index()")
    if len(columns) == 1 and columns[0][1] is None:
        clash = {str(ctx.label(i)) for i, _ in rows} & {str(v) for v in ctx.series(columns[0][0]).dropna().unique()}
        if clash:
            raise OpError(f'A value of "{ctx.name(columns[0][0])}" is also the name of a row column ("{sorted(clash)[0]}"). Rename one first.')

    def shown(group):
        return ", ".join(short(ctx.name(i)) + (f" by {by}" if by else "") for i, by in group)

    summary = ", ".join(short(ctx.name(i)) for i in value_cols)
    label = f"Pivot {summary} by {shown(rows)}" + (f" and {shown(columns)}" if columns else "")
    if show:  # a share is not the sum: the title and the value column say so
        label = f"Share of {summary} by {shown(rows)}" + (f" and {shown(columns)}" if columns else "") + f" ({SHOW_WORDS[show]})"
        if not columns:
            taken = {str(ctx.label(i)) for i, _ in rows}
            share = _safe(f"{ctx.name(value_cols[0])}_share", taken)
            lines.append(f"{name} = {name}.rename(columns={{{lit(str(ctx.label(value_cols[0])))}: {lit(share)}}})")
    return Generated(label, "\n".join(lines), select=name)


@op("unpivot")
def unpivot(ctx: Ctx) -> Generated:
    ids, values = ctx.poss("ids"), ctx.poss("values")
    if set(ids) & set(values):
        raise OpError("A column cannot be both an id and a value.")
    if not ids and not values:
        raise OpError("Choose the columns to unpivot.")
    var, val = ctx.get("var_name"), ctx.get("value_name")
    taken = {str(ctx.label(i)) for i in ids}
    for n in (var or "variable", val or "value"):
        if n in taken:
            raise OpError(f'"{n}" is also an id column. Choose another name for the new column.')
    if (var or "variable") == (val or "value"):
        raise OpError("The two new columns need different names.")
    args = []
    if ids:
        args.append("id_vars=" + ctx.keys(ids))
    if values:
        args.append("value_vars=" + ctx.keys(values))
    if var:
        args.append(f"var_name={lit(var)}")
    if val:
        args.append(f"value_name={lit(val)}")
    return ctx.new(wrap(f"{ctx.s}.melt(", args, ")"), "Unpivot " + (names(ctx, values) if values else "other columns"), f"{ctx.s}_long")


@op("transpose")
def transpose(ctx: Ctx) -> Generated:
    return ctx.new(f"{ctx.s}.T", "Rotate rows and columns", f"{ctx.s}_rotated")


def _check_validate(ctx: Ctx, rctx: Ctx, lcols: list[int], rcols: list[int], validate: str, blanks_apart: bool = False) -> None:
    """Say in plain words which side repeats its keys, before pandas would stop with an error. `blanks_apart`: rows with a blank key
    do not take part in the match, so they do not count as repeats."""
    for side, sheet_ctx, cols, needed in (("left", ctx, lcols, validate in ("one_to_one", "one_to_many")), ("right", rctx, rcols, validate in ("one_to_one", "many_to_one"))):
        if not needed:
            continue
        keys = sheet_ctx.df.iloc[:, cols]  # blank keys match each other in a merge, so they count as repeats
        if blanks_apart:
            keys = keys[~keys.isna().any(axis=1)]
        if keys.duplicated().any():
            where = sheet_ctx.s
            example = keys[keys.duplicated(keep=False)].iloc[0].tolist()
            shown = "blank" if all(pd.isna(v) for v in example) else (example[0] if len(example) == 1 else example)
            raise OpError(
                f"Rows in {where} share the same key (for example {shown}), "
                f"so this is not a {validate.replace('_', ' ')} match. Remove the repeats, or choose another match type."
            )


@op("join")
def join(ctx: Ctx) -> Generated:
    other = ctx.text("other")
    if other not in ctx.frames:
        raise OpError(f'There is no sheet called "{other}".')
    right = ctx.frames[other]
    left_on, right_on = ctx.get("left_on", []), ctx.get("right_on", [])
    if not left_on or len(left_on) != len(right_on):
        raise OpError("Choose the same number of columns to match in both sheets.")
    how = ctx.choice("how", ("left", "inner", "right", "outer"), "inner")
    rctx = Ctx(other, {}, ctx.frames)
    lcols, rcols = [ctx.check(i) for i in left_on], [rctx.check(i) for i in right_on]
    groups = {"number": "a number", "date": "a date", "text": "text"}
    for l, r in zip(lcols, rcols):
        lk, rk = value_kind(ctx.series(l)), value_kind(rctx.series(r))
        if lk != rk and {lk, rk} <= set(groups):
            raise OpError(
                f'"{ctx.name(l)}" in {ctx.s} is {groups[lk]}, but "{rctx.name(r)}" in {other} is {groups[rk]}. '
                "Change one of them so they match."
            )
    lkeys, rkeys = [ctx.key(i) for i in lcols], [rctx.key(i) for i in rcols]
    one = len(lkeys) == 1

    def arg(keys):
        return keys[0] if one else "[" + ", ".join(keys) + "]"

    if lkeys == rkeys:
        args = [f"on={arg(lkeys)}"]
    else:
        args = [f"left_on={arg(lkeys)}", f"right_on={arg(rkeys)}"]
    if how != "inner":
        args.append(f'how="{how}"')
    # pandas matches a blank key with a blank key. A lookup does not, and neither does Excel: say so in the code when both sheets have blanks
    lblank = ctx.df.iloc[:, lcols].isna().any(axis=1)
    rblank = rctx.df.iloc[:, rcols].isna().any(axis=1)
    nl, nr = int(lblank.sum()), int(rblank.sum())
    apart = bool(nl and nr)
    validate = ctx.get("validate")
    if validate:
        names_ = {"one_to_one": "one_to_one", "one_to_many": "one_to_many", "many_to_one": "many_to_one", "many_to_many": "many_to_many"}
        if validate not in names_:
            raise OpError(f'"validate" must be one of {", ".join(names_)}.')
        _check_validate(ctx, rctx, lcols, rcols, validate, apart)
        args.append(f'validate="{validate}"')
    indicator = ctx.get("indicator")
    if indicator:
        args.append("indicator=True" if indicator is True else f"indicator={lit(str(indicator))}")
    if not apart:
        expr = wrap(f"{ctx.s}.merge({other}, ", args, ")")
        return ctx.new(expr, f"Join {ctx.s} with {other}", f"{ctx.s}_{other}")
    rows = lambda n: f"{n} row" + ("" if n == 1 else "s")  # noqa: E731
    notice = (f"{rows(nl)} of {ctx.s} and {rows(nr)} of {other} have a blank key. A blank key matches nothing here "
              "(pandas would match blank keys with each other), "
              + ("so those rows stay in the result without a partner." if how != "inner" else "so those rows are not in the result."))
    lcodes, rcodes = "[" + ", ".join(lkeys) + "]", "[" + ", ".join(rkeys) + "]"
    ls, rs = f"{ctx.s}.dropna(subset={lcodes})", f"{other}.dropna(subset={rcodes})"
    def merge(left, right, parts):
        one_line = f"{left}.merge({right}, {', '.join(parts)})"
        return one_line if len(one_line) <= LINE else f"{left}.merge(\n    {right},\n" + "".join(f"    {p},\n" for p in parts) + ")"

    def blank_rows(name, keys, codes):
        return f"{name}[{name}[{keys[0]}].isna()]" if one else f"{name}[{name}[{codes}].isna().any(axis=1)]"

    if how == "inner":  # a row with a blank key cannot be in the result
        expr = merge(ls, rs, args)
    elif how == "left" and not validate:  # the blank keys of the left sheet find nothing in a right sheet that has none
        expr = merge(ctx.s, rs, args)
    elif how == "right" and not validate:
        expr = merge(ls, other, args)
    else:  # the rows with a blank key stay, each without a partner, and are put under the rows that were matched (pandas would count them as repeated keys)
        rest = [a for a in args if not a.startswith(("how=", "validate="))]
        pieces = [merge(ls, rs, args)]
        if how in ("left", "outer"):
            pieces.append(merge(blank_rows(ctx.s, lkeys, lcodes), f"{other}.iloc[:0]", [*rest, 'how="left"']))
        if how in ("right", "outer"):
            pieces.append(merge(f"{ctx.s}.iloc[:0]", blank_rows(other, rkeys, rcodes), [*rest, 'how="right"']))
        expr = "pd.concat(\n    [\n" + "".join("        " + p.replace("\n", "\n        ") + ",\n" for p in pieces) + "    ],\n    ignore_index=True,\n)"
    g = ctx.new(expr, f"Join {ctx.s} with {other}", f"{ctx.s}_{other}")
    return dataclasses.replace(g, notice=notice)


@op("lookup")
def lookup(ctx: Ctx) -> Generated:
    """Add columns of another sheet, found by a key. The number of rows never changes: a key that repeats in the other
    sheet gives its first match, and a key that is not there gives a blank."""
    other = ctx.text("other")
    if other not in ctx.frames:
        raise OpError(f'There is no sheet called "{other}".')
    rctx = Ctx(other, {}, ctx.frames)
    if other == ctx.s:
        raise OpError("Choose another sheet to look the values up in.")
    key, other_key = ctx.pos("key"), rctx.check(ctx.need("other_key"))
    cols = list(dict.fromkeys(rctx.check(v) for v in ctx.get("cols", [])))
    if not cols:
        raise OpError("Choose the columns to bring over.")
    if other_key in cols:
        cols.remove(other_key)
        if not cols:
            raise OpError("The key column is already in this sheet. Choose other columns to bring over.")
    groups = {"number": "a number", "date": "a date", "text": "text"}
    lk, rk = value_kind(ctx.series(key)), value_kind(rctx.series(other_key))
    if lk != rk and {lk, rk} <= set(groups):
        raise OpError(
            f'"{ctx.name(key)}" in {ctx.s} is {groups[lk]}, but "{rctx.name(other_key)}" in {other} is {groups[rk]}. '
            "Change one of them so they match."
        )
    rkey = rctx.key(other_key)
    match = ctx.choice("match", ("exact", "next_smaller", "next_larger"), "exact")
    if match != "exact" and "bool" in (lk, rk):
        raise OpError("A closest match needs numbers, dates or text to put in order, not true/false.")
    taken = _label_set(ctx.df)
    new_names = []
    for i in cols:
        name = str(rctx.label(i))
        if name in taken:
            name = f"{name} ({other})"
        base, n = name, 2
        while name in taken:
            name, n = f"{base} {n}", n + 1
        taken.add(name)
        new_names.append(name)
    table = rctx.df.iloc[:, [other_key]].dropna()
    repeats = bool(table.iloc[:, 0].duplicated().any())
    source = other
    if rctx.df.iloc[:, other_key].isna().any():  # a blank key never matches a blank key
        source = f"{source}.dropna(subset=[{rkey}])"
    if repeats:
        source = f"{source}.drop_duplicates({rkey})"
    found = f"{source}.set_index({rkey})[{rctx.keys(cols) if len(cols) > 1 else '[' + rctx.key(cols[0]) + ']'}]"
    target = lit(new_names)
    renamed = [str(rctx.label(i)) for i in cols] != new_names
    rename = f".set_axis({lit(new_names)}, axis=1)" if renamed else ""
    lines = []
    if repeats:
        lines.append(f"# {other} repeats some {rctx.name(other_key)} values: the first match is used")
    if match == "exact":
        lines.append(f"{ctx.s}[{target}] = {found}.reindex({ctx.ref(key)}){rename}.set_axis({ctx.s}.index)")
    else:  # the closest key at or below (ffill) or at or above (bfill): the other sheet need not be sorted
        method = "ffill" if match == "next_smaller" else "bfill"
        orig_ref = ctx.ref(key)
        ref, tail = orig_ref, ""
        if ctx.series(key).isna().any():
            tail = f".where({orig_ref}.notna(), axis=0)"
            if lk == "text":  # a blank text cannot be put in order with the others
                ref += '.fillna("")'
            elif is_nullable(ctx.series(key).dtype) and lk == "number":
                ref += ".fillna(0)"
        lines.append(f'{ctx.s}[{target}] = {found}.sort_index().reindex({ref}, method="{method}"){rename}.set_axis({ctx.s}.index){tail}')
    label = f"Look up {', '.join(short(n) for n in new_names[:3])}{' and more' if len(new_names) > 3 else ''} from {other}"
    if match != "exact":
        label += " (next smaller value)" if match == "next_smaller" else " (next larger value)"
    if repeats:
        label += " (first match)"
    return Generated(label, "\n".join(lines))


@op("stack")
def stack(ctx: Ctx) -> Generated:
    """Put the rows of several sheets under each other. Columns with the same name line up; the others stay blank."""
    others = ctx.get("others", [])
    if not isinstance(others, list) or not others:
        raise OpError("Choose the sheets to put under this one.")
    sheets = [ctx.s]
    for name in others:
        if name not in ctx.frames:
            raise OpError(f'There is no sheet called "{name}".')
        if name not in sheets:
            sheets.append(name)
    if len(sheets) < 2:
        raise OpError("Choose at least one other sheet.")
    for name in sheets:
        if ctx.frames[name].columns.duplicated().any():
            raise OpError(f'Two columns in {name} have the same name. Rename one of them first.')
    source = ctx.get("source_column")
    if source:
        source = str(source)
        if any(_has_label(ctx.frames[n], source) for n in sheets):
            raise OpError(f'A sheet already has a column called "{source}". Choose another name.')
        parts = [f"{n}.assign({source_arg(source, n)})" for n in sheets]
    else:
        parts = list(sheets)
    expr = wrap("pd.concat(", [f"[{', '.join(parts)}]", "ignore_index=True"], ")")
    if len(expr) > LINE:
        expr = "pd.concat(\n    [\n" + "".join(f"        {p},\n" for p in parts) + "    ],\n    ignore_index=True,\n)"
    return ctx.new(expr, f"Stack {', '.join(sheets[:3])}{' and more' if len(sheets) > 3 else ''}", "stacked")


def source_arg(column: str, sheet: str) -> str:
    return f"{column}={lit(sheet)}" if column.isidentifier() and not keyword.iskeyword(column) else f"**{{{lit(column)}: {lit(sheet)}}}"


_RUN = {
    "sum": ("running total", "cumsum", "sum"),
    "mean": ("running average", None, "mean"),
    "max": ("running max", "cummax", "max"),
    "std": ("running std", None, "std"),
    "rank": ("rank", None, None),
    "change": ("change", "diff", None),
    "percent_change": ("% change", "pct_change", None),
    "previous": ("previous value", "shift", None),
}


@op("running")
def running(ctx: Ctx) -> Generated:
    """A new column that runs down the rows: running total, moving average, running max, rank, change or % change.
    `by` restarts it in every group, `order` says which column the running goes along (the rows stay where they are),
    `window` makes it a moving window (and the step for change and for previous: the value that many rows before, in the same group)."""
    i = ctx.pos("col")
    how = ctx.choice("how", tuple(_RUN), None)
    by = ctx.poss("by")
    window = ctx.get("window")
    if window is not None:
        window = ctx.num("window", minimum=1)
    min_rows = ctx.get("min_rows")
    if min_rows is not None:
        min_rows = ctx.num("min_rows", minimum=1)
        if how not in ("sum", "mean", "max", "std"):
            raise OpError('"min_rows" is for moving windows and running averages, totals, maxima and standard deviations.')
        if window is None and how in ("sum", "max"):
            raise OpError('"min_rows" needs a window (how many rows to look back).')
        if window is not None and min_rows > window:
            raise OpError(f"A window of {window} rows cannot ask for {min_rows} rows before it gives a value.")
    unit = ctx.choice("unit", ("days", "hours", "minutes"), "days")
    if i in by:
        raise OpError("Use different columns for the values and for the groups.")
    kind = kind_of(ctx.series(i).dtype)
    read = _to_read(ctx, i)
    if kind == "date":
        if how not in ("change", "previous"):
            raise OpError(f'"{ctx.name(i)}" holds dates. Use Change (the time since the row before, in days, hours or minutes) or Previous value.')
    elif how != "previous" and ((kind not in ("int", "float", "bool") and not read) or (kind == "bool" and how != "sum")):
        raise OpError(f'"{ctx.name(i)}" does not hold numbers, so it cannot be run through. Change its type to number first.')
    order = ctx.get("order")
    if order is not None:
        order = ctx.check(order)
        if not ctx.df.index.is_unique:
            raise OpError("Running along another column needs rows with unique labels. Reset the index first.")
    word, method, _ = _RUN[how]
    base = f"{ctx.name(i)} {word}"
    dates = kind == "date" and how == "change"
    if dates:
        base = f"{ctx.name(i)} {unit} since {f'{window} rows before' if window and window != 1 else 'previous'}"
        word = f"{unit} since the row before" if not window or window == 1 else f"{unit} since {window} rows before"
    elif window and how in ("sum", "mean", "max", "std"):
        base = f"{ctx.name(i)} {window}-row {'total' if how == 'sum' else 'average' if how == 'mean' else 'max' if how == 'max' else 'std'}"
    elif window and how in ("change", "percent_change"):
        base = f"{ctx.name(i)} {word} over {window} rows"
    elif how == "previous":
        base = f"{ctx.name(i)} {window} rows before" if window and window != 1 else f"{ctx.name(i)} previous"
    name = _fresh_column(ctx, str(ctx.get("name") or base))
    src = numbers_of(ctx.s, [ctx.df.columns[i]]) if read else ctx.s
    src = src if order is None else f"{src}.sort_values({ctx.key(order)}, kind=\"stable\")"
    holes = any(ctx.series(b).isna().any() for b in by)
    blanks = bool(ctx.series(i).isna().any())
    notice = None
    group = f"{src}.groupby({ctx.key_arg(by)}, dropna=False, sort=False).ngroup()" if holes and any(is_nullable(ctx.series(b).dtype) for b in by) else None  # pandas cannot transform groups named <NA>
    value = f"{src}[{ctx.key(i)}]" if not by else f"{src}.groupby({group or ctx.key_arg(by) + (', dropna=False' if holes else '')})[{ctx.key(i)}]"
    if how == "rank":
        expr = f'{value}.rank(ascending=False, method="min")'
    elif how in ("mean", "std") or (window and how in ("sum", "max")):
        agg = {"mean": "mean", "std": "std", "sum": "sum", "max": "max"}[how]
        mp = f", min_periods={min_rows}" if min_rows else ""
        roll = f"rolling({window}{mp})" if window else f"expanding({f'min_periods={min_rows}' if min_rows else ''})"
        expr = f"{value}.transform(lambda v: v.{roll}.{agg}())" if by else f"{value}.{roll}.{agg}()"
    elif dates:
        arg = str(window) if window and window != 1 else ""
        expr = f"{value}.diff({arg}) / pd.Timedelta({unit}=1)"
    elif how in ("change", "percent_change", "previous"):
        arg = str(window) if window else ""
        expr = f"{value}.{method}({arg})"
    elif how == "sum" and blanks:  # a blank adds nothing: like a balance in Excel, the total carries on
        zero = "False" if kind == "bool" else "0"
        expr = f"{value}.transform(lambda v: v.fillna({zero}).cumsum())" if by else f"{value}.fillna({zero}).cumsum()"
        notice = "Blank cells count as 0, so the total carries on through them instead of leaving a blank."
    else:
        expr = f"{value}.{method}()"
    if window and min_rows is None and how in ("sum", "mean", "max", "std"):
        notice = f"The first {window - 1} rows{' of each group' if by else ''} stay blank, because the window of {window} rows is not full yet."
    label = f"{word.capitalize()} of {short(ctx.name(i))}" + (f" by {names(ctx, by)}" if by else "")
    return Generated(label, f"{ctx.s}[{lit(name)}] = {expr}", notice=notice)


def _fresh_column(ctx: Ctx, base: str) -> str:
    taken = _label_set(ctx.df)
    name, n = base, 2
    while name in taken:
        name, n = f"{base} {n}", n + 1
    return name


@op("flag_outliers")
def flag_outliers(ctx: Ctx) -> Generated:
    """A true/false column that marks unusually large or small numbers. Missing values are never flagged.
    iqr: further than 1.5 times the middle half of the values beyond it. zscore: more than 3 standard deviations from the mean."""
    i = ctx.pos("col")
    method = ctx.choice("method", ("iqr", "zscore"), "iqr")
    read = _to_read(ctx, i)
    if kind_of(ctx.series(i).dtype) not in ("int", "float") and not read:
        raise OpError(f'"{ctx.name(i)}" does not hold numbers, so it has no unusual values. Change its type to number first.')
    vals, q1, q3, spread, z = (ctx.tmp(n) for n in ("values", "q1", "q3", "spread", "z"))
    ref = vals if read else ctx.ref(i)
    name = _fresh_column(ctx, str(ctx.get("name") or f"{ctx.name(i)} outlier"))
    lines = [f"{vals} = pd.to_numeric({ctx.ref(i)})"] if read else []
    if method == "iqr":
        lines += [
            f"{q1}, {q3} = {ref}.quantile([0.25, 0.75])",
            f"{spread} = 1.5 * ({q3} - {q1})",
            f"{ctx.s}[{lit(name)}] = ({ref} < {q1} - {spread}) | ({ref} > {q3} + {spread})",
            "del " + ", ".join([*([vals] if read else []), q1, q3, spread]),
        ]
    else:
        lines += [
            f"{z} = ({ref} - {ref}.mean()) / {ref}.std()",
            f"{ctx.s}[{lit(name)}] = {z}.abs() > 3",
            "del " + ", ".join([*([vals] if read else []), z]),
        ]
    return Generated(f"Flag unusual values in {short(ctx.name(i))}", "\n".join(lines))


@op("reduce_memory")
def reduce_memory(ctx: Ctx) -> Generated:
    """Smaller whole-number types where every value fits, and categories for text with few different values.
    Nothing is lost. Decimal numbers stay as they are: float32 would round them."""
    df = ctx.df
    steps = []
    for i in range(df.shape[1]):
        kind = ctx.kind(i)
        if kind not in ("int", "str", "object") or not ctx.usable(i):  # floats, dates and flags are left as they are
            continue
        series = ctx.series(i)
        if kind == "int":
            small = pd.to_numeric(series, downcast="integer")
            if small.dtype.itemsize < series.dtype.itemsize:
                steps.append((i, f'pd.to_numeric({{}}, downcast="integer")'))
        elif kind in ("str", "object") and len(series):
            if kind == "object" and pd.api.types.infer_dtype(series, skipna=True) != "string":
                continue
            if series.nunique() * 2 <= series.notna().sum():
                steps.append((i, '{}.astype("category")'))
    if not steps:
        raise OpError("Nothing to shrink: the numbers already use small types and the text columns have many different values.")
    lines = []
    groups: dict[str, list[int]] = {}
    for i, tpl in steps:
        groups.setdefault(tpl, []).append(i)
    for tpl, cols in groups.items():
        if len(cols) >= 3:
            var = ctx.tmp("col")
            lines.append(f"for {var} in {ctx.keys(cols)}:\n    {ctx.s}[{var}] = {tpl.format(f'{ctx.s}[{var}]')}")
        else:
            lines += [ctx.set_column(i, tpl.format(ctx.ref(i))) for i in cols]
    before = df.memory_usage(deep=True).sum()
    return Generated(f"Reduce memory ({len(steps)} columns, was {before / 1e6:,.1f} MB)", "\n".join(lines))


def _blank_cell(v) -> bool:
    return bool(pd.isna(v)) or (isinstance(v, str) and not v.strip())


@op("use_row_as_header")
def use_row_as_header(ctx: Ctx) -> Generated:
    """A row becomes the column names; it and the rows above it go away and the rows are numbered again.
    Columns where everything reads as numbers or ISO dates get that type (text with leading zeros stays text)."""
    row = ctx.num("row", minimum=0)
    df = ctx.df
    if row >= len(df):
        raise OpError("There is no such row.")
    if isinstance(df.columns, pd.MultiIndex):
        raise OpError("The columns have two levels. Flatten them first.")
    below_rows = df.iloc[row + 1 :]
    keep = len(df.columns)  # trailing columns with no header and nothing under it are not data
    while keep > 1 and _blank_cell(df.iloc[row, keep - 1]) and below_rows.iloc[:, keep - 1].astype(object).map(_blank_cell).astype(bool).all():  # (dates and categories have no .all())
        keep -= 1
    taken: set[str] = set()
    new = []
    for j, v in enumerate(df.iloc[row, :keep]):
        if isinstance(v, float) and np.isfinite(v) and v.is_integer():
            v = int(v)
        text = "" if pd.isna(v) else (v.strftime("%Y-%m-%d") if isinstance(v, pd.Timestamp) and v == v.normalize() else str(v).strip())
        was = df.columns[j]  # a blank cell keeps a real name the column had; "A", "Unnamed: 2" and numbers are not names
        real = isinstance(was, str) and was != _letters(j + 1)[-1] and not was.startswith(("Unnamed: ", "Column "))
        name = text or (was if real else f"Column {j + 1}")
        base, n = name, 2
        while name in taken:
            name, n = f"{base} {n}", n + 1
        taken.add(name)
        new.append(name)
    rest = below_rows.iloc[:, :keep].reset_index(drop=True)
    rest.columns = new
    label = None if ctx.default_index else _row_labels(ctx, row, 1)
    cut = f", :{keep}" if keep < len(df.columns) else ""
    below = f"{ctx.s}.loc[{label}:].iloc[1:{cut}]" if label else f"{ctx.s}.iloc[{row + 1}:{cut}]"
    lines = [f"{ctx.s} = {below}.reset_index(drop=True)", f"{ctx.s}.columns = {lit(new)}"]
    numbers, dates, flags = [], [], []
    kinds = [kind_of(t) for t in rest.dtypes.tolist()]
    for j, name in enumerate(new):
        if kinds[j] not in ("str", "object"):
            continue
        col = rest[name]
        got = col.dropna()
        if got.empty:
            continue
        if got.map(lambda v: isinstance(v, str) and bool(_ISO.fullmatch(v.strip()))).all() and bool(pd.to_datetime(got.astype(str).str.strip(), format="ISO8601", errors="coerce").notna().all()):
            dates.append(name)
        elif got.map(_plain_number).all():
            numbers.append(name)
        elif got.map(lambda v: isinstance(v, str) and v.strip().lower() in ("true", "false")).all():
            flags.append(name)
    if len(new) != len(set(new)):  # cannot happen: the names were made unique above
        raise OpError("The names are not unique.")
    if numbers:
        keys = lit(numbers)
        lines.append(f"{ctx.s}[{keys}] = {ctx.s}[{keys}].apply(pd.to_numeric)" if len(numbers) > 1 else f"{ctx.s}[{lit(numbers[0])}] = pd.to_numeric({ctx.s}[{lit(numbers[0])}])")
    for name in flags:
        k = lit(name)
        holes = rest[name].isna().any()
        raw_f = rest[name].dropna().astype(str)
        strip = ".str.strip()" if (raw_f != raw_f.str.strip()).any() else ""
        lines.append(f'{ctx.s}[{k}] = {ctx.s}[{k}]{strip}.str.lower().map({{"true": True, "false": False}})' + ('.astype("boolean")' if holes else ""))
    for name in dates:
        iso = rest[name].dropna().astype(str).str.strip()
        mixed = iso.str.replace(r"\d", "9", regex=True).nunique() > 1
        lines.append(f'{ctx.s}[{lit(name)}] = pd.to_datetime({ctx.s}[{lit(name)}]{", format=" + chr(34) + "ISO8601" + chr(34) if mixed else ""})')
    return Generated("Use a row as the header", "\n".join(lines))


_PLAIN_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _plain_number(v) -> bool:
    """A number, or text that is only a number: not '007' (leading zeros), not '1,234'."""
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float, np.integer, np.floating)):
        return True
    if not isinstance(v, str):
        return False
    t = v.strip()
    return bool(_PLAIN_NUMBER.fullmatch(t)) and not re.match(r"[+-]?0\d", t)


@op("by_example")
def by_example(ctx: Ctx) -> Generated:
    """Fill a column from examples (Flash Fill). `examples`: [{row, text}], and the cells already typed in the column count too.
    `choice` picks one of the rules found (0 is the best)."""
    from . import examples

    i = ctx.pos("col")
    given = ctx.get("examples", [])
    if not isinstance(given, list):
        raise OpError('"examples" must be a list.')
    def spelled(v) -> str:  # a whole number in a column that is float only because of blanks is 1001, not 1001.0
        return str(int(v)) if isinstance(v, (float, np.floating)) and np.isfinite(v) and v.is_integer() and abs(v) < 2**53 else str(v)

    typed = {r: spelled(v) for r, v in enumerate(ctx.series(i)) if not pd.isna(v) and str(v) != ""}
    rows = {e.get("row"): e for e in given if isinstance(e, dict)}
    shown = [*given, *({"row": r, "text": t} for r, t in typed.items() if r not in rows)][:12]
    found = examples.infer(ctx.df, i, shown, ctx.s)
    choice = ctx.num("choice", minimum=0) if ctx.get("choice") is not None else 0
    if choice >= len(found):
        raise OpError("There is no such rule.")
    pick = found[choice]
    label = f"Fill {short(ctx.name(i))} by example: {pick.label}"
    if pick.differs:
        label += " (other rows may differ: add another example)"
    expr = pick.expr
    texts = [str(e.get("text")) for e in shown]
    if kind_of(ctx.series(i).dtype) in ("int", "float") and all(re.fullmatch(r"0|[1-9]\d{0,14}", t) for t in texts):
        expr = f'pd.to_numeric({expr}, errors="coerce").astype("Int64")'  # typed whole numbers stay whole numbers
    return Generated(label, ctx.set_column(i, expr))


@op("describe")
def describe(ctx: Ctx) -> Generated:
    if ctx.df.shape[1] == 0:
        raise OpError("The sheet has no columns to describe.")
    read = [ctx.df.columns[i] for i in range(ctx.df.shape[1]) if _to_read(ctx, i)]
    source = numbers_of(ctx.s, read) if read else ctx.s
    return ctx.new(f'{source}.describe(include="all")', f"Describe {ctx.s}", f"{ctx.s}_summary")


@op("value_counts")
def value_counts(ctx: Ctx) -> Generated:
    i = ctx.pos()
    series = ctx.series(i)
    args = "dropna=False" if series.isna().any() else ""
    rename = f'.rename("n")' if ctx.label(i) == "count" else ""
    unused = ".cat.remove_unused_categories()" if kind_of(series.dtype) == "category" else ""  # categories without rows are no values
    expr = f"{ctx.ref(i)}{unused}.value_counts({args}){rename}.reset_index()"
    return ctx.new(expr, f"Count values of {short(ctx.name(i))}", f"{ident(ctx.name(i))}_counts")


@op("keep_columns")
def keep_columns(ctx: Ctx) -> Generated:
    cols = ctx.poss(required=True)
    label = f"Keep {names(ctx, cols)}"
    if ctx.all_usable(cols):
        return Generated(label, f"{ctx.s} = {ctx.s}[{ctx.keys(cols)}]")
    return Generated(label, f"{ctx.s} = {ctx.s}.iloc[:, {ctx.positions(cols)}]")


@op("tidy_names")
def tidy_names(ctx: Ctx) -> Generated:
    """Spaces at the ends and doubled spaces go; with case "snake" also capitals and everything that is not a letter or digit
    (Unit Price ($) -> unit_price). Names that would become the same get _2, _3."""
    case = ctx.choice("case", ("keep", "snake"), "keep")
    if ctx.is_multi:
        raise OpError("The names of this sheet have several levels. Use the header row as names first.")
    old = ctx.df.columns.tolist()
    new = [_tidy(x, case) for x in old]
    reserved, used = {x for x in new if isinstance(x, str)}, set()
    for i, name in enumerate(new):
        if isinstance(name, str):
            if name in used:
                k = 2
                while f"{name}_{k}" in reserved | used:
                    k += 1
                name = new[i] = f"{name}_{k}"
            used.add(name)
    if new == old:
        raise OpError("The names are already tidy.")
    changed = sum(a != b for a, b in zip(old, new))
    label = f"Tidy {changed} column name{'s' if changed != 1 else ''}"
    chain = ".str.strip().str.replace(r\"\\s+\", \" \", regex=True)" if case == "keep" else (
        ".str.strip().str.lower().str.replace(r\"\\W+\", \"_\", regex=True).str.strip(\"_\")"
    )
    try:  # the short way, when it gives exactly these names
        short_way = eval(f"cols{chain}", {"cols": ctx.df.columns})
        if short_way.tolist() == new:
            return Generated(label, f"{ctx.s}.columns = {ctx.s}.columns{chain}")
    except (AttributeError, TypeError, ValueError):
        pass
    return Generated(label, wrap(f"{ctx.s}.columns = [", [lit(x) for x in new], "]"))


def _tidy(label, case: str):
    if not isinstance(label, str):
        return label
    text = re.sub(r"\s+", " ", label.strip())
    if case == "snake":
        text = re.sub(r"\W+", "_", text.lower()).strip("_")
    return text if text else label


@op("merge_values")
def merge_values(ctx: Ctx) -> Generated:
    i = ctx.pos("col")
    mapping = ctx.need("map")
    if not isinstance(mapping, dict) or not mapping:
        raise OpError("Say which values to change into which.")
    if ctx.kind(i) not in ("str", "object", "category"):
        raise OpError(f'"{ctx.name(i)}" does not hold text, so its values cannot be merged.')
    found = set(ctx.series(i).dropna().unique()) if ctx.kind(i) != "category" else set(ctx.series(i).cat.categories)
    pairs = {str(k): str(v) for k, v in mapping.items() if str(k) != str(v)}
    if not pairs:
        raise OpError("Every value is already the one it should become.")
    missing = [k for k in pairs if k not in found]
    if len(missing) == len(pairs):
        raise OpError(f'"{ctx.name(i)}" has no value {lit(missing[0])}. It may have changed since the list was made.')
    pairs = {k: v for k, v in pairs.items() if k in found}
    items = [f"{lit(k)}: {lit(v)}" for k, v in pairs.items()]
    code = ctx.set_column(i, wrap(f"{ctx.col_expr(i)}.replace({{", items, "})"))
    label = f"Merge {len(pairs)} value{'s' if len(pairs) != 1 else ''} in {short(ctx.name(i))}"
    notice = None
    if missing:
        notice = f"Not found in {ctx.name(i)}, left out: {', '.join(map(str, missing[:5]))}{' and more' if len(missing) > 5 else ''}."
    return Generated(label, code, notice=notice)


@op("column_summary")
def column_summary(ctx: Ctx) -> Generated:
    """The figures of the columns table as a sheet: one row per column with type, blanks, distinct, and for numbers mean, std, min, median,
    max and spike (the largest distance from the median in robust standard deviations: IQR / 1.349). Dates have blanks and distinct only."""
    cols = ctx.poss(required=True) if ctx.get("cols") else list(range(ctx.df.shape[1]))
    if not cols:
        raise OpError("The sheet has no columns to summarise.")
    for i in cols:
        ctx.key(i)  # refuses two columns of the same name
    name = ctx.fresh(f"{ctx.s}_columns")
    num, q = ctx.tmp("num"), ctx.tmp("q")
    lines, src = [], ctx.s
    if cols != list(range(ctx.df.shape[1])):
        src = ctx.tmp("part")
        lines.append(f"{src} = {ctx.s}[{ctx.keys(cols)}]" if ctx.all_usable(cols) else f"{src} = {ctx.s}.iloc[:, {ctx.positions(cols)}]")
    lines.append(wrap(f"{name} = pd.DataFrame({{", [f'"type": {src}.dtypes.astype(str)', f'"blanks": {src}.isna().sum()', f'"distinct": {src}.nunique()'], "})"))
    numeric = any(ctx.kind(i) in ("int", "float") for i in cols)
    if numeric:
        lines += [
            f'{num} = {src}.select_dtypes("number")',
            f"{q} = {num}.quantile([0.25, 0.5, 0.75])",
            f'{name}["mean"] = {num}.mean()',
            f'{name}["std"] = {num}.std()',
            f'{name}["min"] = {num}.min()',
            f'{name}["median"] = {q}.loc[0.5]',
            f'{name}["max"] = {num}.max()',
            f'{name}["spike"] = {num}.sub({q}.loc[0.5]).abs().max() / (({q}.loc[0.75] - {q}.loc[0.25]) / 1.349)',
        ]
    if ctx.is_multi:
        lvl_names = ["column", *[f"level_{k}" for k in range(1, ctx.df.columns.nlevels)]]
        lines.append(f"{name} = {name}.rename_axis({lit(lvl_names)}).reset_index()")
    else:
        lines.append(f'{name} = {name}.rename_axis("column").reset_index()')
    gone = [v for v, used in ((src, src != ctx.s), (num, numeric), (q, numeric)) if used]
    if gone:
        lines.append("del " + ", ".join(gone))
    notice = "Dates show blanks and distinct values only." if any(ctx.kind(i) == "date" for i in cols) else None
    return Generated(f"Summary of the columns of {ctx.s}", "\n".join(lines), select=name, notice=notice)


def _find(ctx: Ctx, name, what: str = "") -> int:
    """The one column of this sheet that is called `name`."""
    hits = [i for i, label in enumerate(ctx.df.columns) if label == name or str(label) == str(name)]
    if not hits:
        raise OpError(f'{ctx.s} has no column called "{name}"{what}.')
    if len(hits) > 1:
        raise OpError(f'Two columns of {ctx.s} are called "{name}". Rename one of them first.')
    return hits[0]


def _repeats(ctx: Ctx, keys: list[int], names_: list) -> None:
    frame = ctx.df.iloc[:, keys]
    dup = frame.duplicated(keep=False)
    if dup.any():
        row = frame[dup].iloc[0].tolist()
        shown = "blank" if all(pd.isna(v) for v in row) else ", ".join(str(v) for v in row)
        raise OpError(
            f"Rows in {ctx.s} share the same key {'(' + ', '.join(map(str, names_)) + ') ' if len(names_) > 1 else ''}"
            f"(for example {shown}), so they cannot be matched one to one. Choose more key columns, or remove the repeats."
        )


@op("compare")
def compare(ctx: Ctx) -> Generated:
    """What changed from this sheet (the older) to another (the newer): one line per added row, removed row and changed cell.
    Rows are found by key and the columns compared one by one over all rows at once."""
    other = ctx.text("other")
    if other not in ctx.frames:
        raise OpError(f'There is no sheet called "{other}".')
    if other == ctx.s:
        raise OpError("Choose another sheet to compare with.")
    if not str(other).isidentifier():
        raise OpError(f'"{other}" cannot be used as a variable name. Rename the sheet first.')
    rctx = Ctx(other, {}, ctx.frames)
    keys = ctx.get("keys", [])
    if not keys or not isinstance(keys, (list, tuple)):
        raise OpError("Choose the column or columns that tell which row is which.")
    keys = list(dict.fromkeys(keys))
    lk = [_find(ctx, k) for k in keys]
    rk = [_find(rctx, k, f" (the sheet {ctx.s} has it)") for k in keys]
    for l, r, k in zip(lk, rk, keys):
        a, b = value_kind(ctx.series(l)), value_kind(rctx.series(r))
        groups = {"number": "a number", "date": "a date", "text": "text"}
        if a != b and {a, b} <= set(groups):
            raise OpError(f'"{k}" is {groups[a]} in {ctx.s}, but {groups[b]} in {other}. Change one of them so they match.')
    for c in (ctx, rctx):  # a column called twice cannot be told apart
        for i in range(c.df.shape[1]):
            c.key(i)
    _repeats(ctx, lk, keys)
    _repeats(rctx, rk, keys)
    ignore = list(dict.fromkeys(ctx.get("ignore", [])))
    for name in ignore:
        if name in keys:
            raise OpError(f'"{name}" is a key, so it cannot be left out of the comparison.')
        if not any(label == name or str(label) == str(name) for c in (ctx, rctx) for label in c.df.columns):
            raise OpError(f'No column called "{name}" to leave out.')
    left_cols = {c: i for i, c in enumerate(ctx.df.columns) if i not in lk and not any(c == n or str(c) == str(n) for n in ignore)}
    right_cols = {c: i for i, c in enumerate(rctx.df.columns) if i not in rk and not any(c == n or str(c) == str(n) for n in ignore)}
    shared = [c for c in left_cols if c in right_cols]
    only_left = [c for c in left_cols if c not in right_cols]
    only_right = [c for c in right_cols if c not in left_cols]
    for clash in ("change", "column", "old", "new"):
        if any(str(ctx.df.columns[i]) == clash for i in lk):
            raise OpError(f'A key column is called "{clash}", which the result needs. Rename it first.')
    tolerance = ctx.get("tolerance")
    if tolerance is not None and (isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or tolerance < 0 or tolerance != tolerance):
        raise OpError("The tolerance must be a number that is not negative.")
    as_text = bool(ctx.get("as_text"))
    kinds_differ, notes = [], []
    cast = {}
    for c in shared:
        ls, rs = ctx.series(left_cols[c]), rctx.series(right_cols[c])
        a, b = value_kind(ls), value_kind(rs)
        if a != b and {a, b} <= {"number", "text", "bool", "date", "timedelta"} or (a == b == "date" and (tz_of(ls) is None) != (tz_of(rs) is None)):
            kinds_differ.append(c)
            if as_text:
                cast[c] = "string"
        elif "category" in (kind_of(ls.dtype), kind_of(rs.dtype)):
            cast[c] = "object"
    numbers = [c for c in shared if c not in kinds_differ and value_kind(ctx.series(left_cols[c])) == "number" and value_kind(rctx.series(right_cols[c])) == "number"]
    if kinds_differ and not as_text:
        shown = ", ".join(f'"{c}"' for c in kinds_differ[:5]) + (" and more" if len(kinds_differ) > 5 else "")
        notes.append(
            f"The type of {shown} differs between the sheets, so a value like 1 and \"1\" counts as a change. "
            "Compare as text to match them."
        )
    elif kinds_differ:
        notes.append(f"Compared as text because the type differs: {', '.join(str(c) for c in kinds_differ[:5])}.")
    if only_left:
        notes.append(f"Only in {ctx.s}, not compared: {', '.join(map(str, only_left[:8]))}{' and more' if len(only_left) > 8 else ''}.")
    if only_right:
        notes.append(f"Only in {other}, not compared: {', '.join(map(str, only_right[:8]))}{' and more' if len(only_right) > 8 else ''}.")
    if tolerance and not numbers and shared:
        notes.append("No number columns are in both sheets, so the tolerance changes nothing.")
    # code
    old, new, gone, added, col, a, b, changes = (ctx.tmp(n) for n in ("old", "new", "removed", "added", "col", "a", "b", "changes"))

    def side(c: Ctx, positions: list[int], left: bool) -> str:
        frame = c.s
        fixes = {c.label(i): object for i in positions if c.kind(i) == "category"}
        if fixes:
            frame += f".astype({{{', '.join(f'{lit(k)}: object' for k in fixes)}}})"
        klabels = [c.label(i) for i in positions]
        arg = lit(klabels[0]) if len(klabels) == 1 else lit(klabels)
        expr = f"{frame}.set_index({arg})"
        drop = [label for label in c.df.columns if any(label == n or str(label) == str(n) for n in ignore)]
        return f"{expr}.drop(columns={lit(drop)})" if drop else expr

    def casts(frame: str) -> str:
        items = ", ".join(f"{lit(k)}: {lit(v) if v == 'string' else v}" for k, v in cast.items())
        return f"{frame}.astype({{{items}}})"

    lines = [f"{old} = {side(ctx, lk, True)}", f"{new} = {side(rctx, rk, False)}"]
    lines += [f"{gone} = {old}.index.difference({new}.index, sort=False)", f"{added} = {new}.index.difference({old}.index, sort=False)"]
    head = list(lines)  # (these four give the counts of added and removed rows)
    flags = any(value_kind(c.series(i)) == "bool" for c, ks in ((ctx, lk), (rctx, rk)) for i in ks)  # a true/false index is taken for a mask by .loc
    # Some pairs of column types cannot be compared as they are (pd.NA in an object column against Int64 raises): those go as object
    mixed = [c for c in shared if c not in cast and ctx.series(left_cols[c]).dtype != rctx.series(right_cols[c]).dtype]
    if mixed:
        trial = {"pd": pd, "np": np, ctx.s: ctx.df, other: rctx.df}
        exec(compile("\n".join(head + [f"{old}, {new} = {old}.align({new}, join=\"inner\")"]), "<compare>", "exec"), trial)
        for c in mixed:
            x, y = trial[old][c], trial[new][c]
            try:
                (x - y).abs() > tolerance if tolerance and c in numbers else x != y
            except (TypeError, ValueError):
                cast[c] = "object"

    def pick(frame: str, index: str) -> str:
        return f"{frame}.loc[{frame}.index.isin({index})]" if flags else f"{frame}.loc[{index}]"

    include = ctx.get("include", True) is not False  # a line per filled column of an added or removed row, so that a new item shows its name and price
    unequal, differ = ctx.tmp("unequal"), ctx.tmp("differ")
    if include:
        who = {"removed": (old, gone, "old"), "added": (new, added, "new")}
        parts = []
        for change, (frame, index, field) in who.items():
            parts.append(f"{pick(frame, index)}.astype(object).rename_axis(columns=\"column\").stack().dropna().rename({lit(field)}).reset_index(\"column\").assign(change={lit(change)})")
        lines.append(f"{changes} = [")
        lines += [f"    {part}," for part in parts]
        lines.append("]")
        scratch = {"pd": pd, "np": np, ctx.s: ctx.df, other: rctx.df}
        exec(compile("\n".join(head), "<compare>", "exec"), scratch)  # which rows have no filled column at all: they keep a plain line
        for place, (change, (frame, index, field)) in enumerate(who.items()):
            side_df = scratch[frame].loc[scratch[frame].index.isin(scratch[index])]
            if len(side_df) and bool(side_df.isna().all(axis=1).any()):
                lines.append(f"{changes}.append(pd.DataFrame({{\"change\": {lit(change)}}}, index={index}.difference({changes}[{place}].index)))")
    lines.append(f"{old}, {new} = {old}.align({new}, join=\"inner\")")
    if cast:
        lines.append(f"{old}, {new} = {casts(old)}, {casts(new)}")
    if not include:
        lines.append(f"{changes} = [pd.DataFrame({{\"change\": \"removed\"}}, index={gone}), pd.DataFrame({{\"change\": \"added\"}}, index={added})]")
    loop = [col, a, b, unequal, differ] if shared else []  # (names that only exist when a column is compared)
    if shared:
        lines.append(f"for {col} in {old}.columns:")
        lines.append(f"    {a}, {b} = {old}[{col}], {new}[{col}]")
        if tolerance and numbers:
            unsigned = any(getattr(c.series(pos).dtype, "kind", "") == "u" or str(c.series(pos).dtype).startswith("UInt")
                           for c, cols_map in ((ctx, left_cols), (rctx, right_cols)) for name_c in numbers for pos in (cols_map[name_c],))
            diff_expr = f'({a}.astype("float64") - {b}.astype("float64")).abs()' if unsigned else f"({a} - {b}).abs()"
            lines.append(f"    {unequal} = {diff_expr} > {lit(tolerance)} if {col} in {lit(numbers)} else {a} != {b}")
        else:
            lines.append(f"    {unequal} = {a} != {b}")
        lines.append(f"    {differ} = ({a}.isna() != {b}.isna()) | ({unequal} & {a}.notna() & {b}.notna())")
        lines.append(
            f"    {changes}.append(pd.DataFrame({{\"change\": \"changed\", \"column\": {col}, \"old\": {a}[{differ}].astype(object), \"new\": {b}[{differ}].astype(object)}}))"
        )
    name = ctx.fresh(f"{ctx.s}_vs_{other}")
    sortable = all(value_kind(c.series(i)) in ("number", "text", "date") for c, ks in ((ctx, lk), (rctx, rk)) for i in ks)
    order = '.reindex(columns=["change", "column", "old", "new"])' if include else ""  # (the pieces have these columns in different places)
    lines.append(f"{name} = pd.concat({changes}){order}{'.sort_index(kind=\"stable\")' if sortable else ''}.reset_index()")
    lines.append(f"del {', '.join([old, new, gone, added, changes, *loop])}")
    code = "\n".join(lines)
    scratch = {"pd": pd, "np": np, ctx.s: ctx.df, other: rctx.df}
    exec(compile(code, "<compare>", "exec"), scratch)  # only to count what the label says; the sheets are not changed
    out = scratch[name]
    counted = {}
    exec(compile("\n".join(head), "<compare>", "exec"), {"pd": pd, "np": np, ctx.s: ctx.df, other: rctx.df}, counted)
    n_added, n_removed, n_cells = len(counted[added]), len(counted[gone]), int((out["change"] == "changed").sum())
    counts = [f"{n_added} added" if n_added else "", f"{n_removed} removed" if n_removed else "", f"{n_cells} cell{'s' if n_cells != 1 else ''} changed" if n_cells else ""]
    counts = ", ".join(x for x in counts if x)
    if not counts:
        notes.insert(0, "No differences.")
    label = f"Compare {ctx.s} with {other}: {counts or 'no differences'}"
    return Generated(label, code, select=name, notice=" ".join(notes) or None)


FAST_CORR_COLUMNS = 200  # from this many number columns, np.corrcoef replaces df.corr when no value is blank
CORR_SECONDS = 20.0


@op("correlation")
def correlation(ctx: Ctx) -> Generated:
    numeric = [i for i in range(ctx.df.shape[1]) if ctx.kind(i) in ("int", "float", "bool") or _to_read(ctx, i)]
    chosen = ctx.get("cols")
    if chosen is not None:
        if not isinstance(chosen, (list, tuple)):
            raise OpError('"cols" must be a list of columns.')
        picked = [ctx.check(v) for v in chosen]
        bad = [i for i in picked if i not in numeric]
        if bad:
            raise OpError(f'"{ctx.name(bad[0])}" does not hold numbers, so it cannot be correlated.')
        numeric = list(dict.fromkeys(picked))
    if len(numeric) < 2:
        raise OpError("Correlation needs at least two number columns.")
    labels = [ctx.df.columns[i] for i in numeric]
    if len(set(labels)) < len(labels):
        raise OpError("Two number columns have the same name. Rename one of them first.")
    read = [ctx.df.columns[i] for i in numeric if _to_read(ctx, i)]
    source = numbers_of(ctx.s, read) if read else ctx.s
    n, rows = len(numeric), len(ctx.df)
    whole = chosen is None and len(numeric) == sum(ctx.kind(i) in ("int", "float", "bool") for i in range(ctx.df.shape[1]))
    clean = not read and n >= FAST_CORR_COLUMNS and _no_blanks(ctx, numeric)
    seconds = n * n * max(rows, 1) * (2e-11 if clean else 1.2e-9)
    if seconds > CORR_SECONDS:
        raise OpError(f"The correlation of {n:,} columns over {rows:,} rows would take about {seconds / 60:.0f} minutes. Choose fewer columns.")
    name = ctx.fresh(f"{ctx.s}_corr")
    if not clean:
        expr = f"{source}.corr(numeric_only=True)" if chosen is None else f"{source}.iloc[:, {ctx.positions(numeric)}].corr()"
        return Generated(f"Correlation of {ctx.s}", f"{name} = {expr}", select=name)
    x = ctx.tmp("x")
    use_select = chosen is None and whole and not any(ctx.kind(i) == "bool" for i in numeric) and ctx.df.select_dtypes("number").shape[1] == len(numeric)
    picked_cols = f'{ctx.s}.select_dtypes("number")' if use_select else f"{ctx.s}.iloc[:, {ctx.positions(numeric)}]"
    constant = any(ctx.series(i).nunique(dropna=True) < 2 for i in numeric)
    lines = [f"{x} = {picked_cols}"]
    if constant:  # np.corrcoef would warn about them: they are left out and come back as blanks, like df.corr gives
        lines += [f"{x}_all = {x}.columns", f"{x} = {x}.loc[:, {x}.std() > 0]"]
        lines.append(f'{name} = (pd.DataFrame(np.atleast_2d(np.corrcoef({x}.to_numpy("float64").T)), {x}.columns, {x}.columns) if {x}.shape[1] else pd.DataFrame()).reindex(index={x}_all, columns={x}_all)')
    else:
        lines.append(f'{name} = pd.DataFrame(np.atleast_2d(np.corrcoef({x}.to_numpy("float64").T)), {x}.columns, {x}.columns)')
    lines.append(f"del {x}" + (f", {x}_all" if constant else ""))
    return Generated(f"Correlation of {ctx.s}", "\n".join(lines), select=name)


def _no_blanks(ctx: Ctx, idx: list[int]) -> bool:
    return all(np.isfinite(ctx.df.iloc[:, idx[i:i + 100]].to_numpy("float64", na_value=np.nan)).all() for i in range(0, len(idx), 100))  # in parts: a copy of all would double the memory


# --------------------------------------------------------------------------------------------------
# sheets


def _letters(n: int) -> list[str]:
    out = []
    for k in range(n):
        k, text = k + 1, ""
        while k:
            k, r = divmod(k - 1, 26)
            text = chr(65 + r) + text
        out.append(text)
    return out


@op("new_sheet", needs_sheet=False)
def new_sheet(ctx: Ctx) -> Generated:
    rows, cols = ctx.num("rows", 10, minimum=0), ctx.num("cols", 5, minimum=1)
    if rows > 1_000_000 or cols > 1000:
        raise OpError("A blank sheet can have up to 1,000,000 rows and 1,000 columns.")
    letters = _letters(cols)
    names_ = f'list("{"".join(letters)}")' if cols <= 26 else lit(letters)
    name = unique_name(ctx.text("name", "sheet"), ctx.frames)
    return Generated(f"New sheet {name}", f"{name} = pd.DataFrame(index=range({rows}), columns={names_}, dtype=object)", select=name)


@op("duplicate_sheet")
def duplicate_sheet(ctx: Ctx) -> Generated:
    name = unique_name(ctx.get("name") or f"{ctx.s}_copy", ctx.frames)
    return Generated(f"Copy of {ctx.s}", f"{name} = {ctx.s}.copy()", select=name)


@op("rename_sheet")
def rename_sheet(ctx: Ctx) -> Generated:
    text = ctx.text("name")
    name = ident(text)
    if name == ctx.s:
        raise OpError(f'The sheet is already called "{name}".')
    if name in ctx.frames:
        raise OpError(f'There is already a sheet called "{name}".')
    return Generated(f"Rename {ctx.s} to {name}", f"{name} = {ctx.s}\ndel {ctx.s}", select=name)


@op("delete_sheet")
def delete_sheet(ctx: Ctx) -> Generated:
    return Generated(f"Delete {ctx.s}", f"del {ctx.s}")


from . import prep  # noqa: E402,F401  (registers split_rows, transform, encode, sample_rows, relation)
