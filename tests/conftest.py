"""Two suites: `pytest` runs the main one, `pytest --full` adds everything marked `full` (and all of tests/full/).

No test may take the computer down: a process that asks for more than LIMIT gets a MemoryError and fails alone, the tests
run on half of the cores (change with `-n`), and at a lower priority than the rest of the computer."""
import os
import resource
from pathlib import Path

import pytest

LIMIT = 8 << 30
soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
if hard == resource.RLIM_INFINITY or hard > LIMIT:
    resource.setrlimit(resource.RLIMIT_DATA, (LIMIT, hard))

# Set before numpy is imported; the workers and the browsers they start inherit both.
for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(var, "1")
if "PYTEST_XDIST_WORKER" in os.environ:
    os.nice(10)

FULL_DIR = Path(__file__).parent / "full"


def pytest_addoption(parser):
    parser.addoption("--full", action="store_true", help="run the full suite, not only the main one")


def pytest_configure(config):
    os.environ["PROOFS_FULL"] = "1" if config.getoption("--full") else "0"  # read by tests/proofs/small.py, in the workers too


def pytest_xdist_auto_num_workers(config):
    if os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"):
        return None
    return max(1, len(os.sched_getaffinity(0)) // 2) if hasattr(os, "sched_getaffinity") else max(1, (os.cpu_count() or 2) // 2)


def pytest_collection_modifyitems(config, items):
    for item in items:
        if FULL_DIR in item.path.parents:
            item.add_marker(pytest.mark.full)
    # Full tests also run when asked for by name: file.py::test, a path inside tests/full, or -m.
    named = any("::" in a or Path(config.invocation_params.dir, a).resolve().is_relative_to(FULL_DIR) for a in config.args)
    if config.getoption("--full") or config.getoption("-m") or named:
        return
    keep, drop = [], []
    for item in items:
        (drop if item.get_closest_marker("full") else keep).append(item)
    items[:] = keep
    config.hook.pytest_deselected(items=drop)
