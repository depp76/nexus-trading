"""The auto refresh on the minute, at xx:00 (docs/ui.md 8.178): ui.common.ms_to_next_minute
and MainWindow re-arming its single-shot timer at each tick."""
import pytest
import unittest
from datetime import datetime
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])


class TestMsToNextMinute(unittest.TestCase):
    def test_up_to_the_next_minutes_turn(self):
        from ui.common import MINUTE_TICK_SLACK_MS as SLACK, ms_to_next_minute
        self.assertEqual(ms_to_next_minute(datetime(2026, 12, 16, 9, 41, 15, 250_000)), 44_750 + SLACK)
        self.assertEqual(ms_to_next_minute(datetime(2026, 12, 16, 9, 41, 0)), 60_000 + SLACK)
        # Fired a few ms early (xx:59.995): the minute about to turn, not the one after.
        self.assertEqual(ms_to_next_minute(datetime(2026, 12, 16, 9, 41, 59, 995_000)), 5 + SLACK + 60_000)
        # Started within a second of the turn: the turn after it.
        self.assertEqual(ms_to_next_minute(datetime(2026, 12, 16, 9, 41, 59, 500_000)), 60_500 + SLACK)
        self.assertEqual(ms_to_next_minute(datetime(2026, 12, 16, 9, 41, 58, 900_000)), 1_100 + SLACK)

    def test_lands_on_second_zero(self):
        from datetime import timedelta
        from ui.common import ms_to_next_minute
        for second in range(60):
            now = datetime(2026, 12, 16, 23, 59, second, 123_000)
            at = now + timedelta(milliseconds=ms_to_next_minute(now))
            self.assertEqual((at.second, at.microsecond // 1000 < 100), (0, True), second)
            self.assertEqual(at.minute, 1 if second == 59 else 0)     # past midnight; under 1 s skips a turn


@pytest.mark.ui
class TestMainWindowMinuteTimer(unittest.TestCase):
    def test_tick_rearms_for_the_next_turn_before_running(self):
        import main
        w = main.MainWindow(initial_refresh=False, run_backup=False)
        self.addCleanup(w.close)
        self.assertTrue(w.global_auto_timer.isSingleShot())
        order = []
        with patch.object(main, "ms_to_next_minute", return_value=42_000) as nxt, \
                patch.object(w, "_on_global_auto_timer", side_effect=lambda: order.append(
                    ("tick", w.global_auto_timer.interval()))):
            w._on_auto_timer_fired()
        nxt.assert_called_once()
        self.assertEqual(order, [("tick", 42_000)])          # armed before the tick ran
        self.assertTrue(w.global_auto_timer.isActive())

    def test_a_tick_that_raises_keeps_the_timer_armed(self):
        import main
        w = main.MainWindow(initial_refresh=False, run_backup=False)
        self.addCleanup(w.close)
        w.global_auto_timer.stop()
        with patch.object(w, "_on_global_auto_timer", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                w._on_auto_timer_fired()
        self.assertTrue(w.global_auto_timer.isActive())


@pytest.mark.ui
class TestLastSyncLabel(unittest.TestCase):
    """docs/ui.md 8.179: the header's last-update time to the minute."""

    def test_hours_and_minutes_only(self):
        import main
        w = main.MainWindow(initial_refresh=False, run_backup=False)
        self.addCleanup(w.close)
        at = datetime(2026, 12, 16, 9, 41, 7)
        with patch.object(main, "datetime") as dt:
            dt.now.return_value = at
            w._on_sync_time("")
        self.assertEqual(w.update_time_label.text(), "최근 갱신 09:41")
        state = w.export_state()
        w.update_time_label.setText("")
        w.import_state({**state, "last_sync_at": datetime(2026, 12, 16, 10, 5, 59)})
        self.assertEqual(w.update_time_label.text(), "최근 갱신 10:05")


@pytest.mark.ui
class TestRefreshStatusStaysPut(unittest.TestCase):
    """docs/ui.md 8.180: the DART label has a fixed width, so the refresh time
    and progress line left of it do not move with DART's state."""

    def test_every_dart_text_fits_the_fixed_width(self):
        from ui.dart_sync_thread import DartAutoSync, label_samples
        sync = DartAutoSync(enabled=True)
        width = sync.label.width()
        self.assertEqual(sync.label.minimumWidth(), sync.label.maximumWidth())
        fm = sync.label.fontMetrics()
        for text in label_samples() + ("DART 수집 중 8건", "DART 초기 수집 7%", "DART 01-02 09:05"):
            self.assertLessEqual(fm.horizontalAdvance(text), width, text)
        sync.stop()

    def test_refresh_time_does_not_move_with_dart_text(self):
        import main
        w = main.MainWindow(initial_refresh=False, run_backup=False)
        self.addCleanup(w.close)
        w.global_auto_timer.stop()
        w.dart_sync.stop()
        w.resize(1600, 900)
        w.show()

        def x():
            app.processEvents()
            return w.update_time_label.mapTo(w, w.update_time_label.rect().topLeft()).x()
        spots = set()
        for text in ("", "DART 대기", "DART 12-15 18:05", "DART 수집 중 8건", "DART 수집 중 12,345건",
                     "DART 초기 수집 45%", "DART 한도 소진"):
            w.dart_sync.label.setText(text)
            spots.add(x())
        self.assertEqual(len(spots), 1, spots)
