"""The HTTP layer, over real sockets on an ephemeral port."""

import base64
import http.client
import json
import socket
import sys
import time
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from bamboosheet import server as srv
from bamboosheet.codegen import Generated, OpError
from bamboosheet.server import make_server
from bamboosheet.session import Session

SALES = Path(__file__).resolve().parent.parent / "examples" / "sales.csv"


def _no_constants(name):
    raise ValueError(f"not strict JSON: {name}")


class Client:
    def __init__(self, server):
        self.server, self.port, self.token = server, server.server_address[1], server.token
        self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)

    def raw(self, method, path, body=None, headers=None, host="default"):
        h = {"Host": f"127.0.0.1:{self.port}"} if host == "default" else ({} if host is None else {"Host": host})
        h.update(headers or {})
        data = body.encode() if isinstance(body, str) else body
        self.conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            self.conn.putheader(k, v)
        if data is not None:
            self.conn.putheader("Content-Length", str(len(data)))
        self.conn.endheaders(data)
        r = self.conn.getresponse()
        return r.status, r.read(), r

    def api(self, name, body=None, token="default", **kw):
        headers = {} if token is None else {"X-Token": self.token if token == "default" else token}
        headers.update(kw.pop("headers", {}))
        data = json.dumps(body if body is not None else {}) if not isinstance(body, (str, bytes)) else body
        status, raw, resp = self.raw("POST", f"/api/{name}", data, headers, **kw)
        return status, json.loads(raw, parse_constant=_no_constants), resp

    def ok(self, name, body=None):
        status, out, _ = self.api(name, body)
        assert status == 200, out
        return out


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


@pytest.fixture
def static(tmp_path, monkeypatch):
    root = tmp_path / "static"
    root.mkdir()
    (root / "index.html").write_text("<html><meta name=token content={{TOKEN}}></html>")
    (root / "app.js").write_text("export const x = 1")
    (root / "style.css").write_text("a{}")
    (root / "icon.svg").write_text("<svg/>")
    (root / "sub").mkdir()
    (root / "sub" / "m.mjs").write_text("1")
    (tmp_path / "secret.txt").write_text("secret")
    (root / "link").symlink_to(tmp_path / "secret.txt")
    monkeypatch.setattr(srv, "STATIC", root)
    return root


@pytest.fixture
def stub_ops(monkeypatch):
    ops = types.ModuleType("bamboosheet.ops")
    ops.build = lambda op, sheet, params, frames: (
        Generated("Sort", f'{sheet} = {sheet}.sort_values("a")', select=sheet) if op == "sort" else (_ for _ in ()).throw(OpError("nope"))
    )
    formula = types.ModuleType("bamboosheet.formula")
    formula.translate = lambda text, df, name, frames=None, **kw: f'{name}["a"] * 2'
    formula.FUNCTIONS = [{"name": "ABS", "args": "x", "help": "absolute value"}]
    monkeypatch.setitem(sys.modules, "bamboosheet.ops", ops)
    monkeypatch.setitem(sys.modules, "bamboosheet.formula", formula)


@pytest.fixture
def cl(static, stub_ops, tmp_path):
    s = Session(cwd=tmp_path)
    s.add_code('sales = pd.DataFrame({"a": [3, 1, np.nan], "b": ["x", None, "z"], "c": [np.inf, 1.5, -np.inf]})')
    server = make_server(s).start()
    c = Client(server)
    yield c
    c.conn.close()
    s.close()


# ------------------------------------------------------------------ pages and static files


def test_binds_to_loopback_only(cl):
    assert cl.server.server_address[0] == "127.0.0.1" and cl.server.url == f"http://127.0.0.1:{cl.port}/open/{cl.token}"
    assert cl.server.session.url == cl.server.url


def test_index_gets_the_token(cl):
    status, body, r = cl.raw("GET", f"/open/{cl.token}?debug")
    assert status == 200 and f"content={cl.token}>".encode() in body and b"{{TOKEN}}" not in body
    assert r.getheader("Content-Type") == "text/html; charset=utf-8" and r.getheader("Cache-Control") == "no-store"
    assert len(cl.token) >= 24
    other = make_server(Session()).start()
    try:
        assert other.token != cl.token
    finally:
        other.stop()


@pytest.mark.parametrize("path", ["/", "/?debug", "/open/", "/open/wrong", "/open", "/open/%C3%A9", "/index.html", "/static/index.html"])
def test_token_is_never_given_to_someone_who_does_not_know_it(cl, path):
    status, body, _ = cl.raw("GET", path)
    assert cl.token.encode() not in body and (status in (403, 404) or path == "/static/index.html")


def test_page_cannot_be_framed_or_load_foreign_code(cl):
    _, _, r = cl.raw("GET", f"/open/{cl.token}")
    csp = r.getheader("Content-Security-Policy")
    assert "frame-ancestors 'none'" in csp and "script-src 'self';" in csp and "default-src 'none'" in csp
    assert r.getheader("X-Frame-Options") == "DENY" and r.getheader("Referrer-Policy") == "no-referrer"


def test_static_files(cl):
    for path, ctype in [("/static/app.js", "text/javascript; charset=utf-8"), ("/static/style.css", "text/css; charset=utf-8"),
                        ("/static/icon.svg", "image/svg+xml; charset=utf-8"), ("/static/sub/m.mjs", "text/javascript; charset=utf-8")]:
        status, body, r = cl.raw("GET", path)
        assert status == 200 and r.getheader("Content-Type") == ctype and r.getheader("Cache-Control") == "no-store", path
    assert cl.raw("GET", "/static/app.js?v=3")[0] == 200
    assert cl.raw("GET", "/static/nope.js")[0] == 404
    assert cl.raw("GET", "/static/sub")[0] == 404
    assert cl.raw("GET", "/elsewhere")[0] == 404
    assert cl.raw("GET", "/api/state")[0] == 404  # GET is not an API verb


