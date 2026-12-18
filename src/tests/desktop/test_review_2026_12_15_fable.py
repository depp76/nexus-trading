"""Fable 5.2 review of the changes since 2c746cb (2026-12-15, docs/ui.md 8.176):
the P2 findings fixed, one test or more each."""
import pytest
import unittest

from PyQt6.QtWidgets import QApplication

from data import yield_curve as yc
from data.dart import financials as fin
from data.dart import query
from tests.test_dart import _is_rows
from tests.test_dart_fable_review import CORP, H1, Q1, Q3, STOCK, _Db

app = QApplication.instance() or QApplication([])
ANNUAL = "11011"


class TestYieldCurveScreen(unittest.TestCase):

    def test_spreads_never_read_minus_zero(self):
        # dashboard 3
        from ui.dashboard_charts import _signed_bp
        self.assertEqual([_signed_bp(v) for v in (-0.4, 0.4, 0.0, 13.6, -21.5)], ["0", "0", "0", "+14", "-22"])

    @pytest.mark.ui
    def test_the_axis_shrinks_back_when_the_window_grows(self):
        # dashboard 4: the top stretched for the labels of a small window comes down again.
        from portfolio.dashboard_calc import yield_curve
        from ui.dialogs import YieldCurveDialog
        stored = {"tenors": list(yc.LABELS), "date": "2026-12-14", "curve": [4.6 + i * 0.01 for i in range(11)]}
        for i, f in enumerate(("month_ago", "months3_ago", "months6_ago", "year_ago")):
            stored[f] = {"date": f"2026-0{i + 1}-01", "curve": [4.6 + i * 0.005 + j * 0.01 for j in range(11)]}
        dialog = YieldCurveDialog()
        self.addCleanup(dialog.close)
        dialog.set_data(yield_curve([{"ticker": "^TNX", "yield_curve": stored}]))
        chart = dialog.chart

        def settle(w, h):
            chart.canvas.setMinimumHeight(1)
            dialog.resize(w, h)
            dialog.show()
            for _ in range(12):
                app.processEvents()
                chart.canvas.draw()
            return chart._ax.get_ylim()[1]
        big = settle(1300, 800)
        settle(520, 300)
        self.assertLessEqual(settle(1300, 800), big + 1e-6)

    @pytest.mark.ui
    def test_the_open_window_survives_a_language_switch(self):
        # dashboard 2: closed with the old Dashboard, reopened by the new one.
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        old = DashboardTab()
        self.addCleanup(old.deleteLater)
        old.open_yield_curve()
        state = old.export_state()
        self.assertTrue(state["curve_open"])
        old.close_curve_dialog()
        self.assertFalse(old._curve_dialog.isVisible())
        new = DashboardTab()
        self.addCleanup(new.deleteLater)
        new.import_state(state)
        self.addCleanup(lambda: new._curve_dialog and new._curve_dialog.close())
        self.assertTrue(new._curve_dialog.isVisible())


class TestUniverse(unittest.TestCase):

    @pytest.mark.ui
    def test_ctrl_c_copies_the_bar_cells(self):
        # UI 2: 52W Range and ATR%(20) have no text; their figures are copied.
        from ui.universe_table import StockTable
        from ui.universe_columns import COLUMNS
        t = StockTable()
        self.addCleanup(t.deleteLater)
        t.load_data([{"ticker": "005930", "name": "삼성전자", "market": "KOSPI", "price": 171300.0,
                      "changes": {"1d": -2.2, "52w_low": 50000.0, "52w_high": 340000.0,
                                  "atr": {"rank": 0.9, "low": 1.5, "high": 4.0, "pct": 3.6, "n": 250,
                                          "date": "2026-12-14"}}}])
        t.selectRow(0)
        t._copy_selection_tsv()
        cells = QApplication.clipboard().text().split("\t")
        keys = ["name", "meta"] + [c.key for c in COLUMNS[1:]]
        self.assertEqual(cells[keys.index("atr")], "1.5% / 90% / 4.0%")
        self.assertIn("42%", cells[keys.index("range52w")])

    def test_index_rows_copy_the_curve(self):
        # UI 4: the Dashboard gets its own copy, like pulse / hy_oas.
        from ui.universe_tab import UniverseTab
        tab = UniverseTab.__new__(UniverseTab)
        curve = {"date": "2026-12-14", "curve": [4.0]}
        tab.all_data = [{"ticker": "^TNX", "is_index": True, "price": 4.1, "yield_curve": curve}]
        got = tab.index_rows()[0]["yield_curve"]
        self.assertEqual(got, curve)
        got["curve"].append(1.0)
        self.assertEqual(curve["curve"], [4.0])


class TestDart(_Db):

    def store(self, year, reprt, rev, rcept):
        fin.store_period(self.conn, CORP, year, reprt, "OFS", _is_rows(rev, "1", "1", "", rcept))

    @pytest.mark.ui
    def test_an_erroneous_original_before_its_correction_is_taken_out_live(self):
        # DART 4: the live path drops what the schema 24 rule would drop.
        self.store(2024, Q1, "3,000,000,000", "20240515000001")
        self.store(2024, H1, "3,200,000,000,000", "20240814000002")   # 1000x original
        self.store(2024, H1, "3,200,000,000", "20240820000009")       # corrected a week later
        self.store(2024, Q3, "3,100,000,000", "20241114000003")
        kept = [r[0] for r in self.conn.execute(
            "SELECT DISTINCT rcept_no FROM fin_std WHERE fiscal_q = 2 AND metric = 'revenue'")]
        self.assertEqual(kept, ["20240820000009"])
        self.assertEqual(fin.drop_bracket_suspects(self.conn), [])
        rows = [r for r in query.get_financials(STOCK, as_of="2024-08-15", conn=self.conn, metrics=["revenue"])
                if r["fiscal_q"] == 2]
        self.assertTrue(all(r["value_q"] is None or r["value_q"] < 1e12 for r in rows))


if __name__ == "__main__":
    unittest.main()
