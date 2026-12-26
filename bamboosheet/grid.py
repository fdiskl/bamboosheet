"""JSON-safe views of a DataFrame for the grid: cells, column profiles, range statistics, clipboard text."""

from __future__ import annotations

import datetime as dt
import functools
import math
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
from pandas.api import types as pt

from . import same
from .codegen import OpError

LONG = 300  # longer cell text is cut: cells never show more, and 200 rows of long text must stay small
EDIT_LIMIT = 5_000_000  # the most characters of one cell that can be edited
VALUE_LIMIT = 2000  # the most characters of a value in `unique`
SAFE_INT = 2**53  # larger integers travel as strings, JavaScript numbers lose precision beyond this
SAMPLE = 200_000  # profiles of bigger columns are computed on a fixed sample
BINS = 16
MAX_COPY = 1_000_000

_INFERRED = {
    "integer": "number", "floating": "number", "mixed-integer-float": "number", "boolean": "bool",
    "datetime64": "date", "datetime": "date", "date": "date",
    "string": "text", "empty": "text", "mixed-integer": "text",
}


def label(x) -> str:
    """Display text of a column name or index label (tuples come from MultiIndex)."""
    if isinstance(x, tuple):
        return " / ".join(label(p) for p in x)
    if x is pd.NaT:
        return "NaT"
    if isinstance(x, dt.datetime):
        return stamp(x)
    return str(x)


def kind_of(d) -> str | None:
    """The kind a dtype says by itself; None for object columns, which need a look at their values."""
    if isinstance(d, pd.CategoricalDtype):
        return "category"
    if pt.is_bool_dtype(d):
        return "bool"
    if pt.is_complex_dtype(d):
        return "other"
    if pt.is_numeric_dtype(d):
        return "number"
    if pt.is_datetime64_any_dtype(d):
        return "date"
    if d == object:
        return None
    return "text" if pt.is_string_dtype(d) else "other"


def kind(s: pd.Series) -> str:
    return kind_of(s.dtype) or _INFERRED.get(pd.api.types.infer_dtype(s.iloc[:2000], skipna=True), "other")


def _midnight(v) -> bool:
    return (v.hour, v.minute, v.second, v.microsecond, getattr(v, "nanosecond", 0)) == (0, 0, 0, 0, 0)


def stamp(v, whole: bool = False) -> str:
    """Date when the time is midnight, else date and time (with offset for tz-aware values). `whole`: always date and time:
    a column that has rows with a time shows every row in that one shape."""
    if v is pd.NaT:
        return "NaT"
    if not isinstance(v, dt.datetime):
        return v.isoformat()
    if _midnight(v) and not whole:
        return f"{v.year:04d}-{v.month:02d}-{v.day:02d}"
    return v.isoformat(sep=" ")


def _text(v: str, limit):
    return {"text": v[:limit], "long": True, "cut": True} if limit and len(v) > limit else v


def cell(v, limit=LONG):
    """One value as strict JSON: None for missing, numbers, bools, else text."""
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v, str):
        return _text(v, limit)
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        v = int(v)
        return v if -SAFE_INT <= v <= SAFE_INT else str(v)
    if isinstance(v, (float, np.floating)):
        v = float(v)
        if v != v:
            return None
        return v if math.isfinite(v) else ("inf" if v > 0 else "-inf")
    if isinstance(v, (dt.datetime, dt.date)):
        return stamp(v)
    return _text(str(v), limit)


def cells(s: pd.Series, limit=LONG) -> list:
    d = s.dtype
    if isinstance(d, np.dtype):  # fast paths for plain numpy columns
        if d.kind == "f":
            a = s.to_numpy()
            if a.itemsize < 8:  # float32 would show 0.10000000149
                a = a.astype(str).astype(np.float64)
            return [None if v != v else v if math.isfinite(v) else ("inf" if v > 0 else "-inf") for v in a.tolist()]
        if d.kind in "iu":
            return [v if -SAFE_INT <= v <= SAFE_INT else str(v) for v in s.tolist()]
        if d.kind == "b":
            return s.tolist()
    values = s.tolist()
    if isinstance(d, pd.DatetimeTZDtype) or d == object:  # one shape for the whole column, whether a row is at midnight or not
        times = [v for v in values if isinstance(v, dt.datetime) and v is not pd.NaT]
        if times and not all(_midnight(v) for v in times):
            return [stamp(v, True) if isinstance(v, dt.datetime) and v is not pd.NaT else cell(v, limit) for v in values]
    return [cell(v, limit) for v in values]


