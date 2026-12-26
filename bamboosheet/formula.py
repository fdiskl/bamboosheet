"""Excel-style formulas for whole columns, translated to a pandas expression.

    translate("=price * qty", df, "sales")  ->  'sales["price"] * sales["qty"]'

A tokenizer and a recursive descent parser build a small tree; the emitter then writes Python with only the
parentheses that Python needs, tracking for every piece whether it is a Series, a numpy array or a single value
and what kind of data it holds, so that the code is correct and no longer than it has to be.
"""

from __future__ import annotations

import ast
import difflib
import math
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import numpy as np
import pandas as pd

from . import same
from .codegen import OpError, lit

# --------------------------------------------------------------------------------------------------
# tokens

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"]|"")*")
  | (?P<col>\[(?:[^\[\]]|\[[^\[\]]*\]|\]\])*\])
  | (?P<val>\$[^\W\d]\w*)
  | (?P<sub>[^\W\d]\w*?_(?:\{\s*i\s*(?:[+-]\s*\d+)?\s*\}|\(\s*i\s*(?:[+-]\s*\d+)?\s*\)))
  | (?P<name>[^\W\d]\w*)
  | (?P<op>\*\*|<>|<=|>=|==|!=|[=<>+\-*/^&%(),;])
    """,
    re.X,
)
_CELL = re.compile(r"\$?[A-Za-z]{1,3}\$?\d{1,7}")
_SUBSCRIPT = re.compile(r"\s*(?:i\s*(?:([+-])\s*(\d+))?|([+-])\s*(\d+))\s*")
AMBIGUOUS = "{row} does not say which row it means. For the row below write [i+1] (or [+1]); for the row above write [i-1]."
ROW_HELP = ("Another row is written price[i-1] for the row above and price[i+1] for the row below (or PREV(price), NEXT(price)). "
            "price[i-12] looks 12 rows up whatever the group: to stay inside each product or region write PREVIOUS(price, 12, product).")


def subscript(text: str) -> int | None:
    """The row offset written in price[i-1] (-1), price[+1] (1) or price[i] (0); None when the text is not such a subscript."""
    m = _SUBSCRIPT.fullmatch(text)
    if m is None:
        return None
    sign, n = (m.group(1), m.group(2)) if m.group(2) else (m.group(3), m.group(4))
    return 0 if n is None else int(n) if sign == "+" else -int(n)


def _sub_text(text: str) -> tuple[str, int]:
    """price_(i-1) -> ("price", -1)."""
    base, _, rest = text.rpartition("_")
    return base, subscript(rest[1:-1])


def list_values(values: dict) -> str:
    def show(v):
        v = v.item() if isinstance(v, np.generic) else v
        return f"{v:.10g}" if isinstance(v, float) else str(v)

    return ", ".join(f"${k} ({show(v)})" for k, v in list(values.items())[:8]) + (", ..." if len(values) > 8 else "")


def unknown_value(name: str, values: dict) -> str:
    if not values:
        return f'There is no single cell called "${name}". There are no single cells yet: type =AVERAGE(price) or 100 into the empty cell above the table to make one.'
    near = difflib.get_close_matches(name, list(values), n=1, cutoff=0.6)
    hint = f" Did you mean ${near[0]}?" if near else ""
    return f'There is no single cell called "${name}".{hint} The single cells are: {list_values(values)}.'


def single_cells_hint(values: dict) -> str:
    where = f"The single cells are: {list_values(values)}." if values else "There are no single cells yet: type =AVERAGE(price) or 100 into the empty cell above the table to make one."
    return f"Single cells have names here, not addresses like $B$1. Write $name in the formula. {where}"


_ABSOLUTE = re.compile(r"(?<![\w$])\$?[A-Za-z]{1,3}\$\d{1,7}(?!\w)|(?<![\w$])\$[A-Za-z]{1,3}\d{1,7}(?!\w)")
A1_HINT = "Formulas use column names and apply to the whole column. Try =price*2."


@dataclass
class Tok:
    kind: str  # num str col name op end
    text: str
    pos: int


def tokenize(text: str) -> list[Tok]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None:
            ch = text[pos]
            if ch == '"':
                raise OpError("A quote is never closed. Close the text with another \".")
            if ch == "[":
                raise OpError("A [ is never closed. Close the column name with ].")
            if ch in "$:" or _CELL.match(text, pos):
                raise OpError(A1_HINT)
            raise OpError(f'The formula has a character I do not understand: "{ch}".')
        kind = m.lastgroup
        if kind != "ws":
            out.append(Tok(kind, m.group(), pos))
        pos = m.end()
    out.append(Tok("end", "", len(text)))
    return semicolons(out)


def semicolons(toks: list[Tok]) -> list[Tok]:
    """A formula written with ; between the arguments (a country with a decimal comma) has its commas as decimal points:
    IF(a>1;1,5;"x") is IF(a>1, 1.5, "x")."""
    if not any(t.kind == "op" and t.text == ";" for t in toks):
        return toks
    out: list[Tok] = []
    for k, t in enumerate(toks):
        if t.kind == "op" and t.text == ";":
            out.append(Tok("op", ",", t.pos))
        elif t.kind == "op" and t.text == ",":
            before, after = toks[k - 1] if k else None, toks[k + 1]
            decimal = (before is not None and before.kind == "num" and before.text.isdigit() and before.pos + len(before.text) == t.pos
                       and after.kind == "num" and after.text[0].isdigit() and "." not in after.text and after.pos == t.pos + 1 and not (len(out) > 1 and out[-2].kind == "comma"))
            if not decimal:
                raise OpError('This formula has ";" between its arguments, so a "," can only be a decimal comma, as in 1,5. '
                              'Use ";" between all arguments, or "," between all arguments.')
            out.append(Tok("comma", ".", t.pos))  # joined with the number on both sides below
        else:
            out.append(t)
    merged: list[Tok] = []
    for t in out:
        if t.kind == "comma":
            merged[-1] = Tok("num", merged[-1].text + ".", merged[-1].pos)
        elif merged and merged[-1].kind == "num" and merged[-1].text.endswith(".") and t.kind == "num" and not merged[-1].text[:-1].count("."):
            merged[-1] = Tok("num", merged[-1].text + t.text, merged[-1].pos)
        else:
            merged.append(t)
    return merged


# --------------------------------------------------------------------------------------------------
# parser: comparison < & < + - < * / < ^ < unary - < postfix %

COMPARE = {"=": "==", "==": "==", "<>": "!=", "!=": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}


@dataclass
class Parser:
    toks: list[Tok]
    i: int = 0

    def peek(self) -> Tok:
        return self.toks[self.i]

    def take(self) -> Tok:
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def is_op(self, *ops: str) -> bool:
        t = self.peek()
        return t.kind == "op" and t.text in ops

    def parse(self):
        node = self.comparison()
        t = self.peek()
        if t.kind != "end":
            if t.text == ")":
                raise OpError('There is a ")" without a matching "(".')
            raise OpError(f'Did not expect "{t.text}" here. Is an operator or a comma missing before it?')
        return node

    def comparison(self):
        node = self.concat()
        while self.is_op(*COMPARE):
            op = COMPARE[self.take().text]
            node = ("bin", op, node, self.concat())
        return node

    def concat(self):
        node = self.additive()
        while self.is_op("&"):
            self.take()
            node = ("cat", node, self.additive())
        return node

    def additive(self):
        node = self.term()
        while self.is_op("+", "-"):
            op = self.take().text
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.power()
        while self.is_op("*", "/"):
            op = self.take().text
            node = ("bin", op, node, self.power())
        return node

    def power(self):
        node = self.unary()
        while self.is_op("^", "**"):
            self.take()
            node = ("bin", "**", node, self.unary())  # Excel: left to right, so 2^3^2 is 64
        return node

    def unary(self):
        if self.is_op("-"):
            self.take()
            return ("neg", self.unary())
        if self.is_op("+"):
            self.take()
            return self.unary()
        return self.postfix()

    def postfix(self):
        node = self.primary()
        while True:
            if self.is_op("%"):
                self.take()
                node = ("pct", node)
            elif self.peek().kind == "col" and (off := subscript(self.peek().text[1:-1])) is not None:
                self.take()
                node = ("shift", node, off)
            elif self.peek().kind == "col" and self.peek().text[1:-1].strip().isdigit() and node[0] in ("col", "call"):
                raise OpError(AMBIGUOUS.format(row=self.peek().text))
            else:
                return node

    def primary(self):
        t = self.take()
        if t.kind == "num":
            return ("num", t.text)
        if t.kind == "str":
            return ("str", t.text[1:-1].replace('""', '"'))
        if t.kind == "col":
            return ("col", t.text[1:-1].replace("]]", "]"))
        if t.kind == "val":
            return ("val", t.text[1:])
        if t.kind == "sub":
            base, off = _sub_text(t.text)
            return ("shift", ("name", base), off) if off else ("name", base)
        if t.kind == "name":
            if self.is_op("("):
                self.take()
                args = []
                if not self.is_op(")"):
                    while True:
                        if self.is_op(",", ")"):
                            raise OpError(f"{t.text.upper()} has an empty argument. Put a value between the commas.")
                        args.append(self.comparison())
                        if self.is_op(","):
                            self.take()
                            continue
                        break
                if not self.is_op(")"):
                    if self.peek().kind == "end":
                        raise OpError(f'The formula ends before the ")" that closes {t.text.upper()}( .')
                    raise OpError(f'Expected "," or ")" in {t.text.upper()}( ), found "{self.peek().text}".')
                self.take()
                return ("call", t.text.upper(), args)
            if t.text.upper() in ("TRUE", "FALSE"):
                return ("bool", t.text.upper() == "TRUE")
            if self.peek().kind == "col":  # prices[id]: a column of another sheet
                col = self.take()
                return ("ref", t.text, col.text[1:-1].replace("]]", "]"))
            return ("name", t.text)
        if t.kind == "op" and t.text == "(":
            if self.is_op(")"):
                raise OpError("There is nothing between ( and ).")
            node = self.comparison()
            if not self.is_op(")"):
                if self.peek().kind == "end":
                    raise OpError('The formula ends before the ")" that closes a "(".')
                raise OpError(f'Expected ")" but found "{self.peek().text}".')
            self.take()
            return node
        if t.kind == "end":
            raise OpError("The formula ends too soon. Something is missing after the last operator or comma.")
        if t.text == ")":
            raise OpError('There is a ")" without a matching "(".')
        raise OpError(f'Did not expect "{t.text}" here. A value, column name or function should come first.')


# --------------------------------------------------------------------------------------------------
# emitter

# Python precedence levels used here
P_TERNARY, P_BOOL_OR, P_BOOL_AND, P_NOT, P_CMP, P_OR, P_AND, P_ADD, P_MUL, P_UNARY, P_POW, P_ATOM = 0, 1, 2, 3, 4, 5, 7, 9, 10, 11, 12, 13
P_BITS = 8  # operands of & and | : comparisons, & and | inside them need parentheses


@dataclass
class E:
    """A piece of code and what is known about it."""

    code: str
    prec: int = P_ATOM
    kind: str = "any"  # num str bool date null any
    shape: str = "s"  # s Series, a numpy array, v single value
    nullable: bool = False  # a Series that may hold pd.NA
    intlike: bool = False
    val: object = None  # the value of a literal
    col: str | None = None  # code of the label when this is a plain column
    extra: dict = field(default_factory=dict)

    def at(self, prec: int) -> str:
        return f"({self.code})" if self.prec < prec else self.code


def _number(value, **kw) -> E:
    """A number written as code: a negative one binds like a unary minus (-0.03 ** 2 is -0.0009 in Python), so it gets that precedence."""
    code = repr(value)
    return E(code, P_UNARY if code.startswith("-") else P_ATOM, "num", "v", val=value, **kw)


def _element(x: E, total: bool = False) -> dict:
    """What is known of one value taken from the whole-number column x (its largest, the third, ...), so that no_wrap can work on it:
    the same type and range as the column (the largest of a column that can be blank can be blank), or for a total the 64-bit type a total comes in."""
    ints = x.extra.get("ints")
    sp = _span(x)
    if not ints or sp is None or x.shape == "v":
        return {}
    if not total:
        return {"ints": ints, "span": x.extra["span"]}
    n = x.extra.get("n")
    if n is None:
        return {}
    res = (min(0, n * sp[0]), max(0, n * sp[1]))
    lo, hi = _int_bounds(64, ints[1])
    return {"ints": (64, ints[1], False), "span": res} if lo <= res[0] and res[1] <= hi else {}


def _kind(dtype) -> str:
    from .ops import kind_of

    k = kind_of(dtype)
    return {"int": "num", "float": "num", "bool": "bool", "date": "date", "str": "str"}.get(k, "any")


def _shape(*es: E) -> str:
    shapes = {e.shape for e in es}
    return "s" if "s" in shapes else "a" if "a" in shapes else "v"


def _int_info(dtype):
    """(bits, signed, can hold blanks) of a whole-number dtype."""
    from .ops import is_nullable

    base = getattr(dtype, "numpy_dtype", dtype)
    return (np.dtype(base).itemsize * 8, np.dtype(base).kind == "i", is_nullable(dtype))


def _lazy_span(s: pd.Series):
    box: list = []

    def span():
        if not box:
            v = s.dropna()
            box.append((int(v.min()), int(v.max())) if len(v) else (0, 0))
        return box[0]

    return span


def _int_bounds(bits: int, signed: bool) -> tuple[int, int]:
    return (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if signed else (0, (1 << bits) - 1)


def _span(e: E):
    """The smallest and largest whole number e can be (from the data and the numbers written in the formula), else None."""
    if isinstance(e.val, int) and not isinstance(e.val, bool):
        return (e.val, e.val)
    f = e.extra.get("span")
    return f() if callable(f) else f


def _interval(op: str, a: tuple, b: tuple):
    """The range of whole numbers `a op b` can take (exact, Python integers cannot wrap), None when it is far too large to matter."""
    if op == "+":
        return (a[0] + b[0], a[1] + b[1])
    if op == "-":
        return (a[0] - b[1], a[1] - b[0])
    if op == "*":
        c = [x * y for x in a for y in b]
        return (min(c), max(c))
    m = max(abs(a[0]), abs(a[1]))  # **, with a power of 0 or more
    if m > 1 and b[1] * m.bit_length() > 200:
        return None
    top = max(m ** b[1], 1)
    return ((0 if a[0] == 0 else a[0] ** b[0]), top) if a[0] >= 0 else (-top, top)


_WRAP_NOTE = ("Some results do not fit in whole numbers of 64 bits (about 9.2 quintillion), so they are worked out as decimal numbers (floats): "
              "a result above 9 quadrillion is rounded to about 15 digits.")


def _fold(op: str, l: E, r: E):
    """The value of arithmetic on two numbers written in the formula (None when there are none or it has no value)."""
    a, b = l.val, r.val
    if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return None
    try:
        value = {"+": a + b, "-": a - b, "*": a * b, "/": a / b if b else None, "**": a**b, "%": a % b if b else None, "//": a // b if b else None}[op]
    except (OverflowError, ZeroDivisionError, ValueError):
        return None
    return value if isinstance(value, (int, float)) else None


# Excel functions that give a list or a table, which cannot be one column of this sheet, or that work in another way here
NOT_HERE = {
    "UNIQUE": "UNIQUE gives a shorter list, so it cannot fill a column of this sheet. To count the different values write COUNTUNIQUE(column) "
              "(or COUNTA(UNIQUE(column))). To list them, use Remove duplicates (Clean menu) on a copy of the sheet; "
              "to count how often each one occurs, use Count values or Summarize by group.",
    "SORT": "SORT gives a reordered copy, which cannot fill a column of this sheet. Use Sort on the sheet itself.",
    "FILTER": "FILTER gives fewer rows, which cannot fill a column of this sheet. Use Filter on the sheet.",
    "TRANSPOSE": "TRANSPOSE turns rows into columns, which cannot fill a column of this sheet. Use Rotate rows and columns (Analyze menu), or write df.T as code.",
    "SEQUENCE": "SEQUENCE is not needed: ROW() gives 1, 2, 3, ... down the rows, and ROW() - 1 starts at 0.",
    "HLOOKUP": "HLOOKUP looks along a row. Sheets here have their keys in columns: use XLOOKUP(key, sheet[keys], sheet[values]) or INDEX(sheet[values], MATCH(key, sheet[keys], 0)).",
    "LOOKUP": "LOOKUP is replaced by XLOOKUP(key, sheet[keys], sheet[values]) or INDEX(sheet[values], MATCH(key, sheet[keys], 0)).",
    "INDIRECT": "INDIRECT builds a cell address from text. Cells have no addresses here: use a column name, or XLOOKUP / INDEX with MATCH.",
    "SUBTOTAL": "SUBTOTAL is for filtered lists. Filter the sheet and use SUM(column), AVERAGE(column) and the like: they count the rows that are there.",
    "AGGREGATE": "AGGREGATE is for filtered lists. Filter the sheet and use SUM(column), AVERAGE(column) and the like.",
}
SAME_AS = {"AVG": "AVERAGE", "MEAN": "AVERAGE", "LENGTH": "LEN", "SUBSTR": "MID", "SUBSTRING": "MID", "IFNULL": "IFBLANK", "ISNULL": "ISBLANK", "ISEMPTY": "ISBLANK",
           "COUNTDISTINCT": "COUNTUNIQUE", "DISTINCTCOUNT": "COUNTUNIQUE", "NUNIQUE": "COUNTUNIQUE", "STD": "STDEV", "STDDEV": "STDEV", "LAG": "PREVIOUS",
           "LEAD": "NEXT", "SHIFT": "PREVIOUS", "RUNNINGTOTAL": "CUMSUM", "CUMULATIVE": "CUMSUM", "TOSTRING": "TEXT", "TONUMBER": "VALUE", "NUMBERVALUE": "VALUE",
           "LOWERCASE": "LOWER", "UPPERCASE": "UPPER", "CAPITALIZE": "PROPER", "STRIP": "TRIM", "CONTAINS_TEXT": "CONTAINS"}


def unknown_function(name: str) -> str:
    """The sentence for a function that does not exist: what to use in Excel's place, else the names that are really alike."""
    if name in NOT_HERE:
        return NOT_HERE[name]
    if name in SAME_AS:
        return f"There is no function called {name}. Use {SAME_AS[name]}."
    names = list(FUNCTIONS_BY_NAME)
    near = difflib.get_close_matches(name, names, n=3, cutoff=0.8) if len(name) >= 4 else []  # FOO is not FLOOR
    if not near:  # a typo that cut off the end: SUMIFZ, AVERAG
        near = [n for n in names if len(name) >= 4 and (n.startswith(name[:4]) or name.startswith(n[:4]))][:2]
    hint = f" Did you mean {' or '.join(near)}?" if near else " Type = and a few letters to see the functions there are."
    return f"There is no function called {name}.{hint}"


_CLOCK = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?")


def _clock_text(s: pd.Series) -> str | None:
    """"hm" when every text of the column is a time of day like 22:00, "hms" for 22:00:30, None for anything else (blank cells do not count)."""
    def check() -> str | None:
        text = s.dropna()
        if not len(text):
            return None
        head = text.iloc[:20].astype(str)
        if not head.map(_CLOCK.fullmatch).notna().all():
            return None
        full = text.astype(str).str.fullmatch(_CLOCK.pattern)
        if not full.all():
            return None
        colons = text.astype(str).str.count(":")
        return "hm" if (colons == 1).all() else "hms" if (colons == 2).all() else None

    return same.remember(("clock",), s, check)


