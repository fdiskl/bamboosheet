"""Live formulas: columns made with a formula follow their inputs when a cell is edited.

The document only stores code, so a formula is remembered as a comment line in the step that made it:

    # fx sales "total" =price * quantity
    sales["total"] = sales["price"] * sales["quantity"]

A remembered formula is *live* when recomputing it on the current frame gives exactly the current column (NaN equals
NaN) and it does not read its own column. That is checked, never assumed, so sorting, filtering, renaming a source column
or typing over a result simply makes it stop being live. Before an in-place op the live formulas of the sheet are
collected; afterwards the ones that read a changed column are recomputed (in dependency order, transitively) and their
assignment lines become part of the same step.
"""

from __future__ import annotations

import ast
import datetime
import json
import re
from collections import Counter

import numpy as np
import pandas as pd

from . import same
from .codegen import lit

# Ops that reorder or remove rows. A formula that depends on the order or on the whole column (CUMSUM, PREV, a/SUM(a), RANK...)
# is recomputed after them, in the same step, like Excel does. Filter is left out on purpose: Excel's filter only hides
# rows, so the values of the other rows must not change, and here a filtered column keeps what it had (a formula that
# reads the whole column stops being live, the others stay live).
REORDER = {"sort", "delete_rows", "drop_duplicates", "drop_missing", "sample_rows"}
RENAMES = {"rename_column", "rename_sheet", "rename_value", "tidy_names"}
INPLACE = {"set_value", "set_cells", "fill_down", "fill", "set_column", "fill_missing", "replace", "text", "insert_rows", "by_example", "merge_values", "transform"}
_MARK = re.compile(r"^# fx (\w+) (.+)$")
FROZEN = "frozen"


def frozen(sheet: str, label: str) -> str:
    """The comment line that ends a formula: the column keeps the values it has."""
    return f"# fx {sheet} {json.dumps(label, ensure_ascii=False)} {FROZEN}"


def marker(sheet: str, label: str, text: str) -> str:
    text = " ".join(str(text).split())
    if label.startswith("$"):  # a value: its name stands without quotes
        return f"# fx {sheet} {label[1:]} {text if text.startswith('=') else '=' + text}"
    return f"# fx {sheet} {json.dumps(label, ensure_ascii=False)} {text if text.startswith('=') else '=' + text}"


def extend(reg: dict, step) -> None:
    """Add what one step does to the registry: formulas it defines, and sheets it renames or copies."""
    info = getattr(step, "info", None)
    if info and info.op == "rename_column" and info.fcol:
        reg.pop((info.sheet, info.fcol), None)  # the new key comes with the marker lines of the step
    if info and info.op == "tidy_names" and info.sheet and info.moved:
        for old, _ in info.moved:
            reg.pop((info.sheet, old), None)
    if info and info.op == "delete_sheet" and info.sheet:
        for key in [k for k in reg if k[0] == info.sheet]:
            del reg[key]
    if info and info.op in ("rename_value", "delete_value") and isinstance(info.params, dict):
        for key in [k for k in reg if k[1] == "$" + str(info.params.get("name"))]:
            del reg[key]
    if info and info.made and info.made != info.sheet and info.op in ("rename_sheet", "duplicate_sheet"):
        moved = {(info.made, label): text for (sh, label), text in reg.items()
                 if sh == info.sheet and (info.op == "rename_sheet" or not label.startswith("$"))}
        if info.op == "rename_sheet":
            for key in [k for k in reg if k[0] == info.sheet]:
                del reg[key]
        reg.update(moved)
    for line in step.code.split("\n"):
        m = _MARK.match(line)
        if not m:
            continue
        try:
            label, end = json.JSONDecoder().raw_decode(m[2])
        except ValueError:
            named = re.fullmatch(r"([^\W\d]\w*) (=.*)", m[2])  # `# fx sales avg_price =AVERAGE(price)`: a value, not a column
            if named:
                reg[(m[1], "$" + named[1])] = named[2].strip()
            continue
        if isinstance(label, str):
            rest = m[2][end:].strip()
            if rest == FROZEN:  # `# fx sales "total" frozen`: from here on the column keeps its values
                reg.pop((m[1], label), None)
            else:
                reg[(m[1], label)] = rest


_BARE = re.compile(r"[^\W\d]\w*")


def _bare_ok(name: str) -> bool:
    from .formula import _CELL

    return bool(_BARE.fullmatch(name)) and name.upper() not in ("TRUE", "FALSE") and not _CELL.fullmatch(name)


def _same_name(a: str, b: str) -> bool:
    return a == b or a.casefold() == b.casefold()


