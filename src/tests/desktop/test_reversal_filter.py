"""tests/test_reversal_filter.py -- Livermore's one-day reversal as a 신호 포착
condition (docs/ui.md 8.94, code review/codex.md 2026-12-06)."""
import pytest
import os
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo


from ui import universe_views as uv

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SEOUL, NEW_YORK = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
AFTER_KR_CLOSE = datetime(2026, 12, 4, 20, 30, tzinfo=SEOUL)    # after NXT closes (8.106)


class TestReversalFilter(unittest.TestCase):

    def _row(self, code):
        return {"market": "KOSPI", "status": "", "name": "x", "ticker": "005930", "mode": "pct",
                "values": {"reversal": code}}

    def test_levels(self):
        any_level = {"ranges": {"reversal": [1, None]}}
        low_break = {"ranges": {"reversal": [2, None]}}
        self.assertEqual([uv.matches(self._row(c), any_level) for c in (None, 0, 1, 2)], [False, False, True, True])
        self.assertEqual([uv.matches(self._row(c), low_break) for c in (None, 0, 1, 2)], [False, False, False, True])

    def test_saved_and_described(self):
        self.assertEqual(uv.normalize({"ranges": {"reversal": [2, None]}})["ranges"], {"reversal": [2.0, None]})
        self.assertEqual(uv.describe_ranges({"reversal": [1.0, None]}), "리버모어 반전 · 반전 패턴")
        self.assertEqual(uv.describe_ranges({"reversal": [2.0, None]}), "리버모어 반전 · 전일 저가 이탈까지")

    @pytest.mark.ui
    def test_dialog_picks_a_level(self):
        from PyQt6.QtWidgets import QApplication
        from ui.dialogs.signal_conditions import SignalConditionsDialog
        _app = QApplication.instance() or QApplication([])
        dlg = SignalConditionsDialog({"reversal": [2.0, None], "chg": [1.0, None]})
        self.assertEqual(dlg.conditions(), {"chg": [1.0, None], "reversal": [2.0, None]})
        dlg._choices["reversal"].setCurrentIndex(0)                         # "사용 안 함"
        self.assertEqual(dlg.conditions(), {"chg": [1.0, None]})


if __name__ == "__main__":
    unittest.main()
