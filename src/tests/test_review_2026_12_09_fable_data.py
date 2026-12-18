"""Regression tests for the data-layer findings of the 2026-12-09 fable review:
the USD/KRW rate's own TTL, its back-off with a series cached and the bar dates in
the exchange's time zone (data.fx), a six-digit code nobody knows (data.market),
the reversal settle clock of the KR indices and the current session in the MA
windows (data.indicators), and Yahoo's spelling for yahooquery (data.history).
No network: every request and collector is patched. The dividend-schedule and the
quote-chain fixes are tested in test_dividend_schedule.py and test_quotes.py."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import polars as pl
import requests

import data.cache as dcache
from data import fx, history, market
from data.indicators import _fill_ma_ratios, fetch_historical_changes, reversal_pattern

_SEOUL = ZoneInfo("Asia/Seoul")
AFTER_KR_CLOSE = datetime(2026, 12, 4, 20, 30, tzinfo=_SEOUL)    # 06:30 ET the same day
_WEDNESDAY_10H = datetime(2026, 12, 9, 10, 0)


class _FixedDatetime(datetime):
    """data.fx's datetime with now() pinned to a Wednesday morning."""
    @classmethod
    def now(cls, tz=None):
        return _WEDNESDAY_10H


def _series_through(day):
    return pl.DataFrame({"Date": [day - timedelta(days=1), day], "Close": [1400.0, 1410.0]})


class _UsdKrwCase(unittest.TestCase):
    def setUp(self):
        saved = dict(dcache._USD_KRW_CACHE)
        self.addCleanup(lambda: (dcache._USD_KRW_CACHE.clear(), dcache._USD_KRW_CACHE.update(saved)))
        dcache._USD_KRW_CACHE.update(rate=None, df=None, fetched_at=None, failed_at=None)
        p = patch("data.fx.datetime", _FixedDatetime)
        p.start()
        self.addCleanup(p.stop)


class TestUsdKrwRateTtl(_UsdKrwCase):
    """Fix 1: a rate with today's bar was served from the morning's fetch until 20:10."""

    def test_rate_is_refetched_after_its_own_ttl(self):
        fresh = pd.DataFrame({"Close": [1420.0]}, index=pd.to_datetime(["2026-12-09"]))
        dcache._USD_KRW_CACHE.update(rate=1410.0, df=_series_through(date(2026, 12, 9)),
                                     fetched_at=_WEDNESDAY_10H - fx._USD_KRW_RATE_TTL)
        with patch("data.fx._fetch_usd_krw_history", return_value=fresh) as fetch, \
                patch("data.fx._hist_df_is_stale", return_value=False):
            self.assertEqual(fx.get_usd_krw_rate(), 1420.0)
        self.assertEqual(fetch.call_count, 1)

    def test_rate_inside_the_ttl_is_served(self):
        dcache._USD_KRW_CACHE.update(rate=1410.0, df=_series_through(date(2026, 12, 9)),
                                     fetched_at=_WEDNESDAY_10H - timedelta(minutes=5))
        with patch("data.fx._fetch_usd_krw_history") as fetch, \
                patch("data.fx._hist_df_is_stale", return_value=False):
            self.assertEqual(fx.get_usd_krw_rate(), 1410.0)
        fetch.assert_not_called()

    def test_weekend_keeps_the_daily_bar_rule(self):
        saturday = datetime(2026, 12, 12, 10, 0)
        dcache._USD_KRW_CACHE.update(rate=1410.0, df=_series_through(date(2026, 12, 11)),
                                     fetched_at=saturday - timedelta(hours=3))
        with patch.object(_FixedDatetime, "now", classmethod(lambda cls, tz=None: saturday)), \
                patch("data.fx._fetch_usd_krw_history") as fetch, \
                patch("data.fx._hist_df_is_stale", return_value=False):
            self.assertEqual(fx.get_usd_krw_rate(), 1410.0)
        fetch.assert_not_called()


class TestUsdKrwBackoffWithSeries(_UsdKrwCase):
    """Fix 2: with a stale series cached, a failing host was asked again on every call."""

    def test_failure_with_a_stale_series_backs_off(self):
        dcache._USD_KRW_CACHE.update(rate=1410.0, df=_series_through(date(2026, 12, 8)),
                                     fetched_at=_WEDNESDAY_10H - timedelta(days=1))
        with patch("data.fx._fetch_usd_krw_history", side_effect=requests.ReadTimeout("slow")) as fetch, \
                self.assertLogs("data.fx", level="WARNING"):
            self.assertEqual(fx.get_usd_krw_rate(), 1410.0)
            self.assertEqual(fx.get_usd_krw_rate(), 1410.0)        # inside the back-off: no request
            self.assertEqual(fetch.call_count, 1)
            self.assertIsNotNone(dcache._USD_KRW_CACHE["df"])       # the series is still served
        dcache._USD_KRW_CACHE["failed_at"] -= fx._USD_KRW_RETRY_AFTER
        with patch("data.fx._fetch_usd_krw_history", side_effect=requests.ReadTimeout("slow")) as fetch, \
                self.assertLogs("data.fx", level="WARNING"):
            self.assertEqual(fx.get_usd_krw_rate(), 1410.0)
        self.assertEqual(fetch.call_count, 1)                       # retried once the back-off ran out


