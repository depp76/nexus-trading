"""tests/test_thread_owner.py — ui.common.ThreadOwnerMixin bookkeeping and the
bound-method slots that replaced the lambda connections on QThread.finished."""
import pytest
import os
import unittest
from unittest.mock import patch, MagicMock

from PyQt6.QtCore import QThread, QObject
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from ui.common import ThreadOwnerMixin  # noqa: E402


def _fake_upsert_trades(generated_key):
    """Stand-in for trade_db.upsert_trades that hands `generated_key` to the
    record saved without an orig_key, as the real one does after its commit."""
    def _upsert(records):
        for r in records:
            if not r.get("orig_key"):
                r["orig_key"] = generated_key
        return [r["orig_key"] for r in records]
    return _upsert


class _Worker(QThread):
    """Never started unless a test says so; run() returns immediately."""
    def run(self):
        pass


class _Owner(ThreadOwnerMixin, QObject):
    pass


class TestThreadOwnerMixin(unittest.TestCase):

    def test_tracked_threads_are_collected(self):
        o = _Owner()
        t1, t2 = _Worker(), _Worker()
        self.assertIs(o._track_thread(t1), t1)
        o._track_thread(t2)
        self.assertEqual(o.collect_threads_to_stop(), [t1, t2])

    def test_finished_threads_are_pruned(self):
        o = _Owner()
        done = _Worker()
        done.start()
        self.assertTrue(done.wait(2000))
        o._track_thread(done)
        pending = o._track_thread(_Worker())
        self.assertEqual(o.collect_threads_to_stop(), [pending])

    def test_attr_replaces_and_retires_previous(self):
        o = _Owner()
        first = o._track_thread(_Worker(), "_price_thread")
        self.assertIs(o._price_thread, first)
        second = o._track_thread(_Worker(), "_price_thread")
        self.assertIs(o._price_thread, second)
        # `first` never ran, so retire_thread just drops the attribute; both objects
        # are still tracked (not finished) and reported once each.
        self.assertEqual(o.collect_threads_to_stop(), [first, second])

    def test_running_previous_thread_becomes_zombie_and_is_still_collected(self):
        o = _Owner()
        with patch.object(_Worker, "isRunning", return_value=True):
            first = o._track_thread(_Worker(), "_t")
            o._track_thread(_Worker(), "_t")
            self.assertIn(first, o._zombie_threads)
            self.assertTrue(first.signalsBlocked())
            collected = o.collect_threads_to_stop()
        self.assertEqual(len(collected), 2)
        self.assertEqual(len(set(map(id, collected))), 2)   # zombie not double-counted

    def test_empty_owner(self):
        self.assertEqual(_Owner().collect_threads_to_stop(), [])


