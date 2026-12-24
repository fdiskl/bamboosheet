"""Ops against independent plain-Python implementations (no pandas groupby/merge in the references).

    python tests/fuzz/run.py --part ref --seed 1 --n 300     (--only pivot: one op)
"""
from __future__ import annotations

import os, math, random, statistics, traceback
from collections import defaultdict

import numpy as np
import pandas as pd

from bamboosheet import ops
from bamboosheet.codegen import OpError



def apply(op, sheet, params, frames):
    """Build the op's code and run it on copies, the way the session does. Returns (Generated, frames after)."""
    g = ops.build(op, sheet, params, {k: v.copy() for k, v in frames.items()})
    ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}}
    exec(g.code, ns)
    return g, {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame)}


def nn(v):
    """Normalise a cell: every kind of blank -> None, numpy scalars -> python."""
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else float(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    return v


def close(a, b):
    a, b = nn(a), nn(b)
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) or (math.isinf(a) and a == b)
    return a == b


def key(t):
    return tuple((0, "") if nn(x) is None else (1, repr(nn(x)) if not isinstance(nn(x), (int, float)) else f"{float(nn(x)):.9g}") for x in t)


def rows_of(df):
    return [tuple(nn(x) for x in r) for r in df.itertuples(index=False, name=None)]


def same_rows(got, want, ordered=False):
    """None when equal as multisets (or lists) of rows, else a short description."""
    if len(got) != len(want):
        return f"{len(got)} rows, expected {len(want)}"
    if not ordered:
        got, want = sorted(got, key=key), sorted(want, key=key)
    for i, (g, w) in enumerate(zip(got, want)):
        if len(g) != len(w) or not all(close(a, b) for a, b in zip(g, w)):
            return f"row {i}: got {g}, expected {w}"
    return None


# ------------------------------------------------------------------ random small frames

def small(rng, n=None, keys=("k1", "k2"), vals=("v", "w"), pool=None):
    n = rng.choice([0, 1, 2, 5, 9, 14]) if n is None else n
    pool = pool or rng.choice([["a", "b"], ["a", "b", "c", "A", " a"], [1, 2, 3]])
    def kcol():
        out = [rng.choice(pool + [None]) if rng.random() < 0.8 else None for _ in range(n)]
        return pd.Series(out, dtype="object" if pool and isinstance(pool[0], int) else "str") if not isinstance(pool[0], int) else pd.Series(out, dtype="Int64") if rng.random() < .5 else pd.Series([np.nan if x is None else float(x) for x in out], dtype="float64")
    data = {k: kcol() for k in keys}
    for v in vals:
        data[v] = pd.Series([None if rng.random() < 0.25 else rng.choice([0, 1, 2, -3, 4.5, 10, 7]) for _ in range(n)], dtype="float64")
    return pd.DataFrame(data)


# ------------------------------------------------------------------ references

def agg_ref(fn, xs):
    """pandas' groupby semantics for one group: blanks skipped; sum of nothing is 0; the rest of nothing is blank."""
    ok = [x for x in xs if nn(x) is not None]
    if fn == "count": return len(ok)
    if fn == "nunique": return len(set(ok))
    if fn == "sum": return sum(ok) if ok else 0
    if not ok: return None
    if fn == "mean": return sum(ok) / len(ok)
    if fn == "median": return statistics.median(ok)
    if fn == "min": return min(ok)
    if fn == "max": return max(ok)
    if fn == "std": return statistics.stdev(ok) if len(ok) > 1 else None
    if fn == "first": return ok[0]
    if fn == "last": return ok[-1]
    raise ValueError(fn)


def t_group(rng):
    df = small(rng)
    nk = rng.choice([1, 2])
    fns = [rng.choice(["sum", "mean", "median", "min", "max", "count", "nunique", "std", "first", "last"]) for _ in range(rng.randint(1, 3))]
    aggs = [dict(col=rng.choice([2, 3]), fn=f) for f in fns]
    g, out = apply("group", "t", dict(keys=list(range(nk)), aggs=aggs), {"t": df})
    got = out[g.select]
    groups = defaultdict(list)
    for r in range(len(df)):
        groups[tuple(nn(df.iat[r, c]) for c in range(nk))].append(r)
    want = [(*k, *[agg_ref(a["fn"], [df.iat[r, a["col"]] for r in rs]) for a in aggs]) for k, rs in groups.items()]
    return same_rows(rows_of(got), want), (df, g.code)


