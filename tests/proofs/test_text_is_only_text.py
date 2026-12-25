"""EVERY CASE: a text from a file (a name, a cell) stays a text in the code. It can never end its quotes and become code.

`lit` writes a text one character at a time, so it is enough to look at every character there is (1,114,112 of them), and to
see that what a character becomes does not depend on the ones around it.
"""

import ast
import itertools
import sys

import numpy as np
import pandas as pd

from bamboosheet import formula
from bamboosheet.codegen import lit

EVERY = [chr(i) for i in range(sys.maxunicode + 1)]
BODY = [lit(c)[1:-1] for c in EVERY]
# one or more of every sort of character that could matter to a quoted text
TRICKY = ['"', "'", "\\", "\n", "\r", "\t", "\0", "{", "}", "#", "n", "u", "x", "N", "0", "é", " ", "\x85", "\x7f", "\ud83d", "\ude00", "😀"]


def test_every_character_comes_back_and_none_can_end_the_text():
    for c, body in zip(EVERY, BODY):
        # only these three can end a text or change what follows
        assert body == c or body[0] == "\\", repr(c)
        assert not {"\n", "\r", "\0"} & set(body), repr(c)
        assert body != '"' and body != "\\", repr(c)
    for k in range(0, len(EVERY), 4096):
        part = "".join(EVERY[k:k + 4096])
        code = lit(part)
        code.encode("utf-8")  # it can be written to a script
        assert ast.literal_eval(code) == part


def test_a_character_is_written_the_same_whatever_stands_beside_it():
    for n in (2, 3):
        for text in itertools.product(TRICKY, repeat=n):
            assert lit("".join(text)) == '"' + "".join(BODY[ord(c)] for c in text) + '"'
            assert ast.literal_eval(lit("".join(text))) == "".join(text)


def test_every_character_works_in_the_text_of_a_formula_and_in_a_column_name():
    df = pd.DataFrame({"a": [1]})
    usable = [c for c in EVERY if not "\ud800" <= c <= "\udfff"]
    for k in range(0, len(usable), 4096):
        part = "".join(usable[k:k + 4096])
        code = formula.translate('="' + part.replace('"', '""') + '"', df, "t")
        assert ast.literal_eval(code) == part
    for c in [*(c for c in TRICKY if c in usable), "[", "]", "[]", "]["]:
        name = f"p{c}q"
        t = pd.DataFrame({name: [7]})
        assert eval(formula.Emitter(t, "t").column(name, True).code, {"t": t}).tolist() == [7], name
        if "[" not in c:
            code = formula.translate("=[" + name.replace("]", "]]") + "]", t, "t")
            assert eval(code, {"pd": pd, "np": np, "t": t}).tolist() == [7], name
