"""Tab completion for the code box, from the live namespace. Nothing the user wrote is executed here:
attributes are looked up statically, and only pandas/numpy/matplotlib properties are ever read."""

from __future__ import annotations

import ast
import builtins
import inspect
import keyword
import re
import types

import pandas as pd

LIMIT = 100
_SAFE = {"pandas", "numpy", "matplotlib"}
_IDENT_END = re.compile(r"[A-Za-z_]\w*$")


def _string_state(line: str):
    """(quote, index just after the opening quote) when the end of the line is inside a string; 'comment' after a #."""
    quote, start, i = None, 0, 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote, start = c, i + 1
        elif c == "#":
            return "comment", 0
        i += 1
    return (quote, start) if quote else None


def _rank(text: str, partial: str):
    t, p = text.casefold(), partial.casefold()
    return (0 if t.startswith(p) else 1, text.startswith("_"), t)


def _match(names, partial: str):
    p = partial.casefold()
    return sorted((n for n in names if p in n.casefold()), key=lambda n: _rank(n, partial)) if partial else sorted(names, key=lambda n: (n.startswith("_"), n.casefold()))


def _frames(ns: dict) -> dict:
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame) and not k.startswith("_")}


def _columns(ns: dict, prefix: str, partial: str, quote: str) -> list:
    frames = _frames(ns)
    mentioned = [m.group() for m in re.finditer(r"[A-Za-z_]\w*", prefix) if m.group() in frames]
    seen, labels = set(), []
    for name in reversed(mentioned):  # the frame named last is the likeliest one
        if name in seen:
            continue
        seen.add(name)
        labels += [str(c) for c in frames[name].columns]
    labels = list(dict.fromkeys(labels))
    return [{"text": t.replace("\\", "\\\\").replace(quote, "\\" + quote).replace("\r", "\\r").replace("\n", "\\n"), "kind": "column"} for t in _match(labels, partial)[:LIMIT]]


def _chain_start(line: str, dot: int) -> int:
    """Where the expression in front of the dot at `dot` begins (names, dots and balanced [..] only)."""
    i = dot
    while i > 0:
        c = line[i - 1]
        if c == "]":
            depth, j, q = 0, i - 1, None
            while j >= 0:
                ch = line[j]
                if q:
                    if ch == q:
                        bs, k = 0, j - 1
                        while k >= 0 and line[k] == "\\":
                            bs, k = bs + 1, k - 1
                        if bs % 2 == 0:
                            q = None
                elif ch in ('"', "'"):
                    q = ch
                elif ch == "]":
                    depth += 1
                elif ch == "[":
                    depth -= 1
                    if depth == 0:
                        break
                j -= 1
            if j < 0:
                break
            i = j
        elif c.isalnum() or c in "_.":
            i -= 1
        else:
            break
    return i


def _static(obj, name):
    try:
        return inspect.getattr_static(obj, name)
    except AttributeError:
        return None


def _resolve(node, ns: dict):
    """Evaluate a chain of names, attributes and literal subscripts without running anything of the user's."""
    if isinstance(node, ast.Name):
        if node.id in ns:
            return ns[node.id]
        return getattr(builtins, node.id)
    if isinstance(node, ast.Attribute):
        obj = _resolve(node.value, ns)
        if type(obj).__getattribute__ is not object.__getattribute__ and type(obj).__module__.split(".")[0] not in _SAFE:
            raise AttributeError(node.attr)
        if isinstance(obj, pd.DataFrame) and node.attr in obj.columns and _static(obj, node.attr) is None:
            return obj[node.attr]
        found = _static(obj, node.attr)
        if found is None:
            raise AttributeError(node.attr)
        if isinstance(found, property):
            if str(getattr(found.fget, "__module__", "")).split(".")[0] not in _SAFE:
                raise AttributeError(node.attr)
        elif hasattr(type(found), "__get__") and not isinstance(found, (
            types.FunctionType, types.MethodType, classmethod, staticmethod,
            types.BuiltinFunctionType, types.WrapperDescriptorType,
            types.MethodDescriptorType, types.MemberDescriptorType, types.GetSetDescriptorType,
        )):
            mod = str(getattr(getattr(found, "func", found), "__module__", "")).split(".")[0]
            if mod not in _SAFE:
                raise AttributeError(node.attr)
        return getattr(obj, node.attr)
    if isinstance(node, ast.Subscript):
        obj = _resolve(node.value, ns)
        if type(obj) in (pd.DataFrame, pd.Series, dict, list, tuple):
            return obj[ast.literal_eval(node.slice)]
    raise ValueError("not a simple chain")


def _kind(obj, name: str) -> str:
    found = _static(obj, name)
    if isinstance(found, types.ModuleType):
        return "module"
    if isinstance(found, type):
        return "class"
    if isinstance(found, property):
        return "property"
    return "method" if callable(found) else "attribute"


def _attributes(obj, partial: str) -> list:
    names = [n for n in dir(obj) if partial.startswith("_") or not n.startswith("_")]
    items = {n: _kind(obj, n) for n in names}
    if isinstance(obj, pd.DataFrame):
        items.update({c: "column" for c in obj.columns if isinstance(c, str) and c.isidentifier() and _static(obj, c) is None})
    return [{"text": n, "kind": items[n]} for n in _match(items, partial)[:LIMIT]]


def _names(ns: dict, partial: str) -> list:
    items = {}
    for name in keyword.kwlist:
        items[name] = "keyword"
    for name in dir(builtins):
        if not name.startswith("_"):
            items[name] = "builtin"
    for name, v in ns.items():
        if name.startswith("__") or (name.startswith("_") and not partial.startswith("_")):
            continue
        items[name] = ("sheet" if isinstance(v, pd.DataFrame) else "module" if isinstance(v, types.ModuleType)
                       else "class" if isinstance(v, type) else "function" if callable(v) else "variable")
    order = {"sheet": 0, "variable": 1, "module": 2, "function": 2, "class": 2, "builtin": 3, "keyword": 4}
    hits = [n for n in items if n.casefold().startswith(partial.casefold())]
    hits.sort(key=lambda n: (order[items[n]], n.casefold()))
    return [{"text": n, "kind": items[n]} for n in hits[:LIMIT]]


def complete(ns: dict, code: str, pos: int) -> dict:
    """{start, items: [{text, kind}]}: `start` is where the text to replace begins, in `code`."""
    pos = max(0, min(int(pos), len(code)))
    before = code[:pos]
    base = before.rfind("\n") + 1
    line = before[base:]
    state = _string_state(line)
    if state == ("comment", 0):
        return {"start": pos, "items": []}
    if state:
        quote, at = state
        prefix = line[: at - 1]
        if not re.search(r"[\[(,=:]\s*$", prefix):
            return {"start": base + at, "items": []}
        return {"start": base + at, "items": _columns(ns, prefix, line[at:], quote)}
    m = re.search(r"\.(\w*)$", line)
    if m:
        start = _chain_start(line, m.start())
        expr = line[start: m.start()].strip()
        try:
            obj = _resolve(ast.parse(expr, mode="eval").body, ns) if expr else None
            items = _attributes(obj, m[1]) if obj is not None else []
        except Exception:
            items = []
        return {"start": base + m.start(1), "items": items}
    m = _IDENT_END.search(line)
    if not m:
        return {"start": pos, "items": []}
    return {"start": base + m.start(), "items": _names(ns, m.group())}