def rewrite(text: str, owner: str, col: tuple | None = None, sheet: tuple | None = None, cols: list | None = None) -> str:
    """The formula with a column renamed, col = (sheet, old, new), or several at once, cols = [(sheet, old, new)...] (each name is
    looked up in the old names, so a swap works), or a sheet renamed, sheet = (old, new).
    `owner` is the sheet the formula lives in. Works on the formula's tokens, so texts in quotes, similar names and
    function names are never touched; a new name that cannot stand bare gets brackets."""
    from .codegen import OpError
    from .formula import tokenize

    lead = 1 if text.startswith("=") else 0
    try:
        toks = tokenize(text[lead:])
    except OpError:
        return text
    edits, done = [], set()
    cols = [*(cols or []), *([col] if col else [])]

    def renamed(sh, label):
        """The new name of a column of sheet `sh` (the exact old name first, then the same name in other case), or None."""
        for exact in (True, False):
            for c in cols:
                if c[0] == sh and (c[1] == label if exact else _same_name(label, c[1])):
                    return c[2]
        return None

    def column(tok, new):
        raw = tok.text
        bare = tok.kind == "name" and _bare_ok(new)
        paired = re.fullmatch(r"(?:[^\[\]]|\[[^\[\]]*\])*", new)  # "Gages[0]" is read as it is: [Gages[0]]
        edits.append((tok.pos, tok.pos + len(raw), new if bare else "[" + (new if paired else new.replace("]", "]]")) + "]"))

    for i, tok in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if i in done or tok.kind not in ("name", "col"):
            continue
        if tok.kind == "name":
            if (nxt.kind == "op" and nxt.text == "(") or tok.text.upper() in ("TRUE", "FALSE"):
                continue
            if nxt.kind == "col":  # sheet[column]
                done.add(i + 1)
                if sheet and tok.text == sheet[0] and _bare_ok(sheet[1]):
                    edits.append((tok.pos, tok.pos + len(tok.text), sheet[1]))
                new = renamed(tok.text, nxt.text[1:-1].replace("]]", "]"))
                if new is not None:
                    column(nxt, new)
                continue
            label = tok.text
        else:
            label = tok.text[1:-1].replace("]]", "]")
        new = renamed(owner, label)
        if new is not None:
            column(tok, new)
    for a, b, new in sorted(edits, reverse=True):
        text = text[: lead + a] + new + text[lead + b:]
    return text


def rewrite_value(text: str, old: str, new: str) -> str:
    """The formula with a value renamed: `$old` outside quotes and brackets."""
    parts = re.split(r'("(?:[^"]|"")*"|\[(?:[^\[\]]|\[[^\[\]]*\]|\]\])*\])', text)
    return "".join(p if k % 2 else re.sub(rf"(?<![\w.])\${re.escape(old)}(?!\w)", "$" + new, p) for k, p in enumerate(parts))


def rename_lines(reg: dict, col: tuple | None = None, sheet: tuple | None = None, value: tuple | None = None, cols: list | None = None) -> list:
    """Marker lines that carry every formula changed by a rename, under its new sheet and column name:
    [((sheet, label), line, ())] in the shape of a step's `calc`. `cols`: several columns renamed at once."""
    out = []
    every = [*(cols or []), *([col] if col else [])]
    for (sh, label), text in reg.items():
        new_sh = sheet[1] if sheet and sh == sheet[0] else sh
        new_label = next((c[2] for c in every if sh == c[0] and label == c[1]), label)
        new_text = rewrite(text, sh, sheet=sheet, cols=every)
        if value:
            new_text = rewrite_value(new_text, *value)
            new_label = "$" + value[1] if label == "$" + value[0] else new_label
        if (new_sh, new_label, new_text) != (sh, label, text):
            out.append((("#fx", new_sh, new_label), marker(new_sh, new_label, new_text), ()))
    return out


def registry(steps) -> dict[tuple[str, str], str]:
    """(sheet, column label) -> formula text, from the marker lines of the steps (later ones win)."""
    reg: dict = {}
    for step in steps:
        extend(reg, step)
    return reg


def _positions(df: pd.DataFrame) -> dict[str, int]:
    """str(label) -> position, for labels that are unique. Remembered: a sheet may have tens of thousands of columns."""
    sealed = same.seal(("positions",), [df.columns])
    out = same.recall(sealed)
    if out is None:
        names = [str(c) for c in df.columns]
        counts = Counter(names)
        out = {c: i for i, c in enumerate(names) if counts[c] == 1}
        same.note(sealed, out, 100 * len(out))
    return out


def scalar(v) -> bool:
    """Is v a single number, text, date or true/false: what a value can be?"""
    return isinstance(v, (bool, int, float, str, np.bool_, np.integer, np.floating, pd.Timestamp, datetime.date))


def scalars(ns: dict) -> dict:
    """name -> value for the single values of a namespace (not the names that start with _, nor the usual aliases)."""
    return {k: v for k, v in ns.items() if not k.startswith("_") and k not in ("pd", "np", "plt") and scalar(v)}


def same_scalar(a, b) -> bool:
    try:
        return bool(a == b) or (a != a and b != b)
    except Exception:
        return False


def changed_values(before: dict, after: dict) -> set:
    """Keys ("$", name) of the values that are new or different."""
    old = scalars(before)
    return {("$", k) for k, v in scalars(after).items() if k not in old or not same_scalar(old[k], v)}


