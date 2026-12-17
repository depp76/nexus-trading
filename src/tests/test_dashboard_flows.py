"""tests/test_dashboard_flows.py — the Dashboard's Korea strip of docs/ui.md
8.114: institutional, KOSPI 200 futures and program trading cells beside the
foreign flows, and the US indices on their own strip."""
import pytest
import unittest

from PyQt6.QtWidgets import QApplication

from portfolio.dashboard_calc import futures_tip, program_tip
from ui.colors import LOSS, PROFIT

app = QApplication.instance() or QApplication([])

FUT = {"bizdate": "2026-12-08", "foreign": -6238, "foreign_5d": 10565, "institutional": 5940,
       "institutional_5d": None, "personal": 363, "personal_5d": 906}
KS = {"rise": 724, "steady": 28, "fall": 158, "upper": 1, "lower": 0, "ratio": 724 / 910,
      "bizdate": "2026-12-08", "foreign": -10376, "foreign_5d": -9306, "institutional": 2962,
      "institutional_5d": 1500, "program": -1928, "program_arb": -413, "program_nonarb": -1514,
      "futures": FUT}
KQ = {"rise": 400, "steady": 50, "fall": 550, "upper": 0, "lower": 0, "ratio": 0.4,
      "bizdate": "2026-12-08", "foreign": -932, "foreign_5d": None, "institutional": 876,
      "institutional_5d": None, "program": -757, "program_arb": 4, "program_nonarb": -762}
ROWS = [{"ticker": "^KS11", "price": 5223.94, "changes": {"1d": 1.0}, "pulse": KS},
        {"ticker": "^KQ11", "price": 1100.0, "changes": {"1d": 0.5}, "pulse": KQ}]


class TestCalc(unittest.TestCase):

    def test_futures_tip(self):
        tip = futures_tip(FUT)
        self.assertIn("외국인 2026-12-08 -6,238억 · 5일 합계 +10,565억", tip)
        self.assertIn("기관 2026-12-08 +5,940억 · 5일 합계 -억", tip)       # one session missing
        self.assertIn("개인 2026-12-08 +363억", tip)
        self.assertEqual(futures_tip(None), "")

    def test_program_tip(self):
        self.assertEqual(program_tip(KS), "2026-12-08 차익 -413억 · 비차익 -1,514억 · 합계 -1,928억")
        self.assertEqual(program_tip(None), "")


@pytest.mark.ui
class TestStrip(unittest.TestCase):

    def setUp(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        self.tab = DashboardTab()

    def _cell(self, key):
        return self.tab._market.cells[key][0]

    def test_cells_and_tooltips(self):
        self.tab.set_index_rows(ROWS)
        inst = self._cell("institutional")
        self.assertIn(f'color:{PROFIT}">+2,962', inst.text())
        self.assertIn(f'color:{PROFIT}">+876', inst.text())
        self.assertIn("기관 현물", inst.toolTip())
        fut = self._cell("futures")
        self.assertIn(f'color:{LOSS}">-6,238', fut.text())                # foreign first
        self.assertIn(f'color:{PROFIT}">+5,940', fut.text())              # then institutions
        self.assertIn("KOSPI 200", fut.toolTip())
        self.assertIn("개인 2026-12-08 +363억", fut.toolTip())
        self.assertIn("롤오버", fut.toolTip())
        prog = self._cell("program")
        self.assertIn(f'color:{LOSS}">-1,928', prog.text())
        self.assertIn(f'color:{LOSS}">-757', prog.text())
        self.assertIn("KOSDAQ 2026-12-08 차익 +4억", prog.toolTip())

    def test_without_data_dashes(self):
        self.tab.set_index_rows([{"ticker": "^KS11", "price": 5223.94, "changes": {"1d": 1.0},
                                  "pulse": {k: v for k, v in KS.items() if k != "futures"}}])
        fut = self._cell("futures")
        self.assertNotIn("6,238", fut.text())
        self.assertIn("-", fut.text())
        self.assertNotIn("롤오버", fut.toolTip())
        self.tab.set_index_rows([])
        for key in ("institutional", "program"):
            self.assertNotIn("억", self._cell(key).text())

    def test_us_strip_opens_the_universe(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        tabs = []
        self.tab.open_tab_requested.connect(tabs.append)
        QTest.mouseClick(self.tab._us, Qt.MouseButton.LeftButton)
        self.assertEqual(tabs, ["universe"])
        self.assertIs(self.tab._strip_of("^SOX"), self.tab._us)
        self.assertIs(self.tab._strip_of("VKOSPI"), self.tab._market)


if __name__ == "__main__":
    unittest.main()
