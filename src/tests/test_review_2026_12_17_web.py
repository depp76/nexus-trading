"""tests/test_review_2026_12_17_web.py — the fixes for the two reviews of the web server
branch (`code review/codex.md`, `code review/gemini.md`, 2026-12-17): the session's tie to
the password, the WebSocket's refusal, the test isolation of the web credentials, the
Universe state's locking / failure notices / reload schedule / index valuation, the chart
route's shared load and the server's start-up. No network: services are patched."""
import asyncio
import datetime as dt
import logging
import os
import subprocess
import sys
import tempfile
import threading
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


class _Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def add(self, **kw):
        self.now += dt.timedelta(**kw)


def _market(market, n=3):
    return [{"ticker": f"{market}{i}", "market": market, "price": 10.0} for i in range(n)]


INDEX = [{"ticker": "^KS11", "is_index": True, "price": 2500.0}, {"ticker": "^KQ11", "is_index": True, "price": 800.0}]


class TestFullLoadSchedule(unittest.TestCase):
    """codex P1 4: indices alone counted as loaded and the missing markets never came;
    the next good tick wiped the error; nothing was loaded again on a new day."""

    def setUp(self):
        self.clock = _Clock(dt.datetime(2026, 12, 17, 9, 0, 0))
        self.state = UniverseState(("KOSPI", "KOSDAQ"), clock=self.clock)

    def _tick(self, load=None, quotes=""):
        with patch("services.universe.load_universe", return_value=load) as loader, \
                patch("services.universe.refresh_quotes", return_value=quotes) as refresh:
            self.state.tick()
        return loader.call_count, refresh.call_count

    def test_a_missed_part_is_loaded_again_after_the_retry_time(self):
        # The retry's time is RETRY_FIRST_S since 2026-12-17 (600 s before: a boot before the
        # network waited ten minutes and more for KOSPI / KOSDAQ); the quotes go on before it.
        self.assertEqual(self._tick(load=(list(INDEX), ["KOSPI", "KOSDAQ"])), (1, 0))
        self.assertTrue(self.state.loaded)
        self.assertIn("KOSPI", self.state.error)
        self.clock.add(seconds=UniverseState.RETRY_FIRST_S - 1)
        self.assertEqual(self._tick(), (0, 1))                       # the quotes meanwhile ...
        self.assertIn("KOSPI", self.state.error)                     # ... and the load's error stays
        self.clock.add(seconds=1)
        full = list(INDEX) + _market("KOSPI") + _market("KOSDAQ")
        self.assertEqual(self._tick(load=(full, [])), (1, 0))
        self.assertEqual(self.state.error, "")
        self.assertEqual({r.get("market") for r in self.state.rows}, {None, "KOSPI", "KOSDAQ"})
        self.clock.add(minutes=1)
        self.assertEqual(self._tick(), (0, 1))                       # complete: quotes only from here

    def test_a_new_day_is_one_full_load(self):
        full = list(INDEX) + _market("KOSPI") + _market("KOSDAQ")
        self.assertEqual(self._tick(load=(full, [])), (1, 0))
        self.clock.add(hours=14, minutes=59)                         # 23:59 the same day
        self.assertEqual(self._tick(), (0, 1))
        self.clock.add(minutes=1)                                    # 00:00
        self.assertEqual(self._tick(load=(full, [])), (1, 0))
        self.clock.add(minutes=1)
        self.assertEqual(self._tick(), (0, 1))

    def test_a_new_day_load_that_fails_keeps_the_rows_and_waits_for_the_retry(self):
        full = list(INDEX) + _market("KOSPI") + _market("KOSDAQ")
        self._tick(load=(full, []))
        version, updated = self.state.version, self.state.updated_at
        self.clock.add(days=1)
        self.assertEqual(self._tick(load=([], ["Indices", "KOSPI", "KOSDAQ"])), (1, 0))
        self.assertEqual((len(self.state.rows), self.state.version, self.state.updated_at), (8, version, updated))
        self.assertIn("KOSDAQ", self.state.error)
        self.clock.add(seconds=UniverseState.RETRY_FIRST_S - 1)
        self.assertEqual(self._tick(), (0, 1))                       # not a full load at every tick
        self.clock.add(seconds=1)
        self.assertEqual(self._tick(load=(full, [])), (1, 0))
        self.assertEqual(self.state.error, "")

    def test_a_tick_error_goes_with_the_next_good_tick(self):
        self._tick(load=(list(INDEX) + _market("KOSPI") + _market("KOSDAQ"), []))
        self.clock.add(minutes=1)
        self._tick(quotes="no quotes")
        self.assertEqual(self.state.error, "no quotes")
        self.clock.add(minutes=1)
        self._tick()
        self.assertEqual(self.state.error, "")


