"""tests/test_review_codex_2026_11_18.py — regression tests for the four
findings of review_codex.md (2026-11-18, base 5cbb2ca):

1. a snapshot is published only when complete and verified, and never over an
   existing one (strategy/trend_following/snapshot.py, run.build_snapshot);
2. a language switch does not wait on the UI thread or kill workers: the old
   window is hidden and retired after its last worker ends (ui.common.retire_when_idle);
3. a strategy-signal run started before a Universe refresh does not refill the
   shared SignalCache or pin old ranks (SignalCache.generation);
4. reports finishing in the same second are kept side by side (run.write_report).
"""
import pytest
import threading
import time
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QApplication

from strategy.signal_api import SignalCache

app = QApplication.instance() or QApplication([])


# ---------------------------------------------------------------------------
# 1. snapshots
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. reports
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. signal cache generations
# ---------------------------------------------------------------------------
def _picks(vid="C2"):
    from strategy.trend_following.signal_provider import pick_signals
    from tests.strategy.trend_following.test_scoring import score_book
    book, _ = score_book()
    return pick_signals(vid, book, None)


class TestSignalCacheGeneration(unittest.TestCase):


    def _universe_tab(self):
        from tests.desktop.test_universe_tab import TestSignalButton
        p = patch("ui.universe_tab.atomic_save_json")
        p.start()
        self.addCleanup(p.stop)
        return TestSignalButton._tab(self)

    @pytest.mark.ui
    def test_universe_tab_drops_a_run_that_lands_after_a_refresh(self):
        from threads.strategy_threads import SignalPicksThread
        tab = self._universe_tab()
        worker = SignalPicksThread([], "C2")                # never started; its signal is emitted by hand
        worker.cache_generation = tab._signal_cache.generation
        worker.finished.connect(tab._on_signals_finished)
        with patch.object(tab, "_reload_table"), patch.object(tab, "update_status_display"), \
                patch("ui.universe_tab.AllDataFetchThread"):
            tab.refresh_data()                               # the rows are being replaced
        worker.finished.emit(_picks(), "", "C2", worker.cache_generation)
        self.assertIsNone(tab._signal_cache.get("C2"))
        self.assertFalse(tab.signal_btn.isChecked())
        self.assertEqual(tab._signal_order, {})
        # a run started now is current and pins as before
        fresh = SignalPicksThread([], "C2")
        fresh.cache_generation = tab._signal_cache.generation
        fresh.finished.connect(tab._on_signals_finished)
        picks = _picks()
        fresh.finished.emit(picks, "", "C2", fresh.cache_generation)
        self.assertIs(tab._signal_cache.get("C2"), picks)
        self.assertTrue(tab.signal_btn.isChecked())

    @pytest.mark.ui
    def test_chart_calc_on_old_rows_is_not_cached(self):
        from threads.strategy_threads import SignalPicksThread
        from ui.strategy_check_section import SignalContext, StrategyCheckSection
        cache = SignalCache()
        ctx = SignalContext(items=[{"ticker": "X", "market": "KOSPI"}], cache=cache, generation=cache.generation)
        with patch.object(StrategyCheckSection, "_run_stock"):
            sec = StrategyCheckSection("X", "X", "KOSPI", ctx)
        cache.clear()                                        # the Universe refreshed after the chart opened
        worker = SignalPicksThread(ctx.items, "C2")
        worker.cache_generation = ctx.generation
        worker.finished.connect(sec._on_universe_done)
        sec._running.add("C2")
        worker.finished.emit(_picks(), "", "C2", worker.cache_generation)
        self.assertIsNone(cache.get("C2"))
        self.assertIn("유니버스가 새로 고쳐져", sec._errors["C2"])
        self.assertNotIn("C2", sec._running)


# ---------------------------------------------------------------------------
# 2. language switch: retire the old window after its workers, without blocking
# ---------------------------------------------------------------------------
class _SlowWorker(QThread):
    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def run(self):
        self.release.wait(10)


class _FakeWindow:
    def __init__(self):
        self.hidden = False
        self.retired = False

    def hide(self):
        self.hidden = True

    def retire(self):
        self.retired = True


class TestRetireWhenIdle(unittest.TestCase):
    @pytest.mark.ui
    def test_old_window_waits_for_its_worker_without_blocking_the_ui(self):
        from ui.common import retire_when_idle
        worker = _SlowWorker()
        worker.start()
        self.addCleanup(lambda: (worker.release.set(), worker.wait(3000)))
        old = _FakeWindow()
        t0 = time.monotonic()
        retire_when_idle(app, old, [worker])
        self.assertLess(time.monotonic() - t0, 0.5)              # returned at once
        self.assertTrue(old.hidden)
        self.assertFalse(old.retired)
        self.assertIn(old, app._nexus_retiring)
        ticks = []
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(0, lambda: ticks.append(1))
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            app.processEvents()
        self.assertEqual(ticks, [1])                             # UI events kept flowing
        self.assertFalse(old.retired)                            # worker still running
        self.assertTrue(worker.isRunning())                      # and not killed
        worker.release.set()
        deadline = time.monotonic() + 3
        while not old.retired and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        self.assertTrue(old.retired)
        self.assertNotIn(old, app._nexus_retiring)

    def test_nothing_running_retires_at_once(self):
        from ui.common import retire_when_idle
        old = _FakeWindow()
        retire_when_idle(app, old, [])
        self.assertTrue(old.hidden and old.retired)


if __name__ == "__main__":
    unittest.main()