def cell_ref(fn, xs):
    ok = [x for x in xs if nn(x) is not None]
    if not xs: return None
    return agg_ref(fn, xs)


def t_pivot(rng, blank_values=False):
    df = small(rng)
    if not blank_values:
        df["v"] = df["v"].fillna(5.0)
    fn = rng.choice(["sum", "mean", "count", "min", "max", "median"])
    show = rng.choice([None, None, "percent_total", "percent_row", "percent_column"])
    totals = rng.random() < 0.6 or show in ("percent_row", "percent_column") and False
    p = dict(rows=[0], columns=[1], value=2, fn=fn, totals=totals, **({"show_as": show} if show else {}))
    if not len(df) or (fn not in ("sum", "count") and show in ("percent_row", "percent_column")):
        return None, (df, "")  # (no Total row for a table without rows; shares of a row or column of means are those of the Total with it, of the cells without it)
    g, out = apply("pivot", "t", p, {"t": df})
    got = out[g.select]
    rk = lambda x: nn(x)
    cell = defaultdict(list)
    for r in range(len(df)):
        cell[(rk(df.iat[r, 0]), rk(df.iat[r, 1]))].append(df.iat[r, 2])
    rvals = list(dict.fromkeys(k[0] for k in cell)); cvals = list(dict.fromkeys(k[1] for k in cell))
    # the result columns: read their header
    cols = [None if c == "(blank)" else c for c in got.columns[1:]]
    if totals: cols = cols[:-1] if cols and cols[-1] == "Total" else cols
    base = {}
    for rv in rvals:
        for cv in cvals:
            base[(rv, cv)] = agg_ref(fn, cell[(rv, cv)]) if cell.get((rv, cv)) else (0 if fn in ("count", "nunique") else None)  # (counts are filled with 0)
    def margin(sel):
        xs = [x for (rv, cv), v in cell.items() if sel(rv, cv) for x in v]
        return agg_ref(fn, xs) if xs else None
    table = {}
    for rv in rvals:
        for cv in cvals:
            table[(rv, cv)] = base[(rv, cv)]
        table[(rv, "Total")] = margin(lambda a, b: a == rv)
    for cv in cvals:
        table[("Total", cv)] = margin(lambda a, b: b == cv)
    table[("Total", "Total")] = margin(lambda a, b: True)
    def shown(rv, cv):
        v = table.get((rv, cv))
        if show is None or v is None: return v
        total = table[("Total", "Total")] if fn in ("sum", "count") else sum(x for x in base.values() if x is not None)  # the share of the sum of the cells, with or without Total
        den = {"percent_total": total, "percent_row": table[(rv, "Total")], "percent_column": table[("Total", cv)]}[show]
        if den == 0:  # a share of nothing: pandas divides, so it is infinite (blank for 0 / 0)
            return math.copysign(math.inf, v) if v else None
        return None if den is None else v / den
    want = []
    for rv in rvals:
        want.append((rv, *[shown(rv, cv) for cv in cvals], *([shown(rv, "Total")] if totals else [])))
    if totals:
        want.append(("Total", *[shown("Total", cv) for cv in cvals], shown("Total", "Total")))
    # reorder the reference columns to the result's headers
    order = {("(blank)" if c is None else c): i for i, c in enumerate(cvals)}
    hdr = list(got.columns[1:])
    try:
        idx = [order[h] + 1 if h != "Total" else len(cvals) + 1 for h in hdr]
    except KeyError:
        try:
            text = lambda c: str(int(c)) if isinstance(c, float) and c == c and c.is_integer() else "(blank)" if c is None else str(c)  # noqa: E731
            order = {**{str(c): i for i, c in enumerate(cvals)}, **{text(c): i for i, c in enumerate(cvals)}}
            idx = [order[str(h)] + 1 if h != "Total" else len(cvals) + 1 for h in hdr]
        except KeyError:
            return f"pivot columns {hdr} are not the values {cvals}", (df, g.code)
    want = [(w[0], *[w[i] for i in idx]) for w in want]
    gotr = rows_of(got)
    # the row key "Total" must be told from a blank key: compare by key
    d = same_rows(gotr, want)
    return (f"fn={fn} show={show} totals={totals}: {d}" if d else None), (df, g.code)


