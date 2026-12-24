"""Random formulas against a plain-Python reference evaluator (Excel rules, blank-free data).

    python tests/fuzz/run.py --part formula --seed 1 --n 500

Expression trees are rendered with minimal parentheses (Excel precedence: unary minus > % > ^ > * / > + - > & > comparisons;
^ is left-associative) so the parser's precedence is tested too. A reference error (division by zero, FIND not found,
negative root ...) accepts a blank, inf, nan or a refusal from the app; the count of those is reported separately.
"""
from __future__ import annotations

import calendar, collections, datetime as dt, math, os, random, re, traceback
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
import pandas as pd

from bamboosheet.codegen import OpError
from reference import apply, close, nn


class Err(Exception):
    pass


# ------------------------------------------------------------------ data

def data(rng, n=7):
    words = ["Ab c", " x  y ", "12", "north", "NORTH", "é a", "a,b", "x", "O'neil", "mc-donald 2go", "0", "-5"]
    dates = [dt.date(2020, 1, 31), dt.date(2020, 2, 29), dt.date(2021, 12, 31), dt.date(2024, 2, 29), dt.date(2022, 3, 1), dt.date(2023, 7, 15), dt.date(2019, 1, 1)]
    a = [rng.choice([1.5, -2, 0, 10, 2.5, -0.5, 3, 1e6, 0.1, 7]) for _ in range(n)]
    b = [rng.choice([1, 2, 3, 0, -4, 6, 5]) for _ in range(n)]
    s = [rng.choice(words) for _ in range(n)]
    d = [rng.choice(dates) for _ in range(n)]
    f = [rng.random() < .5 for _ in range(n)]
    return pd.DataFrame({"a": pd.Series(a, dtype="float64"), "b": pd.Series(b, dtype="int64"), "s": pd.Series(s, dtype="str"),
                         "d": pd.to_datetime(pd.Series(d)), "f": pd.Series(f, dtype="bool")})


# ------------------------------------------------------------------ reference functions

def rnd(x, k):
    k = int(k)
    q = Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-k), rounding=ROUND_HALF_UP) if k <= 15 else Decimal(repr(float(x)))
    if k < 0:
        q = (Decimal(repr(float(x))) / Decimal(10) ** -k).quantize(Decimal(1), rounding=ROUND_HALF_UP) * Decimal(10) ** -k
    return float(q)


def div(x, y):
    if y == 0: raise Err("div0")
    return x / y


def power(x, y):
    if x == 0 and y == 0: raise Err("0^0")
    if x < 0 and y != int(y): raise Err("neg root")
    if x == 0 and y < 0: raise Err("div0")
    try:
        return float(x) ** y
    except OverflowError:
        raise Err("overflow")


def proper(t):
    out, up = [], True
    for ch in t:
        out.append(ch.upper() if up else ch.lower()); up = not ch.isalpha()
    return "".join(out)


def trim(t):
    return re.sub(" +", " ", t.strip(" "))


def num_text(x):
    """Excel's number to text in & and CONCAT: 15 significant digits, no trailing .0"""
    if isinstance(x, bool): return "TRUE" if x else "FALSE"
    if isinstance(x, str): return x
    if float(x) == int(x) and abs(x) < 1e15: return str(int(x))
    return repr(float(f"{x:.15g}"))


def text_fmt(x, fmt):
    if fmt == "0": return str(int(rnd(x, 0)))
    if fmt == "0.0": return f"{Decimal(repr(float(rnd(x, 1)))):.1f}"
    if fmt == "0.00": return f"{Decimal(repr(float(rnd(x, 2)))):.2f}"
    if fmt == "#,##0": return f"{int(rnd(x, 0)):,}"
    if fmt == "0%": return f"{int(rnd(x * 100, 0))}%"
    if fmt == "0.0%": return f"{Decimal(repr(float(rnd(x * 100, 1)))):.1f}%"
    raise ValueError(fmt)


def edate(d, m):
    y, mo = divmod(d.month - 1 + int(m), 12)
    y += d.year; mo += 1
    return dt.date(y, mo, min(d.day, calendar.monthrange(y, mo)[1]))


def eomonth(d, m):
    e = edate(d.replace(day=1), m)
    return e.replace(day=calendar.monthrange(e.year, e.month)[1])