class TestSnapshotLocking(unittest.TestCase):
    """gemini P0 1: snapshot() copied the progress dict while the load's workers wrote
    it, and read the fields of a commit half done."""

    def test_snapshot_waits_for_a_commit_and_is_one_consistent_set(self):
        state = UniverseState(("KOSPI",))
        inside, go = threading.Event(), threading.Event()
        seen = []

        def clock():
            # _changed() asks the time in the middle of a commit: rows new, updated_at old.
            if threading.current_thread() is writer:
                inside.set()
                go.wait(5)
            return dt.datetime(2026, 12, 17, 9, 0)
        state._clock = dt.datetime.now
        with patch("services.universe.load_universe", return_value=(_rows(), [])):
            writer = threading.Thread(target=state.full_load)
            state._clock = clock
            writer.start()
            # The first clock() call is the load's start time; let it pass, then wait for the commit's.
            self.assertTrue(inside.wait(5))
            inside.clear()
            go.set()
            go.clear()
            self.assertTrue(inside.wait(5))
            reader = threading.Thread(target=lambda: seen.append(state.snapshot()))
            reader.start()
            reader.join(0.3)
            self.assertTrue(reader.is_alive(), "snapshot() did not wait for the commit")
            go.set()
            writer.join(5)
            reader.join(5)
        self.assertEqual((seen[0]["version"], len(seen[0]["rows"]), seen[0]["updated_at"]),
                         (1, 2, dt.datetime(2026, 12, 17, 9, 0)))

    def test_progress_and_snapshots_at_once(self):
        state = UniverseState(("KOSPI",))
        errors, stop = [], threading.Event()

        def write():
            i = 0
            while not stop.is_set():
                i += 1
                state._on_progress(f"part{i % 5000}", i, 5000)
                if i % 5000 == 0:
                    with state._state_lock:
                        state._progress = {}

        def read():
            try:
                for _ in range(3000):
                    state.snapshot()
            except RuntimeError as e:
                errors.append(e)
        writers = [threading.Thread(target=write) for _ in range(2)]
        readers = [threading.Thread(target=read) for _ in range(4)]
        for t in writers + readers:
            t.start()
        for t in readers:
            t.join(30)
        stop.set()
        for t in writers:
            t.join(5)
        self.assertEqual(errors, [])


def _valued_stocks(market, n, price=100.0):
    """n rows worth 10 shares each: EPS 10 and BPS 50 at price 100 -> PER 10, PBR 2."""
    return [{"ticker": f"{market}{i}", "market": market, "name": f"{market} {i}", "price": price,
             "cap_price": price, "market_cap": price * 10, "eps_trailing": 10.0, "eps_forward": 20.0,
             "bps_trailing": 50.0} for i in range(n)]


