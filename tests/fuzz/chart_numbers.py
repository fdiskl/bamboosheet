"""The numbers drawn by the chart code (read from the matplotlib artists) against plain Python on the same sheet.

    python tests/fuzz/run.py --part charts --seed 1 --n 300
"""
from __future__ import annotations

import collections, math, random, statistics, traceback, warnings

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from bamboosheet import charts
from bamboosheet.codegen import OpError


def frame(rng):
    n = rng.choice([0, 1, 2, 5, 9, 17, 30])
    cats = rng.choice([["a", "b", "c"], ["a", "A", "b", " b"], ["x", "y"], ["1", "2", "10"]])
    blank = rng.choice([0, 0, .2])
    num = lambda: [None if rng.random() < blank else rng.choice([0, 1, 2.5, -3, 10, 7, 100.25, 1e6]) for _ in range(n)]
    return pd.DataFrame({
        "cat": pd.Series([None if rng.random() < blank else rng.choice(cats) for _ in range(n)], dtype="str"),
        "cat2": pd.Series([rng.choice(["u", "v"]) for _ in range(n)], dtype="str"),
        "num": pd.Series(num(), dtype="float64"),
        "num2": pd.Series(num(), dtype="float64"),
        "k": pd.Series([rng.choice([1, 2, 3, 4]) for _ in range(n)], dtype="int64"),
        "date": pd.to_datetime(pd.Series([pd.Timestamp("2020-01-01") + pd.Timedelta(days=rng.randint(0, 60)) for _ in range(n)])),
    })


COL = {"cat": 0, "cat2": 1, "num": 2, "num2": 3, "k": 4, "date": 5}


def agg_ref(fn, xs):
    ok = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    if fn == "count": return float(len(ok))
    if not ok: return None  # a group of blanks only has no number (the chart says so), also for the sum
    if fn == "sum": return float(sum(ok))
    return {"mean": lambda: sum(ok) / len(ok), "median": lambda: statistics.median(ok), "min": lambda: min(ok), "max": lambda: max(ok)}[fn]()


def draw(params, df):
    g = charts.build({"sheet": "t", **params}, {"t": df})
    ns = {"pd": pd, "np": np, "plt": plt, "t": df.copy()}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        exec(compile(g.code, "<chart>", "exec"), ns)
    return g, ns["fig"], ns["ax"]


def close(a, b, tol=1e-9):
    return math.isclose(a, b, rel_tol=tol, abs_tol=1e-9)


def multiset_equal(got, want):
    got, want = sorted(got), sorted(want)
    if len(got) != len(want): return f"{len(got)} values drawn, expected {len(want)}: {got[:6]} vs {want[:6]}"
    for g, w in zip(got, want):
        if not close(g, w): return f"drawn {got[:8]} expected {want[:8]}"
    return None


def t_bar(rng):
    df = frame(rng)
    agg = rng.choice(["sum", "mean", "median", "count", "min", "max"])
    xcol = rng.choice(["cat", "cat", "k", "cat2"])
    group = rng.choice([None, None, "cat2"]) if xcol != "cat2" else None
    stacked = bool(group) and rng.random() < .4
    kind = rng.choice(["bar", "barh"])
    p = dict(kind=kind, x=COL[xcol], agg=agg, **({"y": [COL["num"]]} if agg != "count" or rng.random() < .5 else {}), **({"group": COL[group]} if group else {}), **({"stacked": True} if stacked else {}))
    g, fig, ax = draw(p, df)
    vals = [pt.get_width() if kind == "barh" else pt.get_height() for pt in ax.patches]
    # expected cells: (x, group) -> agg of num; rows with a blank x: either their own bar or dropped (both accepted, said by the caption)
    cells = collections.defaultdict(list)
    for i in range(len(df)):
        xv = df[xcol].iat[i]
        if pd.isna(xv): xv = None
        gv = df[group].iat[i] if group else None
        cells[(xv, gv)].append(df["num"].iat[i] if agg != "count" or "y" in p else df["cat"].iat[i] if xcol != "cat" else 1)
    want_all = {k: agg_ref(agg, v) for k, v in cells.items()}
    if agg == "count" and "y" not in p:
        want_all = {k: float(len(v)) for k, v in cells.items()}
    with_blank = [v for v in want_all.values() if v is not None]
    without_blank = [v for (xv, _), v in want_all.items() if xv is not None and v is not None]
    drawn = [v for v in vals if not (isinstance(v, float) and math.isnan(v))]
    drawn_nz = sorted(drawn)
    for cand in (with_blank, without_blank):
        # a bar of 0 for an empty group/category pair is allowed
        a, b = sorted(v for v in drawn if v != 0), sorted(v for v in cand if v != 0)
        if len(a) == len(b) and all(close(x, y) for x, y in zip(a, b)):
            return None, (p, df)
    return f"{kind} {agg} x={xcol} group={group} stacked={stacked}: drawn {drawn_nz[:8]} expected {sorted(with_blank)[:8]} / without blank category {sorted(without_blank)[:8]}", (p, df)


