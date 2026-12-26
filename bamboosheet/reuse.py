"""After a step in the middle changed, the later ones run again. One that reads nothing that changed gives what it gave before,
so its result is taken from the snapshot of the earlier run.

What a step reads and writes is read off its code, and only the shapes the ops of the program write are known here. All
the rest (code written by hand, files, the clock, chance, anything unknown) makes `again` answer None: run the step. "Not
changed" means the very same memory (see same.py), never a guess: a column that was worked out again counts as changed.
"""

from __future__ import annotations

import ast
import builtins
import functools
import re
import types
import warnings

import numpy as np
import pandas as pd

from . import same

_OUTSIDE = re.compile(r"\bread_|ExcelFile|today|now\(|random|sample\(|\.to_(?!numpy|numeric|datetime|timedelta|period|timestamp|frame|list|dict)\w+|open\(|\beval\b|\bquery\(")
_BUILTINS = {"str", "int", "float", "bool", "object", "range", "len", "list", "dict", "tuple", "set", "zip", "min", "max", "abs", "round",
             "sum", "sorted", "enumerate", "True", "False", "None"}
_NARROW = {"groupby", "sort_values", "set_index"}  # methods of a sheet that read only the columns they name, when one is picked after
_NAMING = {"dropna", "drop_duplicates"}  # the same, if they do name columns
_MANY = 200  # columns to put into a sheet one by one, at most


class _Unknown(Exception):
    pass


def _labels(node) -> list | None:
    """The column labels written out in S["a"] or S[["a", "b"]]."""
    try:
        key = ast.literal_eval(node)
    except ValueError:
        return None
    key = key if isinstance(key, list) else [key]
    return key if key and all(isinstance(k, (str, int, float)) and not isinstance(k, bool) for k in key) else None


def _call_cols(call: ast.Call) -> list | None:
    """Literal column labels selected by sort_values / groupby / set_index / dropna / drop_duplicates, or None if not static."""
    attr = call.func.attr
    kw = {k.arg: k.value for k in call.keywords}
    if None in kw:
        return None
    if attr == "dropna":
        arg = kw.get("subset")
    elif attr == "drop_duplicates":
        arg = call.args[0] if call.args else kw.get("subset")
    elif attr == "set_index":
        arg = call.args[0] if call.args else kw.get("keys")
    else:  # sort_values, groupby
        arg = call.args[0] if call.args else kw.get("by")
    return _labels(arg) if arg is not None else None


def _named(call: ast.Call) -> list:
    """Every plain value among the arguments of a call: the ones that are column labels are read."""
    return [n.value for a in (*call.args, *(k.value for k in call.keywords)) for n in ast.walk(a)
            if isinstance(n, ast.Constant) and isinstance(n.value, (str, int, float)) and not isinstance(n.value, bool)]


