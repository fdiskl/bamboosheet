import copy
import json
from collections import Counter
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import bamboosheet
from bamboosheet import grid, loaders, session as sess
from bamboosheet.codegen import Generated, OpError
from bamboosheet.session import Exists, Session, parse_script

ROOT = Path(__file__).resolve().parent.parent
SALES = ROOT / "examples" / "sales.csv"


def strict(obj):
    """Round-trip through strictly valid JSON: raises on NaN/inf."""
    return json.loads(json.dumps(obj, allow_nan=False))


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    """Sessions keep their last script in the state folder: never the real one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


@pytest.fixture
def stub_ops(monkeypatch):
    """Stand-ins for ops/charts/formula so the engine is tested on its own."""
    ops = types.ModuleType("bamboosheet.ops")

    def build(op, sheet, params, frames):
        if op == "sort":
            col = frames[sheet].columns[params["col"]]
            return Generated(f"Sort by {col}", f'{sheet} = {sheet}.sort_values("{col}")', select=sheet)
        if op == "set_cells":
            code = f'{sheet}.loc[{params["row"]}, "{params["col"]}"] = {params["value"]}'
            return Generated(f"Edit {params['col']}", code, merge=f"edit:{sheet}")
        if op == "new_sheet":
            return Generated("New sheet", f"{params['name']} = pd.DataFrame({{'A': [1, 2]}})", select=params["name"])
        if op == "boom":
            return Generated("Boom", 'raise ValueError("boom")')
        raise OpError(f"unknown op {op}")

    ops.build = build
    charts = types.ModuleType("bamboosheet.charts")
    charts.build = lambda params, frames: Generated(
        f"Chart of {params['y']}",
        f'fig, ax = plt.subplots()\nax.plot({params["sheet"]}["{params["y"]}"])\nplt.show()',
    )
    formula = types.ModuleType("bamboosheet.formula")
    formula.translate = lambda text, df, name, frames=None, **kw: f'{name}["x"] * 2'
    formula.FUNCTIONS = [{"name": "ABS", "args": "x", "help": "absolute value"}]
    for m in (ops, charts, formula):
        monkeypatch.setitem(sys.modules, m.__name__, m)


@pytest.fixture
def s():
    s = Session()
    s.add_code('sales = pd.DataFrame({"a": [3, 1, 2], "b": ["x", "y", "z"]})')
    return s


def sheet(s, name="sales"):
    return s[name]


# ------------------------------------------------------------------ steps, output, errors


def test_add_code_captures_stdout_and_last_expression(s):
    st = s.add_code('print("hi")\nsales.shape')
    assert st["steps"][-1]["output"] == "hi\n(3, 2)\n"
    assert st["sheets"][0]["name"] == "sales" and st["sheets"][0]["rows"] == 3


def test_output_is_capped(s):
    st = s.add_code('print("x" * 50000)')
    assert len(st["steps"][-1]["output"]) <= 20_000


def test_user_errors_are_opeerrors_with_line(s):
    before = s.state()
    with pytest.raises(OpError, match=r"KeyError: 'foo' \(line 2\)"):
        s.add_code('x = 1\nsales["foo"]')
    with pytest.raises(OpError, match=r"SyntaxError: .* \(line 2\)"):
        s.add_code("x = 1\ny = (")
    with pytest.raises(OpError, match="exit"):
        s.add_code("exit()")
    with pytest.raises(OpError, match="ZeroDivisionError"):
        s.add_code("def f():\n    return 1/0\nf()")
    assert s.state() == before  # nothing changed, not even rev


def test_failed_step_does_not_leak_partial_changes(s):
    with pytest.raises(OpError):
        s.add_code('sales["c"] = 1\nzzz')
    assert list(sheet(s).columns) == ["a", "b"]
    assert "c" not in s.state()["sheets"][0]["columns"][0]["name"]


def test_figures_are_closed_and_chart_detected(s):
    import matplotlib.pyplot as plt

    st = s.add_code('fig, ax = plt.subplots()\nax.set_title("Hello")\nax.plot(sales["a"])\nplt.show()')
    assert not plt.get_fignums()
    assert [c["label"] for c in st["charts"]] == ["Hello"] and len(st["steps"]) == 1
    assert s.render_chart(st["charts"][0]["id"])["image"].startswith("data:image/png;base64,")


def test_data_change_plus_chart_is_refused(s):
    before = s.state()
    with pytest.raises(OpError, match="two separate pieces"):
        s.add_code('sales["c"] = 1\nplt.plot(sales["a"])')
    assert s.state() == before


def test_chart_that_rewrites_a_frame_unchanged_is_still_a_chart(s):
    st = s.add_code('sales = sales.copy()\nplt.plot(sales["a"])')
    assert len(st["steps"]) == 1 and len(st["charts"]) == 1


def test_chart_error_is_returned_not_raised(s):
    st = s.add_code("plt.plot(sales['a'])")
    cid = st["charts"][0]["id"]
    s.edit_chart(cid, "plt.plot(sales['a'] * 2)")
    with pytest.raises(OpError, match="did not draw"):
        s.edit_chart(cid, "x = 1")
    s.add_code("del sales")  # the chart now refers to a missing sheet
    assert "NameError" in s.render_chart(cid)["error"]


def test_chart_style_does_not_leak(s):
    import matplotlib as mpl

    before = mpl.rcParams["axes.facecolor"]
    s.add_code("plt.style.use('dark_background')\nplt.rcParams['font.size'] = 30\nplt.plot([1])")
    assert mpl.rcParams["axes.facecolor"] == before and mpl.rcParams["font.size"] != 30


def test_render_cache(s, monkeypatch):
    st = s.add_code("plt.plot(sales['a'])")
    cid, calls = st["charts"][0]["id"], []
    real = sess._execute
    monkeypatch.setattr(sess, "_execute", lambda *a, **k: calls.append(1) or real(*a, **k))
    s.render_chart(cid)
    s.render_chart(cid)
    assert calls == []  # drawn when added, cached since
    s.add_code("sales = sales.sort_values('a')")
    calls.clear()
    s.render_chart(cid)
    s.render_chart(cid)
    assert len(calls) == 1  # data changed: drawn once more


# ------------------------------------------------------------------ isolation, atomicity, undo


def test_snapshots_are_not_mutated_by_later_steps(s):
    s.add_code('sales["c"] = 1\nsales.loc[0, "a"] = 99\nsales.sort_index(ascending=False)\nlst = [1]')
    snaps = [(k, {n: (v.copy() if isinstance(v, pd.DataFrame) else list(v) if isinstance(v, list) else v) for n, v in ns.items() if n in ("sales", "lst")}) for k, ns in s._snaps.items()]
    s.add_code('sales.loc[:, "a"] = 0\ndel sales["b"]\nlst.append(2)\nsales.index = [7, 8, 9]')
    for key, saved in snaps:
        now = s._snaps[key]
        for name, old in saved.items():
            if isinstance(old, pd.DataFrame):
                pd.testing.assert_frame_equal(now[name], old)
            else:
                assert now[name] == old
    assert s.undo()["steps"][-1]["code"].startswith('sales["c"]')
    assert sheet(s)["a"].tolist() == [99, 1, 2]
    assert list(sheet(s).columns) == ["a", "b", "c"]
    assert s._ns["lst"] == [1]


def test_caller_frame_is_not_mutated():
    df = pd.DataFrame({"a": [1, 2, 3]})
    s = Session()
    s.add_frames({"df": df})
    s.add_code('df["b"] = 2\ndf.loc[0, "a"] = 100\ndel df["a"]')
    assert list(df.columns) == ["a"] and df["a"].tolist() == [1, 2, 3]
    s.undo()
    assert s["df"]["a"].tolist() == [1, 2, 3]
    mine = s["df"]  # what the user gets back is a copy too
    mine.loc[0, "a"] = -5
    assert s["df"]["a"].tolist() == [1, 2, 3]


def test_functions_follow_the_current_namespace(s):
    s.add_code("def total():\n    return int(sales['a'].sum())")
    s.add_code("sales['a'] = sales['a'] * 10")
    st = s.add_code("total()")
    assert st["steps"][-1]["output"].strip() == "60"
    s.undo()
    s.undo()
    assert s.add_code("total()")["steps"][-1]["output"].strip() == "6"


def test_undo_redo_everything(s, stub_ops, tmp_path):
    s.add_op("sort", "sales", {"col": 0})
    s.add_chart({"sheet": "sales", "y": "a"})
    s.save_data("sales", str(tmp_path / "o.csv"))
    s.add_code("sales = sales.head(2)")
    sort_id = s.state()["steps"][1]["id"]
    final = s.delete_step(sort_id)

    def shape(st):
        return len(st["steps"]), len(st["charts"]), len(st["saves"]), st["sheets"][0]["rows"] if st["sheets"] else None

    assert shape(final) == (2, 1, 1, 2)
    seen = [shape(s.undo()) for _ in range(6)]
    assert seen == [(3, 1, 1, 2), (2, 1, 1, 3), (2, 1, 0, 3), (2, 0, 0, 3), (1, 0, 0, 3), (0, 0, 0, None)]
    assert not s.state()["can_undo"]
    for _ in range(6):
        st = s.redo()
    assert not st["can_redo"] and (st["steps"], st["charts"], st["saves"]) == (final["steps"], final["charts"], final["saves"])
    assert sheet(s)["a"].tolist() == [3, 1]
    s.undo()
    s.add_code("y = 1")  # a new change drops the redo history
    assert not s.state()["can_redo"]
    with pytest.raises(OpError, match="Nothing to redo"):
        s.redo()


def test_undo_to_a_state_older_than_the_snapshots(s):
    for i in range(40):
        s.add_code(f'sales["c{i}"] = {i}')
    assert len(s._snaps) <= sess.KEEP_SNAPSHOTS + 1
    ran = []
    real = sess._execute
    sess._execute, old = (lambda *a, **k: ran.append(1) or real(*a, **k)), sess._execute
    try:
        for i in range(30):
            s.undo()
        assert list(sheet(s).columns) == ["a", "b"] + [f"c{i}" for i in range(10)]
        assert len(ran) < 60  # replays start at the nearest snapshot (from scratch it would be about 600)
        for i in range(30):
            s.redo()
    finally:
        sess._execute = old
    assert sheet(s)["c39"].tolist() == [39] * 3


def test_edit_middle_step_replays_the_rest(s):
    s.add_code('sales["c"] = sales["a"] * 2')
    s.add_code('sales["d"] = sales["c"] + 1')
    sid = s.state()["steps"][1]["id"]
    s.edit_step(sid, 'sales["c"] = sales["a"] * 10')
    assert sheet(s)["d"].tolist() == [31, 11, 21]
    assert s.undo()["sheets"][0]["columns"][-1]["name"] == "d" and sheet(s)["d"].tolist() == [7, 3, 5]


def test_failing_later_step_rejects_the_whole_change(s):
    s.add_code('sales["c"] = sales["a"] * 2')
    s.add_code('sales["d"] = sales["c"] + 1')
    before, rev = s.state(), s.rev
    sid = s.state()["steps"][1]["id"]
    with pytest.raises(OpError, match=r"Step 3 needs something this step made \(\"c\"\), so nothing was changed\. KeyError: 'c'"):
        s.edit_step(sid, 'sales["e"] = 1')
    with pytest.raises(OpError, match=r"Step 3 "):
        s.delete_step(sid)
    assert s.state() == before and s.rev == rev
    assert sheet(s)["d"].tolist() == [7, 3, 5]
    with pytest.raises(OpError, match="empty"):
        s.edit_step(sid, "  \n")
    with pytest.raises(OpError, match="no longer"):
        s.delete_step(99999)


def test_undo_failing_replay_changes_nothing(s, tmp_path):
    f = tmp_path / "d.csv"
    f.write_text("a\n1\n2\n")
    s.open(str(f))
    for i in range(20):
        s.add_code(f"x{i} = {i}")
    s.undo()
    s._snaps.clear()  # force a full replay, then break the file
    f.unlink()
    rev = s.rev
    with pytest.raises(OpError, match="Step 2"):
        s.undo()
    assert s.rev == rev


def test_merge_folds_consecutive_edits_and_each_undoes(s, stub_ops):
    for i in range(5):
        st = s.add_op("set_cells", "sales", {"row": i % 3, "col": "a", "value": i + 10})
    edits = st["steps"][-1]
    assert edits["label"] == "Edit 5 cells" and edits["code"].count("\n") == 4 and len(st["steps"]) == 2
    assert sheet(s)["a"].tolist() == [13, 14, 12]
    st = s.undo()
    assert st["steps"][-1]["label"] == "Edit 4 cells" and sheet(s)["a"].tolist() == [13, 11, 12]
    s.redo()
    s.add_op("sort", "sales", {"col": 0})
    assert s.add_op("set_cells", "sales", {"row": 0, "col": "a", "value": 1})["steps"][-1]["label"] == "Edit a"  # not folded across a sort
    # a hand-edited step is never folded into
    sid = s.state()["steps"][-1]["id"]
    s.edit_step(sid, "sales.loc[0, 'a'] = 5")
    assert len(s.add_op("set_cells", "sales", {"row": 0, "col": "a", "value": 1})["steps"]) == 5


def test_op_select_and_errors(s, stub_ops):
    assert s.add_op("new_sheet", None, {"name": "other"})["select"] == "other"
    assert s.state()["select"] is None  # select is only reported by the change that asked for it
    assert [x["name"] for x in s.state()["sheets"]] == ["sales", "other"]
    before = s.state()
    with pytest.raises(OpError, match="ValueError: boom"):
        s.add_op("boom", "sales", {})
    with pytest.raises(OpError, match="unknown op"):
        s.add_op("zzz", "sales", {})
    assert s.state() == before
    assert s.op_preview("sort", "sales", {"col": 1}) == {"label": "Sort by b", "code": 'sales = sales.sort_values("b")'}
    assert s.formula("sales", "=a*2") == {"code": 'sales["x"] * 2'}


def test_missing_modules_are_a_sentence(monkeypatch):
    monkeypatch.setitem(sys.modules, "bamboosheet.ops", None)
    with pytest.raises(OpError):
        Session().add_op("sort", "s", {})


def test_frames_passed_in_are_a_step():
    df = pd.DataFrame({"a": [1]})
    s = Session()
    st = s.add_frames({"df": df, "other": df})
    assert st["steps"][0]["code"] == "# df was passed in from Python\n# other was passed in from Python"
    assert [x["name"] for x in st["sheets"]] == ["df", "other"]
    with pytest.raises(OpError, match="passed in"):
        s.edit_step(st["steps"][0]["id"], "x = 1")
    s.add_code("df['b'] = 1")
    with pytest.raises(OpError):  # the later step needs it
        s.delete_step(st["steps"][0]["id"])


def test_concurrent_requests(s):
    errors = []

    def work(i):
        try:
            for k in range(10):
                s.add_code(f"v{i}_{k} = {k}")
                s.rows("sales", 0, 10)
                s.state()
        except Exception as e:  # pragma: no cover
            errors.append(e)

    ts = [threading.Thread(target=work, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(s.state()["steps"]) == 61


# ------------------------------------------------------------------ scripts


def test_script_round_trip_with_labels_charts_saves(s, stub_ops, tmp_path):
    out = tmp_path / "o.csv"
    s.add_op("sort", "sales", {"col": 0})
    s.add_code("# make c\nsales['c'] = np.arange(3)")
    s.add_chart({"sheet": "sales", "y": "c"})
    s.add_code("plt.plot(sales['a'])\nplt.title('A: the line')")
    s.save_data("sales", str(out))
    st = s.state()
    text = s.script()
    assert text.startswith("# %%\nimport numpy as np\nimport pandas as pd\nimport matplotlib.pyplot as plt\n")
    out.unlink()
    path = tmp_path / "doc.py"
    path.write_text(text)
    s2 = Session()
    st2 = s2.load_script(path)
    assert not out.exists()  # [save] cells are kept but not run
    for key in ("charts", "saves"):
        assert [{k: v for k, v in c.items() if k not in ("id", "params")} for c in st2[key]] == [{k: v for k, v in c.items() if k not in ("id", "params")} for c in st[key]]
    assert st["charts"][0]["params"] == {"sheet": "sales", "y": "c"} and [c["params"] for c in st2["charts"]] == [None, None]
    assert [(x["label"], x["code"]) for x in st2["steps"]] == [(x["label"], x["code"]) for x in st["steps"]]
    assert s2.script() == text
    pd.testing.assert_frame_equal(s2["sales"], s["sales"])
    assert s2.render_chart(st2["charts"][0]["id"])["image"]
    assert st2["title"] == "doc.py" and not st2["can_undo"] is False


def test_script_runs_standalone(s, tmp_path):
    s.add_code("sales['c'] = sales['a'] + 1")
    s.add_code("fig, ax = plt.subplots()\nax.bar(sales['b'], sales['c'])\nplt.show()")
    s.save_data("sales", str(tmp_path / "o.csv"))
    (tmp_path / "o.csv").unlink()
    script = tmp_path / "run.py"
    script.write_text(s.script())
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, env={"MPLBACKEND": "Agg", "PATH": ""}, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "o.csv").read_text().splitlines()[0] == "a,b,c"


def test_load_script_failure_changes_nothing(s, tmp_path):
    before = s.state()
    p = tmp_path / "bad.py"
    p.write_text("# %% one\nx = 1\n# %% two\nboom\n")
    with pytest.raises(OpError, match=r"Step 2 \(two\): NameError"):
        s.load_script(p)
    assert s.state() == before
    with pytest.raises(OpError):
        s.load_script(tmp_path / "missing.py")
    assert s.state() == before


def test_plain_py_is_one_step_and_undoable(s, tmp_path):
    p = tmp_path / "plain.py"
    p.write_text("import pandas as pd\ndf = pd.DataFrame({'q': [1]})\nprint('hi')\n")
    st = s.open(str(p), split=False)
    assert len(st["steps"]) == 1 and st["steps"][0]["label"] == "plain" and st["steps"][0]["output"] == "hi\n"
    assert [x["name"] for x in st["sheets"]] == ["df"]
    assert s.undo()["sheets"][0]["name"] == "sales"


def test_parse_script_edge_cases():
    text = "import pandas as pd\n\n# %% a b\nx = 1\n\n#%%\ny = 2\n# %% [markdown]\n# notes\n# %% [chart] c1\nplt.plot([1])\n# %% [save] s1\nx.to_csv('a')\n# %%\n"
    steps, charts, saves = parse_script(text)
    assert steps == [("a b", "x = 1"), ("Code", "y = 2")] and charts == [("c1", "plt.plot([1])")] and saves == [("s1", "x.to_csv('a')")]
    assert parse_script("x = 1\n") == ([("Script", "x = 1")], [], [])
    assert parse_script("import pandas as pd\nx = 1\n# %% k\ny = 1")[0][0] == ("Setup", "import pandas as pd\nx = 1")
    assert parse_script("") == ([], [], [])


def test_notebook(s):
    s.add_code("plt.plot([1])")
    nb = s.notebook()
    assert nb["nbformat"] == 4 and [c["cell_type"] for c in nb["cells"]] == ["code"] * 3
    assert nb["cells"][1]["source"][0].startswith("# %% Code: sales = pd.DataFrame")
    strict(nb)
    assert s.export("ipynb")["filename"].endswith(".ipynb") and s.export("py")["text"] == s.script()
    with pytest.raises(OpError):
        s.export("docx")


def test_save_script_overwrite_rule(s, tmp_path):
    p = tmp_path / "x.py"
    assert s.save_script(str(p)) == {"path": str(p)}
    with pytest.raises(Exists):
        s.save_script(str(p))
    s.save_script(str(p), overwrite=True)
    s.save_script(str(tmp_path / "x.ipynb"))
    assert json.loads((tmp_path / "x.ipynb").read_text())["nbformat"] == 4
    with pytest.raises(OpError, match="folder"):
        s.save_script(str(tmp_path / "nope" / "x.py"))


# ------------------------------------------------------------------ files


def test_open_save_round_trip_formats(s, tmp_path):
    df = pd.DataFrame({"n": [1, 2, None], "t": ["a", None, "c"], "d": pd.to_datetime(["2024-01-01", "2024-02-01", None])})
    s.add_frames({"d1": df})
    for ext in (".csv", ".xlsx", ".parquet", ".json"):
        s.save_data("d1", str(tmp_path / f"o{ext}"))
        st = Session()
        st.open(str(tmp_path / f"o{ext}"))
        got = st[f"o"]
        assert got.shape == (3, 3), ext
        assert got["t"].isna().tolist() == [False, True, False], ext
    assert s.state()["saves"][0]["code"].endswith('.to_csv("%s", index=False)' % (tmp_path / "o.csv"))
    with pytest.raises(Exists) as e:
        s.save_data("d1", str(tmp_path / "o.csv"))
    assert "already exists" in str(e.value)
    s.save_data("d1", str(tmp_path / "o.csv"), overwrite=True)
    with pytest.raises(OpError, match="Cannot save as .docx"):
        s.save_data("d1", str(tmp_path / "o.docx"))
    with pytest.raises(OpError, match="no sheet"):
        s.save_data("nope", str(tmp_path / "z.csv"))
    n = len(s.state()["saves"])
    assert len(s.undo()["saves"]) == n - 1


def test_save_keeps_a_real_index(s, tmp_path):
    s.add_code("sales.index = ['r1', 'r2', 'r3']")
    s.save_data("sales", str(tmp_path / "i.csv"))
    assert (tmp_path / "i.csv").read_text().splitlines()[0] == ",a,b"
    s.save_data("sales", str(tmp_path / "i.json"))
    assert json.loads((tmp_path / "i.json").read_text())[0] == {"index": "r1", "a": 3, "b": "x"}


def test_open_replace_and_names(tmp_path):
    f = tmp_path / "Sales 2024.csv"
    f.write_text("a,b\n1,x\n")
    s = Session()
    st = s.open(str(f))
    assert st["steps"][0]["code"].startswith("Sales_2024 = pd.read_csv(") and st["select"] == "Sales_2024"
    st = s.open(str(f))  # a second time: new name
    assert [x["name"] for x in st["sheets"]] == ["Sales_2024", "Sales_2024_2"]
    st = s.open(str(f), replace_doc=True)
    assert [x["name"] for x in st["sheets"]] == ["Sales_2024"] and len(st["steps"]) == 1
    assert len(s.undo()["steps"]) == 2


@pytest.mark.parametrize("enc,bom", [("utf-8", True), ("cp1252", False), ("utf-16", False)])
def test_encodings(tmp_path, enc, bom):
    f = tmp_path / "e.csv"
    f.write_bytes((("﻿" if bom else "") + "name,city\nJosé,Zürich\nÅsa,Köln\n").encode(enc))
    (g,) = loaders.open_code(f, {})
    s = Session()
    s.add_code(g.code)
    assert s["e"]["city"].tolist() == ["Zürich", "Köln"]
    assert ("encoding=" in g.code) == (enc != "utf-8")


def test_latin1_fallback(tmp_path):
    f = tmp_path / "l.csv"
    f.write_bytes("a\n\x81\x8d\n".encode("latin-1"))  # undefined in cp1252
    (g,) = loaders.open_code(f, {})
    assert 'encoding="latin-1"' in g.code
    s = Session()
    s.add_code(g.code)
    assert s["l"]["a"].tolist() == ["\x81\x8d"]


@pytest.mark.parametrize("sep,ext", [(";", ".csv"), ("\t", ".tsv"), ("|", ".txt"), ("\t", ".txt"), (",", ".csv")])
def test_delimiters(tmp_path, sep, ext):
    f = tmp_path / f"d{ext}"
    f.write_text(sep.join(["a", "b c", "d"]) + "\n" + "\n".join(sep.join(["1", '"x' + sep + 'y"', "3"]) for _ in range(5)) + "\n")
    (g,) = loaders.open_code(f, {})
    s = Session()
    s.add_code(g.code)
    assert s["d"].shape == (5, 3) and s["d"].iloc[0, 1] == f"x{sep}y"
    assert ("sep=" in g.code) == (sep != ",")


def test_whitespace_txt_and_ragged(tmp_path):
    f = tmp_path / "w.txt"
    f.write_text("a b c\n1 2 3\n4 5 6\n")
    (g,) = loaders.open_code(f, {})
    s = Session()
    s.add_code(g.code)
    assert s["w"].shape == (2, 3)


def test_iso_dates_detected_only_when_clear(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("d,e,f,g,h\n2024-01-01,2024-01-01,12,2024-01-01 10:00:00,2024-13-45\n,x,13,2024-01-02 11:30:00,2024-01-01\n")
    (g,) = loaders.open_code(f, {})
    assert 'parse_dates=["d", "g"]' in g.code
    s = Session()
    s.add_code(g.code)
    assert str(s["t"]["d"].dtype).startswith("datetime") and s["t"]["e"].dtype != "datetime64[ns]" and s["t"]["h"].dtype != "datetime64[ns]"


def test_excel_sheets_json_lines_parquet_feather(tmp_path):
    a, b = pd.DataFrame({"x": [1, 2]}), pd.DataFrame({"y": ["p"]})
    with pd.ExcelWriter(tmp_path / "book.xlsx") as w:
        a.to_excel(w, sheet_name="First one", index=False)
        b.to_excel(w, sheet_name="2nd", index=False)
    s = Session()
    st = s.open(str(tmp_path / "book.xlsx"))
    assert len(st["steps"]) == 1 and [x["name"] for x in st["sheets"]] == ["book_First_one", "book_2nd"]
    assert "_book" not in s._ns
    single = tmp_path / "single.xlsx"
    a.to_excel(single, index=False)
    assert loaders.open_code(single, {})[0].code.startswith("single = pd.read_excel(")

    (tmp_path / "l.json").write_text('{"a": 1, "b": "x"}\n{"a": 2, "b": "y"}\n')
    (tmp_path / "r.json").write_text('[{"a": 1}, {"a": 2}]')
    assert "lines=True" in loaders.open_code(tmp_path / "l.json", {})[0].code
    assert "lines=" not in loaders.open_code(tmp_path / "r.json", {})[0].code
    a.to_parquet(tmp_path / "p.parquet")
    a.to_feather(tmp_path / "f.feather")
    for name in ("p.parquet", "f.feather"):
        s2 = Session()
        s2.open(str(tmp_path / name))
        assert s2[name.split(".")[0]]["x"].tolist() == [1, 2]


def test_open_errors(tmp_path):
    s = Session()
    for path, msg in [(tmp_path / "no.csv", "no file"), (tmp_path, "folder"), (tmp_path / "a.docx", "no file")]:
        with pytest.raises(OpError, match=msg):
            s.open(str(path))
    (tmp_path / "a.docx").write_text("x")
    (tmp_path / "e.csv").write_text("")
    (tmp_path / "bad.xlsx").write_text("not a zip")
    for name, msg in [("a.docx", "Cannot open"), ("e.csv", "e.csv is empty"), ("bad.xlsx", "Could not read bad.xlsx")]:
        with pytest.raises(OpError, match=msg):
            s.open(str(tmp_path / name))
    assert not s.state()["steps"]


def test_ls(tmp_path):
    (tmp_path / ".hidden").write_text("")
    (tmp_path / "b.csv").write_text("a\n1\n")
    (tmp_path / "a.docx").write_text("x")
    (tmp_path / "z").mkdir()
    (tmp_path / "s.py").write_text("")
    s = Session(cwd=tmp_path)
    r = s.ls()
    assert r["path"] == str(tmp_path.resolve()) and r["parent"] == str(tmp_path.resolve().parent)
    assert [(e["name"], e["dir"], e["openable"]) for e in r["entries"]] == [("z", True, False), ("a.docx", False, False), ("b.csv", False, True), ("s.py", False, True)]
    assert r["entries"][2]["size"] == 4 and r["entries"][0]["size"] is None
    assert s.ls(str(tmp_path / "b.csv"))["path"] == str(tmp_path.resolve())  # a file: its folder
    assert Session().ls("/")["parent"] is None
    with pytest.raises(OpError):
        s.ls(str(tmp_path / "nope"))


# ------------------------------------------------------------------ JSON output


def odd_frame():
    big = 2**60
    return pd.DataFrame({
        "nan": [1.5, np.nan, np.inf, -np.inf],
        "f32": np.array([0.1, 0.2, np.nan, 3], dtype="float32"),
        "int": [1, -2, big, -big],
        "u64": np.array([1, 2, 3, 2**64 - 1], dtype="uint64"),
        "Int64": pd.array([1, None, 3, big], dtype="Int64"),
        "bool": [True, False, True, True],
        "boolean": pd.array([True, None, False, True], dtype="boolean"),
        "str": ["a", None, "x" * 5000, "ü"],
        "obj": [[1, 2], {"a": np.nan}, None, (np.inf, 1)],
        "nested": [[[1, [2]]], np.array([1, 2]), {1, 2}, b"bytes"],
        "date": pd.to_datetime(["2024-01-01", "2024-01-02 10:30:00", None, "1999-12-31"], format="ISO8601"),
        "midnight": pd.to_datetime(["2024-01-01", "2024-01-02", None, "2024-01-04"]),
        "tz": pd.to_datetime(["2024-01-01 12:00", None, "2024-06-01 01:02:03", "2024-01-01"], format="ISO8601").tz_localize("Europe/Berlin"),
        "td": pd.to_timedelta(["1 day", None, "2h", "3s"]),
        "period": pd.period_range("2024-01", periods=4, freq="M"),
        "cat": pd.Categorical(["a", None, "b", "a"]),
        "catnum": pd.Categorical([1, 2, 1, None]),
        "cplx": [1 + 2j, 0j, np.nan, 3j],
        "dec": [__import__("decimal").Decimal("1.5"), None, __import__("decimal").Decimal("NaN"), __import__("decimal").Decimal(2)],
        "interval": pd.interval_range(0, 4),
        "pdna": pd.array(["a", pd.NA, "b", "c"], dtype="string"),
        "mixed": [1, "a", None, 2.5],
        "pydate": [__import__("datetime").date(2024, 1, 1), None, __import__("datetime").date(2024, 1, 3), __import__("datetime").date(2024, 1, 4)],
        "allna": [np.nan] * 4,
        "empty_str": ["", "", "", ""],
        "dup": [1, 2, 3, 4],
    }).rename(columns={"dup": "nan"})


def test_odd_data_is_strict_json_everywhere():
    s = Session()
    s.add_frames({"odd": odd_frame()})
    st = strict(s.state())
    cols = {c["label"]: c for c in st["sheets"][0]["columns"]}
    assert [c["label"] for c in st["sheets"][0]["columns"]].count("nan") == 2  # duplicate names survive
    r = strict(s.rows("odd", 0, 500))
    assert len(r["rows"]) == 4 and all(len(x) == len(st["sheets"][0]["columns"]) for x in r["rows"])
    names = [c["label"] for c in st["sheets"][0]["columns"]]
    col = lambda n, i=0: [row[[j for j, x in enumerate(names) if x == n][i]] for row in r["rows"]]
    assert col("nan") == [1.5, None, "inf", "-inf"] and col("nan", 1) == [1, 2, 3, 4]
    assert col("f32") == [0.1, 0.2, None, 3.0]
    assert col("int") == [1, -2, str(2**60), str(-(2**60))] and col("u64")[-1] == str(2**64 - 1)
    assert col("Int64") == [1, None, 3, str(2**60)] and col("boolean") == [True, None, False, True]
    assert col("str")[1] is None and col("str")[2] == {"text": "x" * 300, "long": True, "cut": True}
    assert col("obj")[0] == "[1, 2]" and col("obj")[2] is None
    assert col("date") == ["2024-01-01", "2024-01-02 10:30:00", None, "1999-12-31"] and col("midnight")[3] == "2024-01-04"
    assert col("tz") == ["2024-01-01 12:00:00+01:00", None, "2024-06-01 01:02:03+02:00", "2024-01-01 00:00:00+01:00"]  # one shape for the column
    assert col("td") == ["1 days 00:00:00", None, "0 days 02:00:00", "0 days 00:00:03"]
    assert col("period") == ["2024-01", "2024-02", "2024-03", "2024-04"]
    assert col("cat") == ["a", None, "b", "a"] and col("catnum") == [1, 2, 1, None]
    assert col("cplx")[0] == "(1+2j)" and col("dec")[0] == "1.5" and col("interval")[0] == "(0, 1]"
    assert col("pdna") == ["a", None, "b", "c"] and col("pydate")[:2] == ["2024-01-01", None]
    assert col("allna") == [None] * 4 and col("empty_str") == [""] * 4
    kinds = {c["label"]: c["kind"] for c in st["sheets"][0]["columns"]}
    assert kinds | {"nan": 0} == {
        "nan": 0, "f32": "number", "int": "number", "u64": "number", "Int64": "number", "bool": "bool", "boolean": "bool",
        "str": "text", "obj": "other", "nested": "other", "date": "date", "midnight": "date", "tz": "date", "td": "other",
        "period": "other", "cat": "category", "catnum": "category", "cplx": "other", "dec": "other", "interval": "other",
        "pdna": "text", "mixed": "text", "pydate": "date", "allna": "number", "empty_str": "text",
    }
    p = strict(s.profile("odd", list(range(len(names)))))
    assert len(p["profiles"]) == len(names)
    for prof, name in zip(p["profiles"], names):
        assert prof["count"] + prof["missing"] == 4, name
        assert prof["kind"] == kinds[name]
    assert strict(s.stats("odd", 0, 3, 0, len(names) - 1))["count"] > 0
    strict(s.copy("odd", 0, 3, 0, len(names) - 1))


def test_multiindex_columns_and_index_strict():
    df = pd.DataFrame(np.arange(8).reshape(4, 2), index=pd.MultiIndex.from_product([["a", "b"], [1, 2]]), columns=pd.MultiIndex.from_tuples([("x", "p"), ("x", "q")]))
    s = Session()
    s.add_frames({"m": df})
    st = strict(s.state())
    assert [c["label"] for c in st["sheets"][0]["columns"]] == ["x / p", "x / q"] and st["sheets"][0]["range_index"] is False
    assert strict(s.rows("m", 0, 10))["index"] == ["a / 1", "a / 2", "b / 1", "b / 2"]
    assert strict(s.profile("m", [0, 1]))
    assert s.copy("m", 0, 1, 0, 1)["text"] == "0\t1\n2\t3"


def test_datetime_index_and_range_index_flag():
    s = Session()
    s.add_frames({"t": pd.DataFrame({"a": [1, 2]}, index=pd.to_datetime(["2024-01-01", "2024-01-02 03:00"], format="ISO8601"))})
    assert strict(s.rows("t", 0, 5))["index"] == ["2024-01-01", "2024-01-02 03:00:00"]
    s.add_code("u = pd.DataFrame({'a': [1, 2]}, index=[5, 6])\nv = pd.DataFrame({'a': [1, 2]})")
    flags = {x["name"]: x["range_index"] for x in s.state()["sheets"]}
    assert flags == {"t": False, "u": False, "v": True}


def test_profiles_content():
    rng = np.random.default_rng(0)
    df = pd.DataFrame({
        "f": rng.normal(size=1000), "i": rng.integers(0, 100, 1000), "few": rng.integers(0, 3, 1000),
        "c": rng.choice(list("abcdefghijk"), 1000), "d": pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 400, 1000), unit="D"),
        "same": 5, "inf": [np.inf] * 500 + [1.0] * 500,
    })
    df.loc[:49, "f"] = np.nan
    s = Session()
    s.add_frames({"p": df})
    p = {x["col"]: x for x in s.profile("p", list(range(7)))["profiles"]}
    f = p[0]
    assert f["missing"] == 50 and f["count"] == 950 and len(f["bars"]) == 16 and sum(b["n"] for b in f["bars"]) == 950
    assert f["min"] < f["median"] < f["max"] and f["std"] > 0
    i = p[1]
    assert len(i["bars"]) == 16 and sum(b["n"] for b in i["bars"]) == 1000
    assert all(isinstance(b["lo"], int) and b["lo"] <= b["hi"] for b in i["bars"]) and i["bars"][0]["lo"] == i["min"] and i["bars"][-1]["hi"] == i["max"]
    assert [b["label"] for b in p[2]["bars"]] == ["0", "1", "2"] and p[2]["unique"] == 3
    c = p[3]
    assert len(c["bars"]) == 8 and c["other"] == 1000 - sum(b["n"] for b in c["bars"]) and c["bars"][0]["value"] in "abcdefghijk" and c["unique"] == 11
    d = p[4]
    assert d["min"] >= "2024-01-01" and len(d["bars"]) == 16 and all(len(b["lo"]) == 10 for b in d["bars"]) and sum(b["n"] for b in d["bars"]) == 1000
    assert len(p[5]["bars"]) == 1 and p[5]["bars"][0]["n"] == 1000 and "std" in p[5] and p[5]["std"] == 0
    assert p[6]["min"] == 1 and p[6]["max"] == 1 and p[6]["count"] == 1000  # infinities are counted but not summarised
    with pytest.raises(OpError):
        s.profile("p", [99])
    with pytest.raises(OpError):
        s.profile("nope", [0])


def test_stats_and_copy():
    df = pd.DataFrame({"a": [1, 2, 3, None], "b": ["x", "", None, "y"], "c": [1.5, np.inf, 2, 3], "d": pd.Series([True, False, True, True])})
    s = Session()
    s.add_frames({"df": df})
    assert s.stats("df", 0, 3, 0, 0) == {"count": 3, "blank": 1, "sum": 6, "mean": 2, "min": 1, "max": 3}
    assert s.stats("df", 0, 3, 1, 1) == {"count": 2, "blank": 2, "sum": None, "mean": None, "min": None, "max": None}
    assert s.stats("df", 3, 0, 2, 0)["sum"] == 6 + 6.5  # reversed corners are fine; inf is left out
    assert s.stats("df", 0, 3, 3, 3)["sum"] is None
    assert s.copy("df", 0, 1, 0, 1) == {"text": "1.0\t\nx\n2.0\t".replace("\nx\n", "\n")[:0] or "1.0\tx\n2.0\t"}
    s.add_code("df.loc[0, 'b'] = 'tab\\there \"q\"'")
    assert s.copy("df", 0, 0, 1, 1)["text"] == '"tab\there ""q"""'
    big = Session()
    big.add_code("big = pd.DataFrame(np.zeros((1001, 1000)))")
    with pytest.raises(OpError, match="too many"):
        big.copy("big", 0, 1000, 0, 999)


