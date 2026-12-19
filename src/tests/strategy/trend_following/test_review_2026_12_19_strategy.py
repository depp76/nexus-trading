"""code review/gemini.md 2026-12-19, the strategy package (no backtest result changes; spec 9
note of the same day): the C rows' L1 regime is None when it cannot be judged, as for the A/B
rows; beta_alpha's float-noise floor; the factor IC labels follow the run's score_ma_long;
ScoringPolicy honours Variant.regime; the hold-out ledger's audit fields cannot be overridden."""
import json
import os
import tempfile
import unittest
import dataclasses
from datetime import date, datetime

import numpy as np

from strategy.trend_following.config import VARIANTS, StrategyParams
from strategy.trend_following.dataset import record_holdout_open
from strategy.trend_following.factor_ic import FACTOR_LABELS, factor_labels
from strategy.trend_following.metrics import beta_alpha
from strategy.trend_following.scoring import compute_scores, regime_at, weekly_recommendation
from strategy.trend_following.scoring_policy import ScoringPolicy
from strategy.trend_following.signals import regime_state
from tests.strategy.trend_following.test_scoring import score_book
from tests.strategy.trend_following.test_scoring_policy import CHECK, _book, _engine, _feats, _scores


class TestCRegimeUnknown(unittest.TestCase):
    def setUp(self):
        self.book, self.dates = score_book()
        self.p = StrategyParams()
        self.sb = compute_scores(self.book, self.p)

    def test_a_short_index_history_is_unknown_not_off(self):
        n = len(self.dates)
        short = np.full(n, np.nan)
        short[-10:] = 2000.0 * np.cumprod(np.full(10, 1.001))     # far fewer than regime_ma sessions
        rec = weekly_recommendation(self.sb, self.book, self.p, index_close=short)
        self.assertIsNone(rec.regime_on)

    def test_a_full_history_still_gives_the_state(self):
        n = len(self.dates)
        rising = 2000.0 * np.cumprod(np.full(n, 1.001))
        falling = 2000.0 * np.cumprod(np.full(n, 0.999))
        self.assertTrue(weekly_recommendation(self.sb, self.book, self.p, index_close=rising).regime_on)
        self.assertFalse(weekly_recommendation(self.sb, self.book, self.p, index_close=falling).regime_on)

    def test_regime_at_matches_the_weekly_state(self):
        n = len(self.dates)
        close = 2000.0 * np.cumprod(np.full(n, 1.001))
        state, check_day = regime_state(close, self.dates, self.p)
        self.assertIsNone(regime_at(state, check_day, None, self.p, n - 1))
        self.assertIsNone(regime_at(state, check_day, close[:5], self.p, n - 1))
        self.assertEqual(regime_at(state, check_day, close, self.p, n - 1), bool(state[-1]))


class TestBetaAlphaFloor(unittest.TestCase):
    def test_a_flat_benchmark_up_to_rounding_gives_nan(self):
        n = 50
        rng = np.random.default_rng(0)
        strat = rng.normal(0, 0.01, n)
        bm = np.full(n, 0.001) + rng.normal(0, 1e-16, n)
        beta, alpha = beta_alpha(strat, bm, np.zeros(n))
        self.assertTrue(np.isnan(beta) and np.isnan(alpha))

    def test_an_ordinary_benchmark_still_gives_beta(self):
        rng = np.random.default_rng(1)
        bm = rng.normal(0, 0.01, 200)
        beta, _ = beta_alpha(2.0 * bm, bm, np.zeros(200))
        self.assertAlmostEqual(beta, 2.0, places=6)


class TestFactorLabels(unittest.TestCase):
    def test_the_trend_line_label_follows_the_run(self):
        self.assertEqual(factor_labels(StrategyParams(score_ma_long=50))["ma50_div"], "MA50Div")
        self.assertEqual(factor_labels(StrategyParams())["ma50_div"], FACTOR_LABELS["ma50_div"])
        self.assertEqual(factor_labels(StrategyParams(score_ma_long=50))["r3"], "R3")


class TestScoringPolicyRegime(unittest.TestCase):
    def setUp(self):
        self.p = StrategyParams()
        self.book = _book()

    def _buys(self, variant) -> list[str]:
        pol = ScoringPolicy(_feats(self.book, regime_on=False), self.p, variant, _scores(self.book))
        return [o.ticker for o in pol.decide(CHECK, _engine(self.book, self.p)) if o.side == "buy"]

    def test_a_row_without_l1_buys_in_risk_off(self):
        self.assertEqual(self._buys(VARIANTS["C1"]), [])
        self.assertTrue(self._buys(dataclasses.replace(VARIANTS["C1"], regime=False)))

    def test_every_c_row_uses_l1(self):
        # Every C row keeps L1 on, so honouring Variant.regime changes no result.
        c_rows = [v for k, v in VARIANTS.items() if k.startswith("C")]
        self.assertTrue(c_rows)
        self.assertTrue(all(v.regime for v in c_rows))


class TestHoldoutAuditFields(unittest.TestCase):
    def test_details_cannot_override_the_audit_fields(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = os.path.join(d, "holdout_ledger.jsonl")
            rec = record_holdout_open(
                date(2025, 1, 1), date(2025, 6, 30), "web_strategy_tab",
                details={"source": "forged", "opened_at": "1999-01-01T00:00:00", "end": "2020-01-01",
                         "variants": ["C1"]},
                ledger=ledger, now=datetime(2026, 12, 19, 9, 0, 0))
            self.assertEqual(rec["source"], "web_strategy_tab")
            self.assertEqual(rec["opened_at"], "2026-12-19T09:00:00")
            self.assertEqual(rec["end"], "2025-06-30")
            self.assertEqual(rec["variants"], ["C1"])
            with open(ledger, encoding="utf-8") as fh:
                self.assertEqual(json.loads(fh.readline()), rec)


if __name__ == "__main__":
    unittest.main()
