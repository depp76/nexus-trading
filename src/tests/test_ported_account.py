"""tests/test_ported_account.py -- services.account (Trading History's and Total
Asset's work) tested without Qt.

Ported on 2026-12-18 from desktop tests that reached this code only through the
QThreads of threads/account_threads.py and threads/realtime.py
(PositionPriceFetchThread, KisAccountThread, KisCashThread, AssetTrendThread,
RealtimePriceThread), which only call these functions and emit what they
return. Each test names the desktop test it was ported from; the inputs,
patches and expected values are the same, asserted on the return value
instead of a signal. No network: every source is patched."""
import datetime as dt
import logging
import math
import threading
import unittest
from unittest.mock import MagicMock, patch

import polars as pl
import requests

import trade_db
from portfolio.assets_calc import build
from services import account
from services.account import AssetInputsJob, PositionPriceJob


def _together(n):
    """A function each of `n` concurrent callers must reach before any goes on."""
    barrier = threading.Barrier(n, timeout=5)
    return lambda: barrier.wait()


# ---------------------------------------------------------------------------
# PositionPriceJob (PositionPriceFetchThread)
# ---------------------------------------------------------------------------
class TestPositionPriceJob(unittest.TestCase):

    def test_kr_and_us_quotes_at_once(self):
        """Ported from tests.desktop.test_perf_2026_12_12_data.TestPositionQuotesAtOnce.
        test_kr_and_us_quotes_at_once: Naver's and Yahoo's quotes are asked at once."""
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
        job = PositionPriceJob(["Samsung", "Apple"], ["005930", "AAPL"], ["KOSPI", "NASDAQ"],
                               [1, 1], [1, 1], [1, 1])
        with patch.object(data_fetcher, "_get_listing_with_norm", return_value=None), \
                patch.object(data_fetcher, "get_kr_prices", side_effect=kr), \
                patch.object(data_fetcher, "yf_quote_batch", side_effect=us), \
                patch.object(data_fetcher, "get_usd_krw_rate", return_value=1400.0), \
                patch.object(PositionPriceJob, "_trend_changes", return_value=(None, None, None)):
            rows = job._run()
        self.assertEqual(seen_kr["codes"], ["005930"])                # only the KR names
        by = {r["ticker"]: r for r in rows}
        self.assertEqual(by["005930"]["curr_price"], 70000.0)
        self.assertEqual(by["AAPL"]["curr_price"], 200.0 * 1400.0)

    def test_a_failed_job_still_answers_with_its_request_id(self):
        """Ported from tests.desktop.test_review_2026_11_20_ui.TestThreadsAlwaysEmit.
        test_position_prices: the thread emitted ([], 7) -- run_job's [] and the job's
        request_id."""
        job = PositionPriceJob(["A"], ["1"], ["KOSPI"], [1.0], [1.0], [1.0], request_id=7)
        with patch.object(PositionPriceJob, "_resolve_kr_codes", side_effect=KeyError("x")):
            self.assertEqual(job.run_job(), [])
        self.assertEqual(job.request_id, 7)

    def test_job_echoes_request_id(self):
        """Ported from tests.desktop.test_history_prices.TestPriceResultsFollowTheRecord.
        test_thread_echoes_request_id (C10): a failed listing still gives one row."""
        job = PositionPriceJob([""], [""], [""], [0], [0], [0], [True], [True], request_id=7)
        with patch("data_fetcher._get_listing_with_norm", side_effect=RuntimeError("offline")), \
                patch("data_fetcher.get_kr_prices", return_value={}):
            rows = job.run_job()
        self.assertEqual((len(rows), job.request_id), (1, 7))

    def test_the_job_keeps_the_trade_s_code(self):
        """Ported from tests.desktop.test_review_2026_12_12_p2_portfolio.TestKrCodeWithoutMarket.
        test_the_thread_keeps_the_trade_s_code: "하이닉스" as a name would match
        SK하이닉스 by a part of it; with its own code (a different stock) the code wins."""
        import pandas as pd
        import data.listing as dl
        krx = pd.DataFrame({"Name": ["SK", "SK하이닉스"], "Code": ["034730", "000660"],
                            "Market": ["KOSPI", "KOSDAQ GLOBAL"]})
        etf = pd.DataFrame({"Name": ["KODEX 200"], "Symbol": ["069500"]})

        def listing(market):
            return etf if market == "ETF/KR" else krx
        job = PositionPriceJob(["하이닉스"], ["034730"], [""], [1.0], [1.0], [1.0])
        with patch.object(dl, "get_stock_listing", side_effect=listing):
            info = job._resolve_kr_codes()
        self.assertEqual(info, {"하이닉스": {"code": "034730", "market": "KOSPI", "name": "하이닉스"}})

    def test_the_job_tests_a_closed_lots_sale(self):
        """Ported from tests.desktop.test_review_2026_12_12_codex_gemini.TestSoldLotSplit.
        test_the_thread_tests_a_closed_lots_sale."""
        frame = pl.DataFrame({"Date": ["2025-03-07", "2025-10-20"], "Close": [40_000.0, 62_200.0]})
        info = {"LS": {"code": "010120", "market": "KOSPI", "name": "LS"}}
        days, prices = ["2025-10-21", "2025-03-10"], [320_000.0, 41_000.0]
        job = PositionPriceJob(["LS"] * 2, ["010120"] * 2, ["KOSPI"] * 2, prices, [0] * 2, [0] * 2,
                               [False] * 2, [True] * 2, buy_dates=days, split_check=[True] * 2)
        with patch("services.account.get_valuation_history", return_value=frame) as hist:
            rows = [job._compute_pl(i, "LS", info, {"010120": 64_000.0}, {}, {}) for i in range(2)]
        self.assertEqual([r["split"] for r in rows], [5.0, 1.0])
        self.assertEqual([r["curr_price"] for r in rows], [64_000.0, 64_000.0])
        # One history for both lots: the same start, the stock's earliest sale less ten days.
        self.assertEqual([c.args for c in hist.call_args_list], [("010120", "2025-02-28")] * 2)

    def test_split_of_kr_and_us(self):
        """Ported from tests.desktop.test_split_calc.TestPriceThreadSplitCheck.test_kr_and_us:
        the recorded buy price against the buy day's close (a US close in won at that
        day's base rate)."""
        def job(ticker, market, price, day="2025-10-21"):
            return PositionPriceJob(["x"], [ticker], [market], [price], [1.0], [price], [True], [False],
                                    buy_dates=[day], split_check=[True])
        frame = pl.DataFrame({"Date": ["2025-10-17", "2025-10-20"], "Close": [60000.0, 62200.0]})
        with patch("services.account.get_valuation_history", return_value=frame):
            self.assertEqual(job("010120", "KOSPI", 320000.0)._split_of(0, "010120", "KOSPI"), 5.0)
            self.assertEqual(job("010120", "KOSPI", 63000.0)._split_of(0, "010120", "KOSPI"), 1.0)
        us = pl.DataFrame({"Date": ["2025-10-21"], "Close": [100.0]})
        with patch("services.account.get_valuation_history", return_value=us), \
                patch("data_fetcher.get_usd_krw_base_history", return_value={"2025-10-20": 1400.0}):
            # 1,400,000 won a share bought, 100 USD x 1,400 = 140,000 won in the series: 10-for-1.
            self.assertEqual(job("NVDA", "US", 1_400_000.0)._split_of(0, "NVDA", "US"), 10.0)
        with patch("services.account.get_valuation_history", return_value=pl.DataFrame()):
            self.assertIsNone(job("010120", "KOSPI", 320000.0)._split_of(0, "010120", "KOSPI"))

    def test_position_row_keeps_zero_for_a_missing_change(self):
        """Ported from tests.desktop.test_review_2026_12_10_codex.TestMissingChanges.
        test_history_position_row_keeps_zero: None (history shorter than the period) is 0."""
        stand_in = type("T", (), {"_skip_fetch": [False]})()
        with patch("data_fetcher.fetch_historical_changes", return_value={"1w": 1.0, "2w": None, "1m": None}):
            self.assertEqual(PositionPriceJob._trend_changes(stand_in, 0, "A", "005930", 100.0), (1.0, 0.0, 0.0))