class Emitter:
    def __init__(self, df: pd.DataFrame, name: str, frames: dict[str, pd.DataFrame] | None = None, values: dict | None = None):
        self.df, self.name = df, name
        self.frames = frames or {}
        self.values = values or {}
        self._labels: list[str] | None = None
        self.notes: list[str] = []  # things worth telling about the code that was made (a calculation done in decimals)

    @property
    def labels(self) -> list[str]:
        """The column names as text, made only when a name is not found at once (sheets can have 30,000 columns)."""
        if self._labels is None:
            self._labels = [str(c) for c in self.df.columns.tolist()]
        return self._labels

    def _find(self, text: str) -> list[int]:
        """Positions of the columns called exactly this: a hash lookup first, a scan of the names only when that finds none."""
        columns = self.df.columns
        if not isinstance(columns, pd.MultiIndex):
            try:
                found = [int(i) for i in columns.get_indexer_for([text]) if i >= 0]
            except (TypeError, ValueError):
                found = []
            if found:
                return found
        return [i for i, l in enumerate(self.labels) if l == text]

    # ---- single values ($avg_price)
    def value(self, name: str) -> E:
        """A named single value, written as the plain variable of that name."""
        if name not in self.values:
            raise OpError(unknown_value(name, self.values))
        v = self.values[name]
        if isinstance(v, np.generic):
            v = v.item()
        if isinstance(v, bool):
            kind = "bool"
        elif isinstance(v, (int, float)):
            kind = "num"
        elif isinstance(v, str):
            kind = "str"
        elif isinstance(v, (pd.Timestamp, np.datetime64)) or hasattr(v, "isoformat"):
            kind = "date"
        else:
            raise OpError(f'The single cell "{name}" holds something I cannot use in a formula.')
        return E(name, P_ATOM, kind, "v", intlike=isinstance(v, int) and not isinstance(v, bool))

    # ---- columns
    def other_column(self, sheet: str, text: str) -> E:
        """prices[id]: a column of another sheet, only for functions that look things up."""
        if self._find(f"{sheet}[{text}]"):  # a column really called price[i-1] wins
            return self.column(f"{sheet}[{text}]", True)
        row = subscript(text)
        if (row is not None or text.strip().isdigit()) and not (sheet in self.frames and Emitter(self.frames[sheet], sheet)._find(text)):
            if row is None:
                raise OpError(AMBIGUOUS.format(row=f"{sheet}[{text.strip()}]"))
            try:
                return self.shift(self.column(sheet, False), row)
            except OpError as e:
                if "There is no column" in str(e) and ROW_HELP not in str(e):
                    raise OpError(f"{e} {ROW_HELP}") from None
                raise
        if sheet == self.name:
            e = self.column(text, True)
            e.extra = {**e.extra, "sheet": sheet}
            return e
        if sheet not in self.frames:
            near = difflib.get_close_matches(sheet, list(self.frames), n=1, cutoff=0.6)
            hint = f' Did you mean "{near[0]}"?' if near else ""
            if not self.frames:
                raise OpError(f'The sheet "{sheet}" is not known here, so its column cannot be used.')
            raise OpError(f'There is no sheet called "{sheet}".{hint}')
        other = Emitter(self.frames[sheet], sheet)
        e = other.column(text, True)
        e.extra = {**e.extra, "foreign": sheet, "sheet": sheet}
        return e

    def shift(self, x: E, offset: int) -> E:
        """The value of the row `offset` rows down (negative: above); blank where there is no such row."""
        if offset == 0:
            return x
        if x.shape == "v":
            raise OpError("A row above or below needs a column, not a single value.")
        if x.kind == "mixed":
            raise OpError("A row above or below needs a column of one kind of value, but this holds numbers and text mixed.")
        if x.kind == "bool":  # a blank next to true/false: 1, 0 and blank
            return E(f"{self.series(x)}.astype(float).shift({-offset})", P_ATOM, "num", "s", nullable=True)
        return E(f"{self.series(x)}.shift({-offset})", P_ATOM, x.kind, "s", nullable=True, extra={"times": x.extra.get("times")})

    def column(self, text: str, bracket: bool) -> E:
        match = self._find(text)
        if not match and re.fullmatch(r"[^\W\d]\w*_i", text) and self._find(text[:-2]):
            return self.column(text[:-2], bracket)  # price_i is the price of this row
        if not match:
            match = [i for i, l in enumerate(self.labels) if l.casefold() == text.casefold()]
        if not match and text.strip():  # "Customer " (a space at the end, doubled spaces) is found by =Customer when only one column fits
            tidy = " ".join(text.split()).casefold()
            match = [i for i, l in enumerate(self.labels) if " ".join(l.split()).casefold() == tidy]
        if len(match) > 1 and len({self.labels[i] for i in match}) > 1:
            raise OpError(f'"{text}" could mean several columns that differ only in capitals or spaces. Use the exact name.')
        if not match and not bracket and text in self.values:
            return self.value(text)
        if not match:
            if not bracket and re.fullmatch(r"[A-Za-z]{1,3}\d{1,7}", text):
                raise OpError(single_cells_hint(self.values) if self.values else A1_HINT)
            if not bracket and self.values:
                close = difflib.get_close_matches(text.casefold(), [v.casefold() for v in self.values], n=1, cutoff=0.7)
                if close and not difflib.get_close_matches(text.casefold(), [l.casefold() for l in self.labels], n=1, cutoff=0.6):
                    real = next(v for v in self.values if v.casefold() == close[0])
                    raise OpError(f'There is no column called "{text}". Did you mean the single cell ${real}?')
            hint = f" {ROW_HELP}" if re.search(r"_i\b|_[({]|\bi\s*[+-]\s*\d", text) else ""
            near = difflib.get_close_matches(text.casefold(), [l.casefold() for l in self.labels], n=1, cutoff=0.6)
            if near:
                label = self.labels[[l.casefold() for l in self.labels].index(near[0])]
                raise OpError(f'There is no column called "{text}". Did you mean "{label}"?{hint}')
            shown = ", ".join(self.labels[:8]) + (", ..." if len(self.labels) > 8 else "")
            raise OpError(f'There is no column called "{text}". The columns are: {shown or "(none)"}.{hint}')
        if len(match) > 1:
            raise OpError(f'Two columns are called "{text}". Rename one of them first.')
        i = match[0]
        s = self.df.iloc[:, i]
        dtype = s.dtype
        from .ops import is_nullable, kind_of

        key = lit(self.df.columns[i])
        kind = _kind(dtype)
        if kind == "any" and getattr(dtype, "kind", "") == "O":  # an object column: what does it hold?
            kind = {"integer": "num", "floating": "num", "mixed-integer-float": "num", "decimal": "num", "string": "str",
                    "boolean": "bool", "datetime": "date", "datetime64": "date", "date": "date", "empty": "any"}.get(
                pd.api.types.infer_dtype(self.df.iloc[:, i], skipna=True), "mixed")
        clock = None
        if getattr(dtype, "kind", "") == "O" and pd.api.types.infer_dtype(s, skipna=True) == "time":
            clock = ".astype(str)"  # xlsx hh:mm cells (datetime.time)
        elif kind == "str":
            found = _clock_text(s)
            clock = {"hm": ' + ":00"', "hms": ""}.get(found)
        elif kind_of(dtype) == "timedelta":
            clock = ""
        if clock is not None:  # a time of day or a duration is a fraction of a day, like in Excel: 22:00 is 0.9166..., 06:00 is 0.25
            cell = f"{self.name}[{key}]"
            code = f'{cell} / pd.Timedelta("1D")' if kind_of(dtype) == "timedelta" else f'pd.to_timedelta({cell}{clock}) / pd.Timedelta("1D")'
            return E(code, P_MUL, "num", "s", nullable=True, extra={"i": i, "blanks": bool(s.isna().any()), "clock": True, "times": False, "tz": False,
                                                                 "empty": bool(len(s)) and bool(s.isna().all()), "dups": lambda: bool(s.dropna().duplicated().any())})
        whole = _int_info(dtype) if kind_of(dtype) == "int" else None
        dt_native = pd.api.types.is_datetime64_any_dtype(dtype)
        return E(
            f"{self.name}[{key}]",
            kind=kind,
            nullable=is_nullable(dtype),
            intlike=kind_of(dtype) == "int",
            col=key,
            extra={**({"ints": whole, "n": len(s), "ser": s, "span": _lazy_span(s)} if whole else {}), "i": i, "blanks": same.remember(("blanks",), s, lambda: bool(s.isna().any())),
                   "times": kind == "date" and dt_native and not getattr(dtype, "tz", None) and bool(len(s)) and bool((s.dropna().dt.normalize() != s.dropna()).any()),
                   "obj_date": kind == "date" and not dt_native,
                   "empty": bool(len(s)) and same.remember(("empty",), s, lambda: bool(s.isna().all())), "tz": getattr(dtype, "tz", None) is not None,
                   "dups": lambda: same.remember(("dups",), s, lambda: bool(s.dropna().duplicated().any()))},
        )

    # ---- tree walk
    def emit(self, node) -> E:
        tag = node[0]
        if tag == "num":
            text = node[1]
            val = float(text) if re.search(r"[.eE]", text) else int(text)
            return E(repr(val), kind="num", shape="v", val=val, intlike=isinstance(val, int))
        if tag == "str":
            return E(lit(node[1]), kind="str", shape="v", val=node[1])
        if tag == "bool":
            return E(repr(node[1]), kind="bool", shape="v", val=node[1])
        if tag == "col":
            return self.column(node[1], True)
        if tag == "name":
            return self.column(node[1], False)
        if tag == "val":
            return self.value(node[1])
        if tag == "ref":
            return self.other_column(node[1], node[2])
        if tag == "shift":
            try:
                return self.shift(self.no_foreign(self.emit(node[1])), node[2])
            except OpError as e:
                if "There is no column" in str(e) and ROW_HELP not in str(e):
                    raise OpError(f"{e} {ROW_HELP}") from None
                raise
        if tag == "neg":
            return self.neg(self.no_foreign(self.emit(node[1])))
        if tag == "pct":
            x = self.emit(node[1])
            if x.val is not None and x.kind == "num":
                val = float(Decimal(repr(x.val)) / 100)
                return _number(val)
            self.need_number(x, "%")
            return E(f"{x.at(P_MUL)} / 100", P_MUL, "num", x.shape)
        if tag == "cat":
            return self.concat([self.no_foreign(self.emit(node[1])), self.no_foreign(self.emit(node[2]))])
        if tag == "bin":
            return self.binary(node[1], self.no_foreign(self.emit(node[2])), self.no_foreign(self.emit(node[3])))
        if tag == "call":
            return self.call(node[1], node[2])
        raise AssertionError(tag)

    # ---- operators
    def need_number(self, e: E, what: str, dates: bool = False) -> None:
        if e.kind == "date" and not dates:
            raise OpError(f'"{what}" needs numbers, but this holds dates. Subtract two dates to get a number of days.')
        if e.kind == "str":
            raise OpError(f'"{what}" needs numbers, but this is text. Use & to join text, or change the column to numbers first.')
        if e.kind == "mixed":
            raise OpError(f'"{what}" needs numbers, but this holds numbers and text mixed. Make all of its values numbers first.')

    def numeric(self, e: E) -> E:
        """True/false Series become 0/1 so that + - and unary minus mean what they do in Excel."""
        if e.kind == "bool" and e.shape != "v" and e.val is None:
            return E(f'{e.at(P_ATOM)}.astype("Int64")' if e.nullable else f"{e.at(P_ATOM)}.astype(int)", kind="num", shape=e.shape, nullable=e.nullable, intlike=True)
        if e.kind == "bool" and e.shape == "v":
            return E(repr(int(e.val)), kind="num", shape="v", val=int(e.val), intlike=True) if isinstance(e.val, bool) else E(f"int({e.code})", kind="num", shape="v", intlike=True)
        return e

    def neg(self, x: E) -> E:
        self.need_number(x, "-")
        if x.val is not None and x.kind == "num":
            return _number(-x.val)
        x = self.numeric(x)
        x, _, known = self.no_wrap("neg", x)
        return E(f"-{x.at(P_UNARY)}", P_UNARY, "num", x.shape, extra=known)

    def no_wrap(self, op: str, l: E, r: E | None = None) -> tuple[E, E | None, dict]:
        """Whole numbers that would not fit their type after `l op r` (a year cubed in 32 bits, 200 - 250 in unsigned 8 bits, two
        numbers of 2**62 in 64 bits) wrap around without a word. A column of a small type is made 64 bits wide, and a result that
        would not fit in 64 bits is worked out in decimals, with a note. Returns (l, r, what is known of the result)."""
        both = [e for e in (l, r) if e is not None]
        if op == "**" and r is not None:
            sl, sr = _span(l), _span(r)
            if sl is not None and ((sr is not None and sr[0] < 0) or (sr is None and (r.intlike or r.shape == "v"))):  # a whole number to a negative power is a fraction (pandas refuses it)
                return self._decimal(l), r, {}
        spans = [_span(e) for e in both]
        known = [e.extra["ints"] for e in both if e.extra.get("ints")]
        if not known or any(sp is None for sp in spans):
            return l, r, {}
        if len(known) > 1 and any(e.shape == "v" for e in both) and not all(e.shape == "v" for e in both):
            bits, signed = next(e for e in both if e.shape != "v").extra["ints"][:2]  # pandas gives a single value the type of the column beside it
        elif len(known) > 1:
            base = np.promote_types(*(np.dtype(f"{'i' if sg else 'u'}{b // 8}") for b, sg, _ in known[:2]))
            if base.kind not in "iu":
                return l, r, {}
            bits, signed = base.itemsize * 8, base.kind == "i"
        else:
            bits, signed = known[0][:2]
        nullable = any(k[2] for k in known)
        if op == "neg":
            res = (-spans[0][1], -spans[0][0])
        else:
            res = _interval(op, spans[0], spans[1])
        if res is not None:
            if all(_int_bounds(bits, signed)[0] <= x and y <= _int_bounds(bits, signed)[1] for x, y in [res, *spans]):  # the result and every operand fit the type
                return l, r, {"ints": (bits, signed, nullable), "span": res}
            lo, hi = _int_bounds(64, True)
            small = lambda e: bool(e.extra.get("ints")) and (e.extra["ints"][0] < 64 or not e.extra["ints"][1])  # noqa: E731
            if lo <= res[0] and res[1] <= hi and all(lo <= sp[0] and sp[1] <= hi for sp in spans):
                wide = [self._widen(e) if small(e) else e for e in both]
                return wide[0], (wide[1] if r is not None else None), {"ints": (64, True, nullable), "span": res}
        first = next(e for e in both if e.extra.get("ints"))
        cast = self._decimal(first)
        if _WRAP_NOTE not in self.notes:
            self.notes.append(_WRAP_NOTE)
        if first is l:
            return cast, r, {}
        return l, cast, {}

    def total_wraps(self, x: E, cumulative: bool = False) -> E:
        """x, made safe for a total or running total: the sum of whole numbers wraps around when it does not fit. A running total
        of a small type is made 64 bits wide when it needs it; what does not fit in 64 bits is added up as decimals, with a note."""
        ints, ser = x.extra.get("ints"), x.extra.get("ser")
        sp = _span(x)
        if not ints or ser is None or sp is None or x.shape != "s":
            return x
        bits, signed, _ = ints
        room = _int_bounds(bits, signed)[1] if cumulative else _int_bounds(64, True)[1]  # a total of a small type is added up in 64 bits
        if len(ser) * max(abs(sp[0]), abs(sp[1])) <= room:
            return x
        biggest = float(ser.dropna().astype("float64").abs().sum())  # no running total can be larger than the sum of the sizes
        if biggest <= room:
            return x
        if cumulative and biggest < 0.9 * _int_bounds(64, True)[1] and (bits < 64 or not signed):
            return self._widen(x)
        if biggest < 0.9 * _int_bounds(64, True)[1] and not cumulative:
            return x
        if _WRAP_NOTE not in self.notes:
            self.notes.append(_WRAP_NOTE)
        return self._decimal(x)

    def fit(self, x: E, *others: E) -> E:
        """x, made wide enough for the whole numbers written in the formula next to it (-3 beside an unsigned 8-bit column, 300 beside a
        signed one): numpy 2 refuses a number that does not fit the type. Made 64 bits wide when they fit that, else decimals, with a note."""
        ints = x.extra.get("ints")
        if not ints or x.shape == "v":
            return x
        lits = [o.val for o in others if o.shape == "v" and isinstance(o.val, int) and not isinstance(o.val, bool)]
        lo, hi = _int_bounds(ints[0], ints[1])
        if all(lo <= v <= hi for v in lits):
            return x
        lo, hi = _int_bounds(64, True)
        if ints[0] < 64 and all(lo <= v <= hi for v in lits):
            return self._widen(x)
        if _WRAP_NOTE not in self.notes:
            self.notes.append(_WRAP_NOTE)
        return self._decimal(x)

    @staticmethod
    def _widen(e: E) -> E:
        bits, signed, nullable = e.extra["ints"]
        if nullable and e.shape == "v":  # a single value of a column that can be blank may be blank itself, and pd.NA has no astype
            return E(f'pd.array([{e.code}], dtype="Int64")[0]', P_ATOM, "num", "v", nullable=e.nullable,
                     extra={k: v for k, v in e.extra.items() if k != "ser"} | {"ints": (64, True, nullable)})
        return E(f'{e.at(P_ATOM)}.astype("{"Int64" if nullable else "int64"}")', P_ATOM, "num", e.shape, nullable=e.nullable,
                 extra={**{k: v for k, v in e.extra.items() if k != "ser"}, "ints": (64, True, nullable)})

    @staticmethod
    def _decimal(e: E) -> E:
        """e as decimal numbers (a whole number written in the formula gets a decimal point)."""
        if e.val is not None and e.shape == "v" and isinstance(e.val, int):
            return _number(float(e.val))
        if e.shape == "v":
            return e
        return E(f"{e.at(P_ATOM)}.astype(float)", P_ATOM, "num", e.shape, nullable=e.nullable)

    def binary(self, op: str, l: E, r: E) -> E:
        shape = _shape(l, r)
        if op in ("==", "!=", "<", "<=", ">", ">="):
            blank = self.blank_test(op, l, r)
            if blank is not None:
                return blank
            self.check_comparable(op, l, r)
            nullable = (l.nullable and l.shape != "v") or (r.nullable and r.shape != "v")
            return E(f"{l.at(P_CMP + 1)} {op} {r.at(P_CMP + 1)}", P_CMP, "bool", shape, nullable=nullable)
        for e in (l, r):
            self.need_number(e, "^" if op == "**" else op, dates=op in ("+", "-"))
        if op in ("+", "-") and "date" in (l.kind, r.kind):
            return self.date_arith(op, l, r)
        if op in ("+", "-", "*", "/", "%", "//") and l.kind == "bool" and r.kind == "bool":
            l, r = self.numeric(l), self.numeric(r)
        if op == "**" and isinstance(l.val, (int, float)) and isinstance(r.val, (int, float)) and not isinstance(l.val, bool):
            if isinstance(l.val, int) and isinstance(r.val, int) and abs(l.val) > 1 and r.val > 10000:
                value = complex(0, 1)
            else:
                try:
                    value = l.val ** r.val
                except (ZeroDivisionError, OverflowError):
                    value = complex(0, 1)
            if isinstance(value, complex):  # no real result (a negative number to a fractional power): Excel gives an error
                return E("np.nan", kind="num", shape="v")
        nullable = (l.nullable and l.shape != "v") or (r.nullable and r.shape != "v")
        if op == "**":
            l, r = self.numeric(l), self.numeric(r)
            l, r, known = self.no_wrap(op, l, r)
            return E(f"{l.at(P_ATOM)} ** {r.at(P_UNARY)}", P_POW, "num", shape, nullable=nullable, val=_fold(op, l, r), extra=known)
        if op in ("/", "%", "//") and r.val == 0 and r.shape == "v" and l.shape == "v":  # Excel: #DIV/0!, a blank cell here
            return E("np.nan", P_ATOM, "num", "v")
        prec = P_ADD if op in ("+", "-") else P_MUL
        if op in ("%", "//"):
            l, r = self.fit(l, r), self.fit(r, l)
        known = {}
        if op in ("+", "-", "*"):
            l, r, known = self.no_wrap(op, l, r)
        return E(f"{l.at(prec)} {op} {r.at(prec + 1)}", prec, "num", shape, nullable=nullable, val=_fold(op, l, r), extra=known)

    def blank_test(self, op: str, l: E, r: E) -> E | None:
        """x = "" is true for a blank cell, like in Excel."""
        if op not in ("==", "!="):
            return None
        if l.val == "" and l.kind == "str" and r.val != "":
            l, r = r, l
        if r.val != "" or r.kind != "str" or l.shape == "v" or l.val is not None:
            return None
        if l.kind == "str":
            return E(f'{self.series(l)}.fillna("") {op} ""', P_CMP, "bool", "s")
        if l.kind in ("num", "date", "bool", "any"):
            code = f"{self.series(l)}.isna()" if op == "==" else f"{self.series(l)}.notna()"
            return E(code, P_ATOM, "bool", "s")
        return None

    def check_comparable(self, op: str, l: E, r: E) -> None:
        kinds = {l.kind, r.kind}
        if "mixed" in kinds:
            raise OpError("This holds numbers and text mixed, so it cannot be compared. Make all of its values the same kind first.")
        if op in ("==", "!="):
            return
        if kinds == {"num", "str"}:
            raise OpError("A number cannot be compared with text using < or >. Compare numbers with numbers, or text with text.")
        if kinds == {"date", "num"}:
            raise OpError("A date cannot be compared with a number using < or >. Compare dates with dates.")
        if "bool" in kinds and kinds != {"bool"} and "any" not in kinds:
            raise OpError("A true/false value cannot be compared with < or > to anything else.")
        for a, b in ((l, r), (r, l)):
            if a.kind == "date" and b.kind == "str" and b.val is not None:
                try:
                    pd.Timestamp(b.val)
                except (ValueError, TypeError):
                    raise OpError(f'"{b.val}" is not a date, but it is compared with dates.') from None

    def date_arith(self, op: str, l: E, r: E) -> E:
        shape = _shape(l, r)
        if l.extra.get("obj_date"):
            l = E(f"pd.to_datetime({self.series(l)})", P_ATOM, "date", l.shape)
        if r.extra.get("obj_date"):
            r = E(f"pd.to_datetime({self.series(r)})", P_ATOM, "date", r.shape)
        if l.kind == "date" and r.kind == "date":
            if op == "+":
                raise OpError("Two dates cannot be added. Subtract them to get the number of days.")
            code = f"({l.at(P_ADD)} - {r.at(P_ADD + 1)})"
            if l.extra.get("times") or r.extra.get("times"):  # dates with a time of day: days and fractions of a day
                return E(f"{code} / pd.Timedelta(days=1)", P_MUL, "num", shape)
            return E(f"{code}.dt.days" if shape != "v" else f"{code}.days", P_ATOM, "num", shape)
        if l.kind == "date" and r.kind in ("num", "any"):
            days = f"pd.Timedelta(days={r.code})" if r.val is not None else f'pd.to_timedelta({r.code}, unit="D")'
            has_time = bool(l.extra.get("times")) or not r.intlike
            return E(f"{l.at(P_ADD)} {op} {days}", P_ADD, "date", shape, extra={"times": True} if has_time else {})
        if op == "+" and r.kind == "date" and l.kind in ("num", "any"):
            return self.date_arith("+", r, l)
        raise OpError("A date can only be combined with a number of days or another date.")

    def text(self, e: E) -> E:
        """e as text, for & and CONCAT."""
        if e.kind == "str":
            if e.col is not None and e.extra.get("blanks"):  # a blank cell joins as empty text
                return E(f'{e.code}.fillna("")', P_ATOM, "str", e.shape)
            return e
        if e.val is not None:
            if isinstance(e.val, bool):
                s = "TRUE" if e.val else "FALSE"
            elif isinstance(e.val, float) and e.val.is_integer() and abs(e.val) < 1e15:
                s = str(int(e.val))
            elif isinstance(e.val, float):
                s = f"{e.val:.15g}"  # Excel shows 15 digits: 0.1 * 3 is 0.3
            else:
                s = str(e.val)
            return E(lit(s), kind="str", shape="v", val=s)
        if e.shape == "v":
            if e.kind == "num" and not e.intlike:
                return E(f'"{{:.15g}}".format({e.at(P_ADD)} + 0)', P_ATOM, "str", "v")  # + 0: -0.0 is written 0, as Excel does
            return E(f"str({e.code})", P_ATOM, "str", "v")
        if e.extra.get("empty"):  # nothing in the column: every cell joins as empty text
            return E(f'pd.Series("", index={self.name}.index)', P_ATOM, "str", "s")
        if e.kind == "num" and not e.intlike:  # 5.0 joins as 5
            kept = '.astype("str")' if e.extra.get("may_be_empty") else ""  # with no number at all, map gives numbers, which "" does not fill
            return E(f'({self.series(e)} + 0).map("{{:.15g}}".format, na_action="ignore"){kept}.fillna("")', P_ATOM, "str", "s")  # + 0: -0.0 is written 0
        blanks = e.nullable or e.extra.get("blanks")
        return E(f'{self.series(e)}.astype(str)' + ('.fillna("")' if blanks else ""), P_ATOM, "str", "s")

    def concat(self, parts: list[E]) -> E:
        parts = [self.text(p) for p in parts]
        out: list[E] = []
        for p in parts:  # fold neighbouring literals
            if out and out[-1].val is not None and p.val is not None:
                joined = out[-1].val + p.val
                out[-1] = E(lit(joined), kind="str", shape="v", val=joined)
            else:
                out.append(p)
        if len(out) == 1:
            return out[0]
        code = out[0].at(P_ADD)
        for p in out[1:]:
            code += f" + {p.at(P_ADD + 1)}"
        return E(code, P_ADD, "str", _shape(*out))

    def series(self, e: E) -> str:
        """Code for e as a pandas Series (for methods like .str and .dt), parenthesised for a method call."""
        if e.shape == "a":
            return f"pd.Series({e.code}, index={self.name}.index)"
        return e.at(P_ATOM)

    def text_series(self, e: E) -> str:
        """e as a Series of text, so that .str works."""
        return self.series(e if e.kind in ("str", "any") else self.text(e))

    # ---- functions
    def call(self, name: str, nodes: list) -> E:
        if name in ("COUNTA", "COUNT") and len(nodes) == 1 and nodes[0][0] == "call" and nodes[0][1] == "UNIQUE" and len(nodes[0][2]) == 1:
            return FUNCTIONS_BY_NAME["COUNTUNIQUE"]["fn"](self, self.no_foreign(self.emit(nodes[0][2][0])))  # COUNTA(UNIQUE(k)) is how many different
        spec = FUNCTIONS_BY_NAME.get(name)
        if spec is None:
            raise OpError(unknown_function(name))
        lo, hi = spec["min"], spec["max"]
        if not lo <= len(nodes) <= hi:
            want = f"{lo}" if lo == hi else f"{lo} to {hi}" if hi < 99 else f"at least {lo}"
            raise OpError(f"{name} takes {want} argument{'s' if hi != 1 else ''}: {name}({spec['args']}). You gave {len(nodes)}.")
        if name == "VLOOKUP":
            return self.vlookup(nodes)
        if name == "INDEX" and nodes[1][0] == "call" and nodes[1][1] == "MATCH":
            return index_match(self, nodes)
        args = [self.emit(n) for n in nodes]
        if name == "IFERROR" and (parts := _error_parts(nodes[0])):
            return self.iferror_joined(self.no_foreign(args[0]), self.no_foreign(args[1]), [self.emit(p) for p in parts])
        if name not in ("XLOOKUP", "NETWORKDAYS", "WORKDAY", "INDEX", "MATCH", *IF_FAMILY):
            for a in args:
                self.no_foreign(a)
        elif name not in ("XLOOKUP", "INDEX", "MATCH", *IF_FAMILY):  # only the holidays may come from another sheet
            for a in args[:-1] if len(args) == spec["max"] else args:
                self.no_foreign(a)
        return spec["fn"](self, *args)

    def iferror_joined(self, x: E, other: E, parts: list[E]) -> E:
        """IFERROR around text joined with &: a blank is joined as empty text, so the error is looked for in the parts that can fail."""
        tests = []
        for p in parts:
            if p.val is not None:
                continue
            if p.shape == "v":
                tests.append(f"pd.notna({p.code})")
            else:
                finite = ".replace([np.inf, -np.inf], np.nan)" if p.kind == "num" else ""
                tests.append(f"{self.series(p)}{finite}.notna()")
        if not tests:
            return x
        test = " & ".join(tests)
        if x.shape == "v":
            return E(f"{x.at(P_TERNARY + 1)} if {test} else {other.at(P_TERNARY + 1)}", P_TERNARY, _merge(x, other), "v")
        if all(p.shape == "v" for p in parts):
            test = f"pd.Series({test}, index={self.name}.index)"
        cast = ".astype(object)" if _differs(x, other) else ""
        return E(f"{self.series(x)}{cast}.where({test}, {other.code})", P_ATOM, "mixed" if cast else _merge(x, other), "s")

    def vlookup(self, nodes: list) -> E:
        """VLOOKUP(value, prices, 2, FALSE): the first column of the sheet is searched, the second is given."""
        if nodes[1][0] != "name" or (nodes[1][1] != self.name and nodes[1][1] not in self.frames):
            raise OpError("VLOOKUP looks in a whole sheet, written by its name: VLOOKUP(id, prices, 2, FALSE).")
        sheet = nodes[1][1]
        frame = self.df if sheet == self.name else self.frames[sheet]
        number = self.emit(nodes[2]).val
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= frame.shape[1]:
            raise OpError(f"VLOOKUP needs the number of the column to give, from 1 to {frame.shape[1]}.")
        approximate = True if len(nodes) < 4 else self.emit(nodes[3]).val
        if approximate in (0, 1) and not isinstance(approximate, bool):  # 0 and 1 are FALSE and TRUE, as in Excel
            approximate = bool(approximate)
        if not isinstance(approximate, bool):
            raise OpError("The last VLOOKUP argument is TRUE (next smaller value) or FALSE (exact).")
        key = self.no_foreign(self.emit(nodes[0]))
        look = self.other_column(sheet, str(frame.columns[0]))
        result = self.other_column(sheet, str(frame.columns[number - 1]))
        mode = E("-1" if approximate else "0", kind="num", shape="v", val=-1 if approximate else 0)
        return f_xlookup(self, key, look, result, None, mode)

    def no_foreign(self, e: E) -> E:
        if e.extra.get("foreign"):
            raise OpError(f'A column of another sheet ({e.extra["foreign"]}[...]) can only be used inside XLOOKUP, NETWORKDAYS and WORKDAY (as the holidays).')
        return e


IF_FAMILY = ("SUMIF", "SUMIFS", "COUNTIF", "COUNTIFS", "AVERAGEIF", "AVERAGEIFS", "MEDIANIF", "MEDIANIFS", "STDEVIF", "STDEVIFS", "MINIFS", "MAXIFS")  # these may look at the columns of another sheet

FUNCTIONS: list[dict] = []
FUNCTIONS_BY_NAME: dict[str, dict] = {}


def fn(name: str, args: str, help: str, lo: int, hi: int | None = None):
    def register(f):
        spec = {"name": name, "args": args, "help": help, "min": lo, "max": lo if hi is None else hi, "fn": f}
        FUNCTIONS.append({"name": name, "args": args, "help": help})
        FUNCTIONS_BY_NAME[name] = spec
        return f

    return register


def _merge(a: E, b: E) -> str:
    if a.kind == b.kind or b.kind == "null":
        return a.kind
    return b.kind if a.kind == "null" else "any"


def _can_fail(node) -> bool:
    """Is there a VALUE or a division in this piece of arithmetic, which can give an error?"""
    tag = node[0]
    if tag == "bin" and node[1] in _ARITH:
        return node[1] == "/" or _can_fail(node[2]) or _can_fail(node[3])
    if tag in ("neg", "pct"):
        return _can_fail(node[1])
    if tag == "call" and node[1] in ("ROUND", "ABS", "INT") and node[2]:
        return _can_fail(node[2][0])
    return tag == "call" and node[1] == "VALUE"


