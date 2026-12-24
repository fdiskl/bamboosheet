"""Save data as .xlsx writes the file itself (xlsxsave) instead of running df.to_excel. Both must give the same file."""
import datetime
import decimal
import zipfile

import numpy as np
import openpyxl
import pandas as pd
import pytest

from bamboosheet import loaders, xlsxfast, xlsxsave
from bamboosheet.session import OpError, Session

pytestmark = [pytest.mark.skipif(not xlsxfast._works(), reason="this openpyxl cannot take rows as text (lxml is installed)"),
              pytest.mark.filterwarnings("ignore:Cell .* is marked as a date")]  # a date before 1900 is read back as an error: same in both files


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


# -- a broad frame, made from a seed

TEXTS = [" lead", "trail ", "  ", " nb", "x ", "tab\t", "\nnl", "ok", "a&b", "<tag>", "q\"'", "café 中", "r\rr", "+5", "-x", "@me", "plain",
         "emoji \U0001F600", "a" * 300, "1", "1.5", "True", "nan", "inf", "None", " nbsp", "x y", "&amp;", "]]>", "\x85"]
FORMULAS = ["=1+1", "=SUM(A1:A2)", "==", "=", "= x"]
ERRORS = ["#N/A", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#NULL!"]


def _gaps(r, n, p):
    return r.random(n) < p


def _times(r, n, unit):
    base = {"ns": 2 ** 62, "us": 2 ** 52, "ms": 2 ** 46, "s": 2 ** 36}[unit]
    raw = r.integers(-base, base, n)
    return raw


def column(r, n, kind, text_formulas):
    if kind == "int":
        return r.integers(-10 ** 6, 10 ** 6, n)
    if kind == "int32":
        return r.integers(-2 ** 31, 2 ** 31 - 1, n).astype("int32")
    if kind == "uint8":
        return r.integers(0, 255, n).astype("uint8")
    if kind == "bigint":
        return r.integers(-2 ** 62, 2 ** 62, n)
    if kind == "Int64":
        return pd.array(np.where(_gaps(r, n, .3), None, r.integers(-99, 99, n)), dtype="Int64")
    if kind == "float":
        return r.random(n) * 10.0 ** r.integers(-10, 12, n)
    if kind == "float_odd":
        return r.choice([0.1 + 0.2, 1e-20, 1e300, -0.0, 0.0, 123456789.123456789, np.inf, -np.inf, np.nan, 5e-324, 1 / 3, 2 ** 53 + 0.0, 1e16, 1e15 + .5], n)
    if kind == "float32":
        return (r.random(n) * 1000).astype("float32")
    if kind == "Float64":
        return pd.array(np.where(_gaps(r, n, .3), None, r.random(n)), dtype="Float64")
    if kind == "bool":
        return r.random(n) < .5
    if kind == "boolean":
        return pd.array(np.where(_gaps(r, n, .3), None, r.random(n) < .5), dtype="boolean")
    if kind == "str":
        return pd.Series(r.choice(TEXTS + (FORMULAS if text_formulas else []), n), dtype=object)
    if kind == "str_gap":
        return pd.Series(np.where(_gaps(r, n, .3), None, r.choice(TEXTS, n)), dtype=object)
    if kind == "str_plain":
        return pd.Series(r.choice(["a", "b", "c d", "Zürich"], n), dtype=object)
    if kind == "str_dtype":
        return pd.Series(np.where(_gaps(r, n, .2), None, r.choice(TEXTS, n)), dtype="str")
    if kind == "string":
        return pd.Series(np.where(_gaps(r, n, .2), None, r.choice(TEXTS, n)), dtype="string")
    if kind == "empty_text":
        return pd.Series(r.choice(["", "a", " "], n), dtype=object)
    if kind == "cat":
        return pd.Categorical(r.choice(["u", "v", " w"], n))
    if kind == "cat_int":
        return pd.Categorical(r.choice([3, 1, 2], n))
    if kind == "cat_gap":
        return pd.Categorical(np.where(_gaps(r, n, .3), None, r.choice(["u", "v"], n)))
    if kind.startswith("dt_"):
        unit = kind[3:]
        raw = _times(r, n, unit)
        a = raw.astype(f"datetime64[{unit}]")
        a[_gaps(r, n, .15)] = np.datetime64("NaT", unit)
        return pd.Series(a)
    if kind == "old_dt":  # around Excel's missing day, before 1900-03-01 and before 1900
        days = r.integers(-30000, 30000, n)
        a = np.datetime64("1900-02-01") + days.astype("timedelta64[D]") * (r.random(n) < .5) + r.integers(0, 86400 * 10 ** 6, n).astype("timedelta64[us]")
        return pd.Series(a.astype("datetime64[us]"))
    if kind == "date_only":
        return pd.Series(pd.to_datetime("2020-01-01") + pd.to_timedelta(r.integers(0, 2000, n), unit="D"))
    if kind == "all_nat":
        return pd.Series(pd.to_datetime([None] * n))
    if kind.startswith("td_"):
        unit = kind[3:]
        raw = _times(r, n, unit)
        a = raw.astype(f"timedelta64[{unit}]")
        a[_gaps(r, n, .15)] = np.timedelta64("NaT", unit)
        return pd.Series(a)
    if kind == "mixed":
        return pd.Series(r.choice(np.array([1, 2.5, "x", True, None, np.nan, " y", 10 ** 16, -3, "é", pd.NA, np.inf, "a<b"], dtype=object), n), dtype=object)
    if kind == "mixed_nums":
        return pd.Series(r.choice(np.array([1, 2.5, None, np.nan, 10 ** 17, -0.0], dtype=object), n), dtype=object)
    if kind == "empty":
        return pd.Series([None] * n, dtype=object)
    raise AssertionError(kind)


KINDS = ["int", "int32", "uint8", "bigint", "Int64", "float", "float_odd", "float32", "Float64", "bool", "boolean", "str", "str_gap",
         "str_plain", "str_dtype", "string", "empty_text", "cat", "cat_int", "cat_gap", "dt_ns", "dt_us", "dt_ms", "dt_s", "old_dt",
         "date_only", "all_nat", "td_ns", "td_us", "td_ms", "td_s", "mixed", "mixed_nums", "empty"]


def random_frame(seed, text_formulas=False):
    r = np.random.default_rng(seed)
    n = int(r.integers(1, 120))
    kinds = list(r.choice(KINDS, int(r.integers(1, 9))))
    data = {}
    names = []
    for j, k in enumerate(kinds):
        data[j] = column(r, n, k, text_formulas)
        names.append(r.choice(["a", "b", "same", "x y", "é", "a&b", "", "0", " pad ", "<n>", "col"]) if r.random() < .6 else f"{k}_{j}")
    df = pd.DataFrame(data)
    df.columns = names
    if r.random() < .15:
        df.columns = list(range(len(names)))
    what = r.integers(0, 8)
    if what == 1:
        df.index = pd.Index(r.integers(0, 9, n), name="id")
    elif what == 2:
        df.index = pd.Index(r.choice(TEXTS, n), name="key")
    elif what == 3:
        df.index = pd.date_range("2020-01-01", periods=n, freq="h", name="when")
    elif what == 4:
        df.index = pd.Index(r.random(n))
    elif what == 5:
        df = df.iloc[::-1]  # an unsorted int index without a name: row numbers only
    elif what == 6:
        df.index = pd.CategoricalIndex(r.choice(["p", "q"], n), name="grp")
    elif what == 7:
        df.index = pd.Index(r.choice(TEXTS, n))  # unnamed text index: written, without a label
    return df


def reference(tmp_path, df, name, text_formulas=None):
    """The file the app's own code gives, run as a script would (stock pandas and openpyxl)."""
    path = tmp_path / name
    code = loaders.save_code("df", df, path)
    exec(code, {"pd": pd, "df": df})
    return path


def parts(path):
    z = zipfile.ZipFile(path)
    return z.namelist(), {n: z.read(n) for n in z.namelist() if n != "docProps/core.xml"}


def cells(path):
    ws = openpyxl.load_workbook(path)["Sheet1"]
    return [[(c.value, c.data_type, c.number_format, c.font.b, c.style_id, c.alignment.horizontal) for c in row] for row in ws.iter_rows()]


def quick(tmp_path, df, name):
    path = tmp_path / name
    plain = loaders.row_numbers_only(df)
    ok = xlsxsave.save(df, path, index=not plain, text_formulas=loaders._has_formula_text(df))
    return ok, path


def assert_same_file(a, b):
    na, pa = parts(a)
    nb, pb = parts(b)
    assert na == nb
    for n in pa:
        assert pa[n] == pb[n], n
    assert cells(a) == cells(b)


@pytest.mark.parametrize("seed", [*range(12), *[pytest.param(i, marks=pytest.mark.full) for i in range(12, 120)]])
def test_random_frames_give_the_same_file(tmp_path, seed):
    df = random_frame(seed, text_formulas=seed % 3 == 0)
    want = reference(tmp_path, df, "old.xlsx")
    ok, got = quick(tmp_path, df, "new.xlsx")
    if not ok:
        pytest.skip("handled by pandas (a column the quick writer leaves to it)")  # counted below: most seeds must be quick
    assert_same_file(got, want)


@pytest.mark.full
def test_most_random_frames_are_written_quickly(tmp_path):
    done = 0
    for seed in range(120):
        df = random_frame(seed, text_formulas=seed % 3 == 0)
        done += quick(tmp_path, df, "x.xlsx")[0]
    assert done >= 100, done


def test_the_wide_frame_with_every_kind_is_quick_and_equal(tmp_path):
    r = np.random.default_rng(1)
    n = 500
    keep = [k for k in KINDS if k not in ()]
    df = pd.DataFrame({f"{k}": column(r, n, k, True) for k in keep})
    df.index = pd.Index(np.arange(n) * 3, name="row")
    want = reference(tmp_path, df, "old.xlsx")
    ok, got = quick(tmp_path, df, "new.xlsx")
    assert ok
    assert_same_file(got, want)


def test_chunks_do_not_change_the_file(tmp_path, monkeypatch):
    df = random_frame(7)
    ok, whole = quick(tmp_path, df, "a.xlsx")
    monkeypatch.setattr(xlsxsave, "CHUNK", 7)
    ok2, small = quick(tmp_path, df, "b.xlsx")
    assert ok and ok2
    assert parts(whole) == parts(small)


# -- what is left to pandas

LEFT = {
    "decimal": lambda n: pd.DataFrame({"a": [decimal.Decimal(i) for i in range(n)]}),
    "times of day": lambda n: pd.DataFrame({"a": [datetime.time(1, 2, i % 60) for i in range(n)]}),
    "date objects": lambda n: pd.DataFrame({"a": [datetime.date(2020, 1, 1 + i % 28) for i in range(n)]}),
    "error words": lambda n: pd.DataFrame({"a": ["#N/A"] * n}),
    "error word in a header": lambda n: pd.DataFrame({"#REF!": range(n)}),
    "control characters": lambda n: pd.DataFrame({"a": ["x\x01y"] * n}),
    "long text": lambda n: pd.DataFrame({"a": ["z" * 40000] * n}),
    "complex": lambda n: pd.DataFrame({"a": [1j] * n}),
    "periods": lambda n: pd.DataFrame({"a": pd.period_range("2020-01", periods=n, freq="M")}),
    "intervals": lambda n: pd.DataFrame({"a": pd.interval_range(0, n)}),
    "multi-level headers": lambda n: pd.DataFrame(np.ones((n, 2)), columns=pd.MultiIndex.from_tuples([("a", 1), ("a", 2)])),
    "multi-level index": lambda n: pd.DataFrame({"a": range(n)}, index=pd.MultiIndex.from_arrays([range(n), range(n)], names=["p", "q"])),
    "time zone": lambda n: pd.DataFrame({"a": pd.date_range("2020-01-01", periods=n, tz="UTC")}),
    "numpy numbers in an object column": lambda n: pd.DataFrame({"a": pd.Series([np.int64(i) for i in range(n)], dtype=object)}),
    "a timestamp in an object column": lambda n: pd.DataFrame({"a": pd.Series([pd.Timestamp("2020-01-01")] * n, dtype=object)}),
    "tuples as names": lambda n: pd.DataFrame({("a", "b"): range(n)}),
    "no rows": lambda n: pd.DataFrame({"a": []}),
    "no columns": lambda n: pd.DataFrame(index=range(n)),
}


@pytest.mark.parametrize("name", LEFT)
def test_what_it_does_not_handle_is_left_to_pandas(tmp_path, name):
    df = LEFT[name](5)
    ok, _ = quick(tmp_path, df, "x.xlsx")
    assert not ok


def test_a_formula_is_not_written_as_text_unless_the_code_says_so(tmp_path):
    df = pd.DataFrame({"a": ["=1+1", "x"]})
    assert not xlsxsave.save(df, tmp_path / "x.xlsx", index=False, text_formulas=False)
    ok = xlsxsave.save(df, tmp_path / "y.xlsx", index=False, text_formulas=True)
    assert ok and openpyxl.load_workbook(tmp_path / "y.xlsx")["Sheet1"]["A2"].data_type == "s"


def test_the_numbers_match_pandas_for_times_across_units_and_edges(tmp_path):
    r = np.random.default_rng(3)
    for unit in ("ns", "us", "ms", "s"):
        raw = r.integers(-2 ** 60 // {"ns": 1, "us": 1000, "ms": 10 ** 6, "s": 10 ** 9}[unit], 2 ** 60 // {"ns": 1, "us": 1000, "ms": 10 ** 6, "s": 10 ** 9}[unit], 3000)
        edge = np.array([-1, 0, 1, 999, 1000, 1001, 86399999999999, 86400000000000, -86400000000001])
        d = pd.DataFrame({"t": raw.astype(f"datetime64[{unit}]"), "d": raw.astype(f"timedelta64[{unit}]")})
        d = pd.concat([d, pd.DataFrame({"t": edge.astype("datetime64[ns]").astype(f"datetime64[{unit}]"), "d": edge.astype("timedelta64[ns]").astype(f"timedelta64[{unit}]")})], ignore_index=True)
        want = reference(tmp_path, d, "old.xlsx")
        ok, got = quick(tmp_path, d, "new.xlsx")
        assert ok
        assert_same_file(got, want)


# -- the session

def saved(tmp_path, df, name, monkeypatch, quickly):
    monkeypatch.setattr(xlsxfast, "enabled", quickly)
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"data": df})
    out = s.save_data("data", name)
    return s, out


