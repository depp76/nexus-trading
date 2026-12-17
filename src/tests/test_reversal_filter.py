"""tests/test_reversal_filter.py -- Livermore's one-day reversal as a 신호 포착
condition (docs/ui.md 8.94, code review/codex.md 2026-12-06)."""
import pytest
import os
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

import polars as pl

from data.indicators import reversal_pattern
from ui import universe_views as uv

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SEOUL, NEW_YORK = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
AFTER_KR_CLOSE = datetime(2026, 12, 4, 20, 30, tzinfo=SEOUL)    # after NXT closes (8.106)


def _bars(today, prev=(105.0, 95.0, 100.0, 1_000_000.0), days=(date(2026, 12, 3), date(2026, 12, 4))):
    """Two daily bars: prev and today as (high, low, close, volume)."""
    (hp, lp, cp, vp), (h, lo, c, v) = prev, today
    return pl.DataFrame({"Date": list(days), "Open": [cp, cp], "High": [hp, h], "Low": [lp, lo],
                         "Close": [cp, c], "Volume": [vp, v]})


def _code(today, ticker="005930", now=AFTER_KR_CLOSE, **kw):
    found = reversal_pattern(_bars(today, **kw), ticker, now)
    return None if found is None else found["code"]


class TestReversalPattern(unittest.TestCase):

    def test_the_six_boundary_cases(self):
        # The design's table: prev high 105, low 95, close 100, volume 1.0M.
        self.assertEqual(_code((108, 90, 99, 1_300_000)), 1)
        self.assertEqual(_code((108, 90, 94, 1_300_000)), 2)
        self.assertEqual(_code((108, 90, 95, 1_300_000)), 1)        # equal to the previous low: no break
        self.assertEqual(_code((105, 90, 94, 1_300_000)), 0)        # equal to the previous high
        self.assertEqual(_code((108, 90, 100, 1_300_000)), 0)       # equal to the previous close
        self.assertEqual(_code((108, 90, 94, 1_000_000)), 0)        # volume did not rise

    def test_a_session_still_trading_is_left_out(self):
        intraday = datetime(2026, 12, 4, 11, 0, tzinfo=SEOUL)
        self.assertIsNone(_code((108, 90, 94, 1_300_000), now=intraday))    # one settled bar left
        three = pl.concat([_bars((104, 96, 101, 900_000), days=(date(2026, 12, 1), date(2026, 12, 2)))[:1],
                           _bars((108, 90, 94, 1_300_000))])
        found = reversal_pattern(three, "005930", intraday)
        self.assertEqual((found["date"], found["prev_date"]), ("2026-12-03", "2026-12-01"))
        # The combined KRX + NXT bar moves until NXT closes at 20:00 (code review/gemini.md 2026-12-08 P1).
        self.assertIsNone(_code((108, 90, 94, 1_300_000), now=datetime(2026, 12, 4, 15, 45, tzinfo=SEOUL)))
        self.assertIsNone(_code((108, 90, 94, 1_300_000), now=datetime(2026, 12, 4, 19, 59, tzinfo=SEOUL)))
        self.assertEqual(_code((108, 90, 94, 1_300_000), now=datetime(2026, 12, 4, 20, 10, tzinfo=SEOUL)), 2)

    def test_us_sessions_settle_in_new_york_time(self):
        # 06:30 KST on the 5th is 16:30 ET on the 4th: settled. 23:00 KST on the 4th is 09:00 ET.
        self.assertEqual(_code((108, 90, 94, 1_300_000), "AAPL", datetime(2026, 12, 5, 6, 30, tzinfo=SEOUL)), 2)
        self.assertIsNone(_code((108, 90, 94, 1_300_000), "AAPL", datetime(2026, 12, 4, 23, 0, tzinfo=SEOUL)))

    def test_bars_that_cannot_be_judged(self):
        self.assertIsNone(_code((108, 90, 94, 0)))                           # no volume
        self.assertIsNone(_code((108, 90, float("nan"), 1_300_000)))
        self.assertIsNone(_code((108, 90, 94, 1_300_000), prev=(105, 95, 100, 0)))
        self.assertIsNone(_code((108, 100, 94, 1_300_000)))                  # low above the close
        self.assertIsNone(_code((150, 40, 45, 1_300_000)))                    # KR step beyond the daily limit
        self.assertEqual(_code((150, 40, 45, 1_300_000), "AAPL", datetime(2026, 12, 5, 7, 0, tzinfo=SEOUL)), 2)
        self.assertIsNone(reversal_pattern(pl.DataFrame({"Date": [date(2026, 12, 4)], "Close": [1.0]}), "AAPL"))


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
