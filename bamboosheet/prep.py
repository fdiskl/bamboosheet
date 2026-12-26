"""Operations for preparing data for models: split_rows, transform, encode, sample_rows, relation and the longer forms of fill_missing.

Same rules as ops.py: the code is plain pandas/numpy (no scikit-learn), blanks stay blank, and everything that is left out, left blank or
computed from more rows than the user may expect is said in the notice. Statistics that depend on the rows (a median, the levels of a
column, a target mean) come from `fit` = {"col": c, "value": v} when it is given: only the rows where column c equals v. Then they are used
for all rows.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .codegen import Generated, OpError, lit
from .ops import Ctx, _has_label, _inexact, _locale, is_nullable, kind_of, names, op, read, short, value_lit
from .ops import fit as fit_dtype

MAX_LEVELS = 50  # one-hot columns per column
NUMBERS = ("int", "float")


# --------------------------------------------------------------------------------------------------
# shared pieces


class Fit:
    """The rows that statistics are worked out from: `{"col": 3, "value": "train"}`."""

    def __init__(self, code: str, mask: pd.Series, text: str):
        self.code = code  # a yes/no expression over the sheet
        self.mask = mask
        self.text = text  # "where split = train"


def _fit(ctx: Ctx, allowed: bool = True) -> Fit | None:
    fit = ctx.get("fit")
    if fit is None:
        return None
    if not allowed:
        raise OpError('"fit" is for statistics that depend on the rows; this step has none.')
    if not isinstance(fit, dict) or "col" not in fit or fit.get("value") is None:
        raise OpError('"fit" names a column and a value, like {"col": 3, "value": "train"}.')
    c = ctx.check(fit["col"])
    value = fit["value"]
    series, kind = ctx.series(c), ctx.kind(c)
    nullable = is_nullable(series.dtype)
    if kind in ("int", "float", "bool") and isinstance(value, (int, float, bool)):
        raw_code, mask = f"{ctx.ref(c)} == {lit(value)}", (series == value).fillna(False)
    elif kind in ("str", "object", "category"):
        raw_code, mask = f"{ctx.ref(c)} == {lit(str(value))}", (series == str(value)).fillna(False)
    else:
        raw_code, mask = f"{ctx.ref(c)}.astype(str) == {lit(str(value))}", (series.astype(str) == str(value)).fillna(False)
    code = f"({raw_code}).fillna(False)" if nullable else raw_code
    mask = mask.astype(bool)
    if not mask.any():
        raise OpError(f'No row has {ctx.name(c)} = "{value}", so there is nothing to work the numbers out from.')
    return Fit(code, mask, f"{ctx.name(c)} = {value}")


def _fresh(ctx: Ctx, base: str, used: set[str]) -> str:
    """base, or base_2, base_3... when a column or an earlier new column has the name."""
    name, n = base, 2
    while name in used or _has_label(ctx.df, name):
        name, n = f"{base}_{n}", n + 1
    used.add(name)
    return name


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _need_numbers(ctx: Ctx, cols: list[int], what: str) -> None:
    for i in cols:
        if ctx.kind(i) not in NUMBERS:
            raise OpError(f'"{ctx.name(i)}" does not hold numbers, so it cannot be {what}. Change its type to number first.')


def _run(ctx: Ctx, code: str) -> pd.DataFrame:
    """The sheet after the code, on a shallow copy (to count what the notice says; the sheet itself is not changed)."""
    scratch = {"pd": pd, "np": np, ctx.s: ctx.df.copy(deep=False)}
    exec(compile(code, "<prep>", "exec"), scratch)
    return scratch[ctx.s]


def _levels(series: pd.Series) -> list:
    """The different values, in the order of the categories when the column is ordered, else sorted (by text when they cannot be compared)."""
    if isinstance(series.dtype, pd.CategoricalDtype):
        present = set(series.dropna().unique().tolist())
        return [c for c in series.cat.categories.tolist() if c in present]
    values = pd.unique(series.dropna()).tolist()
    try:
        return sorted(values)
    except TypeError:
        return sorted(values, key=str)


def _shown(values, limit: int = 3) -> str:
    values = list(values)
    text = ", ".join(f'"{short(v, 20)}"' for v in values[:limit])
    return text + (f" and {len(values) - limit} more" if len(values) > limit else "")


# --------------------------------------------------------------------------------------------------
# split_rows


@op("split_rows")
def split_rows(ctx: Ctx) -> Generated:
    """A column with the name of the part each row belongs to (train, val, test...)."""
    method = ctx.choice("method", ("random", "stratified", "time", "group"), "random")
    parts = ctx.get("parts", {"train": 0.7, "val": 0.15, "test": 0.15})
    if not isinstance(parts, dict) or len(parts) < 2:
        raise OpError('"parts" lists at least two parts with their shares, like {"train": 0.8, "test": 0.2}.')
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v < 1 for v in parts.values()):
        raise OpError("The share of every part is a number between 0 and 1.")
    total = sum(parts.values())
    if abs(total - 1) > 0.001:
        raise OpError(f"The shares add up to {total:.3g}, but they must add up to 1.")
    seed = ctx.num("seed", 42, minimum=0)
    name = str(ctx.get("name") or "split")
    if _has_label(ctx.df, name):
        raise OpError(f'There is already a column called "{name}". Give the new column another name.')
    n = len(ctx.df)
    if n == 0:
        raise OpError("The sheet has no rows to split.")
    c = ctx.pos("col") if ctx.get("col") is not None else None
    if method != "random" and c is None:
        raise OpError({"stratified": "Choose the column that holds the class, so every part keeps its share.",
                       "time": "Choose the column with the time to order the rows by.",
                       "group": "Choose the column that identifies a group (a patient, a customer), so a group is never split."}[method])
    if method == "time" and ctx.kind(c) not in ("date", "int", "float"):
        raise OpError(f'"{ctx.name(c)}" holds neither dates nor numbers, so the rows cannot be put in time order by it.')
    share, cut = ctx.tmp("share"), 0.0
    bounds, labels = [], list(parts)
    for key in labels[:-1]:
        cut += parts[key]
        bounds.append(round(cut, 10))
    test = ", ".join(f"{share} < {b!r}" for b in bounds)
    choose = f"[{test}], {lit(labels[:-1])}, {lit(labels[-1])}"
    key = ctx.ref(c) if c is not None else None
    if c is not None and isinstance(ctx.series(c).dtype, pd.CategoricalDtype):
        key = f'{key}.astype("object")'  # a mapped category column cannot be compared with a share
    number = ".astype(float)" if c is not None and is_nullable(ctx.series(c).dtype) else ""  # a share that may be <NA> cannot be tested in np.select
    s = ctx.s
    if method == "random":
        lines = [f"{share} = np.random.default_rng({seed}).permutation(len({s})) / len({s})",
                 f"{s}[{lit(name)}] = np.select({choose})"]
        todo = [share]
    elif method == "stratified":
        grouped = ctx.tmp("groups")
        try:
            ctx.series(c).astype("object").groupby(ctx.series(c).astype("object").to_numpy(), dropna=False).ngroup()
            unsorted = ""
        except TypeError:  # values of different kinds that have no order (a date and a number): the groups need none
            unsorted = ", sort=False"
        lines = [f"{grouped} = pd.Series(np.random.default_rng({seed}).random(len({s}))).groupby({key}.to_numpy(), dropna=False{unsorted})",
                 f"{share} = (({grouped}.rank() - 1) / {grouped}.transform(\"size\")).to_numpy()",
                 f"{s}[{lit(name)}] = np.select({choose})"]
        todo = [grouped, share]
    elif method == "time":
        lines = [f'{share} = (({key}.rank(method="min") - 1) / {key}.count()){number}',
                 f"{s}[{lit(name)}] = np.select([{share}.isna(), {test}], [None, {', '.join(lit(x) for x in labels[:-1])}], {lit(labels[-1])})"]
        todo = [share]
    else:
        sizes = ctx.tmp("sizes")
        lines = [f"{sizes} = {key}.value_counts().sample(frac=1, random_state={seed})",
                 f"{share} = {key}.map(({sizes}.cumsum() - {sizes}) / {sizes}.sum()){number}",
                 f"{s}[{lit(name)}] = np.select([{share}.isna(), {test}], [None, {', '.join(lit(x) for x in labels[:-1])}], {lit(labels[-1])})"]
        todo = [sizes, share]
    lines.append(f"del {', '.join(todo)}")
    code = "\n".join(lines)
    out = _run(ctx, code)[name]
    counts = out.value_counts(dropna=False)
    shown = [f"{k} {int(counts.get(k, 0)):,} ({counts.get(k, 0) / n:.1%})" for k in labels]
    notes = [f"Rows per part: {', '.join(shown)}."]
    blank = int(out.isna().sum())
    if blank:
        notes.append(f"{_count(blank, 'row')} stay{'s' if blank == 1 else ''} blank because {ctx.name(c)} is blank there.")
    empty = [k for k in labels if not counts.get(k, 0)]
    if empty:
        notes.append(f"No row went to {_shown(empty)}: there are too few {'groups' if method == 'group' else 'rows'} for that share.")
    if method == "group":
        notes.append(f"A group is never split, so the shares are only about right ({_count(int(key_nunique(ctx, c)), 'group')}).")
    if method == "stratified":
        column = ctx.series(c)
        classes = column.value_counts()
        if len(classes) == 0:
            notes.append(f"{ctx.name(c)} is blank in every row, so the rows are split as one group.")
        elif len(classes) == 1:
            notes.append(f"Only one class in {ctx.name(c)}, so every part has it.")
        elif len(classes) <= 20:
            rare = classes.index[-1]
            shares = ", ".join(f"{k} {((out == k) & (column == rare)).sum() / max((out == k).sum(), 1):.1%}" for k in labels)
            notes.append(f"Share of the smallest class ({short(rare, 20)}): {shares}.")
        for cls in classes.index[-3:]:
            missing = [k for k in labels if not ((out == k) & (column == cls)).any()]
            if missing:
                notes.append(f'Class "{short(cls, 20)}" has only {_count(int(classes[cls]), "row")}, so it is missing from {", ".join(missing)}.')
    label = f"Split rows into {'/'.join(labels)} ({method})"
    return Generated(label, code, notice=" ".join(notes))


def key_nunique(ctx: Ctx, c: int) -> int:
    return ctx.series(c).nunique()


# --------------------------------------------------------------------------------------------------
# transform

_SUFFIX = {"clip": "clipped", "standardize": "z", "minmax": "scaled", "robust": "robust", "log1p": "log1p", "rank": "rank"}
_WORDS = {"clip": "Clip", "standardize": "Standardize", "minmax": "Scale 0 to 1", "robust": "Scale robustly", "log1p": "Log(1 + x) of", "rank": "Rank"}


@op("transform")
def transform(ctx: Ctx) -> Generated:
    """Number columns made comparable: clipped to quantiles, standardized, scaled 0 to 1, robust scaled, log(1+x) or ranked.
    Blanks stay blank. `by` works the statistic out per group, `fit` from the rows of one part only."""
    cols = ctx.poss("cols", required=True)
    how = ctx.choice("how", tuple(_SUFFIX), None)
    into = ctx.choice("into", ("new", "same"), "new")
    by = ctx.poss("by")
    fit = _fit(ctx, how in ("clip", "standardize", "minmax", "robust"))
    if by and fit:
        raise OpError('Use either "by" (statistics per group) or "fit" (statistics from one part), not both.')
    if by and how == "log1p":
        raise OpError('"by" does nothing for log(1 + x): every value is changed on its own.')
    if set(by) & set(cols):
        raise OpError("Use different columns for the values and for the groups.")
    _need_numbers(ctx, cols, "scaled")
    low, high = ctx.get("low", 0.01), ctx.get("high", 0.99)
    if how == "clip" and not (isinstance(low, (int, float)) and isinstance(high, (int, float)) and 0 <= low < high <= 1):
        raise OpError('"low" and "high" are shares between 0 and 1, with low smaller than high, like 0.01 and 0.99.')
    notes: list[str] = []
    frame = ctx.df.iloc[:, cols]
    if how == "log1p":
        bad = [i for i in cols if (ctx.series(i) <= -1).any()]
        if bad:
            raise OpError(f'"{ctx.name(bad[0])}" has values of -1 or less, and log(1 + x) does not exist for them. Shift or clip the column first.')
    rows = frame[fit.mask] if fit else frame
    if how in ("standardize", "minmax", "robust") and not by:
        spread = {"standardize": lambda s: s.nunique() > 1 and s.std() > 0, "minmax": lambda s: s.nunique() > 1,
                  "robust": lambda s: s.nunique() > 1 and s.quantile(0.75) > s.quantile(0.25)}[how]
        flat = [i for i, c in zip(cols, range(len(cols))) if not spread(rows.iloc[:, c].dropna())]
        if flat:
            why = "has the same value in every row" if how != "robust" else "has no spread between its quartiles"
            notes.append(f"{names(ctx, flat, 4)} {why}{' of the ' + fit.text + ' rows' if fit else ''}, so it was left out (nothing to scale).")
            cols = [i for i in cols if i not in flat]
            rows = ctx.df.iloc[:, cols][fit.mask] if fit else ctx.df.iloc[:, cols]
        if not cols:
            raise OpError("Every chosen column has the same value in every row: there is nothing to scale.")
    s, one = ctx.s, len(cols) == 1
    used: set[str] = set()
    new = [_fresh(ctx, f"{ctx.name(i)}_{_SUFFIX[how]}", used) for i in cols] if into == "new" else None
    data = ctx.ref(cols[0]) if one else f"{s}[{ctx.keys(cols)}]"
    lines, tail = [], []
    stat = data
    if fit:
        var = ctx.tmp("fit")
        lines.append(f"{var} = {s}.loc[{fit.code}, {ctx.key(cols[0]) if one else ctx.keys(cols)}]")
        stat, tail = var, [var]
    ax = "" if one else ", axis=1"
    if by:
        holes = any(ctx.series(b).isna().any() for b in by)
        g = ctx.tmp("g")
        group = f"{s}.groupby({ctx.key_arg(by)}, dropna=False, sort=False).ngroup()" if holes and any(is_nullable(ctx.series(b).dtype) for b in by) else None  # pandas cannot transform groups named <NA>
        lines.append(f"{g} = {s}.groupby({group or ctx.key_arg(by) + (', dropna=False' if holes else '')})[{ctx.key(cols[0]) if one else ctx.keys(cols)}]")
        tail = [g]
        expr = {
            "standardize": f'({data} - {g}.transform("mean")) / {g}.transform("std").replace(0, np.nan)',
            "minmax": f'({data} - {g}.transform("min")) / ({g}.transform("max") - {g}.transform("min")).replace(0, np.nan)',
            "robust": f'({data} - {g}.transform("median")) / {g}.transform(lambda v: v.quantile(0.75) - v.quantile(0.25)).replace(0, np.nan)',
            "clip": f"{g}.transform(lambda v: v{'.astype(float)' if any(is_nullable(ctx.series(i).dtype) for i in cols) else ''}.clip(*v.quantile([{low!r}, {high!r}])))",
            "rank": f"{g}.rank(pct=True)",
        }[how]
        notes += _group_notes(ctx, cols, by, how)
    else:
        expr = {
            "standardize": f"({data} - {stat}.mean()) / {stat}.std()",
            "minmax": f"({data} - {stat}.min()) / ({stat}.max() - {stat}.min())",
            "robust": f"({data} - {stat}.median()) / ({stat}.quantile(0.75) - {stat}.quantile(0.25))",
            "clip": f"{data}.clip({stat}.quantile({low!r}), {stat}.quantile({high!r}){ax})",
            "log1p": f"np.log1p({data})",
            "rank": f"{data}.rank(pct=True)",
        }[how]
    if new is None:
        target = ctx.ref(cols[0]) if one else f"{s}[{ctx.keys(cols)}]"
    elif one:
        target = f"{s}[{lit(new[0])}]"
    else:
        plain_names = all(isinstance(ctx.label(i), str) for i in cols) and new == [f"{ctx.label(i)}_{_SUFFIX[how]}" for i in cols]
        target = f"{s}[{lit(new)}]" if len(new) <= 6 or not plain_names else f"{s}[[c + {lit('_' + _SUFFIX[how])} for c in {ctx.keys(cols)}]]"
    lines.append(f"{target} = {expr}")
    if tail:
        lines.append(f"del {', '.join(tail)}")
    notes += _transform_notes(ctx, cols, how, fit, low, high, rows, by)
    blanks = int(sum(ctx.series(i).isna().sum() for i in cols))
    if blanks:
        notes.append(f"{_count(blanks, 'blank cell')} stay blank.")
    verb = _WORDS[how]
    label = f"{verb} {names(ctx, cols)}" + (f" (statistics from {fit.text})" if fit else "") + (f" by {names(ctx, by)}" if by else "") + (" in place" if into == "same" else "")
    return Generated(label, "\n".join(lines), notice=" ".join(notes) or None)


def _group_ids(keys: list[pd.Series]) -> pd.Series:
    """The number of the group of every row (a blank key is a group): pandas cannot transform groups that are named <NA>."""
    frame = pd.DataFrame({j: k.to_numpy() for j, k in enumerate(keys)}, index=keys[0].index)
    return frame.groupby(list(frame.columns), dropna=False, sort=False).ngroup()


def _group_notes(ctx: Ctx, cols: list[int], by: list[int], how: str) -> list[str]:
    if how not in ("standardize", "minmax", "robust"):
        return []
    keys = [ctx.series(b) for b in by]
    notes = []
    for i in cols[:3]:
        g = ctx.series(i).groupby(_group_ids(keys))
        flat = g.transform(lambda v: v.nunique() < 2 or v.dropna().empty)
        n = int(flat.sum())
        if n:
            notes.append(f"{_count(n, 'row')} of {short(ctx.name(i))} are in a group with one value only, so they are blank.")
    return notes


def _transform_notes(ctx: Ctx, cols: list[int], how: str, fit: Fit | None, low, high, rows: pd.DataFrame, by: list[int]) -> list[str]:
    notes = []
    if how == "clip":
        parts = []
        keys = [ctx.series(b) for b in by]
        for i, c in zip(cols, range(len(cols))):
            x = ctx.series(i).astype("float64")  # a count of values outside the limits: blanks of a nullable column would not compare
            if by:
                g = x.groupby(_group_ids(keys))
                lo, hi = g.transform(lambda v: v.quantile(low)), g.transform(lambda v: v.quantile(high))
                a, b = int((x < lo).sum()), int((x > hi).sum())
                limits = ""
            else:
                lo, hi = rows.iloc[:, c].quantile([low, high])
                a, b = int((x < lo).sum()), int((x > hi).sum())
                limits = None
            if a or b:
                parts.append(f"{short(ctx.name(i))}: {a:,} below the lower limit and {b:,} above the upper limit" if limits == "" else f"{short(ctx.name(i))}: {a:,} below {lo:.4g} and {b:,} above {hi:.4g}")
        if parts:
            notes.append("Values set to the limits: " + "; ".join(parts[:3]) + (f"; {len(parts) - 3} more columns" if len(parts) > 3 else "") + ".")
    elif how in ("minmax",) and fit:
        out = 0
        for i, c in zip(cols, range(len(cols))):
            x, r = ctx.series(i), rows.iloc[:, c]
            out += int(((x < r.min()) | (x > r.max())).sum())
        if out:
            notes.append(f"{_count(out, 'value')} outside the range of the {fit.text} rows come out below 0 or above 1.")
    return notes


# --------------------------------------------------------------------------------------------------
# encode

_ENCODE = ("onehot", "ordinal", "frequency", "target", "rare")


def _as_level(series: pd.Series, value):
    """A level written as text in `order` as the column holds it (numbers, true/false)."""
    kind = kind_of(series.dtype)
    if isinstance(value, str) and kind in ("int", "float"):
        try:
            number = float(value.replace(",", "."))
        except ValueError:
            return value
        return int(number) if np.isfinite(number) and number == int(number) and kind == "int" else number
    if isinstance(value, str) and kind == "bool":
        return {"true": True, "false": False}.get(value.lower(), value)
    return value


@op("encode")
def encode(ctx: Ctx) -> Generated:
    """Text columns as numbers: one-hot columns, ordinal codes, frequencies, target means, or rare levels merged into "Other"."""
    cols = ctx.poss("cols", required=True)
    how = ctx.choice("how", _ENCODE, None)
    fit = _fit(ctx)
    s = ctx.s
    used: set[str] = set()
    lines: list[str] = []
    notes: list[str] = []
    target = None
    if how == "target":
        target = ctx.pos("target")
        if target in cols:
            raise OpError("The target cannot be one of the columns to encode.")
        if ctx.kind(target) not in (*NUMBERS, "bool"):
            raise OpError(f'The target "{ctx.name(target)}" must be numbers or true/false (a 0/1 column), so that a mean can be taken. Make a 0/1 column from it first.')
        smoothing = ctx.get("smoothing", 10)
        if isinstance(smoothing, bool) or not isinstance(smoothing, (int, float)) or smoothing < 0:
            raise OpError('"smoothing" is a number of rows, 0 or more.')
        if not fit:
            notes.append("The target means were worked out from all rows, so every row has seen its own answer and a test part has too. "
                         "Give a training part (fit) to work them out from the training rows only.")
    if how == "rare":
        min_count = ctx.get("min_count")
        if isinstance(min_count, bool) or not isinstance(min_count, int) or min_count < 1:
            raise OpError('"min_count" is the number of rows below which a level counts as rare, like 10.')
    other = str(ctx.get("other") or "Other")
    where = f" in the rows where {fit.text}" if fit else ""
    made: list[str] = []
    for i in cols:
        series = ctx.series(i)
        fitted = series[fit.mask] if fit else series
        blanks = int(series.isna().sum())
        if how == "onehot":
            levels = _levels(fitted)
            if len(levels) > MAX_LEVELS:
                raise OpError(f'"{ctx.name(i)}" has {len(levels):,} different values, which would make {len(levels):,} columns. '
                              f'Merge the rare ones first (Encode: rare levels), or use frequency or target encoding instead.')
            if not levels:
                raise OpError(f'"{ctx.name(i)}" has no values to make columns from.')
            kept = levels[1:] if ctx.get("drop_first") else levels
            if not kept:
                raise OpError(f'"{ctx.name(i)}" has one value only, so dropping the first level leaves nothing.')
            var = ctx.tmp("level")
            prefix = str(ctx.label(i)) + "_"
            joined = [prefix + str(v) for v in kept]
            if len(set(joined)) < len(joined):
                raise OpError(f'Two levels of "{ctx.name(i)}" would give a column of the same name. Rename or merge them first.')
            clash = [n for n in joined if _has_label(ctx.df, n) or n in used]
            if clash:
                raise OpError(f'There is already a column called "{clash[0]}". Rename it first.')
            used.update(joined)
            test = f"{ctx.ref(i)} == {var}"
            nullable = is_nullable(series.dtype)
            fill = ".fillna(False)" if nullable else ""
            body = f"({test}){fill}.astype(int)"
            name_code = f"{lit(prefix)} + {var}" if all(isinstance(v, str) for v in kept) else f"{lit(prefix)} + str({var})"
            if len(kept) == 1:
                lines.append(f"{s}[{lit(joined[0])}] = ({ctx.ref(i)} == {lit(kept[0])}){fill}.astype(int)")
            else:
                lines += [f"for {var} in {lit(kept)}:", f"    {s}[{name_code}] = {body}", f"del {var}"]
            made += joined
            unseen = series.dropna()
            unseen = unseen[~unseen.isin(levels)]
            tail = []
            if blanks:
                tail.append(f"{_count(blanks, 'blank row')}")
            if len(unseen):
                tail.append(f"{_count(len(unseen), 'row')} with a level not seen{where or ' in the fitted rows'} ({_shown(pd.unique(unseen))})")
            msg = f"{_count(len(kept), 'column')} for {ctx.name(i)}"
            if ctx.get("drop_first"):
                msg += f" (the first level, {_shown(levels[:1])}, is the one left out)"
            if tail:
                msg += f". {' and '.join(tail)} have 0 in all of them"
            notes.append(msg + ".")
        elif how == "ordinal":
            order = ctx.get("order")
            if order is not None and (not isinstance(order, (list, tuple)) or not order):
                raise OpError('"order" lists the levels from the first to the last, like ["low", "medium", "high"].')
            levels = [_as_level(series, v) for v in order] if order else _levels(fitted)
            if len(levels) > 500:
                raise OpError(f'"{ctx.name(i)}" has {len(levels):,} different values. Give the order of the levels you care about (order).')
            name = _fresh(ctx, f"{ctx.name(i)}_code", used)
            mapping = "{" + ", ".join(f"{lit(v)}: {k}" for k, v in enumerate(levels)) + "}"
            src_ref = f'{ctx.ref(i)}.astype("object")' if isinstance(series.dtype, pd.CategoricalDtype) else ctx.ref(i)
            lines.append(f"{s}[{lit(name)}] = {src_ref}.map({mapping})")
            made.append(name)
            seen = set(pd.unique(series.dropna()).tolist())
            left = [v for v in pd.unique(series.dropna()).tolist() if v not in set(levels)]
            n_left = int(series.isin(left).sum()) if left else 0
            msg = f"{ctx.name(i)} is numbered {_shown(levels, 4)} as 0, 1, 2 and so on" + ("" if order else ", in alphabetical order since no order was given")
            if n_left:
                msg += f". {_count(n_left, 'row')} with {_shown(left)} are not in the list and stay blank"
            if blanks:
                msg += f". {_count(blanks, 'blank row')} stay blank"
            if order and [v for v in levels if v not in seen]:
                msg += f". Not in the data: {_shown([v for v in levels if v not in seen])}"
            notes.append(msg + ".")
        elif how == "frequency":
            name = _fresh(ctx, f"{ctx.name(i)}_freq", used)
            source = f"{s}.loc[{fit.code}, {ctx.key(i)}]" if fit else ctx.ref(i)
            src_ref = f'{ctx.ref(i)}.astype("object")' if isinstance(series.dtype, pd.CategoricalDtype) else ctx.ref(i)
            lines.append(f"{s}[{lit(name)}] = {src_ref}.map({source}.value_counts(normalize=True))")
            made.append(name)
            unseen = series[~series.isin(pd.unique(fitted.dropna()))].dropna() if fit else series.iloc[:0]
            msg = f"{short(ctx.name(i))}: the share of the rows{where} that have the same value"
            if len(unseen):
                msg += f"; {_count(len(unseen), 'row')} with a level not seen there ({_shown(pd.unique(unseen))}) stay blank"
            if blanks:
                msg += f"; {_count(blanks, 'blank row')} stay blank"
            notes.append(msg + ".")
        elif how == "target":
            name = _fresh(ctx, f"{ctx.name(i)}_target", used)
            stats, rows_ = ctx.tmp("stats"), ctx.tmp("fit")
            src = rows_ if fit else s
            if fit:
                lines.append(f"{rows_} = {s}.loc[{fit.code}]")
            lines.append(f'{stats} = {src}.groupby({ctx.key(i)})[{ctx.key(target)}].agg(["sum", "count"])')
            prior = f"{src}[{ctx.key(target)}].mean()"
            k = smoothing if not isinstance(smoothing, float) or smoothing != int(smoothing) else int(smoothing)
            src_ref = f'{ctx.ref(i)}.astype("object")' if isinstance(series.dtype, pd.CategoricalDtype) else ctx.ref(i)
            lines.append(f'{s}[{lit(name)}] = {src_ref}.map(({stats}["sum"] + {k} * {prior}) / ({stats}["count"] + {k}))')
            lines.append(f"del {stats}" + (f", {rows_}" if fit else ""))
            made.append(name)
            unseen = series[~series.isin(pd.unique(fitted.dropna()))].dropna() if fit else series.iloc[:0]
            msg = f"{short(ctx.name(i))}: mean of {ctx.name(target)} per level, pulled toward the overall mean by {k} rows of weight"
            if len(unseen):
                msg += f"; {_count(len(unseen), 'row')} with a level not seen{where} ({_shown(pd.unique(unseen))}) stay blank"
            if blanks:
                msg += f"; {_count(blanks, 'blank row')} stay blank"
            notes.append(msg + ".")
        else:  # rare
            name = _fresh(ctx, f"{ctx.name(i)}_rare", used)
            counts = fitted.value_counts()
            counts = counts[counts > 0]  # the unused levels of a category column are no levels here
            source = f"{s}.loc[{fit.code}, {ctx.key(i)}]" if fit else ctx.ref(i)
            category = isinstance(series.dtype, pd.CategoricalDtype)  # a mapped category column cannot be compared with <
            base = ctx.ref(i) if ctx.kind(i) == "str" and not category else f'{ctx.ref(i)}.astype("object")'
            seen = f"{base if category else ctx.ref(i)}.map({source}.value_counts())" + (".fillna(0)" if fit else "")
            guard = bool(fit) or category or is_nullable(series.dtype)  # a blank is not a level: <NA> < 2 is not false
            cond = f"{seen} < {min_count}" + (f" & {ctx.ref(i)}.notna()" if guard else "")
            lines.append(f"{s}[{lit(name)}] = {base}.mask({cond if not guard else '(' + cond.replace(' & ', ') & (') + ')'}, {lit(other)})")
            made.append(name)
            rare = counts[counts < min_count]
            hit = series.astype(object).map(counts).fillna(0).lt(min_count) & series.notna()
            msg = f"{short(ctx.name(i))}: {_count(len(rare), 'level')} with fewer than {min_count} rows{where} became {other}"
            if len(rare):
                msg += f" ({_shown(rare.index.tolist())}; {_count(int(hit.sum()), 'row')})"
            else:
                msg += " (none: every level is common enough)"
            notes.append(msg + ".")
    label = {"onehot": f"One-hot encode {names(ctx, cols)}", "ordinal": f"Encode {names(ctx, cols)} as ordered numbers",
             "frequency": f"Encode {names(ctx, cols)} by frequency", "target": f"Encode {names(ctx, cols)} by the mean of {ctx.name(target) if target is not None else ''}",
             "rare": f"Merge rare levels of {names(ctx, cols)}"}[how]
    if fit:
        label += f" (from {fit.text})"
    return Generated(label, "\n".join(lines), notice=" ".join(notes) or None)


# --------------------------------------------------------------------------------------------------
# fill_missing with groups, a fitted part, a flag and interpolation


def fill_extended(ctx: Ctx) -> Generated:
    """The long form of fill_missing: `by` (per group), `fit` (statistic from one part), `flag` (a 0/1 column before filling), method interpolate."""
    explicit = ctx.poss()
    cols = explicit or list(range(ctx.df.shape[1]))
    method = ctx.choice("method", ("value", "mean", "median", "mode", "ffill", "bfill", "zero", "interpolate"), "value")
    by = ctx.poss("by")
    fit = _fit(ctx, method in ("mean", "median", "mode"))
    if by and fit and len(by) > 1:
        raise OpError('"by" together with "fit" works with one group column.')
    if method in ("value", "zero") and by:
        raise OpError('"by" is for mean, median, mode, ffill, bfill and interpolate: a fixed value is the same in every group.')
    if method in ("value", "zero") and fit:
        raise OpError('"fit" is for mean, median and mode.')
    if set(by) & set(cols):
        cols = [i for i in cols if i not in by]
        if explicit and not cols:
            raise OpError("Use different columns for the values and for the groups.")
    having = [i for i in cols if ctx.series(i).isna().any()]
    if not having:
        raise OpError("There are no missing values to fill" + (f" in {names(ctx, cols)}." if explicit else "."))
    s = ctx.s
    holes = any(ctx.series(b).isna().any() for b in by)
    if by:
        if holes and any(is_nullable(ctx.series(b).dtype) for b in by):
            grouping = f"{s}.groupby({s}.groupby({ctx.key_arg(by)}, dropna=False, sort=False).ngroup())"
        else:
            grouping = f"{s}.groupby({ctx.key_arg(by)}{', dropna=False' if holes else ''})"
    else:
        grouping = None
    lines, notes, filled, flags = [], [], [], []
    used: set[str] = set()
    for i in having:
        series = ctx.series(i)
        kind = ctx.kind(i)
        if method in ("mean", "median", "interpolate") and kind not in NUMBERS:
            if explicit:
                raise OpError(f'The {method} needs numbers, but "{ctx.name(i)}" is not a number column.')
            continue
        if method == "zero" and kind not in NUMBERS:
            if explicit:
                raise OpError(f'"{ctx.name(i)}" is not a number column, so it cannot be filled with zero.')
            continue
        if method == "mode" and not series.notna().any():
            continue
        ref = ctx.ref(i)
        key = ctx.key(i)
        cast = f".astype({lit('Float64')})" if method in ("mean", "median", "interpolate") and kind == "int" and is_nullable(series.dtype) else ""
        if cast and _inexact(series, None):  # float would change a number that is not blank
            cast = ".astype(object)"
        if fit:
            rows = f"{s}.loc[{fit.code}, {key}]"
            if by:
                kcol = ctx.key(by[0])
                kref = f'{ctx.ref(by[0])}.astype("object")' if isinstance(ctx.series(by[0]).dtype, pd.CategoricalDtype) else ctx.ref(by[0])
                per = f"{s}.loc[{fit.code}].groupby({kcol})[{key}]"
                stat = f"{per}.{'agg(lambda v: v.mode().get(0, np.nan))' if method == 'mode' else method + '()'}"
                expr = f"{ref}.fillna({kref}.map({stat}))"
            else:
                expr = f"{ref}.fillna({rows}.{'mode().get(0, np.nan)' if method == 'mode' else method + '()'})"
        elif by:
            g = f"{grouping}[{key}]"
            if method in ("mean", "median"):
                expr = f'{ref}.fillna({g}.transform("{method}"))'
            elif method == "mode":
                expr = f"{ref}.fillna({g}.transform(lambda v: v.mode().get(0, np.nan)))"
            elif method in ("ffill", "bfill"):
                expr = f"{g}.{method}()"
            else:
                expr = f'{g}.transform(lambda v: v{cast}.interpolate(limit_area="inside"))'
        elif method in ("mean", "median"):
            expr = f"{ref}.fillna({ref}.{method}())"
        elif method == "mode":
            expr = f"{ref}.fillna({ref}.mode().get(0, np.nan))"
        elif method in ("ffill", "bfill"):
            expr = f"{ref}.{method}()"
        elif method == "interpolate":
            expr = f'{ref}{cast}.interpolate(limit_area="inside")'
        elif method == "zero":
            expr = f"{ref}.fillna(0)"
        else:
            text = ctx.get("value")
            if text is None:
                raise OpError("Enter the value to fill with.")
            text = text if isinstance(text, str) else str(text)
            if text == "" and ctx.kind(i) not in ("str", "object", "category"):
                raise OpError("Enter the value to fill with.")
            value = read(series, text, _locale(ctx))
            cast_to, _ = fit_dtype(series.dtype, [value])
            expr = f"{ref}.{cast_to + '.' if cast_to else ''}fillna({value_lit(value)})"
        if cast and expr.startswith(f"{ref}.fillna"):
            expr = expr.replace(f"{ref}.fillna", f"{ref}{cast}.fillna", 1)
        if ctx.get("flag"):
            flag = _fresh(ctx, f"{ctx.name(i)}_missing", used)
            flags.append((i, flag))
        filled.append((i, expr))
    if not filled:
        raise OpError("Nothing to fill: there are no matching columns with missing values.")
    if flags:
        plain = [f for i, f in flags if f == ctx.name(i) + "_missing"] if len(flags) == len(filled) else []
        if len(flags) >= 4 and len(plain) == len(flags) and all(isinstance(ctx.label(i), str) for i, _ in flags) and ctx.all_usable([i for i, _ in flags]):
            var = ctx.tmp("col")
            lines += [f"for {var} in {ctx.keys([i for i, _ in flags])}:", f'    {s}[{var} + "_missing"] = {s}[{var}].isna().astype(int)', f"del {var}"]
        else:
            lines += [f"{s}[{lit(f)}] = {ctx.col_expr(i)}.isna().astype(int)" for i, f in flags]
        notes.append(f"{_count(len(flags), 'column')} with 0/1 (1 = was blank) added before filling: {_shown([f for _, f in flags])}.")
    lines += [ctx.set_column(i, e) for i, e in filled]
    how = {"value": lit(ctx.get("value", "")), "zero": "0"}.get(method, method)
    for i, expr in filled:  # what stays blank
        series = ctx.series(i)
        after = _emulate(ctx, i, method, by, fit)
        if after is not None:
            left = int(after.isna().sum())
            if left:
                why = {"interpolate": "it lies before the first or after the last known value",
                       "ffill": "nothing known comes before it", "bfill": "nothing known comes after it"}.get(method, "its group has no known value" if by else "there is no value to take it from")
                notes.append(f"{short(ctx.name(i))}: {_count(left, 'row')} {'stays' if left == 1 else 'stay'} blank because {why}.")
    if method in ("mean", "median", "mode") and fit:
        notes.append(f"The {method} comes from the rows where {fit.text} only; it is used for all rows.")
    if by and holes and not fit:
        notes.append("Rows with a blank group form a group of their own.")
    title = f"Fill missing {'in ' + names(ctx, [i for i, _ in filled]) + ' ' if explicit else ''}with {how}"
    if by:
        title += f" per {names(ctx, by)}"
    if fit:
        title += f" (from {fit.text})"
    return Generated(title, "\n".join(lines), notice=" ".join(notes) or None)


def _emulate(ctx: Ctx, i: int, method: str, by: list[int], fit: Fit | None) -> pd.Series | None:
    """What is still blank after filling (worked out with pandas, to say it in the notice)."""
    series = ctx.series(i)
    try:
        keys = [ctx.series(b) for b in by]
        group = series.groupby(keys if len(keys) > 1 else keys[0], dropna=False) if by else None
        if method in ("mean", "median"):
            if fit and by:
                stat = ctx.series(by[0]).map(series[fit.mask].groupby(ctx.series(by[0])[fit.mask]).agg(method))
            elif by:
                stat = group.transform(method)
            else:
                stat = (series[fit.mask] if fit else series).agg(method)
            return series.fillna(stat)
        if method == "mode":
            if fit and by:
                bcol = ctx.series(by[0]).astype("object") if isinstance(ctx.series(by[0]).dtype, pd.CategoricalDtype) else ctx.series(by[0])
                stat = bcol.map(series[fit.mask].groupby(ctx.series(by[0])[fit.mask], dropna=False).agg(lambda v: v.mode().get(0, np.nan)))
                return series.fillna(stat)
            if by:
                return series.fillna(group.transform(lambda v: v.mode().get(0, np.nan)))
            src = series[fit.mask] if fit else series
            return series.fillna(src.mode().get(0, np.nan))
        if method in ("ffill", "bfill"):
            return getattr(group, method)() if by else getattr(series, method)()
        if method == "interpolate":
            if by:
                return group.transform(lambda v: v.interpolate(limit_area="inside"))
            return series.interpolate(limit_area="inside")
    except (TypeError, ValueError, KeyError):
        return None
    return None


# --------------------------------------------------------------------------------------------------
# sample_rows


@op("sample_rows")
def sample_rows(ctx: Ctx) -> Generated:
    """A random sample of the rows: n rows or a share of them (frac), also per group (by). The rows keep their order unless shuffle is true."""
    n_rows = len(ctx.df)
    n, frac = ctx.get("n"), ctx.get("frac")
    if (n is None) == (frac is None):
        raise OpError("Give either the number of rows (n) or a share of the rows (frac), not both.")
    if n is not None:
        n = ctx.num("n", minimum=1)
    else:
        if isinstance(frac, bool) or not isinstance(frac, (int, float)) or not 0 < frac <= 1:
            raise OpError('"frac" is a share between 0 and 1, like 0.1 for every tenth row.')
    seed = ctx.num("seed", 42, minimum=0)
    by = ctx.poss("by")
    shuffle = bool(ctx.get("shuffle", False))
    s = ctx.s
    if n is not None and n > n_rows and not by:
        raise OpError(f"The sheet has only {n_rows:,} rows, so a sample of {n:,} is not possible. Use a smaller number.")
    notes = []
    if by:
        holes = any(ctx.series(b).isna().any() for b in by)
        keys = [ctx.series(b) for b in by]
        sizes = ctx.series(by[0]).groupby(keys if len(keys) > 1 else keys[0], dropna=False, sort=False).size()  # (sort=False: a column of different kinds cannot be sorted)
        sizes = sizes[sizes > 0]
        arg = f"n={n}" if n is not None else f"frac={frac!r}"
        if n is not None and (sizes < n).any():
            small = sizes[sizes < n]
            raise OpError(f"{_count(len(small), 'group')} ({_shown(small.index.tolist())}) {'has' if len(small) == 1 else 'have'} fewer than {n:,} rows, so {n:,} per group is not possible. "
                          f"Use a share (frac) instead, or a smaller number.")
        grouper = ctx.key_arg(by)
        tail = f", dropna=False" if holes else ""
        if holes or any(ctx.kind(b) not in ("str", "int", "float", "bool", "date", "category") for b in by):  # groupby(...).sample cannot take a blank key: the number of the group of every row (blank keys are a group) does the grouping
            picked = f"pd.Series(np.arange(len({s}))).groupby({s}.groupby({grouper}, dropna=False, sort=False).ngroup().to_numpy()).sample({arg}, random_state={seed})"
            expr = f"{s}.iloc[{picked}].sample(frac=1, random_state={seed})" if shuffle else f"{s}.iloc[np.sort({picked})]"
        elif shuffle:
            expr = f"{s}.groupby({grouper}{tail}, group_keys=False).sample({arg}, random_state={seed}).sample(frac=1, random_state={seed})"
        else:
            expr = (f"{s}.iloc[np.sort(pd.Series(np.arange(len({s}))).groupby({ctx.col_expr(by[0])}.to_numpy(), dropna=False)"
                    f".sample({arg}, random_state={seed}))]") if len(by) == 1 else None
            if expr is None:
                expr = f"{s}.groupby({grouper}{tail}, group_keys=False).sample({arg}, random_state={seed})"
                notes.append("The rows come out grouped, not in their old order (set shuffle to mix them instead).")
        if frac is not None:
            empty = sizes[(sizes * frac).round() < 1]
            if len(empty):
                notes.append(f"No row of the small {'group' if len(empty) == 1 else 'groups'} {_shown(empty.index.tolist())} is in the sample.")
        kept = len(_run(ctx, f"{s} = {expr}"))
        label = f"Sample {n if n is not None else f'{frac:.0%}'} {'rows' if n is not None else 'of the rows'} per {names(ctx, by)}"
    else:
        if shuffle:
            expr = f"{s}.sample({'n=' + str(n) if n is not None else 'frac=' + repr(frac)}, random_state={seed})"
        else:
            size = str(n) if n is not None else f"round(len({s}) * {frac!r})"
            expr = f"{s}.iloc[np.sort(np.random.default_rng({seed}).choice(len({s}), {size}, replace=False))]"
        kept = len(_run(ctx, f"{s} = {expr}"))
        label = f"Sample {kept:,} of {n_rows:,} rows"
    into = ctx.get("into")
    if into:
        name = ctx.fresh(into)
        code, select = f"{name} = {expr}", name
    else:
        code, select = f"{s} = {expr}", None
    notes.insert(0, f"{kept:,} of {n_rows:,} rows kept ({kept / max(n_rows, 1):.1%}); the other {n_rows - kept:,} are {'in the original sheet' if into else 'removed from this sheet'}.")
    if not into:
        notes[0] = f"{kept:,} of {n_rows:,} rows kept ({kept / max(n_rows, 1):.1%}); the other {max(n_rows - kept, 0):,} are removed from this sheet."
    return Generated(label, code, select=select, notice=" ".join(notes))


# --------------------------------------------------------------------------------------------------
# relation


@op("relation")
def relation(ctx: Ctx) -> Generated:
    """How strongly every column goes with one target column, in a new sheet, strongest first. Numbers: the correlation (0 to 1, without sign).
    Text against a number: the correlation ratio (eta); text against a class: Cramer's V. Also how many cells are blank and whether the blank rows have another target."""
    t = ctx.pos("target")
    tkind = ctx.kind(t)
    if tkind in ("date", "timedelta", "other"):
        raise OpError(f'"{ctx.name(t)}" holds dates, so it cannot be a target here. Choose a number or a class column.')
    chosen = [i for i in ctx.poss("cols") if i != t] if ctx.get("cols") else [i for i in range(ctx.df.shape[1]) if i != t]
    if not chosen:
        raise OpError("There is no other column to compare with the target.")
    labels = [ctx.df.columns[i] for i in chosen]
    if len(set(labels)) < len(labels) or ctx.df.columns.tolist().count(ctx.label(t)) > 1:
        raise OpError("Two columns have the same name. Rename one of them first.")
    s, y = ctx.s, ctx.key(t)
    name = ctx.fresh(f"{s}_vs_{ctx.name(t)}")
    target_values = ctx.series(t)
    classes = target_values.nunique()
    numeric_target = tkind in (*NUMBERS, "bool")
    notes = []
    T = ctx.tmp
    target, rows, col, x, both, xs, ys, kind, strength, note, blank, hit, table, expected = (
        T(n) for n in ("target", "rows", "col", "x", "both", "xs", "ys", "kind", "strength", "note", "blank", "hit", "table", "expected"))
    if numeric_target:
        hit_code = target
    elif classes == 2:  # the share of the rarer class is the target mean
        counts = target_values.value_counts()
        positive = counts[counts > 0].index[-1]
        hit_code = f"({target} == {lit(positive)}).where({target}.notna())"
        notes.append(f"The target means are the share of rows with {ctx.name(t)} = {positive}.")
    else:
        hit_code = None
        notes.append(f"{ctx.name(t)} has {classes} classes, so no target mean is given.")
    every = len(chosen) == ctx.df.shape[1] - 1
    loop = f"{s}.columns.drop({y})" if every and not ctx.is_multi else ctx.keys(chosen)
    convert = ".astype(float)" if numeric_target else ""
    lines = [f"{target} = {ctx.ref(t)}{convert}", f"{rows} = []"]
    if not numeric_target:
        lines.append(f"{table} = {expected} = None")
    lines += [f"for {col} in {loop}:", f"    {x} = {s}[{col}]",
              f'    {kind} = "date" if {x}.dtype.kind == "M" else "number" if pd.api.types.is_numeric_dtype({x}) else "text"',
              f'    if {kind} == "date":', f"        {x} = ({x} - {x}.min()) / pd.Timedelta(days=1)",
              f'    if {kind} != "text":', f"        {x} = {x}.astype(float)",
              f"    {blank} = {x}.isna()", f"    {both} = ~{blank} & {target}.notna()", f"    {xs}, {ys} = {x}[{both}], {target}[{both}]",
              f'    {note} = ""',
              f"    if {xs}.nunique() < 2 or {ys}.nunique() < 2:", f'        {strength}, {note} = np.nan, "constant"']
    eta = lambda a, g: f'np.sqrt((({a}.groupby({g}.to_numpy(), sort=False).transform("mean") - {a}.mean()) ** 2).sum() / (({a} - {a}.mean()) ** 2).sum())'
    if numeric_target:
        lines += [f'    elif {kind} != "text":', f"        {strength} = abs({xs}.corr({ys}))"]
    else:
        lines += [f'    elif {kind} != "text":  # correlation ratio of the number by class', f"        {strength} = {eta(xs, ys)}"]
    lines += [f"    elif {xs}.nunique() > 0.5 * len({xs}):", f'        {strength}, {note} = np.nan, "almost every value is different"']
    if numeric_target:
        lines += ["    else:  # correlation ratio: the share of the spread of the target that the groups of the column explain",
                  f"        {strength} = {eta(ys, xs)}"]
    else:
        lines += ["    else:  # Cramer's V",
                  f"        {table} = pd.crosstab({xs}, {ys}).to_numpy()",
                  f"        {expected} = np.outer({table}.sum(1), {table}.sum(0)) / {table}.sum()",
                  f"        {strength} = np.sqrt((({table} - {expected}) ** 2 / {expected}).sum() / ({table}.sum() * (min({table}.shape) - 1)))"]
    lines += [f"    if {strength} > 0.95:", f'        {note} = "suspiciously strong"',
              f"    elif {blank}.mean() > 0.9:", f'        {note} = {note} or "almost all blank"']
    if hit_code:
        lines.insert(lines.index(f'    {note} = ""') + 1, f"    {hit} = {hit_code}")
        mb, mf = f"{hit}[{blank}].mean() if {blank}.any() else np.nan", f"{hit}[~{blank}].mean() if {blank}.any() else np.nan"
    else:
        mb = mf = "np.nan"
    lines += [f"    {rows}.append({{\"column\": {col}, \"kind\": {kind}, \"strength\": {strength}, \"blanks\": {blank}.sum(),",
              f"                 \"target_mean_blank\": {mb},", f"                 \"target_mean_filled\": {mf}, \"note\": {note}}})",
              f'{name} = pd.DataFrame({rows}).sort_values("strength", ascending=False, ignore_index=True)',
              f"del {target}, {rows}, {col}, {x}, {blank}, {both}, {xs}, {ys}, {kind}, {strength}, {note}" + (f", {hit}" if hit_code else "")
              + ("" if numeric_target else f", {table}, {expected}")]
    return Generated(f"How the columns of {s} relate to {ctx.name(t)}", "\n".join(lines), select=name, notice=" ".join(notes) or None)
