"""Facts about columns, remembered as long as the very same data is there.

With copy-on-write an untouched column of the next version of a sheet is the same piece of memory, and a changed column is
always a new one. So "this memory, still alive" names a content, and what was worked out for it once (its profile, that a
formula gives exactly this column) holds for every version of the sheet that shares it.

Two things break that rule, and both are handled here: code written by the user can write into the memory itself
(`sales["a"].array[0] = 1`), so everything is forgotten whenever such code ran (`clear`); and frames handed to a Python
program or received from one may be written to at any moment, so their memory is never trusted (`expose`).
"""

from __future__ import annotations

import copy
import re
import threading
import types
import weakref
from collections import OrderedDict

import numpy as np
import pandas as pd

KEEP = 4000  # facts; most are a few numbers, or the short lists of a profile
BYTES = 64_000_000  # for the bigger ones, which give their size

_lock = threading.Lock()
_facts: OrderedDict = OrderedDict()  # key -> (weak references to the memory it speaks of, value, size)
_held = 0
_exposed: dict = {}  # id of an array -> weak reference to it
_MISS = object()
epoch = 0  # goes up with every clear(): what was seen before that cannot be trusted


def _root(a: np.ndarray) -> np.ndarray:
    while isinstance(a.base, np.ndarray):
        a = a.base
    return a


def _array(a: np.ndarray):
    root = _root(a)
    seen = _exposed.get(id(root))
    if seen is not None and seen() is root:
        return None
    return (id(root), a.__array_interface__["data"][0], a.shape, a.strides, a.dtype.str), (weakref.ref(root),)


def token(s) -> tuple | None:
    """(key, weak references) of the memory behind a Series or an Index, or None when it cannot be told or trusted."""
    if isinstance(s, pd.RangeIndex):
        return ("range", s.start, s.stop, s.step), ()
    if isinstance(s, pd.MultiIndex):
        return None
    return _behind(s._values)


def _behind(v) -> tuple | None:
    if isinstance(v, np.ndarray):
        return _array(v)
    arrow = getattr(v, "_pa_array", None)
    if arrow is not None:  # Arrow data is immutable, a change puts another object here
        return ("arrow", id(arrow), repr(v.dtype)), (weakref.ref(arrow),)
    if isinstance(v, pd.Categorical):
        codes, cats = _array(v._codes), v.dtype.categories
        return codes and (("cat", codes[0], id(cats), v.dtype.ordered), (*codes[1], weakref.ref(cats)))
    parts = [getattr(v, k, None) for k in (("_data", "_mask") if hasattr(v, "_mask") else ("_ndarray",))]
    if not all(isinstance(p, np.ndarray) for p in parts):
        return None
    tokens = [_array(p) for p in parts]
    if None in tokens:
        return None
    return (repr(v.dtype), *(t[0] for t in tokens)), tuple(r for t in tokens for r in t[1])


def seal(what: tuple, series) -> tuple | None:
    """One token for a statement `what` about several columns, or None when one of them has none."""
    tokens = [token(s) for s in series]
    if None in tokens:
        return None
    return (*what, *(t[0] for t in tokens)), tuple(r for t in tokens for r in t[1])


def recall(sealed: tuple | None, default=None):
    if sealed is None:
        return default
    with _lock:
        refs, value, _ = _facts.get(sealed[0], ((), _MISS, 0))
        if value is _MISS:
            return default
        if any(r() is None for r in refs):  # that memory is gone; the same address may hold something else now
            _drop(sealed[0])
            return default
        _facts.move_to_end(sealed[0])
        return value


def _drop(key):
    global _held
    _held -= _facts.pop(key)[2]


def note(sealed: tuple | None, value, size: int = 0):
    global _held
    if sealed is None or size > BYTES // 2:
        return
    with _lock:
        if sealed[0] in _facts:
            _drop(sealed[0])
        _facts[sealed[0]] = (sealed[1], value, size)
        _held += size
        while len(_facts) > KEEP or _held > BYTES:
            _drop(next(iter(_facts)))


def remember(what: tuple, s: pd.Series, work):
    """work(), or what it gave before for exactly this data. The caller may change what it gets."""
    sealed = seal(what, [s])
    value = recall(sealed, _MISS)
    if value is _MISS:
        value = work()
        note(sealed, copy.deepcopy(value))
        return value
    return copy.deepcopy(value)


def clear():
    """Forget everything: code we did not write ran and may have changed data in place."""
    global _held, epoch
    with _lock:
        _facts.clear()
        _held = 0
        epoch += 1


_WRITES = re.compile(r"\b(array|flags|setflags|base|ctypes|memoryview|_values|_mgr|_data|_ndarray|_pa_array|__array_interface__)\b")


def part(ns: dict, code: str):
    """Before code that may write into the memory of a column runs: give it sheets of its own, so that the earlier versions of
    the sheets (undo, the timeline) are not changed with them."""
    if _WRITES.search(code) or any(isinstance(f, types.FunctionType) and _WRITES.search(" ".join(f.__code__.co_names)) for f in ns.values()):
        for k, v in ns.items():
            if isinstance(v, (pd.DataFrame, pd.Series)):
                ns[k] = v.copy()


