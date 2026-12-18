"""tests/test_review_2026_12_02.py — the fixes from the 2026-12-02 Codex / Gemini reviews
(code review/codex.md, gemini.md): the KIS cash check (an unreadable deposit, negative gaps,
future-dated rows), the P/L breakdown's years and future sales, the USD principal and the
weekly TWR at their edges, the ledger window on a failing DB, thread interruption, the account
number in KIS error messages and the small guards in data/. Synthetic data, no network."""
import pytest
import logging
import sqlite3
import time
import unittest
from unittest.mock import MagicMock, patch

import requests
from PyQt6.QtWidgets import QApplication, QMessageBox

import trade_db
from tests.test_trade_db import TempDBMixin
from portfolio import assets_calc

app = QApplication.instance() or QApplication([])
NAN = float("nan")


def _f(date, kind, amount, i=0):
    return {"id": i, "date": date, "kind": kind, "amount": amount, "source": "manual"}


@pytest.mark.ui
class TestCashCheckInTheTab(TempDBMixin, unittest.TestCase):
    """The cash check runs on Total Asset since 2026-12-04 (docs/ui.md 8.66)."""

    def _tab(self):
        from ui.assets_tab import TradingRecordTab
        return TradingRecordTab()

    def test_an_unreadable_deposit_still_checks_the_cma(self):
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 1_000.0},
                                 {"date": "2026-12-01", "kind": "to_cma", "amount": 1_000.0}])
        tab = self._tab()
        tab._on_cash_checked({"deposit": NAN, "cma": 1_050.0, "cma_error": "", "rights": [], "schedule": {},
                              "dividend_error": "", "auto": True}, "")
        self.assertIn("읽지 못했습니다", tab._cash_summary)
        self.assertEqual([(f["kind"], f["amount"]) for f in trade_db.load_cash_flows()][2:], [("cma_interest", 50.0)])

    def test_a_negative_cma_gap_waits_for_the_user(self):
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 900_000.0},
                                 {"date": "2026-12-01", "kind": "to_cma", "amount": 900_000.0}])
        tab = self._tab()
        tab._on_cash_checked({"deposit": 0.0, "cma": 400_000.0, "cma_error": "", "rights": [], "schedule": {},
                              "dividend_error": "", "auto": True}, "")
        self.assertEqual(len(trade_db.load_cash_flows()), 2)                       # nothing recorded
        self.assertEqual([r["kind"] for r in tab._cash_pending], ["from_cma", "withdrawal"])

    def test_pending_rows_survive_a_language_switch(self):
        tab = self._tab()
        tab._cash_summary = "summary"
        tab._set_cash_pending([{"date": "2026-12-02", "kind": "deposit", "amount": 5.0}])
        state = tab.export_state()
        other = self._tab()
        other.import_state(state)
        self.assertEqual(other._cash_pending, [{"date": "2026-12-02", "kind": "deposit", "amount": 5.0}])
        self.assertEqual(other._cash_summary, "summary")
        self.assertFalse(other._cash_pending_btn.isHidden())
        self.assertIn("(1)", other._cash_pending_btn.text())


class TestCashFlowRows(TempDBMixin, unittest.TestCase):

    @pytest.mark.ui
    def test_a_basic_iso_date_is_stored_extended(self):
        trade_db.add_cash_flows([{"date": "20260105", "kind": "deposit", "amount": 10.0}])
        row = trade_db.load_cash_flows()[0]
        self.assertEqual(row["date"], "2026-01-05")
        trade_db.update_cash_flow(row["id"], {"date": "20260106", "kind": "deposit", "amount": 10.0})
        self.assertEqual(trade_db.load_cash_flows()[0]["date"], "2026-01-06")


@pytest.mark.ui
class TestCashLedgerDbErrors(TempDBMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 100.0}])
        from ui.dialogs import CashLedgerDialog
        self.dlg = CashLedgerDialog()
        self.locked = sqlite3.OperationalError("database is locked")

    def test_delete_save_and_load_warn_instead_of_raising(self):
        dlg = self.dlg
        dlg._table.selectRow(0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "delete_cash_flows", side_effect=self.locked):
            dlg._delete_selected()
        self.assertEqual(warn.call_count, 1)
        self.assertIn("locked", warn.call_args[0][2])
        self.assertEqual(dlg._table.rowCount(), 1)
        with patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "add_cash_flows", side_effect=self.locked):
            self.assertFalse(dlg._save_new([{"date": "2026-12-02", "kind": "deposit", "amount": 1.0}]))
        self.assertEqual(warn.call_count, 1)
        with patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "load_cash_flows", side_effect=self.locked):
            dlg.load()
        self.assertEqual(warn.call_count, 1)
        self.assertEqual(dlg._table.rowCount(), 1)                 # what it showed stays

    def test_edit_warns_instead_of_raising(self):
        from ui.dialogs import cash_ledger
        fake = MagicMock()
        fake.exec.return_value = True
        fake.values.return_value = {"date": "2026-12-01", "kind": "deposit", "amount": 5.0}
        with patch.object(cash_ledger, "CashFlowDialog", return_value=fake), \
                patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "update_cash_flow", side_effect=self.locked):
            self.dlg._edit_row(0)
        self.assertEqual(warn.call_count, 1)


# ---the Total Assets maths ---
def _build(flows, trades, prices, today, fx=None, kospi=None):
    return assets_calc.build({"flows": flows, "trades": trades, "prices": prices, "kospi": kospi or {},
                              "fx": fx or {}}, today)


_LOT = {"ticker": "A", "company": "A Co", "market": "KOSPI", "buy_date": "2024-06-03", "qty": 1,
        "buy_price": 100.0, "buy_amount": 100.0}
