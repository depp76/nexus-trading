"""tests/test_assets_trend_calc.py — the Total Assets tab (docs/ui.md 8.40, 8.44;
the Asset Trend tab until 2026-12-02): daily values rebuilt from the ledger
and the trades, the TWR chain in KRW and USD, the weekly rows and the summary
(portfolio.assets_calc), and the tab on made-up inputs. No network."""
import pytest
import unittest

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication

from portfolio.assets_calc import (
    PL_BEFORE, build,
)
import tests.test_assets_trend_calc as _kept  # its TestLeadWeeks (collected there)

app = QApplication.instance() or QApplication([])

# Mon 2026-01-05 .. Fri 2026-01-16, two weeks of trading days.
CAL = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09",
       "2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15", "2026-01-16"]
FLOWS = [{"id": 1, "date": "2026-01-05", "kind": "deposit", "amount": 1000.0, "source": "manual"},
         {"id": 2, "date": "2026-01-12", "kind": "deposit", "amount": 1000.0, "source": "manual"},
         {"id": 3, "date": "2026-01-14", "kind": "to_cma", "amount": 500.0, "source": "manual"},
         {"id": 4, "date": "2026-01-15", "kind": "withdrawal", "amount": 300.0, "source": "manual"},
         {"id": 5, "date": "2026-01-16", "kind": "cma_interest", "amount": 5.0, "source": "kis_check"}]
TRADES = [{"ticker": "AAA", "market": "KOSPI", "buy_date": "2026-01-06", "buy_price": 100.0, "qty": 10.0,
           "buy_amount": 1001.0, "sell_date": "2026-01-13", "sell_qty": 5.0, "sell_amount": 599.0},
          {"ticker": "QQQM", "market": "US", "buy_date": "2026-01-12", "buy_price": 1400.0, "qty": 1.0,
           "buy_amount": 1400.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0},
          {"ticker": "ZZZ", "market": "KOSPI", "buy_date": "2026-01-16", "buy_price": 50.0, "qty": 1.0,
           "buy_amount": 50.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0}]
PRICES = {"AAA": {"2026-01-06": 100.0, "2026-01-09": 110.0, "2026-01-13": 120.0, "2026-01-16": 130.0},
          "QQQM": {"2026-01-12": 1.0, "2026-01-16": 1.1}, "ZZZ": {}}
FX = {"2026-01-02": 1400.0, "2026-01-16": 1500.0}
KOSPI = {d: 100.0 + i for i, d in enumerate(CAL)}


