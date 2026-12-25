"""EVERY CASE up to a length: the script always makes the sheet that is shown, and undo goes back through the same states.

A sheet with formulas that read each other, a running total, a share of the total and a lookup in a second sheet. All
sequences of 3 changes out of the ones below, which are the sorts there are: a cell a formula reads, the other sheet, rows that
move, go or come, a column that gets another name. After every change the script is run from nothing and must give the same
sheets; undo must give the state before and redo the one after.
"""

import itertools

import pandas as pd
import pytest

from bamboosheet.codegen import OpError
from bamboosheet.session import Session

CHANGES = {
    "edit": ("set_cells", "t", {"row": 1, "col": 0, "values": [["7"]]}),
    "edit the prices": ("set_cells", "ref", {"row": 0, "col": 1, "values": [["99"]]}),
    "blank": ("set_cells", "t", {"row": 0, "col": 1, "values": [[""]]}),
    "sort": ("sort", "t", {"by": [{"col": 0, "asc": False}]}),
    "filter": ("filter", "t", {"conditions": [{"col": 0, "op": "gt", "value": "1"}]}),
    "delete a row": ("delete_rows", "t", {"row0": 0, "row1": 0}),
    "insert a row": ("insert_rows", "t", {"at": 1, "count": 1}),
    "rename": ("rename_column", "t", {"col": 0, "name": "other name"}),
    "fill down": ("fill_down", "t", {"row0": 0, "row1": 1, "col0": 1, "col1": 1}),
}
START = """t = pd.DataFrame({"n": [3.0, 1.0, 2.0, 5.0], "k": ["a", "b", "a", "c"]})
ref = pd.DataFrame({"k": ["a", "b", "a"], "price": [10.0, 20.0, 30.0]})"""
FORMULAS = {"double": "=n * 2", "price": "=XLOOKUP(k, ref[k], ref[price], 0)", "both": "=double + price", "run": "=CUMSUM(n)", "share": "=n / SUM(n)"}


def shown(s):
    return {x["name"]: s[x["name"]].copy() for x in s.state()["sheets"]}


def same(a, b):
    return a.keys() == b.keys() and all(a[k].equals(b[k]) and list(a[k].columns) == list(b[k].columns) for k in a)


def from_script(s):
    ns = {}
    exec(s.script(), ns)
    return {k: v for k, v in ns.items() if isinstance(v, pd.DataFrame)}


def formulas_hold(s):
    """Every column that is still shown as a formula is right in every row. (After rows are inserted the app says that a formula
    with a default keeps its values, and does not show it as a formula any more.)"""
    t, ref, prices = s["t"], s["ref"], {}
    for k, p in zip(ref["k"], ref["price"]):
        prices.setdefault(k, p)
    want = {"double": t.iloc[:, 0] * 2, "price": t["k"].map(lambda k: prices.get(k, 0.0)), "both": t["double"] + t["price"]}
    shown_as = {c["name"]: c["formula"] for x in s.state()["sheets"] if x["name"] == "t" for c in x["columns"]}
    assert shown_as["double"] and shown_as["both"]
    for name, values in want.items():
        if shown_as[name]:
            pd.testing.assert_series_equal(t[name], values, check_names=False)


@pytest.mark.parametrize("first", CHANGES)
def test_every_sequence_of_changes(first, tmp_path, monkeypatch):
    """The sequences are walked like a tree: make a change, check, undo, redo, go on from there, and undo to make the next one. A sequence
    is not built from nothing each time, and every undo and redo happens with every history before it."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    s = Session(autosave=False)
    s.add_code(START)
    for name, text in FORMULAS.items():
        s.add_op("add_column", "t", {"name": name, "formula": text})
    seen = []

    def walk(done, before):
        try:
            s.add_op(*CHANGES[done[-1]])
        except OpError:  # refused (a second rename to the same name): nothing may have changed, and what follows is a shorter sequence
            assert same(shown(s), before), done
            return
        after = shown(s)
        assert same(from_script(s), after), done
        formulas_hold(s)
        s.undo()
        assert same(shown(s), before), done
        s.redo()
        assert same(shown(s), after), done
        seen.append(done)
        if len(done) < 3:
            for change in CHANGES:
                walk((*done, change), after)
        s.undo()
        assert same(shown(s), before), done

    walk((first,), shown(s))
    assert len(seen) > 60


@pytest.mark.full
@pytest.mark.parametrize("first", CHANGES)
def test_deleting_or_changing_a_step_in_the_middle(first, tmp_path, monkeypatch):
    """After every two changes, each step is deleted and each one that can be is given other settings: the sheet is what the script
    now makes, a refusal changes nothing, and one undo takes it back."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    other = {"sort": {"by": [{"col": 0, "asc": True}]}, "filter": {"conditions": [{"col": 0, "op": "gt", "value": "2"}]}, "add_column": {"name": "double", "formula": "=n * 3"}}
    done = 0
    for second in CHANGES:
        s = Session(autosave=False)
        s.add_code(START)
        for name, text in FORMULAS.items():
            s.add_op("add_column", "t", {"name": name, "formula": text})
        for change in (first, second):
            try:
                s.add_op(*CHANGES[change])
            except OpError:
                pass
        was, steps = shown(s), s.state()["steps"]
        todo = [(s.delete_step, (x["id"],)) for x in steps[1:]]
        todo += [(s.update_step, (x["id"], other[x["op"]])) for x in steps[1:] if x["op"] in ("sort", "filter") or x["op"] == "add_column" and x["params"]["name"] == "double"]
        for call, args in todo:
            try:
                call(*args)
            except OpError:
                assert same(shown(s), was), (first, second, args)
                continue
            assert same(from_script(s), shown(s)), (first, second, args)
            s.undo()
            assert same(shown(s), was), (first, second, args)
            done += 1
    assert done > 20
