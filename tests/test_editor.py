"""Continue in code editor: the script that is saved, and the editor that is started. No real editor is ever opened."""

import os
import subprocess
import sys
import time

import pandas as pd
import pytest

from bamboosheet import editor
from bamboosheet.codegen import OpError
from bamboosheet.session import Session


@pytest.fixture
def opened(monkeypatch):
    calls = []
    monkeypatch.setattr(editor, "find", lambda: (["ed"], "Ed"))
    monkeypatch.setattr(editor, "launch", lambda cmd, name, path: calls.append(path))
    return calls


@pytest.fixture
def s(tmp_path):
    (tmp_path / "sales.csv").write_text("a,b\n1,2\n3,4\n")
    s = Session(cwd=tmp_path, autosave=False)
    s.open("sales.csv")
    return s


def test_the_script_is_saved_next_to_the_data_and_opened(s, tmp_path, opened):
    out = s.open_editor()
    p = tmp_path / "sales.py"
    assert out["path"] == str(p) and out["editor"] == "Ed" and out["problem"] is None and opened == [p]
    assert p.read_text() == s.script() and not s.state()["unsaved"]


def test_our_own_script_is_updated_in_place_without_creating_a_new_file(s, tmp_path, opened):
    s.open_editor()
    s.add_code("c = sales * 2")
    s.open_editor()
    p = tmp_path / "sales.py"
    assert opened == [p, p] and "sales * 2" in p.read_text()
    p.write_text("mine")
    s.open_editor()  # nothing new here: the same file is opened, and its changes are still offered
    assert opened[-1] == p and p.read_text() == "mine" and s.editor_check()["changed"]
    s.add_code("d = 1")
    out = s.open_editor()
    assert opened[-1] == p and out["path"] == str(p) and "kept" not in out
    assert "d = 1" in p.read_text()
    assert [f.name for f in sorted(tmp_path.glob("*.py"))] == ["sales.py"]


def test_a_script_that_was_there_before_is_kept(s, tmp_path, opened):
    (tmp_path / "sales.py").write_text("mine")
    s.open_editor()
    assert opened == [tmp_path / "sales_2.py"] and (tmp_path / "sales.py").read_text() == "mine"


def test_the_same_csv_in_a_new_session_gets_the_same_script(s, tmp_path, opened):
    s.open_editor()
    again = Session(cwd=tmp_path, autosave=False)
    again.open("sales.csv")
    out = again.open_editor()
    assert opened == [tmp_path / "sales.py"] * 2 and "kept" not in out and not list(tmp_path.glob("sales_*"))
    again.add_code("d = 1")
    again.open_editor()
    assert opened[-1] == tmp_path / "sales.py" and "d = 1" in opened[-1].read_text()


@pytest.mark.parametrize("name", ["sales.py", "my report.py", "test.py"])
def test_a_script_that_was_opened_is_the_one_the_editor_gets(tmp_path, opened, name):
    (tmp_path / "sales.csv").write_text("a,b\n1,2\n")
    p = tmp_path / name
    mine = "import pandas as pd\n\n# %% Load\n# my note\nsales   = pd.read_csv('sales.csv')\n"
    p.write_text(mine)
    s = Session(cwd=tmp_path.parent, autosave=False)
    s.open(str(p))
    s.open_editor()
    assert opened == [p] and p.read_text() == mine
    s.add_code("d = sales * 2")
    s.open_editor()
    assert opened == [p, p] and "# my note\nsales   = pd" in p.read_text() and "d = sales * 2" in p.read_text()
    assert [x.name for x in tmp_path.glob("*.py")] == [name]


def test_a_plain_script_without_cells_loses_nothing(tmp_path, opened):
    p = tmp_path / "plain.py"
    mine = '"""What this is for."""\n# a note\nimport pandas as pd\nimport os\n\nd = pd.DataFrame({"a": [1]})  # one\n\n# the end\n'
    p.write_text(mine)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(p))
    s.add_code("e = d * 2")
    s.open_editor()
    text = p.read_text() if opened == [p] else mine
    assert all(x in text for x in mine.splitlines()) and "e = d * 2" in opened[0].read_text()


def test_a_note_above_the_imports_is_not_lost(tmp_path, opened):
    p = tmp_path / "x.py"
    mine = "# %%\n# my note\nimport pandas as pd\n\n# %% Make\nd = pd.DataFrame({'a': [1]})\n"
    p.write_text(mine)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(p))
    s.add_code("e = d * 2")
    out = s.open_editor()
    assert p.read_text() == mine and opened == [tmp_path / "x_2.py"] and out["kept"] == "x.py"


