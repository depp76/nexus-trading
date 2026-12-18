"""The US Treasury yield curve on the Dashboard (docs/ui.md 8.171):
data.yield_curve (CSV, comparisons, the ask schedule and the disk cache), its
ride on the US 10Y index row, dashboard_calc.yield_curve and the chart."""
import pytest
import unittest

from PyQt6.QtWidgets import QApplication

from data import yield_curve as yc

app = QApplication.instance() or QApplication([])

_HEAD = 'Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"'


class TestOnTheIndexRow(unittest.TestCase):


    def test_the_universe_hands_it_to_the_dashboard(self):
        from ui.universe_tab import UniverseTab
        self.assertIn("yield_curve", UniverseTab._LW_FIELDS)
        tab = UniverseTab.__new__(UniverseTab)
        tab.all_data = [{"ticker": "^TNX", "is_index": True, "price": 4.1, "yield_curve": {"date": "x"}}]
        self.assertEqual(tab.index_rows()[0]["yield_curve"], {"date": "x"})


def _stored(month=True, year=True, quarters=True):
    tenors = list(yc.LABELS)
    out = {"tenors": tenors, "date": "2026-12-14", "curve": [4.29, 4.39, 4.58, 4.69, 4.72, 4.70, 4.70, 4.76, 4.86,
                                                             5.28, 5.24]}
    out["month_ago"] = {"date": "2026-11-13", "curve": [4.1] * 11} if month else None
    out["year_ago"] = {"date": "2025-12-12", "curve": [3.6, None] + [3.8] * 9} if year else None
    out["months3_ago"] = {"date": "2026-09-14", "curve": [4.3] * 11} if quarters else None
    out["months6_ago"] = {"date": "2026-06-12", "curve": [4.5] * 11} if quarters else None
    return out


@pytest.mark.ui
class TestChartOnTheDashboard(unittest.TestCase):

    def test_set_index_rows_survives_a_damaged_curve(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        dash = DashboardTab()
        self.addCleanup(dash.deleteLater)
        bad = _stored()
        bad["tenors"] = 7
        dash.set_index_rows([{"ticker": "^TNX", "price": 4.86, "changes": {"1d": -2.0}, "change_mode": "bp",
                              "yield_curve": bad},
                             {"ticker": "^GSPC", "price": 6000.0, "changes": {"1d": 0.5}, "change_mode": "pct"}])
        self.assertEqual(dash._us.cells["^TNX"][0].text(), "4.86%")

    def test_the_cell_shows_the_spreads_and_a_click_opens_the_curve(self):
        # docs/ui.md 8.172: the curve cell left of SOX; the curve itself in a window.
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtTest import QTest
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab, _MARKET_ROWS, _PULSE_LABELS
        self.assertEqual(_PULSE_LABELS["curve"], "Yield Curve")      # 8.173
        self.assertEqual(_MARKET_ROWS[1][2][:2], ("curve", "^SOX"))
        dash = DashboardTab()
        self.addCleanup(dash.deleteLater)
        dash.resize(1600, 1000)
        dash.show()
        app.processEvents()
        self.assertEqual(dash._us.cells["curve"][0].text(), "-")
        rows = [{"ticker": "^TNX", "price": 4.86, "changes": {"1d": -2.0}, "change_mode": "bp",
                 "yield_curve": _stored()}]
        dash.set_index_rows(rows)
        value = dash._us.cells["curve"][0]
        self.assertIn("+14", value.text())
        self.assertIn("+47", value.text())
        self.assertIn("2026-12-14", value.toolTip())
        self.assertIsNone(dash._curve_dialog)
        QTest.mouseClick(value, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
        dialog = dash._curve_dialog
        self.assertIsNotNone(dialog)
        self.addCleanup(dialog.close)
        self.assertTrue(dialog.isVisible())
        chart = dialog.chart
        drawn = chart.draw_count
        dash.set_index_rows(rows)                                      # the same curve: not drawn again
        self.assertEqual(chart.draw_count, drawn)
        inverted = _stored()
        inverted["curve"][yc.LABELS.index("10Y")] = 4.5
        dash.set_index_rows([dict(rows[0], yield_curve=inverted)])     # a new curve reaches the open window
        self.assertEqual(chart.draw_count, drawn + 1)
        self.assertIn("-22", dash._us.cells["curve"][0].text())        # 4.50 - 4.72: inverted
        dash.open_yield_curve()
        self.assertIs(dash._curve_dialog, dialog)                      # one window
        self.assertEqual(dialog.chart.canvas.minimumHeight(), 630)    # 150 % of the first window (8.173)

    def test_the_hover_reads_each_line(self):
        from portfolio.dashboard_calc import yield_curve
        from ui.dialogs import YieldCurveDialog
        dialog = YieldCurveDialog()
        self.addCleanup(dialog.deleteLater)
        dialog.set_data(yield_curve([{"ticker": "^TNX", "yield_curve": _stored()}]))
        chart = dialog.chart
        chart.show_hover(yc.LABELS.index("10Y"))
        text = chart.hover_text(yc.LABELS.index("10Y"))
        self.assertIn("4.86%", text)
        self.assertIn("(+76bp)", text)                                 # against the month: 4.10%
        for label, diff in (("3개월 전", "(+56bp)"), ("6개월 전", "(+36bp)"), ("1년 전", "(+106bp)")):
            self.assertIn(label, text)                                 # five curves (8.173)
            self.assertIn(diff, text)
        self.assertFalse(chart._spreads.get_visible())
        chart.show_hover(None)
        self.assertTrue(chart._spreads.get_visible())
        self.assertIn("10Y−2Y +14bp", chart._spreads.get_text())
        self.assertIn("1개월 전 (26.11.13)", text)                       # the dates moved here (8.174)
        dialog.set_data(None)
        self.assertIsNone(chart._ax)                                   # waiting message

    def test_each_curve_is_named_above_its_30y_point(self):
        # docs/ui.md 8.174: no legend; 현재 / 1개월 전 ... over the 30Y, pushed apart.
        from portfolio.dashboard_calc import yield_curve
        from ui.dialogs import YieldCurveDialog
        dialog = YieldCurveDialog()
        self.addCleanup(dialog.close)
        stored = _stored()
        stored["months3_ago"]["curve"] = [4.86] * 11                   # 30Y one bp from the latest
        dialog.set_data(yield_curve([{"ticker": "^TNX", "yield_curve": stored}]))
        dialog.show()
        chart = dialog.chart
        for _ in range(3):
            chart.canvas.draw()
            app.processEvents()
        ax = chart._ax
        self.assertIsNone(ax.get_legend())
        labels = chart.end_labels
        self.assertEqual({k: t.get_text() for k, t in labels.items()},
                         {"now": "현재", "m1": "1개월 전", "m3": "3개월 전", "m6": "6개월 전", "y1": "1년 전"})
        last = len(yc.LABELS) - 1
        self.assertTrue(all(t.xy[0] == last for t in labels.values()))   # on the 30Y
        renderer = chart.canvas.get_renderer()
        boxes = sorted((t.get_window_extent(renderer) for t in labels.values()), key=lambda b: b.y0)
        for low, high in zip(boxes, boxes[1:]):
            self.assertGreaterEqual(high.y0, low.y1 - 1)               # none overlaps the next
        top = ax.get_window_extent().y1
        self.assertLessEqual(boxes[-1].y1, top + 1)                    # all inside the axes


if __name__ == "__main__":
    unittest.main()