class TestWeeklySnapshots(unittest.TestCase):
    """docs/ui.md 8.59: a week is frozen once it has ended; a later change to
    the records shows as a difference until it is accepted."""

    def setUp(self):
        import trade_db
        trade_db.init_db()


    @pytest.mark.ui
    def test_tab_freezes_flags_and_accepts(self):
        from unittest.mock import patch
        import trade_db
        from PyQt6.QtWidgets import QMessageBox
        from ui.assets_tab import COL, TradingRecordTab
        from ui.colors import WARN
        inputs = {"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX}
        tab = TradingRecordTab()
        tab.show_result(build(inputs, "2026-01-16"))
        self.assertEqual(set(trade_db.load_weekly_snapshots()), {"2026-W02"})      # frozen on the first run
        self.assertTrue(tab._resnap_btn.isHidden())
        # A deposit dated in the closed week shows up later.
        late = FLOWS + [{"id": 9, "date": "2026-01-08", "kind": "deposit", "amount": 100.0, "source": "manual"}]
        tab.show_result(build({**inputs, "flows": late, "snapshots": trade_db.load_weekly_snapshots()},
                              "2026-01-16"), auto=True)
        self.assertFalse(tab._resnap_btn.isHidden())
        self.assertEqual(tab._resnap_btn.text(), "마감 갱신 (1)")
        rows = {tab._table.item(r, COL["date"]).text(): r for r in range(tab._table.rowCount())}
        cell = tab._table.item(rows["2026-01-09"], COL["total"])
        self.assertEqual(cell.foreground().color().name(), QColor(WARN).name())
        self.assertIn("차이 +100", cell.toolTip())
        self.assertIn("진행 중인 주", tab._table.item(rows["2026-01-16"], COL["date"]).toolTip())
        with patch("ui.assets_tab.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.assertFalse(tab.accept_snapshot_diffs())
        with patch("ui.assets_tab.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes) as ask:
            self.assertTrue(tab.accept_snapshot_diffs())
        self.assertIn("2026-01-09", ask.call_args.args[2])
        self.assertTrue(tab._resnap_btn.isHidden())
        new_total = tab._result["weekly"][0]["total"]
        self.assertEqual(trade_db.load_weekly_snapshots()["2026-W02"]["total"], new_total)
        rows = {tab._table.item(r, COL["date"]).text(): r for r in range(tab._table.rowCount())}
        self.assertIn("마감 값", tab._table.item(rows["2026-01-09"], COL["date"]).toolTip())


class TestTotalAssetsTab(unittest.TestCase):

    def setUp(self):
        import trade_db
        trade_db.init_db()          # conftest's temporary DB: the closed week's snapshot is saved there (8.59)

    def _tab(self):
        from ui.assets_tab import COL, TradingRecordTab
        tab = TradingRecordTab()
        tab.show_result(build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                              "2026-01-16"))
        return tab, COL

    @pytest.mark.ui
    def test_show_result(self):
        tab, col = self._tab()
        self.assertEqual(tab._table.rowCount(), 2)
        self.assertEqual(tab._table.item(0, col["date"]).text(), "2026-01-16")    # newest first
        self.assertNotIn("week", col)                                           # no week column (2026-12-02)
        self.assertEqual(tab._table.item(1, col["week_flow"]).text(), "+1,000")
        self.assertFalse(hasattr(tab, "_kpi"))                                  # the KPIs are the Dashboard's (8.77)
        # No lasting footer line (2026-12-02); the message row (8.47) stays hidden until a message.
        self.assertEqual((tab._footer.text(), tab._footer.message.text()), ("", ""))
        self.assertTrue(tab._footer.isHidden())
        self.assertFalse(hasattr(tab, "_chart_btn"))                            # the charts are the Dashboard's (8.88)
        self.assertEqual(tab._pl_table.item(0, 0).text(), "전체")                  # total first, newest month next
        self.assertEqual(tab._stock_table.rowCount(), 3)
        self.assertEqual(tab._stock_table.item(0, 1).text(), "QQQM")            # largest total first

    @pytest.mark.ui
    def test_lead_weeks_head_the_table(self):
        # docs/ui.md 8.112: the rows before the ledger come first, KOSPI only.
        from ui.assets_tab import COL, TradingRecordTab
        tab = TradingRecordTab()
        tab.show_result(_kept.TestLeadWeeks()._build())
        dates = sorted(tab._table.item(r, COL["date"]).text() for r in range(tab._table.rowCount()))
        self.assertEqual(dates[0], "2025-01-03")
        row = next(r for r in range(tab._table.rowCount()) if tab._table.item(r, COL["date"]).text() == "2025-01-03")
        self.assertEqual(tab._table.item(row, COL["kospi"]).text(), "2,441")
        # 8.117: the cumulative figures from 2025-W01, TWR 0 before the money.
        self.assertNotEqual(tab._table.item(row, COL["twr"]).text(), "-")
        self.assertNotEqual(tab._table.item(row, COL["kospi_cum"]).text(), "-")
        self.assertNotEqual(tab._table.item(row, COL["excess"]).text(), "-")
        self.assertIn("2025년 1주차", tab._table.item(row, COL["date"]).toolTip())
        self.assertIn("2024-12-27", tab._table.item(row, COL["kospi_cum"]).toolTip())

    def test_vs_kospi_sits_in_the_cumulative_group_after_twr(self):
        # docs/ui.md 8.155: KOSPI 대비 is cumulative TWR - KOSPI's, so it is the
        # 누적 group's third column, no longer a merged cell beside 총자산.
        from ui.assets_tab import _GROUPS, _MERGED, COL
        self.assertEqual(COL["excess"], COL["twr"] + 1)
        self.assertEqual(COL["week_flow"], COL["total"] + 1)
        start, span = next((s, n) for _label, s, n, _c in _GROUPS if s == COL["cum_pl"])
        self.assertEqual(span, 3)
        self.assertTrue(start <= COL["excess"] < start + span)
        self.assertNotIn(COL["excess"], _MERGED)

    @pytest.mark.ui
    def test_sub_tabs_leave_a_gap_above_the_table(self):
        # docs/ui.md 8.111: the table sat right on the 주간 | 손익 분해 | 종목별 row.
        from PyQt6.QtWidgets import QApplication, QStackedWidget
        from ui.common import FONT_FAMILY_CSS
        from ui.theme import app_qss
        tab, _col = self._tab()
        tab.setStyleSheet(app_qss(FONT_FAMILY_CSS))
        tab.resize(1200, 500)
        tab.show()
        self.addCleanup(tab.close)
        QApplication.processEvents()
        self.assertEqual(tab._tabs.objectName(), "SubTabs")
        stack = tab._tabs.findChild(QStackedWidget)
        bar = tab._tabs.tabBar().geometry()
        self.assertGreaterEqual(stack.geometry().top() - bar.bottom(), 8)

    @pytest.mark.ui
    def test_newest_week_is_scrolled_into_view(self):
        tab, col = self._tab()
        tab._table.sortItems(col["date"])                                      # oldest first
        with __import__("unittest.mock").mock.patch.object(tab._table, "scrollToItem") as scroll:
            tab._scroll_to_latest()
        self.assertEqual(scroll.call_args.args[0].text(), "2026-01-16")

    @pytest.mark.ui
    def test_parts_always_shown_and_no_extra_buttons(self):
        """User direction 2026-12-02: no 구성 / 새로고침 buttons; the 그래프 button
        (8.53, 2026-12-03) went on 2026-12-06: the charts are the Dashboard's (8.88)."""
        from PyQt6.QtWidgets import QPushButton
        tab, col = self._tab()
        self.assertFalse(tab._table.isColumnHidden(col["stocks"]))
        # 마감 갱신 (8.59) exists but stays hidden while no closed week differs.
        self.assertEqual([b.text() for b in tab.findChildren(QPushButton) if not b.isHidden()],
                         ["구성 통화(KRW)", "입출금 장부"])
        self.assertTrue(tab._resnap_btn.isHidden())
        from PyQt6.QtCore import Qt
        # The sub-tab and the sorts are carried too since code review 2026-12-12 P2.
        self.assertEqual(tab.export_state(), {"currency": "KRW", "cash_pending": [], "cash_summary": "",
                                              "loaded": False, "sub_tab": 0,
                                              "weekly_sort": (col["date"], Qt.SortOrder.DescendingOrder.value),
                                              "stock_sort": (5, Qt.SortOrder.DescendingOrder.value)})

    @pytest.mark.ui
    def test_missing_tickers_are_reported_in_the_status_bar(self):
        from ui.assets_tab import TradingRecordTab
        tab = TradingRecordTab()
        messages = []
        tab.status_message.connect(messages.append)
        tab.show_result(build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                              "2026-01-16"))
        self.assertEqual(len(messages), 1)
        self.assertIn("ZZZ", messages[0])

    @pytest.mark.ui
    def test_auto_update_keeps_the_view_and_skips_an_unchanged_result(self):
        from unittest.mock import patch
        tab, col = self._tab()
        inputs = {"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX}
        with patch.object(tab, "_render") as render:
            tab.show_result(build(inputs, "2026-01-16"), auto=True)          # same numbers
        render.assert_not_called()
        prices = {**PRICES, "AAA": {**PRICES["AAA"], "2026-01-16": PRICES["AAA"]["2026-01-16"] * 2}}
        with patch.object(tab, "_scroll_to_latest") as scroll:
            tab.show_result(build({**inputs, "prices": prices}, "2026-01-16"), auto=True)
        scroll.assert_not_called()                                              # the view stays put
        self.assertNotEqual(tab._result["summary"]["total"], build(inputs, "2026-01-16")["summary"]["total"])

    @pytest.mark.ui
    def test_auto_tick_waits_for_the_first_show(self):
        from unittest.mock import patch
        tab, _col = self._tab()
        with patch.object(tab, "refresh") as refresh:
            tab.auto_update_tick()
            refresh.assert_not_called()
            tab._loaded_once = True
            tab.auto_update_tick()
            refresh.assert_called_once_with(auto=True)

    @pytest.mark.ui
    def test_table_has_no_usd_columns(self):
        """User direction 2026-12-02: the USD group is gone (the numbers were
        cut off); every other column stays."""
        tab, col = self._tab()
        self.assertEqual(list(col), ["date", "kospi", "kospi_week", "kospi_cum", "total", "week_flow",
                                     "week_pl", "week_twr", "cum_pl", "twr", "excess", "stocks", "cash", "cma", "withdrawal",
                                     "principal"])
        self.assertEqual(tab._table.columnCount(), 16)
        self.assertEqual([g[0] for g in tab._grouped_hdr._sections], ["KOSPI", "주간", "누적", "구성(KRW)"])
        self.assertFalse(any("$" in tab._table.item(r, c).text()
                             for r in range(tab._table.rowCount()) for c in range(tab._table.columnCount())))

    @pytest.mark.ui
    def test_currency_button_switches_only_the_parts_group(self):
        """구성(KRW) <-> 구성(USD): the five parts columns in dollars at the
        row's rate, the principal at each deposit's rate; nothing else moves."""
        tab, col = self._tab()
        parts = ("stocks", "cash", "cma", "withdrawal", "principal")
        others = [c for k, c in col.items() if k not in parts]
        weekly = tab._result["weekly"]
        w = weekly[-1]                                                         # 2026-01-16, rate 1500
        self.assertEqual(tab._grouped_hdr.group_label(col["stocks"]), "구성(KRW)")
        self.assertEqual(tab._table.item(0, col["stocks"]).text(), f"{w['stocks']:,.0f}")
        before = [[tab._table.item(r, c).text() for c in others] for r in range(2)]
        tab._currency_btn.click()
        self.assertEqual(tab._currency_btn.text(), "구성 통화(USD)")
        self.assertEqual(tab._grouped_hdr.group_label(col["stocks"]), "구성(USD)")
        self.assertEqual(tab._grouped_hdr._sub_labels[col["total"]], "총자산(KRW)")
        self.assertEqual(tab._table.item(0, col["date"]).text(), "2026-01-16")
        self.assertEqual(tab._table.item(0, col["stocks"]).text(), f"${w['stocks'] / 1500:,.0f}")     # $2
        self.assertEqual(tab._table.item(0, col["cash"]).text(), "$0")        # -652 won: no "-$0"
        self.assertEqual(tab._table.item(0, col["cma"]).text(), f"${505 / 1500:,.0f}")
        self.assertEqual(tab._table.item(0, col["withdrawal"]).text(), f"${300 / 1500:,.0f}")
        self.assertEqual(tab._table.item(0, col["principal"]).text(), f"${w['principal_usd']:,.0f}")
        # The older week is converted at its own day's rate (1400).
        old = weekly[0]
        self.assertEqual((old["date"], old["fx"]), ("2026-01-09", 1400.0))
        self.assertEqual(tab._table.item(1, col["stocks"]).text(), f"${old['stocks'] / 1400:,.0f}")
        self.assertEqual(tab._table.item(0, col["total"]).text(), f"{w['total']:,.0f}")               # still won
        self.assertEqual([[tab._table.item(r, c).text() for c in others] for r in range(2)], before)
        tab._currency_btn.click()
        self.assertEqual(tab._grouped_hdr.group_label(col["stocks"]), "구성(KRW)")
        self.assertEqual(tab._table.item(0, col["principal"]).text(), "2,000")

    @pytest.mark.ui
    def test_parts_in_usd_formatting_and_a_day_without_a_rate(self):
        from ui.assets_tab import COL, TradingRecordTab
        flows = [{"id": 1, "date": "2026-01-05", "kind": "deposit", "amount": 30_000_000.0, "source": "manual"},
                 {"id": 2, "date": "2026-01-12", "kind": "deposit", "amount": 15_000_000.0, "source": "manual"}]
        tab = TradingRecordTab()
        tab.show_result(build({"flows": flows, "trades": [], "prices": {}, "kospi": KOSPI,
                               "fx": {"2026-01-12": 1500.0, "2026-01-16": 1000.0}}, "2026-01-16"))
        tab._currency_btn.click()
        self.assertEqual(tab._table.item(0, COL["cash"]).text(), "$45,000")   # 45,000,000 at the row's 1,000
        # The principal went in at 1,500 (both deposits: the first waited for a rate), not at the row's rate.
        self.assertEqual(tab._table.item(0, COL["principal"]).text(), "$30,000")
        self.assertEqual(tab._table.item(0, COL["stocks"]).text(), "$0")
        for key in ("stocks", "cash", "cma", "withdrawal", "principal"):       # 2026-01-09: no rate yet
            self.assertEqual(tab._table.item(1, COL[key]).text(), "-", key)
        self.assertEqual(tab._table.item(1, COL["total"]).text(), "30,000,000")

    @pytest.mark.ui
    def test_a_loaded_tab_keeps_computing_after_a_language_switch(self):
        # Code review fable 2026-12-08 ui 1: the new window's tab was "never
        # opened", so its 60 s tick did nothing and the Dashboard stood still.
        from unittest.mock import patch
        from ui.assets_tab import TradingRecordTab
        new = TradingRecordTab()
        with patch.object(TradingRecordTab, "refresh") as refresh:
            new.import_state({"currency": "KRW", "loaded": True})
            self.assertTrue(new._loaded_once)
            refresh.assert_called_once_with(auto=True)
            new.auto_update_tick()
            self.assertEqual(refresh.call_count, 2)
        idle = TradingRecordTab()
        with patch.object(TradingRecordTab, "refresh") as refresh:
            idle.import_state({"currency": "KRW", "loaded": False})
            refresh.assert_not_called()

    @pytest.mark.ui
    def test_currency_survives_a_new_result_and_the_state_round_trip(self):
        tab, col = self._tab()
        tab.import_state({"currency": "USD"})
        self.assertEqual(tab.export_state()["currency"], "USD")
        self.assertTrue(tab._currency_btn.isChecked())
        tab.show_result(build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                              "2026-01-16"))
        self.assertTrue(tab._table.item(0, col["cma"]).text().startswith("$"))
        self.assertEqual(tab._grouped_hdr.group_label(col["stocks"]), "구성(USD)")

    @pytest.mark.ui
    def test_currency_button_sits_in_the_sub_tab_corner(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QLabel
        tab, _col = self._tab()
        corner = tab._tabs.cornerWidget(Qt.Corner.TopRightCorner)
        self.assertIsNotNone(corner)
        self.assertTrue(corner.isAncestorOf(tab._currency_btn))
        self.assertTrue(corner.isAncestorOf(tab._rate_lbl))
        self.assertEqual(tab._rate_lbl.text(), "매매기준율: 1,500.0")
        self.assertFalse(hasattr(tab, "_build_toolbar"))
        # No toolbar row and no KPI strip (8.77): the sub-tabs come first.
        self.assertIs(tab.layout().itemAt(0).widget(), tab._tabs)
        self.assertEqual([lb for lb in tab.findChildren(QLabel) if lb.text().startswith("매매기준율")], [tab._rate_lbl])
        tab._loaded_once = True                                                # show() must not start the worker
        tab.resize(1400, 900)
        tab.show()
        app.processEvents()
        try:
            bar = tab._tabs.tabBar()
            self.assertGreater(corner.mapTo(tab._tabs, corner.rect().topLeft()).x(), bar.geometry().right())
            self.assertGreater(tab._currency_btn.mapTo(tab._tabs, tab._currency_btn.rect().topLeft()).x(),
                               tab._tabs.width() / 2)                          # at the right end
            self.assertLessEqual(tab._currency_btn.mapTo(tab._tabs, tab._currency_btn.rect().bottomLeft()).y(),
                                 tab._table.mapTo(tab._tabs, tab._table.rect().topLeft()).y())   # above the table
        finally:
            tab.hide()

    @pytest.mark.ui
    def test_sub_tabs_share_one_width(self):
        from ui.common import EqualWidthTabBar
        tab, _col = self._tab()
        bar = tab._tabs.tabBar()
        self.assertIsInstance(bar, EqualWidthTabBar)
        self.assertEqual([bar.tabText(i) for i in range(bar.count())], ["주간", "손익 분해", "종목별"])
        tab._loaded_once = True                                                # show() must not start the worker
        tab.resize(1400, 900)
        tab.show()
        app.processEvents()
        try:
            widths = [bar.tabRect(i).width() for i in range(bar.count())]
            self.assertEqual(len(set(widths)), 1, widths)
            self.assertGreaterEqual(widths[0], bar.fontMetrics().horizontalAdvance("손익 분해"))
        finally:
            tab.hide()

    @pytest.mark.ui
    def test_breakdown_table_is_monthly(self):
        tab, _col = self._tab()
        t = tab._pl_table
        self.assertEqual(t.horizontalHeaderItem(0).text(), "월")
        labels = [t.item(r, 0).text() for r in range(t.rowCount())]
        self.assertEqual(labels, ["전체", "2026-01"] + [f"2025-{m:02d}" for m in range(12, 0, -1)])
        b = tab._result["breakdown"]
        last = t.columnCount() - 1
        self.assertEqual(t.item(1, last).text(), f"{b['months'][-1]['sum']:+,.0f}")
        self.assertEqual(t.item(0, last).text(), f"{b['total']['sum']:+,.0f}")
        self.assertTrue(t.item(0, 0).font().bold())
        self.assertIn("2025-01", t.toolTip())
        self.assertIn("2025년 이전", t.toolTip())

    @pytest.mark.ui
    def test_breakdown_scrolls_to_the_newest_month_when_its_sub_tab_opens(self):
        from unittest.mock import patch
        tab, _col = self._tab()
        self.assertTrue(tab._pl_scroll_pending)                                # hidden: no scroll range yet
        with patch.object(tab._pl_table, "scrollToTop") as scroll:
            tab._tabs.setCurrentIndex(1)
            tab._tabs.setCurrentIndex(0)
            tab._tabs.setCurrentIndex(1)
        scroll.assert_called_once_with()
        with patch.object(tab._pl_table, "scrollToTop") as scroll:             # an auto update keeps the view
            prices = {**PRICES, "AAA": {**PRICES["AAA"], "2026-01-16": 999.0}}
            tab.show_result(build({"flows": FLOWS, "trades": TRADES, "prices": prices, "kospi": KOSPI, "fx": FX},
                                  "2026-01-16"), auto=True)
        scroll.assert_not_called()

    @pytest.mark.ui
    def test_breakdown_table_labels_the_row_before_the_first_month(self):
        from ui.assets_tab import TradingRecordTab
        flows = [{"id": 1, "date": "2024-06-01", "kind": "deposit", "amount": 100.0, "source": "manual"},
                 {"id": 2, "date": "2024-07-01", "kind": "dividend", "amount": 3.0, "source": "manual"}]
        tab = TradingRecordTab()
        result = build({"flows": flows, "trades": [], "prices": {}, "kospi": {}, "fx": {}}, "2025-02-10")
        self.assertEqual([m["month"] for m in result["breakdown"]["months"]], [PL_BEFORE, "2025-01", "2025-02"])
        tab.show_result(result)
        t = tab._pl_table
        self.assertEqual([t.item(r, 0).text() for r in range(t.rowCount())],
                         ["전체", "2025-02", "2025-01", "2025년 이전"])
        self.assertEqual(t.item(3, t.columnCount() - 1).text(), "+3")

    @pytest.mark.ui
    def test_one_total_and_the_cma_block(self):
        """The rebuilt last day is the one total (docs/ui.md 8.66), each
        account by its P/L (8.70, 8.71) -- on the Dashboard since 8.77."""
        tab, _col = self._tab()
        dash = self._dash(tab)
        s = tab._result["summary"]
        cells = dash.kpi_cells
        lbl = cells["total"][0]
        self.assertEqual(lbl.text(), f"{s['total']:,.0f}")
        self.assertIn("2026-01-16 주식 계좌", lbl.toolTip())
        self.assertNotEqual(cells["week_pl"][0].text(), "-")
        # FLOWS: 500 moved into the CMA, 5 of CMA interest.
        self.assertEqual(cells["cma"][0].text(), "505")
        self.assertEqual(cells["cma_interest"][0].text(), "+5")
        self.assertIn("순이체(투입금) 500", cells["cma"][0].toolTip())
        self.assertIn("연 수익률", cells["cma_interest"][0].toolTip())
        self.assertEqual(cells["stock_account"][0].text(), f"{s['stock_account']:,.0f}")
        # AAA 5 left x 130 - half of 1,001; QQQM 1 x 1.1 x 1,500 - 1,400; ZZZ at its buy price (no prices).
        self.assertAlmostEqual(s["stock_pl"], (5 * 130 - 500.5) + (1.1 * 1500 - 1400))
        self.assertEqual(cells["stock_pl"][0].text(), "+400")
        self.assertIn("매입 원가 1,950", cells["stock_pl"][0].toolTip())
        self.assertIn("실현", cells["total_pl"][0].toolTip())
        self.assertEqual(cells["principal"][0].text(), "2,000")
        # 총자산 · 총 손익 · 이번 주 손익 · 출금 · 원금 first (8.71), then the rates on their own strip.
        self.assertEqual(list(dash._kpi.cells), ["total", "total_pl", "week_pl", "withdrawal", "principal",
                                                 "stock_account", "stock_pl", "cma", "cma_interest"])
        self.assertEqual(list(dash._perf.cells), ["twr", "twr_annual", "twr_ytd", "mwr_cum", "mwr_annual", "mwr_ytd",
                                                  "kospi_ytd"])
        self.assertEqual(cells["twr"][0].text(), f"{s['twr'] * 100:+.1f}%")

    def _dash(self, tab):
        from ui.dashboard_tab import DashboardTab
        dash = DashboardTab()
        dash.set_asset_result(tab._result)
        return dash

    @pytest.mark.ui
    def test_strips_keep_their_width(self):
        # As on Trading History (docs/ui.md 8.72, 8.73): not stretched over a wide window.
        dash = self._dash(self._tab()[0])
        dash.resize(3600, 800)     # wider than the strips under the offscreen font
        dash.show()
        self.addCleanup(dash.close)
        QApplication.processEvents()
        # The wealth strip takes the market strip's width when that is wider (8.100).
        for strip in (dash._kpi, dash._perf):
            self.assertEqual(strip.width(), max(strip.sizeHint().width(), strip.minimumWidth()))
        self.assertEqual(dash._kpi.width(), dash._market.width())

    @pytest.mark.ui
    def test_ledger_cells_ask_for_the_ledger(self):
        from PyQt6.QtCore import QEvent, QPointF, Qt
        from PyQt6.QtGui import QMouseEvent
        dash = self._dash(self._tab()[0])
        asked = []
        dash.ledger_requested.connect(lambda: asked.append(1))
        for key in ("principal", "withdrawal"):
            lbl = dash.kpi_cells[key][0]
            ev = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(1, 1), QPointF(1, 1),
                             Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
            self.assertTrue(dash.eventFilter(lbl, ev), key)
        self.assertEqual(len(asked), 2)

    def _shown(self, tab):
        """Show `tab` for the test and destroy it afterwards: two shown tabs
        left alive made a later Qt test end the test process (2026-12-03)."""
        from PyQt6.QtWidgets import QApplication
        tab.show()

        def dispose():
            tab.close()
            tab.deleteLater()
            QApplication.processEvents()
        self.addCleanup(dispose)

    @pytest.mark.ui
    def test_stock_row_asks_for_its_trades(self):
        tab, _col = self._tab()
        asked = []
        tab.show_trades_requested.connect(asked.append)
        ticker = tab._stock_table.item(0, 1).text()
        tab._stock_table.cellDoubleClicked.emit(0, 3)
        tab._on_stock_activated(-1)                       # no row: nothing
        self.assertEqual(asked, [ticker])

    @pytest.mark.ui
    def test_currency_corner_only_on_the_weekly_tab(self):
        # The weekly table's controls show on 주간 only; 입출금 장부 on every sub-tab (8.77).
        tab, _col = self._tab()
        self._shown(tab)
        self.assertTrue(tab._currency_btn.isVisible())
        for i in (1, 2):                                  # 손익 분해, 종목별
            tab._tabs.setCurrentIndex(i)
            self.assertFalse(tab._currency_btn.isVisible(), i)
            self.assertFalse(tab._rate_lbl.isVisible(), i)
            self.assertTrue(tab._ledger_btn.isVisible(), i)
        tab._tabs.setCurrentIndex(0)
        self.assertTrue(tab._currency_btn.isVisible())

    @pytest.mark.ui
    def test_ledger_button_opens_the_ledger(self):
        from unittest.mock import patch
        tab, _col = self._tab()
        # The window class is patched: the button is wired to the bound method
        # at construction, and a real modal window would wait for a click.
        with patch("ui.assets_tab.CashLedgerDialog") as dlg:
            tab._ledger_btn.click()
        dlg.return_value.exec.assert_called_once()


@pytest.mark.ui
class TestSharedToolbarWidth(unittest.TestCase):
    """User direction 2026-11-16: Universe, History and Total Assets toolbar
    buttons share one width, wide enough for every label any of them shows."""

    def test_three_tabs_one_width(self):
        from unittest.mock import patch
        from ui.assets_tab import TradingRecordTab
        from ui.common import toolbar_button_width
        from ui.history_tab import TradingHistoryTab
        from ui.universe_tab import UniverseTab
        with patch("ui.universe_tab.safe_load_json", side_effect=lambda _p, default=None: default):
            u = UniverseTab()
        h = TradingHistoryTab()
        h._settings_save_timer.stop()
        a = TradingRecordTab()
        buttons = [*u._market_buttons.values(), u.tg_filter_btn, u.add_ticker_btn,
                   u.signal_btn,
                   h._group_btn, h._stale_btn, h._fetch_dep_btn,
                   h._add_trade_btn,
                   a._currency_btn]
        self.assertEqual({b.width() for b in buttons}, {toolbar_button_width()})
        for b in buttons:
            self.assertGreaterEqual(b.width(), b.sizeHint().width(), b.text())


class TestBaseRateSource(unittest.TestCase):
    """USD/KRW is the day's 매매기준율 (user direction 2026-12-02)."""

    def test_merge_fx(self):
        from threads.account_threads import AssetTrendThread
        yahoo = {"2025-01-02": 1470.0, "2025-02-20": 1440.0, "2025-02-24": 1441.0}
        fx, src = AssetTrendThread.merge_fx({"2025-02-24": 1430.2}, yahoo, "2025-02-14")
        self.assertEqual(fx, {"2025-02-20": 1440.0, "2025-02-24": 1430.2})   # base wins, Yahoo only before it
        self.assertEqual(src, "mixed")
        self.assertEqual(AssetTrendThread.merge_fx({"2025-02-14": 1.0}, yahoo, "2025-02-14")[1], "base")
        self.assertEqual(AssetTrendThread.merge_fx({}, yahoo, "2025-02-14"), (yahoo, "yahoo"))


    @pytest.mark.ui
    def test_failed_download_serves_the_cache(self):
        from unittest.mock import patch
        import requests
        import data.fx as fx

        def boom(_n):
            raise requests.ConnectionError("offline")
        with patch.object(fx, "fetch_naver_usd_krw_base_page", boom),                 patch.object(fx, "_load_base_cache", lambda: {"2025-03-04": 1460.0}),                 patch.dict(fx._BASE_MEMO, {"rows": None, "fetched_at": None}):
            self.assertEqual(fx.get_usd_krw_base_history("2025-03-01"), {"2025-03-04": 1460.0})


class TestLivePriceOverlay(unittest.TestCase):
    """Today's close is the live price for the 60 s auto update (2026-12-02)."""

    def test_held_tickers(self):
        from threads.account_threads import AssetTrendThread
        trades = [{"ticker": "A", "buy_date": "2026-01-02", "qty": 5, "sell_date": "2026-01-05", "sell_qty": 5},
                  {"ticker": "B", "buy_date": "2026-01-02", "qty": 5, "sell_date": "2026-01-05", "sell_qty": 2},
                  {"ticker": "C", "buy_date": "2026-02-01", "qty": 1}]
        self.assertEqual(AssetTrendThread.held_tickers(trades, "2026-01-10"), {"B"})

    def test_overlay_writes_today_and_keeps_history_on_failure(self):
        from unittest.mock import patch
        from threads.account_threads import AssetTrendThread
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1},
                  {"ticker": "QQQM", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {"2026-01-09": 100.0}, "QQQM": {"2026-01-09": 200.0}}
        kospi = {"2026-01-09": 3000.0}
        t = AssetTrendThread()
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 105.0}), \
                patch("data_fetcher.yf_quote_batch", return_value={"QQQM": {"regularMarketPrice": 210.0}}), \
                patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": 3050.0}):
            t._overlay_live(trades, prices, kospi, "2026-01-12")
        self.assertEqual(prices["005930"]["2026-01-12"], 105.0)
        self.assertEqual(prices["QQQM"]["2026-01-12"], 210.0)
        self.assertEqual(kospi["2026-01-12"], 3050.0)
        with patch("data_fetcher.get_kr_prices", side_effect=RuntimeError("x")), \
                patch("data_fetcher.yf_quote_batch", return_value={}), \
                patch("data_fetcher.get_kr_index_prices", return_value={}):
            t._overlay_live(trades, prices, kospi, "2026-01-13")
        self.assertNotIn("2026-01-13", prices["005930"])


    def test_overlay_leaves_an_empty_series_alone(self):
        # Code review fable 2026-12-08 portfolio 5: one live point on a failed
        # history hid the buy-price valuation (`missing`) and jumped the TWR.
        from unittest.mock import patch
        from threads.account_threads import AssetTrendThread
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {}}
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 105.0}),                 patch("data_fetcher.yf_quote_batch", return_value={}),                 patch("data_fetcher.get_kr_index_prices", return_value={}):
            AssetTrendThread()._overlay_live(trades, prices, {}, "2026-01-12")
        self.assertEqual(prices["005930"], {})


