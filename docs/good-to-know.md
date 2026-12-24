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
.venv/bin/pytest
```

The browser tests need Chrome and are skipped without it. The page is plain JavaScript in `bamboosheet/static`, with no build step.
