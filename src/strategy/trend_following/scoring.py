"""strategy/trend_following/scoring.py — 2-5 "trend + pullback" scoring mode
(trend_following.md v04, C-series): the four scored indicators, the gate, the
percentile scores, and the weekly Top/Bottom recommendation the Trading
Universe tab shows.

Layers, all pure except the loader at the bottom:
  compute_scores(book, params)      -> ScoreBook  (date x ticker arrays, 2-5 (1)-(3))
  weekly_recommendation(sb, book)   -> Recommendation (Top N / Bottom N over the last week)
  load_score_inputs(items)          -> PriceBook + KOSPI closes through data.history (network)
  run_universe_scoring(items)       -> the three above chained (C1 alone; the screens use signal_provider)

Spec mapping (9-4 in the md lists the decisions this file makes beyond the
text): MA{score_ma_long}Div (MA60Div since v07; the field is still ``ma50_div``, spec 10-8) /
Range52 / MA20Div / R3 are computed from closes as in
2-5 (1); R3 and MA20Div are divided by ATR20 / close when
``score_vol_normalize`` is on; every indicator is turned into a percentile
rank (0, 1] among the liquid names of that day; the gate is liquidity +
MA{n}Div > 0 + Range52 >= gate_range_min + not in the top (1 - gate_overheat_pct)
of normalised MA20Div; total = pct(MA{n}Div) + pct(Range52) - pct(R3), n = score_ma_long
(v06: R10 is no longer scored, see REFERENCE_R10_WINDOW); the total's percentile is taken within the gated names only.

The Universe recommendation averages the daily total over the last
``score_week_sessions`` sessions ("지난 1주일"). Top N are the names that pass
the gate on the latest session, highest weekly average first (buy
candidates); Bottom N are the liquid names with the lowest weekly average
(weak trend that just bounced -- the profile the spec's sign convention
marks as the one to avoid or sell), gate not required.
"""
from __future__ import annotations

from i18n import tr

import logging
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from strategy.trend_following.config import StrategyParams
from strategy.trend_following.dataset import PriceBook, _check_stop, _say
from strategy.trend_following.signals import atr, regime_state, rolling, shift

logger = logging.getLogger(__name__)

INDEX_TICKER = "KS11"          # KOSPI: the trading calendar and the L1 regime input
INDICATORS = ("ma50_div", "range52", "ma20_div", "r3")   # the scored / gating indicators (2-5 (1))
DISPLAY_RETURN_WINDOW = 20     # the 20D change shown next to R3 (display only, not scored)
# R10 left the score in spec v06 (9-15). It is still computed, as a reference column for the 6-1-2 correlation
# matrix / IC report only: nothing in the score or the gate reads it.
REFERENCE_R10_WINDOW = 10


