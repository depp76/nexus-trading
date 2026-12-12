"""Spec 9-33 / 9-34 (code review 2026-12-12, 10-16 H13): the event study's
mean excess return is taken over the events whose index return is known, and
the index leg covers the same h sessions as the stock leg."""
import math
import unittest

import numpy as np

from strategy.trend_following.config import StrategyParams
from strategy.trend_following.event_study import HORIZONS, _stats, run_event_study
from strategy.trend_following.signals import compute_features
from tests.strategy.trend_following.helpers import synthetic_dataset


def _rows(ds):
    p = StrategyParams()
    return {r["group"]: r for r in run_event_study(ds, compute_features(ds, p), p)}


class TestExcessSample(unittest.TestCase):

    def test_stats_average_the_known_excess(self):
        out = _stats(np.array([[0.03], [0.05]]), np.array([[0.01], [np.nan]]), (5,))
        self.assertEqual(out["n"], 2)
        self.assertAlmostEqual(out["mean_5"], 0.04)          # the stock sample is unchanged
        self.assertAlmostEqual(out["excess_5"], 0.01)        # was NaN

    def test_no_known_excess_is_nan(self):
        out = _stats(np.array([[0.03]]), np.array([[np.nan]]), (5,))
        self.assertAlmostEqual(out["mean_5"], 0.03)
        self.assertTrue(math.isnan(out["excess_5"]))

    def test_one_missing_index_value_does_not_blank_the_group(self):
        whole = _rows(synthetic_dataset())["all breakouts"]
        ds = synthetic_dataset()
        ds.index_close[ds.start_idx + 40] = np.nan
        holed = _rows(ds)["all breakouts"]
        self.assertEqual(holed["n"], whole["n"])
        for h in HORIZONS:
            self.assertEqual(holed[f"mean_{h}"], whole[f"mean_{h}"])
            self.assertTrue(math.isfinite(holed[f"excess_{h}"]), h)
            self.assertAlmostEqual(holed[f"excess_{h}"], whole[f"excess_{h}"], delta=0.01)     # a few events fewer

    def test_a_full_index_gives_the_mean_over_every_event(self):
        rets = np.array([[0.03, 0.01], [0.05, np.nan], [0.01, 0.02]])
        excess = np.array([[0.01, 0.00], [0.02, np.nan], [0.03, 0.01]])
        out = _stats(rets, excess, (5, 20))
        self.assertAlmostEqual(out["excess_5"], 0.02)
        self.assertAlmostEqual(out["excess_20"], 0.005)      # the stock's own NaN is dropped as before


class TestMarketLeg(unittest.TestCase):
    """Spec 9-34: the index from the close of t to the close of t+h."""

    def _up_only(self, index_of):
        ds = synthetic_dataset()
        j = ds.stocks.col("UP")
        ds.index_close[:] = index_of(ds.stocks.close[:, j])
        p = StrategyParams()
        feats = compute_features(ds, p)
        others = [k for k in range(ds.stocks.close.shape[1]) if k != j]
        feats.breakout[:, others] = False
        return {r["group"]: r for r in run_event_study(ds, feats, p)}["all breakouts"]

    def test_a_stock_that_moves_with_its_index_has_no_excess(self):
        # The same close path, and the stock opens at the close before (no
        # gap): the fill day's rise is the market's, not an excess. With the
        # index taken from the close of t+1 it was +0.3%, one session's rise.
        row = self._up_only(lambda close: close / 5.0)
        self.assertGreater(row["n"], 100)
        for h in HORIZONS:
            self.assertGreater(row[f"mean_{h}"], 0.0)
            self.assertAlmostEqual(row[f"excess_{h}"], 0.0, places=9)

    def test_the_index_leg_is_h_sessions_long(self):
        # A flat index: the excess is the stock's own return; an index that
        # rises 0.1% a session takes h sessions of it off (not h - 1).
        flat = self._up_only(lambda close: np.full(close.shape, 2000.0))
        rising = self._up_only(lambda close: 2000.0 * 1.001 ** np.arange(close.size))
        for h in HORIZONS:
            self.assertAlmostEqual(flat[f"excess_{h}"], flat[f"mean_{h}"], places=12)
            self.assertAlmostEqual(rising[f"mean_{h}"] - rising[f"excess_{h}"], 1.001 ** h - 1.0, places=9)


class TestHaltedSessions(unittest.TestCase):
    """Spec 9-35: a breakout on a volume-0 session is no event, as in the engine (2-0)."""

    def test_a_halted_breakout_is_not_counted(self):
        ds = synthetic_dataset()
        p = StrategyParams()
        feats = compute_features(ds, p)
        j = ds.stocks.col("UP")
        others = [k for k in range(ds.stocks.close.shape[1]) if k != j]
        feats.breakout[:, others] = False
        before = {r["group"]: r for r in run_event_study(ds, feats, p)}["all breakouts"]["n"]
        t = ds.start_idx + 50
        self.assertTrue(feats.breakout[t, j] and feats.liquid[t, j])
        feats.traded[t, j] = False
        after = {r["group"]: r for r in run_event_study(ds, feats, p)}["all breakouts"]["n"]
        self.assertEqual(after, before - 1)


if __name__ == "__main__":
    unittest.main()
