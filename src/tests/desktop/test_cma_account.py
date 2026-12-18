"""tests/test_cma_account.py — the CMA account in Trading History and Total
Assets (docs/ui.md 8.37): the KIS collector, KisAccountThread, the summary
maths, the tab's CMA fields and the report's cash anchor. No network."""
import pytest
import math
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QSettings

import app_settings
from PyQt6.QtWidgets import QApplication

import trade_db
from tests.test_trade_db import TempDBMixin
from ui.theme import TEXT as TEXT_COLOR

app = QApplication.instance() or QApplication([])


class TestKisAccountThreadCma(unittest.TestCase):
    BAL = {"deposit": 1000.0, "holdings": [], "holdings_complete": True}

    def _run(self, auto=False, cma=None):
        from threads.account_threads import KisAccountThread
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


@pytest.mark.ui
class TestHistoryTabStockAccount(TempDBMixin, unittest.TestCase):
    """Trading History shows the stock account only (docs/ui.md 8.66): no CMA,
    no ledger figures, no total; 예수금 is KIS 조회's read-only figure (8.63)."""

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def _result(self, deposit, cma=5_000_000.0):
        return {"deposit": deposit, "cma": cma, "cma_error": "", "holdings": [],
                "executions": [], "markets": {}, "exec_error": ""}

    def test_the_strip_holds_the_stock_account_only(self):
        tab = self._tab()
        self.assertEqual(list(tab._kpi_labels),
                         ["stock_account", "deposit", "cost_basis", "eval_total", "pos_pl", "pos_pl_pct"])
        for gone in ("_cma_edit", "_cma_principal_edit", "_principal_edit", "_withdrawal_edit"):
            self.assertFalse(hasattr(tab, gone), gone)

    def test_the_strip_sits_in_the_toolbar_row(self):
        # First in the toolbar row, no row of its own (docs/ui.md 8.67, 8.68).
        tab = self._tab()
        row = tab.layout().itemAt(0).layout()
        widgets = [row.itemAt(i).widget() for i in range(row.count())]
        strip = tab._kpi_labels["stock_account"][0].parentWidget().parentWidget()
        self.assertIs(widgets[0], strip)
        self.assertLess(widgets.index(strip), widgets.index(tab._group_btn))
        from ui.common import KpiStrip
        self.assertEqual(tab.findChildren(KpiStrip), [strip])                  # the only strip
        self.assertNotIsInstance(tab.layout().itemAt(1).widget(), KpiStrip)    # the table comes next

    def test_kis_fills_the_deposit_and_the_stock_account(self):
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 9_000_000.0}])
        tab = self._tab()
        tab._on_kis_account_fetched(self._result(1_000_000.0), "")
        self.assertEqual(tab._deposit_lbl.text(), "1,000,000")
        # No open lots: the stock account is the deposit; the CMA and the ledger stay out of it.
        self.assertEqual(tab._kpi_labels["stock_account"][0].text(), "1,000,000")
        self.assertIn("Total Asset", tab._kpi_labels["stock_account"][0].toolTip())

    def test_deposit_is_a_plain_figure(self):
        # A label like every other cell (docs/ui.md 8.73), not an input field.
        from PyQt6.QtWidgets import QLabel, QLineEdit
        tab = self._tab()
        self.assertIsInstance(tab._deposit_lbl, QLabel)
        self.assertNotIsInstance(tab._deposit_lbl, QLineEdit)
        self.assertIs(tab._deposit_lbl, tab._kpi_labels["deposit"][0])

    def test_nothing_to_show_is_a_dash_and_old_colors_go(self):
        # 8.73: "-" with no positions; a P/L back at 0 loses its color.
        tab = self._tab()
        tab._open_data, tab._closed_data = [], []
        tab._refresh_summary()
        for key in ("cost_basis", "eval_total", "pos_pl", "pos_pl_pct"):
            self.assertEqual(tab._kpi_labels[key][0].text(), "-", key)
        rec = {"company": "A", "market": "KOSPI", "buy_date": "2026-01-01", "orig_key": "k1",
               "buy_price": 100.0, "qty": 10.0, "buy_amount": 1000.0, "curr_price": 120.0,
               "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}
        tab._open_data = [rec]
        tab._refresh_summary()
        lbl = tab._kpi_labels["pos_pl"][0]
        self.assertIn("color:#", lbl.styleSheet())
        self.assertNotIn(TEXT_COLOR, lbl.styleSheet())
        tab._open_data = [dict(rec, curr_price=100.0)]
        tab._refresh_summary()
        self.assertEqual(lbl.text(), "+0")
        self.assertIn(TEXT_COLOR, lbl.styleSheet())

    def test_deposit_is_saved_and_reloaded(self):
        tab = self._tab()
        tab._on_kis_account_fetched(self._result(7_000.0), "")
        tab.flush_pending_settings()
        # In app_settings.json since 2026-12-17 (QSettings before; roadmap 4-1) ...
        self.assertEqual(app_settings.get("trading_history/deposit"), "7,000")
        # ... and no longer written to QSettings.
        self.assertIsNone(QSettings("PortfolioManagement", "PortfolioManagement").value("trading_history/deposit"))
        again = self._tab()
        self.assertEqual(again._deposit_lbl.text(), "7,000")


