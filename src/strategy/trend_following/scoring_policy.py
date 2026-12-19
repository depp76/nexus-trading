"""strategy/trend_following/scoring_policy.py — C-series (C1~C3) backtest
policy: trend_following.md 2-5 (4)(5) on the shared engine (9-16).

The indicators, gate, scores and ranks all come from ``scoring.compute_scores``
(nothing is recomputed here); this module only turns them into orders:

  buy   weekly check day, L1 Risk-on, gate passed, total rank >= score_buy_pct;
        as many names as there are free slots, highest total first; size from
        2-4 (1% risk / (2 x ATR20), 20% cap, whole shares), filled at t+1 open
  sell  relative, weekly check day: gate passed and total rank < score_sell_pct
        absolute, every session: MA{n}Div < 0 (close below the score_ma_long-day
        trend line, n = 60 since v07), or close < entry - 2 x ATR20
  not   Donchian-10 exit (``exit_channel``) is never read; an overheated holding
        is never sold for being overheated

A holding that fails the gate for a reason other than MA{n}Div < 0 (Range52 below
the floor, overheated, no longer liquid) has no total rank, so neither weekly
rule applies to it: it stays until MA{n}Div < 0 or the stop (9-16 decision 1).
"""
from __future__ import annotations

import math

import numpy as np

from strategy.trend_following.backtest import Engine, Order, TrendFollowingPolicy
from strategy.trend_following.config import StrategyParams, Variant
from strategy.trend_following.scoring import ScoreBook
from strategy.trend_following.signals import Features, entry_regime

# Absolute sell: close below the score_ma_long-day trend line (2-5 (5) absolute 1). The key keeps
# its v06 name so saved trades and reports still match (spec 10-13); only its labels say "추세선".
REASON_MA50 = "ma50_exit"
REASON_STOP = "stop"             # absolute sell: initial ATR stop (2-5 (5) absolute 2, same as 3-2)
REASON_RANK = "score_rank_out"   # relative sell: gated but total rank below score_sell_pct


class ScoringPolicy(TrendFollowingPolicy):
    """Reuses the A-series sizing (`_size`) and the standing 20% weight trim; only the decisions differ."""

    def __init__(self, feats: Features, params: StrategyParams, variant: Variant, scores: ScoreBook):
        super().__init__(feats, params, variant)
        if scores.T != len(feats.check_day):
            raise ValueError("score book and features cover different sessions")
        self.sb = scores
        self._buy_base: np.ndarray | None = None

    def buy_base(self) -> np.ndarray:
        """T x N: gate passed, total rank >= score_buy_pct and traded -- the portfolio-independent
        part of the weekly buy mask, built once per run instead of every check day (spec 9-37)."""
        if self._buy_base is None:
            sb, f = self.sb, self.f
            with np.errstate(invalid="ignore"):
                self._buy_base = sb.gate & (sb.total_rank >= self.p.score_buy_pct) & f.traded
        return self._buy_base

    def decide(self, t: int, eng: Engine) -> list[Order]:
        f, p, sb, b = self.f, self.p, self.sb, eng.book
        orders: list[Order] = []
        weekly = bool(f.check_day[t])

        exiting, trimming = self.pending_sells(eng)     # only a full exit skips the checks (C2)
        for tk, pos in eng.positions.items():
            if tk in exiting:
                continue
            j = pos.col
            c = b.close[t, j]
            if not math.isfinite(c):
                continue
            reason = None
            if sb.ma50_div[t, j] < 0:
                reason = REASON_MA50
            elif pos.stop_price is not None and c < pos.stop_price:
                reason = REASON_STOP
            elif weekly and sb.gate[t, j] and sb.total_rank[t, j] < p.score_sell_pct:
                reason = REASON_RANK
            if reason:
                orders.append(self.full_exit(eng, tk, reason))
                exiting.add(tk)
                trimming.discard(tk)

        if weekly:
            # names being sold, or with a trim still pending, are skipped there
            orders.extend(self._weight_trims(t, eng, exiting | trimming))

        # Each name's own market regime (spec 9-25) when the variant uses L1, as
        # TrendFollowingPolicy does; every C row has regime=True, so no result changes
        # (code review/gemini.md 2026-12-19).
        entry_ok = (entry_regime(f, t, eng.book.N) if self.v.regime
                    else np.ones(eng.book.N, dtype=bool))
        if not weekly or not entry_ok.any():
            return orders                       # buys only on a Risk-on check day

        pending_buys = {o.ticker for o in eng.pending if o.side == "buy"}
        staying = len([tk for tk in eng.positions if tk not in exiting])
        slots = p.max_positions - staying - len(pending_buys)
        if slots <= 0:
            return orders

        held = np.zeros(b.N, dtype=bool)
        for pos in eng.positions.values():
            held[pos.col] = True
        for tk in pending_buys:
            if tk in b._col:
                held[b.col(tk)] = True
        mask = self.buy_base()[t] & ~held & entry_ok
        cands = np.flatnonzero(mask)
        if cands.size == 0:
            return orders
        cands = cands[np.argsort(-sb.total[t, cands], kind="stable")][:slots]
        equity = eng.equity_now
        for j in cands:
            qty = self._size(t, j, equity, b.close[t, j])
            if qty > 0:
                orders.append(Order(b.tickers[j], "buy", qty, "entry", stop_offset=p.stop_atr_multiple * f.atr[t, j],
                                    weight_cap=p.max_weight))
        return orders
