"""tests/test_review_2026_12_10_codex.py — the seven Universe findings of code
review/codex.md 2026-12-10 (docs/ui.md 8.128): price, PER, changes and market of
a row on one basis, and a missing figure never shown as 0."""
import threading
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import polars as pl

from data import indicators, market
from data.collectors import yahoo
from data.quotes import Quote


THU = date(2026, 12, 10)
WED = date(2026, 12, 9)
NOW = datetime(2026, 12, 10, 10, 0)


def _frame(closes, end=WED):
    days = [end - timedelta(days=len(closes) - 1 - i) for i in range(len(closes))]
    c = [float(x) for x in closes]
    return pl.DataFrame({"Date": days, "Open": c, "High": c, "Low": c, "Close": c, "Volume": [1.0] * len(c)})


def _epoch(d: date, hour=12) -> int:
    return int(datetime(d.year, d.month, d.day, hour, tzinfo=ZoneInfo("America/New_York")).timestamp())


def _yahoo_item(price, day, **extra):
    return {"regularMarketPrice": price, "regularMarketTime": _epoch(day),
            "exchangeTimezoneName": "America/New_York", "currency": "USD", **extra}


class _Clock(unittest.TestCase):
    def setUp(self):
        p = patch.object(indicators, "_session_clock", return_value=NOW)
        p.start()
        self.addCleanup(p.stop)


class TestKrRows(_Clock):
    PER = {"tper": 9.0, "fper": 4.5, "eps": 10.0, "feps": 20.0}
    QUOTE = Quote(100.0, 100.0, THU, "naver")

    def _bulk(self):
        items = [{"Code": "005930", "Name": "A", "Marcap": 1e12}]
        with patch.object(market, "_kr_listing", return_value=items), \
                patch.object(market, "get_kr_quotes", return_value={"005930": self.QUOTE}), \
                patch.object(market, "fetch_naver_per_batch", return_value={"005930": self.PER}), \
                patch.object(market, "fetch_naver_annual_consensus_batch", return_value={}), \
                patch.object(indicators, "get_historical_data", return_value=_frame([90, 100])):
            return market.fetch_kr_market_data("KOSPI", 1)[0]

    def _single(self):
        with patch.object(market, "get_kr_quotes", return_value={"005930": self.QUOTE}), \
                patch.object(market, "_fetch_naver_per_single", return_value=("005930", self.PER)), \
                patch.object(market, "fetch_naver_annual_consensus_batch", return_value={}), \
                patch.object(indicators, "get_historical_data", return_value=_frame([90, 100])):
            return market._build_kr_stock_res("005930", "A", "KOSPI", 1e12)

    def test_per_is_the_shown_price_over_eps(self):
        for row in (self._bulk(), self._single()):
            self.assertEqual((row["trailing_per"], row["forward_per"]), (10.0, 5.0))

    def test_naver_per_stands_in_without_eps(self):
        got = market._kr_per_fields({"tper": 9.0, "fper": 4.5, "eps": None, "feps": None}, 100.0)
        self.assertEqual((got["trailing_per"], got["forward_per"]), (9.0, 4.5))

    def test_quote_day_is_stored(self):
        for row in (self._bulk(), self._single()):
            self.assertEqual(row["quote_day"], "2026-12-10")

    def test_no_quote_stores_no_day(self):
        hist = {"005930": ("A", 1e12, 100.0, {}, 100.0, None)}
        row = market._assemble_kr_results([{"Code": "005930"}], hist, "KOSPI", {})[0]
        self.assertNotIn("quote_day", row)


class TestListedMarket(unittest.TestCase):
    def _single(self, listed, requested):
        listing = pd.DataFrame([{"Code": "247540", "Name": "X", "Market": listed, "Marcap": 1e12}])
        with patch.object(market, "get_stock_listing", return_value=listing), patch.object(market, "attach_betas", side_effect=lambda rows, m: rows), \
                patch.object(market, "_build_kr_stock_res", side_effect=lambda c, n, m, cap: {"ticker": c, "market": m}):
            return market.fetch_single_stock(requested, "247540")[0]["market"]

    def test_a_stock_goes_to_its_own_market(self):
        self.assertEqual(self._single("KOSDAQ", "KOSPI"), "KOSDAQ")
        self.assertEqual(self._single("KOSDAQ GLOBAL", "KOSPI"), "KOSDAQ")
        self.assertEqual(self._single("KOSPI", "KOSDAQ"), "KOSPI")

    def test_a_market_the_app_has_not_keeps_the_request(self):
        self.assertEqual(self._single("KONEX", "KOSDAQ"), "KOSDAQ")

    def test_an_etf_keeps_the_request(self):
        empty = pd.DataFrame(columns=["Code", "Name", "Market", "NameNorm"])
        etf = pd.DataFrame([{"Symbol": "371160", "Name": "E", "NameNorm": "E"}])
        with patch.object(market, "get_stock_listing", return_value=empty), patch.object(market, "attach_betas", side_effect=lambda rows, m: rows), \
                patch.object(market, "_get_listing_with_norm", side_effect=lambda k: etf if k == "ETF/KR" else empty), \
                patch.object(market, "_build_kr_stock_res", side_effect=lambda c, n, m, cap: {"ticker": c, "market": m}):
            self.assertEqual(market.fetch_single_stock("KOSPI", "371160")[0]["market"], "KOSPI")


