"""The Trading Universe's web features beyond the rows (2026-12-18): 종목 추가 / 유니버스에서
제거 (custom_settings.json added / deleted, kept by the full load), the ATR period and the 전략
신호 conditions (custom_settings.json atr_period / signals), the 전략 신호 runs, the ATR% chart
and the AI report routes. No network: services are patched."""
import datetime as dt
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import paths
from server.app import create_app
from server.auth import Auth
from server.signals_state import SignalsState, picks_view
from server.state import UniverseState
from services import highlights as hl
from services import universe as svc


def _rows():
    return [{"ticker": "^KS11", "is_index": True, "index_order": 0, "market": "Index", "price": 2500.0},
            {"ticker": "005930", "market": "KOSPI", "market_cap": 9e14, "price": 100.0},
            {"ticker": "000660", "market": "KOSPI", "market_cap": 5e14, "price": 200.0}]


class _TempSettings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "custom_settings.json")
        patcher = patch.object(paths, "CUSTOM_SETTINGS_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)


class TestSettings(_TempSettings):
    def test_added_and_deleted_as_the_desktop_keeps_them(self):
        self.write({"highlights": {"A": "On"}, "deleted": ["X"], "added": [{"market": "KOSPI", "ticker": "Y"}]})
        hl.save_added("US", "X")
        self.assertEqual(self.read()["deleted"], [])
        self.assertEqual(self.read()["added"], [{"market": "KOSPI", "ticker": "Y"}, {"market": "US", "ticker": "X"}])
        hl.save_deleted("Y")
        self.assertEqual(hl.load_added_deleted(), ([{"market": "US", "ticker": "X"}], {"Y"}))
        self.assertEqual(self.read()["highlights"], {"A": "On"})          # other keys kept

    def test_prefs_clean_and_migrate(self):
        self.write({"atr_period": 14.0, "signals": {"on": {"tper": [0, 12], "ma50div": [None, 100], "bogus": [1, 2]},
                                                    "off": {"tper": [1, 2], "cap": [None, None]}}})
        got = hl.load_prefs()
        self.assertEqual(got["atr_period"], 14)
        self.assertEqual(got["signals"], {"on": {"tper": [0.0, 12.0], "ma60div": [None, 100.0]}, "off": {}})
        self.assertEqual(hl.save_prefs(atr_period=20)["atr_period"], 20)
        with self.assertRaises(ValueError):
            hl.save_prefs(atr_period=10)
        self.assertEqual(self.read()["signals"]["on"]["tper"], [0, 12])   # untouched when not given


class TestUserRows(_TempSettings):
    def test_full_load_drops_deleted_and_fetches_added(self):
        self.write({"deleted": ["000660"], "added": [{"market": "US", "ticker": "AAPL"}]})
        aapl = {"ticker": "AAPL", "market": "NASDAQ", "market_cap": 3e15, "price": 1.0}
        state = UniverseState(("KOSPI",))
        with patch("services.universe.load_universe", return_value=(_rows(), [])), \
                patch("services.universe.fetch_single", return_value=(aapl, "")) as fetch:
            self.assertTrue(state.full_load())
        fetch.assert_called_once_with("US", "AAPL")
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "005930", "AAPL"])
        # A failed re-fetch keeps the row it had; switching the market off keeps it too.
        with patch("services.universe.load_universe", return_value=(_rows(), [])), \
                patch("services.universe.fetch_single", return_value=(None, "timeout")):
            state.full_load()
        self.assertIn("AAPL", [r["ticker"] for r in state.rows])
        state.set_markets(("KOSDAQ",))
        with patch("services.universe.load_universe", return_value=([], [])):
            state.apply_markets()
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "AAPL"])

    def test_add_and_remove(self):
        state = UniverseState(("KOSPI",))
        state.rows, state.loaded = _rows(), True
        new = {"ticker": "035420", "market": "KOSPI", "market_cap": 6e14}
        with patch("services.universe.fetch_single", return_value=(new, "")):
            self.assertEqual(state.add_ticker("KOSPI", "035420"), (new, ""))
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "005930", "035420", "000660"])
        self.assertEqual(state.add_ticker("KOSPI", "005930"), (None, "already"))
        with patch("services.universe.fetch_single", return_value=(None, "")):
            self.assertEqual(state.add_ticker("KOSPI", "999999"), (None, "not found"))
        self.assertTrue(state.remove_ticker("035420"))
        self.assertFalse(state.remove_ticker("035420"))
        self.assertFalse(state.remove_ticker("^KS11"))                  # never an index row

    def test_sort_rows(self):
        rows = [{"ticker": "N", "market": "NYSE", "market_cap": 9e20}, {"ticker": "B", "market": "KOSDAQ", "market_cap": 1},
                {"ticker": "I2", "is_index": True, "index_order": 2}, {"ticker": "A", "market": "KOSPI", "market_cap": 1},
                {"ticker": "I1", "is_index": True, "index_order": 1}, {"ticker": "C", "market": "KOSPI", "market_cap": 5}]
        self.assertEqual([r["ticker"] for r in svc.sort_rows(rows)], ["I1", "I2", "C", "A", "B", "N"])