def crit_match(c, v):
    """COUNTIF-style criterion against one value (numbers and text)."""
    m = re.fullmatch(r"(>=|<=|<>|>|<|=)?(.*)", c)
    op, rhs = m.group(1) or "=", m.group(2)
    try:
        r = float(rhs); isnum = True
    except ValueError:
        r = rhs; isnum = False
    if isnum and isinstance(v, (int, float, np.number)) and not isinstance(v, bool):
        return {"=": v == r, "<>": v != r, ">": v > r, "<": v < r, ">=": v >= r, "<=": v <= r}[op]
    if isnum:
        return op == "<>"
    if isinstance(v, str):
        a, b = v.lower(), r.lower()
        return (a == b) if op == "=" else (a != b) if op == "<>" else False
    return op == "<>"


# ------------------------------------------------------------------ expression trees

# precedence for rendering
PREC = {"cmp": 1, "&": 2, "+": 3, "-": 3, "*": 4, "/": 4, "^": 5, "neg": 6, "%": 5}


class N:
    def __init__(self, kind, text=None, ev=None, prec=9, ty="num"):
        self.kind, self.text, self.ev, self.prec, self.ty = kind, text, ev, prec, ty


def lit_n(v):
    s = repr(float(v)) if not float(v).is_integer() else str(int(v))
    return N("lit", s, lambda r, v=float(v): v, 9, "num")