def _error_parts(node, joined: bool = False) -> list:
    """The parts of a text joined with & or CONCAT that can give an error."""
    if node[0] == "cat":
        return _error_parts(node[1], True) + _error_parts(node[2], True)
    if node[0] == "call" and node[1] in ("CONCAT", "CONCATENATE"):
        return [part for a in node[2] for part in _error_parts(a, True)]
    return [node] if joined and _can_fail(node) else []


def _fill_value(em: Emitter, other: E) -> str:
    """other as the argument of fillna, which takes a single value or a Series but not the numpy array of an np.where."""
    return em.series(other) if other.shape == "a" else other.code


def _differs(a: E, b: E) -> bool:
    """Do the two hold values of different kinds, so that one cannot take the other's place in a column?"""
    return len({a.kind, b.kind} - {"null", "any"}) > 1


def _mixed(a: E, b: E) -> bool:
    """Do the two results hold different kinds of values (numbers and text, say)?"""
    kinds = {a.kind, b.kind} - {"null", "any"}
    return len(kinds) > 1 and kinds != {"num", "bool"}


def _empty_text(e: E) -> bool:
    return e.kind == "str" and e.val == "" and e.shape == "v"


def _blank_for(e: E, other: E) -> E:
    """Empty text "" among numbers or dates means a blank cell: a number column must stay a number column."""
    if _empty_text(e) and other.kind in ("num", "date", "bool") and not _empty_text(other):
        return E("np.nan", kind="null", shape="v")
    return e


@fn("BLANK", "", "a blank cell, for IF(x > 0, x, BLANK()): the column stays numbers (or dates) with a blank, not empty text", 0)
def f_blank(em: Emitter) -> E:
    return E("np.nan", kind="null", shape="v")


@fn("NA", "", "a blank cell (same as BLANK()), for IF(x > 0, x, NA())", 0)
def f_na(em: Emitter) -> E:
    return E("np.nan", kind="null", shape="v")


@fn("IF", "test, then, else", "then when test is true, else otherwise (blank when else is left out; \"\" among numbers or dates also means blank)", 2, 3)
def f_if(em: Emitter, test: E, a: E, b: E | None = None) -> E:
    if b is not None:
        a, b = _blank_for(a, b), _blank_for(b, a)
    b = b or E("None" if a.kind == "str" else "np.nan", kind="null", shape="v")
    a, b = em.fit(a, b), em.fit(b, a)
    kind = _merge(a, b)
    if test.kind in ("str", "mixed", "date"):
        raise OpError("The test of IF must be a yes/no value, but this holds " + {"str": "text", "mixed": "numbers and text mixed", "date": "dates"}[test.kind] + ". Compare it with something, like name = \"x\".")
    if test.shape == "v" and a.shape == "v" and b.shape == "v":
        return E(f"{a.at(P_TERNARY + 1)} if {test.at(P_TERNARY + 1)} else {b.at(P_TERNARY + 1)}", P_TERNARY, kind, "v")
    test = _truth(em, test, "IF")
    if test.shape == "v" and "v" != _shape(a, b):  # the test is one value: the answer is one of the two branches
        pick = [x if x.shape != "v" else E(f"pd.Series({x.code}, index={em.name}.index)", P_ATOM, x.kind, "s") for x in (a, b)]
        return E(f"{pick[0].at(P_TERNARY + 1)} if {test.at(P_TERNARY + 1)} else {pick[1].at(P_TERNARY + 1)}", P_TERNARY, kind, "s")
    cond = test.at(P_ATOM) + ".fillna(False)" if test.nullable else test.code
    if "date" in (a.kind, b.kind) and _shape(a, b) != "v":  # np.where cannot mix dates with blanks or other values
        if a.kind == "null" and b.kind == "date":  # a blank where the test is true
            other = em.series(b) if b.shape != "v" else f"pd.Series({b.code}, index={em.name}.index)"
            return E(f"{other}.mask({cond})", P_ATOM, kind, "s")
        base = em.series(a) if a.shape != "v" else f"pd.Series({a.code}, index={em.name}.index)"
        if b.kind == "null":
            return E(f"{base}.where({cond})", P_ATOM, kind, "s")
        cast = ".astype(object)" if _mixed(a, b) else ""
        return E(f"{base}{cast}.where({cond}, {b.code})", P_ATOM, "mixed" if cast else kind, "s")
    if _mixed(a, b):  # numbers and text in one column: np.where would turn everything into text
        base = em.series(a) if a.shape != "v" else f"pd.Series({a.code}, index={em.name}.index)"
        return E(f"{base}.astype(object).where({cond}, {b.code})", P_ATOM, "mixed", "s")
    return E(f"np.where({cond}, {a.code}, {b.code})", P_ATOM, kind, "a")


def _yes_no(e: E, name: str) -> None:
    if e.kind in ("str", "mixed", "date"):
        what = "text" if e.kind == "str" else "dates" if e.kind == "date" else "numbers and text mixed"
        raise OpError(f"{name} needs yes/no tests such as price > 5, but this holds {what}.")


def _truth(em: Emitter, e: E, name: str) -> E:
    """e as a yes/no value: numbers count as true when they are not zero (a blank cell is zero)."""
    _yes_no(e, name)
    if e.kind == "num":
        if isinstance(e.val, (int, float)):
            return E(repr(bool(e.val)), P_ATOM, "bool", "v", val=bool(e.val))
        if e.shape == "v":
            return E(f"({e.at(P_CMP + 1)} != 0)", P_ATOM, "bool", "v")
        blanks = e.extra.get("blanks") or e.col is None
        return E(f"({em.series(e)}{'.fillna(0)' if blanks else ''} != 0)", P_ATOM, "bool", e.shape)
    if e.kind == "any" and e.shape != "v":
        return E(f"{em.series(e)}.eq(True)", P_ATOM, "bool", "s")
    return e


def _flags(args: tuple[E, ...]) -> list[str]:
    """Operands of & and |."""
    return [e.at(P_BITS) for e in args]


def _logic(op: str, prec: int):
    def run(em: Emitter, *args: E) -> E:
        name = "AND" if op == "&" else "OR"
        args = tuple(_truth(em, a, name) for a in args)
        if len(args) == 1:
            return args[0]
        if all(a.shape == "v" for a in args):  # single values combine with and / or
            word, bp = ("and", P_BOOL_AND) if op == "&" else ("or", P_BOOL_OR)
            return E(f" {word} ".join(a.at(bp + 1) for a in args), bp, "bool", "v")
        return E(f" {op} ".join(_flags(args)), prec, "bool", _shape(*args), nullable=any(a.nullable for a in args))

    return run


fn("AND", "test1, test2, ...", "true when every test is true", 1, 99)(_logic("&", P_AND))
fn("OR", "test1, test2, ...", "true when any test is true", 1, 99)(_logic("|", P_OR))


@fn("NOT", "test", "true becomes false and false becomes true", 1)
def f_not(em: Emitter, x: E) -> E:
    _yes_no(x, "NOT")
    if x.kind == "num" and x.shape != "v":
        blanks = x.extra.get("blanks") or x.col is None
        return E(f"{em.series(x)}{'.fillna(0)' if blanks else ''} == 0", P_CMP, "bool", x.shape)
    x = _truth(em, x, "NOT")
    if x.shape == "v":
        return E(f"not {x.at(P_CMP)}", P_NOT, "bool", "v")
    return E(f"~{x.at(P_UNARY)}", P_UNARY, "bool", x.shape, nullable=x.nullable)


def _num(em: Emitter, x: E, name: str) -> E:
    """x as numbers for a function: text, dates and mixed results are refused, true/false become 1/0."""
    if x.kind == "str":
        raise OpError(f"{name} needs numbers, but this is text.")
    em.need_number(x, name)
    return em.numeric(x)


def _num_only(em: Emitter, x: E, name: str) -> None:
    _num(em, x, name)


def half_up(code: str) -> str:
    """The number nudged one hair away from zero (a Series: `.mul(1 + 4e-16)`). Excel rounds 2.5, 0.125 and 1.005 up; the binary numbers are exactly
    on or just below those halves, and a plain round() goes to the even digit or down."""
    return f"{code} * (1 + 4e-16)"


def excel_round(value: float, digits: int) -> float:
    """What Excel gives for ROUND(value, digits): the decimal text of the number, halves away from zero."""
    if not math.isfinite(float(value)):
        return float(value)
    try:
        exact = Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        return float(exact)
    except (InvalidOperation, ValueError, OverflowError):
        return float(round(float(value), digits))


@fn("ROUND", "number, digits", "round to this many digits (halves go away from zero, like Excel)", 1, 2)
def f_round(em: Emitter, x: E, digits: E | None = None) -> E:
    x = _num(em, x, "ROUND")
    n = 0 if digits is None else digits.val
    if not isinstance(n, int) or isinstance(n, bool):
        raise OpError("ROUND needs a whole number of digits such as 2, not a column.")
    if isinstance(x.val, (int, float)) and not isinstance(x.val, bool) and x.shape == "v":
        value = excel_round(x.val, n)
        if not math.isfinite(value):
            return E("np.nan", P_ATOM, "num", "v")
        return E(lit(int(value) if n <= 0 else value), P_UNARY if value < 0 else P_ATOM, "num", "v", val=value)
    if x.intlike and n >= 0:
        return x
    if x.shape == "v":
        return E(f"(lambda v: round(({half_up('v')}){', ' + str(n) if n else ''}) if pd.notna(v) else np.nan)({x.code})", P_ATOM, "num", "v")
    return E(f"{em.series(x)}.mul(1 + 4e-16).round({n if n else ''})", P_ATOM, "num", "s")


@fn("ABS", "number", "the number without its sign", 1)
def f_abs(em: Emitter, x: E) -> E:
    x = _num(em, x, "ABS")
    return E(f"abs({x.code})" if x.shape == "v" else f"{em.series(x)}.abs()", P_ATOM, "num", x.shape)


def _np(name: str, np_name: str, help: str, domain: str | None = None):
    @fn(name, "number", help, 1)
    def run(em: Emitter, x: E) -> E:
        x = _num(em, x, name)
        if domain and x.shape != "v":  # outside the domain Excel gives an error: the cell stays blank
            return E(f"np.{np_name}({em.series(x)}.where({em.series(x)} {domain} 0))", P_ATOM, "num", x.shape)
        if domain and isinstance(x.val, (int, float)):
            return E(f"np.{np_name}({x.code})" if (x.val >= 0 if domain == ">=" else x.val > 0) else "np.nan", P_ATOM, "num", "v")
        if domain:
            return E(f"np.{np_name}({x.code}) if {x.at(P_CMP + 1)} {domain} 0 else np.nan", P_TERNARY, "num", "v")
        return E(f"np.{np_name}({x.code})", P_ATOM, "num", x.shape)

    return run


_np("SQRT", "sqrt", "square root", ">=")
_np("EXP", "exp", "e raised to the number")
_np("LN", "log", "natural logarithm", ">")
_np("LOG10", "log10", "logarithm to base 10", ">")
_np("INT", "floor", "round down to a whole number")
_np("SIN", "sin", "sine of an angle in radians")
_np("COS", "cos", "cosine of an angle in radians")
_np("TAN", "tan", "tangent of an angle in radians")


@fn("PI", "", "3.14159..., for SIN(2*PI()*hour/24)", 0)
def f_pi(em: Emitter) -> E:
    return E("np.pi", P_ATOM, "num", "v", val=math.pi)


@fn("LOG1P", "number", "natural logarithm of 1 + number, which also works at 0 (a blank where number is -1 or less)", 1)
def f_log1p(em: Emitter, x: E) -> E:
    x = _num(em, x, "LOG1P")
    if x.shape == "v":
        return E(f"np.log1p({x.code}) if {x.at(P_CMP + 1)} > -1 else np.nan", P_TERNARY, "num", "v")
    return E(f"np.log1p({em.series(x)}.where({em.series(x)} > -1))", P_ATOM, "num", x.shape)


@fn("RAND", "seed", "a random number between 0 and 1 in every row; the same seed gives the same numbers on every run (seed 42 when left out)", 0, 1)
def f_rand(em: Emitter, seed: E | None = None) -> E:
    value = 42 if seed is None else seed.val
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value or value < 0:
        raise OpError("RAND needs its seed as a whole number written in the formula, like RAND(42).")
    return E(f"pd.Series(np.random.default_rng({int(value)}).random(len({em.name})), index={em.name}.index)", P_ATOM, "num", "s")


@fn("MOD", "number, divisor", "remainder after division", 2)
def f_mod(em: Emitter, a: E, b: E) -> E:
    return em.binary("%", a, b)


@fn("POWER", "number, power", "number raised to a power (same as ^)", 2)
def f_power(em: Emitter, a: E, b: E) -> E:
    return em.binary("**", a, b)


def _str_fn(name: str, method: str, help: str):
    @fn(name, "text", help, 1)
    def run(em: Emitter, x: E) -> E:
        if x.shape == "v":
            return E(f"{em.text(x).at(P_ATOM)}.{method}()", P_ATOM, "str", "v")
        return E(f"{em.text_series(x)}.str.{method}()", P_ATOM, "str", "s")

    return run


_str_fn("UPPER", "upper", "capital letters")
_str_fn("LOWER", "lower", "small letters")
_str_fn("PROPER", "title", "Capital First Letter Of Each Word")


@fn("TRIM", "text", "remove spaces at both ends and extra spaces between words", 1)
def f_trim(em: Emitter, x: E) -> E:
    if x.shape == "v":
        return E(f'" ".join(w for w in {em.text(x).at(P_ATOM)}.split(" ") if w)', P_ATOM, "str", "v")
    return E(f'{em.text_series(x)}.str.replace(r" +", " ", regex=True).str.strip(" ")', P_ATOM, "str", "s")


@fn("LEN", "text", "number of characters", 1)
def f_len(em: Emitter, x: E) -> E:
    if x.shape == "v":
        return E(f"len({em.text(x).code})", P_ATOM, "num", "v")
    return E(f"{em.text_series(x)}.str.len().fillna(0).astype(int)", P_ATOM, "num", "s", intlike=True)  # an empty cell has length 0


def _count(e: E | None, name: str, default: int | None = None, low: int = 0) -> int:
    if e is None:
        return default
    if not isinstance(e.val, int) or isinstance(e.val, bool) or e.val < low:
        raise OpError(f"{name} needs a whole number such as 3, not a column or a calculation.")
    return e.val


def _slice(em: Emitter, x: E, start: str, stop: str) -> E:
    if x.shape == "v":
        return E(f"{em.text(x).at(P_ATOM)}[{start}:{stop}]", P_ATOM, "str", "v")
    return E(f"{em.text_series(x)}.str[{start}:{stop}]", P_ATOM, "str", "s")


def _per_row(*args: E | None) -> bool:
    """Is any count a column or a calculation (not a number written in the formula), so that every row has its own?"""
    return any(a is not None and a.val is None for a in args)


def _cut(em: Emitter, name: str, x: E, counts: dict[str, E], first: str, stop: str) -> E:
    """LEFT, RIGHT or MID with a count for every row, as LEFT(name, FIND(" ", name) - 1). `counts` names the loop variable of each
    count; a row where a count is blank (FIND found nothing) or too small gives a blank. `first` and `stop` end the slice of the text t."""
    def column(e: E) -> str:
        return em.series(e) if e.shape != "v" else f"pd.Series({e.code}, index={em.name}.index)"

    for e in counts.values():
        em.need_number(e, name)
        if e.kind == "bool":
            raise OpError(f"{name} needs numbers for the count, but this holds true/false values.")

    sources = [column(em.text(x) if x.shape == "v" else E(em.text_series(x), kind="str"))] + [column(e) for e in counts.values()]
    ok = " and ".join(["isinstance(t, str)"] + [f"pd.notna({v}) and np.isfinite({v}) and {v} >= {1 if v == 'a' else 0}" for v, e in counts.items()])
    return E(f"pd.Series([t[{first}:{stop}] if {ok} else None for {', '.join(['t', *counts])} in zip({', '.join(sources)})], index={em.name}.index)",
             P_ATOM, "str", "s")


@fn("LEFT", "text, count", "the first characters; count can be a column or a calculation, like LEFT(name, FIND(\" \", name) - 1) for the first word (blank when there is no space)", 1, 2)
def f_left(em: Emitter, x: E, n: E | None = None) -> E:
    if _per_row(n):
        return _cut(em, "LEFT", x, {"n": n}, "", "int(n)")
    return _slice(em, x, "", str(_count(n, "LEFT", 1)))


@fn("RIGHT", "text, count", "the last characters; count can be a column or a calculation, like RIGHT(code, LEN(code) - FIND(\"-\", code)) for what follows the dash (blank when there is no dash)", 1, 2)
def f_right(em: Emitter, x: E, n: E | None = None) -> E:
    if _per_row(n):
        return _cut(em, "RIGHT", x, {"n": n}, "max(len(t) - int(n), 0)", "")
    k = _count(n, "RIGHT", 1)
    return _slice(em, x, f"-{k}", "") if k else _slice(em, x, "", "0")


@fn("MID", "text, start, count", "characters from a position (the first character is 1); start and count can be columns or calculations, like MID(name, FIND(\" \", name) + 1, 20) for what follows the first space", 3)
def f_mid(em: Emitter, x: E, start: E, n: E) -> E:
    if _per_row(start, n):
        return _cut(em, "MID", x, {"a": start, "n": n}, "int(a) - 1", "int(a) - 1 + int(n)")
    a, k = _count(start, "MID", low=1), _count(n, "MID")
    return _slice(em, x, str(a - 1), str(a - 1 + k))


@fn("CONCAT", "text1, text2, ...", "join values into one text", 1, 99)
def f_concat(em: Emitter, *args: E) -> E:
    return em.concat(list(args))


@fn("CONCATENATE", "text1, text2, ...", "join values into one text, like CONCAT or the & sign", 1, 99)
def f_concatenate(em: Emitter, *args: E) -> E:
    return em.concat(list(args))


@fn("SUBSTITUTE", "text, old, new", "replace every old text with new text", 3)
def f_substitute(em: Emitter, x: E, old: E, new: E) -> E:
    if old.kind != "str" or new.kind != "str" or old.val is None or new.val is None:
        raise OpError('SUBSTITUTE needs the old and new text written in quotes, like SUBSTITUTE(name, "-", " ").')
    if x.shape == "v":
        return E(f"{em.text(x).at(P_ATOM)}.replace({old.code}, {new.code})", P_ATOM, "str", "v")
    return E(f"{em.text_series(x)}.str.replace({old.code}, {new.code}, regex=False)", P_ATOM, "str", "s")


def _pattern(e: E, name: str) -> str:
    if e.kind != "str" or e.val is None:
        raise OpError(f'{name} needs the pattern written in quotes, like {name}(name, "[0-9]+").')
    try:
        re.compile(e.val)
    except re.error as err:
        raise OpError(f'"{e.val}" is not a pattern I can read: {err}.') from None
    return e.val


@fn("REGEXEXTRACT", "text, pattern", 'the first piece of the text that matches the pattern (the first () group when there is one), blank where nothing matches: REGEXEXTRACT(code, "[0-9]+"). Capitals matter', 2)
def f_regexextract(em: Emitter, x: E, pattern: E) -> E:
    pat = _pattern(pattern, "REGEXEXTRACT")
    groups = re.compile(pat).groups
    if x.shape == "v":
        raise OpError("REGEXEXTRACT needs a column of text, not a single value.")
    code = em.text_series(x)
    if groups == 0:
        return E(f"{code}.str.extract({lit('(' + pat + ')')}, expand=False)", P_ATOM, "str", "s", nullable=True)
    if groups == 1:
        return E(f"{code}.str.extract({lit(pat)}, expand=False)", P_ATOM, "str", "s", nullable=True)
    return E(f"{code}.str.extract({lit(pat)}).iloc[:, 0]", P_ATOM, "str", "s", nullable=True)


@fn("REGEXMATCH", "text, pattern", 'true where some part of the text matches the pattern (capitals matter), false for a blank', 2)
def f_regexmatch(em: Emitter, x: E, pattern: E) -> E:
    pat = _pattern(pattern, "REGEXMATCH")
    if x.shape == "v":
        raise OpError("REGEXMATCH needs a column of text, not a single value.")
    return E(f"{em.text_series(x)}.str.contains({lit(pat)}, na=False)", P_ATOM, "bool", "s")


@fn("REGEXREPLACE", "text, pattern, new", 'replace every part that matches the pattern; $1 in the new text is the first () group; text without a match stays as it is: REGEXREPLACE(name, "[^a-z]", "")', 3)
def f_regexreplace(em: Emitter, x: E, pattern: E, new: E) -> E:
    pat = _pattern(pattern, "REGEXREPLACE")
    if new.kind != "str" or new.val is None:
        raise OpError('REGEXREPLACE needs the new text written in quotes, like REGEXREPLACE(name, "[0-9]+", "#").')
    if x.shape == "v":
        raise OpError("REGEXREPLACE needs a column of text, not a single value.")
    repl = re.sub(r"\$(\d)", r"\\\1", new.val)
    return E(f"{em.text_series(x)}.str.replace({lit(pat)}, {lit(repl)}, regex=True)", P_ATOM, "str", "s")


@fn("CONTAINS", "text, find", "true when the text contains find (capitals do not matter)", 2)
def f_contains(em: Emitter, x: E, find: E) -> E:
    if find.kind != "str" or find.val is None:
        raise OpError('CONTAINS needs the text to find written in quotes, like CONTAINS(name, "ann").')
    if x.shape == "v":
        return E(f"{lit(find.val.lower())} in {em.text(x).at(P_ATOM)}.lower()", P_CMP, "bool", "v")
    base = em.text_series(x)
    return E(f"{base}.str.contains({find.code}, case=False, regex=False, na=False)", P_ATOM, "bool", "s")


def _date_part(em: Emitter, x: E, part: str, kind: str = "num") -> str:
    """Code for a part of a date, which may be a whole column or a single date."""
    if x.kind == "str" and x.val is not None:
        try:
            pd.Timestamp(x.val)
        except (ValueError, TypeError):
            raise OpError(f'"{x.val}" is not a date. Write it like 2024-01-31, or use DATE(2024, 1, 31).') from None
    if x.kind == "num" and part in ("hour", "minute", "second"):  # a number is a fraction of a day, as in Excel: 0.75 is 18:00
        secs = f"({x.at(P_MUL)} % 1 * 86400).round()" if x.shape != "a" else f"(pd.Series({x.code}, index={em.name}.index) % 1 * 86400).round()"
        if x.shape == "v":
            secs = f"round({x.at(P_MUL)} % 1 * 86400)"
        expr = {"hour": f"{secs} // 3600 % 24", "minute": f"{secs} // 60 % 60", "second": f"{secs} % 60"}[part]
        return expr if x.shape == "v" else f'({expr}).astype("Int64")'
    if x.kind in ("num", "bool", "mixed") or (x.kind == "str" and x.val is None):
        what = {"num": "numbers", "bool": "true/false values", "mixed": "numbers and text mixed", "str": "text"}[x.kind]
        raise OpError(f"A date is needed here, but this holds {what}. Change the column to a date first.")
    if x.shape == "v":
        return f"{x.at(P_ATOM) if x.kind == 'date' else 'pd.Timestamp(' + x.code + ')'}.{part}"
    base = em.series(x)
    if x.kind != "date" or x.extra.get("obj_date"):
        base = f"pd.to_datetime({base})"
    return f"{base}.dt.{part}"


def _date(name: str, part: str, help: str, kind="num", call=False):
    @fn(name, "date", help, 1)
    def run(em: Emitter, x: E) -> E:
        code = _date_part(em, x, part + ("()" if call else ""))
        if kind != "num" or call or x.kind != "date" or x.shape != "s" or x.col is None or x.extra.get("blanks") or x.extra.get("obj_date"):
            return E(code, P_ATOM, kind, x.shape)
        # the parts of a date column without blanks are 32 bits wide in pandas: 64 bits, so that YEAR(d) ^ 3 does not wrap around
        s = em.df.iloc[:, x.extra["i"]]
        box: list = []

        def span():
            if not box:
                v = getattr(s.dt, part).dropna()
                box.append((int(v.min()), int(v.max())) if len(v) else (0, 0))
            return box[0]

        return E(f'{code}.astype("int64")', P_ATOM, kind, "s", extra={"ints": (64, True, False), "span": span, "n": len(s)})

    return run


_date("YEAR", "year", "the year of a date")
_date("MONTH", "month", "the month of a date, 1 to 12")
_date("DAY", "day", "the day of the month")
_date("MONTHNAME", "month_name", "the name of the month", "str", True)
_date("DAYNAME", "day_name", "the name of the weekday", "str", True)


@fn("WEEKDAY", "date, type", "day of the week: 1 is Sunday (type 1), 1 is Monday (type 2), 0 is Monday (type 3)", 1, 2)
def f_weekday(em: Emitter, x: E, kind: E | None = None) -> E:
    t = 1 if kind is None else kind.val
    if t not in (1, 2, 3):
        raise OpError("WEEKDAY type must be 1 (Sunday = 1), 2 (Monday = 1) or 3 (Monday = 0).")
    dow = _date_part(em, x, "day_of_week")
    if t == 3:
        return E(dow, P_ATOM, "num", x.shape)
    if t == 2:
        return E(f"{dow} + 1", P_ADD, "num", x.shape)
    return E(f"({dow} + 1) % 7 + 1", P_ADD, "num", x.shape)


def _week_base(em: Emitter, x: E, name: str) -> str:
    """The date as a Series (or one date) for the week functions."""
    _need_date(x, name)
    if x.kind == "date" and not x.extra.get("obj_date"):
        return x.at(P_ATOM) if x.shape == "v" else em.series(x)
    return f"pd.to_datetime({em.series(x) if x.shape != 'v' else x.code})"


