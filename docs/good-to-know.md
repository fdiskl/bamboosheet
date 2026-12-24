# Good to know

- This is a first version, 0.1. It was developed and tested on Linux with Chrome. Windows, macOS and other browsers should work but have not been tried. [Report what breaks](https://github.com/fdiskl/bamboosheet/issues).
- Your data stays on your computer. There is no account.
- Opening a script or notebook runs its code. Only open ones you trust.
- It needs pandas 3 or newer. If you have projects on an older pandas, install BambooSheet in its own environment.

# Working on the code

```sh
git clone https://github.com/fdiskl/bamboosheet
cd bamboosheet
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest          # the main tests, about a minute
.venv/bin/pytest --full   # everything, with edge cases and fuzzing, a few minutes
```

The tests run on half of the processor cores; `-n 8` sets another number and `-n0` runs them one by one. Mark a slow or rare test with `@pytest.mark.full`, or put it in `tests/full/`.

The most important promises (no number wraps around, undo brings everything back, the script makes the sheet you see) are not tested with examples but checked for every case, some of them with a theorem prover. [How that works and how to add one](../tests/proofs/README.md).

The browser tests need Chrome and are skipped without it. The page is plain JavaScript in `bamboosheet/static`, with no build step.
