"""Trading Universe's Beta column (docs/ui.md 8.166): data.indicators.market_beta,
data.market.attach_betas and its two callers, and the StockTable cell / range filter."""
import pytest
import unittest

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])


class TestBetaPerMarket(unittest.TestCase):
    """A name in NASDAQ 100 and S&P500 is one row: switching its market switches
    the beta to that market's index (code review/codex.md 2026-12-15 #1)."""

    @staticmethod
    def _rows():
        nasdaq = {"ticker": "AAPL", "name": "Apple", "market": "NASDAQ 100", "price": 1.0, "changes": {},
                  "beta": 0.8, "beta_n": 252, "betas": {"NASDAQ 100": [0.8, 252]}}
        sp = {"ticker": "AAPL", "name": "Apple", "market": "S&P500", "price": 1.0, "changes": {},
              "beta": 1.4, "beta_n": 223, "betas": {"S&P500": [1.4, 223]}}
        return nasdaq, sp


    @pytest.mark.ui
    def test_switching_off_nasdaq_shows_the_sp500_beta(self):
        from types import SimpleNamespace
        from services.universe import _merge_market_rows
        from ui.universe_columns import COL_BETA
        from ui.universe_tab import UniverseTab
        from ui.universe_table import StockTable
        from ui.universe_views import matches
        nasdaq, sp = self._rows()
        all_data = []
        _merge_market_rows(all_data, {"NASDAQ 100": [nasdaq], "S&P500": [sp]}, ["NASDAQ 100", "S&P500"])
        self.assertEqual(len(all_data), 1)
        self.assertEqual((all_data[0]["beta"], all_data[0]["betas"]["S&P500"]), (0.8, [1.4, 223]))
        tab = SimpleNamespace(_markets={"S&P500"}, _added_tickers=lambda: set())
        rows = UniverseTab._rows_for_markets(tab, all_data)
        self.assertEqual((rows[0]["market"], rows[0]["beta"], rows[0]["beta_n"]), ("S&P500", 1.4, 223))
        table = StockTable()
        table.load_data(rows)
        cell = table.item(0, COL_BETA)
        self.assertEqual(cell.text(), "1.40")
        self.assertIn("S&P 500", cell.toolTip())
        self.assertIn("223", cell.toolTip())
        state = {"market": "ALL", "status": "", "search": "", "ranges": {"beta": [1.0, None]}}
        self.assertTrue(matches(table.row_values(0), state))
        # And back: NASDAQ 100 on, S&P500 off.
        tab._markets = {"NASDAQ 100"}
        rows = UniverseTab._rows_for_markets(tab, rows)
        self.assertEqual((rows[0]["beta"], rows[0]["beta_n"]), (0.8, 252))


@pytest.mark.ui
class TestBetaCell(unittest.TestCase):
    def test_text_tooltip_and_empty_cells(self):
        from ui.universe_columns import COL_BETA
        from ui.universe_table import StockTable
        table = StockTable()
        table.setRowCount(3)
        table._set_beta_cell(0, {"market": "KOSPI", "beta": 1.234, "beta_n": 252})
        table._set_beta_cell(1, {"market": "KOSPI", "beta": None})
        table._set_beta_cell(2, {"market": "Index", "is_index": True, "beta": 1.0})
        self.assertEqual(table.item(0, COL_BETA).text(), "1.23")
        self.assertIn("KOSPI", table.item(0, COL_BETA).toolTip())
        self.assertIn("252", table.item(0, COL_BETA).toolTip())
        self.assertEqual([table.item(r, COL_BETA).text() for r in (1, 2)], ["-", "-"])

    def test_range_filter_reads_the_cell(self):
        from ui.universe_table import StockTable
        from ui.universe_views import matches
        table = StockTable()
        table.load_data([
            {"ticker": "A", "name": "A", "market": "KOSPI", "price": 1.0, "changes": {}, "beta": 1.4, "beta_n": 252},
            {"ticker": "B", "name": "B", "market": "KOSPI", "price": 1.0, "changes": {}, "beta": 0.6, "beta_n": 252},
            {"ticker": "C", "name": "C", "market": "KOSPI", "price": 1.0, "changes": {}},
        ])
        state = {"market": "ALL", "status": "", "search": "", "ranges": {"beta": [1.0, None]}}
        kept = sorted(v["ticker"] for v in table.all_row_values() if matches(v, state))
        self.assertEqual(kept, ["A"])


if __name__ == "__main__":
    unittest.main()
