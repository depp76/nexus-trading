"""Code review 2026-12-12, P2 findings in the data layer (src/data/).

1. data.history: an empty fetch is not repeated for _EMPTY_RETRY_SEC (negative cache).
2. data.collectors.naver / data.quotes: codes of a failed Naver chunk are asked of KIS.
3. data.flows: the last expected session comes from the KRX calendar; a stock without
   a row for it (halted) is not fetched again on every call.
4. data.collectors.yahoo: the bulk download skips symbols already fresh in _HIST_CACHE;
   data.fx refreshes only the recent USD/KRW bars once a series is cached.
5. data.collectors.naver: a stale KR3Y series is asked for again at most every
   _KR3Y_REFETCH_TTL.
6. data.cache.kr_index_name: the one KOSPI / KOSDAQ alias map.
Second pass (user decisions on the deferred items):
7. data.collectors.naver: a circuit breaker on the Naver daily-bar feed.
8. data.market._kr_listing: a Naver listing with no page read fails the market
   (IncompleteListing) instead of switching to FDR's listing.
9. data.cache.fdr_call: every FinanceDataReader call gives up after a timeout.
10. data.market.fetch_index_mas / fetch_all_indices_mas removed (no caller).
All network calls are patched."""
import json
import os
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
import polars as pl
import requests

import data.cache as dcache
import data.flows as flows
import data.fx as fx
import data.history as history
from data import quotes
from data.collectors import naver, yahoo
from data.collectors.naver import NaverQuote


def _frame(days, close=100.0):
    return pl.DataFrame({"Date": list(days), "Close": [close] * len(days)})


# ── 1. history negative cache ───────────────────────────────────────────────

class TestEmptyHistoryIsNotRefetchedAtOnce(unittest.TestCase):
    KEY = ("DELISTED", "2025-01-01")

    def setUp(self):
        dcache._HIST_CACHE.pop(self.KEY, None)
        dcache._HIST_CACHE_FETCHED_AT.pop(self.KEY, None)
        self.now = [1000.0]
        p = patch("data.history.time.monotonic", side_effect=lambda: self.now[0])
        p.start()
        self.addCleanup(p.stop)

    def test_empty_answer_is_held_back_until_the_retry_time(self):
        with patch("data.history._fetch_historical_uncached", return_value=pl.DataFrame()) as fetch:
            self.assertTrue(history.get_historical_data(*self.KEY).is_empty())
            self.assertTrue(history.get_historical_data(*self.KEY).is_empty())
            self.assertEqual(fetch.call_count, 1)
            self.now[0] += history._EMPTY_RETRY_SEC
            history.get_historical_data(*self.KEY)
            self.assertEqual(fetch.call_count, 2)

    def test_a_kis_fallback_call_is_not_held_back_by_a_plain_one(self):
        with patch("data.history._fetch_historical_uncached", return_value=pl.DataFrame()) as fetch:
            history.get_historical_data(*self.KEY)
            with history.kis_history_fallback():
                history.get_historical_data(*self.KEY)      # also asks KIS: fetched
                history.get_historical_data(*self.KEY)      # held back now
            history.get_historical_data(*self.KEY)          # held back by the wider attempt
        self.assertEqual(fetch.call_count, 2)

    def test_an_answer_clears_the_mark(self):
        good = _frame([date(2025, 1, 2)])
        with patch("data.history._fetch_historical_uncached", side_effect=[pl.DataFrame(), good]):
            history.get_historical_data(*self.KEY)
            self.now[0] += history._EMPTY_RETRY_SEC
            self.assertEqual(history.get_historical_data(*self.KEY).height, 1)
        self.assertNotIn(self.KEY, history._EMPTY_AT)


# ── 2. Naver partial chunk failure ──────────────────────────────────────────