def _reads(expr: str, frames: dict, values=()) -> set:
    """(sheet, label) of every column the expression reads. Using a sheet as a whole counts as reading all its columns."""
    tree = ast.parse(expr)  # several lines for a column that uses the row above
    reads, keyed = set(), set()

    def whole(name):
        reads.update((name, str(c)) for c in frames[name].columns)

    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in frames:
            name = node.value.id
            keyed.add(id(node.value))
            try:
                key = ast.literal_eval(node.slice)
            except ValueError:
                whole(name)
                continue
            reads.update((name, str(k)) for k in (key if isinstance(key, list) else [key]))
    stored = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id in frames and id(n) not in keyed:
            whole(n.id)
        elif isinstance(n, ast.Name) and n.id in values and n.id not in stored and isinstance(n.ctx, ast.Load):
            reads.add(("$", n.id))
    return reads


def _same(a: pd.Series, b: pd.Series) -> bool:
    try:
        return same.equal(a, b)
    except Exception:
        return False


class _Tables(dict):
    """The sheets a formula is worked out from; `known` holds the values it may use."""
    known: dict = {}


def _with_values(ns: dict) -> dict:
    frames = _Tables(_tables(ns))
    frames.known = {k: v for k, v in scalars(ns).items() if k not in frames}
    return frames


def _tables(ns: dict) -> dict:
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")}


def _translated(ns: dict, sheet: str, text: str, label: str | None = None):
    """(expression, {(sheet, label)} read, all sheets). With the label of the column it is for, a formula that uses the row above
    of that column (a recurrence) comes out as several lines: statements, then the expression."""
    from . import formula

    frames = _tables(ns)
    value = bool(label) and label.startswith("$")
    known = {k: v for k, v in scalars(ns).items() if k not in frames and not (value and k == label[1:])}
    expr = formula.translate(text, frames[sheet], sheet, frames, target=None if value else label, values=known)
    frames = _Tables(frames)
    frames.known = known
    return expr, _reads(expr, frames, known), frames


def _sealed(frames: dict, sheet: str, label: str, expr: str, reads: set, places: dict):
    """The statement "this expression gives exactly this column" about the data as it is now: same.recall() tells whether it
    was already checked, for this very data. None when it cannot be remembered. `places`: sheet -> _positions, filled here."""
    if re.search(r"\b(today|now)\(", expr):
        return None
    known = getattr(frames, "known", {})
    cells = tuple((n, repr(known.get(n))) for sh, n in sorted(reads) if sh == "$")  # a value that is used is part of what was checked
    reads = {k for k in reads if k[0] != "$"}
    series = [frames[sh].index for sh in sorted({sheet, *(sh for sh, _ in reads)})]
    for sh, name in [(sheet, label), *sorted(reads)]:
        if sh not in places:
            places[sh] = _positions(frames[sh])
        if name not in places[sh]:
            return None
        series.append(frames[sh].iloc[:, places[sh][name]])
    return same.seal(("live", expr, cells), series)


def _by_row(frames: dict, sheet: str, label: str, expr: str, reads: set, places: dict) -> bool:
    """True when the column holds numbers worked out from numbers of the same row by exact steps. Such a column needs no
    check after it was just written, nor after rows were moved or removed: every row still holds its own result."""
    if not reads or any(sh != sheet for sh, _ in reads) or (sheet, label) in reads or re.search(r"\*\*|np\.(log|exp|sqrt)", expr) or not _rowwise(expr, sheet):
        return False
    if sheet not in places:
        places[sheet] = _positions(frames[sheet])
    pos = places[sheet]
    return all(c in pos and isinstance(d := frames[sheet].iloc[:, pos[c]].dtype, np.dtype) and d.kind in "iufb" for c in (label, *(c for _, c in reads)))


def carry(sheet: str, alive: dict, after: dict):
    """Rows of the sheet were just moved or removed: row by row formulas that held before still do."""
    places: dict = {}
    for (sh, label), (text, _, was) in alive.items():
        if sh != sheet:
            continue
        try:
            expr, reads, frames = _translated(after, sheet, text, label)
            if expr == was and _by_row(frames, sheet, label, expr, reads, places):
                same.note(_sealed(frames, sheet, label, expr, reads, places), True)
        except Exception:
            continue


def made(after: dict, code: str):
    """A step just wrote a formula column with `code`: a row by row formula need not be worked out again to know that it holds."""
    marks = [m for m in map(_MARK.match, code.split("\n")) if m]
    if len(marks) != 1:
        return
    try:
        sheet, (label, end) = marks[0][1], json.JSONDecoder().raw_decode(marks[0][2])
        expr, reads, frames = _translated(after, sheet, marks[0][2][end:].strip(), label)
        places = {sheet: _positions(frames[sheet])}
        col = lit(frames[sheet].columns[places[sheet][label]])
        wrote = code.split("\n", 1)[1]
        if (wrote == f"{sheet}[{col}] = {expr}" or re.fullmatch(rf"{sheet}\.insert\(\d+, {re.escape(col)}, {re.escape(expr)}\)", wrote)) \
                and _by_row(frames, sheet, label, expr, reads, places):
            same.note(_sealed(frames, sheet, label, expr, reads, places), True)
    except Exception:
        return


