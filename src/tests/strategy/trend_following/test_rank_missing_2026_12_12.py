"""Missing values in the 2-4 ranking score (spec 9-32, code review 2026-12-12).

`rank_desc_score` used to rank NaN with a stable sort, so a column with no
value at all (no investor flows: A0-A2 run without A3-A5, the Universe signal
lists) handed out ranks 1..n in column order -- market-cap order -- and the
L4 score was "RS rank + column position". Now such a column adds nothing and
the missing entries of a partly filled column share the lowest rank.
"""
import unittest
from dataclasses import replace
from datetime import date
from unittest import mock

import numpy as np
import polars as pl

from strategy.common.prices import PriceBook
from strategy.trend_following import backtest as backtest_mod
from strategy.trend_following.config import VARIANTS, StrategyParams
from strategy.trend_following.costs import CostModel
from strategy.trend_following.dataset import build_dataset
from strategy.trend_following.runner import run_backtest
from strategy.trend_following.signal_provider import pick_signals
from strategy.trend_following.signals import compute_features, rank_desc_score
from tests.strategy.trend_following.helpers import business_days, make_frame

NAN = np.nan


def _ordinal(col) -> np.ndarray:
    """Ascending 1..n ranks of a column without missing values (stable)."""
    ranks = np.empty(len(col))
    ranks[np.argsort(col, kind="stable")] = np.arange(1, len(col) + 1, dtype=float)
    return ranks


def _old_score(*columns) -> np.ndarray:
    """The function as it was before 9-32 (NaN -> -inf, stable ordinal ranks)."""
    return sum(_ordinal(np.where(np.isfinite(c), c, -np.inf)) for c in columns)


def crowded_dataset(seed: int, flows: str = "none", n_names: int = 40, n_days: int = 780):
    """`n_names` random walks on one shared factor, so breakouts cluster and candidates
    outnumber the open slots on many days. flows: "none" | "full" | "half" (every other
    name has flow rows)."""
    rng = np.random.default_rng(seed)
    dates = business_days(date(2020, 1, 2), n_days)
    index_close = 2000.0 * np.cumprod(1 + rng.normal(0.0004, 0.008, n_days))
    common = rng.normal(0.0008, 0.012, n_days)
    frames, flow_frames = {}, {}
    for i in range(n_names):
        closes = (1_000_000.0 / (1 + i)) * np.cumprod(1 + 0.8 * common + rng.normal(0.0003, 0.012, n_days))
        tk = f"S{i:02d}"
        frames[tk] = make_frame(dates, closes, volume=3e6)
        fi = rng.normal(0, 20_000, n_days)
        if flows == "full" or (flows == "half" and i % 2 == 0):
            flow_frames[tk] = pl.DataFrame({"Date": dates, "Close": closes, "Foreigner": fi / 2,
                                            "Institution": fi / 2, "Retail": -fi})
    rf_frame = pl.DataFrame({"Date": dates, "Rate": np.full(n_days, 2.0)})
    return build_dataset(dates, index_close, frames, date(2021, 1, 4), {k: "KOSPI" for k in frames},
                         {k: k for k in frames}, bm_frame=make_frame(dates, index_close * 15), bm_ticker="ETF_TR",
                         flow_frames=flow_frames or None, rf_frame=rf_frame, rf_source="test")


def _run(ds, vid: str, rank_fn=None):
    """(trades, nav, number of ranking calls) of one variant; `rank_fn` replaces the engine's ranking."""
    p = StrategyParams()
    calls = []

    def spy(*cols):
        calls.append(len(cols[0]))
        return (rank_fn or rank_desc_score)(*cols)

    with mock.patch.object(backtest_mod, "rank_desc_score", spy):
        res = run_backtest(ds, compute_features(ds, p), p, VARIANTS[vid], CostModel())
    trades = sorted((t.ticker, t.entry_date, t.exit_date, t.qty) for t in res.trades)
    return trades, res.nav, len(calls)


