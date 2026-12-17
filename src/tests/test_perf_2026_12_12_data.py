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


def _frame(closes, start=dt.date(2026, 1, 5)):
    days = [start + dt.timedelta(days=i) for i in range(len(closes))]
    return pl.DataFrame({"Date": days, "Open": closes, "High": closes, "Low": closes,
                         "Close": closes, "Volume": [1.0] * len(closes)})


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

    def test_the_thread_asks_the_markets_at_once_and_keeps_a_failure_apart(self):
        from threads import universe_threads as ut
        meet = _together(2)

        def members(market_name, top_n):
            meet()
            if market_name == "S&P500":
                raise RuntimeError("bug")
            return [{"ticker": "AAPL"}]
        got = {}
        t = ut.IndexMembersThread(["NASDAQ 100", "S&P500"])
        t.finished_all.connect(got.update)
        with patch("services.universe.fetch_index_members", side_effect=members):
            t.run()
        self.assertEqual(got, {"NASDAQ 100": [{"ticker": "AAPL"}], "S&P500": []})


# --- UniverseLightweightFetchThread --------------------------------------------------

def _lightweight_rows():
    return [{"ticker": "005930", "market": "KOSPI", "price": 100.0, "changes": {}},
            {"ticker": "000660", "market": "KOSPI", "price": 200.0, "changes": {}},
            {"ticker": "AAPL", "market": "NASDAQ 100", "price": 1400.0, "usd_price": 1.0, "currency": "$",
             "changes": {}},
            {"ticker": "^KS11", "is_index": True, "price": 1.0, "pulse": {"old": 1}},
            {"ticker": "VKOSPI", "is_index": True, "price": 20.0}]


class TestLightweightTickAtOnce(unittest.TestCase):
    def _run(self, rows, **patches):
        from threads import universe_threads as ut
        import data_fetcher
        from data.quotes import Quote
        defaults = {
            "get_kr_quotes": lambda codes, nxt=False: {c: Quote(150.0, 150.0, None, "naver") for c in codes},
            "get_kr_index_prices": lambda symbols: {"^KS11": 2.0},
            "fetch_us_quotes": lambda tickers: {"AAPL": (2.0, None)},
            "get_kr3y_quote": lambda: None,
            "fetch_historical_changes": lambda t, p, df_pd=None, mode="pct", quote_date=None: {"for": (t, p)},
            "refresh_close_only_rows": lambda rs: False,
            "attach_market_pulse": lambda rs: False,
        }
        defaults.update(patches)
        got = {}
        t = ut.UniverseLightweightFetchThread(rows)
        t.finished_all.connect(lambda data: got.update(data=data))
        t.failed.connect(lambda e: got.update(error=e))
        with patch.multiple(data_fetcher, **{k: MagicMock(side_effect=v) for k, v in defaults.items()}):
            t.run()
        return got

    def test_sources_at_once_and_their_writes_land_on_the_rows(self):
        meet = _together(5)       # KR quotes, KR index, US quotes, VKOSPI, the pulse

        def wait_then(value):
            def f(*a, **k):
                meet()
                return value
            return f

        def close_only(rows):
            meet()
            row = next(r for r in rows if r["ticker"] == "VKOSPI")
            row["price"], row["as_of"] = 21.0, "2026-12-11"
            return True

        def pulse(rows):
            meet()
            row = next(r for r in rows if r["ticker"] == "^KS11")
            row["pulse"] = {"rise": 3}
            return True
        from data.quotes import Quote
        got = self._run(_lightweight_rows(),
                        get_kr_quotes=wait_then({"005930": Quote(150.0, 150.0, None, "naver")}),
                        get_kr_index_prices=wait_then({"^KS11": 2.0}),
                        fetch_us_quotes=wait_then({"AAPL": (2.0, None)}),
                        refresh_close_only_rows=close_only, attach_market_pulse=pulse)
        self.assertNotIn("error", got)
        by = {r["ticker"]: r for r in got["data"]}
        self.assertEqual(by["005930"]["price"], 150.0)
        self.assertEqual(by["005930"]["changes"], {"for": ("005930", 150.0)})
        self.assertEqual(by["000660"]["changes"], {})                 # no quote: unchanged
        self.assertEqual(by["AAPL"]["usd_price"], 2.0)
        self.assertEqual(by["AAPL"]["price"], 2800.0)                 # the row's own KRW rate
        self.assertEqual(by["^KS11"]["price"], 2.0)                   # the quote and ...
        self.assertEqual(by["^KS11"]["pulse"], {"rise": 3})           # ... the pulse, both
        self.assertEqual((by["VKOSPI"]["price"], by["VKOSPI"]["as_of"]), (21.0, "2026-12-11"))

    def test_a_failed_quote_stage_writes_no_side_result(self):
        def pulse(rows):
            for r in rows:
                if r["ticker"] == "^KS11":
                    r["pulse"] = {"new": 1}
        got = self._run(_lightweight_rows(), get_kr_quotes=RuntimeError("down"), attach_market_pulse=pulse)
        self.assertEqual(got["error"], "down")
        by = {r["ticker"]: r for r in got["data"]}
        self.assertEqual(by["^KS11"]["pulse"], {"old": 1})
        self.assertEqual(by["005930"]["price"], 100.0)

    def test_a_failed_side_call_is_logged_and_keeps_what_it_wrote(self):
        def pulse(rows):
            next(r for r in rows if r["ticker"] == "^KS11")["pulse"] = {"part": 1}
            raise RuntimeError("bug")
        with self.assertLogs("services.universe", "WARNING") as logs:
            got = self._run(_lightweight_rows(), attach_market_pulse=pulse)
        self.assertNotIn("error", got)
        self.assertEqual({r["ticker"]: r for r in got["data"]}["^KS11"]["pulse"], {"part": 1})
        self.assertTrue(any("Market pulse failed" in line for line in logs.output))

    def test_the_changes_are_computed_at_once_and_one_failure_stays_apart(self):
        meet = _together(2)

        def changes(ticker, price, df_pd=None, mode="pct", quote_date=None):
            meet()
            if ticker == "000660":
                raise RuntimeError("bug")
            return {"for": ticker}
        rows = [r for r in _lightweight_rows() if not r.get("is_index")]
        got = self._run(rows, fetch_historical_changes=changes, fetch_us_quotes=lambda t: {})
        by = {r["ticker"]: r for r in got["data"]}
        self.assertEqual(by["005930"]["changes"], {"for": "005930"})
        self.assertEqual(by["000660"]["changes"], {})
        self.assertEqual(by["000660"]["price"], 150.0)                # the price is still written


