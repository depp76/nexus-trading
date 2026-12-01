"""tests/test_review_2026_12_01_guards.py — the small guards from the 2026-12-01 Gemini review
(reviews/gemini.md P1): a 0 / NaN quote for a recently closed position, "nan" / "inf" in the
Trading History money fields, a dart.db connection left open by a failed migration, and an
all-null USD/KRW history. The DART as_of format is in test_dart.TestSyncAndQuery."""
import math
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

import polars as pl
from PyQt6.QtWidgets import QApplication

from tests.test_trade_db import TempDBMixin

app = QApplication.instance() or QApplication([])


class _TabMixin(TempDBMixin):
    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab


class TestClosedPositionQuote(_TabMixin, unittest.TestCase):
    def test_a_missing_quote_keeps_the_last_price_and_pl(self):
        tab = self._tab()
        closed = {"ticker": "005930", "curr_days": 5, "curr_price": 110.0, "sell_price": 100.0, "curr_pl_pct": 10.0}
        tab._open_data, tab._closed_data = [], [closed]
        with patch.object(tab, "_refresh_summary"), patch.object(tab, "_apply_filter"):
            for no_quote in (0.0, math.nan, None):
                with self.subTest(price=no_quote):
                    tab._on_realtime_prices_fetched({"005930": no_quote}, True)
                    self.assertEqual((closed["curr_price"], closed["curr_pl_pct"]), (110.0, 10.0))
            tab._on_realtime_prices_fetched({"005930": 120.0}, True)          # a real quote still applies
        self.assertEqual(closed["curr_price"], 120.0)
        self.assertAlmostEqual(closed["curr_pl_pct"], 20.0)

    def test_open_positions_ignore_nan_too(self):
        tab = self._tab()
        held = {"ticker": "005930", "curr_price": 110.0}
        tab._open_data, tab._closed_data = [held], []
        with patch.object(tab, "_refresh_summary"), patch.object(tab, "_apply_filter"):
            tab._on_realtime_prices_fetched({"005930": math.nan}, True)
        self.assertEqual(held["curr_price"], 110.0)


class TestMoneyFields(_TabMixin, unittest.TestCase):
    def test_non_finite_text_counts_as_zero(self):
        tab = self._tab()
        for text in ("nan", "inf", "-inf", "NaN", "1e999"):
            with self.subTest(text=text):
                tab._deposit_edit.setText(text)
                tab._cma_edit.setText(text)
                self.assertEqual((tab._get_deposit(), tab._get_cma()), (0.0, 0.0))
        tab._deposit_edit.setText("1,234")
        self.assertEqual(tab._get_deposit(), 1234.0)

    def test_total_asset_signal_stays_finite(self):
        tab = self._tab()
        sent = []
        tab.total_asset_updated.connect(lambda *a: sent.append(a))
        tab._deposit_edit.setText("nan")
        tab._cma_edit.setText("inf")
        tab._refresh_summary()
        self.assertTrue(sent)
        for args in sent:
            for v in args:
                if isinstance(v, float):
                    self.assertTrue(math.isfinite(v), args)


class TestDartConnectClosesOnFailure(unittest.TestCase):
    def test_a_failed_migration_closes_the_connection(self):
        from data.dart import store
        opened = []
        real_connect = sqlite3.connect

        def tracking_connect(*a, **kw):
            conn = real_connect(*a, **kw)
            opened.append(conn)
            return conn

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dart.db")
            with patch.object(store.sqlite3, "connect", side_effect=tracking_connect), \
                    patch.object(store, "_migrate", side_effect=sqlite3.OperationalError("disk I/O error")), \
                    self.assertRaises(sqlite3.OperationalError):
                store.connect(path)
            self.assertEqual(len(opened), 1)
            with self.assertRaises(sqlite3.ProgrammingError):        # closed: any use raises
                opened[0].execute("SELECT 1")


class TestFxAllNull(unittest.TestCase):
    def test_an_all_null_history_is_the_intended_runtime_error(self):
        import strategy.trend_following.dataset as dsmod
        fx = pl.DataFrame({"Date": [date(2024, 1, 2), date(2024, 1, 3)], "Close": [None, None]},
                          schema={"Date": pl.Date, "Close": pl.Float64})
        with patch.object(dsmod, "get_usd_krw_history", return_value=fx), \
                self.assertRaisesRegex(RuntimeError, "USD/KRW history unavailable"):
            dsmod._load_fx(("NASDAQ",), date(2024, 12, 31), lambda *_a: None)


if __name__ == "__main__":
    unittest.main()
