"""tests/test_review_2026_12_10_codex.py — the seven Universe findings of code
review/codex.md 2026-12-10 (docs/ui.md 8.128): price, PER, changes and market of
a row on one basis, and a missing figure never shown as 0."""
import pytest
import threading
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import polars as pl
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from data import indicators, market
from data.collectors import yahoo
from data.quotes import Quote
from ui.universe_views import matches

_app = QApplication.instance() or QApplication([])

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
        with patch.object(market, "get_stock_listing", return_value=listing), \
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
        with patch.object(market, "get_stock_listing", return_value=empty), \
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


class TestNewSessionAtTheSamePrice(_Clock):
    """The first tick of a session whose price is still the last close."""

    def _tick(self, row, kr=None, us=None):
        from threads.universe_threads import UniverseLightweightFetchThread
        done = []
        t = UniverseLightweightFetchThread([row])
        t.finished_all.connect(done.append)
        with patch("data_fetcher.get_kr_quotes", return_value=kr or {}), \
                patch("data_fetcher.fetch_us_quotes", return_value=us or {}), \
                patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
                patch.object(indicators, "get_historical_data", return_value=_frame([90, 100])), \
                patch("data_fetcher.get_valuation_history", return_value=_frame([90, 100])):     # US rows (8.154)
            t.run()
        return done[0][0]

    def test_kr(self):
        row = {"ticker": "005930", "market": "KOSPI", "price": 100.0, "currency": "₩",
               "changes": {"1d": 11.1}, "quote_day": "2026-12-09"}
        self.assertEqual(self._tick(row, kr={"005930": Quote(100.0, 100.0, THU, "naver")})["changes"]["1d"], 0.0)

    def test_us(self):
        row = {"ticker": "X", "market": "S&P500", "price": 1e5, "usd_price": 100.0, "currency": "$",
               "changes": {"1d": 5.0}, "quote_day": "2026-12-09"}
        out = self._tick(row, us={"X": (100.0, THU)})
        self.assertEqual((out["changes"]["1d"], out["quote_day"]), (0.0, "2026-12-10"))


class TestMissingChanges(_Clock):
    def _table(self, *rows):
        from ui.universe_table import StockTable
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.load_data([dict({"name": r["ticker"], "market": "KOSPI", "price": 100.0, "market_cap": 1e12,
                               "currency": "₩"}, **r) for r in rows], {})
        return table, {table._row_identity(i)["ticker"]: i for i in range(table.rowCount())}

    def test_two_equal_closes_are_flat_for_one_day_only(self):
        ch = indicators.fetch_historical_changes("005930", 100.0, _frame([100, 100], end=THU))
        self.assertEqual(ch["1d"], 0.0)
        for key in ("1w", "2w", "1m", "3m", "6m"):
            self.assertIsNone(ch[key], key)

    @pytest.mark.ui
    def test_table_and_filter_tell_missing_from_flat(self):
        from ui.universe_columns import COL_CHG, COL_M6, COL_TREND
        periods = ("1d", "1w", "2w", "1m", "3m", "6m")
        table, at = self._table(
            {"ticker": "NEW", "changes": {"1d": 0.0, "1w": 2.0}},
            {"ticker": "HALT", "changes": dict.fromkeys(periods, 0.0)},
            {"ticker": "FAIL", "changes": dict.fromkeys(periods)})
        def text(t, col):
            return table.item(at[t], col).text()
        self.assertEqual((text("NEW", COL_CHG), text("NEW", COL_M6)), ("+0.0%", "-"))
        self.assertEqual((text("HALT", COL_CHG), text("HALT", COL_M6)), ("+0.0%", "+0.0%"))
        self.assertEqual((text("FAIL", COL_CHG), text("FAIL", COL_M6)), ("-", "-"))
        # Oldest to now (docs/ui.md 8.129): only the price a week ago and now are known.
        self.assertEqual(table.item(at["NEW"], COL_TREND).data(Qt.ItemDataRole.UserRole)["points"],
                         [None, None, None, None, 1 / 1.02, 1.0])
        flat = {"market": "ALL", "ranges": {"m6": [-1, 1]}}
        self.assertEqual([t for t in at if matches(table.row_values(at[t]), flat)], ["HALT"])

    @pytest.mark.ui
    def test_trend_cells_with_gaps_paint(self):
        from ui.universe_columns import COL_TREND
        table, _ = self._table({"ticker": "A", "changes": {"1w": 2.0, "2w": -1.0}},
                               {"ticker": "B", "changes": {"1w": 2.0}}, {"ticker": "C", "changes": {}})
        table.resize(2400, 300)
        for i in range(table.rowCount()):
            self.assertFalse(table.visualItemRect(table.item(i, COL_TREND)).isEmpty())
        self.assertFalse(table.grab().isNull())

    def test_history_position_row_keeps_zero(self):
        from threads.account_threads import PositionPriceFetchThread
        thread = type("T", (), {"_skip_fetch": [False]})()
        with patch("data_fetcher.fetch_historical_changes", return_value={"1w": 1.0, "2w": None, "1m": None}):
            self.assertEqual(PositionPriceFetchThread._trend_changes(thread, 0, "A", "005930", 100.0), (1.0, 0.0, 0.0))


@pytest.mark.ui
class TestRangeEnds(unittest.TestCase):
    def _ends(self, low, high, price, **item):
        from ui.universe_columns import COL_RANGE52W
        from ui.universe_table import StockTable
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.load_data([{"ticker": "T", "name": "T", "market": "Index", "price": price, "market_cap": 0,
                          "changes": {"52w_low": low, "52w_high": high}, **item}], {})
        data = table.item(0, COL_RANGE52W).data(Qt.ItemDataRole.UserRole)
        return data["low"], data["high"]

    def test_ends_keep_the_unit_of_the_row(self):
        self.assertEqual(self._ends(3.10, 3.40, 3.2, is_index=True, change_mode="bp", currency="%"), ("3.10", "3.40"))
        self.assertEqual(self._ends(0.61, 0.94, 900.0, usd_price=0.7, market="NASDAQ 100", currency="$"),
                         ("0.61", "0.94"))
        self.assertEqual(self._ends(96.22, 105.04, 104.6, is_index=True), ("96.22", "105.0"))
        self.assertEqual(self._ends(6343.72, 7818.93, 7258.0, is_index=True), ("6,344", "7,819"))
        self.assertEqual(self._ends(33750.0, 69100.0, 39000.0, market="KOSPI", currency="₩"), ("33,750", "69,100"))
        self.assertEqual(self._ends(85.0, 640.0, 90.0, market="KOSDAQ", currency="₩"), ("85", "640"))


if __name__ == "__main__":
    unittest.main()
