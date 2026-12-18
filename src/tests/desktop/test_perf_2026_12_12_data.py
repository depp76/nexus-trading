"""Speed changes of the data layer (code review/gemini.md 2026-12-12): sources
asked at once instead of one after another, with the same results and the same
failure handling. Concurrency is checked with a threading.Barrier that every
mocked source must reach: asked one after another, the first one times out.
No network: every source is patched."""
import datetime as dt
import threading
import unittest
from unittest.mock import MagicMock, patch

import polars as pl

from data import market_pulse as mp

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


# --- naver._fast_kr_history ------------------------------------------------------


# --- market_pulse.attach_market_pulse -----------------------------------------------


# --- market.fetch_index_members ----------------------------------------------------

class TestIndexMembersAtOnce(unittest.TestCase):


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
            "get_valuation_history": lambda ticker, start: None,     # the US row's closes (docs/ui.md 8.154)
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
                patch("services.account.get_valuation_history", side_effect=history), \
                patch("services.account.get_historical_data", return_value=_frame([2.0, 3.0])), \
                patch("data_fetcher.get_usd_krw_base_history", return_value={"2026-01-05": 1400.0}), \
                patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                patch("services.account.build", return_value={}), \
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


# --- yahoo.fetch_us_stock_data_bulk ------------------------------------------------------


# --- krx.fetch_vkospi_history ----------------------------------------------------------


# --- the Naver pool covers the concurrent requests to one host -----------------------------