def _chart(timestamps, meta=None):
    result = {"timestamp": timestamps,
              "indicators": {"quote": [{"open": [1.0] * len(timestamps), "high": [1.0] * len(timestamps),
                                        "low": [1.0] * len(timestamps), "close": [1.0] * len(timestamps),
                                        "volume": [0] * len(timestamps)}],
                             "adjclose": [{"adjclose": [1.0] * len(timestamps)}]}}
    if meta is not None:
        result["meta"] = meta
    res = MagicMock()
    res.raise_for_status.return_value = None
    res.json.return_value = {"chart": {"result": [result]}}
    return res


# London midnight in British summer time: 2026-07-01 and 2026-07-02 00:00 BST (23:00 UTC the day before).
_BST_MIDNIGHTS = [1782860400, 1782946800]
_GMT_MIDNIGHT = 1767571200        # 2026-01-05 00:00 GMT


class TestUsdKrwBarDates(unittest.TestCase):
    """Fix 3: the bars were dated by their UTC day, one day early in British summer time."""

    def _dates(self, timestamps, meta=None):
        with patch("data.fx._YF_SESSION.get", return_value=_chart(timestamps, meta)):
            df = fx._fetch_usd_krw_history()
        return [d.date().isoformat() for d in df.index]

    def test_exchange_time_zone_dates_the_bars(self):
        meta = {"exchangeTimezoneName": "Europe/London", "gmtoffset": 3600}
        self.assertEqual(self._dates(_BST_MIDNIGHTS, meta), ["2026-07-01", "2026-07-02"])
        self.assertEqual(self._dates([_GMT_MIDNIGHT], meta), ["2026-01-05"])

    def test_gmtoffset_without_a_zone_name(self):
        self.assertEqual(self._dates(_BST_MIDNIGHTS, {"gmtoffset": 3600}), ["2026-07-01", "2026-07-02"])

    def test_unknown_zone_falls_back_to_the_offset(self):
        meta = {"exchangeTimezoneName": "Nowhere/Atlantis", "gmtoffset": 3600}
        self.assertEqual(self._dates(_BST_MIDNIGHTS, meta), ["2026-07-01", "2026-07-02"])

    def test_without_meta_the_utc_day_is_kept(self):
        self.assertEqual(self._dates(_BST_MIDNIGHTS), ["2026-06-30", "2026-07-01"])
        self.assertEqual(self._dates(_BST_MIDNIGHTS, {}), ["2026-06-30", "2026-07-01"])


class TestSingleKrCodeNotFound(unittest.TestCase):
    """Fix 5: a six-digit code nobody knows came back as a row without name or price."""

    def _lookup(self, built):
        listing = pd.DataFrame({"Code": ["005930"], "Name": ["삼성전자"]})
        with patch.object(market, "_search_krx_and_etf", return_value=None), \
                patch.object(market, "_build_kr_stock_res", return_value=built), \
                patch.object(market, "get_stock_listing", return_value=listing), patch.object(market, "attach_betas", side_effect=lambda rows, m: rows):
            return market.fetch_single_stock("KOSPI", "999999")

    def test_unknown_code_is_not_found(self):
        res, err = self._lookup({"ticker": "999999", "name": "", "price": 0.0})
        self.assertIsNone(res)
        self.assertIn("not found", err)

    def test_code_with_a_price_or_a_name_is_kept(self):
        for built in ({"ticker": "999999", "name": "", "price": 1200.0},
                      {"ticker": "999999", "name": "새종목", "price": 0.0}):
            with self.subTest(built=built):
                self.assertEqual(self._lookup(built), (built, None))


def _bars(today, prev=(105.0, 95.0, 100.0, 1_000_000.0)):
    """Daily bars of 2026-12-03 (prev) and 2026-12-04 (today) as (high, low, close, volume)."""
    (hp, lp, cp, vp), (h, lo, c, v) = prev, today
    return pl.DataFrame({"Date": [date(2026, 12, 3), date(2026, 12, 4)], "Open": [cp, cp], "High": [hp, h],
                         "Low": [lp, lo], "Close": [cp, c], "Volume": [vp, v]})