def test_rows_bounds(s):
    assert s.rows("sales", 1, 1)["index"] == ["1"]
    assert s.rows("sales", 5, 10)["rows"] == [] and s.rows("sales", -3, 2)["start"] == 0
    assert len(s.rows("sales", 0, 100000)["rows"]) == 3
    s.add_code("e = pd.DataFrame()")
    assert s.rows("e", 0, 10) == {"rev": s.rev, "start": 0, "index": [], "rows": []}
    s.add_code("z = pd.DataFrame(index=[1, 2])")
    assert s.rows("z", 0, 10)["rows"] == [[], []]


@pytest.mark.full
def test_big_frame_is_fast():
    n = 1_000_000
    rng = np.random.default_rng(1)
    s = Session()
    s.add_frames({"big": pd.DataFrame({
        "f": rng.normal(size=n), "i": rng.integers(0, 10**9, n), "s": rng.choice(["alpha", "beta", "gamma", "delta"], n),
        "u": pd.Series(rng.integers(0, 10**6, n)).astype(str), "d": pd.Timestamp("2020-01-01") + pd.to_timedelta(rng.integers(0, 10**6, n), unit="s"),
        "o": pd.Series(rng.integers(0, 50, n)).map(lambda x: [x]).astype(object),
    })})
    s.rows("big", 0, 10)
    t = time.perf_counter()
    for start in (0, 500_000, 999_000):
        s.rows("big", start, 200)
    per_rows = (time.perf_counter() - t) / 3
    assert per_rows < 0.02, per_rows
    for c in range(6):
        t = time.perf_counter()
        p = s.profile("big", [c])["profiles"][0]
        assert time.perf_counter() - t < 0.8, (c, time.perf_counter() - t)
    assert p["sampled"] and p["count"] == n
    t = time.perf_counter()
    s.stats("big", 0, n - 1, 0, 1)
    assert time.perf_counter() - t < 0.3
    t = time.perf_counter()
    s.state()
    assert time.perf_counter() - t < 0.5


def test_show_from_python(tmp_path):
    df = pd.DataFrame({"a": [1, 2]})
    import urllib.request

    session = bamboosheet.show(df, open_browser=False, block=False)
    try:
        assert session.url.startswith("http://127.0.0.1:") and session["df"]["a"].tolist() == [1, 2]
        assert session.state()["steps"][0]["code"] == "# df was passed in from Python" and not session.state()["can_undo"]
        session.add_code("df['b'] = 1")
        assert list(df.columns) == ["a"]
        if (Path(bamboosheet.__file__).parent / "static" / "index.html").exists():
            assert urllib.request.urlopen(session.url).status == 200
    finally:
        session.close()
    mine = pd.DataFrame({"x": [1]})
    s2 = bamboosheet.show(mine, open_browser=False, block=False, other=pd.Series([1, 2], name="s"))
    try:
        assert [x["name"] for x in s2.state()["sheets"]] == ["mine", "other"]
    finally:
        s2.close()
    with pytest.raises(TypeError):
        bamboosheet.show(open_browser=False, block=False, bad=[1])
    with pytest.raises(ValueError):
        bamboosheet.show(open_browser=False, block=False)


def test_real_ops_smoke():
    """Runs only when the ops/charts/formula modules exist."""
    try:
        from bamboosheet import charts, formula, ops  # noqa: F401
    except ImportError as e:
        pytest.skip(f"not there yet: {e}")
    s = Session()
    s.open(str(SALES))
    st = s.state()
    cols = [c["name"] for c in st["sheets"][0]["columns"]]
    s.add_op("sort", "sales", {"by": [{"col": cols.index("price"), "asc": False}]})
    s.add_op("set_cells", "sales", {"row": 0, "col": cols.index("price"), "values": [["5"]]})
    s.add_op("set_cells", "sales", {"row": 1, "col": cols.index("price"), "values": [["6"]]})
    assert s.state()["steps"][-1]["label"] == "Edit 2 cells"
    s.add_op("group", "sales", {"keys": [cols.index("region")], "aggs": [{"col": cols.index("price"), "fn": "sum"}]})
    assert len(s.state()["sheets"]) == 2
    s.add_chart({"kind": "bar", "sheet": "sales", "x": cols.index("region"), "y": [cols.index("price")], "agg": "sum"})
    st = s.state()
    assert s.render_chart(st["charts"][0]["id"])["image"]
    assert s.formula("sales", "=price*2")["code"]
    again = Session()
    p = ROOT / "tests" / "_smoke.py"
    try:
        p.write_text(s.script())
        again.load_script(p, ROOT)  # relative paths start at the session folder
    finally:
        p.unlink(missing_ok=True)
    pd.testing.assert_frame_equal(again["sales"], s["sales"])


# ================================================================== revision 1: live formulas


def formulas(s, sheet="sales"):
    return {c["name"]: c["formula"] for sh in s.state()["sheets"] if sh["name"] == sheet for c in sh["columns"] if c["formula"]}


@pytest.fixture
def book():
    """sales(price, qty) + total = price*qty + big = total*10, all made through real ops."""
    pytest.importorskip("bamboosheet.ops")
    s = Session()
    s.add_code('sales = pd.DataFrame({"price": [1.0, 2.0, 3.0, 4.0], "qty": [2, 3, 4, 5]})')
    s.add_op("add_column", "sales", {"name": "total", "formula": "=price*qty"})
    s.add_op("add_column", "sales", {"name": "big", "formula": "=total*10"})
    return s


def edit(s, row, col, value, sheet="sales"):
    return s.add_op("set_cells", sheet, {"row": row, "col": col, "values": [[value]]})


def test_formula_is_remembered_in_the_code_and_shown(book):
    st = book.state()
    assert st["steps"][1]["code"].splitlines()[0] == '# fx sales "total" =price*qty'
    assert formulas(book) == {"total": "=price*qty", "big": "=total*10"}


def test_chain_follows_an_edit_in_order(book):
    st = edit(book, 0, 0, "10")
    code = st["steps"][-1]["code"]
    assert code.splitlines()[1:] == ['sales["total"] = sales["price"] * sales["qty"]', 'sales["big"] = sales["total"] * 10'], code
    assert book["sales"]["big"].tolist() == [200, 60, 120, 200]
    assert book["sales"]["total"].tolist() == [20, 6, 12, 20]
    assert formulas(book).keys() == {"total", "big"}  # still live


def test_edit_only_recalculates_what_reads_the_change(book):
    st = edit(book, 1, 1, "7")  # qty
    assert [l for l in st["steps"][-1]["code"].splitlines() if l.startswith("sales[")] == [
        'sales["total"] = sales["price"] * sales["qty"]', 'sales["big"] = sales["total"] * 10']
    book.add_code("sales['note'] = 'x'")
    book.add_op("add_column", "sales", {"name": "double", "formula": "=price*2"})
    st = edit(book, 0, 1, "9")  # qty again: `double` does not read it
    assert 'sales["double"]' not in st["steps"][-1]["code"] and 'sales["total"]' in st["steps"][-1]["code"]


def test_hand_overridden_cell_stops_being_live_and_dependents_follow(book):
    st = edit(book, 2, 2, "999")  # type over a total
    assert formulas(book).keys() == {"big"}  # total is no longer live, big still follows total
    assert book["sales"]["total"].tolist() == [2, 6, 999, 20]
    assert book["sales"]["big"].tolist() == [20, 60, 9990, 200]
    assert 'sales["big"] = ' in st["steps"][-1]["code"] and 'sales["total"] = ' not in st["steps"][-1]["code"]
    edit(book, 0, 0, "100")  # total is dead: price changes do not touch it
    assert book["sales"]["total"].tolist() == [2, 6, 999, 20]
    # the formula can be set again, which makes it live again
    book.add_op("set_column", "sales", {"col": 2, "formula": "=price*qty"})
    assert formulas(book).keys() == {"total", "big"} and book["sales"]["total"].tolist() == [200, 6, 12, 20]


def test_nan_in_inputs_and_blank_cells(book):
    edit(book, 1, 0, "")  # clear a price
    assert book["sales"]["total"].isna().tolist() == [False, True, False, False]
    assert book["sales"]["big"].isna().tolist() == [False, True, False, False]
    assert formulas(book).keys() == {"total", "big"}  # NaN == NaN for the liveness check
    edit(book, 1, 0, "5")
    assert book["sales"]["total"].tolist() == [2, 15, 12, 20]


def test_renamed_source_column_keeps_the_formula_and_deleted_ends_it(book):
    book.add_op("rename_column", "sales", {"col": 0, "name": "cost"})
    assert formulas(book)["total"] == "=cost*qty" and formulas(book).keys() == {"total", "big"}
    st = edit(book, 0, 0, "50")  # cost[0] = 50, qty = 2
    assert book["sales"]["total"].tolist()[0] == 100 and 'sales["total"] = sales["cost"] * sales["qty"]' in st["steps"][-1]["code"]
    book.undo()
    book.undo()
    assert formulas(book).keys() == {"total", "big"}
    book.add_op("delete_columns", "sales", {"cols": [1]})  # qty
    assert formulas(book).keys() == {"big"}
    book.add_op("delete_columns", "sales", {"cols": [1]})  # total itself
    assert formulas(book) == {}
    st = edit(book, 0, 0, "3")
    assert st["steps"][-1]["code"].count("\n") == 0


def test_formula_columns_never_read_themselves(book):
    book.add_op("set_column", "sales", {"col": 2, "formula": "=total+1"})
    assert "total" not in formulas(book)
    st = edit(book, 0, 0, "5")
    assert 'sales["total"]' not in st["steps"][-1]["code"]


def test_sorted_and_filtered_sheets_keep_formulas_live(book):
    book.add_op("sort", "sales", {"by": [{"col": 0, "asc": False}]})
    assert formulas(book).keys() == {"total", "big"}
    st = edit(book, 0, 0, "1")
    assert book["sales"]["price"].tolist() == [1, 3, 2, 1] and book["sales"]["total"].tolist() == [5, 12, 6, 2]
    book.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "gt", "value": "2"}], "match": "all"})
    assert len(book["sales"]) == 3 and formulas(book).keys() == {"total", "big"}
    edit(book, 0, 1, "100")  # index labels are no longer 0..n: the op writes by label, the formulas still follow
    assert book["sales"]["total"].tolist() == [100, 12, 6] and book["sales"]["big"].tolist() == [1000, 120, 60]


def test_inserted_rows(book):
    book.add_op("insert_rows", "sales", {"at": 1, "count": 2})
    assert len(book["sales"]) == 6 and formulas(book).keys() == {"total", "big"}
    assert book["sales"]["total"].isna().sum() == 2
    edit(book, 1, 0, "4")
    edit(book, 1, 1, "5")
    assert book["sales"]["total"].tolist()[1] == 20 and book["sales"]["big"].tolist()[1] == 200


def test_fill_down_fill_missing_replace_and_text_recalculate(book):
    book.add_op("fill_down", "sales", {"row0": 0, "row1": 3, "col0": 0, "col1": 0})
    assert book["sales"]["total"].tolist() == [2, 3, 4, 5]
    s = Session()
    s.add_code('d = pd.DataFrame({"a": [1.0, None, 3.0], "t": ["x", "y", "z"]})')
    s.add_op("add_column", "d", {"name": "b", "formula": "=a*2"})
    s.add_op("add_column", "d", {"name": "u", "formula": "=UPPER(t)"})
    s.add_op("fill_missing", "d", {"cols": [0], "method": "zero"})
    assert s["d"]["b"].tolist() == [2, 0, 6]
    s.add_op("replace", "d", {"cols": [1], "find": "x", "replace": "q", "whole_cell": True})
    assert s["d"]["u"].tolist() == ["Q", "Y", "Z"] and formulas(s, "d").keys() == {"b", "u"}
    s.add_op("text", "d", {"cols": [1], "how": "upper"})
    assert formulas(s, "d").keys() == {"b", "u"}


def test_folded_edits_keep_each_recalculation_once_at_the_end(book):
    for i in range(5):
        st = edit(book, i % 4, 0, str(10 + i))
    step = st["steps"][-1]
    assert step["label"] == "Edit 5 cells" and len(st["steps"]) == 4
    lines = step["code"].splitlines()
    assert lines[-2:] == ['sales["total"] = sales["price"] * sales["qty"]', 'sales["big"] = sales["total"] * 10']
    assert sum(l.startswith('sales["total"]') for l in lines) == 1 and sum(l.startswith('sales["big"]') for l in lines) == 1
    assert [l for l in lines if "loc[" in l] == [l for l in lines[:-2]]  # edits first, recalculations after
    expected = book["sales"].copy()
    # replay from the document gives the same sheet
    other = Session()
    for st_ in st["steps"]:
        other.add_code(st_["code"])
    pd.testing.assert_frame_equal(other["sales"], expected)
    # each folded edit undoes on its own, formulas included
    st = book.undo()
    assert st["steps"][-1]["label"] == "Edit 4 cells"
    assert book["sales"]["price"].tolist() == [10, 11, 12, 13] and book["sales"]["total"].tolist() == [20, 33, 48, 65]
    assert formulas(book).keys() == {"total", "big"}
    book.redo()
    pd.testing.assert_frame_equal(book["sales"], expected)


def test_typing_over_a_recalculated_column_does_not_fold(book):
    edit(book, 0, 0, "10")
    st = edit(book, 1, 2, "77")  # a total, which the previous step had just recalculated
    assert len(st["steps"]) == 5 and st["steps"][-1]["label"] == "Edit total"
    assert book["sales"]["total"].tolist() == [20, 77, 12, 20]


def test_undo_redo_and_flags(book):
    edit(book, 0, 0, "10")
    assert book["sales"]["big"][0] == 200
    book.undo()
    assert book["sales"]["big"][0] == 20 and formulas(book).keys() == {"total", "big"}
    book.redo()
    assert book["sales"]["big"][0] == 200
    book.undo(), book.undo()  # back before `big` existed
    assert formulas(book) == {"total": "=price*qty"}


def test_script_round_trip_keeps_formulas_live(book, tmp_path):
    edit(book, 0, 0, "10")
    p = tmp_path / "f.py"
    p.write_text(book.script())
    s2 = Session()
    s2.load_script(p)
    pd.testing.assert_frame_equal(s2["sales"], book["sales"])
    assert formulas(s2) == formulas(book)
    edit(s2, 1, 0, "20")
    assert s2["sales"]["big"].tolist() == [200, 600, 120, 200]
    edit(book, 1, 0, "20")
    pd.testing.assert_frame_equal(s2["sales"], book["sales"])
    # and the script still runs on its own
    (tmp_path / "run.py").write_text(book.script().replace("# %%\n", "# %%\nimport matplotlib\nmatplotlib.use('Agg')\n", 1))
    r = subprocess.run([sys.executable, str(tmp_path / "run.py")], capture_output=True, text=True, cwd=tmp_path, env={"PATH": ""})
    assert r.returncode == 0, r.stderr


def test_formula_on_its_own_sheet_only(book):
    book.add_code("other = sales.copy()")
    edit(book, 0, 0, "50", sheet="other")
    assert book["sales"]["total"].tolist() == [2, 6, 12, 20]  # other is not a formula sheet


def test_state_has_index_name_and_decimals():
    s = Session()
    s.add_code("t = pd.DataFrame({'a': [1.5, 2.25, 3.0], 'b': [1, 2, 3], 'c': [0.1 + 0.2, 0.5, 1.0], 'd': [1 / 3, 2 / 3, 1.0], 'e': ['x', 'y', 'z'], 'f': [1e6, 2e6, 3.5e6]})"
               "\nu = t.set_index('e')\nv = u.copy()\nv.index.name = None\nm = pd.DataFrame({'a': [1]}, index=pd.MultiIndex.from_tuples([(1, 2)], names=['p', 'q']))")
    names = {x["name"]: x["index_name"] for x in s.state()["sheets"]}
    assert names == {"t": "", "u": "e", "v": "", "m": "p, q"}
    p = {x["col"]: x["decimals"] for x in s.profile("t", [0, 1, 2, 3, 4, 5])["profiles"]}
    assert p == {0: 2, 1: 0, 2: 1, 3: 6, 4: None, 5: 0}  # text has no decimals
    assert s.profile("t", [0])["profiles"][0]["decimals"] == 2


# ================================================================== revision 1: unique, preview, charts, paths, files


def test_unique_values(s):
    s.add_code("""t = pd.DataFrame({'c': ['b', 'a', 'b', None, 'c', 'b', 'a'], 'n': [1.0, 2.5, 1.0, None, 1.0, 2.5, 7.0],
                      'd': pd.to_datetime(['2024-01-01'] * 3 + [None] + ['2024-01-02'] * 3), 'o': [[1], [1], [2], [2], [2], [3], [3]]})""")
    u = s.unique("t", 0)
    assert u == {"values": [{"value": "b", "text": "b", "n": 3}, {"value": "a", "text": "a", "n": 2}, {"value": "c", "text": "c", "n": 1}], "distinct": 3, "missing": 1}
    assert s.unique("t", 0, "B")["values"] == [{"value": "b", "text": "b", "n": 3}] and s.unique("t", 0, "B")["distinct"] == 1
    assert s.unique("t", 0, limit=2)["distinct"] == 3 and len(s.unique("t", 0, limit=2)["values"]) == 2
    n = s.unique("t", 1)
    assert [(v["value"], v["text"], v["n"]) for v in n["values"]] == [(1, "1", 3), (2.5, "2.5", 2), (7, "7", 1)]
    assert [(v["text"]) for v in s.unique("t", 2)["values"]] == ["2024-01-01", "2024-01-02"]
    with pytest.raises(OpError):
        s.unique("t", 9)
    json.dumps(s.unique("t", 1), allow_nan=False)
    s.add_code("big = pd.DataFrame({'k': np.arange(5000) % 1500})")
    assert len(s.unique("big", 0, limit=5000)["values"]) == 1000  # capped


def test_unique_text_is_accepted_back_by_filter(book):
    pytest.importorskip("bamboosheet.ops")
    s = Session()
    s.add_code("t = pd.DataFrame({'n': [1.0, 2.5, 2.5], 'd': pd.to_datetime(['2024-01-01', '2024-02-03', '2024-02-03']), 'b': [True, False, False]})")
    for col in range(3):
        v = s.unique("t", col)["values"][0]
        s.add_op("filter", "t", {"conditions": [{"col": col, "op": "eq", "value": v["text"]}], "match": "all", "into": f"f{col}"})
        assert len(s[f"f{col}"]) == v["n"]


def test_op_preview_result(stub_ops, s):
    out = s.op_preview("sort", "sales", {"col": 0}, result=True)
    assert out["result"] == {"columns": ["a", "b"], "kinds": ["number", "text"], "rows": [[1, "y"], [2, "z"], [3, "x"]], "total_rows": 3, "decimals": [0, None]}
    assert "result" not in s.op_preview("sort", "sales", {"col": 0})
    assert s.state()["steps"][-1]["label"].startswith("Code") and len(s.state()["steps"]) == 1  # not applied
    assert sheet(s)["a"].tolist() == [3, 1, 2]
    bad = s.op_preview("boom", "sales", {}, result=True)
    assert "ValueError: boom" in bad["result_error"] and "result" not in bad
    s.add_code("big = pd.DataFrame({'x': range(100)})")
    r = s.op_preview("new_sheet", None, {"name": "fresh"}, result=True)["result"]
    assert r["columns"] == ["A"] and r["total_rows"] == 2


def test_chart_params_update_and_labels(stub_ops, s):
    p = {"sheet": "sales", "y": "a"}
    st = s.add_chart(p)
    c = st["charts"][0]
    assert c["params"] == p and c["label"] == "Chart of a"
    p["y"] = "zzz"  # the caller's dict is not shared
    assert s.state()["charts"][0]["params"] == {"sheet": "sales", "y": "a"}
    st = s.update_chart(c["id"], {"sheet": "sales", "y": "b"})
    assert st["charts"][0]["label"] == "Chart of b" and st["charts"][0]["params"]["y"] == "b" and st["charts"][0]["id"] == c["id"]
    st = s.edit_chart(c["id"], "plt.plot(sales['a'])\nplt.title('Hand made')")
    assert st["charts"][0]["params"] is None and st["charts"][0]["label"] == "Hand made"
    st = s.edit_chart(c["id"], "plt.plot(sales['a'])")  # no title: the label stays
    assert st["charts"][0]["label"] == "Hand made"
    assert s.undo()["charts"][0]["label"] == "Hand made" and s.undo()["charts"][0]["params"] == {"sheet": "sales", "y": "b"}
    with pytest.raises(OpError):
        s.update_chart(99, p)
    assert "# %% [chart] Chart of b" in s.script() and "params" not in s.script()


def test_paths_are_relative_inside_the_session_folder(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "d.csv").write_text("a,b\n1,2\n")
    (tmp_path / "sub" / "e.csv").write_text("a,b\n3,4\n")
    other = tmp_path.parent / (tmp_path.name + "_elsewhere")
    other.mkdir()
    (other / "f.csv").write_text("a\n1\n")
    s = Session(cwd=tmp_path)
    s.open(str(tmp_path / "d.csv"))
    s.open(str(tmp_path / "sub" / "e.csv"))
    s.open(str(other / "f.csv"))
    codes = [x["code"] for x in s.state()["steps"]]
    assert codes[0] == 'd = pd.read_csv("d.csv")' and codes[1] == 'e = pd.read_csv("sub/e.csv")'
    assert codes[2] == f'f = pd.read_csv("{other / "f.csv"}")'
    assert s["d"]["a"].tolist() == [1]  # it ran with the session folder as working directory
    s.save_data("d", str(tmp_path / "out.csv"))
    assert s.state()["saves"][0]["code"] == 'd.to_csv("out.csv", index=False)' and (tmp_path / "out.csv").exists()
    save = tmp_path / "doc.py"
    s.save_script(str(save))
    (tmp_path / "out.csv").unlink()
    # run from that folder as a plain script
    r = subprocess.run([sys.executable, "doc.py"], cwd=tmp_path, capture_output=True, text=True, env={"PATH": "", "MPLBACKEND": "Agg"})
    assert r.returncode == 0, r.stderr
    # opened from another process folder: its folder becomes the session folder
    s2 = Session(cwd=other)
    st = s2.load_script(save)
    assert st["cwd"] == str(tmp_path.resolve()) and s2["d"]["b"].tolist() == [2]
    # a failing load leaves the folder alone
    bad = other / "bad.py"
    bad.write_text("# %% x\nraise ValueError('no')\n")
    with pytest.raises(OpError):
        s2.load_script(bad)
    assert s2.cwd == tmp_path.resolve() and s2.state()["cwd"] == str(tmp_path.resolve())


def test_exec_does_not_leak_the_working_directory(tmp_path):
    before = os.getcwd()
    s = Session(cwd=tmp_path)
    s.add_code("import os\nwhere = os.getcwd()\nwhere")
    assert s.state()["steps"][-1]["output"].strip("'\n") == str(tmp_path.resolve()) and os.getcwd() == before
    with pytest.raises(OpError):
        s.add_code("1/0")
    assert os.getcwd() == before


# ------------------------------------------------------------------ stop


def test_stop_interrupts_and_leaves_the_document_alone(s):
    before = s.state()
    box = {}

    def run():
        try:
            s.add_code("sales['z'] = 1\nwhile True:\n    pass")
        except OpError as e:
            box["err"] = e

    t = threading.Thread(target=run)
    t.start()
    for _ in range(200):
        time.sleep(0.02)
        if s.stop()["stopped"]:
            break
    t.join(5)
    assert not t.is_alive() and isinstance(box["err"], sess.Stopped) and str(box["err"]) == "Stopped."
    assert s.state() == before and "z" not in sheet(s).columns
    assert s.stop() == {"stopped": False}
    assert s.add_code("1 + 1")["steps"][-1]["output"] == "2\n"  # the next request is untouched


def test_stop_works_while_the_session_lock_is_held(s):
    done = threading.Event()

    def run():
        with pytest.raises(OpError, match="Stopped"):
            s.add_code("while True:\n    pass")
        done.set()

    threading.Thread(target=run, daemon=True).start()
    time.sleep(0.3)
    t0 = time.perf_counter()
    assert s.stop()["stopped"] and done.wait(5) and time.perf_counter() - t0 < 2


def test_a_late_stop_never_hits_a_later_request(s):
    """stop() hammered from another thread while short requests run: whatever it hits, nothing leaks past a request."""
    stop, hits, errors = threading.Event(), [], []

    def hammer():
        while not stop.is_set():
            s.stop()
            time.sleep(0.0001)  # still many stops per request, without starving it of the interpreter

    h = threading.Thread(target=hammer)
    h.start()
    try:
        for i in range(100):
            try:
                s.add_code(f"v{i} = sum(range(2000))")
            except sess.Stopped:
                hits.append(i)
            try:  # plain Python between requests: a leaked interrupt would surface here
                sum(x * x for x in range(3000))
                s.state()
                s.rows("sales", 0, 5)
            except BaseException as e:  # noqa: BLE001
                errors.append((i, e))
    finally:
        stop.set()
        h.join()
    assert not errors, errors[:3]
    time.sleep(0.05)
    assert sum(range(100000)) and s.add_code("7")["steps"][-1]["output"] == "7\n"


# ------------------------------------------------------------------ complete


def test_complete_names_attributes_columns(s):
    s.add_code("sales['Unit price'] = 1\nother = 5\ndef helper(x):\n    return x")

    def texts(code, pos=None):
        r = s.complete(code, len(code) if pos is None else pos)
        return r["start"], [i["text"] for i in r["items"]], {i["text"]: i["kind"] for i in r["items"]}

    start, names, kinds = texts("sal")
    assert start == 0 and names[0] == "sales" and kinds["sales"] == "sheet"
    assert "other" in texts("oth")[1] and texts("hel")[2]["helper"] == "function"
    assert texts("p")[1][:2] == ["pd", "plt"] and texts("pr")[2]["print"] == "builtin" and texts("whi")[2]["while"] == "keyword"
    start, names, kinds = texts("x = sales.so")
    assert start == 10 and "sort_values" in names and kinds["sort_values"] == "method"
    assert "T" in texts("sales.T")[1] and texts("sales.")[2]["a"] == "column"
    assert texts("sales.a")[1][0] == "a" and "Unit price" not in texts("sales.")[1]
    assert "str" in texts('sales["b"].st')[1] and "upper" in texts('sales["b"].str.up')[1]
    assert "mean" in texts("np.me")[1] and texts("np.me")[2]["mean"] in ("method", "attribute")
    assert texts("sales.a.", )[1]  # a column through attribute access
    # columns inside strings
    for code in ('sales["', "sales.loc[:, \"", 'sales.groupby("', 'sales.sort_values(by="', "sales[['a', '", 'sales[sales["'):
        start, names, kinds = texts(code)
        assert start == len(code) and names == ["a", "b", "Unit price"] and set(kinds.values()) == {"column"}, code
    assert texts('sales["U')[1] == ["Unit price"] and texts('sales["unit')[1] == ["Unit price"]
    assert texts("print('")[1] == [] and texts("# sal")[1] == [] and texts("x = 5")[1] == [] and texts("")[1] == []
    # multi line and a cursor in the middle
    code = "x = 1\nsales.so\ny = 2"
    assert texts(code, code.index("so") + 2)[0] == code.index("so") and "sort_index" in texts(code, code.index("so") + 2)[1]
    assert s.complete("sales.", 999)["items"] and s.complete("sales.", -5) == {"start": 0, "items": []}


def test_complete_never_runs_user_code_or_side_effecting_properties(s):
    s.add_code("""calls = []
class Thing:
    @property
    def boom(self):
        calls.append(1)
        return self
    def method(self):
        return 1
    def __getattr__(self, name):
        calls.append(name)
        raise AttributeError(name)
thing = Thing()
def make():
    calls.append('make')
    return Thing()
""")
    assert "boom" in [i["text"] for i in s.complete("thing.", 6)["items"]]
    assert s.complete("thing.boom.", 11)["items"] == []  # would need to run the property
    assert s.complete("make().", 7)["items"] == []  # calls are never made
    assert s.complete("thing.nothing.", 14)["items"] == []
    assert s.add_code("calls")["steps"][-1]["output"].strip() == "[]"
    t = time.perf_counter()
    for _ in range(20):
        s.complete("sales.", 6)
        s.complete("np.", 3)
    assert (time.perf_counter() - t) / 40 < 0.02


# ------------------------------------------------------------------ last session


def test_autosave_and_recover(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    s = Session(cwd=tmp_path)
    assert not s.state()["recoverable"]
    s.add_code("x = pd.DataFrame({'a': [1, 2]})")
    last = state / "bamboosheet" / "last.py"
    assert last.is_file() and not list(last.parent.glob("*.tmp"))
    assert "x = pd.DataFrame" in last.read_text() and last.read_text().startswith("# bamboosheet folder: ")
    s.add_code("y = x * 2")
    s.undo(), s.undo()  # an empty document does not wipe the file
    assert "x = pd.DataFrame" in last.read_text()
    fresh = Session(cwd=tmp_path / ".")
    st = fresh.state()
    assert st["steps"] == [] and st["recoverable"] is True
    st = fresh.recover()
    assert [x["code"] for x in st["steps"]] == ["x = pd.DataFrame({'a': [1, 2]})"] and not st["recoverable"] and fresh["x"]["a"].tolist() == [1, 2]
    assert fresh.state()["can_undo"] is True
    with pytest.raises(OpError, match="no earlier session"):
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "nothing"))
        Session().recover()


def test_autosave_skips_passed_in_frames_and_survives_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    s = Session()
    s.add_frames({"df": pd.DataFrame({"a": [1]})})
    s.add_code("df['b'] = 1")
    assert not (tmp_path / "state").exists()
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocked))  # not a folder: silently nothing
    Session().add_code("x = 1")
    quiet = Session(autosave=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state2"))
    quiet.add_code("x = 1")
    assert not (tmp_path / "state2").exists()


def test_recover_restores_the_session_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "d.csv").write_text("a\n1\n2\n")
    s = Session(cwd=tmp_path / "data")
    s.open(str(tmp_path / "data" / "d.csv"))
    assert 'pd.read_csv("d.csv")' in s.state()["steps"][0]["code"]
    other = Session(cwd=tmp_path)
    assert other.recover()["cwd"] == str((tmp_path / "data").resolve()) and other["d"]["a"].tolist() == [1, 2]


# ================================================================== revision 2: step_update and friends


@pytest.fixture
def shop():
    """sales(price, qty, region) with total = price*qty, then a sort, all through ops."""
    pytest.importorskip("bamboosheet.ops")
    s = Session()
    s.add_code('sales = pd.DataFrame({"price": [3.0, 1.0, 2.0, 5.0, 4.0], "qty": [2, 3, 4, 5, 6], "region": list("NSNSE")})')
    s.add_op("add_column", "sales", {"name": "total", "formula": "=price*qty"})
    return s


def step_of(s, label_start):
    return next(x for x in s.state()["steps"] if x["label"].startswith(label_start))


def snapshot(s):
    return s.state()["steps"], {n: s[n].copy() for n in [x["name"] for x in s.state()["sheets"]]}


def test_steps_remember_op_sheet_params_but_scripts_do_not(shop):
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    st = shop.state()
    by_label = {x["label"]: x for x in st["steps"]}
    srt = next(x for x in st["steps"] if x["op"] == "sort")
    assert srt["sheet"] == "sales" and srt["params"] == {"by": [{"col": 0, "asc": True}]}
    assert st["steps"][0]["op"] is None and st["steps"][0]["params"] is None  # hand code
    srt["params"]["by"].clear()  # the answer is a copy
    assert next(x for x in shop.state()["steps"] if x["op"] == "sort")["params"]["by"]
    for _ in range(3):
        st = edit(shop, 0, 0, "7")
    assert st["steps"][-1]["op"] is None and st["steps"][-1]["label"] == "Edit 3 cells"  # folded: no settings any more
    assert shop.edit_step(srt["id"], "sales = sales.sort_values('qty')")["steps"][2]["op"] is None  # hand edit
    assert "params" not in shop.script() and "sort" in shop.script()
    assert by_label  # silence


def test_update_sort_in_the_middle_keeps_later_label_edits_on_their_rows(shop):
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    edit(shop, 0, 0, "99")  # the cheapest row (label 1) gets price 99
    edit(shop, 3, 1, "50")  # row at position 3 in that order
    expected = shop["sales"].sort_index()
    assert expected.loc[1, "price"] == 99 and expected.loc[4, "qty"] == 50
    sid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort")
    shop.update_step(sid, {"by": [{"col": 0, "asc": False}]})
    after = shop["sales"]
    assert after.index.tolist() == [3, 4, 0, 2, 1]  # the original prices, high to low
    pd.testing.assert_frame_equal(after.sort_index(), expected)  # the same cells changed, whatever the order
    assert (after["total"] == after["price"] * after["qty"]).all() and formulas(shop).keys() == {"total"}
    shop.undo()
    assert shop["sales"].index.tolist() == [1, 2, 0, 4, 3]
    pd.testing.assert_frame_equal(shop["sales"].sort_index(), expected)
    shop.redo()
    assert shop["sales"].index.tolist() == [3, 4, 0, 2, 1]


def test_update_filter_that_removes_a_row_a_later_edit_names_is_refused(shop):
    shop.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "ge", "value": "3"}], "match": "all"})  # drops label 0
    edit(shop, 0, 0, "10")  # position 0 is label 1
    before = snapshot(shop)
    rev = shop.rev
    sid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "filter")
    with pytest.raises(OpError, match=r"Step \d .*so nothing was changed\. .*row that is gone"):
        shop.update_step(sid, {"conditions": [{"col": 1, "op": "ge", "value": "4"}], "match": "all"})  # drops label 1 too
    assert shop.rev == rev and shop.state()["steps"] == before[0]
    pd.testing.assert_frame_equal(shop["sales"], before[1]["sales"])
    assert shop["sales"]["price"].iloc[0] == 10 and len(shop["sales"]) == 4
    # removing the filter step altogether: the edit still lands on the same row
    shop.delete_step(sid)
    assert shop["sales"].loc[1, "price"] == 10 and len(shop["sales"]) == 5 and shop["sales"].loc[1, "total"] == 30


def test_a_label_edit_never_adds_a_row_when_replayed(shop):
    shop.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "ge", "value": "3"}], "match": "all"})
    edit(shop, 2, 0, "10")  # label 3
    sid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "filter")
    with pytest.raises(OpError):
        shop.update_step(sid, {"conditions": [{"col": 1, "op": "le", "value": "3"}], "match": "all"})
    assert len(shop["sales"]) == 4
    shop.add_code("sales.loc[99, 'price'] = 1")  # hand code is the user's business, not an op edit
    assert len(shop["sales"]) == 5


def test_update_formula_definition_regenerates_later_recalculation(shop):
    edit(shop, 0, 0, "10")
    assert 'sales["total"] = sales["price"] * sales["qty"]' in shop.state()["steps"][-1]["code"]
    sid = step_of(shop, "Add column")["id"]
    st = shop.update_step(sid, {"name": "total", "formula": "=price*qty*100"})
    assert shop["sales"]["total"].tolist() == [2000, 300, 800, 2500, 2400]
    assert st["steps"][-1]["code"].splitlines()[-1] == 'sales["total"] = sales["price"] * sales["qty"] * 100'
    assert formulas(shop) == {"total": "=price*qty*100"}
    edit(shop, 1, 0, "2")
    assert shop["sales"]["total"].tolist()[1] == 600
    shop.undo()
    assert shop["sales"]["total"].tolist() == [2000, 300, 800, 2500, 2400] and formulas(shop) == {"total": "=price*qty*100"}
    shop.undo()  # back to the original definition
    assert shop["sales"]["total"].tolist() == [20, 3, 8, 25, 24] and formulas(shop) == {"total": "=price*qty"}


def test_update_that_renames_the_formula_column_stops_recalculating_the_old_name(shop):
    edit(shop, 0, 0, "10")
    sid = step_of(shop, "Add column")["id"]
    st = shop.update_step(sid, {"name": "amount", "formula": "=price*qty"})
    assert list(shop["sales"].columns) == ["price", "qty", "region", "amount"] and shop["sales"]["amount"][0] == 20
    assert 'sales["amount"]' in st["steps"][-1]["code"] and 'sales["total"]' not in st["steps"][-1]["code"]
    assert formulas(shop) == {"amount": "=price*qty"}


def test_delete_the_formula_step_drops_recalculation_from_later_steps(shop):
    edit(shop, 0, 0, "10")
    st = shop.delete_step(step_of(shop, "Add column")["id"])
    assert "total" not in st["steps"][-1]["code"] and list(shop["sales"].columns) == ["price", "qty", "region"]
    assert shop["sales"]["price"][0] == 10 and formulas(shop) == {}
    shop.undo()
    assert list(shop["sales"].columns)[-1] == "total" and shop["sales"]["total"][0] == 20 and formulas(shop).keys() == {"total"}


def test_deleting_a_step_others_depend_on_is_refused_and_changes_nothing(shop):
    shop.add_op("add_column", "sales", {"name": "big", "formula": "=total*10"})
    before = snapshot(shop)
    with pytest.raises(OpError, match=r'Step 3 needs something this step made \("total"\), so nothing was changed'  ):
        shop.delete_step(step_of(shop, "Add column total")["id"])
    assert shop.state()["steps"] == before[0]
    pd.testing.assert_frame_equal(shop["sales"], before[1]["sales"])
    assert formulas(shop).keys() == {"total", "big"}


