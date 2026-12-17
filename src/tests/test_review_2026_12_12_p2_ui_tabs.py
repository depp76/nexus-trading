"""Code review 2026-12-12, P2 findings on the UI tabs: a switched-on market
whose fetch failed or was cut short is fetched again, an index row cannot be
removed, apply_col_filters restores repaints in a finally, the language switch
carries the sorts / sub-tab / KIS retry, the Strategy date bound follows the
day, the saved report header is English, benchmark labels and the progress
line's width follow the UI language, 종목 거래 이력 groups by ticker and a
chart still loading is not requested twice."""
import pytest
import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QApplication, QMenu

import i18n

app = QApplication.instance() or QApplication([])


def _no_disk(_path, default=None):
    return default


def _stock(ticker, market="KOSPI"):
    return {"ticker": ticker, "name": f"S{ticker}", "market": market, "market_cap": 1, "price": 1.0, "changes": {}}


def _universe():
    from ui.universe_tab import UniverseTab
    with patch("ui.universe_tab.safe_load_json", side_effect=_no_disk):
        tab = UniverseTab()
    tab.custom_settings = {"added": [], "deleted": []}
    return tab


@pytest.mark.ui
class TestFailedMarketFetchIsRetried(unittest.TestCase):

    def _tab(self):
        tab = _universe()
        tab._markets = {"KOSPI", "KOSDAQ"}
        tab.all_data = [_stock("005930")]
        tab._full_ok_day = dt.date.today()
        tab._full_started_at = dt.datetime.now()
        return tab

    def test_tick_fetches_a_failed_market_again_after_the_spacing(self):
        tab = self._tab()
        tab._on_market_fetch_failed("no data", ["KOSDAQ"])
        with patch("ui.universe_tab.AllDataFetchThread") as fetch, \
                patch("ui.universe_tab.UniverseLightweightFetchThread") as light:
            tab.auto_update_tick()                       # just failed: prices only
            fetch.assert_not_called()
            light.assert_called_once()
            tab._lw_fetch_thread = None
            tab._market_fetch_failed_at = dt.datetime.now() - dt.timedelta(seconds=tab._FULL_RETRY_S + 1)
            tab.auto_update_tick()
        fetch.assert_called_once_with(markets=["KOSDAQ"], include_indices=False)

    def test_a_market_never_failed_is_not_fetched_by_the_tick(self):
        tab = self._tab()
        with patch("ui.universe_tab.AllDataFetchThread") as fetch, \
                patch("ui.universe_tab.UniverseLightweightFetchThread"):
            tab.auto_update_tick()
        fetch.assert_not_called()

    def test_a_fetch_cut_by_the_language_switch_is_fetched_at_once(self):
        tab = self._tab()
        running = MagicMock()
        running.isRunning.return_value = True
        tab._market_fetch_thread, tab._market_fetching = running, ["KOSDAQ"]
        state = tab.export_state()
        self.assertEqual(state["market_retry"], ["KOSDAQ"])
        new = self._tab()
        new.import_state(state)
        with patch("ui.universe_tab.AllDataFetchThread") as fetch, \
                patch("ui.universe_tab.UniverseLightweightFetchThread"):
            new.auto_update_tick()
        fetch.assert_called_once_with(markets=["KOSDAQ"], include_indices=False)

    def test_loaded_market_leaves_the_retry_set(self):
        tab = self._tab()
        tab._market_retry = {"KOSDAQ"}
        tab._on_markets_fetched([_stock("091990", "KOSDAQ")])
        self.assertEqual(tab._market_retry, set())


@pytest.mark.ui
class TestIndexRowsAreNotRemovable(unittest.TestCase):

    def test_deleted_index_ticker_is_ignored(self):
        tab = _universe()
        tab.custom_settings["deleted"] = ["^KS11", "000660"]
        self.assertEqual(tab._deleted_tickers(), {"000660"})

    def test_full_refresh_brings_a_removed_index_row_back(self):
        tab = _universe()
        tab.custom_settings["deleted"] = ["^KS11"]
        tab.fetch_thread = None
        index_row = {**_stock("^KS11", "Index"), "is_index": True, "name": "KOSPI"}
        with patch.object(tab, "load_custom_settings"), patch.object(tab, "_save_universe_cache"):
            tab.on_finished_all([index_row, _stock("005930")])
        self.assertIn("^KS11", [x["ticker"] for x in tab.all_data])

    def _menu_labels(self, row):
        from ui.universe_table import StockTable
        table = StockTable()
        table.load_data([row])
        labels = []

        def fake_exec(menu, *_a):
            labels.extend(a.text() for a in menu.actions() if a.text())

        with patch.object(QMenu, "exec", new=fake_exec):
            event = MagicMock()
            event.pos.return_value = table.visualItemRect(table.item(0, 0)).center()
            table.contextMenuEvent(event)
        return labels

    def test_index_row_menu_has_no_remove(self):
        labels = self._menu_labels({**_stock("^KS11", "Index"), "is_index": True, "name": "KOSPI"})
        self.assertIn("이평 차트 보기", labels)
        self.assertNotIn("유니버스에서 제거...", labels)

    def test_stock_row_menu_keeps_remove(self):
        self.assertIn("유니버스에서 제거...", self._menu_labels(_stock("005930")))


