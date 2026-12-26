"""The columns table: one row per column with its type, blanks, distinct values, mean, std, min, median, max and spike.

The numbers are exact, over all rows. Columns of numbers are worked out in blocks (many columns at once with numpy), and what
was found for a piece of memory is remembered for as long as that memory lives (same.py), so after an edit of one column only
that one is worked out again. Nothing here touches a session: `columns_table(df, ...)` reads a frame, which never changes, so
it may run without any lock. The cheap numbers come first; the ones that need sorting (distinct, median, spike) may follow a
moment later, and the answer says `ready: false` until everything it shows is there.

Infinite values (`infinite` counts them) are neither blanks nor part of the figures: min, median, max, mean, std and spike are worked out
from the finite values.

`spike` is the largest |x - median| / (interquartile range / 1.349): how far the most extreme value is out, in robust standard
deviations. With an interquartile range of 0 it is blank, unless some value differs from the median: then it is inf.
"""

from __future__ import annotations

import threading
import weakref
from collections import OrderedDict

import numpy as np
import pandas as pd

from . import grid, same

STATS = ("blanks", "infinite", "distinct", "mean", "std", "min", "median", "max", "spike")
FAST = ("blanks", "infinite", "mean", "std", "min", "max")  # worked out first, without sorting
SLOW = ("distinct", "median", "spike")
SORTABLE = ("c", "name", "type", *STATS)
CELLS = 4_000_000  # cells of a block of columns
KEEP = 150_000  # columns whose facts are remembered
WINDOW = 120  # a first screen is worked out at once, up to this many columns


# ---- what is known of one piece of memory ---------------------------------------------------------------------------------

_lock = threading.Lock()
_known: OrderedDict = OrderedDict()  # memory token -> (weak references, same.epoch, facts)


def _recall(token):
    if token is None:
        return None
    with _lock:
        hit = _known.get(token[0])
        if hit is None:
            return None
        refs, epoch, facts = hit
        if epoch != same.epoch or any(r() is None for r in refs):
            del _known[token[0]]
            return None
        _known.move_to_end(token[0])
        return facts


def _note(token, facts: dict):
    if token is None:
        return
    with _lock:
        _known[token[0]] = (token[1], same.epoch, facts)
        _known.move_to_end(token[0])
        while len(_known) > KEEP:
            _known.popitem(last=False)


def forget():
    with _lock:
        _known.clear()


# ---- the numbers of blocks of columns -------------------------------------------------------------------------------------


