"""The Trading Universe's market toggles on the web (docs/ui.md 2.1; user direction 2026-12-17).

services.highlights keeps custom_settings.json `markets` as the desktop's toggles save it;
UniverseState.set_markets / apply_markets drop a market switched off and load one switched on alone; POST /api/universe/markets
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
        {"ticker": "AAPL", "market": "US", "indices": ["S&P500", "NASDAQ 100"]},
        {"ticker": "JPM", "market": "US", "indices": ["S&P500"]},
    ]


class TestMarketSettings(_TempSettings):
    def test_default_without_the_file_or_key(self):
        self.assertEqual(hl.load_markets(), ("KOSPI", "KOSDAQ", "US"))
        self.write({"markets": "ALL"})
        self.assertEqual(hl.load_markets(), ("KOSPI", "KOSDAQ", "US"))

    def test_the_default_is_one_and_a_saved_choice_wins(self):
        self.assertEqual(hl.DEFAULT_MARKETS, svc.DEFAULT_UNIVERSE_MARKETS)
        self.write({"markets": ["KOSPI", "KOSDAQ"]})
        self.assertEqual(hl.load_markets(), ("KOSPI", "KOSDAQ"))

    def test_saved_in_display_order_keeping_the_other_keys(self):
        self.write({"highlights": {"005930": "On"}})
        self.assertEqual(hl.save_markets(["US", "KOSPI", "??"]), ("KOSPI", "US"))
        self.assertEqual(self.read(), {"highlights": {"005930": "On"}, "markets": ["KOSPI", "US"]})
        self.assertEqual(hl.load_markets(), ("KOSPI", "US"))

    def test_legacy_keys_and_no_market(self):
        """docs/ui.md 8.242: either of the two US markets, or both, is the one US market now."""
        for old in (["NASDAQ 150"], ["NASDAQ 100"], ["S&P500"], ["NASDAQ 100", "S&P500"]):
            self.write({"markets": old})
            self.assertEqual(hl.load_markets(), ("US",))
        with self.assertRaises(ValueError):
            hl.save_markets(["??"])

    def test_a_legacy_added_ticker_is_a_us_one(self):
        self.write({"added": [{"market": "NASDAQ 100", "ticker": "COIN"}, {"market": "KOSPI", "ticker": "005930"}]})
        self.assertEqual(hl.load_added_deleted()[0],
                         [{"market": "US", "ticker": "COIN"}, {"market": "KOSPI", "ticker": "005930"}])

    def test_the_state_starts_with_the_saved_markets(self):
        self.write({"markets": ["KOSDAQ", "S&P500"]})
        self.assertEqual(UniverseState().markets, ("KOSDAQ", "US"))


class TestRowMoves(_TempSettings):
    def test_a_market_switched_off_goes(self):
        got = svc.rows_for_markets(_rows(), ["KOSPI"])
        self.assertEqual([r["ticker"] for r in got], ["^KS11", "005930"])

    def test_rows_of_a_market_switched_on_are_added(self):
        rows = [*svc.rows_for_markets(_rows(), ["KOSPI"]), {"ticker": "AAPL", "market": "US"}]      # added by the user
        self.assertEqual(svc.missing_markets(rows, ["KOSPI", "KOSDAQ", "US"]), ["KOSDAQ", "US"])
        got = svc.add_market_rows(rows, _rows()[2:], ["KOSPI", "US"])
        self.assertEqual([r["ticker"] for r in got], ["^KS11", "005930", "AAPL", "JPM"])
        self.assertEqual(got[2]["indices"], ["S&P500", "NASDAQ 100"])       # the market's own row took its place
        self.assertEqual(svc.missing_markets(got, ["KOSPI", "US"]), [])


    def test_a_market_switched_on_is_in_market_cap_order(self):
        """Its rows arrive chunk by chunk; only a full load sorted them (user report 2026-12-26)."""
        new = [{"ticker": t, "market": "US", "indices": ["S&P500"], "market_cap": cap}
               for t, cap in (("JPM", 9.0), ("NONE", None), ("AAPL", 50.0), ("XOM", 7.0))]
        rows = [_rows()[0], {"ticker": "000660", "market": "KOSPI", "market_cap": 8.0},
                {"ticker": "XOM", "market": "US", "market_cap": 7.0}]                       # added by the user
        got = svc.add_market_rows(rows, new, ["KOSPI", "US"])
        self.assertEqual([r["ticker"] for r in got], ["^KS11", "000660", "AAPL", "JPM", "XOM", "NONE"])


class TestApplyMarkets(_TempSettings):
    def _state(self):
        state = UniverseState(("KOSPI", "US"))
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

    def test_an_added_us_name_stays_when_the_market_goes(self):
        """docs/ui.md 8.242: it keeps its row, no longer as the market's own (the page would hide it)."""
        state = self._state()
        state._added_rows = {"AAPL": {"ticker": "AAPL", "market": "US"}}
        state.set_markets(("KOSPI",))
        state.apply_markets()
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "005930", "AAPL"])
        self.assertNotIn("indices", state.rows[2])

    def test_switching_on_loads_that_market_alone(self):
        state = self._state()
        state.set_markets(("KOSPI", "KOSDAQ", "US"))
        kq = [{"ticker": "247540", "market": "KOSDAQ"}]
        with patch("services.universe.load_universe", return_value=(kq, [])) as load:
            self.assertTrue(state.apply_markets())
        load.assert_called_once()
        self.assertEqual(load.call_args.args[0], ["KOSDAQ"])
        self.assertFalse(load.call_args.kwargs["include_indices"])
        self.assertEqual([r["ticker"] for r in state.rows], ["^KS11", "005930", "247540", "AAPL", "JPM"])

    def test_a_failed_market_is_a_failed_part(self):
        state = self._state()
        state.rows = state.rows[:2]
        with patch("services.universe.load_universe", return_value=([], ["US"])):
            self.assertFalse(state.apply_markets())
        self.assertEqual(state.retry_status()["failed_parts"], ["US"])
        self.assertIn("미국", state.error)
        self.assertIsNotNone(state.retry_status()["next_retry_at"])


class TestMarketsRoute(_TempSettings):
    def setUp(self):
        super().setUp()
        self.state = UniverseState(("KOSPI", "US"))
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
