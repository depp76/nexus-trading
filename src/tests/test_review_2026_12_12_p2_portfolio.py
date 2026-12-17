"""tests/test_review_2026_12_12_p2_portfolio.py -- the P2 findings of the
2026-12-12 code review in portfolio / threads / DB:

- a Gemini failure is an error, never a report body, and the client has a timeout;
- StockMaThread and TickerValidateThread reach FinanceDataReader / yahooquery only through data/;
- a KR code without a market is looked up by the code, not by a part of its name;
- one "held on a day" rule (portfolio.cash_flow_calc.lot_held_qty);
- a KIS import keeps a lot's settled factor of 1 in trade_splits;
- Total Asset's result is built in AssetTrendThread, not on the UI thread;
- a second KIS deposit of the same amount on the same day is its own ledger
  row (user decision 2026-12-12, "KIS 입금은 모두 처리").
"""
import pytest
import datetime as dt
import inspect
import os
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd
import polars as pl

import trade_db
from tests.test_kis_sync import lot
from tests.test_trade_db import TempDBMixin


class TestGeminiFailureIsAnError(unittest.TestCase):

    def test_an_api_failure_raises_instead_of_returning_text(self):
        import gemini_helper
        with patch.object(gemini_helper, "_generate", side_effect=RuntimeError("quota")):
            with self.assertRaises(RuntimeError):
                gemini_helper.stock_report_summary({"ticker": "005930", "name": "삼성전자"})

    def test_no_data_and_an_empty_reply_raise(self):
        import gemini_helper
        with self.assertRaises(ValueError):
            gemini_helper.stock_report_summary({})
        with patch.object(gemini_helper, "_generate", return_value="  "):
            with self.assertRaises(RuntimeError):
                gemini_helper.stock_report_summary({"ticker": "005930", "name": "삼성전자"})

    def test_the_thread_reports_the_failure_as_an_error(self):
        import gemini_helper
        from threads.fetch_threads import GeminiStockReportThread
        got = []
        t = GeminiStockReportThread({"ticker": "005930", "name": "삼성전자"})
        t.finished.connect(lambda *a: got.append(a))
        with patch.object(gemini_helper, "_generate", side_effect=RuntimeError("timed out")):
            t.run()
        [(ticker, _name, text, error)] = got
        self.assertEqual((ticker, text), ("005930", ""))
        self.assertIn("timed out", error)

    def test_the_client_has_a_request_timeout(self):
        import gemini_helper
        from google import genai
        with patch.object(gemini_helper, "_genai_client", None), \
                patch.dict(os.environ, {"GOOGLE_API_KEY": "test-key"}), \
                patch.object(genai, "Client") as client_cls:
            gemini_helper._get_client()
        opts = client_cls.call_args.kwargs["http_options"]
        self.assertEqual(opts.timeout, gemini_helper._TIMEOUT_MS)
        self.assertGreater(gemini_helper._TIMEOUT_MS, 0)


class TestThreadsGoThroughData(unittest.TestCase):

    def test_no_third_party_data_library_in_the_threads(self):
        import services.chart as chart            # the threads' work since 2026-12-17
        import services.universe as universe
        for mod in (chart, universe):
            src = inspect.getsource(mod)
            self.assertNotIn("FinanceDataReader", src)
            self.assertNotIn("yahooquery", src)

    def test_attach_equal_weight_joins_the_etf_close(self):
        import data.market as dm
        df = pl.DataFrame({"Date": [dt.date(2026, 1, 2), dt.date(2026, 1, 5)], "Close": [1.0, 2.0]})
        ew = pd.DataFrame({"Close": [10.0]}, index=pd.DatetimeIndex([pd.Timestamp("2026-01-05")], name="Date"))
        fake = MagicMock()
        fake.DataReader.return_value = ew
        with patch.object(dm, "fdr", fake):
            out = dm.attach_equal_weight(df)
        fake.DataReader.assert_called_once_with("252650", "2026-01-02")
        self.assertEqual(out.get_column("EqualWeight").to_list(), [None, 10.0])

    def test_attach_equal_weight_keeps_the_frame_on_failure(self):
        import data.market as dm
        df = pl.DataFrame({"Date": [dt.date(2026, 1, 2)], "Close": [1.0]})
        fake = MagicMock()
        fake.DataReader.side_effect = RuntimeError("down")
        with patch.object(dm, "fdr", fake):
            self.assertIs(dm.attach_equal_weight(df), df)

    def test_yahoo_company_name_by_the_yahoo_symbol(self):
        import data.market as dm
        import yahooquery
        seen = []

        def ticker(sym):
            seen.append(sym)
            return MagicMock(quote_type={sym: {"longName": "Samsung Electronics"}})
        with patch.object(yahooquery, "Ticker", side_effect=ticker):
            self.assertEqual(dm.yahoo_company_name("KOSPI", "005930"), "Samsung Electronics")
            self.assertEqual(dm.yahoo_company_name("KOSDAQ", "247540"), "Samsung Electronics")
            self.assertEqual(dm.yahoo_company_name("NYSE", "BRK.B"), "Samsung Electronics")
        self.assertEqual(seen, ["005930.KS", "247540.KQ", "BRK-B"])
        with patch.object(yahooquery, "Ticker", side_effect=RuntimeError("blocked")):
            self.assertIsNone(dm.yahoo_company_name("NASDAQ", "AAPL"))


