"""Files: save a random sheet with the app, open it with the app, compare cell by cell (as the user sees values).

    python tests/fuzz/run.py --part files --seed 1 --n 200

A cell is "kept" when the reloaded value means the same as the original: same text for text, equal number for numbers (floats
exactly, ints exactly), same instant for dates, same bool. A blank stays blank. Differences are bucketed by
(format, source kind, what happened) and one example of each is printed.
"""
from __future__ import annotations

import collections, datetime as dt, math, os, random, shutil, tempfile, traceback
from pathlib import Path

import numpy as np
import pandas as pd

from bamboosheet.codegen import OpError
from bamboosheet.session import Session

CACHE = Path(os.environ.get("BS_FUZZ_DIR", Path.home() / ".cache" / "bamboosheet-fuzz"))

TEXTS = ["apple", "Apple", "a,b", 'say "hi"', "line1\nline2", " lead", "trail ", "", "007", "12", "1e5", "+1", "-", "NA", "null", "N/A", "TRUE",
         "true", "yes", "0x10", "12%", "1,200", "$5", "(3)", "2021-03-04", "03/04/2021", "é", "日本", "a;b", "tab\there", "'q", "=SUM(A1)", "@x", "1.0", "1.50", "00:30", "9999999999999999999"]


def col(rng, kind, n):
    if kind == "text":
        return pd.Series([rng.choice(TEXTS + [None]) for _ in range(n)], dtype="str")
    if kind == "numtext":  # text that looks like numbers: ids, zip codes, phone numbers
        return pd.Series([rng.choice(["007", "12", "00123", "1e5", "+1", "1.50", "0.10", "5", "-3", "1_000"]) for _ in range(n)], dtype="str")
    if kind == "int":
        return pd.Series([rng.choice([0, 1, -1, 12345678901, 2**53 + 1, 2**62 + 1, -(2**63)]) for _ in range(n)], dtype="int64")
    if kind == "Int64":
        return pd.Series([rng.choice([None, 1, 2**53 + 1, 2**62 + 1, -7]) for _ in range(n)], dtype="Int64")
    if kind == "float":
        return pd.Series([rng.choice([None, 0.0, -0.0, 1.5, 0.1 + 0.2, 1e-9, 1e21, 123456789.123456789, 1 / 3, 1e15 + 0.5, float("inf"), -2.25, 100.0]) for _ in range(n)], dtype="float64")
    if kind == "bool":
        return pd.Series([rng.choice([True, False, None]) for _ in range(n)], dtype="boolean")
    if kind == "date":
        return pd.Series([rng.choice([None, pd.Timestamp("2020-02-29"), pd.Timestamp("1999-12-31"), pd.Timestamp("2021-03-04 05:06:07"), pd.Timestamp("1850-01-01")]) for _ in range(n)]).astype("datetime64[ns]")
    if kind == "tzdate":
        return pd.Series([rng.choice([None, pd.Timestamp("2021-03-14 01:30", tz="UTC"), pd.Timestamp("2021-11-07 12:00", tz="UTC")]) for _ in range(n)]).astype("datetime64[ns, UTC]").dt.tz_convert("America/New_York")
    if kind == "dur":
        return pd.Series([rng.choice([None, pd.Timedelta(hours=5), pd.Timedelta(days=2, minutes=3)]) for _ in range(n)]).astype("timedelta64[ns]")
    if kind == "category":
        return pd.Series([rng.choice(["a", "b", None, "007"]) for _ in range(n)], dtype="category")
    raise ValueError(kind)


KINDS = ["text", "numtext", "int", "Int64", "float", "bool", "date", "tzdate", "dur", "category"]