def test_update_after_a_column_was_deleted_later(shop):
    shop.add_op("delete_columns", "sales", {"cols": [2]})
    edit(shop, 0, 0, "11")
    sid = step_of(shop, "Add column")["id"]
    shop.update_step(sid, {"name": "total", "formula": "=price+qty"})
    assert list(shop["sales"].columns) == ["price", "qty", "total"] and shop["sales"]["total"][0] == 13
    with pytest.raises(OpError):
        shop.update_step(step_of(shop, "Delete")["id"], {"cols": [7]})
    assert list(shop["sales"].columns) == ["price", "qty", "total"]
    shop.undo()
    assert shop["sales"]["total"][0] == 22


def test_update_a_step_that_makes_or_deletes_sheets(shop):
    shop.add_op("group", "sales", {"keys": [2], "aggs": [{"col": 1, "fn": "sum"}], "into": "by_region"})
    shop.add_op("duplicate_sheet", "by_region", {"name": "copy"})
    gid = step_of(shop, "Group")["id"]
    before = snapshot(shop)
    with pytest.raises(OpError):  # the copy step needs by_region
        shop.update_step(gid, {"keys": [2], "aggs": [{"col": 1, "fn": "sum"}], "into": "other"})
    assert shop.state()["steps"] == before[0] and [x["name"] for x in shop.state()["sheets"]] == ["sales", "by_region", "copy"]
    shop.add_op("delete_sheet", "copy", {})
    assert [x["name"] for x in shop.state()["sheets"]] == ["sales", "by_region"]
    st = shop.update_step(gid, {"keys": [2], "aggs": [{"col": 1, "fn": "max"}], "into": "by_region"})
    assert st["select"] == "by_region" and shop["by_region"].set_index("region").iloc[:, 0].to_dict() == {"E": 6, "N": 4, "S": 5}
    shop.undo()
    assert [x["name"] for x in shop.state()["sheets"]] == ["sales", "by_region"]


def test_every_step_update_is_one_undo(shop):
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    edit(shop, 0, 0, "7")
    states = [shop["sales"].copy()]
    sid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort")
    for asc in (False, True, False):
        shop.update_step(sid, {"by": [{"col": 0, "asc": asc}]})
    for _ in range(3):
        shop.undo()
    pd.testing.assert_frame_equal(shop["sales"], states[0])
    assert shop.state()["can_undo"]


def test_update_without_settings_is_refused(shop):
    with pytest.raises(OpError, match="no settings"):
        shop.update_step(shop.state()["steps"][0]["id"], {})
    with pytest.raises(OpError, match="no longer exists"):
        shop.update_step(98765, {})


def test_notice_when_rows_are_renumbered_before_label_edits(shop):
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    shop.add_op("reset_index", "sales", {"drop": True})
    st = edit(shop, 1, 0, "9")
    assert st["notice"] is None  # the call that edits does not warn
    sid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort")
    st = shop.update_step(sid, {"by": [{"col": 0, "asc": False}]})
    assert st["notice"] == "Rows were renumbered after this step, so later cell edits may now sit on other rows. Check them, or undo."
    assert shop.state()["notice"] is None  # only in the answer of the call that caused it
    st = shop.delete_step(sid)
    assert st["notice"] and "renumbered" in st["notice"]
    assert shop.undo()["notice"] is None


def test_no_notice_without_renumbering_or_for_the_last_step(shop):
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    edit(shop, 1, 0, "9")
    sid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort")
    assert shop.update_step(sid, {"by": [{"col": 0, "asc": False}]})["notice"] is None  # labels stay with rows
    last = shop.state()["steps"][-1]
    assert shop.edit_step(last["id"], "sales.loc[1, 'price'] = 5")["notice"] is None
    shop.add_code("sales = sales.reset_index(drop=True)")
    st = shop.update_step(next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort"), {"by": [{"col": 0, "asc": True}]})
    assert st["notice"] is None  # renumbered, but no edits after it
    shop.add_code("sales.iloc[0, 0] = 1")
    st = shop.update_step(next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort"), {"by": [{"col": 0, "asc": False}]})
    assert "by position" in st["notice"]


# ------------------------------------------------------------------ filters, stale, refresh


def test_filters_listing(shop):
    shop.add_op("filter", "sales", {"conditions": [{"col": 2, "op": "eq", "value": "N"}], "match": "all"})
    shop.add_op("filter", "sales", {"conditions": [{"col": 0, "op": "gt", "value": "1"}, {"col": 1, "op": "gt", "value": "1"}], "match": "all"})
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    f = [x for x in shop.state()["sheets"] if x["name"] == "sales"][0]["filters"]
    assert [(x["label"][:6], x["col"]) for x in f] == [("Filter", 2), ("Filter", None)] and f[0]["id"] != f[1]["id"]
    shop.add_op("filter", "sales", {"conditions": [{"col": 0, "op": "gt", "value": "0"}], "match": "all", "into": "copy"})
    sheets = {x["name"]: x["filters"] for x in shop.state()["sheets"]}
    assert len(sheets["sales"]) == 2 and sheets["copy"] == []  # `into` makes a new sheet, not a filter on this one
    shop.add_op("delete_columns", "sales", {"cols": [0]})  # columns move: the mark follows the column by name
    assert [x["col"] for x in [s for s in shop.state()["sheets"] if s["name"] == "sales"][0]["filters"]] == [1, None]
    shop.add_op("rename_sheet", "sales", {"name": "shop"})
    sheets = {x["name"]: x["filters"] for x in shop.state()["sheets"]}
    assert len(sheets["shop"]) == 2
    shop.add_op("delete_sheet", "shop", {})
    assert all(not x["filters"] for x in shop.state()["sheets"])
    shop.undo()
    shop.delete_step(next(x["id"] for x in shop.state()["steps"] if x["op"] == "filter"))
    assert len([s for s in shop.state()["sheets"] if s["name"] == "shop"][0]["filters"]) == 1


def test_stale_and_refresh(shop):
    shop.add_op("group", "sales", {"keys": [2], "aggs": [{"col": 1, "fn": "sum"}], "into": "by_region"})
    sheets = lambda: {x["name"]: x["stale"] for x in shop.state()["sheets"]}  # noqa: E731
    assert sheets() == {"sales": False, "by_region": False}
    edit(shop, 0, 1, "100")
    assert sheets() == {"sales": False, "by_region": True}
    n = len(shop.state()["steps"])
    st = shop.refresh("by_region")
    assert len(st["steps"]) == n + 1 and st["steps"][-1]["label"] == "Refresh by_region" and sheets()["by_region"] is False
    assert shop["by_region"].set_index("region").iloc[:, 0].to_dict()["N"] == 104 and st["steps"][-1]["op"] == "group"
    assert len(shop.refresh("by_region")["steps"]) == n + 1  # nothing changed since: no second step
    edit(shop, 1, 1, "1")
    assert sheets()["by_region"] is True
    shop.undo()
    assert sheets()["by_region"] is False
    shop.redo()
    assert sheets()["by_region"] is True
    # editing the derived sheet itself ends the staleness (the refresh would overwrite the edit)
    shop.add_op("set_cells", "by_region", {"row": 0, "col": 1, "values": [["0"]]})
    assert sheets()["by_region"] is False
    with pytest.raises(OpError, match="not made from another sheet"):
        shop.refresh("sales")


def test_stale_with_join_and_deleted_source(shop):
    shop.add_code("lookup = pd.DataFrame({'region': list('NSE'), 'zone': ['a', 'b', 'c']})")
    shop.add_op("join", "sales", {"other": "lookup", "left_on": [2], "right_on": [0], "how": "left", "into": "joined"})
    stale = lambda: {x["name"]: x["stale"] for x in shop.state()["sheets"]}  # noqa: E731
    assert stale()["joined"] is False
    shop.add_op("set_cells", "lookup", {"row": 0, "col": 1, "values": [["z"]]})
    assert stale()["joined"] is True
    shop.refresh("joined")
    assert shop["joined"].loc[shop["joined"]["region"] == "N", "zone"].tolist() == ["z", "z"] and stale()["joined"] is False
    shop.add_op("delete_sheet", "lookup", {})
    shop.add_op("set_cells", "sales", {"row": 0, "col": 0, "values": [["1"]]})
    assert stale()["joined"] is True  # sales is still there and changed
    shop.add_op("delete_sheet", "sales", {})
    assert stale()["joined"] is False


def test_derived_records_follow_undo_and_step_updates(shop):
    shop.add_op("group", "sales", {"keys": [2], "aggs": [{"col": 1, "fn": "sum"}], "into": "g"})
    gid = step_of(shop, "Group")["id"]
    shop.update_step(gid, {"keys": [2], "aggs": [{"col": 1, "fn": "max"}], "into": "g"})
    edit(shop, 0, 1, "100")
    assert [x["stale"] for x in shop.state()["sheets"] if x["name"] == "g"] == [True]
    shop.refresh("g")
    assert shop["g"].set_index("region").iloc[:, 0]["N"] == 100  # the refresh used the updated settings (max)
    shop.undo(), shop.undo()
    assert [x["stale"] for x in shop.state()["sheets"] if x["name"] == "g"] == [False]


def test_formulas_survive_renaming_and_copying_a_sheet(shop):
    shop.add_op("rename_sheet", "sales", {"name": "shop"})
    assert formulas(shop, "shop") == {"total": "=price*qty"}
    st = edit(shop, 0, 0, "10", sheet="shop")
    assert shop["shop"]["total"][0] == 20 and 'shop["total"] = shop["price"] * shop["qty"]' in st["steps"][-1]["code"]
    shop.add_op("duplicate_sheet", "shop", {"name": "twin"})
    assert formulas(shop, "twin") == {"total": "=price*qty"} and formulas(shop, "shop") == {"total": "=price*qty"}
    edit(shop, 1, 1, "30", sheet="twin")
    assert shop["twin"]["total"][1] == 30 and shop["shop"]["total"][1] == 3  # the copy is independent
    edit(shop, 2, 0, "7", sheet="shop")
    assert shop["shop"]["total"][2] == 28 and shop["twin"]["total"][2] == 8
    shop.undo(), shop.undo()
    assert formulas(shop, "shop") == {"total": "=price*qty"} and formulas(shop, "twin") == {"total": "=price*qty"}
    shop.undo()
    assert [x["name"] for x in shop.state()["sheets"]] == ["shop"]


def test_fill_is_an_in_place_op_for_formulas(shop):
    st = shop.add_op("fill", "sales", {"src0": 0, "src1": 0, "row1": 4, "col0": 0, "col1": 0})
    assert shop["sales"]["price"].tolist() == [3.0] * 5
    assert shop["sales"]["total"].tolist() == [6, 9, 12, 15, 18] and 'sales["total"] = ' in st["steps"][-1]["code"]
    assert formulas(shop).keys() == {"total"}
    st = shop.add_op("fill", "sales", {"src0": 0, "src1": 0, "row1": 4, "col0": 1, "col1": 1})
    assert st["steps"][-1]["label"].startswith("Edit") and shop["sales"]["qty"].tolist() == [2] * 5
    assert formulas(shop).keys() == {"total"} and shop["sales"]["total"].tolist() == [6] * 5


def test_the_old_recalculation_survives_a_replay_unchanged(shop):
    for i in range(4):
        edit(shop, i, 0, str(20 + i))
    codes = [x["code"] for x in shop.state()["steps"]]
    for _ in range(3):
        shop.undo()
    for _ in range(3):
        shop.redo()
    assert [x["code"] for x in shop.state()["steps"]] == codes
    shop._snaps.clear()
    shop.undo(), shop.redo()
    assert [x["code"] for x in shop.state()["steps"]] == codes and shop["sales"]["total"].tolist()[:4] == [40, 63, 88, 115]


# ------------------------------------------------------------------ find, before_step, save_script, chart_export


def test_find(shop):
    shop.add_code("t = pd.DataFrame({'a': ['Apple', 'banana', None, 'APPLE pie'], 'n': [1.5, 2.0, 15.25, None], "
                  "'d': pd.to_datetime(['2024-01-15', '2024-02-01', None, '2024-01-15 10:00'], format='ISO8601'), 'b': [True, False, True, False]})")
    f = lambda text, r=None, c=None, d=1: shop.find("t", text, r, c, d)  # noqa: E731
    assert f("apple") == {"row": 0, "col": 0, "index": 1, "total": 2}
    assert f("apple", 0, 0) == {"row": 3, "col": 0, "index": 2, "total": 2}
    assert f("apple", 3, 0) == {"row": 0, "col": 0, "index": 1, "total": 2}  # wraps
    assert f("apple", 0, 0, -1) == {"row": 3, "col": 0, "index": 2, "total": 2}
    assert f("apple", -1, 0) == {"row": 0, "col": 0, "index": 1, "total": 2}  # row -1 includes the first cell
    assert f("apple", d=-1) == {"row": 3, "col": 0, "index": 2, "total": 2}
    assert f("zzz") == {"total": 0} and f("") == {"total": 0}
    assert [f("15", r, c)["row"] for r, c in ((None, None),)] == [0]
    hits, pos = [], (-1, 0)
    for _ in range(6):  # walking through everything with "1" visits each cell once, row by row, then wraps
        r = f("1", *pos)
        hits.append((r["row"], r["col"]))
        pos = (r["row"], r["col"])
    assert r["total"] == 5 and hits[:5] == [(0, 1), (0, 2), (1, 2), (2, 1), (3, 2)] and hits[5] == hits[0]
    assert f("2024-01-15") == {"row": 0, "col": 2, "index": 1, "total": 2} and f("10:00")["total"] == 1
    assert f("2024-01-15 00")["total"] == 0  # a midnight date is shown without its time
    assert f("true")["total"] == 2 and f("15.25") == {"row": 2, "col": 1, "index": 1, "total": 1}
    assert f("2.0")["total"] == 0 and f("2") ["total"] >= 1  # 2.0 is shown as 2
    with pytest.raises(OpError):
        shop.find("nope", "a")


@pytest.mark.full
def test_find_is_cached_and_fast_on_a_million_rows():
    n = 1_000_000
    rng = np.random.default_rng(0)
    s = Session()
    s.add_frames({"big": pd.DataFrame({"f": rng.normal(size=n), "i": rng.integers(0, 10**6, n), "s": rng.choice(["alpha", "beta", "gamma"], n),
                                       "d": pd.Timestamp("2020-01-01") + pd.to_timedelta(rng.integers(0, 10**5, n), unit="h")})})
    t = time.perf_counter()
    first = s.find("big", "gam", -1, 0)
    cold = time.perf_counter() - t
    t = time.perf_counter()
    nxt = s.find("big", "gam", first["row"], first["col"])
    warm = time.perf_counter() - t
    assert first["total"] == nxt["total"] > 300_000 and nxt["index"] == 2 and warm < 0.01 and cold < 3
    t = time.perf_counter()
    s.find("big", "zzz")
    assert time.perf_counter() - t < 1.5  # letters cannot be in the number columns: those are skipped
    s.add_code("big.loc[5, 's'] = 'zzz'")
    assert s.find("big", "zzz")["total"] == 1  # the cache is per revision


def test_unique_and_profile_before_a_step(shop):
    shop.add_op("filter", "sales", {"conditions": [{"col": 2, "op": "eq", "value": "N"}], "match": "all"})
    edit(shop, 0, 1, "50")
    fid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "filter")
    assert shop.unique("sales", 2)["distinct"] == 1
    u = shop.unique("sales", 2, before_step=fid)
    assert {v["text"]: v["n"] for v in u["values"]} == {"N": 2, "S": 2, "E": 1}
    p = shop.profile("sales", [1], before_step=fid)["profiles"][0]
    assert p["count"] == 5 and p["max"] == 6 and shop.profile("sales", [1])["profiles"][0]["count"] == 2
    assert shop.unique("sales", 2, before_step=step_of(shop, "Edit")["id"])["distinct"] == 1
    with pytest.raises(OpError):
        shop.unique("sales", 2, before_step=987)
    with pytest.raises(OpError, match="no sheet called by_region"):
        shop.unique("by_region", 0, before_step=fid)
    shop.add_op("group", "sales", {"keys": [2], "aggs": [{"col": 1, "fn": "sum"}], "into": "by_region"})
    with pytest.raises(OpError, match="no sheet called by_region"):
        shop.unique("by_region", 0, before_step=step_of(shop, "Group")["id"])


def test_save_script_outside_the_session_folder_uses_absolute_paths(tmp_path):
    home, away = tmp_path / "home", tmp_path / "away"
    home.mkdir(), away.mkdir()
    (home / "d.csv").write_text("a,b\n1,2\n3,4\n")
    s = Session(cwd=home)
    s.open(str(home / "d.csv"))
    s.save_data("d", str(home / "out.csv"))
    inside = s.save_script(str(home / "in.py"))["path"]
    outside = s.save_script(str(away / "out.py"))["path"]
    assert 'pd.read_csv("d.csv")' in Path(inside).read_text() and 'to_csv("out.csv", index=False)' in Path(inside).read_text()
    text = Path(outside).read_text()
    assert f'pd.read_csv("{home / "d.csv"}")' in text and f'to_csv("{home / "out.csv"}", index=False)' in text
    (home / "out.csv").unlink()
    r = subprocess.run([sys.executable, outside], cwd=away, capture_output=True, text=True, env={"PATH": "", "MPLBACKEND": "Agg"})
    assert r.returncode == 0, r.stderr
    assert (home / "out.csv").exists()
    assert 'pd.read_csv("d.csv")' in s.script() and s.state()["steps"][0]["code"].startswith("d = pd.read_csv(\"d.csv\")")  # the document is untouched
    s.save_script(str(away / "nb.ipynb"))
    assert str(home / "d.csv") in (away / "nb.ipynb").read_text()


def test_chart_export(shop):
    st = shop.add_code("plt.bar(sales['region'], sales['price'])\nplt.title('Prices by region!')")
    cid = st["charts"][0]["id"]
    import base64

    out = shop.export_chart(cid, "png")
    raw = base64.b64decode(out["data"])
    assert out["filename"] == "Prices_by_region.png" and raw[:8] == b"\x89PNG\r\n\x1a\n"
    from struct import unpack

    width, height = unpack(">II", raw[16:24])
    default = base64.b64decode(shop.render_chart(cid)["image"].split(",", 1)[1])
    assert width > unpack(">II", default[16:24])[0] * 200 / 144 - 3  # 200 dpi against 144
    svg = shop.export_chart(cid, "svg")
    assert b"<svg" in base64.b64decode(svg["data"]) and svg["filename"].endswith(".svg")
    assert base64.b64decode(shop.export_chart(cid, "pdf")["data"])[:4] == b"%PDF"
    with pytest.raises(OpError):
        shop.export_chart(cid, "gif")
    with pytest.raises(OpError, match="no longer"):
        shop.export_chart(999, "png")
    shop.add_code("plt.plot([1])")  # no title: the chart label is used
    assert shop.export_chart(shop.state()["charts"][1]["id"], "svg")["filename"] == "Chart.svg"


def _run_raw(steps):
    """What the document's code does when run as a plain script: the truth the engine's state must match."""
    ns = {"pd": pd, "np": np}
    for st in steps:
        exec(compile(st["code"], "<doc>", "exec"), ns)
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame)}


def _frames_now(s):
    return {x["name"]: s[x["name"]] for x in s.state()["sheets"]}


LIVE = Counter()  # live formula columns seen holding after a step
USED = Counter()  # which of B's ops the random runs really applied


@pytest.mark.parametrize("seeds", [pytest.param((3,), id="3"), pytest.param((0, 2, 4, 6, 8, 10), id="even", marks=pytest.mark.full),
                                   pytest.param((1, 5, 7, 9, 11), id="odd", marks=pytest.mark.full)])
def test_random_edits_updates_deletes_and_undos_keep_state_and_code_in_step(seeds):
    """After every call: running the code of the steps gives exactly the sheets shown, and a refused call changes nothing."""
    pytest.importorskip("bamboosheet.ops")
    USED.clear(), LIVE.clear()
    for seed in seeds:
        _random_run(seed)
    if len(seeds) > 1:  # the runs really did the things they are for
        assert all(USED[o] > 0 for o in ("lookup", "running", "flag_outliers", "rename_column", "rename_sheet", "delete_rows", "drop_duplicates")), USED
        assert LIVE["looked"] > 20 and LIVE["both"] > 10 and LIVE["run"] > 10 and LIVE["share"] > 10, LIVE


def _random_run(seed):
    import random

    rnd = random.Random(seed)
    s = Session(autosave=False)
    s.add_code("sales = pd.DataFrame({'price': [3.0, 1.0, 2.0, 5.0, 4.0, 7.0], 'qty': [2, 3, 4, 5, 6, 1], 'region': list('NSNSEW'), 'k': [1, 2, 3, 1, 9, 2]})\n"
               "ref = pd.DataFrame({'k': [1, 2, 3, 3, 4, 1], 'w': [10.0, 20.0, 30.0, 31.0, 40.0, 11.0], 'z': [5, 6, 7, 8, 9, 10]})")
    s.add_op("add_column", "sales", {"name": "total", "formula": "=price*qty"})
    s.add_op("add_column", "sales", {"name": "looked", "formula": "=XLOOKUP(k, ref[k], ref[w], 0)"})
    s.add_op("add_column", "sales", {"name": "both", "formula": "=looked+total"})
    s.add_op("add_column", "sales", {"name": "run", "formula": "=CUMSUM(price)"})
    s.add_op("add_column", "sales", {"name": "share", "formula": "=qty/SUM(qty)"})
    made, refused, done = 0, 0, 0
    for it in range(60):
        st = s.state()
        mine = [x for x in st["sheets"] if x["name"] == "sales"]
        sheet = rnd.choice(mine if mine and rnd.random() < 0.6 else st["sheets"])
        name, rows = sheet["name"], sheet["rows"]
        nums = [i for i, c in enumerate(sheet["columns"]) if c["kind"] == "number" and not c["formula"]]
        before = (json.dumps(st["steps"], default=str), {k: v.copy() for k, v in _frames_now(s).items()})
        rev = s.rev
        pick = rnd.random()
        try:
            if pick < 0.3 and nums and rows:
                s.add_op("set_cells", name, {"row": rnd.randrange(rows), "col": rnd.choice(nums), "values": [[str(rnd.randint(1, 9))]]})
            elif pick < 0.4 and sheet["columns"]:
                s.add_op("sort", name, {"by": [{"col": rnd.randrange(len(sheet["columns"])), "asc": rnd.random() < 0.5}]})
            elif pick < 0.47 and nums:
                s.add_op("filter", name, {"conditions": [{"col": rnd.choice(nums), "op": "ge", "value": str(rnd.randint(0, 3))}], "match": "all"})
            elif pick < 0.54 and nums:
                col = sheet["columns"][rnd.choice(nums)]["name"]
                made += 1
                s.add_op("add_column", name, {"name": f"f{made}", "formula": f"={col}*{rnd.randint(2, 5)}"})
            elif pick < 0.58 and len(sheet["columns"]) > 3:
                s.add_op("delete_columns", name, {"cols": [rnd.randrange(len(sheet["columns"]))]})
            elif pick < 0.64 and rows > 3:
                s.add_op("insert_rows", name, {"at": rnd.randrange(rows), "count": 1})
            elif pick < 0.78:
                ops = [x for x in st["steps"] if x["op"] in ("sort", "filter", "add_column") and x["params"]]
                if not ops:
                    continue
                x = rnd.choice(ops)
                p = json.loads(json.dumps(x["params"]))
                if x["op"] == "sort":
                    p["by"][0]["asc"] = not p["by"][0]["asc"]
                elif x["op"] == "filter":
                    p["conditions"][0]["value"] = str(rnd.randint(0, 4))
                else:
                    p["formula"] = p["formula"].rstrip("0123456789") + str(rnd.randint(2, 9))
                s.update_step(x["id"], p)
            elif pick < 0.86 and len(st["steps"]) > 1:
                s.delete_step(rnd.choice(st["steps"][1:])["id"])
            elif pick < 0.9 and nums:
                col = rnd.choice(nums)
                names = [c["name"] for c in sheet["columns"]]
                other = next(x["name"] for x in st["sheets"] if x["name"] != name) if len(st["sheets"]) > 1 else name
                if other == name:
                    continue
                op = rnd.choice(["lookup", "running", "flag_outliers"])
                if op == "lookup":
                    ok = [c["name"] for c in next(x for x in st["sheets"] if x["name"] == other)["columns"]]
                    if "k" not in names or "k" not in ok:
                        continue
                    params = {"key": names.index("k"), "other": other, "other_key": ok.index("k"),
                              "cols": [rnd.randrange(len(ok))]}
                elif op == "running":
                    params = {"col": col, "how": rnd.choice(["sum", "mean", "max", "rank", "change"])}
                else:
                    params = {"col": col, "method": rnd.choice(["iqr", "zscore"])}
                s.add_op(op, name, params)
                USED[op] += 1
            elif pick < 0.925:
                s.undo()
            elif pick < 0.94:
                s.redo()
            elif pick < 0.96 and sheet["columns"]:
                made += 1
                s.add_op("rename_column", name, {"col": rnd.randrange(len(sheet["columns"])), "name": rnd.choice(["r%d", "my col %d", "[x]%d"]) % made})
                USED["rename_column"] += 1
            elif pick < 0.97 and name != "sales":
                made += 1
                s.add_op("rename_sheet", name, {"name": f"ref{made}"})
                USED["rename_sheet"] += 1
            elif pick < 0.985 and rows > 2:
                s.add_op("delete_rows", name, {"row0": (r := rnd.randrange(rows)), "row1": r})
                USED["delete_rows"] += 1
            elif nums:
                s.add_op("drop_duplicates", name, {"cols": [rnd.choice(nums)]})
                USED["drop_duplicates"] += 1
            done += 1
        except OpError:
            refused += 1
            assert s.rev == rev and json.dumps(s.state()["steps"], default=str) == before[0], (seed, it)
            now = _frames_now(s)
            assert now.keys() == before[1].keys()
            for k in now:
                pd.testing.assert_frame_equal(now[k], before[1][k])
            continue
        raw, shown = _run_raw(s.state()["steps"]), _frames_now(s)
        assert raw.keys() == shown.keys(), (seed, it)
        for k in raw:
            pd.testing.assert_frame_equal(raw[k], shown[k]), (seed, it, k)
        # live formulas that are claimed live really equal their recomputation, in every sheet
        from bamboosheet import formula as fx

        for sh in s.state()["sheets"]:
            for c in sh["columns"]:
                if c["formula"]:
                    code = fx.translate(c["formula"], shown[sh["name"]], sh["name"], shown)
                    assert shown[sh["name"]][c["name"]].equals(eval(code, {"pd": pd, "np": np, **shown})), (seed, it, c)
                    LIVE[c["name"]] += 1
    assert done > 15


def test_filter_chip_follows_column_rename(shop):
    s = shop
    s.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "ge", "value": "0"}], "match": "all"})
    assert s.state()["sheets"][0]["filters"][0]["col"] == 1
    s.add_op("rename_column", "sales", {"col": 1, "name": "amount"})
    assert s.state()["sheets"][0]["filters"][0]["col"] == 1
    s.add_op("rename_column", "sales", {"col": 1, "name": "amount2"})
    assert s.state()["sheets"][0]["filters"][0]["col"] == 1
    s.undo()
    assert s.state()["sheets"][0]["filters"][0]["col"] == 1


# -- Revision 3

GB = 1 << 30


def _big_csv(path, rows=60000):
    pd.DataFrame({"id": np.arange(rows), "price": np.arange(rows) * 1.5, "name": [f"customer number {i % 977}" for i in range(rows)],
                  "day": pd.date_range("2020-01-01", periods=rows, freq="min").strftime("%Y-%m-%d")}).to_csv(path, index=False)
    assert path.stat().st_size > loaders.SMALL
    return path


def test_footprint_counts_shared_data_once():
    from bamboosheet import memory

    df = pd.DataFrame({"a": np.arange(100000.0), "s": ["x"] * 100000})
    one = memory.footprint([{"x": df}])
    assert one >= 800000
    assert memory.footprint([{"x": df}, {"y": df.copy(deep=False)}]) < one * 1.01
    other = df.copy()
    other.loc[0, "a"] = -1  # copy on write: only the changed column is now separate
    both = memory.footprint([{"x": df}, {"y": other}])
    assert one * 1.4 < both < one * 1.6
    assert memory.footprint([{"n": 5}]) == 0


def test_snapshots_obey_a_memory_budget(monkeypatch):
    from bamboosheet import memory

    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': np.arange(200000.0)})")  # 1.6 MB
    for i in range(8):
        s.add_code(f"d['c{i}'] = 0.0\nd['a'] = d['a'] + {i + 1}")  # every step has its own version of the numbers
    assert len(s._snaps) >= 8
    monkeypatch.setattr(memory, "available", lambda: 4 * 1_600_000)  # budget: a quarter of (free + held)
    s.add_code("d['last'] = d['a'] * 2")
    held = memory.footprint(s._snaps.values())
    assert len(s._snaps) < 8 and held <= (4 * 1_600_000 + held) // 4 or len(s._snaps) <= 3
    assert s._keys(s._doc.steps)[-1] in s._snaps  # the newest stays
    assert s._pin in s._snaps
    s.undo(); s.undo(); s.redo()  # still replays correctly from what is left
    assert list(s["d"].columns)[-1] == "c7"


def test_snapshots_that_hold_nothing_of_their_own_survive_the_budget(monkeypatch):
    from bamboosheet import memory

    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': np.arange(200000.0)})")
    monkeypatch.setattr(memory, "available", lambda: 1_600_000)  # far too little for all of it
    for i in range(8):  # each step only adds a column: what the older ones hold, the newest holds too
        s.add_code(f"d['c{i}'] = d['a'] + {i}")
    assert len(s._snaps) == 9
    ran = []
    monkeypatch.setattr(sess, "_execute", lambda *a, **k: ran.append(1))
    for _ in range(8):
        s.undo()
    assert not ran and list(s["d"].columns) == ["a"]


def test_snapshots_of_undone_changes_go_with_the_redo_history():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1, 2]})")
    s.add_code("d['b'] = 1")
    for i in range(5):
        s.add_code(f"d['c'] = {i}")
        assert len(s._snaps) == 3  # two steps and this one
        s.undo()
    assert s.redo()["steps"][-1]["code"] == "d['c'] = 4" and list(s["d"]["c"]) == [4, 4]
    s.undo(); s.undo()
    assert list(s["d"].columns) == ["a"]


def test_snapshot_budget_unknown_memory_is_no_limit(monkeypatch):
    from bamboosheet import memory

    monkeypatch.setattr(memory, "available", lambda: None)
    s = Session(autosave=False)
    for i in range(6):
        s.add_code(f"x{i} = pd.DataFrame({{'a': [{i}]}})")
    assert len(s._snaps) >= 6


def test_available_has_a_fallback_on_other_systems(monkeypatch):
    from bamboosheet import memory

    real_open = open
    monkeypatch.setattr("builtins.open", lambda f, *a, **k: (_ for _ in ()).throw(OSError()) if "meminfo" in str(f) else real_open(f, *a, **k))
    got = memory.available()
    assert got is None or got > 0
    monkeypatch.setattr(os, "sysconf", lambda n: (_ for _ in ()).throw(ValueError()))
    assert memory.available() is None or sys.platform == "win32"


def test_open_asks_before_a_file_that_does_not_fit(tmp_path, monkeypatch):
    from bamboosheet import memory

    f = _big_csv(tmp_path / "big.csv")
    s = Session(cwd=tmp_path, autosave=False)
    monkeypatch.setattr(memory, "available", lambda: 12_000_000)  # the peak of the whole file is 8.3 MB, of two columns 5.7 MB: text and pointers count too
    with pytest.raises(sess.Large) as e:
        s.open(str(f))
    x = e.value.extra
    assert x["large"] and x["columns"] == ["id", "price", "name", "day"] and x["estimate_gb"] > 0 and x["free_gb"] == 12_000_000 / GB
    assert len(x["sizes_gb"]) == 4 and x["rows"] == 60000
    assert s.state()["sheets"] == [] and s.rev == 0  # nothing happened
    sizes = dict(zip(x["columns"], x["sizes_gb"]))
    assert sizes["name"] > sizes["day"] > 0  # text costs more than dates
    # fewer columns: fits
    st = s.open(str(f), columns=["id", "price"])
    assert [c["name"] for c in st["sheets"][0]["columns"]] == ["id", "price"] and st["sheets"][0]["rows"] == 60000
    assert 'usecols=["id", "price"]' in s.script()
    # fewer rows
    s2 = Session(cwd=tmp_path, autosave=False)
    s2.open(str(f), nrows=500, columns=["id", "price", "day"])
    assert s2["big"].shape == (500, 3) and str(s2["big"]["day"].dtype).startswith("datetime")
    # still too big: asks again, force opens anyway
    with pytest.raises(sess.Large):
        s2.open(str(f), replace_doc=True, columns=["id", "price", "name", "day"])
    st = s2.open(str(f), replace_doc=True, force=True)
    assert st["sheets"][0]["rows"] == 60000
    for bad in ([], ["nope"], "id"):
        with pytest.raises(OpError):
            s2.open(str(f), columns=bad)
    with pytest.raises(OpError, match="rows"):
        s2.open(str(f), nrows=0)


def test_open_never_asks_when_it_fits_or_memory_is_unknown(tmp_path, monkeypatch):
    from bamboosheet import memory

    f = _big_csv(tmp_path / "big.csv")
    for free in (64 * GB, None):
        monkeypatch.setattr(memory, "available", lambda free=free: free)
        assert Session(cwd=tmp_path, autosave=False).open(str(f))["sheets"][0]["rows"] == 60000
    small = tmp_path / "s.csv"
    small.write_text("a\n1\n")
    monkeypatch.setattr(memory, "available", lambda: 10)
    assert Session(cwd=tmp_path, autosave=False).open(str(small))["sheets"][0]["rows"] == 1


@pytest.mark.parametrize("ext", [".parquet", ".feather"])
def test_open_columns_of_parquet_and_feather(tmp_path, monkeypatch, ext):
    from bamboosheet import memory

    pytest.importorskip("pyarrow")
    df = pd.DataFrame({"a": np.random.default_rng(1).random(150000), "b": np.arange(150000), "c": ["abc"] * 150000})
    f = tmp_path / f"d{ext}"
    getattr(df, "to_" + ext[1:])(f)
    est = loaders.estimate(f)
    assert est and est.rows == 150000 and set(est.columns) == {"a", "b", "c"} and est.columns["a"] >= 150000 * 8
    monkeypatch.setattr(memory, "available", lambda: est.total)
    s = Session(cwd=tmp_path, autosave=False)
    with pytest.raises(sess.Large):
        s.open(str(f))
    s.open(str(f), columns=["b"], nrows=100)
    assert s["d"].shape == (100, 1)
    assert Session(cwd=tmp_path, autosave=False).open(str(f), columns=["a", "c"], force=True)["sheets"][0]["columns"][1]["name"] == "c"


def test_upload_that_is_too_large_is_kept_for_the_second_call(tmp_path, monkeypatch):
    from bamboosheet import memory

    data = _big_csv(tmp_path / "src.csv").read_bytes()
    s = Session(cwd=tmp_path / "w", autosave=False) if (tmp_path / "w").mkdir() is None else None
    monkeypatch.setattr(memory, "available", lambda: 12_000_000)
    with pytest.raises(sess.Large) as e:
        s.upload("up.csv", data)
    assert Path(e.value.extra["path"]).read_bytes() == data
    assert s.open(e.value.extra["path"], columns=["id"])["sheets"][0]["rows"] == 60000


def test_join_check(tmp_path):
    s = Session(autosave=False)
    s.add_code("a = pd.DataFrame({'k': [1, 2, 3, 4, None], 'g': list('xxyyz')})\n"
               "b = pd.DataFrame({'k': [1, 1, 2, 9], 'g': list('xxyz'), 'v': [1, 2, 3, 4]})")
    r = s.join_check("a", {"other": "b", "left_on": [0], "right_on": [0]})
    assert (r["matched"], r["left_only"], r["right_only"], r["repeats_left_rows"]) == (2, 3, 1, True)
    r = s.join_check("a", {"other": "b", "left_on": [0, 1], "right_on": [0, 1]})  # only (1, x) is in both
    assert (r["matched"], r["left_only"], r["right_only"], r["repeats_left_rows"]) == (1, 4, 2, True)
    r = s.join_check("a", {"other": "b", "left_on": [1], "right_on": [1]})  # g: x x y y z against x x y z
    assert (r["matched"], r["left_only"], r["right_only"], r["repeats_left_rows"]) == (5, 0, 0, True)
    # it agrees with what the join really does
    s.add_op("join", "a", {"other": "b", "left_on": [0], "right_on": [0], "how": "left"})
    assert len(s[s.state()["sheets"][-1]["name"]]) == 5 + 1  # one left row repeated
    for bad in ({"other": "zz", "left_on": [0], "right_on": [0]}, {"other": "b", "left_on": [], "right_on": []},
                {"other": "b", "left_on": [0], "right_on": [7]}, {"other": "b", "left_on": [0, 1], "right_on": [0]}):
        with pytest.raises(OpError):
            s.join_check("a", bad)
    with pytest.raises(OpError):
        s.join_check("nope", {"other": "b", "left_on": [0], "right_on": [0]})


def test_overview():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'k': [1, 2, 3, 4], 'x': [1., None, 3., None], 'y': [None, 'a', None, 'b'], 'z': [5., None, 6., None], "
               "'w': [1, 1, 1, 1], 'l': [[1], [2], [1], [1]]})")
    o = s.overview("d")
    by = {c["name"]: c for c in o["columns"]}
    assert o["rows"] == 4 and by["k"]["distinct"] == 4 and by["w"]["distinct"] == 1 and by["x"]["missing"] == 2 and by["l"]["distinct"] == 2
    assert by["x"]["memory"] > 0 and o["memory"] == sum(c["memory"] for c in o["columns"])
    assert o["missing_together"] == [[1, 3]]  # x and z are missing in the same rows, y in the others
    json.dumps(o)
    with pytest.raises(OpError):
        s.overview("nope")