def evaluate(ns: dict, sheet: str, text: str, label: str | None = None):
    """(expression, {(sheet, label)} read, resulting Series). Raises when the formula no longer fits the frames."""
    expr, reads, frames = _translated(ns, sheet, text, label)
    if label and label.startswith("$"):
        return expr, reads, _worked(ns, sheet, text, label[1:])[2]
    return expr, reads, _value(frames, sheet, expr)[0]


def _value(frames: dict, sheet: str, expr: str):
    """(resulting Series, whether the expression itself gave one)"""
    df = frames[sheet]
    scope = {"pd": pd, "np": np, **frames, **getattr(frames, "known", {})}
    *pre, last = expr.split("\n")
    if pre:
        exec("\n".join(pre), scope)
    value = eval(last, scope)  # the expression is our own translation of a formula
    if isinstance(value, pd.DataFrame):
        raise ValueError("not a column")
    own = isinstance(value, pd.Series)
    if not isinstance(value, pd.Series):
        value = pd.Series(value, index=df.index) if np.ndim(value) else pd.Series([value] * len(df), index=df.index)
    elif not value.index.equals(df.index):
        raise ValueError("misaligned")
    return value, own


def _assign(after: dict, key: tuple, expr: str, reads: set, value: pd.Series, own: bool, run) -> str:
    """Put a recalculated column in place and return the line of code that does it. The value was just worked out from
    this very expression, so the line is not run a second time."""
    sh, label = key
    frame = after[sh]
    at = frame.columns[_positions(frame)[label]]
    *pre, last = expr.split("\n")
    line = "\n".join([*pre, f"{sh}[{lit(at)}] = {last}"])
    if own and frame.columns.nlevels == 1:
        frame[at] = value
        if key not in reads:
            same.note(_sealed(_with_values(after), sh, label, expr, reads, {}), True)
    else:
        run(after, line)
    return line


def value_sheets(reg: dict) -> dict:
    """name -> sheet whose columns the formula of each remembered value uses."""
    return {label[1:]: sh for (sh, label) in reg if label.startswith("$")}


def _worked(ns: dict, sheet: str, text: str, name: str):
    """(expression, {keys read}, the value) of a value's formula on the namespace."""
    expr, reads, frames = _translated(ns, sheet, text, "$" + name)
    value = eval(expr, {"pd": pd, "np": np, **frames, **frames.known})
    if not scalar(value):
        if isinstance(value, np.ndarray) and value.ndim == 0:
            value = value.item()
        else:
            raise ValueError("not a single value")
    return expr, reads, value


def _cyclic(reg: dict) -> set:
    """Keys of the remembered formulas that read themselves in a circle, by the names written in their texts."""
    reads = {}
    for (sh, label), text in reg.items():
        outside = re.split(r'("(?:[^"]|"")*"|\[(?:[^\[\]]|\[[^\[\]]*\]|\]\])*\])', text)
        words = {w for k, p in enumerate(outside) for w in (re.findall(r"\$?[^\W\d]\w*", p) if k % 2 == 0 else ([p[1:-1]] if p.startswith("[") else []))}
        reads[(sh, label)] = {k for k in reg if k != (sh, label) and (
            (k[1].startswith("$") and (k[1] in words or k[1][1:] in words)) or (k[0] == sh and not k[1].startswith("$") and k[1] in words))}
        if label.startswith("$") and (label in words or label[1:] in words):
            reads[(sh, label)].add((sh, label))  # a value that uses itself
    out = set()
    for key in reg:
        seen, todo = set(), list(reads[key])
        while todo:
            k = todo.pop()
            if k == key:
                out.add(key)
                break
            if k not in seen:
                seen.add(k)
                todo += reads[k]
    return out


def live_values(ns: dict, reg: dict) -> dict:
    """("$", name) -> (formula text, keys read, code) for the remembered values whose formula still gives exactly the value."""
    out, circles = {}, _cyclic(reg)
    for name, sheet in value_sheets(reg).items():
        if (sheet, "$" + name) in circles:
            continue
        v = ns.get(name)
        if not scalar(v) or not isinstance(ns.get(sheet), pd.DataFrame):
            continue
        try:
            expr, reads, got = _worked(ns, sheet, reg[(sheet, "$" + name)], name)
        except Exception:
            continue
        if same_scalar(got, v):
            out[("$", name)] = (reg[(sheet, "$" + name)], reads - {("$", name)}, expr)
    return out


PART_ROWS = 20_000  # shorter columns are simply worked out whole
_SLOW_TEXT = re.compile(r"np\.where|astype\(str\)|\.map\(|regex=True")  # other texts are made faster than a few cells are put into a column
_TEXT_ROWS = {"upper", "lower", "strip", "lstrip", "rstrip", "title", "replace"}
_TEXT_TESTS = {"contains", "startswith", "endswith"}


