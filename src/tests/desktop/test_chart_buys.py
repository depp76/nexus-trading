"""tests/test_chart_buys.py — the MA chart's stars for the purchases still held
(docs/ui.md 8.137): which lots, their price in the chart's units, and where the
dialog draws them. Synthetic data only; no network."""
import pytest
import unittest
from datetime import date, timedelta

import numpy as np
import polars as pl
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from portfolio.chart_buys import ChartBuy  # noqa: E402
from tests.desktop.test_stock_ma_dialog import _df  # noqa: E402
from ui.dialogs.stock_ma import StockMaDialog  # noqa: E402


@pytest.mark.ui
class TestStars(unittest.TestCase):
    """_df(): 400 daily bars from 2025-01-01."""

    def _dialog(self, *buys, df=None):
        return StockMaDialog("005930", "Samsung", "KOSPI", _df() if df is None else df, buys=list(buys))

    @staticmethod
    def _day(i):
        return (date(2025, 1, 1) + timedelta(days=i)).isoformat()

    @staticmethod
    def _stars(d):
        return [(round(float(x)), float(y)) for x, y in d._buy_stars.get_xydata()]

    def test_no_purchase_no_star(self):
        self.assertIsNone(self._dialog()._buy_stars)

    def test_star_sits_at_the_day_and_price(self):
        d = self._dialog(ChartBuy(self._day(390), 100500.0, 3))
        self.assertEqual(d._buy_stars.get_marker(), "*")
        self.assertEqual(self._stars(d), [(round(float(d._x[390])), 100500.0)])

    def test_days_without_a_bar(self):
        """After the last bar: the last one. Before the first: none."""
        d = self._dialog(ChartBuy(self._day(-5), 100500.0, 3), ChartBuy(self._day(402), 100600.0, 3))
        d._apply_period("All")
        self.assertEqual(self._stars(d), [(round(float(d._x[399])), 100600.0)])
        # A holiday takes the bar before it.
        d = self._dialog(ChartBuy(self._day(390), 100500.0, 3),
                         df=_df().filter(pl.col("Date").dt.date() != date(2025, 1, 1) + timedelta(days=390)))
        self.assertEqual(self._stars(d)[0][0], round(float(d._x[389])))

    def test_stars_follow_the_view_and_fit_the_axis(self):
        close = _df()["Close"].to_numpy()
        high = float(close.max()) * 1.5
        d = self._dialog(ChartBuy(self._day(395), high, 3), ChartBuy(self._day(10), 100500.0, 3))
        d._apply_period("1M")
        self.assertEqual([y for _x, y in self._stars(d)], [high])
        self.assertGreater(d._panel_axes["price"].get_ylim()[1], high)
        d._apply_period("All")
        self.assertEqual(sorted(y for _x, y in self._stars(d)), sorted([high, 100500.0]))
        d._set_xlim(float(d._x[100]), float(d._x[200]))
        self.assertEqual(self._stars(d), [])
        self.assertLess(d._panel_axes["price"].get_ylim()[1], high)
        self.assertTrue(np.isfinite(d._panel_axes["price"].get_ylim()).all())

    def test_hover_names_the_purchase(self):
        d = self._dialog(ChartBuy(self._day(390), 100500.0, 3))
        d._set_cursor(390)
        marker, ann = d._hover["BUY0"]
        self.assertEqual(ann.get_text(), f"매입 {self._day(390)} · 100,500 · 3주")
        self.assertTrue(ann.get_visible())
        self.assertFalse(marker.get_visible())            # the star is the marker
        d._set_cursor(300)
        self.assertFalse(ann.get_visible())


if __name__ == "__main__":
    unittest.main()