@pytest.mark.full
def test_overview_on_a_million_rows_is_quick():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': np.arange(1_000_000), 'b': np.where(np.arange(1_000_000) % 7 == 0, np.nan, 1.0)})\nd['c'] = d['b']")
    t = time.perf_counter()
    o = s.overview("d")
    assert time.perf_counter() - t < 1.5 and o["missing_together"] == [[1, 2]]


def test_xlsx_above_the_excel_limit_is_refused_before_anything_is_written(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("d = pd.DataFrame({'a': np.zeros(1_048_576, dtype='int8')})\nw = pd.DataFrame(np.zeros((2, 16385), dtype='int8')).add_prefix('c')")
    with pytest.raises(OpError, match=r"1,048,576 rows.*csv or \.parquet"):
        s.save_data("d", str(tmp_path / "d.xlsx"))  # 1,048,576 rows + the header row
    with pytest.raises(OpError, match="16,384 columns"):
        s.save_data("w", str(tmp_path / "w.xlsx"))
    assert not list(tmp_path.glob("*.xlsx"))
    s.save_data("d", str(tmp_path / "d.csv"))
    assert (tmp_path / "d.csv").exists()
    s.add_code("e = pd.DataFrame({'a': [1, 2]})")
    s.save_data("e", str(tmp_path / "e.xlsx"))
    assert (tmp_path / "e.xlsx").exists()


# -- Revision 3, additions

def _sample():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1.0, 2.0, 3.0, 4.0], 'b': [10.0, None, 30.0, 40.0], 'c': list('wxyz')})")
    return s


def box(r0, r1, c0, c1):
    return {"row0": r0, "row1": r1, "col0": c0, "col1": c1}


def test_stats_of_several_ranges_count_overlaps_once():
    s = _sample()
    one = s.stats("d", 0, 2, 0, 1)
    assert s.stats("d", ranges=[box(0, 2, 0, 1)]) == one
    two = s.stats("d", ranges=[box(0, 2, 0, 0), box(1, 3, 0, 1)])  # a[0..3] and b[1..3], overlap a[1..2]
    assert (two["count"], two["sum"], two["blank"]) == (6, 10 + 70, 1)
    assert two["mean"] == 80 / 6
    same = s.stats("d", ranges=[box(0, 3, 0, 0), box(0, 3, 0, 0), box(1, 2, 0, 0)])
    assert same == s.stats("d", 0, 3, 0, 0)
    flipped = s.stats("d", ranges=[box(3, 1, 1, 0)])
    assert flipped == s.stats("d", 1, 3, 0, 1)
    out = s.stats("d", ranges=[box(-5, 99, 0, 9)])  # clipped to the sheet
    assert out["count"] == 4 * 3 - 1
    assert s.stats("d", ranges=[box(10, 12, 0, 1)])["count"] == 0
    for bad in ([{"row0": 1}], ["x"], [box("a", 1, 1, 1)]):
        with pytest.raises(OpError):
            s.stats("d", ranges=bad)


def test_mean_of_ranges_is_exact():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [0.1] * 10, 'b': [0.2] * 10})")
    got = s.stats("d", ranges=[box(0, 9, 0, 0), box(0, 9, 1, 1)])
    assert got["sum"] == 3.0 and got["mean"] == 0.15 and got["count"] == 20


def test_copy_of_ranges():
    s = _sample()
    assert s.copy("d", ranges=[box(0, 1, 0, 0), box(0, 1, 2, 2)])["text"] == "1.0\tw\n2.0\tx"  # same rows: side by side
    assert s.copy("d", ranges=[box(0, 0, 0, 2), box(2, 3, 0, 2)])["text"] == "1.0\t10.0\tw\n3.0\t30.0\ty\n4.0\t40.0\tz"  # same columns: stacked
    assert s.copy("d", ranges=[box(0, 1, 2, 2), box(0, 1, 0, 0)])["text"] == "1.0\tw\n2.0\tx"  # in sheet order, not click order
    assert s.copy("d", ranges=[box(1, 2, 0, 1)]) == s.copy("d", 1, 2, 0, 1)
    with pytest.raises(OpError, match="same rows or the same columns"):
        s.copy("d", ranges=[box(0, 1, 0, 0), box(2, 3, 2, 2)])
    with pytest.raises(OpError, match="overlap"):
        s.copy("d", ranges=[box(0, 1, 0, 1), box(0, 1, 1, 2)])


def test_op_preview_and_columns_before_a_step(shop):
    s = shop
    s.add_op("delete_columns", "sales", {"cols": [3]})  # drops total
    s.add_op("delete_columns", "sales", {"cols": [2]})
    s.add_op("add_column", "sales", {"name": "late", "formula": "=price+1"})
    steps = s.state()["steps"]
    drop = steps[-3]["id"]
    now = [c["name"] for c in s.columns("sales")["columns"]]
    assert now == ["price", "qty", "late"]
    before = s.columns("sales", drop)["columns"]
    assert [c["name"] for c in before] == ["price", "qty", "region", "total"] and before[3]["formula"] == "=price*qty"
    with pytest.raises(OpError):
        s.columns("sales", 9999)
    with pytest.raises(OpError, match="before that step"):
        s.columns("sales", steps[0]["id"])
    p = s.op_preview("sort", "sales", {"by": [{"col": 3, "asc": True}]}, before_step=drop)  # column 3 only exists then
    assert "total" in p["code"]
    with pytest.raises(OpError):
        s.op_preview("sort", "sales", {"by": [{"col": 3, "asc": True}]})
    r = s.op_preview("sort", "sales", {"by": [{"col": 3, "asc": True}]}, result=True, before_step=drop)
    assert r["result"]["columns"][-1] == "total" and r["result"]["total_rows"] == 5
    assert s.state()["steps"] == steps  # nothing changed


def test_preview_result_shows_the_last_row_of_long_results():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': range(20)})")
    short = s.op_preview("sort", "d", {"by": [{"col": 0, "asc": False}]}, result=True)["result"]
    assert short["total_rows"] == 20 and short["rows"][0] == [19] and short["last_row"] == [0]
    s.add_code("e = pd.DataFrame({'a': range(8)})")
    assert "last_row" not in s.op_preview("sort", "e", {"by": [{"col": 0, "asc": False}]}, result=True)["result"]


def test_preview_result_has_the_decimals_of_the_whole_result_not_of_its_first_rows():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1.0] * 19 + [2.345], 'b': list('x' * 20)})")
    res = s.op_preview("sort", "d", {"by": [{"col": 0, "asc": True}]}, result=True)["result"]
    assert res["rows"][0][0] == 1 and res["last_row"][0] == 2.345
    assert res["decimals"] == [3, None]  # the first eight rows alone would say 0 and round the last one to 2


@pytest.fixture
def shopfront():
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("products = pd.DataFrame({'id': [1, 2, 3], 'price': [5.0, 6.0, 7.0]})\n"
               "sales = pd.DataFrame({'id': [1, 2, 3, 1], 'qty': [1, 2, 3, 4]})")
    s.add_op("add_column", "sales", {"name": "price", "formula": "=XLOOKUP(id, products[id], products[price], 0)"})
    s.add_op("add_column", "sales", {"name": "total", "formula": "=price*qty"})
    return s


def _formulas(s, sheet):
    return {c["name"]: c["formula"] for sh in s.state()["sheets"] if sh["name"] == sheet for c in sh["columns"] if c["formula"]}


def test_formula_text_can_read_other_sheets(shopfront):
    s = shopfront
    assert s.formula("sales", "=XLOOKUP(id, products[id], products[price])")["code"].startswith('sales["id"].map(products')
    assert _formulas(s, "sales") == {"price": "=XLOOKUP(id, products[id], products[price], 0)", "total": "=price*qty"}


def test_editing_another_sheet_recalculates_formulas_that_read_it(shopfront):
    s = shopfront
    s.add_op("set_cells", "products", {"row": 0, "col": 1, "values": [["50"]]})
    assert s["sales"]["price"].tolist() == [50.0, 6.0, 7.0, 50.0] and s["sales"]["total"].tolist() == [50.0, 12.0, 21.0, 200.0]
    step = s.state()["steps"][-1]
    assert step["code"].splitlines()[1:] == ['sales["price"] = sales["id"].map(products.set_index("id")["price"]).fillna(0)',
                                             'sales["total"] = sales["price"] * sales["qty"]']
    assert set(_formulas(s, "sales")) == {"price", "total"}  # still live
    s.add_op("set_cells", "products", {"row": 1, "col": 1, "values": [["60"]]})  # folds into the same step
    assert len(s.state()["steps"]) == 4 and s["sales"]["price"].tolist() == [50.0, 60.0, 7.0, 50.0]
    assert s.state()["steps"][-1]["code"].count("sales[\"price\"] =") == 1  # each recalculation once
    s.undo()
    assert s["sales"]["price"].tolist() == [50.0, 6.0, 7.0, 50.0]
    s.undo()
    assert s["sales"]["price"].tolist() == [5.0, 6.0, 7.0, 5.0] and s["sales"]["total"].tolist() == [5.0, 12.0, 21.0, 20.0]
    s.redo(); s.redo()
    assert s["sales"]["total"].tolist() == [50.0, 120.0, 21.0, 200.0]
    raw = _run_raw(s.state()["steps"])  # the script gives the same numbers
    assert raw["sales"].equals(s["sales"])


def test_typing_over_the_foreign_column_ends_the_formula_not_the_data(shopfront):
    s = shopfront
    s.add_op("set_cells", "sales", {"row": 0, "col": 2, "values": [["99"]]})  # typed over the looked-up price
    assert "price" not in _formulas(s, "sales") and "total" in _formulas(s, "sales")
    s.add_op("set_cells", "products", {"row": 0, "col": 1, "values": [["50"]]})
    assert s["sales"]["price"].tolist()[0] == 99.0  # not overwritten by a recalculation of something that is no longer a formula
    assert s["sales"]["price"].tolist()[3] == 5.0


def test_a_middle_step_that_changes_the_other_sheet_recalculates_later_edits(shopfront):
    s = shopfront
    s.add_op("set_cells", "products", {"row": 0, "col": 1, "values": [["50"]]})  # id 1
    s.add_op("sort", "products", {"by": [{"col": 1, "asc": False}]})  # 3, 2, 1 -> prices 7, 6, 50 -> 50, 7, 6
    s.add_op("set_cells", "products", {"row": 1, "col": 1, "values": [["70"]]})  # position 1 after the sort: id 3
    assert s["sales"]["price"].tolist() == [50.0, 6.0, 70.0, 50.0]
    first = next(x for x in s.state()["steps"] if x["op"] == "set_cells")
    s.update_step(first["id"], {**first["params"], "values": [["55"]]})
    assert s["sales"]["price"].tolist() == [55.0, 6.0, 70.0, 55.0] and s["sales"]["total"].tolist() == [55.0, 12.0, 210.0, 220.0]
    steps = s.state()["steps"]
    assert steps[-1]["code"].count('sales["price"] =') == 1 and steps[3]["code"].count('sales["price"] =') == 1  # both steps recalculate
    assert _run_raw(steps)["sales"].equals(s["sales"])
    assert set(_formulas(s, "sales")) == {"price", "total"}
    s.undo()
    assert s["sales"]["price"].tolist() == [50.0, 6.0, 70.0, 50.0]
    s.delete_step(first["id"])  # the first edit goes away: later steps recalculate from the original prices
    assert s["sales"]["price"].tolist() == [5.0, 6.0, 70.0, 5.0]


def test_formulas_in_two_sheets_with_the_same_column_name_do_not_mix():
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("a = pd.DataFrame({'x': [1.0, 2.0]})\nb = pd.DataFrame({'x': [10.0, 20.0]})")
    s.add_op("add_column", "a", {"name": "y", "formula": "=x*2"})
    s.add_op("add_column", "b", {"name": "y", "formula": "=x*3"})
    s.add_op("set_cells", "b", {"row": 0, "col": 0, "values": [["100"]]})
    assert s["a"]["y"].tolist() == [2.0, 4.0] and s["b"]["y"].tolist() == [300.0, 60.0]
    s.add_op("set_cells", "a", {"row": 0, "col": 0, "values": [["7"]]})
    assert s["a"]["y"].tolist() == [14.0, 4.0] and s["b"]["y"].tolist() == [300.0, 60.0]


def test_editing_a_sheet_nobody_reads_does_not_touch_formulas(shopfront):
    s = shopfront
    s.add_code("other = pd.DataFrame({'id': [1]})")
    s.add_op("set_cells", "other", {"row": 0, "col": 0, "values": [["5"]]})
    assert "sales[" not in s.state()["steps"][-1]["code"]


def test_editing_a_bool_column_with_other_values_makes_no_warning(recwarn):
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1.0, 2.0], 'flag': [True, False]})")
    for v in ("x", "5", "", "true"):
        s.add_op("set_cells", "d", {"row": 1, "col": 1, "values": [[v]]})
    assert not [w for w in recwarn if "incompatible dtype" in str(w.message)]


def test_an_edit_of_a_row_that_is_gone_is_refused_without_a_warning(recwarn):
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1.0, 2.0, 3.0], 'flag': [True, False, True]})")
    s.add_op("filter", "d", {"conditions": [{"col": 0, "op": "ge", "value": "0"}], "match": "all"})
    s.add_op("set_cells", "d", {"row": 2, "col": 0, "values": [["9"]]})
    flt = s.state()["steps"][1]
    with pytest.raises(OpError, match="row that is gone"):
        s.update_step(flt["id"], {"conditions": [{"col": 0, "op": "lt", "value": "3"}], "match": "all"})
    assert not [w for w in recwarn if "incompatible dtype" in str(w.message)]


# -- Revision 4

def test_warnings_of_user_code_go_to_the_output_once_each():
    s = Session(autosave=False)
    st = s.add_code("import warnings\nfor i in range(3):\n    warnings.warn('careful')\nwarnings.warn('old', FutureWarning)\nprint('done')")
    assert st["steps"][-1]["output"] == "done\nUserWarning: careful (line 3)\nFutureWarning: old (line 4)\n"
    again = s.add_code("import warnings\nwarnings.warn('careful')")
    assert again["steps"][-1]["output"] == "UserWarning: careful (line 2)\n"
    s.edit_step(again["steps"][-1]["id"], "import warnings\nwarnings.warn('second')")
    assert s.state()["steps"][-1]["output"] == "UserWarning: second (line 2)\n"  # replay keeps them
    s.undo(); s.undo(); s.redo(); s.redo()
    assert s.state()["steps"][-1]["output"] == "UserWarning: second (line 2)\n"


def test_warning_from_a_library_is_named_with_the_users_line():
    s = Session(autosave=False)
    st = s.add_code("x = pd.Series([1, 2])\nx.to_numpy().astype(float)\nnp.log(np.array([-1.0]))")
    assert "RuntimeWarning: invalid value encountered in log (line 3)" in st["steps"][-1]["output"]


def test_generated_ops_never_put_warnings_in_the_output(recwarn):
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1.0, 2.0], 'flag': [True, False]})")
    st = s.add_op("sort", "d", {"by": [{"col": 0, "asc": False}]})
    assert st["steps"][-1]["output"] == ""
    s.add_code("import warnings\nwarnings.warn('mine')")
    s.update_step(st["steps"][-1]["id"], {"by": [{"col": 0, "asc": True}]})
    assert next(x for x in s.state()["steps"] if x["op"] == "sort")["output"] == ""
    assert "mine" in s.state()["steps"][-1]["output"]


@pytest.mark.parametrize("code", ["%matplotlib inline", "!pip install x", "x = 1\n%timeit x", "  %load_ext autoreload"])
def test_jupyter_commands_are_explained(code):
    s = Session(autosave=False)
    with pytest.raises(OpError, match=r"^Commands starting with % or ! only work in Jupyter\.$"):
        s.add_code(code)
    assert s.rev == 0
    s.add_code("x = 1")
    with pytest.raises(OpError, match="only work in Jupyter"):
        s.edit_step(s.state()["steps"][0]["id"], code)


def test_percent_inside_a_string_is_not_a_command():
    s = Session(autosave=False)
    s.add_code('x = """a\n%d items\n!done"""\nprint(len(x))')
    assert s.state()["steps"][-1]["output"] == "16\n"


