"""PROVED: + - * and minus on whole numbers never wrap around and never crash, for every column of every whole-number type.

A computer keeps a whole number in 8 to 64 bits. When a result does not fit, pandas silently gives a wrong number (200 + 100 is
44 in 8 bits). `Emitter.no_wrap` decides from the smallest and largest value of a column whether to write the plain code, to
make the column wider, or to go on with decimals. Here the real `no_wrap` runs on unknown numbers (see prover.py).

Taken as given: numpy and pandas work in the type numpy's own promotion rules say, and refuse a number written in the
formula that does not fit the type of the column.
"""

import itertools
import operator

import numpy as np
import pandas as pd
import pytest
import z3

from bamboosheet import formula
from bamboosheet.formula import E, Emitter
from prover import every_path, times

TYPES = [(bits, signed, blanks) for bits in (8, 16, 32, 64) for signed in (True, False) for blanks in (False, True)]
PLAIN = [t for t in TYPES if not t[2]]
OPS = {"+": operator.add, "-": operator.sub, "*": operator.mul}


def limits(bits, signed):
    return (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1) if signed else (0, 2**bits - 1)


def within(x, lo, hi):
    return z3.And(lo <= x, x <= hi)


def ends(low, mid, high):
    """mid lies between the two others, whichever of them is the smaller one."""
    return z3.Or(z3.And(low <= mid, mid <= high), z3.And(high <= mid, mid <= low))


def times_facts(x, a, b, y, c, d, times):
    """x in a..b times y in c..d: with one side fixed, the product lies between its values at the ends of the other side."""
    return [ends(times(a, y), times(x, y), times(b, y)), ends(times(a, c), times(a, y), times(a, d)), ends(times(b, c), times(b, y), times(b, d))]


def test_a_product_lies_between_the_products_of_the_ends():
    x, a, b, y, c, d = z3.Ints("x a b y c d")
    for fact in times_facts(x, a, b, y, c, d, lambda p, q: p * q):
        s = z3.Solver()
        s.add(within(x, a, b), within(y, c, d), z3.Not(fact))
        assert s.check() == z3.unsat


class Side:
    """One side of the operator: a column (or a calculated column) of a type, or a number written in the formula."""

    def __init__(self, path, name, kind):
        self.kind, self.x = kind, z3.Int(name)  # x: the value in any one row
        if kind is None:
            self.lo = self.hi = path.int(name)
            self.e = E(name, kind="num", shape="v", extra={"span": (self.lo, self.hi)})
        else:
            self.lo, self.hi = path.int(name + "_min"), path.int(name + "_max")
            lo, hi = limits(*kind[:2])
            path.assume(lo <= self.lo.z, self.hi.z <= hi, within(self.x, self.lo.z, self.hi.z))
            self.e = E(name, kind="num", nullable=kind[2], extra={"ints": kind, "span": (self.lo, self.hi)})


@pytest.mark.parametrize("op", OPS)
def test_the_range_of_a_result(op):
    """`_interval` really gives a range that holds every result."""
    def run(path):
        l, r = Side(path, "a", TYPES[-1]), Side(path, "b", TYPES[-1])
        path.solver = z3.Solver()  # any numbers, not only those of a type
        path.assume(within(l.x, l.lo.z, l.hi.z), within(r.x, r.lo.z, r.hi.z), *times_facts(l.x, l.lo.z, l.hi.z, r.x, r.lo.z, r.hi.z, times))
        lo, hi = formula._interval(op, (l.lo, l.hi), (r.lo, r.hi))
        path.prove(within(times(l.x, r.x) if op == "*" else OPS[op](l.x, r.x), lo.z, hi.z), f"the range of {op}")
        return path.possible()

    assert every_path(run)


