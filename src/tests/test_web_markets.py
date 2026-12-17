"""The Trading Universe's market toggles on the web (docs/ui.md 2.1; user direction 2026-12-17).

services.highlights keeps custom_settings.json `markets` as the desktop's toggles save it;
UniverseState.set_markets / apply_markets drop a market switched off (a name also in a
market that is on moves there) and load one switched on alone; POST /api/universe/markets
saves, tells the browsers and moves the rows.
"""
from unittest.mock import patch

from fastapi.testclient import TestClient

from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from services import highlights as hl
from services import universe as svc
from tests.test_web_highlights import _TempSettings


def _rows():
    return [
        {"ticker": "^KS11", "market": "Index", "is_index": True},
        {"ticker": "005930", "market": "KOSPI"},
        {"ticker": "AAPL", "market": "NASDAQ 100", "also_in": ["S&P500"],
         "beta": 1.1, "beta_n": 250, "betas": {"NASDAQ 100": [1.1, 250], "S&P500": [1.2, 250]}},
        {"ticker": "MSFT", "market": "NASDAQ 100"},
    ]


class TestMarketSettings(_TempSettings):
    def test_default_without_the_file_or_key(self):
        self.assertEqual(hl.load_markets(), ("KOSPI", "KOSDAQ"))
        self.write({"markets": "ALL"})
        self.assertEqual(hl.load_markets(), ("KOSPI", "KOSDAQ"))

    def test_saved_in_display_order_keeping_the_other_keys(self):
        self.write({"highlights": {"005930": "On"}})
        self.assertEqual(hl.save_markets(["S&P500", "KOSPI", "??"]), ("KOSPI", "S&P500"))
        self.assertEqual(self.read(), {"highlights": {"005930": "On"}, "markets": ["KOSPI", "S&P500"]})
        self.assertEqual(hl.load_markets(), ("KOSPI", "S&P500"))

    def test_legacy_key_and_no_market(self):
        self.write({"markets": ["NASDAQ 150"]})
        self.assertEqual(hl.load_markets(), ("NASDAQ 100",))
        with self.assertRaises(ValueError):
            hl.save_markets(["??"])

    def test_the_state_starts_with_the_saved_markets(self):
        self.write({"markets": ["KOSDAQ", "NASDAQ 100"]})
        self.assertEqual(UniverseState().markets, ("KOSDAQ", "NASDAQ 100"))


class TestRowMoves(_TempSettings):
    def test_a_market_switched_off_goes_and_a_shared_name_moves(self):
        got = svc.rows_for_markets(_rows(), ["KOSPI", "S&P500"])
        self.assertEqual([r["ticker"] for r in got], ["^KS11", "005930", "AAPL"])
        self.assertEqual((got[2]["market"], got[2]["also_in"], got[2]["beta"]), ("S&P500", ["NASDAQ 100"], 1.2))

    def test_rows_of_a_market_switched_on_are_added(self):
        rows = svc.rows_for_markets(_rows(), ["KOSPI"])
        new = [{"ticker": "AAPL", "market": "S&P500", "betas": {"S&P500": [1.2, 250]}},
               {"ticker": "JPM", "market": "S&P500"}]
        got = svc.add_market_rows([*rows, {"ticker": "MSFT", "market": "NASDAQ 100"}], new,
                                  ["KOSPI", "NASDAQ 100", "S&P500"])
        self.assertEqual([r["ticker"] for r in got], ["^KS11", "005930", "MSFT", "AAPL", "JPM"])
        shared = svc.add_market_rows(_rows(), new, ["KOSPI", "NASDAQ 100", "S&P500"])
        aapl = next(r for r in shared if r["ticker"] == "AAPL")
        self.assertEqual(aapl["also_in"], ["S&P500"])
        self.assertEqual(svc.missing_markets(_rows(), ["KOSPI", "KOSDAQ", "S&P500"]), ["KOSDAQ", "S&P500"])


class TestApplyMarkets(_TempSettings):
    def _state(self):
        state = UniverseState(("KOSPI", "NASDAQ 100"))
        state.rows, state.loaded, state.version = _rows(), True, 3
        return state

    def test_switching_off_needs_no_load(self):
        state = self._state()
        state.set_markets(("KOSPI",))
        self.assertEqual(state.version, 4)
        with patch("services.universe.load_universe") as load:
            self.assertTrue(state.apply_markets())
        load.assert_not_called()
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "005930"])

    def test_switching_on_loads_that_market_alone(self):
        state = self._state()
        state.set_markets(("KOSPI", "KOSDAQ", "NASDAQ 100"))
        kq = [{"ticker": "247540", "market": "KOSDAQ"}]
        with patch("services.universe.load_universe", return_value=(kq, [])) as load:
            self.assertTrue(state.apply_markets())
        load.assert_called_once()
        self.assertEqual(load.call_args.args[0], ["KOSDAQ"])
        self.assertFalse(load.call_args.kwargs["include_indices"])
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "005930", "247540", "AAPL", "MSFT"])

    def test_a_failed_market_is_a_failed_part(self):
        state = self._state()
        state.set_markets(("KOSPI", "S&P500", "NASDAQ 100"))
        with patch("services.universe.load_universe", return_value=([], ["S&P500"])):
            self.assertFalse(state.apply_markets())
        self.assertEqual(state.retry_status()["failed_parts"], ["S&P500"])
        self.assertIsNotNone(state.retry_status()["next_retry_at"])


class TestMarketsRoute(_TempSettings):
    def setUp(self):
        super().setUp()
        self.state = UniverseState(("KOSPI", "NASDAQ 100"))
        self.state.rows, self.state.loaded, self.state.version = _rows(), True, 3
        self.client = TestClient(create_app(self.state, Auth(password="pw", secret="s"), start_loop=False))

    def test_needs_the_session_and_one_market(self):
        self.assertEqual(self.client.post("/api/universe/markets", json={"markets": ["KOSPI"]}).status_code, 401)
        self.client.post("/api/login", json={"password": "pw"})
        self.assertEqual(self.client.post("/api/universe/markets", json={"markets": []}).status_code, 400)
        self.assertEqual(self.client.post("/api/universe/markets", json={"markets": ["??"]}).status_code, 400)

    def test_saves_and_moves_the_rows(self):
        self.client.post("/api/login", json={"password": "pw"})
        with self.client:     # the background step runs on the app's loop
            r = self.client.post("/api/universe/markets", json={"markets": ["KOSPI"]})
            self.assertEqual(r.json(), {"markets": ["KOSPI"]})
        self.assertEqual(self.read()["markets"], ["KOSPI"])
        self.assertEqual(self.state.markets, ("KOSPI",))
        got = self.client.get("/api/universe").json()
        self.assertEqual(got["markets"], ["KOSPI"])