def t_line(rng):
    df = frame(rng)
    agg = rng.choice([None, "sum", "mean", "count"])
    xcol = rng.choice(["k", "date", "num2"])
    p = dict(kind=rng.choice(["line", "area"]), x=COL[xcol], y=[COL["num"]], **({"agg": agg} if agg else {}))
    g, fig, ax = draw(p, df)
    pts = []
    for ln in ax.lines:
        xs, ys = ln.get_xdata(), ln.get_ydata()
        pts += [(x, y) for x, y in zip(xs, ys)]
    if p["kind"] == "area":
        return None, (p, df)
    ys_drawn = [float(y) for x, y in pts if not np.isnan(float(y))]
    d = df.dropna(subset=[xcol]) if xcol != "date" else df
    if agg:
        want = []
        for xv, grp in d.groupby(xcol):
            v = agg_ref(agg, grp["num"].tolist())
            if v is not None: want.append(v)
    else:
        want = [v for v in d.sort_values(xcol, kind="stable")["num"].tolist() if not pd.isna(v)]
    # lines may include a drawn point for each blank y as NaN: ignored above
    if len(ys_drawn) != len(want) and not (len(df) == 0):
        # a blank y can also be dropped or kept as gap; compare the multiset without gaps
        pass
    d1 = multiset_equal(ys_drawn, want)
    return (f"line {agg} x={xcol}: {d1}" if d1 else None), (p, df)


def t_scatter(rng):
    df = frame(rng)
    xc, yc = rng.choice([("num", "num2"), ("k", "num"), ("num2", "k")])
    p = dict(kind="scatter", x=COL[xc], y=[COL[yc]], **({"group": COL["cat2"]} if rng.random() < .3 else {}), **({"trend": "linear"} if rng.random() < .5 else {}))
    g, fig, ax = draw(p, df)
    pts = [tuple(map(float, r)) for c in ax.collections for r in np.asarray(c.get_offsets()) if not np.isnan(r).any()]
    ok = df[[xc, yc]].dropna()
    want = [(float(a), float(b)) for a, b in zip(ok[xc], ok[yc])]
    if sorted(pts) != sorted(want) and len(pts) <= 50000:
        return f"scatter {xc}/{yc}: {len(pts)} points drawn, expected {len(want)} (first diff {sorted(pts)[:2]} vs {sorted(want)[:2]})", (p, df)
    if p.get("trend") and len(ok) >= 3 and ok[xc].nunique() > 1:
        lines = [l for l in ax.lines if len(l.get_xdata()) >= 2]
        if lines:
            xs, ys = np.asarray(lines[-1].get_xdata(), float), np.asarray(lines[-1].get_ydata(), float)
            slope, icpt = np.polyfit(ok[xc].to_numpy(float), ok[yc].to_numpy(float), 1)
            if not np.allclose(ys, slope * xs + icpt, rtol=1e-6, atol=1e-6):
                return f"trend line is not the least-squares line: slope {slope}, drawn {ys[:2]} at {xs[:2]}", (p, df)
    return None, (p, df)


def t_hist(rng):
    df = frame(rng)
    bins = rng.choice([None, 3, 7, 12])
    p = dict(kind="hist", y=[COL["num"]], **({"bins": bins} if bins else {}))
    g, fig, ax = draw(p, df)
    counts = [pt.get_height() for pt in ax.patches]
    n = int(df["num"].notna().sum())
    if abs(sum(counts) - n) > 1e-9:
        return f"hist drew {sum(counts)} values, the column has {n}", (p, df)
    if bins and n and len(ax.patches) != bins and df["num"].nunique() > 1:
        return f"hist asked for {bins} bins, drew {len(ax.patches)}", (p, df)
    # bin edges: np.histogram agrees
    if n and df["num"].nunique() > 1 and len(ax.patches) >= 1:
        edges = [ax.patches[0].get_x()] + [pt.get_x() + pt.get_width() for pt in ax.patches]
        e = np.asarray(edges, float); e[0] = min(e[0], float(df["num"].min())); e[-1] = max(e[-1], float(df["num"].max()))  # the patches' edges carry rounding noise
        want, _ = np.histogram(df["num"].dropna().to_numpy(float), bins=e)
        if list(map(int, want)) != list(map(int, counts)):
            return f"hist counts {list(map(int, counts))} but np.histogram on the same edges gives {list(map(int, want))}", (p, df)
    return None, (p, df)


