"""Command line: bamboosheet [files or script.py ...] [--port N] [--no-browser]"""

from __future__ import annotations

import argparse
import sys
import webbrowser

from .codegen import OpError


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bamboosheet", description="A spreadsheet for pandas that writes the code for you.")
    ap.add_argument("files", nargs="*", help="data files (csv, xlsx, json, parquet...) or a script saved by bamboosheet")
    ap.add_argument("--port", type=int, default=0, help="port to listen on (default: any free port)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    args = ap.parse_args(argv)

    from .server import make_server
    from .session import Session

    session = Session()
    status = 0
    for i, f in enumerate(args.files):
        try:
            session.open(f, replace_doc=(i == 0))
        except OpError as e:
            print(f"bamboosheet: {e}", file=sys.stderr)
            status = 2
    session.forget_history()
    try:
        server = make_server(session, args.port)
    except (OSError, OverflowError) as e:
        session.close()
        print(f"bamboosheet: cannot listen on port {args.port}: {getattr(e, 'strerror', None) or e}", file=sys.stderr)
        return 1
    print(f"BambooSheet is running at {server.url}  (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        try:
            webbrowser.open(server.url)
        except Exception:
            pass
    try:
        server.run()
    except KeyboardInterrupt:
        print()
    finally:
        session.close()
    return status


if __name__ == "__main__":
    sys.exit(main())
