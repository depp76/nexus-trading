"""tests/test_stock_ma_axis.py — the MA chart's monthly date axis (docs/ui.md 8.120)."""
import datetime as dt
import unittest

import matplotlib.dates as mdates
from matplotlib.figure import Figure

from ui.dialogs.stock_ma_axis import (
    SHORT_VIEW_DAYS, _month_starts, install_month_axis, labels_px, month_step,
)


def _num(day: str) -> float:
    return mdates.date2num(dt.date.fromisoformat(day))


def _axis(width_in: float, start: str, end: str):
    fig = Figure(figsize=(width_in, 2), dpi=100)
    ax = fig.add_subplot(111)
    ax.plot([_num(start), _num(end)], [0, 1])
    ax.set_xlim(_num(start), _num(end))
    install_month_axis(ax, 9)
    fig.canvas.draw()
    labels = [t.get_text() for t in ax.get_xticklabels() if t.get_text()]
    return ax, labels


class TestMonthAxis(unittest.TestCase):

    def test_month_starts(self):
        months = _month_starts(_num("2025-11-15"), _num("2026-02-01"))
        self.assertEqual(months, [dt.date(2025, 12, 1), dt.date(2026, 1, 1), dt.date(2026, 2, 1)])

    def test_a_year_labels_every_month(self):
        _ax, labels = _axis(10, "2025-12-08", "2026-12-08")
        self.assertEqual(labels, [f"26.{m:02d}" for m in range(1, 13)])          # 8.121: yy.mm on every label

    def test_a_long_view_labels_fewer_months_and_ticks_the_rest(self):
        ax, labels = _axis(8, "2016-12-08", "2026-12-08")
        months = len(_month_starts(_num("2016-12-08"), _num("2026-12-08")))
        self.assertLess(len(labels), months)
        self.assertEqual(len(labels) + len(ax.xaxis.get_minorticklocs()), months)   # every month has a tick
        self.assertIn("26.01", labels)
        self.assertTrue(all(len(t) == 5 and t[2] == "." for t in labels))

    def test_step_fits_the_width(self):
        months = _month_starts(_num("2023-12-01"), _num("2026-12-01"))
        wide = month_step(months, 5000, 9, 100)
        narrow = month_step(months, 600, 9, 100)
        self.assertEqual(wide, 1)
        self.assertGreater(narrow, 1)
        self.assertLessEqual(labels_px([m for m in months if (m.month - 1) % narrow == 0], 9, 100), 600)

    def test_a_short_view_shows_days(self):
        _ax, labels = _axis(10, "2026-11-08", "2026-12-08")
        self.assertLess(30, SHORT_VIEW_DAYS)
        self.assertTrue(labels and all(len(t) == 5 and t[2] == "/" for t in labels))   # not to read as yy.mm
        self.assertIn("12/01", labels)


if __name__ == "__main__":
    unittest.main()
