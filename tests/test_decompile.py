"""Tests for Python-to-formula decompilation and live `# fx` marker synchronization."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from bamboosheet import formula, live
from bamboosheet.decompile import decompile
from bamboosheet.session import Session


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame({
        "Narrative": ["RIMI grocery", "LIDO lunch", "COFFEE ADDRESS", "other shop"],
        "amount": [10.5, -20.25, 35.0, 5.0],
        "amount abs": [10.5, 20.25, 35.0, 5.0],
        "a": [1, 2, 3, 4],
        "b": [4, 5, 6, 7],
        "flag": [True, False, True, False],
    })


ROUNDTRIP_FORMULAS = [
    "=amount + a",
    "=amount - a",
    "=amount * a",
    "=amount / a",
    "=amount ^ 2",
    "=-amount",
    "=(amount + a) * b",
    "=amount - (a - b)",
    "=a = 1",
    "=a <> 1",
    "=a < 2",
    "=a <= 2",
    "=a > 2",
    "=a >= 2",
    "=AND(a > 1, b < 6)",
    "=OR(a > 1, b < 6)",
    "=AND(a > 1, b < 7, flag)",
    "=NOT(flag)",
    '=IF(a > 1, "hi", "lo")',
    '=IFS(CONTAINS(Narrative, "RIMI"), "rimi", CONTAINS(Narrative, "LIDO"), "lido", [amount abs] > 30, "big", TRUE, "other")',
    '=CONTAINS(Narrative, "RIMI")',
    "=UPPER(Narrative)",
    "=LOWER(Narrative)",
    "=TRIM(Narrative)",
    "=LEN(Narrative)",
    '=SUBSTITUTE(Narrative, "R", "X")',
    "=LEFT(Narrative, 2)",
    "=RIGHT(Narrative, 2)",
    "=MID(Narrative, 2, 3)",
    "=ABS(amount)",
    "=ROUND(amount, 2)",
    "=SQRT([amount abs])",
    "=IFBLANK(amount, 0)",
    "=ISBLANK(amount)",
    "=NOT(ISBLANK(amount))",
    "=SUM(amount)",
    "=AVERAGE(amount)",
    "=MIN(amount)",
    "=MAX(amount)",
]


@pytest.mark.parametrize("fx", ROUNDTRIP_FORMULAS)
def test_roundtrip_translate_decompile_translate(fx):
    df = _sample_df()
    py1 = formula.translate(fx, df, "s")
    dec = decompile(py1, "s")
    assert dec is not None, f"Failed to decompile: {py1!r} (from {fx!r})"
    assert dec.startswith("=")
    py2 = formula.translate(dec, df, "s")
    v1 = live._value({"s": df}, "s", py1)[0]
    v2 = live._value({"s": df}, "s", py2)[0]
    assert live._same(v1, v2), f"Value mismatch for {fx!r} -> {py1!r} -> {dec!r} -> {py2!r}"


def test_real_world_nested_np_where_example():
    expr = '''np.where(
        pdf_Statement_en_1["Narrative"].str.contains("RIMI", case=False, regex=False, na=False),
        "rimi",
        np.where(
            pdf_Statement_en_1["Narrative"].str.contains("LIDO", case=False, regex=False, na=False),
            "lido",
            np.where(
                pdf_Statement_en_1["amount abs"] > 30,
                "bigger purchases (>20)",
                "other",
            ),
        ),
    )'''
    got = decompile(expr, "pdf_Statement_en_1")
    assert got == (
        '=IFS(CONTAINS(Narrative, "RIMI"), "rimi", '
        'CONTAINS(Narrative, "LIDO"), "lido", '
        '[amount abs] > 30, "bigger purchases (>20)", '
        'TRUE, "other")'
    )


def test_cross_sheet_refs_and_special_column_names():
    assert decompile("other['val'] + s['my col']", "s") == "=other[val] + [my col]"
    assert decompile('other["weird]col"] * 2', "s") == "=other[weird]]col] * 2"
    assert decompile('s["x"] + other["y"]', "s", frames={"other"}) == "=x + other[y]"
    assert decompile('s["x"] + unknown["y"]', "s", frames={"other"}) is None


def test_string_escaping_and_constants():
    assert decompile('\'say "hi"\'', "s") == '="say ""hi"""'
    assert decompile("True", "s") == "=TRUE"
    assert decompile("False", "s") == "=FALSE"
    assert decompile("None", "s") == "=BLANK()"
    assert decompile("np.nan", "s") == "=BLANK()"
    assert decompile("pd.NA", "s") == "=BLANK()"
    assert decompile("-3.5", "s") == "=-3.5"
    assert decompile('s["a"] + (-3)', "s") == "=a + -3"


def test_hand_edited_pandas_idioms():
    assert decompile('s["Narrative"].str.strip()', "s") == "=TRIM(Narrative)"
    assert decompile('s["Narrative"].str.len()', "s") == "=LEN(Narrative)"
    assert decompile('s["Narrative"].str.startswith("RI")', "s") == '=LEFT(Narrative, 2) = "RI"'
    assert decompile('s["Narrative"].str.endswith("MI")', "s") == '=RIGHT(Narrative, 2) = "MI"'
    assert decompile('np.abs(s["amount"])', "s") == "=ABS(amount)"
    assert decompile('s["amount"].round(1)', "s") == "=ROUND(amount, 1)"
    assert decompile('s["amount"].round()', "s") == "=ROUND(amount, 0)"
    assert decompile('np.sqrt(s["amount abs"])', "s") == "=SQRT([amount abs])"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "not valid python ((",
        's["a"].apply(lambda x: x + 1)',
        's["a"].rolling(3).mean()',
        '1 < s["a"] < 10',
        's["Narrative"].str.contains("RIMI", regex=True)',
        's["Narrative"].str.contains("RIMI", case=True)',
        'np.where(s["a"] > 1, 1, 2, foo=3)',
        'foo(s["a"])',
        's["a"] // 2',
        's[0]',
        'df_var',
    ],
)
def test_unsupported_expressions_return_none(bad):
    assert decompile(bad, "s") is None