class TestNaverChunkFailureGoesToKis(unittest.TestCase):
    def test_naver_reports_the_codes_of_the_failed_chunk(self):
        codes = [f"{i:06d}" for i in range(60)]                  # two chunks: 50 + 10

        def get(url, timeout):
            if "000050" in url:
                raise requests.ConnectionError("chunk lost")
            reply = MagicMock()
            reply.raise_for_status.return_value = None
            reply.json.return_value = {"datas": [{"itemCode": "000000", "closePrice": "1,000"}]}
            return reply

        failed = []
        with patch.object(naver._NAVER_SESSION, "get", side_effect=get):
            got = naver.fetch_naver_realtime_quotes(codes, failed=failed)
        self.assertEqual(list(got), ["000000"])
        self.assertEqual(failed, codes[50:])

    def test_quotes_fill_the_failed_chunk_from_kis(self):
        def naver_quotes(codes, nxt=False, failed=None):
            failed.extend(["000660"])
            return {"005930": NaverQuote(100.0, 100.0, date(2026, 12, 11))}

        with patch("data.collectors.naver.fetch_naver_realtime_quotes", side_effect=naver_quotes), \
                patch("data.collectors.kis.fetch_kis_multi_quotes", return_value={"000660": (200.0, 200.0)}) as ks:
            got = quotes.get_kr_quotes(["005930", "000660"])
        self.assertEqual(ks.call_args.args[0], ["000660"])
        self.assertEqual((got["005930"].source, got["000660"].source), ("naver", "kis"))
        self.assertEqual(quotes.provider_status(), [])            # Naver still serves the feed

    def test_a_kis_failure_leaves_naver_s_quotes(self):
        def naver_quotes(codes, nxt=False, failed=None):
            failed.extend(["000660"])
            return {"005930": NaverQuote(100.0, 100.0, date(2026, 12, 11))}

        with patch("data.collectors.naver.fetch_naver_realtime_quotes", side_effect=naver_quotes), \
                patch("data.collectors.kis.fetch_kis_multi_quotes", side_effect=RuntimeError("kis down")):
            got = quotes.get_kr_quotes(["005930", "000660"])
        self.assertEqual(list(got), ["005930"])


# ── 3. investor flows and the KRX calendar ──────────────────────────────────

def _flow_rows(days):
    return [{"Date": d.strftime("%Y.%m.%d"), "Close": 1000, "Foreigner": 1, "Institution": 2, "Retail": -3}
            for d in sorted(days, reverse=True)]


class TestFlowsSessionCalendar(unittest.TestCase):
    TODAY = date(2026, 10, 12)          # Monday; Friday 10-09 is Hangul Day (closed)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(flows, "FLOWS_CACHE_DIR", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def test_last_session_skips_a_holiday(self):
        with patch.object(flows, "get_krx_sessions", return_value=[date(2026, 10, 7), date(2026, 10, 8)]) as cal:
            self.assertEqual(flows._last_expected_session(self.TODAY), date(2026, 10, 8))
            self.assertEqual(flows._last_expected_session(self.TODAY), date(2026, 10, 8))
        self.assertEqual(cal.call_count, 1)                       # kept for the day

    def test_weekday_rule_without_the_calendar(self):
        with patch.object(flows, "get_krx_sessions", side_effect=RuntimeError("no answer")):
            self.assertEqual(flows._last_expected_session(self.TODAY), date(2026, 10, 9))

    def test_holiday_does_not_refetch_every_call(self):
        rows = _flow_rows([date(2026, 10, 6), date(2026, 10, 7), date(2026, 10, 8)])
        with patch.object(flows, "get_krx_sessions", return_value=[date(2026, 10, 8)]), \
                patch.object(flows, "fetch_investor_trend_paged", return_value=(rows, True)) as fetch:
            flows.get_investor_flows("005930", "2026-10-06", today=self.TODAY)
            flows.get_investor_flows("005930", "2026-10-06", today=self.TODAY)
        self.assertEqual(fetch.call_count, 1)

    def test_halted_stock_is_not_refetched_every_call(self):
        old = _flow_rows([date(2026, 9, 1), date(2026, 9, 2)])
        with patch.object(flows, "get_krx_sessions", return_value=[date(2026, 10, 8)]), \
                patch.object(flows, "fetch_investor_trend_paged", return_value=(old, True)) as fetch, \
                patch("data.flows.time.monotonic", return_value=5000.0):
            flows.get_investor_flows("000001", "2026-09-01", today=self.TODAY)
            flows.get_investor_flows("000001", "2026-09-01", today=self.TODAY)
            self.assertEqual(fetch.call_count, 1)
        with patch.object(flows, "get_krx_sessions", return_value=[date(2026, 10, 8)]), \
                patch.object(flows, "fetch_investor_trend_paged", return_value=(old, True)) as fetch, \
                patch("data.flows.time.monotonic", return_value=5000.0 + flows._RECENT_RECHECK_SEC):
            flows.get_investor_flows("000001", "2026-09-01", today=self.TODAY)
        self.assertEqual(fetch.call_count, 1)                     # asked again after the interval
        with open(os.path.join(self.tmp.name, "000001.json"), encoding="utf-8") as f:
            self.assertEqual(max(r["Date"] for r in json.load(f)["rows"]), "2026-09-02")