def test_save_data_uses_the_quick_writer_and_records_plain_to_excel(tmp_path, monkeypatch):
    calls = []
    real = xlsxsave._write
    monkeypatch.setattr(xlsxsave, "_write", lambda *a, **k: calls.append(1) or real(*a, **k))
    df = random_frame(11)
    s, out = saved(tmp_path, df, "new.xlsx", monkeypatch, True)
    assert calls
    code = out["saves"][-1]["code"] if isinstance(out["saves"][-1], dict) else out["saves"][-1].code
    assert "to_excel(" in code and "xlsxsave" not in code and "bamboosheet" not in code
    s2, _ = saved(tmp_path, df, "old.xlsx", monkeypatch, False)
    assert_same_file(tmp_path / "new.xlsx", tmp_path / "old.xlsx")


@pytest.mark.parametrize("seed, formulas", [(5, True), (6, False), (9, False)])
def test_the_recorded_code_run_alone_gives_the_same_file(tmp_path, monkeypatch, seed, formulas):
    df = random_frame(seed, text_formulas=formulas)
    s, out = saved(tmp_path, df, "new.xlsx", monkeypatch, True)
    code = out["saves"][-1]["code"]
    assert "to_excel(" in code and "bamboosheet" not in code
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    exec(code, {"pd": pd, "data": df})  # what a script does, with stock pandas and openpyxl
    assert_same_file(tmp_path / "new.xlsx", elsewhere / "new.xlsx")


