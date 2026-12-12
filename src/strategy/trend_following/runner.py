"""strategy/trend_following/runner.py — run_backtest: one row of the 6-2
matrix (spec 6-2, 9-16) on the engine with the policy its variant names.

The dispatch used to sit at the end of backtest.py and imported the scoring
policy inside the function, which imports backtest.py: a cycle (code
review/gemini.md 2026-12-04 P0). Here it sits above both, so backtest.py is the
engine and TrendFollowingPolicy only and scoring_policy.py builds on it.
"""
from __future__ import annotations

from strategy.trend_following.backtest import BacktestResult, Engine, TrendFollowingPolicy
from strategy.trend_following.config import StrategyParams, Variant
from strategy.trend_following.costs import CostModel
from strategy.trend_following.scoring import compute_scores
from strategy.trend_following.scoring_policy import ScoringPolicy
from strategy.trend_following.signals import Features


def run_backtest(ds, feats: Features, params: StrategyParams, variant: Variant, cost_model: CostModel,
                 label: str | None = None, scores=None, cash_interest: bool = True) -> BacktestResult:
    """One variant of the 6-2 matrix over `ds` under `cost_model`.

    C-series rows (mode "score") run ScoringPolicy on the variant's parameter overrides; `scores` is the
    matching ScoreBook when the caller already has it (it does not depend on the cost model)."""
    if variant.mode == "score":
        params = variant.apply(params)
        eng = Engine(ds.stocks, ds.rf_period, params, cost_model, ds.start_idx, label or variant.id, adv=feats.adv,
                     cash_interest=cash_interest)
        sb = scores if scores is not None else compute_scores(ds.stocks, params, include_reference_r10=False)
        return eng.run(ScoringPolicy(feats, params, variant, sb))
    eng = Engine(ds.stocks, ds.rf_period, params, cost_model, ds.start_idx, label or variant.id, adv=feats.adv,
                 cash_interest=cash_interest)
    if variant.needs_flows and not feats.has_flows:
        eng.notes.append("variant needs investor flows but the dataset has none: no entries possible")
    return eng.run(TrendFollowingPolicy(feats, params, variant))