def check(path, op, sides):
    em = Emitter(pd.DataFrame(), "t")
    out = em.no_wrap(op, *(s.e for s in sides))
    if not path.possible():
        return False
    known, after = out[2], out[:2]
    if any(s.kind and not e.extra.get("ints") for s, e in zip(sides, after)):  # worked out in decimals: cannot wrap
        assert em.notes, "decimals are used without saying so"
        return True
    kinds = [e.extra["ints"] for s, e in zip(sides, after) if s.kind]
    dtype = np.result_type(*(np.dtype(f"{'i' if signed else 'u'}{bits // 8}") for bits, signed, _ in kinds))
    if dtype.kind not in "iu":  # int64 with uint64: numpy itself works in decimals
        assert not known
        return True
    lo, hi = limits(dtype.itemsize * 8, dtype.kind == "i")
    for s in sides:
        path.prove(within(s.x, lo, hi), f"a value of {op} fits {dtype}")
    x = [s.x for s in sides]
    result = -x[0] if op == "neg" else times(*x) if op == "*" else OPS[op](*x)
    path.prove(within(result, lo, hi), f"the result of {op} fits {dtype}")
    # what is passed on to the next operator is true, so the proof holds for formulas of any length
    assert known["ints"] == (dtype.itemsize * 8, dtype.kind == "i", any(k[2] for k in kinds))
    path.prove(within(result, *(getattr(v, "z", v) for v in known["span"])), f"the range kept for the result of {op}")
    return True


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("left", TYPES, ids=lambda t: f"{'' if t[1] else 'u'}int{t[0]}{'?' if t[2] else ''}")
def test_no_calculation_wraps_or_crashes(op, left, monkeypatch):
    def run(path, pair):
        sides = [Side(path, n, k) for n, k in zip("ab", pair)]
        if op == "*":  # its range has many cases: use only what is proved about it above, some range that holds every product
            lo, hi = path.int("lowest"), path.int("highest")
            path.assume(within(times(sides[0].x, sides[1].x), lo.z, hi.z))
            monkeypatch.setattr(formula, "_interval", lambda *a: (lo, hi))
        return check(path, op, sides)

    for pair in [(left, None), (None, left)] + [(left, right) for right in PLAIN]:
        assert every_path(lambda path: run(path, pair)), (op, pair)  # at least one way: not proved about nothing


def test_minus_a_column_never_wraps():
    for kind in TYPES:
        assert every_path(lambda path: check(path, "neg", [Side(path, "a", kind)]))


def test_ranges_of_powers():
    """Powers are not in Z3's reach, so `_interval` is checked for every range within -6..6 and every power up to 5."""
    for a in itertools.combinations_with_replacement(range(-6, 7), 2):
        for b in itertools.combinations_with_replacement(range(6), 2):
            lo, hi = formula._interval("**", a, b)
            for x in range(a[0], a[1] + 1):
                assert all(lo <= x**y <= hi for y in range(b[0], b[1] + 1)), (a, b, x)


def edge_cases():
    """Every pair of values around the limits of the small types, really calculated: what the proof takes as given is true."""
    near = sorted({v + d for v in (-(2**15), -(2**7), 0, 2**7, 2**8, 2**15, 2**16) for d in (-1, 0, 1)})
    for name in ("int8", "uint8", "UInt8", "int16", "uint16", "uint64"):
        info = np.iinfo(name.lower())
        yield name, [v for v in near if info.min <= v <= info.max], near


@pytest.mark.parametrize("dtype,cells,numbers", list(edge_cases()), ids=lambda v: v if isinstance(v, str) else "")
def test_the_code_gives_the_true_numbers_at_the_limits(dtype, cells, numbers):
    for v in cells:
        df = pd.DataFrame({"n": pd.array([v], dtype=dtype)})
        for k in numbers:
            for op, f in OPS.items():
                for text, want in ((f"=n {op} {k}", f(v, k)), (f"={k} {op} n", f(k, v))):
                    code = formula.translate(text, df, "t")
                    assert eval(code, {"pd": pd, "np": np, "t": df}).tolist() == [want], (text, v, code)


@pytest.mark.parametrize("dtype", ["int8", "Int8", "int64", "float64"])
def test_powers_have_the_right_sign_and_size(dtype):
    for b, p in itertools.product(range(-4, 5), repeat=2):
        if b == 0 and p <= 0:
            continue  # Excel: an error
        df = pd.DataFrame({"b": pd.array([b], dtype=dtype), "p": pd.array([p], dtype=dtype)})
        for text in ("=b ^ p", f"=({b}) ^ p", f"=b ^ ({p})", f"=({b}) ^ ({p})", f"=b ^ {p}"):
            out = eval(formula.translate(text, df, "t"), {"pd": pd, "np": np, "t": df})
            assert (out.tolist() if hasattr(out, "tolist") and np.ndim(out) else [out]) == [pytest.approx(float(b) ** p)], (text, b, p)


@pytest.mark.parametrize("dtype", ["int8", "uint8", "UInt8", "int32", "uint64"])
@pytest.mark.parametrize("fn", ["MAX(n)", "MIN(n)", "LARGE(n, 1)", "SMALL(n, 1)", "SUM(n)", "INDEX(n, 1)"])
def test_a_single_value_of_a_column_does_not_wrap_either(dtype, fn):
    v = 100
    df = pd.DataFrame({"n": pd.array([v], dtype=dtype)})
    for k in (-300, -3, 100, 300, 2**32):
        for op, f in OPS.items():
            for text, want in ((f"={fn} {op} {k}", f(v, k)), (f"={k} {op} {fn}", f(k, v)), (f"={fn} {op} n", f(v, v)), (f"={fn} {op} {fn}", f(v, v)), (f"=-{fn}", -v)):
                out = eval(formula.translate(text, df, "t"), {"pd": pd, "np": np, "t": df})
                assert (out.tolist() if np.ndim(out) else [out]) == [want], (text, out)
