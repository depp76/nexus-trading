"""tests/test_kis_sync.py — Trading History's KIS 조회 (2026-11-18, docs/ui.md 8.28):
KIS executed orders -> Trading History rows (portfolio/kis_sync.py), the execution
query's parsing and TR split (data/collectors/kis.py), the one-transaction save
(trade_db.apply_kis_import) and the tab flow with the preview dialog.
No network: the KIS calls are patched."""
import pytest
import datetime as dt
import sqlite3
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QDialog

import trade_db
from tests.test_trade_db import TempDBMixin

app = QApplication.instance() or QApplication([])


def ex(date, order_no, ticker, side, qty, price, name=None, time="090000"):
    """A parsed execution (data.collectors.kis.parse_execution shape)."""
    return {"date": date, "time": time, "order_no": order_no, "ticker": ticker, "name": name or f"N{ticker}",
            "side": side, "qty": float(qty), "amount": float(qty) * price, "price": float(price)}


def lot(key, ticker, buy_date, qty, price, name=None):
    return {"orig_key": key, "company": name or f"N{ticker}", "market": "KOSPI", "ticker": ticker,
            "buy_date": buy_date, "buy_price": price, "qty": float(qty), "buy_amount": qty * price,
            "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}


class TestSaveAndTab(TempDBMixin, unittest.TestCase):


    def _saved_state(self):
        """Everything apply_kis_import writes, read through a new connection."""
        conn = sqlite3.connect(trade_db._DB_FILE)
        try:
            trades = sorted(conn.execute("SELECT orig_key, ticker, qty, sell_qty, sell_date FROM trades"))
            imports = sorted(conn.execute("SELECT order_key, qty, amount FROM kis_imports"))
            pending = sorted(conn.execute("SELECT order_key, order_date FROM kis_pending"))
        finally:
            conn.close()
        return trades, imports, pending

    def _sql(self, statement: str) -> None:
        conn = sqlite3.connect(trade_db._DB_FILE)
        try:
            conn.execute(statement)
            conn.commit()
        finally:
            conn.close()


    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        with patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None):
            tab = TradingHistoryTab()
            tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tab

    def _result(self, executions, deposit=1_000_000.0, holdings=None):
        return {"deposit": deposit, "holdings": holdings or [], "executions": executions,
                "markets": {e["ticker"]: "KOSPI" for e in executions}, "exec_error": ""}

    @pytest.mark.ui
    def test_tab_applies_after_the_preview_is_accepted(self):
        tab = self._tab()
        msgs = []
        tab.status_message.connect(msgs.append)
        execs = [ex("2026-11-20", "1", "005930", "buy", 3, 100.0, name="삼성전자")]
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab._on_kis_account_fetched(self._result(execs, holdings=[{"ticker": "005930", "qty": 3.0}]), "")
        self.assertEqual(tab._deposit_lbl.text(), "1,000,000")
        self.assertEqual([(r["company"], r["qty"]) for r in tab._open_data], [("삼성전자", 3.0)])
        self.assertIn("체결 1건 반영", msgs[-1])
        self.assertEqual(tab._kis_dialog.table.rowCount(), 1)
        # the same fetch again: nothing new, no dialog
        tab._kis_dialog = None
        tab._on_kis_account_fetched(self._result(execs, holdings=[{"ticker": "005930", "qty": 3.0}]), "")
        self.assertIsNone(tab._kis_dialog)
        self.assertIn("새 체결 없음", msgs[-1])
        self.assertEqual(tab._kis_query_start(), dt.date(2026, 11, 20))

    @pytest.mark.ui
    def test_tab_cancel_saves_nothing_and_first_query_looks_back(self):
        tab = self._tab()
        self.assertEqual(tab._kis_query_start(), dt.date.today() - dt.timedelta(days=89))
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Rejected):
            tab._on_kis_account_fetched(self._result([ex("2026-11-20", "1", "005930", "buy", 3, 100.0)]), "")
        self.assertEqual(trade_db.load_all_trades(), [])
        self.assertEqual(trade_db.load_kis_imports(), {})

    @pytest.mark.ui
    def test_execution_failure_still_fills_the_deposit(self):
        tab = self._tab()
        with patch("ui.history_tab.QMessageBox.warning") as warn:
            tab._on_kis_account_fetched(dict(self._result([], deposit=5.0), exec_error="boom"), "")
        self.assertEqual(tab._deposit_lbl.text(), "5")
        self.assertIn("boom", warn.call_args.args[2])

    @pytest.mark.ui
    def test_auto_sync_saves_without_the_preview_and_fills_the_deposit(self):
        # Review fable 2026-12-13 money #1: the deposit stayed while the lots
        # moved, so 주식 계좌 was off by every auto-imported trade.
        tab = self._tab()
        tab._deposit_lbl.setText("7")
        msgs = []
        tab.status_message.connect(msgs.append)
        execs = [ex("2026-11-20", "1", "005930", "buy", 3, 100.0, name="삼성전자")]
        costs = [{"date": "2026-11-20", "ticker": "005930", "buy_amount": 300.0, "sell_amount": 0.0, "fee": 1.0, "tax": 0.0}]
        with patch("ui.history_tab.KisSyncDialog.exec") as dlg_exec:
            tab._on_kis_account_fetched(dict(self._result(execs), costs=costs, auto=True), "")
        dlg_exec.assert_not_called()
        self.assertEqual(tab._deposit_lbl.text(), "1,000,000")
        self.assertEqual([(r["company"], r["buy_amount"]) for r in tab._open_data], [("삼성전자", 301.0)])
        self.assertIn("KIS 자동 반영: 체결 1건", msgs[-1])

    @pytest.mark.ui
    def test_auto_sync_keeps_the_deposit_when_kis_sent_none(self):
        tab = self._tab()
        tab._deposit_lbl.setText("7")
        tab._on_kis_account_fetched(dict(self._result([], deposit=float("nan")), auto=True), "")
        self.assertEqual(tab._deposit_lbl.text(), "7")

    @pytest.mark.ui
    def test_auto_sync_tick_is_rate_limited_and_stays_out_of_an_open_preview(self):
        tab = self._tab()
        started = []
        with patch("ui.history_tab.KisAccountThread") as thread_cls:
            thread_cls.return_value.isRunning.return_value = True
            thread_cls.side_effect = lambda *a, **k: started.append(k) or thread_cls.return_value
            tab._kis_preview_open = True
            tab.auto_kis_sync_tick()
            self.assertEqual(started, [])
            tab._kis_preview_open = False
            tab.auto_kis_sync_tick()
            self.assertEqual(started, [{"auto": True, "blank_markets": set()}])   # 8.55 adds the blank markets
            thread_cls.return_value.isRunning.return_value = False
            tab.auto_kis_sync_tick()                         # within the interval
            self.assertEqual(len(started), 1)
            tab._kis_auto_last -= 31 * 60
            tab.auto_kis_sync_tick()
            self.assertEqual(len(started), 2)

    @pytest.mark.ui
    def test_startup_sync_runs_the_manual_query_and_reports_failures_without_a_modal(self):
        # User direction 2026-12-02 (docs/ui.md 8.28): KIS 조회 once at app start.
        tab = self._tab()
        msgs = []
        tab.status_message.connect(msgs.append)
        started = []
        with patch("ui.history_tab.KisAccountThread") as thread_cls:
            thread_cls.return_value.isRunning.return_value = False
            thread_cls.side_effect = lambda *a, **k: started.append(k) or thread_cls.return_value
            tab.run_startup_kis_sync()
            self.assertEqual(started, [{"blank_markets": set()}])   # the button's query, not the auto one
            tab.auto_kis_sync_tick()                         # the first tick right after: no second query
            self.assertEqual(len(started), 1)
        with patch("ui.history_tab.QMessageBox.critical") as crit:
            tab._on_kis_account_fetched({}, "no keys")
        crit.assert_not_called()
        self.assertIn("시작 시 KIS 조회 실패", msgs[-1])
        self.assertTrue(tab._fetch_dep_btn.isEnabled())
        tab._kis_startup = True
        with patch("ui.history_tab.QMessageBox.warning") as warn:
            tab._on_kis_account_fetched(dict(self._result([], deposit=5.0), exec_error="boom"), "")
        warn.assert_not_called()
        self.assertEqual(tab._deposit_lbl.text(), "5")
        self.assertIn("체결 내역 조회 실패", msgs[-1])
        # a later manual 조회 shows its failure in a message box again
        with patch("ui.history_tab.QMessageBox.critical") as crit:
            tab._on_kis_account_fetched({}, "no keys")
        crit.assert_called_once()

    @pytest.mark.ui
    def test_failed_startup_sync_is_retried_every_minute_up_to_the_limit(self):
        # User direction 2026-12-03: a failed KIS 조회 at start is tried again a minute later.
        from ui import history_tab as ht
        tab = self._tab()
        msgs = []
        tab.status_message.connect(msgs.append)
        self.assertEqual(tab._kis_retry_timer.interval(), 60_000)
        with patch("ui.history_tab.KisAccountThread") as thread_cls:
            thread_cls.return_value.isRunning.return_value = False
            tab.run_startup_kis_sync()
            for _ in range(ht._KIS_START_RETRIES):
                tab._on_kis_account_fetched({}, "KIS 500 inquire-balance")
                self.assertTrue(tab._kis_retry_timer.isActive())
                self.assertIn("1분 후 다시 시도", msgs[-1])
                tab._kis_retry_timer.stop()
                tab._retry_startup_kis_sync()               # what the timer runs
            self.assertEqual(thread_cls.call_count, ht._KIS_START_RETRIES + 1)
            tab._on_kis_account_fetched({}, "KIS 500 inquire-balance")
        self.assertFalse(tab._kis_retry_timer.isActive())    # the 30-minute cycle takes over
        self.assertIn("KIS 조회 버튼으로 다시 시도", msgs[-1])

    @pytest.mark.ui
    def test_manual_query_cancels_a_pending_startup_retry(self):
        tab = self._tab()
        with patch("ui.history_tab.KisAccountThread") as thread_cls:
            thread_cls.return_value.isRunning.return_value = False
            tab.run_startup_kis_sync()
            tab._on_kis_account_fetched({}, "KIS 500 inquire-balance")
            self.assertTrue(tab._kis_retry_timer.isActive())
            tab._fetch_kis_account()
        self.assertFalse(tab._kis_retry_timer.isActive())

    @pytest.mark.ui
    def test_button_label(self):
        tab = self._tab()
        self.assertEqual(tab._fetch_dep_btn.text(), "KIS 조회")


if __name__ == "__main__":
    unittest.main()
