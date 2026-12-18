"""docs/ui.md 8.136: what one bad reply of a Universe feed may cost -- a failed
listing page, an unusable live price, one missing index, no daily bars, a broken
cache or listing file, a part of an index's members."""
import pytest
import unittest
from datetime import date
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

from data import market
from data.collectors import yahoo
from data.quotes import Quote
from threads import universe_threads

_app = QApplication.instance() or QApplication([])
DAY = date(2026, 12, 10)


class TestLivePrices(unittest.TestCase):
    BAD = (None, "", "-", "0", "NaN", "inf", "-5")


    def _tick(self, rows, kr=None, us=None):
        done, failed = [], []
        t = universe_threads.UniverseLightweightFetchThread(rows)
        t.finished_all.connect(done.append)
        t.failed.connect(failed.append)
        with patch("data_fetcher.get_kr_quotes", return_value=kr or {}), \
                patch("data_fetcher.fetch_us_quotes", return_value=us or {}), \
                patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
                patch("data_fetcher.session_settled", return_value=False), \
                patch("data_fetcher.fetch_historical_changes", return_value={"1d": 1.0}), \
                patch("data_fetcher.get_valuation_history", return_value=None):
            t.run()
        self.assertEqual(failed, [])
        return {r["ticker"]: r for r in done[0]}

    def test_the_tick_keeps_a_rows_won_rate(self):
        row = {"ticker": "AAPL", "market": "S&P500", "currency": "$", "price": 145000.0, "usd_price": 100.0,
               "cap_price": 100.0, "market_cap": 1.45e12, "usd_market_cap": 1e9, "changes": {}}
        kr = {"ticker": "005930", "market": "KOSPI", "currency": "₩", "price": 100.0, "changes": {}}
        for bad in (0.0, float("nan"), -1.0):
            rows = self._tick([row, kr], {"005930": Quote(110.0, 110.0, DAY, "naver")}, {"AAPL": (bad, DAY)})
            self.assertEqual(rows["AAPL"], row)
            self.assertEqual(rows["005930"]["price"], 110.0)
        after = self._tick([rows["AAPL"]], us={"AAPL": (101.0, DAY)})["AAPL"]
        self.assertAlmostEqual(after["price"], 146450.0)
        self.assertAlmostEqual(after["market_cap"], 1.4645e12)

    def test_an_index_row_may_go_negative(self):
        row = {"ticker": "CL=F", "is_index": True, "market": "Index", "price": 10.0, "changes": {}, "change_mode": "abs"}
        self.assertEqual(self._tick([row], us={"CL=F": (-37.6, None)})["CL=F"]["price"], -37.6)


@pytest.mark.ui
class TestMissingIndex(unittest.TestCase):
    def setUp(self):
        from ui.universe_tab import UniverseTab
        self.tab = UniverseTab()
        self.addCleanup(self.tab.deleteLater)

    @staticmethod
    def _index(ticker, price):
        return {"ticker": ticker, "name": ticker, "is_index": True, "market": "Index", "price": price, "changes": {}}

    def _refresh(self, previous, fresh):
        self.tab._prev_data = previous
        self.tab.fetch_thread = None
        with patch("ui.universe_tab.stale_sender", return_value=False), \
                patch.object(self.tab, "_save_universe_cache"), patch.object(self.tab, "_fetch_missing_markets"):
            self.tab.on_finished_all(fresh)
        return {r["ticker"]: r["price"] for r in self.tab.all_data}

    def test_its_previous_row_stays_and_nothing_failed(self):
        failures = []
        self.tab.refresh_failed.connect(failures.append)
        prices = self._refresh([self._index("^KS11", 1.0), self._index("VKOSPI", 20.0), self._index("OLD", 3.0)],
                               [self._index("^KS11", 2.0)])
        self.assertEqual(prices, {"^KS11": 2.0, "VKOSPI": 20.0})     # an index the app no longer has goes
        self.assertEqual(failures, [])
        self.assertIsNotNone(self.tab._full_ok_day)

    def test_an_index_never_there_is_not_invented(self):
        self.assertEqual(self._refresh([], [self._index("^KS11", 2.0)]), {"^KS11": 2.0})


class TestIndexMembers(unittest.TestCase):
    def _members(self, answered, total=503):
        names = [(f"S{i}", "n") for i in range(total)]
        got = {s: {"regularMarketPrice": 10.0, "marketCap": 100.0} for s, _n in names[:answered]}
        with patch.object(yahoo, "_us_listing_symbols", return_value=names), \
                patch.object(yahoo, "yf_quote_batch", return_value=got), \
                patch.object(yahoo, "quote_current_year_eps", return_value={}), \
                patch.object(yahoo, "fetch_naver_us_bps_batch", return_value={}):
            return market.fetch_index_members("S&P500", 510)

    @pytest.mark.ui
    def test_one_failed_chunk_is_a_failure(self):
        self.assertEqual(self._members(453), [])


if __name__ == "__main__":
    unittest.main()
