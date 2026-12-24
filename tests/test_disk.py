"""Big files looked at from disk: the line index, pages of rows read with a seek, loading more, finding text."""

import csv
import io
import threading
import time

import numpy as np
import pandas as pd
import pytest

from bamboosheet import disk, grid, loaders
from bamboosheet.session import Session


def _rows(n=1500):
    out = []
    for i in range(1, n + 1):
        out.append([f"{i:05d}", f"n{i}" if i % 7 else "",
                    f'say "hi" {i}' if i % 5 == 0 else f"a,b {i}" if i % 3 == 0 else f"line\nbreak {i}" if i % 11 == 0 else "x",
                    f"{i * 1.37:.3f}" if i % 13 else "", f"2024-{1 + i % 12:02d}-{1 + i % 28:02d}", str(i), "ä€ž" if i % 9 == 0 else "plain"])
    return out


def _text(nl="\n", bom=False, last_nl=True, sep=",", n=1500):
    out = io.StringIO()
    w = csv.writer(out, delimiter=sep, lineterminator=nl)
    w.writerow(["code", "name", "text", "val", "date", "int", "uni"])
    w.writerows(_rows(n))
    t = out.getvalue()
    if not last_nl:
        t = t[:-len(nl)]
    return ("﻿" if bom else "") + t


CASES = {
    "plain": (_text(), "utf-8"),
    "crlf": (_text("\r\n"), "utf-8"),
    "no_last_newline": (_text(last_nl=False), "utf-8"),
    "bom": (_text(bom=True), "utf-8"),
    "semicolon": (_text(sep=";"), "utf-8"),
    "tab": (_text(sep="\t"), "utf-8"),
    "cp1257": (_text().replace("ä€ž", "ąčę"), "cp1257"),
    "blank_lines": (_text().replace("\n00010,", "\n\n00010,").replace("\n00020,", "\r\n\r\n00020,"), "utf-8"),
}


def _open(path, enc, stride=None, block=None, monkeypatch=None):
    opts = {"nrows": 100, **({"encoding": enc} if enc != "utf-8" else {})}
    plan = loaders.disk_plan(path, None, opts)
    loaded = loaders._after_do(pd.read_csv(path, **plan["args"]), plan["after"])
    if block and monkeypatch:
        monkeypatch.setattr(disk, "BLOCK", block)
    d = disk.TextDisk(path, plan, list(loaded.columns), list(loaded.dtypes), stride=stride)
    assert d.wait(20)
    args, after, _ = loaders._text_settings(path, path.suffix, {k: v for k, v in opts.items() if k != "nrows"})
    full = loaders._after_do(pd.read_csv(path, **args), after)
    return d, full


# main: every kind of file once, and two of them with small blocks; full: the whole matrix
PAGES = [pytest.param(name, stride, block, id=f"{name}-{stride}-{block}",
                      marks=[] if stride is None or (stride == 7 and name in ("crlf", "cp1257")) else pytest.mark.full)
         for name in CASES for stride, block in [(None, None), (7, 1000), (1, 4093)]]


@pytest.mark.parametrize("name,stride,block", PAGES)
def test_pages_are_the_cells_of_a_normal_load(tmp_path, monkeypatch, name, stride, block):
    text, enc = CASES[name]
    p = tmp_path / ("f.tsv" if name == "tab" else "f.csv")
    p.write_bytes(text.encode(enc))
    d, full = _open(p, enc, stride, block, monkeypatch)
    assert d.n == len(full) == 1500  # quoted line breaks and empty lines do not make rows
    for s in range(0, len(full), 400):
        got, want = d.cells(s, s + 400, None, None), grid.rows(full, s, 400)
        assert got["index"] == want["index"] and got["rows"] == want["rows"], (name, s)
    rng = np.random.default_rng(3)
    for _ in range(20):
        s, c0 = int(rng.integers(0, 1500)), int(rng.integers(0, 6))
        got, want = d.cells(s, s + 37, c0, c0 + 2), grid.rows(full, s, 37, c0, c0 + 2)
        assert got["rows"] == want["rows"] and got["c0"] == c0 and got["c1"] == c0 + 2
    d.close()


def test_codes_with_leading_zeros_and_dates_keep_their_kind(tmp_path):
    p = tmp_path / "f.csv"
    p.write_bytes(CASES["plain"][0].encode())
    d, full = _open(p, "utf-8")
    row = d.cells(1200, 1201, None, None)["rows"][0]
    assert row[0] == "01201" and row[4] == "2024-02-" + f"{1 + 1201 % 28:02d}" and row[5] == 1201
    d.close()


