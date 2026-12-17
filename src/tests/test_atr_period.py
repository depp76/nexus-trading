"""ATR period choice, 14 or 20 sessions (docs/ui.md 8.181): both figures in a row's
changes, the Universe toolbar combo, the column / filter / chart following it."""
import pytest
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from tests.test_universe_atr import _FakeThread, _close, _host, _ohlc, _reference

app = QApplication.instance() or QApplication([])


class TestAtrPeriodFigures(unittest.TestCase):
    def test_fourteen_matches_the_plain_calculation(self):
        from data.indicators import atr_percentile
        df = _ohlc()
        got = atr_percentile(df, "005930", period=14)
        now, rank, low, high, n = _reference(df, period=14)
        for key, want in (("pct", now), ("rank", rank), ("low", low), ("high", high)):
            self.assertAlmostEqual(got[key], want, places=10, msg=key)
        self.assertEqual((got["n"], got["period"]), (n, 14))
        self.assertNotAlmostEqual(got["pct"], atr_percentile(df, "005930")["pct"], places=6)

    def test_fourteen_needs_fewer_bars(self):
        from data.indicators import ATR_MIN_SESSIONS, atr_percentile
        df = _ohlc().tail(14 + ATR_MIN_SESSIONS)
        self.assertIsNone(atr_percentile(df, "005930"))
        self.assertEqual(atr_percentile(df, "005930", period=14)["n"], ATR_MIN_SESSIONS)

    def test_keys_and_changes_hold_both(self):
        from datetime import date, timedelta
        from data.indicators import atr_key, fetch_historical_changes
        self.assertEqual((atr_key(20), atr_key(14)), ("atr", "atr14"))
        df = _ohlc(end=date.today() - timedelta(days=7))
        changes = fetch_historical_changes("005930", float(df["Close"][-1]), df)
        self.assertEqual((changes["atr"]["period"], changes["atr14"]["period"]), (20, 14))
        short = fetch_historical_changes("005930", float(df["Close"][-1]), df.tail(50))   # keys, no figure
        self.assertEqual((short["atr"], short["atr14"]), (None, None))

    def test_history_carries_its_period(self):
        from data.indicators import atr_history
        got = atr_history(_ohlc(), "005930", period=14)
        self.assertEqual((got["period"], got["rank"]["period"]), (14, 14))
        self.assertAlmostEqual(got["pct"][-1], _reference(_ohlc(), period=14)[0], places=10)


class TestCachedRowsCatchUp(unittest.TestCase):
    def test_a_row_without_the_fourteen_key_is_read_again_once(self):
        from threads.universe_threads import _reversal_due
        day = "2026-12-15"
        never = lambda t, d: False  # noqa: E731 -- not settled: only the missing key counts
        old = {"ticker": "005930", "quote_day": day, "reversal_day": day,
               "changes": {"reversal": {"date": day}, "atr": {"date": day}}}
        self.assertTrue(_reversal_due(old, never))
        new = {**old, "changes": {**old["changes"], "atr14": {"date": day}}}
        self.assertFalse(_reversal_due(new, never))
        self.assertFalse(_reversal_due({**old, "change_mode": "bp"}, never))
        self.assertFalse(_reversal_due({**old, "is_index": True}, never))


def _row(ticker, rank20, rank14):
    base = {"pct": 3.0, "low": 1.0, "high": 5.0, "n": 252, "date": "2026-12-15"}
    return {"ticker": ticker, "name": ticker, "market": "KOSPI", "price": 1.0,
            "changes": {"atr": {**base, "rank": rank20, "period": 20},
                        "atr14": {**base, "rank": rank14, "period": 14}}}


@pytest.mark.ui
class TestTableFollowsThePeriod(unittest.TestCase):
    def test_header_cell_and_filter(self):
        from ui.universe_columns import COL_ATR
        from ui.universe_table import StockTable
        from ui.universe_views import matches
        table = StockTable()
        rows = [_row("A", 0.9, 0.3), _row("B", 0.2, 0.85)]
        table.load_data(rows)
        state = {"market": "ALL", "status": "", "search": "", "ranges": {"atr": [80, None]}}

        def kept():
            return [v["ticker"] for v in table.all_row_values() if matches(v, state)]
        self.assertEqual(table.horizontalHeaderItem(COL_ATR).text(), "ATR%(20)")
        self.assertEqual(kept(), ["A"])
        table.set_atr_period(14)
        table.load_data(rows)
        self.assertEqual(table.horizontalHeaderItem(COL_ATR).text(), "ATR%(14)")
        self.assertEqual(kept(), ["B"])
        self.assertIn("ATR(14)", table.item(0, COL_ATR).toolTip())
        self.assertEqual(table.item(1, COL_ATR).data(Qt.ItemDataRole.UserRole)["pos_label"], "85%")

    def test_a_cached_row_without_fourteen_shows_no_bar(self):
        from ui.universe_columns import COL_ATR
        from ui.universe_table import StockTable
        table = StockTable()
        table.set_atr_period(14)
        row = _row("A", 0.9, 0.3)
        del row["changes"]["atr14"]
        table.load_data([row])
        self.assertIsNone(table.item(0, COL_ATR).data(Qt.ItemDataRole.UserRole))