class _Uses(ast.NodeVisitor):
    """What the code of a step reads and writes. reads: sheet or other name -> labels, or None for all of it."""

    def __init__(self, sheets: set):
        self.sheets = sheets
        self.reads: dict = {}
        self.whole: dict = {}  # names that are given a new value, in order
        self.columns: list = []  # (sheet, label, place or None)
        self.local: set = set()

    def read(self, name: str, labels: list | None):
        if labels is None or self.reads.get(name, ()) is None:
            self.reads[name] = None
        else:
            self.reads.setdefault(name, set()).update(labels)

    def sheet(self, node) -> str | None:
        return node.id if isinstance(node, ast.Name) and node.id in self.sheets and node.id not in self.local else None

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load) and node.id not in self.local:
            self.read(node.id, None)

    def chain(self, node) -> tuple | None:
        """(sheet, labels) for S.sort_values("a").groupby("b"): a chain that reads only the columns it names."""
        labels = []
        while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _NARROW | _NAMING:
            cols = _call_cols(node)
            if cols is None:
                return None
            labels += cols
            for a in (*node.args, *(k.value for k in node.keywords)):
                self.visit(a)
            node = node.func.value
        s = self.sheet(node)
        return (s, labels) if s else None

    def visit_Subscript(self, node):
        labels = _labels(node.slice)
        s = self.sheet(node.value)
        if s and labels:
            return self.read(s, labels)
        got = self.chain(node.value) if labels and isinstance(node.value, ast.Call) else None
        if got:
            return self.read(got[0], got[1] + labels)
        at = self.place(node)
        if at:
            return self.read(at[0], at[1])
        self.generic_visit(node)

    def place(self, node) -> tuple | None:
        """(sheet, labels) for S.loc[rows, "a"]."""
        v = node.value
        if isinstance(v, ast.Attribute) and v.attr == "loc" and self.sheet(v.value) and isinstance(node.slice, ast.Tuple) and len(node.slice.elts) == 2:
            labels = _labels(node.slice.elts[1])
            if labels:
                self.visit(node.slice.elts[0])
                return v.value.id, labels
        return None

    def visit_Attribute(self, node):
        s = self.sheet(node.value)
        if s and node.attr == "index":
            return self.read(s, [])
        self.generic_visit(node)

    def visit_Call(self, node):
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Call) and isinstance(f.value.func, ast.Attribute) and f.value.func.attr == "groupby":
            aggs = f.attr == "agg" and not node.args and node.keywords and all(isinstance(k.value, ast.Tuple) and _all_plain(k.value) for k in node.keywords)
            got = self.chain(f.value) if aggs or (f.attr == "size" and not node.args and not node.keywords) else None
            if got:
                return self.read(got[0], got[1] + _named(node))
        self.generic_visit(node)

    def store(self, target):
        if isinstance(target, ast.Tuple):
            for t in target.elts:
                self.store(t)
        elif isinstance(target, ast.Name):
            self.local.add(target.id)
            self.whole[target.id] = True
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id in self.local:
            self.visit(target.slice)
        elif isinstance(target, ast.Subscript):
            s, labels = self.sheet(target.value), _labels(target.slice)
            if s and not labels:  # S[col] in a loop
                self.visit(target.slice)
                return self.read(s, None)
            if not s:
                at = self.place(target)
                if at is None:  # S.iloc[...] and the like: known only when nothing at all changed
                    v = target.value
                    if not (isinstance(v, ast.Attribute) and v.attr in ("iloc", "loc") and self.sheet(v.value)):
                        raise _Unknown
                    self.visit(target.slice)
                    return self.read(v.value.id, None)
                s, labels = at
                self.read(s, labels)
            self.columns += [(s, c, None) for c in labels]
        else:
            raise _Unknown

    def statement(self, node):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            self.visit(node.value)
            self.store(node.targets[0])
        elif isinstance(node, ast.For) and isinstance(node.target, ast.Name) and not node.orelse:
            self.visit(node.iter)
            self.store(node.target)
            for n in node.body:
                self.statement(n)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute) and node.value.func.attr == "insert":
            s, args = self.sheet(node.value.func.value), node.value.args
            if not s or len(args) != 3 or node.value.keywords or not isinstance(args[0], ast.Constant) or not isinstance(args[1], ast.Constant):
                raise _Unknown
            if isinstance(args[2], ast.Call) and isinstance(args[2].func, ast.Attribute) and args[2].func.attr == "pop":
                self.read(s, None)  # a column is moved: known only when nothing at all changed
            self.visit(args[2])
            self.columns.append((s, args[1].value, args[0].value))
        else:
            raise _Unknown


def _all_plain(node) -> bool:
    return all(isinstance(e, ast.Constant) for e in node.elts)


@functools.lru_cache(maxsize=256)
def _parsed(code: str):
    if _OUTSIDE.search(code) or len(code) > 200_000:
        return None
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    if any(isinstance(n, (ast.NamedExpr, ast.Await, ast.Yield, ast.YieldFrom)) or isinstance(n, ast.Attribute) and n.attr.startswith("_") for n in ast.walk(tree)):
        return None
    return tree


_PURE = {"abs", "add", "astype", "bfill", "clip", "contains", "count", "cummax", "cummin", "cumsum", "diff", "div", "dt", "duplicated", "endswith", "eq", "ewm",
         "expanding", "ffill", "fillna", "ge", "groupby", "gt", "index", "inf", "isin", "isna", "le", "len", "loc", "log", "log10", "lower", "lstrip", "lt", "max", "mean",
         "median", "min", "mul", "nan", "ne", "notna", "nunique", "pct_change", "pow", "quantile", "rank", "replace", "rolling", "round", "rstrip", "shift", "split",
         "sqrt", "startswith", "std", "str", "strip", "sub", "sum", "title", "to_datetime", "to_numeric", "transform", "upper", "var", "where", "exp",
         "year", "month", "day", "hour", "date", "weekday", "quarter"}
_PLAIN = (ast.Assign, ast.Name, ast.Subscript, ast.Constant, ast.Call, ast.Attribute, ast.keyword, ast.BinOp, ast.UnaryOp, ast.Compare, ast.List, ast.Tuple, ast.Slice,
          ast.expr_context, ast.operator, ast.unaryop, ast.cmpop)


@functools.lru_cache(maxsize=256)
def _names_of_plain(code: str) -> frozenset | None:
    """The names used by code that only gives columns new values, made with well-known methods; None for any other code."""
    try:
        body = ast.parse(code).body
    except SyntaxError:
        return None
    names = set()
    for node in body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Subscript) or not _labels(node.targets[0].slice):
            return None
        for n in ast.walk(node):
            if not isinstance(n, _PLAIN) or isinstance(n, ast.Attribute) and n.attr not in _PURE or isinstance(n, ast.keyword) and n.arg in (None, "out", "inplace", "copy"):
                return None
            if isinstance(n, ast.Name):
                names.add(n.id)
        if not isinstance(node.targets[0].value, ast.Name):
            return None
    return frozenset(names)