@pytest.mark.parametrize("path", [
    "/static/../secret.txt", "/static/%2e%2e/secret.txt", "/static/..%2fsecret.txt", "/static/sub/../../secret.txt",
    "/static//etc/passwd", "/static/link", "/static/%00", "/static/..%5csecret.txt", "/static/sub/%2e%2e/%2e%2e/secret.txt",
    "/static/../static/../secret.txt",
])
def test_no_path_traversal(cl, path):
    status, body, _ = cl.raw("GET", path)
    assert status in (404, 403, 400) and b"secret" not in body


def test_missing_index(cl, static):
    (static / "index.html").unlink()
    assert cl.raw("GET", f"/open/{cl.token}")[0] == 404


# ------------------------------------------------------------------ host and token


@pytest.mark.parametrize("host", ["evil.com", "evil.com:1", "127.0.0.1", "localhost", "127.0.0.1:1", "0.0.0.0:{port}", "[::1]:{port}",
                                  "127.0.0.1:{port}.evil.com", "localhost:{port}@evil.com", "evil.com:{port}", "", None])
def test_wrong_host_is_refused_everywhere(cl, host):
    host = host.format(port=cl.port) if host else host
    assert cl.raw("GET", f"/open/{cl.token}", host=host)[0] == 403
    assert cl.raw("GET", "/static/app.js", host=host)[0] == 403
    status, out, _ = cl.api("state", host=host)
    assert status == 403 and "error" in out
    cl.conn.close()  # refusals close the connection; start fresh


@pytest.mark.parametrize("host", ["127.0.0.1:{port}", "localhost:{port}", "LOCALHOST:{port}"])
def test_good_hosts(cl, host):
    h = host.format(port=cl.port)
    assert cl.raw("GET", f"/open/{cl.token}", host=h)[0] == 200
    assert cl.api("state", host=h)[0] == 200


def test_foreign_origin_is_refused(cl):
    assert cl.api("state", headers={"Origin": "http://evil.com"})[0] == 403
    cl.conn.close()
    assert cl.api("state", headers={"Origin": "null"})[0] == 403
    cl.conn.close()
    assert cl.api("state", headers={"Origin": f"http://localhost:{cl.port}"})[0] == 200
    assert cl.api("state", headers={"Origin": f"http://127.0.0.1:{cl.port}"})[0] == 200


@pytest.mark.parametrize("token", [None, "", "wrong", "x" * 500, "é", "%s " ])
def test_token_is_required(cl, token):
    if token == "%s ":
        token = cl.token + " "
    status, out, _ = cl.api("state", token=token)
    assert status == 403 and "token" in out["error"].lower()
    cl.conn.close()
    assert cl.api("op", {"op": "sort", "sheet": "sales"}, token=token)[0] == 403
    cl.conn.close()
    assert len(cl.server.session.state()["steps"]) == 1  # nothing ran