def t_join(rng):
    pool = rng.choice([["a", "b", "c"], ["a", "b", "c", "A", " a"]]); L = small(rng, keys=("k1",), vals=("v",), pool=pool); R = small(rng, keys=("k1",), vals=("w",), pool=pool)
    L.columns = ["k", "x"]; R.columns = ["k", "y"]
    how = rng.choice(["left", "inner", "right", "outer"])
    g, out = apply("join", "L", dict(other="R", left_on=[0], right_on=[0], how=how), {"L": L, "R": R})
    got = out[g.select]
    lk = [nn(x) for x in L["k"]]; rk = [nn(x) for x in R["k"]]
    want, used = [], set()
    for i, a in enumerate(lk):
        ms = [j for j, b in enumerate(rk) if a is not None and a == b]  # a blank key matches nothing (a lookup never matched one either)
        for j in ms:
            want.append((a, nn(L.iat[i, 1]), nn(R.iat[j, 1]))); used.add(j)
        if not ms and how in ("left", "outer"):
            want.append((a, nn(L.iat[i, 1]), None))
    if how in ("right", "outer"):
        for j, b in enumerate(rk):
            if j not in used:
                want.append((b, None, nn(R.iat[j, 1])))
    return same_rows(rows_of(got), want), (L, R, g.code)


def t_lookup(rng):
    pool = rng.choice([["a", "b", "c"], ["a", "b", "c", "A", " a"]]); L = small(rng, keys=("k1",), vals=("v",), pool=pool); R = small(rng, keys=("k1",), vals=("w",), pool=pool)
    L.columns = ["k", "x"]; R.columns = ["k", "y"]
    g, out = apply("lookup", "L", dict(other="R", key=0, other_key=0, cols=[1]), {"L": L, "R": R})
    got = out["L"]
    first = {}
    for k, y in zip(R["k"], R["y"]):
        if nn(k) is not None and nn(k) not in first: first[nn(k)] = nn(y)
    want = [(nn(k), nn(x), first.get(nn(k)) if nn(k) is not None else None) for k, x in zip(L["k"], L["x"])]
    return same_rows(rows_of(got), want, ordered=True), (L, R, g.code)


def t_unpivot(rng):
    df = small(rng, keys=("id",), vals=("a", "b"))
    g, out = apply("unpivot", "t", dict(ids=[0], values=[1, 2]), {"t": df})
    got = out[g.select]
    want = [(nn(df.iat[r, 0]), name, nn(df.iat[r, c])) for name, c in (("a", 1), ("b", 2)) for r in range(len(df))]
    return same_rows(rows_of(got), want, ordered=True), (df, g.code)


def t_running(rng):
    df = small(rng, keys=("g",), vals=("v",))
    how = rng.choice(["sum", "mean", "max", "std", "rank", "change", "percent_change", "previous"])
    window = rng.choice([None, 1, 2, 3]) if how in ("sum", "mean", "max", "std") else rng.choice([None, 1, 2]) if how in ("change", "percent_change", "previous") else None
    by = rng.random() < 0.4
    p = dict(col=1, how=how, **({"window": window} if window else {}), **({"by": [0]} if by else {}))
    g, out = apply("running", "t", p, {"t": df})
    got = out["t"].iloc[:, -1].tolist()
    n = len(df)
    grp = defaultdict(list)
    for r in range(n):
        grp[nn(df.iat[r, 0]) if by else 0].append(r)
    want = [None] * n
    xs = [nn(df.iat[r, 1]) for r in range(n)]
    for rows in grp.values():
        for pos, r in enumerate(rows):
            if how in ("sum", "mean", "max", "std"):
                lo = max(0, pos - window + 1) if window else 0
                win = [xs[q] for q in rows[lo:pos + 1] if xs[q] is not None]
                if window is None:
                    if how == "sum": want[r] = sum(win)  # a blank adds nothing: the total carries on (the notice says so)
                    else: want[r] = agg_ref(how, win) if win and not (how == "max" and xs[r] is None) else None  # (cummax leaves a blank where there is one)
                else:
                    want[r] = agg_ref(how, win) if len(win) >= window else None
            elif how == "rank":
                grpx = [xs[q] for q in rows if xs[q] is not None]
                want[r] = None if xs[r] is None else 1 + sum(1 for y in grpx if y > xs[r])  # from the largest, ties share the smallest rank
            else:
                step = window or 1
                prev = xs[rows[pos - step]] if pos - step >= 0 else None
                if how == "previous": want[r] = prev
                elif how == "change": want[r] = None if prev is None or xs[r] is None else xs[r] - prev
                elif prev == 0 and xs[r]: want[r] = math.copysign(math.inf, xs[r])  # pandas: from 0 to something is infinite (Excel: #DIV/0!)
                else: want[r] = None if prev in (None, 0) or xs[r] is None else xs[r] / prev - 1
    bad = [(i, got[i], want[i]) for i in range(n) if not close(got[i], want[i])]
    return (f"{how} window={window} by={by}: first differences (row, got, expected) {bad[:3]}" if bad else None), (df, g.code)