class TestSignalsState(unittest.TestCase):
    def picks(self, vid="C1"):
        name = SimpleNamespace(ticker="005930", name="삼성전자", value_label="+1.2")
        return SimpleNamespace(variant_id=vid, as_of=dt.date(2026, 12, 18), top=[name], bottom=[], regime_on=None,
                               uses_regime=False, n_universe=2, n_liquid=2, n_top_candidates=1, n_bottom_candidates=0)

    def test_run_is_kept_for_the_day(self):
        now = [dt.datetime(2026, 12, 18, 10)]
        state = SignalsState(lambda: _rows()[1:], clock=lambda: now[0], runner=lambda items, vid, **_: self.picks(vid))
        self.assertEqual(state.start("C1"), "started")
        self.assertEqual(state.start("C2"), "busy")
        self.assertEqual(state.start("C1"), "running")         # nothing more to schedule
        state.run("C1")
        view = state.view()
        self.assertEqual(view["running"], "")
        self.assertEqual(view["runs"]["C1"]["top"][0]["tag"].split()[0], "C1")
        self.assertEqual(state.start("C1"), "cached")
        now[0] += dt.timedelta(days=1)
        self.assertEqual(state.view()["runs"], {})
        with self.assertRaises(ValueError):
            state.start("ZZ")

    def test_failure_is_said(self):
        def boom(*_a, **_k):
            raise RuntimeError("no data")
        state = SignalsState(lambda: _rows()[1:], runner=boom)
        state.start("C1")
        state.run("C1")
        self.assertEqual(state.notice()["error"], "no data")
        self.assertEqual(state.view()["runs"], {})

    def test_picks_view(self):
        got = picks_view(self.picks())
        self.assertEqual(got["top"][0]["ticker"], "005930")
        self.assertEqual(got["top"][0]["tip"], "+1.2")
        self.assertIn("2026-12-18", got["status"])