_PRICES = {"A": {"2024-06-03": 100.0, "2024-12-30": 110.0, "2025-12-30": 105.0, "2026-12-02": 120.0}}


_MONTHS = [f"{y}-{m:02d}" for y in (2025, 2026) for m in range(1, 13)]      # 2025-01 .. 2026-12


class TestUsdPrincipalAndWeeklyRate(unittest.TestCase):


    @pytest.mark.ui
    def test_the_tab_shows_that_week_and_clears_its_kpis_for_an_empty_result(self):
        from ui.assets_tab import COL, TradingRecordTab
        flows = [_f("2026-11-02", "deposit", 1_000.0, 1), _f("2026-11-04", "other", -1_000.0, 2)]
        kospi = {"2026-11-02": 1.0, "2026-11-10": 1.0, "2026-12-02": 1.0}
        from ui.dashboard_tab import DashboardTab
        tab = TradingRecordTab()
        dash = DashboardTab()                                        # the KPIs are the Dashboard's (8.77)
        tab.result_ready.connect(dash.set_asset_result)
        result = _build(flows, [], {}, "2026-12-02", kospi=kospi)
        # A week without a weekly rate (a growth of 0 before it; chain_twr gives
        # none since 2026-12-12, so the rows are given one here).
        for row in result["table"]:
            row["week_twr"] = None
        tab.show_result(result)
        self.assertEqual(tab._table.item(0, COL["week_twr"]).text(), "-")
        self.assertEqual(dash.kpi_cells["principal"][0].text(), "1,000")
        tab.show_result(_build([], [], {}, "2026-12-02"))           # the last rows were deleted
        for key in ("stock_account", "stock_pl", "cma", "cma_interest", "withdrawal", "principal", "total_pl", "twr",
                    "twr_annual", "twr_ytd", "mwr_annual", "mwr_ytd", "kospi_ytd"):
            self.assertEqual(dash.kpi_cells[key][0].text(), "-", key)


# ---threads ---
class TestCancelThread(unittest.TestCase):

    def test_a_running_worker_sees_the_interruption_request(self):
        # Qt records the request only on a running thread, so the worker runs:
        # its loop is the one KisCashThread and AssetTrendThread have.
        from PyQt6.QtCore import QThread
        from ui.thread_owner import cancel_thread

        class Loop(QThread):
            stopped = False

            def run(self):
                for _ in range(3000):                              # 30 s at most
                    if self.isInterruptionRequested():
                        self.stopped = True
                        return
                    self.msleep(10)

        thread = Loop()
        thread.start()
        try:
            deadline = time.time() + 5
            while not thread.isRunning() and time.time() < deadline:
                time.sleep(0.01)
            cancel_thread(thread)
            self.assertTrue(thread.wait(5000))
        finally:
            thread.requestInterruption()
            thread.wait(5000)
        self.assertTrue(thread.stopped)
        cancel_thread(object())                                     # not a thread: still a no-op

    def test_the_two_fetch_loops_check_the_request(self):
        import inspect
        from services import account
        from threads.account_threads import AssetTrendThread, KisCashThread
        # The loops are services.account's since 2026-12-17: each asks its caller's
        # stop check, which the threads answer with isInterruptionRequested.
        for fn in (AssetTrendThread._stopped, KisCashThread.run):
            self.assertIn("isInterruptionRequested", inspect.getsource(fn), fn.__qualname__)
        self.assertIn("if self._stopped():", inspect.getsource(AssetTrendThread._run))
        self.assertIn("should_stop()", inspect.getsource(account.fetch_kis_cash))


# ---KIS ---
class TestKisBoundary(unittest.TestCase):
    CANO = "87654321"

    def _get(self, **kw):
        from data.collectors import kis
        with patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"}), \
                patch.object(kis._KIS_SESSION, "get", **kw):
            return kis._kis_get("/uapi/x", "TR", {"CANO": self.CANO, "ACNT_PRDT_CD": "01"}, timeout=1)


    def test_the_account_thread_logs_and_reports_no_account_number(self):
        from data.collectors import kis
        from threads.account_threads import KisCashThread
        resp = requests.Response()
        resp.status_code = 503
        resp.url = f"https://host:9443/uapi/x?CANO={self.CANO}&ACNT_PRDT_CD=01"
        resp._content = b"{}"
        got = []
        thread = KisCashThread()
        thread.finished.connect(lambda result, err: got.append(err))
        with patch.object(kis, "_get_kis_account", return_value=(self.CANO, "01")), \
                patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"}), \
                patch.object(kis._KIS_SESSION, "get", return_value=resp), \
                self.assertLogs("services.account", level=logging.WARNING) as logs:
            thread.run()
        self.assertTrue(got and "503" in got[0])
        self.assertNotIn(self.CANO, got[0])
        text = "\n".join(logs.output + [logging.Formatter().formatException(r.exc_info)
                                        for r in logs.records if r.exc_info])
        # An HTTP failure is one line since 2026-12-03 (user direction: the
        # messages were too long): status and endpoint, no traceback.
        self.assertIn("KIS deposit fetch failed: KIS 503 x", text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn(self.CANO, text)


# ---data guards ---


@pytest.mark.ui
class TestSavedLanguageLogs(unittest.TestCase):

    def test_a_failing_settings_backend_is_logged_with_its_traceback(self):
        import i18n
        with patch.object(i18n, "_settings", side_effect=RuntimeError("backend")), \
                self.assertLogs("i18n", level=logging.DEBUG) as logs:
            self.assertEqual(i18n.saved_language(), i18n.DEFAULT_LANGUAGE)
        self.assertIsNotNone(logs.records[0].exc_info)


if __name__ == "__main__":
    unittest.main()
