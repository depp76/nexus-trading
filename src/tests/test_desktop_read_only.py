"""tests/test_desktop_read_only.py — the desktop is read-only since 2026-12-17 (user decision,
roadmap 4-1): records are written to the Mac mini's portfolio.db only and only the Mac mini
server uses the KIS token. main.make_desktop_read_only() sets trade_db.set_read_only and
data.collectors.kis.disable_kis; the tabs lock the buttons that write or call KIS and skip
their automatic writes. Every test lifts both switches again."""
import sqlite3
import unittest
from unittest.mock import patch

import pytest

import trade_db
from data.collectors import kis
from data import quotes

REASON = "읽기 전용"


class _Switches(unittest.TestCase):
    def setUp(self):
        trade_db.init_db()
        self.addCleanup(trade_db.set_read_only, "")
        self.addCleanup(kis.disable_kis, "")


class TestTradeDb(_Switches):
    def test_writes_refused_reads_allowed(self):
        trade_db.set_read_only(REASON)
        calls = [
            lambda: trade_db.upsert_trade({"company": "A", "market": "KOSPI", "ticker": "005930",
                                           "buy_date": "2026-01-02", "buy_price": 1.0, "qty": 1.0}),
            lambda: trade_db.upsert_trades([]),
            lambda: trade_db.add_trade_once({"company": "A", "buy_date": "2026-01-02"}, "r1"),
            lambda: trade_db.apply_kis_import([], []),
            lambda: trade_db.add_cash_flows([]),
            lambda: trade_db.update_cash_flow(1, {}),
            lambda: trade_db.delete_cash_flow(1),
            lambda: trade_db.delete_cash_flows([1]),
            lambda: trade_db.save_weekly_snapshots([]),
            lambda: trade_db.fill_snapshot_accrued({}),
            lambda: trade_db.save_split_factors({}),
            lambda: trade_db.save_asset_records([]),
        ]
        for call in calls:
            with self.assertRaises(trade_db.ReadOnlyDatabase) as ctx:
                call()
            self.assertIsInstance(ctx.exception, sqlite3.Error)       # the screens' sqlite3.Error handling applies
            self.assertEqual(str(ctx.exception), REASON)
        self.assertEqual(trade_db.load_all_trades(), [])
        trade_db.init_db()                                             # the schema stays allowed
        trade_db.set_read_only("")
        trade_db.upsert_trades([])

    def test_main_sets_both(self):
        import main
        main.make_desktop_read_only()
        self.assertTrue(trade_db.read_only_reason())
        self.assertTrue(kis.kis_disabled_reason())


class TestKis(_Switches):
    def test_no_key_and_no_token_read(self):
        kis.disable_kis(REASON)
        with patch.object(kis, "_read_kis_keys") as keys, patch.object(kis, "_load_kis_token_cache") as cache:
            for fn in (kis._get_kis_keys, kis._get_kis_token, kis._get_kis_account):
                with self.assertRaises(kis.KisDisabled):
                    fn()
            keys.assert_not_called()
            cache.assert_not_called()
        self.assertIsInstance(kis.KisDisabled(REASON), kis.KIS_ERRORS)

    def test_quotes_chain_skips_kis(self):
        kis.disable_kis(REASON)
        called = []

        def naver():
            called.append("naver")
            raise ValueError("naver down")

        def kis_call():
            called.append("kis")
            return {"005930": 1}
        got, _ = quotes._chain("stock", {"naver": naver, "kis": kis_call}, 2)
        self.assertEqual(got, {})
        self.assertNotIn("kis", called)


@pytest.mark.ui
class TestTabs(_Switches):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_history_buttons_locked_and_no_kis_query(self):
        from ui.history_tab import TradingHistoryTab
        trade_db.set_read_only(REASON)
        tab = TradingHistoryTab()
        self.assertFalse(tab._fetch_dep_btn.isEnabled())
        self.assertFalse(tab._add_trade_btn.isEnabled())
        self.assertEqual(tab._add_trade_btn.toolTip(), REASON)
        with patch("ui.history_tab.KisAccountThread") as thread:
            tab._fetch_kis_account()
            tab.run_startup_kis_sync()
            tab._kis_auto_last = None
            tab.auto_kis_sync_tick()
            thread.assert_not_called()

    def test_history_buttons_free_without_the_switch(self):
        from ui.history_tab import TradingHistoryTab
        tab = TradingHistoryTab()
        self.assertTrue(tab._add_trade_btn.isEnabled())

    def test_assets_skip_snapshot_writes_and_cash_check(self):
        from ui.assets_tab import TradingRecordTab
        trade_db.set_read_only(REASON)
        tab = TradingRecordTab()
        with patch("trade_db.save_weekly_snapshots") as save, patch("trade_db.fill_snapshot_accrued") as fill:
            self.assertFalse(tab._save_new_snapshots({"snapshot_new": [{"week": "2026-W50"}]}))
            tab._fill_snapshot_accrued({"snapshot_accrued": {"2026-W50": 1.0}})
            save.assert_not_called()
            fill.assert_not_called()
        with patch("ui.assets_tab.KisCashThread") as thread:
            tab.run_cash_check(None, [], unattended=True)
            thread.assert_not_called()

    def test_ledger_add_locked(self):
        from ui.dialogs.cash_ledger import CashLedgerDialog
        trade_db.set_read_only(REASON)
        dlg = CashLedgerDialog()
        self.assertFalse(dlg.add_btn.isEnabled())
        with patch("ui.dialogs.cash_ledger.CashFlowDialog") as entry:
            dlg.add_entry()
            entry.assert_not_called()