@pytest.mark.ui
class TestToolbarCombo(unittest.TestCase):
    def test_combo_restores_saves_and_redraws(self):
        from PyQt6.QtWidgets import QHBoxLayout
        from ui import universe_tab
        from ui.universe_table import StockTable
        tab = universe_tab.UniverseTab.__new__(universe_tab.UniverseTab)
        tab.table = StockTable()
        tab._build_atr_period_combo(QHBoxLayout())
        combo = tab.atr_period_combo
        self.assertEqual([combo.itemData(i) for i in range(combo.count())], [14, 20])
        self.assertEqual(combo.currentData(), 20)
        for saved, want in ((14, 14), (20, 20), (7, 20), ("x", 20)):
            tab.custom_settings = {"atr_period": saved}
            tab._restore_atr_period()
            self.assertEqual((combo.currentData(), tab.table.atr_period), (want, want), msg=saved)
        tab.custom_settings, tab.all_data = {}, [_row("A", 0.9, 0.3)]
        tab.save_custom_settings, tab._reload_table, tab.filter_table = MagicMock(), MagicMock(), MagicMock()
        tab._on_atr_period_chosen(combo.findData(14))
        self.assertEqual((tab.custom_settings["atr_period"], tab.table.atr_period), (14, 14))
        tab.save_custom_settings.assert_called_once()
        tab._reload_table.assert_called_once()
        tab.filter_table.assert_called_once()
        tab._on_atr_period_chosen(combo.findData(14))                  # the same pick: nothing again
        tab._reload_table.assert_called_once()


@pytest.mark.ui
class TestChartFollowsThePeriod(unittest.TestCase):
    def _open(self, host, made):
        from ui import universe_tab

        def make(*args):
            made.append(_FakeThread(*args))
            return made[-1]
        with patch.object(universe_tab, "AtrHistoryThread", side_effect=make):
            host._on_atr_chart_requested("005930")

    def test_open_window_asks_again_for_another_period(self):
        from data.indicators import atr_history
        host, made = _host(atr_date="2025-12-31"), []
        host.all_data[0]["changes"]["atr14"] = {"date": "2025-12-31"}
        self._open(host, made)
        dlg = host._atr_dialogs["005930"]
        host._on_atr_history_loaded({**atr_history(_ohlc(), "005930")}, "", "005930", 1)
        self._open(host, made)                                  # same period and session: only raised
        self.assertEqual(len(made), 1)
        host.table.atr_period = 14
        self._open(host, made)
        self.assertEqual(made[-1].args, ("005930", 2, 14))
        self.assertTrue(dlg.windowTitle().endswith("ATR%(14)"))
        host._on_atr_history_loaded(atr_history(_ohlc(), "005930", period=14), "", "005930", 2)
        self.assertIn("ATR(14) / 종가", dlg.chart._ax.get_title(loc="left"))
        self.assertTrue(dlg.chart.hover_text(3).splitlines()[1].startswith("ATR(14)%"))
        _close(dlg)