def gen(rng, ty, depth, cols):
    """Return N of the wanted type."""
    leaf = depth <= 0 or rng.random() < 0.25
    if ty == "num":
        if leaf:
            c = rng.choice(["a", "b", "lit"])
            if c == "lit": return lit_n(rng.choice([0, 1, 2, 3, 10, 0.5, 100, -1, 7.25]))
            return N("col", c if rng.random() < .6 else f"[{c}]", lambda r, c=c: float(r[c]), 9, "num")
        k = rng.choice(["+", "-", "*", "/", "^", "neg", "ROUND", "ABS", "INT", "MOD", "IF", "IFERROR", "MAX", "MIN", "LEN", "FIND", "SIGN", "POWER", "SQRT", "pct", "DAY", "MONTH", "YEAR", "WEEKDAY", "DAYS", "VALUE", "TRUNC", "CEILING", "FLOOR", "agg", "COUNTIF", "SUMIFS", "IFS", "IDX"])
        g = lambda t="num", dd=1: gen(rng, t, depth - dd, cols)
        if k in ("+", "-", "*", "/", "^"):
            l, r = g(), g()
            if k == "^" and rng.random() < .7: r = lit_n(rng.choice([2, 3, 0.5, -1]))
            ops = {"+": lambda x, y: x + y, "-": lambda x, y: x - y, "*": lambda x, y: x * y, "/": div, "^": power}
            return N("bin", (k, l, r), lambda row, l=l, r=r, f=ops[k]: f(l.ev(row), r.ev(row)), PREC[k], "num")
        if k == "neg":
            x = g(); return N("neg", x, lambda row, x=x: -x.ev(row), PREC["neg"], "num")
        if k == "pct":
            x = g(); return N("pct", x, lambda row, x=x: x.ev(row) / 100, PREC["%"], "num")
        if k == "ROUND":
            x = g(); kk = rng.choice([0, 1, 2, -1]); return N("fn", f"ROUND({{0}}, {kk})", lambda row, x=x, kk=kk: rnd(x.ev(row), kk), 9, "num", ) .with_args([x])
        if k in ("ABS", "INT", "SIGN", "SQRT"):
            x = g(); f = {"ABS": abs, "INT": math.floor, "SIGN": lambda v: (v > 0) - (v < 0), "SQRT": lambda v: math.sqrt(v) if v >= 0 else (_ for _ in ()).throw(Err("sqrt"))}[k]
            return N("fn", f"{k}({{0}})", lambda row, x=x, f=f: float(f(x.ev(row))), 9, "num").with_args([x])
        if k in ("TRUNC",):
            x = g(); return N("fn", "TRUNC({0})", lambda row, x=x: float(math.trunc(x.ev(row))), 9, "num").with_args([x])
        if k in ("CEILING", "FLOOR"):
            x = g(); m = rng.choice([1, 2, 0.5, 5])
            f = (lambda v, m=m: math.ceil(v / m) * m) if k == "CEILING" else (lambda v, m=m: math.floor(v / m) * m)
            return N("fn", f"{k}({{0}}, {m})", lambda row, x=x, f=f: float(f(x.ev(row))), 9, "num").with_args([x])
        if k == "MOD":
            x = g(); m = rng.choice([2, 3, 5, 0.5, -3]); return N("fn", f"MOD({{0}}, {m})", lambda row, x=x, m=m: x.ev(row) - m * math.floor(x.ev(row) / m), 9, "num").with_args([x])
        if k == "POWER":
            x, y = g(), lit_n(rng.choice([2, 3])); return N("fn", "POWER({0}, {1})", lambda row, x=x, y=y: power(x.ev(row), y.ev(row)), 9, "num").with_args([x, y])
        if k in ("MAX", "MIN"):
            x, y = g(), g(); f = max if k == "MAX" else min
            return N("fn", k + "({0}, {1})", lambda row, x=x, y=y, f=f: f(x.ev(row), y.ev(row)), 9, "num").with_args([x, y])
        if k == "IF":
            c, x, y = g("bool"), g(), g()
            return N("fn", "IF({0}, {1}, {2})", lambda row, c=c, x=x, y=y: x.ev(row) if c.ev(row) else y.ev(row), 9, "num").with_args([c, x, y])
        if k == "IFS":
            c1, x, c2, y, z = g("bool"), g(), g("bool"), g(), g()
            return N("fn", "IFS({0}, {1}, {2}, {3}, TRUE, {4})", lambda row, c1=c1, x=x, c2=c2, y=y, z=z: x.ev(row) if c1.ev(row) else y.ev(row) if c2.ev(row) else z.ev(row), 9, "num").with_args([c1, x, c2, y, z])
        if k == "IFERROR":
            x, y = g(), g()
            def ev(row, x=x, y=y):
                try:
                    return x.ev(row)
                except Err:
                    return y.ev(row)
            return N("fn", "IFERROR({0}, {1})", ev, 9, "num").with_args([x, y])
        if k == "LEN":
            t = g("text"); return N("fn", "LEN({0})", lambda row, t=t: float(len(t.ev(row))), 9, "num").with_args([t])
        if k == "FIND":
            t = g("text"); sub = rng.choice(["a", "x", " ", "N", "1"])
            def ev(row, t=t, sub=sub):
                i = t.ev(row).find(sub)
                if i < 0: raise Err("find")
                return float(i + 1)
            return N("fn", f'FIND("{sub}", {{0}})', ev, 9, "num").with_args([t])
        if k == "VALUE":
            t = g("text")
            def ev(row, t=t):
                try: return float(t.ev(row).strip().replace(",", ""))
                except ValueError: raise Err("value")
            return N("fn", "VALUE({0})", ev, 9, "num").with_args([t])
        if k in ("DAY", "MONTH", "YEAR", "WEEKDAY"):
            x = gen(rng, "date", depth - 1, cols)
            f = {"DAY": lambda v: v.day, "MONTH": lambda v: v.month, "YEAR": lambda v: v.year, "WEEKDAY": lambda v: (v.isoweekday() % 7) + 1}[k]
            return N("fn", f"{k}({{0}})", lambda row, x=x, f=f: float(f(x.ev(row))), 9, "num").with_args([x])
        if k == "DAYS":
            x, y = gen(rng, "date", depth - 1, cols), gen(rng, "date", depth - 1, cols)
            return N("fn", "DAYS({0}, {1})", lambda row, x=x, y=y: float((x.ev(row) - y.ev(row)).days), 9, "num").with_args([x, y])
        if k == "agg":
            c = rng.choice(["a", "b"]); f = rng.choice(["SUM", "AVERAGE", "MIN", "MAX", "MEDIAN", "STDEV", "COUNT"])
            def ev(row, c=c, f=f, cols=cols):
                xs = [float(v) for v in cols[c]]
                return {"SUM": sum, "AVERAGE": lambda v: sum(v) / len(v), "MIN": min, "MAX": max, "MEDIAN": lambda v: float(np.median(v)), "STDEV": lambda v: float(np.std(v, ddof=1)) if len(v) > 1 else (_ for _ in ()).throw(Err("n")), "COUNT": len}[f](xs)
            return N("fn", f"{f}({c})", ev, 9, "num")
        if k == "COUNTIF":
            c = rng.choice(["s", "b", "a"]); crit = rng.choice(["x", "north", ">1", "<=0", "<>x", "12", "NORTH"])
            return N("fn", f'COUNTIF({c}, "{crit}")', lambda row, c=c, crit=crit, cols=cols: float(sum(crit_match(crit, v) for v in cols[c])), 9, "num")
        if k == "SUMIFS":
            crit = rng.choice([">1", "<=0", "<>2", "0"]); tc = rng.choice(["b", "a"])
            return N("fn", f'SUMIFS(a, {tc}, "{crit}")', lambda row, crit=crit, tc=tc, cols=cols: float(sum(av for av, cv in zip(cols["a"], cols[tc]) if crit_match(crit, cv))), 9, "num")
        if k == "IDX":
            v = rng.choice(["s", "b"])
            return N("fn", f"INDEX(a, MATCH({v}, {v}, 0))", lambda row, v=v, cols=cols, row_i=None: None, 9, "num")  # replaced in evaluate
    if ty == "text":
        if leaf:
            c = rng.choice(["s", "lit", "s"])
            if c == "lit": w = rng.choice(["x", "Ab", "a b", "N", "-"]); return N("lit", f'"{w}"', lambda r, w=w: w, 9, "text")
            return N("col", "s", lambda r: r["s"], 9, "text")
        k = rng.choice(["&", "UPPER", "LOWER", "TRIM", "PROPER", "LEFT", "RIGHT", "MID", "SUBSTITUTE", "IF", "TEXT", "CONCAT", "numcat", "IFERROR"])
        g = lambda t="text": gen(rng, t, depth - 1, cols)
        if k == "&":
            l, r = g(), g(); return N("bin", ("&", l, r), lambda row, l=l, r=r: l.ev(row) + r.ev(row), PREC["&"], "text")
        if k == "numcat":
            l, r = g(), g("num"); return N("bin", ("&", l, r), lambda row, l=l, r=r: l.ev(row) + num_text(r.ev(row)), PREC["&"], "text")
        if k in ("UPPER", "LOWER", "TRIM", "PROPER"):
            x = g(); f = {"UPPER": str.upper, "LOWER": str.lower, "TRIM": trim, "PROPER": proper}[k]
            return N("fn", f"{k}({{0}})", lambda row, x=x, f=f: f(x.ev(row)), 9, "text").with_args([x])
        if k in ("LEFT", "RIGHT"):
            x = g(); m = rng.choice([0, 1, 2, 3, 20])
            f = (lambda t, m=m: t[:m]) if k == "LEFT" else (lambda t, m=m: t[max(len(t) - m, 0):] if m else "")
            return N("fn", f"{k}({{0}}, {m})", lambda row, x=x, f=f: f(x.ev(row)), 9, "text").with_args([x])
        if k == "MID":
            x = g(); st, ln = rng.choice([1, 2, 3, 5]), rng.choice([0, 1, 2, 10])
            return N("fn", f"MID({{0}}, {st}, {ln})", lambda row, x=x, st=st, ln=ln: x.ev(row)[st - 1: st - 1 + ln], 9, "text").with_args([x])
        if k == "SUBSTITUTE":
            x = g(); old, new = rng.choice([("a", "A"), (" ", "_"), ("x", ""), ("N", "n")])
            return N("fn", f'SUBSTITUTE({{0}}, "{old}", "{new}")', lambda row, x=x, old=old, new=new: x.ev(row).replace(old, new), 9, "text").with_args([x])
        if k == "IF":
            c, x, y = g("bool"), g(), g()
            return N("fn", "IF({0}, {1}, {2})", lambda row, c=c, x=x, y=y: x.ev(row) if c.ev(row) else y.ev(row), 9, "text").with_args([c, x, y])
        if k == "IFERROR":
            x, y = gen(rng, "num", depth - 1, cols), g()
            def ev(row, x=x, y=y):
                try: return num_text(x.ev(row))
                except Err: return y.ev(row)
            return N("fn", "IFERROR({0} & \"\", {1})", ev, 9, "text").with_args([x, y])
        if k == "TEXT":
            x = gen(rng, "num", depth - 1, cols); fm = rng.choice(["0", "0.0", "0.00", "#,##0", "0%", "0.0%"])
            return N("fn", f'TEXT({{0}}, "{fm}")', lambda row, x=x, fm=fm: text_fmt(x.ev(row), fm), 9, "text").with_args([x])
        if k == "CONCAT":
            x, y = g(), g(); return N("fn", "CONCAT({0}, {1})", lambda row, x=x, y=y: x.ev(row) + y.ev(row), 9, "text").with_args([x, y])
        if k == "REPT":
            x = g(); m = rng.choice([0, 1, 3]); return N("fn", f"REPT({{0}}, {m})", lambda row, x=x, m=m: x.ev(row) * m, 9, "text").with_args([x])
    if ty == "bool":
        if leaf and rng.random() < .5:
            return N("col", "f", lambda r: bool(r["f"]), 9, "bool")
        k = rng.choice(["cmp", "cmp", "cmp", "tcmp", "AND", "OR", "NOT", "contains", "EXACT", "dcmp"])
        g = lambda t="num": gen(rng, t, depth - 1, cols)
        if k == "cmp":
            l, r = g(), g(); op = rng.choice(["=", "<>", "<", ">", "<=", ">="])
            f = {"=": lambda x, y: x == y, "<>": lambda x, y: x != y, "<": lambda x, y: x < y, ">": lambda x, y: x > y, "<=": lambda x, y: x <= y, ">=": lambda x, y: x >= y}[op]
            return N("bin", (op, l, r), lambda row, l=l, r=r, f=f: f(l.ev(row), r.ev(row)), PREC["cmp"], "bool")
        if k == "tcmp":
            l, r = g("text"), g("text"); op = rng.choice(["=", "<>", "<", ">"])
            f = {"=": lambda x, y: x == y, "<>": lambda x, y: x != y, "<": lambda x, y: x.lower() < y.lower(), ">": lambda x, y: x.lower() > y.lower()}[op]
            return N("bin", (op, l, r), lambda row, l=l, r=r, f=f: f(l.ev(row), r.ev(row)), PREC["cmp"], "bool")
        if k == "dcmp":
            l, r = gen(rng, "date", depth - 1, cols), gen(rng, "date", depth - 1, cols); op = rng.choice(["=", "<", ">="])
            f = {"=": lambda x, y: x == y, "<": lambda x, y: x < y, ">=": lambda x, y: x >= y}[op]
            return N("bin", (op, l, r), lambda row, l=l, r=r, f=f: f(l.ev(row), r.ev(row)), PREC["cmp"], "bool")
        if k in ("AND", "OR"):
            x, y = g("bool"), g("bool"); f = (lambda p, q: p and q) if k == "AND" else (lambda p, q: p or q)
            return N("fn", k + "({0}, {1})", lambda row, x=x, y=y, f=f: f(x.ev(row), y.ev(row)), 9, "bool").with_args([x, y])
        if k == "NOT":
            x = g("bool"); return N("fn", "NOT({0})", lambda row, x=x: not x.ev(row), 9, "bool").with_args([x])
        if k == "ISNUMBER":
            x = g("num"); return N("fn", "ISNUMBER({0})", lambda row, x=x: True, 9, "bool").with_args([x])
        if k == "contains":
            t = g("text"); sub = rng.choice(["a", "x", "N", " "])
            return N("fn", f'CONTAINS({{0}}, "{sub}")', lambda row, t=t, sub=sub: sub.lower() in t.ev(row).lower(), 9, "bool").with_args([t])
        if k == "EXACT":
            x, y = g("text"), g("text"); return N("fn", "EXACT({0}, {1})", lambda row, x=x, y=y: x.ev(row) == y.ev(row), 9, "bool").with_args([x, y])
    if ty == "date":
        if leaf:
            return N("col", "d", lambda r: r["d"], 9, "date")
        k = rng.choice(["add", "sub", "EDATE", "EOMONTH"])
        x = gen(rng, "date", depth - 1, cols)
        if k in ("add", "sub"):
            m = rng.choice([1, 7, 30, 365]); sg = 1 if k == "add" else -1
            return N("bin", ("+" if k == "add" else "-", x, lit_n(m)), lambda row, x=x, m=m, sg=sg: x.ev(row) + dt.timedelta(days=sg * m), PREC["+"], "date")
        m = rng.choice([1, -1, 12, 3])
        f = edate if k == "EDATE" else eomonth
        return N("fn", f"{k}({{0}}, {m})", lambda row, x=x, m=m, f=f: f(x.ev(row), m), 9, "date").with_args([x])
    raise ValueError(ty)


