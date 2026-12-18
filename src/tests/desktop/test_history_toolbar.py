"""tests/test_history_toolbar.py — Trading History's one-row toolbar
(user direction 2026-11-16, modelled on Trading Universe; docs/ui.md 8.17):
live search over open and closed rows, three cycle buttons, one shared
button width, and the stock trade history moved to the right-click menu."""
import pytest
import datetime as dt
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

# Every test here builds Qt widgets (TESTING.md 1: `-m "not ui"` leaves them out).
pytestmark = pytest.mark.ui

app = QApplication.instance() or QApplication([])


class TestHistoryToolbar(unittest.TestCase):
    def setUp(self):
        from ui.history_tab import TradingHistoryTab
        self.tab = TradingHistoryTab()
        self.addCleanup(self.tab._settings_save_timer.stop)
        today = dt.date.today()

        def rec(i, company, ticker, closed, days):
            r = {"orig_key": f"k{i}", "company": company, "ticker": ticker, "market": "KOSPI",
                 "buy_date": (today - dt.timedelta(days=days)).isoformat(), "buy_price": 1000.0, "qty": 10.0,
                 "buy_amount": 10000.0, "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0,
                 "curr_price": 1100.0, "wk1": 1.0, "wk2": -2.0, "mth1": 3.0, "curr_pl": 1000.0, "curr_pl_pct": 10.0}
            if closed:
                r.update(sell_date=(today - dt.timedelta(days=max(days - 3, 0))).isoformat(), sell_price=1200.0,
                         sell_qty=10.0, sell_amount=12000.0)
            TradingHistoryTab._compute_pl_fields(r)
            return r

        self.tab._closed_data = [rec(1, "Samsung", "005930", True, 200), rec(2, "Naver", "035420", True, 10)]
        self.tab._open_data = [rec(3, "Samsung", "005930", False, 5), rec(4, "Kakao", "035720", False, 100)]
        self.tab._apply_filter()

    def _companies(self):
        return sorted(rec.get("company") for kind, rec in self.tab._row_data if kind != "monthly")

    def test_show_stock_trades_lists_every_buy_and_sell_of_that_code(self):
        # docs/ui.md 8.52: Total Assets' 종목별 row -> Trading History.
        msgs = []
        self.tab.status_message.connect(msgs.append)
        self.tab.show_stock_trades("005930")
        self.assertEqual(self._companies(), ["Samsung", "Samsung"])          # the closed and the open lot
        self.assertEqual(self.tab._stock_filter, "005930")
        self.assertIn("005930", msgs[-1])
        chip = self.tab._filter_chip                                         # no search box (8.68): the chip clears it
        self.assertFalse(chip.isHidden())
        self.assertIn("005930", chip.text())
        chip.click()
        self.assertEqual(len(self._companies()), 4)
        self.assertTrue(chip.isHidden())
        self.assertFalse(hasattr(self.tab, "_search_edit"))

    def test_filter_matches_open_and_closed_rows_by_name_or_ticker(self):
        tab = self.tab
        tab.set_stock_filter("sams")
        self.assertEqual(self._companies(), ["Samsung", "Samsung"])
        tab.set_stock_filter("035720")
        self.assertEqual(self._companies(), ["Kakao"])
        tab.clear_stock_filter()
        self.assertEqual(len(self._companies()), 4)

    def test_period_and_summary_buttons_are_gone(self):
        """User direction 2026-12-03 (docs/ui.md 8.46): every buy date shows, and
        P/L by stock is Total Assets' 종목별 sub-tab."""
        tab = self.tab
        for attr in ("_period_btn", "_period_filter", "_summary_btn", "_show_holdings_summary"):
            self.assertFalse(hasattr(tab, attr), attr)
        self.assertEqual(len(self._companies()), 4)

    def test_group_and_stale_buttons_cycle(self):
        tab = self.tab
        tab._group_btn.click()
        self.assertEqual((tab._group_btn.text(), tab._group_btn.isChecked(), tab._sort_by_date),
                         ("보기(매수월별)", True, True))
        self.assertTrue(any(kind == "monthly" for kind, _ in tab._row_data))
        tab._group_btn.click()
        self.assertEqual((tab._group_btn.text(), tab._group_btn.isChecked(), tab._sort_by_date),
                         ("보기(매수순)", False, False))
        self.assertEqual((tab._stale_btn.text(), tab._stale_btn.isChecked()), ("시세(30일)", False))
        tab._stale_btn.click()
        self.assertEqual((tab._stale_btn.text(), tab._stale_btn.isChecked(), tab._hide_stale_closed),
                         ("시세(전체)", True, False))

    def test_rows_follow_buy_order_held_or_closed(self):
        """User direction 2026-12-02: newest buy on top whether held or closed
        (the old default put every closed row above the open ones); the same
        buy day lists the later-entered trade (higher DB id) first."""
        tab = self.tab
        order = lambda: [(k, r["company"]) for k, r in tab._row_data if k != "monthly"]   # noqa: E731
        self.assertEqual(order(), [("open", "Samsung"), ("closed", "Naver"), ("open", "Kakao"), ("closed", "Samsung")])
        tab._group_btn.click()                                   # by month: the same order
        self.assertEqual(order(), [("open", "Samsung"), ("closed", "Naver"), ("open", "Kakao"), ("closed", "Samsung")])
        tab._group_btn.click()
        day = tab._open_data[0]["buy_date"]
        tab._closed_data[1].update(buy_date=day, id=7)
        tab._open_data[0]["id"] = 9
        tab._apply_filter()
        self.assertEqual(order()[:2], [("open", "Samsung"), ("closed", "Naver")])
        tab._open_data[0]["id"] = 3
        tab._apply_filter()
        self.assertEqual(order()[:2], [("closed", "Naver"), ("open", "Samsung")])

    def test_every_toolbar_button_has_one_width_that_fits_every_label(self):
        tab = self.tab
        btns = [tab._group_btn, tab._stale_btn,
                tab._fetch_dep_btn, tab._add_trade_btn]
        self.assertEqual(len({b.width() for b in btns}), 1)
        width = btns[0].width()
        for btn in (tab._group_btn, tab._stale_btn):
            for _ in range(4):
                btn.click()
                self.assertEqual(btn.width(), width)
                self.assertGreaterEqual(width, btn.sizeHint().width())

    def test_toolbar_is_one_row_kpis_first_add_trade_last(self):
        # docs/ui.md 8.68: the KPI strip on the left, no search box.
        from ui.common import KpiStrip
        tab = self.tab
        tab.resize(1500, 800)
        tab.show()
        self.addCleanup(tab.close)
        app.processEvents()
        y = lambda w: w.mapTo(tab, w.rect().center()).y()   # noqa: E731
        x = lambda w: w.mapTo(tab, w.rect().topLeft()).x()  # noqa: E731
        strip = tab.findChild(KpiStrip)
        buttons = [tab._group_btn, tab._stale_btn, tab._fetch_dep_btn, tab._add_trade_btn]
        self.assertEqual(len({y(w) for w in buttons}), 1)
        # Top-aligned with the KPI strip (8.69), not centred on it.
        top = lambda w: w.mapTo(tab, w.rect().topLeft()).y()  # noqa: E731
        self.assertEqual({top(w) for w in buttons}, {top(strip)})
        order = [strip] + buttons
        self.assertEqual([x(w) for w in order], sorted(x(w) for w in order))
        self.assertFalse(hasattr(tab, "_open_stocks_combo"))
        self.assertFalse(hasattr(tab, "_reload_btn"))          # 2026-11-18: Universe refresh reloads this tab

    def test_strip_keeps_its_width(self):
        # 8.72: the strip does not stretch over the row, so a filter chip
        # appearing does not change its spacing.
        from ui.common import KpiStrip
        strip = self.tab.findChild(KpiStrip)
        self.tab.resize(1920, 600)
        self.tab.show()
        self.addCleanup(self.tab.close)
        app.processEvents()
        before = strip.width()
        self.tab.set_stock_filter("005930")
        app.processEvents()
        self.assertEqual(strip.width(), before)
        self.assertEqual(before, strip.sizeHint().width())

    def test_cells_stay_put_when_the_values_load(self):
        # docs/ui.md 8.75: each cell reserves a loaded value's width, so "-"
        # turning into figures moves nothing -- History and the Dashboard (8.77).
        from ui.dashboard_tab import DashboardTab
        dash = DashboardTab()
        for t, strip in ((self.tab, self.tab._kpi), (dash, dash._kpi), (dash, dash._perf)):
            t.resize(1800, 400)
            t.show()
            self.addCleanup(t.close)
            for v, _s in strip.cells.values():
                v.setText("-")
            app.processEvents()
            x = {k: v.mapTo(t, v.rect().topLeft()).x() for k, (v, _s) in strip.cells.items()}
            for k, (v, _s) in strip.cells.items():
                v.setText("+12.3%" if k.endswith(("pct", "ytd", "annual")) or k.startswith("twr") else "634,301,295")
            app.processEvents()
            self.assertEqual({k: v.mapTo(t, v.rect().topLeft()).x() for k, (v, _s) in strip.cells.items()}, x)

    def test_buttons_sit_where_the_universe_toolbar_sits(self):
        # A tab switch does not move the toolbar buttons (docs/ui.md 8.69).
        from ui.universe_tab import UniverseTab
        with patch("ui.universe_tab.safe_load_json", side_effect=lambda _p, default=None: default):
            u = UniverseTab()
        for t in (self.tab, u):
            t.resize(1500, 600)
            t.show()
            self.addCleanup(t.close)
        app.processEvents()
        top = lambda w, t: w.mapTo(t, w.rect().topLeft()).y()  # noqa: E731
        self.assertEqual(top(self.tab._add_trade_btn, self.tab), top(u.signal_btn, u))

    def test_stock_history_uses_open_lots_or_closed_trades(self):
        tab = self.tab
        opened = []

        class _Dlg:
            def __init__(self, company, matches, total_pl, total_buy, total_sell, parent=None, **kw):
                opened.append((company, len(matches), round(total_sell), kw.get("is_open_position", False)))

            def exec(self):
                return 0

        with patch("ui.history_tab.StockTradeHistoryDialog", _Dlg):
            tab._show_stock_history("Samsung", is_open=False)
            tab._show_stock_history("Samsung", is_open=True)
        # closed: the recorded sell amount; open: qty x current price
        self.assertEqual(opened, [("Samsung", 1, 12000, False), ("Samsung", 1, 11000, True)])

    def test_language_state_carries_the_search(self):
        tab = self.tab
        tab.set_stock_filter("kakao")
        tab._group_btn.click()
        state = tab.export_state()
        tab.clear_stock_filter()
        tab._on_grouping_changed("buy")
        tab.import_state(state)
        self.assertEqual(tab._stock_filter, "kakao")
        self.assertEqual(self._companies(), ["Kakao"])
        self.assertFalse(tab._filter_chip.isHidden())
        self.assertEqual((tab._group_btn.text(), tab._sort_by_date), ("보기(매수월별)", True))
