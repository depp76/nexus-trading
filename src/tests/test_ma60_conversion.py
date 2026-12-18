"""tests/test_ma60_conversion.py — 2026-11-18 (user direction, spec v07 10-13):
every remaining MA50 became MA60 -- the long divergence ratio (data and the MA
chart's divergence panel), the Universe "MA60 Div" column / range filter, and
saved views that filtered "MA50 Div" are moved to "MA60 Div" when read."""
import unittest
from datetime import date, timedelta

import numpy as np
import polars as pl


from data.indicators import _compute_indicators, fetch_historical_changes  # noqa: E402


def _frame(n=120):
    close = 100 * np.cumprod(1 + np.random.default_rng(2).normal(0.001, 0.02, n))
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(n)]
    return pl.DataFrame({"Date": days, "Open": close, "High": close, "Low": close, "Close": close,
                         "Volume": np.full(n, 1e5)})


class TestData(unittest.TestCase):

    def test_divergence_is_against_ma60(self):
        df = _compute_indicators(_frame(), (20,))
        close = df["Close"].to_numpy()
        self.assertNotIn("MA50", df.columns)
        self.assertNotIn("MA50_Div", df.columns)
        self.assertAlmostEqual(df["MA60"][-1], close[-60:].mean())
        self.assertAlmostEqual(df["MA60_Div"][-1], close[-1] / close[-60:].mean() * 100)

    def test_a_60_in_windows_is_not_repeated(self):
        df = _compute_indicators(_frame(), (10, 20, 60))          # fetch_stock_ma_multi's default
        self.assertEqual([c for c in df.columns if c.startswith("MA") and not c.endswith("Div")],
                         ["MA10", "MA20", "MA60"])

    def test_universe_changes_key(self):
        f = _frame(80)
        cp = float(f["Close"][-1])
        ch = fetch_historical_changes("T", cp, f, mode="pct")
        self.assertAlmostEqual(ch["ma60_div"], cp / f["Close"].to_numpy()[-60:].mean() * 100)
        self.assertNotIn("ma50_div", ch)
        short = fetch_historical_changes("T", cp, _frame(55), mode="pct")
        self.assertEqual(short["ma60_div"], 0.0)                   # fewer than 60 closes: "-"


if __name__ == "__main__":
    unittest.main()