@pytest.mark.ui
class TestColumnFilterRestoresRepaints(unittest.TestCase):

    def test_updates_and_sorting_come_back_when_a_row_test_raises(self):
        from ui.universe_table import StockTable
        table = StockTable()
        table.load_data([_stock("005930"), _stock("000660")])
        with patch("ui.universe_table.view_matches", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                table.apply_col_filters("x")
        self.assertTrue(table.updatesEnabled())
        self.assertTrue(table.isSortingEnabled())


@pytest.mark.ui
class TestLanguageSwitchState(unittest.TestCase):

    def test_universe_sort_is_carried(self):
        tab = _universe()
        tab.table.set_sort_state(3, Qt.SortOrder.DescendingOrder.value)
        state = tab.export_state()
        new = _universe()
        new.import_state(state)
        self.assertEqual(new.table.sort_state(), (3, Qt.SortOrder.DescendingOrder.value))

    def test_assets_sub_tab_and_sorts_are_carried(self):
        from ui.assets_tab import TradingRecordTab
        tab = TradingRecordTab()
        tab._tabs.setCurrentIndex(2)
        tab._stock_table.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        tab._stock_sorted = True
        tab._table.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        state = tab.export_state()
        new = TradingRecordTab()
        new.import_state(state)
        self.assertEqual(new._tabs.currentIndex(), 2)
        self.assertTrue(new._stock_sorted)          # the default sort is not applied over it
        for table in (new._stock_table, new._table):
            hdr = table.horizontalHeader()
            self.assertEqual((hdr.sortIndicatorSection(), hdr.sortIndicatorOrder()),
                             (0, Qt.SortOrder.AscendingOrder))

    def test_pending_kis_start_retry_is_carried(self):
        from ui.history_tab import TradingHistoryTab
        tab = TradingHistoryTab()
        tab._kis_start_retries = 2
        tab._kis_retry_timer.start()
        state = tab.export_state()
        tab._kis_retry_timer.stop()
        new = TradingHistoryTab()
        new.import_state(state)
        self.assertTrue(new._kis_retry_timer.isActive())
        self.assertEqual(new._kis_start_retries, 2)
        new._kis_retry_timer.stop()

    def test_no_retry_pending_arms_nothing(self):
        from ui.history_tab import TradingHistoryTab
        tab = TradingHistoryTab()
        new = TradingHistoryTab()
        new.import_state(tab.export_state())
        self.assertFalse(new._kis_retry_timer.isActive())


@pytest.mark.ui
class TestStrategyDateBound(unittest.TestCase):

    def test_upper_bound_moves_to_today(self):
        from ui.trend_following_tab import TrendFollowingTab
        tab = TrendFollowingTab()
        yesterday = QDate.currentDate().addDays(-1)
        for de in (tab.start_edit, tab.end_edit):
            de.setMaximumDate(yesterday)               # as if built the day before
        tab.refresh_date_bounds()
        for de in (tab.start_edit, tab.end_edit):
            self.assertEqual(de.maximumDate(), QDate.currentDate())
        self.assertTrue(tab._midnight_timer.isActive())


class TestLabelsFollowTheLanguage(unittest.TestCase):

    def test_benchmark_description_is_korean_in_korean(self):
        from ui.strategy_widgets import entry_label
        run = SimpleNamespace(kind="benchmark", id="BM1", label="BM1: KOSPI 200 TR buy & hold")
        self.assertEqual(entry_label(run), "BM1: KOSPI 200 TR 매수 후 보유")

    @pytest.mark.ui
    def test_progress_line_fits_the_english_sample(self):
        from ui.common import ProgressLabel
        i18n.set_language("en")
        try:
            label = ProgressLabel()
            needed = label.fontMetrics().horizontalAdvance("Waiting for Yahoo Finance response...")
        finally:
            i18n.set_language("ko")
        self.assertGreaterEqual(label.width(), needed)


@pytest.mark.ui
class TestStockHistoryByTicker(unittest.TestCase):

    def test_trades_are_grouped_by_ticker_not_name(self):
        from ui.history_tab import TradingHistoryTab
        tab = TradingHistoryTab()
        tab._closed_data = [
            {"ticker": "005930", "company": "Samsung", "pl": 10, "buy_amount": 100, "sell_amount": 110},
            {"ticker": "005930", "company": "Samsung Elec", "pl": 5, "buy_amount": 50, "sell_amount": 55},
            {"ticker": "999999", "company": "Samsung", "pl": 1, "buy_amount": 1, "sell_amount": 2},
        ]
        matches, total_pl, _buy, _sell = tab._stock_history_rows("Samsung", False, ticker="005930")
        self.assertEqual([m["company"] for m in matches], ["Samsung", "Samsung Elec"])
        self.assertEqual(total_pl, 15)
        # Without a ticker the name still decides.
        matches, *_ = tab._stock_history_rows("Samsung", False)
        self.assertEqual([m["ticker"] for m in matches], ["005930", "999999"])


@pytest.mark.ui
class TestMaChartRequestedOnce(unittest.TestCase):

    def test_second_request_while_loading_starts_no_thread(self):
        tab = _universe()
        with patch("ui.ma_chart.StockMaThread") as thread_cls, \
                patch.object(tab, "_track_thread", side_effect=lambda t, *_a: t), \
                patch("ui.ma_chart.QMessageBox"):
            tab._show_stock_ma("005930", "S", "KOSPI")
            tab._show_stock_ma("005930", "S", "KOSPI")
            self.assertEqual(thread_cls.call_count, 1)
            tab._on_stock_ma_loaded("005930", "S", None, "err", [], "KOSPI", "pct")   # the first one ended
            tab._show_stock_ma("005930", "S", "KOSPI")
            self.assertEqual(thread_cls.call_count, 2)


@pytest.mark.ui
class TestOpenMaChartIsRaised(unittest.TestCase):
    """User decision 2026-12-12: the same chart requested again brings the
    open window to the front instead of opening a second one."""

    def _request(self, tab, *args):
        with patch("ui.ma_chart.StockMaThread") as thread_cls, \
                patch.object(tab, "_track_thread", side_effect=lambda t, *_a: t):
            tab._show_stock_ma(*args)
        return thread_cls.call_count

    def _open_chart(self, tab):
        dlg = MagicMock()
        with patch("ui.ma_chart.StockMaDialog", return_value=dlg):
            tab._on_stock_ma_loaded("005930", "S", object(), "", [], "KOSPI", "pct")
        dlg.show.assert_called_once()
        return dlg

    def test_same_chart_raises_the_open_window(self):
        tab = _universe()
        dlg = self._open_chart(tab)
        dlg.isVisible.return_value, dlg.isMinimized.return_value = True, True
        self.assertEqual(self._request(tab, "005930", "S", "KOSPI", "pct"), 0)
        dlg.showNormal.assert_called_once()
        dlg.raise_.assert_called_once()
        dlg.activateWindow.assert_called_once()

    def test_other_market_or_mode_opens_its_own_chart(self):
        tab = _universe()
        dlg = self._open_chart(tab)
        dlg.isVisible.return_value = True
        self.assertEqual(self._request(tab, "005930", "S", "KOSPI", "abs"), 1)
        self.assertEqual(self._request(tab, "005930", "S", "KOSDAQ", "pct"), 1)
        dlg.raise_.assert_not_called()

    def test_closed_chart_is_forgotten(self):
        tab = _universe()
        dlg = self._open_chart(tab)
        dlg.isVisible.return_value = False             # closed (WA_DeleteOnClose)
        self.assertEqual(self._request(tab, "005930", "S", "KOSPI", "pct"), 1)
        self.assertNotIn(dlg, tab._open_dialogs)

    def test_a_chart_loaded_while_one_is_open_is_not_shown_twice(self):
        tab = _universe()
        first = self._open_chart(tab)
        first.isVisible.return_value = True
        with patch("ui.ma_chart.StockMaDialog") as dialog_cls:
            tab._on_stock_ma_loaded("005930", "S", object(), "", [], "KOSPI", "pct")
        dialog_cls.assert_not_called()
        first.raise_.assert_called_once()

    def test_language_switch_starts_with_no_open_chart(self):
        tab = _universe()
        dlg = self._open_chart(tab)
        tab.close_chart_dialogs()                      # what main.switch_language does first
        dlg.close.assert_called_once()
        self.assertEqual(tab._open_dialogs, [])


if __name__ == "__main__":
    unittest.main()
