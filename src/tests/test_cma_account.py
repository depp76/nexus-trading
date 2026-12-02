"""tests/test_cma_account.py — the CMA account in Trading History and Total
Assets (docs/ui.md 8.37): the KIS collector, KisAccountThread, the summary
maths, the tab's CMA fields and the report's cash anchor. No network."""
import datetime as dt
import math
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

import trade_db
from data.collectors import kis
from tests.test_trade_db import TempDBMixin
from ui.history_calc import summarize_positions

app = QApplication.instance() or QApplication([])


def _reply(body):
    r = MagicMock()
    r.json.return_value = body
    r.headers = {}
    return r


class TestFetchCmaBalance(unittest.TestCase):

    def _fetch(self, body, env=None):
        with patch.object(kis, "_get_kis_account", return_value=("12345678", "01")), \
                patch.object(kis, "_kis_get", return_value=_reply(body)) as get, \
                patch.dict("os.environ", env or {}, clear=False):
            return kis.fetch_cma_balance(), get

    def test_reads_the_total_of_the_cma_product_code(self):
        val, get = self._fetch({"rt_cd": "0", "output1": [], "output2": {"tot_asst_amt": "100,012,345"}})
        self.assertEqual(val, 100_012_345.0)
        path, tr_id, params = get.call_args.args[:3]
        self.assertEqual((path, tr_id), ("/uapi/domestic-stock/v1/trading/inquire-account-balance", "CTRP6548R"))
        self.assertEqual((params["CANO"], params["ACNT_PRDT_CD"]), ("12345678", "21"))

    def test_product_code_override_and_list_shaped_output2(self):
        val, get = self._fetch({"rt_cd": "0", "output2": [{"tot_asst_amt": "5"}]}, {"KIS_CMA_PRDT_CD": "19"})
        self.assertEqual(val, 5.0)
        self.assertEqual(get.call_args.args[2]["ACNT_PRDT_CD"], "19")

    def test_unreadable_total_is_nan_not_zero(self):
        self.assertTrue(math.isnan(self._fetch({"rt_cd": "0", "output2": {}})[0]))
        self.assertTrue(math.isnan(self._fetch({"rt_cd": "0", "output2": []})[0]))
        self.assertEqual(self._fetch({"rt_cd": "0", "output2": {"tot_asst_amt": "0"}})[0], 0.0)

    def test_api_error_and_bad_override_raise_kis_errors(self):
        with self.assertRaises(kis.KIS_ERRORS):
            self._fetch({"rt_cd": "7", "msg1": "계좌번호를 확인하세요"})
        with self.assertRaises(kis.KIS_ERRORS):
            self._fetch({"rt_cd": "0"}, {"KIS_CMA_PRDT_CD": "x"})


class TestKisAccountThreadCma(unittest.TestCase):
    BAL = {"deposit": 1000.0, "holdings": [], "holdings_complete": True}

    def _run(self, auto=False, cma=None):
        from threads.fetch_threads import KisAccountThread
        out = []
        thread = KisAccountThread(None, auto=auto)
        thread.finished.connect(lambda r, e: out.append(r))
        cma_patch = patch("data_fetcher.fetch_cma_balance", **(cma or {"return_value": 2000.0}))
        with patch("data_fetcher.fetch_account_balance", return_value=self.BAL), cma_patch as fetch_cma, \
                patch("data_fetcher.fetch_kis_executions", return_value=[]):
            thread.run()
        return out[0], fetch_cma

    def test_manual_query_reads_the_cma(self):
        result, _ = self._run()
        self.assertEqual((result["cma"], result["cma_error"]), (2000.0, ""))

    def test_auto_sync_skips_the_cma_call(self):
        result, fetch_cma = self._run(auto=True)
        fetch_cma.assert_not_called()
        self.assertTrue(math.isnan(result["cma"]))

    def test_cma_failure_keeps_the_deposit(self):
        result, _ = self._run(cma={"side_effect": RuntimeError("no CMA account")})
        self.assertEqual(result["deposit"], 1000.0)
        self.assertTrue(math.isnan(result["cma"]))
        self.assertIn("no CMA account", result["cma_error"])


class TestSummaryWithCma(unittest.TestCase):

    def test_cma_is_in_the_total_but_not_the_position_pl(self):
        lot = {"market": "KOSPI", "buy_date": "2026-11-01", "buy_amount": 1000.0, "qty": 10.0, "curr_price": 110.0}
        agg = summarize_positions([lot], [], deposit=500.0, withdrawal=200.0, principal=10_000.0,
                                  cma=8000.0, cma_principal=7900.0, today=dt.date(2026, 12, 1))
        self.assertAlmostEqual(agg["nav"], 1100.0 + 500.0 + 8000.0)
        self.assertAlmostEqual(agg["cumulative_asset"], 9800.0)
        self.assertAlmostEqual(agg["total_pl"], -200.0)
        self.assertAlmostEqual(agg["pos_pl_pct"], 10.0)                 # 100 / cost 1,000
        self.assertAlmostEqual(agg["cma_interest"], 100.0)

    def test_transfer_to_the_cma_leaves_the_total_unchanged(self):
        before = summarize_positions([], [], deposit=150.0, withdrawal=0.0, principal=150.0)
        after = summarize_positions([], [], deposit=50.0, withdrawal=0.0, principal=150.0,
                                    cma=100.0, cma_principal=100.0)
        self.assertEqual(before["cumulative_asset"], after["cumulative_asset"])
        self.assertEqual(after["cma_interest"], 0.0)

    def test_no_cma_principal_no_interest(self):
        agg = summarize_positions([], [], deposit=0.0, withdrawal=0.0, principal=0.0, cma=100.0)
        self.assertEqual(agg["cma_interest"], 0.0)