@fn("WEEKNUM", "date, type", "the week of the year: week 1 holds 1 January; weeks start on Sunday (type 1, the default) or Monday (type 2); type 21 is the ISO week (ISOWEEKNUM)", 1, 2)
def f_weeknum(em: Emitter, x: E, kind: E | None = None) -> E:
    t = 1 if kind is None else kind.val
    if t not in (1, 2, 21):
        raise OpError("WEEKNUM type must be 1 (weeks start on Sunday), 2 (weeks start on Monday) or 21 (ISO weeks, like ISOWEEKNUM).")
    if t == 21:
        return f_isoweeknum(em, x)
    d = _week_base(em, x, "WEEKNUM")
    if x.shape == "v":
        return E(f"({d}.day_of_year - 1 + ({d}.day_of_week - {d}.day_of_year + {3 - t}) % 7) // 7 + 1", P_ADD, "num", "v")
    return E(f"({d}.dt.day_of_year - 1 + ({d}.dt.day_of_week - {d}.dt.day_of_year + {3 - t}) % 7) // 7 + 1", P_ADD, "num", x.shape)


@fn("ISOWEEKNUM", "date", "the ISO week number: weeks start on Monday and week 1 is the one with the first Thursday of the year", 1)
def f_isoweeknum(em: Emitter, x: E) -> E:
    d = _week_base(em, x, "ISOWEEKNUM")
    if x.shape == "v":
        return E(f"{d}.isocalendar().week", P_ATOM, "num", "v")
    return E(f'{d}.dt.isocalendar().week.astype("Int64")', P_ATOM, "num", x.shape)


@fn("TIME", "hour, minute, second", "a time of day as a fraction of a day, like Excel: TIME(6, 0, 0) is 0.25. More than 24 hours wrap round", 3)
def f_time(em: Emitter, h: E, m: E, sec: E) -> E:
    parts = [em.numeric(e) for e in (h, m, sec)]
    for e in parts:
        em.need_number(e, "TIME")
    if all(e.val is not None for e in parts):
        value = (parts[0].val * 3600 + parts[1].val * 60 + parts[2].val) % 86400 / 86400
        return _number(value)
    return E(f"({parts[0].at(P_MUL)} * 3600 + {parts[1].at(P_MUL)} * 60 + {parts[2].at(P_MUL)}) % 86400 / 86400", P_MUL, "num", _shape(*parts))


@fn("TIMEVALUE", "text", "a time of day read from text such as 22:00 or 6:30 PM, as a fraction of a day (0.25 is 6:00); blank where the text is not a time", 1)
def f_timevalue(em: Emitter, x: E) -> E:
    if x.kind == "num" and x.extra.get("clock"):
        return x  # a column of times is read as fractions of a day already
    if x.kind == "date":
        if x.shape == "v":
            return E(f'({x.at(P_ADD)} - {x.at(P_ATOM)}.normalize()) / pd.Timedelta("1D")', P_MUL, "num", "v")
        s = f"pd.to_datetime({em.series(x)})" if x.extra.get("obj_date") else em.series(x)
        return E(f'({s} - {s}.dt.normalize()) / pd.Timedelta("1D")', P_MUL, "num", "s")
    if x.kind in ("num", "bool", "mixed"):
        raise OpError("TIMEVALUE reads times from text, but this holds " + {"num": "numbers", "bool": "true/false values", "mixed": "numbers and text mixed"}[x.kind] + ".")
    if x.val is not None:
        try:
            stamp = pd.Timestamp(x.val)
        except (ValueError, TypeError):
            stamp = pd.NaT
        if stamp is pd.NaT:
            raise OpError(f'"{x.val}" is not a time. Write it like 22:00 or 6:30 PM.')
        value = (stamp.hour * 3600 + stamp.minute * 60 + stamp.second) / 86400
        return E(repr(value), P_ATOM, "num", "v", val=value)
    read = f'pd.to_datetime({x.code if x.shape == "v" else em.text_series(x)}, format="mixed", errors="coerce")'
    if x.shape == "v":
        return E(f'(lambda t: (t - t.normalize()) / pd.Timedelta("1D") if pd.notna(t) else np.nan)({read})', P_ATOM, "num", "v")
    return E(f'pd.to_timedelta({read}.dt.strftime("%H:%M:%S")) / pd.Timedelta("1D")', P_MUL, "num", "s")


@fn("TODAY", "", "today's date", 0)
def f_today(em: Emitter) -> E:
    return E("pd.Timestamp.today().normalize()", P_ATOM, "date", "v")


@fn("ISBLANK", "value", "true when the cell is empty", 1)
def f_isblank(em: Emitter, x: E) -> E:
    return E(f"pd.isna({x.code})" if x.shape == "v" else f"{em.series(x)}.isna()", P_ATOM, "bool", x.shape)


@fn("ISNA", "value", "true where the value is missing: a lookup that found nothing (INDEX with MATCH, XLOOKUP) or a blank cell", 1)
def f_isna(em: Emitter, x: E) -> E:
    return E(f"pd.isna({x.code})" if x.shape == "v" else f"{em.series(x)}.isna()", P_ATOM, "bool", x.shape)


@fn("ISERROR", "value", "true where a calculation has no result: a lookup that found nothing, a division by zero, a blank", 1)
def f_iserror(em: Emitter, x: E) -> E:
    if x.kind == "num" and not x.intlike:
        return E(f"pd.isna({x.code}) or np.isinf({x.code})" if x.shape == "v" else f"({em.series(x)}.isna() | np.isinf({em.series(x)}))", P_ATOM if x.shape != "v" else P_BOOL_OR, "bool", x.shape)
    return f_isna(em, x)


@fn("IFNA", "value, other", "other where the value is missing (a lookup that found nothing); other values, even a division by zero, stay as they are", 2)
def f_ifna(em: Emitter, x: E, other: E) -> E:
    if _blank_for(other, x) is not other:
        return x
    if x.shape == "v":
        if x.code == "np.nan":
            return other
        if x.val is not None:
            return x
        return E(f"(lambda v: {other.at(P_TERNARY + 1)} if pd.isna(v) else v)({x.code})", P_ATOM, _merge(x, other), "v")
    x = em.fit(x, other)
    if _differs(x, other):
        return E(f"{em.series(x)}.astype(object).fillna({_fill_value(em, other)})", P_ATOM, "mixed", "s")
    if x.intlike and x.nullable and not other.intlike:
        return E(f"{em.series(x)}.astype(float).fillna({_fill_value(em, other)})", P_ATOM, _merge(x, other), "s")
    return E(f"{em.series(x)}.fillna({_fill_value(em, other)})", P_ATOM, _merge(x, other), "s")


@fn("IFBLANK", "value, other", "other where value is empty", 2)
def f_ifblank(em: Emitter, x: E, other: E) -> E:
    if _blank_for(other, x) is not other:  # "" among numbers or dates is a blank: nothing to fill
        return x
    if x.shape == "v":
        return E(f"{other.at(P_TERNARY + 1)} if pd.isna({x.code}) else {x.at(P_TERNARY + 1)}", P_TERNARY, _merge(x, other), "v")
    x = em.fit(x, other)
    kind = _merge(x, other)
    if _differs(x, other):
        return E(f"{em.series(x)}.astype(object).fillna({_fill_value(em, other)})", P_ATOM, "mixed", "s")
    plain = kind != "any" and x.kind != "any"
    float_into_int = x.intlike and x.nullable and not other.intlike
    if plain and not float_into_int:
        return E(f"{em.series(x)}.fillna({_fill_value(em, other)})", P_ATOM, kind, "s")
    return E(f"np.where({em.series(x)}.isna(), {other.code}, {x.code})", P_ATOM, kind, "a")


@fn("N", "value", "the value as a number, with 0 where it is blank (true/false become 1/0), so that a blank does not blank the whole row of a calculation", 1)
def f_n(em: Emitter, x: E) -> E:
    if x.kind == "bool":
        if x.shape == "v":
            return E(f"int({x.code})", P_ATOM, "num", "v") if x.val is not None else E(f"0 if pd.isna({x.code}) else int({x.code})", P_TERNARY, "num", "v")
        return E(f"{em.series(x)}.fillna(False).astype(int)" if x.nullable else f"{em.series(x)}.astype(int)", P_ATOM, "num", x.shape)
    x = _num(em, x, "N")
    if x.shape == "v":
        return E(f"0 if pd.isna({x.code}) else {x.at(P_TERNARY + 1)}", P_TERNARY, "num", "v")
    return E(f"{em.series(x)}.fillna(0)", P_ATOM, "num", "s")


_ARITH = ("+", "-", "*", "/", "^", "**")
_COMPARE = ("==", "!=", "<", "<=", ">", ">=")


def _leaves(node, out: list) -> None:
    """The column names inside a piece of arithmetic (price*qty - fee -> price, qty, fee)."""
    tag = node[0]
    if tag in ("col", "name"):
        out.append(node[1])
    elif tag == "ref":
        pass  # another sheet's column: not counted here
    elif tag in ("neg", "pct"):
        _leaves(node[1], out)
    elif tag == "bin" and node[1] in _ARITH:
        _leaves(node[2], out)
        _leaves(node[3], out)
    elif tag == "call" and node[1] in ("ROUND", "ABS", "INT"):
        _leaves(node[2][0], out) if node[2] else None


_ELEMENTWISE = {"ROUND", "ABS", "INT", "SQRT", "LN", "LOG10", "EXP", "YEAR", "MONTH", "DAY", "WEEKDAY", "LEN", "UPPER", "LOWER", "TRIM", "PROPER", "LEFT", "RIGHT", "MID", "VALUE"}
_BLANK_AWARE = {"ISBLANK", "ISNA", "ISERROR", "IFBLANK", "IFNA", "IFERROR", "N"}


def _names(node, out: list, tested: list | None = None) -> None:
    """The column names a yes/no test looks at: through arithmetic and elementwise functions, not into aggregates (x > AVERAGE(y) looks at x).
    Names inside ISBLANK(...) and the like go to `tested`: the writer already deals with blanks there."""
    tag = node[0]
    if tag in ("col", "name"):
        out.append(node[1])
    elif tag in ("neg", "pct"):
        _names(node[1], out, tested)
    elif tag == "bin" and node[1] in _ARITH:
        _names(node[2], out, tested)
        _names(node[3], out, tested)
    elif tag == "call" and node[1] in _BLANK_AWARE and tested is not None:
        for a in node[2]:
            _names(a, tested, None)
    elif tag == "call" and node[1] in _ELEMENTWISE and node[2]:
        _names(node[2][0], out, tested)


def _test_names(node, out: list, tested: list) -> None:
    """The columns that a condition compares (through AND, OR, NOT)."""
    if node[0] == "bin" and node[1] in _COMPARE:
        _names(node[2], out, tested)
        _names(node[3], out, tested)
    elif node[0] == "call" and node[1] in ("AND", "OR", "NOT"):
        for a in node[2]:
            _test_names(a, out, tested)
    elif node[0] == "call" and node[1] in _BLANK_AWARE:
        _names(node, out, tested)


def _find_column(df: pd.DataFrame, labels: list[str], name: str) -> int | None:
    if labels.count(name) == 1:
        return labels.index(name)
    low = [x.lower() for x in labels]
    return low.index(name.lower()) if labels.count(name) == 0 and low.count(name.lower()) == 1 else None


def _value_of(node, df: pd.DataFrame, labels: list[str]):
    """The numbers of a piece of arithmetic (a Series, or a float), or None when it is not simple arithmetic on columns and numbers."""
    from .ops import kind_of

    tag = node[0]
    if tag == "num":
        try:
            return float(node[1].replace(",", "."))
        except ValueError:
            return None
    if tag in ("col", "name"):
        i = _find_column(df, labels, node[1])
        if i is None or kind_of(df.dtypes.iloc[i]) not in ("int", "float"):
            return None
        return pd.to_numeric(df.iloc[:, i]).astype("float64")
    if tag == "neg":
        v = _value_of(node[1], df, labels)
        return None if v is None else -v
    if tag == "pct":
        v = _value_of(node[1], df, labels)
        return None if v is None else v / 100
    if tag == "call" and node[1] in ("ABS", "ROUND", "INT") and node[2]:
        v = _value_of(node[2][0], df, labels)
        return None if v is None else abs(v) if node[1] == "ABS" else v
    if tag == "bin" and node[1] in _ARITH:
        a, b = _value_of(node[2], df, labels), _value_of(node[3], df, labels)
        if a is None or b is None:
            return None
        try:
            with np.errstate(all="ignore"):
                return {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b, "/": lambda: a / b, "**": lambda: a**b}[node[1]]() if node[1] != "^" else a**b
        except (ZeroDivisionError, OverflowError, ValueError, TypeError):
            return None
    return None


def blank_notice(text: str, df: pd.DataFrame) -> str | None:
    """What a reader must know about blank cells and zeros in a formula: the rows where arithmetic gives blank because an operand is blank (pandas
    keeps the blank, Excel would use 0), the rows where an IF, IFS or plain comparison looks at a blank value (a blank is never greater, smaller or
    equal: those rows fall to the last branch, or give FALSE), and the rows that divide by zero and give inf. None when there are none."""
    try:
        tree = Parser(tokenize((text or "").strip().removeprefix("="))).parse()
    except OpError:
        return None
    labels = [str(c) for c in df.columns]
    arith: dict[tuple, list] = {}
    iffy: dict[tuple, list] = {}
    cmp_: dict[tuple, list] = {}
    divs: dict[tuple, list] = {}

    def blanks(names: list, skip: list = ()) -> tuple[list[str], int]:
        found = [n for n in dict.fromkeys(names) if _find_column(df, labels, n) is not None and n not in skip]
        if not found:
            return [], 0
        mask = pd.Series(False, index=df.index)
        blank_in = []
        for n in found:
            col = df.iloc[:, _find_column(df, labels, n)]
            if col.isna().any():
                blank_in.append(n)
                mask |= col.isna()
        return blank_in, int(mask.sum())

    def condition(node, bucket: dict, word: str, safe: list) -> None:
        names: list = []
        tested: list = []
        _test_names(node, names, tested)
        bl, n = blanks(names, tested + list(safe))
        if n:
            bucket[(word, *bl)] = [n, bl, word, node]

    def divide(node, guarded: list) -> None:
        a, b = _value_of(node[2], df, labels), _value_of(node[3], df, labels)
        if b is None:
            return
        zero = (b == 0) if isinstance(b, pd.Series) else pd.Series(b == 0, index=df.index)
        if a is not None and isinstance(a, pd.Series):
            zero = zero & a.notna() & (a != 0)
        elif a is not None and a == 0:
            return
        n = int(zero.sum())
        names: list = []
        _names(node[3], names)
        if n and not any(x in guarded for x in names):
            divs[tuple(names)] = [n, names, not isinstance(a, pd.Series) and not isinstance(b, pd.Series)]  # two single numbers give blank, not inf

    def walk(node, guarded: list, safe: list = ()):
        tag = node[0]
        if tag == "bin" and node[1] in _ARITH:
            names: list = []
            _leaves(node, names)
            if len(set(names)):
                bl, n = blanks(names)
                if n:
                    arith[tuple(bl)] = [n, bl]
            for part in _divisions(node):
                divide(part, guarded)
            return  # the operands of one chain are counted together
        if tag == "call" and node[1] == "IFERROR":
            return  # it takes the errors, inf included
        if tag == "call" and node[1] == "IF" and node[2]:
            condition(node[2][0], iffy, "IF", safe)
            names: list = []
            tested: list = []
            _test_names(node[2][0], names, tested)
            for a in node[2][1:]:
                walk(a, guarded + names, list(safe) + tested)
            return
        if tag == "call" and node[1] == "IFS" and node[2]:
            names = []
            tested = []
            for t in node[2][0::2]:
                condition(t, iffy, "IFS", list(safe) + tested)
                _test_names(t, names, tested)
            for a in node[2][1::2]:
                walk(a, guarded + names, list(safe) + tested)
            return
        if tag == "bin" and node[1] in _COMPARE:
            condition(node, cmp_, node[1], list(safe))
            walk(node[2], guarded, safe)
            walk(node[3], guarded, safe)
            return
        for child in node[1:]:
            if isinstance(child, tuple):
                walk(child, guarded, safe)
            elif isinstance(child, list):
                for a in child:
                    if isinstance(a, tuple):
                        walk(a, guarded, safe)

    def _divisions(node):
        if node[0] == "bin" and node[1] == "/":
            yield node
        if node[0] == "bin" and node[1] in _ARITH:
            yield from _divisions(node[2])
            yield from _divisions(node[3])
        elif node[0] in ("neg", "pct"):
            yield from _divisions(node[1])

    def who(bl):
        return " or ".join(f'"{b}"' if " " in b else b for b in bl)

    walk(tree, [])
    notes = []
    if arith:
        n, bl = max(arith.values(), key=lambda v: v[0])
        use = bl[0]
        wrapped = f"[{use}]" if not re.fullmatch(r"\w+", use) else use
        notes.append(f"{n:,} {'row is' if n == 1 else 'rows are'} blank because {who(bl)} is blank there. "
                     f"Use N({wrapped}) or IFBLANK({wrapped}, 0) to count a blank as 0.")
    if iffy:
        n, bl, word, _ = max(iffy.values(), key=lambda v: v[0])
        if word == "IFS":
            tail = f"so {'that row goes' if n == 1 else 'those rows go'} on to the next test and so to the last value (blank when there is none)."
        else:
            tail = f"so {'that row takes' if n == 1 else 'those rows take'} the last branch."
        first = bl[0] if re.fullmatch(r"\w+", bl[0]) else f"[{bl[0]}]"
        notes.append(f"In {n:,} {'row' if n == 1 else 'rows'} the condition of {word} compares a blank value ({who(bl)}); a blank is never greater, smaller or equal, {tail} "
                     f"Test ISBLANK({first}) first to treat them on their own.")
    if cmp_:
        n, bl, op, _ = max(cmp_.values(), key=lambda v: v[0])
        notes.append(f"In {n:,} {'row' if n == 1 else 'rows'} the comparison looks at a blank value ({who(bl)}); a blank is never greater, smaller or equal, "
                     f"so {'that row gives' if n == 1 else 'those rows give'} {'TRUE' if op == '!=' else 'FALSE'}, not blank.")
    if divs and all(v[2] for v in divs.values()):
        notes.append("The formula divides by zero, so it is blank in every row (Excel shows #DIV/0!). Check the numbers it divides.")
    elif divs:
        n, names, _ = max((v for v in divs.values() if not v[2]), key=lambda v: v[0])
        notes.append(f"{n:,} {'row divides' if n == 1 else 'rows divide'} by zero and {'gives' if n == 1 else 'give'} inf (infinity)"
                     + (f", because {who(list(dict.fromkeys(names)))} is 0 there" if names else "")
                     + ". Wrap the division in IFERROR(..., BLANK()) to leave those rows blank.")
    return " ".join(notes) or None


def _series_fn(name: str, help: str, template: str, kind: str | None = None):
    @fn(name, "values", help, 1)
    def run(em: Emitter, x: E) -> E:
        if x.shape == "v":
            raise OpError(f"{name} needs a column, not a single value.")
        if kind == "num":
            x = _num(em, x, name)
            if name == "CUMSUM":
                x = em.total_wraps(x, cumulative=True)
        elif x.kind == "mixed":
            raise OpError(f"{name} needs a column of one kind of value, but this holds numbers and text mixed.")
        return E(template.format(em.series(x)), P_ATOM, kind or x.kind, "s")

    return run


def _rows(rows: E | None, name: str) -> int:
    if rows is None:
        return 1
    if isinstance(rows.val, bool) or not isinstance(rows.val, int):
        raise OpError(f"{name} needs the number of rows written as a whole number in the formula, like {name}(price, 2).")
    return rows.val


def _moved(em: Emitter, x: E, n: int, by: E | list[E] | None, name: str) -> E:
    """The value of the row n rows above (below when negative), within each group of `by` (one column, or several) when given."""
    if x.shape == "v":
        raise OpError(f"{name} needs a column, not a single value.")
    if x.kind == "mixed":
        raise OpError(f"{name} needs a column of one kind of value, but this holds numbers and text mixed.")
    groups = [] if by is None else by if isinstance(by, list) else [by]
    if not groups:
        return em.shift(x, -n)
    if x.kind == "bool":
        x = em.numeric(x)
    if any(g.shape == "v" for g in groups):
        raise OpError(f"{name} groups by columns, like {name}(price, 1, region).")
    keys = [g.col if g.col is not None and g.code == f"{em.name}[{g.col}]" else None for g in groups]
    if None not in keys and x.col is not None and x.code == f"{em.name}[{x.col}]":
        by_code = keys[0] if len(keys) == 1 else "[" + ", ".join(keys) + "]"
        code = f"{em.name}.groupby({by_code})[{x.col}].shift({n})"
    else:
        by_code = groups[0].code if len(groups) == 1 else "[" + ", ".join(g.code for g in groups) + "]"
        code = f"{em.series(x)}.groupby({by_code}).shift({n})"
    return E(code, P_ATOM, x.kind, "s", nullable=True, extra={"times": x.extra.get("times")})


@fn("ROW", "", "the row number as the grid shows it, counted from 1: IF(ROW()=1, 100, acc[i-1]*rate) starts a running value at 100", 0)
def f_row(em: Emitter) -> E:
    return E(f"pd.Series(np.arange(1, len({em.name}) + 1), index={em.name}.index)", P_ATOM, "num", "s", intlike=True)


@fn("PREVIOUS", "values, rows, group1, group2, ...", "the value from rows rows above (default 1) inside each group, like PREVIOUS(sales, 12, product): the first rows of every group are blank. Plain sales[i-12] runs on over the borders of the groups", 1, 99)
def f_previous(em: Emitter, x: E, rows: E | None = None, *groups: E) -> E:
    return _moved(em, x, _rows(rows, "PREVIOUS"), list(groups) or None, "PREVIOUS")


@fn("PREV", "values, rows, by", "the value from the row above, written values[i-1]; rows: how many rows up (default 1); by: a column, to stay within each group, like PREV(price, 1, region) (several groups: PREVIOUS)", 1, 3)
def f_prev(em: Emitter, x: E, rows: E | None = None, by: E | None = None) -> E:
    return _moved(em, x, _rows(rows, "PREV"), by, "PREV")


@fn("NEXT", "values, rows, by", "the value from the row below, written values[i+1]; rows: how many rows down (default 1); by: a column, to stay within each group (NEXT never reaches into the next group when by is given)", 1, 3)
def f_next(em: Emitter, x: E, rows: E | None = None, by: E | None = None) -> E:
    return _moved(em, x, -_rows(rows, "NEXT"), by, "NEXT")


@fn("DIFF", "values, rows, by", "the value minus the value of the row above, like price - price[i-1]; rows: how many rows up (default 1); by: a column, to stay within each group (without by, a row at the top of a group is compared with the last row of the group before: PREVIOUS keeps inside)", 1, 3)
def f_diff(em: Emitter, x: E, rows: E | None = None, by: E | None = None) -> E:
    before = _moved(em, x, _rows(rows, "DIFF"), by, "DIFF")
    return em.binary("-", x, before)


@fn("OFFSET", "values, rows", "the value of the row this many rows down (negative: up): OFFSET(price, -1) is price[i-1], OFFSET(price, 1) is price[i+1]; it does not stop at the border of a group, PREVIOUS(price, 1, region) does", 2)
def f_offset(em: Emitter, x: E, rows: E) -> E:
    if isinstance(rows.val, bool) or not isinstance(rows.val, int):
        raise OpError("OFFSET needs the number of rows written as a whole number in the formula, like OFFSET(price, -1).")
    return _moved(em, x, -rows.val, None, "OFFSET")


_series_fn("CUMSUM", "running total", "{}.cumsum()", "num")
@fn("RANK", "number, range, order", "position when sorted: from largest to smallest (1 is the largest), or from smallest when order is 1. Write RANK(price) or, as in Excel, RANK(price, price) and RANK(price, price, 1): the range is the column itself", 1, 3)
def f_rank(em: Emitter, x: E, order: E | None = None, last: E | None = None) -> E:
    if x.shape == "v":
        raise OpError("RANK needs a column, not a single value.")
    if x.kind in ("mixed", "bool"):
        raise OpError("RANK needs a column of numbers (or dates), but this holds " + ("numbers and text mixed." if x.kind == "mixed" else "true/false values."))
    if order is not None and order.val is None and order.shape != "v":  # Excel's RANK(number, range, order)
        if order.code != x.code:
            raise OpError("RANK ranks a column among its own values, so the range is the same column: RANK(price, price). Another range is not supported.")
        order, last = last, None
    if last is not None:
        raise OpError("RANK takes the column, then the order: RANK(price, 1), or as in Excel RANK(price, price, 1).")
    ascending = False
    if order is not None:
        if not isinstance(order.val, (int, float)) or isinstance(order.val, bool):
            raise OpError("RANK's order is 0 (largest first) or 1 (smallest first), written in the formula.")
        ascending = order.val != 0
    return E(f'{em.series(x)}.rank({"" if ascending else "ascending=False, "}method="min")'.replace("(, ", "("), P_ATOM, "num", "s")


