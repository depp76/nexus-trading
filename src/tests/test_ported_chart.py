"""tests/test_ported_chart.py -- the MA chart's data (services.chart.load_stock_chart
and data.market.fetch_stock_ma_multi's warm-up) tested without Qt.

Ported on 2026-12-18 from desktop tests that reached this code through
threads/chart_threads.py's StockMaThread (which emits load_stock_chart's
StockChart: df, error, side, overlays, buys) or built a StockMaDialog on the
frame. Each test names the desktop test it was ported from. No network."""
import datetime as dt
import threading
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import numpy as np
import polars as pl

from data import market
from services import chart as cs


def _together(n):
    """A function each of `n` concurrent callers must reach before any goes on."""
    barrier = threading.Barrier(n, timeout=5)
    return lambda: barrier.wait()


def _frame(closes, start=dt.date(2026, 1, 5)):
    days = [start + dt.timedelta(days=i) for i in range(len(closes))]
    return pl.DataFrame({"Date": days, "Open": closes, "High": closes, "Low": closes,
                         "Close": closes, "Volume": [1.0] * len(closes)})


class TestStockChartAtOnce(unittest.TestCase):
    """code review/gemini.md 2026-12-12 P2: the investor flows beside the price frame."""

    def test_investor_flows_beside_the_price_frame(self):
        """Ported from tests.desktop.test_perf_2026_12_12_data.TestStockMaAtOnce.
        test_investor_flows_beside_the_price_frame."""
        import data_fetcher
        from data import history
        meet = _together(2)
        seen = {}

        def frame(ticker, market, windows=(20,)):
            meet()
            return _frame([1.0, 2.0]), None

        def flows(ticker, days=60):
            meet()
            seen["fallback"] = history._KIS_FALLBACK.get()
            return [{"date": "2026-01-05"}]
        with patch.object(cs, "fetch_stock_ma_multi", side_effect=frame), \
                patch.object(cs, "attach_market_index", side_effect=lambda df, m: df), \
                patch.object(data_fetcher, "fetch_investor_trend", side_effect=flows), \
                patch.object(cs, "stock_chart_overlays", return_value=[]), \
                patch.object(cs, "held_buys", return_value=[]):
            got = cs.load_stock_chart("005930", "KOSPI")
        self.assertEqual(got.error, "")
        self.assertEqual(got.side, [{"date": "2026-01-05"}])
        self.assertEqual(got.df["Close"].to_list(), [1.0, 2.0])
        self.assertTrue(seen["fallback"])

    def test_a_failed_side_fetch_is_still_the_chart_s_error(self):
        """Ported from tests.desktop.test_perf_2026_12_12_data.TestStockMaAtOnce.
        test_a_failed_side_fetch_is_still_the_chart_s_error."""
        import data_fetcher
        with patch.object(cs, "fetch_stock_ma_multi", return_value=(_frame([1.0]), None)), \
                patch.object(cs, "attach_market_index", side_effect=lambda df, m: df), \
                patch.object(data_fetcher, "fetch_investor_trend", side_effect=RuntimeError("flows")):
            got = cs.load_stock_chart("005930", "KOSPI")
        self.assertIsNone(got.df)
        self.assertEqual(got.error, "flows")
        self.assertEqual((got.side, got.overlays, got.buys), ([], [], []))


def _history(first: date, last: date = None, seed: int = 3) -> pl.DataFrame:
    """Weekday OHLCV bars from `first` to `last` (today)."""
    last = last or datetime.now().date()
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    days = [d for d in days if d.weekday() < 5]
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

    def test_new_listing_keeps_the_gap(self):
        """Ported from tests.desktop.test_chart_ma_warmup.TestStockFetchWarmup.
        test_new_listing_keeps_the_gap_and_greys_out_the_menu (its data part; the
        greyed-out MA200 menu item is the desktop dialog's): a longer request that
        finds nothing older stops, and the averages without enough bars stay empty."""
        hist = _history(datetime.now().date() - timedelta(days=150))     # ~107 sessions
        loader = _Loader(hist)
        with patch.object(market, "_load_ohlcv_window", loader):
            df, err = market.fetch_stock_ma_multi("005930", "KOSPI", windows=(20,), days=1825)
        self.assertIsNone(err)
        self.assertEqual(len(loader.calls), 2)                      # a longer request found nothing older
        self.assertEqual(df.get_column("SMA200").null_count(), df.height)
        self.assertEqual(df.get_column("SMA20")[:19].null_count(), 19)
        self.assertEqual(df.get_column("SMA20")[19:].null_count(), 0)


if __name__ == "__main__":
    unittest.main()