def _columns_of(part: pd.DataFrame) -> list:
    """The cells of every column. Columns of plain float64 or int64 are done together, which matters on very wide sheets."""
    dtypes = part.dtypes.tolist()
    cols: list = [None] * len(dtypes)
    for want in (np.dtype("float64"), np.dtype("int64")):
        at = [j for j, d in enumerate(dtypes) if isinstance(d, np.dtype) and d == want]
        if len(at) < 8:
            continue
        a = part.iloc[:, at].to_numpy()
        block = a.T.tolist()
        odd = ~np.isfinite(a) if want.kind == "f" else (a < -SAFE_INT) | (a > SAFE_INT)
        for r, c in np.argwhere(odd).tolist():
            block[c][r] = cell(a[r, c].item(), None)
        for j, values in zip(at, block):
            cols[j] = values
    return [c if c is not None else cells(part.iloc[:, j]) for j, c in enumerate(cols)]


def rows(df: pd.DataFrame, start: int, count: int, c0: int | None = None, c1: int | None = None) -> dict:
    """Rows [start, start+count) as JSON cells. With c0/c1 only the columns c0 <= c < c1 (and the reply says which)."""
    start = max(0, start)
    stop = min(len(df), start + max(0, min(count, 500)))
    window = c0 is not None or c1 is not None
    c0, c1 = max(0, c0 or 0), min(df.shape[1], df.shape[1] if c1 is None else c1)
    part = df.iloc[start:stop, c0:max(c0, c1)] if window else df.iloc[start:stop]
    cols = _columns_of(part)
    return {
        **({"c0": c0, "c1": max(c0, c1)} if window else {}),
        "start": start,
        "index": [label(x) for x in part.index],
        "rows": [list(r) for r in zip(*cols)] if cols else [[] for _ in range(stop - start)],
    }


def _floats(s: pd.Series) -> np.ndarray:
    d = s.dtype
    if isinstance(d, np.dtype) and d.kind in "iuf":
        return s.to_numpy(dtype="float64")
    if pt.is_numeric_dtype(d):  # nullable and arrow numbers
        return s.to_numpy(dtype="float64", na_value=np.nan)
    return pd.to_numeric(s, errors="coerce").to_numpy(dtype="float64", na_value=np.nan)


def _num(x):
    x = float(x)
    if not math.isfinite(x):
        return None
    return int(x) if x.is_integer() and abs(x) < SAFE_INT else x


def _fmt(x) -> str:
    x = float(x)
    return str(int(x)) if x.is_integer() and abs(x) < 1e15 else f"{x:.4g}"


def _clip(text: str, n=40) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def index_name(df: pd.DataFrame) -> str:
    return ", ".join(str(n) for n in df.index.names if n is not None)