def expose(frames):
    """Never trust the memory of these frames again: someone outside holds them too."""
    with _lock:
        for k in [k for k, r in _exposed.items() if r() is None]:
            del _exposed[k]
        for df in frames:
            if not isinstance(df, pd.DataFrame):
                continue
            index = [] if isinstance(df.index, (pd.RangeIndex, pd.MultiIndex)) else [df.index._values]
            for v in [blk.values for blk in df._mgr.blocks] + index:
                for a in (v, *(getattr(v, k, None) for k in ("_ndarray", "_data", "_mask", "_codes"))):
                    if isinstance(a, np.ndarray):
                        root = _root(a)
                        _exposed[id(root)] = weakref.ref(root)


def known(a, b) -> bool:
    """The two Series or Indexes stand on the same memory."""
    x, y = token(a), token(b)
    return x is not None and y is not None and x[0] == y[0]


def _addresses(df: pd.DataFrame, names: dict) -> np.ndarray:
    """Per column three numbers that name the memory it stands on, all 0 when that cannot be told or trusted."""
    out = np.zeros((df.shape[1], 3), dtype="int64")
    for blk in df._mgr.blocks:
        at, v = blk.mgr_locs.as_array, blk.values
        got = _behind(v)
        if got is None:
            continue
        if isinstance(v, np.ndarray):
            out[at, 0] = v.__array_interface__["data"][0] + np.arange(len(at)) * v.strides[0]
            out[at, 1], out[at, 2] = v.strides[1] if v.shape[1] > 1 else 0, names.setdefault(v.dtype.str, len(names) + 1)
        elif len(at) == 1:
            out[at, 2] = names.setdefault(got[0], len(names) + 1)
        else:  # dates kept together
            for k, i in enumerate(at):
                one = _behind(v[k])
                out[i, 2] = names.setdefault(one[0], len(names) + 1) if one else 0
    return out


def shared(a: pd.DataFrame, b: pd.DataFrame, at: np.ndarray) -> np.ndarray:
    """True for each column of b that stands on the same memory as column at[i] of a. Both have the same rows."""
    try:
        names: dict = {}
        x, y = _addresses(a, names), _addresses(b, names)
        return (x[at] == y).all(axis=1) & (y[:, 2] != 0) if len(x) else np.zeros(b.shape[1], dtype=bool)
    except AttributeError:  # pandas moved its insides
        return np.array([i >= 0 and known(a.iloc[:, i], b.iloc[:, j]) for j, i in enumerate(at)], dtype=bool)


def equal(a: pd.Series, b: pd.Series) -> bool:
    """a.equals(b), but at once for shared memory and with a stop at the first difference."""
    if len(a) != len(b) or a.dtype != b.dtype:
        return False
    if a.index is not b.index and not a.index.equals(b.index):
        return False
    x, y = a._values, b._values
    if getattr(x, "_pa_array", None) is not None and getattr(y, "_pa_array", None) is not None:
        if x._pa_array is y._pa_array:
            return True
        if x._pa_array.type == y._pa_array.type and pd.api.types.is_string_dtype(a.dtype):
            return x._pa_array.equals(y._pa_array)
        return a.equals(b)
    if a.dtype.kind in "mM":
        x, y = getattr(x, "_ndarray", x).view("i8"), getattr(y, "_ndarray", y).view("i8")
    if not (isinstance(x, np.ndarray) and isinstance(y, np.ndarray) and x.dtype.kind in "iufb"):
        return a.equals(b)
    if x.__array_interface__["data"][0] == y.__array_interface__["data"][0] and x.strides == y.strides:
        return True
    for i in range(0, len(x), 65536):
        l, r = x[i: i + 65536], y[i: i + 65536]
        same = l == r
        if not same.all() and not (x.dtype.kind == "f" and np.isnan(l[~same]).all() and np.isnan(r[~same]).all()):
            return False
    return True


def differing(a: pd.DataFrame, b: pd.DataFrame) -> np.ndarray:
    """True for each position whose column is not the same in both frames, which have equal rows and the same number of
    columns. Columns kept together in one array are compared together: a sheet may have tens of thousands."""
    out = np.zeros(b.shape[1], dtype=bool)
    try:
        nos, locs = a._mgr.blknos, a._mgr.blklocs
        for blk in b._mgr.blocks:
            at = blk.mgr_locs.as_array
            old = a._mgr.blocks[nos[at[0]]] if len(at) == 1 or (nos[at] == nos[at[0]]).all() else None
            if old is None or not (isinstance(old.values, np.ndarray) and old.dtype == blk.dtype and blk.dtype.kind in "iufb"):
                out[at] = [not equal(a.iloc[:, j], b.iloc[:, j]) for j in at]
                continue
            x, y, rows = old.values, blk.values, locs[at]
            if x.__array_interface__["data"][0] == y.__array_interface__["data"][0] and x.strides == y.strides and (rows == np.arange(len(at))).all():
                continue
            for i in range(0, len(at), 256):
                l, r = x[rows[i: i + 256]], y[i: i + 256]
                out[at[i: i + 256]] = ~((l == r) | ((l != l) & (r != r))).all(axis=1)
    except AttributeError:  # pandas moved its insides
        out[:] = [not equal(a.iloc[:, j], b.iloc[:, j]) for j in range(b.shape[1])]
    return out


def equal_frames(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    """a.equals(b), column by column."""
    return a is b or (a.shape == b.shape and a.columns.equals(b.columns) and (a.index is b.index or a.index.equals(b.index))
                      and not differing(a, b).any())