def _kind(node, sheet: str, dtypes: dict) -> str:
    """What each row of an expression holds, when the row depends on nothing but the same row of the sheet and no step on the way
    can come out differently because of other rows: "number", "count" (a number that is int or float depending on the rows),
    "bool", "text", or "texts" (text in a numpy array). Raises ValueError for anything that is not on this list."""
    def kind(n):
        return _kind(n, sheet, dtypes)

    def plain(*nodes):
        for n in nodes:
            ast.literal_eval(n)

    number = {"number", "count"}
    match node:
        case ast.Constant(value=bool()):
            pass
        case ast.Constant(value=int() | float()):
            return "number"
        case ast.Constant(value=str()):
            return "word"
        case ast.Attribute(value=ast.Name(id="np"), attr="nan" | "inf"):
            return "number"
        case ast.Subscript(value=ast.Name(id=name), slice=ast.Constant(value=str(c))) if name == sheet:
            d = dtypes[c]
            if isinstance(d, np.dtype) and d.kind in "iufb":
                return "bool" if d.kind == "b" else "number"
            if isinstance(d, pd.StringDtype):
                return "text"
        case ast.Subscript(value=ast.Attribute(value=v, attr="str"), slice=ast.Slice(lower=a, upper=b, step=None)) if kind(v) == "text":
            plain(*(x for x in (a, b) if x))
            return "text"
        case ast.UnaryOp(op=ast.USub(), operand=v) if kind(v) in number:
            return kind(v)
        case ast.UnaryOp(op=ast.Invert(), operand=v) if kind(v) == "bool":
            return "bool"
        case ast.BinOp(left=a, op=ast.BitAnd() | ast.BitOr(), right=b) if kind(a) == kind(b) == "bool":
            return "bool"
        case ast.BinOp(left=a, op=ast.Add() | ast.Sub() | ast.Mult() | ast.Div(), right=b) if {kind(a), kind(b)} <= number:
            return "count" if "count" in (kind(a), kind(b)) else "number"
        case ast.BinOp(left=a, op=ast.Add(), right=b) if "text" in (kind(a), kind(b)) and {kind(a), kind(b)} <= {"text", "word"}:
            return "text"
        case ast.Compare(left=a, ops=[_], comparators=[b]) if {kind(a), kind(b)} <= number:
            return "bool"
        case ast.Compare(left=a, ops=[ast.Eq() | ast.NotEq()], comparators=[b]) if kind(a) == "text" and kind(b) in ("text", "word"):
            return "bool"
        case ast.Call(func=ast.Attribute(value=ast.Name(id="np"), attr="where"), args=[c, a, b], keywords=[]) if kind(c) == "bool":
            got = {kind(a), kind(b)}
            if got <= number:
                return "count" if "count" in got else "number"
            if got <= {"text", "texts", "word"}:
                return "texts"
        case ast.Call(func=ast.Attribute(value=ast.Name(id="np"), attr="sqrt" | "abs"), args=[v], keywords=[]) if kind(v) in number:
            return kind(v)
        case ast.Call(func=ast.Attribute(value=ast.Attribute(value=v, attr="str"), attr=name), args=args, keywords=named) if kind(v) == "text":
            plain(*args, *(k.value for k in named))
            if name == "len":
                return "count"
            if name in _TEXT_ROWS | _TEXT_TESTS:
                return "text" if name in _TEXT_ROWS else "bool"
        case ast.Call(func=ast.Attribute(value=v, attr="map"), args=[ast.Attribute(value=ast.Constant(value=str()), attr="format")],
                      keywords=[ast.keyword(arg="na_action", value=ast.Constant(value="ignore"))]) if kind(v) in number:
            return "text"
        case ast.Call(func=ast.Attribute(value=v, attr=name), args=args, keywords=[]) if kind(v) in {"number", "count", "bool", "text"}:
            got = kind(v)
            if name in ("isna", "notna") and not args:
                return "bool"
            if name == "abs" and not args and got in number:
                return got
            if name == "fillna" and len(args) == 1 and (got in number and kind(args[0]) == "number" or got == "text" and kind(args[0]) == "word"):
                return "count" if got in number else "text"
            if name == "round" and len(args) == 1 and got in number and isinstance(args[0], ast.Constant):
                return got
            if name == "mul" and len(args) == 1 and got in number and kind(args[0]) == "number":
                return got
            if name == "where" and len(args) == 1 and got in number and kind(args[0]) == "bool":
                return "count"
            if name == "replace" and got in number and ast.unparse(args[0]) == "[np.inf, -np.inf]" and len(args) == 2 and ast.unparse(args[1]) == "np.nan":
                return got
            if name == "astype" and len(args) == 1 and isinstance(args[0], ast.Name):
                if args[0].id == "int" and got in {"number", "count", "bool"}:
                    return "number"
                if args[0].id == "str" and got == "number":
                    return "text"
    raise ValueError("not known to go row by row")