class TestIndexValuationOnTheServer(unittest.TestCase):
    """codex P1 5 / gemini P1 2: the web index rows had no PER / PBR (the desktop sums
    them in UniverseTab._value_indices)."""

    def _desktop(self, rows, members):
        from services.index_valuation import apply_index_valuation
        rows = [dict(r) for r in rows]
        apply_index_valuation(rows, members)
        return rows[0]

    def test_load_and_tick_value_the_index_rows_as_the_desktop_does(self):
        from services.index_valuation import MIN_MEMBERS
        loaded = [{"ticker": "^KS11", "is_index": True, "price": 2500.0},
                  {"ticker": "^GSPC", "is_index": True, "price": 6000.0}] + _valued_stocks("KOSPI", MIN_MEMBERS)
        state = UniverseState(("KOSPI",))
        with patch("services.universe.load_universe", return_value=([dict(r) for r in loaded], [])):
            self.assertTrue(state.full_load())
        ks = state.rows[0]
        self.assertEqual((ks["trailing_per"], ks["forward_per"], ks["trailing_pbr"]), (10.0, 5.0, 2.0))
        self.assertEqual(ks, self._desktop(loaded, {"KOSDAQ": []}))
        self.assertIsNone(state.rows[1].get("trailing_per"))        # S&P 500: not asked yet
        held = state.rows

        def refresh(rows, on_status=None):
            for r in rows[2:]:
                r["price"] = 200.0                                   # the cap stands at cap_price 100
            return ""
        with patch("services.universe.refresh_quotes", side_effect=refresh):
            self.assertTrue(state.tick())
        self.assertEqual((state.rows[0]["trailing_per"], state.rows[0]["trailing_pbr"]), (20.0, 4.0))
        self.assertEqual(held[0]["trailing_per"], 10.0)             # a reader's rows are not changed under it

    def test_a_switched_off_market_is_valued_from_its_fetched_members(self):
        from services.index_valuation import MIN_MEMBERS
        clock = _Clock(dt.datetime(2026, 12, 17, 9, 0))
        state = UniverseState(("KOSPI",), clock=clock)
        loaded = [{"ticker": "^KQ11", "is_index": True, "price": 700.0}, {"ticker": "^GSPC", "is_index": True, "price": 6000.0},
                  *_valued_stocks("KOSPI", 3)]
        with patch("services.universe.load_universe", return_value=(loaded, [])):
            state.full_load()
        us = {"^GSPC": {"trailing_per": 22.2, "trailing_pbr": 4.89, "etf": "SPY"}}
        answers = {"US": (us, False), "KOSDAQ": _valued_stocks("KOSDAQ", MIN_MEMBERS)}
        with patch("services.universe.index_members", side_effect=lambda due: {m: answers[m] for m in due}) as ask:
            self.assertTrue(state.refresh_index_members())
            self.assertEqual(sorted(ask.call_args[0][0]), ["KOSDAQ", "US"])
            self.assertEqual((state.rows[0]["trailing_per"], state.version), (10.0, 2))
            self.assertEqual(state.rows[0], self._desktop(loaded, {"US": us, "KOSDAQ": answers["KOSDAQ"]}))
            self.assertEqual((state.rows[1]["trailing_per"], state.rows[1]["forward_per"]), (22.2, None))
            self.assertFalse(state.refresh_index_members())          # nothing due yet
            self.assertEqual(ask.call_count, 1)
            clock.add(seconds=UniverseState.INDEX_MEMBERS_RETRY_S)   # the US ratios missed a part: due; KOSDAQ is not
            answers["US"] = ({"^GSPC": {**us["^GSPC"], "forward_per": 17.0, "fn": 500}}, True)
            self.assertTrue(state.refresh_index_members())
            self.assertEqual(ask.call_args[0][0], ["US"])
            self.assertEqual(state.rows[1]["forward_per"], 17.0)
            clock.add(seconds=UniverseState.INDEX_MEMBERS_S)
            state.refresh_index_members()
            self.assertEqual(ask.call_args[0][0], ["KOSDAQ"])        # the whole US answer holds for hours
            clock.add(seconds=UniverseState.US_VALUATION_S)
            state.refresh_index_members()
            self.assertIn("US", ask.call_args[0][0])
        with patch("services.universe.refresh_quotes", return_value=""):
            state.tick()
        self.assertEqual(state.rows[0]["trailing_per"], 10.0)        # kept through a tick


class _Socket:
    def __init__(self, stuck=False, broken=False):
        self.stuck, self.broken, self.got, self.closed = stuck, broken, [], False

    async def send_json(self, message):
        if self.broken:
            raise RuntimeError("closed")
        if self.stuck:
            await asyncio.sleep(3600)
        self.got.append(message)

    async def close(self, code=1000):
        self.closed = True


