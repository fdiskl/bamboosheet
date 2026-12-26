"""Shared pieces for everything that writes pandas code."""

from __future__ import annotations

import builtins
import datetime as dt
import json
import keyword
import math
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
import pandas as pd


class OpError(ValueError):
    """A problem the user can fix. The message is shown as is."""


@dataclass(frozen=True)
class Generated:
    label: str
    code: str
    select: str | None = None  # sheet to show afterwards
    merge: str | None = None  # consecutive steps with the same key are folded together
    formula: tuple[str, str] | None = None  # (column label as text, formula text) for formula columns
    notice: str | None = None  # a plain-words remark for the user, e.g. an edit changed the type of a column
    log_hint: list[str] | None = None  # charts: the axes ("x", "y") that are linear but would read better logarithmic
    sample: dict | None = None  # charts: {"shown": 50000, "of": 1200000, "offer": "density"} when a scatter chart draws a sample of the rows
    offer: dict | None = None  # machine-readable help for the notice: {"kind", "label", "op", "params", "cells"}; see ops.decimal_comma_offer
    drawn: str | None = None  # charts: one plain sentence on what is really drawn ("Every row: 86 points. 2 rows without a time are left out: Tare, x-axis.")


def lit(value) -> str:
    """Python source for a scalar, tuple or list. Raises OpError if there is none."""
    if value is None:
        return "None"
    if isinstance(value, str):
        text = json.dumps(str(value), ensure_ascii=False)
        # Lone surrogates cannot be written to a UTF-8 script.
        return re.sub("[\ud800-\udfff]", lambda m: f"\\u{ord(m[0]):04x}", text)
    if isinstance(value, (bool, np.bool_)):
        return repr(bool(value))
    if isinstance(value, tuple):
        inner = ", ".join(lit(v) for v in value)
        return f"({inner},)" if len(value) == 1 else f"({inner})"
    if isinstance(value, (list, np.ndarray, pd.Index)):
        return "[" + ", ".join(lit(v) for v in value) + "]"
    if value is pd.NaT:
        return "pd.NaT"
    if value is pd.NA:
        return "pd.NA"
    if isinstance(value, pd.Timestamp):
        if value.tz is None:
            return f'pd.Timestamp("{value.isoformat()}")'
        if isinstance(value.tz, dt.timezone):
            return f"pd.Timestamp({lit(value.isoformat())})"
        return f"pd.Timestamp({lit(value.isoformat())}).tz_convert({lit(str(value.tz))})"
    if isinstance(value, dt.datetime):
        return lit(pd.Timestamp(value))
    if isinstance(value, dt.date):
        return f'pd.Timestamp("{value.isoformat()}")'
    if isinstance(value, (pd.Timedelta, dt.timedelta)):
        return f'pd.Timedelta("{pd.Timedelta(value)}")'
    if isinstance(value, np.datetime64):
        return "pd.NaT" if pd.isna(value) else lit(pd.Timestamp(value))
    if isinstance(value, np.timedelta64):
        return "pd.NaT" if pd.isna(value) else lit(pd.Timedelta(value))
    if isinstance(value, np.generic):
        return lit(value.item())
    if isinstance(value, int):
        return repr(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "np.nan"
        if math.isinf(value):
            return "np.inf" if value > 0 else "-np.inf"
        return repr(value)
    raise OpError(f"Cannot write {type(value).__name__} value {value!r} as code.")


_RESERVED = set(keyword.kwlist) | set(dir(builtins)) | {"pd", "np", "plt", "fig", "ax", "data"}


def _nfkc(name: str) -> str:
    return unicodedata.normalize("NFKC", name)


def ident(text: str, fallback: str = "sheet") -> str:
    """Turn any text into a safe variable name: 'Sales 2024.csv' -> 'Sales_2024_csv'.
    Python writes every name in NFKC form (`µm` is remembered as `μm`), so the name returned is already in that form."""
    name = str(text)
    for _ in range(3):  # normalising can bring in characters that are no word characters ("½" -> "1⁄2"), so until it is stable
        name = re.sub(r"\W+", "_", _nfkc(name)).strip("_")
        if _nfkc(name) == name:
            break
    if not name:
        name = fallback
    if name[0].isdigit():
        name = f"{fallback}_{name}"
    if not name.isidentifier() or _nfkc(name) != name:
        name = fallback
    return f"{name}_" if name in _RESERVED else name


def unique_name(text: str, taken: Iterable[str], fallback: str = "sheet") -> str:
    """Like ident(), but adds _2, _3... until the name is free."""
    base = ident(text, fallback)
    taken = {_nfkc(str(t)) for t in taken}
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name