def test_chart_marker_has_no_doubled_word(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("d = pd.DataFrame({'price': [1.0, 2.0], 'k': [1, 2]})")
    s.add_code("plt.plot([1, 2])\nplt.title('Mean of price')")
    s2 = Session(cwd=tmp_path, autosave=False)
    s2._hist.append(replace_doc(s._doc, charts=(sess.Chart(99, "Chart: Mean of price", "plt.plot([1])"),)))
    s2._pos = 1
    text = s2.script()
    assert "# %% [chart] Mean of price\n" in text and "Chart: Chart" not in text and "[chart] Chart:" not in text
    nb = json.dumps(s2.notebook())
    assert "# %% [chart] Mean of price" in nb and "Chart: Chart" not in nb
    old = tmp_path / "old.py"
    old.write_text("import pandas as pd\n\n# %% [chart] Chart: Mean of price\nimport matplotlib.pyplot as plt\nplt.plot([1])\n")
    s3 = Session(cwd=tmp_path, autosave=False)
    assert s3.load_script(old)["charts"][0]["label"] == "Chart: Mean of price"
    new = tmp_path / "new.py"
    new.write_text(text)
    assert [c["label"] for c in Session(cwd=tmp_path, autosave=False).load_script(new)["charts"]] == ["Mean of price"]


def replace_doc(doc, **kw):
    import dataclasses

    return dataclasses.replace(doc, **kw)


def test_unsaved_follows_the_document_and_the_script_file(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    assert s.state()["unsaved"] is False
    s.add_code("x = 1")
    assert s.state()["unsaved"] is True
    s.undo()
    assert s.state()["unsaved"] is False  # back to the empty document
    s.redo()
    s.save_script(str(tmp_path / "a.py"))
    assert s.state()["unsaved"] is False
    s.add_code("y = 2")
    assert s.state()["unsaved"] is True
    s.undo()
    assert s.state()["unsaved"] is False  # the document is the saved one again
    s.add_code("y = 3")
    s.load_script(tmp_path / "a.py")
    assert s.state()["unsaved"] is False
    s.add_code("z = 1")
    assert s.state()["unsaved"] is True
    s.save_script(str(tmp_path / "a.py"), overwrite=True)
    assert s.state()["unsaved"] is False


def test_unsaved_with_data_files_charts_and_recover(tmp_path):
    s = Session(cwd=tmp_path, autosave=True)
    s.add_code("d = pd.DataFrame({'a': [1, 2]})")
    s.add_code("plt.plot([1])")
    assert s.state()["unsaved"]
    s.save_data("d", str(tmp_path / "d.csv"))
    assert s.state()["unsaved"]  # data files are not the document
    fresh = Session(cwd=tmp_path, autosave=False)
    assert fresh.state()["recoverable"] and fresh.state()["unsaved"] is False
    assert fresh.recover()["unsaved"] is True  # restored from the autosave, never saved by name


def test_show_starts_saved():
    s = Session(autosave=False)
    s.add_frames({"d": pd.DataFrame({"a": [1]})})
    assert s.state()["unsaved"] is True
    s.forget_history()
    assert s.state()["unsaved"] is False


def _passed_in(tmp_path, **frames):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames(frames)
    return s


def test_save_script_with_data_writes_a_script_that_runs(tmp_path):
    odd = pd.DataFrame({"z": [1 + 2j, 3j], "m": [1, "a"]})
    s = _passed_in(tmp_path, sales=pd.DataFrame({"a": [1.5, np.nan], "b": ["x", None], "d": pd.to_datetime(["2024-01-01", None])}), odd=odd)
    s.add_code("sales['c'] = sales['a'] * 2")
    assert s.state()["has_inputs"] is True
    out = s.save_script(str(tmp_path / "my.report.py"), with_data=True)
    names = sorted(Path(f).name for f in out["data"])
    assert names == ["my.report_odd.pkl", "my.report_sales.parquet"]
    text = (tmp_path / "my.report.py").read_text()
    assert 'sales = pd.read_parquet("my.report_sales.parquet")' in text and 'odd = pd.read_pickle("my.report_odd.pkl")' in text
    assert "# sales was passed in" not in text
    run = subprocess.run([sys.executable, "my.report.py"], cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": str(Path(bamboosheet.__file__).parent.parent)})
    assert run.returncode == 0, run.stderr
    back = Session(cwd=tmp_path, autosave=False)
    back.load_script(tmp_path / "my.report.py")
    assert back["sales"]["c"].tolist()[0] == 3.0 and back["odd"]["z"].tolist() == [1 + 2j, 3j]
    pd.testing.assert_frame_equal(back["sales"].drop(columns="c"), s["sales"].drop(columns="c"))
    assert back.state()["has_inputs"] is False  # it is code now


def test_save_script_without_data_keeps_the_comment(tmp_path):
    s = _passed_in(tmp_path, d=pd.DataFrame({"a": [1]}))
    s.save_script(str(tmp_path / "a.py"))
    assert "# d was passed in from Python" in (tmp_path / "a.py").read_text() and list(tmp_path.glob("*.parquet")) == []
    assert Session(autosave=False).state()["has_inputs"] is False


def test_save_script_with_data_other_folder_notebook_and_conflicts(tmp_path):
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir(); out.mkdir()
    s = _passed_in(work, d=pd.DataFrame({"a": [1, 2]}))
    s.save_script(str(out / "n.ipynb"), with_data=True)
    nb = json.loads((out / "n.ipynb").read_text())
    assert any(f'pd.read_parquet("{out / "n_d.parquet"}")' in "".join(c["source"]) for c in nb["cells"])  # absolute: another folder
    assert (out / "n_d.parquet").exists()
    with pytest.raises(Exists):
        s.save_script(str(out / "n.ipynb"), overwrite=False, with_data=True)
    (out / "m_d.parquet").write_bytes(b"x")
    with pytest.raises(Exists, match="m_d.parquet"):
        s.save_script(str(out / "m.py"), with_data=True)
    assert not (out / "m.py").exists() and (out / "m_d.parquet").read_bytes() == b"x"
    s.save_script(str(out / "m.py"), overwrite=True, with_data=True)
    assert pd.read_parquet(out / "m_d.parquet")["a"].tolist() == [1, 2]


def test_save_script_with_data_when_there_is_none(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("x = 1")
    assert s.state()["has_inputs"] is False
    assert s.save_script(str(tmp_path / "a.py"), with_data=True)["data"] == []


class _Cand:
    def __init__(self, expr, label, preview):
        self.expr, self.label, self.preview = expr, label, preview


@pytest.fixture
def fake_examples(monkeypatch):
    calls = []
    mod = types.ModuleType("bamboosheet.examples")

    def infer(df, col, examples, sheet):
        calls.append((list(df.columns), col, examples, sheet))
        if any(e["text"] == "nothing fits" for e in examples):
            return []
        return [_Cand('df["a"].str.upper()', "Upper case", ["X", np.nan, np.int64(3)]), _Cand("x", "Other", [])]

    mod.infer = infer
    monkeypatch.setitem(sys.modules, "bamboosheet.examples", mod)
    monkeypatch.setattr(bamboosheet, "examples", mod, raising=False)
    return calls


def test_examples_call(fake_examples):
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': ['x', 'y', 'z'], 'b': ['X', None, '']})")
    out = s.examples("d", 1, [{"row": 0, "text": "X"}])
    assert out == {"candidates": [{"expr": 'df["a"].str.upper()', "label": "Upper case", "preview": ["X", None, 3]},
                                  {"expr": "x", "label": "Other", "preview": []}], "ask": False}
    assert fake_examples[-1] == (["a", "b"], 1, [{"row": 0, "text": "X"}], "d")
    # without examples: the cells the column has (the empty and missing ones are left out)
    s.examples("d", 1)
    assert fake_examples[-1][2] == [{"row": 0, "text": "X"}]
    assert s.examples("d", 0)["ask"] is False and [e["row"] for e in fake_examples[-1][2]] == [0, 1, 2]
    assert s.examples("d", 1, [{"row": 1, "text": "nothing fits"}]) == {"candidates": [], "ask": True}
    n = len(fake_examples)
    assert s.examples("d", 1, []) == {"candidates": [], "ask": True} and len(fake_examples) == n  # nothing to go on: B is not asked


def test_examples_without_examples_needs_few_cells(fake_examples):
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': range(21), 'b': [*range(20), None]})")
    assert s.examples("d", 0) == {"candidates": [], "ask": True}
    assert s.examples("d", 1)["ask"] is False and len(fake_examples[-1][2]) == 20
    s.add_code("e = pd.DataFrame({'a': [None, None]})")
    assert s.examples("e", 0) == {"candidates": [], "ask": True}


@pytest.mark.parametrize("bad", [[{"row": 0}], [{"text": "x"}], ["x"], [{"row": "0", "text": "x"}], [{"row": True, "text": "x"}], [{"row": 9, "text": "x"}],
                                 [{"row": -1, "text": "x"}]])
def test_examples_refuses_bad_examples(fake_examples, bad):
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': ['x', 'y']})")
    with pytest.raises(OpError):
        s.examples("d", 0, bad)
    for sheet, col in (("zz", 0), ("d", 5), ("d", -1), ("d", True)):
        with pytest.raises(OpError):
            s.examples(sheet, col)


def test_examples_module_missing_is_a_sentence(monkeypatch):
    monkeypatch.setitem(sys.modules, "bamboosheet.examples", None)
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': ['x']})")
    with pytest.raises(OpError):
        s.examples("d", 0, [{"row": 0, "text": "x"}])


def test_by_example_is_an_in_place_op_for_live_formulas():
    from bamboosheet import live

    assert "by_example" in live.INPLACE


# -- renames, reorders, labels and notices with live formulas

def _book(code):
    s = Session(autosave=False)
    s.add_code(code)
    return s


def _fx(s, sheet="x"):
    return {c["name"]: c["formula"] for sh in s.state()["sheets"] if sh["name"] == sheet for c in sh["columns"] if c["formula"]}


def _same_after_script(s, tmp_path, name="out.py"):
    """The exported script, run on its own, gives the same sheets; loaded again it keeps the formulas live."""
    s.save_script(str(tmp_path / name), overwrite=True)
    run = subprocess.run([sys.executable, name], cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": str(Path(bamboosheet.__file__).parent.parent)})
    assert run.returncode == 0, run.stderr
    back = Session(cwd=tmp_path, autosave=False)
    back.load_script(tmp_path / name)
    for sh in s.state()["sheets"]:
        pd.testing.assert_frame_equal(back[sh["name"]], s[sh["name"]])
    return back


def test_rename_source_column_keeps_formula_live(tmp_path):
    s = _book('x = pd.DataFrame({"a": [1, 2]})')
    s.add_op("add_column", "x", {"name": "b", "formula": "=a*2"})
    s.add_op("rename_column", "x", {"col": 0, "name": "aa"})
    assert _fx(s) == {"b": "=aa*2"}
    s.add_op("set_cells", "x", {"row": 0, "col": 0, "values": [["10"]]})
    assert s["x"]["b"].tolist() == [20, 4] and _fx(s) == {"b": "=aa*2"}
    back = _same_after_script(s, tmp_path)
    assert _fx(back) == {"b": "=aa*2"}  # the exported marker says aa
    back.add_op("set_cells", "x", {"row": 1, "col": 0, "values": [["7"]]})
    assert back["x"]["b"].tolist() == [20, 14]
    s.undo(); s.undo()
    assert _fx(s) == {"b": "=a*2"}
    s.redo(); s.redo()
    assert s["x"]["b"].tolist() == [20, 4]


def test_rename_the_formula_column_itself_and_chains():
    s = _book('x = pd.DataFrame({"a": [1, 2]})')
    s.add_op("add_column", "x", {"name": "b", "formula": "=a*2"})
    s.add_op("add_column", "x", {"name": "c", "formula": "=b+a"})
    s.add_op("rename_column", "x", {"col": 1, "name": "twice"})
    assert _fx(s) == {"twice": "=a*2", "c": "=twice+a"}
    s.add_op("set_cells", "x", {"row": 0, "col": 0, "values": [["5"]]})
    assert s["x"]["twice"].tolist() == [10, 4] and s["x"]["c"].tolist() == [15, 6]
    s.add_op("rename_column", "x", {"col": 0, "name": "first value"})  # needs brackets now
    assert _fx(s) == {"twice": "=[first value]*2", "c": "=twice+[first value]"}
    s.add_op("set_cells", "x", {"row": 1, "col": 0, "values": [["1"]]})
    assert s["x"]["c"].tolist() == [15, 3]


def test_rename_rewrites_tokens_not_text():
    from bamboosheet import live

    assert live.rewrite('=IF(a>1,"a is [a]",a2)+a', "s", col=("s", "a", "b")) == '=IF(b>1,"a is [a]",a2)+b'
    assert live.rewrite("=[a b]+ab+a", "s", col=("s", "a b", "x]y")) == "=[x]]y]+ab+a"
    assert live.rewrite("=a+ABS(a)", "s", col=("s", "abs", "z")) == "=a+ABS(a)"  # the function name is not a column
    assert live.rewrite("=a*2", "s", col=("s", "a", "TRUE")) == "=[TRUE]*2"
    assert live.rewrite("=a*2", "s", col=("s", "a", "A1")) == "=[A1]*2"
    assert live.rewrite("=a*2", "other", col=("s", "a", "b")) == "=a*2"  # another sheet's own column a
    assert live.rewrite("=XLOOKUP(k, t[k], t[r])", "s", sheet=("t", "rates")) == "=XLOOKUP(k, rates[k], rates[r])"
    assert live.rewrite("=XLOOKUP(k, t[k], t[r], 0)+t2", "s", sheet=("t", "r")) == "=XLOOKUP(k, r[k], r[r], 0)+t2"
    assert live.rewrite("=XLOOKUP(k, t[k], t[r])", "s", col=("t", "r", "rate")) == "=XLOOKUP(k, t[k], t[rate])"
    assert live.rewrite("=k+1", "s", col=("t", "k", "kk")) == "=k+1"
    assert live.rewrite('=x + "oops', "s", col=("s", "x", "y")) == '=x + "oops'  # not a formula: left alone


def test_rename_a_sheet_that_another_formula_reads(tmp_path):
    s = _book('x = pd.DataFrame({"k": ["a", "b", "a"], "x": [100, 40, 200]})\nt = pd.DataFrame({"k": ["a", "b"], "r": [.5, .5]})')
    s.add_op("add_column", "x", {"name": "c", "formula": "=x*XLOOKUP(k,t[k],t[r])"})
    s.add_op("rename_sheet", "t", {"name": "rates"})
    assert _fx(s) == {"c": "=x*XLOOKUP(k,rates[k],rates[r])"}
    s.add_op("set_cells", "rates", {"row": 0, "col": 1, "values": [["0.9"]]})
    assert s["x"]["c"].tolist() == [90.0, 20.0, 180.0]
    s.add_op("rename_column", "rates", {"col": 1, "name": "rate"})
    assert _fx(s) == {"c": "=x*XLOOKUP(k,rates[k],rates[rate])"}
    s.add_op("set_cells", "rates", {"row": 1, "col": 1, "values": [["0.1"]]})
    assert s["x"]["c"].tolist() == [90.0, 4.0, 180.0]
    back = _same_after_script(s, tmp_path)
    assert _fx(back) == _fx(s)


def test_rename_the_sheet_that_holds_the_formula():
    s = _book('x = pd.DataFrame({"a": [1, 2]})')
    s.add_op("add_column", "x", {"name": "b", "formula": "=a*2"})
    s.add_op("rename_sheet", "x", {"name": "y"})
    assert _fx(s, "y") == {"b": "=a*2"}
    s.add_op("set_cells", "y", {"row": 0, "col": 0, "values": [["4"]]})
    assert s["y"]["b"].tolist() == [8, 4]


def test_rename_in_the_middle_of_history_and_step_edits():
    s = _book('x = pd.DataFrame({"a": [1, 2, 3]})')
    s.add_op("add_column", "x", {"name": "b", "formula": "=a*2"})
    s.add_op("set_cells", "x", {"row": 0, "col": 0, "values": [["10"]]})
    s.add_op("rename_column", "x", {"col": 0, "name": "aa"})
    steps = s.state()["steps"]
    assert _fx(s) == {"b": "=aa*2"}
    # change the formula that was defined before the rename: the marker of the rename follows
    s.update_step(steps[1]["id"], {"name": "b", "formula": "=a*3"})
    assert _fx(s) == {"b": "=aa*3"} and s["x"]["b"].tolist() == [30, 6, 9]
    # change the rename itself
    s.update_step(steps[3]["id"], {"col": 0, "name": "first"})
    assert _fx(s) == {"b": "=first*3"}
    s.add_op("set_cells", "x", {"row": 2, "col": 0, "values": [["1"]]})
    assert s["x"]["b"].tolist() == [30, 6, 3]
    # remove the rename: the formula is back on a
    s.delete_step(steps[3]["id"])
    assert _fx(s)["b"] == "=a*3"
    assert _run_raw(s.state()["steps"])["x"].equals(s["x"])
    s.undo()
    assert _fx(s)["b"] == "=first*3"


def test_hand_written_rename_ends_the_formula_quietly():
    s = _book('x = pd.DataFrame({"a": [1, 2]})')
    s.add_op("add_column", "x", {"name": "b", "formula": "=a*2"})
    s.add_code('x = x.rename(columns={"a": "aa"})')
    assert _fx(s) == {}
    s.add_op("set_cells", "x", {"row": 0, "col": 0, "values": [["10"]]})
    assert s["x"]["b"].tolist() == [2, 4]


def test_sort_keeps_the_values_of_order_dependent_formulas(tmp_path):
    s = _book('d = pd.DataFrame({"a": [3, 1, 2, 5, 4]})')
    s.add_op("add_column", "d", {"name": "run", "formula": "=CUMSUM(a)"})
    s.add_op("add_column", "d", {"name": "share", "formula": "=a/SUM(a)"})
    s.add_op("add_column", "d", {"name": "dbl", "formula": "=a*2"})
    s.add_op("add_column", "d", {"name": "diff", "formula": "=a-PREV(a)"})
    s.add_op("add_column", "d", {"name": "rk", "formula": "=RANK(a)"})
    old = s["d"].copy()
    st = s.add_op("sort", "d", {"by": [{"col": 0, "asc": True}]})
    d = s["d"]
    assert d["a"].tolist() == [1, 2, 3, 4, 5]
    assert d["run"].equals(old["run"].reindex(d.index)) and d["diff"].equals(old["diff"].reindex(d.index))  # moved with their rows
    assert {"share", "dbl", "rk"} <= set(_fx(s, "d")) and not {"run", "diff"} & set(_fx(s, "d"))
    assert "run, diff were calculated before this sort" in st["notice"] or "diff, run were calculated before this sort" in st["notice"]
    code = st["steps"][-1]["code"]
    assert 'd["run"] = ' not in code and 'd["diff"] = ' not in code  # nothing calculated again
    s.add_op("set_cells", "d", {"row": 0, "col": 0, "values": [["10"]]})
    assert s["d"]["dbl"].tolist()[0] == 20 and s["d"]["run"].equals(old["run"].reindex(s["d"].index))  # the live ones follow, the kept ones do not
    s.undo(); s.undo()
    assert s["d"]["a"].tolist() == [3, 1, 2, 5, 4] and s["d"]["run"].tolist() == [3, 4, 6, 11, 15]
    assert _run_raw(s.state()["steps"])["d"].equals(s["d"])
    _same_after_script(s, tmp_path)


@pytest.mark.parametrize("op,params,keep,changes", [
    ("delete_rows", {"row0": 0, "row1": 0}, [1, 2, 5, 4, 4], True),
    ("drop_duplicates", {"cols": [0]}, [3, 1, 2, 5, 4], False),
    ("drop_missing", {"cols": [0]}, [3, 1, 2, 5, 4], False),
])
def test_removing_rows_keeps_the_values_of_whole_column_formulas(op, params, keep, changes):
    last = "None" if op == "drop_missing" else "4.0"
    s = _book(f'd = pd.DataFrame({{"a": [3.0, 1.0, 2.0, 5.0, 4.0, {last}]}})')
    s.add_op("add_column", "d", {"name": "run", "formula": "=CUMSUM(a)"})
    s.add_op("add_column", "d", {"name": "share", "formula": "=a/SUM(a)"})
    s.add_op("add_column", "d", {"name": "dbl", "formula": "=a*2"})
    old = s["d"].copy()
    st = s.add_op(op, "d", params)
    d = s["d"]
    assert d["a"].tolist() == [float(x) for x in keep]
    assert d["run"].equals(old["run"].loc[d.index]) and d["share"].equals(old["share"].loc[d.index])  # calculated before, kept
    live = set(_fx(s, "d"))  # what the removal does to the total decides which still hold
    assert ("run" in live) == (op != "delete_rows") and ("share" in live) == (op == "drop_missing") and "dbl" in live
    assert bool(st["notice"] and "keep" in st["notice"]) == (op != "drop_missing")
    assert 'd["dbl"]' not in st["steps"][-1]["code"] and 'd["run"]' not in st["steps"][-1]["code"]
    assert _run_raw(s.state()["steps"])["d"].equals(s["d"])
    s.undo()
    assert len(s["d"]) == 6


def test_filter_does_not_recalculate_whole_column_formulas():
    s = _book('d = pd.DataFrame({"a": [3, 1, 2, 5, 4]})')
    s.add_op("add_column", "d", {"name": "run", "formula": "=CUMSUM(a)"})
    s.add_op("add_column", "d", {"name": "dbl", "formula": "=a*2"})
    st = s.add_op("filter", "d", {"conditions": [{"col": 0, "op": "ge", "value": "3"}], "match": "all"})
    assert s["d"]["run"].tolist() == [3, 11, 15] and "run" not in st["steps"][-1]["code"]  # the values stay, as in Excel
    assert set(_fx(s, "d")) == {"dbl"}  # run no longer follows its column; the row by row formula does


def test_sort_of_a_sheet_that_others_read_by_key():
    s = _book('p = pd.DataFrame({"id": [1, 2, 3], "price": [5.0, 6.0, 7.0]})\nq = pd.DataFrame({"id": [3, 1]})')
    s.add_op("add_column", "q", {"name": "price", "formula": "=XLOOKUP(id, p[id], p[price], 0)"})
    st = s.add_op("sort", "p", {"by": [{"col": 1, "asc": False}]})
    assert s["q"]["price"].tolist() == [7.0, 5.0] and 'q["price"]' not in st["steps"][-1]["code"]  # a key lookup does not care
    assert set(_fx(s, "q")) == {"price"}


def test_label_after_editing_the_code_never_states_something_false():
    pytest.importorskip("bamboosheet.ops")
    s = _book('d = pd.DataFrame({"region": ["North", "South"], "v": [1, 2]})')
    st = s.add_op("filter", "d", {"conditions": [{"col": 0, "op": "eq", "value": "North"}], "match": "all"})
    step = st["steps"][-1]
    assert "North" in step["label"]
    st = s.edit_step(step["id"], step["code"].replace("north", "south"))
    assert "North" not in st["steps"][-1]["label"] and s["d"]["region"].tolist() == ["South"]
    same = s.edit_step(step["id"], st["steps"][-1]["code"])  # no change: the label is left alone
    assert same["steps"][-1]["label"] == st["steps"][-1]["label"]
    s.add_op("add_column", "d", {"name": "w", "formula": "=v*2"})
    fx = s.state()["steps"][-1]
    assert fx["code"].startswith("# fx ")
    st = s.edit_step(fx["id"], fx["code"] + "\nd['z'] = 1")
    assert "fx" not in st["steps"][-1]["label"] and not st["steps"][-1]["label"].startswith("Add column")


def test_generated_notice_is_passed_on_once(monkeypatch):
    pytest.importorskip("bamboosheet.ops")
    from bamboosheet import ops

    s = _book('d = pd.DataFrame({"a": [1, 2]})')
    real = ops.build

    def build(op, sheet, params, frames):
        g = real(op, sheet, params, frames)
        return Generated(g.label, g.code, g.select, g.merge, getattr(g, "formula", None), **({"notice": "careful"} if "notice" in Generated.__dataclass_fields__ else {}))

    monkeypatch.setattr(ops, "build", build)
    st = s.add_op("sort", "d", {"by": [{"col": 0, "asc": False}]})
    if "notice" in Generated.__dataclass_fields__:
        assert st["notice"] == "careful" and s.state()["notice"] is None
        assert s.undo()["notice"] is None and s.redo()["notice"] is None
    else:
        assert st["notice"] is None


def _nb(cells, **meta):
    return json.dumps({"cells": cells, "metadata": meta, "nbformat": 4, "nbformat_minor": 4})


def _cell(src, kind="code"):
    return {"cell_type": kind, "metadata": {}, "source": src.splitlines(True), **({"outputs": [], "execution_count": None} if kind == "code" else {})}


def test_open_a_notebook_we_wrote_round_trips(tmp_path):
    pytest.importorskip("bamboosheet.ops")
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("sales = pd.DataFrame({'price': [3.0, 1.0, 2.0], 'k': list('xyx')})")
    s.add_op("add_column", "sales", {"name": "total", "formula": "=price*2"})
    s.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    s.add_code("plt.plot([1, 2])\nplt.title('Mean of price')")
    s.add_code("print('hello')")
    s.save_data("sales", str(tmp_path / "s.csv"))
    s.save_script(str(tmp_path / "a.ipynb"))
    first = (tmp_path / "a.ipynb").read_text()
    b = Session(cwd=tmp_path, autosave=False)
    st = b.open(str(tmp_path / "a.ipynb"))
    assert b.title == "a.ipynb" and [c["label"] for c in st["charts"]] == ["Mean of price"] and len(st["saves"]) == 1
    assert [x["label"] for x in st["steps"]] == [x["label"] for x in s.state()["steps"]]
    pd.testing.assert_frame_equal(b["sales"], s["sales"])
    assert {c["name"]: c["formula"] for c in st["sheets"][0]["columns"]}["total"] == "=price*2"  # the marker comes back
    b.save_script(str(tmp_path / "b.ipynb"))
    assert (tmp_path / "b.ipynb").read_text() == first  # stable
    c = Session(cwd=tmp_path, autosave=False)
    c.open(str(tmp_path / "b.ipynb"))
    c.save_script(str(tmp_path / "c.py"))
    s.save_script(str(tmp_path / "d.py"))
    assert (tmp_path / "c.py").read_text() == (tmp_path / "d.py").read_text()


def test_open_a_foreign_notebook(tmp_path):
    cells = [_cell("# Title", "markdown"), _cell("import pandas as pd\nimport numpy as np"),
             _cell("df = pd.DataFrame({'a': [1, 2, 3]})\ndf"), _cell("# make b\ndf['b'] = df['a'] * 2"), _cell(""), _cell("raw", "raw"),
             _cell("# Chart: sums\nimport matplotlib.pyplot as plt\nplt.plot(df['a'])"), _cell("# Save: out\ndf.to_csv('o.csv')")]
    f = tmp_path / "mine.ipynb"
    f.write_text(_nb(cells, kernelspec={"language": "python", "name": "python3"}))
    before = f.read_text()
    s = Session(cwd=tmp_path, autosave=False)
    st = s.open(str(f))
    assert [x["label"] for x in st["steps"]] == ["Code: df = pd.DataFrame({'a': [1, 2, 3]})", "make b"]
    assert [c["label"] for c in st["charts"]] == ["sums"] and [x["label"] for x in st["saves"]] == ["out"]
    assert s["df"]["b"].tolist() == [2, 4, 6]
    with pytest.raises(Exists):  # never silently over the user's own notebook
        s.save_script(str(f))
    assert f.read_text() == before
    assert s.open(str(f), replace_doc=True)["steps"]
    assert Session(cwd=tmp_path, autosave=False).load_script(f)["sheets"][0]["name"] == "df"


def test_notebook_with_magics_names_the_cell(tmp_path):
    f = tmp_path / "m.ipynb"
    f.write_text(_nb([_cell("x = 1"), _cell("# note\n%matplotlib inline\ny = 2"), _cell("!pip install z")]))
    s = Session(cwd=tmp_path, autosave=False)
    with pytest.raises(OpError, match=r"Cell 2 uses the command '%matplotlib inline'.*only works in Jupyter"):
        s.open(str(f))
    assert s.rev == 0
    f.write_text(_nb([_cell("x = 1"), _cell("s = '''\n%d items\n'''")]))
    assert s.open(str(f))["steps"]  # a % inside a string is not a command


@pytest.mark.parametrize("text,msg", [("not json", "not a Jupyter notebook"), ("[1]", "not a Jupyter notebook"), ('{"cells": 3}', "not a Jupyter notebook"),
                                      (_nb([_cell("x <- 1")], kernelspec={"language": "R"}), "written in R")])
def test_bad_notebooks_are_explained(tmp_path, text, msg):
    f = tmp_path / "b.ipynb"
    f.write_text(text)
    with pytest.raises(OpError, match=msg):
        Session(cwd=tmp_path, autosave=False).open(str(f))


def test_notebooks_are_listed_as_openable_and_uploadable(tmp_path):
    (tmp_path / "n.ipynb").write_text(_nb([_cell("x = 1")]))
    s = Session(cwd=tmp_path, autosave=False)
    assert next(e for e in s.ls()["entries"] if e["name"] == "n.ipynb")["openable"]
    (tmp_path / "w").mkdir()
    s2 = Session(cwd=tmp_path / "w", autosave=False)
    assert s2.upload("up.ipynb", (tmp_path / "n.ipynb").read_bytes())["steps"][0]["code"] == "x = 1"


# -- examples window and view settings

def test_examples_with_a_window_gives_ghost_values_for_every_visible_row(tmp_path, monkeypatch):
    s = Session(autosave=False)
    n = 100_000
    s.add_frames({"d": pd.DataFrame({"name": [f"ann{i} lee" for i in range(n)], "first": [None] * n})})
    ex = [{"row": 0, "text": "ann0"}, {"row": 1, "text": "ann1"}]
    plain = s.examples("d", 1, ex)
    assert "values" not in plain["candidates"][0]
    out = s.examples("d", 1, ex, start=50_000, count=4)
    assert out["candidates"][0]["values"] == ["ann50000", "ann50001", "ann50002", "ann50003"]
    assert [c["expr"] for c in out["candidates"]] == [c["expr"] for c in plain["candidates"]]
    assert len(s.examples("d", 1, ex, start=0, count=9999)["candidates"][0]["values"]) == 500  # capped
    assert len(s.examples("d", 1, ex, start=n - 3, count=50)["candidates"][0]["values"]) == 3  # the end of the sheet
    assert s.examples("d", 1, ex, start=n + 5, count=10)["candidates"][0]["values"] == []
    assert len(s.examples("d", 1, ex, start=7)["candidates"][0]["values"]) == 200  # count defaults to 200
    for bad in ({"start": -1}, {"start": 0, "count": 0}, {"start": "a"}, {"start": 1.5}, {"start": True}):
        with pytest.raises(OpError):
            s.examples("d", 1, ex, **bad)
    # worked out once per rev and examples: a second window and a repeat do not ask the examples module again
    from bamboosheet import examples as exmod

    calls = []
    real = exmod.infer
    monkeypatch.setattr(exmod, "infer", lambda *a: calls.append(1) or real(*a))
    s.examples("d", 1, ex, start=10, count=5)
    s.examples("d", 1, ex, start=20, count=5)
    s.examples("d", 1, ex, start=10, count=5)
    assert len(calls) == 0  # same rev and examples as before
    s.examples("d", 1, [{"row": 0, "text": "ann0"}], start=10, count=5)
    assert len(calls) == 1
    t = time.perf_counter()
    for k in range(50):
        s.examples("d", 1, ex, start=k * 1000, count=500)
    assert time.perf_counter() - t < 1.0


def test_examples_values_are_none_when_a_rule_cannot_be_shown(monkeypatch):
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': ['x', 'y', 'z'], 'b': [None] * 3})")
    from bamboosheet import examples as exmod

    cand = types.SimpleNamespace(expr="nothing_here + 1", label="broken", preview=[], differs=False)
    monkeypatch.setattr(exmod, "infer", lambda *a: [cand])
    assert s.examples("d", 1, [{"row": 0, "text": "x"}], start=0, count=3)["candidates"][0]["values"] is None


def test_view_settings_state_not_undo_not_rev(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("sales = pd.DataFrame({'price': [1, 2], 'qty': [3, 4]})")
    rev, hist, unsaved = s.rev, len(s._hist), s.state()["unsaved"]
    assert s.state()["sheets"][0]["view"] == {}
    view = {"frozen": {"rows": 1, "cols": 0}, "widths": {"price": 120}, "highlight": [{"col": "qty", "op": "gt", "value": 3}]}
    assert s.view_set("sales", view) == {"sheet": "sales", "view": view}
    st = s.state()
    assert st["sheets"][0]["view"] == view and st["rev"] == rev == s.rev and len(s._hist) == hist and st["unsaved"] == unsaved
    view["widths"]["price"] = 1  # the engine keeps its own copy
    assert s.state()["sheets"][0]["view"]["widths"]["price"] == 120
    s.undo(); s.redo()
    assert s.state()["sheets"][0]["view"]["widths"] == {"price": 120}
    assert s.view_set("sales", {}) == {"sheet": "sales", "view": {}} and s.state()["sheets"][0]["view"] == {}
    for bad in ([], "x", 5, {"a": float("nan")}, {"a": "x" * 30_000}, {"a": {1, 2}}):
        with pytest.raises(OpError):
            s.view_set("sales", bad)
    with pytest.raises(OpError):
        s.view_set("nope", {"a": 1})


def test_view_survives_script_notebook_and_reopen(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("sales = pd.DataFrame({'price': [1, 2], 'qty': [3, 4], 'ünï': [5, 6]})\nother = pd.DataFrame({'a': [1]})")
    view = {"widths": {"price": 120, "ünï": 5}, "note": "a\nb   c"}
    s.view_set("sales", view)
    s.view_set("other", {"frozen": {"rows": 2}})
    s.save_script(str(tmp_path / "a.py"))
    text = (tmp_path / "a.py").read_text()
    lines = text.rstrip("\n").split("\n")
    assert lines[-2].startswith("# view sales {") and lines[-1].startswith("# view other {") and len(text.splitlines()) == len(text.split("\n")) - 1
    compile(text, "a.py", "exec")  # still valid python
    run = subprocess.run([sys.executable, "a.py"], cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": str(Path(bamboosheet.__file__).parent.parent)})
    assert run.returncode == 0, run.stderr
    b = Session(cwd=tmp_path, autosave=False)
    st = b.open(str(tmp_path / "a.py"))
    assert {x["name"]: x["view"] for x in st["sheets"]} == {"sales": view, "other": {"frozen": {"rows": 2}}}
    assert "# view" not in "".join(x["code"] for x in st["steps"])  # not part of the last step's code
    b.save_script(str(tmp_path / "b.py"))
    assert (tmp_path / "b.py").read_text() == text.replace("a.py", "b.py")  # stable
    s.save_script(str(tmp_path / "a.ipynb"))
    nb = json.loads((tmp_path / "a.ipynb").read_text())
    assert nb["metadata"]["bamboosheet"]["views"]["sales"] == view and "view" not in json.dumps(nb["cells"])
    c = Session(cwd=tmp_path, autosave=False)
    assert {x["name"]: x["view"] for x in c.open(str(tmp_path / "a.ipynb"))["sheets"]}["sales"] == view
    c.save_script(str(tmp_path / "b.ipynb"))
    assert (tmp_path / "b.ipynb").read_text() == (tmp_path / "a.ipynb").read_text()


def test_damaged_view_lines_are_ignored(tmp_path):
    f = tmp_path / "v.py"
    big = json.dumps({"a": "x" * 30_000})
    f.write_text("import pandas as pd\n\n# %% data\nd = pd.DataFrame({'a': [1]})\n\n# view d {not json\n# view d [1, 2]\n# view nope {\"a\": 1}\n"
                 f"# view d {big}\n# view d {{\"widths\": {{\"a\": 9}}}}\n# view d {{\"widths\"\n")
    st = Session(cwd=tmp_path, autosave=False).open(str(f))
    assert st["sheets"][0]["view"] == {"widths": {"a": 9}}  # the good one; "nope" is no sheet
    assert st["steps"][-1]["code"] == "d = pd.DataFrame({'a': [1]})"
    f.write_text("d = 1\n# view d {broken\n")
    assert Session(cwd=tmp_path, autosave=False).open(str(f))["steps"][-1]["code"] == "d = 1"


def test_view_follows_renames_and_hides_deleted_columns_until_undo():
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("sales = pd.DataFrame({'price': [1, 2], 'qty': [3, 4], 'k': [5, 6]})")
    view = {"widths": {"price": 100, "qty": 80, "k": 50}, "highlight": [{"col": "price", "v": 1}, {"col": "qty", "v": 2}],
            "sort_hint": {"cols": ["price", "qty"]}, "frozen": {"rows": 1}}
    s.view_set("sales", view)

    def shown():
        return s.state()["sheets"][0]["view"]

    s.add_op("rename_column", "sales", {"col": 0, "name": "cost"})
    got = shown()
    assert got["widths"] == {"cost": 100, "qty": 80, "k": 50} and got["highlight"][0] == {"col": "cost", "v": 1}
    assert got["sort_hint"] == {"cols": ["cost", "qty"]} and got["frozen"] == {"rows": 1}
    s.undo()  # the reverse mapping
    assert shown() == view
    s.redo()
    assert shown()["widths"] == {"cost": 100, "qty": 80, "k": 50}
    s.add_op("delete_columns", "sales", {"cols": [1]})  # qty
    got = shown()
    assert got["widths"] == {"cost": 100, "k": 50} and got["highlight"] == [{"col": "cost", "v": 1}] and got["sort_hint"] == {"cols": ["cost"]}
    s.undo()  # the column is back, with its width and its rule
    assert shown()["widths"] == {"cost": 100, "qty": 80, "k": 50} and len(shown()["highlight"]) == 2
    s.redo()
    s.add_op("delete_columns", "sales", {"cols": [0]})  # cost: the rule and the list go
    got = shown()
    assert got["widths"] == {"k": 50} and got["highlight"] == [] and "sort_hint" not in got
    assert '"cost"' not in s.script().split("# view sales")[1]  # not saved either
    s.add_op("rename_sheet", "sales", {"name": "shop"})
    assert [x["name"] for x in s.state()["sheets"]] == ["shop"] and shown()["widths"] == {"k": 50}
    s.undo()
    assert [x["name"] for x in s.state()["sheets"]] == ["sales"] and shown()["widths"] == {"k": 50}
    s.redo()
    s.add_op("delete_sheet", "shop", {})
    assert s.state()["sheets"] == [] and "# view" not in s.script()
    s.undo()
    assert shown()["widths"] == {"k": 50}  # the sheet is back with its view
    s.undo(); s.undo(); s.undo(); s.undo()  # back to the start: price and qty exist again
    assert shown() == view


def test_view_is_kept_for_recover(tmp_path):
    s = Session(cwd=tmp_path, autosave=True)
    s.add_code("d = pd.DataFrame({'a': [1]})")
    s.view_set("d", {"widths": {"a": 77}})
    fresh = Session(cwd=tmp_path, autosave=False)
    st = fresh.recover()
    assert st["sheets"][0]["view"] == {"widths": {"a": 77}} and st["steps"][-1]["code"] == "d = pd.DataFrame({'a': [1]})"


def test_view_does_not_touch_replay_or_snapshots():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1]})")
    tip, snaps = s._tip, list(s._snaps)
    s.view_set("d", {"x": 1})
    assert s._tip == tip and list(s._snaps) == snaps


# -- Windows details and the sample data

def test_safe_name_avoids_windows_reserved_names():
    assert [sess._safe_name(n) for n in ["con", "CON.txt", "nul.tar.gz", "COM1.csv", "lpt9", "a/b/AUX.json", "console.csv", "com10.csv", "x.con"]] == \
        ["con_", "CON_.txt", "nul_.tar.gz", "COM1_.csv", "lpt9_", "AUX_.json", "console.csv", "com10.csv", "x.con"]
    assert sess._safe_name("report.csv") == "report.csv" and sess._safe_name("..\\..\\evil.csv") == "evil.csv"


def test_a_dropped_file_with_a_reserved_name_is_kept_under_a_good_name(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.upload("NUL.csv", b"a,b\n1,2\n")
    assert (tmp_path / "bamboosheet_files" / "NUL_.csv").is_file()


def test_ls_above_a_drive_root_lists_the_drives(tmp_path, monkeypatch):
    s = Session(cwd=tmp_path, autosave=False)
    assert s.ls(str(tmp_path))["parent"] == str(tmp_path.parent)  # unchanged where there are no drives
    root = Path(tmp_path.anchor)
    assert Session.ls(s, str(root))["parent"] is None
    monkeypatch.setattr(sess, "_drives", lambda: ["C:\\", "D:\\"])
    assert s.ls(str(root))["parent"] == sess.DRIVES == "::drives"
    assert s.ls(str(tmp_path))["parent"] == str(tmp_path.parent)
    out = s.ls(sess.DRIVES)
    assert out == {"path": "::drives", "parent": None, "drives": True,
                   "entries": [{"name": d, "path": d, "dir": True, "size": None, "openable": False} for d in ("C:\\", "D:\\")]}
    monkeypatch.setattr(sess, "_drives", lambda: None)
    with pytest.raises(OpError):
        s.ls(sess.DRIVES)


def test_drives_fall_back_when_listdrives_is_missing(monkeypatch):
    assert sess._drives() is None or os.name == "nt"
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(os, "listdrives", lambda: ["Z:\\"], raising=False)
    assert sess._drives() == ["Z:\\"]
    monkeypatch.delattr(os, "listdrives", raising=False)
    monkeypatch.setattr(os.path, "exists", lambda p: p == "E:\\")
    assert sess._drives() == ["E:\\"]


def test_files_are_written_with_newlines_only(tmp_path, monkeypatch):
    real = Path.write_text
    seen = []

    def spy(self, data, encoding=None, errors=None, newline=None):
        seen.append(newline)
        return real(self, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "write_text", spy)
    s = Session(cwd=tmp_path, autosave=True)
    s.add_code("x = 1\ny = 2")
    s.save_script(str(tmp_path / "a.py"))
    s.save_script(str(tmp_path / "a.ipynb"))
    assert seen and set(seen) == {"\n"}
    assert b"\r" not in (tmp_path / "a.py").read_bytes() and b"\r" not in (tmp_path / "a.ipynb").read_bytes()
    autosaved = next(Path(os.environ["XDG_STATE_HOME"]).rglob("*.py"))
    assert b"\r" not in autosaved.read_bytes()


def test_sample_opens_the_bundled_data_like_an_upload(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    st = s.sample()
    assert st["sheets"][0]["name"] == "sales" and st["sheets"][0]["rows"] == 1200 and st["select"] == "sales"
    assert st["steps"][-1]["code"] == 'sales = pd.read_csv("bamboosheet_files/sales.csv", parse_dates=["date"])'
    assert (tmp_path / "bamboosheet_files" / "sales.csv").read_bytes() == (ROOT / "examples" / "sales.csv").read_bytes()  # one version
    again = s.sample()  # the kept file is used again, not copied a second time
    assert sorted(p.name for p in (tmp_path / "bamboosheet_files").iterdir()) == ["sales.csv"] and again["sheets"][-1]["name"] == "sales_2"
    s.save_script(str(tmp_path / "run.py"))
    run = subprocess.run([sys.executable, "run.py"], cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": str(Path(bamboosheet.__file__).parent.parent)})
    assert run.returncode == 0, run.stderr
    assert s.sample(replace_doc=True)["sheets"][0]["rows"] == 1200 and len(s.state()["sheets"]) == 1
    (tmp_path / "bamboosheet_files" / "sales.csv").write_text("a\n1\n")  # someone changed the kept file: ours is kept next to it
    assert s.sample(replace_doc=True)["sheets"][0]["rows"] == 1200
    assert sorted(p.name for p in (tmp_path / "bamboosheet_files").iterdir()) == ["sales.csv", "sales_2.csv"]


def test_sample_is_packaged():
    import tomllib

    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "data/*" in cfg["tool"]["setuptools"]["package-data"]["bamboosheet"]
    assert (Path(bamboosheet.__file__).parent / "data" / "sales.csv").read_bytes() == (ROOT / "examples" / "sales.csv").read_bytes()


def test_recover_uses_the_stored_folder(tmp_path):
    work, other = tmp_path / "work", tmp_path / "other"
    work.mkdir(); other.mkdir()
    (work / "d.csv").write_text("a\n1\n2\n")
    s = Session(cwd=work, autosave=True)
    s.open("d.csv")
    fresh = Session(cwd=other, autosave=False)  # started somewhere else
    assert fresh.recover()["sheets"][0]["rows"] == 2 and fresh.cwd == work.resolve()
    last = Path(os.environ["XDG_STATE_HOME"]).rglob("*.py")
    path = next(last)
    path.write_text(path.read_text().replace(json.dumps(str(work)), json.dumps("C:\\\\Users\\\\gone\\\\work")))
    (other / "d.csv").write_text("a\n9\n")
    again = Session(cwd=other, autosave=False)  # the stored folder does not exist here: the current one is used
    assert again.recover()["sheets"][0]["rows"] == 1 and again.cwd == other.resolve()


@pytest.mark.parametrize("code,kind", [
    ("pd.DataFrame({'a': [1, 2]})", "range"),
    ("pd.DataFrame({'a': [1, 2]}).iloc[::-1]", "int"),  # whole numbers in another order
    ("pd.DataFrame({'a': [1, 2]}, index=[5, 6])", "int"),
    ("pd.DataFrame({'a': [1, 2]}, index=pd.RangeIndex(3, 5))", "int"),  # a range, but not from 0
    ("pd.DataFrame({'a': [1, 2]}, index=pd.Index([1, 2], dtype='uint8'))", "int"),
    ("pd.DataFrame({'a': [1, 2]}, index=pd.Index([1, 2], dtype='Int64'))", "int"),
    ("pd.DataFrame({'a': [1, 2]}, index=pd.Index([1, 2], name='id'))", "other"),  # named
    ("pd.DataFrame({'a': [1, 2]}).rename_axis('id')", "other"),  # a default range, but named
    ("pd.DataFrame({'a': [1, 2]}, index=['x', 'y'])", "other"),
    ("pd.DataFrame({'a': [1, 2]}, index=[0.5, 1.5])", "other"),
    ("pd.DataFrame({'a': [1, 2]}, index=pd.to_datetime(['2024-01-01', '2024-01-02']))", "other"),
    ("pd.DataFrame({'a': [1, 2]}, index=pd.MultiIndex.from_tuples([(1, 2), (3, 4)]))", "other"),
    ("pd.DataFrame({'a': [1, 2]}, index=[True, False])", "other"),
    ("pd.DataFrame({'a': []})", "range"),
])
def test_index_kind(code, kind):
    s = Session(autosave=False)
    s.add_code(f"d = {code}")
    sh = s.state()["sheets"][0]
    assert sh["index_kind"] == kind
    assert sh["range_index"] or kind != "range"


def test_index_kind_follows_the_ops():
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [3, 1, 2]})")
    assert s.state()["sheets"][0]["index_kind"] == "range"
    s.add_op("sort", "d", {"by": [{"col": 0, "asc": True}]})
    assert s.state()["sheets"][0]["index_kind"] == "int"
    s.add_op("reset_index", "d", {})
    assert s.state()["sheets"][0]["index_kind"] == "range"
    s.undo(); s.undo()
    assert s.state()["sheets"][0]["index_kind"] == "range"


@pytest.mark.full
def test_index_kind_costs_nothing_on_a_million_rows():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': np.arange(1_000_000)}).iloc[::-1]")
    t = time.perf_counter()
    from bamboosheet.session import _index_kind

    for _ in range(1000):
        _index_kind(s["d"], False)
    assert time.perf_counter() - t < 0.05 and s.state()["sheets"][0]["index_kind"] == "int"


# -- long and formatted text must never be written back cut or rounded

LONG_TEXT = "word " * 2000  # 10,000 characters


@pytest.fixture
def longs():
    s = Session(autosave=False)
    s.add_frames({"t": pd.DataFrame({
        "a": [LONG_TEXT, "short"], "n": [0.1 + 0.2, 1 / 3], "ts": pd.to_datetime(["2024-01-01 10:00:00.123456789"] * 2),
        "tz": pd.to_datetime(["2024-06-01 10:00:00.5", "2024-01-01"], format="ISO8601").tz_localize("Europe/Paris"),
        "nl": ["one\ntwo\r\nthree\n", "x"], "b": [True, False], "i": [2**60, 1], "j": [{"a": 1}, [1, 2]]})})
    return s


def test_rows_marks_cut_text_and_sends_at_most_300_characters(longs):
    r = longs.rows("t", 0, 2)["rows"]
    assert r[0][0] == {"text": LONG_TEXT[:300], "long": True, "cut": True} and r[1][0] == "short"
    assert len(json.dumps(r)) < 1500  # not 10 kB
    exact = "y" * 300
    longs.add_code("t.loc[1, 'a'] = 'y' * 300\nt.loc[0, 'a'] = 'z' * 301")
    r = longs.rows("t", 0, 2)["rows"]
    assert r[1][0] == exact and r[0][0] == {"text": "z" * 300, "long": True, "cut": True}  # 300 is not cut, 301 is
    assert r[0][1] == 0.30000000000000004  # numbers are never cut or rounded


def test_cell_gives_the_whole_edit_text(longs):
    assert longs.cell("t", 0, 0) == {"text": LONG_TEXT, "cut": False, "kind": "text", "rev": longs.rev}
    assert longs.cell("t", 0, 1)["text"] == "0.30000000000000004" and longs.cell("t", 1, 1)["text"] == repr(1 / 3)
    assert longs.cell("t", 0, 2)["text"] == "2024-01-01 10:00:00.123456789"
    assert longs.cell("t", 0, 3)["text"] == "2024-06-01 10:00:00.500000+02:00" and longs.cell("t", 1, 3)["text"] == "2024-01-01"
    assert longs.cell("t", 0, 4)["text"] == "one\ntwo\r\nthree\n"
    assert longs.cell("t", 0, 5)["text"] == "true" and longs.cell("t", 0, 6)["text"] == str(2**60)
    assert longs.cell("t", 0, 7)["text"] == "{'a': 1}" and longs.cell("t", 0, 2)["kind"] == "date"
    longs.add_code("t.loc[1, 'n'] = float('nan')\nt.loc[1, 'a'] = None")
    assert longs.cell("t", 1, 1)["text"] == "" and longs.cell("t", 1, 0)["text"] == ""
    for bad in ((9, 0), (0, 9), (-1, 0), (0, -1), ("0", 0), (True, 0), (0, 1.5)):
        with pytest.raises(OpError):
            longs.cell("t", *bad)
    with pytest.raises(OpError):
        longs.cell("nope", 0, 0)


def test_cell_refuses_more_than_5_megabytes():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': ['x' * 5_000_000, 'y' * 5_000_001]})")
    assert len(s.cell("d", 0, 0)["text"]) == 5_000_000
    with pytest.raises(OpError, match=r"5,000,001 characters.*5,000,000"):
        s.cell("d", 1, 0)


def test_editing_a_cell_with_its_own_text_changes_nothing(longs):
    """The F2 + Enter round trip of every kind of cell: the text of `cell` typed back gives the same value."""
    pytest.importorskip("bamboosheet.ops")
    for col in range(8):
        before = longs["t"].iat[0, col]
        text = longs.cell("t", 0, col)["text"]
        longs.add_op("set_cells", "t", {"row": 0, "col": col, "values": [[text]]})
        after = longs["t"].iat[0, col]
        if col == 7:  # a dict is shown as text; editing it makes it text: the interface must not write it back unchanged
            continue
        assert type(after) is type(before) and after == before, (col, before, after)
    longs.add_op("set_cells", "t", {"row": 0, "col": 0, "values": [[LONG_TEXT + "X"]]})
    assert longs["t"].iat[0, 0] == LONG_TEXT + "X"


@pytest.mark.parametrize("text", ["a\nb", "a\r\nb", "\nlead", "trail\n", "  pad  \n  pad", "tab\there", "a\n\n\nb", "x" * 100_000 + "\ny"])
def test_set_cells_keeps_line_breaks_and_spaces_exactly(text):
    pytest.importorskip("bamboosheet.ops")
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': ['q', 'r']})")
    s.add_op("set_cells", "d", {"row": 1, "col": 0, "values": [[text]]})
    assert s["d"].iat[1, 0] == text
    script = _run_raw(s.state()["steps"])  # the generated code gives the same text
    assert script["d"].iat[1, 0] == text


def test_copy_is_complete(longs):
    text = longs.copy("t", 0, 1, 0, 7)["text"]
    first, rest = text.split("\t", 1)
    assert first == LONG_TEXT and "0.30000000000000004" in rest and "2024-01-01 10:00:00.123456789" in rest
    assert '"one\ntwo\r\nthree\n"' in rest  # line breaks stay, in quotes
    assert longs.copy("t", 0, 0, 0, 0, ranges=[box(0, 0, 0, 0)])["text"] == LONG_TEXT


def test_unique_marks_values_too_long_to_filter_by(longs):
    longs.add_code("t.loc[1, 'a'] = 'k' * 2500")
    out = longs.unique("t", 0)
    by = {len(v["text"]): v for v in out["values"]}
    assert by[2000]["cut"] is True and by[2000]["value"]["cut"] is True and len(by[2000]["value"]["text"]) == 300
    short = longs.unique("t", 4)["values"]
    assert all("cut" not in v for v in short) and short[0]["text"] in ("one\ntwo\r\nthree\n", "x")
    assert longs.unique("t", 0, search="kkkk")["distinct"] == 1  # the search sees the whole text


def test_find_looks_at_the_whole_text_not_the_cut_one(longs):
    longs.add_code("t.loc[1, 'a'] = 'start ' + 'pad ' * 1000 + 'NEEDLE here'")
    assert longs.find("t", "needle")["total"] == 1 and longs.find("t", "needle")["row"] == 1
    assert longs.find("t", "0.30000000000000004")["total"] == 1  # full precision
    assert longs.find("t", "10:00:00.123456789")["total"] == 2


def test_example_ghosts_are_cut_like_cells(monkeypatch):
    from bamboosheet import examples as exmod

    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': ['x' * 1000, 'y'], 'b': [None, None]})")
    cand = types.SimpleNamespace(expr="d['a']", label="copy", preview=[], differs=False)
    monkeypatch.setattr(exmod, "infer", lambda *a: [cand])
    vals = s.examples("d", 1, [{"row": 1, "text": "y"}], start=0, count=2)["candidates"][0]["values"]
    assert vals == ["x" * 300, "y"]
    seen = []
    monkeypatch.setattr(exmod, "infer", lambda df, col, examples, sheet: seen.append(examples) or [cand])
    s.examples("d", 0)  # the cells of the column as examples reach the examples module whole
    assert seen[0][0]["text"] == "x" * 1000


# ------------------------------------------------------------------ position-based steps after an edit upstream

def _filtered(code):
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'r': list('NSNSNS'), 'v': range(6)})")
    s.add_code("d = d[d['r'] == 'N']")
    s.add_code(code)
    return s, s.state()["steps"]


def test_position_step_after_removed_filter_warns():
    s, st = _filtered("d = d.drop(d.index[1])")
    r = s.delete_step(st[1]["id"])
    assert r["notice"] and "by position" in r["notice"] and "other rows" in r["notice"]
    assert s.undo()["notice"] is None  # only the call that caused it carries the notice


def test_label_step_after_removed_filter_is_quiet():
    s, st = _filtered("d = d.drop(2)")
    assert s.delete_step(st[1]["id"])["notice"] is None


def test_position_step_that_lands_on_the_same_rows_is_quiet():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'v': range(5)})")
    s.add_code("d['w'] = d['v'] * 2")
    s.add_code("d = d.iloc[1:]")
    st = s.state()["steps"]
    assert s.edit_step(st[1]["id"], "d['w'] = d['v'] * 3")["notice"] is None
    assert s.delete_step(st[1]["id"])["notice"] is None


def test_edit_and_update_report_moved_positions():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'v': range(6)})")
    s.add_code("d = d.iloc[1:]")
    s.add_code("d.iloc[0, 0] = 99")
    st = s.state()["steps"]
    r = s.edit_step(st[1]["id"], "d = d.iloc[2:]")
    assert r["notice"] and "other rows" in r["notice"]
    s2, st2 = _filtered("d = d.drop(d.index[0])")
    r = s2.edit_step(st2[1]["id"], "d = d[d['r'] == 'S']")
    assert r["notice"] and "other rows" in r["notice"]
    r = s2.edit_step(st2[1]["id"], "d = d[d['r'] == 'S']")
    assert r["notice"] is None  # same code again, nothing moves


def test_position_check_gives_up_loudly_on_a_big_sheet(monkeypatch):
    monkeypatch.setattr(Session, "_COMPARE_ROWS", 3)
    s, st = _filtered("d = d.drop(d.index[1])")
    assert "rows may have moved" in s.delete_step(st[1]["id"])["notice"]


# ------------------------------------------------------------------ join_check with a closest match, example texts

def test_join_check_follows_the_match_option():
    s = Session(autosave=False)
    s.add_code("a = pd.DataFrame({'k': [1, 5, 7, 10, 12, None]})\n"
               "b = pd.DataFrame({'k': [4, 8, 11], 'v': [1, 2, 3]})")
    p = {"other": "b", "left_on": [0], "right_on": [0]}
    r = s.join_check("a", p)
    assert r["matched"] == 0
    r = s.join_check("a", {**p, "match": "next_smaller"})  # 5->4, 7->4, 10->8, 12->11
    assert (r["matched"], r["left_only"], r["right_only"], r["repeats_left_rows"]) == (4, 2, 0, False)  # a closest match never repeats a left row
    r = s.join_check("a", {**p, "match": "next_larger"})  # 1->4, 5->8, 7->8, 10->11
    assert (r["matched"], r["left_only"], r["right_only"], r["repeats_left_rows"]) == (4, 2, 0, False)  # a closest match never repeats a left row
    for bad in ({"match": "nearest"}, {"match": "next_smaller", "left_on": [0, 0], "right_on": [0, 0]}):
        with pytest.raises(OpError):
            s.join_check("a", {**p, **bad})


def test_example_text_of_whole_floats():
    assert grid.example_text(1001.0) == "1001"
    assert grid.example_text(2.5) == "2.5"
    assert grid.example_text("x") == "x"
    assert grid.example_text(np.float64(7.0)) == "7"


# ------------------------------------------------------------------ pandas-expert findings

