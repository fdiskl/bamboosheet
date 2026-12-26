"""Messy files: what a person would fix first, found from the data and offered, never applied by itself.

`suggest(df)` gives up to five things to do (text that is numbers, money, percents or dates, yes/no columns, spaces, empty rows or
columns, repeated rows, spellings that differ only in case and spaces). Each one is found from a sample and checked on all rows
before it is offered, and carries the op and params that do it, and a few examples of what would change.
`similar_groups(series)` finds values that mean the same thing written differently.
Pure functions on a frame: nothing is changed, nothing is remembered.
"""

from __future__ import annotations

import copy
import difflib
import re
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

from . import same
from .ops import _FALSE, _TRUE, parse_number

LIMIT = 5  # suggestions at most
INF_CELLS = 40_000_000  # cells of number columns looked at for infinite values
SAMPLE = 2000
CHECK = 200_000  # distinct texts looked at when a sample did not say no
MAX_TEXT_COLUMNS = 60  # text columns looked at
CLOSE_LIMIT = 5000  # distinct values up to which close spellings are looked for
CLOSE = 0.88  # how alike (difflib ratio) two spellings must be
CLOSE_SHORT = 0.85  # for words of 3 to 5 letters, which then differ by one missing or extra letter ("Wst", "West"); a changed letter ("Mars", "Marc") is a different word
CELLS = 30_000_000  # frames bigger than this are not searched for repeated rows

_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")
_DMY = re.compile(r"(\d{1,2})([./-])(\d{1,2})\2(\d{4})(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")
_NAMED = re.compile(r"(?=.*\d)(?=.*\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b)[\w ,.:/-]+", re.I)
_MONEY = re.compile(r"[$€£¥]")


def _texts(s: pd.Series) -> pd.Series | None:
    """The filled cells of a column of text; None when it holds something else (numbers, dates, mixed objects)."""
    if not (pd.api.types.is_object_dtype(s.dtype) or pd.api.types.is_string_dtype(s.dtype)) or isinstance(s.dtype, pd.CategoricalDtype):
        return None
    vals = s.dropna()
    if not len(vals):
        return None
    if pd.api.types.is_object_dtype(s.dtype) and not vals.map(type).eq(str).all():
        return None
    return vals.astype(str)


def _spread(values: np.ndarray, n: int) -> np.ndarray:
    return values if len(values) <= n else values[np.linspace(0, len(values) - 1, n).astype(int)]


def _distinct(vals: pd.Series, cap: int = CHECK) -> np.ndarray:
    u = pd.unique(vals.to_numpy())
    return _spread(u, cap)


def _code_like(u) -> bool:
    """Digits that name something (007, a long id), not an amount."""
    plain = [x.strip() for x in u]
    return all(x.isdigit() for x in plain) and (any(len(x) > 1 and x[0] == "0" for x in plain) or max(map(len, plain)) >= 16)


# ---- the finders. Each takes the filled cells of a column and returns what it found, or None ------------------------------


def _numbers(vals: pd.Series):
    head = _spread(pd.unique(vals.to_numpy()), SAMPLE)
    if sum(parse_number(x) is not None for x in head) < 0.9 * len(head):
        return None
    u = _distinct(vals)
    if any(parse_number(x) is None for x in u) or _code_like(u):
        return None
    if all(re.fullmatch(r"\s*\d+\s*", x) for x in u) and False:
        return None
    kind = "money" if any(_MONEY.search(x) for x in u) else "percent" if any(x.strip().endswith("%") for x in u) else "numbers"
    return {"kind": kind, "examples": [(x, parse_number(x)) for x in _varied(u, lambda x: re.sub(r"\d", "9", x))]}


def _varied(u, shape, n: int = 3) -> list:
    """Examples that look different from each other, the odd ones first (a value with a sign, symbol or space)."""
    seen, out = set(), []
    for x in sorted(u, key=lambda x: (-sum(not c.isalnum() for c in x), len(x)))[:200]:
        k = shape(x)
        if k not in seen:
            seen.add(k)
            out.append(x)
        if len(out) == n:
            break
    return out


