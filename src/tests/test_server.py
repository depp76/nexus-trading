"""tests/test_server.py — the web server skeleton (src/server, roadmap 4-1, 2026-12-17):
JSON conversion, the login, the routes, the WebSocket notice and the Universe state's
full load / minute tick. No network: services are patched, the minute loop is off."""
import asyncio
import datetime as dt
import math
import unittest
from dataclasses import dataclass
from typing import NamedTuple
from unittest.mock import patch

import polars as pl
from fastapi.testclient import TestClient

from server.app import create_app, seconds_to_next_minute, sleep_to_next_minute
from server.auth import COOKIE, Auth
from server.jsonable import frame_columns, to_jsonable
from server.state import UniverseState


class TestJsonable(unittest.TestCase):
    def test_nan_dates_numpy_dataclasses_namedtuples(self):
        import numpy as np

        @dataclass
        class Line:
            key: str
            values: list

        class Pair(NamedTuple):
            a: float
            b: dt.date
        got = to_jsonable({"nan": math.nan, "inf": -math.inf, "d": dt.date(2026, 12, 17),
                           "n": np.float64(1.5), "i": np.int64(3), "line": Line("k", [1.0, math.nan]),
                           "pair": Pair(2.0, dt.date(2026, 1, 2)), "t": (1, 2)})
        self.assertEqual(got, {"nan": None, "inf": None, "d": "2026-12-17", "n": 1.5, "i": 3,
                               "line": {"key": "k", "values": [1.0, None]},
                               "pair": {"a": 2.0, "b": "2026-01-02"}, "t": [1, 2]})

    def test_frame_columns(self):
        df = pl.DataFrame({"Date": [dt.date(2026, 1, 2)], "Close": [float("nan")]})
        self.assertEqual(frame_columns(df), {"Date": ["2026-01-02"], "Close": [None]})
        self.assertIsNone(frame_columns(None))


class TestAuth(unittest.TestCase):
    def test_password_and_session(self):
        now = [1000.0]
        auth = Auth(password="pw", secret="s", clock=lambda: now[0])
        self.assertTrue(auth.check_password("pw"))
        self.assertFalse(auth.check_password("PW"))
        token = auth.new_session()
        self.assertTrue(auth.valid(token))
        self.assertFalse(auth.valid(token[:-1] + ("0" if token[-1] != "0" else "1")))
        self.assertFalse(Auth(password="pw", secret="other").valid(token))
        now[0] += 31 * 24 * 3600
        self.assertFalse(auth.valid(token))

    def test_no_password_means_no_login(self):
        auth = Auth(password="", secret="s")
        self.assertFalse(auth.enabled)
        self.assertFalse(auth.check_password(""))


class TestMinute(unittest.TestCase):
    def test_seconds_to_next_minute(self):
        self.assertEqual(seconds_to_next_minute(dt.datetime(2026, 12, 17, 9, 0, 45)), 15.0)
        self.assertEqual(seconds_to_next_minute(dt.datetime(2026, 12, 17, 9, 0, 0)), 60.0)

    def _sleep(self, start, wake_early=0.003, now=None):
        """sleep_to_next_minute on a fake wall clock whose sleeps end `wake_early` s too soon
        (asyncio's timer against the wall clock, seen 2026-12-18); returns the time it ended and the sleeps."""
        clock = [start]
        slept = []

        async def fake_sleep(seconds):
            slept.append(seconds)
            clock[0] += dt.timedelta(seconds=max(seconds - wake_early, 0.001))

        with patch("server.app.asyncio.sleep", fake_sleep):
            asyncio.run(sleep_to_next_minute(lambda: clock[0], now))
        return clock[0], slept

    def test_an_early_wake_sleeps_the_rest_of_the_minute(self):
        # It ended a hair before 9:01 once; the next step's "next :00" was then 9:01 again and
        # the minute's step ran twice, 1 ms apart.
        end, slept = self._sleep(dt.datetime(2026, 12, 17, 9, 0, 45))
        self.assertGreaterEqual(end, dt.datetime(2026, 12, 17, 9, 1))
        self.assertLess(end, dt.datetime(2026, 12, 17, 9, 1, 1))
        self.assertGreater(len(slept), 1)
        # The step after it then aims at 9:02, not 9:01 again.
        end2, _ = self._sleep(end)
        self.assertGreaterEqual(end2, dt.datetime(2026, 12, 17, 9, 2))

    def test_the_minute_after_the_time_given(self):
        # The backup loop sleeps from the time it checked, not a later reading.
        end, _ = self._sleep(dt.datetime(2026, 12, 17, 9, 1, 0, 500), wake_early=0,
                             now=dt.datetime(2026, 12, 17, 9, 0, 59))
        self.assertEqual(end, dt.datetime(2026, 12, 17, 9, 1, 0, 500))      # 9:01 already reached

    def test_a_clock_set_back_aims_at_the_new_minute(self):
        clock = [dt.datetime(2026, 12, 17, 9, 0, 30)]
        slept = []

        async def fake_sleep(seconds):
            slept.append(seconds)
            if len(slept) == 1:
                clock[0] = dt.datetime(2026, 12, 17, 8, 0, 10)    # set back an hour while asleep
            else:
                clock[0] += dt.timedelta(seconds=seconds)

        with patch("server.app.asyncio.sleep", fake_sleep):
            asyncio.run(sleep_to_next_minute(lambda: clock[0]))
        self.assertEqual(clock[0], dt.datetime(2026, 12, 17, 8, 1))
        self.assertEqual(slept, [30.0, 50.0])


