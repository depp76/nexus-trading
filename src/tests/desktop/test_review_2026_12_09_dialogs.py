"""tests/test_review_2026_12_09_dialogs.py -- regressions for the 2026-12-09
dialog fixes: the app-wide exception hooks (main.py), the AI report's HTML
escaping, the MA chart's wheel-zoom floor and index price decimals, the signal
condition bounds' text, the cash check's unticked rows, the bond Y-zoom
without data and the DART read parked past its dialog. Synthetic data only."""
import pytest
import logging
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

import polars as pl
from PyQt6.QtCore import QCoreApplication, Qt
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

app = QApplication.instance() or QApplication([])

from tests.desktop.test_stock_ma_dialog import _df, _Ev  # noqa: E402
from ui.dialogs.stock_ma import StockMaDialog  # noqa: E402


def _pump(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


class TestExceptionHooks(unittest.TestCase):
    """1. An exception escaping a slot is logged to app.log and the app keeps
    running (PyQt6 aborts with the default hook)."""

    def setUp(self):
        import main
        self.main = main
        self.addCleanup(setattr, sys, "excepthook", sys.excepthook)
        self.addCleanup(setattr, threading, "excepthook", threading.excepthook)

    @staticmethod
    def _raised(exc):
        try:
            raise exc
        except BaseException as e:  # noqa: BLE001 -- the test builds the triple
            return type(e), e, e.__traceback__

    def test_install_sets_both_hooks(self):
        self.main.install_exception_hooks()
        self.assertIs(sys.excepthook, self.main._log_unhandled_exception)
        self.assertIs(threading.excepthook, self.main._log_thread_exception)

    def test_slot_exception_is_logged_with_traceback_not_reraised(self):
        with patch.object(sys, "__excepthook__") as default, \
                self.assertLogs("main", level=logging.CRITICAL) as logs:
            self.main._log_unhandled_exception(*self._raised(ValueError("boom in a slot")))
        default.assert_not_called()                          # the default hook would abort under PyQt6
        record = logs.records[0]
        self.assertEqual(record.levelno, logging.CRITICAL)
        self.assertIs(record.exc_info[0], ValueError)
        self.assertIn("boom in a slot", logs.output[0])
        self.assertIn("Traceback", logs.output[0])

    def test_keyboard_interrupt_goes_to_the_default_hook(self):
        triple = self._raised(KeyboardInterrupt())
        with patch.object(sys, "__excepthook__") as default:
            self.main._log_unhandled_exception(*triple)
        default.assert_called_once_with(*triple)

    def test_worker_thread_exception_is_logged(self):
        exc_type, exc, tb = self._raised(RuntimeError("worker died"))
        args = types.SimpleNamespace(exc_type=exc_type, exc_value=exc, exc_traceback=tb,
                                     thread=types.SimpleNamespace(name="w1"))
        with self.assertLogs("main", level=logging.CRITICAL) as logs:
            self.main._log_thread_exception(args)
        self.assertIn("w1", logs.output[0])
        self.assertIn("worker died", logs.output[0])

    def test_real_thread_reaches_the_thread_hook(self):
        self.main.install_exception_hooks()

        def work():
            raise RuntimeError("from a real thread")
        with self.assertLogs("main", level=logging.CRITICAL) as logs:
            t = threading.Thread(target=work, name="real-worker")
            t.start()
            t.join(5)
        self.assertIn("from a real thread", logs.output[0])


class TestStockReportHtml(unittest.TestCase):
    """2. Gemini's text is escaped before the markdown-ish substitutions."""

    def test_angle_brackets_survive(self):
        from ui.dialogs.stock_report import report_html
        out = report_html("**밸류**: PER<10 이고 ROE>15% 인 종목\n다음 줄 & 끝")
        self.assertEqual(out, "<b>밸류</b>: PER&lt;10 이고 ROE&gt;15% 인 종목<br>다음 줄 &amp; 끝")

    @pytest.mark.ui
    def test_shown_text_keeps_the_comparison(self):
        from PyQt6.QtWidgets import QTextEdit
        from ui.dialogs.stock_report import report_html
        edit = QTextEdit()
        edit.setHtml(report_html("PER<10 ... ROE>15%"))
        self.assertEqual(edit.toPlainText(), "PER<10 ... ROE>15%")


@pytest.mark.ui
class TestWheelZoomFloor(unittest.TestCase):
    """3. Wheel zoom stops at a few bars and follows event.step."""

    def _ev(self, d, button, step=None):
        ax = d._panel_axes["price"]
        lo, hi = ax.get_xlim()
        ev = _Ev(ax, (lo + hi) / 2, button=button)
        if step is not None:
            ev.step = step
        return ev

    def test_many_zoom_in_steps_keep_bars_in_view_and_draw(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", _df())
        self.addCleanup(d.close)
        d._apply_period("1Y")
        for _ in range(200):
            d._on_scroll(self._ev(d, "up", step=1))
        lo, hi = d._panel_axes["price"].get_xlim()
        self.assertGreaterEqual(hi - lo, d._min_view_width() * (1 - 1e-9))
        self.assertGreaterEqual(int(d._visible_mask().sum()), 5)
        d._canvas.draw()                                   # used to fail on every draw

    def test_step_scales_the_factor(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", _df())
        self.addCleanup(d.close)
        d._apply_period("1Y")
        lo, hi = d._panel_axes["price"].get_xlim()
        d._on_scroll(self._ev(d, "up", step=2))
        lo2, hi2 = d._panel_axes["price"].get_xlim()
        self.assertAlmostEqual((hi2 - lo2) / (hi - lo), 1.15 ** -2, places=6)
        d._on_scroll(self._ev(d, "down", step=-0.5))       # a fraction of a notch
        lo3, hi3 = d._panel_axes["price"].get_xlim()
        self.assertAlmostEqual((hi3 - lo3) / (hi2 - lo2), 1.15 ** 0.5, places=6)

    def test_button_only_event_still_zooms(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", _df())
        self.addCleanup(d.close)
        d._apply_period("1Y")
        lo, hi = d._panel_axes["price"].get_xlim()
        d._on_scroll(self._ev(d, "up"))                     # no step attribute
        lo2, hi2 = d._panel_axes["price"].get_xlim()
        self.assertAlmostEqual((hi2 - lo2) / (hi - lo), 1 / 1.15, places=6)

    def test_short_history_floor_is_the_whole_range(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", _df(n=3), change_mode="bp")
        self.addCleanup(d.close)
        self.assertLessEqual(d._min_view_width(), d._x_hi - d._x_lo)


def _scaled(level):
    df = _df(volume=False)
    k = level / float(df["Close"][-1])
    return df.with_columns(pl.col("Close") * k)


@pytest.mark.ui
class TestIndexPriceDecimals(unittest.TestCase):
    """4. An index below 1,000 (the dollar index) keeps two decimals."""

    def test_dollar_index_has_decimals(self):
        d = StockMaDialog("DX-Y.NYB", "DXY", "Index", _scaled(95.165))
        self.addCleanup(d.close)
        self.assertEqual(d._fmt_price(95.165), "95.17")

    def test_kospi_stays_whole(self):
        d = StockMaDialog("KS11", "KOSPI", "Index", _scaled(2534.6))
        self.addCleanup(d.close)
        self.assertEqual(d._fmt_price(2534.6), "2,535")

    def test_kr_stock_unchanged(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", _scaled(95.165))
        self.addCleanup(d.close)
        self.assertEqual(d._fmt_price(95.165), "95")


@pytest.mark.ui
class TestSignalBoundText(unittest.TestCase):
    """5. Saved bounds are written back without scientific notation and
    read back unchanged."""

    def test_round_trip(self):
        from PyQt6.QtWidgets import QLineEdit
        from ui.dialogs.signal_conditions import format_bound, parse_bound
        self.assertEqual(format_bound(1234567), "1,234,567")
        self.assertEqual(format_bound(12.0), "12")
        self.assertEqual(format_bound(-3.5), "-3.5")
        for v in (1234567.0, 0.1, 1234567.25, 1e-7, 2.5e15, -0.0004, 123456789012.0):
            e = QLineEdit(format_bound(v))
            self.assertNotIn("e", e.text().lower())
            self.assertEqual(parse_bound(e, mark=False), (v, True))

    def test_dialog_prefill_saves_the_same_value(self):
        from ui.dialogs import SignalConditionsDialog
        dlg = SignalConditionsDialog({"tper": [12, 1234567]})
        self.assertEqual(dlg._edits["tper"][1].text(), "1,234,567")
        out, ok = dlg.values(mark=False)
        self.assertTrue(ok)
        self.assertEqual(out["tper"], [12.0, 1234567.0])


@pytest.mark.ui
class TestCashCheckLeft(unittest.TestCase):
    """6. An unticked row identical to a ticked one is still left over."""

    def test_identical_rows(self):
        from ui.dialogs.cash_check import CashCheckDialog
        row = {"date": "2026-12-02", "kind": "deposit", "amount": 1_000_000.0, "name": "", "memo": ""}
        dlg = CashCheckDialog([row, dict(row), {**row, "amount": 5.0}])
        dlg.table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(len(dlg.chosen()), 2)
        self.assertEqual(dlg.left(), [row])
        self.assertEqual(len(dlg.chosen()) + len(dlg.left()), 3)


@pytest.mark.ui
class TestBondZoomWithoutData(unittest.TestCase):
    """7. No Y-zoom buttons without data; a call to _zoom_y does not raise;
    a load with no frame never opens the dialog."""

    @staticmethod
    def _zoom_buttons(d):
        return [b for b in d.findChildren(QPushButton) if b.text() in ("Y 확대", "Y 축소")]

    def test_no_buttons_without_data(self):
        d = StockMaDialog("KR3YT", "KR 3Y", "Index", None, change_mode="bp")
        self.addCleanup(d.close)
        self.assertEqual(self._zoom_buttons(d), [])
        d._zoom_y_in()                                      # KeyError 'price' before
        d._zoom_y_out()

    def test_buttons_with_data(self):
        d = StockMaDialog("KR3YT", "KR 3Y", "Index", _df(volume=False), change_mode="bp")
        self.addCleanup(d.close)
        self.assertEqual(len(self._zoom_buttons(d)), 2)
        lo, hi = d._panel_axes["price"].get_ylim()
        d._zoom_y_in()
        lo2, hi2 = d._panel_axes["price"].get_ylim()
        self.assertLess(hi2 - lo2, hi - lo)

    def test_launcher_returns_on_no_frame_even_without_error(self):
        from ui.ma_chart import StockMaLauncherMixin

        class _Host(StockMaLauncherMixin, QWidget):
            pass
        host = _Host()
        for error in ("", "timeout"):
            with patch("ui.ma_chart.StockMaDialog") as dlg, patch("ui.ma_chart.QMessageBox.warning") as warn:
                host._on_stock_ma_loaded("KR3YT", "KR 3Y", None, error, [], "Index", "bp")
            dlg.assert_not_called()
            warn.assert_called_once()


@pytest.mark.ui
class TestFinancialsReadParked(unittest.TestCase):
    """8. A DART read still running when its dialog closes is kept referenced
    until it ends."""

    def test_running_read_is_parked_then_pruned(self):
        import ui.dialogs.stock_financials as sf
        from ui.dialogs.stock_financials import StockFinancialsTab
        gate = threading.Event()
        self.addCleanup(gate.set)

        def slow(_code):
            gate.wait(10)
            return None
        with patch("data_fetcher.company_financials", side_effect=slow):
            tab = StockFinancialsTab("005930", "x", "KOSPI")
            tab.ensure_loaded()
            thread = tab._thread
            self.addCleanup(lambda: thread.wait(5000))
            self.assertTrue(_pump(thread.isRunning, 2.0))
            tab.shutdown(wait_ms=20)
            self.assertIn(thread, sf._DETACHED)
            tab.deleteLater()
            del tab
            QCoreApplication.processEvents()
            gate.set()
            self.assertTrue(thread.wait(5000))
        # The next park drops the finished one.
        other = StockFinancialsTab("000660", "y", "KOSPI")
        other.shutdown()
        self.assertNotIn(thread, sf._DETACHED)
        other.deleteLater()

    def test_finished_read_is_not_parked(self):
        import ui.dialogs.stock_financials as sf
        from ui.dialogs.stock_financials import StockFinancialsTab
        with patch("data_fetcher.company_financials", return_value=None):
            tab = StockFinancialsTab("005930", "x", "KOSPI")
            tab.ensure_loaded()
            self.assertTrue(tab._thread.wait(5000))
            tab.shutdown()
        self.assertNotIn(tab._thread, sf._DETACHED)
        tab.deleteLater()


if __name__ == "__main__":
    unittest.main()
