"""Files where every row is one measurement across many positions (fibre sensors, spectra): which row holds the positions,
which columns belong together, how a row and the two axes are called. Pure functions on a frame; only the few rows that
are asked about (and the first 20 of the sheet) are ever read, so a sheet of 2,500 x 38,694 answers in milliseconds."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

LOOK_ROWS = 20  # rows of the sheet looked at for an axis when the selected rows hold none
WORDS = ("x-axis", "x axis", "xaxis", "position", "distance", "location", "wavelength", "frequency", "depth", "length", "angle", "pos")
AXIS_CELL = re.compile(r"^\s*(x[\s_-]?axis|position|distance|location|wavelength|frequency|depth|length|angle|pos)\b.{0,16}$", re.I)
BRACKET = re.compile(r"(.*)\[(\d+)\]")
NUMBERED = re.compile(r"(.*?\D)(\d+)")
TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.(\d+))?$")
BORING = {"measurement", "measured", "data", "value", "values", "row", "sample", "reading", "readings"}
LENGTH_UNITS = {"m", "mm", "cm", "km", "ft", "in", "µm", "um", "nm"}
LOOK_COLUMNS = 500  # columns of a part read to see whether a row is ordered
MAX_TEXT_COLUMNS = 8 # text columns looked in for the name of a row


def numeric_mask(df: pd.DataFrame, dtypes=None) -> np.ndarray:
    """Which columns hold numbers (read from the dtypes only)."""
    dtypes = list(df.dtypes) if dtypes is None else dtypes
    return np.fromiter((isinstance(d, np.dtype) and d.kind in "fiub" or str(d).startswith(("Int", "UInt", "Float")) for d in dtypes),
                       dtype=bool, count=len(dtypes))


def text_columns(df: pd.DataFrame, numeric: np.ndarray | None = None) -> list[int]:
    """The first few columns that hold text or dates (where row names live)."""
    numeric = numeric_mask(df) if numeric is None else numeric
    return np.flatnonzero(~numeric)[:MAX_TEXT_COLUMNS].tolist()


def scan(columns, numeric: np.ndarray | None = None) -> list[dict]:
    """The parts with the positions of their columns ("idx"): `Name[0]`, `Name[1]`, ... and runs of numbered names (`ch_1`, `ch_2`,
    `ch_3`). The single named columns are the part "Other"."""
    names = [str(c) for c in columns]
    n = len(names)
    found: dict[str, list[int]] = {}
    in_part = np.zeros(n, dtype=bool)
    run: list[int] = []
    run_key: tuple[str, int] | None = None

    def close() -> None:
        if len(run) >= 3:
            label = NUMBERED.fullmatch(names[run[0]]).group(1).strip(" _-.:")  # type: ignore[union-attr]
            found.setdefault(label or "numbered", []).extend(run)

    brackets: dict[str, list[int]] = {}
    for i, name in enumerate(names):
        if name.endswith("]") and (m := BRACKET.fullmatch(name)):
            brackets.setdefault(m.group(1), []).append(i)
            if run:
                close()
            run, run_key = [], None
            continue
        m = NUMBERED.fullmatch(name)
        if m:
            key = (m.group(1), int(m.group(2)))
            if run_key and key[0] == run_key[0] and key[1] == run_key[1] + 1:
                run.append(i)
            else:
                close()
                run = [i]
            run_key = key
        elif run:
            close()
            run, run_key = [], None
    close()
    for label, idx in brackets.items():
        if len(idx) >= 2:
            found.setdefault(label, []).extend(idx)
    out = []
    for label, idx in found.items():
        arr = np.asarray(sorted(idx), dtype=int)
        if numeric is not None:
            arr = arr[numeric[arr]]
        if len(arr) < 2:
            continue
        in_part[arr] = True
        out.append({"label": label, "first": int(arr[0]), "last": int(arr[-1]), "count": len(arr), "idx": arr})
    out.sort(key=lambda p: p["first"])
    if out:
        rest = ~in_part if numeric is None else (~in_part & numeric)
        where = np.flatnonzero(rest)
        if len(where):
            out.append({"label": "Other", "first": int(where[0]), "last": int(where[-1]), "count": len(where), "idx": where})
    return out


def parts(columns, numeric: np.ndarray | None = None) -> list[dict]:
    """Columns that belong together, each {label, first, last, count} (positions of the first and last column)."""
    return [{k: v for k, v in p.items() if k != "idx"} for p in scan(columns, numeric)]


def default_part(found: list[dict]) -> str | None:
    """The largest real part (None when there are no parts: then all number columns are used)."""
    real = [p for p in found if p["label"] != "Other"]
    return max(real, key=lambda p: p["count"])["label"] if real else None


def part_positions(columns, label: str | None, numeric: np.ndarray | None = None, found: list[dict] | None = None) -> np.ndarray:
    """Positions of the columns of one part (all number columns for None). `found`: the result of scan, when there is one."""
    if label is None:
        return np.flatnonzero(numeric) if numeric is not None else np.arange(len(columns))
    for p in found if found is not None else scan(columns, numeric):
        if p["label"] == label:
            return p["idx"]
    raise KeyError(label)


def block(df: pd.DataFrame, rows: list[int], pos: np.ndarray) -> np.ndarray:
    """The numbers of some rows and columns as floats (blank is nan; anything that is not a number too)."""
    if len(pos) and pos[-1] - pos[0] + 1 == len(pos):
        part = df.iloc[rows, int(pos[0]):int(pos[-1]) + 1]
    else:
        part = df.iloc[rows, pos]
    try:
        return part.to_numpy("float64", na_value=np.nan)
    except (ValueError, TypeError):
        return part.apply(pd.to_numeric, errors="coerce").to_numpy("float64", na_value=np.nan)


def monotone(values: np.ndarray) -> bool:
    """Do the numbers only rise (or only fall) along the row, blanks skipped? A constant row does not count."""
    v = values[np.isfinite(values)]
    if v.size < 3 or v.max() == v.min():
        return False
    d = np.diff(v)
    return bool((d >= 0).all() or (d <= 0).all())


def says_axis(df: pd.DataFrame, r: int, text_cols: list[int]) -> str | None:
    """The text of a row that says it is an axis (x-axis, position, distance...), if one does."""
    for i in text_cols:
        v = df.iat[r, i]
        if isinstance(v, str) and AXIS_CELL.match(v):
            return v.strip()
    return None


def find_axis(df: pd.DataFrame, rows: list[int] | None = None, pos: np.ndarray | None = None, limit: int = LOOK_ROWS,
              texts: list[int] | None = None) -> dict:
    """The row that holds the positions: {x_row, sure, why, name}. The selected rows are looked at first, then the first
    `limit` rows of the sheet. A row is an axis when a text cell of it says so and it holds numbers, or when its numbers only
    rise (or only fall) along the part while the other rows' do not."""
    n = len(df)
    chosen = [r for r in dict.fromkeys(rows or []) if 0 <= r < n]
    head = [r for r in range(min(limit, n)) if r not in chosen]
    texts = text_columns(df) if texts is None else texts
    if pos is None:
        numeric = numeric_mask(df)
        found = scan(df.columns, numeric)
        pos = part_positions(df.columns, default_part(found), numeric, found)
    if not len(pos):
        return {"x_row": None, "sure": False, "why": "The sheet has no number columns.", "name": None}
    looked = chosen[:200] + head
    if len(pos) > LOOK_COLUMNS:  # a frame of 38,000 columns is slow to cut rows from: every k-th column shows whether a row is ordered
        pos = pos[np.unique(np.linspace(0, len(pos) - 1, LOOK_COLUMNS).astype(int))]
    values = block(df, looked, pos)
    has_numbers = {r: bool(np.isfinite(values[k]).any()) for k, r in enumerate(looked)}
    rising = {r: monotone(values[k]) for k, r in enumerate(looked)}
    for group in (chosen[:200], head):
        for r in group:
            said = says_axis(df, r, texts) if has_numbers[r] else None
            if said:
                return {"x_row": r, "sure": True, "why": f'The row says "{said}".', "name": said}
    for group in (chosen[:200], head):
        hits = [r for r in group if rising[r]]
        if len(hits) == 1:
            others = [r for r in group if r != hits[0] and has_numbers[r]]
            name = row_name(df, hits[0], texts)
            return {"x_row": hits[0], "sure": bool(others), "why": "Its numbers only rise (or only fall) along the columns, the other rows' do not."
                    if others else "Its numbers only rise (or only fall) along the columns.", "name": name}
        if len(hits) > 1:
            return {"x_row": None, "sure": False, "why": f"{len(hits)} rows have numbers that only rise or fall; none says it is the axis.", "name": None}
    return {"x_row": None, "sure": False, "why": "No row says it is the axis, and none has numbers that only rise or fall.", "name": None}