class TestRankDescScoreMissing(unittest.TestCase):
    def test_all_nan_column_adds_nothing(self):
        rs = np.array([0.3, 0.1, 0.2])
        s = rank_desc_score(np.full(3, NAN), rs)
        self.assertEqual(list(s), [3.0, 1.0, 2.0])
        self.assertEqual(list(s), list(rank_desc_score(rs)))
        # the reviewer's example: the old score was [4, 3, 5] and picked the RS #2
        self.assertEqual(list(_old_score(np.full(3, NAN), rs)), [4.0, 3.0, 5.0])
        self.assertEqual(int(np.argmax(s)), 0)

    def test_every_column_missing_scores_zero(self):
        self.assertEqual(list(rank_desc_score(np.full(4, NAN), np.full(4, NAN))), [0.0] * 4)
        self.assertEqual(list(rank_desc_score(np.full(2, -np.inf))), [0.0, 0.0])

    def test_partial_nan_shares_the_lowest_rank(self):
        col = np.array([NAN, 5.0, NAN, 1.0, NAN])
        s = rank_desc_score(col)
        self.assertEqual(list(s), [2.0, 5.0, 2.0, 4.0, 2.0])      # three missing: (1 + 2 + 3) / 3
        self.assertLess(s[0], s[3])
        # the rank sum of the column is the same as with ordinal ranks
        self.assertEqual(s.sum(), 15.0)

    def test_missing_rank_does_not_depend_on_position(self):
        rng = np.random.default_rng(3)
        for _ in range(200):
            n = int(rng.integers(2, 12))
            flow, rs = rng.normal(size=n), rng.normal(size=n)
            flow[rng.random(n) < 0.4] = NAN
            perm = rng.permutation(n)
            np.testing.assert_array_equal(rank_desc_score(flow, rs)[perm], rank_desc_score(flow[perm], rs[perm]))

    def test_inf_counts_as_missing(self):
        self.assertEqual(list(rank_desc_score(np.array([np.inf, 1.0, -np.inf, 2.0]))), [1.5, 3.0, 1.5, 4.0])

    def test_columns_without_missing_values_are_unchanged(self):
        rng = np.random.default_rng(11)
        for _ in range(200):
            n = int(rng.integers(1, 15))
            a, b = rng.normal(size=n), rng.integers(0, 4, size=n).astype(float)     # b has ties
            np.testing.assert_array_equal(rank_desc_score(a, b), _old_score(a, b))

    def test_finite_ranks_unchanged_beside_missing_values(self):
        # A single missing value still ranks 1 and the finite entries keep k+1..n.
        rng = np.random.default_rng(5)
        for _ in range(200):
            n = int(rng.integers(2, 12))
            col = rng.normal(size=n)
            col[rng.random(n) < 0.3] = NAN
            fin = np.isfinite(col)
            np.testing.assert_array_equal(rank_desc_score(col)[fin] if fin.any() else np.zeros(0),
                                          _old_score(col)[fin] if fin.any() else np.zeros(0))

    def test_finite_ties_keep_stable_ordinal_ranks(self):
        # 9-31 / 9-32: the tie rule among finite values is a pending user decision -- unchanged.
        self.assertEqual(list(rank_desc_score(np.array([1.0, 1.0, 1.0]))), [1.0, 2.0, 3.0])


class TestEngineWithoutFlows(unittest.TestCase):
    """A1 (no F filter) on a crowded universe: the L4 order without flows is RS alone."""

    @classmethod
    def setUpClass(cls):
        cls.ds = crowded_dataset(1)
        cls.new = _run(cls.ds, "A1")

    def test_ranking_is_exercised(self):
        self.assertGreater(self.new[2], 10)
        self.assertGreater(len(self.new[0]), 30)

    def test_equals_rs_only_ranking(self):
        rs_only = _run(self.ds, "A1", lambda flow, rs: _ordinal(np.where(np.isfinite(rs), rs, -np.inf)))
        self.assertEqual(self.new[0], rs_only[0])
        np.testing.assert_array_equal(self.new[1], rs_only[1])

    def test_differs_from_the_old_column_order_score(self):
        old = _run(self.ds, "A1", _old_score)
        self.assertNotEqual(self.new[0], old[0])

    def test_same_with_and_without_an_all_nan_flow_array(self):
        with_nan = replace(self.ds, flow_fi=np.full(self.ds.stocks.close.shape, NAN))
        got = _run(with_nan, "A1")
        self.assertEqual(got[0], self.new[0])
        np.testing.assert_array_equal(got[1], self.new[1])

    def test_full_flows_unchanged_from_the_old_score(self):
        ds = crowded_dataset(1, flows="full")
        for vid in ("A1", "A3"):
            new, old = _run(ds, vid), _run(ds, vid, _old_score)
            self.assertGreater(new[2], 5, vid)
            self.assertEqual(new[0], old[0], vid)
            np.testing.assert_array_equal(new[1], old[1])
        # ... and with flows the order is not RS alone: the flow column counts
        self.assertNotEqual(_run(ds, "A1")[0], _run(ds, "A1", lambda flow, rs: _ordinal(rs))[0])


class TestSignalListWithoutFlows(unittest.TestCase):
    def test_top_list_is_in_rs_order(self):
        seen = 0
        for seed in range(6):
            ds = crowded_dataset(seed)
            # the last session of a random path rarely has several breakouts: walk back to one that does
            p = StrategyParams()
            f = compute_features(ds, p)
            cand = f.trend_ok & f.breakout & f.liquid & f.traded
            days = np.flatnonzero(cand.sum(axis=1) >= 3)
            if days.size == 0:
                continue
            t = int(days[-1])
            b = ds.stocks
            book = PriceBook(dates=b.dates[:t + 1], tickers=b.tickers, open=b.open[:t + 1], high=b.high[:t + 1],
                             low=b.low[:t + 1], close=b.close[:t + 1], volume=b.volume[:t + 1],
                             markets=b.markets, names=b.names)
            picks = pick_signals("A0", book, ds.index_close[:t + 1])
            values = [s.value for s in picks.top]
            self.assertGreaterEqual(len(values), 3)
            self.assertEqual(values, sorted(values, reverse=True), f"seed {seed}")
            seen += 1
        self.assertGreater(seen, 0)


if __name__ == "__main__":
    unittest.main()
