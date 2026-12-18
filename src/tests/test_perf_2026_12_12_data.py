"""Speed changes of the data layer (code review/gemini.md 2026-12-12): sources
asked at once instead of one after another, with the same results and the same
failure handling. Concurrency is checked with a threading.Barrier that every
mocked source must reach: asked one after another, the first one times out.
No network: every source is patched."""
import datetime as dt
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import polars as pl
import requests

from data import market, market_pulse as mp
from data.collectors import krx, naver, yahoo

# The real ones; conftest stubs these for every test.
REAL_FETCH_PULSE = mp.fetch_market_pulse


def _together(n):
    """A function each of `n` concurrent callers must reach before any goes on."""
    barrier = threading.Barrier(n, timeout=5)
    return lambda: barrier.wait()


class _Reply:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


# --- naver._fast_kr_history ------------------------------------------------------

class TestNaverDailyBars(unittest.TestCase):
    def setUp(self):
        naver._DAILY_BREAKER.reset()
        self.addCleanup(naver._DAILY_BREAKER.reset)

    def test_rows_parsed_into_the_same_frame(self):
        body = ("[['날짜','시가','고가','저가','종가','거래량'],\n"
                "['20260105', 10, 12, 9, 11, 100],\n"
                "['bad', 1, 2, 3, 4, 5],\n"            # unreadable date: skipped
                "['20260106', 11, 13, 10, 12],\n"       # short row: skipped
                "['20260107', 12, 14, 11, 13.5, 200],\n"
                "['20260105', 10, 12, 9, 11.5, 150]]")   # same day again: the last kept
        with patch.object(naver._NAVER_SESSION, "get", return_value=_Reply(body)):
            df = naver._fast_kr_history("005930", "2026-01-01")
        self.assertEqual(df.schema, pl.Schema({"Date": pl.Date, "Open": pl.Float64, "High": pl.Float64,
                                               "Low": pl.Float64, "Close": pl.Float64, "Volume": pl.Float64}))
        self.assertEqual(df["Date"].to_list(), [dt.date(2026, 1, 5), dt.date(2026, 1, 7)])
        self.assertEqual(df["Close"].to_list(), [11.5, 13.5])
        self.assertEqual(df["Volume"].to_list(), [150.0, 200.0])

    def test_retries_stop_once_other_calls_put_the_feed_aside(self):
        calls = []

        def down(*a, **k):
            calls.append(1)
            raise requests.ConnectionError("down")

        def other_calls_fail(_seconds):
            # Meanwhile three other codes fail: the feed is put aside.
            for _ in range(3):
                naver._DAILY_BREAKER.failed("other")

        with patch.object(naver._NAVER_SESSION, "get", side_effect=down), \
                patch.object(naver.time, "sleep", side_effect=other_calls_fail):
            df = naver._fast_kr_history("005930", "2026-01-01")
        self.assertTrue(df.is_empty())
        self.assertEqual(len(calls), 1)                 # not three attempts
        self.assertEqual(naver._DAILY_BREAKER.fails, 3)  # and no failure of its own counted

    def test_the_probe_of_a_feed_aside_keeps_its_retries(self):
        for _ in range(3):
            naver._DAILY_BREAKER.failed("before")
        naver._DAILY_BREAKER.retry_at = 0.0             # the pause is over: the next call probes
        calls = []

        def down(*a, **k):
            calls.append(1)
            raise requests.ConnectionError("down")
        with patch.object(naver._NAVER_SESSION, "get", side_effect=down), \
                patch.object(naver.time, "sleep"):
            naver._fast_kr_history("005930", "2026-01-01")
        self.assertEqual(len(calls), 3)
        self.assertEqual(naver._DAILY_BREAKER.fails, 4)

    def test_a_transient_failure_is_still_retried(self):
        replies = [requests.ConnectionError("blip"), _Reply("[['d','o','h','l','c','v'],['20260105',1,1,1,1,1]]")]
        with patch.object(naver._NAVER_SESSION, "get", side_effect=replies), \
                patch.object(naver.time, "sleep"):
            df = naver._fast_kr_history("005930", "2026-01-01")
        self.assertEqual(df.height, 1)


# --- market_pulse.attach_market_pulse -----------------------------------------------

