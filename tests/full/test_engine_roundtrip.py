"""Random work on random sheets, saved as a notebook and as a recovered session: both must give the same sheets back.

The fuzzers only save plain scripts. The work runs in its own process (tests/fuzz/run.py changes the environment).
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

FUZZ = Path(__file__).resolve().parent.parent / "fuzz"


@pytest.mark.parametrize("seed", [1, 41])
def test_notebook_round_trip_of_random_work(tmp_path, seed):
    env = {**os.environ, "BS_FUZZ_DIR": str(tmp_path), "MPLBACKEND": "Agg"}
    r = subprocess.run([sys.executable, __file__, str(seed), "40"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-6000:] + r.stderr[-3000:]


def work(seed: int, folder: Path) -> str | None:
    import random

    rng = random.Random(f"nb{seed}")
    folder.mkdir()
    s = run.Session(cwd=folder, autosave=False)
    for name in ["t", "u2"][: rng.choice([1, 2])]:
        s.open(str(folder / run.save_sheet(run.rnd_sheet(rng), folder, name)))
    for _ in range(rng.randint(3, 8)):
        frames = s.frames()
        op = run.gen_op(rng, frames, rng.choice(list(frames))) if frames else None
        if op:
            try:
                s.add_op(*op)
            except run.OpError:
                pass
    s.save_script(str(folder / "saved.ipynb"))
    again = run.Session(cwd=folder, autosave=False)
    again.load_script(folder / "saved.ipynb")
    return run.diff_frames(again.frames(), s.frames(), "notebook reopened:")


if __name__ == "__main__":
    sys.path.insert(0, str(FUZZ))
    import run

    first, count = int(sys.argv[1]), int(sys.argv[2])
    failed = 0
    for seed in range(first, first + count):
        problem = work(seed, Path.cwd() / f"c{seed}")
        if problem:
            failed += 1
            print(f"seed {seed}: {problem}")
    sys.exit(1 if failed else 0)