def _with_args(self, args):
    self.args = args
    return self


N.with_args = _with_args


def render(n: N, parent_prec=0, right=False) -> str:
    if n.kind in ("lit", "col"):
        return n.text if n.kind != "lit" or not n.text.startswith("-") else n.text
    if n.kind == "bin":
        op, l, r = n.text
        p = n.prec
        ls, rs = render(l, p, False), render(r, p, True)
        s = f"{ls}{op}{rs}" if op in ("^",) else f"{ls} {op} {rs}"
        return f"({s})" if p < parent_prec or (p == parent_prec and right) else s
    if n.kind == "neg":
        x = render(n.text, PREC["neg"], False)
        s = f"-{x}"
        return f"({s})" if PREC["neg"] < parent_prec else s
    if n.kind == "pct":
        x = render(n.text, PREC["%"], False)
        s = f"{x}%"
        return f"({s})" if PREC["%"] < parent_prec else s
    if n.kind == "fn":
        args = getattr(n, "args", [])
        return n.text.format(*[render(a, 0) for a in args]) if args else n.text
    raise ValueError(n.kind)


def evaluate(n: N, df: pd.DataFrame, cols):
    out = []
    for i in range(len(df)):
        row = {c: (df[c].iat[i].date() if c == "d" else df[c].iat[i]) for c in df.columns}
        try:
            out.append(n.ev(row))
        except Err as e:
            out.append(Err)
    return out