def _dates(vals: pd.Series):
    head = _spread(pd.unique(vals.to_numpy()), SAMPLE)
    iso = [bool(_ISO.fullmatch(x.strip())) for x in head]
    dmy = [_DMY.fullmatch(x.strip()) for x in head]
    named = [bool(_NAMED.fullmatch(x.strip())) for x in head]
    if sum(a or bool(b) or c for a, b, c in zip(iso, dmy, named)) < 0.9 * len(head):
        return None
    u = _distinct(vals)
    stripped = [x.strip() for x in u]
    found = [_DMY.fullmatch(x) for x in stripped]
    n_iso, n_dmy = sum(bool(_ISO.fullmatch(x)) for x in stripped), sum(m is not None for m in found)
    n_named = sum(bool(_NAMED.fullmatch(x)) and not _ISO.fullmatch(x) and m is None for x, m in zip(stripped, found))
    if n_iso + n_dmy + n_named != len(u) or (n_dmy and n_iso):
        return None  # something else is in the column, or two ways of writing dates are mixed
    day_first, ambiguous, strict_fmt = None, False, None
    if n_dmy:
        seps = {m[2] for m in found if m}
        if len(seps) > 1:
            return None
        sep = next(iter(seps))
        first = any(int(m[1]) > 12 for m in found if m)
        second = any(int(m[3]) > 12 for m in found if m)
        if first and second:
            return None
        if sep == "/":
            day_first = True if first else False if second else None
            ambiguous = day_first is None
        else:
            day_first = False if second and not first else True
        if not n_named:
            strict_fmt = f"%d{sep}%m{sep}%Y" if (day_first is not False) else f"%m{sep}%d{sep}%Y"
    try:
        if strict_fmt is not None:
            got = pd.to_datetime(pd.Series(stripped), format=strict_fmt, errors="coerce")
        else:
            got = pd.to_datetime(pd.Series(stripped), format="mixed", dayfirst=bool(day_first), errors="coerce")
    except (ValueError, TypeError):
        return None
    if got.isna().any():
        return None
    pairs = list(zip(u, got))
    examples = [(x, t.strftime("%Y-%m-%d %H:%M:%S") if (t.hour or t.minute or t.second) else t.strftime("%Y-%m-%d")) for x, t in
                _spreadpairs(pairs)]
    return {"kind": "date", "day_first": day_first, "ambiguous": ambiguous, "examples": examples}