class TestKrCodeWithoutMarket(unittest.TestCase):
    KRX = pd.DataFrame({"Name": ["SK", "SK하이닉스"], "NameNorm": ["SK", "SK하이닉스"],
                        "Code": ["034730", "000660"], "Market": ["KOSPI", "KOSDAQ GLOBAL"]})
    ETF = pd.DataFrame({"Name": ["KODEX 200"], "NameNorm": ["KODEX200"], "Symbol": ["069500"]})

    def test_match_code_finds_the_market_by_the_code(self):
        from threads.position_calc import match_code
        self.assertEqual(match_code("000660", self.KRX, self.ETF), {"code": "000660", "market": "KOSDAQ"})
        self.assertEqual(match_code("069500", self.KRX, self.ETF), {"code": "069500", "market": "ETF"})
        self.assertEqual(match_code("123456", self.KRX, self.ETF), {"code": "123456", "market": ""})

    def test_the_thread_keeps_the_trade_s_code(self):
        # "하이닉스" as a name would match SK하이닉스 by a part of it; with its own
        # code (a different stock) the code wins.
        import data.listing as dl
        from threads.account_threads import PositionPriceFetchThread

        def listing(market):
            return self.ETF.drop(columns="NameNorm") if market == "ETF/KR" else self.KRX.drop(columns="NameNorm")
        t = PositionPriceFetchThread(["하이닉스"], ["034730"], [""], [1.0], [1.0], [1.0])
        with patch.object(dl, "get_stock_listing", side_effect=listing):
            info = t._resolve_kr_codes()
        self.assertEqual(info, {"하이닉스": {"code": "034730", "market": "KOSPI", "name": "하이닉스"}})


class TestOneHeldRule(unittest.TestCase):
    # A lot recorded before a split (10 shares) and sold after it (50 shares):
    # sold out, and it must not take shares off the ticker's other lot.
    SPLIT_SOLD = {"ticker": "A", "buy_date": "2026-01-02", "qty": 10.0, "sell_date": "2026-02-02", "sell_qty": 50.0}
    OTHER = {"ticker": "A", "buy_date": "2026-01-05", "qty": 30.0, "sell_date": "", "sell_qty": 0.0}

    def test_lot_held_qty(self):
        from portfolio.cash_flow_calc import lot_held_qty
        self.assertEqual(lot_held_qty(self.SPLIT_SOLD, "2026-01-01"), 0.0)
        self.assertEqual(lot_held_qty(self.SPLIT_SOLD, "2026-01-02"), 10.0)
        self.assertEqual(lot_held_qty(self.SPLIT_SOLD, "2026-02-02"), 0.0)

    def test_an_oversold_lot_takes_nothing_off_the_others(self):
        from portfolio.cash_flow_calc import held_qty
        from threads.account_threads import AssetTrendThread
        trades = [self.SPLIT_SOLD, self.OTHER]
        self.assertEqual(held_qty(trades, "A", "2026-03-02"), 30.0)
        self.assertEqual(AssetTrendThread.held_tickers(trades, "2026-03-02"), {"A"})

    def test_total_asset_uses_the_same_rule(self):
        from portfolio import assets_calc
        from portfolio.cash_flow_calc import lot_held_qty
        self.assertIs(assets_calc._held_qty, lot_held_qty)


class TestSettledFactorOneStays(TempDBMixin, unittest.TestCase):

    def test_a_kis_import_keeps_a_factor_of_one(self):
        from portfolio.split_calc import set_split
        trade_db.upsert_trades([lot("a", "005930", "2025-10-21", 10, 70000.0),
                                lot("b", "010120", "2025-10-21", 10, 320000.0)])
        trade_db.save_split_factors({"a": 1.0, "b": 5.0})
        one, five = lot("a", "005930", "2025-10-21", 10, 70000.0), lot("b", "010120", "2025-10-21", 10, 320000.0)
        set_split(one, 1.0)
        set_split(five, 5.0)
        one.update(sell_date="2026-02-03", sell_qty=10.0, sell_price=71000.0, sell_amount=710_000.0)
        five.update(sell_date="2026-02-03", sell_qty=50.0, sell_price=96000.0, sell_amount=4_800_000.0)
        trade_db.apply_kis_import([one, five], [("2026-02-03:1", 10.0, 710_000.0), ("2026-02-03:2", 50.0, 4_800_000.0)])
        # The factor-5 lot is now in current shares: its factor goes; the
        # factor of 1 (the balance's "no split") stays.
        self.assertEqual(trade_db.load_split_factors(), {"a": 1.0})