def test_with_data_keeps_what_parquet_would_change(tmp_path, monkeypatch):
    import decimal
    import pyarrow as pa
    frames = {
        "dec": pd.DataFrame({"a": pd.array([decimal.Decimal("1.1"), None], dtype=pd.ArrowDtype(pa.decimal128(5, 2)))}),
        "secs": pd.DataFrame({"a": pd.array(pd.to_datetime(["2020-01-01", "2021-01-01"]), dtype="datetime64[s]")}),
        "lst": pd.DataFrame({"a": pd.array([[1], [2]], dtype=pd.ArrowDtype(pa.list_(pa.int64())))}),
        "mixed": pd.DataFrame({1: [1], "b": [2]}),
        "plain": pd.DataFrame({"a": [1, 2], "b": ["x", None], "c": [1.5, np.nan]}),
    }
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames(frames)
    s.save_script(str(tmp_path / "t.py"), with_data=True)
    kinds = {p.name.split("_", 1)[1]: p.suffix for p in tmp_path.iterdir() if p.suffix in (".pkl", ".parquet")}
    assert kinds == {"dec.pkl": ".pkl", "secs.pkl": ".pkl", "lst.pkl": ".pkl", "mixed.pkl": ".pkl", "plain.parquet": ".parquet"}
    g = {}
    monkeypatch.chdir(tmp_path)
    exec((tmp_path / "t.py").read_text(), g)
    for k, df in frames.items():
        pd.testing.assert_frame_equal(g[k], df, check_exact=True)


def test_same_frame_samples_big_frames(monkeypatch):
    monkeypatch.setattr(Session, "_EXACT_ROWS", 5)
    a = pd.DataFrame({"x": range(100)})
    assert Session._same_frame(a, a.copy())
    assert not Session._same_frame(a, a.astype({"x": "float64"}))
    b = a.copy()
    b.loc[50, "x"] = None
    assert not Session._same_frame(a, b.astype("int64", errors="ignore"))


def test_unseeded_random_gets_a_notice():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1, 2]})")
    s.add_code("d['k'] = 1")
    s.add_code("d['r'] = np.random.rand(2)")
    st = s.state()["steps"]
    r = s.edit_step(st[1]["id"], "d['k'] = 2")
    assert r["notice"] and "Step 3" in r["notice"] and "seed" in r["notice"]
    assert s.edit_step(st[2]["id"], "d['r'] = np.random.rand(2) + 1")["notice"] is not None  # the edited step runs again too
    s.add_code("d['m'] = 1")
    assert s.edit_step(s.state()["steps"][-1]["id"], "d['m'] = 2")["notice"] is None  # the random step is before the change
    for code in ("np.random.seed(1)\nd['r'] = np.random.rand(2)", "d['r'] = d.sample(2, random_state=1).a.values",
                 "d['r'] = np.random.default_rng(3).random(2)"):
        s2 = Session(autosave=False)
        s2.add_code("d = pd.DataFrame({'a': [1, 2]})")
        s2.add_code("d['k'] = 1")
        s2.add_code(code)
        assert s2.edit_step(s2.state()["steps"][1]["id"], "d['k'] = 2")["notice"] is None, code
    for code in ("d['r'] = d.sample(2).a.values", "d['r'] = np.random.default_rng().random(2)", "import random\nd['r'] = random.random()"):
        s2 = Session(autosave=False)
        s2.add_code("d = pd.DataFrame({'a': [1, 2]})")
        s2.add_code("d['k'] = 1")
        s2.add_code(code)
        assert "seed" in s2.edit_step(s2.state()["steps"][1]["id"], "d['k'] = 2")["notice"], code
    s2.add_code("d['k'] = 5")
    n = s2.delete_step(s2.state()["steps"][1]["id"])["notice"]
    assert n and "Step 3" in n  # numbered as the person saw it


@pytest.mark.parametrize("code", ["raise KeyboardInterrupt", "raise SystemExit(1)", "raise GeneratorExit", "raise KeyboardInterrupt('x')"])
def test_raised_interrupts_are_ordinary_step_errors(code):
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1]})")
    with pytest.raises(OpError):
        s.add_code(code)
    assert len(s.state()["steps"]) == 1
    s.add_code("d['b'] = 2")  # the session works on


def test_input_gives_a_sentence():
    s = Session(autosave=False)
    with pytest.raises(OpError, match="no keyboard"):
        s.add_code("x = input('name? ')")


def test_circular_formulas_are_refused():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'f': [1, 2], 'g': [3, 4]})")
    s.add_op("set_column", "d", {"col": 0, "formula": "=g+1"})
    with pytest.raises(OpError, match='circle.*"g" and "f"|circle.*"f"') as e:
        s.add_op("set_column", "d", {"col": 1, "formula": "=f+1"})
    assert '"f"' in str(e.value) and '"g"' in str(e.value)
    assert len(s.state()["steps"]) == 2
    s.add_op("set_column", "d", {"col": 1, "formula": "=f*0+5"}) if False else None
    s.add_op("add_column", "d", {"name": "h", "formula": "=g+f"})  # not a circle


def test_a_broken_later_step_is_said_plainly():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1, 2]})")
    s.add_code("d['double'] = d['a'] * 2")
    s.add_code("d['x'] = 1")
    s.add_code("d['y'] = d['double'] + 1")
    st = s.state()["steps"]
    with pytest.raises(OpError) as e:
        s.delete_step(st[1]["id"])
    msg = str(e.value)
    assert msg.startswith('Step 4 needs something this step made ("double"), so nothing was changed.') and "KeyError" in msg
    with pytest.raises(OpError, match=r'^Step 4 needs something this step made \("double"\)'):
        s.edit_step(st[1]["id"], "d['triple'] = d['a'] * 3")
    with pytest.raises(OpError, match="^Step 4 "):
        s.edit_step(st[1]["id"], "d['z'] = 1")  # 'double' is gone as well
    assert len(s.state()["steps"]) == 4 and "double" in s["d"]
    with pytest.raises(OpError, match="NameError|not defined"):
        s.edit_step(st[2]["id"], "d['x'] = nothing_here")  # the edited step itself keeps the plain message


# ------------------------------------------------------------------ timeline: a marker among the steps

def _tl():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1, 2, 3]})")
    for code in ("d['b'] = d['a'] * 2", "d['c'] = d['b'] + 1", "d['e'] = d['c'] * 10"):
        s.add_code(code)
    return s


def _status(st):
    return [x["status"] for x in st["steps"]]


def test_goto_moves_the_marker_without_an_undo_entry():
    s = _tl()
    rev = s.state()["steps"]
    st = s.goto(2)
    assert (st["cursor"], st["at_end"]) == (2, False) and _status(st) == ["done", "done", "later", "later"]
    assert list(s["d"].columns) == ["a", "b"] and [x["id"] for x in st["steps"]] == [x["id"] for x in rev]
    undone = s.undo()  # the undo history holds only the four additions: the move of the marker is not one of them
    assert undone["cursor"] == 3 and len(undone["steps"]) == 3
    assert s.goto(3)["at_end"] and list(s["d"].columns) == ["a", "b", "c"]
    for bad in (-1, 99, True, "1"):
        with pytest.raises(OpError):
            s.goto(bad)


def test_new_work_goes_in_at_the_marker():
    s = _tl()
    s.goto(2)
    st = s.add_code("d['m'] = 7")
    assert [x["label"] for x in st["steps"]][2].startswith("Code") and st["cursor"] == 3
    assert _status(st) == ["done", "done", "done", "later", "later"] and list(s["d"].columns) == ["a", "b", "m"]
    st = s.add_op("add_column", "d", {"name": "f", "formula": "=a+100"})
    assert st["cursor"] == 4 and st["steps"][3]["op"] == "add_column" and _status(st)[4:] == ["later", "later"]
    s.add_frames({"x": pd.DataFrame({"z": [1]})})
    assert "x" in s.frames() and s.state()["cursor"] == 5
    s.goto(len(s.state()["steps"]))
    assert list(s["d"].columns) == ["a", "b", "m", "f", "c", "e"]
    assert s.state()["at_end"]


def test_goto_stops_before_a_step_that_fails():
    s = _tl()
    s.goto(1)
    sid = s.state()["steps"][2]["id"]
    s.edit_step(sid, "d['c'] = d['nothing'] + 1")  # a later step: only checked when the marker gets there
    st = s.goto(4)
    assert st["cursor"] == 2 and st["stopped"]["id"] == sid and "nothing" in st["stopped"]["message"]
    assert _status(st) == ["done", "done", "failed", "later"] and "nothing" in st["steps"][2]["error"]
    s.edit_step(sid, "d['c'] = d['b'] + 1")
    assert s.state()["steps"][2]["status"] == "later"
    assert s.goto(4)["at_end"]


def test_move_and_off():
    s = _tl()
    a, b, c, e = (x["id"] for x in s.state()["steps"])
    before = s.state()["steps"]
    for sid, to in ((c, 0), (e, 1)):  # c needs d, e needs c
        with pytest.raises(OpError, match="stop working"):
            s.step_move(sid, to)
    assert s.state()["steps"] == before and not s.state()["can_redo"]
    z = s.add_code("d['z'] = 5")["steps"][-1]["id"]
    st = s.step_move(z, 1)
    assert [x["id"] for x in st["steps"]] == [a, z, b, c, e]
    assert list(s["d"].columns) == ["a", "z", "b", "c", "e"] and st["at_end"]
    st = s.step_off(z, True)
    assert _status(st)[1] == "off" and "z" not in s["d"]
    with pytest.raises(OpError, match=r'needs something this step made \("b"\)'):
        s.step_off(b, True)
    assert s.step_off(z, False)["steps"][1]["status"] == "done" and "z" in s["d"]
    assert s.undo()["steps"][1]["status"] == "off"
    s.redo()
    # across the marker
    s.goto(2)
    st = s.step_move(z, 4)
    assert st["cursor"] == 1 and st["steps"][4]["id"] == z and _status(st)[1:] == ["later"] * 4
    st = s.step_move(z, 1)  # back to the place it had: before the marker again
    assert st["steps"][1]["id"] == z
    st = s.goto(4)
    s.step_off(e, True)
    assert s.state()["steps"][4]["status"] == "off" and "e" not in s["d"]


def test_undo_and_redo_bring_the_marker_back():
    s = _tl()
    s.goto(2)
    s.add_code("d['m'] = 1")  # marker at 3
    s.goto(1)
    s.add_code("d['n'] = 1")
    assert s.state()["cursor"] == 2
    st = s.undo()
    assert st["cursor"] == 1 and list(s["d"].columns) == ["a"]  # the marker was at 1 before n was inserted
    st = s.redo()
    assert st["cursor"] == 2 and "n" in s["d"]
    st = s.undo()
    st = s.undo()
    assert st["cursor"] == 2 and list(s["d"].columns) == ["a", "b"]  # before m was added: marker at 2


def test_timeline_script_covers_all_steps_and_off_steps_survive(tmp_path):
    s = _tl()
    s.step_off(s.state()["steps"][1]["id"], False)
    z = s.add_code("d['z'] = 1")["steps"][-1]["id"]
    s.step_off(z, True)
    s.goto(2)
    full = s.script()
    assert s.state()["cursor"] == 2  # exporting does not move the marker
    assert "# %% [off] " in full and "# d['z'] = 1" in full and "d['e'] = d['c'] * 10" in full
    g = {}
    exec(full, g)
    assert list(g["d"].columns) == ["a", "b", "c", "e"]
    p = tmp_path / "t.py"
    s.save_script(str(p))
    t = Session(cwd=tmp_path, autosave=False)
    st = t.open(str(p))
    assert [x["status"] for x in st["steps"]] == ["done"] * 4 + ["off"] and st["at_end"]
    assert [x["code"] for x in st["steps"]] == [x["code"] for x in s.state()["steps"]]
    assert list(t["d"].columns) == ["a", "b", "c", "e"]
    nb = t.export("ipynb")["text"]
    u = Session(cwd=tmp_path, autosave=False)
    (tmp_path / "t.ipynb").write_text(nb)
    assert [x["status"] for x in u.open(str(tmp_path / "t.ipynb"))["steps"]][-1] == "off"


def test_exporting_with_a_failing_later_step_writes_nothing(tmp_path):
    s = _tl()
    s.goto(1)
    s.edit_step(s.state()["steps"][2]["id"], "d['c'] = d['nothing']")
    with pytest.raises(OpError, match="does not run, so nothing was written"):
        s.save_script(str(tmp_path / "x.py"))
    assert not (tmp_path / "x.py").exists() and s.state()["cursor"] == 1
    with pytest.raises(OpError):
        s.export("py")


def test_charts_and_saves_wait_for_the_end(tmp_path):
    s = _tl()
    s.goto(2)
    for call in (lambda: s.save_data("d", str(tmp_path / "o.csv")),
                 lambda: s.add_code("plt.plot([1, 2])")):
        with pytest.raises(OpError, match="Go to the end of the timeline first."):
            call()
    s.goto(4)
    s.save_data("d", str(tmp_path / "o.csv"))


def test_goto_is_served_from_snapshots(monkeypatch):
    s = _tl()
    ran = []
    real = Session._run_step
    monkeypatch.setattr(Session, "_run_step", lambda self, ns, step, reg, *rest: (ran.append(step.id), real(self, ns, step, reg, *rest))[1])
    for to in (1, 3, 0, 4, 2, 4):
        s.goto(to)
    assert ran == []  # every point was kept when the step was first run
    assert s.state()["at_end"]


def test_slow_steps_keep_their_snapshot(monkeypatch):
    monkeypatch.setattr(sess, "KEEP_SNAPSHOTS", 4)
    s = Session(autosave=False)
    s.add_code("import time\nd = pd.DataFrame({'a': [1]})\ntime.sleep(0.05)")
    for i in range(10):
        s.add_code(f"d['c{i}'] = {i}")
    slow = s._keys(s._doc.head)[1]
    assert slow in s._snaps  # not the oldest to go: it was the dear one


def test_timeline_is_unsaved_only_when_the_script_changes(tmp_path):
    s = _tl()
    s.save_script(str(tmp_path / "t.py"))
    assert not s.state()["unsaved"]
    s.goto(1)
    assert not s.state()["unsaved"]
    s.step_off(s.state()["steps"][3]["id"], True)
    assert s.state()["unsaved"]


@pytest.mark.parametrize("seeds", [pytest.param(range(0, 2), id="0-1"), pytest.param(range(2, 7), id="2-6", marks=pytest.mark.full),
                                   pytest.param(range(7, 12), id="7-11", marks=pytest.mark.full)])
def test_timeline_randomized(tmp_path, monkeypatch, seeds):
    import random as rnd
    import matplotlib.pyplot as plt
    monkeypatch.chdir(tmp_path)
    for seed in seeds:
        r = rnd.Random(seed)
        plt.close("all")
        s = Session(cwd=tmp_path, autosave=False)
        s.add_code("d = pd.DataFrame({'a': [3.0, 1.0, 2.0, 5.0], 'k': list('xyxy')})")
        s.add_code("plt.plot(d['a'])")  # a chart and a save belong to the end of the script wherever the marker is
        s.save_data("d", f"o{seed}.csv", overwrite=True)
        s.forget_history()  # undo must not take the chart or the save away
        n, last = [0], [None]

        def fresh(codes):
            ns = {"pd": pd, "np": np, "plt": plt}
            for c in codes:
                exec(c, ns)
            return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame)}

        def check():
            st = s.state()
            head = [x["code"] for x in st["steps"][:st["cursor"]] if x["status"] != "off"]
            want, got = fresh(head), s.frames()
            assert want.keys() == got.keys(), seed
            assert len(st["charts"]) == 1 and len(st["saves"]) == 1, (seed, last[0])
            if st["cursor"] == 0:
                assert got == {} and st["sheets"] == []
            for k in want:
                pd.testing.assert_frame_equal(want[k], got[k])
            if r.random() < 0.3:  # the script, written at any time, is the state at the end
                every = [x["code"] for x in s.state()["steps"] if x["status"] != "off"]
                cur = s.state()["cursor"]
                try:
                    text = s.script()
                except OpError as e:  # a step after the marker does not run: nothing is written, and a fresh run fails too
                    assert "nothing was written" in str(e)
                    with pytest.raises(Exception):
                        fresh(every)
                else:
                    assert text.rindex("# %% [chart]") < text.index("# %% [save]") and text.rstrip().endswith(f'.to_csv("o{seed}.csv", index=False)')
                    g = {}
                    try:
                        exec(text, g)
                        plt.close("all")  # the script draws its chart
                    except NameError:  # the data step is off or after the chart: a fresh run of the same pieces fails alike
                        with pytest.raises(NameError):
                            fresh([*every, "plt.plot(d['a'])"])
                    else:
                        for k, v in fresh(every).items():
                            pd.testing.assert_frame_equal(v, g[k])
                assert s.state()["cursor"] == cur

        def new_step():
            n[0] += 1
            kind = r.choice(["col", "dep", "formula", "sort", "cell", "filter"])
            names = [c for c in (s.frames().get("d").columns if "d" in s.frames() else []) if c != "k"]
            if kind == "col" or not names:
                return lambda: s.add_code(f"d['n{n[0]}'] = {n[0]}")
            if kind == "dep":
                return lambda: s.add_code(f"d['n{n[0]}'] = d[{r.choice(names)!r}] + 1")
            if kind == "formula":
                return lambda: s.add_op("add_column", "d", {"name": f"f{n[0]}", "formula": f"={r.choice(names)}+1"})
            if kind == "sort":
                return lambda: s.add_op("sort", "d", {"by": [{"col": 0, "asc": r.random() < 0.5}]})
            if kind == "cell":
                return lambda: s.add_op("set_cells", "d", {"row0": 0, "row1": 0, "col0": 0, "col1": 0, "value": str(n[0])}) if False else s.add_code("d.loc[d.index[0], d.columns[0]] = 9.0")
            return lambda: s.add_op("filter", "d", {"conditions": [{"col": 0, "op": "ge", "value": "0"}], "match": "all"})

        for _ in range(60):
            st = s.state()
            steps = st["steps"]
            last[0] = act = r.choice(["add", "add", "goto", "goto", "move", "off", "edit", "delete", "undo", "redo"])
            before = (st["cursor"], [(x["id"], x["code"], x["status"]) for x in steps])
            try:
                if act == "add":
                    new_step()()
                elif act == "goto":
                    s.goto(r.randint(0, len(steps)))
                elif act == "move" and steps:
                    s.step_move(r.choice(steps)["id"], r.randrange(len(steps)))
                elif act == "off" and steps:
                    x = r.choice(steps)
                    s.step_off(x["id"], x["status"] != "off")
                elif act == "edit" and len(steps) > 1:
                    x = r.choice(steps[1:])
                    s.edit_step(x["id"], r.choice(["d['q'] = 1", "d['q'] = d['a'] * 2", "d['n1'] = d['a']"]))
                elif act == "delete" and len(steps) > 1:
                    s.delete_step(r.choice(steps[1:])["id"])
                elif act == "undo" and st["can_undo"]:
                    s.undo()
                elif act == "redo" and st["can_redo"]:
                    s.redo()
            except OpError:
                now = s.state()
                assert (now["cursor"], [(x["id"], x["code"], x["status"]) for x in now["steps"]]) == before or act == "goto", (seed, act)
            check()


def test_edits_after_moving_the_marker_are_steps_of_their_own():
    s = Session(autosave=False)
    s.add_code("sales = pd.DataFrame({'price': [1, 2, 3]})")
    edit(s, 0, 0, "5")
    edit(s, 1, 0, "6")
    assert len(s.state()["steps"]) == 2  # two edits in a row make one step
    s.goto(2)
    edit(s, 2, 0, "7")
    assert len(s.state()["steps"]) == 3
    s.goto(3)
    s.step_off(s.state()["steps"][0]["id"], False)
    edit(s, 0, 0, "8")
    edit(s, 1, 0, "9")
    assert len(s.state()["steps"]) == 4
    s.goto(3)
    s.step_move(s.state()["steps"][3]["id"], 3)
    edit(s, 2, 0, "1")
    assert len(s.state()["steps"]) == 5


def test_update_of_a_step_after_the_marker_says_go_there_first(shop):
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    sid = next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort")
    shop.goto(0)
    with pytest.raises(OpError, match="^Go to this step first.$"):
        shop.update_step(sid, {"by": [{"col": 0, "asc": False}]})
    shop.goto(len(shop.state()["steps"]))
    shop.update_step(sid, {"by": [{"col": 0, "asc": False}]})


def test_failed_save_leaves_no_file_and_keeps_the_old_one(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"t": pd.DataFrame({"t": pd.to_datetime(["2020-01-01"]).tz_localize("UTC"), "v": [1]}),
                  "m": pd.DataFrame({"x": [1, 2], "mix": [1, "a"]}), "c": pd.DataFrame({"z": [1 + 2j, 3j]})})
    with pytest.raises(OpError, match='Column "t" has a time zone.*csv or .parquet'):
        s.save_data("t", "out.xlsx")
    assert not (tmp_path / "out.xlsx").exists()
    with pytest.raises(OpError, match='Column "mix" mixes different kinds of values'):
        s.save_data("m", "m.parquet")
    assert not (tmp_path / "m.parquet").exists()
    with pytest.raises(OpError, match='Column "z" holds complex numbers'):
        s.save_data("c", "c.parquet")
    assert not (tmp_path / "c.parquet").exists()
    (tmp_path / "old.parquet").write_bytes(b"precious")
    with pytest.raises(OpError, match='Column "mix"'):
        s.save_data("m", "old.parquet", overwrite=True)
    assert (tmp_path / "old.parquet").read_bytes() == b"precious"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".bamboosheet")) == []  # no copy left behind
    assert not s.state()["saves"]
    s.save_data("m", "m.csv")
    assert (tmp_path / "m.csv").exists() and len(s.state()["saves"]) == 1


def test_held_memory_is_kept_in_step_with_the_snapshots(monkeypatch):
    from bamboosheet import memory

    monkeypatch.setattr(sess, "KEEP_SNAPSHOTS", 5)
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': np.arange(1000.0)})")
    for i in range(12):
        s.add_code(f"d['c{i}'] = d['a'] + {i}")
        if i % 4 == 3:
            s.undo()
            s.goto(len(s.state()["steps"]) - 1)
        assert abs(s._held - memory.footprint(s._snaps.values())) <= 0.02 * s._held  # an estimate: small index objects may be counted twice
    assert set(s._pieces) == set(s._snaps)


def test_wide_sheet_is_cheap_to_describe():
    s = Session(autosave=False)
    s.add_frames({"w": pd.DataFrame(np.ones((5, 20_000)), columns=[f"c{i}" for i in range(20_000)])})
    s.add_code("w['x'] = 'a'")
    t = time.perf_counter()
    for i in range(3):
        s.add_code(f"w['y{i}'] = 1")
        s.rows("w", 0, 5)
    assert (time.perf_counter() - t) / 3 < 0.5
    r = s.rows("w", 0, 5)
    assert len(r["rows"][0]) == 20_004 and r["rows"][0][0] == 1 and r["rows"][0][20_000] == "a"


# ------------------------------------------------------------------ a person's own script runs as `python script.py` does

def _script_folder(tmp_path, name, helper_value):
    d = tmp_path / name
    d.mkdir()
    (d / "helper.py").write_text(f"X = {helper_value}\n")
    (d / "main.py").write_text(
        "import sys, helper\nimport pandas as pd\nargv = list(sys.argv)\nwhere = __file__\nme = __name__\n"
        "df = pd.DataFrame({'x': [helper.X]})\n")
    return d


def test_loaded_script_has_file_name_main_argv_and_its_folder_on_the_path(tmp_path):
    d = _script_folder(tmp_path, "one", 1)
    before = (list(sys.path), list(sys.argv))
    s = Session(cwd=tmp_path, autosave=False)
    st = s.load_script(str(d / "main.py"))
    ns = s._ns
    assert ns["__file__"] == str(d / "main.py") and ns["me"] == "__main__" and ns["argv"] == [str(d / "main.py")]
    assert s["df"]["x"].tolist() == [1] and [x["name"] for x in st["sheets"]] == ["df"]
    assert (list(sys.path), list(sys.argv)) == before  # nothing is left behind
    sid = st["steps"][0]["id"]
    s.add_code("df['y'] = 2")
    for call in (lambda: s.goto(1), lambda: s.undo(), lambda: s.redo(), lambda: s.edit_step(sid, st["steps"][0]["code"] + "\nz = 1")):
        call()
        assert s._ns["__file__"] == str(d / "main.py") and s._ns["__name__"] == "__main__"
    assert not any(k.startswith("__") for k in s.frames())
    s.goto(0)
    assert s._ns["__file__"] == str(d / "main.py")  # the start of the timeline is the script's namespace too
    t = Session(cwd=tmp_path, autosave=False)
    t.add_code("x = 1")
    assert "__file__" not in t._ns


def test_a_second_script_gets_its_own_neighbours_and_a_new_document_forgets_the_first(tmp_path):
    a, b = _script_folder(tmp_path, "a", 1), _script_folder(tmp_path, "b", 22)
    s = Session(cwd=tmp_path, autosave=False)
    s.load_script(str(a / "main.py"))
    assert s["df"]["x"].tolist() == [1]
    s.load_script(str(b / "main.py"))
    assert s["df"]["x"].tolist() == [22]
    (tmp_path / "t.csv").write_text("a\n1\n")
    s.open(str(tmp_path / "t.csv"), replace_doc=True)
    assert "__file__" not in s._ns and "helper" not in sys.modules and str(b) not in sys.path


def test_missing_package_is_said_plainly_but_a_near_module_is_left_alone(tmp_path):
    d = tmp_path / "proj" / "sub"
    d.mkdir(parents=True)
    (tmp_path / "proj" / "sibling_pkg").mkdir()
    (d / "far.py").write_text("import not_installed_anywhere_xyz\n")
    (d / "near.py").write_text("import sibling_pkg\n")
    s = Session(cwd=tmp_path, autosave=False)
    with pytest.raises(OpError) as e:
        s.load_script(str(d / "far.py"))
    msg = str(e.value)
    assert 'This script needs the package "not_installed_anywhere_xyz"' in msg and sys.executable in msg
    assert f"{sys.executable} -m pip install not_installed_anywhere_xyz" in msg
    with pytest.raises(OpError, match="No module named 'sibling_pkg'"):
        s.load_script(str(d / "near.py"))
    assert 'needs the package "sibling_pkg"' not in s._missing.__doc__  # a plain assertion that the helper is the one used


def test_script_with_tables_only_inside_functions_says_so_and_keeps_its_figure(tmp_path):
    p = tmp_path / "f.py"
    p.write_text("import pandas as pd\nimport matplotlib.pyplot as plt\n\ndef main():\n    df = pd.DataFrame({'a': [1]})\n"
                 "    plt.plot([1, 2, 3])\n    return df\n\nif __name__ == '__main__':\n    main()\n")
    s = Session(cwd=tmp_path, autosave=False)
    st = s.load_script(str(p))
    assert st["sheets"] == [] and len(st["charts"]) == 1 and st["notice"] is None  # the figure is something to show
    assert s.render_chart(st["charts"][0]["id"])["image"]
    assert "drawn by step" not in s.script()  # the script step draws it again; no extra cell is written
    q = tmp_path / "g.py"
    q.write_text("import pandas as pd\n\ndef main():\n    return pd.DataFrame({'a': [1]})\n\nif __name__ == '__main__':\n    main()\n")
    st = Session(cwd=tmp_path, autosave=False).load_script(str(q))
    assert st["notice"].startswith("The tables of this script live inside its functions, so there is nothing to show.")


def test_recovered_script_keeps_its_file_name(tmp_path):
    d = _script_folder(tmp_path, "r", 3)
    s = Session(cwd=tmp_path)
    s.load_script(str(d / "main.py"))
    s.add_code("df['y'] = 1")
    fresh = Session(cwd=tmp_path)
    fresh.recover()
    assert fresh._ns["__file__"] == str(d / "main.py") and fresh._ns["__name__"] == "__main__" and "y" in fresh["df"]


# ------------------------------------------------------------------ wide sheets

def test_rows_window_of_columns():
    s = Session(autosave=False)
    s.add_frames({"w": pd.DataFrame(np.arange(40.0).reshape(2, 20), columns=[f"c{i}" for i in range(20)]).assign(t="x")})
    full = s.rows("w", 0, 5)
    part = s.rows("w", 0, 5, 3, 6)
    assert (part["c0"], part["c1"]) == (3, 6) and "c0" not in full
    assert part["rows"] == [r[3:6] for r in full["rows"]] and part["index"] == full["index"]
    assert s.rows("w", 1, 1, 18, 99)["rows"] == [full["rows"][1][18:]] and s.rows("w", 0, 1, 99, 120)["rows"] == [[]]
    assert s.rows("w", 0, 1, None, 2)["rows"] == [full["rows"][0][:2]] and s.rows("w", 0, 1, 5, 2)["rows"] == [[]]


def test_columns_key_changes_only_when_an_entry_does():
    s = Session(autosave=False)
    s.add_frames({"d": pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})})
    key = lambda: s.state()["sheets"][0]["columns_key"]  # noqa: E731
    k0 = key()
    s.add_op("set_cells", "d", {"row": 0, "col": 0, "values": [["5"]]})
    assert key() == k0 and s.state()["sheets"][0]["columns"]  # a cell changed, no entry did
    s.add_code("d['c'] = d['a'] * 2")
    k1 = key()
    assert k1 != k0
    s.add_op("sort", "d", {"by": [{"col": 0, "asc": False}]})
    assert key() == k1
    s.add_op("add_column", "d", {"name": "f", "formula": "=a+1"})
    k2 = key()
    assert k2 != k1
    s.add_code("d['b'] = d['b'].astype('category')")
    k3 = key()
    assert k3 != k2
    s.add_code("d['m'] = ['x', 'y']\nd['m'] = d['m'].astype(object)")
    k4 = key()
    s.add_code("d['m'] = [1, 2]\nd['m'] = d['m'].astype(object)")
    assert key() != k4  # an object column that turned to numbers shows another kind
    other = Session(autosave=False)
    other.add_frames({"d": pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})})
    assert other.state()["sheets"][0]["columns_key"] != k0  # never equal across documents or runs


def test_wide_sheet_state_is_quick_when_nothing_changes_in_the_columns():
    s = Session(autosave=False)
    s.add_frames({"w": pd.DataFrame(np.ones((3, 30_000)), columns=[f"c{i}" for i in range(30_000)])})
    s.add_code("w['x'] = 1")
    t = time.perf_counter()
    for i in range(5):
        s.add_op("set_cells", "w", {"row": 0, "col": 0, "values": [[str(i)]]})
    assert (time.perf_counter() - t) / 5 < 0.1


# ------------------------------------------------------------------ one big step cut into sections, and joined again

SCRIPT = '''"""Doc."""
from __future__ import annotations
import pandas as pd
import numpy as np

SIZE = 3
NAMES = ["a", "b"]

def helper(x: int) -> int:
    return x + 1


# ---- 1. Load ----
df = pd.DataFrame({"a": range(SIZE)})

df["b"] = helper(df["a"])
# second thought

# === 2. Derive ===
df["c"] = df["a"] * 2

# a comment after a blank line
total = df["c"].sum()

if __name__ == "__main__":
    n = len(df)
'''


def _sc():
    s = Session(autosave=False)
    s.add_code(SCRIPT.strip())
    return s


def test_split_cuts_at_sections_and_keeps_every_character():
    parts = sess.split_code(SCRIPT.strip())
    assert "\n".join(t for _, t in parts) == SCRIPT.strip()
    assert [l for l, _ in parts] == [None, "1. Load", None, "2. Derive", "a comment after a blank line", None]
    assert parts[0][1].count("def helper") == 1 and "SIZE = 3" in parts[0][1] and "import numpy" in parts[0][1]  # declarations stay together
    assert 'df["b"]' in parts[2][1] and "second thought" in parts[2][1]  # a blank line between statements cuts; a comment before a banner does not
    assert parts[5][1].startswith("if __name__")
    with pytest.raises(OpError, match="mistake in line 1"):
        sess.split_code("x = (1")


def test_step_split_and_join_are_one_undo_entry_each_and_keep_the_namespace():
    s = _sc()
    sid = s.state()["steps"][0]["id"]
    one = s["df"].copy()
    st = s.step_split(sid)
    codes = [x["code"] for x in st["steps"]]
    assert len(codes) >= 4 and "\n".join(codes) == SCRIPT.strip() and st["steps"][0]["id"] == sid
    assert [x["label"] for x in st["steps"]][1:4:2] == ["1. Load", "2. Derive"]
    pd.testing.assert_frame_equal(s["df"], one)
    assert "total" in s._ns and s._ns["SIZE"] == 3  # `from __future__`, defs and constants work across parts
    s.goto(2)
    assert "df" in s.frames() and "c" not in s["df"]
    s.goto(len(codes))
    back = s.undo()
    assert len(back["steps"]) == 1 and back["steps"][0]["code"] == SCRIPT.strip()
    st = s.redo()
    joined = s.step_join(st["steps"][1]["id"])
    assert len(joined["steps"]) == len(codes) - 1 and "\n".join(x["code"] for x in joined["steps"]) == SCRIPT.strip()
    pd.testing.assert_frame_equal(s["df"], one)
    for _ in range(len(joined["steps"]) - 1):
        s.step_join(s.state()["steps"][0]["id"])
    assert s.state()["steps"][0]["code"] == SCRIPT.strip()
    with pytest.raises(OpError, match="no step after"):
        s.step_join(s.state()["steps"][0]["id"])


def test_step_split_at_a_line_and_refusals():
    s = Session(autosave=False)
    s.add_code("a = 1\nb = (2 +\n     3)\nc = 4")
    sid = s.state()["steps"][0]["id"]
    for at in (1, 3, 9, 0, True):
        with pytest.raises(OpError):
            s.step_split(sid, at)
    st = s.step_split(sid, 4)
    assert [x["code"] for x in st["steps"]] == ["a = 1\nb = (2 +\n     3)", "c = 4"]
    with pytest.raises(OpError, match="only one part"):
        s.step_split(st["steps"][1]["id"])
    s.add_code("import os\nimport sys")
    with pytest.raises(OpError, match="only one part"):
        s.step_split(s.state()["steps"][-1]["id"])
    s.add_code("y = len('a')\n\nz = 2")
    s.goto(1)
    later = s.state()["steps"][-1]["id"]
    st = s.step_split(later)  # after the marker: only cut, not run
    assert st["cursor"] == 1 and len(st["steps"]) == 5 and st["steps"][-1]["status"] == "later"
    with pytest.raises(OpError, match="marker is between"):
        s.step_join(s.state()["steps"][0]["id"])


def test_step_split_refuses_steps_made_by_operations(shop):
    shop.add_op("sort", "sales", {"by": [{"col": 0, "asc": True}]})
    with pytest.raises(OpError, match="operation"):
        shop.step_split(next(x["id"] for x in shop.state()["steps"] if x["op"] == "sort"))
    a = shop.state()["steps"][0]["id"]
    with pytest.raises(OpError):
        shop.step_join(a)


def test_load_script_with_split_cuts_a_plain_script_once(tmp_path, monkeypatch):
    p = tmp_path / "plain.py"
    p.write_text(SCRIPT)
    ran = []
    real = Session._run_step
    monkeypatch.setattr(Session, "_run_step", lambda self, ns, step, reg, *rest: (ran.append(step.id), real(self, ns, step, reg, *rest))[1])
    s = Session(cwd=tmp_path, autosave=False)
    st = s.load_script(str(p), split=True)
    assert len(st["steps"]) >= 4 and len(ran) == len(st["steps"])  # each part ran once
    assert "\n".join(x["code"] for x in st["steps"]) == SCRIPT.strip()
    assert s._ns["n"] == 3
    t = Session(cwd=tmp_path, autosave=False)
    assert len(t.load_script(str(p))["steps"]) == 1
    q = tmp_path / "cells.py"
    q.write_text("# %% one\nx = 1\n\ny = 2\n")
    assert len(Session(cwd=tmp_path, autosave=False).load_script(str(q), split=True)["steps"]) == 1  # it has cells already
    assert len(Session(cwd=tmp_path, autosave=False).open(str(p), split=True)["steps"]) >= 4


def test_figures_stay_with_the_part_that_drew_them(tmp_path):
    p = tmp_path / "fig.py"
    p.write_text("import pandas as pd\nimport matplotlib.pyplot as plt\n\n# ---- 1. data\ndf = pd.DataFrame({'a': [1, 2, 3]})\n\n"
                 "# ---- 2. plot\nplt.plot(df['a'])\n\n# ---- 3. other\nx = 1\n")
    s = Session(cwd=tmp_path, autosave=False)
    st = s.load_script(str(p))
    assert len(st["charts"]) == 1
    st = s.step_split(st["steps"][0]["id"])
    plot = next(x["id"] for x in st["steps"] if "plt.plot" in x["code"])
    assert len(st["charts"]) == 1 and f"step {plot} " in st["charts"][0]["code"]
    assert s.render_chart(st["charts"][0]["id"])["image"]
    st = s.undo()
    assert len(st["charts"]) == 1 and s.render_chart(st["charts"][0]["id"])["image"]
    st = s.redo()
    st = s.step_join(st["steps"][1]["id"])
    assert len(st["charts"]) == 1 and s.render_chart(st["charts"][0]["id"])["image"]


def test_recovering_a_document_with_steps_after_the_marker_recalculates_formulas(tmp_path):
    s = Session(cwd=tmp_path)
    s.add_code("d = pd.DataFrame({'a': [1, 2, 3]})")
    s.add_op("set_cells", "d", {"row": 0, "col": 0, "values": [["7"]]})
    s.goto(1)
    s.add_op("add_column", "d", {"name": "g", "formula": "=a*2"})  # inserted before the edit, which has no line for it
    assert "g" in s["d"] and s.state()["cursor"] == 2
    fresh = Session(cwd=tmp_path)
    st = fresh.recover()
    assert fresh["d"]["a"].tolist() == [7, 2, 3] and fresh["d"]["g"].tolist() == [14, 4, 6]
    assert st["steps"][-1]["label"] == "Recalculate formulas"
    clean = Session(cwd=tmp_path)
    s.goto(3)
    s.add_code("z = 1")
    assert "Recalculate" not in [x["label"] for x in clean.recover()["steps"]]  # no later steps: nothing to do


