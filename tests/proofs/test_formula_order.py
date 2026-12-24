"""EVERY CASE: a formula is calculated in Excel's order, however its operators are nested.

A mistake in the order of calculation is always between an operator and what stands directly beside it, possibly behind a minus
sign (2 ^ -x ^ y). So this looks at every operator with every formula of up to two operators on its left and on its right,
with and without brackets: 18,000 formulas, all there are of this size. Longer ones are made of the same steps: reading and
writing an operator looks only at the operators next to it.
"""

import ast
import itertools
import math

import numpy as np
import pandas as pd
import pytest

from bamboosheet import formula
from bamboosheet.codegen import OpError

# Excel, loosest first: comparisons, &, + -, * /, ^, minus sign, %. All go from left to right.
LEVEL = {"=": 1, "<": 1, "&": 2, "+": 3, "-": 3, "*": 4, "/": 4, "^": 5, "neg": 6, "%": 7, "leaf": 8}
BINARY = [op for op in LEVEL if LEVEL[op] < 6]


def level(t):
    return LEVEL[t[0]]


def excel(t, full=False):
    """The tree as a formula: with only the brackets Excel needs, or with all of them."""
    def put(x, least):
        text = excel(x, full)
        return f"({text})" if level(x) < least or (full and x[0] != "leaf") else text

    if t[0] == "leaf":
        return t[1]
    if t[0] == "neg":
        return "-" + put(t[1], 6)
    if t[0] == "%":
        return put(t[1], 7) + "%"
    return f"{put(t[1], level(t))} {t[0]} {put(t[2], level(t) + 1)}"


LEAF = ("leaf", "a")
ONE = [("neg", LEAF), ("%", LEAF)] + [(op, LEAF, ("leaf", "b")) for op in BINARY]
SMALL = [LEAF, *ONE]
TWO = SMALL + [("neg", x) for x in ONE] + [("%", x) for x in ONE] + [(op, x, y) for op in BINARY for x, y in itertools.product(SMALL, SMALL) if (x, y) != (LEAF, LEAF)]
C = ("leaf", "c")


def around(op):
    """Every formula with `op` on top of two more levels on its left or on its right."""
    return [(op, x) for x in TWO] if op in ("neg", "%") else [t for x in TWO for t in ((op, x, C), (op, C, x))]


def parsed(text):
    """What the app reads, in the words used here."""
    def plain(n):
        if n[0] == "name":
            return ("leaf", n[1])
        if n[0] in ("neg", "pct"):
            return ("%" if n[0] == "pct" else "neg", plain(n[1]))
        if n[0] == "cat":
            return ("&", plain(n[1]), plain(n[2]))
        return ({"==": "=", "**": "^"}.get(n[1], n[1]), plain(n[2]), plain(n[3]))

    return plain(formula.Parser(formula.tokenize(text)).parse())


@pytest.mark.parametrize("op", [*BINARY, "neg", "%"])
def test_every_formula_is_read_in_excels_order(op):
    for t in around(op):
        assert parsed(excel(t)) == t, excel(t)
        assert parsed(excel(t, full=True)) == t, excel(t, full=True)


PYTHON = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.Pow: "^", ast.Eq: "=", ast.Lt: "<"}


def of_python(n):
    """What Python makes of the code that was written, in the same words."""
    if isinstance(n, ast.Subscript):
        return ("leaf", n.slice.value)
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
        return ("neg", of_python(n.operand))
    if isinstance(n, ast.BinOp):
        if isinstance(n.op, ast.Div) and isinstance(n.right, ast.Constant):
            assert n.right.value == 100
            return ("%", of_python(n.left))
        return (PYTHON[type(n.op)], of_python(n.left), of_python(n.right))
    if isinstance(n, ast.Compare) and len(n.ops) == 1:
        return (PYTHON[type(n.ops[0])], of_python(n.left), of_python(n.comparators[0]))
    if isinstance(n, ast.Call) and n.func.attr == "astype":  # true/false as 1 and 0
        inner = of_python(n.func.value)
        assert inner[0] in "=<", ast.unparse(n)
        return inner
    raise AssertionError(ast.unparse(n))


def has(t, ops):
    return t[0] in ops or any(isinstance(x, tuple) and has(x, ops) for x in t[1:])


def orders_yes_no(t):
    """(a = b) < c: which of yes/no and a number is the smaller one is refused in a sentence."""
    return t[0] == "<" and (t[1][0] in "=<") != (t[2][0] in "=<") or any(isinstance(x, tuple) and orders_yes_no(x) for x in t[1:])


@pytest.mark.parametrize("op", [op for op in [*BINARY, "neg", "%"] if op != "&"])
def test_the_code_calculates_in_the_same_order(op):
    df = pd.DataFrame({c: [1.5] for c in "abc"})
    for t in around(op):
        if has(t, "&"):  # text: the pieces of & are wrapped in calls of their own
            continue
        if orders_yes_no(t):
            with pytest.raises(OpError):
                formula.translate(excel(t), df, "t")
            continue
        code = formula.translate(excel(t), df, "t")
        assert of_python(ast.parse(code, mode="eval").body) == t, (excel(t), code)


VALUES = {"a": 3, "b": 0.5, "c": 2}


def worth(t):
    """The value by the rules of arithmetic, None where there is none (a division by zero, a root of a negative number)."""
    if t[0] == "leaf":
        return VALUES[t[1]]
    x = [worth(p) for p in t[1:]]
    if None in x:
        return None
    try:
        v = {"neg": lambda a: -a, "%": lambda a: a / 100, "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b,
             "/": lambda a, b: a / b, "^": lambda a, b: a**b}[t[0]](*x)
    except (ZeroDivisionError, OverflowError):
        return None
    return None if isinstance(v, complex) else v


@pytest.mark.parametrize("op", ["+", "-", "*", "/", "^", "neg", "%"])
def test_numbers_written_in_a_formula_are_worked_out_in_that_order(op):
    df = pd.DataFrame({"a": [1.0]})
    seen = 0
    for t in around(op):
        want = None if has(t, "&=<") else worth(t)
        if want is None:
            continue
        text = excel(t)
        for name, v in VALUES.items():
            text = text.replace(name, str(v))
        got = eval(formula.translate(text, df, "t"), {"pd": pd, "np": np, "t": df})
        assert math.isclose(got, want, rel_tol=1e-9), (text, got, want)
        seen += 1
    assert seen > 100
