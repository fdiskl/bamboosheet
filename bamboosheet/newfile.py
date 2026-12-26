"""Run these steps on a new file: what differs between the file the steps were made on and the new one, found before anything changes.

`compare(old, new, later)` looks at two frames (the sheet as the load step made it, and as it would make it from the new file) and at the code of the
steps that follow the load step. It names the columns that are gone, new or probably renamed (similar name, same kind), the columns whose kind
changed (a number that is now text), and, in text columns that later steps mention, the values that are gone and the values that are new.
Pure: nothing is read from disk and nothing changes.
"""

from __future__ import annotations

import difflib
import json
import re

import pandas as pd

from . import grid

VALUES = 10  # values named per column
FUZZY = 2000  # missing and new columns up to which similar names are looked for
DISTINCT = 5000  # distinct values per column up to which values are compared
FEW = 50  # a text column with at most this many different values (and repeats) is a list of kinds: every one that is gone or new is told
_DATE_TEXT = re.compile(r"\s*(?:\d{1,4}[-./]\d{1,2}(?:[-./]\d{1,4})?(?:[ T].*)?|(?:[A-Za-z]{3,9}\.? ?\d{1,2},? ?\d{2,4}|\d{1,2}\.? [A-Za-z]{3,9}\.? ?\d{2,4}|[A-Za-z]{3,9}\.? ?\d{2,4}|Q[1-4] ?\d{2,4}|\d{4} ?Q[1-4]))\s*")


def _squash(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.casefold())


def _kinds(df: pd.DataFrame) -> dict:
    """name -> position, for the first column of each name."""
    out: dict = {}
    for j, c in enumerate(df.columns):
        out.setdefault(grid.label(c), j)
    return out


# Words that stand for one another in column names. Only used to suggest a rename, and only when the suggestion is the only one.
_SAME = {"qty": "quantity", "qnty": "quantity", "amt": "amount", "amnt": "amount", "no": "number", "nr": "number", "num": "number", "nbr": "number",
         "cust": "customer", "desc": "description", "descr": "description", "addr": "address", "dept": "department", "tel": "phone",
         "telephone": "phone", "ph": "phone", "emp": "employee", "prod": "product", "pct": "percent", "yr": "year", "tot": "total", "avg": "average",
         "mgr": "manager", "ref": "reference", "inv": "invoice", "curr": "currency", "ccy": "currency", "val": "value", "ctry": "country",
         "bal": "balance", "zip": "postcode", "zipcode": "postcode"}


def _words(name: str) -> list:
    """The words of a column name in one spelling: "Cust_No" and "customerNumber" both give ["customer", "number"]."""
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    return [_SAME.get(w, w) for w in re.findall(r"[a-z]+|\d+", name.casefold())]


def _alike(a: list, b: list) -> bool:
    """The same words, or each word of one the start (three letters or more) of the word of the other: cust_id and customer_id."""
    if not a or len(a) != len(b):
        return False
    return all(x == y or (min(len(x), len(y)) >= 3 and (x.startswith(y) or y.startswith(x))) for x, y in zip(a, b))


def fits(was: str, now: str) -> bool:
    """Can a column of the kind `now` stand for one of the kind `was`? The same kind, or text and a list of kinds."""
    return was == now or {was, now} <= {"text", "category"}


