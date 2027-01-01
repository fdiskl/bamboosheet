"""Reverse-translate (decompile) Python/pandas/numpy column expressions back into Excel-style formulas.

    decompile('sales["price"] * sales["qty"]', "sales")  ->  "=price * qty"

Pure AST walk: never executes code. Returns None for anything unsupported.
"""

from __future__ import annotations

import ast
import math
import re

_BARE = re.compile(r"[^\W\d]\w*")
_CELL = re.compile(r"\$?[A-Za-z]{1,3}\$?\d{1,7}")
_PAIRED_BRACKETS = re.compile(r"(?:[^\[\]]|\[[^\[\]]*\])*")

# Formula precedence levels (higher binds tighter).
# Matches formula.py: comparison < + - < * / < ^ < unary - < atom
_P_CMP = 1
_P_ADD = 2
_P_MUL = 3
_P_POW = 4
_P_UNARY = 5
_P_ATOM = 6

_BIN_OPS: dict[type[ast.operator], tuple[str, int, bool]] = {
    ast.Add: ("+", _P_ADD, False),
    ast.Sub: ("-", _P_ADD, True),
    ast.Mult: ("*", _P_MUL, False),
    ast.Div: ("/", _P_MUL, True),
    ast.Pow: ("^", _P_POW, True),
}

_CMP_OPS: dict[type[ast.cmpop], str] = {
    ast.Eq: "=",
    ast.NotEq: "<>",
    ast.Lt: "<",
    ast.LtE: "<=",
    ast.Gt: ">",
    ast.GtE: ">=",
}

_BOOL_CALLS: dict[type[ast.operator], str] = {
    ast.BitAnd: "AND",
    ast.BitOr: "OR",
}

_AGG_METHODS: dict[str, str] = {
    "sum": "SUM",
    "mean": "AVERAGE",
    "min": "MIN",
    "max": "MAX",
}

_STR_UNARY_METHODS: dict[str, str] = {
    "upper": "UPPER",
    "lower": "LOWER",
}


class _Unsupported(Exception):
    """Raised internally when an AST node has no supported formula equivalent."""


class _F:
    """A formula fragment paired with its precedence."""

    __slots__ = ("text", "prec")

    def __init__(self, text: str, prec: int = _P_ATOM):
        self.text = text
        self.prec = prec

    def at(self, prec: int) -> str:
        return f"({self.text})" if self.prec < prec else self.text


def _bare_ok(name: str) -> bool:
    return bool(_BARE.fullmatch(name)) and name.upper() not in ("TRUE", "FALSE") and not _CELL.fullmatch(name)


def _bracket(label: str) -> str:
    return "[" + (label if _PAIRED_BRACKETS.fullmatch(label) else label.replace("]", "]]")) + "]"


def _format_col(label: str, owner: str | None = None) -> str:
    if owner is not None:
        if not _bare_ok(owner):
            raise _Unsupported
        return f"{owner}{_bracket(label)}"
    if _bare_ok(label):
        return label
    return _bracket(label)


def _format_str(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _format_num(value: int | float) -> _F:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        if math.isnan(value):
            return _F("BLANK()", _P_ATOM)
        raise _Unsupported
    text = repr(value)
    prec = _P_UNARY if text.startswith("-") else _P_ATOM
    return _F(text, prec)


def _is_np_attr(node: ast.AST, attr: str) -> bool:
    return isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "np" and node.attr == attr


def _is_pd_attr(node: ast.AST, attr: str) -> bool:
    return isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "pd" and node.attr == attr


def _is_str_accessor(node: ast.AST) -> ast.AST | None:
    if isinstance(node, ast.Attribute) and node.attr == "str":
        return node.value
    return None


def _kw_bool(keywords: list[ast.keyword], name: str) -> bool | None:
    for kw in keywords:
        if kw.arg == name:
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, bool):
                return kw.value.value
            raise _Unsupported
    return None


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _const_int(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, int)
        and not isinstance(node.operand.value, bool)
    ):
        return -node.operand.value
    return None


def _is_round_mul_factor(node: ast.AST) -> bool:
    """Matches `(1 + 4e-16)` emitted by formula.py for ROUND()."""
    return (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Add)
        and isinstance(node.left, ast.Constant)
        and node.left.value == 1
        and isinstance(node.right, ast.Constant)
        and isinstance(node.right.value, float)
        and math.isclose(node.right.value, 4e-16, rel_tol=0.0, abs_tol=1e-18)
    )