def test_token_comparison_is_constant_time_call(cl, monkeypatch):
    calls = []
    real = srv.hmac.compare_digest
    monkeypatch.setattr(srv.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    cl.api("state")
    assert calls == [1]


def test_wrong_method_and_unknown_call(cl):
    assert cl.raw("PUT", "/api/state", "{}", {"X-Token": cl.token})[0] == 405
    cl.conn.close()
    assert cl.raw("DELETE", "/")[0] == 405
    cl.conn.close()
    status, out, _ = cl.api("nonsense")
    assert status == 404 and out["error"]
    assert cl.raw("POST", "/other", "{}", {"X-Token": cl.token})[0] == 404


# ------------------------------------------------------------------ the API


def test_state_and_rows_are_strict_json(cl):
    st = cl.ok("state")
    assert [s["name"] for s in st["sheets"]] == ["sales"] and st["can_undo"] is True and st["select"] is None
    r = cl.ok("rows", {"sheet": "sales", "start": 0, "count": 10})
    assert r["rows"] == [[3.0, "x", "inf"], [1.0, None, 1.5], [None, "z", "-inf"]] and r["rev"] == st["rev"]
    assert cl.ok("profile", {"sheet": "sales", "cols": [0, 1, 2]})["profiles"][2]["count"] == 3
    assert cl.ok("stats", {"sheet": "sales", "row0": 0, "row1": 2, "col0": 0, "col1": 0})["sum"] == 4
    assert cl.ok("copy", {"sheet": "sales", "row0": 0, "row1": 1, "col0": 0, "col1": 1})["text"] == "3.0\tx\n1.0\t"
    assert cl.ok("functions")["functions"][0]["name"] == "ABS"
    assert cl.ok("formula", {"sheet": "sales", "text": "=a*2"}) == {"code": 'sales["a"] * 2'}
    assert cl.ok("op_preview", {"op": "sort", "sheet": "sales", "params": {}}) == {"label": "Sort", "code": 'sales = sales.sort_values("a")'}


def test_changes_undo_redo_and_script(cl):
    st = cl.ok("op", {"op": "sort", "sheet": "sales", "params": {}})
    assert st["select"] == "sales" and st["steps"][-1]["label"] == "Sort"
    assert cl.ok("rows", {"sheet": "sales", "start": 0, "count": 3})["rows"][0][0] == 1.0
    st = cl.ok("code", {"code": "x = 1\nx + 1"})
    assert st["steps"][-1]["output"] == "2\n"
    st = cl.ok("step_edit", {"id": st["steps"][-1]["id"], "code": "x = 5\nx"})
    assert st["steps"][-1]["output"] == "5\n"
    st = cl.ok("step_delete", {"id": st["steps"][-1]["id"]})
    assert len(st["steps"]) == 2
    assert cl.ok("undo")["steps"][-1]["output"] == "5\n"
    assert len(cl.ok("redo")["steps"]) == 2
    assert cl.ok("rows", {"sheet": "sales", "start": 0, "count": 3})["rev"] == cl.ok("state")["rev"]
    text = cl.ok("script", {"format": "py"})
    assert text["filename"].endswith(".py") and "# %% Sort" in text["text"]
    assert json.loads(cl.ok("script", {"format": "ipynb"})["text"])["nbformat"] == 4


def test_charts_over_http(cl):
    st = cl.ok("code", {"code": "plt.plot(sales['a'])\nplt.title('T')"})
    cid = st["charts"][0]["id"]
    assert st["charts"][0]["label"] == "T"
    assert cl.ok("chart_render", {"id": cid})["image"].startswith("data:image/png;base64,")
    st = cl.ok("chart_edit", {"id": cid, "code": "plt.bar(['a'], [1])"})
    assert "bar" in st["charts"][0]["code"]
    st, out, _ = cl.api("chart_edit", {"id": cid, "code": "boom"})
    assert st == 400 and "NameError" in out["error"]
    assert cl.ok("chart_delete", {"id": cid})["charts"] == []
    status, out, _ = cl.api("chart_render", {"id": cid})
    assert status == 200 and "no longer" in out["error"]  # chart_render reports problems as {error}


def test_errors_are_400_with_a_sentence(cl):
    before = cl.ok("state")
    for name, body, text in [
        ("code", {"code": "1/0"}, "ZeroDivisionError"), ("code", {"code": ""}, "Write some code"), ("code", {}, "missing"),
        ("code", {"code": 5}, "must be str"), ("rows", {"sheet": "nope"}, "no sheet"), ("rows", {"sheet": "sales", "start": "a"}, "must be int"),
        ("rows", {"sheet": "sales", "start": True}, "must be int"), ("op", {"op": "zzz", "sheet": "sales"}, "nope"),
        ("op", {"op": "sort", "sheet": "sales", "params": []}, "must be dict"), ("profile", {"sheet": "sales", "cols": ["a"]}, "column positions"),
        ("step_delete", {"id": 12345}, "no longer"), ("undo_not", {}, None),
    ]:
        status, out, _ = cl.api(name, body)
        if text is None:
            assert status == 404
        else:
            assert status == 400 and text in out["error"], (name, body, out)
    for raw in ["{", "[1]", '"x"', "null5"]:
        status, out, _ = cl.api("state", raw)
        assert status == 400 and "JSON object" in out["error"], raw
    assert cl.ok("state") == before


def test_unexpected_error_is_500_same_shape(cl, capsys):
    cl.server.routes["state"] = lambda b: 1 / 0
    status, out, _ = cl.api("state")
    assert status == 500 and out["error"].startswith("Internal error: ZeroDivisionError")
    assert "Traceback" in capsys.readouterr().err
    cl.server.routes["state"] = lambda b: {"x": float("nan")}  # never leaks NaN
    status, out, _ = cl.api("state")
    assert status == 500 and "error" in out


def test_save_data_and_script_conflicts(cl, tmp_path):
    p = str(tmp_path / "out.csv")
    st = cl.ok("save_data", {"sheet": "sales", "path": p})
    assert st["saves"][0]["label"] == "Save sales to out.csv" and Path(p).exists()
    status, out, _ = cl.api("save_data", {"sheet": "sales", "path": p})
    assert status == 409 and out["exists"] is True and "already exists" in out["error"]
    assert cl.ok("save_data", {"sheet": "sales", "path": p, "overwrite": True})["saves"][-1]
    sp = str(tmp_path / "doc.py")
    assert cl.ok("save_script", {"path": sp}) == {"path": sp}
    status, out, _ = cl.api("save_script", {"path": sp})
    assert status == 409 and out["exists"] is True
    assert cl.ok("save_script", {"path": sp, "overwrite": True})
    # the saved script opens again as a project
    st = cl.ok("open", {"path": sp})
    assert st["title"] == "doc.py" and len(st["saves"]) == 2
    status, out, _ = cl.api("save_data", {"sheet": "sales", "path": str(tmp_path / "x.docx")})
    assert status == 400 and "Cannot save" in out["error"]


def test_ls_and_open(cl, tmp_path):
    (tmp_path / "d.csv").write_text("a,b\n1,2\n")
    (tmp_path / ".hid").write_text("")
    out = cl.ok("ls", {})
    assert out["path"] == str(tmp_path.resolve()) and ("d.csv", True) in [(e["name"], e["openable"]) for e in out["entries"]]
    assert all(not e["name"].startswith(".") for e in out["entries"])
    assert cl.ok("ls", {"path": str(tmp_path)})["path"] == out["path"]
    status, e, _ = cl.api("ls", {"path": str(tmp_path / "zz")})
    assert status == 400
    st = cl.ok("open", {"path": str(tmp_path / "d.csv")})
    assert [s["name"] for s in st["sheets"]] == ["sales", "d"] and st["select"] == "d"
    st = cl.ok("open", {"path": str(tmp_path / "d.csv"), "replace": True})
    assert [s["name"] for s in st["sheets"]] == ["d"]
    assert cl.api("open", {"path": str(tmp_path / "gone.csv")})[0] == 400


def test_keep_alive_survives_errors_and_many_requests(cl):
    for i in range(30):
        assert cl.api("code", {"code": "1/0" if i % 3 == 0 else f"v{i} = 1"})[0] == (400 if i % 3 == 0 else 200)
    status, out, _ = cl.api("state", token="bad")  # refused: server closes, the client reconnects transparently
    assert status == 403
    assert cl.api("state")[0] == 200


def test_large_body(cl):
    code = "x = '" + "y" * 5_000_000 + "'\nlen(x)"
    st = cl.ok("code", {"code": code})
    assert st["steps"][-1]["output"] == "5000000\n"


def test_concurrent_clients(cl):
    import threading

    errors = []

    def work(i):
        try:
            c = Client(cl.server)
            for k in range(15):
                assert c.ok("code", {"code": f"t{i}_{k} = {k}"})["rev"]
                assert c.ok("rows", {"sheet": "sales", "start": 0, "count": 5})["rows"]
            c.conn.close()
        except BaseException as e:  # pragma: no cover
            errors.append(e)

    ts = [threading.Thread(target=work, args=(i,)) for i in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(cl.ok("state")["steps"]) == 1 + 75


def test_real_sales_file_end_to_end(static, tmp_path):
    s = Session(cwd=SALES.parent)
    s.open(str(SALES))
    server = make_server(s).start()
    try:
        c = Client(server)
        st = c.ok("state")
        sheet = st["sheets"][0]
        assert sheet["rows"] == 1200 and [x["kind"] for x in sheet["columns"]] == ["date", "text", "text", "text", "number", "number", "number"]
        assert c.ok("rows", {"sheet": "sales", "start": 1190, "count": 500})["rows"][-1][0].startswith("2024-")
        profs = c.ok("profile", {"sheet": "sales", "cols": list(range(7))})["profiles"]
        assert [p["missing"] for p in profs] == [0, 12, 0, 0, 12, 35, 178]
        assert c.ok("ls", {"path": str(SALES.parent)})["entries"]
        c.conn.close()
    finally:
        s.close()


@pytest.mark.full
def test_one_million_rows_over_http(static):
    n = 1_000_000
    rng = np.random.default_rng(0)
    s = Session()
    s.add_frames({"big": pd.DataFrame({"a": rng.normal(size=n), "b": rng.integers(0, 9, n), "c": rng.choice(list("xyz"), n)})})
    server = make_server(s).start()
    try:
        c = Client(server)
        c.ok("state")
        t = time.perf_counter()
        for start in range(0, 600_000, 200_000):
            c.ok("rows", {"sheet": "big", "start": start, "count": 200})
        assert (time.perf_counter() - t) / 3 < 0.03
        t = time.perf_counter()
        c.ok("profile", {"sheet": "big", "cols": [0]})
        assert time.perf_counter() - t < 0.8
        c.conn.close()
    finally:
        s.close()


def test_stop_without_running():
    s = Session()
    server = make_server(s)  # never started
    s.close()  # must not hang
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", server.server_address[1])) != 0


# ================================================================== revision 1


def test_state_fields(cl):
    st = cl.ok("state")
    sheet = st["sheets"][0]
    assert sheet["index_name"] == "" and all("formula" in c for c in sheet["columns"]) and st["recoverable"] is False
    assert cl.ok("profile", {"sheet": "sales", "cols": [0]})["profiles"][0]["decimals"] == 0


def test_unique_complete_and_preview_over_http(cl):
    u = cl.ok("unique", {"sheet": "sales", "col": 1})
    assert u == {"values": [{"value": "x", "text": "x", "n": 1}, {"value": "z", "text": "z", "n": 1}], "distinct": 2, "missing": 1}
    assert cl.ok("unique", {"sheet": "sales", "col": 1, "search": "Z", "limit": 5})["distinct"] == 1
    assert cl.api("unique", {"sheet": "sales", "col": 7})[0] == 400 and cl.api("unique", {"sheet": "sales"})[0] == 400
    c = cl.ok("complete", {"code": "sales.so", "pos": 8})
    assert c["start"] == 6 and "sort_values" in [i["text"] for i in c["items"]]
    assert cl.ok("complete", {"code": 'sales["'})["items"][0] == {"text": "a", "kind": "column"}  # pos defaults to the end
    assert cl.api("complete", {"code": 5})[0] == 400
    p = cl.ok("op_preview", {"op": "sort", "sheet": "sales", "params": {}, "result": True})
    assert p["result"]["total_rows"] == 3 and p["result"]["columns"] == ["a", "b", "c"] and p["result"]["rows"][0][0] == 1
    assert cl.api("op_preview", {"op": "sort", "sheet": "sales", "result": "yes"})[0] == 400


def test_stop_over_http(cl):
    import threading

    box = {}

    def long_request():
        c2 = Client(cl.server)
        box["res"] = c2.api("code", {"code": "while True:\n    pass"})
        c2.conn.close()

    t = threading.Thread(target=long_request)
    t.start()
    for _ in range(100):
        time.sleep(0.05)
        if cl.ok("stop")["stopped"]:
            break
    t.join(5)
    status, out, _ = box["res"]
    assert status == 400 and out == {"error": "Stopped."}
    assert cl.ok("stop") == {"stopped": False}
    assert len(cl.ok("state")["steps"]) == 1  # nothing was added
    assert cl.ok("code", {"code": "1 + 1"})["steps"][-1]["output"] == "2\n"


def test_upload(cl, tmp_path):
    def upload(name, data, **headers):
        status, raw, _ = cl.raw("POST", "/api/upload", data, {"X-Token": cl.token, "X-Filename": name, **headers})
        return status, json.loads(raw)

    status, st = upload("My%20data%20%281%29.csv", b"a,b\n1,2\n3,4\n")
    assert status == 200 and [s["name"] for s in st["sheets"]] == ["sales", "My_data_1"]
    kept = tmp_path / "bamboosheet_files" / "My data (1).csv"
    assert kept.read_bytes() == b"a,b\n1,2\n3,4\n"
    assert 'pd.read_csv("bamboosheet_files/My data (1).csv")' in st["steps"][-1]["code"]
    status, st = upload("My%20data%20%281%29.csv", b"a\n9\n")  # same name: a free one
    assert status == 200 and (tmp_path / "bamboosheet_files" / "My data (1)_2.csv").exists() and kept.read_bytes().startswith(b"a,b")
    status, st = upload("..%2F..%2Fescape.csv", b"a\n1\n")  # no way out of the folder
    assert status == 200 and (tmp_path / "bamboosheet_files" / "escape.csv").exists() and not (tmp_path.parent / "escape.csv").exists()
    status, st = upload("..%5C..%5Cwin.csv", b"a\n1\n")
    assert (tmp_path / "bamboosheet_files" / "win.csv").exists()
    assert upload("%2E%2E%2F%2E%2E", b"x")[0] == 400  # nothing left but no usable extension
    status, st = upload("notes.docx", b"x")
    assert status == 400 and "Cannot open" in st["error"] and not (tmp_path / "bamboosheet_files" / "notes.docx").exists()
    status, st = upload("bad.csv", b"")  # unreadable: the stored file is removed again
    assert status == 400 and not (tmp_path / "bamboosheet_files" / "bad.csv").exists()
    status, st = upload("fresh.csv", b"q\n1\n", **{"X-Replace": "1"})
    assert [s["name"] for s in st["sheets"]] == ["fresh"]
    status, st = upload("", b"a\n1\n")
    assert status == 400
    cl.conn.close()
    assert cl.raw("POST", "/api/upload", b"a\n1\n", {"X-Filename": "t.csv"})[0] == 403  # needs the token like everything else
    cl.conn.close()
    assert cl.raw("POST", "/api/upload", b"a\n1\n", {"X-Filename": "t.csv", "X-Token": cl.token}, host="evil.com")[0] == 403


def test_chart_update_and_params_over_http(cl, monkeypatch):
    charts = types.ModuleType("bamboosheet.charts")
    charts.build = lambda params, frames: Generated(f"Chart of {params['y']}", f"plt.plot(sales['{params['y']}'])")
    monkeypatch.setitem(sys.modules, "bamboosheet.charts", charts)
    st = cl.ok("chart_add", {"params": {"sheet": "sales", "y": "a"}})
    cid = st["charts"][0]["id"]
    assert st["charts"][0]["params"] == {"sheet": "sales", "y": "a"}
    st = cl.ok("chart_update", {"id": cid, "params": {"sheet": "sales", "y": "c"}})
    assert st["charts"][0]["label"] == "Chart of c" and st["charts"][0]["params"]["y"] == "c"
    st = cl.ok("chart_edit", {"id": cid, "code": "plt.plot(sales['a'])\nplt.title('Mine')"})
    assert st["charts"][0]["params"] is None and st["charts"][0]["label"] == "Mine"
    assert cl.api("chart_update", {"id": cid})[0] == 400


def test_recover_over_http(static, stub_ops, tmp_path, monkeypatch):
    first = Session(cwd=tmp_path)
    first.add_code("kept = pd.DataFrame({'a': [1]})")
    s = Session(cwd=tmp_path)
    server = make_server(s).start()
    try:
        c = Client(server)
        assert c.ok("state")["recoverable"] is True
        st = c.ok("recover")
        assert [x["name"] for x in st["sheets"]] == ["kept"] and st["recoverable"] is False
        assert c.ok("recover")["sheets"]  # reopening again just replaces the document
        c.conn.close()
    finally:
        s.close()
    empty = Session()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "none"))
    server = make_server(empty).start()
    try:
        c = Client(server)
        status, out, _ = c.api("recover")
        assert status == 400 and "no earlier session" in out["error"]
    finally:
        empty.close()