def _changed_rows(a: pd.Series, b: pd.Series) -> np.ndarray | None:
    """Rows whose content differs, to the bit; None when that cannot be told quickly."""
    if a.dtype != b.dtype or len(a) != len(b):
        return None
    x, y = a._values, b._values
    if isinstance(x, np.ndarray) and x.dtype.kind in "iufb":
        as_int = f"i{x.dtype.itemsize}"
        return np.flatnonzero(np.ascontiguousarray(x).view(as_int) != np.ascontiguousarray(y).view(as_int))
    if hasattr(x, "_pa_array") and hasattr(y, "_pa_array"):
        import pyarrow.compute as pc

        x, y = x._pa_array, y._pa_array
        differ = pc.fill_null(pc.not_equal(x, y), False).to_numpy() | (x.is_null().to_numpy() != y.is_null().to_numpy())
        return np.flatnonzero(differ)
    return None


def _in_part(old: pd.DataFrame, frame: pd.DataFrame, sheet: str, label: str, expr: str, reads: set) -> pd.Series | None:
    """The new values of a formula that held before the edit, worked out only for the rows whose inputs changed. None when it is
    not certain that this gives exactly what working out the whole column gives."""
    n = len(frame)
    if n < PART_ROWS or len(old) != n or not reads or any(sh != sheet for sh, _ in reads) or (sheet, label) in reads or not old.index.equals(frame.index):
        return None
    was, now = _positions(old), _positions(frame)
    if label not in was or label not in now or any(c not in was or c not in now for _, c in reads):
        return None
    column = frame.iloc[:, now[label]]
    d = column.dtype
    if not (isinstance(d, np.dtype) and d.kind in "iufb" or isinstance(d, pd.StringDtype) and _SLOW_TEXT.search(expr)) or not same.known(old.iloc[:, was[label]], column):
        return None
    try:
        if _kind(ast.parse(expr, mode="eval").body, sheet, {c: frame.dtypes.iloc[now[c]] for _, c in reads}) == "word":
            return None
    except (ValueError, KeyError, TypeError, AttributeError, SyntaxError):  # SyntaxError: a formula of several lines, that uses the row above
        return None
    rows = np.empty(0, dtype=np.int64)
    for _, c in reads:
        a, b = old.iloc[:, was[c]], frame.iloc[:, now[c]]
        if not same.known(a, b):
            got = _changed_rows(a, b)
            if got is None:
                return None
            rows = np.union1d(rows, got)
    if not 0 < len(rows) <= n // 8:
        return None
    try:
        part = _value({sheet: frame.iloc[:, sorted(now[c] for _, c in reads)].take(rows)}, sheet, expr)[0]
    except Exception:  # let the whole column tell
        return None
    if part.dtype != d:  # the type of the column may depend on these rows
        return None
    out = column.copy()
    out.iloc[rows] = part.array
    return out if out.dtype == d else None


def _known(prev, key: tuple, expr: str, reads: set, frames: dict):
    """The value the same line gave in the last run, prev = (namespace after it, its lines), if all it reads is still the same."""
    if not prev or key in reads or not any(k == key and line.endswith(f"] = {expr}") for k, line, _ in prev[1]):
        return None
    old = _tables(prev[0])
    if key[0] not in old or not {sh for sh, _ in reads} <= old.keys():
        return None
    places: dict = {}
    if not same.recall(_sealed(old, *key, expr, reads, places)):
        return None
    pairs = [(old[sh].index, frames[sh].index) for sh in {key[0], *(sh for sh, _ in reads)}]
    for sh, c in reads:
        at = _positions(frames[sh])
        if c not in at:
            return None
        pairs.append((old[sh].iloc[:, places[sh][c]], frames[sh].iloc[:, at[c]]))
    return old[key[0]].iloc[:, places[key[0]][key[1]]] if all(same.known(a, b) for a, b in pairs) else None


def live(ns: dict, reg: dict, sheet: str) -> dict:
    """label -> (formula text, {(sheet, label)} read, its code) for the formulas of the sheet that still hold."""
    df = ns.get(sheet)
    if not isinstance(df, pd.DataFrame) or not any(s == sheet for s, _ in reg):
        return {}
    pos, out = _positions(df), {}
    places = {sheet: pos}
    for (sh, label), text in reg.items():
        if sh != sheet or label not in pos:
            continue
        try:
            expr, reads, frames = _translated(ns, sheet, text, label)
            if (sheet, label) in reads and "\n" not in expr:
                continue  # a recurrence reads its own column; any other use is not a live formula
            sealed = _sealed(frames, sheet, label, expr, reads, places)
            holds = same.recall(sealed)
            if holds is None:
                holds = _same(_value(frames, sheet, expr)[0], df.iloc[:, pos[label]])
                same.note(sealed, holds)
        except Exception:
            continue
        if holds:
            out[label] = (text, reads - {(sheet, label)}, expr)
    return out


def changed(before: pd.DataFrame, after: pd.DataFrame) -> set:
    """Labels of the columns whose content differs (all of them when rows were added or removed)."""
    if len(before) != len(after) or not before.index.equals(after.index):
        return {str(c) for c in after.columns}
    if before.shape == after.shape and before.columns.equals(after.columns) and len(_positions(after)) == after.shape[1]:
        return {str(after.columns[i]) for i in np.flatnonzero(same.differing(before, after))}
    old, new, dup = _positions(before), _positions(after), Counter(str(c) for c in after.columns)
    return {
        str(c) for i, c in enumerate(after.columns)
        if dup[str(c)] > 1 or str(c) not in old or not _same(before.iloc[:, old[str(c)]], after.iloc[:, i])
    }