class TestNotices(unittest.TestCase):
    """codex P1 6, 7: a failure changed no version and reached no browser; one stalled
    socket held back every other notice and the next tick."""

    def test_a_stalled_or_closed_socket_is_dropped_and_the_others_hear(self):
        from server.app import Hub
        hub = Hub(send_timeout=0.05)
        good, stuck, broken = _Socket(), _Socket(stuck=True), _Socket(broken=True)
        hub.sockets.update({good, stuck, broken})

        async def run():
            await asyncio.wait_for(hub.broadcast({"n": 1}), 2)
            await asyncio.wait_for(hub.broadcast({"n": 2}), 2)
        asyncio.run(run())
        self.assertEqual(good.got, [{"n": 1}, {"n": 2}])
        self.assertEqual(hub.sockets, {good})
        self.assertTrue(stuck.closed)

    def test_failure_and_recovery_are_announced(self):
        clock = _Clock(dt.datetime(2026, 12, 17, 9, 0, 0))
        state = UniverseState(("KOSPI",), clock=clock)
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=False)
        socket = _Socket()
        app.state.hub.sockets.add(socket)

        def step(load=None, quotes=None):
            with patch("services.universe.load_universe", return_value=load), \
                    patch("services.universe.refresh_quotes", return_value=quotes):
                asyncio.run(app.state.run_and_announce(state.tick))
            snap = state.snapshot()
            return [(m["version"], m["error"]) for m in socket.got], snap["error"], snap["updated_at"]

        heard, error, updated = step(load=([], ["Indices", "KOSPI"]))            # the first load fails
        self.assertEqual(len(heard), 1)
        self.assertEqual((heard[0][0], heard[0][1], updated), (0, error, None))
        self.assertIn("KOSPI", error)
        clock.add(seconds=UniverseState.RETRY_FIRST_S)                          # the retry's time (2026-12-17)
        heard, error, loaded_at = step(load=(_rows(), []))                       # ... then comes
        self.assertEqual((heard[1], error), ((1, ""), ""))
        self.assertIsNotNone(loaded_at)
        heard, error, updated = step(quotes="no quotes")                         # a tick fails
        self.assertEqual((heard[2], error, updated), ((1, "no quotes"), "no quotes", loaded_at))
        self.assertEqual(len(state.rows), 2)                                     # the rows stay
        heard, _error, _updated = step(quotes="no quotes")                       # ... again: nothing new to say
        self.assertEqual(len(heard), 3)
        heard, error, _updated = step(quotes="")                                 # ... and recovers
        self.assertEqual((heard[3], error), ((2, ""), ""))

    def test_the_minute_loop_ends_with_the_app(self):
        """gemini P1 5: the cancelled loop task is awaited."""
        state = UniverseState(("KOSPI",))
        started, release = threading.Event(), threading.Event()

        def load(*args, **kw):
            started.set()
            release.wait(5)
            return _rows(), []
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=True)

        async def run():
            async with app.router.lifespan_context(app):
                task = app.state.loop_task
                await asyncio.to_thread(started.wait, 5)
                release.set()
                self.assertFalse(task.done())
            return task.done()         # with no turn of the event loop in between
        with patch("services.universe.load_universe", side_effect=load), \
                patch("services.universe.refresh_quotes", return_value=""), \
                patch("services.universe.index_members", return_value={}):
            self.assertTrue(asyncio.run(run()))


class TestChartRequestsShareOneLoad(unittest.TestCase):
    """codex P1 11: two devices opening the same chart asked every source twice."""

    def test_concurrent_identical_requests_run_one_load(self):
        import httpx
        import polars as pl
        from services.chart import StockChart
        calls, release = [], threading.Event()

        def load(ticker, market, variant):
            calls.append((ticker, market, variant))
            release.wait(5)
            return StockChart(pl.DataFrame({"Date": [dt.date(2026, 1, 2)], "Close": [float(len(calls))]}), "", [], [], [])

        app = _app()
        token = Auth(password="pw", secret="s").new_session()

        async def run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", cookies={COOKIE: token}) as c:
                same = [asyncio.ensure_future(c.get("/api/chart", params={"ticker": "005930", "market": "KOSPI"}))
                        for _ in range(2)]
                other = asyncio.ensure_future(c.get("/api/chart", params={"ticker": "000660", "market": "KOSPI"}))
                for _ in range(200):
                    if len(calls) >= 2:
                        break
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)
                release.set()
                first = [r.json() for r in await asyncio.gather(*same, other)]
                later = (await c.get("/api/chart", params={"ticker": "005930", "market": "KOSPI"})).json()
                return first, later
        with patch("services.chart.load_stock_chart", side_effect=load):
            (a, b, _c), later = asyncio.run(run())
        self.assertEqual(sorted(calls[:2]), [("000660", "KOSPI", None), ("005930", "KOSPI", None)])
        self.assertEqual(a, b)
        self.assertEqual(len(calls), 3)                    # the later request loads again: nothing is cached
        self.assertEqual(later["frame"]["Close"], [3.0])


class TestServerStartPreparesTheDatabase(unittest.TestCase):
    """codex P1 10 / gemini P1 3: in a new data folder the first chart created an empty
    portfolio.db and logged "no such table: trades" at every chart."""

    def test_held_buys_reads_a_prepared_database_without_a_warning(self):
        import polars as pl
        import trade_db
        from server.__main__ import prepare_data
        from services.chart import held_buys
        self.assertFalse(os.path.exists(trade_db._DB_FILE))
        prepare_data()
        df = pl.DataFrame({"Date": [dt.date(2026, 1, 2)], "Close": [1.0]})
        with self.assertNoLogs("services.chart", level=logging.WARNING):
            self.assertEqual(held_buys("005930", df), [])
        self.assertEqual(trade_db.load_all_trades(), [])

    def test_main_prepares_before_it_serves(self):
        import server.__main__ as entry
        order = []
        with patch.object(entry, "load_dotenv"), patch.object(entry, "_setup_logging"), \
                patch.object(entry, "prepare_data", side_effect=lambda: order.append("prepare")), \
                patch("uvicorn.run", side_effect=lambda *a, **k: order.append("serve")), \
                patch("server.app.create_app"):
            entry.main()
        self.assertEqual(order, ["prepare", "serve"])
