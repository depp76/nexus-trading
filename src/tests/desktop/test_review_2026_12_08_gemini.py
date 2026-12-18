"""tests/test_review_2026_12_08_gemini.py — the fixes of code review/gemini.md
(2026-12-08, the KIS / Naver price changes of docs/ui.md 8.101-8.107; 8.109)."""
import unittest
from unittest.mock import MagicMock, patch


class TestOverlayLive(unittest.TestCase):

    def test_a_failed_us_quote_keeps_the_kr_price_and_kospi(self):
        from threads.account_threads import AssetTrendThread
        today = "2026-12-08"
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1},
                  {"ticker": "AAPL", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {"2026-12-07": 189000.0}, "AAPL": {"2026-12-07": 280.0}}   # live goes onto a history
        kospi = {}
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 190000.0}), \
                patch("data_fetcher.yf_quote_batch", side_effect=ValueError("yahoo")), \
                patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": 2500.0}):
            AssetTrendThread._overlay_live(MagicMock(held_tickers=AssetTrendThread.held_tickers),
                                           trades, prices, kospi, today)
        self.assertEqual(prices["005930"][today], 190000.0)
        self.assertEqual(kospi[today], 2500.0)
        self.assertEqual(prices["AAPL"], {"2026-12-07": 280.0})


if __name__ == "__main__":
    unittest.main()
