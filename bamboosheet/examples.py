"""Fill by example (Excel's Flash Fill): find a short pandas expression that turns the other columns into the typed examples.

The rule is found by search, not by special cases. A rule is a concatenation of constants and pieces. A piece is
a part of one source column: the whole value, a part after splitting at a separator, the first or last n
characters, a run of digits or letters, a date part, a formatted number; each with a case change or a strip.
The search runs on the example rows only (a few cells), so it takes the same time for 10 million rows. The best
rules are then run once on a small sample of rows to score them and to see whether they differ from each other.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .codegen import OpError, lit

SEPARATORS = " ,-_/@.:"
TOP = 3  # candidates returned
KEEP = 16  # partial rules kept per search state
SAMPLE = 200  # rows a rule is scored on
MAX_TERMS = 8
MAX_SOURCES = 60  # source columns tried on a sheet with more columns than this
NO_RULE = "No simple pattern found. Add another example, or write a formula."
LINE = 88

_WORD = r"[^\W\d_]+"
_MARKERS = "([{<)]}>\"'" + SEPARATORS + "|;=#"


def _regex(pattern: str) -> str:
    """A regular expression as a python literal: raw when it can be."""
    return f'r"{pattern}"' if '"' not in pattern and not pattern.endswith("\\") else lit(pattern)


@dataclass
class Candidate:
    expr: str  # the pandas expression for the whole column
    label: str  # the rule in words
    preview: list = field(default_factory=list)  # the first results (text, or None for a missing value)
    differs: bool = False  # another rule fits the examples too, but gives other results on other rows


@dataclass
class Piece:
    code: str
    cost: float
    desc: str
    outs: list  # the text this piece gives on each example row (None: no result)
    col: str = ""  # the source column


# --------------------------------------------------------------------------------------------------
# pieces of one column, computed on python values of the example rows


def _case(text: str | None, how: str):
    if text is None:
        return None
    return {"lower": text.lower, "upper": text.upper, "title": text.title, "strip": text.strip}[how]()


_CASES = (("lower", ".str.lower()", "lower case"), ("upper", ".str.upper()", "upper case"), ("title", ".str.title()", "Title Case"))


def _text_bases(values: list, name: str) -> list[tuple[str, float, str, list]]:
    """(code after the column, cost, words, outputs) for text values."""
    seps = [c for c in SEPARATORS if any(v is not None and c in v for v in values)]
    bases = [("", 1.0, name, list(values))]

    def add(code, cost, desc, fn):
        outs = []
        for v in values:
            try:
                outs.append(None if v is None else fn(v))
            except (IndexError, ValueError, AttributeError):
                outs.append(None)
        bases.append((code, cost, desc, outs))

    nudge = {0: 0.0, -1: 0.0, 1: 0.1, 2: 0.2, -2: 0.2, 3: 0.3}  # the first and last part are the usual ones
    for sep in seps:
        s = lit(sep)
        for n in (0, 1, 2, 3, -1, -2):
            word = "last part" if n == -1 else f"part {n + 1}" if n >= 0 else "second to last part"
            add(f".str.split({s}).str[{n}]", 2.0 + nudge[n], f'{word} of {name} split at "{sep}"', lambda v, sep=sep, n=n: v.split(sep)[n])
            add(f".str.split({s}).str[{n}].str[0]", 3.0 + nudge[n], f'first letter of {word} of {name} split at "{sep}"', lambda v, sep=sep, n=n: v.split(sep)[n][0])
            for sep2 in seps:  # a part split again: the host of an e-mail without its ending
                if sep2 != sep and n in (0, 1, -1):
                    s2 = lit(sep2)
                    for m in (0, -1):
                        add(f".str.split({s}).str[{n}].str.split({s2}).str[{m}]", 4.0 + nudge[n], f'{"last part" if m == -1 else "part 1"} of ({word} of {name} split at "{sep}") split at "{sep2}"',
                            lambda v, sep=sep, n=n, sep2=sep2, m=m: v.split(sep)[n].split(sep2)[m])
    for sep in seps:
        s = lit(sep)
        for k in (1, 2):  # everything after the first (or second) separator, or before the last
            add(f".str.split({s}, n={k}).str[{k}]", 2.5, f'everything after the {"first" if k == 1 else "second"} "{sep}" in {name}', lambda v, sep=sep, k=k: v.split(sep, k)[k])
            add(f".str.rsplit({s}, n={k}).str[0]", 2.5, f'everything before the {"last" if k == 1 else "second to last"} "{sep}" in {name}', lambda v, sep=sep, k=k: v.rsplit(sep, k)[0])
    present = [c for c in _MARKERS if any(v is not None and c in v for v in values)]
    for a in present:  # the text between two markers: (3) [x] "q" or between two separators
        for b in present:
            if a == b and a not in "\"'" + SEPARATORS:
                continue
            pat = re.escape(a) + "(.*?)" + re.escape(b)
            add(f".str.extract({_regex(pat)}, expand=False)", 4.5, f'text between "{a}" and "{b}" in {name}', lambda v, pat=pat: re.search(pat, v).group(1))
    add('.str.findall(r"\\b\\w").str.join("")', 8.5, f"initials of all words of {name}", lambda v: "".join(re.findall(r"\b\w", v)))
    for joiner in (".", " "):
        add(f'.str.findall(r"\\b\\w").str.join({lit(joiner)})', 8.5, f'initials of all words of {name}, joined by "{joiner}"', lambda v, joiner=joiner: joiner.join(re.findall(r"\b\w", v)))
    lengths = {len(v) for v in values if v is not None}
    digits = sum(c.isdigit() for v in values if v for c in v) >= 0.6 * sum(len(v) for v in values if v)
    if digits and len(lengths) == 1 and 6 <= (width := lengths.pop()) <= 20:  # fixed-width numbers such as 5551234567 or 20240315: pieces from the middle
        for a in range(1, width - 1):
            for b in range(a + 1, width):
                add(f".str[{a}:{b}]", 4.2 + 0.1 * (b - a < 2), f"characters {a + 1} to {b} of {name}", lambda v, a=a, b=b: v[a:b])
    shortest = min((len(v) for v in values if v), default=0)
    for n in range(1, min(shortest, 10) + 1):
        cost = 3.2 + (n - 1) * 1.0  # long fixed cuts are rarely what is meant
        add(f".str[:{n}]", cost, f"first {n} characters of {name}" if n > 1 else f"first character of {name}", lambda v, n=n: v[:n])
        add(f".str[-{n}:]", cost, f"last {n} characters of {name}" if n > 1 else f"last character of {name}", lambda v, n=n: v[-n:])
    for what, pat, noun in (("digits", r"\d+", "digits"), ("letters", _WORD, "letters")):
        for k in (0, 1, -1):
            place = {0: "first", 1: "second", -1: "last"}[k]
            add(f'.str.findall(r"{pat}").str[{k}]', 3.0, f"{place} run of {noun} in {name}", lambda v, pat=pat, k=k: re.findall(pat, v)[k])
    return bases


def _text_pieces(ref: str, values: list, name: str) -> list[Piece]:
    return [Piece(p.code, p.cost, p.desc, p.outs, name) for p in _text_pieces_of(ref, values, name)]


def _text_pieces_of(ref: str, values: list, name: str) -> list[Piece]:
    out = []
    for code, cost, desc, outs in _text_bases(values, name):
        out.append(Piece(ref + code, cost, desc, outs))
        for how, suffix, words in _CASES:
            changed = [_case(o, how) for o in outs]
            if changed != outs:
                out.append(Piece(f"{ref}{code}{suffix}", cost + 1, f"{desc}, {words}", changed))
        stripped = [_case(o, "strip") for o in outs]
        if stripped != outs:
            out.append(Piece(f"{ref}{code}.str.strip()", cost + 1, f"{desc}, trimmed", stripped))
            for how, suffix, words in _CASES:
                changed = [_case(o, how) for o in stripped]
                if changed != stripped:
                    out.append(Piece(f"{ref}{code}.str.strip(){suffix}", cost + 2, f"{desc}, trimmed, {words}", changed))
    return out


_CURRENCIES = ("$", "€", "£")


def _number_pieces(ref: str, values: list, name: str, whole: bool) -> list[Piece]:
    out = []
    if whole:
        outs = [None if v is None else str(int(v)) for v in values]
        out.append(Piece(f"{ref}.astype(str)", 1.0, name, outs))
        for width in range(2, 11):
            out.append(Piece(f"{ref}.astype(str).str.zfill({width})", 3.0, f"{name} with zeros in front up to {width} digits", [None if o is None else o.zfill(width) for o in outs]))
        out.append(Piece(f'{ref}.map("{{:,}}".format, na_action="ignore")', 3.0, f"{name} with thousands separators", [None if v is None else f"{int(v):,}" for v in values]))
        for digits in (1, 2):
            out.append(Piece(f'{ref}.map("{{:.{digits}f}}".format, na_action="ignore")', 3.0, f"{name} with {digits} decimals", [None if v is None else f"{v:.{digits}f}" for v in values]))
        for sign in _CURRENCIES:
            fmt = f"{sign}{{:,}}"
            out.append(Piece(f'{ref}.map("{fmt}".format, na_action="ignore")', 3.0, f"{name} as {sign} amount", [None if v is None else fmt.format(int(v)) for v in values]))
        return out
    out.append(Piece(f"{ref}.astype(str)", 1.5, name, [None if v is None else str(float(v)) for v in values]))
    for digits in range(0, 5):
        fmt = f"{{:.{digits}f}}"
        out.append(Piece(f'{ref}.mul(1 + 4e-16).map("{fmt}".format, na_action="ignore")', 2.0 if digits else 2.5, f"{name} with {digits} decimals" if digits else f"{name} rounded", [None if v is None else fmt.format(v * (1 + 4e-16)) for v in values]))
    for digits in (0, 2):
        fmt = f"{{:,.{digits}f}}"
        out.append(Piece(f'{ref}.mul(1 + 4e-16).map("{fmt}".format, na_action="ignore")', 3.0, f"{name} with thousands separators and {digits} decimals", [None if v is None else fmt.format(v * (1 + 4e-16)) for v in values]))
    for sign in _CURRENCIES:  # $1,234.50
        for digits in (0, 2):
            fmt = f"{sign}{{:,.{digits}f}}"
            out.append(Piece(f'{ref}.mul(1 + 4e-16).map("{fmt}".format, na_action="ignore")', 3.0, f"{name} as {sign} amount with {digits} decimals", [None if v is None else fmt.format(v * (1 + 4e-16)) for v in values]))
    for digits in (0, 1, 2):  # 25.6%
        fmt = f"{{:.{digits}%}}"
        out.append(Piece(f'{ref}.mul(1 + 4e-16).map("{fmt}".format, na_action="ignore")', 3.0, f"{name} as a percent with {digits} decimals" if digits else f"{name} as a percent", [None if v is None else fmt.format(v * (1 + 4e-16)) for v in values]))
    out.append(Piece(f'{ref}.mul(1 + 4e-16).map("{{:.0f}}".format, na_action="ignore").str.zfill(5)', 3.5, f"{name} with zeros in front", [None if v is None else f"{v * (1 + 4e-16):.0f}".zfill(5) for v in values]))
    return out


_DATE_FORMATS = (
    ("%Y", 'strftime("%Y")', "year"),
    ("%m", 'strftime("%m")', "month number (two digits)"),
    ("%d", 'strftime("%d")', "day (two digits)"),
    ("%B", "month_name()", "month name"),
    ("%b", 'strftime("%b")', "short month name"),
    ("%A", "day_name()", "weekday name"),
    ("%Y-%m", 'strftime("%Y-%m")', "year and month"),
    ("%Y-%m-%d", 'strftime("%Y-%m-%d")', "date as 2024-03-05"),
    ("%d.%m.%Y", 'strftime("%d.%m.%Y")', "date as 05.03.2024"),
    ("%d/%m/%Y", 'strftime("%d/%m/%Y")', "date as 05/03/2024"),
    ("%m/%d/%Y", 'strftime("%m/%d/%Y")', "date as 03/05/2024"),
    ("%H:%M", 'strftime("%H:%M")', "time"),
)


_TOKENS = ("%Y", "%y", "%m", "%d", "%B", "%b", "%A", "%a", "%H", "%M", "%S")


def _composite_formats(stamp: pd.Timestamp, text: str) -> list[str]:
    """Every strftime format with two or more date parts that writes a piece of `text` for this date:
    '%b %Y' for 'Jan 2024', '%d.%m.%Y' for '05.01.2024'. Several neighbouring parts become one format."""
    parts = {tok: stamp.strftime(tok) for tok in _TOKENS}
    found: dict[str, None] = {}

    def walk(pos: int, fmt: str, n: int, gap: str) -> None:
        if len(found) > 40:
            return
        for tok, word in parts.items():
            if text.startswith(word, pos):
                new = fmt + gap + tok
                if n + 1 >= 2:
                    found[new] = None
                after = pos + len(word)
                for width in (0, 1, 2):
                    glue = text[after : after + width]
                    if len(glue) == width and not any(c.isalnum() or c == "%" for c in glue):
                        walk(after + width, new, n + 1, glue)

    for start in range(len(text)):
        walk(start, "", 0, "")
    return list(found)


def _date_pieces(ref: str, values: list, name: str, target: str = "") -> list[Piece]:
    out = []
    first = next((v for v in values if v is not None), None)
    known = {fmt for fmt, _, _ in _DATE_FORMATS}
    if first is not None and target:
        for fmt in _composite_formats(first, target):
            if fmt not in known:
                out.append(Piece(f'{ref}.dt.strftime({lit(fmt)})', 2.4, f"{name} as {fmt}", [None if v is None else v.strftime(fmt) for v in values]))
    for fmt, call, words in _DATE_FORMATS:
        out.append(Piece(f"{ref}.dt.{call}", 2.0, f"{words} of {name}", [None if v is None else v.strftime(fmt) for v in values]))
    out.append(Piece(f'{ref}.dt.month.astype("Int64").astype(str)', 2.5, f"month number of {name}", [None if v is None else str(v.month) for v in values]))
    out.append(Piece(f'{ref}.dt.day.astype("Int64").astype(str)', 2.5, f"day of {name}", [None if v is None else str(v.day) for v in values]))
    return out


# --------------------------------------------------------------------------------------------------
# the search


def _label_of(df: pd.DataFrame, i: int) -> str | None:
    label = df.columns[i]
    if isinstance(label, tuple) or df.columns.duplicated(keep=False)[i]:
        return None
    return label


def _is_na(v) -> bool:
    """Scalar-safe NA check: lists, dicts and arrays are not missing values."""
    if isinstance(v, (list, tuple, dict, set, np.ndarray)):
        return False
    return bool(pd.isna(v))


def _source_pieces(df: pd.DataFrame, rows: list[int], skip: int, sheet: str, target: str = "", dups=None) -> list[Piece]:
    out = []
    taken = df.iloc[rows]
    if dups is None:
        dups = df.columns.duplicated(keep=False)
    for i in range(df.shape[1]):
        if i == skip or dups[i] or isinstance(df.columns[i], tuple):
            continue
        dtype = df.dtypes.iloc[i]
        kind = _kind(dtype)
        if kind is None:
            continue
        label = df.columns[i]
        ref = f"{sheet}[{lit(label)}]"
        name = str(label)
        raw = taken.iloc[:, i]
        if kind == "text":
            values = [None if _is_na(v) else str(v) for v in raw]
            if all(v is None for v in values):
                continue
            base = ref if isinstance(dtype, pd.StringDtype) else f'{ref}.astype("str")'
            out += _text_pieces(base, values, name)
        elif kind in ("int", "float"):
            values = [None if pd.isna(v) else v for v in raw]
            if all(v is None for v in values):
                continue
            out += [Piece(p.code, p.cost, p.desc, p.outs, name) for p in _number_pieces(ref, values, name, kind == "int")]
            if kind == "int" and all(v is not None for v in values):
                out += _text_pieces(f"{ref}.astype(str)", [str(int(v)) for v in values], name)[1:]
        else:
            values = [None if pd.isna(v) else v for v in raw]
            if all(v is None for v in values):
                continue
            out += [Piece(p.code, p.cost, p.desc, p.outs, name) for p in _date_pieces(ref, values, name, target)]
    return out


def _sources(df: pd.DataFrame, target: int) -> list[int]:
    """On a sheet with thousands of columns only some are tried: every text or date column nearest to the new one, and the
    columns next to it. Returns the positions to keep (the target included), in sheet order."""
    near = sorted(range(df.shape[1]), key=lambda i: abs(i - target))
    kinds = [_kind(t) for t in df.dtypes.tolist()]
    text = [i for i in near if kinds[i] in ("text", "date")][:MAX_SOURCES]
    return sorted({target, *text, *near[: max(MAX_SOURCES - len(text), MAX_SOURCES // 4)]})


def _kind(dtype) -> str | None:
    if isinstance(dtype, (pd.StringDtype, pd.CategoricalDtype)):
        return "text"
    kind = getattr(dtype, "kind", "O")
    if getattr(dtype, "tz", None) is not None:
        return "date"
    return {"O": "text", "i": "int", "u": "int", "f": "float", "M": "date"}.get(kind)


def _search(pieces: list[Piece], targets: list[str], cells: str = "") -> list[tuple[float, list]]:
    """The cheapest ways to write every target as constants and pieces (the same ones for all targets)."""
    usable: dict[tuple, list[Piece]] = {}
    for p in pieces:
        if any(o is None or o == "" or o not in t for o, t in zip(p.outs, targets)):
            continue
        group = usable.setdefault(tuple(p.outs), [])
        group.append(p)
        group.sort(key=lambda q: q.cost)
        del group[3:]
    flat = [p for group in usable.values() for p in group]
    if not flat:
        return []
    by_char: dict[str, list[Piece]] = {}
    for p in flat:
        by_char.setdefault(p.outs[0][0], []).append(p)
    first = targets[0]
    starts = {pos for pos in range(len(first)) if any(first.startswith(p.outs[0], pos) for p in by_char.get(first[pos], ()))}
    memo: dict[tuple, list] = {}

    def fits(text: str, positions: tuple) -> bool:
        return all(t.startswith(text, pos) for t, pos in zip(targets, positions))

    def solve(positions: tuple, last: str, depth: int) -> list[tuple[float, list]]:
        if positions[0] == len(first):
            return [(0.0, [])] if all(pos == len(t) for t, pos in zip(targets, positions)) else []
        if depth >= MAX_TERMS:
            return []
        key = (positions, last, depth)
        if key in memo:
            return memo[key]
        memo[key] = []
        found: list[tuple[float, list]] = []
        here = positions[0]
        for p in by_char.get(first[here], ()):
            if all(t.startswith(o, pos) for o, t, pos in zip(p.outs, targets, positions)):
                nxt = tuple(pos + len(o) for o, pos in zip(p.outs, positions))
                kind, extra = _tiny(p, last)
                for cost, rest in solve(nxt, kind, depth + 1):
                    found.append((cost + p.cost + extra, [("p", p), *rest]))
        if last not in ("c", "cw"):
            for end in sorted({*(s for s in starts if s > here), len(first)}):
                text = first[here:end]
                if not fits(text, positions):
                    continue
                nxt = tuple(pos + len(text) for pos in positions)
                spelled = 6.0 if last in ("tf", "tn") and text[0].isalnum() else 0.0  # a letter cut out of a cell + a constant: spells a word
                for cost, rest in solve(nxt, "cw" if text[-1].isalnum() else "c", depth + 1):
                    found.append((cost + _constant_cost(text, cells) + spelled, [("c", text), *rest]))
        found.sort(key=lambda r: r[0])
        memo[key] = found[:KEEP]
        return memo[key]

    return [r for r in solve(tuple(0 for _ in targets), "", 0) if _sensible(r[1], len(first))]


def _tiny(piece: Piece, last: str) -> tuple[str, float]:
    """One character cut out of a cell is cheap only as a first letter (initials). Other single characters next to each
    other are usually a lucky match that spells a constant."""
    if len(piece.outs[0]) != 1:
        return "p", 0.0
    first = piece.code.endswith((".str[0]", ".str[:1]"))
    extra = (0.0 if first else 4.0) + (6.0 if last == "cw" else 0.0)
    if last in ("tf", "tn") and not (first and last == "tf"):
        extra += 6.0
    return ("tf" if first else "tn"), extra


def _cells(df: pd.DataFrame, rows: list[int], skip: int) -> str:
    """The text of the cells in the example rows (lower case): a constant that is found there is probably not a constant."""
    taken = df.iloc[rows, [i for i in range(df.shape[1]) if i != skip]]
    return "\n".join(str(v).lower() for v in taken.to_numpy().ravel() if not _is_na(v))


def _constant_cost(text: str, cells: str) -> float:
    """Separators and punctuation are cheap. Letters and digits typed into a rule cost more than any extra piece,
    still more when the row's cells hold that text."""
    cost = 1.5 + 0.3 * len(text)
    for run in re.findall(r"[^\W_]+", text):
        cost += len(run) * (9.0 if run.lower() in cells else 6.5)
    return cost