# --- account_threads --------------------------------------------------------------

class TestAssetTrendAtOnce(unittest.TestCase):
    def _run(self, trades, history):
        import trade_db
        from threads.account_threads import AssetTrendThread
        got = {}
        t = AssetTrendThread()
        t.finished.connect(lambda r, e: got.update(r=r, e=e))
        with patch.object(trade_db, "load_cash_flows", return_value=[]), \
                patch.object(trade_db, "load_all_trades", return_value=trades), \
                patch.object(trade_db, "load_split_factors", return_value={}), \
                patch.object(trade_db, "load_weekly_snapshots", return_value={}), \
                patch("threads.account_threads.get_valuation_history", side_effect=history), \
                patch("threads.account_threads.get_historical_data", return_value=_frame([2.0, 3.0])), \
                patch("data_fetcher.get_usd_krw_base_history", return_value={"2026-01-05": 1400.0}), \
                patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                patch("threads.account_threads.build", return_value={}), \
                patch.object(AssetTrendThread, "_overlay_live"):
            t.run()
        return got

    def test_histories_at_once_inside_the_kis_fallback(self):
        from data import history
        meet = _together(3)
        seen = {}

        def history_of(ticker, start, krx=False):
            meet()
            seen[ticker] = history._KIS_FALLBACK.get()
            return _frame([float(len(ticker)), 1.0])
        trades = [{"ticker": t, "buy_date": "2026-01-05"} for t in ("A", "BB", "CCC")]
        got = self._run(trades, history_of)
        self.assertEqual(got["e"], "")
        self.assertEqual(seen, {"A": True, "BB": True, "CCC": True})
        self.assertEqual(list(got["r"]["prices"]), ["A", "BB", "CCC"])     # sorted, as before
        self.assertEqual(got["r"]["prices"]["CCC"], {"2026-01-05": 3.0, "2026-01-06": 1.0})
        self.assertEqual(got["r"]["kospi"], {"2026-01-05": 2.0, "2026-01-06": 3.0})
        self.assertEqual(got["r"]["fx"], {"2026-01-05": 1400.0})

    def test_a_failed_history_is_still_the_run_s_error(self):
        def history_of(ticker, start, krx=False):
            if ticker == "B":
                raise RuntimeError("boom")
            return _frame([1.0])
        got = self._run([{"ticker": "A", "buy_date": "2026-01-05"}, {"ticker": "B", "buy_date": "2026-01-05"}],
                        history_of)
        self.assertEqual((got["r"], got["e"]), ({}, "boom"))

    def test_live_prices_at_once(self):
        from threads.account_threads import AssetTrendThread
        import data_fetcher
        meet = _together(3)

        def kr(codes, nxt=False):
            meet()
            return {"005930": 70000.0}

        def us(symbols, timeout=None):
            meet()
            return {"AAPL": {"regularMarketPrice": 200.0}}

        def kospi(symbols):
            meet()
            return {"KOSPI": 2600.0}
        today = dt.date.today().isoformat()
        trades = [{"ticker": "005930", "qty": 1, "buy_date": "2026-01-05"},
                  {"ticker": "AAPL", "qty": 1, "buy_date": "2026-01-05"}]
        prices = {"005930": {"2026-01-05": 1.0}, "AAPL": {"2026-01-05": 1.0}}
        kospi_closes = {"2026-01-05": 1.0}
        with patch.object(AssetTrendThread, "held_tickers", staticmethod(lambda tr, d: {"005930", "AAPL"})), \
                patch.object(data_fetcher, "get_kr_prices", side_effect=kr), \
                patch.object(data_fetcher, "yf_quote_batch", side_effect=us), \
                patch.object(data_fetcher, "get_kr_index_prices", side_effect=kospi):
            AssetTrendThread()._overlay_live(trades, prices, kospi_closes, today)
        self.assertEqual(prices["005930"][today], 70000.0)
        self.assertEqual(prices["AAPL"][today], 200.0)
        self.assertEqual(kospi_closes[today], 2600.0)

    def test_one_live_source_failing_leaves_the_others(self):
        from threads.account_threads import AssetTrendThread
        import data_fetcher
        today = dt.date.today().isoformat()
        prices = {"005930": {"2026-01-05": 1.0}, "AAPL": {"2026-01-05": 1.0}}
        kospi_closes = {}
        with patch.object(AssetTrendThread, "held_tickers", staticmethod(lambda tr, d: {"005930", "AAPL"})), \
                patch.object(data_fetcher, "get_kr_prices", return_value={"005930": 5.0}), \
                patch.object(data_fetcher, "yf_quote_batch", side_effect=RuntimeError("yahoo")), \
                patch.object(data_fetcher, "get_kr_index_prices", return_value={"KOSPI": 9.0}):
            AssetTrendThread()._overlay_live([], prices, kospi_closes, today)
        self.assertEqual(prices["005930"][today], 5.0)
        self.assertNotIn(today, prices["AAPL"])
        self.assertEqual(kospi_closes[today], 9.0)