def _aggregate(name: str, method: str, help: str, keep_kind: bool = False, text_ok: bool = False, extra: str = ""):
    @fn(name, "value1, value2, ...", help + " (one column: over all rows; several values: across each row)", 1, 99)
    def run(em: Emitter, *args: E) -> E:
        kind = args[0].kind if keep_kind else "num"
        if keep_kind and any(a.kind == "date" for a in args):  # the latest or earliest date; blank dates are skipped
            if any(a.kind != "date" for a in args):
                raise OpError(f"{name} compares dates with dates, but one of the values is not a date.")
            if len(args) == 1:
                if args[0].shape == "v":
                    return args[0]
                return E(f"{em.series(args[0])}.{method}()", P_ATOM, "date", "v")
            pieces = [em.series(a) if a.shape != "v" else f"pd.Series({a.code}, index={em.name}.index)" for a in args]
            frame = f"{em.name}[[{', '.join(a.col for a in args)}]]" if all(a.col is not None for a in args) else f"pd.concat([{', '.join(pieces)}], axis=1)"
            return E(f"{frame}.{method}(axis=1)", P_ATOM, "date", "s")
        for a in args:
            if not text_ok:
                _num_only(em, a, name)
                if a.kind == "mixed":
                    raise OpError(f"{name} needs numbers, but this result holds numbers and text mixed.")
        if len(args) == 1:
            x = args[0]
            if x.shape == "v":
                if method == "count":
                    if x.val is not None:
                        return E("1", P_ATOM, kind, "v", val=1, intlike=True)
                    return E(f"int(pd.notna({x.code}))", P_ATOM, kind, "v", intlike=True)
                return E(x.code, P_ATOM, kind, "v", val=x.val)
            known = {}
            if name == "SUM":
                x = em.total_wraps(x)
                known = _element(x, True)
            elif name in ("MAX", "MIN"):
                known = _element(x)
            return E(f"{em.series(x)}.{method}({extra})", P_ATOM, kind, "v", extra=known)
        if name in ("MAX", "MIN"):
            series = [a for a in args if a.shape != "v"]
            single = [a for a in args if a.shape == "v" and a.kind == "num"]
            if len(series) == 1 and len(series) + len(single) == len(args):  # one column and single numbers: a blank stays blank, the numbers clip the rest
                code = em.series(em.fit(series[0], *single))
                for a in single:
                    code += f".clip({'lower' if name == 'MAX' else 'upper'}={a.code})"
                return E(code, P_ATOM, "num", "s")
        if all(a.col is not None for a in args):
            frame = f"{em.name}[[{', '.join(a.col for a in args)}]]"
        else:
            pieces = [em.series(a) if a.shape != "v" else f"pd.Series({a.code}, index={em.name}.index)" for a in args]
            frame = f"pd.concat([{', '.join(pieces)}], axis=1)"
        if name == "SUM" and _sum_wraps(args):  # whole numbers that add up to more than 64 bits hold: decimals, as in the other formulas
            if _WRAP_NOTE not in em.notes:
                em.notes.append(_WRAP_NOTE)
            frame += ".astype(float)"
        return E(f"{frame}.{method}(axis=1{', ' + extra if extra else ''})", P_ATOM, kind, "s", intlike=method == "count")

    return run


def _sum_wraps(args) -> bool:
    """Do these whole numbers, added up in a row, possibly come to more than a 64-bit number holds? (False when a value is not a whole number.)"""
    spans = [_span(a) for a in args]
    if any(sp is None for sp in spans) or not all(a.extra.get("ints") or isinstance(a.val, int) and not isinstance(a.val, bool) for a in args):
        return False
    low, high = sum(sp[0] for sp in spans), sum(sp[1] for sp in spans)
    bounds = _int_bounds(64, True)
    return low < bounds[0] or high > bounds[1]


_aggregate("SUM", "sum", "total")
_aggregate("AVERAGE", "mean", "average")
_aggregate("MIN", "min", "smallest value; one column with single numbers, like MIN(price, 100), gives the column cut at 100 and a blank stays blank", keep_kind=True)
_aggregate("MAX", "max", "largest value; one column with single numbers, like MAX(price, 0), gives the column raised to 0 and a blank stays blank (several columns ignore blanks, as in Excel)", keep_kind=True)
_aggregate("MEDIAN", "median", "middle value")
_aggregate("COUNT", "count", "how many values are filled in")
_aggregate("STDEV", "std", "standard deviation (of a sample)")
_aggregate("STDEVP", "std", "standard deviation of the whole population", extra="ddof=0")
_aggregate("VAR", "var", "variance (of a sample)")
_aggregate("VARP", "var", "variance of the whole population", extra="ddof=0")
_aggregate("COUNTA", "count", "how many values are filled in, numbers or text", text_ok=True)


@fn("COUNTUNIQUE", "values", "how many different values a column has (blanks are not counted); the same as COUNTA(UNIQUE(values)) in Excel", 1)
def f_countunique(em: Emitter, x: E) -> E:
    if x.shape == "v":
        raise OpError("COUNTUNIQUE needs a column, not a single value.")
    return E(f"{em.series(x)}.nunique()", P_ATOM, "num", "v", intlike=True)


# --------------------------------------------------------------------------------------------------


# --------------------------------------------------------------------------------------------------
# IFS SWITCH IFERROR


@fn("IFS", "test1, value1, test2, value2, ...", "the value of the first test that is true (blank when none is)", 2, 98)
def f_ifs(em: Emitter, *args: E) -> E:
    if len(args) % 2:
        raise OpError("IFS takes pairs: IFS(test1, value1, test2, value2, ...). One value or test is missing.")
    acc = None
    for test, value in reversed(list(zip(args[::2], args[1::2]))):
        acc = value if test.val is True and acc is None else f_if(em, test, value, acc)
    return acc


@fn("SWITCH", "value, match1, result1, match2, result2, ..., default", "the result of the first match, or the default", 3, 99)
def f_switch(em: Emitter, x: E, *rest: E) -> E:
    default = rest[-1] if len(rest) % 2 else None
    pairs = list(zip(rest[0::2], rest[1::2]))
    acc = default
    for match, result in reversed(pairs):
        acc = f_if(em, em.binary("==", x, match), result, acc)
    return acc


@fn("CHOOSE", "number, value1, value2, ...", "the value in this position: 1 gives value1, 2 gives value2 (blank for any other number)", 2, 99)
def f_choose(em: Emitter, index: E, *values: E) -> E:
    em.need_number(index, "CHOOSE")
    acc = None
    for n, value in reversed(list(enumerate(values, 1))):
        acc = f_if(em, em.binary("==", index, E(str(n), kind="num", shape="v", val=n, intlike=True)), value, acc)
    return acc


@fn("IFERROR", "value, other", "other where the value is an error (a division by zero or a value that is missing)", 2)
def f_iferror(em: Emitter, x: E, other: E) -> E:
    if x.shape == "v":
        if x.val is not None:
            return x
        if x.code == "np.nan":  # a division by zero between two numbers
            return other
        failed = "pd.isna(v)" + (" or abs(v) == np.inf" if x.kind == "num" else "")
        return E(f"(lambda v: {other.at(P_TERNARY + 1)} if {failed} else v)({x.code})", P_ATOM, _merge(x, other), "v")
    x = em.fit(x, other)
    body = em.series(x)
    if x.kind == "num":
        body += ".replace([np.inf, -np.inf], np.nan)"
    if _blank_for(other, x) is not other:  # "" among numbers or dates: the error becomes a blank
        return E(body, P_ATOM, x.kind, "s", nullable=True, intlike=False)
    if _differs(x, other):  # a number column cannot take text: the result holds both
        return E(f"{body}.astype(object).fillna({_fill_value(em, other)})", P_ATOM, "mixed", "s")
    if x.intlike and x.nullable and not other.intlike:
        return E(f"{body}.astype(float).fillna({_fill_value(em, other)})", P_ATOM, _merge(x, other), "s")
    return E(f"{body}.fillna({_fill_value(em, other)})", P_ATOM, _merge(x, other), "s")


# --------------------------------------------------------------------------------------------------
# SUMIFS and friends


_CRITERION = re.compile(r"(<=|>=|<>|<|>|=)?(.*)", re.S)
_PY_OP = {"=": "==", "<>": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}


def _number_text(text: str):
    try:
        v = float(text.replace(",", "")) if re.fullmatch(r"\s*[+-]?(\d[\d,]*\.?\d*|\.\d+)([eE][+-]?\d+)?\s*", text) else None
    except ValueError:
        return None
    if v is None:
        return None
    return int(v) if v.is_integer() and abs(v) < 2**53 else v


def _same_column(r: E, c: E) -> bool:
    return c.code == r.code and c.shape == "s" and not c.extra.get("foreign")


def _mask(em: Emitter, r: E, c: E, name: str) -> tuple[str, bool]:
    """Code for the rows of range r that meet criterion c, and whether it can be joined with & as it is."""
    v = c.val
    if v is None:
        raise OpError(
            f'{name} compares with a value written in the formula, like "North" or ">10", '
            "or with the same column to mean each row's own group, like SUMIFS(price, region, region)."
        )
    if isinstance(v, bool) or isinstance(v, (int, float)):
        op, raw = "=", v
    else:
        m = _CRITERION.fullmatch(v)
        op, raw = m[1] or "=", m[2]
    ref = r.at(P_ATOM)
    if isinstance(raw, str):
        if raw == "":
            return (f"{ref}.isna()" if op == "=" else f"{ref}.notna()"), True
        number = None if r.kind == "date" else _number_text(raw)
        if number is not None and not (r.kind == "str" and op in ("=", "<>")):
            raw = number
        elif r.kind == "date" and op != "=" or r.kind == "date":
            try:
                raw = pd.Timestamp(raw)
            except (ValueError, TypeError):
                raise OpError(f'"{raw}" is not a date, but {r.col or "the range"} holds dates.') from None
    if isinstance(raw, pd.Timestamp):
        return f"{ref} {_PY_OP[op]} pd.Timestamp({lit(raw.isoformat())})", False
    if isinstance(raw, bool):
        return f"{ref} {_PY_OP[op]} {raw}", False
    if isinstance(raw, (int, float)):
        if r.kind == "str" and op not in ("=", "<>"):  # as in Excel, text is never larger or smaller than a number: no row meets it
            return f"pd.Series(False, index={em.name}.index)", True
        return f"{ref} {_PY_OP[op]} {raw!r}", False
    if op not in ("=", "<>"):
        raise OpError(f'"{op}" compares numbers or dates, but "{raw}" is text.')
    text = ref if r.kind == "str" else f"{ref}.astype(str)"
    if "*" in raw or "?" in raw:  # wildcards
        pattern = re.escape(raw).replace(r"\*", ".*").replace(r"\?", ".")
        code = f"{text}.str.fullmatch({lit(pattern)}, case=False, na=False)"
        return (code if op == "=" else f"~{code}"), op == "="
    return f"{text}.str.lower() {_PY_OP[op]} {lit(raw.lower())}", False


def _ifs_foreign(em: Emitter, how: str, value: E | None, pairs: list[tuple[E, E]], name: str) -> E:
    """SUMIF and its family over the columns of ANOTHER sheet: one number for criteria written in the formula; for the column of this
    sheet as the criterion, each row gets the figure of its own group in the other sheet."""
    ranges = [r for r, _ in pairs] + ([value] if value is not None else [])
    if not all(r.extra.get("foreign") and r.shape == "s" for r in ranges) or len({r.extra["foreign"] for r in ranges}) != 1:
        raise OpError(f"{name} needs the range and the values from the same sheet: either all in this sheet or all in the other one.")
    sheet = ranges[0].extra["foreign"]
    if all(c.val is not None for _, c in pairs):
        pairs = [(E(r.code, P_ATOM, r.kind, "s", nullable=r.nullable), c) for r, c in pairs]
        return _ifs(em, how, value and E(value.code, P_ATOM, value.kind, "s"), pairs, name)
    if len(pairs) != 1 or pairs[0][1].shape != "s" or pairs[0][1].extra.get("foreign") or pairs[0][0].col is None:
        raise OpError(f"{name} over another sheet takes criteria written in the formula (\"North\", \">10\"), or one column of this sheet "
                      f"to look up each row's own group, like {name}({sheet}[price], region, {sheet}[region]).")
    r, c = pairs[0]
    agg = {"sum": "sum", "mean": "mean", "median": "median", "std": "std", "min": "min", "max": "max", "count": "size"}[how]
    if how != "count":
        _num_only(em, value, name)
    got = f"{sheet}.groupby({r.col}){'' if how == 'count' else f'[{value.col}]'}.{agg}()"
    code = f"{em.series(c)}.map({got})" + (".fillna(0)" if how in ("sum", "count") else "") + (".astype(int)" if how == "count" else "")
    return E(code, P_ATOM, "num", "s", intlike=how == "count")


def _ifs(em: Emitter, how: str, value: E | None, pairs: list[tuple[E, E]], name: str) -> E:
    if any(r.extra.get("foreign") for r, _ in pairs) or (value is not None and value.extra.get("foreign")):
        return _ifs_foreign(em, how, value, pairs, name)
    masks, keys = [], []
    for r, c in pairs:
        if r.shape == "a":
            r = E(em.series(r), P_ATOM, r.kind, "s", nullable=r.nullable)
        if r.shape != "s" or r.extra.get("foreign"):
            raise OpError(f"{name} needs whole columns (or calculations such as YEAR(date)) to look at, like {name}(price, region, \"North\").")
        if _same_column(r, c):
            keys.append(r)
        else:
            masks.append(_mask(em, r, c, name))
    if value is not None:
        if value.shape == "v":
            raise OpError(f"{name} needs a column of numbers to work on, not a single value.")
        _num_only(em, value, name)
    joined = " & ".join(code if atomic or len(masks) == 1 else f"({code})" for code, atomic in masks)
    if how == "sum":
        value = em.total_wraps(value)  # the total of a group wraps around when it does not fit 64 bits: such sums are decimals, with a note
    series = em.series(value) if value is not None else None
    agg = {"sum": "sum", "mean": "mean", "median": "median", "std": "std", "min": "min", "max": "max", "count": "sum"}[how]
    if not keys:
        if how == "count":
            return E(f"{joined}.sum()" if len(masks) == 1 and masks[0][1] else f"({joined}).sum()", P_ATOM, "num", "v", intlike=True)
        got = f"{series}.loc[{joined}].{agg}()"
        known = _element(value, True) if how == "sum" else _element(value) if how in ("min", "max") else {}
        if how in ("min", "max"):
            expr = f"(lambda v: 0 if pd.isna(v) else v)({got})" if value.nullable else f"np.nan_to_num({got})"
        else:
            expr = got
        return E(expr, P_ATOM, "num", "v", extra=known)  # no match gives 0, like Excel
    by = keys[0].code if len(keys) == 1 else "[" + ", ".join(k.code for k in keys) + "]"
    if any(k.extra.get("blanks") or k.col is None for k in keys):  # a calculation may be blank for some rows
        by += ", dropna=False"
    if how == "count":
        body = f"({joined})" if masks and not (len(masks) == 1 and masks[0][1]) else joined
        if not masks:
            return E(f'{em.series(keys[0])}.groupby({by}).transform("size")', P_ATOM, "num", "s", intlike=True)
        return E(f'{body}.groupby({by}).transform("sum")', P_ATOM, "num", "s", intlike=True)
    known = {}
    if not masks and how in ("min", "max"):
        known = _element(value)
    elif not masks and how == "sum" and value.extra.get("ints") and value.extra["ints"][0] < 64 and value.extra.get("n") is not None:
        sp = _span(value)  # a small type is made 64 bits wide: the total of a group does not fit its type
        series = em.series(em._widen(value))
        known = {"ints": (64, True, value.extra["ints"][2]), "span": (min(0, value.extra["n"] * sp[0]), max(0, value.extra["n"] * sp[1]))}
    body = f"{series}.where({joined})" if masks else series
    return E(f'{body}.groupby({by}).transform("{agg}")' + (".fillna(0)" if how in ("min", "max") else ""), P_ATOM, "num", "s", extra=known)


CASE_NOTE = 'capitals do not matter in a criterion (COUNTIF(region, "north") counts North), while = in a formula does tell them apart'


def _register_ifs(name: str, how: str):
    needs_value = how != "count"

    @fn(name, ("sum_range, " if needs_value else "") + "range1, criteria1, range2, criteria2, ...",
        {"sum": "add up the values of the rows that meet every criterion", "mean": "the average of the rows that meet every criterion",
         "min": "the smallest value among the rows that meet every criterion", "max": "the largest value among the rows that meet every criterion",
         "median": "the middle value of the rows that meet every criterion", "std": "the standard deviation (of a sample) of the rows that meet every criterion",
         "count": "count the rows that meet every criterion"}[how] + ' (criteria like "North" or ">10"; ' + CASE_NOTE + '; the column itself means each row\'s own group)',
        3 if needs_value else 2, 99)
    def run(em: Emitter, *args: E) -> E:
        value, rest = (args[0], args[1:]) if needs_value else (None, args)
        if len(rest) % 2:
            raise OpError(f"{name} takes a column and a criterion for each test: {name}({'sum_range, ' if needs_value else ''}range1, criteria1, ...).")
        return _ifs(em, how, value, list(zip(rest[0::2], rest[1::2])), name)


for _name, _how in (("SUMIFS", "sum"), ("AVERAGEIFS", "mean"), ("MEDIANIFS", "median"), ("STDEVIFS", "std"), ("MINIFS", "min"), ("MAXIFS", "max"), ("COUNTIFS", "count")):
    _register_ifs(_name, _how)


def _register_if(name: str, how: str):
    @fn(name, "range, criterion" + ("" if how == "count" else f", {'sum' if how == 'sum' else 'average'}_range"),
        {"sum": "add up the values where the range meets the criterion", "mean": "the average of the values where the range meets the criterion",
         "median": "the middle value where the range meets the criterion", "std": "the standard deviation (of a sample) where the range meets the criterion",
         "count": "count the rows where the range meets the criterion"}[how] + f" ({CASE_NOTE})", 2, 2 if how == "count" else 3)
    def run(em: Emitter, rng: E, criterion: E, values: E | None = None) -> E:
        return _ifs(em, how, None if how == "count" else (values or rng), [(rng, criterion)], name)


for _name, _how in (("SUMIF", "sum"), ("AVERAGEIF", "mean"), ("MEDIANIF", "median"), ("STDEVIF", "std"), ("COUNTIF", "count")):
    _register_if(_name, _how)


# --------------------------------------------------------------------------------------------------
# XLOOKUP


@fn("VLOOKUP", "value, sheet, column number, TRUE or FALSE", "like XLOOKUP on the first column of a sheet: FALSE is an exact match, TRUE (the default) the next smaller value", 3, 4)
def f_vlookup(em: Emitter, *args: E) -> E:  # Emitter.call handles it, because the sheet is named, not a column
    raise OpError("VLOOKUP looks in a whole sheet, written by its name: VLOOKUP(id, prices, 2, FALSE).")


@fn("XLOOKUP", "key, sheet[column], sheet[column], default, match mode", "find key in the first column and give the matching value of the second (the first match; default when there is none). Match mode 0 is exact, -1 the next smaller value, 1 the next larger", 3, 5)
def f_xlookup(em: Emitter, key: E, look: E, result: E, default: E | None = None, mode: E | None = None) -> E:
    for e in (look, result):
        if e.col is None or "sheet" not in e.extra:
            raise OpError("XLOOKUP looks in columns of a sheet, written like prices[id] and prices[price].")
    if look.extra["sheet"] != result.extra["sheet"]:
        raise OpError("XLOOKUP needs both columns from the same sheet.")
    sheet = look.extra["sheet"]
    table = sheet
    how = 0 if mode is None else mode.val
    if how not in (-1, 0, 1) or isinstance(how, bool):
        raise OpError("XLOOKUP's match mode is 0 (exact), -1 (next smaller value) or 1 (next larger value).")
    if look.extra.get("blanks"):
        table += f".dropna(subset=[{look.col}])"
    if look.extra["dups"]():
        table += f".drop_duplicates({look.col})"
    drop = ", drop=False" if look.col == result.col else ""
    found = f"{table}.set_index({look.col}{drop})[{result.col}]"
    blank_default = default is not None and default.val == "" and result.kind != "str"  # "" means "leave it blank"
    fill = ""  # a default of another kind than the result (text in a column of numbers) needs the column cast to object first
    if default is not None and not blank_default:
        cast = ".astype(object)" if result.kind not in ("str", "any", "mixed") and default.kind == "str" else (".astype(float)" if result.intlike and result.nullable and not default.intlike else "")
        fill = f"{cast}.fillna({_fill_value(em, default)})"
    if how:  # the table need not be sorted: reindex wants it in order, and takes the nearest key
        found += f'.sort_index()'
        method = "ffill" if how < 0 else "bfill"
        if key.shape == "v":
            code = f'{found}.reindex([{key.code}], method="{method}")'
            if default is not None and not blank_default and default.shape != "v":
                return E(f"(lambda v: {default.code} if pd.isna(v) else pd.Series(v, index={em.name}.index))({code}.iloc[0])", P_ATOM, _merge(result, default), "s")
            code += fill
            return E(f"{code}.iloc[0]", P_ATOM, result.kind, "v")
        k = em.series(key)
        if key.kind == "str" and (key.extra.get("blanks") or key.nullable):  # a blank text cannot be put in order with the others
            code = f'{found}.reindex({k}.fillna(""), method="{method}").set_axis({k}.index).where({k}.notna())'
        else:
            code = f'{found}.reindex({k}, method="{method}").set_axis({k}.index)'
        code += fill
        return E(code, P_ATOM, result.kind, "s")
    if key.shape == "v":
        if default is not None and default.shape != "v":
            return E(f"(lambda t: pd.Series(t[{key.code}], index={em.name}.index) if {key.code} in t.index else {default.code})({found})", P_ATOM, _merge(result, default), "s")
        return E(f"{found}.get({key.code}{', ' + default.code if default else ''})", P_ATOM, result.kind, "v")
    code = f"{em.series(key)}.map({found})" + fill
    return E(code, P_ATOM, result.kind, "s")


def _looked(em: Emitter, e: E, name: str) -> E:
    """A column to look in or to give: of this sheet or of another (prices[id]), with the sheet it belongs to."""
    if e.shape != "s" or e.col is None or "i" not in e.extra:
        raise OpError(f"{name} looks in columns of a sheet, written by name: {name}(price, MATCH(id, ids, 0)) or with another sheet, prices[price] and prices[id].")
    return e if "sheet" in e.extra else E(e.code, e.prec, e.kind, e.shape, e.nullable, e.intlike, e.val, e.col, {**e.extra, "sheet": em.name})


def _match_type(kind: E | None) -> int:
    how = 1 if kind is None else kind.val  # Excel's default is 1
    if how not in (-1, 0, 1) or isinstance(how, bool):
        raise OpError("MATCH's type is 0 (exact), 1 (the next smaller value) or -1 (the next larger value), written in the formula.")
    return how


@fn("MATCH", "value, range, type", "the position (from 1) of the first row where range equals value, blank when there is none: MATCH(id, ids, 0). Alone, only type 0 (exact) is possible; inside INDEX(price, MATCH(id, ids, 1)) type 1 gives the next smaller value and -1 the next larger", 2, 3)
def f_match(em: Emitter, key: E, look: E, kind: E | None = None) -> E:
    em.no_foreign(key)
    look = _looked(em, look, "MATCH")
    if _match_type(kind):
        raise OpError("MATCH alone gives positions of exact matches only: write 0 as its third argument. Types 1 and -1 work inside INDEX, as INDEX(price, MATCH(x, ids, 1)).")
    sheet = look.extra["sheet"]
    positions = f"pd.Series(range(1, len({sheet}) + 1), index={sheet}[{look.col}])[lambda s: ~s.index.duplicated()]"  # the first match
    if key.shape == "v":
        return E(f"{positions}.get({key.code}, np.nan)", P_ATOM, "num", "v")
    return E(f"{em.series(key)}.map({positions})", P_ATOM, "num", "s", nullable=True)


@fn("INDEX", "range, row", "a value from a column by position: INDEX(price, 3) is the third row's price; INDEX(price, MATCH(id, ids, 0)) is the price in the first row where ids equals id, also with another sheet: INDEX(prices[price], MATCH(id, prices[id], 0)). Blank when nothing matches", 2, 3)
def f_index(em: Emitter, rng: E, pos: E, col: E | None = None) -> E:
    rng = _looked(em, rng, "INDEX")
    if col is not None and col.val != 1:
        raise OpError("INDEX gives a value from one column, so its third argument can only be 1. Write the column you want as the first argument.")
    n = pos.val
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise OpError("INDEX needs a row number written in the formula, like INDEX(price, 3), or MATCH, like INDEX(price, MATCH(id, ids, 0)).")
    sheet = rng.extra["sheet"]
    frame = em.df if sheet == em.name else em.frames[sheet]
    if n > len(frame):
        raise OpError(f"INDEX asks for row {n}, but {sheet} has {len(frame):,} rows.")
    return E(f"{sheet}[{rng.col}].iloc[{n - 1}]", P_ATOM, rng.kind, "v", extra=_element(rng))


def index_match(em: Emitter, nodes: list) -> E:
    """INDEX(price, MATCH(id, ids, 0)): the lookup of XLOOKUP, with the first match."""
    match = nodes[1][2]
    if not 2 <= len(match) <= 3:
        raise OpError(f"MATCH takes 2 to 3 arguments: MATCH({FUNCTIONS_BY_NAME['MATCH']['args']}). You gave {len(match)}.")
    if len(nodes) == 3:
        col = em.emit(nodes[2])
        if col.val != 1:
            raise OpError("INDEX gives a value from one column, so its third argument can only be 1. Write the column you want as the first argument.")
    rng = _looked(em, em.emit(nodes[0]), "INDEX")
    key = em.no_foreign(em.emit(match[0]))
    look = _looked(em, em.emit(match[1]), "MATCH")
    how = _match_type(em.emit(match[2]) if len(match) == 3 else None)
    if look.extra["sheet"] != rng.extra["sheet"]:
        raise OpError("INDEX and MATCH have to look in columns of the same sheet.")
    mode = E(str(-how), kind="num", shape="v", val=-how) if how else None  # XLOOKUP's -1 is the next smaller value, which is MATCH's 1
    return f_xlookup(em, key, look, rng, None, mode)


# --------------------------------------------------------------------------------------------------
# TEXT, VALUE, FIND


_DATE_TOKENS = re.compile(r"yyyy|yy|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|nn|[^A-Za-z]+|.", re.I)
_STRFTIME = {"yyyy": "%Y", "yy": "%y", "mmmm": "%B", "mmm": "%b", "mm": "%m", "m": "%m", "dddd": "%A", "ddd": "%a", "dd": "%d", "d": "%d",
             "hh": "%H", "h": "%H", "ss": "%S", "s": "%S", "nn": "%M"}  # fmt: skip