def _sorted_stats(s: np.ndarray, cnt: np.ndarray, exact: np.ndarray | None = None) -> dict:
    """distinct, median and the quartiles of every row of a sorted block (missing values last); `cnt` counts the others."""
    nc, n = s.shape
    rows = np.arange(nc)
    top = np.maximum(cnt, 1) - 1

    def at(i):
        return s[rows, np.clip(i, 0, n - 1)].astype(np.float64)

    with np.errstate(all="ignore"):
        lo, hi = at((cnt - 1) // 2), at(cnt // 2)
        median = np.where((cnt - 1) // 2 == cnt // 2, lo, (lo + hi) / 2)

        def quantile(p):
            pos = top * p
            i = np.floor(pos).astype(np.int64)
            f = pos - i
            a, b = at(i), at(np.minimum(i + 1, top))
            return np.where(f == 0, a, a + (b - a) * f)

        q1, q3 = quantile(0.25), quantile(0.75)
    pairs = s[:, 1:] != s[:, :-1] if n > 1 else np.zeros((nc, 0), bool)
    if n > 1:
        pairs &= np.arange(n - 1)[None, :] < (cnt - 1)[:, None]
    distinct = (cnt > 0).astype(np.int64) + pairs.sum(1)
    median = np.where(cnt > 0, median, np.nan)
    return {"distinct": distinct, "median": median, "q1": q1, "q3": q3}


def _spike(med, q1, q3, lo, hi, cnt) -> np.ndarray:
    with np.errstate(all="ignore"):
        dev = np.maximum(np.abs(hi - med), np.abs(lo - med))
        iqr = (q3 - q1) / 1.349
        out = np.where(iqr > 0, dev / iqr, np.where(dev > 0, np.inf, np.nan))
    return np.where(cnt > 0, out, np.nan)


def block_stats(a: np.ndarray, slow: bool = True) -> dict:
    """Facts of the columns of `a` (one column per row): float64 with NaN for blanks, or int64. Arrays, one entry per column."""
    nc, n = a.shape
    ints = a.dtype.kind in "iu"
    if n == 0:  # nothing to count
        none = np.full(nc, np.nan)
        return {"blanks": np.zeros(nc, np.int64), "infinite": np.zeros(nc, np.int64), "distinct": np.zeros(nc, np.int64), **{k: none for k in ("mean", "std", "min", "median", "max", "spike")}}
    raw = None
    if ints:
        fa = a.astype(np.float64)
        nan = np.zeros(a.shape, bool)
        cnt = np.full(nc, n)
        out = {"blanks": np.zeros(nc, np.int64), "infinite": np.zeros(nc, np.int64)}
    else:
        nan = np.isnan(a)
        inf = np.isinf(a)
        out = {"blanks": nan.sum(1), "infinite": inf.sum(1)}
        if inf.any():  # the figures come from the finite values only
            raw, was_nan = a, nan
            nan = nan | inf
            a = np.where(inf, np.nan, a)
        fa = a
        cnt = n - nan.sum(1)
    with np.errstate(all="ignore"):
        total = np.where(nan, 0.0, fa).sum(1) if not ints else fa.sum(1)
        mean = np.where(cnt > 0, total / cnt, np.nan)
        dev = fa - mean[:, None]
        if not ints:
            dev = np.where(nan, 0.0, dev)
        var = (dev * dev).sum(1) / (cnt - 1)
        out["mean"] = mean
        out["std"] = np.where(cnt > 1, np.sqrt(var), np.nan)
        if ints:
            lo, hi = a.min(1), a.max(1)
        else:
            lo = np.where(cnt > 0, np.where(nan, np.inf, fa).min(1), np.nan)
            hi = np.where(cnt > 0, np.where(nan, -np.inf, fa).max(1), np.nan)
    out["min"], out["max"] = lo, hi
    if slow:
        s = np.sort(a, axis=1)
        sorted_ = _sorted_stats(s, cnt)
        out["distinct"], out["median"] = sorted_["distinct"], sorted_["median"]
        if raw is not None:  # an infinite value is a value of its own
            rows = np.flatnonzero(np.isinf(raw).any(1))
            out["distinct"] = np.array(out["distinct"])
            out["distinct"][rows] = _sorted_stats(np.sort(raw[rows], axis=1), n - was_nan[rows].sum(1))["distinct"]
        out["spike"] = _spike(sorted_["median"], sorted_["q1"], sorted_["q3"], lo.astype(np.float64), hi.astype(np.float64), cnt)
    return out


def _clean(v):
    """A python number from a numpy one; None for a missing value."""
    if v is None:
        return None
    if isinstance(v, (np.integer, int)) and not isinstance(v, bool):
        return int(v)
    v = float(v)
    return None if v != v else v


def _pairs(stats: dict, k: int, names) -> dict:
    return {n: _clean(stats[n][k]) for n in names if n in stats}


# ---- one column at a time (anything that is not a plain number) -----------------------------------------------------------


def _generic(a, kind: str, slow: bool) -> dict:
    s = pd.Series(a)
    out = {"blanks": int(s.isna().sum())}
    if kind == "date":
        try:
            out["min"], out["max"] = _stamp(s.min()), _stamp(s.max())
        except (TypeError, ValueError):
            pass
    if slow:
        try:
            out["distinct"] = int(s.nunique())
        except TypeError:  # values that cannot be told apart by hash
            out["distinct"] = int(s.astype(str).nunique())
        if kind == "date":
            try:
                out["median"] = _stamp(s.median())
            except (TypeError, ValueError):
                pass
    return out


def _stamp(v):
    return None if v is None or v is pd.NA or v is pd.NaT or v != v else grid.stamp(v)


def _token(a):
    try:
        return same._behind(a)
    except Exception:
        return None


def _kind(a) -> str:
    k = grid.kind_of(a.dtype)
    return k if k is not None else grid.kind(pd.Series(a))


def _numeric(a):
    """(float64 or int64 array, True) when the column goes through the blocks of numbers, else None."""
    if isinstance(a, np.ndarray):
        if a.dtype == np.float64 or a.dtype == np.int64:
            return a
        if a.dtype.kind == "f" or a.dtype.kind in "iu":
            return a.astype(np.float64)
        return None
    if isinstance(a, pd.api.extensions.ExtensionArray) and pd.api.types.is_numeric_dtype(a.dtype) and not pd.api.types.is_bool_dtype(a.dtype) \
            and not pd.api.types.is_complex_dtype(a.dtype):
        try:
            return a.to_numpy(dtype=np.float64, na_value=np.nan)
        except (TypeError, ValueError):
            return None
    return None


# ---- a frame ---------------------------------------------------------------------------------------------------------------


class Frame:
    """What is known of the columns of one version of a sheet. Filled by the first screen, then by a background thread."""

    def __init__(self, df: pd.DataFrame):
        self.arrays = list(df._iter_column_arrays()) if hasattr(df, "_iter_column_arrays") else [df.iloc[:, j].array for j in range(df.shape[1])]
        self.n, self.rows = len(self.arrays), len(df)
        self.names = [grid.label(c) for c in df.columns]
        self.types = np.array([_kind(a) for a in self.arrays], dtype=object)
        self.tokens = [_token(a) for a in self.arrays]
        self.error = None
        self.facts: list = [None] * self.n  # per column: the facts so far
        self.fast = np.zeros(self.n, bool)
        self.slow = np.zeros(self.n, bool)
        self.keys = {s: np.full(self.n, np.nan) for s in STATS}  # to sort by: nan for blank or not known yet
        self.done = threading.Event()
        self.mutex = threading.RLock()
        self.job: threading.Thread | None = None
        self.order: dict = {}
        self.epoch = same.epoch
        for j, t in enumerate(self.tokens):
            known = _recall(t)
            if known is not None:
                self._take(j, known["facts"], known["slow"])

    def _take(self, j: int, facts: dict, slow: bool):
        with self.mutex:
            self.facts[j] = {**(self.facts[j] or {}), **facts}
            for s in STATS:
                v = facts.get(s)
                if v is None:
                    continue
                self.keys[s][j] = self._sortable(v)
            self.fast[j] = True
            self.slow[j] = self.slow[j] or slow

    @staticmethod
    def _sortable(v) -> float:
        if isinstance(v, str):  # a date, written as text
            try:
                return float(pd.Timestamp(v).value)
            except (ValueError, TypeError):
                return np.nan
        return float(v)

    # -- work

    def work(self, cols: list[int], slow: bool):
        """Work out (and remember) the columns that still lack the facts of this phase."""
        need = [j for j in cols if not (self.slow[j] if slow else self.fast[j])]
        if not need:
            return
        plain, rest = [], []
        for j in need:
            x = _numeric(self.arrays[j]) if self.types[j] in ("number",) else None
            (plain if x is not None else rest).append((j, x))
        for kind in ("f", "i"):
            group = [(j, x) for j, x in plain if (x.dtype.kind == "f") == (kind == "f")]
            size = int(np.clip(CELLS // max(self.rows, 1), 1, 2048))
            for i in range(0, len(group), size):
                part = group[i:i + size]
                a = np.empty((len(part), self.rows), dtype=part[0][1].dtype) if part else None
                for r, (_, x) in enumerate(part):
                    a[r] = x
                stats = block_stats(a, slow)
                for r, (j, _) in enumerate(part):
                    self._store(j, _pairs(stats, r, (*FAST, *(SLOW if slow else ()))), slow)
        for j, _ in rest:
            try:
                facts = _generic(self.arrays[j], self.types[j], slow)
            except Exception:
                facts = {}
            self._store(j, facts, slow)

    def _store(self, j: int, facts: dict, slow: bool):
        with self.mutex:
            have = {**(self.facts[j] or {}), **facts}
            sure = bool(slow or self.slow[j])
        _note(self.tokens[j], {"facts": have, "slow": sure})  # remembered before it counts as known
        self._take(j, facts, slow)

    def start(self, first: list[int]):
        """The rest of the columns, in the background: all the cheap numbers, then those that need sorting."""
        with self.mutex:
            if self.job is not None:
                return
            self.job = threading.Thread(target=self._run, args=(first,), daemon=True, name="bamboosheet-columns")
        self.job.start()

    def _run(self, first: list[int]):
        try:
            seen = set(first)
            rest = [j for j in range(self.n) if j not in seen]
            for slow in (False, True):
                self.work(first + rest, slow)
        except Exception as e:  # never worth more than a gap in the table
            self.error = str(e)
        finally:
            self.done.set()

    def complete(self, stat: str | None) -> bool:
        if stat in (None, "c", "name", "type"):
            return True
        with self.mutex:
            return bool(self.slow.all() if stat in SLOW else self.fast.all())

    # -- the table

    def sorted_order(self, sort: str | None, desc: bool, among: np.ndarray) -> np.ndarray:
        if sort in (None, "c"):
            order = among
            return order[::-1] if desc and sort == "c" else order
        if sort in ("name", "type"):
            key = self.order.get(sort)
            if key is None:
                values = [n.casefold() for n in self.names] if sort == "name" else list(self.types)
                key = self.order[sort] = np.argsort(np.array(values, dtype=str), kind="stable")
            rank = np.empty(self.n, np.int64)
            rank[key] = np.arange(self.n)
            k = rank[among]
            return among[np.argsort(-k if desc else k, kind="stable")]
        with self.mutex:
            k = self.keys[sort][among].copy()
        k = np.where(np.isnan(k), np.nan, -k if desc else k)
        return among[np.lexsort((among, k))]  # blank last either way, ties in the order of the sheet


_frames: dict = {}  # id of a DataFrame -> (weak reference to it, what it was made of, its Frame)


def _frame(df: pd.DataFrame) -> Frame:
    mgr = getattr(df, "_mgr", None)
    stamp = (same.epoch, id(mgr), tuple(id(b) for b in getattr(mgr, "blocks", ())), id(df.columns), df.shape)
    key = id(df)
    with _lock:
        have = _frames.get(key)
        if have is not None and have[0]() is df and have[1] == stamp:
            return have[2]
    frame = Frame(df)
    with _lock:
        _frames[key] = (weakref.ref(df, lambda _, k=key: _forget_frame(k)), stamp, frame)
        while len(_frames) > 12:
            _frames.pop(next(iter(_frames)))
    return frame


def _forget_frame(key):
    with _lock:
        have = _frames.get(key)
        if have is not None and have[0]() is None:
            del _frames[key]


def _wait_for(done, seconds: float):
    import time

    end = time.time() + seconds
    while not done() and time.time() < end:
        time.sleep(0.003)


def columns_table(df: pd.DataFrame, sort: str | None = None, desc: bool = False, search: str | None = None, kind: str | None = None,
                  offset: int = 0, limit: int = 50, wait: float = 0.0) -> dict:
    """`{total, all, rows: [{c, name, type, blanks, distinct, mean, std, min, median, max, spike}], ready, sorted}`.
    `sort`: c (the order of the sheet), name, type or one of the numbers; blank values come last. `search`: part of a name.
    `kind`: only columns of this type. With `wait` the call waits that many seconds for what is still being worked out.
    `sorted` says whether the order is the asked one (false while the numbers to sort by are not all there yet: the rows then
    come in the order of the sheet); `ready` that everything shown is there."""
    if sort is not None and sort not in SORTABLE:
        raise ValueError(f"Cannot sort by {sort}.")
    frame = _frame(df)
    among = np.arange(frame.n)
    if kind:
        among = among[frame.types == kind]
    if search:
        needle = str(search).casefold()
        among = np.array([j for j in among if needle in frame.names[j].casefold()], dtype=np.int64)
    offset, limit = max(0, int(offset)), max(0, min(int(limit), 500))
    if not frame.complete(sort):
        _ensure(frame, among[:WINDOW])
        if wait:
            _wait_for(lambda: frame.complete(sort), wait)
    if frame.complete(sort):
        shown = frame.sorted_order(sort, bool(desc), among)[offset:offset + limit]
    else:
        shown = among[offset:offset + limit]
    _ensure(frame, shown)
    if wait and len(shown):
        _wait_for(lambda: bool(frame.slow[shown].all()), wait)
    ready = bool(frame.slow[shown].all() if len(shown) else True) and frame.complete(sort)
    out = []
    for j in shown.tolist():
        f = frame.facts[j] or {}
        out.append({"c": j, "name": frame.names[j], "type": frame.types[j], **{s: _shown(f.get(s)) for s in STATS}})
    return {"total": int(len(among)), "all": frame.n, "rows": out, "ready": ready, "sorted": frame.complete(sort)}


def _ensure(frame: Frame, cols):
    """The columns on show are worked out now (cheap for a screenful); the rest of the sheet is started in the background."""
    cols = [int(j) for j in cols]
    frame.work(cols[:WINDOW], False)
    frame.work(cols[:WINDOW], True)
    frame.start(cols)


def _shown(v):
    return None if v is None else grid.cell(v)


# ---- rules: columns that carry (almost) nothing --------------------------------------------------------------------------

RULES = ("constant", "nearly_constant", "mostly_blank", "correlated")
MAX_CORRELATED = 5000  # number columns up to which pairs are compared
PAIR_CELLS = 60_000_000  # cells of the matrix of numbers pairs are worked out from
BLOCK = 400  # columns compared with all the later ones at a time
MIN_PAIR_ROWS = 5


def _percent(p: float) -> str:
    """53 %, 99.7 %, never 100 % for less than all."""
    q = np.floor(p * 1000) / 10 if p < 1 else 100
    return f"{q:.1f}".rstrip("0").rstrip(".") + " %"


def _top(s: pd.Series) -> tuple:
    """(rows, blank rows, rows of the most common value (a blank counts as a value), that value (None for a blank))."""
    n = len(s)
    if n == 0:
        return 0, 0, 0, None
    try:
        counts = s.value_counts(dropna=False)
    except TypeError:  # cells that cannot be told apart by hash
        counts = s.astype(str).where(s.notna()).value_counts(dropna=False)
    blank = int(s.isna().sum())
    first = counts.index[0]
    top = int(counts.iloc[0])
    return n, blank, top, None if first is None or first is pd.NA or first is pd.NaT or first != first else first


def _shape(s: pd.Series) -> tuple:
    return same.remember(("rule-shape",), s, lambda: _top(s))


def _value_text(v) -> str:
    text = v if isinstance(v, str) else str(grid.cell(v))
    text = text if len(text) <= 30 else text[:29] + "…"
    return f'"{text}"' if isinstance(v, str) else text


def _pairs_above(x: np.ndarray, limit: float, filled: np.ndarray) -> list:
    """[(|r|, i, j)] with i < j for the columns of x (rows x columns, NaN for blank) whose correlation over the rows both have is at
    least `limit`, with at least MIN_PAIR_ROWS such rows and half of the smaller column's filled rows."""
    n, k = x.shape
    ok = ~np.isnan(x)
    full = bool(ok.all())
    mean = np.where(ok, x, 0.0).sum(0) / np.maximum(ok.sum(0), 1)
    z = np.where(ok, x - mean, 0.0)
    m = ok.astype(np.float64)
    z2 = z * z
    found = []
    with np.errstate(all="ignore"):
        sd = np.sqrt(z2.sum(0))
        if full:
            z = z / np.where(sd > 0, sd, np.nan)
        else:
            z = np.where(sd > 0, z / sd, 0.0)
            z2 = z * z
        for i0 in range(0, k, BLOCK):
            i1 = min(i0 + BLOCK, k)
            if full:
                r, cnt = z[:, i0:i1].T @ z[:, i0:], np.full((i1 - i0, k - i0), n)
            else:
                zi, mi, zj, mj = z[:, i0:i1], m[:, i0:i1], z[:, i0:], m[:, i0:]
                cnt = mi.T @ mj
                sx, sy = zi.T @ mj, mi.T @ zj
                s2x, s2y = z2[:, i0:i1].T @ mj, mi.T @ z2[:, i0:]
                vx, vy = s2x - sx * sx / cnt, s2y - sy * sy / cnt
                r = (zi.T @ zj - sx * sy / cnt) / np.sqrt(vx * vy)
                r = np.where((vx > 1e-12 * np.maximum(s2x, 1e-30)) & (vy > 1e-12 * np.maximum(s2y, 1e-30)), r, np.nan)
            low = np.minimum(filled[i0:i1, None], filled[None, i0:])
            hit = (np.abs(r) >= limit - 1e-12) & (cnt >= np.maximum(MIN_PAIR_ROWS, 0.5 * low))
            hit &= np.arange(i0, k)[None, :] > np.arange(i0, i1)[:, None]  # each pair once
            for a, b in zip(*np.nonzero(hit)):
                found.append((float(abs(r[a, b])), i0 + int(a), i0 + int(b)))
    return found


def _correlated(df: pd.DataFrame, limit: float, names: list, kinds) -> tuple[list, str | None]:
    cols = [j for j in range(df.shape[1]) if kinds[j] == "number"]
    if len(cols) < 2:
        return [], None
    if len(cols) > MAX_CORRELATED:
        return [], (f"The sheet has {len(cols):,} number columns; pairs are only compared up to {MAX_CORRELATED:,}. "
                    "Look at a part of the columns.")
    series = [df.iloc[:, j] for j in cols]
    sealed = same.seal(("rule-correlated", limit), series)
    got = same.recall(sealed)
    if got is not None:
        return copy_of(got)
    rows = len(df)
    use = min(rows, max(2000, PAIR_CELLS // len(cols)))
    at = np.linspace(0, rows - 1, use).astype(np.int64) if use < rows else None
    x = np.empty((use, len(cols)), dtype=np.float64)
    for c, s in enumerate(series):
        a = _numeric(s.array)
        a = np.asarray(a if a is not None else pd.to_numeric(s, errors="coerce"), dtype=np.float64)
        a = a if at is None else a[at]
        x[:, c] = np.where(np.isfinite(a), a, np.nan)
    filled = (~np.isnan(x)).sum(0)
    pairs = sorted(_pairs_above(x, limit, filled), key=lambda t: (-t[0], t[1], t[2]))
    gone: dict = {}
    for r, i, j in pairs:
        if i in gone or j in gone:
            continue
        keep, drop = (i, j) if filled[i] >= filled[j] else (j, i)  # the more complete one stays, a tie: the first
        gone[drop] = (keep, r)
    out = []
    for drop in sorted(gone):
        keep, r = gone[drop]
        c, p = cols[drop], cols[keep]
        why = f'r = {r:.3f} with "{names[p]}"' + ("; this one has more blanks" if filled[keep] > filled[drop] else "; they are as complete, this one comes later")
        out.append({"c": c, "name": names[c], "why": why, "partner": p})
    note = f"Worked out on {use:,} of {rows:,} rows, spread over the sheet." if use < rows else None
    same.note(sealed, (out, note))
    return copy_of((out, note))


def copy_of(pair: tuple) -> tuple:
    return [dict(x) for x in pair[0]], pair[1]


def columns_rule(df: pd.DataFrame, rule: str, share: float = 0.995, blank: float = 0.5, corr: float = 0.98) -> dict:
    """`{cols: [{c, name, why}], note?}`: the columns a rule would take away, in the order of the sheet.
    constant: every row has the same value (an empty column too). nearly_constant: one value (a blank is a value) in at least `share` of
    the rows, but not all. mostly_blank: at least `blank` of the rows are blank. correlated: of two number columns that follow each other
    (|r| >= `corr` over the rows both have filled) the one with more blanks, a tie the later one (`partner` is the column that stays)."""
    if rule not in RULES:
        raise ValueError(f"The rule must be one of {', '.join(RULES)}.")
    for name, v in (("share", share), ("blank", blank), ("corr", corr)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1:
            raise ValueError(f'"{name}" must be a number above 0 and up to 1.')
    names = [grid.label(c) for c in df.columns]
    rows = len(df)
    if rule == "correlated":
        kinds = [_kind(df.iloc[:, j].array) for j in range(df.shape[1])]
        found, note = _correlated(df, float(corr), names, kinds)
        return {"cols": found, **({"note": note} if note else {})}
    out = []
    for j in range(df.shape[1] if rows else 0):
        n, nblank, top, value = _shape(df.iloc[:, j])
        if rule == "constant" and top == n:
            out.append({"c": j, "name": names[j], "why": "Every row is blank" if nblank == n else f"Every row is {_value_text(value)}"})
        elif rule == "nearly_constant" and top < n and top >= share * n:
            out.append({"c": j, "name": names[j], "why": f"{'Blank' if value is None else _value_text(value)} in {_percent(top / n)} of the rows"})
        elif rule == "mostly_blank" and nblank and nblank >= blank * n:
            out.append({"c": j, "name": names[j], "why": f"{_percent(nblank / n)} blank"})
    return {"cols": out}