def _sensible(terms: list, length: int) -> bool:
    """Some source text, and not mostly typed-in constants (that would be a lucky match, not a pattern)."""
    typed = sum(len(x) for kind, x in terms if kind == "c")
    share = (length - typed) / length
    pieces = [x for kind, x in terms if kind == "p"]
    letters = sum(len(re.findall(r"[^\W_]", x)) for kind, x in terms if kind == "c")
    tiny = sum(1 for x in pieces if len(x.outs[0]) == 1)
    return bool(pieces) and share >= (0.3 if typed > 8 else 0.1) and len(pieces) <= 6 and tiny <= (1 if letters else 3) and letters <= 12


def _expression(terms: list) -> str:
    parts = [lit(x) if kind == "c" else x.code for kind, x in terms]
    one = " + ".join(parts)
    if len(one) <= LINE - 12 or len(parts) < 2:
        return one
    return "(\n    " + "\n    + ".join(parts) + "\n)"


def _words(terms: list) -> str:
    return " + ".join(lit(x) if kind == "c" else x.desc for kind, x in terms)


def infer(df: pd.DataFrame, target_col: int, examples: list[dict], sheet: str) -> list[Candidate]:
    """Up to three rules, best first, that give every example exactly. `examples`: [{"row": position, "text": result}]."""
    if not isinstance(examples, list) or not examples:
        raise OpError("Type the result in at least one cell of the column.")
    seen: dict[int, str] = {}
    for e in examples:
        row, text = e.get("row"), e.get("text")
        if not isinstance(row, int) or isinstance(row, bool) or not 0 <= row < len(df):
            raise OpError("An example is in a row that does not exist.")
        if not isinstance(text, str) or text == "":
            raise OpError("An example needs some text.")
        if seen.get(row, text) != text:
            raise OpError("Two different examples are given for the same row.")
        seen[row] = text
    rows = list(seen)
    targets = [seen[r] for r in rows]
    work, at = df, target_col
    full_dups = df.columns.duplicated(keep=False)
    work_dups = full_dups
    if df.shape[1] > MAX_SOURCES * 2:
        keep = _sources(df, target_col)
        work, at, work_dups = df.iloc[:, keep], keep.index(target_col), full_dups[keep]
    pieces = _source_pieces(work, rows, at, sheet, targets[0], dups=work_dups)
    cells = _cells(work, rows, at)
    rules = _search(pieces, targets, cells)
    narrowed = f" Looked at the {work.shape[1] - 1} nearest columns only." if work is not df else ""
    if not rules:
        raise OpError(NO_RULE + narrowed)
    n = len(df)
    sample = np.unique(np.concatenate([np.linspace(0, n - 1, min(n, SAMPLE)).astype(np.int64), np.asarray(rows, dtype=np.int64)]))
    sub = df.iloc[sample]
    where = {int(r): k for k, r in enumerate(sample)}
    results = []
    for cost, terms in rules[: TOP * 6]:
        expr = _expression(terms)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                out = eval(expr, {"pd": pd, "np": np, sheet: sub})
            if not isinstance(out, pd.Series) or len(out) != len(sub):
                continue
            got = [None if _is_na(v) else str(v) for v in out]
        except Exception:  # a rule that does not run on the real columns is no rule
            continue
        if any(got[where[r]] != t for r, t in zip(rows, targets)):
            continue
        shown = [g for k, g in enumerate(got) if int(sample[k]) not in seen]
        cover = 1.0 if not shown else sum(g is not None for g in shown) / len(shown)
        columns = {x.col for kind, x in terms if kind == "p"}
        score = cost + 1.2 * (len(columns) - 1) + (1 - cover) * 10  # pieces from one column read better
        if len(columns) > 1 and any(".dt." in x.code for kind, x in terms if kind == "p"):
            score += 5.0  # a date from one column and digits from another is mostly luck
        shape = tuple(x if kind == "c" else x.col for kind, x in terms)
        results.append((score, expr, _words(terms), got, tuple(shown), shape))
    if not results:
        raise OpError(NO_RULE + narrowed)
    results.sort(key=lambda r: r[0])
    unique, signatures, shapes = [], set(), set()
    for r in results:  # other rules must look different: not the same results, not the same columns and constants
        if r[0] > results[0][0] + 6:
            break
        if r[4] not in signatures and r[5] not in shapes:
            signatures.add(r[4])
            shapes.add(r[5])
            unique.append(r)
    out = [Candidate(expr, words, got[:5]) for _, expr, words, got, _, _ in unique[:TOP]]
    out[0].differs = bool(unique[0][4]) and any(r[4] != unique[0][4] for r in results)
    return out