def order(items: dict) -> list:
    """Keys so that every formula comes after the formulas it reads. items: key -> (_, set of keys read)."""
    done, out = set(), []

    def visit(key, path=()):
        if key in done or key in path:
            return
        for dep in sorted(items[key][1] & items.keys()):
            visit(dep, (*path, key))
        done.add(key)
        out.append(key)

    for key in items:
        visit(key)
    return out


def _sheets_reading(reg: dict, sheet: str | None, extra_values=()) -> set:
    """The sheet and every sheet with a formula that mentions it (or any of `extra_values`), directly or through another sheet."""
    sheets, extra, grew = ({sheet} if sheet else set()), set(extra_values), True
    while grew:
        grew = False
        names = extra | {label[1:] for (sh, label) in reg if label.startswith("$") and sh in sheets}  # a formula may use a value of these sheets
        for (sh, _), text in reg.items():
            if sh not in sheets and any(re.search(rf"\b{re.escape(s)}\b", text) for s in (*sheets, *names)):
                sheets.add(sh)
                grew = True
    return sheets


def alive_map(ns: dict, reg: dict, sheet: str | None, of=None, extra_values=()) -> dict:
    """(sheet, label) -> (text, keys read, code) for the live formulas of the sheet and of the sheets that read it.
    `of(sheet)` may answer from a cache instead of evaluating."""
    of = of or (lambda sh: live(ns, reg, sh))
    out = {(sh, label): v for sh in _sheets_reading(reg, sheet, extra_values) for label, v in of(sh).items()}
    if any(label.startswith("$") for _, label in reg):
        out.update(live_values(ns, reg))
    return _without_circles(out)


def _without_circles(alive: dict) -> dict:
    """The live formulas without those that read themselves in a circle: such a formula never settles, so it is not live."""
    def circular(key):
        seen, todo = set(), [k for k in alive[key][1] if k in alive]
        while todo:
            k = todo.pop()
            if k == key:
                return True
            if k not in seen:
                seen.add(k)
                todo += [d for d in alive[k][1] if d in alive]
        return False

    return {k: v for k, v in alive.items() if not circular(k)}


_ROWWISE = (ast.Expression, ast.Subscript, ast.Constant, ast.Load, ast.BinOp, ast.UnaryOp, ast.Compare, ast.BoolOp,
            ast.operator, ast.unaryop, ast.cmpop, ast.boolop, ast.List, ast.Tuple)
_ROW_METHODS = {"fillna", "round", "abs", "astype", "where", "isna", "notna", "clip", "isin", "mul", "replace"}
_ROW_TEXT = {"upper", "lower", "strip", "len", "title", "lstrip", "rstrip", "contains", "replace", "startswith", "endswith"}


def _rowwise(expr: str, sheet: str) -> bool:
    """True when each result row depends only on the same row of this sheet: sorting or removing rows cannot change it."""
    try:
        nodes = list(ast.walk(ast.parse(expr, mode="eval")))
    except SyntaxError:
        return False
    calls = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
    for n in nodes:
        if isinstance(n, _ROWWISE):
            continue
        if isinstance(n, ast.Name) and n.id in (sheet, "np", "pd", "int", "float", "str", "bool", "object"):
            continue
        if isinstance(n, ast.Call) or (isinstance(n, ast.keyword)):
            continue
        if isinstance(n, ast.Attribute):
            inner = n.value
            if id(n) in calls and n.attr in _ROW_METHODS:
                continue
            if id(n) in calls and isinstance(inner, ast.Attribute) and inner.attr == "str" and n.attr in _ROW_TEXT:
                continue
            if n.attr == "str" and id(n) not in calls:
                continue  # the accessor itself; its method is checked on the call
            if isinstance(inner, ast.Name) and inner.id == "np" and n.attr in {"where", "abs", "sqrt", "log", "exp", "floor", "ceil", "round", "inf", "nan"}:
                continue
        return False
    return True


def reflow(sheet0: str, after: dict, alive: dict) -> list:
    """After rows were reordered or removed. Formulas are not calculated again, as in pandas: the values moved with their rows. A
    row by row formula still gives the column, so it stays live; one that reads other rows or the whole column no longer does, and
    keeps its values (the step says so). Nothing to write, so no lines."""
    carry(sheet0, alive, after)
    return []


