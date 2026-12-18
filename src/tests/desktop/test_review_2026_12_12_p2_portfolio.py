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
import unittest
from unittest.mock import patch

import pandas as pd
import polars as pl

import trade_db
from tests.test_trade_db import TempDBMixin


class TestGeminiFailureIsAnError(unittest.TestCase):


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


class TestKrCodeWithoutMarket(unittest.TestCase):
    KRX = pd.DataFrame({"Name": ["SK", "SK하이닉스"], "NameNorm": ["SK", "SK하이닉스"],
                        "Code": ["034730", "000660"], "Market": ["KOSPI", "KOSDAQ GLOBAL"]})
    ETF = pd.DataFrame({"Name": ["KODEX 200"], "NameNorm": ["KODEX200"], "Symbol": ["069500"]})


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


    def test_an_oversold_lot_takes_nothing_off_the_others(self):
        from portfolio.cash_flow_calc import held_qty
        from threads.account_threads import AssetTrendThread
        trades = [self.SPLIT_SOLD, self.OTHER]
        self.assertEqual(held_qty(trades, "A", "2026-03-02"), 30.0)
        self.assertEqual(AssetTrendThread.held_tickers(trades, "2026-03-02"), {"A"})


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
                patch("services.account.get_valuation_history", return_value=index), \
                patch("services.account.get_historical_data", return_value=index), \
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