def same(kind, o, r):
    """(kept?, how) for one original cell o (python value or None) and reloaded r."""
    ob, rb = pd.isna(o) is True, pd.isna(r) is True
    if ob or rb:
        return (ob and rb), ("blank became " + repr(r)) if rb is False and ob else ("value became blank" if rb and not ob else "")
    if kind in ("text", "numtext", "category"):
        return (str(r) == str(o)), f"{o!r} -> {r!r} ({type(r).__name__})"
    if kind in ("int", "Int64"):
        try:
            return (int(r) == int(o) and float(r) == float(o) and (isinstance(r, (int, np.integer)) or float(r).is_integer() and abs(int(o)) < 2**53)), f"{o} -> {r!r} ({type(r).__name__})"
        except (ValueError, TypeError):
            return False, f"{o} -> {r!r} ({type(r).__name__})"
    if kind == "float":
        try:
            return (float(r) == float(o) or (math.isnan(float(r)) and math.isnan(float(o)))) and not isinstance(r, str), f"{o!r} -> {r!r} ({type(r).__name__})"
        except (ValueError, TypeError):
            return False, f"{o!r} -> {r!r} ({type(r).__name__})"
    if kind == "bool":
        return (isinstance(r, (bool, np.bool_)) and bool(r) == bool(o)) or str(r).lower() == str(o).lower(), f"{o!r} -> {r!r} ({type(r).__name__})"
    if kind in ("date", "tzdate"):
        try:
            a, b = pd.Timestamp(o), pd.Timestamp(r)
            if (a.tzinfo is None) != (b.tzinfo is None):
                return False, f"{o} -> {r} (tz {'lost' if a.tzinfo else 'added'})"
            return a == b, f"{o} -> {r}"
        except Exception:
            return False, f"{o} -> {r!r} ({type(r).__name__})"
    if kind == "dur":
        try:
            return pd.Timedelta(r) == pd.Timedelta(o), f"{o} -> {r!r} ({type(r).__name__})"
        except Exception:
            return False, f"{o} -> {r!r} ({type(r).__name__})"
    return True, ""


def roundtrip(rng, ext, folder, options=None):
    n = rng.choice([1, 3, 6, 12])
    kinds = rng.sample(KINDS, rng.randint(1, 4))
    if ext == ".xlsx": kinds = [k for k in kinds if k != "tzdate"] or ["int"]
    df = pd.DataFrame({f"c{i}_{k}": col(rng, k, n) for i, k in enumerate(kinds)})
    p = folder / f"f{rng.randrange(10**6)}{ext}"
    s = Session(cwd=folder, autosave=False)
    s.add_frames({"t": df})
    try:
        s.save_data("t", str(p), options=options)
    except OpError as e:
        return [("refused", ext, "-", str(e)[:80], None)]
    s2 = Session(cwd=folder, autosave=False)
    try:
        s2.open(str(p), options={"all": True} if False else None)
    except OpError as e:
        return [("open refused", ext, "-", str(e)[:100], None)]
    name = list(s2.frames())[0]
    back = s2[name]
    out = []
    if list(back.columns) != list(df.columns):
        return [("columns changed", ext, "-", f"{list(df.columns)} -> {list(back.columns)}", None)]
    if len(back) != len(df):
        return [("rows changed", ext, "-", f"{len(df)} -> {len(back)}", None)]
    for c, k in zip(df.columns, kinds):
        bad = []
        for i in range(n):
            ok, how = same(k, df[c].iat[i], back[c].iat[i])
            if not ok: bad.append(how)
        if bad:
            out.append(("cell changed", ext, k, bad[0][:140], f"{df[c].dtype} -> {back[c].dtype}"))
        elif k not in ("category",) and str(df[c].dtype) != str(back[c].dtype) and ext in (".parquet",):
            out.append(("type changed", ext, k, f"{df[c].dtype} -> {back[c].dtype}", None))
    return out


def run(seed, n, only=None):
    seen = collections.defaultdict(list)
    work = Path(tempfile.mkdtemp(prefix="files", dir=CACHE / "t"))
    cases = 0
    for sd in range(seed, seed + n):
        rng = random.Random(f"files{sd}")
        for ext, opt in ((".csv", None), (".csv", {"sep": ";", "decimal": ",", "encoding": "utf-8-sig"}), (".xlsx", None), (".parquet", None), (".json", None)):
            if only and only != ext.strip("."): continue
            cases += 1
            try:
                res = roundtrip(rng, ext, work, opt)
            except Exception:
                res = [("CRASH", ext, "-", traceback.format_exc(limit=-3).strip().splitlines()[-1][:160], None)]
            for what, e, kind, how, dtypes in res:
                tag = (what, e + (" EU" if opt else ""), kind, how.split(" ->")[0][:0] + (how[:30] if what in ("refused", "open refused", "CRASH") else ""))
                seen[tag].append((sd, how, dtypes))
    shutil.rmtree(work, ignore_errors=True)
    print(f"files: {cases} round trips")
    for tag, v in sorted(seen.items()):
        print(f"  {len(v):3d}x {tag[0]} [{tag[1]}] kind={tag[2]}  e.g. seed {v[0][0]}: {v[0][1]}" + (f"  ({v[0][2]})" if v[0][2] else ""))
    return len(seen)


