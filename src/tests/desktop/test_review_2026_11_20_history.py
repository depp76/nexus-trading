"""tests/test_review_2026_11_20_history.py — regression tests for the
2026-11-20 reviews (review_codex.md #1-#4, review_agy.md C2/H6/H17/H18/M2/M4/
M7/M12/M13) in the Trading History / KIS sync area. No network: every KIS and
Yahoo call is patched; settings writes go to the test's own app_settings.json."""
import pytest
import datetime as dt
import math
import os
import unittest

from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QObject, pyqtSignal  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog  # noqa: E402

import app_settings  # noqa: E402
import i18n  # noqa: E402
import trade_db  # noqa: E402
from data.collectors import kis  # noqa: E402
from tests.test_trade_db import TempDBMixin  # noqa: E402
from portfolio.kis_sync import plan_kis_import  # noqa: E402

app = QApplication.instance() or QApplication([])


def ex(date, order_no, ticker, side, qty, price, name=None, time="090000"):
    """A parsed execution (data.collectors.kis.parse_execution shape)."""
    return {"date": date, "time": time, "order_no": order_no, "ticker": ticker, "name": name or f"N{ticker}",
            "side": side, "qty": float(qty), "amount": float(qty) * price, "price": float(price)}


def lot(key, ticker, buy_date, qty, price, name=None, market="KOSPI"):
    return {"orig_key": key, "company": name or f"N{ticker}", "market": market, "ticker": ticker,
            "buy_date": buy_date, "buy_price": price, "qty": float(qty), "buy_amount": qty * price,
            "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}


class _TabMixin(TempDBMixin):
    """A TradingHistoryTab on a temp DB, prices never fetched, settings in the test's
    own app_settings.json (conftest; QSettings in a temp INI until 2026-12-17)."""

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        self.addCleanup(tab._settings_save_timer.stop)
        tab.load_from_db()
        return tab

    @staticmethod
    def _result(executions, deposit=1_000_000.0, holdings=None, **extra):
        return {"deposit": deposit, "holdings": holdings or [], "executions": executions,
                "markets": {e["ticker"]: "KOSPI" for e in executions}, "exec_error": "", **extra}


# ── review_codex.md #1: a skipped sell keeps the next query range open ──────
class TestSkippedSellIsQueriedAgain(_TabMixin, unittest.TestCase):

    @pytest.mark.ui
    def test_skipped_sell_comes_back_once_the_buy_is_added(self):
        tab = self._tab()
        execs = [ex("2026-11-10", "1", "000660", "sell", 1, 300.0, name="A"),
                 ex("2026-11-11", "2", "005930", "buy", 2, 100.0, name="B")]
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab._on_kis_account_fetched(self._result(execs), "")
        self.assertEqual(set(trade_db.load_kis_imports()), {"2026-11-11:2"})
        self.assertEqual(trade_db.last_kis_import_date(), "2026-11-11")
        # The skipped 11-10 sell keeps the query start on its day.
        self.assertEqual(tab._kis_query_start(), dt.date(2026, 11, 10))

        # The user adds the missing buy, fetches again (KIS returns both orders).
        trade_db.upsert_trade(lot(None, "000660", "2026-11-01", 1, 100.0, name="A"))
        tab.load_from_db()
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab._on_kis_account_fetched(self._result(execs), "")
        rows = trade_db.load_all_trades()
        self.assertEqual(sorted((r["ticker"], r["qty"], r["sell_date"]) for r in rows),
                         [("000660", 1.0, "2026-11-10"), ("005930", 2.0, "")])     # B not duplicated
        self.assertIsNone(trade_db.earliest_kis_pending_date())                   # pending cleared
        self.assertEqual(tab._kis_query_start(), dt.date(2026, 11, 11))

    def test_plan_lists_the_skipped_order_keys(self):
        plan = plan_kis_import([ex("2026-11-10", "7", "000660", "sell", 1, 300.0)], {}, [])
        self.assertEqual(plan.skipped, [("2026-11-10:7", "2026-11-10")])


# ── review_codex.md #2: FIFO across a later-imported older buy ──────────────


# ── review_codex.md #3: an unreadable deposit keeps the field ──────────────
class TestDepositUnreadable(_TabMixin, unittest.TestCase):

    def _reply(self, output2):
        r = MagicMock()
        r.json.return_value = {"rt_cd": "0", "output1": [], "output2": output2}
        r.headers = {}
        return r

    def _balance(self, output2):
        with patch.object(kis, "_get_kis_account", return_value=("12345678", "01")), \
                patch.object(kis, "_kis_get", return_value=self._reply(output2)):
            return kis.fetch_account_balance()

    def test_collector(self):
        self.assertTrue(math.isnan(self._balance([])["deposit"]))
        self.assertTrue(math.isnan(self._balance([{"dnca_tot_amt": "abc"}])["deposit"]))
        self.assertEqual(self._balance([{"dnca_tot_amt": "0"}])["deposit"], 0.0)
        self.assertEqual(self._balance([{"dnca_tot_amt": "0", "prvs_rcdl_excc_amt": "1,500"}])["deposit"], 1500.0)

    def test_collector_prefers_the_settled_deposit(self):
        """D+2 (prvs_rcdl_excc_amt) over D+0 (dnca_tot_amt): a buy of the last
        two days is already a held lot, so its cash must be gone from the
        deposit (review 2026-11-23 #1)."""
        # 1,000,000 cash, 300,000 bought yesterday (unsettled): D+0 still 1,000,000.
        self.assertEqual(self._balance([{"dnca_tot_amt": "1,000,000",
                                         "prvs_rcdl_excc_amt": "700,000"}])["deposit"], 700000.0)
        self.assertEqual(self._balance([{"dnca_tot_amt": "1,000,000",
                                         "prvs_rcdl_excc_amt": "0"}])["deposit"], 0.0)
        self.assertEqual(self._balance([{"dnca_tot_amt": "1,000,000",
                                         "prvs_rcdl_excc_amt": ""}])["deposit"], 1000000.0)

    @pytest.mark.ui
    def test_tab_keeps_the_existing_deposit(self):
        tab = self._tab()
        tab._deposit_lbl.setText("500,000")
        msgs = []
        tab.status_message.connect(msgs.append)
        tab._on_kis_account_fetched(self._result([], deposit=float("nan")), "")
        self.assertEqual(tab._deposit_lbl.text(), "500,000")
        self.assertIn("읽지 못해", msgs[-1])
        tab._on_kis_account_fetched(self._result([], deposit=0.0), "")
        self.assertEqual(tab._deposit_lbl.text(), "0")                           # a real 0 is applied


# ── review_codex.md #4: ledger-only symbols and balance paging ──────────────
class TestHoldingsReconciliation(unittest.TestCase):


    def _page(self, tickers, cont):
        r = MagicMock()
        r.json.return_value = {"rt_cd": "0", "output1": [{"pdno": t, "prdt_name": t, "hldg_qty": "1"} for t in tickers],
                               "output2": [{"dnca_tot_amt": "10"}], "ctx_area_fk100": "F", "ctx_area_nk100": "N"}
        r.headers = {"tr_cont": cont}
        return r


    @pytest.mark.ui
    def test_balance_paging_cut_off_is_flagged(self):
        with patch.object(kis, "_get_kis_account", return_value=("12345678", "01")), \
                patch.object(kis, "_kis_get", side_effect=lambda *a, **k: self._page(["000001"], "M")), \
                patch.object(kis, "_BALANCE_MAX_PAGES", 2), patch.object(kis.time, "sleep"):
            bal = kis.fetch_account_balance()
        self.assertFalse(bal["holdings_complete"])
        self.assertEqual(len(bal["holdings"]), 2)


# ── review_agy M12-1: one order on several rows ─────────────────────────────


# ── review_agy M2: trade_db ─────────────────────────────────────────────────


# ── review_agy M4: KIS collector ────────────────────────────────────────────


# ── 2026-12-16: token issuance refused with 403 (once-a-minute limit) ───────


# ── review_agy M7: realtime thread and reload ───────────────────────────────
class TestRealtime(_TabMixin, unittest.TestCase):

    def test_kr_failure_still_fetches_us(self):
        from threads.realtime import RealtimePriceThread
        t = RealtimePriceThread(["005930"], ["AAPL"])
        failures, fetched = [], []
        t.failed.connect(failures.append)
        t.prices_fetched.connect(lambda p, complete: fetched.append((p, complete)))
        with patch("data_fetcher.get_kr_prices", side_effect=OSError("KIS down")), \
                patch("data_fetcher.fetch_us_realtime_prices", return_value={"AAPL": 2.0}), \
                patch("data_fetcher.get_usd_krw_rate", return_value=1400.0):
            t.run()
        self.assertEqual(failures, ["KIS down"])
        self.assertEqual(fetched, [({"AAPL": 2800.0}, False)])

    @pytest.mark.ui
    def test_reload_retires_the_running_realtime_thread(self):
        tab = self._tab()
        running = MagicMock()
        running.isRunning.return_value = True
        tab._rt_price_thread = running
        tab.load_from_db()
        self.assertIsNone(tab._rt_price_thread)
        running.blockSignals.assert_called_with(True)


class _Emitter(QObject):
    prices = pyqtSignal(dict, bool)
    kis = pyqtSignal(object, str)


# ── review_agy H6: replies from retired threads ─────────────────────────────
@pytest.mark.ui
class TestStaleSignals(_TabMixin, unittest.TestCase):

    def test_reply_from_a_thread_that_is_not_current_is_dropped(self):
        tab = self._tab()
        rec = lot("k", "005930", "2026-10-01", 1, 100.0)
        tab._open_data = [rec]
        # An exception inside a signal-invoked slot aborts PyQt6; the redraw is not under test.
        tab._refresh_summary = tab._apply_filter = lambda *a, **k: None
        tab._rt_price_thread = object()                 # the current one is someone else
        stale = _Emitter()
        stale.prices.connect(tab._on_realtime_prices_fetched)
        stale.prices.emit({"005930": 999.0}, True)
        self.assertNotIn("curr_price", rec)
        tab._rt_price_thread = stale                    # now it is the current thread
        stale.prices.emit({"005930": 999.0}, True)
        self.assertEqual(rec["curr_price"], 999.0)

    def test_stale_kis_reply_is_dropped(self):
        tab = self._tab()
        tab._deposit_lbl.setText("7")
        tab._deposit_thread = object()
        stale = _Emitter()
        stale.kis.connect(tab._on_kis_account_fetched)
        stale.kis.emit(self._result([], deposit=5.0), "")
        self.assertEqual(tab._deposit_lbl.text(), "7")


# ── review_agy H17: debounced settings flushed ──────────────────────────────
@pytest.mark.ui
class TestSettingsFlush(_TabMixin, unittest.TestCase):

    def test_export_state_writes_the_pending_edit(self):
        tab = self._tab()
        tab._deposit_lbl.setText("1,234")
        tab._on_deposit_changed()
        self.assertTrue(tab._settings_save_timer.isActive())
        tab.export_state()
        self.assertFalse(tab._settings_save_timer.isActive())
        # The store is app_settings.json since 2026-12-17 (QSettings before; roadmap 4-1).
        self.assertEqual(app_settings.get("trading_history/deposit"), "1,234")

    def test_nothing_written_without_a_pending_edit(self):
        tab = self._tab()
        tab.flush_pending_settings()
        self.assertIsNone(app_settings.get("trading_history/deposit"))


# ── review_agy H18 / M12-6: trade edit dialogs ──────────────────────────────
@pytest.mark.ui
class TestTradeDialogs(unittest.TestCase):
    # The sell / buy edit dialog checks went with those dialogs (2026-12-03,
    # docs/ui.md 8.54: trades are read-only); the entry dialog keeps the
    # non-finite check.

    def test_non_finite_amounts_are_rejected(self):
        from ui.dialogs.trade_edit import TradeEntryDialog
        dlg = TradeEntryDialog()
        dlg.ticker_edit.setText("005930")
        dlg.buy_date_edit.setText("2026-01-05")
        dlg.buy_price_edit.setText("1")
        dlg.qty_edit.setText("1")
        dlg.buy_amount_edit.setText("inf")
        with patch("ui.dialogs.trade_edit.QMessageBox.warning") as warn,                 patch("ui.dialogs.trade_edit.TickerValidateThread") as thread:
            dlg.on_save()
        warn.assert_called_once()
        thread.assert_not_called()
        self.assertIsNone(dlg.result_data)


# ── review_agy C2: TradeEntryDialog while the ticker check runs ─────────────
class _Owner(QDialog):
    def __init__(self):
        super().__init__()
        self.tracked = []

    def _track_thread(self, thread, attr=None):
        self.tracked.append(thread)
        return thread


@pytest.mark.ui
class TestTradeEntryValidation(unittest.TestCase):

    def test_escape_is_ignored_and_the_owner_keeps_the_thread(self):
        from ui.dialogs.trade_edit import TradeEntryDialog
        owner = _Owner()
        dlg = TradeEntryDialog(owner)
        dlg.ticker_edit.setText("005930")
        dlg.buy_price_edit.setText("100")
        dlg.qty_edit.setText("1")
        thread = MagicMock()
        with patch("ui.dialogs.trade_edit.TickerValidateThread", return_value=thread):
            dlg.on_save()
        self.assertEqual(owner.tracked, [thread])
        dlg.setResult(QDialog.DialogCode.Accepted)            # a real reject() would set Rejected
        dlg.reject()                                          # Esc while pending
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)
        self.assertIsNotNone(dlg._pending)
        QApplication.restoreOverrideCursor()                  # the test never delivers the reply