class TestRoutes(_TempSettings):
    def setUp(self):
        super().setUp()
        self.state = UniverseState(("KOSPI",))
        self.state.rows, self.state.loaded = _rows(), True
        self.client = TestClient(create_app(self.state, Auth(password="pw", secret="s"), start_loop=False))

    def login(self):
        self.assertEqual(self.client.post("/api/login", json={"password": "pw"}).status_code, 200)

    def test_need_the_session(self):
        for method, path, body in (("post", "/api/universe/add", {"market": "KOSPI", "ticker": "1"}),
                                   ("post", "/api/universe/remove", {"ticker": "1"}),
                                   ("get", "/api/universe/prefs", None), ("get", "/api/universe/signals", None),
                                   ("get", "/api/atr-chart?ticker=005930", None),
                                   ("post", "/api/stock-report", {"ticker": "005930"})):
            r = getattr(self.client, method)(path, **({"json": body} if body else {}))
            self.assertEqual(r.status_code, 401, path)

    def test_add_remove(self):
        self.login()
        new = {"ticker": "035420", "name": "NAVER", "market": "KOSPI", "market_cap": 6e14}
        with patch("services.universe.fetch_single", return_value=(new, "")):
            got = self.client.post("/api/universe/add", json={"market": "KOSPI", "ticker": " 035420 "})
        self.assertEqual(got.json(), {"ticker": "035420", "name": "NAVER", "market": "KOSPI"})
        self.assertEqual(self.read()["added"], [{"market": "KOSPI", "ticker": "035420"}])
        self.assertEqual(self.client.post("/api/universe/add", json={"market": "KOSPI", "ticker": "005930"}).status_code, 409)
        self.assertEqual(self.client.post("/api/universe/add", json={"market": "NYSE", "ticker": "X"}).status_code, 400)
        self.assertEqual(self.client.post("/api/universe/remove", json={"ticker": "^KS11"}).status_code, 400)
        self.assertEqual(self.client.post("/api/universe/remove", json={"ticker": "035420"}).status_code, 200)
        self.assertEqual(self.read()["deleted"], ["035420"])
        self.assertEqual(self.read()["added"], [])
        self.assertNotIn("035420", [r["ticker"] for r in self.client.get("/api/universe").json()["rows"]])

    def test_prefs(self):
        self.login()
        self.assertEqual(self.client.get("/api/universe/prefs").json(),
                         {"atr_period": 20, "signals": {"on": {}, "off": {}}, "us_index": ""})
        got = self.client.post("/api/universe/prefs", json={"atr_period": 14, "signals": {"on": {"chg": [1, None]}}})
        self.assertEqual(got.json(), {"atr_period": 14, "signals": {"on": {"chg": [1.0, None]}, "off": {}}, "us_index": ""})
        # The part of the US market shown (docs/ui.md 8.242), "" back to all of it.
        for index in ("NASDAQ 100", ""):
            got = self.client.post("/api/universe/prefs", json={"us_index": index}).json()
            self.assertEqual((got["us_index"], got["atr_period"]), (index, 14))
        self.assertEqual(self.client.post("/api/universe/prefs", json={"us_index": "DOW"}).status_code, 400)
        self.assertEqual(self.client.post("/api/universe/prefs", json={"atr_period": 7}).status_code, 400)

    def test_atr_chart_and_report(self):
        self.login()
        data = {"dates": [dt.date(2026, 12, 17)], "close": [1.0], "atr": [0.1], "pct": [10.0], "rank": None, "period": 14}
        with patch("services.universe.atr_chart", return_value=(data, "")) as build:
            got = self.client.get("/api/atr-chart", params={"ticker": "005930", "period": 14}).json()
        build.assert_called_once_with("005930", 14)
        self.assertEqual(got["data"]["dates"], ["2026-12-17"])
        self.assertFalse(got["data"]["us"])
        self.assertEqual(self.client.get("/api/atr-chart", params={"ticker": "005930", "period": 5}).status_code, 400)
        with patch("gemini_helper.stock_report_summary", return_value="**좋음**") as report:
            got = self.client.post("/api/stock-report", json={"ticker": "005930"}).json()
        self.assertEqual(got["text"], "**좋음**")
        self.assertEqual(report.call_args.args[0]["ticker"], "005930")
        self.assertEqual(self.client.post("/api/stock-report", json={"ticker": "NOPE"}).status_code, 404)

    def test_signals_route(self):
        self.login()
        got = self.client.get("/api/universe/signals").json()
        self.assertIn("C1", [v["id"] for v in got["variants"]])
        self.assertEqual(self.client.post("/api/universe/signals", json={"variant": "ZZ"}).status_code, 400)

    def test_a_variant_already_running_is_not_scheduled_again(self):
        """codex.md 2026-12-18 P1: the Universe and a chart's 전략 점검 asking for one variant while it
        ran scheduled a second run, whose end cleared the first's running state."""
        signals = self.client.app.state.signals
        self.login()
        self.assertEqual(signals.start("C1"), "started")          # a run under way (the first request)
        with patch.object(signals, "run") as run:
            again = self.client.post("/api/universe/signals", json={"variant": "C1"})
            other = self.client.post("/api/universe/signals", json={"variant": "C2"})
        self.assertEqual((again.json(), other.status_code), ({"status": "running"}, 409))
        run.assert_not_called()
