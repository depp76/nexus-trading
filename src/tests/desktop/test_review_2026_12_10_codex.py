"""tests/test_review_2026_12_10_codex.py — the seven Universe findings of code
review/codex.md 2026-12-10 (docs/ui.md 8.128): price, PER, changes and market of
a row on one basis, and a missing figure never shown as 0."""
import pytest
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import polars as pl
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from data import indicators
from data.quotes import Quote
from ui.universe_views import matches

_app = QApplication.instance() or QApplication([])

THU = date(2026, 12, 10)
WED = date(2026, 12, 9)
NOW = datetime(2026, 12, 10, 10, 0)


def _frame(closes, end=WED):
    days = [end - timedelta(days=len(closes) - 1 - i) for i in range(len(closes))]
    c = [float(x) for x in closes]
    return pl.DataFrame({"Date": days, "Open": c, "High": c, "Low": c, "Close": c, "Volume": [1.0] * len(c)})


class _Clock(unittest.TestCase):
    def setUp(self):
        p = patch.object(indicators, "_session_clock", return_value=NOW)
        p.start()
        self.addCleanup(p.stop)


class TestNewSessionAtTheSamePrice(_Clock):
    """The first tick of a session whose price is still the last close."""

    def _tick(self, row, kr=None, us=None):
        from threads.universe_threads import UniverseLightweightFetchThread
        done = []
        t = UniverseLightweightFetchThread([row])
        t.finished_all.connect(done.append)
        with patch("data_fetcher.get_kr_quotes", return_value=kr or {}), \
                patch("data_fetcher.fetch_us_quotes", return_value=us or {}), \
                patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
                patch.object(indicators, "get_historical_data", return_value=_frame([90, 100])), \
                patch("data_fetcher.get_valuation_history", return_value=_frame([90, 100])):     # US rows (8.154)
            t.run()
        return done[0][0]

    def test_kr(self):
        row = {"ticker": "005930", "market": "KOSPI", "price": 100.0, "currency": "₩",
               "changes": {"1d": 11.1}, "quote_day": "2026-12-09"}
        self.assertEqual(self._tick(row, kr={"005930": Quote(100.0, 100.0, THU, "naver")})["changes"]["1d"], 0.0)

    def test_us(self):
        row = {"ticker": "X", "market": "S&P500", "price": 1e5, "usd_price": 100.0, "currency": "$",
               "changes": {"1d": 5.0}, "quote_day": "2026-12-09"}
        out = self._tick(row, us={"X": (100.0, THU)})
        self.assertEqual((out["changes"]["1d"], out["quote_day"]), (0.0, "2026-12-10"))


class TestMissingChanges(_Clock):
    def _table(self, *rows):
        from ui.universe_table import StockTable
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.load_data([dict({"name": r["ticker"], "market": "KOSPI", "price": 100.0, "market_cap": 1e12,
                               "currency": "₩"}, **r) for r in rows], {})
        return table, {table._row_identity(i)["ticker"]: i for i in range(table.rowCount())}


    @pytest.mark.ui
    def test_table_and_filter_tell_missing_from_flat(self):
        from ui.universe_columns import COL_CHG, COL_M6, COL_TREND
        periods = ("1d", "1w", "2w", "1m", "3m", "6m")
        table, at = self._table(
            {"ticker": "NEW", "changes": {"1d": 0.0, "1w": 2.0}},
            {"ticker": "HALT", "changes": dict.fromkeys(periods, 0.0)},
            {"ticker": "FAIL", "changes": dict.fromkeys(periods)})
        def text(t, col):
            return table.item(at[t], col).text()
        self.assertEqual((text("NEW", COL_CHG), text("NEW", COL_M6)), ("+0.0%", "-"))
        self.assertEqual((text("HALT", COL_CHG), text("HALT", COL_M6)), ("+0.0%", "+0.0%"))
        self.assertEqual((text("FAIL", COL_CHG), text("FAIL", COL_M6)), ("-", "-"))
        # Oldest to now (docs/ui.md 8.129): only the price a week ago and now are known.
        self.assertEqual(table.item(at["NEW"], COL_TREND).data(Qt.ItemDataRole.UserRole)["points"],
                         [None, None, None, None, 1 / 1.02, 1.0])
        flat = {"market": "ALL", "ranges": {"m6": [-1, 1]}}
        self.assertEqual([t for t in at if matches(table.row_values(at[t]), flat)], ["HALT"])

    @pytest.mark.ui
    def test_trend_cells_with_gaps_paint(self):
        from ui.universe_columns import COL_TREND
        table, _ = self._table({"ticker": "A", "changes": {"1w": 2.0, "2w": -1.0}},
                               {"ticker": "B", "changes": {"1w": 2.0}}, {"ticker": "C", "changes": {}})
        table.resize(2400, 300)
        for i in range(table.rowCount()):
            self.assertFalse(table.visualItemRect(table.item(i, COL_TREND)).isEmpty())
        self.assertFalse(table.grab().isNull())

    def test_history_position_row_keeps_zero(self):
        from threads.account_threads import PositionPriceFetchThread
        thread = type("T", (), {"_skip_fetch": [False]})()
        with patch("data_fetcher.fetch_historical_changes", return_value={"1w": 1.0, "2w": None, "1m": None}):
            self.assertEqual(PositionPriceFetchThread._trend_changes(thread, 0, "A", "005930", 100.0), (1.0, 0.0, 0.0))


@pytest.mark.ui
class TestRangeEnds(unittest.TestCase):
    def _ends(self, low, high, price, **item):
        from ui.universe_columns import COL_RANGE52W
        from ui.universe_table import StockTable
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.load_data([{"ticker": "T", "name": "T", "market": "Index", "price": price, "market_cap": 0,
                          "changes": {"52w_low": low, "52w_high": high}, **item}], {})
        data = table.item(0, COL_RANGE52W).data(Qt.ItemDataRole.UserRole)
        return data["low"], data["high"]

    def test_ends_keep_the_unit_of_the_row(self):
        self.assertEqual(self._ends(3.10, 3.40, 3.2, is_index=True, change_mode="bp", currency="%"), ("3.10", "3.40"))
        self.assertEqual(self._ends(0.61, 0.94, 900.0, usd_price=0.7, market="NASDAQ 100", currency="$"),
                         ("0.61", "0.94"))
        self.assertEqual(self._ends(96.22, 105.04, 104.6, is_index=True), ("96.22", "105.0"))
        self.assertEqual(self._ends(6343.72, 7818.93, 7258.0, is_index=True), ("6,344", "7,819"))
        self.assertEqual(self._ends(33750.0, 69100.0, 39000.0, market="KOSPI", currency="₩"), ("33,750", "69,100"))
        self.assertEqual(self._ends(85.0, 640.0, 90.0, market="KOSDAQ", currency="₩"), ("85", "640"))


if __name__ == "__main__":
    unittest.main()
