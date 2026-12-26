"""HTTP front for a Session: static files plus `POST /api/<name>` with a JSON body.

The server runs code for whoever can call it, so it listens on 127.0.0.1 only, accepts only the Host names it was
reached by (this stops DNS rebinding), and wants a token on every API call. The page that carries the token is only
served at the secret address printed at the start, so other users of a shared computer cannot get it from the port.
"""

from __future__ import annotations

import hmac
import json
import os
import mimetypes
import secrets
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .codegen import OpError
from .session import Exists, Large, Session

STATIC = Path(__file__).parent / "static"
MAX_BODY = 256 << 20  # pasted blocks can be large
_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html",
          ".svg": "image/svg+xml", ".json": "application/json", ".map": "application/json", ".woff2": "font/woff2"}
_REQUIRED = object()
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_LOCKED = """<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>BambooSheet</title>
<body style="font:16px/1.5 system-ui,sans-serif;max-width:34em;margin:15vh auto;padding:0 1em">
<h1 style="font-size:1.3em">Open the full address</h1>
<p>bamboosheet is running here. To keep your data private it opens only from the full address, the one printed where you
started it. It looks like http://127.0.0.1:1234/open/&hellip;</p></body></html>"""


def _arg(body: dict, key: str, kind, default=_REQUIRED):
    """A typed field of the request body, or a sentence for the user."""
    v = body.get(key)
    if v is None:
        if default is _REQUIRED:
            raise OpError(f'The request is missing "{key}".')
        return default
    if not isinstance(v, kind) or (isinstance(v, bool) and (kind is int or (isinstance(kind, tuple) and int in kind))):
        raise OpError(f'"{key}" must be {"a number" if isinstance(kind, tuple) else kind.__name__}.')
    return v


def _known(result, body: dict):
    """A reply with the sheets of the state: a sheet whose `columns_key` the page already holds comes without `columns`."""
    known = body.get("known")
    if not isinstance(known, dict) or not isinstance(result, dict) or not isinstance(result.get("sheets"), list):
        return result
    sheets = [{k: v for k, v in sh.items() if k != "columns"} if isinstance(sh, dict) and sh.get("columns_key") is not None
              and known.get(sh.get("name")) == sh["columns_key"] else sh for sh in result["sheets"]]
    return {**result, "sheets": sheets}


def _cols(body: dict, key: str) -> list:
    v = _arg(body, key, list)
    if any(not isinstance(c, int) or isinstance(c, bool) for c in v):
        raise OpError(f'"{key}" must be a list of column positions.')
    return v