def _renamed(gone: list, came: list, old_kinds: dict, new_kinds: dict) -> list:
    """[(old name, new name)]: the missing and the new columns that read like one column renamed (the same name apart from case, spaces and
    punctuation, the same words as common short forms (qty, quantity), or a similar name, and of a fitting kind), each used once, the likeliest
    first. A short form is only taken when nothing else could be meant."""
    if not gone or not came or len(gone) > FUZZY or len(came) > FUZZY:
        return []
    scored = []
    for a in gone:
        for b in came:
            if not fits(old_kinds[a], new_kinds[b]):
                continue
            if _squash(a) == _squash(b) and _squash(a):
                scored.append((1.0, a, b))
                continue
            sm = difflib.SequenceMatcher(None, a.casefold(), b.casefold())
            if sm.real_quick_ratio() >= 0.6 and sm.quick_ratio() >= 0.6 and sm.ratio() >= 0.6:
                scored.append((sm.ratio(), a, b))
    words = {n: _words(n) for n in [*gone, *came]}
    close = [(a, b) for a in gone for b in came if fits(old_kinds[a], new_kinds[b]) and _alike(words[a], words[b])]
    for a, b in close:
        if sum(x == a for x, _ in close) == 1 and sum(y == b for _, y in close) == 1 and not any(s[1] == a or s[2] == b for s in scored if s[0] >= 0.9):
            scored.append((0.9, a, b))
    scored.sort(key=lambda t: (-t[0], gone.index(t[1]), came.index(t[2])))
    used_a, used_b, out = set(), set(), []
    for _, a, b in scored:
        if a not in used_a and b not in used_b:
            used_a.add(a)
            used_b.add(b)
            out.append((a, b))
    return sorted(out, key=lambda p: gone.index(p[0]))


def _texts(s: pd.Series):
    """{text: rows} of a column of text, or None when it has too many different values."""
    vals = s.dropna()
    try:
        counts = vals.astype(str).value_counts()
    except TypeError:
        return None
    return None if len(counts) > DISTINCT else counts.to_dict()


def _dates(texts: dict) -> bool:
    """Do the values of a text column read like dates (2024-04-30, 30.04.2024, April 2024)?"""
    sample = list(texts)[:200]
    return bool(sample) and sum(bool(_DATE_TEXT.fullmatch(v)) for v in sample) >= 0.9 * len(sample)


def _few(texts: dict, rows: int) -> bool:
    """A short list of kinds (regions, status words): few values, most of them used more than once."""
    return len(texts) <= FEW and (rows < 10 or len(texts) <= 0.5 * rows)


def _mentions(later: str, text: str) -> bool:
    return json.dumps(text, ensure_ascii=False) in later or repr(text) in later


_FOLD = re.compile(r"case=False|\.str\.(?:lower|upper|casefold)\(\)|\(\?i\)|re\.I\b")


def _folded(later: str, text: str) -> bool:
    """Does a step that names this value compare it without telling capitals from small letters (a filter without "match case")?
    Such a step writes the value in small letters, so every spelling of the value is looked for on the lines that fold case."""
    forms = {text, text.lower(), text.upper(), text.casefold(), text.title()}
    return any(_FOLD.search(line) and any(_mentions(line, f) for f in forms) for line in later.splitlines())


def _quoted(items) -> str:
    return ", ".join(f'"{x}"' for x in items)