class TestPositionQuotesAtOnce(unittest.TestCase):
    def test_kr_and_us_quotes_at_once(self):
        from threads.account_threads import PositionPriceFetchThread
        import data_fetcher
        meet = _together(2)
        seen_kr = {}

        def kr(codes, nxt=False):
            meet()
            seen_kr["codes"] = sorted(codes)
            return {"005930": 70000.0}

        def us(symbols, timeout=None, chunk_size=None):
            meet()
            return {"AAPL": {"regularMarketPrice": 200.0, "longName": "Apple"}}
        t = PositionPriceFetchThread(["Samsung", "Apple"], ["005930", "AAPL"], ["KOSPI", "NASDAQ"],
                                     [1, 1], [1, 1], [1, 1])
        with patch.object(data_fetcher, "_get_listing_with_norm", return_value=None), \
                patch.object(data_fetcher, "get_kr_prices", side_effect=kr), \
                patch.object(data_fetcher, "yf_quote_batch", side_effect=us), \
                patch.object(data_fetcher, "get_usd_krw_rate", return_value=1400.0), \
                patch.object(PositionPriceFetchThread, "_trend_changes", return_value=(None, None, None)):
            rows = t._run()
        self.assertEqual(seen_kr["codes"], ["005930"])                # only the KR names
        by = {r["ticker"]: r for r in rows}
        self.assertEqual(by["005930"]["curr_price"], 70000.0)
        self.assertEqual(by["AAPL"]["curr_price"], 200.0 * 1400.0)


# --- chart_threads.StockMaThread ------------------------------------------------------

class TestStockMaAtOnce(unittest.TestCase):
    def test_investor_flows_beside_the_price_frame(self):
        from data import history
        from threads import chart_threads as ct
        from services import chart as cs     # the work since 2026-12-17
        import data_fetcher
        meet = _together(2)
        seen = {}

        def frame(ticker, market, windows=(20,)):
            meet()
            return _frame([1.0, 2.0]), None

        def flows(ticker, days=60):
            meet()
            seen["fallback"] = history._KIS_FALLBACK.get()
            return [{"date": "2026-01-05"}]
        got = {}
        t = ct.StockMaThread("005930", "Samsung", "KOSPI")
        t.finished.connect(lambda *args: got.update(args=args))
        with patch.object(cs, "fetch_stock_ma_multi", side_effect=frame), \
                patch.object(cs, "attach_market_index", side_effect=lambda df, m: df), \
                patch.object(data_fetcher, "fetch_investor_trend", side_effect=flows), \
                patch.object(cs, "stock_chart_overlays", return_value=[]), \
                patch.object(cs, "held_buys", return_value=[]):
            t.run()
        self.assertEqual(got["args"][3], "")
        self.assertEqual(got["args"][4], [{"date": "2026-01-05"}])
        self.assertTrue(seen["fallback"])

    def test_a_failed_side_fetch_is_still_the_chart_s_error(self):
        from threads import chart_threads as ct
        from services import chart as cs     # the work since 2026-12-17
        import data_fetcher
        got = {}
        t = ct.StockMaThread("005930", "Samsung", "KOSPI")
        t.finished.connect(lambda *args: got.update(args=args))
        with patch.object(cs, "fetch_stock_ma_multi", return_value=(_frame([1.0]), None)), \
                patch.object(cs, "attach_market_index", side_effect=lambda df, m: df), \
                patch.object(data_fetcher, "fetch_investor_trend", side_effect=RuntimeError("flows")):
            t.run()
        self.assertIsNone(got["args"][2])
        self.assertEqual(got["args"][3], "flows")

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