def test_a_script_saved_with_the_save_window_is_the_one_the_editor_gets(s, tmp_path, opened):
    s.save_script(str(tmp_path / "report.py"))
    s.open_editor()
    assert opened == [tmp_path / "report.py"] and not (tmp_path / "sales.py").exists()


def test_changes_made_in_the_editor_can_be_loaded_and_undone(s, tmp_path, opened):
    s.add_op("sort", "sales", {"by": [{"col": 0, "asc": False}]})
    s.open_editor()
    before = s.state()["steps"]
    p = tmp_path / "sales.py"
    assert s.editor_check() == {"name": "sales.py", "changed": False}
    p.write_text(p.read_text() + "\n# %% Twice\n# my own note\nsales['c'] = sales['a'] * 2\n")
    seen = s.editor_check()
    assert seen["changed"] and not seen["newer"]
    st = s.editor_reload()
    assert s["sales"]["c"].tolist() == [6, 2] and not s.editor_check()["changed"] and not st["unsaved"]
    # what was not touched keeps its settings, so its window still opens
    assert [(x["id"], x["label"], x["op"], x["params"]) for x in st["steps"][:2]] == [(x["id"], x["label"], x["op"], x["params"]) for x in before]
    assert st["steps"][1]["params"] is not None
    st = s.undo()
    assert "c" not in s["sales"] and len(st["steps"]) == 2


def test_the_persons_text_is_kept_until_something_new_is_built_on_it(s, tmp_path, opened):
    s.open_editor()
    p = tmp_path / "sales.py"
    mine = p.read_text() + "\n\n\n# %% Twice\n# my own note\nsales['c']   =   sales['a'] * 2\n"
    p.write_text(mine)
    s.editor_reload()
    s.open_editor()
    assert opened[-1] == p and p.read_text() == mine  # nothing new here: not written at all
    s.add_code("d = sales * 2")
    s.open_editor()
    assert opened[-1] == p and "# my own note\nsales['c']   =   sales['a'] * 2" in p.read_text() and "d = sales * 2" in p.read_text()
    now = p.read_text()
    s.undo(), s.undo()  # to before the script was loaded: writing that would lose the person's changes
    s.open_editor()
    assert opened[-1] == tmp_path / "sales_2.py" and p.read_text() == now


def test_a_script_with_markdown_cells_is_never_written_over(s, tmp_path, opened):
    s.open_editor()
    p = tmp_path / "sales.py"
    mine = p.read_text() + "\n# %% [markdown]\n# Why I did this\n"
    p.write_text(mine)
    s.editor_reload()
    s.add_code("d = sales * 2")
    s.open_editor()
    assert opened[-1] == tmp_path / "sales_2.py" and p.read_text() == mine


def test_steps_made_here_meanwhile_are_said_and_a_script_that_fails_changes_nothing(s, tmp_path, opened):
    s.open_editor()
    s.add_code("d = sales * 2")
    p = tmp_path / "sales.py"
    good = p.read_text()
    p.write_text(good + "\n# %% Bad\n1/0\n")
    assert s.editor_check()["newer"]
    with pytest.raises(OpError, match="division"):
        s.editor_reload()
    assert len(s.state()["steps"]) == 2 and s.editor_check()["changed"]
    p.unlink()  # an editor may replace the file as it saves
    assert not s.editor_check()["changed"]
    p.write_text(good + "\n# %% Good\ne = 1\n")
    s.editor_reload()
    assert "d" not in s.frames()
    s.undo()
    assert "d" in s.frames()


def test_a_chart_keeps_its_settings(s, tmp_path, opened):
    s.add_chart({"kind": "bar", "sheet": "sales", "x": 0, "y": [1]})
    c = s.state()["charts"][0]
    s.open_editor()
    p = tmp_path / "sales.py"
    p.write_text(p.read_text().replace("# %% [chart]", "# %% More\ne = 1\n\n# %% [chart]", 1))
    assert s.editor_reload()["charts"][0] == c and c["params"]


def test_another_file_ends_the_watch(s, tmp_path, opened):
    s.open_editor()
    (tmp_path / "other.csv").write_text("z\n1\n")
    s.open("other.csv", replace_doc=True)
    (tmp_path / "sales.py").write_text("x = 1")
    assert s.editor_check() == {"name": None, "changed": False}
    with pytest.raises(OpError, match="No script"):
        s.editor_reload()


def test_frames_from_python_survive_loading_and_undo(tmp_path, opened):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"d": pd.DataFrame({"a": [1, 2]})})
    p = tmp_path / s.open_editor()["path"]
    p.write_text(p.read_text() + "\n# %% More\nd['b'] = 1\n")
    s.editor_reload()
    assert list(s["d"]) == ["a", "b"]
    s.undo()
    assert list(s["d"]) == ["a"]