def _date_parts(fmt: str) -> list[tuple[str, str]] | None:
    """A date format as parts: ("f", strftime text) or ("u", attribute) for a number without a leading zero (d, m, h, s)."""
    tokens = _DATE_TOKENS.findall(fmt)
    parts: list[tuple[str, str]] = []
    found = False
    for k, tok in enumerate(tokens):
        low = tok.lower()
        before = [t.lower() for t in tokens[:k] if t[0].isalpha()]
        after = [t.lower() for t in tokens[k + 1 :] if t[0].isalpha()]
        minutes = low in ("mm", "m") and bool((before and before[-1] in ("hh", "h")) or (after and after[0] in ("ss", "s")))
        if low in ("d", "m", "h", "s"):
            found = True
            parts.append(("u", {"d": "day", "m": "minute" if minutes else "month", "h": "hour", "s": "second"}[low]))
            continue
        if minutes:
            low = "nn"  # minutes, written between hours and seconds
        if low in _STRFTIME:
            found = True
            text = _STRFTIME[low]
        else:
            text = tok.replace("%", "%%")
        if parts and parts[-1][0] == "f":
            parts[-1] = ("f", parts[-1][1] + text)
        else:
            parts.append(("f", text))
    return parts if found else None


def _date_pattern(fmt: str) -> str | None:
    """The strftime pattern, when no part is written without a leading zero."""
    parts = _date_parts(fmt)
    return parts[0][1] if parts and len(parts) == 1 and parts[0][0] == "f" else None


_NUMBER_FORMAT = re.compile(r"(?P<pre>[^0#.,%]*)(?P<body>[0#,]*[0#](?:\.[0#]+)?|\.[0#]+)(?P<pct>%?)(?P<post>[^0#.,%]*)")