# ── 4. Yahoo bulk prefetch and USD/KRW ──────────────────────────────────────

class TestBulkPrefetchSkipsFreshSymbols(unittest.TestCase):
    START = "2025-01-01"

    def setUp(self):
        # The bulk build stages get_valuation_history's frames (docs/ui.md 8.154).
        for key in (("AAPL", self.START, "valuation"), ("BRK.B", self.START, "valuation"),
                    ("MSFT", self.START, "valuation")):
            dcache._HIST_CACHE.pop(key, None)
            dcache._HIST_CACHE_FETCHED_AT.pop(key, None)
        self.addCleanup(lambda: [dcache._HIST_CACHE.pop((s, self.START, "valuation"), None) for s in ("AAPL", "BRK.B")])
        for sym in ("AAPL", "BRK.B"):
            dcache._HIST_CACHE[(sym, self.START, "valuation")] = _frame([date(2025, 1, 2)])
            dcache._HIST_CACHE_FETCHED_AT[(sym, self.START, "valuation")] = datetime.now()
        self.run_state = yahoo._UsBulkRun(market_name="NASDAQ", fx_rate=1400.0, total=3, progress_callback=None,
                                          naver_mcaps={}, lock=threading.Lock(),
                                          yf_semaphore=threading.Semaphore(1), start=self.START)

    def test_only_the_stale_symbols_are_downloaded(self):
        with patch("data.history._hist_df_is_stale", return_value=False), \
                patch("yfinance.download", return_value=pd.DataFrame()) as download:
            yahoo._prefetch_chunk_history(["AAPL", "BRK-B"], self.run_state)
            download.assert_not_called()
            yahoo._prefetch_chunk_history(["AAPL", "MSFT"], self.run_state)
        self.assertEqual(download.call_args.args[0], ["MSFT"])


class TestUsdKrwIncrementalRefresh(unittest.TestCase):
    def setUp(self):
        saved = dict(dcache._USD_KRW_CACHE)
        self.addCleanup(lambda: (dcache._USD_KRW_CACHE.clear(), dcache._USD_KRW_CACHE.update(saved)))

    def test_cached_series_asks_only_for_the_recent_bars(self):
        cached = pl.DataFrame({"Date": [date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 9)],
                               "Close": [1400.0, 1410.0, 1411.0]})
        recent = pd.DataFrame({"Close": [1412.0, 1420.0]}, index=pd.to_datetime(["2026-12-09", "2026-12-10"]))
        dcache._USD_KRW_CACHE.update(rate=1411.0, df=cached, fetched_at=datetime.now() - timedelta(days=1),
                                     failed_at=None)
        with patch("data.fx._usd_krw_refetch_due", return_value=True), \
                patch("data.fx._fetch_usd_krw_history", return_value=recent) as fetch:
            self.assertEqual(fx.get_usd_krw_rate(), 1420.0)
        self.assertEqual(fetch.call_args.args[0].date(), date(2026, 12, 2))
        df = dcache._USD_KRW_CACHE["df"]
        self.assertEqual(df.get_column("Date").to_list(),
                         [date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)])
        self.assertEqual(df.get_column("Close").to_list(), [1400.0, 1410.0, 1412.0, 1420.0])

    def test_no_series_fetches_the_whole_history(self):
        dcache._USD_KRW_CACHE.update(rate=None, df=None, fetched_at=None, failed_at=None)
        whole = pd.DataFrame({"Close": [1300.0]}, index=pd.to_datetime(["2026-12-10"]))
        with patch("data.fx._fetch_usd_krw_history", return_value=whole) as fetch:
            self.assertEqual(fx.get_usd_krw_rate(), 1300.0)
        self.assertEqual(fetch.call_args.args, ())