def compare(old: pd.DataFrame, new: pd.DataFrame, later: str = "", steps: list | None = None) -> dict:
    """`{rows_before, rows_after, missing, new, renamed: [{old, new}], gone: [{name, kind, guess, used_in}], came: [{name, kind}], kind_changed:
    [{name, was, now}], values: [{name, vanished, appeared, n_vanished, n_appeared, used}], problems, text}`. `later` is the code of the steps
    after the load step: only text columns named there have their values compared; `used` are the vanished values it spells out (or, for a step
    that ignores capitals, the ones that are gone in every spelling). `steps` [(number, code)] says which step uses a missing column: `used_in`.
    `gone` is every missing column with the guess for it (or None); `came` every column that is new, the guessed ones too, to choose from."""
    at_old, at_new = _kinds(old), _kinds(new)
    ok = {n: grid.kind(old.iloc[:, j]) for n, j in at_old.items()}
    nk = {n: grid.kind(new.iloc[:, j]) for n, j in at_new.items()}
    gone = [n for n in ok if n not in nk]
    came = [n for n in nk if n not in ok]
    pairs = _renamed(gone, came, ok, nk)
    left_gone = [n for n in gone if n not in {a for a, _ in pairs}]
    left_new = [n for n in came if n not in {b for _, b in pairs}]
    changed = [{"name": n, "was": ok[n], "now": nk[n]} for n in ok if n in nk and ok[n] != nk[n]]
    values = []
    for n in ok:
        if n not in nk or ok[n] != nk[n] or ok[n] not in ("text", "category") or not _mentions(later, n):
            continue
        a, b = _texts(old.iloc[:, at_old[n]]), _texts(new.iloc[:, at_new[n]])
        if a is None or b is None:
            continue
        vanished = [v for v in a if v not in b]
        appeared = [v for v in b if v not in a]
        # a step that ignores capitals still finds "West" as "west": that value is not gone
        folded = {v for v in vanished if _folded(later, v)}
        found = {v for v in folded if v.casefold() in {x.casefold() for x in b}}
        vanished = [v for v in vanished if v not in found]
        appeared = [v for v in appeared if v.casefold() not in {v.casefold() for v in found}]
        used = [v for v in vanished if v in folded or _mentions(later, v)]
        if not (_few(a, len(old)) and _few(b, len(new)) and not _dates(a) and not _dates(b)):
            # Dates, names, ids: every month brings other ones, so "gone" and "new" would be told for each. Only a value that a step names counts.
            vanished, appeared = used, []
        else:
            vanished = used + [v for v in vanished if v not in used]  # the ones a step names come first
        if vanished or appeared:
            unused = [v for v in vanished if v not in used]
            values.append({"name": n, "vanished": vanished[:VALUES], "appeared": appeared[:VALUES], "n_vanished": len(vanished), "n_appeared": len(appeared),
                           "used": used[:VALUES], "n_used": len(used), "other_vanished": unused[:VALUES]})
    pair_of = dict(pairs)
    in_steps = {n: [k for k, code in steps if _mentions(code, n)] for n in gone} if steps is not None else {}
    gone_info = [{"name": n, "kind": ok[n], "guess": pair_of.get(n), "used_in": in_steps.get(n, [])} for n in gone]
    came_info = [{"name": n, "kind": nk[n]} for n in came]
    # a missing column that no step uses is no problem (when it is known which steps there are)
    problems = len([n for n in left_gone if steps is None or in_steps[n]]) + len(pairs) + len(changed) + sum(v["n_used"] for v in values)
    lines = []
    if len(old) != len(new):
        lines.append(f"{len(new):,} rows now, {len(old):,} before.")
    else:
        lines.append(f"{len(new):,} rows, as before.")
    if pairs:
        lines.append("Probably renamed: " + ", ".join(f'"{a}" is now "{b}"' for a, b in pairs[:5]) + (f" and {len(pairs) - 5} more" if len(pairs) > 5 else "") + ".")
    if left_gone:
        lines.append(f"Missing: {_quoted(left_gone[:5])}" + (f" and {len(left_gone) - 5} more" if len(left_gone) > 5 else "") + ".")
    if left_new:
        lines.append(f"New: {_quoted(left_new[:5])}" + (f" and {len(left_new) - 5} more" if len(left_new) > 5 else "") + ".")
    for c in changed[:5]:
        lines.append(f'"{c["name"]}" was {c["was"]}, now {c["now"]}.')
    for v in values[:5]:
        bits = []
        used = v["used"]
        n_used = v["n_used"]
        others = v["other_vanished"]
        n_other = v["n_vanished"] - n_used
        if n_used:
            bits.append(f"{_quoted(used[:3])}{' and more' if n_used > 3 else ''} {'is' if n_used == 1 else 'are'} gone, and a step names {'it' if n_used == 1 else 'them'}")
        if n_other:
            bits.append(f"{_quoted(others[:3])}{' and more' if n_other > 3 else ''} {'is' if n_other == 1 else 'are'} gone")
        if v["n_appeared"]:
            bits.append(f"{_quoted(v['appeared'][:3])}{' and more' if v['n_appeared'] > 3 else ''} {'is' if v['n_appeared'] == 1 else 'are'} new")
        lines.append(f'In "{v["name"]}": ' + " and ".join(bits) + ".")
    if len(lines) == 1 and not problems:
        lines.append("The columns and the values the steps use are the same.")
    return {"rows_before": len(old), "rows_after": len(new), "missing": left_gone, "new": left_new,
            "renamed": [{"old": a, "new": b} for a, b in pairs], "gone": gone_info, "came": came_info, "kind_changed": changed, "values": values, "problems": problems, "text": " ".join(lines)}