def _number_template(f: str, quoted: bool = True) -> tuple[str, bool, bool] | None:
    """('{:,.2f}' style template, whether it shows a percent, whether the minus sign must go in front of everything) for one
    section of a number format, None when unknown."""
    m = _NUMBER_FORMAT.fullmatch(f)
    if not m:
        return None
    body = m["body"]
    whole = body.split(".")[0]
    decimals = len(body.split(".")[1]) if "." in body else 0
    zeros = whole.count("0")  # 000 writes 5 as 005
    comma = "," in body
    pad = ""
    if zeros > 1:  # the sign is not counted: -5 in "000" is -005, so the width is for the number without its sign
        width = zeros + ((zeros - 1) // 3 if comma else 0) + (decimals + 1 if decimals else 0)
        pad = f"0{width}"
    spec = pad + ("," if comma else "") + f".{decimals}" + ("%" if m["pct"] else "f")
    pre, post = (t.replace('"', "").replace("{", "{{").replace("}", "}}") for t in (m["pre"], m["post"]))
    return pre + "{:" + spec + "}" + post, bool(m["pct"]), bool(pad or pre)


@fn("TEXT", "value, format", 'a number or date written as text: "0.00", "000", "#,##0", "0%", "$#,##0.00", "0;(0)", "0.00E+00", "yyyy-mm", "mmm d"', 2)
def f_text(em: Emitter, x: E, fmt: E) -> E:
    if fmt.kind != "str" or fmt.val is None:
        raise OpError('TEXT needs the format written in quotes, like TEXT(price, "0.00").')
    f = fmt.val
    if x.kind == "date":
        parts = _date_parts(f)
        if parts is None:
            raise OpError(f'"{f}" is not a date format. Use letters like yyyy, mm, dd, mmm, mmmm, dddd.')
        if x.shape == "v":
            base = x.at(P_ATOM)
            pieces = [f"{base}.strftime({lit(t)})" if k == "f" else f"str({base}.{t})" for k, t in parts]
            return E(" + ".join(pieces), P_ADD if len(pieces) > 1 else P_ATOM, "str", "v")
        base = em.series(x)
        pieces = [f"{base}.dt.strftime({lit(t)})" if k == "f" else f'{base}.dt.{t}.astype("Int64").astype("string")' for k, t in parts]
        return E(" + ".join(pieces) + '.fillna("")' if len(pieces) == 1 else "(" + " + ".join(pieces) + ').fillna("")', P_ATOM, "str", "s")
    clock = _date_parts(f) if x.kind == "num" else None
    if clock and all(k == "u" and t in ("hour", "minute", "second") or k == "f" and set(re.findall(r"%[A-Za-z]", t)) <= {"%H", "%M", "%S"} for k, t in clock):
        # hh:mm on a number: a fraction of a day (0.25 is 06:00), as in Excel
        if x.shape == "v":
            base = f"(pd.Timestamp(0) + pd.to_timedelta(round({x.at(P_MUL)} * 86400), unit=\"s\"))"
            pieces = [f"{base}.strftime({lit(t)})" if k == "f" else f"str({base}.{t})" for k, t in clock]
            return E(" + ".join(pieces), P_ADD if len(pieces) > 1 else P_ATOM, "str", "v")
        base = f'(pd.Timestamp(0) + pd.to_timedelta(({em.series(x)} * 86400).round(), unit="s"))'
        pieces = [f"{base}.dt.strftime({lit(t)})" if k == "f" else f'{base}.dt.{t}.astype("Int64").astype("string")' for k, t in clock]
        return E(" + ".join(pieces) + '.fillna("")' if len(pieces) == 1 else "(" + " + ".join(pieces) + ').fillna("")', P_ATOM, "str", "s")
    if x.kind == "str":
        raise OpError("TEXT formats numbers and dates, but this is text.")
    if x.kind in ("bool", "mixed"):
        raise OpError("TEXT formats numbers and dates, but this holds true/false or mixed values.")
    sci = re.fullmatch(r"0(?:\.(0+))?E([+-])0+", f, re.I)
    if sci:  # 0.00E+00: 1.23E+05, as Excel writes it (the exponent has two digits at least; E- leaves out the plus)
        template = "{:." + str(len(sci[1] or "")) + "E}"
        plain = ".replace(\"E+\", \"E\")" if sci[2] == "-" else ""
        if x.shape == "v":
            return E(f"{lit(template)}.format({x.code}){plain}", P_ATOM, "str", "v")
        if plain:
            return E(f'{em.series(x)}.map(lambda v: {lit(template)}.format(v){plain}, na_action="ignore").fillna("")', P_ATOM, "str", "s")
        return E(f'{em.series(x)}.map({lit(template)}.format, na_action="ignore").fillna("")', P_ATOM, "str", "s")
    sections = f.split(";")
    if len(sections) > 3:
        raise OpError(f'"{f}" has too many parts. A number format has up to three: positive;negative;zero.')
    made = [_number_template(sec) for sec in sections]
    if made[0] is None or (len(sections) > 1 and made[1] is None):
        raise OpError(f'"{f}" is not a number format I know. Try "0.00", "000", "#,##0", "0%", "0;(0)" or "$#,##0.00".')
    template, pct, outside = made[0]
    rounds = not x.intlike or pct  # 2.5 is "3" and 0.125 is "0.13", like Excel
    nudge = " * (1 + 4e-16)" if rounds else ""

    def one(var: str) -> str:
        if outside:  # -5 in "000" is -005 and in "$0.00" is -$5.00: the sign is not part of the number
            return f'"-" * ({var} < 0) + {lit(template)}.format(abs({var}){nudge})'
        return f"{lit(template)}.format({var}{nudge})"

    if len(sections) == 1:
        if x.shape == "v":
            if outside:
                return E(f"(lambda v: {one('v')})({x.code})", P_ATOM, "str", "v")
            shown = f"({half_up(x.at(P_ATOM))})" if rounds else x.code
            return E(f"{lit(template)}.format({shown})", P_ATOM, "str", "v")
        series = em.series(x)
        if outside:
            return E(f'{series}.map(lambda v: {one("v")}, na_action="ignore").fillna("")', P_ATOM, "str", "s")
        shown = f"({series}.mul(1 + 4e-16) + 0)" if rounds else f"({series} + 0)"  # + 0: -0.0 is written 0, not -0
        return E(f'{shown}.map({lit(template)}.format, na_action="ignore").fillna("")', P_ATOM, "str", "s")
    neg = made[1][0]
    body = f"{lit(neg)}.format(abs(v){nudge}) if v < 0 else {lit(template)}.format(v{nudge})"
    if outside:
        body = f"{lit(neg)}.format(abs(v){nudge}) if v < 0 else {one('v')}"
    if len(sections) == 3:
        zero = sections[2].replace('"', "")
        body = f"{lit(zero)} if v == 0 else {body}"
    if x.shape == "v":
        return E(f"(lambda v: {body})({x.code})", P_ATOM, "str", "v")
    return E(f'{em.series(x)}.map(lambda v: {body}, na_action="ignore").fillna("")', P_ATOM, "str", "s")


def _read_number(text: str) -> float | None:
    """What Excel's VALUE reads from a text: 1,234.5  $5  12%  (5)  -3."""
    t = text.strip()
    negative = t.startswith("(") and t.endswith(")")
    if negative:
        t = t[1:-1].strip()
    percent = t.endswith("%")
    t = t.rstrip("%").strip()
    dollar = t.startswith("$") or t.startswith("-$") or t.startswith("+$")
    t = t.replace("$", "").replace(",", "").strip()
    if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", t):
        return None
    value = Decimal(t)
    if percent:
        value /= 100
    return float(-value if negative else value)


@fn("VALUE", "text", "a number read from text (1,234.5, $5, 12% and 12 are fine; anything else is blank)", 1)
def f_value(em: Emitter, x: E) -> E:
    if x.kind == "num":
        return x
    if x.kind in ("bool", "date", "mixed"):
        raise OpError("VALUE reads numbers from text, but this holds " + {"bool": "true/false values", "date": "dates", "mixed": "numbers and text mixed"}[x.kind] + ".")
    if x.val is not None:
        number = _read_number(str(x.val))
        if number is None:
            raise OpError(f'"{x.val}" cannot be read as a number.')
        return _number(number)
    if x.shape == "v":  # read like a column of texts: the same marks, and blank where it is no number
        text = em.text(x).code
        if x.kind == "str":
            text = f"str({text})"
        clean = 'pd.to_numeric(t.replace(",", "").replace("$", "").rstrip("%"), errors="coerce") / (100 if t.endswith("%") else 1)'
        return E(f"(lambda t: {clean})({text})", P_ATOM, "num", "v")
    marks = "$%"
    if x.col is not None and "i" in x.extra and len(em.df) <= 1_000_000:  # only the marks the data has are handled
        found = em.df.iloc[:, x.extra["i"]].dropna().astype(str)
        marks = "".join(m for m in "$%" if found.str.contains(m, regex=False).any())
    text = em.text_series(x)
    cleaned = f'{text}.str.replace(r"[$,]", "", regex=True)' if "$" in marks else f'{text}.str.replace(",", "", regex=False)'
    if "%" not in marks:
        return E(f'pd.to_numeric({cleaned}, errors="coerce")', P_ATOM, "num", "s", extra={"may_be_empty": True})
    return E(f'pd.to_numeric({cleaned}.str.rstrip("%"), errors="coerce") / np.where({text}.str.endswith("%", na=False), 100, 1)', P_MUL, "num", "s", extra={"may_be_empty": True})


@fn("DATEVALUE", "text", "a date read from text such as 2024-03-01 or 1 March 2024 (blank where the text is not a date). 03/04/2024 is read month first: Change data type > Date lets you choose", 1)
def f_datevalue(em: Emitter, x: E) -> E:
    if x.kind == "date":
        return x
    if x.kind in ("num", "bool", "mixed"):
        raise OpError("DATEVALUE reads dates from text, but this holds " + {"num": "numbers", "bool": "true/false values", "mixed": "numbers and text mixed"}[x.kind] + ".")
    if x.val is not None:
        try:
            pd.Timestamp(x.val)
        except (ValueError, TypeError):
            raise OpError(f'"{x.val}" is not a date. Write it like 2024-01-31.') from None
        return E(f"pd.Timestamp({x.code})", P_ATOM, "date", "v")
    if x.shape == "v":
        return E(f'pd.to_datetime({x.code}, format="mixed", errors="coerce")', P_ATOM, "date", "v")
    return E(f'pd.to_datetime({em.text_series(x)}, format="mixed", errors="coerce")', P_ATOM, "date", "s")


@fn("FIND", "find, text, start", "the position of find inside text (the first character is 1; capitals matter; blank when it is not there)", 2, 3)
def f_find(em: Emitter, find: E, text: E, start: E | None = None) -> E:
    _needle(find, "FIND")
    begin = f", {_count(start, 'FIND', low=1) - 1}" if start is not None else ""
    if text.shape == "v":
        return E(f"{em.text(text).at(P_ATOM)}.find({em.text(find).code}{begin}) + 1 or np.nan", P_TERNARY, "num", "v")
    return E(f"({em.text_series(text)}.str.find({em.text(find).code}{begin}) + 1).replace(0, np.nan)", P_ATOM, "num", "s")


# --------------------------------------------------------------------------------------------------
# dates


def _need_date(e: E, name: str) -> None:
    if e.kind not in ("date", "any"):
        what = {"num": "numbers", "str": "text", "bool": "true/false values", "mixed": "numbers and text mixed"}.get(e.kind, e.kind)
        raise OpError(f"{name} needs a date, but this holds {what}. Change the column to a date first.")


def _whole(e: E, name: str, what: str) -> int:
    if e.val is None or e.kind != "num" or not float(e.val).is_integer():
        raise OpError(f"{name} needs {what} written as a whole number in the formula, like {name}(date, 1).")
    return int(e.val)


def _whole_number(em: Emitter, e: E) -> E:
    """Excel cuts the decimals off the parts of a date."""
    e = em.numeric(e)
    if e.intlike or e.kind != "num" or (e.val is not None and float(e.val).is_integer()):
        return e
    if e.shape == "v":
        return _number(int(e.val), intlike=True) if e.val is not None else E(f"int({e.code})", P_ATOM, "num", "v", intlike=True)
    return E(f"np.trunc({e.code})", P_ATOM, "num", e.shape)


def _years_fit(em: Emitter, y: E) -> bool:
    """Do the years of this column all lie in the range of dates pandas can hold?"""
    i = y.extra.get("i")
    if i is None:
        return False
    col = pd.to_numeric(em.df.iloc[:, i], errors="coerce")
    return bool(col.dropna().between(1678, 2261).all())


def _shown(e: E) -> str:
    """The code of e, or its value when it is a whole number worked out from numbers in the formula."""
    return str(int(e.val)) if isinstance(e.val, (int, float)) and not isinstance(e.val, bool) and float(e.val).is_integer() else e.code


@fn("DATE", "year, month, day", "a date from its parts (a month above 12 or a day past the end of the month goes on into the next one)", 3)
def f_date(em: Emitter, y: E, m: E, d: E) -> E:
    for e in (y, m, d):
        em.need_number(e, "DATE")
    y, m, d = (em.numeric(e) for e in (y, m, d))
    if y.shape == m.shape == d.shape == "v":
        if all(isinstance(e.val, (int, float)) for e in (y, m, d)):  # a date written in the formula is worked out here
            try:
                year = int(y.val) + (1900 if 0 <= int(y.val) <= 1899 else 0)
                stamp = pd.Timestamp(year=year, month=1, day=1) + pd.DateOffset(months=int(m.val) - 1) + pd.Timedelta(days=int(d.val) - 1)
                return E(f"pd.Timestamp({lit(stamp.strftime('%Y-%m-%d'))})", P_ATOM, "date", "v")
            except (ValueError, OverflowError, pd.errors.OutOfBoundsDatetime):
                return E("pd.NaT", P_ATOM, "date", "v")
        y, m, d = (_whole_number(em, e) for e in (y, m, d))
        one = E("1", kind="num", shape="v", val=1, intlike=True)
        first = f"pd.Timestamp(year={y.code}, month=1, day=1)"
        return E(f"{first} + pd.DateOffset(months={_shown(em.binary('-', m, one))}) + pd.Timedelta(days={_shown(em.binary('-', d, one))})", P_ADD, "date", "v")
    one = E("1", kind="num", shape="v", val=1, intlike=True)
    if y.shape == m.shape == "v":  # only the day varies
        y, m, d = (_whole_number(em, e) for e in (y, m, d))
        if isinstance(y.val, (int, float)) and isinstance(m.val, (int, float)):  # the first day of that month, worked out here
            try:
                year = int(y.val) + (1900 if 0 <= int(y.val) <= 1899 else 0)
                base = pd.Timestamp(year=year, month=1, day=1) + pd.DateOffset(months=int(m.val) - 1)
            except (ValueError, OverflowError, pd.errors.OutOfBoundsDatetime):
                return E("pd.NaT", P_ATOM, "date", "v")
            days = em.binary("-", d, one)
            return E(f'pd.Timestamp({lit(base.strftime("%Y-%m-%d"))}) + pd.to_timedelta({days.code}, unit="D")', P_ADD, "date", "s")
        first = f"pd.Timestamp(year={y.code}, month=1, day=1) + pd.DateOffset(months={_shown(em.binary('-', m, one))})"
        days = em.binary("-", d, one)
        return E(f'({first}) + pd.to_timedelta({days.code}, unit="D")', P_ADD, "date", "s")
    twelve = E("12", kind="num", shape="v", val=12)
    y, m, d = (_whole_number(em, e) for e in (y, m, d))
    total = em.binary("-", em.binary("+", em.binary("*", y, twelve), m), one)  # months since year 0: a month of 13 is January of the next year
    year, month = em.binary("//", total, twelve), em.binary("+", em.binary("%", total, twelve), one)
    year_code = year.code
    if y.col is not None and not _years_fit(em, y):
        year_code = f"{year.at(P_ATOM)}.where({year.at(P_ATOM)}.between(1678, 2261))"  # the dates pandas can hold
    code = f'pd.to_datetime(pd.DataFrame({{"year": {year_code}, "month": {month.code}, "day": 1}}, index={em.name}.index), errors="coerce")'
    if d.val == 1:
        return E(code, P_ATOM, "date", "s")
    days = em.binary("-", d, one)
    step = f"pd.Timedelta(days={_shown(days)})" if days.shape == "v" else f'pd.to_timedelta({days.code}, unit="D")'
    return E(f"{code} + {step}", P_ADD, "date", "s")


def _whole_day(em: Emitter, e: E) -> E:
    """A date with a time of day cut to its calendar day (23:00 to 01:00 the next day is 1 day)."""
    if not e.extra.get("times"):
        return e
    return E(f"{e.at(P_ATOM)}.normalize()" if e.shape == "v" else f"{em.series(e)}.dt.normalize()", P_ATOM, "date", e.shape)


@fn("DAYS", "end, start", "the number of whole calendar days from start to end (the times of day do not count)", 2)
def f_days(em: Emitter, end: E, start: E) -> E:
    _need_date(end, "DAYS")
    _need_date(start, "DAYS")
    return em.date_arith("-", _whole_day(em, end), _whole_day(em, start))  # whole calendar days: the times of day do not count


@fn("EDATE", "date, months", "the same day some months later (earlier when negative)", 2)
def f_edate(em: Emitter, x: E, months: E) -> E:
    n = _whole(months, "EDATE", "the number of months")
    _need_date(x, "EDATE")
    if x.shape == "v":
        return E(f"{x.at(P_ADD)} + pd.DateOffset(months={n})", P_ADD, "date", "v")
    return E(f"{em.series(x)} + pd.DateOffset(months={n})", P_ADD, "date", "s")


@fn("EOMONTH", "date, months", "the last day of the month, some months later (0 for the same month)", 2)
def f_eomonth(em: Emitter, x: E, months: E) -> E:
    n = _whole(months, "EOMONTH", "the number of months")
    _need_date(x, "EOMONTH")
    shift = f" + {n}" if n > 0 else f" - {-n}" if n < 0 else ""
    if x.shape == "v":
        return E(f"(pd.Period({x.code}, freq=\"M\"){shift}).end_time.normalize()", P_ATOM, "date", "v")
    base = em.series(x) + (".dt.tz_localize(None)" if x.extra.get("tz") else "")
    return E(f'({base}.dt.to_period("M"){shift}).dt.end_time.dt.normalize()', P_ATOM, "date", "s")


@fn("DATEDIF", "start, end, unit", 'whole years ("Y"), months ("M") or days ("D") from start to end', 3)
def f_datedif(em: Emitter, start: E, end: E, unit: E) -> E:
    _need_date(start, "DATEDIF")
    _need_date(end, "DATEDIF")
    u = str(unit.val).upper() if unit.val is not None else ""
    if u not in ("Y", "M", "D"):
        raise OpError('DATEDIF needs the unit in quotes: "Y" for years, "M" for months or "D" for days.')
    if u == "D":  # whole calendar days: the times of day do not count (23:00 to 01:00 the next day is 1)
        start, end = _whole_day(em, start), _whole_day(em, end)
    shape = _shape(start, end)
    inverted = f"{end.at(P_CMP + 1)} >= {start.at(P_CMP + 1)}"

    def ordered(e: E) -> E:  # start after end: Excel gives an error, the cell stays blank
        if shape == "v":
            return E(f"{e.at(P_TERNARY + 1)} if {inverted} else np.nan", P_TERNARY, "num", "v")
        return E(f"{em.series(e)}.where({inverted})", P_ATOM, "num", "s")

    if u == "D":
        return ordered(em.date_arith("-", end, start))

    def part(e: E, name: str) -> str:
        return _date_part(em, e, name)

    later = f"({part(end, 'month')} * 100 + {part(end, 'day')}) < ({part(start, 'month')} * 100 + {part(start, 'day')})"
    years = f"{part(end, 'year')} - {part(start, 'year')}"
    if u == "Y":
        return ordered(E(f"({years}) - ({later})", P_ADD, "num", shape))
    months = f"({years}) * 12 + {part(end, 'month')} - {part(start, 'month')}"
    return ordered(E(f"{months} - ({part(end, 'day')} < {part(start, 'day')})", P_ADD, "num", shape))


# --------------------------------------------------------------------------------------------------
# rounding in one direction, signs, tests for the kind of a value


def _digits(n: E | None, name: str) -> int:
    if n is None:
        return 0
    if not isinstance(n.val, (int, float)) or isinstance(n.val, bool) or not float(n.val).is_integer():
        raise OpError(f"{name} needs a whole number of digits such as 2, not a column.")
    return int(n.val)


def _directed(name: str, up: bool, help: str):
    @fn(name, "number, digits", help, 1, 2)
    def run(em: Emitter, x: E, digits: E | None = None) -> E:
        x = _num(em, x, name)
        n = _digits(digits, name)
        if x.intlike and n >= 0:
            return x
        if x.shape == "v":
            ref, sign, ab = x.at(P_ATOM), f"np.sign({x.code})", f"abs({x.code})"
        else:
            ref = em.series(x)
            sign, ab = f"np.sign({ref})", f"{ref}.abs()"
        up_or_down = f"np.ceil({{}} * (1 - 1e-15))" if up else "np.floor({} * (1 + 1e-15))"  # 15 digits count: 1.1 * 10 is 11
        scale = 10 ** abs(n)
        if n > 0:
            return E(f"{sign} * {up_or_down.format(f'{ab} * {scale}')} / {scale}", P_MUL, "num", x.shape)
        if n < 0:
            return E(f"{sign} * {up_or_down.format(f'{ab} / {scale}')} * {scale}", P_MUL, "num", x.shape)
        return E(f"{sign} * {up_or_down.format(ab)}", P_MUL, "num", x.shape)

    return run


_directed("ROUNDUP", True, "round away from zero to this many digits")
_directed("ROUNDDOWN", False, "round towards zero to this many digits")


@fn("TRUNC", "number, digits", "cut off the digits after this many (towards zero)", 1, 2)
def f_trunc(em: Emitter, x: E, digits: E | None = None) -> E:
    return FUNCTIONS_BY_NAME["ROUNDDOWN"]["fn"](em, x, digits)


def _multiple(name: str, up: bool, help: str):
    @fn(name, "number, significance", help, 1, 2)
    def run(em: Emitter, x: E, sig: E | None = None) -> E:
        x = _num(em, x, name)
        step = 1 if sig is None else sig.val
        if not isinstance(step, (int, float)) or isinstance(step, bool):
            raise OpError(f"{name} needs the multiple written as a number in the formula, like {name}(price, 0.05).")
        if step == 0:
            return E("0", P_ATOM, "num", "v", val=0)
        ref = x.at(P_ATOM) if x.shape == "v" else em.series(x)
        r = f"{ref} / {abs(step)!r}" if abs(step) != 1 else ref
        r = f"({r})" if abs(step) != 1 else r
        func = "np.ceil" if up else "np.floor"
        if step > 0:
            code = f"{func}({r} {'-' if up else '+'} np.abs({r}) * 1e-15)" + (f" * {step!r}" if step != 1 else "")
            return E(code, P_MUL if step != 1 else P_ATOM, "num", x.shape)
        # a negative multiple: numbers above zero have no answer; below zero, ceiling goes away from zero and floor towards it
        absolute = f"abs({ref})" if x.shape == "v" else f"{ref}.abs()"
        away = f"-{func}({absolute} / {abs(step)!r} * (1 {'-' if up else '+'} 1e-15)) * {abs(step)!r}"
        if x.shape == "v":
            return E(f"({away}) if {ref} <= 0 else np.nan", P_TERNARY, "num", "v")
        return E(f"({away}).where({ref} <= 0)", P_ATOM, "num", "s")

    return run


_multiple("CEILING", True, "round up to a multiple of the significance (CEILING(2.5, 1) is 3)")
_multiple("FLOOR", False, "round down to a multiple of the significance (FLOOR(2.5, 1) is 2)")


@fn("SIGN", "number", "1 for a positive number, -1 for a negative one, 0 for zero", 1)
def f_sign(em: Emitter, x: E) -> E:
    x = _num(em, x, "SIGN")
    return E(f"np.sign({x.code})", P_ATOM, "num", x.shape, intlike=x.intlike)


def _always(shape: str, value: bool) -> E:
    return E(repr(value), P_ATOM, "bool", "v", val=value)


@fn("ISNUMBER", "value", "true where the cell holds a number", 1)
def f_isnumber(em: Emitter, x: E) -> E:
    if x.shape == "v":
        return E(f"(lambda v: isinstance(v, (int, float, np.number)) and not isinstance(v, (bool, np.bool_)) and pd.notna(v))({x.code})", P_ATOM, "bool", "v")
    if x.kind == "num":
        return E(f"{em.series(x)}.notna()", P_ATOM, "bool", x.shape)
    if x.kind in ("str", "bool", "date"):
        return _always("v", False)
    return E(f"{em.series(x)}.map(lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v == v)", P_ATOM, "bool", "s")


@fn("ISTEXT", "value", "true where the cell holds text", 1)
def f_istext(em: Emitter, x: E) -> E:
    if x.shape == "v":
        return E(f"isinstance({x.code}, str)", P_ATOM, "bool", "v")
    if x.kind == "str":
        return E(f"{em.series(x)}.notna()", P_ATOM, "bool", x.shape)
    if x.kind in ("num", "bool", "date"):
        return _always("v", False)
    return E(f"{em.series(x)}.map(lambda v: isinstance(v, str))", P_ATOM, "bool", "s")


@fn("COUNTBLANK", "value1, value2, ...", "how many cells are empty (one column: over all rows; several values: across each row)", 1, 99)
def f_countblank(em: Emitter, *args: E) -> E:
    def blank(a: E) -> str:
        return f'{em.series(a)}.fillna("").eq("")' if a.kind == "str" else f"{em.series(a)}.isna()"

    if len(args) == 1:
        x = args[0]
        if x.shape == "v":
            return E(f"int(pd.isna({x.code}))", P_ATOM, "num", "v")
        return E(f"{blank(x)}.sum()", P_ATOM, "num", "v", intlike=True)
    flags = [blank(a) if a.shape != "v" else f"pd.Series(pd.isna({a.code}), index={em.name}.index)" for a in args]
    return E(f"pd.concat([{', '.join(flags)}], axis=1).sum(axis=1)", P_ATOM, "num", "s", intlike=True)


def _nth(name: str, method: str, help: str):
    @fn(name, "values, k", help, 2)
    def run(em: Emitter, x: E, k: E) -> E:
        if x.shape == "v":
            raise OpError(f"{name} needs a column, not a single value.")
        x = _num(em, x, name)
        if not isinstance(k.val, int) or isinstance(k.val, bool) or k.val < 1:
            raise OpError(f"{name} needs the position as a whole number such as 3 written in the formula.")
        return E(f"{em.series(x)}.{method}({k.val}).reset_index(drop=True).get({k.val - 1}, np.nan)", P_ATOM, "num", "v", extra=_element(x))

    return run


_nth("LARGE", "nlargest", "the k-th largest value (LARGE(price, 1) is the largest)")
_nth("SMALL", "nsmallest", "the k-th smallest value (SMALL(price, 1) is the smallest)")


@fn("PERCENTILE", "values, k", "the value below which this share of the numbers lies (k from 0 to 1; 0.5 is the median)", 2)
def f_percentile(em: Emitter, x: E, k: E) -> E:
    if x.shape == "v":
        raise OpError("PERCENTILE needs a column, not a single value.")
    x = _num(em, x, "PERCENTILE")
    if not isinstance(k.val, (int, float)) or isinstance(k.val, bool) or not 0 <= k.val <= 1:
        raise OpError("PERCENTILE needs k between 0 and 1 written in the formula, like PERCENTILE(price, 0.9).")
    return E(f"{em.series(x)}.quantile({k.val!r})", P_ATOM, "num", "v")


# --------------------------------------------------------------------------------------------------
# text: SEARCH REPLACE EXACT TEXTJOIN


def _needle(find: E, name: str) -> E:
    if find.shape != "v":
        raise OpError(f'{name} needs the text to find written in quotes, like {name}("-", name).')
    return find


@fn("SEARCH", "find, text, start", "the position of find inside text, capitals do not matter and ? and * stand for any character (the first character is 1; blank when it is not there)", 2, 3)
def f_search(em: Emitter, find: E, text: E, start: E | None = None) -> E:
    _needle(find, "SEARCH")
    begin = 0 if start is None else _count(start, "SEARCH", low=1) - 1
    wild = isinstance(find.val, str) and ("*" in find.val or "?" in find.val)
    if text.shape == "v":
        if wild:
            raise OpError("SEARCH with ? or * needs a column of text to look in.")
        low = f"{em.text(text).at(P_ATOM)}.lower().find({em.text(find).at(P_ATOM)}.lower(){f', {begin}' if begin else ''}) + 1 or np.nan"
        return E(low, P_TERNARY, "num", "v")
    base = em.text_series(text)
    if wild:
        pattern = re.escape(find.val).replace(r"\*", ".*?").replace(r"\?", ".")
        found = f"{base}{f'.str[{begin}:]' if begin else ''}.str.extract({lit('(?is)^(.*?)' + pattern)}, expand=False).str.len() + {begin + 1}"
        return E(f"({found})", P_ATOM, "num", "s")
    code = f"({base}.str.lower().str.find({em.text(find).at(P_ATOM)}.lower(){f', {begin}' if begin else ''}) + 1).replace(0, np.nan)"
    return E(code, P_ATOM, "num", "s")


@fn("REPLACE", "text, start, count, new text", "replace count characters from a position (the first is 1) with new text", 4)
def f_replace(em: Emitter, x: E, start: E, n: E, new: E) -> E:
    a, k = _count(start, "REPLACE", low=1), _count(n, "REPLACE")
    head, tail = _slice(em, x, "", str(a - 1)), _slice(em, x, str(a - 1 + k), "")
    return em.concat([head, new, tail])


@fn("EXACT", "text1, text2", "true when two texts are the same, capitals included", 2)
def f_exact(em: Emitter, a: E, b: E) -> E:
    return em.binary("==", em.text(a), em.text(b))


@fn("TEXTJOIN", "delimiter, ignore empty, text1, text2, ...", "join several values with a delimiter between them (TRUE for ignore empty leaves out the empty ones)", 3, 99)
def f_textjoin(em: Emitter, delim: E, ignore: E, *parts: E) -> E:
    if delim.kind != "str" or delim.val is None:
        raise OpError('TEXTJOIN needs the delimiter written in quotes, like TEXTJOIN(", ", TRUE, a, b).')
    if not isinstance(ignore.val, bool):
        raise OpError("The second TEXTJOIN value is TRUE (leave out empty values) or FALSE.")
    if not ignore.val:
        items: list[E] = []
        for k, part in enumerate(parts):
            if k:
                items.append(delim)
            items.append(part)
        return em.concat(items)
    shown = [em.text(p) if p.shape == "v" else E(f'{em.series(p) if p.kind == "str" else em.text_series(p)}', P_ATOM, "str", "s") for p in parts]
    if all(p.shape == "v" for p in parts):
        return E(f"{delim.code}.join(v for v in [{', '.join(p.code for p in shown)}] if v)", P_ATOM, "str", "v")
    frame = f"pd.concat([{', '.join(em.series(p) if p.shape != 'v' else f'pd.Series({p.code}, index={em.name}.index)' for p in shown)}], axis=1)"
    return E(f'{frame}.apply(lambda row: {delim.code}.join(row.dropna().astype(str).loc[lambda v: v != ""]), axis=1)', P_ATOM, "str", "s")


# --------------------------------------------------------------------------------------------------
# products, times, working days


@fn("SUMPRODUCT", "values1, values2, ...", "multiply the columns row by row and add everything up", 1, 99)
def f_sumproduct(em: Emitter, *args: E) -> E:
    for a in args:
        _num_only(em, a, "SUMPRODUCT")
        em.need_number(a, "SUMPRODUCT")
    if all(a.shape == "v" for a in args):
        raise OpError("SUMPRODUCT needs columns, not single values.")
    args = tuple(em.numeric(a) for a in args)
    product = args[0].at(P_MUL)
    for a in args[1:]:
        product += f" * {a.at(P_MUL + 1)}"
    if len(args) == 1:
        product = em.series(args[0])
    elif any(a.shape == "a" for a in args) and not any(a.shape == "s" for a in args):
        product = f"pd.Series({product})"
    return E(f"({product}).sum()" if len(args) > 1 else f"{product}.sum()", P_ATOM, "num", "v")


_date("HOUR", "hour", "the hour of a time, 0 to 23")
_date("MINUTE", "minute", "the minute of a time, 0 to 59")
_date("SECOND", "second", "the second of a time, 0 to 59")


@fn("NOW", "", "the date and time now", 0)
def f_now(em: Emitter) -> E:
    return E("pd.Timestamp.now()", P_ATOM, "date", "v", extra={"times": True})  # with a time of day: NOW() - TODAY() is a fraction of a day


def _days(em: Emitter, e: E) -> str:
    """e as numpy dates (whole days); a missing date becomes day 0, the caller blanks those rows."""
    if e.shape == "v":
        return f"np.datetime64({e.at(P_ATOM)}, \"D\")"
    series = em.series(e)
    if not e.extra.get("blanks") and e.col is not None:
        return f'{series}.to_numpy("datetime64[D]")'
    return f'{series}.fillna(pd.Timestamp(0)).to_numpy("datetime64[D]")'


def _holidays(em: Emitter, hol: E | None, name: str) -> str:
    """, holidays=... for np.busday_*: a column of dates (of this sheet or another), blanks left out."""
    if hol is None:
        return ""
    if hol.kind not in ("date", "any") or hol.shape == "v" or hol.col is None:
        raise OpError(f"The holidays of {name} are a column of dates, like holidays[date].")
    return f', holidays={em.series(hol)}.dropna().to_numpy("datetime64[D]")'


def _unblank(em: Emitter, code: str, *args: E) -> str:
    series = [a for a in args if a.shape != "v" and not (a.col is not None and not a.extra.get("blanks"))]
    if not series:
        return code
    return f"{code}.where({' & '.join(em.series(a) + '.notna()' for a in series)})"


@fn("NETWORKDAYS", "start, end, holidays", "the number of working days (Monday to Friday) from start to end, both included (holidays: a column of dates such as holidays[date], not counted)", 2, 3)
def f_networkdays(em: Emitter, start: E, end: E, hol: E | None = None) -> E:
    for e in (start, end):
        if e.kind != "date":
            raise OpError("NETWORKDAYS needs two dates, but one of them holds " + ("numbers" if e.kind == "num" else "text or mixed values") + ". Change it to a date first.")
    a, b = _days(em, start), _days(em, end)
    core = f'(lambda a, b: np.busday_count(np.minimum(a, b), np.maximum(a, b) + np.timedelta64(1, "D"){_holidays(em, hol, "NETWORKDAYS")}) * np.where(a <= b, 1, -1))({a}, {b})'
    if start.shape == end.shape == "v":
        return E(core, P_ATOM, "num", "v")
    return E(_unblank(em, f"pd.Series({core}, index={em.name}.index)", start, end), P_ATOM, "num", "s")


@fn("WORKDAY", "start, days, holidays", "the working day (Monday to Friday) this many days after start (before it when negative); holidays: a column of dates such as holidays[date], skipped", 2, 3)
def f_workday(em: Emitter, start: E, days: E, hol: E | None = None) -> E:
    if start.kind != "date":
        raise OpError("WORKDAY needs a date to start from, but this holds " + ("numbers" if start.kind == "num" else "text or mixed values") + ". Change it to a date first.")
    n = _count(days, "WORKDAY", 0, low=-10**9) if isinstance(days.val, int) else None
    if n is None or isinstance(days.val, bool):
        raise OpError("WORKDAY needs the number of days written as a whole number in the formula, like WORKDAY(date, 5).")
    if n == 0:
        return start
    roll = "backward" if n > 0 else "forward"  # a weekend start counts as the working day before (after) it
    core = f'np.busday_offset({_days(em, start)}, {n}, roll="{roll}"{_holidays(em, hol, "WORKDAY")})'
    if start.shape == "v":
        return E(f"pd.Timestamp({core})", P_ATOM, "date", "v")
    return E(_unblank(em, f"pd.Series({core}, index={em.name}.index)", start), P_ATOM, "date", "s")


_READ_FAILED = re.compile(r"Did not expect|The formula has a character I do not understand|There is no function called|\"[^\"]+\" needs numbers")  # the formula could not be read, or a column name was read as something else


def _unbracketed(body: str) -> str:
    return re.sub(r"\[(?:[^\[\]]|\[[^\[\]]*\]|\]\])*\]", lambda m: " " * len(m.group()), body)


def _bracketed(label: str) -> str:
    return "[" + label.replace("]", "]]") + "]"


_QUOTES = re.compile(r"`([^`]+)`|'([^']+)'|\u2018([^\u2019]+)\u2019|\u201c([^\u201d]+)\u201d|\u00ab([^\u00bb]+)\u00bb")
_ARITHMETIC = re.compile(r'(?:[-+*/^]\s*"([^"]+)")|(?:"([^"]+)"\s*[-+*/^])')


def _name_hint(body: str, df: pd.DataFrame) -> str | None:
    """When a formula cannot be read because a column name with a space (or other special characters) is not in square brackets, or is in
    quotes or backticks, the sentence that says so and names the real column; else None."""
    labels = [str(c) for c in df.columns]
    if not labels or len(labels) > 50_000:
        return None
    flat = {re.sub(r"[\W_]+", "", c.casefold()): c for c in reversed(labels) if re.sub(r"[\W_]+", "", c.casefold())}

    def column(text: str) -> str | None:
        key = re.sub(r"[\W_]+", "", text.casefold())
        return next((c for c in labels if c == text), None) or flat.get(key)

    plain = _masked(body)  # without texts and column names in brackets
    for m in _QUOTES.finditer(plain):
        text = next(g for g in m.groups() if g is not None)
        if found := column(text):
            return f"A column name does not go in quotes or backticks. Put it in square brackets: {_bracketed(found)}."
    for m in _ARITHMETIC.finditer(_unbracketed(body)):
        text = next(g for g in m.groups() if g is not None)
        if found := column(text):
            return f"A column name does not go in quotes: a quote makes it text, and text cannot be calculated with. Put it in square brackets: {_bracketed(found)}."
    lower = plain.casefold()
    for label in labels:  # the whole name is there, only without brackets
        if len(label) > 1 and label == label.strip() and label.split() and label.split()[0].casefold() in lower and not re.fullmatch(r"\w+", label) and re.search(r"(?<!\w)" + r"\s+".join(map(re.escape, label.split())) + r"(?!\w)", plain, re.I):
            spaced = " " in label.strip()
            return (f"Column names with spaces go in square brackets: {_bracketed(label)}." if spaced
                    else f"Column names with special characters go in square brackets: {_bracketed(label)}.")
    try:
        toks = tokenize(body)
    except OpError:
        return None
    run: list = []
    for tok in [*toks, Tok("end", "", len(body))]:
        if tok.kind in ("name", "num") and run and body[run[-1].pos + len(run[-1].text): tok.pos].strip() == "" and body[run[-1].pos + len(run[-1].text): tok.pos]:
            run.append(tok)
            continue
        if len(run) > 1:
            typed = body[run[0].pos: run[-1].pos + len(run[-1].text)]
            if (found := column(typed)):
                return f"Column names with spaces go in square brackets: {_bracketed(found)}."
            near = difflib.get_close_matches(typed.casefold(), [c.casefold() for c in labels], n=1, cutoff=0.85)
            if near:
                found = next(c for c in labels if c.casefold() == near[0])
                return f'"{typed}" is not a column. Column names with spaces go in square brackets. Did you mean {_bracketed(found)}?'
        run = [tok] if tok.kind in ("name", "num") else []
    return None


def translate(text: str, df: pd.DataFrame, name: str, frames: dict[str, pd.DataFrame] | None = None, target: str | None = None,
              values: dict | None = None, notes: list | None = None) -> str:
    """The code of a formula. `notes`: a list that receives what is worth telling about the code (a calculation done in decimals)."""
    try:
        return _translate(text, df, name, frames, target, values, notes)
    except OpError as e:
        hint = _name_hint(str(text or "").strip().removeprefix("="), df) if _READ_FAILED.match(str(e)) else None
        if hint:
            raise OpError(hint) from None
        raise


def _translate(text: str, df: pd.DataFrame, name: str, frames: dict[str, pd.DataFrame] | None = None, target: str | None = None,
               values: dict | None = None, notes: list | None = None) -> str:
    """'=price*qty' -> 'sales["price"] * sales["qty"]'. Raises OpError with a plain sentence.

    `target` is the label of the column the formula is written into. A formula that uses the row above of that column
    (`=acc[i-1]*rate`) is a recurrence: the result is then several lines, the statements that calculate the column
    and, as the last line, the expression to assign (`out`). Without a recurrence the result is one expression.

    `values` maps the names of single values to their values (numbers, text, dates, true/false). `$name` always means the value;
    a bare name is a column first and a value when there is no such column. A value is written as its plain variable."""
    body = (text or "").strip()
    if body.startswith("="):
        body = body[1:]
    if not body.strip():
        raise OpError("Type a formula such as =price*2.")
    em = Emitter(df, name, frames, values)
    _absolute_cells(body, em.values)
    _spreadsheet_cells(body, em)
    tree = Parser(tokenize(body)).parse()
    if target is not None:
        code = _recurrence(tree, em, str(target), body)
        if code is not None:
            return code
    code = em.no_foreign(em.emit(tree)).code
    if notes is not None:
        notes.extend(n for n in em.notes if n not in notes)
    return code


def _masked(body: str) -> str:
    return re.sub(r'"(?:[^"]|"")*"|\[(?:[^\[\]]|\[[^\[\]]*\]|\]\])*\]', lambda m: " " * len(m.group()), body)


def _absolute_cells(body: str, values: dict) -> None:
    """$B$1 and B$1 typed by Excel habit: single cells have names here."""
    for m in _ABSOLUTE.finditer(_masked(body)):
        if m.group().lstrip("$") not in values and m.group()[1:] not in values:
            raise OpError(single_cells_hint(values))


def translate_value(text: str, df: pd.DataFrame, name: str, frames: dict | None = None, values: dict | None = None) -> str:
    try:
        return _translate_value(text, df, name, frames, values)
    except OpError as e:
        hint = _name_hint(str(text or "").strip().removeprefix("="), df) if _READ_FAILED.match(str(e)) else None
        if hint:
            raise OpError(hint) from None
        raise


def _translate_value(text: str, df: pd.DataFrame, name: str, frames: dict | None = None, values: dict | None = None) -> str:
    """The code of a formula that has to give ONE value (a number, text, date or true/false), for a single cell.

    `=AVERAGE(price)` -> `sales["price"].mean()`, `=100` -> `100`. A formula that gives a whole column is refused in words."""
    body = (text or "").strip().removeprefix("=")
    if not body.strip():
        raise OpError("Type a formula such as =AVERAGE(price), or a number.")
    em = Emitter(df, name, frames, values)
    _absolute_cells(body, em.values)
    _spreadsheet_cells(body, em)
    tree = Parser(tokenize(body)).parse()
    e = em.no_foreign(em.emit(tree))
    if e.shape != "v":
        raise OpError("This formula gives a whole column, not one number. For one number use a summary such as AVERAGE(price), "
                      "SUM(price), MAX(price) or COUNT(price), or add a column instead.")
    return e.code


_PREFIX = {"AVERAGE": "avg", "STDEV": "std", "STDEVP": "std", "VAR": "var", "VARP": "var", "COUNTA": "count", "COUNTBLANK": "blanks",
           "SUMIF": "sum", "SUMIFS": "sum", "COUNTIF": "count", "COUNTIFS": "count", "AVERAGEIF": "avg", "AVERAGEIFS": "avg",
           "MEDIANIF": "median", "MEDIANIFS": "median", "STDEVIF": "std", "STDEVIFS": "std", "MINIFS": "min", "MAXIFS": "max", "PERCENTILE": "pct", "LARGE": "large", "SMALL": "small"}


def suggest_name(text: str, taken=()) -> str:
    """A name for the value a formula gives: =AVERAGE(price) -> avg_price, =MAX([unit price]) -> max_unit_price, 100 -> value."""
    body = (text or "").strip().removeprefix("=")
    base = "value"
    try:
        node = Parser(tokenize(body)).parse()
    except OpError:
        node = None
    if node is not None and node[0] == "call":
        first = node[2][0] if node[2] else None
        word = _PREFIX.get(node[1], node[1].lower())
        if first is not None and first[0] in ("name", "col", "val"):
            base = f"{word}_{first[1]}"
        elif first is not None and first[0] == "ref":
            base = f"{word}_{first[2]}"
        else:
            base = word
    base = re.sub(r"\W+", "_", base).strip("_").lower() or "value"
    if base[0].isdigit() or base in _PY_WORDS - {"k", "out"}:
        base = f"value_{base}"
    name, n = base, 2
    while name in set(taken):
        name, n = f"{base}_{n}", n + 1
    return name


def rename_value_in(text: str, old: str, new: str, df: pd.DataFrame | None = None) -> str:
    """The formula with the single cell `old` called `new`: $old becomes $new, and a bare old becomes $new when no column of
    the sheet has that name."""
    if not re.fullmatch(r"[^\W\d]\w*", new or ""):
        raise OpError("A name for a single cell is letters, digits and underscores, starting with a letter.")
    labels = set() if df is None else {str(c) for c in df.columns.tolist()}
    out, at = [], 0
    mask = _masked(text)
    for m in re.finditer(r"\$?[^\W\d]\w*", mask):
        word = m.group()
        dollar = word.startswith("$")
        if (word.lstrip("$") != old) or (not dollar and (old in labels or mask[m.end() : m.end() + 1] == "(")):
            continue
        if not dollar and m.start() and mask[m.start() - 1] in "_.":
            continue
        out.append((m.start(), m.end()))
    for a, b in reversed(out):
        text = text[:a] + "$" + new + text[b:]
    return text


def own_column_use(text: str, df: pd.DataFrame, target: str) -> str | None:
    """How a formula for column `target` uses that column: "rows above" (a recurrence: acc[i-1]), "old values" (the column itself,
    as it is before the formula runs) or None."""
    body = (text or "").strip().removeprefix("=")
    try:
        found: dict = {}
        _mark(Parser(tokenize(body)).parse(), str(target), found)
    except OpError:
        return "rows above"
    return "rows above" if found.get("prev") else "old values" if found.get("self") else None


def _same_name(text: str, target: str) -> bool:
    return text == target or text.casefold() == target.casefold()


def _mark(node, target: str, found: dict):
    """The tree with the uses of the target column marked: ("prev",) the row above, ("self",) the same row."""
    tag = node[0]
    if tag in ("name", "col") and _same_name(node[1], target):
        found["self"] = True
        return ("self",)
    own = None
    if tag == "shift" and node[1][0] in ("name", "col") and _same_name(node[1][1], target):
        own = node[2]
    elif tag == "ref" and _same_name(node[1], target) and subscript(node[2]) is not None:
        own = subscript(node[2])
    elif tag == "call" and node[1] in ("PREV", "NEXT") and node[2] and node[2][0][0] in ("name", "col") and _same_name(node[2][0][1], target):
        rows = node[2][1] if len(node[2]) > 1 else ("num", "1")
        if rows[0] != "num" or len(node[2]) > 2:
            raise OpError(f"{node[1]} of its own column takes the number of rows written in the formula: {node[1]}({target}, 1).")
        try:
            step = float(rows[1])
        except ValueError:
            step = 0.5
        if not step.is_integer():
            raise OpError(f"{node[1]} of its own column takes the number of rows written in the formula: {node[1]}({target}, 1).")
        own = -int(step) if node[1] == "PREV" else int(step)
    if own is not None:
        if own == 0:
            found["self"] = True
            return ("self",)
        if own == -1:
            found["prev"] = True
            return ("prev",)
        if own < 0:
            raise OpError(f"A column can use the row directly above it ({target}[i-1]), not the rows further up.")
        raise OpError(f"A column cannot use its own row below ({target}[i+1]): that value is not calculated yet.")
    if tag == "call":
        return ("call", node[1], [_mark(a, target, found) for a in node[2]])
    return tuple(_mark(p, target, found) if isinstance(p, tuple) else p for p in node)


_PY_WORDS = {"out", "k", "np", "pd", "plt", "True", "False", "None", "and", "or", "not", "if", "else", "for", "in", "is", "def", "class", "from", "as", "del", "pass", "try", "with", "while", "yield", "lambda", "global", "import", "raise", "return", "assert", "break", "continue", "except", "finally", "nonlocal", "await", "async", "elif"}


class _Loop:
    """A formula for one row, written for plain Python numbers: the columns are lists indexed by k, the column itself is `out`."""

    def __init__(self, em: Emitter):
        self.em = em
        self.taken = set(em.frames) | set(em.values) | {em.name}  # names of the document that the helper variables must not touch
        self.o, self.k = self.free("_out"), self.free("_i")
        self.inputs: dict[str, str] = {}  # variable -> line that makes the list
        self.names: dict[str, str] = {}  # column label -> variable
        self.prev_ok = True
        self.own_start = False

    def free(self, name: str) -> str:
        while name in self.taken or name in getattr(self, "inputs", {}):
            name += "_"
        return name

    def var(self, text: str) -> str:
        e = self.em.column(text, True)
        if e.kind not in ("num", "bool"):
            raise OpError(f'A column that uses its own row above works with numbers, but "{text}" holds ' + ("dates." if e.kind == "date" else "text or mixed values."))
        label = e.extra["i"]
        if label in self.names:
            return self.names[label]
        base = re.sub(r"\W+", "_", str(self.em.df.columns[label])).strip("_") or "col"
        name, n = f"_{base}", 2  # helper variables start with an underscore, so they never touch a sheet or a value of the user
        while name in self.inputs or name in self.taken or name in (self.o, self.k):
            name, n = f"_{base}_{n}", n + 1
        plain = isinstance(self.em.df.dtypes.iloc[label], np.dtype) and self.em.df.dtypes.iloc[label].kind == "f"
        self.inputs[name] = f"{name} = {e.code}{'' if plain else '.astype(float)'}.tolist()"
        self.names[label] = name
        return name

    def emit(self, node) -> E:
        tag = node[0]
        if tag == "num":
            val = float(node[1]) if re.search(r"[.eE]", node[1]) else int(node[1])
            return E(repr(val), P_ATOM, "num", "v", val=val)
        if tag == "bool":
            return E(repr(node[1]), P_ATOM, "bool", "v", val=node[1])
        if tag == "val" or (tag == "name" and not self.em._find(node[1]) and node[1] in self.em.values):
            e = self.em.value(node[1])
            if e.kind not in ("num", "bool"):
                raise OpError(f'A column that uses its own row above works with numbers, but the single cell "{node[1]}" holds something else.')
            return e
        if tag in ("name", "col"):
            return E(f"{self.var(node[1])}[{self.k}]", P_ATOM, "num", "v")
        if tag == "shift" and node[1][0] in ("name", "col"):
            if node[2] != -1:
                raise OpError("Next to its own row above, a formula like this can use the row above of other columns (price[i-1]), not others.")
            return E(f"({self.var(node[1][1])}[{self.k} - 1] if {self.k} else np.nan)", P_ATOM, "num", "v")
        if tag == "ref" and subscript(node[2]) == -1:
            return E(f"({self.var(node[1])}[{self.k} - 1] if {self.k} else np.nan)", P_ATOM, "num", "v")
        if tag == "prev":
            if not self.prev_ok:
                raise OpError("The first row has no row above. Use the row above only after IF(ROW()=1, start, ...).")
            return E(f"{self.o}[{self.k} - 1]", P_ATOM, "num", "v")
        if tag == "self" and self.own_start:  # in the start of an existing column: the value it already has in this row
            return E(f"{self.o}[{self.k}]", P_ATOM, "num", "v")
        if tag == "self":
            raise OpError("A formula that uses the row above of its own column cannot also use the same row of it.")
        if tag == "neg":
            x = self.emit(node[1])
            return E(f"-{x.at(P_UNARY)}", P_UNARY, "num", "v", val=None if x.val is None else -x.val)
        if tag == "pct":
            return E(f"{self.emit(node[1]).at(P_MUL)} / 100", P_MUL, "num", "v")
        if tag == "bin":
            op = node[1]
            if op in ("==", "!=", "<", "<=", ">", ">=") and node[2][0] == "call" and node[2][1] == "ROW" and node[3][0] == "num":
                n_val = float(node[3][1])
                if n_val.is_integer():
                    n = int(n_val)
                    return E(f"{self.k} == {n - 1}" if op == "==" else f"{self.k} + 1 {op} {n}", P_CMP, "bool", "v")
            l, r = self.emit(node[2]), self.emit(node[3])
            if op in ("==", "!=", "<", "<=", ">", ">="):
                return E(f"{l.at(P_CMP + 1)} {op} {r.at(P_CMP + 1)}", P_CMP, "bool", "v")
            if op == "**":
                if isinstance(r.val, int) and not isinstance(r.val, bool):
                    return E(f"{l.at(P_ATOM)} ** {r.at(P_UNARY)}", P_POW, "num", "v")
                return E(f"np.power({l.code}, {r.code})", P_ATOM, "num", "v")
            if op == "/" and not (isinstance(r.val, (int, float)) and r.val != 0):  # Excel: #DIV/0!, blank here
                return E(f"{l.at(P_MUL)} / {r.at(P_MUL + 1)} if {r.at(P_TERNARY + 1)} else np.nan", P_TERNARY, "num", "v")
            prec = P_ADD if op in ("+", "-") else P_MUL
            return E(f"{l.at(prec)} {op} {r.at(prec + 1)}", prec, "num", "v")
        if tag == "call":
            return self.call(node[1], node[2])
        raise OpError("A formula that uses the row above of its own column can use numbers, columns, + - * / ^, comparisons, IF, AND, OR, NOT, ABS, MAX, MIN, SQRT and ROW().")

    def call(self, name: str, nodes: list) -> E:
        if name == "IF" and len(nodes) == 3:
            c, a, b = (self.emit(n) for n in nodes)
            return E(f"{a.at(P_TERNARY + 1)} if {c.at(P_TERNARY + 1)} else {b.at(P_TERNARY)}", P_TERNARY, "num", "v")
        if name in ("AND", "OR") and len(nodes) >= 2:
            joint, prec = (" and ", P_BOOL_AND) if name == "AND" else (" or ", P_BOOL_OR)
            return E(joint.join(self.emit(n).at(prec + 1) for n in nodes), prec, "bool", "v")
        if name == "NOT" and len(nodes) == 1:
            return E(f"not {self.emit(nodes[0]).at(P_CMP)}", P_NOT, "bool", "v")
        if name == "ABS" and len(nodes) == 1:
            return E(f"abs({self.emit(nodes[0]).code})", P_ATOM, "num", "v")
        if name == "SQRT" and len(nodes) == 1:
            return E(f"np.sqrt({self.emit(nodes[0]).code})", P_ATOM, "num", "v")
        if name in ("MAX", "MIN") and len(nodes) >= 2:
            return E(f"{name.lower()}({', '.join(self.emit(n).code for n in nodes)})", P_ATOM, "num", "v")
        if name == "ROW" and not nodes:
            return E(f"{self.k} + 1", P_ADD, "num", "v")
        raise OpError("A formula that uses the row above of its own column can use numbers, columns, + - * / ^, comparisons, IF, AND, OR, NOT, ABS, MAX, MIN, SQRT and ROW().")


def _recurrence(tree, em: Emitter, target: str, body: str) -> str | None:
    """The code of a column that is calculated from its own row above, or None when the formula does not do that."""
    found: dict = {}
    marked = _mark(tree, target, found)
    if not found.get("prev"):
        return None
    exists = bool(em._find(target))
    start = False
    if marked[0] == "call" and marked[1] == "IF" and len(marked[2]) == 3 and marked[2][0][0] == "bin" and marked[2][0][1] == "==":
        sides = (marked[2][0][2], marked[2][0][3])
        if ("call", "ROW", []) in sides:
            other_side = sides[1] if sides[0] == ("call", "ROW", []) else sides[0]
            if other_side[0] == "num":
                try:
                    start = float(other_side[1]) == 1.0
                except ValueError:
                    start = False
    if not start and not exists:
        raise OpError(f"{target} has no value in the first row, so the formula has nothing to start from. Give the start, "
                      f"for example: =IF(ROW()=1, 100, {body.strip()})")
    loop = _Loop(em)
    if start:
        cond, first, rest = marked[2]
        loop.prev_ok, loop.own_start = False, exists
        head = f"{loop.emit(cond).code}"
        a = loop.emit(first)
        loop.prev_ok, loop.own_start = True, False
        b = loop.emit(rest)
        expr = f"{a.at(P_TERNARY + 1)} if {head} else {b.at(P_TERNARY)}"
        first_row = 0
    else:
        expr = loop.emit(marked).code
        first_row = 1
    key = lit(em.df.columns[em._find(target)[0]]) if exists else lit(target)
    dtype_ok = exists and isinstance(em.df.dtypes.iloc[em._find(target)[0]], np.dtype) and em.df.dtypes.iloc[em._find(target)[0]].kind == "f"
    lines = list(loop.inputs.values())
    if exists:
        lines.append(f"{loop.o} = {em.name}[{key}]{'' if dtype_ok else '.astype(float)'}.tolist()")
    else:
        lines.append(f"{loop.o} = [np.nan] * len({em.name})")
    lines.append(f"for {loop.k} in range({first_row}, len({loop.o})):")
    lines.append(f"    {loop.o}[{loop.k}] = {expr}")
    lines.append(loop.o)
    return "\n".join(lines)


ROW_WISE = {  # functions whose result in a row depends on that row only (and on other sheets, for the lookups)
    "IF", "AND", "OR", "NOT", "ROUND", "ABS", "SQRT", "EXP", "LN", "LOG10", "INT", "MOD", "POWER", "UPPER", "LOWER", "PROPER", "TRIM",
    "LEN", "LEFT", "RIGHT", "MID", "CONCAT", "SUBSTITUTE", "CONTAINS", "YEAR", "MONTH", "DAY", "MONTHNAME", "DAYNAME", "WEEKDAY",
    "TODAY", "NOW", "ISBLANK", "IFBLANK", "IFS", "SWITCH", "CHOOSE", "IFERROR", "VLOOKUP", "XLOOKUP", "TEXT", "VALUE", "FIND", "DATE",
    "DAYS", "EDATE", "EOMONTH", "DATEDIF", "ROUNDUP", "ROUNDDOWN", "TRUNC", "CEILING", "FLOOR", "SIGN", "ISNUMBER", "ISTEXT",
    "SEARCH", "REPLACE", "EXACT", "TEXTJOIN", "HOUR", "MINUTE", "SECOND", "NETWORKDAYS", "WORKDAY",
    "CONCATENATE", "DATEVALUE", "ISNA", "ISERROR", "IFNA",
}


def depends_on_other_rows(text: str) -> bool:
    """False only when the formula is provably calculated row by row (each row from its own cells). Anything else answers True:
    price[i-1], PREV, NEXT, DIFF, OFFSET, CUMSUM, RANK, SUM(price) and the other summaries, a formula that cannot be read. Such a
    formula must be calculated again as a whole column after a sort, filter, insert or edit. Parses the text only."""
    body = (text or "").strip().removeprefix("=")

    def across(node) -> bool:
        tag = node[0]
        if tag in ("num", "str", "bool", "col", "name"):
            return False
        if tag == "shift":
            return node[2] != 0 or across(node[1])
        if tag == "ref":
            return subscript(node[2]) not in (None, 0) or node[2].strip().isdigit()
        if tag == "call":
            if node[1] == "INDEX":  # cross-sheet INDEX(other[col], ...) is row-wise; same-sheet INDEX(col, ...) depends on row order
                return not node[2] or node[2][0][0] != "ref" or any(across(a) for a in node[2])
            if node[1] == "MATCH":  # cross-sheet MATCH(key, other[col], ...) is row-wise; same-sheet MATCH searches this sheet's rows
                return len(node[2]) < 2 or node[2][1][0] != "ref" or any(across(a) for a in node[2])
            return node[1] not in ROW_WISE or any(across(a) for a in node[2])
        return any(across(part) for part in node[1:] if isinstance(part, tuple))

    try:
        return across(Parser(tokenize(body)).parse())
    except OpError:
        return True


_CELL_REF = re.compile(r"(?<![\w.])\$?([A-Za-z]{1,3})\$?(\d{1,7})(?![\w(])")


def _spreadsheet_cells(body: str, em: Emitter) -> None:
    """=B3-B2 (cells as in Excel): say how to write the same with column names, columns by position and rows relative to the largest."""
    masked = _masked(body)
    cells = [m for m in _CELL_REF.finditer(masked) if (m.group(1) + m.group(2)) not in em.values and not masked.startswith("$", m.start() - 1)]
    if not cells or ":" in masked or any(em._find(m.group(1) + m.group(2)) for m in cells):
        return
    last = max(int(m.group(2)) for m in cells)
    out, at = [], 0
    for m in cells:
        letters, row = m.group(1).upper(), int(m.group(2))
        index = 0
        for ch in letters:
            index = index * 26 + ord(ch) - 64
        index -= 1
        if index >= em.df.shape[1]:
            raise OpError(A1_HINT)
        label = str(em.df.columns[index])
        word = label if re.fullmatch(r"[^\W\d]\w*", label) and not _CELL.fullmatch(label) and label.upper() not in FUNCTIONS_BY_NAME else f"[{label}]"
        up = last - row
        word += "" if up == 0 else f"[i-{up}]"
        out.append((m.start(), m.end(), word))
    text = body
    for a, b, word in reversed(out):
        text = text[:a] + word + text[b:]
    raise OpError(f"Formulas use column names. Write: ={text.strip()}")


# --------------------------------------------------------------------------------------------------
# code back to a formula


class _NoFormula(Exception):
    pass


_COMPARE_OPS = {ast.Eq: "=", ast.NotEq: "<>", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
_METHODS = {"abs": "ABS", "cumsum": "CUMSUM", "sum": "SUM", "mean": "AVERAGE", "min": "MIN", "max": "MAX", "median": "MEDIAN", "isna": "ISBLANK", "count": "COUNT"}
_STR_METHODS = {"upper": "UPPER", "lower": "LOWER", "title": "PROPER", "strip": "TRIM", "len": "LEN"}
_DT_PARTS = {"year": "YEAR", "month": "MONTH", "day": "DAY", "hour": "HOUR", "minute": "MINUTE", "second": "SECOND"}
_DT_NAMES = {"month_name": "MONTHNAME", "day_name": "DAYNAME"}
_STAT_METHODS = {"std": "STDEV", "var": "VAR", "quantile": "PERCENTILE"}
_NP_FUNCS = {"sqrt": "SQRT", "abs": "ABS", "exp": "EXP", "log": "LN", "log10": "LOG10", "sign": "SIGN", "floor": "INT", "sin": "SIN", "cos": "COS", "tan": "TAN"}


class _Writer:
    """Writes the formula for a Python expression over the columns of one sheet; raises _NoFormula for anything it cannot say."""

    def __init__(self, df: pd.DataFrame, name: str, join_with_amp: bool, values: dict | None = None):
        self.df, self.name, self.amp = df, name, join_with_amp
        self.values = values or {}
        self.labels = {str(c) for c in df.columns.tolist()}

    def column(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == self.name:
            key = node.slice
            if isinstance(key, ast.Constant) and not isinstance(key.value, bool) and str(key.value) in self.labels:
                label = str(key.value)
                if re.fullmatch(r"[^\W\d]\w*", label) and not _CELL.fullmatch(label) and label.upper() not in FUNCTIONS_BY_NAME and label.upper() not in ("TRUE", "FALSE"):
                    return label
                return "[" + label.replace("]", "]]") + "]"
            raise _NoFormula
        return None

    @staticmethod
    def level(node: ast.AST) -> int:
        """How tightly the formula operator of this node binds (a call, a column or a number binds tightest)."""
        if isinstance(node, (ast.Compare, ast.BoolOp, ast.IfExp)):
            return 1
        if isinstance(node, ast.BinOp):
            return {ast.Add: 2, ast.Sub: 2, ast.Mult: 3, ast.Div: 3, ast.Pow: 4}.get(type(node.op), 9)
        if isinstance(node, ast.UnaryOp):
            return 5
        return 9

    def wrap(self, node: ast.AST, need: int = 9) -> str:
        text = self.write(node)
        return f"({text})" if self.level(node) < need else text

    def write(self, node: ast.AST) -> str:
        col = self.column(node)
        if col is not None:
            return col
        if isinstance(node, ast.Name) and node.id in self.values:
            return "$" + node.id
        if isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, bool):
                return "TRUE" if v else "FALSE"
            if isinstance(v, (int, float)):
                if v != v or v in (float("inf"), float("-inf")):
                    raise _NoFormula
                return repr(v)
            if isinstance(v, str):
                return '"' + v.replace('"', '""') + '"'
            raise _NoFormula
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.USub):
                return "-" + self.wrap(node.operand, 5)
            if isinstance(node.op, (ast.Not, ast.Invert)):
                return f"NOT({self.write(node.operand)})"
            raise _NoFormula
        if isinstance(node, ast.BinOp):
            op = type(node.op)
            l, r = node.left, node.right
            if op in (ast.Add, ast.Sub, ast.Mult, ast.Div):
                sym = {ast.Add: "&" if self.amp else "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}[op]
                level = self.level(node)
                return f"{self.wrap(l, level)} {sym} {self.wrap(r, level + 1)}"
            if op is ast.Pow:
                return f"{self.wrap(l, 5)} ^ {self.wrap(r, 5)}"
            if op is ast.Mod:
                return f"MOD({self.write(l)}, {self.write(r)})"
            if op in (ast.BitAnd, ast.BitOr):
                return f"{'AND' if op is ast.BitAnd else 'OR'}({self.write(l)}, {self.write(r)})"
            raise _NoFormula
        if isinstance(node, ast.Compare):
            if len(node.ops) != 1 or type(node.ops[0]) not in _COMPARE_OPS:
                raise _NoFormula
            return f"{self.wrap(node.left, 2)} {_COMPARE_OPS[type(node.ops[0])]} {self.wrap(node.comparators[0], 2)}"
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice) and isinstance(node.value, ast.Attribute) and node.value.attr == "str":
            sl, text = node.slice, self.write(node.value.value)
            lo = self.integer(sl.lower) if sl.lower is not None else None
            hi = self.integer(sl.upper) if sl.upper is not None else None
            if sl.step is None and lo is None and hi is not None and hi > 0:
                return f"LEFT({text}, {hi})"
            if sl.step is None and hi is None and lo is not None and lo < 0:
                return f"RIGHT({text}, {-lo})"
            if sl.step is None and lo is not None and hi is not None and lo >= 0 and hi > lo:
                return f"MID({text}, {lo + 1}, {hi - lo})"
            raise _NoFormula
        if isinstance(node, ast.Attribute) and node.attr == "pi" and isinstance(node.value, ast.Name) and node.value.id == "np":
            return "PI()"
        if isinstance(node, ast.Attribute) and node.attr in _DT_PARTS and isinstance(node.value, ast.Attribute) and node.value.attr == "dt":
            return f"{_DT_PARTS[node.attr]}({self.write(node.value.value)})"
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "astype" and len(node.args) == 1 and not node.keywords
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == "int64" and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr in _DT_PARTS and isinstance(node.func.value.value, ast.Attribute) and node.func.value.value.attr == "dt"):
            return f"{_DT_PARTS[node.func.value.attr]}({self.write(node.func.value.value.value)})"  # a date part made 64 bits wide
        if isinstance(node, ast.Call):
            return self.call(node)
        raise _NoFormula

    def call(self, node: ast.Call) -> str:
        f, args = node.func, node.args
        if isinstance(f, ast.Attribute) and f.attr == "clip" and not args and 1 <= len(node.keywords) <= 2 and all(k.arg in ("lower", "upper") for k in node.keywords):
            text = self.write(f.value)  # x.clip(lower=a).clip(upper=b) is MIN(MAX(x, a), b)
            for k in node.keywords:
                text = f"{'MAX' if k.arg == 'lower' else 'MIN'}({text}, {self.write(k.value)})"
            return text
        if node.keywords:
            raise _NoFormula
        if isinstance(f, ast.Attribute):
            if isinstance(f.value, ast.Name) and f.value.id == "np":
                if f.attr == "where" and len(args) == 3:
                    return f"IF({', '.join(self.write(a) for a in args)})"
                if f.attr in _NP_FUNCS and len(args) == 1:
                    return f"{_NP_FUNCS[f.attr]}({self.write(args[0])})"
                raise _NoFormula
            if f.attr == "shift":
                n = 1
                if args:
                    n = self.integer(args[0])
                if len(args) > 1 or n == 0:
                    raise _NoFormula
                recv = self.write(f.value)
                return f"PREV({recv}{'' if n == 1 else f', {n}'})" if n > 0 else f"NEXT({recv}{'' if n == -1 else f', {-n}'})"
            if f.attr == "round" and not (f.value is None):
                digits = self.integer(args[0]) if args else 0
                inner = f.value
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == "mul" and len(inner.args) == 1:
                    return f"ROUND({self.write(inner.func.value)}, {digits})"
                raise _NoFormula
            if f.attr in _DT_NAMES and not args and isinstance(f.value, ast.Attribute) and f.value.attr == "dt":
                return f"{_DT_NAMES[f.attr]}({self.write(f.value.value)})"
            if f.attr == "replace" and len(args) == 2 and isinstance(f.value, ast.Attribute) and f.value.attr == "str":
                return f"SUBSTITUTE({self.write(f.value.value)}, {self.write(args[0])}, {self.write(args[1])})"
            if f.attr == "quantile" and len(args) == 1:
                return f"PERCENTILE({self.write(f.value)}, {self.write(args[0])})"
            if f.attr in ("std", "var") and not args:
                return f"{_STAT_METHODS[f.attr]}({self.write(f.value)})"
            if f.attr == "fillna" and len(args) == 1:
                return f"IFBLANK({self.write(f.value)}, {self.write(args[0])})"
            if isinstance(f.value, ast.Attribute) and f.value.attr == "str" and f.attr in _STR_METHODS and not args:
                return f"{_STR_METHODS[f.attr]}({self.write(f.value.value)})"
            if f.attr in _METHODS and not args:
                return f"{_METHODS[f.attr]}({self.write(f.value)})"
        if isinstance(f, ast.Name) and f.id == "abs" and len(args) == 1:
            return f"ABS({self.write(args[0])})"
        raise _NoFormula

    @staticmethod
    def integer(node: ast.AST) -> int:
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            node = ast.Constant(-node.operand.value) if isinstance(node.operand.value, int) else node
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            return node.value
        raise _NoFormula