def decimals(s: pd.Series) -> int | None:
    """Digits after the point that show every value of a numeric column, noise like 0.30000000000000004 ignored (max 6).
    None for columns that are not numbers (the page then shows the values as they are, never rounded)."""
    if kind(s) != "number":
        return None
    if pt.is_integer_dtype(s.dtype):
        return 0
    a = _floats(s.iloc[:: max(1, len(s) // 5000)])
    a = a[np.isfinite(a)]
    tol = 1e-9 * np.maximum(1.0, np.abs(a))
    return next((d for d in range(7) if bool((np.abs(a - np.round(a, d)) <= tol).all())), 6)


def filter_text(v) -> str:
    """The text form of a value that the filter operations accept back."""
    if v is pd.NaT or v is pd.NA:
        return ""
    if isinstance(v, (float, np.floating)):
        v = float(v)
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v)
    if isinstance(v, (dt.datetime, dt.date)):
        return stamp(v)
    return str(v)


def edit_text(v) -> str:
    """The text that gives this value back when it is typed into the cell: nothing is rounded, cut or reformatted."""
    if v is None or v is pd.NA or v is pd.NaT:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (bool, np.bool_)):
        return "true" if v else "false"
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    if isinstance(v, (float, np.floating)):
        v = float(v)
        return "" if v != v else repr(v)
    if isinstance(v, (dt.datetime, dt.date)):
        return stamp(v)  # the whole timestamp: nanoseconds and offset included
    return str(v)


def example_text(v) -> str:
    """A cell as the text a person would type as an example: a whole number in a float column has no '.0'."""
    if isinstance(v, (float, np.floating)):
        return filter_text(v)
    x = cell(v, None)
    return "" if x is None else str(x)


def unique(s: pd.Series, search: str | None = None, limit: int = 500) -> dict:
    """Distinct values with counts, most frequent first. `distinct` counts the values that match `search`."""
    limit = max(1, min(int(limit), 1000))
    sealed = same.seal(("counts",), [s])
    counts = same.recall(sealed)
    if counts is None:
        v = s.dropna()
        try:
            counts = v.value_counts()
        except (TypeError, ValueError):  # unhashable cells
            counts = v.astype(str).value_counts()
        counts = counts[counts > 0]
        same.note(sealed, counts, int(counts.memory_usage(deep=False)) + 1000)
    if search:
        hit = counts.index.astype(str).str.contains(search, case=False, regex=False)
        counts = counts[np.asarray(hit, dtype=bool)]
    values = []
    for k, n in counts.head(limit).items():
        text = filter_text(k)
        item = {"value": cell(k), "text": text[:VALUE_LIMIT], "n": int(n)}
        if len(text) > VALUE_LIMIT:
            item["cut"] = True  # `text` is only the start: it cannot be used to filter for this value
        values.append(item)
    return {"values": values, "distinct": int(len(counts)), "missing": int(s.isna().sum())}


def profiles(df: pd.DataFrame, cols: list) -> list:
    """The profile of several columns. Long columns are worked on side by side: numpy lets other threads run meanwhile."""
    def one(job):
        s, c = job
        return {**same.remember(("profile",), s, lambda: profile(s, c)), "col": c}

    jobs = [(df.iloc[:, c], c) for c in cols]
    if len(jobs) < 2 or len(df) < SAMPLE:
        return [one(j) for j in jobs]
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        return list(pool.map(one, jobs))


@functools.lru_cache(maxsize=2)
def _sampled(n: int) -> np.ndarray:
    """The rows that Series.sample(SAMPLE, random_state=0) takes: drawing them again costs more than using them."""
    return np.random.RandomState(0).choice(n, SAMPLE, replace=False)


def profile(s: pd.Series, col: int) -> dict:
    k, n = kind(s), len(s)
    missing = int(s.isna().sum())
    out = {"col": col, "kind": k, "dtype": str(s.dtype), "count": n - missing, "missing": missing, "unique": 0, "bars": [],
           "decimals": decimals(s)}
    base = s
    if n > SAMPLE:
        base, out["sampled"] = s.take(_sampled(n)), True
    if k == "number":
        _number(out, s, base)
    elif k != "date" or not _date(out, s, base):
        _top(out, base)
    if k == "text":  # a column of times apart from a few head rows (Tare, x-axis): the page can take it as a time axis
        try:
            from . import rowaxis

            out["time_like"] = bool(rowaxis.time_like(s)["time"])
        except Exception:
            out["time_like"] = False
    return out


def _number(out, s, base):
    a = _floats(s)
    ok = np.isfinite(a)  # infinities stay out of the statistics and the histogram
    if not (a.flags.c_contiguous and ok.all()):
        a = a[ok]
    if a.size:
        out.update(min=_num(a.min()), max=_num(a.max()), mean=_num(a.mean()), median=_num(np.median(a)))
        if a.size > 1:
            out["std"] = _num(a.std(ddof=1))
    b = _floats(base)
    b = b[np.isfinite(b)]
    values, counts = np.unique(b, return_counts=True)
    out["unique"] = int(values.size)
    if values.size <= BINS:
        out["bars"] = [{"label": _fmt(v), "n": int(c), "lo": _num(v), "hi": _num(v)} for v, c in zip(values.tolist(), counts.tolist())]
        return
    whole = pt.is_integer_dtype(s.dtype)
    counts, edges = np.histogram(b, bins=BINS)
    for i, c in enumerate(counts.tolist()):
        lo, hi = float(edges[i]), float(edges[i + 1])
        if whole:  # integer bins: [lo, hi) holds the integers ceil(lo) .. ceil(hi) - 1, the last bin also its top
            lo = math.ceil(lo)
            hi = max(lo, int(hi) if i == BINS - 1 else math.ceil(hi) - 1)
        out["bars"].append({"label": f"{_fmt(lo)} to {_fmt(hi)}", "n": int(c), "lo": _num(lo), "hi": _num(hi)})


def _naive(s: pd.Series) -> pd.Series:
    if not pt.is_datetime64_any_dtype(s.dtype):
        s = pd.to_datetime(s, errors="coerce")
    return s.dt.tz_localize(None) if s.dt.tz is not None else s


def _date(out, s, base) -> bool:
    try:
        t, tb = _naive(s).dropna(), _naive(base).dropna()
    except (TypeError, ValueError):
        return False  # mixed time zones and the like: show it as plain values
    if t.empty:
        return True
    out["min"], out["max"] = stamp(t.min()), stamp(t.max())
    unit = np.datetime_data(tb.dtype)[0]
    ticks = tb.to_numpy().astype("int64")
    midnight = bool((tb == tb.dt.normalize()).all())
    fmt = (lambda i: stamp(pd.Timestamp(np.datetime64(int(i), unit)).normalize())) if midnight else (
        lambda i: stamp(pd.Timestamp(np.datetime64(int(i), unit))))
    values, counts = np.unique(ticks, return_counts=True)
    out["unique"] = int(values.size)
    if values.size <= BINS:
        out["bars"] = [{"label": fmt(v), "n": int(c), "lo": fmt(v), "hi": fmt(v)} for v, c in zip(values.tolist(), counts.tolist())]
        return True
    per_second = {"s": 1, "ms": 10**3, "us": 10**6, "ns": 10**9}.get(unit, 1)
    step = per_second * 86400 if midnight else per_second if not (ticks % per_second).any() else 1  # no false precision in labels
    counts, edges = np.histogram(ticks, bins=BINS)
    for i, c in enumerate(counts.tolist()):
        lo = -(-math.ceil(edges[i]) // step) * step
        hi = max(lo, (int(edges[i + 1]) - (0 if i == BINS - 1 else 1)) // step * step)  # right edge is exclusive except for the last bin
        out["bars"].append({"label": f"{fmt(lo)} to {fmt(hi)}", "n": int(c), "lo": fmt(lo), "hi": fmt(hi)})
    return True


def _top(out, base):
    v = base.dropna()
    try:
        vc = v.value_counts()
    except (TypeError, ValueError):  # unhashable cells such as lists
        vc = v.astype(str).value_counts()
    vc = vc[vc > 0]  # categories without rows
    head = vc.head(8)
    out["unique"] = len(vc)
    out["bars"] = [{"label": _clip(str(k)), "n": int(c), "value": str(k)} for k, c in head.items()]
    out["other"] = int(vc.sum() - head.sum())


def _plain(c) -> str | None:
    if c is None:
        return None
    if isinstance(c, bool):
        return str(c)
    if isinstance(c, float):
        return filter_text(c)
    return c if isinstance(c, str) else str(c)


def search_strings(s: pd.Series, needle: str) -> pd.Series | None:
    """The shown text of each cell (missing = NA), or None when a number column cannot contain the needle."""
    d = s.dtype
    if isinstance(d, np.dtype) and d.kind in "fiu":
        if not set(needle.lower()) <= set("0123456789.-+einf"):
            return None
        if d.kind == "f":
            a = s.to_numpy()
            text = pd.Series(a.astype(str), index=s.index).str.replace(r"\.0$", "", regex=True)
            return text.mask(np.isnan(a))
        return s.astype(str)
    if isinstance(d, np.dtype) and d.kind == "b":
        return s.astype(str)
    if isinstance(d, np.dtype) and d.kind == "M":
        full, midnight = s.astype(str), s == s.dt.normalize()
        return full.mask(midnight, full.str[:10]).mask(s.isna())
    if pt.is_string_dtype(d) and not isinstance(d, pd.CategoricalDtype) and d != object:
        return s
    return pd.Series([_plain(cell(v, None)) for v in s.tolist()], index=s.index, dtype=object)


def _contains(text: pd.Series, needle: str) -> np.ndarray:
    return text.str.contains(needle, case=False, regex=False, na=False).to_numpy(dtype=bool)


def _number_hits(a: np.ndarray, needle: str) -> np.ndarray:
    """Places in an array of numbers whose shown text contains the needle (lower case). Arrow writes the same digits as
    numpy, many times faster; only very big and very small floats look different, and those numpy still writes."""
    hit = pc.match_substring(pc.cast(pa.array(a), pa.large_string()), needle).to_numpy(zero_copy_only=False).astype(bool)
    if a.dtype.kind == "f":
        size = np.abs(a)
        odd = np.flatnonzero(~((size >= 1e-4) & (size < 1e10) | (size == 0)))
        if odd.size:
            hit[odd] = _contains(search_strings(pd.Series(a[odd]), needle), needle)
    return np.flatnonzero(hit)


_TYPE_OF = np.frompyfunc(type, 1, 1)


def _object_hits(a: np.ndarray, needle: str) -> np.ndarray:
    """Places in a column of mixed values whose shown text contains the needle. The values are sorted by type (one quick call each),
    so texts, floats and whole numbers are searched in bulk and only the odd ones are written one by one."""
    low = needle.lower()
    kinds = _TYPE_OF(a)
    done = np.zeros(len(a), dtype=bool)
    found = []
    maybe_number = set(low) <= set("0123456789.-+einf")
    for kind, how in ((str, "text"), (float, "float"), (int, "int"), (bool, "bool"), (type(None), "none")):
        idx = np.flatnonzero(kinds == kind)
        if not idx.size:
            continue
        done[idx] = True
        try:
            if how == "text":
                hit = pc.match_substring(pa.array(a[idx].tolist(), pa.string()), needle, ignore_case=True).fill_null(False).to_numpy(zero_copy_only=False)
                found.append(idx[hit.astype(bool)])
            elif how == "float" and maybe_number:
                found.append(idx[_number_hits(a[idx].astype(np.float64), low)])
            elif how == "int" and maybe_number:
                found.append(idx[_number_hits(a[idx].astype(np.int64), low)])
            elif how == "bool":
                for value, shown in ((True, "true"), (False, "false")):
                    if low in shown:
                        found.append(idx[a[idx].astype(bool) == value])
        except (pa.ArrowException, OverflowError, ValueError, TypeError):  # something the quick way cannot write: one by one
            done[idx] = False
    rest = np.flatnonzero(~done)
    if rest.size:
        t = pd.Series([_plain(cell(v, None)) for v in a[rest].tolist()], dtype=object)
        found.append(rest[_contains(t, needle)])
    return np.sort(np.concatenate(found)) if found else np.empty(0, dtype=np.int64)


def _day_hits(s: pd.Series, needle: str) -> np.ndarray | None:
    """For a column of days without times: each day in its span is written and searched once."""
    v = s._values._ndarray
    day = {"s": 1, "ms": 10**3, "us": 10**6, "ns": 10**9}.get(np.datetime_data(v.dtype)[0], 0) * 86400
    there = ~np.isnat(v)
    ticks = v.view("i8")
    if not day or not there.any() or (ticks[there][:1000] % day).any():
        return None
    first, last = int(ticks[there].min()) // day, int(ticks.max()) // day
    days = ticks // day
    if last - first > min(200_000, len(s)) or not (days * day == ticks)[there].all():
        return None
    span = pd.Series((np.arange(first, last + 1) * day).view(v.dtype))
    return np.flatnonzero(there & _contains(search_strings(span, needle), needle)[np.where(there, days - first, 0)])


def find_cells(df: pd.DataFrame, needle: str, stopped=None) -> np.ndarray | None:
    """Sorted row-major positions (row * columns + column) of the cells whose shown text contains needle, ignoring case.
    The work is cut into pieces of about a million cells, several at a time. None when stopped() became true between them."""
    (n, ncols), low, big = df.shape, needle.lower(), 1_000_000
    numeric = set(low) <= set("0123456789.-+einf")
    dtypes = list(df.dtypes)
    plain = [isinstance(d, np.dtype) and (d.kind in "iu" or d == np.float64) for d in dtypes]

    def piece(j0, j1, a, b):
        got = _number_hits(df.iloc[a:b, j0:j1].to_numpy().ravel(), low)
        return ((got // (j1 - j0) + a) * ncols + got % (j1 - j0) + j0).astype(np.int64)

    def text(j, a, b):
        return (np.flatnonzero(_contains(df.iloc[a:b, j], needle)) + a).astype(np.int64) * ncols + j

    def texts(j0, j1):
        """Several short text columns in one go: what `text` does for each of them."""
        arrays = [getattr(df.iloc[:, j]._values, "_pa_array", None) for j in range(j0, j1)]
        if any(a is None or a.type != arrays[0].type for a in arrays):
            return np.concatenate([text(j, 0, n) for j in range(j0, j1)])
        hit = pc.match_substring(pa.chunked_array([c for a in arrays for c in a.chunks], type=arrays[0].type), needle, ignore_case=True)
        got = np.flatnonzero(hit.fill_null(False).to_numpy())
        return (got % n).astype(np.int64) * ncols + got // n + j0

    def other(j, a=0, b=None):
        s, d = df.iloc[a:b, j], dtypes[j]
        if isinstance(d, np.dtype) and d.kind == "M":
            if not set(low) <= set("0123456789-:. "):
                return np.empty(0, dtype=np.int64)
            rows = _day_hits(s, needle)
            if rows is not None:
                return rows.astype(np.int64) * ncols + j
        if d == object:
            return (_object_hits(s.to_numpy(object), needle) + a).astype(np.int64) * ncols + j
        t = search_strings(s, needle)
        return np.empty(0, dtype=np.int64) if t is None else (np.flatnonzero(_contains(t, needle)) + a).astype(np.int64) * ncols + j

    def work(job):
        return None if stopped and stopped() else job[1](*job[2])

    jobs, kept, j = [], [], 0  # (column when the whole column is worth remembering, function, arguments)
    while j < ncols:
        if plain[j]:
            end, width = j + 1, max(1, big // max(n, 1))
            while end < min(ncols, j + width) and dtypes[end] == dtypes[j]:
                end += 1
            if numeric:
                jobs += [(j if end == j + 1 else None, piece, (j, end, a, min(a + big, n))) for a in range(0, n, big)]
            j = end
            continue
        d = dtypes[j]
        if n and isinstance(d, pd.StringDtype) and j + 1 < ncols and dtypes[j + 1] == d and n <= big // 8:
            end = j + 1
            while end < min(ncols, j + big // 4 // n) and dtypes[end] == d:
                end += 1
            jobs.append((None, texts, (j, end)))
            j = end
            continue
        if pt.is_string_dtype(d) and not isinstance(d, (np.dtype, pd.CategoricalDtype)):
            jobs += [(j, text, (j, a, min(a + big, n))) for a in range(0, n, big)]
        elif d == object:  # each cell is written by itself, which is slow
            jobs += [(j, other, (j, a, min(a + big // 8, n))) for a in range(0, n, big // 8)]
        else:
            jobs.append((j, other, (j,)))
        j += 1
    seals = {j: same.seal(("find", needle.casefold(), ncols, j), [df.iloc[:, j]]) for j in {j for j, _, _ in jobs} - {None}} if n > 50_000 else {}
    known = {j: got for j, x in seals.items() if (got := same.recall(x)) is not None}
    jobs = [job for job in jobs if job[0] not in known]
    if n * ncols < 100_000 or len(jobs) < 2:
        found = [work(job) for job in jobs]
    else:
        with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
            found = list(pool.map(work, jobs))
    if any(f is None for f in found):
        return None
    for j, x in seals.items():
        if j not in known:
            got = np.concatenate([f for f, job in zip(found, jobs) if job[0] == j])
            same.note(x, got, got.nbytes + 100)
    hits = [*found, *known.values()]
    return np.sort(np.concatenate(hits)) if hits else np.empty(0, dtype=np.int64)


def _merged(ranges, rows: int, cols: int) -> dict:
    """column -> disjoint (r0, r1 exclusive) row spans covered by the ranges, clipped to the sheet."""
    spans: dict = {}
    for r0, r1, c0, c1 in ranges:
        r0, r1 = max(min(r0, r1), 0), min(max(r0, r1) + 1, rows)
        if r0 < r1:
            for c in range(max(min(c0, c1), 0), min(max(c0, c1) + 1, cols)):
                spans.setdefault(c, []).append((r0, r1))
    for c, lst in spans.items():
        out: list = []
        for a, b in sorted(lst):
            if out and a <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
        spans[c] = out
    return spans


def _partials(m: np.ndarray) -> list | None:
    """Arrays of partial sums, one number per row of m, that together are exactly the sum of that row: in each pass the
    leading bits of all numbers, cut at the same place, add up without rounding (Rump, Ogita, Oishi). None: use fsum."""
    grow, out = 2.0 ** (m.shape[1].bit_length() + 1), []
    for _ in range(60):
        top = np.abs(m).max(axis=1)
        if not top.any():
            return out
        if top.max() > 2.0**900:
            return None
        cut = np.ldexp(grow, np.frexp(top)[1])[:, None]
        lead = (cut + m) - cut
        out.append(lead.sum(axis=1))
        m = m - lead
    return None


def _fsum(v: np.ndarray) -> float:
    """math.fsum(v), the exactly rounded sum, faster for long columns."""
    if v.size < 5000:
        return math.fsum(v)
    wide, parts = 8192, []
    for i in range(0, v.size, 4 * wide):
        m = v[i: i + 4 * wide]
        got = _partials(m.reshape(4, wide) if m.size == 4 * wide else m.reshape(1, -1))
        if got is None:
            return math.fsum(v)
        parts += [x for p in got for x in p.tolist()]
    return math.fsum(parts)


def _together(df: pd.DataFrame, spans: dict) -> list:
    """Groups of columns that have the same plain number type and the same rows selected: these are counted together."""
    groups: dict = {}
    dtypes = list(df.dtypes)
    for j, s in spans.items():
        d = dtypes[j]
        if isinstance(d, np.dtype) and d.kind in "iuf":
            groups.setdefault((d, tuple(s)), []).append(j)
    return [(s, sorted(cols)[i: i + 500]) for (_, s), cols in groups.items() if len(cols) >= 8 for i in range(0, len(cols), 500)]


def _column_stats(s: pd.Series) -> tuple:
    """(blank cells, sum, how many numbers, smallest, largest) of one column or a part of it."""
    mask = s.isna().to_numpy()
    if s.dtype == object or pt.is_string_dtype(s.dtype):
        try:
            mask = mask | (s == "").to_numpy(dtype=bool, na_value=False)
        except (TypeError, ValueError):
            pass
    blank = int(mask.sum())
    d = s.dtype
    if pt.is_numeric_dtype(d) and not pt.is_bool_dtype(d) and not pt.is_complex_dtype(d):
        v = _floats(s)
    elif d == object:
        v = np.array([float(x) for x in s if isinstance(x, (int, float, np.integer, np.floating)) and not isinstance(x, (bool, np.bool_))])
    else:
        return blank, 0.0, 0, math.inf, -math.inf
    ok = np.isfinite(v)
    v = v if ok.all() else v[ok]
    return (blank, _fsum(v), v.size, float(v.min()), float(v.max())) if v.size else (blank, 0.0, 0, math.inf, -math.inf)


def stats(df: pd.DataFrame, r0: int, r1: int, c0: int, c1: int, ranges=None) -> dict:
    """Status-bar numbers for a range (inclusive), or for several ranges where a cell in more than one counts once.
    Infinities and non-numbers stay out of sum..max; the mean is the sum of the numbers over their count."""
    ranges = ranges or [(r0, r1, c0, c1)]
    cells_, blank, parts, n, lo, hi = 0, 0, [], 0, math.inf, -math.inf
    chosen = _merged(ranges, len(df), df.shape[1])
    for spans, cols in _together(df, chosen):
        got = []
        for a, b in spans:
            m = df.iloc[a:b, slice(cols[0], cols[-1] + 1) if cols[-1] - cols[0] == len(cols) - 1 else cols].to_numpy().T.astype("float64")
            ok = np.isfinite(m)
            gone = int(np.isnan(m).sum())
            v = m if ok.all() else np.where(ok, m, 0.0)
            sums, size = _partials(v), int(ok.sum())
            if sums is None:
                break
            totals = [math.fsum(p) for p in zip(*(x.tolist() for x in sums))]  # one rounded total per column, as below
            got.append((m.size, gone, totals, size, float(m[ok].min()) if size else math.inf, float(m[ok].max()) if size else -math.inf))
        else:
            for size_, gone, totals, size, low, high in got:
                cells_, blank, n, lo, hi = cells_ + size_, blank + gone, n + size, min(lo, low), max(hi, high)
                parts += totals
            for j in cols:
                del chosen[j]
    for j, spans in chosen.items():
        for a, b in spans:
            s = df.iloc[a:b, j]
            cells_ += b - a
            sealed = same.seal(("stats",), [s]) if b - a > 50_000 else None
            got = same.recall(sealed) or _column_stats(s)
            same.note(sealed, got)
            blank += got[0]
            if got[2]:
                parts.append(got[1])
                n, lo, hi = n + got[2], min(lo, got[3]), max(hi, got[4])
    out = {"count": cells_ - blank, "blank": blank, "sum": None, "mean": None, "min": None, "max": None}
    if n:
        total = math.fsum(parts)
        out.update(sum=_num(total), mean=_num(total / n), min=_num(lo), max=_num(hi))
    return out


def copy_text(df: pd.DataFrame, r0: int, r1: int, c0: int, c1: int, ranges=None) -> str:
    """Tab-separated text of a range, or of several ranges that share the same rows or the same columns."""
    ranges = ranges or [(r0, r1, c0, c1)]
    ranges = [(max(min(a, b), 0), min(max(a, b), len(df) - 1), max(min(c, d), 0), min(max(c, d), df.shape[1] - 1)) for a, b, c, d in ranges]
    if len(ranges) > 1:
        same_rows, same_cols = len({(a, b) for a, b, _, _ in ranges}) == 1, len({(c, d) for _, _, c, d in ranges}) == 1
        if not (same_rows or same_cols):
            raise OpError("Copy works for several selections only when they cover the same rows or the same columns.")
        ranges.sort(key=(lambda r: r[2]) if same_rows else (lambda r: r[0]))
        for p, q in zip(ranges, ranges[1:]):  # overlapping selections would repeat cells
            if (same_rows and q[2] <= p[3]) or (not same_rows and q[0] <= p[1]):
                raise OpError("Copy cannot repeat cells: the selections overlap.")
    cols, n = [], 0
    for a, b, c, d in ranges:
        sub = df.iloc[a: b + 1, c: d + 1]
        n += sub.shape[0] * sub.shape[1]
        if n > MAX_COPY:
            raise OpError("That is too many cells to copy at once (the limit is 1,000,000). Select fewer rows or columns.")
        cols.append([cells(sub.iloc[:, j], None) for j in range(sub.shape[1])])
    if len(ranges) == 1 or len({(a, b) for a, b, _, _ in ranges}) == 1:  # side by side
        flat = [col for part in cols for col in part]
        return "\n".join("\t".join(_tsv(v) for v in r) for r in zip(*flat))
    return "\n".join("\t".join(_tsv(v) for v in r) for part in cols for r in zip(*part))


def _tsv(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return '"' + v.replace('"', '""') + '"' if any(c in v for c in '\t\r\n"') else v
    return str(v)


