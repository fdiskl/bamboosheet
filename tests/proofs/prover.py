"""Runs real Python code on unknown whole numbers and lets Z3 (a theorem prover) look for numbers that break a claim.

`Int` stands for ANY whole number. Where the code asks `if a <= b`, both answers are followed, each with what it says about
the numbers. So `every_path(run)` meets every way through the code, and `prove` then asks Z3 for a counterexample on that way.
When there is none, the claim holds for all numbers, not only for the ones somebody thought of.
"""

from __future__ import annotations

import z3


def _z(v):
    return v.z if isinstance(v, Int) else v


# Products of two unknowns are hard for a prover, so they stand as "some number times(a, b)" of which only what is stated with
# `times_facts` is known. What is proved from the facts alone holds for the real product, which has them (test_whole_numbers.py).
times = z3.Function("times", z3.IntSort(), z3.IntSort(), z3.IntSort())


class Int:
    """An unknown whole number. It works in ordinary code: + - * give new unknowns, comparisons split the run in two."""

    def __init__(self, z, path):
        self.z, self.path = z, path

    def _new(self, z):
        return Int(z, self.path)

    def __add__(self, o): return self._new(self.z + _z(o))
    def __radd__(self, o): return self._new(_z(o) + self.z)
    def __sub__(self, o): return self._new(self.z - _z(o))
    def __rsub__(self, o): return self._new(_z(o) - self.z)
    def __mul__(self, o): return self._new(times(self.z, _z(o)))
    def __rmul__(self, o): return self._new(times(_z(o), self.z))
    def __neg__(self): return self._new(-self.z)
    def __lt__(self, o): return self.path.ask(self.z < _z(o))
    def __le__(self, o): return self.path.ask(self.z <= _z(o))
    def __gt__(self, o): return self.path.ask(self.z > _z(o))
    def __ge__(self, o): return self.path.ask(self.z >= _z(o))
    def __eq__(self, o): return self.path.ask(self.z == _z(o))
    def __ne__(self, o): return self.path.ask(self.z != _z(o))
    __hash__ = None

    def __bool__(self): return self != 0

    def __index__(self):  # the code needs the number itself: this way of proving cannot follow it, and must not guess
        raise TypeError("the code turned an unknown number into a real one")


class Path:
    """One way through the code: the answers given so far, and what they say about the unknown numbers."""

    def __init__(self, answers: list[bool]):
        self.answers, self.asked = answers, 0
        self.solver = z3.Solver()
        self.solver.set("timeout", 30_000)

    def int(self, name: str) -> Int:
        return Int(z3.Int(name), self)

    def assume(self, *facts):
        self.solver.add(*[_z(f) for f in facts])

    def ask(self, question) -> bool:
        if self.asked == len(self.answers):  # a new question: a "yes" that cannot be is not followed ("unknown" is)
            self.answers.append(self.solver.check(question) != z3.unsat)
        answer = self.answers[self.asked]
        self.asked += 1
        self.solver.add(question if answer else z3.Not(question))
        return answer

    def possible(self) -> bool:
        return self.solver.check() != z3.unsat  # "unknown" counts as possible: nothing is skipped by mistake

    def prove(self, claim, what: str):
        self.solver.push()
        self.solver.add(z3.Not(claim))
        found = self.solver.check()
        example = self.solver.model() if found == z3.sat else None
        self.solver.pop()
        assert found != z3.sat, f"{what} is false for {example}"
        assert found == z3.unsat, f"{what}: the prover could not decide"


def every_path(run) -> int:
    """Calls run(path) once for every way through the code it calls. Returns how many ways are possible."""
    answers, ways = [], 0
    while True:
        path = Path(list(answers))
        ways += bool(run(path))
        answers = path.answers[: path.asked]
        while answers and not answers[-1]:
            answers.pop()
        if not answers:
            return ways
        answers[-1] = False
