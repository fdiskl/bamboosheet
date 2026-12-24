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


def test_our_own_script_is_updated_but_a_changed_one_is_kept(s, tmp_path, opened):
    s.open_editor()
    s.add_code("c = sales * 2")
    s.open_editor()
    p = tmp_path / "sales.py"
    assert opened == [p, p] and "sales * 2" in p.read_text()
    p.write_text("mine")
    s.open_editor()
    assert opened[-1] == tmp_path / "sales_2.py" and p.read_text() == "mine"


def test_a_script_that_was_there_before_is_kept(s, tmp_path, opened):
    (tmp_path / "sales.py").write_text("mine")
    s.open_editor()
    assert opened == [tmp_path / "sales_2.py"] and (tmp_path / "sales.py").read_text() == "mine"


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
