"""tests/test_chart_ma_warmup.py — docs/ma60_unification_2026-11-18.md step
[1a]: the MA chart's MA20 / MA60 / MA200 (MA10 gone; MA50 too since spec v07), strict chart
averages (min_samples=window) with warm-up history loaded ahead of the first
shown day and the divergence / RSI values unchanged (the major-index series'
60 / 200-day lines, data.market.fetch_index_mas, were removed with their last
caller on 2026-12-12). Synthetic prices only; the loader is patched."""
import pytest
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import numpy as np
import polars as pl
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

import i18n  # noqa: E402
from data import market  # noqa: E402
from ui.dialogs.stock_ma import StockMaDialog  # noqa: E402
from ui.dialogs.stock_ma_consts import _MA_KEYS, _SERIES  # noqa: E402


def _history(first: date, last: date = None, gap: tuple = None, seed: int = 3) -> pl.DataFrame:
    """Weekday OHLCV bars from `first` to `last` (today); `gap` = (from, to)
    leaves those dates out, like a long trading halt."""
    last = last or datetime.now().date()
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    days = [d for d in days if d.weekday() < 5 and not (gap and gap[0] <= d <= gap[1])]
    n = len(days)
    close = 1000 * np.cumprod(1 + np.random.default_rng(seed).normal(0.0004, 0.015, n))
    return pl.DataFrame({"Date": days, "Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": np.full(n, 1e5)})


class _Loader:
    """Stands in for data.market._load_ohlcv_window over one fixed history."""

    def __init__(self, hist: pl.DataFrame):
        self.hist, self.calls = hist, []

    def __call__(self, ticker, start, end=None):
        self.calls.append(start)
        df = self.hist.filter(pl.col("Date") >= date.fromisoformat(start))
        if end:
            df = df.filter(pl.col("Date") <= date.fromisoformat(end))
        return df


class TestStockFetchWarmup(unittest.TestCase):

    def _fetch(self, hist, days=1825):
        loader = _Loader(hist)
        with patch.object(market, "_load_ohlcv_window", loader):
            df, err = market.fetch_stock_ma_multi("005930", "KOSPI", windows=(20,), days=days)
        self.assertIsNone(err)
        return df, loader


    @pytest.mark.ui
    def test_new_listing_keeps_the_gap_and_greys_out_the_menu(self):
        hist = _history(datetime.now().date() - timedelta(days=150))     # ~107 sessions
        df, loader = self._fetch(hist)
        self.assertEqual(len(loader.calls), 2)                      # a longer request found nothing older
        self.assertEqual(df.get_column("SMA200").null_count(), df.height)
        self.assertEqual(df.get_column("SMA20")[:19].null_count(), 19)
        d = StockMaDialog("NEW", "New", "KOSPI", df)
        cb = d._series_buttons["MA200"]
        self.assertFalse(cb.isEnabled())
        self.assertEqual(cb.text(), "MA200 · 데이터 부족")
        self.assertTrue(d._series_buttons["MA20"].isEnabled())
        d.close()


@pytest.mark.ui
class TestStockChartMenu(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        hist = _history(date(2015, 1, 1))
        with patch.object(market, "_load_ohlcv_window", _Loader(hist)):
            cls.df, _ = market.fetch_stock_ma_multi("005930", "KOSPI", windows=(20,))

    def test_menu_end_labels_and_hover_have_ma60_ma200_not_ma10(self):
        self.assertEqual(_MA_KEYS, ("MA20", "MA60", "MA200"))
        self.assertNotIn("MA10", _SERIES)
        d = StockMaDialog("005930", "Samsung", "KOSPI", self.df)
        self.assertEqual([d._series_buttons[k].text() for k in _MA_KEYS], ["MA20", "MA60", "MA200"])
        self.assertNotIn("MA50", d._series_buttons)
        self.assertNotIn("SMA50", self.df.columns)
        self.assertNotIn("MA10", d._lines)
        for k in _MA_KEYS:
            d._set_series(k, True)
        self.assertEqual(set(d._end_labels), {"Close", *_MA_KEYS})
        d._set_cursor(len(d._x) - 10)
        shown = {k for k, (m, a) in d._hover.items() if m.get_visible() and a.get_visible()}
        self.assertTrue({"MA60", "MA200"} <= shown)
        self.assertNotIn("MA10", shown)
        # the lines are the strict SMA columns
        self.assertTrue(np.allclose(d._lines["MA200"].get_ydata(), self.df.get_column("SMA200").to_numpy(),
                                    equal_nan=True))
        d.close()

    def test_divergence_lines_keep_their_colours(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", self.df)
        self.assertEqual(d._lines["Div(20)"].get_color(), "#d1c5ff")
        self.assertEqual(d._lines["Div(60)"].get_color(), "#a993ff")      # the long divergence line: MA60
        d.close()

    def test_period_change_keeps_the_values(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", self.df)
        before = d._lines["MA200"].get_ydata().copy()
        for p in ("1M", "All", "3Y", "5Y", "10Y"):
            d._apply_period(p)
            self.assertTrue(np.allclose(d._lines["MA200"].get_ydata(), before, equal_nan=True), p)
        d.close()

    def test_not_enough_data_in_english(self):
        df = self.df.with_columns(pl.lit(None, dtype=pl.Float64).alias("SMA200"))
        i18n.set_language("en")
        try:
            d = StockMaDialog("NEW", "New", "KOSPI", df)
            self.assertEqual(d._series_buttons["MA200"].text(), "MA200 · not enough data")
            d.close()
        finally:
            i18n.set_language("ko")


if __name__ == "__main__":
    unittest.main()
