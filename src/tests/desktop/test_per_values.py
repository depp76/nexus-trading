"""tPER / fPER sources keep a loss-making company's negative PER (2026-11-20):
Naver's 추정PER sign, Naver's "N/A" PER filled from the negative EPS, Yahoo's
missing trailingPE filled from epsTrailingTwelveMonths."""
import pytest
import unittest
from unittest.mock import patch


class TestPerFollowsPrice(unittest.TestCase):
    """The 60 s price update recomputes PER as price / the stored EPS (2026-11-20)."""


    def _run(self, rows, kr=None, us=None):
        from threads.universe_threads import UniverseLightweightFetchThread
        done = []
        thread = UniverseLightweightFetchThread(rows)
        thread.finished_all.connect(done.append)
        # The thread reads whole Naver quotes since 2026-12-07 (docs/ui.md 8.97): price, KRX price, day.
        from data.collectors.naver import NaverQuote
        quotes = {code: NaverQuote(price, price, None) for code, price in (kr or {}).items()}
        with patch("data_fetcher.get_kr_quotes", return_value=quotes),              patch("data_fetcher.fetch_us_quotes", return_value={t: (p, None) for t, p in (us or {}).items()}),              patch("data_fetcher.fetch_historical_changes", return_value={}), \
                patch("data_fetcher.get_valuation_history", return_value=None):
            thread.run()
        return {r["ticker"]: r for r in done[0]}

    def test_lightweight_tick_moves_per_with_the_price(self):
        rows = [{"ticker": "005930", "market": "KOSPI", "price": 183200.0, "currency": "₩",
                 "trailing_per": 5.8, "forward_per": 4.0, "eps_trailing": 31809.0, "eps_forward": 45565.0,
                 "changes": {}}]
        out = self._run(rows, kr={"005930": 200000.0})
        self.assertEqual((out["005930"]["trailing_per"], out["005930"]["forward_per"]), (6.3, 4.4))

    def test_lightweight_tick_updates_the_us_dollar_price(self):
        """The USD quote goes to usd_price (shown in the Price cell) and price stays KRW."""
        rows = [{"ticker": "AAPL", "market": "NASDAQ 100", "price": 349.21 * 1400, "usd_price": 349.21,
                 "currency": "$", "trailing_per": 39.2, "forward_per": 33.0,
                 "eps_trailing": 8.9, "eps_forward": 10.57273, "changes": {}}]
        out = self._run(rows, us={"AAPL": 356.0})["AAPL"]
        self.assertEqual(out["usd_price"], 356.0)
        self.assertAlmostEqual(out["price"], 356.0 * 1400)
        self.assertEqual((out["trailing_per"], out["forward_per"]), (40.0, 33.7))


@pytest.mark.ui
class TestPerCellColor(unittest.TestCase):
    def test_negative_tper_is_warning_not_cheap(self):
        from PyQt6.QtGui import QColor
        from ui.colors import OK, WARN
        from ui.universe_columns import COL_TPER
        from ui.universe_table import StockTable
        table = StockTable()
        table.setRowCount(3)
        for row, val in enumerate((-8.2, 5.0, 80.0)):
            table._set_per_cells(row, {"trailing_per": val, "forward_per": None})
        colors = [table.item(r, COL_TPER).foreground().color() for r in range(3)]
        self.assertEqual(colors, [QColor(WARN), QColor(OK), QColor(WARN)])
        self.assertEqual(table.item(0, COL_TPER).text(), "-8.2")


if __name__ == "__main__":
    unittest.main()