class TestReversalSettleClockForKrIndices(unittest.TestCase):
    """Fix 7: ^KS11 / ^KQ11 settled on New York's clock."""

    def test_kr_index_settles_in_kst(self):
        # 20:30 KST on the 4th is 06:30 ET on the 4th: the 4th's bar was dropped as still trading.
        for ticker in ("^KS11", "^KQ11"):
            with self.subTest(ticker=ticker):
                found = reversal_pattern(_bars((108, 90, 94, 1_300_000)), ticker, AFTER_KR_CLOSE)
                self.assertEqual((found["code"], found["date"]), (2, "2026-12-04"))
        intraday = datetime(2026, 12, 4, 11, 0, tzinfo=_SEOUL)
        self.assertIsNone(reversal_pattern(_bars((108, 90, 94, 1_300_000)), "^KS11", intraday))


class TestYahooqueryGetsTheYahooSymbol(unittest.TestCase):
    """Fix 8: the yahooquery fallback asked for the raw ticker (BRK.B, not BRK-B)."""

    def test_yahooquery_fallback_symbol(self):
        yf_ticker = MagicMock()
        yf_ticker.history.return_value = pd.DataFrame()
        yq = MagicMock()
        yq.history.return_value = pd.DataFrame(        # yahooquery's shape: indexed by (symbol, date)
            {"symbol": ["BRK-B"], "date": pd.to_datetime(["2026-12-08"]), "close": [500.0]}).set_index(["symbol", "date"])
        with patch.object(history, "yf_bulk_get", return_value=None), \
                patch("yfinance.Ticker", return_value=yf_ticker) as yf_cls, \
                patch("yahooquery.Ticker", return_value=yq) as yq_cls:
            df = history._fetch_historical_uncached("BRK.B", "2026-01-01")
        self.assertEqual(yf_cls.call_args.args[0], "BRK-B")
        self.assertEqual(yq_cls.call_args.args[0], "BRK-B")
        self.assertEqual(df.get_column("Close").to_list(), [500.0])


class TestMaWindowsUseTheCurrentPrice(unittest.TestCase):
    """Fix 9: the MA20 / MA60 windows averaged a stale same-day bar, or left out the
    current session when it had no bar yet."""

    closes = np.arange(100.0, 170.0)          # 70 rising closes

    def _ratios(self, current_price, current_i):
        changes = {}
        _fill_ma_ratios(changes, self.closes, current_price, current_i)
        return changes

    def test_last_bar_is_the_current_session(self):
        got = self._ratios(180.0, len(self.closes) - 1)
        window = np.append(self.closes[:-1], 180.0)
        self.assertAlmostEqual(got["ma20_div"], 180.0 / window[-20:].mean() * 100)
        self.assertAlmostEqual(got["ma60_div"], 180.0 / window[-60:].mean() * 100)
        self.assertAlmostEqual(got["ma20_roc_1w"], (window[-20:].mean() / window[-25:-5].mean() - 1) * 100)

    def test_current_session_without_a_bar(self):
        got = self._ratios(180.0, len(self.closes))
        window = np.append(self.closes, 180.0)
        self.assertAlmostEqual(got["ma20_div"], 180.0 / window[-20:].mean() * 100)
        self.assertAlmostEqual(got["ma60_div"], 180.0 / window[-60:].mean() * 100)
        self.assertAlmostEqual(got["ma20_roc_1w"], (window[-20:].mean() / window[-25:-5].mean() - 1) * 100)

    def test_unchanged_price_gives_the_old_figures(self):
        last = float(self.closes[-1])
        old = {}
        _fill_ma_ratios(old, self.closes, last)          # no session index: the bars as they are
        self.assertEqual(self._ratios(last, len(self.closes) - 1), old)
        self.assertAlmostEqual(old["ma20_div"], last / self.closes[-20:].mean() * 100)

    def test_fetch_historical_changes_appends_a_session_without_a_bar(self):
        # Bars up to last Friday seen on a weekday afternoon at a new price: the session has no bar yet.
        end = date(2026, 12, 4)
        days, d = [], end
        while len(days) < len(self.closes):
            if d.weekday() < 5:
                days.append(d)
            d -= timedelta(days=1)
        df = pl.DataFrame({"Date": sorted(days), "Close": self.closes, "Open": self.closes,
                           "High": self.closes, "Low": self.closes, "Volume": [1.0] * len(days)})
        with patch("data.indicators._session_clock", return_value=datetime(2026, 12, 9, 14, 0)):
            ch = fetch_historical_changes("AAPL", 180.0, df)
        window = np.append(self.closes, 180.0)
        self.assertAlmostEqual(ch["ma20_div"], 180.0 / window[-20:].mean() * 100)


if __name__ == "__main__":
    unittest.main()