def test_a_frame_it_leaves_to_pandas_is_saved_by_the_code(tmp_path, monkeypatch):
    df = pd.DataFrame({"a": [decimal.Decimal(i) for i in range(5)], "b": range(5)})
    saved(tmp_path, df, "new.xlsx", monkeypatch, True)
    saved(tmp_path, df, "old.xlsx", monkeypatch, False)
    assert_same_file(tmp_path / "new.xlsx", tmp_path / "old.xlsx")


def test_a_failed_save_leaves_the_older_file_and_says_it_in_plain_words(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"data": pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}), "bad": pd.DataFrame({"a": ["fine", "x\x01y"]})})
    s.save_data("data", "keep.xlsx")
    before = (tmp_path / "keep.xlsx").read_bytes()
    with pytest.raises(OpError) as error:  # the quick writer leaves this one to the code, which fails
        s.save_data("bad", "keep.xlsx", overwrite=True)
    assert "Column" in str(error.value) or "cannot" in str(error.value)
    assert (tmp_path / "keep.xlsx").read_bytes() == before
    assert not list(tmp_path.glob(".bamboosheet-*"))


def test_when_the_quick_writer_fails_midway_the_code_writes_the_file(tmp_path, monkeypatch):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"data": pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})})

    def boom(df, handle, *a, **k):
        handle.write(b"half a file")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(xlsxsave, "_write", boom)
    s.save_data("data", "other.xlsx")
    assert openpyxl.load_workbook(tmp_path / "other.xlsx")["Sheet1"]["A2"].value == 1