# ---------------------------------------------------------------------------
# 2-5 (1)-(3): indicators, gate, scores
# ---------------------------------------------------------------------------
def pct_rank_rows(values: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Percentile rank in (0, 1] of each row's values among the columns where
    `mask` is True and the value is finite (average rank / count); NaN
    elsewhere. Rows are dates, columns are tickers."""
    v = np.where(mask & np.isfinite(values), values, np.nan)
    return pd.DataFrame(v).rank(axis=1, pct=True, method="average").to_numpy(dtype=float)


@dataclass
class ScoreBook:
    """date x ticker arrays of the 2-5 scoring mode. Raw indicators are the
    unnormalised values (what the tables show); `pct` holds the percentile of
    the value the score uses (normalised when score_vol_normalize is on)."""
    dates: list[date]
    tickers: list[str]
    ma50_div: np.ndarray
    range52: np.ndarray
    ma20_div: np.ndarray
    r10: np.ndarray             # reference only (6-1-2 report), never scored
    r3: np.ndarray
    atr_pct: np.ndarray
    liquid: np.ndarray          # bool: 20-day average trading value >= floor
    overheated: np.ndarray      # bool: liquid and normalised MA20Div in the top (1 - gate_overheat_pct)
    gate: np.ndarray            # bool: liquid & MA{n}Div > 0 & Range52 >= min & not overheated (n = score_ma_long)
    trend_score: np.ndarray     # pct(MA{n}Div) + pct(Range52), 0..2
    timing_score: np.ndarray    # -pct(R3), -1..0
    total: np.ndarray           # trend + timing (NaN unless liquid with full history)
    total_rank: np.ndarray      # percentile of total within the gated names, NaN elsewhere
    pct: dict[str, np.ndarray] = field(default_factory=dict)

    @property
    def T(self) -> int:
        return len(self.dates)

    @property
    def N(self) -> int:
        return len(self.tickers)


class ScoreMemo:
    """Intermediate arrays of ``compute_scores`` shared by several score books of one book
    (spec 9-37): C1-C3 and the E2 neighbours N6 / N7 differ in one or two fields, so the
    liquidity mask, the moving averages, the 52-week range and the percentile ranks of the
    indicators they share are computed once. Each entry is keyed by the parameter fields it is
    built from, and the arrays are the very ones a separate call would build (the same
    functions on the same inputs), so a score book is bit-identical with or without the memo.
    Entries are read-only; the memo is dropped when it is handed a different book."""

    def __init__(self):
        self.book = None
        self.store: dict = {}

    def bind(self, book) -> ScoreMemo:
        if self.book is not book:
            self.book = book
            self.store = {}
        return self

    def get(self, key, build):
        out = self.store.get(key)
        if out is None:
            out = self.store[key] = build()
        return out


def compute_scores(book: PriceBook, params: StrategyParams | None = None, memo: ScoreMemo | None = None,
                   include_reference_r10: bool = True) -> ScoreBook:
    """2-5 (1)-(3) on every session of `book`.

    `memo` (a ``ScoreMemo``) shares the intermediate arrays with earlier calls on the same book;
    ``include_reference_r10=False`` leaves the reference-only R10 percentile out of ``pct``
    (nothing in the score, gate or backtest reads it; only the 6-1-2 report does). Spec 9-37."""
    p = params or StrategyParams()
    m = (memo or ScoreMemo()).bind(book)
    close, high, low, vol = book.close, book.high, book.low, book.volume

    k_liq = ("liquid", p.volume_window, p.min_avg_trading_value)

    def _liquid():
        adv = rolling(close * vol, p.volume_window, "mean")
        with np.errstate(invalid="ignore"):
            return adv >= p.min_avg_trading_value
    liquid = m.get(k_liq, _liquid)

    def _ratio_to(fn_key, build):
        def inner():
            with np.errstate(divide="ignore", invalid="ignore"):
                return build()
        return m.get(fn_key, inner)

    k_ma50 = ("ma_long_div", p.score_ma_long)
    k_ma20 = ("ma_short_div", p.score_ma_short)
    k_r3 = ("r_short", p.score_r_short)
    ma50_div = _ratio_to(k_ma50, lambda: close / rolling(close, p.score_ma_long, "mean") - 1.0)
    ma20_div = _ratio_to(k_ma20, lambda: close / rolling(close, p.score_ma_short, "mean") - 1.0)
    r10 = _ratio_to(("r10",), lambda: close / shift(close, REFERENCE_R10_WINDOW) - 1.0)
    r3 = _ratio_to(k_r3, lambda: close / shift(close, p.score_r_short) - 1.0)

    # 52-week range position. Like signals.high52_prox, 80% of the window
    # is enough history (a name listed ~10 months ago still gets a value).
    min_periods = max(20, int(p.score_range_window * 0.8))
    k_hilo = ("hilo", p.score_range_window)
    hi, lo = m.get(k_hilo, lambda: (rolling(high, p.score_range_window, "max", min_periods=min_periods),
                                    rolling(low, p.score_range_window, "min", min_periods=min_periods)))
    k_range = ("range52", p.score_range_window, p.score_range_mode)
    if p.score_range_mode == "high52_prox":
        range52 = _ratio_to(k_range, lambda: close / hi)
    else:
        range52 = _ratio_to(k_range, lambda: np.where(hi > lo, (close - lo) / (hi - lo), np.nan))

    k_atr = ("atr_pct", p.atr_window)
    atr_pct = _ratio_to(k_atr, lambda: atr(high, low, close, p.atr_window) / close)
    if p.score_vol_normalize:
        def _norm(key, raw):
            return _ratio_to(("norm", key, k_atr), lambda: raw / np.where(atr_pct > 0, atr_pct, np.nan))
        k_ma20n, k_r10n, k_r3n = ("norm", k_ma20, k_atr), ("norm", ("r10",), k_atr), ("norm", k_r3, k_atr)
        ma20_n, r3_n = _norm(k_ma20, ma20_div), _norm(k_r3, r3)
        r10_n = _norm(("r10",), r10) if include_reference_r10 else None
    else:
        k_ma20n, k_r10n, k_r3n = k_ma20, ("r10",), k_r3
        ma20_n, r10_n, r3_n = ma20_div, r10, r3

    def _pct(key, values):
        return m.get(("pct", key, k_liq), lambda: pct_rank_rows(values, liquid))

    pct = {
        "ma50_div": _pct(k_ma50, ma50_div),
        "range52": _pct(k_range, range52),
        "ma20_div": _pct(k_ma20n, ma20_n),
    }
    if include_reference_r10:
        pct["r10"] = _pct(k_r10n, r10_n)     # reference only
    pct["r3"] = _pct(k_r3n, r3_n)

    with np.errstate(invalid="ignore"):
        overheated = liquid & (pct["ma20_div"] > p.gate_overheat_pct)
        gate = liquid & (ma50_div > 0) & (range52 >= p.gate_range_min) & ~overheated

    trend_score = pct["ma50_div"] + pct["range52"]
    timing_score = -pct["r3"]
    total = trend_score + timing_score
    total_rank = pct_rank_rows(total, gate)

    return ScoreBook(
        dates=list(book.dates), tickers=list(book.tickers),
        ma50_div=ma50_div, range52=range52, ma20_div=ma20_div, r10=r10, r3=r3, atr_pct=atr_pct,
        liquid=liquid, overheated=overheated, gate=gate,
        trend_score=trend_score, timing_score=timing_score, total=total, total_rank=total_rank, pct=pct,
    )


# ---------------------------------------------------------------------------
# Weekly Top / Bottom recommendation
# ---------------------------------------------------------------------------
@dataclass
class ScoredName:
    ticker: str
    name: str
    market: str
    close: float
    week_avg: float            # mean of the daily total over the scored sessions of the week
    latest_total: float        # total on the latest session
    latest_rank: float         # total percentile within gated names on the latest session (NaN if not gated)
    sessions: int              # sessions of the week the name was scored on
    liquid: bool
    gate: bool
    overheated: bool
    ma50_div: float
    range52: float
    ma20_div: float
    r3: float
    r20: float                 # 20-session close-to-close return (display only, spec has no R20)
    reasons: tuple[str, ...] = ()   # why the gate failed on the latest session ("" when it passed)
    # Display only (spec 9-4, 2026-11-13): the latest session's percentiles the
    # total is built from (ScoreBook.pct), for the Universe detail panel.
    pct_ma50: float = float("nan")
    pct_range52: float = float("nan")
    pct_r3: float = float("nan")


@dataclass
class Recommendation:
    as_of: date
    week_dates: list[date]
    top: list[ScoredName]
    bottom: list[ScoredName]
    n_universe: int
    n_liquid: int
    n_gated: int
    regime_on: bool | None     # L1 (2-1) on the latest session, None without index data
    params: StrategyParams
    info: dict = field(default_factory=dict)
    # Display only (spec 9-4): every eligible name by ticker, Top/Bottom included.
    scored: dict[str, ScoredName] = field(default_factory=dict)


def _gate_reasons(sb: ScoreBook, t: int, j: int, p: StrategyParams) -> tuple[str, ...]:
    if not sb.liquid[t, j]:
        return ("Illiquid",)
    out = []
    if not (sb.ma50_div[t, j] > 0):
        out.append(f"MA{p.score_ma_long}Div<0" if np.isfinite(sb.ma50_div[t, j]) else f"No MA{p.score_ma_long}")
    if not (sb.range52[t, j] >= p.gate_range_min):
        out.append(f"Range52<{p.gate_range_min:.2f}" if np.isfinite(sb.range52[t, j]) else "No 52w range")
    if sb.overheated[t, j]:
        out.append("Overheated")
    return tuple(out)


def regime_at(state: np.ndarray, check_day: np.ndarray, index_close, p: StrategyParams,
              t: int) -> bool | None:
    """The L1 state `state[t]` (``regime_state``'s weekly-held array), or None when it
    cannot be judged: no index series, a series shorter than `t`, or the index close /
    MA / lagged MA missing on the session that decided it (the latest weekly check day
    up to `t`; `t` itself before the first one). ``regime_state`` reads a missing value
    as "off", which showed a short or empty index history as "L1 off" (review 2026-11-20
    M9; shared by the C rows' ``weekly_recommendation`` and signal_provider's A/B rows
    since code review/gemini.md 2026-12-19)."""
    if index_close is None:
        return None
    close = np.asarray(index_close, dtype=float)
    if close.shape[0] <= t:
        return None
    checks = np.flatnonzero(np.asarray(check_day[:t + 1], dtype=bool))
    d = int(checks[-1]) if checks.size else t
    ma = rolling(close, p.regime_ma, "mean")
    lagged = shift(ma, p.regime_slope_lookback)
    if not (np.isfinite(close[d]) and np.isfinite(ma[d]) and np.isfinite(lagged[d])):
        return None
    return bool(state[t])


def weekly_recommendation(sb: ScoreBook, book: PriceBook, params: StrategyParams | None = None,
                          n_top: int = 10, index_close: np.ndarray | None = None) -> Recommendation:
    """Top/Bottom `n_top` by the weekly average of the daily total score.

    The week is the last ``score_week_sessions`` sessions of the book; a name
    needs a score on the latest session and on at least
    ``score_week_min_sessions`` of them. Top: gated on the latest session,
    highest average first. Bottom: liquid on the latest session, lowest
    average first, never a Top name."""
    p = params or StrategyParams()
    if sb.T == 0:
        raise ValueError("No sessions to score")
    t_last = sb.T - 1
    week = max(1, int(p.score_week_sessions))
    t0 = max(0, sb.T - week)
    week_dates = list(sb.dates[t0:])
    min_sessions = max(1, min(int(p.score_week_min_sessions), len(week_dates)))

    window = sb.total[t0:, :]
    finite = np.isfinite(window)
    sessions = finite.sum(axis=0)
    sums = np.where(finite, window, 0.0).sum(axis=0)
    week_avg = np.where(sessions > 0, sums / np.maximum(sessions, 1), np.nan)
    eligible = np.isfinite(sb.total[t_last]) & (sessions >= min_sessions)

    def _ret(j: int, n: int) -> float:
        if t_last - n < 0:
            return float("nan")
        with np.errstate(divide="ignore", invalid="ignore"):
            return float(book.close[t_last, j] / book.close[t_last - n, j] - 1.0)

    def _scored(j: int) -> ScoredName:
        return ScoredName(
            ticker=sb.tickers[j], name=book.names.get(sb.tickers[j], sb.tickers[j]),
            market=book.market_of(sb.tickers[j]), close=float(book.close[t_last, j]),
            week_avg=float(week_avg[j]), latest_total=float(sb.total[t_last, j]),
            latest_rank=float(sb.total_rank[t_last, j]), sessions=int(sessions[j]),
            liquid=bool(sb.liquid[t_last, j]), gate=bool(sb.gate[t_last, j]),
            overheated=bool(sb.overheated[t_last, j]),
            ma50_div=float(sb.ma50_div[t_last, j]), range52=float(sb.range52[t_last, j]),
            ma20_div=float(sb.ma20_div[t_last, j]), r3=float(sb.r3[t_last, j]),
            r20=_ret(j, DISPLAY_RETURN_WINDOW),
            reasons=_gate_reasons(sb, t_last, j, p),
            pct_ma50=_pct_at("ma50_div", j), pct_range52=_pct_at("range52", j), pct_r3=_pct_at("r3", j),
        )

    def _pct_at(key: str, j: int) -> float:
        arr = sb.pct.get(key)
        return float(arr[t_last, j]) if arr is not None else float("nan")

    top_idx = [j for j in np.argsort(-week_avg, kind="stable") if eligible[j] and sb.gate[t_last, j]][:n_top]
    taken = set(top_idx)
    bottom_idx = [j for j in np.argsort(week_avg, kind="stable")
                  if eligible[j] and sb.liquid[t_last, j] and j not in taken][:n_top]

    regime_on = None
    if index_close is not None and len(index_close) == sb.T and np.isfinite(index_close).any():
        state, check_day = regime_state(np.asarray(index_close, dtype=float), sb.dates, p)
        regime_on = regime_at(state, check_day, index_close, p, t_last)

    return Recommendation(
        as_of=sb.dates[t_last], week_dates=week_dates,
        top=[_scored(j) for j in top_idx], bottom=[_scored(j) for j in bottom_idx],
        n_universe=sb.N, n_liquid=int(sb.liquid[t_last].sum()), n_gated=int(sb.gate[t_last].sum()),
        regime_on=regime_on, params=p,
        info={"n_eligible": int(eligible.sum()), "week_sessions": len(week_dates), "min_sessions": min_sessions},
        scored={sb.tickers[j]: _scored(j) for j in np.flatnonzero(eligible)},
    )


# ---------------------------------------------------------------------------
# Network path (Universe rows -> PriceBook), and the whole chain
# ---------------------------------------------------------------------------
def load_score_inputs(items: list[dict], progress=None, should_stop=None, max_workers: int = 8,
                      start: str | None = None) -> tuple[PriceBook, np.ndarray | None]:
    """Daily OHLCV for the Universe rows `items` on the KOSPI calendar plus the
    aligned KOSPI closes (None when unavailable); strategy.common.inputs does
    the loading (shared with every signal provider since 2026-11-16)."""
    from strategy.common.inputs import load_daily_inputs
    inp = load_daily_inputs(items, INDEX_TICKER, False, progress, should_stop, max_workers, start)
    return inp.book, inp.index_close


def run_universe_scoring(items: list[dict], params: StrategyParams | None = None, n_top: int = 10,
                         progress=None, should_stop=None) -> Recommendation:
    """load_score_inputs -> compute_scores -> weekly_recommendation."""
    p = params or StrategyParams()
    book, index_close = load_score_inputs(items, progress=progress, should_stop=should_stop)
    _check_stop(should_stop)
    _say(progress, tr(f"{book.N}종목 · {book.T}세션 채점 중...", f"Scoring {book.N} names over {book.T} sessions..."))
    sb = compute_scores(book, p)
    rec = weekly_recommendation(sb, book, p, n_top=n_top, index_close=index_close)
    rec.info["n_requested"] = len(items)
    rec.info["n_loaded"] = book.N
    return rec