def test_revision_2_routes_over_http(static, tmp_path):
    s = Session(cwd=SALES.parent)
    s.open(str(SALES))
    server = make_server(s).start()
    try:
        c = Client(server)
        c.ok("op", {"op": "sort", "sheet": "sales", "params": {"by": [{"col": 4, "asc": False}]}})
        c.ok("op", {"op": "filter", "sheet": "sales", "params": {"conditions": [{"col": 1, "op": "eq", "value": "North"}], "match": "all"}})
        st = c.ok("state")
        step = st["steps"][1]
        assert step["op"] == "sort" and step["sheet"] == "sales" and step["params"]
        assert st["steps"][0]["op"] is None or st["steps"][0]["op"] == "open"
        assert st["sheets"][0]["filters"][0]["col"] == 1 and st["sheets"][0]["stale"] is False
        n = st["sheets"][0]["rows"]
        step["params"]["by"][0]["asc"] = True
        st2 = c.ok("step_update", {"id": step["id"], "params": step["params"]})
        assert st2["sheets"][0]["rows"] == n and "notice" in st2
        status, out, _ = c.api("step_update", {"id": step["id"], "params": {"by": []}})
        assert status == 400 and isinstance(out["error"], str)
        f = c.ok("find", {"sheet": "sales", "text": "north", "row": None, "col": None, "dir": 1})
        assert f["total"] > 0 and f["index"] == 1
        g = c.ok("find", {"sheet": "sales", "text": "north", "row": f["row"], "col": f["col"], "dir": -1})
        assert g["index"] == f["total"]
        assert c.ok("find", {"sheet": "sales", "text": "zzzz-none"}) == {"total": 0}
        u = c.ok("unique", {"sheet": "sales", "col": 1, "before_step": st["steps"][-1]["id"]})
        assert u["distinct"] == 4 and sum(v["n"] for v in u["values"]) + u["missing"] == 1200
        p = c.ok("profile", {"sheet": "sales", "cols": [1], "before_step": st["steps"][-1]["id"]})
        assert p["profiles"][0]["count"] >= n
        assert c.api("profile", {"sheet": "sales", "cols": [1], "before_step": 999})[0] == 400
        assert c.api("refresh", {"sheet": "sales"})[0] == 400
        c.ok("chart_add", {"params": {"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "agg": "sum"}})
        cid = c.ok("state")["charts"][0]["id"]
        for fmt, magic in (("png", b"\x89PNG"), ("svg", b"<?xml"), ("pdf", b"%PDF")):
            out = c.ok("chart_export", {"id": cid, "format": fmt})
            assert out["filename"].endswith("." + fmt) and base64.b64decode(out["data"]).startswith(magic)
        assert c.api("chart_export", {"id": cid, "format": "bmp"})[0] == 400
        c.conn.close()
    finally:
        s.close()


def test_revision_3_routes_over_http(static, tmp_path, monkeypatch):
    from bamboosheet import memory

    rows = 60000
    pd.DataFrame({"id": np.arange(rows), "name": [f"customer {i % 977}" for i in range(rows)]}).to_csv(tmp_path / "big.csv", index=False)
    s = Session(cwd=tmp_path, autosave=False)
    server = make_server(s).start()
    try:
        c = Client(server)
        monkeypatch.setattr(memory, "available", lambda: 2_000_000)
        status, out, _ = c.api("open", {"path": "big.csv"})
        assert status == 409 and out["large"] is True and out["columns"] == ["id", "name"] and out["estimate_gb"] > out["free_gb"] * 0.6
        assert isinstance(out["error"], str) and c.ok("state")["sheets"] == []
        assert c.api("open", {"path": "big.csv", "columns": "id"})[0] == 400
        st = c.ok("open", {"path": "big.csv", "columns": ["id"], "nrows": 100})
        assert st["sheets"][0]["rows"] == 100 and len(st["sheets"][0]["columns"]) == 1
        assert c.ok("open", {"path": "big.csv", "replace": True, "force": True})["sheets"][0]["rows"] == rows
        monkeypatch.undo()
        c.ok("code", {"code": "b = pd.DataFrame({'id': [1, 1, 2, 99], 'v': [1, 2, 3, 4]})"})
        r = c.ok("join_check", {"sheet": "big", "params": {"other": "b", "left_on": [0], "right_on": [0]}})
        assert (r["matched"], r["right_only"], r["repeats_left_rows"]) == (3, 0, True)
        assert c.api("join_check", {"params": {"other": "b", "left_on": [0], "right_on": [0]}})[0] == 400
        o = c.ok("overview", {"sheet": "b"})
        assert o["rows"] == 4 and [x["distinct"] for x in o["columns"]] == [3, 4] and o["missing_together"] == []
        assert c.api("overview", {"sheet": "zz"})[0] == 400
        c.conn.close()
    finally:
        s.close()


def test_ranges_columns_and_preview_before_step_over_http(cl):
    cl.ok("code", {"code": "d = pd.DataFrame({'a': [1.0, 2.0, 3.0], 'b': [4.0, 5.0, 6.0]})"})
    r = [{"row0": 0, "row1": 1, "col0": 0, "col1": 0}, {"row0": 1, "row1": 2, "col0": 0, "col1": 1}]
    assert cl.ok("stats", {"sheet": "d", "ranges": r})["sum"] == 1 + 2 + 3 + 5 + 6
    assert cl.ok("stats", {"sheet": "d", "row0": 0, "row1": 1, "col0": 0, "col1": 0})["sum"] == 3
    assert cl.ok("copy", {"sheet": "d", "ranges": r[:1]})["text"] == "1.0\n2.0"
    for bad in ([], ["x"], [{"row0": 0}]):
        status, out, _ = cl.api("copy", {"sheet": "d", "ranges": bad})
        assert status == 400 and isinstance(out["error"], str)
    assert cl.api("copy", {"sheet": "d", "ranges": r})[0] == 400  # different rows and columns
    assert [c["name"] for c in cl.ok("columns", {"sheet": "d"})["columns"]] == ["a", "b"]
    assert cl.api("columns", {"sheet": "zz"})[0] == 400
    sid = cl.ok("state")["steps"][0]["id"]
    assert cl.api("columns", {"sheet": "d", "before_step": sid})[0] == 400
    assert cl.api("op_preview", {"op": "x", "sheet": "d", "before_step": 999})[0] == 400


def test_revision_4_over_http(static, tmp_path, monkeypatch):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"d": pd.DataFrame({"a": ["x", "y"], "b": ["X", None]})})
    s.forget_history()
    server = make_server(s).start()
    try:
        c = Client(server)
        st = c.ok("state")
        assert st["unsaved"] is False and st["has_inputs"] is True
        out = c.ok("code", {"code": "import warnings\nwarnings.warn('careful')"})
        assert out["steps"][-1]["output"] == "UserWarning: careful (line 2)\n" and out["unsaved"] is True
        status, err, _ = c.api("code", {"code": "%matplotlib inline"})
        assert status == 400 and "Jupyter" in err["error"]
        mod = types.ModuleType("bamboosheet.examples")
        mod.infer = lambda df, col, examples, sheet: [types.SimpleNamespace(expr="x", label="L", preview=[1, float("nan")])]
        monkeypatch.setitem(sys.modules, "bamboosheet.examples", mod)
        got = c.ok("examples", {"sheet": "d", "col": 1, "examples": [{"row": 0, "text": "X"}]})
        assert got == {"candidates": [{"expr": "x", "label": "L", "preview": [1, None]}], "ask": False}
        assert c.ok("examples", {"sheet": "d", "col": 1})["ask"] is False
        assert c.api("examples", {"sheet": "d", "col": 1, "examples": "x"})[0] == 400
        assert c.api("examples", {"sheet": "d"})[0] == 400
        res = c.ok("save_script", {"path": "t.py", "with_data": True})
        assert res["data"] and (tmp_path / "t_d.parquet").exists() and "pd.read_parquet" in (tmp_path / "t.py").read_text()
        assert c.ok("state")["unsaved"] is False
        assert c.api("save_script", {"path": "t.py", "with_data": "yes"})[0] == 400
        c.conn.close()
    finally:
        s.close()


def test_view_set_and_example_windows_over_http(static, tmp_path, monkeypatch):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"d": pd.DataFrame({"a": ["x1", "y2", "z3"], "b": [None, None, None]})})
    server = make_server(s).start()
    try:
        c = Client(server)
        assert c.ok("state")["sheets"][0]["view"] == {}
        assert c.ok("view_set", {"sheet": "d", "view": {"widths": {"a": 90}}}) == {"sheet": "d", "view": {"widths": {"a": 90}}}
        assert c.ok("state")["sheets"][0]["view"] == {"widths": {"a": 90}}
        assert c.api("view_set", {"sheet": "d", "view": [1]})[0] == 400 and c.api("view_set", {"sheet": "zz", "view": {}})[0] == 400
        assert c.ok("view_set", {"sheet": "d"})["view"] == {}
        mod = types.ModuleType("bamboosheet.examples")
        mod.infer = lambda df, col, examples, sheet: [types.SimpleNamespace(expr=f'{sheet}["a"].str.upper()', label="Upper", preview=["X1"], differs=False)]
        monkeypatch.setitem(sys.modules, "bamboosheet.examples", mod)
        got = c.ok("examples", {"sheet": "d", "col": 1, "examples": [{"row": 0, "text": "X1"}], "start": 1, "count": 5})
        assert got["candidates"][0]["values"] == ["Y2", "Z3"]
        assert c.api("examples", {"sheet": "d", "col": 1, "examples": [{"row": 0, "text": "X1"}], "start": -2})[0] == 400
        c.conn.close()
    finally:
        s.close()