def t_pie(rng):
    df = frame(rng)
    agg = rng.choice(["sum", "count"])
    p = dict(kind="pie", x=COL["cat"], agg=agg, **({"y": [COL["num"]]} if agg == "sum" else {}))
    if agg == "sum": df["num"] = df["num"].abs()
    g, fig, ax = draw(p, df)
    sizes = [w.theta2 - w.theta1 for w in ax.patches]
    if not sizes: return None, (p, df)
    tot = sum(sizes)
    if not close(tot, 360, 1e-6): return f"pie angles add up to {tot}", (p, df)
    cells = collections.defaultdict(float)
    for i in range(len(df)):
        xv = df["cat"].iat[i]
        v = df["num"].iat[i] if agg == "sum" else 1
        if pd.isna(v): continue
        cells[None if pd.isna(xv) else xv] += float(v)
    shares_with = sorted(v / sum(cells.values()) for v in cells.values() if v > 0) if sum(cells.values()) else []
    c2 = {k: v for k, v in cells.items() if k is not None}
    shares_without = sorted(v / sum(c2.values()) for v in c2.values() if v > 0) if sum(c2.values()) else []
    got = sorted(s / 360 for s in sizes if s > 1e-9)
    for cand in (shares_with, shares_without):
        if len(got) == len(cand) and all(close(a, b, 1e-6) for a, b in zip(got, cand)): return None, (p, df)
    return f"pie shares {np.round(got, 4).tolist()} expected {np.round(shares_with, 4).tolist()} (or without the blank category {np.round(shares_without, 4).tolist()})", (p, df)


def t_box(rng):
    df = frame(rng)
    p = dict(kind="box", y=[COL["num"]])
    g, fig, ax = draw(p, df)
    xs = df["num"].dropna().to_numpy(float)
    if len(xs) < 2: return None, (p, df)
    meds = [float(l.get_ydata()[0]) for l in ax.lines if len(l.get_ydata()) == 2 and l.get_ydata()[0] == l.get_ydata()[1]]
    want = float(np.median(xs))
    if not any(close(m, want) for m in meds):
        return f"box median: drawn horizontal lines at {meds}, median is {want}", (p, df)
    return None, (p, df)


def t_errors(rng):
    df = frame(rng)
    how = rng.choice(["std", "sem", "ci95"])
    p = dict(kind="bar", x=COL["cat2"], y=[COL["num"]], agg="mean", errors=how)
    try:
        g, fig, ax = draw(p, df)
    except OpError:
        return None, (p, df)
    # error bar half-lengths from the LineCollection segments
    segs = []
    for c in ax.collections:
        try:
            for s in c.get_segments():
                if len(s) == 2 and abs(s[0][0] - s[1][0]) < 1e-12: segs.append((float(s[0][0]), float(s[0][1]), float(s[1][1])))
        except Exception:
            pass
    if not segs: return None, (p, df)
    want = []
    for k, grp in df.groupby("cat2"):
        v = grp["num"].dropna().to_numpy(float)
        if len(v) >= 2:
            sd = float(np.std(v, ddof=1)); e = {"std": sd, "sem": sd / math.sqrt(len(v)), "ci95": 1.96 * sd / math.sqrt(len(v))}[how]
            want.append(e)
    got = sorted((hi - lo) / 2 for _, lo, hi in segs)
    if len(got) != len(want) or any(not close(a, b, 1e-6) for a, b in zip(got, sorted(want))):
        return f"error bars {how}: half-lengths {np.round(got, 4).tolist()} expected {np.round(sorted(want), 4).tolist()}", (p, df)
    return None, (p, df)


TESTS = {k[2:]: v for k, v in globals().items() if k.startswith("t_")}


def run(seed, n, only=None):
    bad = collections.defaultdict(list); counts = collections.Counter(); refused = collections.Counter()
    for sd in range(seed, seed + n):
        for name, fn in TESTS.items():
            if only and only != name: continue
            plt.close("all")
            rng = random.Random(f"{name}{sd}")
            try:
                d, info = fn(rng); counts[name] += 1
            except OpError:
                refused[name] += 1; continue
            except Exception:
                d, info = "CRASH " + traceback.format_exc(limit=-2).strip().splitlines()[-1][:200], None; counts[name] += 1
            if d: bad[name].append((sd, d, info))
    for name in TESTS:
        if only and only != name: continue
        b = bad.get(name, [])
        print(f"chart {name:8s} {counts[name]:4d} drawn, {refused[name]:3d} refused, {len(b)} differ")
        sigs = set()
        for sd, d, info in b:
            sig = d[:28]
            if sig in sigs or len(sigs) >= 3: continue
            sigs.add(sig)
            print(f"   seed {sd}: {d[:360]}")
            if info: print("   data:", info[0], info[1].to_dict("list").__repr__()[:260])
    return sum(len(v) for v in bad.values())
