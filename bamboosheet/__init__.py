"""bamboosheet: a spreadsheet for pandas where every action is written down as code."""

from __future__ import annotations

import sys

__version__ = "0.1.0"
__all__ = ["show", "__version__"]


def _caller_name(df, depth: int = 2):
    """The variable the caller holds `df` in, when there is an obvious one."""
    frame = sys._getframe(depth)
    for scope in (frame.f_locals, frame.f_globals):
        for key, value in list(scope.items()):
            if value is df and key.isidentifier() and not key.startswith("_"):
                return key
    return None


def _in_notebook() -> bool:
    try:
        return type(sys.modules["IPython"].get_ipython()).__name__ == "ZMQInteractiveShell"
    except (KeyError, AttributeError):
        return False


def show(df=None, *, name=None, block=True, port=0, open_browser=True, **frames):
    """Open DataFrames in the browser. Returns the session; `session["df"]` is the current state of a sheet.

    In a Jupyter kernel this never blocks (the kernel would hang), whatever `block` says.
    The frames you pass are not changed: the app works on lazy copies.
    """
    import pandas as pd

    from .codegen import ident, unique_name
    from .server import make_server
    from .session import Session

    given = []
    if df is not None:
        given.append((name or _caller_name(df) or "df", df))
    given.extend(frames.items())
    if not given:
        raise ValueError("Pass at least one DataFrame, e.g. bamboosheet.show(df).")
    session, used = Session(), []
    for key, value in given:
        if isinstance(value, pd.Series):
            value = value.to_frame()
        if not isinstance(value, pd.DataFrame):
            raise TypeError(f"{key} is a {type(value).__name__}; show() takes DataFrames.")
        used.append((unique_name(key, [u for u, _ in used]), value))
    session.add_frames(dict(used))
    session.forget_history()
    server = make_server(session, port)
    print(f"BambooSheet is running at {server.url}", flush=True)
    if open_browser:
        import webbrowser

        try:
            webbrowser.open(server.url)
        except Exception:
            pass
    if block and not _in_notebook():
        try:
            server.run()
        except KeyboardInterrupt:
            pass
        finally:
            session.close()
    else:
        server.start()
    return session
