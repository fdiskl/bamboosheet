"""EVERY CASE: rows of a big file are found at the right place, wherever the blocks it is read in happen to be cut.

A big file is read in blocks, and `disk._scan` carries a small state from one block to the next. Here are all files of up to
6 characters made of the ones that matter to it (quote, separator, line feed, carriage return, anything else). For each of
them and each place to cut it:

  1. the rows of the whole file are those of a reader that goes one character at a time;
  2. cut in two, the rows are the same, and so is the state at the end.

By 2, a file cut in three is a file cut in two whose second part is cut again, and so on: the number of blocks does not matter.
"""

import itertools

import pytest

from bamboosheet import disk

LETTERS = b'",\nx\r'


def one_by_one(text: bytes, inside: bool = False, start: int = 0) -> tuple[list, bool]:
    """The ends of the rows that are not empty, from the rules alone: a quote opens a field only after a separator or line end,
    a doubled quote inside quotes is a literal quote, and a single quote closes it only before a separator or line end; a line
    end inside quotes is part of the cell."""
    ends, edge, i, n = [], b",\n\r", 0, len(text)
    while i < n:
        c = text[i]
        before = text[i - 1] if i else 10
        after = text[i + 1] if i + 1 < n else 10
        if c == ord('"'):
            if not inside:
                if before in edge:
                    inside = True
                i += 1
            elif i + 1 < n and text[i + 1] == ord('"'):
                i += 2
            else:
                if after in edge:
                    inside = False
                i += 1
        else:
            if c == 10 and not inside:
                if text[start:i] not in (b"", b"\r"):
                    ends.append(i)
                start = i + 1
            i += 1
    return ends, inside


def scan(text: bytes, cuts=()) -> tuple[list, tuple]:
    st, out, edges = disk._state(0), [], [0, *cuts, len(text)]
    for a, b in zip(edges, edges[1:]):
        out += disk._scan(text[a:b], a, st, True, text[b] if b < len(text) else 10).tolist()
    return out, (st["q"], st["nl"], st["byte"], st.get("esc", False))


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 6, pytest.param(7, marks=pytest.mark.full)])
def test_blocks_can_be_cut_anywhere(n):
    for letters in itertools.product(LETTERS, repeat=n):
        text = bytes(letters)
        whole, state = scan(text)
        ends, inside = one_by_one(text)
        assert whole == ends and state[0] == inside, text
        for cut in range(1, n):
            assert scan(text, [cut]) == (whole, state), (text, cut)