def t_split(rng):
    df = small(rng, n=rng.choice([10, 20, 40]), keys=("k1",), vals=("v",))
    parts = rng.choice([{"train": .7, "val": .15, "test": .15}, {"a": .5, "b": .5}, {"a": .8, "b": .2}])
    m = rng.choice(["random", "stratified", "time", "group"])
    c = 1 if m == "time" else 0
    g, out = apply("split_rows", "t", dict(method=m, col=c, parts=parts, seed=3, name="sp"), {"t": df})
    got = out["t"]["sp"].tolist(); n = len(df)
    errs = []
    if set(x for x in got if nn(x) is not None) - set(parts): errs.append("unknown part")
    if m == "random":
        for k, sh in parts.items():
            if abs(got.count(k) - sh * n) > 1.5: errs.append(f"part {k}: {got.count(k)} rows of {n}, share {sh}")
    if m == "group":
        seen = defaultdict(set)
        for r in range(n): seen[nn(df.iat[r, 0])].add(nn(got[r]))
        for k, v in seen.items():
            if len(v) > 1 and k is not None: errs.append(f"group {k!r} is split over {v}")
        if any(nn(df.iat[r, 0]) is None and nn(got[r]) is not None for r in range(n)): errs.append("blank id got a part")
    if m == "time":
        order = [p for p in parts]
        pos = {p: i for i, p in enumerate(order)}
        pairs = [(df.iat[r, 1], got[r]) for r in range(n) if nn(df.iat[r, 1]) is not None]
        for (t1, p1) in pairs:
            for (t2, p2) in pairs:
                if t1 < t2 and nn(p1) and nn(p2) and pos[p1] > pos[p2]: errs.append(f"time {t1}->{p1} later than {t2}->{p2}"); break
            if errs: break
        if any(nn(df.iat[r, 1]) is None and nn(got[r]) is not None for r in range(n)): errs.append("blank time got a part")
    if m == "stratified":
        for cls in set(nn(x) for x in df.iloc[:, 0]):
            idx = [r for r in range(n) if nn(df.iat[r, 0]) == cls]
            for k, sh in parts.items():
                have = sum(1 for r in idx if got[r] == k)
                if abs(have - sh * len(idx)) > 1.01: errs.append(f"class {cls!r}: part {k} has {have} of {len(idx)} (share {sh})")
    return ("; ".join(errs[:3]) or None), (df, g.code)


def t_transform(rng):
    df = small(rng, n=rng.choice([1, 2, 5, 12]), keys=("k1",), vals=("v",))
    how = rng.choice(["standardize", "minmax", "robust", "clip", "log1p", "rank"])
    byg = rng.random() < .3 and how not in ("log1p",)
    p = dict(cols=[1], how=how, into="new", **({"by": [0]} if byg else {}))
    if how == "log1p": df["v"] = df["v"].abs()
    g, out = apply("transform", "t", p, {"t": df})
    res = out["t"]
    if res.shape[1] == df.shape[1]:
        return None, (df, g.code)  # left out and said (constant column)
    got = res.iloc[:, -1].tolist(); n = len(df)
    xs = [nn(x) for x in df["v"]]
    grp = defaultdict(list)
    for r in range(n): grp[nn(df.iat[r, 0]) if byg else 0].append(r)
    want = [None] * n
    for rows in grp.values():
        vals = [xs[r] for r in rows if xs[r] is not None]
        for r in rows:
            x = xs[r]
            if x is None or not vals: continue
            if how == "standardize": want[r] = (x - sum(vals) / len(vals)) / statistics.stdev(vals) if len(vals) > 1 and statistics.stdev(vals) else None
            elif how == "minmax": want[r] = (x - min(vals)) / (max(vals) - min(vals)) if max(vals) > min(vals) else None
            elif how == "robust":
                q1, q3 = np.quantile(vals, [.25, .75]); want[r] = (x - statistics.median(vals)) / (q3 - q1) if q3 > q1 else None
            elif how == "clip":
                lo, hi = np.quantile(vals, [.01, .99]); want[r] = min(max(x, lo), hi)
            elif how == "log1p": want[r] = math.log1p(x)
            elif how == "rank": want[r] = (1 + sum(1 for y in vals if y < x) + 0.5 * (sum(1 for y in vals if y == x) - 1)) / len(vals)
    bad = [(i, got[i], want[i]) for i in range(n) if not close(got[i], want[i])]
    return (f"{how} by={byg}: {bad[:3]}" if bad else None), (df, g.code)