def test_sync_marker_updates_stale_formula_and_preserves_valid_or_frozen():
    df = _sample_df()
    # Stale marker: old formula did NOT have the `amount abs > 30` branch
    stale_code = (
        '# fx pdf_Statement_en_1 "label" =IFS(CONTAINS(Narrative, "RIMI"), "rimi", CONTAINS(Narrative, "LIDO"), "lido", CONTAINS(Narrative, "COFFEE ADDRESS"), "kofe automat")\n'
        'pdf_Statement_en_1["label"] = np.where(\n'
        '    pdf_Statement_en_1["Narrative"].str.contains("RIMI", case=False, regex=False, na=False),\n'
        '    "rimi",\n'
        '    np.where(\n'
        '        pdf_Statement_en_1["Narrative"].str.contains("LIDO", case=False, regex=False, na=False),\n'
        '        "lido",\n'
        '        np.where(\n'
        '            pdf_Statement_en_1["amount abs"] > 30,\n'
        '            "bigger purchases (>20)",\n'
        '            "other",\n'
        '        ),\n'
        '    ),\n'
        ')'
    )
    ns = {"np": np, "pd": pd, "pdf_Statement_en_1": df.copy()}
    exec(stale_code, ns)
    synced = live.sync_marker(stale_code, ns)
    expected_marker = (
        '# fx pdf_Statement_en_1 "label" =IFS(CONTAINS(Narrative, "RIMI"), "rimi", '
        'CONTAINS(Narrative, "LIDO"), "lido", '
        '[amount abs] > 30, "bigger purchases (>20)", '
        'TRUE, "other")'
    )
    assert synced.splitlines()[0] == expected_marker

    # Running sync_marker again on already-valid marker leaves it untouched
    assert live.sync_marker(synced, ns) == synced

    # Frozen marker is never touched
    frozen_code = '# fx pdf_Statement_en_1 "label" frozen\npdf_Statement_en_1["label"] = pdf_Statement_en_1["a"] * 2'
    ns_frozen = {"np": np, "pd": pd, "pdf_Statement_en_1": df.copy()}
    exec(frozen_code, ns_frozen)
    assert live.sync_marker(frozen_code, ns_frozen) == frozen_code

    # Step without marker is never touched
    plain_code = 'pdf_Statement_en_1["label"] = pdf_Statement_en_1["a"] * 2'
    assert live.sync_marker(plain_code, ns_frozen) == plain_code


def test_sync_marker_skips_when_code_cannot_decompile():
    df = _sample_df()
    code = '# fx s "y" =a * 2\ns["y"] = s["a"].apply(lambda x: x * 3)'
    ns = {"np": np, "pd": pd, "s": df.copy()}
    exec(code, ns)
    assert live.sync_marker(code, ns) == code


def test_load_script_refreshes_stale_fx_marker_and_keeps_column_live(tmp_path):
    csv = tmp_path / "stmt.csv"
    _sample_df().to_csv(csv, index=False)
    script = tmp_path / "work.py"
    script.write_text(
        "import numpy as np\n"
        "import pandas as pd\n"
        "\n"
        "# %% Load stmt\n"
        f'stmt = pd.read_csv("{csv.name}")\n'
        "\n"
        "# %% Set label = formula\n"
        '# fx stmt "label" =IFS(CONTAINS(Narrative, "RIMI"), "rimi", CONTAINS(Narrative, "LIDO"), "lido", CONTAINS(Narrative, "COFFEE ADDRESS"), "kofe automat")\n'
        'stmt["label"] = np.where(\n'
        '    stmt["Narrative"].str.contains("RIMI", case=False, regex=False, na=False),\n'
        '    "rimi",\n'
        '    np.where(\n'
        '        stmt["Narrative"].str.contains("LIDO", case=False, regex=False, na=False),\n'
        '        "lido",\n'
        '        np.where(\n'
        '            stmt["amount abs"] > 30,\n'
        '            "bigger purchases (>20)",\n'
        '            "other",\n'
        '        ),\n'
        '    ),\n'
        ')\n',
        encoding="utf-8",
    )
    sess = Session(cwd=tmp_path, autosave=False)
    state = sess.load_script(str(script))
    label_col = next(c for c in state["sheets"][0]["columns"] if c["name"] == "label")
    assert label_col["formula"] == (
        '=IFS(CONTAINS(Narrative, "RIMI"), "rimi", '
        'CONTAINS(Narrative, "LIDO"), "lido", '
        '[amount abs] > 30, "bigger purchases (>20)", '
        'TRUE, "other")'
    )
    assert sess.frames()["stmt"]["label"].tolist() == ["rimi", "lido", "bigger purchases (>20)", "other"]

    # Editing an input cell recalculates the live formula automatically
    amount_abs_idx = next(i for i, c in enumerate(state["sheets"][0]["columns"]) if c["name"] == "amount abs")
    sess.add_op("set_cells", "stmt", {"row": 3, "col": amount_abs_idx, "values": [["50"]]})
    assert sess.frames()["stmt"]["label"].tolist()[3] == "bigger purchases (>20)"
