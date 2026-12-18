"""tests/test_dashboard_indicators.py — the Dashboard indicators of docs/ui.md
8.110: institutional flows, index PBRs, the KR 3Y yield, the dollar index and
the S&P 500 equal-weight gap, and the routing of their Yahoo symbols."""
import pytest
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication


app = QApplication.instance() or QApplication([])

PULSE = {"rise": 700, "steady": 30, "fall": 170, "upper": 0, "lower": 0, "ratio": 700 / 900,
         "bizdate": "2026-12-08", "foreign": -10050, "foreign_5d": -9306,
         "institutional": 3083, "institutional_5d": 1500}
ROWS = [
    {"ticker": "^KS11", "price": 2612.35, "changes": {"1d": 0.83}, "pulse": PULSE,
     "trailing_pbr": 0.954, "forward_pbr": 0.881, "pbr_basis": {"market": "KOSPI", "n": 180, "fn": 150}},
    {"ticker": "^GSPC", "price": 7222.54, "changes": {"1d": 0.8}},
    {"ticker": "^SPXEW", "price": 8802.84, "changes": {"1d": -0.2}},
    {"ticker": "DX-Y.NYB", "price": 104.68, "changes": {"1d": 0.04}, "change_mode": "pct"},
    {"ticker": "KR3YT", "price": 3.683, "changes": {"1d": -1.9}, "change_mode": "bp", "currency": "%"},
]


@pytest.mark.ui
class TestDashboardTooltips(unittest.TestCase):

    def setUp(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        self.tab = DashboardTab()

    def test_tooltips(self):
        self.tab.set_index_rows(ROWS)
        cells = self.tab._market_cells
        self.assertIn("tPBR 0.95", cells["^KS11"][0].toolTip())
        self.assertIn("동일가중 격차 -1.00%p", cells["^GSPC"][0].toolTip())
        # 8.114: the institutions in their own cell (the foreign cell's tooltip in 8.110).
        inst = self.tab._market.cells["institutional"][0]
        self.assertIn("+3,083", inst.text())
        self.assertIn("5일 합계 +1,500억", inst.toolTip())
        self.assertNotIn("+3,083", self.tab._market.cells["foreign"][0].toolTip())
        self.assertEqual(cells["KR3YT"][0].text(), "3.68%")
        self.assertEqual(cells["DX-Y.NYB"][0].text(), "104.68")


@pytest.mark.ui
class TestUniverseHandsThePbr(unittest.TestCase):

    def test_index_rows_carry_the_pbr(self):
        from ui.universe_tab import UniverseTab
        with patch("ui.universe_tab.safe_load_json", side_effect=lambda _p, default=None: default), \
                patch("ui.universe_tab.atomic_save_json"):
            tab = UniverseTab()
        tab.all_data = [{"ticker": "^KS11", "is_index": True, "price": 1.0, "changes": {},
                         "trailing_pbr": 0.95, "forward_pbr": 0.88, "pbr_basis": {"n": 3, "fn": 2}}]
        row = tab.index_rows()[0]
        self.assertEqual((row["trailing_pbr"], row["forward_pbr"], row["pbr_basis"]), (0.95, 0.88, {"n": 3, "fn": 2}))


if __name__ == "__main__":
    unittest.main()