def t_encode(rng):
    df = small(rng, n=rng.choice([3, 8, 14]), keys=("k1",), vals=("v",))
    how = rng.choice(["onehot", "ordinal", "frequency", "target", "rare"])
    p = dict(cols=[0], how=how, **({"target": 1} if how == "target" else {}), **({"min_count": 2} if how == "rare" else {}))
    g, out = apply("encode", "t", p, {"t": df})
    res = out["t"]; new = res.iloc[:, df.shape[1]:]
    xs = [nn(x) for x in df.iloc[:, 0]]; n = len(df)
    errs = []
    if how == "onehot":
        for c in new.columns:
            lv = c[len(str(df.columns[0])) + 1:]
            for r in range(n):
                exp = 1 if xs[r] is not None and str(xs[r]) == lv else 0
                if int(new[c].iat[r]) != exp: errs.append(f"{c} row {r}: {new[c].iat[r]} expected {exp}"); break
        lv = {str(x) for x in xs if x is not None}
        if len(new.columns) != len(lv): errs.append(f"{len(new.columns)} columns for levels {lv}")
    elif how == "frequency":
        have = [x for x in xs if x is not None]
        for r in range(n):
            exp = None if xs[r] is None else have.count(xs[r]) / len(have)
            if not close(new.iloc[r, 0], exp): errs.append(f"row {r}: {new.iloc[r,0]} expected {exp}"); break
    elif how == "target":
        ys = [nn(y) for y in df["v"]]
        ok = [y for y in ys if y is not None]
        if ok:
            mean = sum(ok) / len(ok)
            for r in range(n):
                if xs[r] is None: exp = None
                else:
                    sel = [ys[q] for q in range(n) if xs[q] == xs[r] and ys[q] is not None]
                    exp = (sum(sel) + 10 * mean) / (len(sel) + 10)
                if not close(new.iloc[r, 0], exp): errs.append(f"row {r}: {new.iloc[r,0]} expected {exp}"); break
    elif how == "rare":
        for r in range(n):
            exp = None if xs[r] is None else (xs[r] if xs.count(xs[r]) >= 2 else "Other")
            if not close(new.iloc[r, 0], exp) and str(nn(new.iloc[r, 0])) != str(exp): errs.append(f"row {r}: {new.iloc[r,0]!r} expected {exp!r}"); break
    elif how == "ordinal":
        lv = sorted({x for x in xs if x is not None}, key=lambda x: (str(type(x)), x))
        for r in range(n):
            exp = None if xs[r] is None else lv.index(xs[r])
            if not close(new.iloc[r, 0], exp) and not close(new.iloc[r, 0], None if exp is None else exp + 1): errs.append(f"row {r}: {new.iloc[r,0]} expected {exp}"); break
    return ("; ".join(errs[:3]) or None), (df, g.code)


def t_fill_group(rng):
    df = small(rng, n=rng.choice([4, 9, 14]), keys=("g",), vals=("v",))
    method = rng.choice(["mean", "median", "ffill", "bfill", "mode"])
    g, out = apply("fill_missing", "t", dict(cols=[1], method=method, by=[0]), {"t": df})
    got = out["t"]["v"].tolist(); n = len(df)
    xs = [nn(x) for x in df["v"]]; gs = [nn(x) for x in df.iloc[:, 0]]
    want = []
    for r in range(n):
        rows = [q for q in range(n) if gs[q] == gs[r]]
        have = [xs[q] for q in rows if xs[q] is not None]
        if xs[r] is not None: want.append(xs[r]); continue
        if method == "mean": want.append(sum(have) / len(have) if have else None)
        elif method == "median": want.append(statistics.median(have) if have else None)
        elif method == "mode": want.append(sorted(have, key=lambda x: (-have.count(x), x))[0] if have else None)
        elif method == "ffill":
            prev = [xs[q] for q in rows if q < r and xs[q] is not None]; want.append(prev[-1] if prev else None)
        else:
            nxt = [xs[q] for q in rows if q > r and xs[q] is not None]; want.append(nxt[0] if nxt else None)
    bad = [(i, got[i], want[i]) for i in range(n) if not close(got[i], want[i])]
    return (f"{method}: {bad[:3]}" if bad else None), (df, g.code)