def _flatten_bool(node: ast.AST, op_type: type[ast.operator]) -> list[ast.AST]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, op_type):
        return [*_flatten_bool(node.left, op_type), *_flatten_bool(node.right, op_type)]
    return [node]


class _Decompiler:
    def __init__(self, sheet: str, frames: set[str] | None = None):
        self.sheet = sheet
        self.frames = frames

    def conv(self, node: ast.AST) -> _F:
        if isinstance(node, ast.Constant):
            return self._constant(node)
        if isinstance(node, ast.Subscript):
            return self._subscript(node)
        if isinstance(node, ast.UnaryOp):
            return self._unary(node)
        if isinstance(node, ast.BinOp):
            return self._binop(node)
        if isinstance(node, ast.Compare):
            return self._compare(node)
        if isinstance(node, ast.Call):
            return self._call(node)
        if _is_np_attr(node, "nan") or _is_pd_attr(node, "NA"):
            return _F("BLANK()", _P_ATOM)
        raise _Unsupported

    def _constant(self, node: ast.Constant) -> _F:
        v = node.value
        if v is None:
            return _F("BLANK()", _P_ATOM)
        if isinstance(v, bool):
            return _F("TRUE" if v else "FALSE", _P_ATOM)
        if isinstance(v, (int, float)):
            return _format_num(v)
        if isinstance(v, str):
            return _F(_format_str(v), _P_ATOM)
        raise _Unsupported

    def _subscript(self, node: ast.Subscript) -> _F:
        # String slice: col.str[:n], col.str[-n:], col.str[start:end]
        target = _is_str_accessor(node.value)
        if target is not None and isinstance(node.slice, ast.Slice) and node.slice.step is None:
            base = self.conv(target)
            lo = _const_int(node.slice.lower) if node.slice.lower is not None else None
            hi = _const_int(node.slice.upper) if node.slice.upper is not None else None
            if node.slice.lower is None and hi is not None and hi > 0:
                return _F(f"LEFT({base.text}, {hi})", _P_ATOM)
            if node.slice.upper is None and lo is not None and lo < 0:
                return _F(f"RIGHT({base.text}, {-lo})", _P_ATOM)
            if lo is not None and hi is not None and lo >= 0 and hi > lo:
                return _F(f"MID({base.text}, {lo + 1}, {hi - lo})", _P_ATOM)
            raise _Unsupported

        # Column reference: sheet["col"] or other["col"]
        if isinstance(node.value, ast.Name):
            col = _const_str(node.slice)
            if col is None:
                raise _Unsupported
            name = node.value.id
            if name == self.sheet:
                return _F(_format_col(col), _P_ATOM)
            if self.frames is not None and name not in self.frames:
                raise _Unsupported
            if name in ("np", "pd", "plt"):
                raise _Unsupported
            return _F(_format_col(col, owner=name), _P_ATOM)

        raise _Unsupported

    def _unary(self, node: ast.UnaryOp) -> _F:
        if isinstance(node.op, ast.USub):
            if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool):
                return _format_num(-node.operand.value)
            operand = self.conv(node.operand)
            return _F(f"-{operand.at(_P_UNARY)}", _P_UNARY)
        if isinstance(node.op, ast.UAdd):
            return self.conv(node.operand)
        if isinstance(node.op, ast.Invert):
            operand = self.conv(node.operand)
            return _F(f"NOT({operand.text})", _P_ATOM)
        raise _Unsupported

    def _binop(self, node: ast.BinOp) -> _F:
        op_type = type(node.op)
        if op_type in _BOOL_CALLS:
            fn = _BOOL_CALLS[op_type]
            parts = [self.conv(p).text for p in _flatten_bool(node, op_type)]
            return _F(f"{fn}({', '.join(parts)})", _P_ATOM)
        spec = _BIN_OPS.get(op_type)
        if spec is None:
            raise _Unsupported
        sym, prec, non_assoc_right = spec
        left = self.conv(node.left)
        right = self.conv(node.right)
        left_s = left.at(prec)
        right_prec = prec + 1 if non_assoc_right else prec
        right_s = right.at(right_prec)
        return _F(f"{left_s} {sym} {right_s}", prec)

    def _compare(self, node: ast.Compare) -> _F:
        if len(node.ops) != 1 or len(node.comparators) != 1:
            raise _Unsupported
        sym = _CMP_OPS.get(type(node.ops[0]))
        if sym is None:
            raise _Unsupported
        left = self.conv(node.left)
        right = self.conv(node.comparators[0])
        return _F(f"{left.at(_P_CMP + 1)} {sym} {right.at(_P_CMP + 1)}", _P_CMP)

    def _call(self, node: ast.Call) -> _F:
        func = node.func

        # np.where(cond, a, b) -> IF / IFS
        if _is_np_attr(func, "where") and not node.keywords and len(node.args) == 3:
            return self._np_where(node)

        # np.abs(x) -> ABS(x)
        if _is_np_attr(func, "abs") and not node.keywords and len(node.args) == 1:
            arg = self.conv(node.args[0])
            return _F(f"ABS({arg.text})", _P_ATOM)

        # np.sqrt(x) and np.sqrt(x.where(x >= 0)) -> SQRT(x)
        if _is_np_attr(func, "sqrt") and not node.keywords and len(node.args) == 1:
            inner = node.args[0]
            if (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Attribute)
                and inner.func.attr == "where"
                and not inner.keywords
                and len(inner.args) == 1
                and isinstance(inner.args[0], ast.Compare)
                and len(inner.args[0].ops) == 1
                and isinstance(inner.args[0].ops[0], ast.GtE)
                and isinstance(inner.args[0].comparators[0], ast.Constant)
                and inner.args[0].comparators[0].value == 0
                and ast.dump(inner.func.value) == ast.dump(inner.args[0].left)
            ):
                inner = inner.func.value
            return _F(f"SQRT({self.conv(inner).text})", _P_ATOM)

        # Method calls: x.method(...)
        if isinstance(func, ast.Attribute):
            # formula.py emits `x.str.len().fillna(0).astype(int)` for LEN(x)
            if self._is_len_wrapper(node):
                str_call = node.func.value.func.value  # type: ignore[union-attr]
                base = self.conv(str_call.func.value.value)  # type: ignore[union-attr]
                return _F(f"LEN({base.text})", _P_ATOM)

            # .str.* methods
            if isinstance(func.value, ast.Attribute) and func.value.attr == "str":
                return self._str_method(func.value.value, func.attr, node.args, node.keywords)

            receiver = func.value
            method = func.attr

            if method == "abs" and not node.args and not node.keywords:
                return _F(f"ABS({self.conv(receiver).text})", _P_ATOM)

            if method == "round" and not node.keywords and len(node.args) <= 1:
                # formula.py emits `x.mul(1 + 4e-16).round(n)` for ROUND(x, n)
                if (
                    isinstance(receiver, ast.Call)
                    and isinstance(receiver.func, ast.Attribute)
                    and receiver.func.attr == "mul"
                    and not receiver.keywords
                    and len(receiver.args) == 1
                    and _is_round_mul_factor(receiver.args[0])
                ):
                    receiver = receiver.func.value
                base = self.conv(receiver)
                digits = self.conv(node.args[0]).text if node.args else "0"
                return _F(f"ROUND({base.text}, {digits})", _P_ATOM)

            if method == "fillna" and not node.keywords and len(node.args) == 1:
                base = self.conv(receiver)
                fill = self.conv(node.args[0])
                return _F(f"IFBLANK({base.text}, {fill.text})", _P_ATOM)

            if method == "isna" and not node.args and not node.keywords:
                return _F(f"ISBLANK({self.conv(receiver).text})", _P_ATOM)

            if method == "notna" and not node.args and not node.keywords:
                return _F(f"NOT(ISBLANK({self.conv(receiver).text}))", _P_ATOM)

            if method in _AGG_METHODS and not node.args and not node.keywords:
                return _F(f"{_AGG_METHODS[method]}({self.conv(receiver).text})", _P_ATOM)

        raise _Unsupported

    def _is_len_wrapper(self, node: ast.Call) -> bool:
        """Matches `x.str.len().fillna(0).astype(int)` emitted by formula.py for LEN(x)."""
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and func.attr == "astype"
            and not node.keywords
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "int"
        ):
            return False
        fill = func.value
        if not (
            isinstance(fill, ast.Call)
            and isinstance(fill.func, ast.Attribute)
            and fill.func.attr == "fillna"
            and not fill.keywords
            and len(fill.args) == 1
            and isinstance(fill.args[0], ast.Constant)
            and fill.args[0].value == 0
            and not isinstance(fill.args[0].value, bool)
        ):
            return False
        length = fill.func.value
        return (
            isinstance(length, ast.Call)
            and isinstance(length.func, ast.Attribute)
            and length.func.attr == "len"
            and not length.args
            and not length.keywords
            and isinstance(length.func.value, ast.Attribute)
            and length.func.value.attr == "str"
        )

    def _str_method(self, target: ast.AST, method: str, args: list[ast.AST], keywords: list[ast.keyword]) -> _F:
        if method == "contains" and len(args) == 1:
            case = _kw_bool(keywords, "case")
            regex = _kw_bool(keywords, "regex")
            na = _kw_bool(keywords, "na")
            # Only keywords we recognize; formula.py emits case=False, regex=False, na=False
            if any(kw.arg not in ("case", "regex", "na") for kw in keywords):
                raise _Unsupported
            if case is True or regex is True or na is True:
                raise _Unsupported
            base = self.conv(target)
            pat = self.conv(args[0])
            return _F(f"CONTAINS({base.text}, {pat.text})", _P_ATOM)

        if method == "startswith" and len(args) == 1:
            if any(kw.arg not in ("na",) for kw in keywords):
                raise _Unsupported
            pat = _const_str(args[0])
            if not pat:
                raise _Unsupported
            base = self.conv(target)
            return _F(f"LEFT({base.text}, {len(pat)}) = {_format_str(pat)}", _P_CMP)

        if method == "endswith" and len(args) == 1:
            if any(kw.arg not in ("na",) for kw in keywords):
                raise _Unsupported
            pat = _const_str(args[0])
            if not pat:
                raise _Unsupported
            base = self.conv(target)
            return _F(f"RIGHT({base.text}, {len(pat)}) = {_format_str(pat)}", _P_CMP)

        if method in _STR_UNARY_METHODS and not args and not keywords:
            return _F(f"{_STR_UNARY_METHODS[method]}({self.conv(target).text})", _P_ATOM)

        if method == "strip" and not keywords and (not args or (len(args) == 1 and _const_str(args[0]) == " ")):
            # Collapse formula.py's `x.str.replace(r" +", " ", regex=True).str.strip(" ")` into TRIM(x)
            if (
                isinstance(target, ast.Call)
                and isinstance(target.func, ast.Attribute)
                and target.func.attr == "replace"
                and isinstance(target.func.value, ast.Attribute)
                and target.func.value.attr == "str"
                and len(target.args) == 2
                and _const_str(target.args[0]) == r" +"
                and _const_str(target.args[1]) == " "
                and _kw_bool(target.keywords, "regex") is True
                and len(target.keywords) == 1
            ):
                target = target.func.value.value
            return _F(f"TRIM({self.conv(target).text})", _P_ATOM)

        if method == "len" and not args and not keywords:
            return _F(f"LEN({self.conv(target).text})", _P_ATOM)

        if method == "replace" and len(args) == 2:
            if any(kw.arg not in ("regex",) for kw in keywords):
                raise _Unsupported
            if _kw_bool(keywords, "regex") is True:
                raise _Unsupported
            base = self.conv(target)
            old = self.conv(args[0])
            new = self.conv(args[1])
            return _F(f"SUBSTITUTE({base.text}, {old.text}, {new.text})", _P_ATOM)

        raise _Unsupported

    def _np_where(self, node: ast.Call) -> _F:
        branches: list[tuple[str, str]] = []
        cur: ast.AST = node
        while (
            isinstance(cur, ast.Call)
            and _is_np_attr(cur.func, "where")
            and not cur.keywords
            and len(cur.args) == 3
        ):
            cond = self.conv(cur.args[0])
            val = self.conv(cur.args[1])
            branches.append((cond.text, val.text))
            cur = cur.args[2]
        fallback = self.conv(cur)
        if len(branches) == 1:
            cond_s, val_s = branches[0]
            return _F(f"IF({cond_s}, {val_s}, {fallback.text})", _P_ATOM)
        parts = [item for cond_s, val_s in branches for item in (cond_s, val_s)]
        parts.extend(["TRUE", fallback.text])
        return _F(f"IFS({', '.join(parts)})", _P_ATOM)


def decompile(expr: str, sheet: str, frames: set[str] | None = None) -> str | None:
    """Decompile a Python expression string into a BambooSheet '=...' formula string.

    Returns None if the expression cannot be parsed or contains unsupported constructs.
    """
    if not isinstance(expr, str) or not expr.strip():
        return None
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError:
        return None
    try:
        result = _Decompiler(sheet, frames).conv(tree.body)
    except (_Unsupported, RecursionError):
        return None
    return "=" + result.text
