"""EVERY CASE: whatever a file or a column is called, the name made from it works in the script and is never used twice."""

import builtins
import itertools
import keyword
import sys

from bamboosheet.codegen import ident, unique_name


def test_every_character_gives_a_name_that_works():
    """In front, at the end and alone. The name has to be the one Python itself remembers: it writes some letters in another way."""
    bad = []
    for i in range(sys.maxunicode + 1):
        c = chr(i)
        for text in (c, "a" + c, c + "a"):
            name = ident(text)
            if name.isascii() and name.isidentifier() and not keyword.iskeyword(name):
                continue  # such a name stays as it is
            ns = {}
            try:
                exec(f"{name} = 1", ns)
            except SyntaxError:
                bad.append((hex(i), name, "is no name"))
                continue
            if name not in ns:
                bad.append((hex(i), name, "is remembered as " + str([n for n in ns if n != "__builtins__"])))
    assert not bad, (len(bad), bad[:10])


def test_no_name_hides_one_that_the_script_needs():
    for word in [*keyword.kwlist, *dir(builtins), "pd", "np", "plt", "fig", "ax"]:
        for text in (word, f" {word}", f"{word}!", f"-{word}-"):
            name = ident(text)
            assert name.isidentifier() and not keyword.iskeyword(name) and name not in dir(builtins) and name not in ("pd", "np", "plt", "fig", "ax"), text


def test_a_name_is_never_used_twice():
    """With every choice of names that are there already."""
    names = ["a", "a_2", "a_3", "a_2_2", "A", "sheet", "sheet_2"]
    for n in range(len(names) + 1):
        for taken in itertools.combinations(names, n):
            for text in ("a", "a_2", "a 2", "", "!"):
                name = unique_name(text, taken)
                assert name not in taken and name.isidentifier()
                assert name == ident(text) or ident(text) in taken  # it is changed only when it has to be