class TestMarketPulseAtOnce(unittest.TestCase):
    def test_every_source_is_asked_at_once(self):
        meet = _together(4)

        def pulse(market):
            meet()
            return {"market": market}

        def futures():
            meet()
            return {"foreign": 1}

        def hy():
            meet()
            return {"bp": 300.0}
        rows = [{"ticker": "^KS11", "is_index": True}, {"ticker": "^KQ11", "is_index": True},
                {"ticker": "^TNX", "is_index": True}]
        with patch.object(mp, "fetch_market_pulse", side_effect=pulse), \
                patch.object(mp, "fetch_futures_flows", side_effect=futures), \
                patch.object(mp, "get_hy_oas", side_effect=hy):
            self.assertTrue(mp.attach_market_pulse(rows))
        self.assertEqual(rows[0]["pulse"], {"market": "KOSPI", "futures": {"foreign": 1}})
        self.assertEqual(rows[1]["pulse"], {"market": "KOSDAQ"})
        self.assertEqual(rows[2]["hy_oas"], {"bp": 300.0})

    def test_only_the_rows_there_are_asked_for(self):
        rows = [{"ticker": "^KQ11", "is_index": True}]
        pulse, futures, hy = MagicMock(return_value=None), MagicMock(), MagicMock()
        with patch.object(mp, "fetch_market_pulse", pulse), patch.object(mp, "fetch_futures_flows", futures), \
                patch.object(mp, "get_hy_oas", hy):
            self.assertFalse(mp.attach_market_pulse(rows))
        pulse.assert_called_once_with("KOSDAQ")
        futures.assert_not_called()
        hy.assert_not_called()
        self.assertFalse(mp.attach_market_pulse([]))

    def test_no_pulse_no_futures_on_it(self):
        rows = [{"ticker": "^KS11", "is_index": True}]
        with patch.object(mp, "fetch_market_pulse", return_value=None), \
                patch.object(mp, "fetch_futures_flows", return_value={"foreign": 1}):
            self.assertFalse(mp.attach_market_pulse(rows))
        self.assertNotIn("pulse", rows[0])

    def test_the_first_day_s_past_sessions_are_asked_per_market_at_once(self):
        # Each market's chain (integration, dates, four past sessions) runs beside the others.
        mp.reset()
        lock, active, peak = threading.Lock(), [0], [0]
        integration = {"upDownStockInfo": {"riseCount": "1", "steadyCount": "1", "fallCount": "1"},
                       "dealTrendInfo": {"bizdate": "20261211", "foreignValue": "1", "institutionalValue": "2"}}

        def get(url):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.02)
            with lock:
                active[0] -= 1
            if url.endswith("/integration"):
                return integration
            if "/price?" in url:
                return [{"localTradedAt": f"2026-12-{d:02d}"} for d in (11, 10, 9, 8, 7, 4)]
            return {"foreignValue": "1", "institutionalValue": "1"}
        rows = [{"ticker": "^KS11", "is_index": True}, {"ticker": "^KQ11", "is_index": True}]
        with patch.object(mp, "fetch_market_pulse", REAL_FETCH_PULSE), patch.object(mp, "_get", side_effect=get):
            self.assertTrue(mp.attach_market_pulse(rows))
        self.assertEqual(rows[0]["pulse"]["foreign_5d"], 5)
        self.assertEqual(rows[1]["pulse"]["foreign_5d"], 5)
        self.assertGreaterEqual(peak[0], 2)
        mp.reset()


class TestIndicesAndPulseTogether(unittest.TestCase):
    def test_the_pulse_runs_beside_the_index_rows_and_lands_on_them(self):
        meet = _together(2)

        def index_row(item):
            label, (ticker, _color) = item
            if ticker == "^KS11":
                meet()
            return {"ticker": ticker, "is_index": True, "index_order": 0}

        def pulse(rows):
            meet()
            for r in rows:
                if r["ticker"] == "^KS11":
                    r["pulse"] = {"rise": 1}
                if r["ticker"] == "^TNX":
                    r["hy_oas"] = {"bp": 1.0}
            return True
        with patch.object(market, "fetch_indice_as_stock", side_effect=index_row), \
                patch.object(market, "attach_market_pulse", side_effect=pulse):
            rows = market.fetch_major_indices_as_stocks()
        by = {r["ticker"]: r for r in rows}
        self.assertEqual(by["^KS11"]["pulse"], {"rise": 1})
        self.assertEqual(by["^TNX"]["hy_oas"], {"bp": 1.0})
        self.assertNotIn("pulse", by["^KQ11"])

    def test_a_missing_index_row_and_a_failed_pulse_leave_the_rest(self):
        def index_row(item):
            ticker = item[1][0]
            return None if ticker == "^KS11" else {"ticker": ticker, "is_index": True}
        with patch.object(market, "fetch_indice_as_stock", side_effect=index_row), \
                patch.object(market, "attach_market_pulse", side_effect=RuntimeError("bug")):
            rows = market.fetch_major_indices_as_stocks()
        self.assertNotIn("^KS11", {r["ticker"] for r in rows})
        self.assertTrue(all("pulse" not in r for r in rows))


# --- market.fetch_index_members ----------------------------------------------------

