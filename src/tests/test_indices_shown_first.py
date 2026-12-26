"""code review/codex.md 2026-12-26 P1, docs/ui.md 8.243: a full load shows its index rows, and
tells the browsers, while the US market is still on its way."""
import asyncio
import threading
import unittest
from unittest.mock import patch

from server.app import create_app
from server.state import UniverseState

IXIC = {"ticker": "^IXIC", "name": "Nasdaq", "is_index": True, "market": "Index", "index_order": 1, "price": 2.0}
GSPC = {"ticker": "^GSPC", "name": "S&P500", "is_index": True, "market": "Index", "index_order": 0, "price": 1.0}


def stock(ticker, market, **more):
    return {"ticker": ticker, "market": market, "marcap": 1, **more}


class TestIndicesFirst(unittest.TestCase):
    def setUp(self):
        self.us_go = threading.Event()
        self.addCleanup(self.us_go.set)

        def market(name, _n, _cb):
            if name == "US":
                self.us_go.wait(10)
            return [stock("AAPL" if name == "US" else name, name, indices=["S&P500"])]
        for p in (patch("data_fetcher.fetch_major_indices_as_stocks", return_value=[dict(IXIC), dict(GSPC)]),
                  patch("services.universe.fetch_market_data", side_effect=market),
                  patch("services.universe.missing_indices", return_value=[]),
                  patch("services.universe.save_universe_list")):
            p.start()
            self.addCleanup(p.stop)
        self.state = UniverseState(markets=("KOSPI", "KOSDAQ", "US"), network_ok=lambda: True)

    def _load(self):
        told = threading.Event()
        self.state.on_indices = told.set
        thread = threading.Thread(target=self.state.full_load)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.us_go.set)          # before the join: cleanups run last first
        self.assertTrue(told.wait(5))
        return thread

    def test_the_first_load(self):
        thread = self._load()
        snap = self.state.snapshot()
        self.assertEqual([r["ticker"] for r in snap["rows"]], ["^GSPC", "^IXIC"])
        self.assertEqual((snap["version"], snap["loaded"]), (1, False))     # the load itself is not over
        self.us_go.set()
        thread.join(10)
        snap = self.state.snapshot()
        self.assertEqual([r["ticker"] for r in snap["rows"]], ["^GSPC", "^IXIC", "KOSPI", "KOSDAQ", "AAPL"])
        self.assertEqual((snap["version"], snap["loaded"]), (2, True))

    def test_a_later_load_keeps_every_stock_meanwhile(self):
        old = [dict(GSPC, price=0.5), stock("005930", "KOSPI"), stock("AAPL", "US", indices=["S&P500"]),
               stock("XOM", "NYSE")]                 # added by the user, of a market without a toggle
        self.state.rows, self.state.loaded = old, True
        self._load()
        rows = self.state.snapshot()["rows"]
        self.assertEqual([r["ticker"] for r in rows], ["^GSPC", "^IXIC", "005930", "AAPL", "XOM"])
        self.assertEqual(rows[0]["price"], 1.0)

    def test_the_indices_retry_keeps_an_added_stock(self):
        self.state.markets = ("KOSPI",)
        self.state.rows, self.state.loaded = [dict(GSPC), stock("005930", "KOSPI"), stock("COIN", "US")], True
        self.state._missing_indices = ["NASDAQ"]
        with patch("services.universe.load_indices", return_value=[dict(IXIC)]):
            self.assertTrue(self.state._load_missing_indices())
        self.assertEqual([r["ticker"] for r in self.state.rows], ["^GSPC", "^IXIC", "005930", "COIN"])

    def test_the_browsers_are_told_before_the_us_market_is_in(self):
        with patch("services.network.wait_for_dns", return_value=True):
            app = create_app(state=self.state, start_loop=True)
            sent = []

            async def broadcast(notice):
                if notice["type"] == "universe":
                    sent.append(notice["version"])
            app.state.hub.broadcast = broadcast

            async def run():
                async with app.router.lifespan_context(app):
                    for _ in range(500):
                        if 1 in sent:
                            break
                        await asyncio.sleep(0.01)
                    seen, loaded = list(sent), self.state.loaded
                    self.us_go.set()
                    return seen, loaded
            seen, loaded = asyncio.run(run())
        self.assertIn(1, seen)
        self.assertFalse(loaded)


if __name__ == "__main__":
    unittest.main()
