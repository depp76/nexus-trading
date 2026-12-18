"""tests/test_chart_overlays.py — docs/ma60_unification_2026-11-18.md step
[1b]: the strategy.signal_api chart overlays (1.7). The breakout channel on
the stock chart and the L1 regime shading on the index window must equal the
signals.py arrays the backtest uses; provisional (intraday / unfinished-week)
values are flagged; providers without the optional methods give nothing.
Synthetic prices only; no network."""
import pytest
import unittest
from datetime import date

import numpy as np
import polars as pl
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

import i18n  # noqa: E402
from strategy.trend_following.config import StrategyParams  # noqa: E402
from strategy.trend_following.signal_provider import breakout_channel  # noqa: E402
from tests.strategy.trend_following.helpers import business_days  # noqa: E402
from ui.dialogs.stock_ma import StockMaDialog  # noqa: E402

P = StrategyParams()


def _ohlc(n=300, seed=5, first=date(2025, 1, 2)):
    days = business_days(first, n)
    rng = np.random.default_rng(seed)
    close = 1000 * np.cumprod(1 + rng.normal(0.0005, 0.02, n))
    high = close * (1 + rng.random(n) * 0.02)
    low = close * (1 - rng.random(n) * 0.02)
    return pl.DataFrame({"Date": days, "Open": close, "High": high, "Low": low, "Close": close,
                         "Volume": np.full(n, 1e6)})


def _arr(line):
    return np.array([np.nan if v is None else v for v in line.values])


def _compact_v(d, key):
    """The end label's compact value of `key` at the right edge."""
    from ui.dialogs.stock_ma_helpers import _compact
    return _compact(float(d._end_labels[key].xy[1]))


@pytest.mark.ui
class TestStockChartChannel(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from data.indicators import _compute_indicators, add_chart_mas
        raw = _ohlc(n=400, first=date(2025, 1, 2))
        cls.df = add_chart_mas(_compute_indicators(raw.with_columns(pl.col("Date").cast(pl.Datetime)), (20,)))
        cls.ov = breakout_channel(raw["Date"], raw["High"], raw["Low"], P, provisional_last=True)

    def test_toggle_is_off_by_default_and_switches_both_lines(self):
        d = StockMaDialog("005930", "Samsung", "KOSPI", self.df, overlays=self.ov)
        cb = d._series_buttons["CH"]
        self.assertEqual(cb.text(), "돌파 채널")
        self.assertFalse(cb.isChecked())
        self.assertIn("당일 제외", cb.toolTip())
        self.assertFalse(d._lines["CH_HI"].get_visible() or d._lines["CH_LO"].get_visible())
        cb.click()
        self.assertTrue(d._lines["CH_HI"].get_visible() and d._lines["CH_LO"].get_visible())
        self.assertEqual(d._lines["CH_HI"].get_drawstyle(), "steps-post")
        np.testing.assert_array_equal(d._lines["CH_HI"].get_ydata(), _arr(self.ov[0]))   # NaN gaps kept
        self.assertTrue({"CH_HI", "CH_LO"} <= set(d._end_labels))
        self.assertEqual(d._end_labels["CH_HI"].get_text(), f"20일 최고 {_compact_v(d, 'CH_HI')}")
        self.assertTrue(d._end_labels["CH_LO"].get_text().startswith("10일 최저 "))
        d._set_cursor(len(d._x) - 1)
        self.assertTrue(d._hover["CH_LO"][1].get_text().endswith("잠정(장중)"))
        d._set_cursor(200)
        self.assertEqual(d._hover["CH_LO"][1].get_text(), f"직전 10일 최저가 {self.ov[1].values[200]:,.0f}")
        lo, hi = d._panel_axes["price"].get_ylim()                        # autoscale holds the channel
        vis = d._visible_mask()
        self.assertLessEqual(lo, np.nanmin(d._lines["CH_LO"].get_ydata()[vis]))
        self.assertGreaterEqual(hi, np.nanmax(d._lines["CH_HI"].get_ydata()[vis]))
        cb.click()
        self.assertNotIn("CH_HI", d._end_labels)
        self.assertFalse(any(a.get_visible() for a in d._overlay_prov_artists))
        d.close()

    def test_no_overlays_no_toggle(self):
        d = StockMaDialog("AAPL", "Apple", "NASDAQ 100", self.df, overlays=[])
        self.assertNotIn("CH", d._series_buttons)
        self.assertNotIn("CH_HI", d._lines)
        d.close()

    def test_english(self):
        i18n.set_language("en")
        try:
            ov = breakout_channel(self.ov[0].dates, self.df["High"], self.df["Low"], P)
            # (the menu caption is a module constant: the app's language switch re-imports it)
            d = StockMaDialog("005930", "Samsung", "KOSPI", self.df, overlays=ov)
            d._set_series("CH", True)
            self.assertTrue(d._end_labels["CH_HI"].get_text().startswith("20d high "))
            d._set_cursor(len(d._x) - 1)
            self.assertTrue(d._hover["CH_HI"][1].get_text().startswith("Prior 20-day high "))
            d.close()
        finally:
            i18n.set_language("ko")


if __name__ == "__main__":
    unittest.main()