class TestSignalSlotArity(unittest.TestCase):
    """The worker signals now echo request context so slots are bound methods."""

    def test_single_stock_signal_carries_ticker(self):
        from threads.universe_threads import SingleStockFetchThread
        got = []
        t = SingleStockFetchThread("KOSPI", "005930")
        t.finished.connect(lambda r, e, tk: got.append((r, e, tk)))
        with patch("services.universe.fetch_single_stock", return_value=({"ticker": "005930"}, None)):
            t.run()
        self.assertEqual(got, [({"ticker": "005930"}, "", "005930")])

    @pytest.mark.ui
    def test_stock_ma_signal_carries_market_and_change_mode(self):
        from threads.chart_threads import StockMaThread
        got = []
        t = StockMaThread("AAPL", "Apple", "NASDAQ 100", change_mode="pct")
        t.finished.connect(lambda *a: got.append(a))
        with patch("services.chart.fetch_stock_ma_multi", return_value=(None, "boom")):
            t.run()
        self.assertEqual(len(got), 1)
        ticker, name, df, err, inv, market, cm, overlays, buys = got[0]
        self.assertEqual((ticker, name, df, err, inv, market, cm, overlays, buys),
                         ("AAPL", "Apple", None, "boom", [], "NASDAQ 100", "pct", [], []))

    def test_auto_backup_covers_every_hand_entered_state_file(self):
        # Everything typed in by hand lives in portfolio.db (trades + asset
        # snapshots), custom_settings.json and, since 2026-12-17, app_settings.json
        # (the language and 예수금, moved out of QSettings); all must be in the list.
        # (the test session points these names at temporary files, conftest)
        # The list is services.backup's since 2026-12-17 (threads.fetch_threads before).
        import services.backup as backup
        import paths
        self.assertEqual(set(backup.backup_files()),
                         {backup.DB_FILE, backup.CUSTOM_SETTINGS_FILE, paths.APP_SETTINGS_FILE})
        self.assertEqual({os.path.basename(p) for p in backup.backup_files()},
                         {"portfolio.db", "custom_settings.json", "app_settings.json"})

    @pytest.mark.ui
    def test_history_tab_kpi_strip_matches_its_own_labels(self):
        """The stock account's strip (docs/ui.md 8.66; review_agy.md #1 pinned
        the labels): 주식 계좌 = 평가액 + 예수금, 매입 원가 is the cost (not
        NAV), the P/L % against that cost; every figure one size, no lines."""
        from ui.history_tab import TradingHistoryTab
        tab = TradingHistoryTab()
        rec = {"company": "A", "market": "KOSPI", "buy_date": "2026-01-01", "orig_key": "k1",
               "buy_price": 100.0, "qty": 10.0, "buy_amount": 1000.0, "curr_price": 120.0,
               "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}
        tab._open_data = [rec]
        tab._closed_data = []
        tab._deposit_lbl.setText("500")
        tab._refresh_summary()

        # eval=1200, cost=1000, deposit=500
        self.assertEqual(tab._kpi_labels["stock_account"][0].text(), "1,700")
        for key, (_val, sub) in tab._kpi_labels.items():                                 # no line under any figure
            self.assertEqual(sub.text(), "", key)
            self.assertTrue(sub.isHidden(), key)
        keys = list(tab._kpi_labels)
        self.assertEqual(keys[:2], ["stock_account", "deposit"])
        self.assertEqual(tab._kpi_labels["cost_basis"][0].text(), "1,000")        # cost_total, not NAV
        self.assertEqual(tab._kpi_labels["eval_total"][0].text(), "1,200")
        self.assertEqual(tab._kpi_labels["pos_pl"][0].text(), "+200")
        # 주식 손익률 in its own cell right after 주식 손익 (docs/ui.md 8.74).
        pct = tab._kpi_labels["pos_pl_pct"][0]
        self.assertEqual(pct.text(), "+20.0%")                                          # 200 / cost 1,000
        self.assertIn("1,000", pct.toolTip())
        self.assertEqual(keys.index("pos_pl_pct"), keys.index("pos_pl") + 1)
        from ui.common import FONT_KPI
        sizes = {k: v.font().pointSize() for k, (v, _s) in tab._kpi_labels.items()}
        self.assertEqual(set(sizes.values()), {FONT_KPI}, sizes)                         # one size for every figure
        for gone in ("total_asset", "principal", "total_pl", "cma", "withdrawal"):
            self.assertNotIn(gone, tab._kpi_labels)
        tab._settings_save_timer.stop()

if __name__ == "__main__":
    unittest.main()


class _Cancellable(_Worker):
    cancelled = False

    def cancel(self):
        self.cancelled = True


class TestCooperativeCancel(unittest.TestCase):
    """review_agy.md 2.3: retiring a running worker cancels its work too."""

    @pytest.mark.ui
    def test_retiring_a_running_cancellable_thread_cancels_it(self):
        o = _Owner()
        with patch.object(_Cancellable, "isRunning", return_value=True):
            first = o._track_thread(_Cancellable(), "_t")
            o._track_thread(_Cancellable(), "_t")
        self.assertTrue(first.cancelled)
        self.assertTrue(first.signalsBlocked())

    def test_a_thread_without_cancel_or_not_running_is_left_alone(self):
        o = _Owner()
        idle = o._track_thread(_Cancellable(), "_t")
        o._track_thread(_Worker(), "_t")             # idle: not running, so not cancelled
        self.assertFalse(idle.cancelled)
        with patch.object(_Worker, "isRunning", return_value=True):
            o._track_thread(_Worker(), "_u")
            o._track_thread(_Worker(), "_u")         # no cancel(): must not raise

    def test_cancel_thread_swallows_errors(self):
        from ui.common import cancel_thread
        bad = MagicMock()
        bad.cancel.side_effect = RuntimeError("deleted")
        cancel_thread(bad)
        cancel_thread(object())
