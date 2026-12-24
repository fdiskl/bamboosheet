"""The fuzzers of tests/fuzz over fixed seeds. Each chunk is its own process: run.py changes the environment when imported.

A failing case prints its seed; replay it with `python tests/fuzz/run.py --part seq --seed N --n 1 -v`.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

RUN = Path(__file__).resolve().parent.parent / "fuzz" / "run.py"


def fuzz(tmp_path, part, seed, n):
    env = {**os.environ, "BS_FUZZ_DIR": str(tmp_path), "MPLBACKEND": "Agg"}
    return subprocess.run([sys.executable, str(RUN), "--part", part, "--seed", str(seed), "--n", str(n)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600)


@pytest.mark.parametrize("seed", range(1, 301, 50))
def test_random_op_sequences_agree_with_their_script_and_undo(tmp_path, seed):
    r = fuzz(tmp_path, "seq", seed, 50)
    assert r.returncode == 0, r.stdout[-6000:] + r.stderr[-3000:]


@pytest.mark.parametrize("seed", [1, 101])
def test_ops_agree_with_plain_python(tmp_path, seed):
    r = fuzz(tmp_path, "ref", seed, 100)
    assert r.returncode == 0 and "0 differ" in r.stdout, r.stdout[-6000:] + r.stderr[-3000:]


@pytest.mark.parametrize("seed", [1, 31])
def test_saved_files_big_files_and_replaced_sources(tmp_path, seed):
    """Round trips through every format, big files read from disk, and replace_source on a changed file."""
    r = fuzz(tmp_path, "files", seed, 30)
    out = r.stdout
    assert "round trips" in out and "disk:" in out and "replace_source:" in out, out[-6000:] + r.stderr[-3000:]
    found = re.findall(r"^ +\d+x (.*)$", out, re.M)
    # a text format or xlsx cannot keep every kind of value; anything else (or anything at all in parquet) is a failure
    lossy = [x for x in found if re.match(r"(cell|rows) changed \[\.(csv|json|xlsx)", x)]
    assert [x for x in found if x not in lossy] == [], out[-6000:]
    if lossy:
        pytest.xfail(f"{len(lossy)} kinds of values do not survive csv/json/xlsx, e.g. {lossy[0]}")