# ---------------------------------------------------------------------------
# fetch_kis_account (KisAccountThread) and fetch_kis_cash (KisCashThread)
# ---------------------------------------------------------------------------
class TestFetchKisAccount(unittest.TestCase):

    def test_blank_tickers_join_the_executions_lookup(self):
        """Ported from tests.desktop.test_market_fill.TestKisThreadLooksUpBlankMarkets.
        test_blank_tickers_join_the_executions_lookup (docs/ui.md 8.55)."""
        bal = {"deposit": 1.0, "holdings": []}
        with patch("data_fetcher.fetch_account_balance", return_value=bal), \
                patch("data_fetcher.fetch_kis_executions", return_value=[{"ticker": "010120"}]), \
                patch("data_fetcher.fetch_kis_trade_costs", return_value=[]), \
                patch("data_fetcher.kr_markets_of", side_effect=lambda t: {x: "KOSPI" for x in t}) as lookup:
            result, error = account.fetch_kis_account(None, True, {"000660"})
        self.assertEqual(error, "")
        self.assertEqual(lookup.call_args.args[0], {"000660", "010120"})
        self.assertEqual(result["markets"], {"000660": "KOSPI", "010120": "KOSPI"})

    def test_cma_failure_keeps_the_deposit(self):
        """Ported from tests.desktop.test_cma_account.TestKisAccountThreadCma.
        test_cma_failure_keeps_the_deposit (docs/ui.md 8.37)."""
        bal = {"deposit": 1000.0, "holdings": [], "holdings_complete": True}
        with patch("data_fetcher.fetch_account_balance", return_value=bal), \
                patch("data_fetcher.fetch_cma_balance", side_effect=RuntimeError("no CMA account")), \
                patch("data_fetcher.fetch_kis_executions", return_value=[]):
            result, error = account.fetch_kis_account(None, auto=False)
        self.assertEqual(error, "")
        self.assertEqual(result["deposit"], 1000.0)
        self.assertTrue(math.isnan(result["cma"]))
        self.assertIn("no CMA account", result["cma_error"])


