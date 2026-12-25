"""EVERY CASE up to a size: a text saved to a file and opened again is the same text.

All texts of up to 3 of the characters that mean something to a file format (quotes, separators, line ends, spaces, signs of
numbers), and every character up to U+1FFFF alone (the letters, signs and emoji in use).
"""

import itertools

import pandas as pd
import pytest

from bamboosheet.session import Session

SPECIAL = ['"', "'", ",", ";", "\t", "\n", "\r", " ", "a", "0", "=", "é", "|", "\\", "#", "-", "&", "<", "_"]
TEXTS = ["".join(t) for n in (1, 2, 3) for t in itertools.product(SPECIAL, repeat=n)] + [chr(i) for i in range(1, 0x20000) if not 0xD800 <= i < 0xE000]


def in_excel(text):
    """Excel's own format has no place for these characters, and saving says so."""
    return not any(c < " " and c not in "\t\n\r" or c in "\ufffe\uffff" for c in text)


@pytest.mark.parametrize("ext", ["csv", "json", "parquet", "xlsx"])
def test_every_text_comes_back(ext, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    texts = [t for t in TEXTS if ext != "xlsx" or in_excel(t)]
    sheet = pd.DataFrame({"n": range(len(texts)), "text": pd.Series(texts, dtype="str"), "end": "x"})
    sheet.to_parquet(tmp_path / "source.parquet", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    s.open(str(tmp_path / "source.parquet"))
    s.save_data("source", str(tmp_path / f"saved.{ext}"))
    again = Session(cwd=tmp_path, autosave=False)
    again.open(str(tmp_path / f"saved.{ext}"))
    [name] = again.frames()
    got = again[name]
    assert list(got.columns) == ["n", "text", "end"] and got["n"].tolist() == sheet["n"].tolist()
    if ext == "xlsx":  # every line end is written as \n there
        texts = [t.replace("\r\n", "\n").replace("\r", "\n") for t in texts]
    wrong = [(a, b) for a, b in zip(texts, got["text"]) if a != b]
    assert not wrong, (len(wrong), wrong[:10])