class TestIndexMembersAtOnce(unittest.TestCase):
    def test_quotes_per_and_consensus_at_once(self):
        from data.quotes import Quote
        meet = _together(3)
        listing = [{"Code": "005930", "Name": "Samsung", "Marcap": 100}]

        def quotes(codes, nxt=False):
            meet()
            return {"005930": Quote(100.0, 100.0, None, "naver")}

        def per(codes):
            meet()
            return {"005930": {"eps": 10.0, "bps": 50.0}}

        def annual(codes):
            meet()
            return {"005930": {"period": "2026.12", "eps": 20.0, "bps": 60.0}}
        with patch.object(market, "_kr_listing", return_value=listing), \
                patch.object(market, "get_kr_quotes", side_effect=quotes), \
                patch.object(market, "fetch_naver_per_batch", side_effect=per), \
                patch.object(market, "fetch_naver_annual_consensus_batch", side_effect=annual):
            rows = market.fetch_index_members("KOSPI", 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["trailing_per"], 10.0)
        self.assertEqual(rows[0]["forward_per"], 5.0)

    def test_a_failed_quote_batch_is_still_no_members(self):
        with patch.object(market, "_kr_listing", return_value=[{"Code": "005930", "Name": "S", "Marcap": 1}]), \
                patch.object(market, "get_kr_quotes", side_effect=RuntimeError("bug")), \
                patch.object(market, "fetch_naver_per_batch", return_value={}), \
                patch.object(market, "fetch_naver_annual_consensus_batch", return_value={}):
            self.assertEqual(market.fetch_index_members("KOSPI", 1), [])


# --- UniverseLightweightFetchThread --------------------------------------------------


# --- account_threads --------------------------------------------------------------


# --- chart_threads.StockMaThread ------------------------------------------------------

class TestStockMaAtOnce(unittest.TestCase):


    def test_no_side_data_for_other_markets(self):
        from services import chart as cs
        self.assertEqual(cs.side_data("AAPL", "NASDAQ 100"), [])


# --- yahoo.fetch_us_stock_data_bulk ------------------------------------------------------

class TestUsBulkCapsBesideTheChunks(unittest.TestCase):
    def test_the_naver_caps_load_beside_the_chunks_and_still_fill_a_missing_cap(self):
        meet = _together(2)

        def caps(market_name, total):
            meet()
            return {"AAPL": 3e12}

        def chunk(items, run):
            meet()
            return [{"ticker": s, "cap": run.naver_mcap(s), "bps_trailing": None} for s, _n in items]
        with patch.object(yahoo, "_prefetch_naver_us_market_caps", side_effect=caps), \
                patch.object(yahoo, "_process_us_chunk", side_effect=chunk), \
                patch.object(yahoo, "fill_missing_bps", return_value={}):
            rows = yahoo.fetch_us_stock_data_bulk([("AAPL", "Apple"), ("MSFT", "Microsoft")], "NASDAQ 100", 1.0)
        self.assertEqual({r["ticker"]: r["cap"] for r in rows}, {"AAPL": 3e12, "MSFT": 0})

    def test_a_prefetch_that_raises_still_raises(self):
        with patch.object(yahoo, "_prefetch_naver_us_market_caps", side_effect=RuntimeError("bug")), \
                patch.object(yahoo, "_process_us_chunk", return_value=[]), \
                patch.object(yahoo, "fill_missing_bps", return_value={}):
            with self.assertRaises(RuntimeError):
                yahoo.fetch_us_stock_data_bulk([("AAPL", "Apple")], "NASDAQ 100", 1.0)

    def test_a_run_built_with_a_dict_reads_it(self):
        run = yahoo._UsBulkRun(market_name="NASDAQ 100", fx_rate=1.0, total=1, progress_callback=None,
                               naver_mcaps={"AAPL": 5.0}, lock=threading.Lock(), yf_semaphore=None)
        self.assertEqual((run.naver_mcap("AAPL"), run.naver_mcap("MSFT")), (5.0, 0))


# --- krx.fetch_vkospi_history ----------------------------------------------------------

class TestVkospiPace(unittest.TestCase):
    def _fetch(self, dates_missing):
        sleeps = []
        cache = {}
        with patch.object(krx, "_load_vkospi_cache", return_value=cache), \
                patch.object(krx, "_save_vkospi_cache"), \
                patch.object(krx, "_get_krx_auth_key", return_value="k"), \
                patch.object(krx, "_fill_from_kis", return_value=False), \
                patch.object(krx, "fetch_krx_derivative_index_day", return_value={}), \
                patch.object(krx.time, "sleep", side_effect=sleeps.append):
            krx._VKOSPI_LAST_FAIL_TS["ts"] = 0.0
            krx.fetch_vkospi_history(dates_missing[0], dates_missing[-1])
        return sleeps

    def test_a_lone_date_is_asked_without_the_pause(self):
        self.assertEqual(self._fetch(["2026-12-11"]), [])

    def test_several_dates_keep_the_pause(self):
        self.assertEqual(self._fetch(["2026-12-07", "2026-12-11"]), [0.3] * 5)


# --- the Naver pool covers the concurrent requests to one host -----------------------------

def test_naver_pool_covers_both_markets_per_and_consensus_at_once():
    """A full refresh of KOSPI and KOSDAQ asks m.stock.naver.com from the PER (30)
    and the consensus (16) pools of both markets at once; a connection pool is per
    host, so that host's peak is what has to fit (code review/gemini.md 2026-12-12 P0)."""
    import inspect
    adapter = naver._NAVER_SESSION.get_adapter("https://m.stock.naver.com/")
    per = inspect.signature(naver.fetch_naver_per_batch).parameters["max_workers"].default
    annual = inspect.signature(naver.fetch_naver_annual_consensus_batch).parameters["max_workers"].default
    assert adapter._pool_maxsize >= 2 * (per + annual)