class TestFetchKisCash(unittest.TestCase):
    CANO = "87654321"

    def test_the_cash_check_logs_and_reports_no_account_number(self):
        """Ported from tests.desktop.test_review_2026_12_02.TestKisBoundary.
        test_the_account_thread_logs_and_reports_no_account_number: an HTTP failure is
        one line (user direction 2026-12-03), status and endpoint, no account number."""
        from data.collectors import kis
        resp = requests.Response()
        resp.status_code = 503
        resp.url = f"https://host:9443/uapi/x?CANO={self.CANO}&ACNT_PRDT_CD=01"
        resp._content = b"{}"
        with patch.object(kis, "_get_kis_account", return_value=(self.CANO, "01")), \
                patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"}), \
                patch.object(kis._KIS_SESSION, "get", return_value=resp), \
                self.assertLogs("services.account", level=logging.WARNING) as logs:
            got = account.fetch_kis_cash()
        self.assertIsNotNone(got)
        _result, err = got
        self.assertIn("503", err)
        self.assertNotIn(self.CANO, err)
        text = "\n".join(logs.output + [logging.Formatter().formatException(r.exc_info)
                                        for r in logs.records if r.exc_info])
        self.assertIn("KIS deposit fetch failed: KIS 503 x", text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn(self.CANO, text)


# ---------------------------------------------------------------------------
# fetch_realtime_prices (RealtimePriceThread)
# ---------------------------------------------------------------------------
class TestRealtimePrices(unittest.TestCase):

    def test_kr_failure_still_fetches_us(self):
        """Ported from tests.desktop.test_review_2026_11_20_history.TestRealtime.
        test_kr_failure_still_fetches_us (review_agy M7): the thread emitted
        failed("KIS down") and prices_fetched({"AAPL": 2800.0}, complete=False)."""
        statuses = []
        with patch("data_fetcher.get_kr_prices", side_effect=OSError("KIS down")), \
                patch("data_fetcher.fetch_us_quotes", return_value={"AAPL": (2.0, None)}), \
                patch("data_fetcher.get_usd_krw_rate", return_value=1400.0):
            prices, error = account.fetch_realtime_prices(["005930"], ["AAPL"], on_status=statuses.append)
        self.assertEqual(error, "KIS down")
        self.assertEqual(prices, {"AAPL": 2800.0})
        self.assertEqual(statuses, ["국내 시세 받는 중... (1종목)", "Yahoo Finance 응답 기다리는 중..."])

    def test_us_quotes_are_handed_over_in_dollars_too(self):
        native = {}
        with patch("data_fetcher.fetch_us_quotes", return_value={"AAPL": (2.0, dt.date(2026, 12, 21)), "X": (1.0, None)}), \
                patch("data_fetcher.get_usd_krw_rate", return_value=1400.0):
            prices, _error = account.fetch_realtime_prices([], ["AAPL", "X"], native=native)
        self.assertEqual(prices, {"AAPL": 2800.0, "X": 1400.0})
        self.assertEqual(native, {"AAPL": (2.0, "2026-12-21"), "X": (1.0, "")})

    def test_no_quotes(self):
        """Ported from tests.desktop.test_refresh_status.TestRealtimePriceFailure.test_no_quotes."""
        with patch("data_fetcher.get_kr_prices", return_value={}):
            prices, error = account.fetch_realtime_prices(["005930"], [], on_status=lambda text: None)
        self.assertEqual(error, "시세를 받지 못함 (Naver/KIS/Yahoo)")
        self.assertEqual(prices, {})

    def test_ok(self):
        """Ported from tests.desktop.test_refresh_status.TestRealtimePriceFailure.test_ok."""
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 70000.0}):
            prices, error = account.fetch_realtime_prices(["005930"], [], on_status=lambda text: None)
        self.assertEqual(error, "")
        self.assertEqual(prices, {"005930": 70000.0})

    def test_holiday_noon_keeps_the_krx_close(self):
        """Ported from tests.desktop.test_review_2026_12_07_codex.TestFinding3KrxHoliday.
        test_holiday_noon_keeps_the_krx_close: on a KRX holiday Trading History's
        price is the last KRX close, not NXT's price of the day (docs/ui.md 8.156)."""
        from datetime import datetime
        from unittest import mock
        from data import krx_calendar, quotes
        from data.collectors import kis
        noon = datetime(2026, 12, 25, 12, 0, tzinfo=kis._KST)        # a Friday
        krx_calendar._OPEN_DAY_MEMO.clear()
        self.addCleanup(krx_calendar._OPEN_DAY_MEMO.clear)

        def batch(codes, market_div):
            return {c: 70500.0 if market_div == "NX" else 70000.0 for c in codes}
        quotes.reset()
        with mock.patch("data.collectors.kis.datetime") as kis_dt, \
                mock.patch.object(krx_calendar, "_today", return_value=noon.date()), \
                mock.patch.object(krx_calendar, "get_krx_sessions", return_value=[]) as sessions, \
                mock.patch("data.collectors.naver.fetch_naver_realtime_quotes", return_value={}), \
                mock.patch("data.collectors.kis._multi_quote_batch", side_effect=batch):
            kis_dt.now.return_value = noon
            self.assertFalse(krx_calendar.is_krx_session_open())
            got = account.fetch_kr_live(["005930"], lambda text: None)
            krx_calendar.is_krx_session_open()
        quotes.reset()
        self.assertEqual(got, {"005930": 70000.0})
        sessions.assert_called_once_with(noon.date(), noon.date())     # one lookup a day