class TestHistoryTabCma(TempDBMixin, unittest.TestCase):

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def _result(self, cma, cma_error=""):
        return {"deposit": 1_000_000.0, "cma": cma, "cma_error": cma_error, "holdings": [],
                "executions": [], "markets": {}, "exec_error": ""}

    def _ledger(self, *rows):
        trade_db.add_cash_flows([{"date": d, "kind": k, "amount": a} for d, k, a in rows])

    def test_kis_fills_the_cma_and_the_ledger_gives_the_money_in(self):
        # 투입금 comes from the cash-flow ledger since 2026-12-02 (docs/ui.md 8.43).
        self._ledger(("2026-12-01", "deposit", 101_000_000.0), ("2026-12-01", "to_cma", 100_000_000.0))
        tab = self._tab()
        msgs = []
        tab.status_message.connect(msgs.append)
        self.assertEqual(tab._cma_principal_edit.text(), "100,000,000")
        tab._on_kis_account_fetched(self._result(100_000_000.0), "")
        self.assertEqual(tab._cma_edit.text(), "100,000,000")
        self.assertTrue(any("CMA 100,000,000" in m for m in msgs))
        self.assertEqual(tab._kpi_labels["total_asset"][0].text(), "101,000,000")
        self.assertEqual(tab._kpi_labels["cma_interest"][0].text(), "+0")

        tab._on_kis_account_fetched(self._result(100_250_000.0), "")
        self.assertEqual(tab._cma_principal_edit.text(), "100,000,000")      # only the balance moves
        self.assertEqual(tab._kpi_labels["cma_interest"][0].text(), "+250,000")
        self.assertEqual(tab._kpi_labels["total_asset"][0].text(), "101,250,000")

    def test_total_pl_includes_the_cma_interest(self):
        self._ledger(("2026-12-01", "deposit", 100_000_000.0), ("2026-12-01", "to_cma", 99_000_000.0))
        tab = self._tab()
        tab._on_kis_account_fetched(self._result(99_000_000.0), "")      # money in 99M, deposit 1M
        tab._on_kis_account_fetched(self._result(99_300_000.0), "")      # +300k interest
        total_pl = tab._kpi_labels["total_pl"][0]
        self.assertEqual(total_pl.text(), "+300,000")
        self.assertIn("CMA 이자 +300,000", total_pl.toolTip())
        self.assertIn("주식 등 +0", total_pl.toolTip())
        self.assertEqual(tab._kpi_labels["total_pl_pct"][0].text(), "+0.3%")

    def test_failed_or_unreadable_cma_keeps_the_fields(self):
        tab = self._tab()
        tab._cma_edit.setText("5,000")
        for result in (self._result(float("nan")), self._result(float("nan"), "boom")):
            tab._on_kis_account_fetched(result, "")
            self.assertEqual(tab._cma_edit.text(), "5,000")
            self.assertEqual(tab._cma_principal_edit.text(), "0")             # the (empty) ledger's figure
        self.assertEqual(tab._kpi_labels["cma_interest"][0].text(), "—")

    def test_cma_balance_is_saved_and_reloaded(self):
        tab = self._tab()
        tab._cma_edit.setText("7,000")
        tab._on_deposit_changed()
        tab.flush_pending_settings()
        settings = QSettings("PortfolioManagement", "PortfolioManagement")
        self.assertEqual(settings.value("trading_history/cma"), "7,000")
        again = self._tab()
        self.assertEqual(again._cma_edit.text(), "7,000")


class TestAssetsReportCashAnchor(TempDBMixin, unittest.TestCase):

    def test_anchor_is_deposit_plus_cma_plus_withdrawal(self):
        from ui.assets_tab import TradingRecordTab
        settings = QSettings(*TradingRecordTab._SETTINGS_SCOPE)
        for key, val in (("deposit", "1,000"), ("cma", "20,000"), ("withdrawal", "300")):
            settings.setValue(f"trading_history/{key}", val)
        tab = TradingRecordTab()
        tab._report_start = "2026-11-01"
        with patch("ui.assets_tab.build_report", return_value=[]) as build, \
                patch("ui.assets_tab.QMessageBox.information"):
            tab._on_report_fetched([], {}, [("2026-11-02", 1.0)], {}, "")
        self.assertEqual(build.call_args.args[1], 21_300.0)


if __name__ == "__main__":
    unittest.main()