def _canonical(tree: ast.AST) -> str:
    """The syntax tree as text; `.shift(1)` and `.shift()` are the same call, nothing else is treated as equal."""
    tree = ast.parse(ast.unparse(tree), mode="eval").body

    class Same(ast.NodeTransformer):
        def visit_Call(self, node):
            self.generic_visit(node)
            f = node.func
            if (isinstance(f, ast.Attribute) and f.attr == "astype" and len(node.args) == 1 and not node.keywords and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "int64" and isinstance(f.value, ast.Attribute) and f.value.attr in _DT_PARTS):
                return f.value  # a date part made 64 bits wide is the same formula as the part
            if isinstance(f, ast.Attribute) and f.attr == "shift" and len(node.args) == 1 and not node.keywords:
                a = node.args[0]
                if isinstance(a, ast.Constant) and a.value == 1 and type(a.value) is int:
                    node.args = []
            return node

    return ast.dump(Same().visit(tree))


def from_code(code: str, df: pd.DataFrame, name: str, values: dict | None = None, was: str | None = None) -> str | None:
    """The formula (with its =) for a single statement `sheet["col"] = <expression>`, when there is an exact one, else None.

    The formula is written from the syntax tree of the code, translated again, and accepted only when the code that
    comes out has the same syntax tree as the code that went in. So it is never a different calculation, at most None.

    A statement `avg = df["price"].mean()` (a plain name on the left) gives the formula of a single value, `=AVERAGE(price)`.
    Names in `values` are written as `$name`.

    `was` is the formula the code came from, when it is known (the formula step that is being edited). Then the code is also
    compared with what `was` translates to: the same code gives `was` itself, and code in which only numbers or texts were
    changed (`*3` to `*4`, `.round(2)` to `.round(1)`) gives `was` with its numbers or texts changed in the same way. As always,
    the result is accepted only when translating it gives exactly the code that was given."""
    try:
        module = ast.parse(code.strip())
    except SyntaxError:
        return None
    if len(module.body) != 1 or not isinstance(module.body[0], ast.Assign) or len(module.body[0].targets) != 1:
        return None
    stmt = module.body[0]
    t = stmt.targets[0]
    column = isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == name and isinstance(t.slice, ast.Constant)
    single = isinstance(t, ast.Name) and t.id != name and t.id not in (values or {}).keys() - {t.id}
    if not (column or single):
        return None
    wanted = _canonical(stmt.value)
    if was is not None:
        found = _from_was(was, stmt.value, wanted, df, name, values)
        if found is not None:
            return found
    for amp in (False, True):
        try:
            text = "=" + _Writer(df, name, amp, values).write(stmt.value)
            made = translate(text, df, name, values=values)
            if "\n" not in made and _canonical(ast.parse(made, mode="eval").body) == wanted:
                return text
        except (_NoFormula, OpError, SyntaxError, RecursionError, KeyError, ValueError, TypeError, AttributeError, IndexError):
            continue
    return None


def _from_was(was: str, tree: ast.AST, wanted: str, df: pd.DataFrame, name: str, values: dict | None) -> str | None:
    """`was` itself when it translates to the code, else `was` with its numbers and texts changed to the ones now in the code."""
    from collections import Counter
    import itertools

    text = "=" + (was or "").strip().removeprefix("=")

    def same(candidate: str) -> bool:
        try:
            made = translate(candidate, df, name, values=values)
            return "\n" not in made and _canonical(ast.parse(made, mode="eval").body) == wanted
        except (OpError, SyntaxError, RecursionError, KeyError, ValueError, TypeError, AttributeError, IndexError):
            return False

    if same(text):
        return text
    try:
        old = ast.parse(translate(text, df, name, values=values), mode="eval").body
        toks = [t for t in tokenize(text[1:]) if t.kind in ("num", "str")]
    except (OpError, SyntaxError, RecursionError):
        return None
    consts = lambda node: Counter((type(n.value), n.value) for n in ast.walk(node) if isinstance(n, ast.Constant) and not isinstance(n.value, bool))  # noqa: E731
    new = list((consts(tree) - consts(old)).keys())
    if not new or not toks or len(new) > 4 or len(toks) > 12:
        return None
    options: list = []
    for kind, v in new:
        options.append(v)
        if kind in (int, float):
            options += [-v, 1 / v if v else v]
            if v > 0 and abs(round(np.log10(v)) - np.log10(v)) < 1e-9:
                options.append(round(np.log10(v)))
    options = [o for o in dict.fromkeys(options) if isinstance(o, (int, float, str)) and not (isinstance(o, float) and o != o)]

    def written(tok: Tok, v) -> str | None:
        if tok.kind == "str":
            return '"' + v.replace('"', '""') + '"' if isinstance(v, str) else None
        if isinstance(v, str) or v < 0:
            return None
        return repr(int(v)) if isinstance(v, float) and v.is_integer() and "." not in tok.text and "e" not in tok.text.lower() else repr(v)

    body = text[1:]
    for count in (1, 2):
        for chosen in itertools.combinations(range(len(toks)), count):
            for values_ in itertools.product(options, repeat=count):
                parts, ok = [], True
                for t, v in zip((toks[i] for i in chosen), values_):
                    w = written(t, v)
                    if w is None:
                        ok = False
                        break
                    parts.append((t.pos, t.pos + len(t.text), w))
                if not ok:
                    continue
                cand = body
                for a, b, w in sorted(parts, reverse=True):
                    cand = cand[:a] + w + cand[b:]
                if same("=" + cand):
                    return "=" + cand
        if len(toks) > 6:
            break
    return None
