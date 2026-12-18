"""docs/ui.md 8.133: the NASDAQ 100 market is the index's own constituents."""
import pytest
import unittest

from PyQt6.QtWidgets import QApplication


_app = QApplication.instance() or QApplication([])


class TestIndexRows(unittest.TestCase):
    @pytest.mark.ui
    def test_the_members_value_ndx_not_the_composite(self):
        from services.index_valuation import MIN_MEMBERS, apply_index_valuation
        rows = [{"ticker": f"S{i}", "name": f"S{i}", "market": "NASDAQ 100", "currency": "$", "usd_price": 100.0,
                 "cap_price": 100.0, "market_cap": 1000.0, "eps_trailing": 5.0, "bps_trailing": 20.0}
                for i in range(MIN_MEMBERS)]
        ndx, composite = {"ticker": "^NDX", "is_index": True}, {"ticker": "^IXIC", "is_index": True}
        apply_index_valuation([composite, ndx] + rows)
        self.assertEqual((ndx["trailing_per"], ndx["trailing_pbr"]), (20.0, 5.0))
        self.assertNotIn("trailing_per", composite)


    @pytest.mark.ui
    def test_an_empty_us_forward_pbr_says_why(self):
        from ui.universe_columns import COL_FPBR
        from ui.universe_table import StockTable
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.setRowCount(4)
        for i, item in enumerate(({"currency": "$"}, {"is_index": True, "pbr_basis": {"market": "S&P500"}},
                                  {"currency": "₩"}, {"is_index": True, "currency": "$"})):
            table._set_pbr_cells(i, item)
        self.assertEqual(["추정 BPS" in table.item(i, COL_FPBR).toolTip() for i in range(4)],
                         [True, True, False, False])


if __name__ == "__main__":
    unittest.main()