# ── 5. KR3Y refetch interval ────────────────────────────────────────────────

class TestKr3yRefetchInterval(unittest.TestCase):
    def setUp(self):
        saved = dict(dcache._KR3Y_CACHE)
        self.addCleanup(lambda: (dcache._KR3Y_CACHE.clear(), dcache._KR3Y_CACHE.update(saved)))

    def test_stale_series_is_not_read_again_on_every_call(self):
        cached = pd.DataFrame({"Close": [3.1]}, index=pd.to_datetime(["2026-12-10"]))
        dcache._KR3Y_CACHE.update(df=cached, tried=None)
        empty = MagicMock()
        empty.raise_for_status.return_value = None
        empty.json.return_value = {"result": []}
        with patch.object(naver._NAVER_SESSION, "get", return_value=empty) as get, \
                patch("data.collectors.naver._pdf_is_stale", return_value=True), \
                self.assertLogs("data.collectors.naver", level="WARNING"):
            self.assertIs(naver._get_kr3y_df(), cached)
            calls = get.call_count
            self.assertIs(naver._get_kr3y_df(), cached)           # inside the interval: no request
            self.assertEqual(get.call_count, calls)
            dcache._KR3Y_CACHE["tried"] = (cached, datetime.now() - naver._KR3Y_REFETCH_TTL)
            naver._get_kr3y_df()
            self.assertGreater(get.call_count, calls)


# ── 6. one KOSPI / KOSDAQ alias map ─────────────────────────────────────────

class TestKrIndexName(unittest.TestCase):
    def test_every_spelling(self):
        for alias in ("KOSPI", "^KS11", "KS11", " ks11 "):
            self.assertEqual(dcache.kr_index_name(alias), "KOSPI")
        for alias in ("KOSDAQ", "^KQ11", "KQ11"):
            self.assertEqual(dcache.kr_index_name(alias), "KOSDAQ")
        for other in ("005930", "^GSPC", "", None):
            self.assertIsNone(dcache.kr_index_name(other))

    def test_quotes_index_aliases(self):
        with patch("data.collectors.naver.fetch_naver_realtime_index_prices", return_value={"KOSPI": 2500.0}):
            got = quotes.get_kr_index_prices(["^KS11"])
        self.assertEqual(got, {"KOSPI": 2500.0, "^KS11": 2500.0, "KS11": 2500.0})



# ── 7. Naver daily-bar circuit breaker ──────────────────────────────────────