def harmless(ns: dict, code: str) -> bool:
    """Code written by hand that certainly writes nothing into the memory of a column: no function of the user, nothing but
    `sheet["column"] = ...` made of the sheets, pandas and numpy with methods known to give new data."""
    names = _names_of_plain(code)
    return names is not None and all(ns.get(n) is {"pd": pd, "np": np}[n] if n in ("pd", "np") else type(ns.get(n)) is pd.DataFrame if n in ns
                                     else n in ("int", "float", "str", "bool") for n in names)


class _Pair:
    """A sheet as it was before the step the last time, and as it is now."""

    def __init__(self, a, b):
        self.a, self.b = a, b
        plain = type(a) is pd.DataFrame and type(b) is pd.DataFrame
        self.rows = plain and type(a.index) is type(b.index) and a.index.names == b.index.names and a.attrs == b.attrs and a.columns.nlevels == b.columns.nlevels == 1 \
            and a.columns.is_unique and b.columns.is_unique and same.known(a.index, b.index)
        if self.rows:
            equal = a.columns is b.columns or a.columns.equals(b.columns)
            self.at = np.arange(b.shape[1]) if equal else a.columns.get_indexer(b.columns)
            self.kept = (self.at >= 0) & same.shared(a, b, self.at)
            self.all = bool(equal and self.kept.all() and a.columns.dtype == b.columns.dtype and a.columns.names == b.columns.names)

    def same(self, label) -> bool:
        """The column is the same in both, or in neither."""
        i, j = (f.columns.get_loc(label) if label in f.columns else -1 for f in (self.a, self.b))
        if not (isinstance(i, int) and isinstance(j, int)):
            return False
        return i == j == -1 or (i >= 0 and j >= 0 and self.at[j] == i and bool(self.kept[j]))


def _value(ns: dict, name: str):
    return ns.get(name, getattr(builtins, name, None) if name in _BUILTINS else None)


def _plain_same(name: str, was: dict, now: dict) -> bool:
    """A name that is no sheet stands for the same thing in both."""
    if name not in was and name not in now:
        return name in _BUILTINS or not hasattr(builtins, name)
    a, b = was.get(name), now.get(name)
    if a is b and (a is None or isinstance(a, (types.ModuleType, type, types.BuiltinFunctionType))):
        return True
    return type(a) is type(b) and isinstance(a, (str, int, float, bool)) and a == b


def _rows_of(tree) -> tuple | None:
    """(sheet, new name, expression, node that holds the choice of rows, whether rows are numbered again) for a step that only
    sorts, picks or removes rows: every column goes through it by itself."""
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Assign) or len(tree.body[0].targets) != 1 or not isinstance(tree.body[0].targets[0], ast.Name):
        return None
    expr = tree.body[0].value
    core, renumbered = expr, False
    if isinstance(core, ast.Call) and isinstance(core.func, ast.Attribute) and core.func.attr == "reset_index" and not core.args \
            and len(core.keywords) == 1 and core.keywords[0].arg == "drop":
        core, renumbered = core.func.value, True
    sheet = None
    if isinstance(core, ast.Subscript) and isinstance(core.value, ast.Name) and _labels(core.slice) is None and not isinstance(core.slice, (ast.Slice, ast.Tuple, ast.List)):
        sheet = core.value.id
    elif isinstance(core, ast.Call) and isinstance(core.func, ast.Attribute) and isinstance(core.func.value, ast.Name):
        names = {k.arg for k in core.keywords}
        if (core.func.attr == "sort_values" and _call_cols(core) is not None) \
                or (core.func.attr in _NAMING and _call_cols(core) is not None) \
                or (core.func.attr == "drop" and names == {"index"} and not core.args):
            sheet = core.func.value.id
        renumbered = renumbered or "ignore_index" in names
    return (sheet, tree.body[0].targets[0].id, expr, core, renumbered) if sheet else None