def test_evicted_snapshots_really_free_their_memory(monkeypatch):
    import gc
    import weakref
    from bamboosheet import memory

    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': np.arange(300_000.0)})")  # 2.4 MB
    s.add_code("d = d.sort_values('a', ascending=False)")  # a second copy of the data
    refs = [weakref.ref(ns["d"]) for ns in s._snaps.values() if "d" in ns]
    monkeypatch.setattr(memory, "available", lambda: 1_000_000)  # a quarter of (free + held) is less than one frame
    for i in range(3):
        s.add_code(f"d['c{i}'] = d['a'] + {i}\nd['a'] = d['a'] + 1")  # its own version of a: dropping it frees something
    gc.collect()
    assert len(s._snaps) <= 3 and s._held <= 14_000_000 and len(s._pieces) == len(s._snaps)
    assert sum(r() is not None for r in refs) < len(refs)  # the oldest were let go, and nothing else holds them
    s.undo(); s.undo(); s.redo()  # what was dropped is worked out again
    assert list(s["d"].columns)[-1] == "c1"


# ------------------------------------------------------------------ import window (the preview itself lives in loaders)

def _notes_file(tmp_path):
    f = tmp_path / "notes.csv"
    f.write_text("report of march\nmade by me\na;b\n1;x\n2;y\n")
    return f


def test_import_preview_goes_to_the_loader(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    r = s.import_preview(str(_notes_file(tmp_path)))
    assert r["kind"] == "text" and r["options"]["skip"] == 2 and r["unusual"] and r["columns"][0]["name"] == "a"
    assert s.import_preview(str(_notes_file(tmp_path)), {"skip": 0})["options"]["skip"] == 0
    with pytest.raises(OpError):
        s.import_preview(str(_notes_file(tmp_path)), [1])


def test_open_ask_stops_at_an_unusual_file_before_the_memory_check(tmp_path, monkeypatch):
    f = _notes_file(tmp_path)
    s = Session(cwd=tmp_path, autosave=False)
    monkeypatch.setattr(Session, "_fits", lambda *a: (_ for _ in ()).throw(AssertionError("asked about memory first")))
    with pytest.raises(sess.Unusual) as e:
        s.open(str(f), ask=True)
    assert "2 lines" in str(e.value) and e.value.extra["import"] is True and e.value.extra["why"] == str(e.value)
    assert e.value.extra["path"] == str(f) and not s.state()["steps"]
    monkeypatch.undo()
    plain = tmp_path / "plain.csv"
    plain.write_text("a,b\n1,2\n")
    assert s.open(str(plain), ask=True)["steps"]  # a plain file opens at once
    t = Session(cwd=tmp_path, autosave=False)
    assert t.open(str(f), options={"skip": 2, "sep": ";"}, ask=True)["sheets"][0]["columns"][0]["name"] == "a"  # settings chosen: no question
    assert Session(cwd=tmp_path, autosave=False).open(str(f))["steps"]  # without ask: as before


def test_open_with_options_is_an_editable_step(tmp_path):
    f = _notes_file(tmp_path)
    s = Session(cwd=tmp_path, autosave=False)
    st = s.open(str(f), options={"skip": 2, "sep": ";", "name": "tab"})
    step = st["steps"][0]
    assert step["op"] == "open" and step["params"] == {"path": str(f), "options": {"skip": 2, "sep": ";", "name": "tab"}}
    assert s["tab"]["a"].tolist() == [1, 2]
    s.add_code("tab['c'] = tab['a'] * 2")
    st = s.update_step(step["id"], {"path": str(f), "options": {"skip": 2, "sep": ";"}})  # the sheet keeps its name: the next step still fits
    assert list(s["tab"].columns) == ["a", "b", "c"] and st["steps"][0]["params"]["options"] == {"skip": 2, "sep": ";"}
    before = [x["code"] for x in s.state()["steps"]]
    with pytest.raises(OpError):  # nothing changes when it does not work
        s.update_step(step["id"], {"path": str(tmp_path / "gone.csv"), "options": {}})
    with pytest.raises(OpError):
        s.update_step(step["id"], {"path": str(f), "options": [1]})
    assert [x["code"] for x in s.state()["steps"]] == before and "c" in s["tab"]
    st = s.update_step(step["id"], {"path": str(f), "options": {"skip": 2, "sep": ";", "columns": ["a"]}})
    assert list(s["tab"].columns) == ["a", "c"]
    assert s.undo()["steps"][0]["params"]["options"] == {"skip": 2, "sep": ";"}


NOTES = b"Report of march\nmade by me\na;b\n1;2\n3;4\n"


def test_dropped_file_with_ask_is_kept_and_its_path_returned(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    with pytest.raises(sess.Unusual) as e:
        s.upload("notes.csv", NOTES, ask=True)
    kept = Path(e.value.extra["path"])
    assert kept.read_bytes() == NOTES and kept.parent.name == "bamboosheet_files"
    st = s.open(str(kept), options={"skip": 2, "sep": ";"})
    assert st["sheets"][0]["rows"] == 2


def test_editing_a_load_step_asks_about_memory_and_keeps_workbook_names(tmp_path, monkeypatch):
    f = tmp_path / "book.xlsx"
    with pd.ExcelWriter(f) as w:
        pd.DataFrame({"a": [1, 2, 3]}).to_excel(w, sheet_name="One", index=False)
        pd.DataFrame({"b": [4]}).to_excel(w, sheet_name="Two", index=False)
        pd.DataFrame({"c": [5, 6]}).to_excel(w, sheet_name="Three", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    st = s.open(str(f), options={"sheets": ["One", "Two"], "nrows": 1})
    assert [x["name"] for x in st["sheets"]] == ["book_One", "book_Two"]
    sid = st["steps"][0]["id"]
    s.add_code("book_One['z'] = 1\nbook_Two['y'] = 2")
    asked = []
    monkeypatch.setattr(Session, "_fits", lambda self, p, columns, nrows: (asked.append((columns, nrows)), (_ for _ in ()).throw(sess.Large("too big", large=True)))[1])
    with pytest.raises(sess.Large):
        s.update_step(sid, {"path": str(f), "options": {"sheets": ["One", "Two"]}})
    assert asked == [(None, None)] and [x["name"] for x in s.state()["sheets"]] == ["book_One", "book_Two"]
    monkeypatch.undo()
    st = s.update_step(sid, {"path": str(f), "options": {"sheets": ["One", "Two"]}}, force=True)
    assert [x["name"] for x in st["sheets"]] == ["book_One", "book_Two"] and s["book_One"]["a"].tolist() == [1, 2, 3]
    # other sheets of the file: the same number of them take the old names, by position, so the steps after it still fit
    st = s.update_step(sid, {"path": str(f), "options": {"sheets": ["Two", "Three"]}}, force=True)
    assert [x["name"] for x in st["sheets"]] == ["book_One", "book_Two"] and s["book_One"]["b"].tolist() == [4] and s["book_Two"]["c"].tolist() == [5, 6]


# -- test session 5

def _png(path):
    from PIL import Image
    return np.asarray(Image.open(path).convert("RGB"), int)


def test_rcparams_carry_through_the_steps_of_a_script(tmp_path):
    code = ("import matplotlib.pyplot as plt\n\n# %% a\nplt.rcParams.update({'font.size': 20, 'axes.grid': True})\n\n"
            "# %% b\nfig, ax = plt.subplots()\nax.plot([1, 2, 3])\nfig.savefig('out.png')\n")
    p = tmp_path / "s.py"
    p.write_text(code)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "s.py").write_text(code.replace("# %% a\n", "").replace("# %% b\n", ""))
    import subprocess
    subprocess.run([sys.executable, "s.py"], cwd=plain, env={**os.environ, "MPLBACKEND": "Agg"}, check=True)
    s = Session(cwd=tmp_path, autosave=False)
    s.load_script(str(p))
    assert (_png(tmp_path / "out.png") == _png(plain / "out.png")).all()
    assert s._ns["__rc__"]["font.size"] == 20
    s.goto(1)  # a snapshot of the first step keeps them too
    assert Session(cwd=tmp_path, autosave=False)._ns.get("__rc__") is None  # another document starts from the defaults
    import matplotlib as mpl
    assert mpl.rcParams["font.size"] != 20


def test_a_cell_marker_inside_a_string_is_not_a_cell(tmp_path):
    p = tmp_path / "s.py"
    p.write_text('text = """\n# %% not a cell\n"""\nn = len(text)\n')
    st = Session(cwd=tmp_path, autosave=False).load_script(str(p))
    assert len(st["steps"]) == 1
    p.write_text("# %% a\nx = 1\n# %% b\ny = 2\n")
    assert len(Session(cwd=tmp_path, autosave=False).load_script(str(p))["steps"]) == 2
    p.write_text("# %% a\nx = (\n")  # cannot be tokenized: the markers are read the old way
    with pytest.raises(Exception):
        Session(cwd=tmp_path, autosave=False).load_script(str(p))


def test_export_puts_future_imports_first(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("from __future__ import annotations\nx = 1")
    s.add_code("import math\ny = math.pi")
    s.add_code("from __future__ import annotations\nz = 2")
    text = s.script()
    compile(text, "s.py", "exec")
    assert [l for l in text.split("\n") if l.startswith("from __future__")] == ["from __future__ import annotations"]
    assert text.index("from __future__") < text.index("import math")
    out = tmp_path / "o.py"
    s.save_script(str(out))
    t = Session(cwd=tmp_path, autosave=False)
    t.load_script(str(out))
    assert t._ns["z"] == 2


def test_sys_exit_zero_ends_a_loaded_script_normally(tmp_path):
    p = tmp_path / "s.py"
    p.write_text("import sys\n\n# %% a\nx = 1\n\n# %% b\nsys.exit(0)\n\n# %% c\ny = 2\n")
    s = Session(cwd=tmp_path, autosave=False)
    st = s.load_script(str(p))
    assert "exit()" in st["notice"] and "y" not in s._ns and s._ns["x"] == 1
    assert [x["status"] for x in st["steps"]][-1] == "off"
    p.write_text("import sys\n\ndef main():\n    return 0\n\nx = 1\nsys.exit(main())\n")
    assert Session(cwd=tmp_path, autosave=False).load_script(str(p), split=True)["notice"].startswith("The script ended")
    p.write_text("import sys\nsys.exit(3)\n")
    with pytest.raises(OpError, match="3"):
        Session(cwd=tmp_path, autosave=False).load_script(str(p))


def test_interpreter_and_coding_lines_are_no_labels():
    from bamboosheet.session import _label
    assert _label("#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\nx = 1") == "Code: x = 1"
    assert _label("#!/usr/bin/env python3\n# Load the data\nx = 1") == "Load the data"


def _col(st, i):
    return st["sheets"][0]["columns"][i]


def test_editing_the_code_of_a_formula_step_keeps_it_live(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"smth": [1.0, 2.0, 3.0]})})
    sid = s.add_op("add_column", "df", {"name": "y", "formula": "=smth*2"})["steps"][-1]["id"]
    st = s.edit_step(sid, s._doc.steps[-1].code.replace("* 2", "* 3"))
    assert _col(st, 1)["formula"].replace(" ", "") == "=smth*3" and "* 2" not in s._doc.steps[-1].code
    assert s._ns["df"]["y"].tolist() == [3, 6, 9]
    st = s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["10"]]})
    assert s._ns["df"]["y"].tolist() == [30, 6, 9] and _col(st, 1)["formula"].replace(" ", "") == "=smth*3"  # recalculated
    s.undo()
    st = s.undo()  # the edit of the code
    assert _col(st, 1)["formula"] == "=smth*2" and s._ns["df"]["y"].tolist() == [2, 4, 6]


def test_editing_code_without_a_formula_drops_the_line_and_says_so(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"smth": [1.0, 2.0, 3.0]})})
    sid = s.add_op("add_column", "df", {"name": "y", "formula": "=smth*2"})["steps"][-1]["id"]
    st = s.edit_step(sid, s._doc.steps[-1].code.replace('df["smth"] * 2', 'df["smth"].apply(lambda v: v ** 2 + 1)'))
    assert "y is no longer a live formula" in st["notice"] and "# fx" not in s._doc.steps[-1].code
    col = _col(st, 1)
    assert col["formula"] is None and col["code_from"]["id"] == sid and "lambda" in col["code_from"]["code"]


def test_editing_the_code_of_a_recurrence_never_leaves_a_stale_line(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"x": [1.0, 2.0, 3.0]})})
    sid = s.add_op("add_column", "df", {"name": "acc", "formula": "=IF(ROW()=1,x,acc[i-1]+x)"})["steps"][-1]["id"]
    st = s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["5"]]})
    assert s._ns["df"]["acc"].tolist() == [5, 7, 10] and _col(st, 1)["formula"]  # live: recalculated
    st = s.edit_step(sid, s._doc.steps[1].code.replace("_out[_i - 1] + _x[_i]", "_out[_i - 1] + _x[_i] * 2"))
    assert "# fx" not in s._doc.steps[1].code
    assert _col(st, 1)["formula"] is None and "no longer a live formula" in st["notice"]


def test_editing_the_formula_line_rebuilds_the_code(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"smth": [1, 2, 3]})})
    sid = s.add_op("add_column", "df", {"name": "y", "formula": "=smth*2"})["steps"][-1]["id"]
    st = s.edit_step(sid, s._doc.steps[-1].code.replace("=smth*2", "=smth*5"))
    assert s._ns["df"]["y"].tolist() == [5, 10, 15]
    assert st["sheets"][0]["columns"][1]["formula"] == "=smth*5"


def test_code_from_for_a_column_typed_as_code(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1, 2]})})
    st = s.add_code('df["b"] = df["a"] + 1')
    col = st["sheets"][0]["columns"][1]
    assert col["formula"] is None and col["code_from"]["code"] == 'df["b"] = df["a"] + 1'
    assert "code_from" not in st["sheets"][0]["columns"][0]


def test_a_move_that_blanks_a_column_says_so(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1, 2, 3]})})
    s.add_op("add_column", "df", {"name": "total"})
    s.add_op("set_column", "df", {"col": 1, "formula": "=a*2"})
    st = s.step_move(s.state()["steps"][2]["id"], 1)
    assert st["notice"] == "total is empty now. Undo brings it back."
    assert s._ns["df"]["total"].isna().all()


def test_a_chart_of_something_made_after_the_marker(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]})})
    s.add_code("late = df.copy()")
    cid = s.add_chart({"kind": "bar", "sheet": "late", "x": 0, "y": [1]})["charts"][-1]["id"]
    assert "image" in s.render_chart(cid)
    s.goto(1)
    got = s.render_chart(cid)
    assert got.get("stale") is True and got["image"]  # the last picture
    s._chart_last.clear()
    assert s.render_chart(cid) == {"error": "This chart belongs to the end of the timeline."}


def test_a_move_that_breaks_a_step_after_the_marker(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1]})})
    s.add_code("x = 1")
    s.add_code("y = x + 1")
    s.add_code("z = y + 1")
    s.goto(2)  # y and z wait after the marker
    st = s.step_move(s.state()["steps"][1]["id"], 3)  # x goes to the end: y now reads it before it exists
    assert 'Step "Code: y = x + 1"' in (st["notice"] or "") or "before the step that makes it" in (st["notice"] or "")


def test_saving_into_another_folder_warns_about_relative_names(tmp_path):
    (tmp_path / "data.csv").write_text("a\n1\n")
    (tmp_path / "out").mkdir()
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("import pandas as pd\ndf = pd.read_csv('data.csv')")
    assert "notice" not in s.save_script(str(tmp_path / "same.py"))
    got = s.save_script(str(tmp_path / "out" / "moved.py"))
    assert "data.csv" in got["notice"] and "full paths" in got["notice"]


def test_a_recurrence_column_stays_live(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0]})})
    st = s.add_op("add_column", "df", {"name": "acc", "formula": "=IF(ROW()=1,x,acc[i-1]+x)"})
    assert st["sheets"][0]["columns"][1]["formula"] == "=IF(ROW()=1,x,acc[i-1]+x)"
    assert s._ns["df"]["acc"].tolist() == [1, 3, 6, 10]
    s.add_op("set_cells", "df", {"col": 0, "row": 1, "value": "5"}) if False else None
    s.add_code('df.loc[1, "acc"] = 99')  # typed over: no longer live
    assert s.state()["sheets"][0]["columns"][1]["formula"] is None


def test_values_in_the_state(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"x": [1.0, 2.0]})})
    st = s.add_code("limit = 100\navg = df['x'].mean()\nlabel = 'a'\n_hidden = 1")
    got = {v["name"]: v for v in st["values"]}
    assert list(got) == ["limit", "avg", "label"]  # in the order they were made, no names with _
    assert got["avg"]["text"] == "1.5" and got["avg"]["kind"] == "number" and got["label"]["kind"] == "text"
    assert got["avg"]["code_from"]["code"] == "avg = df['x'].mean()" and "formula" not in got["avg"]
    s.goto(0)
    assert s.state()["values"] == []  # the values at the marker


def test_value_marker_lines_are_remembered():
    from bamboosheet import live
    reg = live.registry([types.SimpleNamespace(info=None, code='# fx sales avg_price =AVERAGE(price)\navg_price = 1\n# fx sales "total" =a*2')])
    assert reg == {("sales", "$avg_price"): "=AVERAGE(price)", ("sales", "total"): "=a*2"}


# -- values: single named numbers that stay live

def _values_session(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1.0, 2.0, 3.0, 6.0]})})
    return s


def test_value_column_value_chain_follows_an_edit(tmp_path):
    s = _values_session(tmp_path)
    s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(a)"})
    s.add_op("add_column", "df", {"name": "d", "formula": "=a-$avg"})
    st = s.add_op("set_value", "df", {"name": "hi", "formula": "=MAX(d)"})
    assert [v["name"] for v in st["values"]] == ["avg", "hi"] and st["values"][0]["formula"] == "=AVERAGE(a)"
    s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["11"]]})
    assert s._ns["avg"] == 5.5 and s._ns["df"]["d"].tolist() == [5.5, -3.5, -2.5, 0.5] and s._ns["hi"] == 5.5
    s.undo()
    assert s._ns["avg"] == 3.0 and s._ns["hi"] == 3.0  # undo brings the old numbers back


def test_values_are_refused_in_a_circle_and_while_used(tmp_path):
    s = _values_session(tmp_path)
    s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(a)"})
    s.add_op("add_column", "df", {"name": "d", "formula": "=a-$avg"})
    with pytest.raises(OpError, match="circle"):
        s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(d)"})
    with pytest.raises(OpError, match="used by d"):
        s.add_op("delete_value", "df", {"name": "avg"})


def test_renaming_a_value_keeps_its_place_and_its_formulas(tmp_path):
    s = _values_session(tmp_path)
    s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(a)"})
    s.add_op("add_column", "df", {"name": "d", "formula": "=a-$avg"})
    s.add_op("set_value", "df", {"name": "mx", "formula": "=MAX(d)"})
    st = s.add_op("rename_value", "df", {"name": "avg", "to": "mean_a"})
    assert [v["name"] for v in st["values"]] == ["mean_a", "mx"]
    assert st["sheets"][0]["columns"][1]["formula"] == "=a-$mean_a" and st["values"][0]["formula"] == "=AVERAGE(a)"
    s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["11"]]})
    assert s._ns["mean_a"] == 5.5 and s._ns["mx"] == 5.5


def test_values_survive_a_script_round_trip(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_code("df = pd.DataFrame({'a': [1.0, 2.0, 3.0, 6.0]})")
    s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(a)"})
    s.add_op("add_column", "df", {"name": "d", "formula": "=a-$avg"})
    s.save_script(str(tmp_path / "v.py"))
    assert "# fx df avg =AVERAGE(a)" in (tmp_path / "v.py").read_text()
    t = Session(cwd=tmp_path, autosave=False)
    st = t.load_script(str(tmp_path / "v.py"))
    assert st["values"][0]["name"] == "avg" and st["values"][0]["formula"] == "=AVERAGE(a)"
    t.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["11"]]})
    assert t._ns["avg"] == 5.5 and t._ns["df"]["d"].tolist() == [5.5, -3.5, -2.5, 0.5]


def test_editing_the_code_of_a_value_keeps_it_live(tmp_path):
    s = _values_session(tmp_path)
    sid = s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(a)"})["steps"][-1]["id"]
    st = s.edit_step(sid, s._doc.steps[-1].code.replace(".mean()", ".max()"))
    assert st["values"][0]["formula"].replace(" ", "") == "=MAX(a)" and s._ns["avg"] == 6.0
    st = s.edit_step(sid, s._doc.steps[-1].code.replace('df["a"].max()', 'df["a"].apply(lambda v: v * 2).sum()'))
    assert "avg is no longer a live value" in st["notice"] and "formula" not in st["values"][0]
    assert st["values"][0]["code_from"]["id"] == sid


@pytest.mark.parametrize("seed", [0] + [pytest.param(i, marks=pytest.mark.full) for i in range(1, 8)])
def test_random_value_and_column_chains_match_a_plain_run(tmp_path, seed):
    rng = np.random.default_rng(seed)
    s = _values_session(tmp_path)
    s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [[str(float(rng.integers(1, 9)))]]})
    plan = []  # ("v", name, kind) or ("c", name, k)
    for k in range(int(rng.integers(3, 7))):
        if k % 2 == 0:
            kind = ["AVERAGE", "MAX", "MIN", "SUM"][int(rng.integers(0, 4))]
            src = "a" if not plan else plan[-1][1] if plan[-1][0] == "c" else "a"
            s.add_op("set_value", "df", {"name": f"v{k}", "formula": f"={kind}({src})"})
            plan.append(("v", f"v{k}", kind, src))
        else:
            prev = [p[1] for p in plan if p[0] == "v"][-1]
            op = ["-", "+", "*"][int(rng.integers(0, 3))]
            s.add_op("add_column", "df", {"name": f"c{k}", "formula": f"=a{op}${prev}"})
            plan.append(("c", f"c{k}", op, prev))
    for _ in range(5):
        row, val = int(rng.integers(0, 4)), float(rng.integers(1, 20))
        s.add_op("set_cells", "df", {"row": row, "col": 0, "values": [[str(val)]]})
        a = s._ns["df"]["a"].copy()
        have, cols = {}, {"a": a}
        for p in plan:
            if p[0] == "v":
                col = cols[p[3]]
                have[p[1]] = {"AVERAGE": col.mean, "MAX": col.max, "MIN": col.min, "SUM": col.sum}[p[2]]()
            else:
                v = have[p[3]]
                cols[p[1]] = a - v if p[2] == "-" else a + v if p[2] == "+" else a * v
        for name, v in have.items():
            assert s._ns[name] == pytest.approx(v), (seed, name)
        for name, col in cols.items():
            assert s._ns["df"][name].tolist() == pytest.approx(col.tolist())


def test_charts_can_be_drawn_dark_and_export_stays_white(tmp_path):
    import base64
    import io
    from PIL import Image
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1, 2, 3], "b": [3, 1, 2]})})
    cid = s.add_chart({"kind": "bar", "sheet": "df", "x": 0, "y": [1]})["charts"][-1]["id"]

    def corner(image):
        raw = base64.b64decode(image.split(",", 1)[-1])
        return Image.open(io.BytesIO(raw)).convert("RGB").getpixel((2, 2))

    light, dark = s.render_chart(cid)["image"], s.render_chart(cid, "dark")["image"]
    assert corner(light) == (255, 255, 255) and sum(corner(dark)) < 120
    assert s.render_chart(cid, "dark")["image"] == dark and s.render_chart(cid)["image"] == light  # the caches keep them apart
    assert corner(s.preview_chart({"kind": "bar", "sheet": "df", "x": 0, "y": [1]}, "dark")["image"]) == corner(dark)
    plain = s.export_chart(cid)["data"]
    assert s.export_chart(cid, "png", "light")["data"] == plain
    assert corner("x," + plain) == (255, 255, 255) and s.export_chart(cid, "png", "dark")["data"] != plain
    with pytest.raises(OpError):
        s.render_chart(cid, "blue")
    assert s.state()["charts"][-1]["id"] == cid  # nothing in the document changed
    assert "rcParams" not in s._doc.charts[-1].code


# -- formulas that read other rows keep their values when the rows change (as in pandas)

def _rows_session(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"p": [3.0, 1.0, 2.0, 5.0]})})
    s.add_op("add_column", "df", {"name": "ch", "formula": "=p-p[i-1]"})
    s.add_op("add_column", "df", {"name": "share", "formula": "=p/SUM(p)"})
    s.add_op("add_column", "df", {"name": "dbl", "formula": "=p*2"})
    s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(p)"})
    s.add_op("add_column", "df", {"name": "dev", "formula": "=p-$avg"})
    return s


def test_a_sort_carries_formulas_that_read_other_rows(tmp_path):
    s = _rows_session(tmp_path)
    before = s._ns["df"]["ch"].copy()
    st = s.add_op("sort", "df", {"by": [0]})
    assert "ch was calculated before this sort and keeps its values" in st["notice"] and "Enter the formula again" in st["notice"]
    assert "df[\"ch\"] =" not in s._doc.steps[-1].code  # nothing calculated again
    assert s._ns["df"]["ch"].equals(before.reindex(s._ns["df"].index))  # the values moved with their rows
    cols = {c["name"]: c for c in st["sheets"][0]["columns"]}
    assert cols["ch"]["formula"] is None and cols["ch"]["was_formula"] == "=p-p[i-1]" and cols["ch"]["code_from"]["id"] == 2
    assert cols["dbl"]["formula"] == "=p*2" and cols["dev"]["formula"] == "=p-$avg" and cols["share"]["formula"] == "=p/SUM(p)"
    assert st["values"][0]["formula"] == "=AVERAGE(p)"  # does not depend on the order


def test_a_filter_keeps_whole_column_formulas_and_values_and_says_so(tmp_path):
    s = _rows_session(tmp_path)
    st = s.add_op("filter", "df", {"conditions": [{"col": 0, "op": "gt", "value": "1.5"}]})
    assert "share, avg were calculated before this filter and keep their values" in st["notice"]
    assert s._ns["avg"] == 2.75
    value = st["values"][0]
    assert "formula" not in value and value["was_formula"] == "=AVERAGE(p)" and value["code_from"]["code"].startswith("avg =")
    cols = {c["name"]: c for c in st["sheets"][0]["columns"]}
    assert cols["share"]["was_formula"] == "=p/SUM(p)" and cols["dev"]["formula"] == "=p-$avg"  # a row by row column uses the kept number
    s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["10"]]})
    assert s._ns["avg"] == 2.75 and s._ns["df"]["dev"].tolist() == pytest.approx([7.25, -0.75, 2.25])


def test_an_edit_before_the_rows_change_still_recalculates(tmp_path):
    s = _rows_session(tmp_path)
    s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["10"]]})
    assert s._ns["df"]["ch"].tolist()[1:] == [-9.0, 1.0, 3.0] and s._ns["avg"] == 4.5


def test_a_value_deleted_and_made_again_under_the_same_name(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1.0, 2.0, 3.0]})})
    s.add_op("set_value", "df", {"name": "kk", "formula": "=MAX(a)"})
    s.add_op("delete_value", "df", {"name": "kk"})
    assert s.state()["values"] == []
    s.add_op("set_value", "df", {"name": "kk", "formula": "=MIN(a)"})
    s.add_op("add_column", "df", {"name": "d", "formula": "=a-$kk"})
    assert s._ns["df"]["d"].tolist() == [0, 1, 2]
    s.add_op("set_cells", "df", {"row": 0, "col": 0, "values": [["0"]]})
    assert s._ns["kk"] == 0 and s._ns["df"]["d"].tolist() == [0, 2, 3]
    s.undo()
    assert s._ns["kk"] == 1 and s._ns["df"]["d"].tolist() == [0, 1, 2]
    s.undo()
    assert "d" not in s._ns["df"].columns and s._ns["kk"] == 1
    s.undo()
    assert s.state()["values"] == [] and "kk" not in s._ns
    s.undo()
    assert s._ns["kk"] == 3 and s.state()["values"][0]["formula"] == "=MAX(a)"


def test_code_with_a_value_circle_runs_but_is_not_live(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1.0, 2.0, 3.0]})})
    s.add_op("set_value", "df", {"name": "avg", "formula": "=AVERAGE(a)"})
    s.add_op("add_column", "df", {"name": "d", "formula": "=a-$avg"})
    st = s.add_code('# fx df avg =AVERAGE(d)\navg = df["d"].mean()')
    assert "circle" in st["notice"] and s._ns["avg"] == 0.0
    assert "formula" not in st["values"][0] and st["values"][0]["was_formula"] == "=AVERAGE(d)"


# -- export at a chosen size

def _size_of(data):
    import base64
    import io
    from PIL import Image
    return Image.open(io.BytesIO(base64.b64decode(data.split(",", 1)[-1])))


def _hand_chart(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"df": pd.DataFrame({"a": [1, 2, 3], "b": [3, 1, 2]})})
    s.add_chart({"kind": "bar", "sheet": "df", "x": 0, "y": [1]})
    s.add_code("fig, ax = plt.subplots(figsize=(8, 4.5))\nax.plot(df['a'], df['b'])\nax.set_title('Sum of price')\nfig.tight_layout()")
    return s, s.state()["charts"][-1]["id"], s.state()["charts"][0]["id"]


@pytest.mark.parametrize("w,h", [(1081, 607), (50, 50), pytest.param(800, 600, marks=pytest.mark.full), pytest.param(3001, 77, marks=pytest.mark.full), pytest.param(1920, 1080, marks=pytest.mark.full)])
def test_a_picture_in_pixels_has_exactly_those_pixels(tmp_path, w, h):
    s, hand, dialog = _hand_chart(tmp_path)
    for cid in (hand, dialog):  # also a flat one: the dpi is raised so that no side is under an inch
        for text in ("normal", "large"):
            got = s.export_chart(cid, "png", "light", {"width": w, "height": h, "unit": "px", "text": text})
            assert _size_of(got["data"]).size == (w, h) and got["pixels"] == [w, h] and min(got["inches"]) >= 1


def test_a_picture_in_cm_or_inches_has_the_real_size_and_text_does_not_scale(tmp_path):
    s, hand, _ = _hand_chart(tmp_path)
    got = s.export_chart(hand, "png", "light", {"width": 10, "height": 5, "unit": "cm", "dpi": 300})
    assert abs(_size_of(got["data"]).size[0] - 10 / 2.54 * 300) <= 1 and got["dpi"] == 300
    a = s.export_chart(hand, "png", "light", {"width": 4, "height": 3, "unit": "in", "text": "large"})
    b = s.export_chart(hand, "png", "light", {"width": 4, "height": 3, "unit": "in"})
    assert a["data"] == b["data"] and _size_of(a["data"]).size == (1200, 900)  # `text` scales nothing in cm and in
    small, large = (s.export_chart(hand, "png", "light", {"width": 800, "height": 450, "unit": "px", "text": t})["dpi"] for t in ("small", "large"))
    assert large / small == pytest.approx(1.35 ** 2, rel=0.01)


def test_the_preview_code_gives_the_pixels_of_the_export(tmp_path):
    import numpy as np
    s, hand, _ = _hand_chart(tmp_path)
    size = {"width": 1081, "height": 607, "unit": "px"}
    prev = s.export_chart(hand, "png", "transparent", size, preview=True)
    assert prev["pixels"] == [1081, 607] and max(_size_of(prev["image"]).size) <= 1200 and "set_size_inches" in prev["code"]
    assert prev["code"].endswith("transparent=True)")
    export = s.export_chart(hand, "png", "transparent", size)
    ns = {"plt": plt_for_tests()}
    exec(s.state()["charts"][-1]["code"].replace("plt.show()", ""), {"plt": ns["plt"], "df": s._ns["df"]}, ns)
    exec(prev["code"].replace(f'"{prev["filename"][:-4]}.png"', f'r"{tmp_path / "out.png"}"'), ns)
    from PIL import Image
    mine = np.asarray(Image.open(tmp_path / "out.png"))
    plt_for_tests().close("all")  # the code above drew in the global pyplot
    assert (mine == np.asarray(_size_of(export["data"]))).all()


def plt_for_tests():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.close("all")
    return plt


def test_export_sizes_are_refused_in_plain_words(tmp_path):
    s, hand, _ = _hand_chart(tmp_path)
    for size, words in [({"width": 40, "height": 400, "unit": "px"}, "at least 50"), ({"width": 20001, "height": 100, "unit": "px"}, "20,000"),
                        ({"width": 15000, "height": 15000, "unit": "px"}, "150 million"), ({"width": 0.5, "height": 5, "unit": "cm"}, "at least 1 cm"),
                        ({"width": 5, "height": 5, "unit": "cm", "dpi": 20}, "72 and 1200"), ({"width": 5, "height": 5, "unit": "mm"}, "px, cm or in"),
                        ({"width": "x", "height": 5, "unit": "px"}, "numbers")]:
        with pytest.raises(OpError, match=words):
            s.export_chart(hand, "png", "light", size)


def test_a_dialog_chart_is_built_again_at_the_size_and_the_stored_chart_is_untouched(tmp_path):
    s, _, dialog = _hand_chart(tmp_path)
    stored = s._doc.charts[0]
    params = copy.deepcopy(stored.params)
    got = s.export_chart(None, "png", "light", {"width": 900, "height": 300, "unit": "px"}, params=params)
    assert _size_of(got["data"]).size == (900, 300)
    s.export_chart(dialog, "svg", "dark", {"width": 6, "height": 4, "unit": "in"})
    assert s._doc.charts[0] is stored and "width" not in stored.params
    plain = s.export_chart(dialog)
    assert plain["filename"].endswith(".png") and "pixels" not in plain  # without a size: as before


def test_a_figure_a_script_drew_can_be_exported_at_any_size(tmp_path):
    import numpy as np
    p = tmp_path / "fig.py"
    p.write_text("import matplotlib.pyplot as plt\n\n# %% data\nxs = [1, 2, 3]\n\n# %% plot\nfig, ax = plt.subplots()\nax.plot(xs, [3, 1, 2])\n"
                 "ax.set_title('Own figure')\nfig.tight_layout()\nfig.savefig('own.png')\n")
    s = Session(cwd=tmp_path, autosave=False)
    st = s.load_script(str(p))
    cid = st["charts"][0]["id"]
    own = (tmp_path / "own.png").read_bytes()
    got = s.export_chart(cid, "png", "light", {"width": 1081, "height": 607, "unit": "px"})
    assert _size_of(got["data"]).size == (1081, 607) and got["filename"] == "Own_figure.png"
    got = s.export_chart(cid, "png", "transparent", {"width": 8, "height": 3, "unit": "cm", "dpi": 200}, preview=True)
    assert "fig.tight_layout()" in got["code"] and got["pixels"] == [630, 236] and _size_of(got["image"]).mode == "RGBA"
    with pytest.raises(OpError, match="dark"):
        s.export_chart(cid, "png", "dark", {"width": 800, "height": 600, "unit": "px"})
    assert (tmp_path / "own.png").read_bytes() == own  # what the script saved is untouched
    assert s.render_chart(cid)["image"]  # and the picture it shows
    s._fig_blobs.clear()
    s._fig_lost[s._doc.charts[0].code] = "big"
    with pytest.raises(OpError, match="too big to keep a copy.*as it was drawn"):  # running the step again would not help here
        s.export_chart(cid, "png", "light", {"width": 800, "height": 600, "unit": "px"})
    as_drawn = s.export_chart(cid)
    assert as_drawn["filename"].endswith(".png") and _size_of(as_drawn["data"]).size[0] > 100
    s._fig_lost[s._doc.charts[0].code] = "cap"
    with pytest.raises(OpError, match="Load the script again"):
        s.export_chart(cid, "png", "light", {"width": 800, "height": 600, "unit": "px"})
    np.testing.assert_equal(len(s.state()["charts"]), 1)


def test_the_dark_preview_says_its_code_gives_the_white_version(tmp_path):
    s, hand, _ = _hand_chart(tmp_path)
    got = s.export_chart(hand, "png", "dark", {"width": 800, "height": 450, "unit": "px"}, preview=True)
    assert got["note"] == "The code gives the white version."


_LAYOUTS = {
    "constrained": "fig, ax = plt.subplots(layout='constrained')\nax.plot(xs, [3, 1, 2])\nax.set_title('A short title')\n"
                   "ax.set_xlabel('The horizontal axis label')\nax.set_ylabel('The vertical axis label')\n",
    "colorbar": "fig, axs = plt.subplots(1, 2, layout='constrained')\nim = axs[0].imshow([[1, 2], [3, 4]])\naxs[0].set_xticks([0, 1])\naxs[0].set_yticks([0, 1])\naxs[1].plot(xs, [3, 1, 2])\n"
                "axs[0].set_title('left panel')\naxs[1].set_title('right panel')\nfig.colorbar(im, ax=axs, label='the colour scale')\n",
    "tight": "fig, axs = plt.subplots(1, 2)\nim = axs[0].imshow([[1, 2], [3, 4]])\naxs[0].set_xticks([0, 1])\naxs[0].set_yticks([0, 1])\naxs[1].plot(xs, [3, 1, 2])\naxs[0].set_xlabel('left label')\n"
            "axs[1].set_xlabel('right label')\nfig.tight_layout()\n",
}


@pytest.mark.parametrize("kind", _LAYOUTS)
@pytest.mark.parametrize("size", [{"width": 8.5, "height": 6, "unit": "cm"}, pytest.param({"width": 21, "height": 9, "unit": "cm"}, marks=pytest.mark.full), pytest.param({"width": 1500, "height": 643, "unit": "px"}, marks=pytest.mark.full)])
def test_script_figures_with_their_own_layout_have_no_text_cut_off(tmp_path, kind, size):
    import numpy as np
    p = tmp_path / "lay.py"
    p.write_text("import matplotlib.pyplot as plt\n\n# %% data\nxs = [1, 2, 3]\n\n# %% plot\n" + _LAYOUTS[kind])
    s = Session(cwd=tmp_path, autosave=False)
    cid = s.load_script(str(p))["charts"][0]["id"]
    from PIL import Image
    import base64
    import io
    img = np.asarray(Image.open(io.BytesIO(base64.b64decode(s.export_chart(cid, "png", "light", size)["data"]))).convert("L"))
    ring = np.concatenate([img[0], img[-1], img[:, 0], img[:, -1]])
    assert (ring > 250).all(), "something touches the edge of the picture"  # text or a label that is cut off would
    inner = img[3:-3, 3:-3]
    assert (inner < 200).any()  # and there is a picture