# ------------------------------------------------------------------ big text files read from disk

def disk_case(sd, work):
    import csv as _csv, io as _io, time
    from bamboosheet import disk, grid, loaders
    rng = random.Random(f"disk{sd}")
    ncols = rng.randint(1, 6); nrows = rng.choice([150, 400, 900, 2000])
    sep = rng.choice([",", ",", ";", "\t", "|"]); nl = rng.choice(["\n", "\n", "\r\n"])
    pool = ["x", "plain", "a,b", 'say "hi"', "two\nlines", "ünï", "日本語", "", "a;b", "tab\there", " sp ", "12", "3.5", "2021-05-06", "'", "ąčę"]
    def cell(c):
        k = (c + sd) % 4
        if k == 0: return rng.choice(pool)
        if k == 1: return rng.randint(-5, 10**rng.randint(1, 9))
        if k == 2: return rng.choice(["", round(rng.random() * 100, rng.randint(0, 6))])
        return f"2024-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
    out = _io.StringIO(); w = _csv.writer(out, delimiter=sep, lineterminator=nl)
    w.writerow([f"h{i}" for i in range(ncols)])
    for r in range(nrows):
        w.writerow([cell(c) for c in range(ncols)])
        if rng.random() < 0.01: out.write(nl)  # an empty line
    text = out.getvalue()
    if rng.random() < .3: text = text[:-len(nl)]
    enc = rng.choice(["utf-8", "utf-8", "utf-8-sig", "cp1257"])
    if enc == "cp1257": text = text.replace("ünï", "ąčę").replace("日本語", "žš")
    p = work / f"d{sd}.{'tsv' if sep == chr(9) else 'csv'}"
    p.write_bytes(text.encode(enc))
    # lowered thresholds and odd block sizes
    saved = (loaders.BIG_TEXT, loaders.FIRST_BYTES, disk.BLOCK, disk.TARGET, disk.MAX_STRIDE, disk.WIDE, disk.HEAD)
    loaders.BIG_TEXT = min(rng.choice([1000, 5000, 20000]), p.stat().st_size // 3); loaders.FIRST_BYTES = rng.choice([400, 1500, 4000])
    disk.BLOCK = rng.choice([300, 1000, 4093, 8192]); disk.TARGET = rng.choice([200, 1000, 5000]); disk.MAX_STRIDE = rng.choice([1, 7, 4096])
    disk.WIDE = rng.choice([10, 8000]); disk.HEAD = rng.choice([2000, 1 << 20])
    problems = []
    try:
        s = Session(autosave=False)
        try:
            st = s.open(str(p), options=({"encoding": enc} if enc == "cp1257" else None))
        except OpError as e:
            return [("open refused", str(e)[:100])]
        name = st["sheets"][0]["name"]
        loaded = st["sheets"][0]["rows"]
        full = None
        try:
            args, after, _ = loaders._text_settings(p, p.suffix, {"encoding": enc} if enc == "cp1257" else {})
            full = loaders._after_do(pd.read_csv(p, **args), after)
        except Exception as e:
            return [("reference read failed", str(e)[:100])]
        for _ in range(300):
            d = s.disk(name)
            if not d.get("available"):
                return [("not from disk", f"{d.get('why')} (loaded {loaded} of {len(full)}, {p.stat().st_size} bytes)")]
            if d["done"]: break
            time.sleep(0.02)
        else:
            return [("index did not finish", "")]
        if d["rows"] != len(full):
            problems.append(("row count", f"disk says {d['rows']}, pandas {len(full)} ({sep!r} {nl!r} {enc})"))
        if loaded < len(full):
            for _ in range(6):
                a = rng.randrange(loaded, len(full)); b = min(len(full), a + rng.choice([1, 5, 40]))
                c0 = rng.randrange(0, ncols); c1 = min(ncols, c0 + rng.randint(1, 3))
                try:
                    got = s.disk_rows(name, a, b, c0, c1)
                except Exception as e:
                    problems.append(("disk_rows raised", f"{type(e).__name__}: {str(e)[:80]}")); continue
                want = grid.rows(full, a, b - a, c0, c1)
                if got["rows"] != want["rows"] or got["index"] != want["index"]:
                    bad = next((i for i, (x, y) in enumerate(zip(got["rows"], want["rows"])) if x != y), None)
                    problems.append(("disk_rows differ", f"rows {a}-{b} cols {c0}-{c1} ({sep!r} {nl!r} {enc}); first bad {bad}: {got['rows'][bad] if bad is not None else got['index'][:3]} vs {want['rows'][bad] if bad is not None else want['index'][:3]}"))
                    break
            for text in rng.sample(["x", "ünï", "two\nlines", "say \"hi\"", "a,b", "5", "2024-0", "ąč"], 3):
                low = text.lower()
                want = [(r, c) for r in range(loaded, len(full)) for c in range(full.shape[1]) if not pd.isna(full.iat[r, c]) and low in str(full.iat[r, c]).lower()]
                got, row, col = [], None, None
                for _ in range(len(want) + 3):
                    h = s.disk_find(name, text, from_row=row, col=col)
                    if not h["found"]: break
                    got.append((h["row"], h["col"])); row, col = h["row"], h["col"]
                if got != want:
                    problems.append(("disk_find differs", f"{text!r}: found {len(got)} want {len(want)}; first diff {next(((g, w) for g, w in zip(got, want) if g != w), (got[:1], want[:1]))} ({sep!r} {nl!r} {enc})"))
        if loaded < len(full):  # charts of the whole file read their columns from disk: the same numbers as pandas
            for _ in range(2):
                cols = rng.sample(range(ncols), min(ncols, rng.randint(1, 3)))
                params = {"sheet": name, "kind": "line", "x": cols[0], "y": cols[1:2] or [cols[0]], "from_file": True}
                try:
                    data = s._file_data(params)
                except Exception as e:
                    problems.append(("whole-file chart raised", f"{type(e).__name__}: {str(e)[:100]}")); continue
                fr = data.frames[f"{name}_all"]
                if len(fr) != len(full):
                    problems.append(("whole-file chart rows", f"{len(fr)} rows read, file has {len(full)}")); continue
                for c in dict.fromkeys(cols[:2]):
                    a, b = fr[full.columns[c]].reset_index(drop=True), full.iloc[:, c].reset_index(drop=True)
                    same_ = (a.isna() == b.isna()).all() and all((x == y) or (str(x) == str(y)) or (isinstance(x, float) and isinstance(y, float) and abs(x - y) <= 1e-9 * max(1, abs(y))) for x, y in zip(a[a.notna()], b[b.notna()]))
                    if not same_:
                        bad = next(i for i in range(len(a)) if not (pd.isna(a[i]) and pd.isna(b[i])) and str(a[i]) != str(b[i]) and not (not pd.isna(a[i]) and not pd.isna(b[i]) and isinstance(a[i], (int, float, np.number)) and isinstance(b[i], (int, float, np.number)) and abs(a[i] - b[i]) <= 1e-9 * max(1, abs(b[i]))))
                        problems.append(("whole-file chart values", f"col {c}: row {bad} got {a[bad]!r} pandas {b[bad]!r} ({sep!r} {nl!r} {enc})"))
        s.stop()
    finally:
        (loaders.BIG_TEXT, loaders.FIRST_BYTES, disk.BLOCK, disk.TARGET, disk.MAX_STRIDE, disk.WIDE, disk.HEAD) = saved
        p.unlink(missing_ok=True)
    return problems


def run_disk(seed, n):
    work = Path(tempfile.mkdtemp(prefix="disk", dir=CACHE / "t"))
    seen = collections.defaultdict(list)
    for sd in range(seed, seed + n):
        try:
            res = disk_case(sd, work)
        except Exception:
            res = [("CRASH", traceback.format_exc(limit=-3).strip().splitlines()[-1][:160])]
        for what, how in res:
            seen[what].append((sd, how))
    shutil.rmtree(work, ignore_errors=True)
    print(f"disk: {n} random files (thresholds and blocks lowered)")
    for what, v in seen.items():
        print(f"  {len(v):3d}x {what}  seeds {[x[0] for x in v][:8]}  e.g. seed {v[0][0]}: {v[0][1]}")
    return len(seen)


_run_files = run


def run(seed, n, only=None):
    if only == "disk":
        return run_disk(seed, n)
    r = _run_files(seed, n, only)
    return r + (run_disk(seed, max(1, n // 3)) if not only else 0)


# ------------------------------------------------------------------ replace_source on a changed file

def source_case(sd, work):
    import run as fuzz
    rng = random.Random(f"src{sd}")
    n = rng.choice([3, 8, 20])
    A = pd.DataFrame({"id": range(n), "name": [rng.choice(["a", "b", "c", None]) for _ in range(n)], "amt": [rng.choice([1.5, 2, None, -3, 10]) for _ in range(n)],
                      "when": [f"2021-0{rng.randint(1, 9)}-1{rng.randint(0, 9)}" for _ in range(n)]})
    pa = work / f"a{sd}.csv"; A.to_csv(pa, index=False)
    s = Session(cwd=work, autosave=False); s.open(str(pa))
    nm = list(s.frames())[0]; ops_done = []
    for _ in range(rng.randint(2, 6)):
        fr = s.frames(); g = fuzz.gen_op(rng, fr, rng.choice(list(fr)))
        if not g: continue
        try: s.add_op(*g); ops_done.append(g[0])
        except OpError: pass
        except Exception: return [("op crashed (not the point of this test)", g[0])]
    B = A.copy()
    how = rng.choice(["more rows", "fewer rows", "shuffled", "reordered columns", "value types", "all blank column", "extra column", "dropped column", "renamed column", "same"])
    if how == "more rows": B = pd.concat([B, B.iloc[:3].assign(id=[100, 101, 102])], ignore_index=True)
    elif how == "fewer rows": B = B.iloc[: max(1, n // 2)]
    elif how == "shuffled": B = B.sample(frac=1, random_state=sd)
    elif how == "reordered columns": B = B[["amt", "when", "id", "name"]]
    elif how == "value types": B["amt"] = ["n/a"] + list(B["amt"].iloc[1:])
    elif how == "all blank column": B["name"] = None
    elif how == "extra column": B.insert(1, "extra", 5)
    elif how == "dropped column": B = B.drop(columns=["when"])
    elif how == "renamed column": B = B.rename(columns={"amt": "amount"})
    pb = work / f"b{sd}.csv"; B.to_csv(pb, index=False)
    sid = s.state()["steps"][0]["id"]
    before = s.script(); frames_before = {k: v.copy() for k, v in s.frames().items()}
    # expected: the script with the new file name, run fresh
    want, err = None, None
    try:
        from run import run_script
        want = run_script(before.replace(pa.name, pb.name), work)
    except BaseException as e:
        err = f"{type(e).__name__}: {str(e)[:100]}"
    try:
        s.replace_source(sid, str(pb))
    except OpError as e:
        if want is not None and not err:
            return [("replace_source refused but the script runs", f"{how}: {str(e)[:140]}")]
        if s.script() != before:
            return [("refused replace_source changed the document", how)]
        return []
    except Exception as e:
        return [("replace_source crashed", f"{how}: {type(e).__name__}: {str(e)[:120]}")]
    got = {k: v for k, v in s.frames().items()}
    if want is None:  # the old load line with a new name does not fit the new file (it names a dropped column): the load step is made again, so check the script it made
        try:
            want = run_script(s.script(), work)
        except BaseException as e:
            return [("replace_source succeeded but the script fails", f"{how}: script says {type(e).__name__}: {str(e)[:100]}")]
    d = fuzz.diff_frames(got, {k: v for k, v in want.items() if k in got} | ({} if set(want) >= set(got) else {}), "")
    out = []
    if d: out.append(("replace_source differs from the script run on the new file", f"{how}: {d[:200]}"))
    s.undo()
    d = fuzz.diff_frames(s.frames(), frames_before, "")
    if d: out.append(("undo of replace_source does not give the old frames", f"{how}: {d[:200]}"))
    return out


def run_source(seed, n):
    work = Path(tempfile.mkdtemp(prefix="src", dir=CACHE / "t"))
    seen = collections.defaultdict(list)
    for sd in range(seed, seed + n):
        try: res = source_case(sd, work)
        except Exception: res = [("CRASH", traceback.format_exc(limit=-3).strip().splitlines()[-1][:160])]
        for what, how in res: seen[what].append((sd, how))
    shutil.rmtree(work, ignore_errors=True)
    print(f"replace_source: {n} cases")
    for what, v in seen.items(): print(f"  {len(v):3d}x {what}  seeds {[x[0] for x in v][:8]}  e.g. seed {v[0][0]}: {v[0][1]}")
    return len(seen)


_run_with_disk = run


def run(seed, n, only=None):
    if only == "source": return run_source(seed, n)
    return _run_with_disk(seed, n, only) + (run_source(seed, max(1, n)) if not only else 0)
