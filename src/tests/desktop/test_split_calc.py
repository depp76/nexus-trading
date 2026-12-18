"""tests/test_split_calc.py — stock splits between the trade records and the
prices in both Trading History and Total Assets (docs/ui.md 8.57, 8.58):
the price test, the KIS balance as the deciding count, the trade_splits table
and the History tab in current shares. No network; a temporary DB."""
import pytest
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QDialog

import trade_db
from tests.test_kis_sync import ex, lot
from tests.test_trade_db import TempDBMixin

app = QApplication.instance() or QApplication([])


@pytest.mark.ui
class TestHistoryTab(TempDBMixin, unittest.TestCase):

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def _result(self, executions, holdings):
        return {"deposit": 1.0, "holdings": holdings, "executions": executions,
                "markets": {e["ticker"]: "KOSPI" for e in executions}, "exec_error": ""}

    def test_saved_factor_is_applied_at_load_and_valued(self):
        trade_db.upsert_trades([lot("a", "010120", "2025-10-21", 10, 320000.0, name="LS ELECTRIC")])
        trade_db.save_split_factors({"a": 5.0})
        tab = self._tab()
        [rec] = tab._open_data
        self.assertEqual((rec["qty"], rec["buy_price"]), (50.0, 64000.0))
        rec["curr_price"] = 70000.0
        tab._refresh_summary()
        self.assertAlmostEqual(rec["curr_pl"], 50 * 70000.0 - 3_200_000.0)
        tbl = tab._table
        tips = [tbl.item(r, 5).toolTip() for r in range(tbl.rowCount()) if tbl.item(r, 5)]
        self.assertTrue(any("분할 보정 ×5: 기록은 10주" in t for t in tips), tips)

    def test_kis_balance_settles_the_split_then_a_sale_in_new_shares_imports(self):
        trade_db.upsert_trades([lot("a", "010120", "2025-10-21", 10, 320000.0, name="LS ELECTRIC")])
        tab = self._tab()
        msgs = []
        tab.status_message.connect(msgs.append)
        holdings = [{"ticker": "010120", "name": "LS ELECTRIC", "qty": 50.0, "avg_price": 64000.0}]
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab._on_kis_account_fetched(self._result([], holdings), "")
        self.assertEqual(trade_db.load_split_factors(), {"a": 5.0})
        self.assertEqual(tab._open_data[0]["qty"], 50.0)
        self.assertTrue(any("분할 보정" in m for m in msgs))
        self.assertEqual(trade_db.load_all_trades()[0]["qty"], 10.0)          # the record is unchanged
        # Selling 20 of the 50 new shares: matched in current shares, not skipped.
        execs = [ex("2026-02-03", "1", "010120", "sell", 20, 96000.0, name="LS ELECTRIC")]
        holdings = [dict(holdings[0], qty=30.0)]
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab._on_kis_account_fetched(self._result(execs, holdings), "")
        rows = sorted((r["qty"], r["sell_qty"]) for r in trade_db.load_all_trades())
        self.assertEqual(rows, [(20.0, 20.0), (30.0, 0.0)])                     # written in current shares
        self.assertEqual(trade_db.load_split_factors(), {})
        self.assertEqual([r["qty"] for r in tab._open_data], [30.0])

    def test_price_test_answer_applies_and_blank_market_fill_keeps_the_record(self):
        trade_db.upsert_trades([dict(lot("a", "010120", "2025-10-21", 10, 320000.0), market="")])
        tab = self._tab()
        [rec] = tab._open_data
        tab._price_req_id = 1
        tab._price_req = [(rec, rec["company"], rec["ticker"])]
        tab._on_prices_ready([{"index": 0, "curr_price": 70000.0, "split": 5.0}], 1)
        self.assertEqual(rec["qty"], 50.0)
        tab._fill_blank_markets({"010120": "KOSPI"})
        [row] = trade_db.load_all_trades()
        self.assertEqual((row["market"], row["qty"], row["buy_price"]), ("KOSPI", 10.0, 320000.0))
        tab.load_from_db()                                     # the price answer survives a reload
        self.assertEqual(tab._open_data[0]["qty"], 50.0)

    def test_lots_on_both_sides_of_a_split_wait_for_the_price_test(self):
        """docs/ui.md 8.60: at app start the KIS reply can come before the
        price test. 10 before a 2-for-1 + 10 after it = KIS's 30: nothing is
        saved until the price test has answered, then its factors are kept."""
        trade_db.upsert_trades([lot("old", "005930", "2026-01-05", 10, 100000.0),
                                lot("new", "005930", "2026-03-02", 10, 50000.0)])
        tab = self._tab()
        msgs = []
        tab.status_message.connect(msgs.append)
        holdings = [{"ticker": "005930", "name": "S", "qty": 30.0, "avg_price": 50000.0}]
        # The counts still differ (20 shown, KIS 30): the preview opens with the holdings warning.
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Rejected):
            tab._on_kis_account_fetched(self._result([], holdings), "")
        self.assertIn("KIS 잔고 30주", " ".join(tab._kis_dialog.plan.warnings))
        self.assertEqual(trade_db.load_split_factors(), {})
        self.assertEqual(sorted(r["qty"] for r in tab._open_data), [10.0, 10.0])
        # The price test answers: x2 for the old lot, 1 for the new one.
        tab._price_req_id = 1
        tab._price_req = [(r, r["company"], r["ticker"]) for r in tab._open_data]
        tab._on_prices_ready([{"index": i, "curr_price": 51000.0, "split": 2.0 if r["orig_key"] == "old" else 1.0}
                              for i, r in enumerate(tab._open_data)], 1)
        self.assertEqual({r["orig_key"]: r["qty"] for r in tab._open_data}, {"old": 20.0, "new": 10.0})
        msgs.clear()
        tab._on_kis_account_fetched(self._result([], holdings), "")
        self.assertEqual(trade_db.load_split_factors(), {"old": 2.0, "new": 1.0})
        self.assertFalse(any("분할 보정" in m for m in msgs), msgs)       # nothing on screen changed
        # A restart: no price answers yet, the saved factors are applied at load.
        tab._price_splits.clear()
        tab.load_from_db()
        self.assertEqual({r["orig_key"]: r["qty"] for r in tab._open_data}, {"old": 20.0, "new": 10.0})
        with patch.object(trade_db, "save_split_factors") as save:      # and are not saved again
            tab._on_kis_account_fetched(self._result([], holdings), "")
        save.assert_not_called()