def row_name(df: pd.DataFrame, r: int, texts: list[int] | None = None) -> str:
    """What a row is called: its first text or time cell, as written (row number from 1 when it has none)."""
    for i in (texts if texts is not None else text_columns(df)):
        v = df.iat[r, i]
        if isinstance(v, pd.Timestamp):
            return str(v)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return f"row {r + 1}"


def shorten(text: str, digits: int) -> str:
    """A time written with its fraction cut to this many digits ("2026-07-31 15:00:48.055237" -> "2026-07-31 15:00:48")."""
    m = TIME.match(text)
    if not m:
        return text
    frac = (m.group(3) or "")[:digits]
    return f"{m.group(1)} {m.group(2)}" + (f".{frac}" if digits and frac else "")


def labels(df: pd.DataFrame, rows: list[int], texts: list[int] | None = None) -> dict[int, str]:
    """{row: name}. Times are cut to seconds, or to milliseconds (then microseconds) where seconds would give two rows one name."""
    texts = text_columns(df) if texts is None else texts
    raw = {r: row_name(df, r, texts) for r in rows}
    for digits in (0, 3, 6):
        out = {r: shorten(t, digits) for r, t in raw.items()}
        if len(set(out.values())) == len(out) or digits == 6:
            return out
    return raw  # pragma: no cover