def test_the_index_stops_when_closed(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("a,b\n" + "1,2\n" * 20_000)
    plan = loaders.disk_plan(p, None, {"nrows": 10})
    d = disk.TextDisk(p, plan, ["a", "b"], [np.dtype("int64")] * 2, autostart=False)
    d.stop.set()
    d._thread.start()
    d._thread.join(5)
    assert not d._thread.is_alive() and not d.done


def _big(tmp_path, monkeypatch, n=3000, name="big.csv", extra=""):
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    p = tmp_path / name
    p.write_text("id,val,name,when\n" + "".join(f"{i},{i * 0.5},n{i % 9},2024-01-{1 + i % 28:02d}\n" for i in range(n)) + extra)
    s = Session(autosave=False)
    st = s.open(str(p))
    return s, st, p


def _wait(s, sheet):
    for _ in range(200):
        d = s.disk(sheet)
        if d["done"]:
            return d
        time.sleep(0.05)
    raise AssertionError("the index did not finish")


def test_a_big_file_opens_with_its_first_rows_only(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch)
    sheet = st["sheets"][0]
    assert 50 <= sheet["rows"] < 3000
    assert "nrows=" in st["steps"][-1]["code"] and st["steps"][-1]["params"]["options"]["nrows"] == sheet["rows"]
    d = _wait(s, sheet["name"])
    assert d["rows"] == 3000 and d["rows_known"] == 3000 and d["loaded"] == sheet["rows"] and d["bytes"] == p.stat().st_size
    assert d["available"] and not d["changed"] and d["seconds"] >= 0


def test_disk_rows_equal_loaded_rows_cell_by_cell(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch)
    name = st["sheets"][0]["name"]
    _wait(s, name)
    full = pd.read_csv(p, parse_dates=["when"])
    for start in (0, 40, st["sheets"][0]["rows"] - 1, 1000, 2990):
        got = s.disk_rows(name, start, start + 25, 0, 4)
        want = grid.rows(full, start, 25)
        assert got["rows"] == want["rows"][:len(got["rows"])] and got["index"] == want["index"][:len(got["rows"])], start
        assert got["c0"] == 0 and got["c1"] == 4 and got["start"] == start
    last = s.disk_rows(name, 2990, 3100)
    assert last["index"][-1] == "2999" and len(last["rows"]) == 10  # clipped to the file


def test_rows_beyond_the_loaded_ones_only_while_the_load_is_the_only_step(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch)
    name = st["sheets"][0]["name"]
    _wait(s, name)
    s.add_op("sort", name, {"by": [{"col": 0, "ascending": False}]}) if False else s.add_code(f'{name}["twice"] = {name}["val"] * 2')
    d = s.disk(name)
    assert d["available"] is False and "only step" in d["why"]
    with pytest.raises(Exception):
        s.disk_rows(name, 100, 110)
    s.undo()
    assert s.disk(name)["available"] is True


def test_load_all_runs_the_later_steps_again(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch)
    name = st["sheets"][0]["name"]
    s.add_code(f'{name}["twice"] = {name}["val"] * 2')
    few = s.state()["sheets"][0]["rows"]
    out = s.load_more(name, all=True, force=True)
    sheet = out["sheets"][0]
    assert few < 3000 == sheet["rows"] and "nrows" not in out["steps"][0]["code"]
    assert "twice" in [c["name"] for c in sheet["columns"]]
    assert s.disk(name)["available"] is False


def test_load_more_rows_keeps_head_rows_and_chooses_every_nth(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch)
    name = st["sheets"][0]["name"]
    out = s.load_more(name, rows={"from": 1000, "to": 1100}, keep_rows=3, force=True)
    code = out["steps"][0]["code"]
    assert "*range(" in code and out["sheets"][0]["rows"] == 103
    ids = [r[0] for r in s.rows(name, 0, 200)["rows"]]
    assert ids[:3] == [0, 1, 2] and ids[3] == 1000 and ids[-1] == 1099
    out = s.load_more(name, rows={"every": 100, "from": 50, "to": 1000}, keep_rows=2, force=True)
    ids = [r[0] for r in s.rows(name, 0, 200)["rows"]]
    assert ids == [0, 1, 50, 150, 250, 350, 450, 550, 650, 750, 850, 950] and "chunksize" in out["steps"][0]["code"]
    out = s.load_more(name, rows={"where": {"col": "val", "op": ">", "value": 1480}}, keep_rows=1, force=True)
    ids = [r[0] for r in s.rows(name, 0, 2000)["rows"]]
    assert ids[0] == 0 and ids[1:] == list(range(2961, 3000))
    assert s.disk(name)["available"] is False


def test_load_more_says_what_it_would_take_without_loading(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch)
    name = st["sheets"][0]["name"]
    before = s.state()["rev"]
    est = s.load_more(name, rows={"from": 0, "to": 1500}, estimate=True)
    assert est["rows"] == 1500 and est["estimate_gb"] > 0 and est["exact"] and s.state()["rev"] == before
    assert s.load_more(name, rows={"where": {"col": "val", "op": ">", "value": 5}}, estimate=True)["exact"] is False
    from bamboosheet.codegen import OpError
    with pytest.raises(OpError):
        s.load_more(name, rows={"where": {"col": "nope", "op": ">", "value": 5}}, force=True)


def test_find_reads_the_rest_of_the_file_and_can_be_stopped(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch, extra="9999,1.5,needle here,2024-01-01\n")
    name = st["sheets"][0]["name"]
    _wait(s, name)
    hit = s.disk_find(name, "NEEDLE")
    assert hit["found"] and hit["row"] == 3000 and hit["col"] == 2
    assert s.disk_find(name, "no such text")["found"] is False
    again = s.disk_find(name, "n5", from_row=2000, col=2)  # after a given cell
    assert again["found"] and again["row"] >= 2000
    s.stop()


def _brute(frame, loaded, text):
    """Every (row, col) after the loaded rows whose text holds `text`, as the cells say it."""
    low = text.lower()
    return [(r, c) for r in range(loaded, len(frame)) for c in range(frame.shape[1]) if low in str(frame.iat[r, c]).lower() and not pd.isna(frame.iat[r, c])]


def _all_hits(s, name, text, **kw):
    out, row, col = [], None, None
    while True:
        hit = s.disk_find(name, text, from_row=row, col=col, **kw)
        if not hit["found"]:
            return out, hit
        out.append((hit["row"], hit["col"]))
        row, col = hit["row"], hit["col"]


@pytest.mark.parametrize("enc,n", [("utf-8", 1400), pytest.param("cp1257", 1400, marks=pytest.mark.full)])
def test_disk_find_agrees_with_a_brute_force_search_of_quoted_and_encoded_cells(tmp_path, monkeypatch, enc, n):
    lines = ["id,note,city,other"]
    spike = n * 5 // 6
    for i in range(n):
        note = f'"say ""hi"", {i}"' if i % 5 == 0 else f'"two\nlines {i}"' if i % 11 == 0 else f"n{i % 9}"
        city = "Ąžuolas Čiurlionis" if i % 13 == 0 else "Vilnius" if i % 7 == 0 else "x"
        lines.append(f"{i},{note},{city},{'SPIKE-EVENT' if i == spike else 'a;b'}")
    p = tmp_path / "q.csv"
    p.write_bytes(("\n".join(lines) + "\n").encode(enc))
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    s = Session(autosave=False)
    name = s.open(str(p), options={"encoding": enc} if enc != "utf-8" else None)["sheets"][0]["name"]
    d = _wait(s, name)
    loaded = d["loaded"]
    assert loaded < n // 3
    frame = pd.read_csv(p, encoding=enc, dtype=str)
    for text in ("spike-event", 'say "hi", 12', "lines 4", "ČIURL", "vilnius", "ąžuolas čiurlionis", "a;b", "two\nlines 4"):
        want = _brute(frame, loaded, text)
        assert want, text  # every needle is somewhere after the loaded rows
        got, end = _all_hits(s, name, text)
        assert got == want, text
        assert end["done"] is True and end["found"] is False
    for text in ("lines 4", "ąžuolas čiurlionis", "n5"):  # and backwards from the end, ending at the loaded rows
        got, end = _all_hits(s, name, text, direction=-1)
        assert got == _brute(frame, loaded, text)[::-1] and end["done"] is True, text
    assert s.disk_find(name, "vilnius", from_row=loaded, direction=-1)["found"] is False
    assert s.disk_find(name, "")["found"] is False


def test_find_on_a_file_from_disk_says_it_looked_at_the_loaded_rows_only(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch, extra="9999,1.5,needle here,2024-01-01\n")
    name = st["sheets"][0]["name"]
    d = _wait(s, name)
    out = s.find(name, "needle here")
    assert out["total"] == 0 and out["partial"] == {"searched": d["loaded"], "rows": 3001, "from_disk": True}
    assert s.disk_find(name, "needle here")["row"] == 3000
    inside = s.find(name, "n5")
    assert inside["total"] > 0 and inside["partial"]["searched"] == d["loaded"]
    assert "partial" not in s.find(name, "")  # nothing asked, nothing to say


def test_disk_find_can_be_stopped_and_a_newer_search_takes_over(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch, n=20_000)
    name = st["sheets"][0]["name"]
    _wait(s, name)
    d, _ = s._disk(name)
    real = disk.TextDisk.hits
    seen = []

    def slow(self, *a, **kw):
        for x in real(self, *a, **kw):
            seen.append(x)
            time.sleep(0.05)
            yield x

    monkeypatch.setattr(disk.TextDisk, "hits", slow)
    out = {}
    t = threading.Thread(target=lambda: out.update(s.disk_find(name, "n")))
    t.start()
    time.sleep(0.3)
    t0 = time.time()
    s.stop()
    t.join(2)
    assert not t.is_alive() and time.time() - t0 < 0.3
    assert out == {"found": False, "done": False, "stopped": True} or out.get("found") is True
    monkeypatch.setattr(disk.TextDisk, "hits", real)
    assert s.disk_find(name, "n5")["found"] is True  # the next search is not stopped


def test_a_changed_file_is_noticed(tmp_path, monkeypatch):
    s, st, p = _big(tmp_path, monkeypatch)
    name = st["sheets"][0]["name"]
    _wait(s, name)
    with p.open("a") as f:
        f.write("1,2,x,2024-01-01\n")
    assert s.disk(name)["changed"] is True
    from bamboosheet.codegen import OpError
    with pytest.raises(OpError, match="changed on disk"):
        s.disk_rows(name, 100, 110)


def test_notes_above_the_table_give_the_units_of_the_row_axis(tmp_path):
    p = tmp_path / "w.tsv"
    lines = ["Test Name:\tx", "Units:\tmicrostrain", "X-Axis Units:\tm", "Gage/Segment Name\tStart\tG[0]\tG[1]\tG[2]\tG[3]",
             "x-axis\t\t0.1\t0.2\t0.3\t0.4"]
    for i in range(6):
        lines.append(f"2026-07-31 15:00:0{i}.100000\tmeasurement\t{i}\t{i + 1}\t{i + 2}\t{i + 3}")
    p.write_text("\n".join(lines) + "\n")
    s = Session(autosave=False)
    st = s.open(str(p), options={"skip": 3, "sep": "\t"})
    name = st["sheets"][0]["name"]
    out = s.row_axis(name, [1, 2, 3])
    assert out["x_row"] == 0 and out["xlabel"].endswith("(m)") and "microstrain" in (out["ylabel"] or "")
    assert out["notes"]["Units"] == "microstrain" and out["marked"] is None


def test_the_marked_x_row_is_remembered_and_saved(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("a,b\n1,2\n3,4\n5,6\n")
    s = Session(autosave=False)
    name = s.open(str(p))["sheets"][0]["name"]
    assert s.set_x_row(name, 1)["x_row"] == 1
    assert s.state()["sheets"][0]["x_row"] == 1
    text = s.script()
    assert f"# xrow {name} 1" in text
    script = tmp_path / "s.py"
    script.write_text(text)
    s2 = Session(autosave=False)
    st = s2.load_script(script)
    assert st["sheets"][0]["x_row"] == 1
    s2.set_x_row(name, None)
    assert s2.state()["sheets"][0]["x_row"] is None
    from bamboosheet.codegen import OpError
    with pytest.raises(OpError):
        s2.set_x_row(name, 99)
    s.add_code(f'{name} = {name}.sort_values("b", ascending=False)')
    assert s.state()["sheets"][0]["x_row"] == 1  # hand-written code does not know the row moved: it stays marked


def test_a_text_column_of_times_is_told_in_its_profile(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("when,name\nTare,a\nx-axis,b\n" + "".join(f"2026-07-31 15:00:{i:02d}.5,n{i}\n" for i in range(40)))
    s = Session(autosave=False)
    name = s.open(str(p))["sheets"][0]["name"]
    prof = s.profile(name, [0, 1])["profiles"]
    assert prof[0]["time_like"] is True and prof[1]["time_like"] is False


def test_parquet_is_read_by_row_groups(tmp_path):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    df = pd.DataFrame({"a": range(1000), "b": [f"t{i}" for i in range(1000)], "c": np.linspace(0, 1, 1000)})
    p = tmp_path / "f.parquet"
    pq.write_table(pa.Table.from_pandas(df), p, row_group_size=300)
    d = disk.TableDisk(p, ["a", "b", "c"])
    assert d.n == 1000 and d.done
    for a, b in ((0, 10), (290, 320), (590, 1000)):
        got = d.cells(a, b, None, None)
        assert got["rows"] == grid.rows(df, a, b - a)["rows"]
    assert d.cells(950, 960, 1, 3)["rows"] == grid.rows(df, 950, 10, 1, 3)["rows"]
    gens = loaders.open_code(p, {}, None, nrows=100)
    assert "read_row_groups([0]" in gens[0].code and ".head(100)" in gens[0].code
    ns = {"pd": pd}
    exec(gens[0].code, ns)
    assert len(ns["f"]) == 100


def test_rows_from_to_are_right_when_cells_hold_line_breaks(tmp_path, monkeypatch):
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    p = tmp_path / "q.csv"
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["id", "note"])
    for i in range(400):
        w.writerow([i, f"two\nlines {i}" if i % 4 == 0 else f"one {i}"])
    p.write_text(out.getvalue())
    s = Session(autosave=False)
    st = s.open(str(p), options={"rows": {"from": 100, "to": 110}})
    name = st["sheets"][0]["name"]
    assert [r[0] for r in s.rows(name, 0, 50)["rows"]] == list(range(100, 110))
    assert "chunksize" in st["steps"][0]["code"]  # read from the start, because lines are not rows here
    st = s.load_more(name, rows={"from": 200, "to": 205}, keep_rows=2, force=True)
    assert [r[0] for r in s.rows(name, 0, 50)["rows"]] == [0, 1, 200, 201, 202, 203, 204]
    # a file without quotes still skips lines directly
    q = tmp_path / "plain.csv"
    q.write_text("id,v\n" + "".join(f"{i},{i}\n" for i in range(400)))
    st = Session(autosave=False).open(str(q), options={"rows": {"from": 100, "to": 110}})
    assert "skiprows" in st["steps"][0]["code"] and "chunksize" not in st["steps"][0]["code"]


@pytest.mark.parametrize("ext", [".parquet", ".feather"])
def test_big_table_files_open_with_their_first_rows(tmp_path, monkeypatch, ext):
    pytest.importorskip("pyarrow")
    df = pd.DataFrame({"a": range(5000), "b": np.linspace(0, 1, 5000)})
    p = tmp_path / f"t{ext}"
    if ext == ".parquet":
        df.to_parquet(p, row_group_size=1000)
    else:
        df.to_feather(p)
    monkeypatch.setattr(loaders, "estimate", lambda path, cwd=None: loaders.Estimate({"a": 2 << 30, "b": 1 << 30}, 5000))
    from bamboosheet import session as sess

    monkeypatch.setattr(sess.Session, "_first_rows", lambda self, path, opts: 120 if path.suffix == ext else None)
    s = Session(autosave=False)
    st = s.open(str(p))
    sheet = st["sheets"][0]
    assert sheet["rows"] == 120 and ("slice(0, 120)" in st["steps"][0]["code"] or "read_row_groups([0]" in st["steps"][0]["code"])
    got = s.disk_rows(sheet["name"], 4990, 5000)
    assert got["rows"] == grid.rows(df, 4990, 10)["rows"] and s.disk(sheet["name"])["rows"] == 5000


# -- charts over the whole file (from_file)

def _mixed(tmp_path, n=3000, name="mixed.csv"):
    """A file with blank cells, quoted fields (comma, doubled quote, line break), text and dates."""
    lines = ["id,val,note,when,other"]
    for i in range(n):
        note = f'"say ""hi"", {i}"' if i % 5 == 0 else f'"two\nlines {i}"' if i % 11 == 0 else f"n{i % 9}"
        lines.append(f"{i},{'' if i % 7 == 0 else i * 0.5},{note},2024-01-{1 + i % 28:02d},{(i * 37) % 101 - 50.25}")
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n")
    return p


def _open_big(p, monkeypatch):
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    s = Session(autosave=False)
    st = s.open(str(p))
    return s, st["sheets"][0]["name"]


def test_whole_file_columns_equal_a_plain_pandas_read(tmp_path, monkeypatch):
    p = _mixed(tmp_path)
    s, n = _open_big(p, monkeypatch)
    assert s.disk(n)["loaded"] < 3000  # ("rows" is all 3000 as soon as the index has finished)
    data = s._file_data({"sheet": n, "kind": "line", "x": 0, "y": [1, 4], "group": 2, "from_file": True})
    got = data.frames[f"{n}_all"]
    want = pd.read_csv(p)[["id", "val", "note", "other"]]
    assert list(got.columns) == list(want.columns) and len(got) == 3000
    pd.testing.assert_frame_equal(got.reset_index(drop=True), want, check_dtype=False)
    assert got["val"].isna().sum() == (want["val"].isna()).sum() > 0
    assert "usecols=" in data.prefix and "the whole file" in data.prefix


@pytest.mark.parametrize("wide", [False, True])
def test_whole_file_columns_wide_and_narrow_readers_agree(tmp_path, monkeypatch, wide):
    p = _mixed(tmp_path)
    if wide:  # the reader for very long lines, with every thread and window in play
        monkeypatch.setattr(disk, "WIDE", 10)
        monkeypatch.setattr(disk, "FAR", 0)
        monkeypatch.setattr(disk, "HEAD", 5000)
    s, n = _open_big(p, monkeypatch)
    got = s._file_data({"sheet": n, "kind": "line", "x": 0, "y": [4, 1], "from_file": True}).frames[f"{n}_all"]
    pd.testing.assert_frame_equal(got.reset_index(drop=True), pd.read_csv(p)[["id", "val", "other"]], check_dtype=False)
    d = _wait(s, n)
    assert d["rows"] == 3000 and d["rows_known"] == 3000


def test_the_parallel_index_matches_the_one_thread_index(tmp_path, monkeypatch):
    p = tmp_path / "wide.tsv"
    p.write_text("a\tb\tc\n" + "".join(f"{i}\t{i * 2}\t" + "x" * (i % 50) + "\n" for i in range(4000)) + "last\t1\t2")  # no line end at the end
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    monkeypatch.setattr(disk, "WIDE", 1)
    monkeypatch.setattr(disk, "HEAD", 10_000)
    monkeypatch.setattr(disk, "BLOCK", 5000)
    used = []
    orig = disk.TextDisk._parallel
    monkeypatch.setattr(disk.TextDisk, "_parallel", lambda self, *a: used.append(orig(self, *a)) or used[-1])
    s = Session(autosave=False)
    n = s.open(str(p))["sheets"][0]["name"]
    d = _wait(s, n)
    assert d["rows"] == 4001 and used == [True]
    td = s._disks[n][1]
    assert td.seconds is not None and td.quoted is False
    assert td.covered == td.size  # else a text far down the file is "not found"
    hit = s.disk_find(n, "last")
    assert (hit["found"], hit["row"], hit["col"]) == (True, 4000, 0)
    full = pd.read_csv(p, sep="\t", dtype=str, keep_default_na=False)
    got = s.disk_rows(n, 3995, 4001)
    assert len(got["rows"]) == 6
    assert "last" in str(got["rows"][-1]) and str(full.iloc[3995, 0]) in str(got["rows"][0])
    assert s.disk_rows(n, 0, 3)["rows"] and str(full.iloc[2, 0]) in str(s.disk_rows(n, 2, 3)["rows"][0])


def test_whole_file_with_a_quote_in_the_rest_still_indexes(tmp_path, monkeypatch):
    p = tmp_path / "q.tsv"
    body = "".join(f"{i}\t{i * 2}\t" + "y" * 30 + "\n" for i in range(3000)) + '3000\t1\t"two\nlines"\n' + "3001\t2\tz\n"
    p.write_text("a\tb\tc\n" + body)
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    monkeypatch.setattr(disk, "WIDE", 1)
    monkeypatch.setattr(disk, "HEAD", 10_000)
    s = Session(autosave=False)
    n = s.open(str(p))["sheets"][0]["name"]
    d = _wait(s, n)
    assert d["rows"] == 3002 and s._disks[n][1].quoted is True


def test_whole_file_chart_says_it_read_everything_and_sampling(tmp_path, monkeypatch):
    from bamboosheet import charts

    p = _mixed(tmp_path)
    s, n = _open_big(p, monkeypatch)
    out = s.preview_chart({"sheet": n, "kind": "line", "x": 0, "y": [1], "from_file": True})
    assert "Read from the whole file: 3,000 rows." in out["drawn"] and out["image"]
    monkeypatch.setattr(charts, "MAX_POINTS", 500)
    out = s.preview_chart({"sheet": n, "kind": "scatter", "x": 0, "y": [4], "from_file": True})
    assert "A sample of 500 of 3,000 points" in out["drawn"] and "Read from the whole file" in out["drawn"]
    # without the switch the chart is of the loaded rows only, and says nothing of the file
    small = s.preview_chart({"sheet": n, "kind": "line", "x": 0, "y": [1]})
    assert "whole file" not in small["drawn"]


def test_whole_file_chart_code_runs_alone(tmp_path, monkeypatch):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    p = _mixed(tmp_path)
    s, n = _open_big(p, monkeypatch)
    code = s.preview_chart({"sheet": n, "kind": "line", "x": 0, "y": [4], "from_file": True})["code"]
    ns = {"pd": pd, "plt": plt, "np": np}
    exec(code, ns)
    assert len(ns[f"{n}_all"]) == 3000 and ns[f"{n}_all"].columns.tolist() == ["id", "other"] and n not in ns
    plt.close("all")
    added = s.add_chart({"sheet": n, "kind": "line", "x": 0, "y": [4], "from_file": True})
    assert added["charts"][-1]["code"] == code
    assert "image" in s.render_chart(added["charts"][-1]["id"])


def test_whole_file_row_profile_equals_the_pandas_row(tmp_path, monkeypatch):
    rows = ["name," + ",".join(f"p{j}" for j in range(30)), "x-axis," + ",".join(str(j * 0.5) for j in range(30))]
    for i in range(1, 2500):
        rows.append(f"t{i}," + ",".join("" if (i + j) % 17 == 0 else f"{(i * j) % 97 - 3.5}" for j in range(30)))
    p = tmp_path / "rows.csv"
    p.write_text("\n".join(rows) + "\n")
    s, n = _open_big(p, monkeypatch)
    assert s.disk(n)["loaded"] < 2000
    data = s._file_data({"sheet": n, "kind": "line", "x_row": 0, "row": [2100], "from_file": True})
    got = data.frames[f"{n}_all"]
    full = pd.read_csv(p)
    assert len(got) == 2 and list(got.index) == [1, 2101]
    np.testing.assert_allclose(got.iloc[1, 1:].astype(float).to_numpy(), full.iloc[2100, 1:].astype(float).to_numpy())
    assert got.iloc[1, 0] == full.iloc[2100, 0]
    assert "skiprows=" in data.prefix and "row numbers are as the grid shows" in data.prefix
    out = s.preview_chart({"sheet": n, "kind": "line", "x_row": 0, "row": [2100], "from_file": True})
    assert out["image"] and "Read from the whole file: 2 rows." in out["drawn"]
    ns = {"pd": pd, "np": np}
    exec(data.prefix, ns)
    np.testing.assert_allclose(ns[f"{n}_all"].iloc[1, 1:].astype(float).to_numpy(), full.iloc[2100, 1:].astype(float).to_numpy())


def test_whole_file_charts_keep_their_own_name_in_the_script(tmp_path, monkeypatch):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    p = _mixed(tmp_path)
    s, n = _open_big(p, monkeypatch)
    s.add_chart({"sheet": n, "kind": "line", "x": 0, "y": [4], "from_file": True})
    s.add_chart({"sheet": n, "kind": "line", "x": 0, "y": [1], "from_file": True})
    live_rows = len(s._ns[n])
    src = s.script()
    assert f"{n}_all = pd.read_csv" in src
    assert not any(l.startswith(f"{n} = pd.read_csv") and "usecols" in l for l in src.splitlines())
    ns = {"__name__": "__main__"}
    exec(compile(src, "s.py", "exec"), ns)
    assert len(ns[n]) == live_rows  # the sheet is what it was, not the chart's frame
    assert len(ns[f"{n}_all"]) == 3000
    for fig in map(plt.figure, plt.get_fignums()):
        assert len(fig.axes[0].lines[0].get_ydata()) == 3000
    plt.close("all")
    # a sheet that already has the name is left alone
    ns2 = s._chart_frame_name(n)
    s._ns[ns2] = pd.DataFrame({"a": [1]})
    assert s._chart_frame_name(n) == f"{n}_all2"


def test_whole_file_chart_can_be_stopped(tmp_path, monkeypatch):
    p = _mixed(tmp_path)
    s, n = _open_big(p, monkeypatch)
    monkeypatch.setattr(disk, "WIDE", 10)
    monkeypatch.setattr(disk, "FAR", 0)
    orig = disk.TextDisk._cut_all

    def then_stop(self, *a):
        s.stop()
        return orig(self, *a)

    monkeypatch.setattr(disk.TextDisk, "_cut_all", then_stop)
    from bamboosheet.session import Stopped

    with pytest.raises(Stopped):
        s.preview_chart({"sheet": n, "kind": "line", "x": 0, "y": [1], "from_file": True})
    monkeypatch.setattr(disk.TextDisk, "_cut_all", orig)
    assert s.preview_chart({"sheet": n, "kind": "line", "x": 0, "y": [1], "from_file": True})["image"]  # the next one is not stopped


def test_whole_file_chart_notices_a_changed_file_and_explains_other_failures(tmp_path, monkeypatch):
    from bamboosheet.codegen import OpError

    p = _mixed(tmp_path)
    s, n = _open_big(p, monkeypatch)
    with pytest.raises(OpError, match="column 99 does not exist|Column 99"):
        s.preview_chart({"sheet": n, "kind": "line", "x": 0, "y": [99], "from_file": True})
    with pytest.raises(OpError, match="no sheet|There is no sheet"):
        s.preview_chart({"sheet": "nothere", "kind": "line", "x": 0, "y": [1], "from_file": True})
    with p.open("a") as f:
        f.write("9999,1,x,2024-01-01,3\n")
    with pytest.raises(OpError, match="changed on disk"):
        s.preview_chart({"sheet": n, "kind": "line", "x": 0, "y": [1], "from_file": True})
    # a sheet that is more than the loaded start of a file cannot be charted from the file
    s2, n2 = _open_big(_mixed(tmp_path, name="two.csv"), monkeypatch)
    s2.add_code(f"{n2} = {n2}.head(10)")
    with pytest.raises(OpError, match="whole file"):
        s2.preview_chart({"sheet": n2, "kind": "line", "x": 0, "y": [1], "from_file": True})


@pytest.mark.parametrize("block", [None, 37, 500])
def test_a_stray_quote_in_an_unquoted_field_does_not_shift_the_line_index(tmp_path, monkeypatch, block):
    lines = ["id\tsize\tnote"]
    for i in range(1500):
        size = f'{i % 40}" pipe' if i % 6 == 0 else f'{i % 40}"' if i % 6 == 1 else f'"{i} quoted\nline"' if i % 6 == 2 else '""' if i % 6 == 3 else f'"say ""x"" {i}"'
        lines.append(f"{i}\t{size}\tn{i}")
    p = tmp_path / "stray.tsv"
    p.write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(loaders, "BIG_TEXT", 2_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 1000)
    if block:
        monkeypatch.setattr(disk, "BLOCK", block)
    s = Session(autosave=False)
    n = s.open(str(p))["sheets"][0]["name"]
    d = _wait(s, n)
    full = pd.read_csv(p, sep="\t", dtype=str, keep_default_na=False)
    assert d["rows"] == len(full) == 1500
    got = s.disk_rows(n, 1200, 1230)
    want = [str(x) for x in full["id"].iloc[1200:1230]]
    assert [str(r[0]["v"] if isinstance(r[0], dict) else r[0]) for r in got["rows"]] == want


def test_a_utf16_big_file_says_in_a_sentence_why_it_has_no_view_from_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(loaders, "BIG_TEXT", 20_000)
    monkeypatch.setattr(loaders, "FIRST_BYTES", 4000)
    p = tmp_path / "u16.csv"
    p.write_text("id,val\n" + "".join(f"{i},{i * 0.5}\n" for i in range(4000)), encoding="utf-16")
    s = Session(autosave=False)
    st = s.open(str(p))
    n = st["sheets"][0]["name"]
    out = s.disk(n)
    assert out["available"] is False and "UTF-16" in out["why"] and out["why"].endswith(".")
    with pytest.raises(Exception, match="UTF-16"):
        s.disk_rows(n, 0, 3)


def test_stop_ends_a_slow_whole_file_read_at_once_and_frees_what_it_held(tmp_path, monkeypatch):
    import tracemalloc

    from bamboosheet.session import Stopped

    s, st, p = _big(tmp_path, monkeypatch)
    name = st["sheets"][0]["name"]
    before = s.state()
    real = pd.read_csv
    state = {"slow": True, "started": False}

    def slow_read(*a, **kw):  # a read that takes seconds and holds memory, as one of a 2 GB file does
        if state["slow"] and "nrows" not in kw:
            held = bytearray(30_000_000)  # noqa: F841  (only this call holds it)
            state["started"] = True
            for _ in range(500):
                time.sleep(0.01)
        return real(*a, **kw)

    monkeypatch.setattr(pd, "read_csv", slow_read)
    box = {}

    def run():
        try:
            s.load_more(name, all=True, force=True)
        except Stopped as e:
            box["stopped"] = (e, time.perf_counter())
        except Exception as e:  # noqa: BLE001
            box["other"] = e

    tracemalloc.start()
    t = threading.Thread(target=run)
    t.start()
    while not state["started"]:
        time.sleep(0.01)
    t0 = time.perf_counter()
    for _ in range(100):
        if s.stop()["stopped"]:
            break
        time.sleep(0.005)
    t.join(5)
    held_after = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    assert not t.is_alive() and "other" not in box, box.get("other")
    err, at = box["stopped"]
    assert str(err) == "Stopped." and at - t0 < 0.3
    assert held_after < 5_000_000  # the 30 MB the read held are gone
    assert s.state() == before  # nothing was changed
    state["slow"] = False
    assert s.load_more(name, all=True, force=True)["sheets"][0]["rows"] == 3000  # and the next one runs