def test_windows_port_sharing_is_off_and_sample_and_drives_work(static, tmp_path, monkeypatch):
    import os

    from bamboosheet import session as sess_mod
    from bamboosheet.server import AppServer

    assert AppServer.allow_reuse_address is (os.name != "nt")
    s = Session(cwd=tmp_path, autosave=False)
    server = make_server(s).start()
    try:
        c = Client(server)
        got = c.ok("sample")
        assert got["sheets"][0]["name"] == "sales" and got["sheets"][0]["rows"] == 1200
        assert got["steps"][-1]["code"].startswith('sales = pd.read_csv("bamboosheet_files/sales.csv"')
        assert c.ok("sample", {"replace": True})["sheets"][0]["rows"] == 1200 and len(c.ok("state")["sheets"]) == 1
        assert c.api("sample", {"replace": "yes"})[0] == 400
        monkeypatch.setattr(sess_mod, "_drives", lambda: ["C:\\"])
        assert c.ok("ls", {"path": "::drives"})["entries"][0]["path"] == "C:\\"
        assert c.ok("ls", {"path": tmp_path.anchor})["parent"] == "::drives"
        c.conn.close()
    finally:
        s.close()


def test_cell_call_over_http(static, tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"t": pd.DataFrame({"a": ["word " * 2000, "x"], "n": [0.1 + 0.2, 1.0]})})
    server = make_server(s).start()
    try:
        c = Client(server)
        row = c.ok("rows", {"sheet": "t", "start": 0, "count": 2})["rows"][0]
        assert row[0] == {"text": ("word " * 2000)[:300], "long": True, "cut": True}
        got = c.ok("cell", {"sheet": "t", "row": 0, "col": 0})
        assert got == {"text": "word " * 2000, "cut": False, "kind": "text", "rev": c.ok("state")["rev"]}
        assert c.ok("cell", {"sheet": "t", "row": 0, "col": 1})["text"] == "0.30000000000000004"
        for body in ({"sheet": "t", "row": 5, "col": 0}, {"sheet": "t", "row": 0}, {"sheet": "zz", "row": 0, "col": 0}):
            assert c.api("cell", body)[0] == 400
        c.conn.close()
    finally:
        s.close()