def app_value(v):
    if isinstance(v, pd.Timestamp): return v.date()
    return nn(v)


def t_formula(rng):
    df = data(rng)
    cols = {c: df[c].tolist() for c in df.columns}
    ty = rng.choice(["num", "num", "text", "bool", "date"])
    tree = gen(rng, ty, rng.randint(1, 3), cols)
    if "INDEX(a, MATCH" in render(tree): return None, None
    f = "=" + render(tree)
    want = evaluate(tree, df, cols)
    try:
        g, o = apply("add_column", "t", dict(name="r", formula=f), {"t": df})
    except OpError as e:
        return f"REFUSED {f} : {str(e)[:150]}", (df, f)
    got = [app_value(v) for v in o["t"]["r"].tolist()]
    errs = []
    for i, (w, gv) in enumerate(zip(want, got)):
        if w is Err:
            if gv is None or (isinstance(gv, float) and (math.isinf(gv) or math.isnan(gv))): continue
            errs.append(f"row {i}: reference says error, app gives {gv!r}")
            continue
        if isinstance(w, dt.date) and isinstance(gv, dt.date):
            ok = w == gv
        elif isinstance(w, bool) or isinstance(gv, bool):
            ok = gv is not None and bool(gv) == bool(w) and isinstance(gv, (bool, np.bool_, int, float))
        elif isinstance(w, str):
            ok = gv == w
        else:
            ok = gv is not None and not isinstance(gv, str) and close(float(w), gv)
        if not ok:
            errs.append(f"row {i}: app {gv!r} expected {w!r}")
    return (f"{f}  ->  " + "; ".join(errs[:2]) if errs else None), (df, f)


TESTS = {"formula": t_formula}


def run(seed, n, only=None):
    bad = collections.defaultdict(list)
    counts = collections.Counter(); skipped = 0
    for sd in range(seed, seed + n):
        rng = random.Random(f"f{sd}")
        try:
            d, info = t_formula(rng)
        except Exception:
            d, info = "REFERENCE/APP CRASH " + traceback.format_exc(limit=-2).strip().splitlines()[-1][:200], None
        if d is None and info is None: skipped += 1; continue
        counts["cases"] += 1
        if d: bad[re.sub(r"[\d.]+", "N", d.split("->")[-1])[:60] if "->" in d else d[:60]].append((sd, d))
    print(f"formula {counts['cases']} cases ({skipped} skipped), {sum(len(v) for v in bad.values())} differ")
    for k, v in sorted(bad.items(), key=lambda kv: -len(kv[1]))[:25]:
        print(f"  {len(v):3d}x seed {v[0][0]}: {v[0][1][:330]}")
    return sum(len(v) for v in bad.values())