def test_an_unwritable_folder_gives_the_same_words_as_before(tmp_path, monkeypatch):
    import os
    if os.geteuid() == 0:
        pytest.skip("root can write anywhere")
    folder = tmp_path / "ro"
    folder.mkdir()
    df = pd.DataFrame({"a": [1, 2]})
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"data": df})
    folder.chmod(0o500)
    try:
        with pytest.raises(OpError) as quick_error:
            s.save_data("data", str(folder / "x.xlsx"))
        monkeypatch.setattr(xlsxfast, "enabled", False)
        with pytest.raises(OpError) as slow_error:
            s.save_data("data", str(folder / "x.xlsx"))
    finally:
        folder.chmod(0o700)
    assert str(quick_error.value) == str(slow_error.value)


def test_stop_ends_a_quick_save_and_restores_the_older_file(tmp_path, monkeypatch):
    import threading
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"data": pd.DataFrame({"a": [1, 2]})})
    s.save_data("data", "keep.xlsx")
    before = (tmp_path / "keep.xlsx").read_bytes()
    s.add_frames({"big": pd.DataFrame(np.random.default_rng(0).random((400_000, 6)))})
    monkeypatch.setattr(xlsxsave, "CHUNK", 2000)
    result = []
    started = threading.Event()
    real = xlsxsave._rows

    def slow(*a, **k):
        for piece in real(*a, **k):
            started.set()
            yield piece

    monkeypatch.setattr(xlsxsave, "_rows", slow)

    def run():
        try:
            s.save_data("big", "keep.xlsx", overwrite=True)
        except Exception as e:
            result.append(e)

    t = threading.Thread(target=run)
    t.start()
    assert started.wait(30)
    assert s.stop()["stopped"]
    t.join(60)
    assert result and "Stopped" in str(result[0])
    assert (tmp_path / "keep.xlsx").read_bytes() == before


def test_the_check_on_a_small_frame_turns_it_off_when_the_files_differ(tmp_path, monkeypatch):
    monkeypatch.setattr(xlsxsave, "_ok", None)
    monkeypatch.setattr(xlsxsave, "_same_parts", lambda a, b: False)
    assert not xlsxsave.save(pd.DataFrame({"a": [1]}), tmp_path / "x.xlsx", index=False)
    monkeypatch.setattr(xlsxsave, "_ok", None)


def test_openpyxl_is_not_changed_by_it(tmp_path):
    import openpyxl.worksheet._writer as module
    from openpyxl.writer import excel
    own, writer = module.write_cell, excel.ExcelWriter
    assert quick(tmp_path, pd.DataFrame({"a": [1, 2]}), "x.xlsx")[0]
    assert module.write_cell is own and excel.ExcelWriter is writer
