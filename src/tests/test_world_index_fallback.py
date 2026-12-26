"""docs/ui.md 8.243: the index rows when Yahoo refuses -- Naver's daily bars stand in, and a
retry really asks again."""
import datetime as dt
import unittest
from unittest.mock import MagicMock, patch

import polars as pl
import requests

from data import history, market
from data.collectors import naver

BARS = [{"localDate": "20261224", "closePrice": 25187.2, "openPrice": 25111.0, "highPrice": 25258.4,
         "lowPrice": 25108.7, "accumulatedTradingVolume": 5},
        {"localDate": "20261223", "closePrice": 25040.0, "openPrice": 25000.0, "highPrice": 25100.0,
         "lowPrice": 24900.0, "accumulatedTradingVolume": 4}]


class TestNaverBars(unittest.TestCase):
    def test_read_oldest_first(self):
        with patch.object(naver._NAVER_SESSION, "get", return_value=MagicMock(json=lambda: BARS)) as get:
            df = naver.fetch_world_index_history("^IXIC", "2025-11-01")
        self.assertIn("/index/.IXIC/day", get.call_args[0][0])
        self.assertEqual(get.call_args.kwargs["params"]["startDateTime"], "202511010000")
        self.assertEqual(df["Date"].to_list(), [dt.date(2026, 12, 23), dt.date(2026, 12, 24)])
        self.assertEqual(df["Close"].to_list(), [25040.0, 25187.2])

    def test_one_bad_day_does_not_lose_the_others(self):
        """code review/codex.md 2026-12-26 P1: a null volume threw every bar away."""
        bad = [dict(BARS[0], accumulatedTradingVolume=None), BARS[1],
               dict(BARS[1], localDate="20261222", closePrice=None), dict(BARS[1], localDate=None)]
        with patch.object(naver._NAVER_SESSION, "get", return_value=MagicMock(json=lambda: bad)), \
                self.assertLogs("data.collectors.naver", level="WARNING"):
            df = naver.fetch_world_index_history("^IXIC", "2025-11-01")
        self.assertEqual(df["Close"].to_list(), [25040.0, 25187.2])
        self.assertEqual(df["Volume"].to_list(), [4.0, None])

    def test_empty_for_a_failure_and_for_what_naver_has_not(self):
        with patch.object(naver._NAVER_SESSION, "get", side_effect=requests.ConnectionError("down")), \
                self.assertLogs("data.collectors.naver", level="WARNING"):
            self.assertTrue(naver.fetch_world_index_history("^IXIC", "2025-11-01").is_empty())
        with patch.object(naver._NAVER_SESSION, "get") as get:
            self.assertTrue(naver.fetch_world_index_history("CL=F", "2025-11-01").is_empty())
        get.assert_not_called()


class TestHistory(unittest.TestCase):
    def _yahoo_out(self):
        out = MagicMock(side_effect=RuntimeError("429 Too Many Requests"))
        return patch("yfinance.Ticker", out), patch("yahooquery.Ticker", out)

    def test_naver_stands_in_when_yahoo_refuses(self):
        bars = pl.DataFrame({"Date": [dt.date(2026, 12, 24)], "Close": [25187.2]})
        yf, yq = self._yahoo_out()
        with yf, yq, patch.object(history, "fetch_world_index_history", return_value=bars), \
                patch.object(history, "fdr_call", side_effect=AssertionError("Yahoo again")):
            self.assertEqual(history._fetch_historical_uncached("^IXIC", "2025-11-01")["Close"].to_list(), [25187.2])

    def test_the_row_keeps_its_price_and_change_without_a_volume(self):
        bars = [dict(BARS[0], accumulatedTradingVolume=None), BARS[1]]
        yf, yq = self._yahoo_out()
        with yf, yq, patch.object(history, "fdr_call", side_effect=RuntimeError("down")), \
                patch.object(naver._NAVER_SESSION, "get", return_value=MagicMock(json=lambda: bars)), \
                patch.object(market, "attach_market_pulse"):
            row, = market.fetch_major_indices_as_stocks(["NASDAQ"])
        self.assertEqual(row["price"], 25187.2)
        self.assertAlmostEqual(row["changes"]["1d"], (25187.2 / 25040.0 - 1) * 100, places=2)

    def test_the_index_retry_asks_again_at_once(self):
        with patch.object(history, "_fetch_historical_uncached", return_value=pl.DataFrame()) as fetch, \
                patch.object(market, "attach_market_pulse"):
            for _ in range(2):
                self.assertEqual(market.fetch_major_indices_as_stocks(["WTI"]), [])
        self.assertEqual(fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