def test_timeline_calls_over_http(static, tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    server = make_server(s).start()
    try:
        c = Client(server)
        for code in ("d = pd.DataFrame({'a': [1, 2]})", "d['b'] = d['a'] + 1", "d['c'] = d['b'] + 1"):
            c.ok("code", {"code": code})
        ids = [x["id"] for x in c.ok("state")["steps"]]
        st = c.ok("goto", {"to": 1})
        assert (st["cursor"], st["at_end"], [x["status"] for x in st["steps"]]) == (1, False, ["done", "later", "later"])
        assert c.api("goto", {"to": 9})[0] == 400 and c.api("goto", {})[0] == 400 and c.api("goto", {"to": "1"})[0] == 400
        assert c.api("step_move", {"id": ids[1], "to": 0})[0] == 400  # b before d exists
        st = c.ok("step_off", {"id": ids[2], "off": True})
        assert [x["status"] for x in st["steps"]] == ["done", "later", "off"]
        assert c.api("step_off", {"id": ids[2]})[0] == 400
        st = c.ok("goto", {"to": 3})
        assert st["at_end"] and c.ok("step_move", {"id": ids[2], "to": 1})["steps"][1]["id"] == ids[2]
    finally:
        server.stop()


def test_known_columns_are_left_out_over_http(static, tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    s.add_frames({"d": pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})})
    server = make_server(s).start()
    try:
        c = Client(server)
        sh = c.ok("state")["sheets"][0]
        assert sh["columns_key"] and len(sh["columns"]) == 2
        same = c.ok("state", {"known": {"d": sh["columns_key"]}})["sheets"][0]
        assert "columns" not in same and same["columns_key"] == sh["columns_key"] and same["rows"] == 2
        assert "columns" in c.ok("state", {"known": {"d": "stale"}})["sheets"][0] and "columns" in c.ok("state", {"known": {"zz": sh["columns_key"]}})["sheets"][0]
        assert "columns" in c.ok("state", {"known": [1]})["sheets"][0]
        st = c.ok("code", {"code": "d['c'] = 1", "known": {"d": sh["columns_key"]}})  # any call that answers with the state
        assert "columns" in st["sheets"][0]  # the columns changed: the key sent is no longer right
        k = st["sheets"][0]["columns_key"]
        st = c.ok("op", {"op": "sort", "sheet": "d", "params": {"by": [{"col": 0, "asc": False}]}, "known": {"d": k}})
        assert "columns" not in st["sheets"][0]
        r = c.ok("rows", {"sheet": "d", "start": 0, "count": 5, "c0": 1, "c1": 3})
        assert (r["c0"], r["c1"]) == (1, 3) and [len(x) for x in r["rows"]] == [2, 2]
    finally:
        server.stop()