class TestRefreshWhileRunning(unittest.TestCase):
    """Code review fable 2026-12-08: a refresh asked for while one ran was
    dropped, so a ledger or trade change made then never showed."""

    @pytest.mark.ui
    def test_a_refresh_during_a_run_runs_once_more_after_it(self):
        from unittest.mock import MagicMock, patch
        from ui.assets_tab import TradingRecordTab
        tab = TradingRecordTab()
        running = MagicMock()
        running.isRunning.return_value = True
        tab._thread = running
        with patch("ui.assets_tab.AssetTrendThread") as cls:
            tab.refresh(auto=True)
            cls.assert_not_called()
            self.assertTrue(tab._rerun_pending)
            with patch("ui.assets_tab.stale_sender", return_value=False),                     patch.object(TradingRecordTab, "_show_inputs"):
                tab._on_inputs({}, "")
            cls.assert_called_once()
        self.assertFalse(tab._rerun_pending)

    def test_history_trade_saves_reach_total_asset(self):
        import main
        src = open(main.__file__, encoding="utf-8").read()
        self.assertIn("trading_history_tab.trades_changed.connect(self.trading_record_tab.on_trades_changed)", src)


@pytest.mark.ui
class TestViewKeptOnUpdates(unittest.TestCase):
    """Code review fable 2026-12-08 ui 4 and 5: a price update sent Trading
    History to the top, and Total Asset's 종목별 table lost the user's sort."""

    def test_stock_table_keeps_the_users_sort(self):
        from PyQt6.QtCore import Qt
        tab, _col = TestTotalAssetsTab()._tab()
        table = tab._stock_table
        self.assertEqual(table.horizontalHeader().sortIndicatorSection(), table.columnCount() - 1)
        table.sortItems(2, Qt.SortOrder.AscendingOrder)                       # the user sorts by 실현 손익
        tab.show_result(build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                              "2026-01-15"))                                    # a new result
        self.assertEqual(table.horizontalHeader().sortIndicatorSection(), 2)
        self.assertEqual(table.horizontalHeader().sortIndicatorOrder(), Qt.SortOrder.AscendingOrder)

    def test_history_price_update_keeps_the_scroll(self):
        from unittest.mock import patch
        from ui.history_tab import TradingHistoryTab
        h = TradingHistoryTab()
        from PyQt6.QtWidgets import QApplication
        h._settings_save_timer.stop()
        tbl = h._table
        tbl.resize(900, 300)
        tbl.show()
        self.addCleanup(tbl.close)

        def fill(table, rows, **_kw):
            table.setRowCount(200)
            return []
        with patch("ui.history_tab.fill_table_rows", side_effect=fill):
            h._fill_table([])
            QApplication.processEvents()
            self.assertGreater(tbl.verticalScrollBar().maximum(), 50)
            tbl.verticalScrollBar().setValue(50)
            h._fill_table([], keep_view=True)
            self.assertEqual(tbl.verticalScrollBar().value(), 50)
            h._fill_table([])                                                    # a new filter: from the top
            self.assertEqual(tbl.verticalScrollBar().value(), 0)


