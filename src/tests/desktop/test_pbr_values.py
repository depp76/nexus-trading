"""tPBR / fPBR (2026-11-30): Naver's BPS and consensus BPS for KR rows, Naver's
ratio for US rows (Yahoo's priceToBook is wrong for ADRs), the 60 s update,
the index rows' summed PBR and the table cells."""
import pytest
import unittest


@pytest.mark.ui
class TestPbrCells(unittest.TestCase):
    def test_format_color_and_index_tooltip(self):
        from PyQt6.QtGui import QColor
        from ui.colors import OK, WARN
        from ui.theme import TEXT
        from ui.universe_columns import COL_TPBR, COL_FPBR
        from ui.universe_table import StockTable
        table = StockTable()
        table.setRowCount(4)
        for row, val in enumerate((0.85, 2.5, 46.48, -581.47)):
            table._set_pbr_cells(row, {"trailing_pbr": val, "forward_pbr": None})
        self.assertEqual([table.item(r, COL_TPBR).text() for r in range(4)], ["0.85", "2.50", "46.5", "-581"])
        self.assertEqual([table.item(r, COL_TPBR).foreground().color() for r in range(4)],
                         [QColor(OK), QColor(TEXT), QColor(WARN), QColor(WARN)])
        self.assertEqual(table.item(0, COL_FPBR).text(), "-")
        table._set_pbr_cells(0, {"is_index": True, "trailing_pbr": 1.2, "forward_pbr": 1.1,
                                 "pbr_basis": {"market": "NASDAQ 100", "n": 148, "fn": 0}})
        self.assertIn("148", table.item(0, COL_TPBR).toolTip())
        self.assertIn("NASDAQ 100 148종목", table.item(0, COL_TPBR).toolTip())


if __name__ == "__main__":
    unittest.main()