def _spreadpairs(pairs, n: int = 3):
    return [pairs[i] for i in sorted({0, len(pairs) // 2, len(pairs) - 1})][:n]


def _yesno(vals: pd.Series):
    u = {x.strip().lower() for x in _distinct(vals, 1000)}
    if len(u) > 6 or u <= {"0", "1"} or not (u & _TRUE) or not (u & _FALSE) or not u <= (_TRUE | _FALSE):
        return None
    if u & {"0", "1"} and not u & {"yes", "no", "y", "n", "true", "false", "on", "off"}:
        return None
    return {"kind": "yesno", "examples": [(x, x.strip().lower() in _TRUE) for x in sorted({x for x in _distinct(vals, 1000)}, key=str.lower)[:3]]}


def _spaces(vals: pd.Series):
    ends = vals[vals != vals.str.strip()]
    inside = vals[vals.str.contains(r"\S\s{2,}\S", regex=True)]
    return {"ends": ends, "inside": inside}


# ---- all of it --------------------------------------------------------------------------------------------------------------

_ORDER = ("numbers", "money", "percent", "infinite", "date", "yesno", "spaces", "names", "empty_columns", "empty_rows", "total_row", "duplicates", "spelling")


def _column(s: pd.Series) -> dict | None:
    """What is wrong with one column of text (found once for as long as the column's memory lives), or None when it is not text."""
    vals = _texts(s)
    if vals is None:
        return None
    hit = _numbers(vals) or _dates(vals) or _yesno(vals)
    if hit:
        return {"hit": hit}
    out = {}
    sp = _spaces(vals)
    if len(sp["ends"]):
        out["spaces"] = {"how": "trim", "bad": sp["ends"].head(3).tolist()}
    elif len(sp["inside"]):
        out["spaces"] = {"how": "tidy", "bad": sp["inside"].head(3).tolist()}
    if 1 < vals.nunique() <= CLOSE_LIMIT:
        groups = similar_groups(vals, close=False)
        if groups:
            out["groups"] = groups
    return out


def _whole(df: pd.DataFrame) -> dict:
    """Empty columns, empty rows and rows that repeat an earlier one (not counting the empty ones), remembered for this very data."""
    sealed = same.seal(("messy_rows",), [df.iloc[:, j] for j in range(min(df.shape[1], 2000))]) if df.shape[1] <= 2000 else None
    got = same.recall(sealed)
    if got is None:
        filled = df.notna()
        got = {"empty_cols": [j for j, ok in enumerate(filled.any(axis=0).tolist()) if not ok], "blank_rows": 0, "repeated": 0}
        if df.shape[0] * df.shape[1] <= CELLS:
            got["blank_rows"] = int((~filled.any(axis=1)).sum())
            try:
                repeated = int(df.duplicated().sum())
            except TypeError:  # cells that cannot be compared
                repeated = 0
            got["repeated"] = max(0, repeated - max(got["blank_rows"] - 1, 0))  # the empty rows are said once, in their own offer
        same.note(sealed, got)
    return copy.deepcopy(got)


_COMMA = {"decimal": ",", "thousands": "."}  # 1.234,50


def _total_row(df: pd.DataFrame):
    """(row position, its label) when the last row that holds anything is a total: a text such as "Total" or "Summe" in one of its cells
    and a number beside it (numbers written as text count, "1,234.50"). The other cells may be blank, as the footer of an export is;
    rows that are completely empty after it are not looked at. A total laid under the data is counted in by sums, charts, filters,
    groups and pivot tables: better out."""
    from .charts import TOTAL_NAME

    n = len(df)
    if n < 3 or not df.shape[1]:
        return None
    last = n - 1
    tail = df.iloc[max(0, n - 20):]  # a few empty lines can end a file, not hundreds
    filled = tail.notna().any(axis=1).to_numpy()
    if not filled.any():
        return None
    last = n - len(tail) + int(np.flatnonzero(filled)[-1])
    if last < 2:
        return None
    row = df.iloc[last]
    label = next((v.strip().rstrip(":") for v in row if isinstance(v, str) and TOTAL_NAME.fullmatch(v.strip().rstrip(":"))), None)
    if not label:
        return None
    numbers = sum((isinstance(v, (int, float, np.number)) and not isinstance(v, bool) and v == v)
                  or (isinstance(v, str) and (parse_number(v) is not None or parse_number(v, _COMMA) is not None)) for v in row)
    return (last, label) if numbers else None


def suggest(df: pd.DataFrame, skip=()) -> list[dict]:
    """Up to five `{id, text, op, params, examples}`; `skip`: ids the person has dismissed. `examples` are [{from, to}]."""
    skip = set(skip or ())
    found: dict[str, list] = defaultdict(list)
    names = [str(c) for c in df.columns]
    checked = 0
    for j in range(df.shape[1]):
        if checked >= MAX_TEXT_COLUMNS:
            break
        s = df.iloc[:, j]
        if not (pd.api.types.is_object_dtype(s.dtype) or pd.api.types.is_string_dtype(s.dtype)) or isinstance(s.dtype, pd.CategoricalDtype):
            continue
        got = same.remember(("messy",), s, lambda s=s: _column(s))
        if got is None:
            continue
        checked += 1
        if "hit" in got:
            found[got["hit"]["kind"]].append((j, got["hit"]))
            continue
        if "spaces" in got:
            found["spaces"].append((j, {"how": got["spaces"]["how"], "bad": pd.Series(got["spaces"]["bad"])}))
        if "groups" in got:
            found["spelling"].append((j, {"groups": got["groups"]}))
    seen = 0
    for j in range(df.shape[1]):
        s = df.iloc[:, j]
        if s.dtype.kind != "f" or seen >= INF_CELLS:
            continue
        seen += len(s)
        n = same.remember(("messy-inf",), s, lambda s=s: int(np.isinf(s.to_numpy(dtype="float64", na_value=np.nan)).sum()))
        if n:
            found["infinite"].append((j, {"n": n}))
    if any(n != n.strip() or "  " in n for n in names):
        found["names"].append((None, {}))
    if df.shape[1] and len(df):
        whole = _whole(df)
        if whole["empty_cols"]:
            found["empty_columns"].append((whole["empty_cols"], {}))
        if whole["blank_rows"]:
            found["empty_rows"].append((whole["blank_rows"], {}))
        if whole["repeated"]:
            found["duplicates"].append((whole["repeated"], {}))
        last = _total_row(df)
        if last:
            found["total_row"].append(last)
    out: list[dict] = []
    for kind in _ORDER:
        items = found.get(kind)
        if not items:
            continue
        for s in _make(kind, items, names):
            if s["id"] not in skip:
                out.append(s)
    return out[:LIMIT]


def _ex(pairs) -> list[dict]:
    """Examples as {from, to}, each one once (two columns often hold the same text)."""
    out = [{"from": a, "to": b if isinstance(b, str) else _plain(b)} for a, b in pairs]
    return [e for i, e in enumerate(out) if e not in out[:i]]


def _plain(v) -> str:
    return "true" if v is True else "false" if v is False else str(v)


def _list(cols: list, names: list, n: int = 3) -> str:
    shown = [f"“{names[j]}”" for j in cols[:n]]
    return ", ".join(shown) + (f" and {len(cols) - n} more column{'s' if len(cols) - n > 1 else ''}" if len(cols) > n else "")


def _make(kind: str, items: list, names: list) -> list[dict]:
    cols = [j for j, _ in items if isinstance(j, int)]
    if kind in ("numbers", "money", "percent"):
        what = {"numbers": "numbers", "money": "amounts of money", "percent": "percents"}[kind]
        ex = [e for _, h in items for e in h["examples"]]
        return [{"id": f"{kind}:{','.join(map(str, cols))}", "op": "change_type", "params": {"cols": cols, "to": "number"},
                 "text": f"{_list(cols, names)} {'holds' if len(cols) == 1 else 'hold'} {what} written as text. Turn {'it' if len(cols) == 1 else 'them'} into numbers.",
                 "examples": _ex(ex)[:3]}]
    if kind == "infinite":
        out = []
        for j, h in items[:3]:
            name = names[j].replace("]", "]]")
            n = h["n"]
            out.append({"id": f"infinite:{j}", "op": "set_column", "params": {"col": j, "formula": f"=IF(ABS([{name}])<1E308, [{name}], BLANK())"},
                        "text": f"“{names[j]}” holds {n:,} infinite {'value' if n == 1 else 'values'} (a division by zero, perhaps), which spoil averages and "
                                f"charts. Make {'it' if n == 1 else 'them'} blank.",
                        "examples": [{"from": "inf", "to": "(blank)"}]})
        return out
    if kind == "date":
        out = []
        for flag in (True, False, "iso", "?"):  # day first, month first, written year first (no doubt), could be either
            sel = [(j, h) for j, h in items if (h["day_first"] if not h["ambiguous"] else "?") == flag or (flag == "iso" and h["day_first"] is None and not h["ambiguous"])]
            if not sel:
                continue
            cs = [j for j, _ in sel]
            params = {"cols": cs, "to": "date", **({"day_first": flag} if isinstance(flag, bool) else {})}
            ex = [e for _, h in sel for e in h["examples"]]
            text = f"{_list(cs, names)} {'holds' if len(cs) == 1 else 'hold'} dates written as text. Turn {'it' if len(cs) == 1 else 'them'} into dates."
            s = {"id": f"date:{','.join(map(str, cs))}", "op": "change_type", "params": params, "text": text, "examples": _ex(ex)[:3]}
            if flag == "?":
                s["text"] = (f"{_list(cs, names)} {'holds' if len(cs) == 1 else 'hold'} dates such as {ex[0][0]}. They could be day first or month first, "
                             "so choose which.")
                s["ambiguous"] = True
                s["choices"] = [{"label": "Day first", "params": {**params, "day_first": True}},
                                {"label": "Month first", "params": {**params, "day_first": False}}]
            out.append(s)
        return out
    if kind == "yesno":
        ex = [e for _, h in items for e in h["examples"]]
        return [{"id": f"yesno:{','.join(map(str, cols))}", "op": "change_type", "params": {"cols": cols, "to": "boolean"},
                 "text": f"{_list(cols, names)} {'holds' if len(cols) == 1 else 'hold'} yes/no answers. Turn {'it' if len(cols) == 1 else 'them'} into true/false.",
                 "examples": _ex(ex)[:3]}]
    if kind == "spaces":
        out = []
        for how in ("trim", "tidy"):
            sel = [(j, h) for j, h in items if h["how"] == how]
            if not sel:
                continue
            cs = [j for j, _ in sel]
            bad = list(dict.fromkeys(x for _, h in sel for x in h["bad"].head(3)))[:3]
            fix = (lambda x: x.strip()) if how == "trim" else (lambda x: " ".join(x.split()))
            where = "start or end with a space" if how == "trim" else "have doubled spaces"
            out.append({"id": f"spaces_{how}:{','.join(map(str, cs))}", "op": "text", "params": {"cols": cs, "how": how},
                        "text": f"Some texts in {_list(cs, names)} {where}. Tidy them.",
                        "examples": [{"from": x, "to": fix(x)} for x in bad]})
        return out
    if kind == "names":
        return [{"id": "names", "op": "tidy_names", "params": {"case": "keep"},
                 "text": "Some column names start or end with a space, or have doubled spaces. Tidy the names.", "examples": []}]
    if kind == "empty_columns":
        cs = items[0][0]
        return [{"id": "empty_columns", "op": "delete_columns", "params": {"cols": cs},
                 "text": f"{_list(cs, names)} {'is' if len(cs) == 1 else 'are'} empty. Delete {'it' if len(cs) == 1 else 'them'}.", "examples": []}]
    if kind == "empty_rows":
        n = items[0][0]
        return [{"id": "empty_rows", "op": "drop_missing", "params": {"cols": [], "how": "all"},
                 "text": f"{n} {'row is' if n == 1 else 'rows are'} completely empty. Remove {'it' if n == 1 else 'them'}.", "examples": []}]
    if kind == "total_row":
        row, label = items[0]
        return [{"id": "total_row", "op": "delete_rows", "params": {"row0": row, "row1": row},
                 "text": f"The last row is a total (“{label}”). Remove it, so sums, charts and filters do not count it twice.",
                 "examples": [{"from": label, "to": "(removed)"}]}]
    if kind == "duplicates":
        n = items[0][0]
        return [{"id": "duplicates", "op": "drop_duplicates", "params": {"cols": [], "keep": "first"},
                 "text": f"{n} {'row repeats' if n == 1 else 'rows repeat'} an earlier row exactly. Remove the repeats.", "examples": []}]
    if kind == "spelling":
        out = []
        for j, h in items[:2]:
            groups = h["groups"]
            mapping = {v: g["best"] for g in groups for v, _ in g["values"] if v != g["best"]}
            ex = _ex([(v, g["best"]) for g in groups for v, _ in g["values"] if v != g["best"]])[:3]
            out.append({"id": f"spelling:{j}", "op": "merge_values", "params": {"col": j, "map": mapping},
                        "text": f"“{names[j]}” spells {len(groups)} {'value' if len(groups) == 1 else 'values'} in more than one way "
                                f"(only case and spaces differ). Make each one the same.", "examples": ex})
        return out
    return []


# ---- values that mean the same -----------------------------------------------------------------------------------------------


def _key(text: str) -> str:
    """Lower case, trimmed, single spaces, no punctuation, words in alphabetical order (not when the text has digits)."""
    words = re.sub(r"[^\w]+", " ", text.casefold()).split()
    return " ".join(words if any(c.isdigit() for c in text) else sorted(words))  # with digits the order matters (05/01/2024 is not 2024-01-05)


def _best(values: list, sure=None) -> str:
    """The spelling to keep: the most common one. On a tie one without stray spaces, then one that starts with a capital (Schulz, not
    schulz or SCHULZ), then the shorter. When close spellings are joined (`sure`: the ones already written in more than one way, such as
    Germany and germany) a tie goes to those first, not to the lone typo Germny, and at the end to the longer (a typo more often lacks
    a letter)."""
    joined = sure is not None
    return max(values, key=lambda vc: (vc[1], vc[0] in sure if joined else 0, vc[0] == " ".join(vc[0].split()),
                                       vc[0][:1].isupper() and not vc[0].isupper(), len(vc[0]) if joined else -len(vc[0])))[0]


def _digits_only_differ(a: str, b: str) -> bool:
    return a != b and re.sub(r"\d", "#", a) == re.sub(r"\d", "#", b)


def similar_groups(series: pd.Series, close: bool = True) -> list[dict]:
    """`[{values: [[text, count]...], best, certain, ticked}]`: values that differ only in case, spaces, punctuation or the order of
    words (certain, ticked), and with `close` also spellings that are only a little apart (difflib; below 5,000 distinct values; not
    certain, not ticked). Blank values are left out."""
    if isinstance(series.dtype, pd.CategoricalDtype):
        cats = series.cat.categories
        if not (pd.api.types.is_object_dtype(cats.dtype) or pd.api.types.is_string_dtype(cats.dtype)):
            return []
        vals = series.dropna().astype(str)
    else:
        vals = _texts(series) if not (pd.api.types.is_object_dtype(series.dtype) or pd.api.types.is_string_dtype(series.dtype)) else series.dropna()
    if vals is None or not len(vals):
        return []
    counts = Counter(map(str, vals.tolist())) if len(vals) < 2_000_000 else Counter(vals.astype(str).value_counts().to_dict())
    by_key: dict[str, list] = defaultdict(list)
    for text, n in counts.items():
        by_key[_key(text) or text.strip()].append((text, n))
    out, joined = [], {}
    for key, values in by_key.items():
        if len(values) > 1:
            out.append({"values": [[t, n] for t, n in sorted(values, key=lambda x: -x[1])], "best": _best(values), "certain": True, "ticked": True})
        joined[key] = values
    if close and 1 < len(by_key) <= CLOSE_LIMIT:
        out = _merge_close(out, by_key)
    return sorted(out, key=lambda g: (not g["certain"], -sum(n for _, n in g["values"])))


def _grams(key: str) -> set:
    padded = f"  {key} "
    return {padded[i:i + 3] for i in range(len(padded) - 2)}


def _merge_close(certain: list, by_key: dict) -> list:
    """Spellings that are a little apart are joined to the groups already found (these become less certain)."""
    keys = [k for k in by_key if len(k) >= 3]
    index: dict[str, list] = defaultdict(list)
    grams = {}
    for i, k in enumerate(keys):
        grams[i] = _grams(k)
        for g in grams[i]:
            index[g].append(i)
    parent = list(range(len(keys)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    where = {k: i for i, k in enumerate(keys)}
    for i, k in enumerate(keys):  # two letters swapped (Frnace, France): too few shared trigrams to be found below
        if len(k) < 5 or any(c.isdigit() for c in k):
            continue
        for a in range(len(k) - 1):
            if k[a] != k[a + 1] and (j := where.get(k[:a] + k[a + 1] + k[a] + k[a + 2:])) is not None and find(i) != find(j):
                parent[find(i)] = find(j)
    for i, k in enumerate(keys):
        hits = Counter(j for g in grams[i] for j in index[g] if j > i)
        for j, shared in hits.most_common(60):
            if shared < 0.5 * min(len(grams[i]), len(grams[j])) or abs(len(keys[j]) - len(k)) > max(3, len(k) // 4):
                continue
            if _digits_only_differ(k, keys[j]) or find(i) == find(j):
                continue
            short = max(len(k), len(keys[j])) <= 5
            if short and len(k) == len(keys[j]):
                continue
            if difflib.SequenceMatcher(None, k, keys[j]).ratio() >= (CLOSE_SHORT if short else CLOSE):
                parent[find(i)] = find(j)
    groups: dict[int, list] = defaultdict(list)
    for i, k in enumerate(keys):
        groups[find(i)].append(k)
    done = {g["best"] for g in certain}
    out = [g for g in certain if not any(len(ks) > 1 and any(v == b for k in ks for v, _ in by_key[k] for b in [g["best"]]) for ks in groups.values())]
    for ks in groups.values():
        if len(ks) < 2:
            continue
        values = [(t, n) for k in ks for t, n in by_key[k]]
        sure = {t for k in ks if len(by_key[k]) > 1 for t, _ in by_key[k]}
        out.append({"values": [[t, n] for t, n in sorted(values, key=lambda x: -x[1])], "best": _best(values, sure), "certain": False, "ticked": False})
    return out