@pytest.mark.parametrize("name", ["pandas", "statistics"])
def test_the_script_never_hides_a_module(tmp_path, opened, name):
    (tmp_path / f"{name}.csv").write_text("a\n1\n")
    s = Session(cwd=tmp_path, autosave=False)
    s.open(f"{name}.csv")
    s.open_editor()
    assert opened == [tmp_path / f"{name}_analysis.py"]


def test_frames_from_python_are_saved_too_so_that_the_script_runs(tmp_path, opened):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"d": pd.DataFrame({"a": [1, 2]})})
    for _ in range(2):  # the second time the data files are ours
        out = s.open_editor()
        assert len(out["data"]) == 1 and len(list(tmp_path.iterdir())) == 2
        s.add_code("e = d * 2")
    r = subprocess.run([sys.executable, out["path"]], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_without_an_editor_the_script_is_still_saved(s, tmp_path, monkeypatch):
    monkeypatch.setattr(editor, "find", lambda: None)
    out = s.open_editor()
    assert out["editor"] is None and "BAMBOOSHEET_EDITOR" in out["problem"] and (tmp_path / "sales.py").exists()


def test_the_own_choice_comes_first_and_a_wrong_one_is_said(monkeypatch):
    monkeypatch.setenv("BAMBOOSHEET_EDITOR", f'"{sys.executable}" -x')
    assert editor.find()[0] == [sys.executable, "-x"]
    monkeypatch.setenv("BAMBOOSHEET_EDITOR", "no-such-editor")
    with pytest.raises(OpError, match="no-such-editor"):
        editor.find()


def test_nothing_installed(monkeypatch):
    monkeypatch.delenv("BAMBOOSHEET_EDITOR", raising=False)
    monkeypatch.setattr(editor.shutil, "which", lambda c: None)
    monkeypatch.setattr(editor.sys, "platform", "linux")
    assert editor.find() is None


@pytest.mark.skipif(os.name == "nt", reason="shell scripts")
def test_launch_passes_the_path_does_not_wait_and_says_failures(tmp_path):
    sh = tmp_path / "ed.sh"
    sh.write_text('#!/bin/sh\nprintf %s "$1" > "$0.out"\nsleep 3\n')
    sh.chmod(0o755)
    f = tmp_path / "a b; $(x).py"
    t = time.monotonic()
    editor.launch([str(sh)], "Ed", f)
    assert time.monotonic() - t < 2.5 and (tmp_path / "ed.sh.out").read_text() == str(f)
    sh.write_text("#!/bin/sh\nexit 3\n")
    with pytest.raises(OpError, match="code 3"):
        editor.launch([str(sh)], "Ed", f)


def test_a_batch_file_never_gets_a_path_cmd_would_read(tmp_path):
    with pytest.raises(OpError, match="special characters"):
        editor.launch(["code.cmd"], "VS Code", tmp_path / "a&b.py")


def _passed_in(tmp_path, **frames):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({k: pd.DataFrame({"a": v}) for k, v in frames.items()})
    return s


def test_a_changed_data_file_is_never_written_over(tmp_path, opened):
    s = _passed_in(tmp_path, d=[1, 2])
    s.open_editor()
    pd.DataFrame({"a": [99]}).to_parquet(tmp_path / "analysis_d.parquet")
    s.add_code("e = d * 2")
    out = s.open_editor()
    assert out["path"] == str(tmp_path / "analysis_2.py") and out["kept"] == "analysis_d.parquet"
    assert pd.read_parquet(tmp_path / "analysis_d.parquet")["a"].tolist() == [99]
    assert pd.read_parquet(tmp_path / "analysis_2_d.parquet")["a"].tolist() == [1, 2]


def test_a_file_named_like_a_new_frame_is_never_written_over(tmp_path, opened):
    s = _passed_in(tmp_path, d=[1])
    s.open_editor()
    (tmp_path / "analysis_g.parquet").write_bytes(b"mine")
    s.add_frames({"g": pd.DataFrame({"a": [5]})})
    assert s.open_editor()["path"] == str(tmp_path / "analysis_2.py")
    assert (tmp_path / "analysis_g.parquet").read_bytes() == b"mine"


def test_a_frame_that_cannot_be_saved_leaves_the_data_files(tmp_path, opened):
    class Bad:
        def __reduce__(self):
            raise TypeError("no")

    s = _passed_in(tmp_path, d=[1])
    s.open_editor()
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    s.add_frames({"z": pd.DataFrame({"a": [Bad()]})})
    with pytest.raises(OpError, match="Could not save"):
        s.open_editor()
    assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == before


@pytest.mark.parametrize("taken", ["folder", "unreadable"])
def test_a_script_that_cannot_be_looked_into_does_not_block_the_button(s, tmp_path, opened, taken):
    s.open_editor()
    p = tmp_path / "sales.py"
    if taken == "folder":
        p.unlink()
        p.mkdir()
    else:
        p.chmod(0)
        if os.access(p, os.R_OK):
            pytest.skip("this user reads every file")
    s.add_code("d = 1")
    assert s.open_editor()["path"] == str(tmp_path / "sales_2.py")


@pytest.mark.parametrize("comment", ["# view the result here", "# view totals below"])
def test_a_comment_that_starts_like_a_setting_is_not_lost(s, tmp_path, opened, comment):
    p = tmp_path / "x.py"
    p.write_text(f"import pandas as pd\n\n# %% Load\nsales = pd.read_csv('sales.csv')\n\n{comment}\n")
    s.open(str(p), replace_doc=True)
    s.add_code("e = 1")
    s.open_editor()
    assert comment in p.read_text() and "e = 1" in opened[-1].read_text()


def test_loading_runs_the_script_as_opening_it_would(s, tmp_path, opened):
    (tmp_path / "helper.py").write_text("V = 1\n")
    s.open_editor()
    p = tmp_path / "sales.py"
    good = p.read_text()
    p.write_text(good + "\n# %% H\nimport helper\nv = helper.V\n")
    s.editor_reload()
    (tmp_path / "helper.py").write_text("V = 2222\n")
    (tmp_path / "sales.csv").write_text("a,b\n7,8\n")
    p.write_text(good + "\n# %% H\nimport helper\nv = helper.V\n\n# %% Main\nif __name__ == '__main__':\n    where = __file__\n\n# %% End\nexit()\n")
    s.editor_reload()
    assert s._ns["v"] == 2222 and s["sales"]["a"].tolist() == [7] and s._ns["where"] == str(p)


def test_a_script_that_fails_keeps_what_was_run_before(s, tmp_path, opened):
    s.open_editor()
    p = tmp_path / "sales.py"
    (tmp_path / "sales.csv").write_text("a,b\n7,8\n")
    p.write_text(p.read_text() + "\n# %% Bad\n1/0\n")
    with pytest.raises(OpError, match="division"):
        s.editor_reload()
    s.add_code("d = 1")
    s.undo()
    assert s["sales"]["a"].tolist() == [1, 3]


def test_an_empty_file_is_not_loaded(s, tmp_path, opened):
    s.open_editor()
    (tmp_path / "sales.py").write_text("\n")
    assert not s.editor_check()["changed"]
    with pytest.raises(OpError, match="empty"):
        s.editor_reload()
    assert list(s.frames()) == ["sales"]


def test_an_unclosed_quote_is_said_and_the_script_is_saved(s, tmp_path, monkeypatch):
    monkeypatch.setenv("BAMBOOSHEET_EDITOR", '"code --wait')
    out = s.open_editor()
    assert "quote" in out["problem"] and (tmp_path / "sales.py").exists()


def test_repeated_edit_reload_cycles_stay_on_the_same_file(s, tmp_path, opened):
    out = s.open_editor()
    p = tmp_path / "sales.py"
    assert out["path"] == str(p)
    for i in range(4):
        p.write_text(p.read_text() + f"\n# %% From editor {i}\nx_{i} = {i}\n")
        assert s.editor_check()["changed"]
        s.editor_reload()
        assert not s.editor_check()["changed"]
        s.add_code(f"y_{i} = {i}")
        out = s.open_editor()
        assert out["path"] == str(p) and "kept" not in out
    assert opened[-1] == p and [f.name for f in sorted(tmp_path.glob("*.py"))] == ["sales.py"]


@pytest.mark.parametrize("existing,expected", [
    ("analysis_3_2.py", "analysis_3_3.py"),
    ("analysis_2.py", "analysis_3.py"),
    ("analysis_3_2_2.py", "analysis_3_2_3.py"),
    ("report_2024.py", "report_2024_2.py"),
])
def test_fallback_filename_does_not_compound_numeric_suffixes(tmp_path, opened, existing, expected):
    (tmp_path / "sales.csv").write_text("a,b\n1,2\n")
    p = tmp_path / existing
    mine = "import pandas as pd\n\n# %% Load\nsales = pd.read_csv('sales.csv')\n\n# %% [markdown]\n# note\n"
    p.write_text(mine)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(p))
    s.add_code("d = sales * 2")
    out = s.open_editor()
    assert out["path"] == str(tmp_path / expected)
    assert out["kept"] == existing
    assert p.read_text() == mine