def split_day(text_by_row: dict[int, str]) -> tuple[str, dict[int, str]]:
    """When every name is a time of the same day: (the day, {row: time of day}); otherwise ("", names as they are)."""
    days = set()
    out = {}
    for r, t in text_by_row.items():
        m = TIME.match(t)
        if not m:
            return "", text_by_row
        days.add(m.group(1))
        out[r] = t[len(m.group(1)) + 1:]
    return (days.pop(), out) if len(days) == 1 else ("", text_by_row)


def unit_of(notes: dict | None, *keys: str, axis: bool) -> str | None:
    """A unit from the note lines above the table: `Units: microstrain` (values), `X-Axis Units: m` (positions)."""
    for key, value in (notes or {}).items():
        k = re.sub(r"[^a-z]+", " ", str(key).lower()).strip()
        is_x = k.startswith("x axis") or k.startswith("x ")
        if k.endswith(("units", "unit")) and is_x == axis and (axis or k in ("units", "unit", "y axis units", "y axis unit", "value units")):
            v = str(value).strip()
            if v:
                return v
    return None


def shared_text(df: pd.DataFrame, rows: list[int], texts: list[int] | None = None) -> str | None:
    """A text all these rows share ("strain"); the one nearest the numbers when there are several, dull words last."""
    texts = text_columns(df) if texts is None else texts
    found = []
    sample = rows[:200]
    if not sample:
        return None
    for i in texts:
        cells = [df.iat[r, i] for r in sample]
        if all(isinstance(v, str) and v.strip() for v in cells) and len({v.strip() for v in cells}) == 1 and not TIME.match(cells[0].strip()):
            found.append(cells[0].strip())
    good = [t for t in found if t.lower() not in BORING]
    return (good or found or [None])[-1]


def axis_labels(df: pd.DataFrame, x_row: int | None, rows: list[int], notes: dict | None = None,
                texts: list[int] | None = None) -> tuple[str | None, str | None]:
    """(x label, y label): the name of the axis row and a text all drawn rows share, each with its unit from the notes."""
    texts = text_columns(df) if texts is None else texts
    xl = yl = None
    if x_row is not None:
        name = says_axis(df, x_row, texts) or row_name(df, x_row, texts)
        unit = unit_of(notes, axis=True)
        if re.fullmatch(r"x[\s_-]?axis", name, re.I) and unit and unit.lower() in LENGTH_UNITS:
            name = "Position"
        xl = f"{name} ({unit})" if unit else name
    word = shared_text(df, [r for r in rows if r != x_row], texts)
    unit = unit_of(notes, axis=False)
    yl = f"{word} ({unit})" if word and unit else word or unit
    return xl, yl


def row_axis(df: pd.DataFrame, rows: list[int] | None = None, notes: dict | None = None, part: str | None = None) -> dict:
    """Everything the chart dialog needs about a sheet whose rows run across positions:
    {x_row, sure, why, name, parts, part, labels, xlabel, ylabel}. `rows`: the selected rows (positions); `notes`: the lines above
    the table as {name: value}; `part`: the chosen part (the largest by default)."""
    numeric = numeric_mask(df)
    texts = text_columns(df, numeric)
    scanned = scan(df.columns, numeric)
    chosen = part if part is not None else default_part(scanned)
    pos = part_positions(df.columns, chosen, numeric, scanned)
    result = find_axis(df, rows, pos, texts=texts)
    shown = [r for r in dict.fromkeys(rows or []) if 0 <= r < len(df)][:200] or list(range(min(LOOK_ROWS, len(df))))
    result.update(parts=[{k: v for k, v in p.items() if k != "idx"} for p in scanned], part=chosen,
                  labels={int(r): t for r, t in labels(df, shown, texts).items()})
    result["xlabel"], result["ylabel"] = axis_labels(df, result["x_row"], shown, notes, texts)
    return result


