"""tests/test_perf_2026_12_13_tick.py -- the 60-second tick's UI-thread cost
(review fable 2026-12-13, docs/ui.md 8.160): the Dashboard's charts and the
Universe table's changed rows are not drawn while another tab is in front."""
import pytest
import copy
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QTabWidget, QWidget

from tests.test_dashboard import _result

# Every test here builds Qt widgets (TESTING.md 1: `-m "not ui"` leaves them out).
pytestmark = pytest.mark.ui

app = QApplication.instance() or QApplication([])


class TestDashboardChartsBehindAnotherTab(unittest.TestCase):

    def setUp(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        self.tabs = QTabWidget()
        self.addCleanup(self.tabs.deleteLater)
        self.dash = DashboardTab()
        self.tabs.addTab(self.dash, "Dashboard")
        self.tabs.addTab(QWidget(), "Other")
        self.tabs.show()
        app.processEvents()

    def test_a_result_behind_another_tab_is_drawn_when_the_tab_shows(self):
        self.tabs.setCurrentIndex(1)
        app.processEvents()
        drawn = self.dash._asset_chart.draw_count
        self.dash.set_asset_result(_result())
        self.assertEqual(self.dash._asset_chart.draw_count, drawn)          # nothing drawn behind
        self.tabs.setCurrentIndex(0)
        app.processEvents()
        self.assertEqual(self.dash._asset_chart.draw_count, drawn + 1)      # caught up on show
        self.assertFalse(self.dash._charts_stale)

    def test_a_result_in_front_is_drawn_at_once(self):
        drawn = self.dash._asset_chart.draw_count
        self.dash.set_asset_result(_result())
        self.assertEqual(self.dash._asset_chart.draw_count, drawn + 1)


def _stock(i):
    return {"ticker": f"{i:06d}", "name": f"name{i}", "market": "KOSPI", "price": 1000.0 + i,
            "market_cap": 1e11, "changes": {"1d": 1.0}, "change_mode": "pct"}


class TestUniverseRowsBehindAnotherTab(unittest.TestCase):

    def setUp(self):
        import ui.universe_tab as ut
        with patch("ui.universe_tab.safe_load_json", side_effect=lambda _p, default=None: default), \
                patch.object(ut.UniverseTab, "refresh_data"):
            self.tab = ut.UniverseTab()
        self.tabs = QTabWidget()
        self.addCleanup(self.tabs.deleteLater)
        self.tabs.addTab(self.tab, "Universe")
        self.tabs.addTab(QWidget(), "Other")
        self.tabs.show()
        self.tab.all_data = [_stock(i) for i in range(3)]
        self.tab._reload_table()
        app.processEvents()

    def _price_text(self, ticker):
        from ui.universe_columns import COL_PRICE
        row = self.tab.table._ticker_to_row()[ticker]
        return self.tab.table.item(row, COL_PRICE).text()

    def _tick(self):
        upd = copy.deepcopy(self.tab.all_data)
        upd[1]["price"] = 5555.0
        with patch("ui.universe_tab.stale_sender", return_value=False):
            self.tab._on_universe_lightweight_loaded(upd)

    def test_a_tick_behind_another_tab_is_drawn_when_the_tab_shows(self):
        before = self._price_text("000001")
        self.tabs.setCurrentIndex(1)
        app.processEvents()
        self._tick()
        self.assertEqual(self.tab.all_data[1]["price"], 5555.0)             # the data moved on
        self.assertEqual(self._price_text("000001"), before)                # the table waits
        self.assertEqual(self.tab._pending_rows, {1})
        self.tabs.setCurrentIndex(0)
        app.processEvents()
        self.assertIn("5,555", self._price_text("000001"))
        self.assertEqual(self.tab._pending_rows, set())

    def test_a_tick_in_front_is_drawn_at_once(self):
        self._tick()
        self.assertIn("5,555", self._price_text("000001"))
        self.assertEqual(self.tab._pending_rows, set())


if __name__ == "__main__":
    unittest.main()
