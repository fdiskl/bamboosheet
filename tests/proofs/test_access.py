"""EVERY CASE: only the page that was opened with the secret link can read or change anything.

The app listens on this computer only, but every web page open in the browser could try to talk to it. All combinations of the
address asked for, the site that asks and the secret are tried on every call there is: one wrong part is enough to be refused.
"""

import http.client
import itertools
from urllib.parse import quote

import pytest

from bamboosheet.server import make_server
from bamboosheet.session import Session


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    s = Session(autosave=False)
    s.add_code("t = pd.DataFrame({'a': [1]})")
    server = make_server(s)
    server.start()
    yield server
    server.stop()


def ask(server, method, path, headers):
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in headers.items():
        if v is not None:
            c.putheader(k, v)
    if method == "POST":
        c.putheader("Content-Length", "2")
    c.endheaders(b"{}" if method == "POST" else None)
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out


def test_every_combination(server):
    port, token = server.server_address[1], server.token
    good_hosts, good_sites = [f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"], [None, f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
    hosts = [*good_hosts, None, "", "evil.com", f"evil.com:{port}", "127.0.0.1", f"127.0.0.1:{port}.evil.com", f"127.0.0.1:{port + 1}",
             "localhost", f"0.0.0.0:{port}", f"[::1]:{port}", f"localhost:{port}@evil.com"]
    sites = [*good_sites, "", "null", "http://evil.com", f"https://localhost:{port}", f"http://localhost:{port}.evil.com", "http://localhost"]
    tokens = [token, None, "", token[:-1], token + "x", token.swapcase(), "x" * 500, "é", token + " "]
    for host, site, sent in itertools.product(hosts, sites, tokens):
        right = host in good_hosts and site in good_sites
        status, body = ask(server, "POST", "/api/state", {"Host": host, "Origin": site, "X-Token": sent})
        assert (status == 200) == (right and sent == token) and (status == 200 or status == 403), (host, site, sent, status)
        path = quote(sent or "")
        status, body = ask(server, "GET", f"/open/{path}", {"Host": host, "Origin": site})
        assert (status == 200) == (right and sent == token), (host, site, sent, status)
        assert status == 200 or token.encode() not in body
        if sent == token:  # the files of the page hold no secret: the right address and site are enough
            assert (ask(server, "GET", "/static/app.js", {"Host": host, "Origin": site})[0] == 200) == right, (host, site)


def test_every_call_needs_the_secret(server):
    host, before = f"127.0.0.1:{server.server_address[1]}", server.session.rev
    assert len(server.routes) > 20
    for name in [*server.routes, "upload"]:
        for headers in ({"X-Token": "wrong"}, {}, {"X-Token": server.token, "Origin": "http://evil.com"}):
            assert ask(server, "POST", f"/api/{name}", {"Host": host, **headers})[0] == 403, name
    assert server.session.rev == before