def routes(s: Session) -> dict:
    def sheet(b):
        return _arg(b, "sheet", str)

    def box(b):
        """sheet plus either the four edges of one range or `ranges`, a list of such boxes."""
        ranges = _arg(b, "ranges", list, None)
        if ranges is not None:
            if not ranges or not all(isinstance(r, dict) for r in ranges):
                raise OpError('"ranges" must be a list of {row0, row1, col0, col1}.')
            return sheet(b), 0, 0, 0, 0, ranges
        return (sheet(b), *(_arg(b, k, int) for k in ("row0", "row1", "col0", "col1")))

    def op(b):
        return _arg(b, "op", str), b.get("sheet"), _arg(b, "params", dict, {})

    def xlsx(b):
        return (_arg(b, "path", str), _arg(b, "overwrite", bool, False), _arg(b, "sheets", list, None), _arg(b, "charts", str, "excel"),
                _arg(b, "steps", bool, True), _arg(b, "summary", bool, False), _arg(b, "split", bool, False))

    def open_(b):
        return s.open(_arg(b, "path", str), _arg(b, "replace", bool, False), _arg(b, "columns", list, None),
                      _arg(b, "nrows", int, None), _arg(b, "force", bool, False), _arg(b, "split", bool, True), _arg(b, "options", dict, None), _arg(b, "ask", bool, False))

    return {
        "state": lambda b: s.state(),
        "op": lambda b: s.add_op(*op(b)),
        "freeze_columns": lambda b: s.add_op("freeze_columns", sheet(b), {"cols": _cols(b, "cols")}),
        "keep_formula_values": lambda b: s.keep_formula_values(b.get("sheet"), _arg(b, "cols", list, None)),
        "op_preview": lambda b: s.op_preview(*op(b), _arg(b, "result", bool, False), _arg(b, "before_step", int, None)),
        "columns": lambda b: s.columns(sheet(b), _arg(b, "before_step", int, None)),
        "formula": lambda b: s.formula(sheet(b), _arg(b, "text", str)),
        "functions": lambda b: s.functions(),
        "code": lambda b: s.add_code(_arg(b, "code", str)),
        "import_preview": lambda b: s.import_preview(_arg(b, "path", str), _arg(b, "options", dict, None)),
        "step_edit": lambda b: s.edit_step(_arg(b, "id", int), _arg(b, "code", str)),
        "step_update": lambda b: s.update_step(_arg(b, "id", int), _arg(b, "params", dict), _arg(b, "force", bool, False)),
        "replace_source_check": lambda b: s.replace_source_check(_arg(b, "id", int), _arg(b, "path", str), _arg(b, "force", bool, False)),
        "replace_source": lambda b: s.replace_source(_arg(b, "id", int), _arg(b, "path", str), _arg(b, "rename", dict, None), _arg(b, "force", bool, False), _arg(b, "sheet_name", str, None)),
        "refresh": lambda b: s.refresh(sheet(b)),
        "sample": lambda b: s.sample(_arg(b, "replace", bool, False)),
        "view_set": lambda b: s.view_set(sheet(b), b.get("view")),
        "set_format": lambda b: s.set_format(sheet(b), _arg(b, "cols", list), b.get("format")),
        "examples": lambda b: s.examples(sheet(b), _arg(b, "col", int), _arg(b, "examples", list, None), _arg(b, "start", int, None), _arg(b, "count", int, None)),
        "cell": lambda b: s.cell(sheet(b), _arg(b, "row", int), _arg(b, "col", int)),
        "find": lambda b: s.find(sheet(b), _arg(b, "text", str), _arg(b, "row", int, None), _arg(b, "col", int, None), _arg(b, "dir", int, 1)),
        "chart_export": lambda b: s.export_chart(_arg(b, "id", int, None), _arg(b, "format", str, "png"), _arg(b, "theme", str, "light"),
                                                 _arg(b, "size", dict, None), _arg(b, "params", dict, None), bool(b.get("preview"))),
        "step_delete": lambda b: s.delete_step(_arg(b, "id", int)),
        "step_split": lambda b: s.step_split(_arg(b, "id", int), _arg(b, "at", int, None)),
        "step_join": lambda b: s.step_join(_arg(b, "id", int)),
        "goto": lambda b: s.goto(_arg(b, "to", int)),
        "step_move": lambda b: s.step_move(_arg(b, "id", int), _arg(b, "to", int)),
        "step_off": lambda b: s.step_off(_arg(b, "id", int), _arg(b, "off", bool)),
        "chart_add": lambda b: s.add_chart(_arg(b, "params", dict)),
        "chart_preview": lambda b: s.preview_chart(_arg(b, "params", dict), _arg(b, "theme", str, "light")),
        "chart_update": lambda b: s.update_chart(_arg(b, "id", int), _arg(b, "params", dict)),
        "chart_edit": lambda b: s.edit_chart(_arg(b, "id", int), _arg(b, "code", str)),
        "chart_delete": lambda b: s.delete_chart(_arg(b, "id", int)),
        "chart_render": lambda b: s.render_chart(_arg(b, "id", int), _arg(b, "theme", str, "light")),
        "stop": lambda b: s.stop(),
        "unique": lambda b: s.unique(sheet(b), _arg(b, "col", int), _arg(b, "search", str, None), _arg(b, "limit", int, 500), _arg(b, "before_step", int, None)),
        "complete": lambda b: s.complete(_arg(b, "code", str), _arg(b, "pos", int, len(b.get("code") or ""))),
        "recover": lambda b: s.recover(),
        "undo": lambda b: s.undo(),
        "redo": lambda b: s.redo(),
        "rows": lambda b: s.rows(sheet(b), _arg(b, "start", int, 0), _arg(b, "count", int, 200), _arg(b, "c0", int, None), _arg(b, "c1", int, None)),
        "columns_table": lambda b: s.columns_table(sheet(b), _arg(b, "sort", str, None), _arg(b, "desc", bool, False), _arg(b, "search", str, None),
                                                   _arg(b, "kind", str, None), _arg(b, "offset", int, 0), _arg(b, "limit", int, 50)),
        "columns_rule": lambda b: s.columns_rule(sheet(b), _arg(b, "rule", str), _arg(b, "share", (int, float), 0.995), _arg(b, "blank", (int, float), 0.5),
                                                 _arg(b, "corr", (int, float), 0.98)),
        "suggestions": lambda b: s.suggestions(sheet(b), _arg(b, "dismissed", list, None)),
        "similar_values": lambda b: s.similar_values(sheet(b), _arg(b, "col", int)),
        "row_axis": lambda b: s.row_axis(sheet(b), _arg(b, "rows", list, None), _arg(b, "part", str, None)),
        "set_x_row": lambda b: s.set_x_row(sheet(b), _arg(b, "row", int, None)),
        "load_more": lambda b: s.load_more(sheet(b), _arg(b, "rows", dict, None), _arg(b, "columns", list, None), _arg(b, "all", bool, False),
                                           _arg(b, "keep_rows", int, None), _arg(b, "estimate", bool, False), _arg(b, "force", bool, False)),
        "disk_find": lambda b: s.disk_find(sheet(b), _arg(b, "text", str), _arg(b, "from_row", int, None), _arg(b, "col", int, None), _arg(b, "dir", int, 1)),
        "disk": lambda b: s.disk(sheet(b)),
        "disk_rows": lambda b: s.disk_rows(sheet(b), _arg(b, "start", int, 0), _arg(b, "stop", int), _arg(b, "c0", int, None), _arg(b, "c1", int, None)),
        "profile": lambda b: s.profile(sheet(b), _cols(b, "cols"), _arg(b, "before_step", int, None)),
        "join_check": lambda b: (lambda p: s.join_check(b.get("sheet") or p.get("sheet"), p))(_arg(b, "params", dict)),
        "overview": lambda b: s.overview(sheet(b)),
        "stats": lambda b: s.stats(*box(b)),
        "copy": lambda b: s.copy(*box(b)),
        "ls": lambda b: s.ls(_arg(b, "path", str, None)),
        "open": open_,
        "save_data": lambda b: s.save_data(sheet(b), _arg(b, "path", str), _arg(b, "overwrite", bool, False), _arg(b, "options", dict, None), _arg(b, "confirm_part", bool, False)),
        "export_xlsx": lambda b: s.export_xlsx(*xlsx(b)),
        "export_xlsx_check": lambda b: s.export_xlsx_check(*xlsx(b)),
        "script": lambda b: s.export(_arg(b, "format", str, "py")),
        "open_editor": lambda b: s.open_editor(),
        "editor_check": lambda b: s.editor_check(),
        "editor_reload": lambda b: s.editor_reload(),
        "save_script": lambda b: s.save_script(_arg(b, "path", str), _arg(b, "overwrite", bool, False), _arg(b, "with_data", bool, False)),
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # headers and body are separate writes; Nagle plus delayed ACK would add 40 ms to every reply
    server: "AppServer"

    def log_message(self, *args):
        pass

    # -- replies

    def _send(self, code: int, body: bytes, ctype: str, close: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")  # the address of the page is a secret
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("X-Frame-Options", "DENY")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj, close: bool = False):
        try:
            body = json.dumps(obj, allow_nan=False, ensure_ascii=False).encode()
        except (ValueError, TypeError) as e:  # a value that is not strict JSON must never reach the browser
            print(f"bamboosheet: response is not valid JSON: {e}", file=sys.stderr)
            code, body = 500, json.dumps({"error": f"Internal error: {e}"}).encode()
        self._send(code, body, "application/json; charset=utf-8", close)

    def _fail(self, code: int, message: str, **extra):
        self._json(code, {"error": message, **extra}, close=True)

    # -- checks

    def _allowed(self) -> bool:
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if (self.headers.get("Host") or "").lower() not in hosts:
            self._fail(403, "Unknown host. Open the address printed when bamboosheet started.")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin.lower() not in {f"http://{h}" for h in hosts}:
            self._fail(403, "Requests from other sites are not allowed.")
            return False
        return True

    def _token_ok(self) -> bool:
        sent = (self.headers.get("X-Token") or "").encode("utf-8", "replace")
        return hmac.compare_digest(sent, self.server.token.encode())

    # -- verbs

    def do_GET(self):
        if not self._allowed():
            return
        path = unquote(urlsplit(self.path).path)
        if path == "/":
            return self._send(403, _LOCKED.encode(), "text/html; charset=utf-8")
        if path.startswith("/open/"):
            if not hmac.compare_digest(path[len("/open/"):].encode("utf-8", "replace"), self.server.token.encode()):
                return self._send(403, _LOCKED.encode(), "text/html; charset=utf-8")
            page = STATIC / "index.html"
            if not page.is_file():
                return self._fail(404, "The page is missing from this installation.")
            html = page.read_text(encoding="utf-8").replace("{{TOKEN}}", self.server.token)
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if path.startswith("/static/") and "\0" not in path:
            root = STATIC.resolve()
            target = (root / path[len("/static/"):]).resolve()
            if target.is_file() and target.is_relative_to(root):
                ctype = _TYPES.get(target.suffix.lower()) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith(("json", "xml")):
                    ctype += "; charset=utf-8"
                return self._send(200, target.read_bytes(), ctype)
        self._fail(404, "Not found.")

    def do_POST(self):
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            return self._fail(404, "Not found.")
        if not self._token_ok():
            return self._fail(403, "Missing or wrong token. Reload the page.")
        if self.headers.get("Transfer-Encoding"):
            return self._fail(400, "Transfer-Encoding is not supported.")
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._fail(400, "Bad Content-Length.")
        if not 0 <= size <= MAX_BODY:
            return self._fail(413, "The request is too large.")
        raw = self.rfile.read(size)
        if len(raw) != size:
            return self._fail(400, "Incomplete request body.")
        name = path[len("/api/"):]
        handler = self.server.routes.get(name)
        if handler is None and name != "upload":
            return self._json(404, {"error": "Unknown call."})
        try:
            if name == "upload":  # the body is the file itself
                filename = unquote(self.headers.get("X-Filename") or "")
                handler = lambda _: self.server.session.upload(filename, raw, self.headers.get("X-Replace") == "1", self.headers.get("X-Ask") == "1")  # noqa: E731
                body = {}
            else:
                body = json.loads(raw) if raw.strip() else {}
                if not isinstance(body, dict):
                    raise ValueError
        except ValueError:
            return self._json(400, {"error": "The request body must be a JSON object."})
        try:
            result = _known(handler(body), body)
        except Exists as e:
            return self._json(409, {"error": str(e), "exists": True})
        except Large as e:
            return self._json(409, {"error": str(e), **e.extra})
        except OpError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            traceback.print_exc()
            return self._json(500, {"error": f"Internal error: {type(e).__name__}: {e}"})
        self._json(200, result)

    def _method_not_allowed(self):
        self._fail(405, "Method not allowed.")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _method_not_allowed


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows SO_REUSEADDR would let another program take the same port

    def __init__(self, session: Session, port: int = 0, token: str | None = None):
        super().__init__(("127.0.0.1", port), Handler)
        self.session = session
        self.token = token or secrets.token_urlsafe(24)
        self.routes = routes(session)
        self.url = f"http://127.0.0.1:{self.server_address[1]}/open/{self.token}"
        self._serving = False

    def run(self):
        self._serving = True
        try:
            self.serve_forever(poll_interval=0.05)
        finally:
            self._serving = False

    def start(self) -> "AppServer":
        self._serving = True
        threading.Thread(target=self.run, daemon=True, name="bamboosheet-http").start()
        return self

    def stop(self):
        if self._serving:  # shutdown() would wait forever on a server that never ran
            self.shutdown()
        self.server_close()


def make_server(session: Session, port: int = 0, token: str | None = None) -> AppServer:
    """Bind (port 0 = any free port) and attach to the session; call serve_forever() or start()."""
    server = AppServer(session, port, token)
    session.server, session.url = server, server.url
    return server