class TestNaverDailyBarBreaker(unittest.TestCase):
    def setUp(self):
        naver._DAILY_BREAKER.reset()
        self.addCleanup(naver._DAILY_BREAKER.reset)
        self.now = [1000.0]
        for target, kwargs in (("data.collectors.naver.time.sleep", {}),
                               ("data.collectors.naver.time.monotonic", {"side_effect": lambda: self.now[0]})):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _bars():
        reply = MagicMock()
        reply.raise_for_status.return_value = None
        reply.text = "[['date','open','high','low','close','volume'],['20261211',1,2,0.5,1.5,100]]"
        return reply

    def test_three_failures_put_the_feed_aside_until_the_retry_time(self):
        with patch.object(naver._NAVER_SESSION, "get", side_effect=requests.ConnectionError("blocked")) as get, \
                self.assertLogs("data.collectors.naver", level="WARNING") as logs:
            for _ in range(naver._DAILY_BREAKER.fails_to_skip):
                self.assertTrue(naver._fast_kr_history("005930", "2026-12-01").is_empty())
            sent = get.call_count
            self.assertTrue(naver._fast_kr_history("005930", "2026-12-01").is_empty())
            self.assertEqual(get.call_count, sent)                 # aside: no request
        self.assertEqual(len([r for r in logs.records if r.levelname == "WARNING"]), 1)   # one line per trip
        self.now[0] += naver._DAILY_BREAKER.retry_after
        with patch.object(naver._NAVER_SESSION, "get", return_value=self._bars()), \
                self.assertLogs("data.collectors.naver", level="WARNING") as logs:
            self.assertEqual(naver._fast_kr_history("005930", "2026-12-01").height, 1)   # the retry
        self.assertIn("1 calls skipped", logs.output[0])
        self.assertEqual(naver._DAILY_BREAKER.fails, 0)

    def test_an_answer_without_bars_is_no_failure(self):
        empty = MagicMock()
        empty.raise_for_status.return_value = None
        empty.text = "[['date','open','high','low','close','volume']]"
        with patch.object(naver._NAVER_SESSION, "get", return_value=empty):
            for _ in range(5):
                self.assertTrue(naver._fast_kr_history("999999", "2026-12-01").is_empty())
        self.assertEqual(naver._DAILY_BREAKER.fails, 0)

    def test_kis_fallback_still_answers_while_naver_is_aside(self):
        naver._DAILY_BREAKER.fails = naver._DAILY_BREAKER.fails_to_skip
        naver._DAILY_BREAKER.retry_at = self.now[0] + 60
        kis_bars = _frame([date(2026, 12, 11)])
        with patch.object(naver._NAVER_SESSION, "get") as get, \
                patch("data.history.get_kis_daily_history", return_value=kis_bars) as kis:
            self.assertTrue(history.kr_daily_history("005930", "2026-12-01").is_empty())   # no other source
            with history.kis_history_fallback():
                self.assertEqual(history.kr_daily_history("005930", "2026-12-01").height, 1)
        get.assert_not_called()
        self.assertEqual(kis.call_count, 1)


# ── 8. KR listing: no silent switch to FDR ──────────────────────────────────

class TestKrListingTotalFailure(unittest.TestCase):
    def test_a_naver_error_fails_the_market(self):
        from data import listing, market
        with patch.object(market, "_fetch_kr_listing_naver", side_effect=requests.ConnectionError("down")), \
                patch.object(listing, "_fetch_kr_listing_fdr_fallback") as fdr_listing:
            with self.assertRaises(naver.IncompleteListing):
                market._kr_listing("KOSDAQ", 100)
        fdr_listing.assert_not_called()

    def test_research_loader_keeps_its_fdr_rule(self):
        from data import listing
        with patch.object(listing, "_fetch_kr_listing_naver", return_value=[]), \
                patch.object(listing, "_fetch_kr_listing_fdr_fallback", return_value=[{"Code": "005930"}]):
            self.assertEqual(listing.get_kr_listing_ranked("KOSPI", 10), [{"Code": "005930"}])


# ── 9. FinanceDataReader timeout ────────────────────────────────────────────

class TestFdrCall(unittest.TestCase):
    def test_result_and_error_pass_through(self):
        self.assertEqual(dcache.fdr_call(lambda a, b: a + b, 1, 2), 3)
        with self.assertRaises(KeyError):
            dcache.fdr_call(lambda: {}["x"])

    def test_a_call_that_hangs_is_given_up(self):
        release = threading.Event()
        self.addCleanup(release.set)
        with self.assertLogs("data.cache", level="WARNING"), self.assertRaises(dcache.FdrTimeout):
            dcache.fdr_call(lambda code: release.wait(5), "USD/KRW", timeout=0.05)

    def test_history_treats_a_timeout_as_no_data(self):
        release = threading.Event()
        self.addCleanup(release.set)
        fake = MagicMock()
        fake.DataReader.side_effect = lambda *a: release.wait(5)
        with patch.object(history, "fdr", fake), patch.object(dcache, "FDR_TIMEOUT_S", 0.05), \
                self.assertLogs("data.cache", level="WARNING"):
            self.assertTrue(history._fetch_historical_uncached("USD/KRW", "2026-01-01").is_empty())


# ── 10. removed index MA helpers ────────────────────────────────────────────

class TestIndexMaHelpersRemoved(unittest.TestCase):
    def test_gone(self):
        from data import market
        self.assertFalse(hasattr(market, "fetch_index_mas"))
        self.assertFalse(hasattr(market, "fetch_all_indices_mas"))


if __name__ == "__main__":
    unittest.main()