@pytest.mark.ui
class TestAssetResultBuiltInTheThread(unittest.TestCase):

    def test_the_thread_sends_the_built_result(self):
        from threads.account_threads import AssetTrendThread
        trades = [{"orig_key": "k", "ticker": "005930", "market": "KOSPI", "company": "삼성전자",
                   "buy_date": "2026-04-21", "buy_price": 100.0, "qty": 1.0, "buy_amount": 100.0, "sell_date": ""}]
        index = pl.DataFrame({"Date": [dt.date(2026, 4, 21)], "Close": [3000.0]})
        got = {}
        t = AssetTrendThread()
        t.finished.connect(lambda r, e: got.update(r=r, e=e))
        with patch.object(trade_db, "load_cash_flows", return_value=[]), \
                patch.object(trade_db, "load_all_trades", return_value=trades), \
                patch.object(trade_db, "load_split_factors", return_value={}), \
                patch.object(trade_db, "load_weekly_snapshots", return_value={}), \
                patch("threads.account_threads.get_valuation_history", return_value=index), \
                patch("threads.account_threads.get_historical_data", return_value=index), \
                patch("data_fetcher.get_usd_krw_base_history", return_value={}), \
                patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                patch.object(AssetTrendThread, "_overlay_live"):
            t.run()
        self.assertEqual(got["e"], "")
        built, day = got["r"]["built"]
        self.assertEqual(day, dt.date.today().isoformat())
        self.assertIn("daily", built)
        self.assertIn("summary", built)

    def _tab(self):
        from ui.assets_tab import TradingRecordTab
        return TradingRecordTab()

    def test_the_tab_shows_the_thread_s_result_without_building(self):
        tab = self._tab()
        built = {"marker": 1}
        today = dt.date.today().isoformat()
        with patch("ui.assets_tab.build") as build, patch.object(tab, "show_result") as show:
            tab._show_inputs({"built": (built, today)}, "")
        build.assert_not_called()
        self.assertIs(show.call_args.args[0], built)

    def test_a_result_built_for_another_day_is_built_again(self):
        tab = self._tab()
        inputs = {"built": ({"marker": 1}, "2000-01-01")}
        with patch("ui.assets_tab.build", return_value={"fresh": 1}) as build, \
                patch.object(tab, "show_result") as show:
            tab._show_inputs(inputs, "")
        build.assert_called_once_with(inputs, dt.date.today().isoformat())
        self.assertEqual(show.call_args.args[0], {"fresh": 1})


@pytest.mark.ui
class TestSecondSameDeposit(TempDBMixin, unittest.TestCase):
    """The KIS check's ledger key (kind, day, amount, name) dropped a second
    deposit of the same amount on the same day without a word."""

    def test_kis_check_keys_number_the_repeats(self):
        from portfolio.cash_flow_calc import kis_check_key, kis_check_keys
        row = {"date": "2026-12-12", "kind": "deposit", "amount": 5_000_000.0}
        base = kis_check_key(row)
        self.assertEqual(kis_check_keys([row], set()), [base])
        self.assertEqual(kis_check_keys([row, dict(row)], {base}), [base + ":2", base + ":3"])
        self.assertEqual(kis_check_keys([row], {base, base + ":2"}), [base + ":3"])

    def _check(self, tab, deposit):
        from PyQt6.QtWidgets import QDialog
        result = {"deposit": deposit, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
                  "dividend_error": ""}
        with patch("ui.dialogs.cash_check.CashCheckDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab._on_cash_checked(result, "")

    def _deposits(self):
        return [(f["amount"], f["ext_key"]) for f in trade_db.load_cash_flows() if f["kind"] == "deposit"]

    def test_a_second_same_deposit_is_recorded_and_a_rerun_adds_nothing(self):
        from portfolio.cash_flow_calc import kis_check_key
        from ui.assets_tab import TradingRecordTab
        trade_db.add_cash_flows([{"date": "2026-11-01", "kind": "deposit", "amount": 1_000_000.0}])
        tab = TradingRecordTab()
        self._check(tab, 6_000_000.0)                  # 5,000,000 came in
        self._check(tab, 6_000_000.0)                  # the same check again: nothing new
        self.assertEqual(len(self._deposits()), 2)
        [(amount, key)] = [d for d in self._deposits() if d[1]]
        base = kis_check_key({"date": dt.date.today().isoformat(), "kind": "deposit", "amount": amount})
        self.assertEqual((amount, key), (5_000_000.0, base))
        self._check(tab, 11_000_000.0)                 # another 5,000,000 the same day
        self._check(tab, 11_000_000.0)
        self.assertEqual(sorted(k for _a, k in self._deposits() if k), [base, base + ":2"])
        # The ledger now explains the KIS balance: deposits sum to it.
        self.assertEqual(sum(a for a, _k in self._deposits()), 11_000_000.0)
        self.assertEqual(tab._cash_pending, [])


if __name__ == "__main__":
    unittest.main()