def t_compare(rng):
    A = small(rng, keys=("k",), vals=("a", "b")); B = small(rng, keys=("k",), vals=("a", "b"))
    for d in (A, B):
        d["k"] = d["k"].astype(object)
    A = A.drop_duplicates("k").dropna(subset=["k"]).reset_index(drop=True); B = B.drop_duplicates("k").dropna(subset=["k"]).reset_index(drop=True)
    try:
        g, out = apply("compare", "A", dict(other="B", keys=["k"], include=True), {"A": A, "B": B})
    except OpError:
        return None, (A, B, "")
    got = out[g.select]
    want = []
    am = {nn(r[0]): r for r in rows_of(A)}; bm = {nn(r[0]): r for r in rows_of(B)}
    for k in am:
        if k not in bm: want.append(("removed", k))
    for k in bm:
        if k not in am: want.append(("added", k))
    ch = 0
    for k in am:
        if k in bm:
            for ci, name in ((1, "a"), (2, "b")):
                if not close(am[k][ci], bm[k][ci]): ch += 1
    errs = []
    rows = rows_of(got)
    nchg = sum(1 for r in rows if r[1] == "changed")
    if nchg != ch: errs.append(f"{nchg} changed-cell lines, expected {ch}")
    ak = {r[0] for r in rows if r[1] == "added"}; rk_ = {r[0] for r in rows if r[1] == "removed"}
    # a row whose cells are all blank has no line
    nb = lambda m, k: True
    if ak != {k for k in bm if k not in am and nb(bm, k)}: errs.append(f"added keys {ak} vs {set(bm) - set(am)}")
    if rk_ != {k for k in am if k not in bm and nb(am, k)}: errs.append(f"removed keys {rk_} vs {set(am) - set(bm)}")
    for r in rows:
        if r[1] == "changed" and (r[0] not in am or r[0] not in bm): errs.append(f"changed line for {r[0]}")
        if r[1] == "changed":
            ci = 1 if r[2] == "a" else 2
            if not close(r[3], am[r[0]][ci]) or not close(r[4], bm[r[0]][ci]): errs.append(f"{r}: old/new wrong"); break
    return ("; ".join(errs) or None), (A, B, g.code)


TESTS = {k[2:]: v for k, v in globals().items() if k.startswith("t_")}


def run(seed: int, n: int, only: str | None = None):
    bad: dict = defaultdict(list)
    counts: dict = defaultdict(int)
    refused = defaultdict(int)
    for sd in range(seed, seed + n):
        rng = random.Random(sd)
        for name, fn in TESTS.items():
            if only and name != only: continue
            rng2 = random.Random(f"{sd}-{name}")
            try:
                d, info = fn(rng2)
                counts[name] += 1
            except OpError:
                refused[name] += 1
                continue
            except Exception:
                d, info = "CRASH " + traceback.format_exc(limit=-3).strip().splitlines()[-1][:160], None
                counts[name] += 1
            if d:
                bad[name].append((sd, d, info))
    for name in TESTS:
        if only and name != only: continue
        b = bad.get(name, [])
        print(f"{name:10s} {counts[name]:5d} cases, {refused[name]:4d} refused, {len(b)} differ")
        shown = set()
        for sd, d, info in b:
            sig = d[:int(os.environ.get("SIGLEN", 40))]
            if sig in shown: continue
            shown.add(sig)
            if len(shown) > 3: break
            print(f"   seed {sd}: {d[:300]}")
            if info:
                print("   data:", " | ".join(x.to_dict("list").__repr__()[:300] if isinstance(x, pd.DataFrame) else str(x)[:300] for x in info))
    return sum(len(v) for v in bad.values())


def t_pivot_blank_values(rng):
    return t_pivot(rng, True)