def _rows(price=100.0):
    return [{"ticker": "^KS11", "is_index": True, "price": 2500.0},
            {"ticker": "005930", "market": "KOSPI", "price": price, "per": math.nan}]


class TestUniverseState(unittest.TestCase):
    def test_tick_before_a_load_is_the_full_load(self):
        state = UniverseState(("KOSPI",))
        with patch("services.universe.load_universe", return_value=(_rows(), [])) as load:
            self.assertTrue(state.tick())
        load.assert_called_once()
        self.assertTrue(state.loaded)
        self.assertEqual(state.version, 1)

    def test_tick_refreshes_copies_and_keeps_rows_on_error(self):
        state = UniverseState(("KOSPI",))
        state.rows, state.loaded = _rows(), True
        original = state.rows

        def refresh(rows, on_status=None):
            rows[1]["price"] = 101.0
            return ""
        with patch("services.universe.refresh_quotes", side_effect=refresh):
            self.assertTrue(state.tick())
        self.assertEqual(state.rows[1]["price"], 101.0)
        self.assertEqual(original[1]["price"], 100.0)          # the rows a reader holds are not changed under it
        with patch("services.universe.refresh_quotes", return_value="no quotes"):
            self.assertFalse(state.tick())
        self.assertEqual((state.rows[1]["price"], state.error, state.version), (101.0, "no quotes", 1))

    def test_a_failed_part_keeps_its_old_rows_in_order(self):
        state = UniverseState(("KOSPI", "KOSDAQ"))
        state.rows = [{"ticker": "^KS11", "is_index": True}, {"ticker": "A", "market": "KOSPI"},
                      {"ticker": "B", "market": "KOSDAQ"}]
        state.loaded = True
        new = [{"ticker": "^KS11", "is_index": True}, {"ticker": "A2", "market": "KOSPI"}]
        with patch("services.universe.load_universe", return_value=(new, ["KOSDAQ"])):
            self.assertTrue(state.full_load())
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "A2", "B"])
        self.assertIn("KOSDAQ", state.error)

    def test_a_busy_state_skips_the_tick(self):
        state = UniverseState(("KOSPI",))
        state.loaded = True
        state._lock.acquire()
        try:
            with patch("services.universe.refresh_quotes") as refresh:
                self.assertFalse(state.tick())
            refresh.assert_not_called()
        finally:
            state._lock.release()


class TestRoutes(unittest.TestCase):
    def setUp(self):
        self.state = UniverseState(("KOSPI",))
        self.state.rows, self.state.loaded, self.state.version = _rows(), True, 4
        self.app = create_app(self.state, Auth(password="pw", secret="s"), start_loop=False)
        self.client = TestClient(self.app)

    def _login(self):
        r = self.client.post("/api/login", json={"password": "pw"})
        self.assertEqual(r.status_code, 200)
        self.assertIn(COOKIE, r.cookies)

    def test_health_needs_no_login(self):
        # The error text and the retry status too since 2026-12-17 (a boot before the network).
        with patch("data_fetcher.open_file_count", return_value=41):
            got = self.client.get("/api/health").json()
        self.assertEqual(got, {
            "ok": True, "loaded": True, "version": 4, "error": "",
            "retry": {"waiting_for_network": False, "waiting_since": None, "failures": 0, "failed_parts": [],
                      "missing_indices": [], "network_down": False, "next_retry_at": None},
            # Since 2026-12-18 (Fable review): the loops that died and were started again.
            "loop_restarts": {},
            # Since 2026-12-19 (docs/ui.md 8.202): open files and the dropped connections closed.
            "open_files": 41, "connections": {"pruned": 0, "last_pruned": 0},
            # Always there since 2026-12-22 (docs/ui.md 8.228), off in the tests (conftest).
            "news": {"enabled": False, "running": False, "labels": None, "last_run": None, "error": ""}})

    def test_universe_needs_the_login_and_gives_plain_json(self):
        self.assertEqual(self.client.get("/api/universe").status_code, 401)
        self.assertEqual(self.client.post("/api/login", json={"password": "no"}).status_code, 401)
        self._login()
        got = self.client.get("/api/universe").json()
        self.assertEqual(got["version"], 4)
        self.assertIsNone(got["rows"][1]["per"])               # NaN as null
        self.client.post("/api/logout")
        self.assertEqual(self.client.get("/api/universe").status_code, 401)

    def test_chart(self):
        from services.chart import StockChart
        df = pl.DataFrame({"Date": [dt.date(2026, 1, 2)], "Close": [1.0]})
        self._login()
        with patch("services.chart.load_stock_chart", return_value=StockChart(df, "", [], [], [])) as load:
            got = self.client.get("/api/chart", params={"ticker": "005930", "market": "KOSPI"}).json()
        load.assert_called_once_with("005930", "KOSPI", None)
        self.assertEqual(got["frame"], {"Date": ["2026-01-02"], "Close": [1.0]})
        self.assertEqual(got["error"], "")

    def test_websocket_needs_the_login_and_hears_the_version(self):
        from starlette.websockets import WebSocketDisconnect
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws") as ws:
                ws.receive_json()
        self._login()
        with self.client.websocket_connect("/ws") as ws:
            self.assertEqual(ws.receive_json(), {"type": "universe", "version": 4, "error": "", "status": ""})


class TestServerLayer(unittest.TestCase):
    def test_the_server_loads_no_qt(self):
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from tests.subprocess_isolation import child_env
        code = ("import sys, server.app, server.__main__; "
                "print(sorted({m.split('.')[0] for m in sys.modules} & {'PyQt6', 'ui', 'threads', 'matplotlib'}))")
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                                 env=child_env(tmp), capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip().splitlines()[-1], "[]")