# ---- a text column of times --------------------------------------------------------------------------------------------

CLOCK = r"[ T]\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d{1,9})?)?"
FULL = {
    "iso": re.compile(r"\d{4}-\d{2}-\d{2}" + CLOCK),
    "dot": re.compile(r"\d{1,2}\.\d{1,2}\.\d{4}" + CLOCK),
    "slash": re.compile(r"\d{1,2}/\d{1,2}/\d{4}" + CLOCK),
}
TIME_SHARE = 0.8  # of the filled cells that must be full times
SAMPLE = 300
MAX_SKIPPED = 20


def _family(text: str) -> str | None:
    return next((name for name, rx in FULL.items() if rx.fullmatch(text)), None)


def time_format(family: str, texts: pd.Series) -> tuple[str, bool]:
    """The strptime format that fits all these times of one family, fixed from the values (day and month are never guessed row by row)."""
    first = texts.iloc[0]
    has_t = texts.str.contains("T", regex=False)
    mixed_sep = bool(has_t.any() and not has_t.all())
    sep = "T" if "T" in first else " "
    day_first = False
    if family == "iso":
        date = "%Y-%m-%d"
    else:
        mark = "." if family == "dot" else "/"
        parts = texts.str.extract(r"^(\d{1,2})[./](\d{1,2})[./]")
        a, b = pd.to_numeric(parts[0]), pd.to_numeric(parts[1])
        day_first = bool((a > 12).any()) or (not (b > 12).any() and family == "dot")
        date = f"%d{mark}%m{mark}%Y" if day_first else f"%m{mark}%d{mark}%Y"
    has_seconds = texts.str.contains(r"\d:\d{2}:\d{2}", regex=True)
    if not has_seconds.all():
        clock = "%H:%M" if not has_seconds.any() else None
    else:
        frac = texts.str.extract(r"\d:\d{2}:\d{2}([.,]\d+)?$")[0]
        digits = frac.str.len() - 1
        if frac.isna().all():
            clock = "%H:%M:%S"
        elif frac.notna().all() and digits.max() <= 6 and not frac.str.contains(",").any():
            clock = "%H:%M:%S.%f"
        else:
            clock = None
    if clock is None or mixed_sep:
        return ("ISO8601" if family == "iso" else "mixed"), day_first
    return f"{date}{sep}{clock}", day_first


def time_like(series: pd.Series) -> dict:
    """Does this column hold times? {time, format, skipped, left_out}: at least 80% of the filled cells are full times (date and time
    of day), judged from a sample first and then exactly. `format` is fixed from the values so that parsing is fast and day and month
    are not guessed row by row; `skipped` are the texts of the cells that are not times (Tare, x-axis), `left_out` the rows without one."""
    no = {"time": False, "format": None, "dayfirst": False, "skipped": [], "left_out": 0}
    dtype = series.dtype
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return {"time": True, "format": None, "dayfirst": False, "skipped": [], "left_out": int(series.isna().sum())}
    if isinstance(dtype, np.dtype) and dtype.kind != "O":
        return no
    filled = series.dropna()
    if filled.empty:
        return no
    try:
        texts = filled.astype(str).str.strip()
    except Exception:
        return no
    texts = texts[texts != ""]
    if texts.empty:
        return no
    head = texts.iloc[:SAMPLE // 3]
    spread = texts.iloc[np.linspace(0, len(texts) - 1, min(len(texts), SAMPLE)).astype(int)]
    seen = [_family(t) for t in pd.concat([head, spread]) if t]
    counts = {f: seen.count(f) for f in set(seen) if f}
    if not counts or max(counts.values()) < TIME_SHARE * len(seen):
        return no
    family = max(counts, key=counts.get)  # type: ignore[arg-type]
    ok = texts.str.fullmatch(FULL[family].pattern)
    if ok.sum() < TIME_SHARE * len(texts):
        return no
    bad = texts[~ok]
    skipped = list(dict.fromkeys(bad.iloc[:500]))[:MAX_SKIPPED]
    fmt, day_first = time_format(family, texts[ok])
    return {"time": True, "format": fmt, "dayfirst": day_first, "skipped": skipped, "left_out": int(len(series) - ok.sum())}
