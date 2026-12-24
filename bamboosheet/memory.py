"""How much memory is free, and how much data a set of namespaces really holds."""

from __future__ import annotations

import os
import re
import subprocess
import sys

import numpy as np
import pandas as pd


def _vm_stat(text: str) -> int | None:
    """Free memory from the output of macOS `vm_stat`: the pages that are free or that the system gives up when asked."""
    size = re.search(r"page size of (\d+) bytes", text)
    pages = dict(re.findall(r"^Pages ([a-z ]+):\s+(\d+)\.", text, re.M))
    if not size or "free" not in pages:
        return None
    return int(size[1]) * sum(int(pages.get(k, 0)) for k in ("free", "inactive", "speculative", "purgeable"))


def available() -> int | None:
    """Bytes the system could still give to this process, or None when it cannot be told."""
    try:
        with open("/proc/meminfo", "rb") as f:
            for line in f:
                if line.startswith(b"MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("ptotal", ctypes.c_ulonglong), ("pavail", ctypes.c_ulonglong),
                            ("vtotal", ctypes.c_ulonglong), ("vavail", ctypes.c_ulonglong), ("ext", ctypes.c_ulonglong)]

            st = Status()
            st.length = ctypes.sizeof(st)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return int(st.avail)
            return None
        if sys.platform == "darwin":  # sysconf has no figure for this on a Mac
            return _vm_stat(subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=2).stdout)
        pages, size = os.sysconf("SC_AVPHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
        return int(pages * size) if pages > 0 and size > 0 else None
    except (AttributeError, ValueError, OSError, subprocess.SubprocessError):
        return None


def _root(a):
    while isinstance(getattr(a, "base", None), np.ndarray):
        a = a.base
    return a


def _buffers(values):
    """(key, bytes) for each piece of memory behind one block or column."""
    if isinstance(values, np.ndarray):
        root = _root(values)
        yield ("np", root.__array_interface__["data"][0], root.nbytes), root.nbytes
        return
    arrow = getattr(values, "_pa_array", None)
    if arrow is not None:
        for chunk in arrow.chunks:
            for buf in chunk.buffers():
                if buf is not None:
                    yield ("pa", buf.address, buf.size), buf.size
        return
    for name in ("_ndarray", "_data", "_mask", "_codes"):
        inner = getattr(values, name, None)
        if isinstance(inner, np.ndarray):
            yield from _buffers(inner)
    yield ("obj", id(values)), 0


def pieces(ns: dict) -> list:
    """[(key, bytes)] for every piece of memory the frames of one namespace stand on. Two namespaces that share data share keys."""
    out = []
    for v in ns.values():
        if not isinstance(v, pd.DataFrame):
            continue
        try:
            for blk in v._mgr.blocks:
                out.extend(_buffers(blk.values))
            out.extend((("idx", id(ax)), ax.memory_usage(deep=False)) for ax in (v.index, v.columns))
        except Exception:  # an odd frame: count it at its plain size rather than fail
            out.append((("frame", id(v)), int(v.memory_usage(deep=False).sum())))
    return out


def footprint(namespaces, seen: set | None = None) -> int:
    """Bytes held by the frames of these namespaces, counting a buffer shared by several of them once."""
    seen = set() if seen is None else seen
    total = 0
    for ns in namespaces:
        for key, size in pieces(ns):
            if key not in seen:
                seen.add(key)
                total += size
    return total