def test_figures_of_an_earlier_script_do_not_stay_and_the_copies_have_a_cap(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("import matplotlib.pyplot as plt\n\n# %% a\nfig, ax = plt.subplots()\nax.plot([1, 2])\n")
    s = Session(cwd=tmp_path, autosave=False)
    s.load_script(str(p))
    assert len(s._fig_images) == 1 and len(s._fig_blobs) == 1
    q = tmp_path / "b.py"
    q.write_text("x = 1\n")
    s.load_script(str(q))
    s.forget_history()
    assert not s._fig_images and not s._fig_blobs
    sess = sess_mod = None
    from bamboosheet import session as m
    m_cap = m._KEEP_ALL_FIGURES
    try:
        m._KEEP_ALL_FIGURES = 1  # the sum of the copies is capped: the oldest go first, the newest stays
        r = tmp_path / "c.py"
        r.write_text("import matplotlib.pyplot as plt\n\n# %% a\nfig, ax = plt.subplots()\nax.plot([1, 2])\n\n# %% b\nfig, ax = plt.subplots()\nax.plot([2, 1])\n")
        t = Session(cwd=tmp_path, autosave=False)
        t.load_script(str(r))
        assert len(t._fig_images) == 2 and len(t._fig_blobs) == 1 and next(iter(t._fig_blobs)).startswith(m._FIGURE)
        assert list(t._fig_lost.values()) == ["cap"]
    finally:
        m._KEEP_ALL_FIGURES = m_cap


def test_a_figure_too_big_or_not_copyable_is_refused_truthfully_and_a_dropped_one_says_run_again(tmp_path):
    from bamboosheet import session as m
    p = tmp_path / "big.py"
    p.write_text("import matplotlib.pyplot as plt\n\n# %% a\nfig, ax = plt.subplots()\nax.plot([1, 2])\nax.fmt_xdata = lambda v: str(v)\n")
    s = Session(cwd=tmp_path, autosave=False)
    cid = s.load_script(str(p))["charts"][0]["id"]
    size = {"width": 800, "height": 600, "unit": "px"}
    keep = m._KEEP_FIGURE
    try:
        m._KEEP_FIGURE = 10  # over the limit: no copy
        q = Session(cwd=tmp_path, autosave=False)
        qid = q.load_script(str(p))["charts"][0]["id"]
    finally:
        m._KEEP_FIGURE = keep
    assert not q._fig_blobs and list(q._fig_lost.values()) == ["big"]
    with pytest.raises(OpError) as e:
        q.export_chart(qid, "png", "light", size)
    assert "as it was drawn" in str(e.value) and "again" not in str(e.value) and "Load" not in str(e.value)
    assert q.export_chart(qid)["data"]  # as drawn, no size
    code = s._doc.charts[0].code
    if not s._fig_blobs:  # a lambda cannot be pickled: the same refusal
        assert s._fig_lost[code] == "big"
        with pytest.raises(OpError, match="as it was drawn"):
            s.export_chart(cid, "png", "light", size)


def test_figure_copies_of_steps_only_in_the_undo_history_stay_until_it_is_cleared(tmp_path):
    p = tmp_path / "h.py"
    p.write_text("import matplotlib.pyplot as plt\n\n# %% a\nfig, ax = plt.subplots()\nax.plot([1, 2])\n")
    s = Session(cwd=tmp_path, autosave=False)
    s.load_script(str(p))
    assert len(s._fig_blobs) == 1
    s.load_script(str(tmp_path / "h.py"))
    assert len(s._fig_blobs) == len(s._fig_images) == 2  # the first load is still in the undo history
    s.forget_history()
    assert len(s._fig_blobs) == len(s._fig_images) == 1  # only the document's own figure stays


def test_exporting_a_chart_does_not_leak_rcparams_to_the_next(tmp_path):
    import matplotlib
    p = tmp_path / "rc.py"
    p.write_text("import matplotlib.pyplot as plt\n\n# %% a\nplt.rcParams['lines.linewidth'] = 9\nplt.rcParams['font.size'] = 20\n"
                 "fig, ax = plt.subplots()\nax.plot([1, 2])\n")
    s = Session(cwd=tmp_path, autosave=False)
    cid = s.load_script(str(p))["charts"][0]["id"]
    before = dict(matplotlib.rcParams)
    s.export_chart(cid, "png", "light", {"width": 800, "height": 600, "unit": "px"})
    s.export_chart(cid, "svg", "transparent")
    assert {k: v for k, v in matplotlib.rcParams.items() if k != "backend"} == {k: v for k, v in before.items() if k != "backend"}
    assert matplotlib.rcParams["lines.linewidth"] != 9


# -- tidy_names, merge_values, keep_columns, column_summary, compare in the document

def _untidy():
    return _book("x = pd.DataFrame({' Unit Price ($)': [1.0, 2.0, 3.0], 'Qty ': [4, 5, 6], 'Region  Name': ['a', 'b', 'a']})")


def test_tidy_names_follows_formulas_filters_and_views_like_a_rename_and_undoes():
    s = _untidy()
    s.add_op("add_column", "x", {"name": "total", "formula": "=[ Unit Price ($)]*[Qty ]"})
    s.add_op("filter", "x", {"conditions": [{"col": 1, "op": "ge", "value": "5"}], "match": "all"})
    s.view_set("x", {"widths": {"Qty ": 80, "Region  Name": 120}, "highlight": [{"col": "Qty ", "v": 1}]})
    st = s.add_op("tidy_names", "x", {"case": "snake"})
    assert st["steps"][-1]["label"] == "Tidy 3 column names" and st["steps"][-1]["op"] == "tidy_names"
    assert list(s["x"].columns) == ["unit_price", "qty", "region_name", "total"]
    assert _fx(s) == {"total": "=[unit_price]*[qty]"}
    sheet = st["sheets"][0]
    assert sheet["filters"][0]["col"] == 1 and sheet["view"]["widths"] == {"qty": 80, "region_name": 120}
    assert sheet["view"]["highlight"] == [{"col": "qty", "v": 1}]
    s.add_op("set_cells", "x", {"row": 0, "col": 0, "values": [["10"]]})  # the formula is still live under the new names
    assert s["x"]["total"].tolist()[0] == 50.0  # the filter keeps the rows with Qty 5 and 6
    s.undo()
    s.undo()
    assert list(s["x"].columns) == [" Unit Price ($)", "Qty ", "Region  Name", "total"] and _fx(s) == {"total": "=[ Unit Price ($)]*[Qty ]"}
    assert s.state()["sheets"][0]["view"]["widths"] == {"Qty ": 80, "Region  Name": 120}
    s.redo()
    assert s.state()["sheets"][0]["view"]["widths"] == {"qty": 80, "region_name": 120} and _fx(s) == {"total": "=[unit_price]*[qty]"}


def test_tidy_names_that_swap_or_collide_are_followed_at_once():
    s = _book("x = pd.DataFrame({'a ': [1, 2], 'a': [3, 4]})")
    s.add_op("add_column", "x", {"name": "s", "formula": "=[a ]+[a]*10"})
    s.add_op("tidy_names", "x", {"case": "keep"})
    assert list(s["x"].columns) == ["a", "a_2", "s"]
    assert _fx(s) == {"s": "=[a]+[a_2]*10"}
    s.add_op("set_cells", "x", {"row": 0, "col": 0, "values": [["100"]]})
    assert s["x"]["s"].tolist() == [130, 42]


def test_tidy_names_in_a_later_step_follows_names_and_reruns_when_an_earlier_step_changes():
    s = _untidy()
    s.add_op("tidy_names", "x", {"case": "snake"})
    s.add_op("rename_column", "x", {"col": 1, "name": "quantity"})
    s.add_op("add_column", "x", {"name": "double", "formula": "=quantity*2"})
    first = s.state()["steps"][0]  # the code that made x
    # an earlier step is edited: the sheet gets another untidy column, and the later steps run again on it
    s.edit_step(first["id"], "x = pd.DataFrame({' Unit Price ($)': [1.0, 2.0, 3.0], 'Qty ': [4, 5, 6], 'Region  Name': ['a', 'b', 'a'], ' Extra Col ': [7, 8, 9]})")
    assert list(s["x"].columns) == ["unit_price", "quantity", "region_name", "extra_col", "double"]
    assert s["x"]["double"].tolist() == [8, 10, 12] and _fx(s) == {"double": "=quantity*2"}
    with pytest.raises(OpError, match="nothing was changed"):  # without it the later steps have no `quantity`
        s.step_off(s.state()["steps"][1]["id"], True)
    assert "unit_price" in s["x"].columns


def test_tidy_names_refuses_tidy_names_and_the_step_can_be_updated():
    s = _untidy()
    sid = s.add_op("tidy_names", "x", {"case": "keep"})["steps"][-1]["id"]
    assert list(s["x"].columns) == ["Unit Price ($)", "Qty", "Region Name"]
    with pytest.raises(OpError, match="already tidy"):
        s.add_op("tidy_names", "x", {"case": "keep"})
    s.update_step(sid, {"case": "snake"})
    assert list(s["x"].columns) == ["unit_price", "qty", "region_name"]


def test_merge_values_recalculates_formulas_that_read_the_column_and_labels_the_step():
    s = _book("t = pd.DataFrame({'city': ['Berlin', 'berlin', 'Rome'], 'n': [1, 2, 3]})")
    s.add_op("add_column", "t", {"name": "short", "formula": "=LEFT(city, 3)"})
    st = s.add_op("merge_values", "t", {"col": 0, "map": {"berlin": "Paris"}})
    assert st["steps"][-1]["label"] == "Merge 1 value in city" and st["steps"][-1]["op"] == "merge_values"
    assert s["t"]["short"].tolist() == ["Ber", "Par", "Rom"] and _fx(s, "t") == {"short": "=LEFT(city, 3)"}
    s.undo()
    assert s["t"]["short"].tolist() == ["Ber", "ber", "Rom"] and s["t"]["city"].tolist() == ["Berlin", "berlin", "Rome"]
    with pytest.raises(OpError, match="no value"):
        s.add_op("merge_values", "t", {"col": 0, "map": {"nothing": "x"}})


def test_keep_columns_label_and_the_view_and_formulas_of_the_columns_that_stay():
    s = _untidy()
    s.add_op("add_column", "x", {"name": "q2", "formula": "=[Qty ]*2"})
    s.view_set("x", {"widths": {" Unit Price ($)": 90, "Qty ": 80}})
    st = s.add_op("keep_columns", "x", {"cols": [1, 3]})
    assert st["steps"][-1]["label"] == "Keep Qty , q2" or st["steps"][-1]["label"].startswith("Keep ")
    assert list(s["x"].columns) == ["Qty ", "q2"] and _fx(s) == {"q2": "=[Qty ]*2"}
    assert st["sheets"][0]["view"]["widths"] == {"Qty ": 80}
    s.undo()
    assert s.state()["sheets"][0]["view"]["widths"] == {" Unit Price ($)": 90, "Qty ": 80}


def test_column_summary_makes_a_sheet_selects_it_and_is_stale_when_the_source_changes():
    s = _untidy()
    st = s.add_op("column_summary", "x", {})
    assert st["steps"][-1]["label"] == "Summary of the columns of x" and st["select"] == "x_columns"
    names = [t["name"] for t in st["sheets"]]
    assert names == ["x", "x_columns"] and len(s["x_columns"]) == 3 and s["x_columns"]["blanks"].tolist() == [0, 0, 0]
    assert not [t for t in st["sheets"] if t["name"] == "x_columns"][0]["stale"]
    s.add_op("set_cells", "x", {"row": 0, "col": 1, "values": [[""]]})
    summary = [t for t in s.state()["sheets"] if t["name"] == "x_columns"][0]
    assert summary["stale"]
    s.refresh("x_columns")
    assert s["x_columns"]["blanks"].tolist()[1] == 1


def _two():
    return _book("old = pd.DataFrame({'id': [1, 2, 3], 'v': [1.0, 2.0, 3.0]})\nnew = pd.DataFrame({'id': [2, 3, 4], 'v': [2.0, 3.5, 4.0]})")


def test_compare_makes_the_sheet_says_the_counts_and_follows_edits_of_either_sheet():
    s = _two()
    st = s.add_op("compare", "old", {"other": "new", "keys": ["id"]})
    last = st["steps"][-1]
    assert last["label"] == "Compare old with new: 1 added, 1 removed, 1 cell changed" and last["op"] == "compare"
    assert [t["name"] for t in st["sheets"]] == ["old", "new", "old_vs_new"] and st["select"] == "old_vs_new"
    assert s["old_vs_new"]["change"].tolist().count("changed") == 1 and not [t for t in st["sheets"] if t["name"] == "old_vs_new"][0]["stale"]
    # the other sheet changes: the comparison is out of date, and a refresh runs it again
    s.add_op("set_cells", "new", {"row": 0, "col": 1, "values": [["9"]]})
    assert [t for t in s.state()["sheets"] if t["name"] == "old_vs_new"][0]["stale"]
    s.refresh("old_vs_new")
    assert s["old_vs_new"]["change"].tolist().count("changed") == 2


def test_the_loop_variable_of_a_generated_step_is_not_listed_as_a_value():
    s = _two()
    st = s.add_op("compare", "old", {"other": "new", "keys": ["id"]})
    code = st["steps"][-1]["code"]
    assert "for " in code  # only holds when the step still uses a loop
    loops = {t.id for n in __import__("ast").walk(__import__("ast").parse(code)) if isinstance(n, __import__("ast").For) for t in __import__("ast").walk(n.target) if isinstance(t, __import__("ast").Name)}
    assert not loops & {v["name"] for v in st["values"]}, (loops, st["values"])
    s.add_code("count = 3\nfor row in range(2):\n    pass")  # hand-written: its variables are what the person made
    assert {"count", "row"} <= {v["name"] for v in s.state()["values"]}


def test_counts_in_a_generated_label_follow_the_data_of_an_earlier_step():
    s = Session(autosave=False)
    s.add_code("d = pd.DataFrame({'a': [1, None, 3, None], 'b': [1, 2, None, 4]})")
    s.add_op("drop_missing", "d", {"cols": [0]})
    first = s.state()["steps"][0]["id"]
    assert s.state()["steps"][-1]["label"].startswith("Drop 2 rows")
    s.edit_step(first, "d = pd.DataFrame({'a': [1, None, 3, 4], 'b': [1, 2, None, 4]})")
    assert s.state()["steps"][-1]["label"].startswith("Drop 1 row ")
    s.undo()
    assert s.state()["steps"][-1]["label"].startswith("Drop 2 rows")


def test_compare_runs_again_when_an_earlier_step_is_edited_and_survives_undo_redo():
    s = _two()
    s.add_op("compare", "old", {"other": "new", "keys": ["id"]})
    first = s.state()["steps"][0]["id"]
    s.edit_step(first, "old = pd.DataFrame({'id': [1, 2, 3], 'v': [1.0, 2.0, 3.0]})\nnew = pd.DataFrame({'id': [1, 2, 3], 'v': [1.0, 2.0, 3.0]})")
    assert len(s["old_vs_new"]) == 0 or s["old_vs_new"].empty
    assert s.state()["steps"][-1]["label"] == "Compare old with new: no differences"  # not "1 added, ..." from before the edit
    s.undo()
    s.redo()
    assert "old_vs_new" in [t["name"] for t in s.state()["sheets"]]
    with pytest.raises(OpError, match="no sheet called"):
        s.add_op("compare", "old", {"other": "nothing", "keys": ["id"]})


# -- what the chart calls hand back: log_hint, sample, and the notes of the file

def _decades():
    return pd.DataFrame({"x": np.arange(200), "y": 10 ** np.linspace(0, 5, 200) + 0.0, "flat": np.arange(200) * 1.0 + 1})


def test_log_hint_reaches_the_page_in_preview_add_update_and_the_state():
    s = Session(autosave=False)
    s.add_frames({"t": _decades()})
    p = {"sheet": "t", "kind": "scatter", "x": 0, "y": [1]}
    assert s.preview_chart(p)["log_hint"] == ["y"]
    assert s.preview_chart({**p, "y": [2]})["log_hint"] is None
    cid = s.add_chart(p)["charts"][-1]["id"]
    assert s.state()["charts"][-1]["log_hint"] == ["y"]
    s.update_chart(cid, {**p, "y": [2]})
    assert s.state()["charts"][-1]["log_hint"] is None
    s.update_chart(cid, p)
    assert s.state()["charts"][-1]["log_hint"] == ["y"]
    s.update_chart(cid, {**p, "scale_y": "log"})  # once the axis is logarithmic there is nothing to offer
    assert s.state()["charts"][-1]["log_hint"] is None
    assert s.state()["charts"][-1]["params"]["scale_y"] == "log"
    assert s.edit_chart(cid, s.state()["charts"][-1]["code"])["charts"][-1]["log_hint"] is None


def test_the_sample_of_a_big_scatter_chart_is_handed_on(monkeypatch):
    from bamboosheet import charts

    monkeypatch.setattr(charts, "MAX_POINTS", 50)
    s = Session(autosave=False)
    s.add_frames({"t": _decades()})
    out = s.preview_chart({"sheet": "t", "kind": "scatter", "x": 0, "y": [2]})
    assert out["sample"]["shown"] == 50 and out["sample"]["of"] == 200 and "sample of 50 of 200" in out["drawn"]
    s.add_chart({"sheet": "t", "kind": "scatter", "x": 0, "y": [2]})
    assert s.state()["charts"][-1]["sample"] == out["sample"]
    assert s.preview_chart({"sheet": "t", "kind": "line", "x": 0, "y": [2]})["sample"] is None


def test_notes_above_the_table_pass_through_the_session_into_the_chart(tmp_path):
    p = tmp_path / "w.tsv"
    lines = ["Test Name:\tx", "Units:\tmicrostrain", "X-Axis Units:\tm", "Gage/Segment Name\tStart\tG[0]\tG[1]\tG[2]\tG[3]", "x-axis\t\t0.1\t0.2\t0.3\t0.4"]
    lines += [f"2026-07-31 15:00:0{i}.100000\tmeasurement\t{i}\t{i + 1}\t{i + 2}\t{i + 3}" for i in range(6)]
    p.write_text("\n".join(lines) + "\n")
    s = Session(autosave=False)
    name = s.open(str(p), options={"skip": 3, "sep": "\t"})["sheets"][0]["name"]
    assert s._notes_of(name)["Units"] == "microstrain"
    params = {"sheet": name, "kind": "line", "x_row": 0, "row": [2], "part": None}
    out = s.preview_chart(params)
    assert "microstrain" in out["code"] and "(m)" in out["code"]
    assert "notes" not in params  # the caller's settings are not changed
    s.add_chart(params)
    assert "microstrain" in s.state()["charts"][-1]["code"] and "notes" not in s.state()["charts"][-1]["params"]
    # the person's own notes win, and a sheet made by code has none
    mine = s.preview_chart({**params, "notes": {"Units": "volts"}})
    assert "volts" in mine["code"] and "microstrain" not in mine["code"]
    s.add_code("plain = pd.DataFrame({'a': [1, 2, 3], 'b': [4, 5, 6]})")
    assert s._notes_of("plain") == {}


def test_find_in_mixed_columns_equals_the_slow_way():
    import datetime as dt
    import decimal
    import time

    from bamboosheet import grid

    pool = ["Alpha", "beta", "GAMMA x", "n/a", "", "ß strasse", "Ünïcode", 1, 25, -3, 10**18, 3.0, 1.5, 0.1 + 0.2, 1e-7, 1e20, float("inf"), float("-inf"), float("nan"),
            True, False, None, np.float64(2.5), np.int64(7), np.bool_(True), pd.Timestamp("2024-03-05"), dt.date(2024, 1, 2), decimal.Decimal("1.50"), (1, 2), pd.NA]
    rng = np.random.default_rng(3)
    df = pd.DataFrame({f"c{j}": pd.Series([pool[i] for i in rng.integers(0, len(pool), 120)], dtype=object) for j in range(12)})
    for needle in ["a", "1", "1.5", "e", "-", "true", "FALSE", "n", "inf", "0.3", "2024", "x", "ß", "ün", "e+", "e-0", "zzz", "7", "."]:
        slow = []
        for j in range(df.shape[1]):
            t = grid.search_strings(df.iloc[:, j], needle)
            if t is not None:
                slow += [(r * df.shape[1] + j) for r in np.flatnonzero(grid._contains(t, needle))]
        assert grid.find_cells(df, needle).tolist() == sorted(slow), needle


@pytest.mark.full
def test_find_in_a_wide_sheet_of_mixed_columns_is_quick():
    from bamboosheet import grid

    wide = pd.DataFrame({f"c{j}": pd.Series([("x%d" % i) if (i + j) % 3 else (i * 0.5 if j % 2 else i) for i in range(2000)], dtype=object) for j in range(1500)})
    t0 = time.time()
    grid.find_cells(wide, "5.5")
    assert time.time() - t0 < 3


def test_row_numbers_in_texts_are_the_numbers_the_grid_shows():
    s = _book("x = pd.DataFrame({'a': [1, 2, 3]})")
    assert s.rows("x", 0, 3)["index"] == ["0", "1", "2"]  # the grid counts places from 1 for a plain index: place 3 is row 3
    with pytest.raises(OpError, match=r"There is no row 4 in x\. It has 3 rows"):
        s.set_x_row("x", 3)
    with pytest.raises(OpError, match=r"There is no row 4\. The sheet has 3 rows"):
        s.cell("x", 3, 0)
    assert s.cell("x", 2, 0)  # the last one, row 3, is there


# -- locale of typed cells, number formats, csv options, grid shapes, messages

def _typed(s, sheet, row, col, text):
    return s.add_op("set_cells", sheet, {"row": row, "col": col, "values": [[text]]})


def test_typed_cells_read_numbers_and_dates_the_way_the_file_writes_them(tmp_path):
    (tmp_path / "eu.csv").write_text("Artikel;Preis\nA;1,5\nB;2,25\nC;3,0\n")
    (tmp_path / "b.csv").write_text("Date,Amt\n13/03/2024,5\n14/03/2024,6\n15/03/2024,7\n")
    s = Session(cwd=tmp_path, autosave=False)
    s.open("eu.csv")
    _typed(s, "eu", 0, 1, "1234,5")
    assert s._doc.steps[-1].info.params["locale"] == {"decimal": ","}  # kept in the step: a replay reads the same text the same way
    _typed(s, "eu", 1, 1, "1.234,50")
    assert s["eu"]["Preis"].tolist() == [1234.5, 1234.5, 3.0] and s["eu"]["Preis"].dtype == "float64"
    assert "1234.5" in s._doc.steps[-1].code
    s.open("b.csv", options={"kinds": {"Date": "date"}})
    for i, t in enumerate(["03/04/2024", "3.4.2024"]):
        _typed(s, "b", i, 0, t)
    assert s["b"]["Date"].dt.strftime("%Y-%m-%d").tolist()[:2] == ["2024-04-03", "2024-04-03"]
    (tmp_path / "c.csv").write_text("Date,Amt\n2024-03-13,5\n2024-03-14,6\n")
    s.open("c.csv")
    _typed(s, "c", 0, 0, "03/04/2024")
    assert s["c"]["Date"].iloc[0] == pd.Timestamp("2024-03-04") and "locale" not in s._doc.steps[-1].info.params  # a plain file: the default
    # a sheet made from a sheet with the locale, and a column made day first by change type, are read the same way
    s.add_op("duplicate_sheet", "eu", {"name": "eu2"})
    _typed(s, "eu2", 2, 1, "7,5")
    assert s["eu2"]["Preis"].iloc[2] == 7.5
    s.add_frames({"t": pd.DataFrame({"d": ["13/03/2024", "14/03/2024"]})})
    s.add_op("change_type", "t", {"cols": [0], "to": "date", "day_first": True})
    _typed(s, "t", 0, 0, "03/04/2024")
    assert s["t"]["d"].iloc[0] == pd.Timestamp("2024-04-03")
    s.undo()
    s.redo()
    assert s["t"]["d"].iloc[0] == pd.Timestamp("2024-04-03")


def test_typed_numbers_with_space_thousands_fill_replace_and_filter_use_the_locale_of_the_file(tmp_path):
    (tmp_path / "eu.csv").write_text("Artikel;Preis;Menge\nA;1,5;4\nB;;5\nC;3,0;6\n")
    s = Session(cwd=tmp_path, autosave=False)
    s.open("eu.csv")
    _typed(s, "eu", 0, 1, "1 000,5")  # a space between groups of three
    _typed(s, "eu", 2, 1, "2\u00a0345,25")  # a no-break space
    assert s["eu"]["Preis"].tolist()[0] == 1000.5 and s["eu"]["Preis"].tolist()[2] == 2345.25 and s["eu"]["Preis"].dtype == "float64"
    _typed(s, "eu", 1, 1, "1 00,5")  # not groups of three: not a number, the column becomes general
    assert s["eu"]["Preis"].iloc[1] == "1 00,5"
    s.undo()
    s.add_op("fill_missing", "eu", {"cols": [1], "method": "value", "value": "7,5"})  # fill: read like the file writes numbers
    assert s["eu"]["Preis"].tolist() == [1000.5, 7.5, 2345.25]
    s.add_op("replace", "eu", {"cols": [1], "find": "7,5", "replace": "8,25", "whole_cell": True})
    assert s["eu"]["Preis"].tolist() == [1000.5, 8.25, 2345.25]
    s.add_op("filter", "eu", {"conditions": [{"col": 1, "op": "gt", "value": "1 000,5"}]})
    assert s["eu"]["Preis"].tolist() == [2345.25]
    assert s._doc.steps[-1].info.params["locale"] == {"decimal": ","}


def test_a_column_made_general_by_a_typed_word_is_a_number_column_again_when_the_last_word_goes():
    s = Session(autosave=False)
    s.add_frames({"t": pd.DataFrame({"a": [1.5, 2.5, 3.5], "b": [1, 2, 3], "c": ["x", "y", "z"]})})
    _typed(s, "t", 0, 0, "n/a")
    _typed(s, "t", 1, 0, "n/a")
    assert s["t"]["a"].dtype == object
    out = _typed(s, "t", 0, 0, "4")
    assert s["t"]["a"].dtype == object and "astype(\"float64\")" not in s._doc.steps[-1].code  # one word is still there
    out = _typed(s, "t", 1, 0, "5,5")
    assert s["t"]["a"].dtype == object  # "5,5" is text in this file
    out = _typed(s, "t", 1, 0, "5.5")
    assert s["t"]["a"].dtype == "float64" and s["t"]["a"].tolist() == [4, 5.5, 3.5]
    assert s._doc.steps[-1].code.splitlines()[-1] == 't["a"] = t["a"].astype("float64")' and "number column again" in (out.get("notice") or "")
    # a column that was general before is left alone
    s.add_frames({"u": pd.DataFrame({"g": ["a", 2, 3.5]})})
    _typed(s, "u", 0, 0, "7")
    assert s["u"]["g"].dtype == object and "astype" not in s._doc.steps[-1].code
    # not when something else came in between
    s.add_op("rename_column", "t", {"col": 2, "name": "cc"})
    _typed(s, "t", 0, 0, "n/a")
    s.add_op("rename_column", "t", {"col": 2, "name": "c"})
    _typed(s, "t", 0, 0, "1")
    assert s["t"]["a"].dtype == object


def test_number_formats_are_in_the_view_follow_renames_and_moves_and_make_no_step():
    s = Session(autosave=False)
    s.add_frames({"t": pd.DataFrame({"g": ["a", "b", "a"], "x": [1.5, 2.25, 3.0], "y": [1, 2, 3]})})
    rev, steps = s.rev, len(s._doc.steps)
    out = s.set_format("t", [1, 2], {"kind": "currency", "decimals": 2, "symbol": "$", "thousands": True})
    assert out["columns"][1]["format"] == out["columns"][2]["format"] == {"kind": "currency", "decimals": 2, "symbol": "$", "thousands": True}
    assert out["columns"][0]["format"] is None and out["view"]["formats"][0]["col"] == "x" and s.rev == rev and len(s._doc.steps) == steps
    key = out["columns_key"]
    assert s.state()["sheets"][0]["columns_key"] == key
    s.add_op("rename_column", "t", {"col": 1, "name": "xx"})
    s.add_op("move_column", "t", {"col": 1, "to": 0})
    cols = s.state()["sheets"][0]["columns"]
    assert [(c["name"], c["format"] is not None) for c in cols] == [("xx", True), ("g", False), ("y", True)]
    s.view_set("t", {"frozen": {"rows": 1, "cols": 0}})  # a view sent without the formats leaves them
    assert [c["format"] is not None for c in s.state()["sheets"][0]["columns"]] == [True, False, True]
    out = s.set_format("t", [0], None)
    assert out["columns"][0]["format"] is None and s.state()["sheets"][0]["columns_key"] != key
    for bad, word in (({"kind": "nope"}, "kind"), ({"kind": "number", "decimals": 99}, "decimals"), ({"kind": "number", "x": 1}, "format is")):
        with pytest.raises(OpError, match=word):
            s.set_format("t", [0], bad)
    with pytest.raises(OpError, match="does not exist"):
        s.set_format("t", [9], None)


def test_share_columns_start_as_percent():
    s = Session(autosave=False)
    s.add_frames({"t": pd.DataFrame({"g": ["a", "b", "a"], "c": ["u", "v", "v"], "y": [1, 2, 3]})})
    s.add_op("group", "t", {"keys": [0], "aggs": [{"col": 2, "fn": "sum", "show_as": "percent_total"}, {"col": 2, "fn": "sum"}]})
    cols = {c["name"]: c["format"] for sh in s.state()["sheets"] if sh["name"] != "t" for c in sh["columns"]}
    assert cols["y_share"] == {"kind": "percent", "decimals": 1} and cols["y_sum"] is None and cols["g"] is None
    s.add_op("pivot", "t", {"rows": [0], "columns": [1], "values": [{"col": 2, "fn": "sum"}], "show_as": "percent_total"})
    pivot = next(sh for sh in s.state()["sheets"] if sh["name"].startswith("g_by_c"))
    assert [c["format"] for c in pivot["columns"]] == [None, {"kind": "percent", "decimals": 1}, {"kind": "percent", "decimals": 1}]
    s.add_op("running", "t", {"col": 2, "how": "percent_change"})
    assert s.state()["sheets"][0]["columns"][-1]["format"] == {"kind": "percent", "decimals": 1}
    assert s.state()["sheets"][0]["columns"][2]["format"] is None


def test_csv_options_are_written_into_the_code_and_read_back(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    df = pd.DataFrame({"name": ["Müller", "Zoë"], "x": [1.5, 1234.25], "n": [1, 2]})
    s.add_frames({"t": df})
    s.save_data("t", "plain.csv", options=None)
    assert s._doc.saves[-1].code == 't.to_csv("plain.csv", index=False)'
    s.save_data("t", "eu.csv", options={"sep": ";", "decimal": ",", "encoding": "utf-8-sig"})
    assert s._doc.saves[-1].code == 't.to_csv("eu.csv", index=False, sep=";", decimal=",", encoding="utf-8-sig")'
    assert (tmp_path / "eu.csv").read_bytes().startswith(b"\xef\xbb\xbfname;x;n\nM\xc3\xbcller;1,5;1")
    s.save_data("t", "w.csv", options={"sep": "\t", "encoding": "cp1252"})
    assert s._doc.saves[-1].code == 't.to_csv("w.csv", index=False, sep="\\t", encoding="cp1252")' and b"M\xfcller" in (tmp_path / "w.csv").read_bytes()
    for name in ("eu", "w"):
        s.open(f"{name}.csv")
        assert s[name].equals(df), name
    s.save_data("t", "d.csv", options={"sep": ",", "decimal": ".", "encoding": "utf-8"})  # the defaults are not written
    assert s._doc.saves[-1].code == 't.to_csv("d.csv", index=False)'
    for bad, word in (({"sep": ";;"}, "one character"), ({"decimal": ";"}, "decimal sign"), ({"sep": ",", "decimal": ","}, "different"),
                      ({"encoding": "latin"}, "encoding"), ({"mode": "x"}, "save options")):
        with pytest.raises(OpError, match=word):
            s.save_data("t", "bad.csv", options=bad)
    with pytest.raises(OpError, match="csv"):
        s.save_data("t", "bad.parquet", options={"sep": ";"})
    s.add_frames({"u": pd.DataFrame({"a": ["日本"]})})
    with pytest.raises(OpError, match="cannot be written in this encoding"):
        s.save_data("u", "jp.csv", options={"encoding": "cp1252"})
    assert not (tmp_path / "jp.csv").exists()


def test_a_float_in_a_general_column_has_no_decimals_and_a_time_zone_column_is_shown_one_way():
    df = pd.DataFrame({"m": pd.Series([1.5, "x", 2.25], dtype=object), "f": [1.5, 2.25, 3.0], "i": [1, 2, 3]})
    assert [grid.decimals(df[c]) for c in df] == [None, 2, 0]
    assert grid.decimals(pd.Series(["a", "b"])) is None and grid.decimals(pd.Series([True, False])) is None
    zone = pd.Series(pd.to_datetime(["2024-01-01 00:00", "2024-01-01 05:00"]).tz_localize("Europe/Berlin"))
    assert grid.cells(zone) == ["2024-01-01 00:00:00+01:00", "2024-01-01 05:00:00+01:00"]
    assert grid.cells(zone.iloc[:1]) == ["2024-01-01"]  # only midnights: dates
    mixed = pd.Series([pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-01 05:00", tz="UTC"), "x", None], dtype=object)
    assert grid.cells(mixed) == ["2024-01-01 00:00:00", "2024-01-01 05:00:00+00:00", "x", None]
    naive = pd.Series(pd.to_datetime(["2024-01-01", "2024-01-02"]))
    assert grid.cells(naive) == ["2024-01-01", "2024-01-02"]


def test_a_step_that_breaks_names_the_missing_columns(tmp_path):
    s = Session(autosave=False)
    s.add_frames({"t": pd.DataFrame({"city": ["a", "b", "a"], "x": [1, 2, 3], "y": [4, 5, 6]})})
    s.add_op("add_column", "t", {"name": "z", "formula": "=x+y"})
    s.add_op("group", "t", {"keys": [0], "aggs": [{"col": 3, "fn": "sum"}]})
    with pytest.raises(OpError) as e:
        s.step_off(next(x.id for x in s._doc.steps if x.info and x.info.op in ("add_column", "set_column")), True)
    assert 'needs something this step made ("z")' in str(e.value) and "(\"Label(s) [" not in str(e.value)
    assert sess._missing_names("KeyError: \"Label(s) ['a', 'b'] do not exist\"") == ["a", "b"]
    assert sess._missing_names("NameError: name 'q' is not defined") == ["q"] and sess._missing_names("ValueError: x") == []


def test_what_was_kept_under_the_old_name_is_taken_over_once(tmp_path, monkeypatch):
    from bamboosheet.session import state_dir

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    old = tmp_path / "pandasexcel"
    old.mkdir()
    (old / "last.py").write_text(f'# pandasexcel folder: "{tmp_path.as_posix()}"\n\n# %%\nimport pandas as pd\n\n# %% Make t\nt = pd.DataFrame({{"a": [1, 2]}})\n')
    assert (state_dir() / "last.py").read_text() == (old / "last.py").read_text()
    s = Session(cwd=tmp_path)
    s.restore() if hasattr(s, "restore") else s.load_script(state_dir() / "last.py")
    assert s.state()["sheets"][0]["name"] == "t"
    (state_dir() / "last.py").write_text("new")
    assert (state_dir() / "last.py").read_text() == "new" and "folder" in (old / "last.py").read_text()


def test_what_a_move_empties_or_loses_is_found_as_before():
    """session._lost looks at every column at once now; this is the column-by-column version it replaced."""
    import numpy as np
    from bamboosheet import session

    def old(a_all, b_all):
        gone, empty = [], []
        for name, a in session._frames(a_all).items():
            b = b_all.get(name)
            if not isinstance(b, pd.DataFrame):
                gone.append(f"{name}")
            elif len(b) and a.columns.is_unique and b.columns.is_unique:
                for c in a.columns:
                    if c not in b.columns:
                        gone.append(f"{c}")
                    elif b[c].isna().all() and not a[c].isna().all():
                        empty.append(f"{c}")
        return gone, empty

    rnd = np.random.default_rng(3)
    for _ in range(60):
        n = int(rnd.integers(0, 5))
        cols = [f"c{i}" for i in range(6)]
        a = pd.DataFrame({c: rnd.choice([1.0, np.nan], n) for c in cols})
        keep = [c for c in rnd.permutation(cols) if rnd.random() < .8]
        b = pd.DataFrame({c: (np.full(n, np.nan) if rnd.random() < .3 else a[c].to_numpy()) for c in keep})
        for left, right in [({"s": a}, {"s": b}), ({"s": a, "t": a}, {"s": b}), ({"s": a}, {"s": a})]:
            gone, empty = old(left, right)
            text = session._lost(left, right) or ""
            expect = " ".join(x for x in (
                f"{', '.join(empty[:3])}{f' and {len(empty) - 3} more' if len(empty) > 3 else ''} {'is' if len(empty) == 1 else 'are'} empty now." if empty else "",
                f"{', '.join(gone[:3])}{f' and {len(gone) - 3} more' if len(gone) > 3 else ''} {'is' if len(gone) == 1 else 'are'} gone now." if gone else "") if x)
            if expect:
                expect += " Undo brings it back." if len(empty) + len(gone) == 1 else " Undo brings them back."
            assert text == expect
