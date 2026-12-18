"""tests/test_desktop_read_only.py — the desktop is read-only since 2026-12-17 (user decision,
roadmap 4-1): records are written to the Mac mini's portfolio.db only and only the Mac mini
server uses the KIS token. main.make_desktop_read_only() sets trade_db.set_read_only and
data.collectors.kis.disable_kis; the tabs lock the buttons that write or call KIS and skip
their automatic writes. Every test lifts both switches again."""
import sqlite3
import unittest
from unittest.mock import patch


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