@pytest.mark.ui
class TestPriceThreadSplitCheck(unittest.TestCase):
    """PositionPriceFetchThread._split_of: the recorded buy price against the
    buy day's close (a US close in won at that day's base rate)."""

    def _thread(self, ticker, market, price, day="2025-10-21"):
        from threads.account_threads import PositionPriceFetchThread
        return PositionPriceFetchThread(["x"], [ticker], [market], [price], [1.0], [price], [True], [False],
                                        buy_dates=[day], split_check=[True])

    def test_kr_and_us(self):
        import polars as pl
        frame = pl.DataFrame({"Date": ["2025-10-17", "2025-10-20"], "Close": [60000.0, 62200.0]})
        with patch("services.account.get_valuation_history", return_value=frame):
            self.assertEqual(self._thread("010120", "KOSPI", 320000.0)._split_of(0, "010120", "KOSPI"), 5.0)
            self.assertEqual(self._thread("010120", "KOSPI", 63000.0)._split_of(0, "010120", "KOSPI"), 1.0)
        us = pl.DataFrame({"Date": ["2025-10-21"], "Close": [100.0]})
        with patch("services.account.get_valuation_history", return_value=us),                 patch("data_fetcher.get_usd_krw_base_history", return_value={"2025-10-20": 1400.0}):
            # 1,400,000 won a share bought, 100 USD x 1,400 = 140,000 won in the series: 10-for-1.
            self.assertEqual(self._thread("NVDA", "US", 1_400_000.0)._split_of(0, "NVDA", "US"), 10.0)
        with patch("services.account.get_valuation_history", return_value=pl.DataFrame()):
            self.assertIsNone(self._thread("010120", "KOSPI", 320000.0)._split_of(0, "010120", "KOSPI"))


if __name__ == "__main__":
    unittest.main()
