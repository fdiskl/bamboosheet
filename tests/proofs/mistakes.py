"""Can the proofs fail? Plants one mistake at a time in a copy of the program and runs the proof that has to notice it.

    .venv/bin/python tests/proofs/mistakes.py [part of a proof's name]

Run it after a proof was changed or made faster. "MISSED" means that the proof does not see the mistake any more; "NOT PLANTED"
that the code has changed and the mistake needs another place, "HANGS" that with it a test did not come to an end in time.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# (file, code, code with the mistake, proof, "full" when only `--full` runs what notices it)
MISTAKES = [
    ("formula.py", "        return (a[0] - b[1], a[1] - b[0])", "        return (a[0] - b[0], a[1] - b[1])", "whole_numbers"),
    ("formula.py", '            node = ("bin", "**", node, self.unary())', '            node = ("bin", "**", node, self.power())', "formula_order"),
    ("codegen.py", "        text = json.dumps(str(value), ensure_ascii=False)", '''        text = '"' + str(value).replace('"', '\\\\"').replace("\\n", "\\\\n") + '"\'''', "text_is_only_text"),
    ("disk.py", '    st["byte"] = block[-1] if block else last', '    st["byte"] = 10', "line_index"),
    ("disk.py", "a[np.minimum(q + 1, len(a) - 1)], nxt)", "a[np.minimum(q + 1, len(a) - 1)], 10)", "line_index"),
    ("ops.py", "    apart = bool(nl and nr)", "    apart = False", "tables"),
    ("ops.py", """        args.append('kind="stable"')""", "        pass", "tables"),
    ("ops.py", '*(["dropna=False"] if holes else [])]', "]", "tables"),
    ("same.py", "        same = l == r\n", "        same = (l == r) | (l != l)\n", "same_values"),
    ("session.py", "        self._hist = (self._hist[: self._pos + 1] + [doc])[-KEEP_DOCS:]", "        self._hist = (self._hist + [doc])[-KEEP_DOCS:]", "undo"),
    ("server.py", "if origin is not None and origin.lower() not in", "if origin and origin.lower() not in", "access"),
    ("server.py", '(self.headers.get("Host") or "").lower() not in hosts', '(self.headers.get("Host") or "").lower().split(":")[0] not in {h.split(":")[0] for h in hosts}', "access"),
    ("ops.py", r'(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")', r'(?:,\d{2,3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")', "typed_numbers"),
    ("ops.py", "or _THOUSANDS.fullmatch(t)", "", "typed_numbers"),
    ("xlsxfast.py", '.replace("<", "&lt;")', "", "excel_writer"),
    ("xlsxfast.py", 'if not present.isdisjoint(_ERRORS) or "" in present:', 'if "" in present:', "excel_writer"),
    ("xlsxsave.py", "_EPOCH_DAYS = 25_569", "_EPOCH_DAYS = 25_568", "excel_writer"),
    ("charts.py", '"lambda v: v.sum(min_count=1)" if agg == "sum" and c.kind != "pie" else lit(agg)', "lit(agg)", "chart_numbers"),
    ("charts.py", "{'.dropna()' if c.kind == 'pie' else ''}\")  # a group of blanks", '")  # a group of blanks', "chart_numbers"),
    ("charts.py", 'asis = ", sort=False" if c.sort is None', 'asis = "" if c.sort is None', "chart_numbers"),
    ("charts.py", "data.div(data.sum(axis=1), axis=0)", "data.div(data.sum(axis=0), axis=1)", "chart_numbers"),
    ("charts.py", "1.96 * {stat('sem')}", "1.96 * {stat('std')}", "chart_numbers", "full"),
    ("charts.py", 'lines[-1] += f".nlargest({c.top})"', 'lines[-1] += f".head({c.top})"', "chart_numbers", "full"),
    ("reuse.py", "elif not all(pairs(name).same(c) for c in labels):", "elif not any(pairs(name).same(c) for c in labels):", "shortcuts"),
    ("reuse.py", "if not pairs(name).all:", "if False:", "shortcuts"),
    ("live.py", 'as_int = f"i{x.dtype.itemsize}"', "return np.flatnonzero(~((x == y) | (x != x) & (y != y)))", "shortcuts"),
    ("live.py", 'if name in ("isna", "notna") and not args:', 'if name in ("isna", "notna", "cumsum", "sum"):', "shortcuts"),
    ("loaders.py", "return any(float(v) != int(v) for v in whole)", "return False", "opening_files"),
    ("loaders.py", "if (zero & ~minus).any() and not (zero & minus).any():", "if False:", "opening_files"),
    ("loaders.py", "if codes or mixed:", "if codes:", "opening_excel"),
    ("disk.py", "closes = edge[before], edge[after]", "closes = edge[before], edge[before]", "big_files"),
    ("disk.py", "            if j < 0 or j > cuts:", "            if j < 0 or j >= cuts:", "big_files"),
    ("disk.py", "else 4 * len(text))", "else 64)", "search_big_files"),
    ("disk.py", "k * self.stride + rows", "k * self.stride + rows + (k > 1)", "search_big_files"),
    ("session.py", "if (j > after if step == 1 else j < after)", "if (j >= after if step == 1 else j < after)", "search_big_files"),
    ("ops.py", "or _inexact(series, skip):", ":", "typing_into_cells"),
    ("ops.py", "if n > 1 and small:", "if False:", "typing_into_cells"),
    ("ops.py", r'if re.fullmatch(r"[+-]?0\d+", t) or', "if", "typing_into_cells"),
    ("ops.py", 'items = [(i, None, f"{method}()") for i in having]', 'items = [(i, None, "ffill()") for i in having]', "fill_and_replace"),
    ("ops.py", '{lit(find)}, {lit(new)}, regex=False)"', '{lit(find)}, {lit(new)}, regex=True)"', "fill_and_replace"),
    ("ops.py", "if cast and _inexact(series, None):", "if False:", "fill_and_replace"),
]


LIMIT = 120  # seconds for the proof of one mistake


def run(args, folder):
    """What pytest wrote, or None when it was stopped after LIMIT seconds, together with every process it started."""
    p = subprocess.Popen(args, cwd=folder, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         start_new_session=True)
    try:
        return p.communicate(timeout=LIMIT)
    except subprocess.TimeoutExpired:
        return None
    finally:
        if p.poll() is None:  # out of time, or Ctrl+C: the group of its own would else go on
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()


def verdict(output):
    if output is None or "Timeout (0:" in output[0] + output[1]:  # stopped here, or one test by faulthandler_timeout (pyproject.toml)
        return "HANGS"
    out = output[0]
    return "caught" if " failed" in out and " error" not in out.splitlines()[-1] else "MISSED"  # an import error is no proof


def main(only=""):
    bad = 0
    with tempfile.TemporaryDirectory() as folder:
        for name in ("bamboosheet", "tests", "pyproject.toml"):
            (shutil.copytree if (ROOT / name).is_dir() else shutil.copy)(ROOT / name, Path(folder, name))
        for file, code, wrong, proof, *full in MISTAKES:
            if only not in proof:
                continue
            p = Path(folder, "bamboosheet", file)
            text, began = p.read_text(encoding="utf-8"), "NOT PLANTED"
            if text.count(code) == 1:
                p.write_text(text.replace(code, wrong), encoding="utf-8")
                args = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *(["--full"] if full else []), f"tests/proofs/test_{proof}.py"]
                began = verdict(run(args, folder))
                p.write_text(text, encoding="utf-8")
            bad += began != "caught"
            print(f"{began:11} {proof:18} {file}: {wrong.strip()[:80] or 'taken out: ' + code[:60]}", flush=True)
    return bad


if __name__ == "__main__":
    sys.exit(bool(main(*sys.argv[1:2])))