def recalc(sheet: str | None, before: dict, after: dict, reg: dict, run, force: bool = False, alive: dict | None = None, prev=None):
    """Recompute live formulas, in any sheet, that read changed columns, in `after`.
    Returns (lines, {(sheet, label)} edited by the op).

    lines: [((sheet, label), assignment line, keys read)] already executed on `after` through run(ns, code).
    """
    old = before.get(sheet) if sheet else None
    new = after.get(sheet) if sheet else None
    has_df = isinstance(old, pd.DataFrame) and isinstance(new, pd.DataFrame)
    changed_vals = changed_values(before, after)
    if not has_df and not changed_vals:
        return [], set()
    extra_vals = {label for sh, label in changed_vals if sh == "$"}
    if alive is None:
        alive = alive_map(before, reg, sheet if has_df else None, extra_values=extra_vals)
    if not alive and not force:
        return [], set()
    rows = has_df and (len(old) != len(new) or not old.index.equals(new.index))
    col_changed = {(sheet, label) for label in changed(old, new)} if has_df else set()
    edited = changed_vals if rows else (col_changed | changed_vals)
    moved, lines, homes = col_changed | changed_vals, [], value_sheets(reg)
    from .formula import depends_on_other_rows
    for key in order(alive):
        text, reads, _ = alive[key]
        if key in edited or not reads & moved:
            continue  # typed over by the op, or its inputs did not change
        sh, label = key
        if rows and (sh == "$" or depends_on_other_rows(text)):
            continue  # the rows are not the ones it was calculated on: it keeps its values, as in pandas
        if sh == "$":  # a value: a variable, no column to put it in
            try:
                expr, now_reads, got = _worked(after, homes[label], text, label)
            except Exception:
                continue
            if same_scalar(got, after.get(label)):
                continue
            line = f"{label} = {expr}"
            run(after, line)
            lines.append((key, line, tuple(sorted(now_reads))))
            moved.add(key)
            continue
        frame = after.get(sh)
        pos = _positions(frame) if isinstance(frame, pd.DataFrame) else {}
        try:
            expr, now_reads, frames = _translated(after, sh, text, label)
            value, own = _known(prev, key, expr, now_reads, frames), True
            if value is None and sh == sheet and isinstance(before.get(sh), pd.DataFrame) and now_reads == reads:
                value = _in_part(before[sh], frame, sh, label, expr, now_reads)
            if value is None:
                value, own = _value(frames, sh, expr)
        except Exception:
            continue
        if label not in pos or _same(value, frame.iloc[:, pos[label]]):
            continue
        line = _assign(after, key, expr, now_reads, value, own, run)
        lines.append((key, line, tuple(sorted(now_reads))))
        moved.add(key)
    return lines, edited


def merge(old: tuple, new: list) -> tuple:
    """Recalculation lines of two folded edits: each formula once, in dependency order."""
    by_key = {key: (key, line, reads) for key, line, reads in (*old, *new)}
    ranked = order({k: (None, set(v[2])) for k, v in by_key.items()})
    return tuple(by_key[k] for k in ranked)


def _find_assignments(code: str) -> dict[tuple[str, str], str]:
    """Return {(sheet, col_label): rhs_source} for top-level `sheet["col"] = expr` assignments."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {}
    found: dict[tuple[str, str], str] = {}
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            continue
        target = stmt.targets[0]
        if (
            isinstance(target, ast.Subscript)
            and isinstance(target.value, ast.Name)
            and isinstance(target.slice, ast.Constant)
            and isinstance(target.slice.value, str)
        ):
            src = ast.get_source_segment(code, stmt.value)
            if src:
                found[(target.value.id, target.slice.value)] = src
    return found


def sync_marker(code: str, ns: dict) -> str:
    """Update stale `# fx sheet "col" =OLD` markers by decompiling matching `sheet["col"] = expr` code.

    Only replaces a marker when:
    - It is not `frozen` and is a column marker (JSON-quoted label).
    - The old formula no longer matches the current column in `ns`.
    - `decompile()` produces a formula that translates and evaluates to the exact same column values.
    """
    if "# fx " not in code:
        return code
    from .decompile import decompile

    assigns = _find_assignments(code)
    if not assigns:
        return code
    frames = _tables(ns)
    frame_names = set(frames)
    lines = code.split("\n")
    changed_any = False

    for idx, line in enumerate(lines):
        m = _MARK.match(line)
        if not m:
            continue
        sheet = m[1]
        try:
            label, end = json.JSONDecoder().raw_decode(m[2])
        except ValueError:
            continue
        if not isinstance(label, str):
            continue
        rest = m[2][end:].strip()
        if rest == FROZEN or not rest.startswith("="):
            continue
        rhs = assigns.get((sheet, label))
        if not rhs:
            continue
        df = frames.get(sheet)
        if df is None:
            continue
        pos = _positions(df)
        if label not in pos:
            continue
        actual = df.iloc[:, pos[label]]
        # Leave the marker alone if the existing formula still matches the column exactly.
        try:
            _, _, old_val = evaluate(ns, sheet, rest, label)
            if _same(old_val, actual):
                continue
        except Exception:
            pass
        candidate = decompile(rhs, sheet, frames=frame_names)
        if not candidate:
            continue
        try:
            _, _, new_val = evaluate(ns, sheet, candidate, label)
            if not _same(new_val, actual):
                continue
        except Exception:
            continue
        new_line = marker(sheet, label, candidate)
        if new_line != line:
            lines[idx] = new_line
            changed_any = True

    return "\n".join(lines) if changed_any else code