def test_step_split_and_join_over_http(static, tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    server = make_server(s).start()
    try:
        c = Client(server)
        c.ok("code", {"code": "a = 1\n\nb = len('x')\n\nc = 3"})
        sid = c.ok("state")["steps"][0]["id"]
        assert c.api("step_split", {"id": sid, "at": 1})[0] == 400 and c.api("step_split", {"id": sid, "at": "x"})[0] == 400
        st = c.ok("step_split", {"id": sid})
        assert [x["code"] for x in st["steps"]] == ["a = 1\n", "b = len('x')\n", "c = 3"] and st["steps"][0]["id"] == sid
        assert c.api("step_split", {"id": 99999})[0] == 400 and c.api("step_split", {})[0] == 400
        assert c.api("step_split", {"id": sid})[0] == 400  # one statement: only one part
        st = c.ok("step_join", {"id": sid})
        assert [x["code"] for x in st["steps"]] == ["a = 1\n\nb = len('x')\n", "c = 3"]
        assert c.api("step_join", {"id": st["steps"][1]["id"]})[0] == 400
    finally:
        server.stop()


def test_import_calls_over_http(static, tmp_path):
    f = tmp_path / "n.csv"
    f.write_text("Report of march\nmade by me\na,b\n1,2\n3,4\n")
    s = Session(cwd=tmp_path, autosave=False)
    server = make_server(s).start()
    try:
        c = Client(server)
        assert c.ok("import_preview", {"path": str(f), "options": {"sep": ","}})["options"]["sep"] == ","
        assert c.api("import_preview", {})[0] == 400 and c.api("import_preview", {"path": str(f), "options": 3})[0] == 400
        code, body, _ = c.api("open", {"path": str(f), "ask": True})
        assert code == 409 and body["import"] is True and body["path"] == str(f) and body["why"] == body["error"] and "2 lines" in body["error"]
        st = c.ok("open", {"path": str(f), "options": {"skip": 2}, "ask": True})
        assert st["steps"][0]["op"] == "open" and st["steps"][0]["params"]["options"] == {"skip": 2}
        st = c.ok("step_update", {"id": st["steps"][0]["id"], "params": {"path": str(f), "options": {"skip": 2, "name": "z"}}})
        assert st["sheets"][0]["name"] == "z"
        code, body, _ = c.api("upload", b"Report of march\nmade by me\na;b\n1;2\n3;4\n", headers={"X-Filename": "u.csv", "X-Ask": "1"})
        assert code == 409 and body["import"] is True and body["path"].endswith("u.csv")
    finally:
        server.stop()


def test_set_format_and_csv_options_over_http(cl, tmp_path):
    out = cl.ok("set_format", {"sheet": "sales", "cols": [0], "format": {"kind": "percent", "decimals": 1}})
    assert out["columns"][0]["format"] == {"kind": "percent", "decimals": 1} and out["view"]["formats"][0]["format"]["kind"] == "percent"
    assert cl.ok("state")["sheets"][0]["columns"][0]["format"]["kind"] == "percent"
    assert cl.ok("set_format", {"sheet": "sales", "cols": [0], "format": None})["columns"][0]["format"] is None
    status, out, _ = cl.api("set_format", {"sheet": "sales", "cols": [0], "format": {"kind": "bad"}})
    assert status == 400 and "kind" in out["error"]
    p = str(tmp_path / "eu.csv")
    cl.ok("save_data", {"sheet": "sales", "path": p, "options": {"sep": ";", "decimal": ","}})
    assert 'sep=";", decimal=","' in cl.ok("state")["saves"][-1]["code"]
    status, out, _ = cl.api("save_data", {"sheet": "sales", "path": str(tmp_path / "x.csv"), "options": "no"})
    assert status == 400


def test_columns_rule_route_answers_and_refuses_with_sentences(cl):
    cl.ok("code", {"code": 'w = pd.DataFrame({"flat": [1] * 6, "a": [1.0, 2.0, 3.0, 4.0, 5.0, 7.0], "b": [2.0, 4.0, 6.0, 8.0, 10.0, 14.0], "blank": [None] * 5 + [1.0]})'})
    out = cl.ok("columns_rule", {"sheet": "w", "rule": "constant"})
    assert out["sheet"] == "w" and out["rule"] == "constant" and out["cols"] == [{"c": 0, "name": "flat", "why": "Every row is 1"}] and "rev" in out
    out = cl.ok("columns_rule", {"sheet": "w", "rule": "correlated", "corr": 0.99})
    assert [(c["name"], c["why"]) for c in out["cols"]] == [("b", 'r = 1.000 with "a"; they are as complete, this one comes later')]
    assert [c["name"] for c in cl.ok("columns_rule", {"sheet": "w", "rule": "mostly_blank", "blank": 0.7})["cols"]] == ["blank"]
    for body in ({"sheet": "w", "rule": "bogus"}, {"sheet": "w"}, {"sheet": "nope", "rule": "constant"}, {"sheet": "w", "rule": "constant", "share": "x"},
                 {"sheet": "w", "rule": "constant", "share": 3}):
        status, err, _ = cl.api("columns_rule", body)
        assert status == 400 and err["error"], body
