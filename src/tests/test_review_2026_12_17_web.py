"""tests/test_review_2026_12_17_web.py — the fixes for the two reviews of the web server
branch (`code review/codex.md`, `code review/gemini.md`, 2026-12-17): the session's tie to
the password, the WebSocket's refusal, the test isolation of the web credentials, the
Universe state's locking / failure notices / reload schedule / index valuation, the chart
route's shared load and the server's start-up. No network: services are patched."""
import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.app import create_app
from server.auth import COOKIE, Auth
from server.state import UniverseState

SRC = Path(__file__).resolve().parents[1]


def _rows(price=100.0):
    return [{"ticker": "^KS11", "is_index": True, "price": 2500.0},
            {"ticker": "005930", "market": "KOSPI", "price": price}]


def _app(password="pw", secret="s", **kw):
    state = UniverseState(("KOSPI",))
    state.rows, state.version = _rows(), 4
    return create_app(state, Auth(password=password, secret=secret), start_loop=False, **kw)


def _asgi(app, scope_type: str, path: str, cookie: bytes = b"") -> list:
    """The messages `app` sends for one raw ASGI call: the header bytes as a browser
    sends them, and the order of a WebSocket's accept and close (TestClient hides both)."""
    scope = {"type": scope_type, "asgi": {"version": "3.0"}, "http_version": "1.1", "path": path,
             "raw_path": path.encode(), "query_string": b"", "root_path": "", "scheme": "http",
             "headers": [(b"cookie", cookie)] if cookie else [], "server": ("test", 80),
             "client": ("test", 1), "method": "GET", "subprotocols": []}
    first = {"http": {"type": "http.request", "body": b"", "more_body": False},
             "websocket": {"type": "websocket.connect"}}[scope_type]
    sent = []

    async def call():
        inbox = [first]

        async def receive():
            if inbox:
                return inbox.pop(0)
            await asyncio.sleep(3600)

        async def send(message):
            sent.append(message)
        await asyncio.wait_for(app(scope, receive, send), 5)
    asyncio.run(call())
    return sent


def _login(client, password="pw") -> str:
    r = client.post("/api/login", json={"password": password})
    assert r.status_code == 200
    return r.cookies[COOKIE]


class TestSessionFollowsThePassword(unittest.TestCase):
    """codex P0 1: with NEXUS_WEB_SECRET kept, a session outlived the password."""

    def test_a_changed_or_removed_password_ends_the_sessions(self):
        token = Auth(password="pw", secret="s").new_session()
        self.assertTrue(Auth(password="pw", secret="s").valid(token))        # a restart alone keeps it
        self.assertFalse(Auth(password="other", secret="s").valid(token))
        self.assertFalse(Auth(password="", secret="s").valid(token))

    def test_no_password_refuses_even_its_own_token(self):
        auth = Auth(password="", secret="s")
        self.assertFalse(auth.valid(auth.new_session()))

    def test_http_and_websocket_refuse_the_old_cookie(self):
        token = _login(TestClient(_app()))
        for password in ("", "changed"):
            client = TestClient(_app(password=password))
            client.cookies.set(COOKIE, token)
            self.assertEqual(client.get("/api/universe").status_code, 401, password)
            self.assertEqual(client.get("/api/session").status_code, 401, password)
            with self.assertRaises(WebSocketDisconnect) as caught:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
            self.assertEqual(caught.exception.code, 4401, password)


class TestCookieDigits(unittest.TestCase):
    """gemini P0 2: str.isdigit() takes "²" and "٢", and signing them raised."""

    def test_non_ascii_digits_are_no_session(self):
        auth = Auth(password="pw", secret="s")
        for token in ("².abc", "٢.abc", "１２３.abc"):
            self.assertFalse(auth.valid(token), token)

    def test_the_route_answers_401_not_500(self):
        sent = _asgi(_app(), "http", "/api/universe", f"{COOKIE}=\u00b2.abc".encode("latin-1"))
        self.assertEqual([m["status"] for m in sent if m["type"] == "http.response.start"], [401])


class TestWebSocketRefusal(unittest.TestCase):
    """codex P1 8 / gemini P1 1: a close before accept is an HTTP 403; the browser saw
    code 1006 and reconnected for ever."""

    def test_no_session_is_closed_with_4401_after_the_handshake(self):
        sent = _asgi(_app(), "websocket", "/ws")
        self.assertEqual([m["type"] for m in sent], ["websocket.accept", "websocket.close"])
        self.assertEqual(sent[1]["code"], 4401)

    def test_session_route(self):
        client = TestClient(_app())
        self.assertEqual(client.get("/api/session").status_code, 401)
        _login(client)
        self.assertEqual(client.get("/api/session").json(), {"ok": True})


class TestLogoutCookie(unittest.TestCase):
    """gemini P1 5: the deleting Set-Cookie carries the attributes the login set."""

    def test_logout_repeats_the_login_attributes(self):
        client = TestClient(_app(secure_cookie=True), base_url="https://testserver")
        header = client.post("/api/logout").headers["set-cookie"].lower()
        for part in (f"{COOKIE}=", "max-age=0", "httponly", "samesite=strict", "secure", "path=/"):
            self.assertIn(part, header)


class TestWebCredentialsStayOutOfTests(unittest.TestCase):
    """codex P0 3: NEXUS_WEB_PASSWORD / NEXUS_WEB_SECRET set on the machine reached the
    tests and the child processes."""
    NAMES = ("NEXUS_WEB_PASSWORD", "NEXUS_WEB_SECRET")

    def test_child_env_drops_them(self):
        from tests.subprocess_isolation import SECRET_ENV, child_env
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict.fromkeys(self.NAMES, "fake")):
            env = child_env(tmp)
        for name in self.NAMES:
            self.assertIn(name, SECRET_ENV)
            self.assertNotIn(name, env)

    def test_inner_no_web_credentials_in_a_test(self):
        """Also run by the next test in a pytest of its own, with both names set."""
        for name in self.NAMES:
            self.assertNotIn(name, os.environ)
        self.assertFalse(Auth().enabled)

    def test_a_pytest_run_with_them_set_does_not_see_them(self):
        env = dict(os.environ, **dict.fromkeys(self.NAMES, "fake-value"))
        inner = f"{Path(__file__).name}::{type(self).__name__}::test_inner_no_web_credentials_in_a_test"
        out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", inner],
                             cwd=Path(__file__).parent, env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("1 passed", out.stdout)