# ---------------------------------------------------------------------------
# AssetInputsJob (AssetTrendThread)
# ---------------------------------------------------------------------------
class TestAssetInputsJob(unittest.TestCase):

    def setUp(self):
        trade_db.init_db()

    def test_the_job_reports_an_empty_kospi(self):
        """Ported from tests.desktop.test_review_2026_12_12_assets.TestCalendarGuard.
        test_the_thread_reports_an_empty_kospi: KOSPI is the trading calendar; an
        empty history is flagged and freezes no week."""
        flows = [{"id": 1, "date": "2026-01-05", "kind": "deposit", "amount": 1_000_000.0, "source": "manual"},
                 {"id": 2, "date": "2026-01-07", "kind": "deposit", "amount": 500_000.0, "source": "manual"}]

        def run(index):
            with patch.object(trade_db, "load_cash_flows", return_value=flows), \
                    patch.object(trade_db, "load_all_trades", return_value=[]), \
                    patch.object(trade_db, "load_split_factors", return_value={}), \
                    patch.object(trade_db, "load_weekly_snapshots", return_value={}), \
                    patch("services.account.get_historical_data", return_value=index), \
                    patch("data_fetcher.get_usd_krw_base_history", return_value={"2026-01-05": 1480.0}), \
                    patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                    patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": 3_050.0}):
                got = AssetInputsJob().run_job()
            self.assertIsNotNone(got)
            result, error = got
            self.assertEqual(error, "")
            return result
        r = run(pl.DataFrame())
        self.assertTrue(r["kospi_missing"])
        self.assertEqual(list(r["kospi"].values()), [3_050.0])                  # the live point alone
        self.assertEqual(build(r, dt.date.today().isoformat())["snapshot_new"], [])
        r = run(pl.DataFrame({"Date": [dt.date(2026, 1, 5)], "Close": [3_000.0]}))
        self.assertFalse(r["kospi_missing"])

    def test_a_stored_row_before_1900_does_not_overflow_the_rate_start(self):
        # code review/codex.md 2026-12-19: 0001-01-01 minus 10 days raised OverflowError.
        flows = [{"id": 1, "date": "0001-01-01", "kind": "deposit", "amount": 1_000.0, "source": "manual"}]
        with patch.object(trade_db, "load_cash_flows", return_value=flows), \
                patch.object(trade_db, "load_all_trades", return_value=[]), \
                patch.object(trade_db, "load_split_factors", return_value={}), \
                patch.object(trade_db, "load_weekly_snapshots", return_value={}), \
                patch("services.account.get_historical_data", return_value=pl.DataFrame()), \
                patch("data_fetcher.get_usd_krw_base_history", return_value={}) as base, \
                patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                patch("data_fetcher.get_kr_index_prices", return_value={}):
            AssetInputsJob().run_job()
        base.assert_called_once_with("1899-12-22")

    def test_the_job_sends_the_built_result(self):
        """Ported from tests.desktop.test_review_2026_12_12_p2_portfolio.
        TestAssetResultBuiltInTheThread.test_the_thread_sends_the_built_result."""
        trades = [{"orig_key": "k", "ticker": "005930", "market": "KOSPI", "company": "삼성전자",
                   "buy_date": "2026-04-21", "buy_price": 100.0, "qty": 1.0, "buy_amount": 100.0, "sell_date": ""}]
        index = pl.DataFrame({"Date": [dt.date(2026, 4, 21)], "Close": [3000.0]})
        statuses = []
        job = AssetInputsJob()
        job._status = statuses.append
        with patch.object(trade_db, "load_cash_flows", return_value=[]), \
                patch.object(trade_db, "load_all_trades", return_value=trades), \
                patch.object(trade_db, "load_split_factors", return_value={}), \
                patch.object(trade_db, "load_weekly_snapshots", return_value={}), \
                patch("services.account.get_valuation_history", return_value=index), \
                patch("services.account.get_historical_data", return_value=index), \
                patch("data_fetcher.get_usd_krw_base_history", return_value={}), \
                patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                patch.object(AssetInputsJob, "_overlay_live"):
            got = job.run_job()
        self.assertIsNotNone(got)
        result, error = got
        self.assertEqual(error, "")
        built, day = result["built"]
        self.assertEqual(day, dt.date.today().isoformat())
        self.assertIn("daily", built)
        self.assertIn("summary", built)
        self.assertIn("시세 불러오는 중... (1/1)", statuses)
        self.assertEqual(result["prices"], {"005930": {"2026-04-21": 3000.0}})
        self.assertEqual(result["fx_source"], "yahoo")

    def test_overlay_writes_today_and_keeps_history_on_failure(self):
        """Ported from tests.desktop.test_assets_trend_calc.TestLivePriceOverlay.
        test_overlay_writes_today_and_keeps_history_on_failure (2026-12-02).

        The desktop test's second call patched only get_kr_prices, so Yahoo and
        Naver's index endpoint were asked for real; here Yahoo is patched and
        Naver's index reply is faked at its HTTP session, so the KOSPI level still
        goes through data.quotes and the Naver collector without the network."""
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1},
                  {"ticker": "QQQM", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {"2026-01-09": 100.0}, "QQQM": {"2026-01-09": 200.0}}
        kospi = {"2026-01-09": 3000.0}
        job = AssetInputsJob()
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 105.0}), \
                patch("data_fetcher.yf_quote_batch", return_value={"QQQM": {"regularMarketPrice": 210.0}}), \
                patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": 3050.0}):
            job._overlay_live(trades, prices, kospi, "2026-01-12")
        self.assertEqual(prices["005930"]["2026-01-12"], 105.0)
        self.assertEqual(prices["QQQM"]["2026-01-12"], 210.0)
        self.assertEqual(kospi["2026-01-12"], 3050.0)

        from data.collectors import naver
        reply = MagicMock()
        reply.json.return_value = {"datas": [{"itemCode": "KOSPI", "closePriceRaw": "3,060.5"}]}
        with patch("data_fetcher.get_kr_prices", side_effect=RuntimeError("x")), \
                patch("data_fetcher.yf_quote_batch", return_value={"QQQM": {"regularMarketPrice": 211.0}}), \
                patch.object(naver._NAVER_SESSION, "get", return_value=reply) as get:
            job._overlay_live(trades, prices, kospi, "2026-01-13")
        self.assertNotIn("2026-01-13", prices["005930"])
        self.assertEqual(prices["QQQM"]["2026-01-13"], 211.0)
        self.assertEqual(kospi["2026-01-13"], 3060.5)
        self.assertTrue(get.call_args.args[0].endswith("/index/KOSPI"))

    def test_a_failed_us_quote_keeps_the_kr_price_and_kospi(self):
        """Ported from tests.desktop.test_review_2026_12_08_gemini.TestOverlayLive.
        test_a_failed_us_quote_keeps_the_kr_price_and_kospi (gemini 2026-12-08 P1)."""
        today = "2026-12-08"
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1},
                  {"ticker": "AAPL", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {"2026-12-07": 189000.0}, "AAPL": {"2026-12-07": 280.0}}   # live goes onto a history
        kospi = {}
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 190000.0}), \
                patch("data_fetcher.yf_quote_batch", side_effect=ValueError("yahoo")), \
                patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": 2500.0}):
            AssetInputsJob._overlay_live(MagicMock(held_tickers=AssetInputsJob.held_tickers),
                                         trades, prices, kospi, today)
        self.assertEqual(prices["005930"][today], 190000.0)
        self.assertEqual(kospi[today], 2500.0)
        self.assertEqual(prices["AAPL"], {"2026-12-07": 280.0})


if __name__ == "__main__":
    unittest.main()
