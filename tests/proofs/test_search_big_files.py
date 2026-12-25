"""EVERY CASE up to a size: searching a big file on disk finds the cells that a plain look at every cell finds.

All files of 2 rows (3 rows with fewer sorts of cells) of 2 cells: capitals, quotes, line breaks, separators inside cells, letters of more
than one byte. From every cell, forwards and backwards, with and without rows that are loaded already. The file is read 3 bytes at a time,
so every place where a block can end is met. Without --full only every 8th of these files is searched; with it all, a quarter of them in an older
encoding (cp1257). A plain look: the text of the cell, capitals ignored, holds the text looked for.
"""

import csv
import functools
import io
import itertools

import pandas as pd
import pytest

from bamboosheet import disk, loaders
from bamboosheet.session import Session

CELLS = ["x", "", "a,X", "l\nX", '"x"', "Äx"]
FEW = ["x", "", "l\nX"]
NEEDLES = ["x", "ä", '"', ",", "\nx", 'x"', "xx", "Äx", "l\nx"]


def opened(path, stride, enc="utf-8"):
    plan = loaders.disk_plan(path, None, {"nrows": 100, **({"encoding": enc} if enc != "utf-8" else {})})
    loaded = loaders._after_do(pd.read_csv(path, **plan["args"]), plan["after"])
    d = disk.TextDisk(path, plan, list(loaded.columns), list(loaded.dtypes), stride=stride)
    assert d.wait(20)
    return d


def write(path, rows, end="\n", enc="utf-8"):
    text = io.StringIO()
    csv.writer(text, lineterminator=end).writerows([("p", "q"), *rows])
    path.write_bytes(text.getvalue().encode(enc))


def search(s, d, loaded, rows, needle):
    """Every start there is; what is wrong."""
    s._disk = lambda sheet: (d, loaded)
    places = [(r, c) for r in range(loaded, len(rows)) for c in range(2) if needle.lower() in rows[r][c].lower()]
    starts = [(None, None), *((r, c) for r in range(len(rows)) for c in (None, 0, 1))]
    for (row, col), step in itertools.product(starts, (1, -1)):
        if row is None:
            fits = places
        elif col is None:
            fits = [p for p in places if (p[0] >= row if step > 0 else p[0] <= row)]
        else:
            fits = [p for p in places if (p > (row, col) if step > 0 else p < (row, col))]
        want = (fits[0] if step > 0 else fits[-1]) if fits else None
        got = s.disk_find("f", needle, from_row=row, col=col, direction=step)
        if (got.get("row"), got.get("col")) != (want or (None, None)) or got["found"] != bool(want) or not want and not got["done"]:
            yield rows, needle, loaded, (row, col, step), got, want


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(disk, "BLOCK", 3)
    monkeypatch.setattr(disk.TextDisk, "hits", functools.partialmethod(disk.TextDisk.hits, block=3))
    return Session(autosave=False)


FILES = [list(rows) for rows in itertools.product(itertools.product(CELLS, repeat=2), repeat=2)] + [list(rows) for rows in itertools.product(itertools.product(FEW, repeat=2), repeat=3)]


# one eighth of the files in the ordinary run (every 8th, so of 2 and of 3 rows, both line ends), all of them with --full
@pytest.mark.parametrize("part", [p if p == 2 else pytest.param(p, marks=pytest.mark.full) for p in range(8)])
def test_every_small_file(part, session, tmp_path):
    p, wrong, enc = tmp_path / "f.csv", [], "cp1257" if part % 4 == 3 else "utf-8"
    for i, rows in enumerate(FILES[part::8]):
        write(p, rows, "\r\n" if i % 2 else "\n", enc)
        d = opened(p, 1 + i // 2 % 2, enc)
        for needle in NEEDLES:
            for loaded in (0, 1):
                wrong += search(session, d, loaded, rows, needle)
        d.close()
    assert not wrong, (len(wrong), wrong[:6])


@pytest.mark.parametrize("letter", ["x", "ж", "Ж", "漢"])
@pytest.mark.parametrize("length", [1, 21, 33, 70])
def test_a_long_text_is_found_wherever_a_block_ends(letter, length, tmp_path, monkeypatch):
    """The text looked for lies across the end of a block at each of its bytes."""
    p, text = tmp_path / "f.csv", letter * length
    write(p, [("a", "b"), (text, "c"), ("d", text + "e")])
    d = opened(p, 1)
    data = p.read_bytes()
    want = [i for i in range(len(data)) if data.startswith(text.encode(), i)]
    for block in range(1, len(data) + 1):
        for step in (1, -1):
            got = list(d.hits(text.swapcase(), 0, len(data), step, block=block))
            assert got[::step] == want, (block, step)
    d.close()


def test_every_letter_is_found_in_all_its_forms():
    """For every character up to U+1FFFF: all characters that are the same with capitals ignored (Å and the Ångström sign, ß and ẞ) find each other.
    Left out: a plain k does not find the Kelvin sign (U+212A), since letters of English
    are looked for in a much quicker way."""
    same = {}
    for i in range(1, 0x20000):
        if not 0xD800 <= i < 0xE000 and chr(i) not in '"\r\n':
            same.setdefault(chr(i).lower(), []).append(chr(i))
    d, wrong = disk.TextDisk.__new__(disk.TextDisk), []
    d.enc = "utf-8"
    for low, forms in same.items():
        for needle in {low, *forms}:
            raw, pattern = d._anchor(needle)
            for cell in forms:
                data = cell.encode()
                if not (raw in data.lower() if raw is not None else pattern.search(data)) and not (needle.isascii() and cell == "\u212a"):
                    wrong.append((needle, cell))
    assert not wrong, (len(wrong), wrong[:20])