class TestReviewCodex(unittest.TestCase):
    """code review/codex.md 2026-12-16 on the period choice (docs/ui.md 8.181)."""

    THU = "2026-12-10"
    WED = "2026-12-09"

    def _tick(self, rows, now, answers):
        """One UniverseLightweightFetchThread tick at `now` (KST) with the shown price
        unchanged; fetch_historical_changes answers from `answers` in turn."""
        from datetime import date as _d
        from zoneinfo import ZoneInfo
        from data import indicators
        from data.quotes import Quote
        from threads import universe_threads
        now = now.replace(tzinfo=ZoneInfo("Asia/Seoul"))
        done = []
        t = universe_threads.UniverseLightweightFetchThread(rows)
        t.finished_all.connect(done.append)
        real = indicators.session_settled
        quotes = {r["ticker"]: Quote(100.0, 100.0, _d.fromisoformat(self.THU), "naver") for r in rows}
        with patch("data_fetcher.get_kr_quotes", return_value=quotes), \
                patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
                patch("data_fetcher.session_settled", side_effect=lambda tk, d: real(tk, d, now)), \
                patch.object(indicators, "_session_clock", return_value=now.replace(tzinfo=None)), \
                patch("data_fetcher.fetch_historical_changes", side_effect=answers) as changes:
            t.run()
        return done[0], changes.call_count

    def _old_row(self, **kw):
        return {"ticker": "005930", "market": "KOSPI", "price": 100.0, "currency": "₩", "market_cap": 1e12,
                "cap_price": 100.0, "quote_day": self.THU,
                "changes": {"1d": 1.0, "reversal": {"date": self.WED, "code": 0}, "atr": {"date": self.WED}},
                **kw}

    def _full(self, day):
        return {"1d": 2.0, "reversal": {"date": day, "code": 0}, "atr": {"date": day}, "atr14": {"date": day}}

    def test_1_a_failed_catch_up_keeps_the_old_changes_and_retries(self):
        from datetime import datetime
        noon = datetime(2026, 12, 10, 12, 0)
        row = self._old_row(reversal_day=self.THU)
        (row,), calls = self._tick([row], noon, [{"1d": None}])          # no bars: defaults only
        self.assertEqual(calls, 1)
        self.assertEqual((row["changes"]["1d"], row["changes"]["atr"]), (1.0, {"date": self.WED}))
        self.assertEqual(row["reversal_day"], self.THU)                   # as it was
        (row,), calls = self._tick([row], noon, [self._full(self.WED)])  # tried again, filled
        self.assertEqual((calls, row["changes"]["atr14"]), (1, {"date": self.WED}))

    def test_2_a_catch_up_before_the_settle_does_not_mark_the_session_done(self):
        from datetime import datetime
        row = self._old_row()
        (row,), calls = self._tick([row], datetime(2026, 12, 10, 12, 0), [self._full(self.WED)])
        self.assertEqual(calls, 1)
        self.assertNotIn("reversal_day", row)
        (row,), calls = self._tick([row], datetime(2026, 12, 10, 20, 45), [self._full(self.THU)])
        self.assertEqual(calls, 1)
        self.assertEqual((row["changes"]["atr"]["date"], row["changes"]["atr14"]["date"],
                          row["changes"]["reversal"]["date"], row["reversal_day"]), (self.THU,) * 4)

    def test_3_both_periods_end_on_one_session(self):
        from data import indicators
        df = _ohlc()
        with patch.object(indicators, "session_settled", side_effect=[False, True]) as settled:
            got = indicators.atr_percentiles(df, "005930")
        self.assertEqual(settled.call_count, 1)
        self.assertEqual(got[14]["date"], got[20]["date"])
        self.assertEqual(got[14]["date"], "2025-12-30")                   # the unsettled 12-31 is out for both

    def _chart_host(self, period):
        host, made = _host(atr_date="2025-12-31"), []
        host.table.atr_period = period
        host.all_data[0]["changes"]["atr14"] = {"date": "2025-12-31"}
        return host, made

    def _open(self, host, made):
        TestChartFollowsThePeriod._open(None, host, made)

    @pytest.mark.ui
    def test_4_a_failed_answer_can_be_asked_again(self):
        host, made = self._chart_host(14)
        self._open(host, made)
        host._on_atr_history_loaded(None, "network down", "005930", 1)
        dlg = host._atr_dialogs["005930"]
        self.assertFalse(dlg.loading)
        self._open(host, made)
        self.assertEqual(made[-1].args, ("005930", 2, 14))
        self._open(host, made)                                            # now loading: only raised
        self.assertEqual(len(made), 2)
        _close(dlg)

    @pytest.mark.ui
    def test_5_the_loading_line_names_the_period(self):
        host, made = self._chart_host(14)
        self._open(host, made)
        dlg = host._atr_dialogs["005930"]
        self.assertTrue(dlg.windowTitle().endswith("ATR%(14)"))
        self.assertEqual(dlg.chart._drawn, "ATR%(14) 불러오는 중")
        host.table.atr_period = 20                                        # switched while loading
        self._open(host, made)
        self.assertEqual(made[-1].args, ("005930", 2, 20))
        self.assertTrue(dlg.windowTitle().endswith("ATR%(20)"))
        self.assertEqual(dlg.chart._drawn, "ATR%(20) 불러오는 중")
        _close(dlg)

    @pytest.mark.ui
    def test_6_a_saved_float_period_is_the_integer_one(self):
        from PyQt6.QtWidgets import QHBoxLayout
        from ui import universe_tab
        from ui.universe_columns import COL_ATR
        from ui.universe_table import StockTable
        tab = universe_tab.UniverseTab.__new__(universe_tab.UniverseTab)
        tab.table = StockTable()
        tab._build_atr_period_combo(QHBoxLayout())
        for saved, want in ((14.0, 14), (20.0, 20), (True, 20)):
            tab.custom_settings = {"atr_period": saved}
            tab._restore_atr_period()
            self.assertIs(type(tab.table.atr_period), int, msg=saved)
            self.assertEqual(tab.table.atr_period, want, msg=saved)
        tab.custom_settings = {"atr_period": 14.0}
        tab._restore_atr_period()
        tab.table.load_data([_row("A", 0.9, 0.3)])
        self.assertEqual(tab.table.horizontalHeaderItem(COL_ATR).text(), "ATR%(14)")
        self.assertEqual(tab.table.item(0, COL_ATR).data(Qt.ItemDataRole.UserRole)["pos_label"], "30%")