@pytest.mark.ui
class TestBreakdownTablesLayout(unittest.TestCase):
    """User direction 2026-12-02: month, stock and code centred; columns at a
    fixed width instead of stretched to the window."""

    def test_alignment_and_widths(self):
        from PyQt6.QtCore import Qt
        from ui.assets_tab import _AMOUNT_COL_W, _LABEL_COL_W, _NAME_COL_W, TradingRecordTab
        tab = TradingRecordTab()
        tab.show_result(build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                              "2026-01-16"))
        center = Qt.AlignmentFlag.AlignCenter
        self.assertEqual(Qt.AlignmentFlag(tab._pl_table.item(0, 0).textAlignment()), center)
        self.assertEqual(Qt.AlignmentFlag(tab._stock_table.item(0, 0).textAlignment()), center)
        self.assertEqual(Qt.AlignmentFlag(tab._stock_table.item(0, 1).textAlignment()), center)
        tab.resize(1800, 900)
        self.assertEqual(tab._pl_table.columnWidth(0), _LABEL_COL_W)
        self.assertEqual(tab._pl_table.columnWidth(1), _AMOUNT_COL_W)
        self.assertEqual(tab._stock_table.columnWidth(0), _NAME_COL_W)
        self.assertFalse(tab._pl_table.horizontalHeader().stretchLastSection())