# ── review_agy M12-4 / M12-7: history tab numbers ───────────────────────────
@pytest.mark.ui
class TestHistoryNumbers(_TabMixin, unittest.TestCase):

    def test_unpriced_open_lot_adds_no_loss_to_the_total(self):
        tab = self._tab()
        tab._open_data = [dict(lot("a", "005930", "2026-10-01", 2, 100.0), curr_price=0.0),
                          dict(lot("b", "005930", "2026-10-02", 1, 100.0), curr_price=150.0)]
        _m, total_pl, total_buy, total_sell = tab._stock_history_rows("N005930", True)
        self.assertEqual((total_pl, total_buy, total_sell), (50.0, 300.0, 150.0))

# ── review_agy M13: labels ──────────────────────────────────────────────────
@pytest.mark.ui
class TestLabels(unittest.TestCase):

    def test_loading_item_in_english(self):
        from ui.history_table import loading_item
        prev = i18n.language()
        i18n.set_language("en")
        try:
            self.assertEqual(loading_item().text(), "Loading")
        finally:
            i18n.set_language(prev)

    def test_monthly_summary_says_pl_not_realized(self):
        from ui.history_table import _monthly_summary_label
        html = _monthly_summary_label({"pl": 1.0, "buy_date": "2026-11", "trade_count": 1}).text()
        self.assertIn("손익", html)
        self.assertNotIn("실현 손익", html)


if __name__ == "__main__":
    unittest.main()


@pytest.mark.ui
class TestKisAccountThreadCarriesHoldingsComplete(unittest.TestCase):
    """review_codex #4: the balance collector's paging flag must reach the tab."""

    def test_flag_is_forwarded(self):
        from threads.account_threads import KisAccountThread
        for complete in (True, False):
            out = []
            thread = KisAccountThread(None)
            thread.finished.connect(lambda r, e, sink=out: sink.append(r))
            bal = {"deposit": 1000.0, "holdings": [], "holdings_complete": complete}
            with patch("data_fetcher.fetch_account_balance", return_value=bal), \
                 patch("data_fetcher.fetch_cma_balance", return_value=0.0), \
                 patch("data_fetcher.fetch_kis_executions", return_value=[]):
                thread.run()
            self.assertIs(out[0]["holdings_complete"], complete)