class TestUsRows(_Clock):
    def _row(self, quotes, history):
        run = yahoo._UsBulkRun(market_name="S&P500", fx_rate=1000.0, total=1, progress_callback=None,
                               naver_mcaps={}, lock=threading.Lock(), yf_semaphore=None)
        meta = yahoo._UsChunkMeta(market_cap={"X": 1e9})
        with patch.object(yahoo, "yf_quote_batch", return_value=quotes), \
                patch.object(yahoo, "quote_current_year_eps", return_value={s: 10.0 for s in quotes}):
            yahoo._apply_v7_quotes(["X"], meta)
        with patch.object(yahoo, "get_valuation_history", return_value=history):
            return yahoo._process_us_symbol("X", "X", meta, run)

    def test_live_quote_is_price_change_and_per(self):
        row = self._row({"X": _yahoo_item(110.0, THU, marketCap=1e9)}, _frame([95, 100]))
        self.assertEqual((row["usd_price"], row["price"], row["forward_per"]), (110.0, 110000.0, 11.0))
        self.assertAlmostEqual(row["changes"]["1d"], 10.0)
        self.assertEqual(row["quote_day"], "2026-12-10")

    def test_daily_close_without_a_quote(self):
        row = self._row({}, _frame([95, 100]))
        self.assertEqual(row["usd_price"], 100.0)
        self.assertNotIn("quote_day", row)

    def test_neither_is_no_row(self):
        self.assertIsNone(self._row({}, pl.DataFrame()))

    def test_single_add_uses_the_live_quote(self):
        info = _yahoo_item(110.0, THU, trailingEps=5.0)
        with patch.object(market, "get_usd_krw_rate", return_value=1000.0), \
                patch.object(market, "_fetch_us_close", return_value=(_frame([95, 100]), 100.0)), \
                patch.object(market, "_yf_name_and_marcap", return_value=("X", 1e9, info)), \
                patch.object(market, "quote_current_year_eps", return_value={"X": 10.0}), \
                patch("data.collectors.yahoo.fetch_naver_us_bps_batch", return_value={}):
            row, err = market.fetch_single_stock("NASDAQ", "X")
        self.assertIsNone(err)
        self.assertEqual((row["usd_price"], row["trailing_per"], row["forward_per"]), (110.0, 22.0, 11.0))
        self.assertAlmostEqual(row["changes"]["1d"], 10.0)
        self.assertEqual(row["quote_day"], "2026-12-10")


class TestYahooTradeDay(unittest.TestCase):
    def test_day_is_on_the_exchange_clock(self):
        # 20:00 in New York is already the next day in Seoul.
        item = dict(_yahoo_item(1.0, WED), regularMarketTime=_epoch(WED, hour=20))
        self.assertEqual(yahoo.quote_traded_on(item), WED)

    def test_unreadable_is_none(self):
        for bad in ({}, {"regularMarketTime": None, "exchangeTimezoneName": "America/New_York"},
                    {"regularMarketTime": 1, "exchangeTimezoneName": "No/Where"}):
            self.assertIsNone(yahoo.quote_traded_on(bad))

    def test_round_the_clock_series_have_no_day(self):
        quotes = {"AAPL": _yahoo_item(1.0, THU), "KRW=X": _yahoo_item(2.0, THU)}
        with patch.object(yahoo, "yf_quote_batch", return_value=quotes):
            got = yahoo.fetch_us_quotes(["AAPL", "KRW=X"])
            prices = yahoo.fetch_us_realtime_prices(["AAPL", "KRW=X"])
        self.assertEqual(got, {"AAPL": (1.0, THU), "KRW=X": (2.0, None)})
        self.assertEqual(prices, {"AAPL": 1.0, "KRW=X": 2.0})


class TestMissingChanges(_Clock):

    def test_two_equal_closes_are_flat_for_one_day_only(self):
        ch = indicators.fetch_historical_changes("005930", 100.0, _frame([100, 100], end=THU))
        self.assertEqual(ch["1d"], 0.0)
        for key in ("1w", "2w", "1m", "3m", "6m"):
            self.assertIsNone(ch[key], key)


if __name__ == "__main__":
    unittest.main()
