"""EVERY CASE up to a length: undo and redo always bring back exactly what was there, and the script always makes the sheet shown.

All sequences of 4 actions (5 with --full) out of: a change, another change, editing the first change, deleting the last one, undo, redo. The
expected state is kept by the simplest history there is, a list of sheets and a position in it.
"""

import itertools

import pytest

from small import FULL

from bamboosheet.codegen import OpError
from bamboosheet.session import Session

ACTIONS = ("add", "double", "edit", "delete", "undo", "redo")


def result(steps):
    """What the steps make of the sheet, worked out by hand."""
    v = [3, 1, 2]
    for kind, k in steps:
        v = [x + k for x in v] if kind == "add" else [x * k for x in v]
    return v


def code(step):
    kind, k = step
    return f't["a"] = t["a"] {"+" if kind == "add" else "*"} {k}'


def check(s, steps, history, at):
    assert s["t"]["a"].tolist() == result(steps)
    ns = {}
    exec(s.script(), ns)
    assert ns["t"]["a"].tolist() == result(steps)
    st = s.state()
    assert (st["can_undo"], st["can_redo"]) == (at > 0, at < len(history) - 1)


@pytest.mark.parametrize("first", ACTIONS[:2])
@pytest.mark.parametrize("second", ACTIONS)
def test_every_sequence_of_changes_undos_and_redos(first, second, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    for rest in itertools.product(ACTIONS, repeat=3 if FULL else 2):
        s = Session(autosave=False)
        s.add_code("t = pd.DataFrame({'a': [3, 1, 2]})")
        s._hist, s._pos = s._hist[-1:], 0  # the sheet is there from the start
        history, at = [()], 0
        for n, action in enumerate((first, second, *rest)):
            steps, new, call = history[at], None, None
            ids = [x["id"] for x in s.state()["steps"]][1:]
            if action in ("add", "double"):
                step = (action, 10 + n if action == "add" else 2)
                new, call = (*steps, step), lambda: s.add_code(code(step))
            elif action == "edit" and steps:
                step = ("add", 100 + n)
                new, call = (step, *steps[1:]), lambda: s.edit_step(ids[0], code(step))
            elif action == "delete" and steps:
                new, call = steps[:-1], lambda: s.delete_step(ids[-1])
            elif action in ("undo", "redo"):
                to = at + (1 if action == "redo" else -1)
                move = s.redo if action == "redo" else s.undo
                if 0 <= to < len(history):
                    at = to
                    move()
                else:  # refused, and nothing is touched
                    with pytest.raises(OpError):
                        move()
            if new is not None:
                call()
                history, at = [*history[: at + 1], new], at + 1
            check(s, history[at], history, at)