class TestMwr(unittest.TestCase):
    """The money-weighted return (docs/ui.md 8.62) on the
    document's check cases."""

    def _annual(self, cf):
        from portfolio.assets_calc import annual_rate, xirr
        return annual_rate(*xirr(cf))


    @pytest.mark.ui
    def test_two_rates_or_none_show_nothing(self):
        from portfolio.assets_calc import xirr
        self.assertIsNone(xirr([("2023-01-01", -100), ("2024-01-01", 230), ("2024-12-31", -132)])[0])  # 10% and 20%
        self.assertIsNone(xirr([("2023-01-01", -100), ("2024-01-01", 0.0)])[0])                         # total loss
        self.assertIsNone(xirr([("2023-01-01", -100), ("2023-01-01", 110)])[0])                         # one day
        self.assertIsNone(xirr([])[0])


    def _row(self, date, securities, flow=0.0):
        return {"date": date, "securities": securities, "flow": flow}


    @pytest.mark.ui
    def test_the_dashboard_shows_the_mwr(self):
        from ui.dashboard_tab import DashboardTab
        dash = DashboardTab()
        dash.set_asset_result(build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                                    "2026-01-16"))
        for key in ("mwr_annual", "mwr_ytd"):
            self.assertNotEqual(dash.kpi_cells[key][0].text(), "-", key)