def _rows_again(tree, was: dict, gave: dict, now: dict, pairs, redone: set) -> dict | None:
    """The result of a step on rows when only some columns changed: those go through it, the others are as they were."""
    found = _rows_of(tree)
    if not found:
        return None
    sheet, name, expr, core, renumbered = found
    if not (isinstance(was.get(sheet), pd.DataFrame) and isinstance(now.get(sheet), pd.DataFrame) and isinstance(gave.get(name), pd.DataFrame)):
        return None
    pair, done = pairs(sheet), gave[name]
    if not pair.rows or not done.columns.equals(pair.a.columns) or type(done) is not pd.DataFrame:
        return None
    uses = _Uses({sheet})
    if isinstance(core, ast.Subscript):
        uses.visit(core.slice)
    else:
        cols = _call_cols(core) if core.func.attr in _NARROW | _NAMING else []
        uses.read(sheet, cols)
        for a in (*core.args, *(k.value for k in core.keywords)):
            uses.visit(a)
    reads = uses.reads.pop(sheet, set())
    if reads is None or not all(pair.same(c) for c in reads) or not all(_plain_same(n, was, now) for n in uses.reads):
        return None
    new = np.flatnonzero(~pair.kept | [(name, str(c)) in redone for c in pair.b.columns] if redone else ~pair.kept)
    gone = np.setdiff1d(np.arange(pair.a.shape[1]), pair.at)
    if len(new) + len(gone) > min(_MANY, pair.b.shape[1] // 2):
        return None
    index = pair.a.index
    if not renumbered and isinstance(index, pd.RangeIndex) and index.start == 0 and index.step == 1 and index.name is None and done.index.dtype == "int64":
        part = pair.b.iloc[:, new].take(done.index.to_numpy())  # the row labels are the old places
    else:
        need = sorted({*new.tolist(), *(pair.b.columns.get_loc(c) for c in reads if c in pair.b.columns)})
        scope = {n: _value(now, n) for n in uses.reads}
        part = eval(compile(ast.Expression(expr), "<step>", "eval"), {**scope, sheet: pair.b.iloc[:, need]})
        if len(part) != len(done) or not part.index.equals(done.index):
            return None
        part = part.iloc[:, [need.index(j) for j in new]]
    part.index = done.index
    out = done.copy(deep=False)
    if len(gone):
        out = out.drop(columns=out.columns[gone])
    for k, j in enumerate(new):
        if pair.at[j] >= 0:
            out.isetitem(out.columns.get_loc(pair.b.columns[j]), part.iloc[:, k])
        else:
            out.insert(int(j), pair.b.columns[j], part.iloc[:, k])
    if not out.columns.equals(pair.b.columns):  # the columns were moved: the rows are right, the columns are put in their new order
        if set(out.columns) != set(pair.b.columns) or not out.columns.is_unique:
            return None
        out = out.reindex(columns=pair.b.columns)
    out.columns = pair.b.columns
    return {name: out}


def again(code: str, was: dict, gave: dict, now: dict, redone: set = frozenset()) -> dict | None:
    """name -> value for everything the step would write into `now`, known from the last run, which led from `was` to `gave`.
    None when it has to run. `redone`: (sheet, column) of the formulas that were recalculated after the code, so `gave` does
    not show what the code itself left there."""
    tree = _parsed(code)
    if tree is None:
        return None
    seen: dict = {}

    def pairs(name):
        if name not in seen:
            seen[name] = _Pair(was[name], now[name])
        return seen[name]

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            found = _columns_again(tree, was, gave, now, pairs, redone)
            return found if found is not None else _rows_again(tree, was, gave, now, pairs, redone)
    except Exception:
        return None  # whatever it is, running the step tells


def _columns_again(tree, was: dict, gave: dict, now: dict, pairs, redone: set) -> dict | None:
    sheets = {k for ns in (was, now) for k, v in ns.items() if isinstance(v, pd.DataFrame)}
    uses = _Uses(sheets)
    try:
        for node in tree.body:
            uses.statement(node)
    except _Unknown:
        return None
    take = list(uses.whole)
    for name, labels in uses.reads.items():
        if name not in sheets:
            if not _plain_same(name, was, now):
                return None
            continue
        if name not in was or name not in now or not pairs(name).rows:
            return None
        if labels is None:
            if not pairs(name).all:
                return None
            take.append(name)
        elif not all(pairs(name).same(c) for c in labels):
            return None
    if {n for n, _ in redone} & set(take) or any((n, str(c)) in redone for n, c, _ in uses.columns):
        return None
    out = {}
    for name in dict.fromkeys(take):
        if name not in gave:
            return None
        v = gave[name]
        out[name] = v.copy(deep=False) if isinstance(v, (pd.DataFrame, pd.Series)) else v
        if not isinstance(v, (pd.DataFrame, pd.Series, str, int, float, bool, np.generic, type(None))):
            return None
    for name, label, at in uses.columns:
        if name in out and name in take:
            continue
        if name not in was or name not in now or not isinstance(gave.get(name), pd.DataFrame) or not pairs(name).rows:
            return None
        done, frame = gave[name], out.get(name)
        if frame is None:
            if not same.known(done.index, now[name].index):
                return None
            frame = out[name] = now[name].copy(deep=False)
        value = done.iloc[:, done.columns.get_loc(label)]
        if at is None:
            frame[label] = value
        else:
            frame.insert(at, label, value)
    return out
