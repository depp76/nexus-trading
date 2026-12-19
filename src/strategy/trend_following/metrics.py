"""strategy/trend_following/metrics.py — 6-4 evaluation metrics.

Absolute (strategy and benchmarks alike, all after costs): CAGR, yearly
returns, volatility, Sharpe over BM4, MDD, Calmar, turnover, win rate,
average holding period, total costs, average cash weight.

Relative to a benchmark: excess return, information ratio, beta/alpha from a
daily regression, monthly up/down capture, and the 2021-22 / 2023-24
development sub-period scorecard (the 2025 holdout is not reported here). Everything works on the chained ``nav`` series a
BacktestResult carries, so the annual-reset runs and the benchmarks compare on
the same footing.
"""
from __future__ import annotations

from datetime import date

import numpy as np

from strategy.trend_following.backtest import BacktestResult, TRIM_REASON, WEIGHT_TRIM_REASON
from strategy.trend_following.config import PERIODS

TRADING_DAYS = 252
_SD_EPS = 1e-12      # below this a daily-return spread is float noise, not risk


NAV_BASE = 1.0
"""Every return below is measured from the seed (nav 1.0), not from ``nav[0]``:
a policy that fills on the first session (BM1/BM2) already carries that day's
costs and open-to-close move in ``nav[0]``, and dividing by it would drop
them (review_agy.md 3.2, 2026-09-29). The risk metrics follow the same rule
(review_codex.md R4, 2026-11-13): the first daily return is
``nav[0] / base - 1`` and the drawdown peak starts at ``base``, so volatility,
Sharpe, beta/alpha, IR and MDD see the first session like total return does."""


def nav_returns(nav: np.ndarray, base: float = NAV_BASE) -> np.ndarray:
    """Daily returns with the first one measured from `base` (the seed, or the
    previous NAV when `nav` is a slice of a longer series)."""
    nav = np.asarray(nav, dtype=float)
    out = np.zeros(len(nav))
    if len(nav):
        out[0] = nav[0] / base - 1.0 if base > 0 else 0.0
        out[1:] = nav[1:] / nav[:-1] - 1.0
    return out


def session_rf(rf_period, first_session: bool = True) -> np.ndarray:
    """Per-session risk-free returns aligned with ``nav_returns``. The engine
    credits no cash interest on the first session (``Engine.run``: ``t > t0``)
    and BM4 starts at exactly 1.0, so day 0's rate is zeroed when the series
    starts on the first session; a later slice keeps it."""
    rf = np.array(rf_period, dtype=float, copy=True)
    if first_session and len(rf):
        rf[0] = 0.0
    return rf


def total_return(nav: np.ndarray) -> float:
    nav = np.asarray(nav, dtype=float)
    return float(nav[-1] / NAV_BASE - 1.0) if len(nav) else 0.0


def cagr(nav: np.ndarray, dates: list[date]) -> float:
    if len(nav) < 2:
        return 0.0
    days = (dates[-1] - dates[0]).days
    if days <= 0:
        return 0.0
    if nav[-1] <= 0:
        # Wiped out: a fractional power of a negative ratio is complex (float() raised
        # TypeError). Unreachable for a long-only NAV, which stays > 0 (review 2026-11-20 L3).
        return -1.0
    return float((nav[-1] / NAV_BASE) ** (365.0 / days) - 1.0)


def annual_vol(rets: np.ndarray) -> float:
    r = np.asarray(rets, dtype=float)
    return float(np.std(r, ddof=1) * np.sqrt(TRADING_DAYS)) if len(r) > 2 else 0.0


def sharpe(rets: np.ndarray, rf_period: np.ndarray) -> float:
    """Annualised Sharpe of `rets` (``nav_returns``) over `rf_period`
    (``session_rf``), every session included."""
    ex = np.asarray(rets, dtype=float) - np.asarray(rf_period, dtype=float)
    if len(ex) < 3:
        return 0.0
    sd = np.std(ex, ddof=1)
    # BM4's excess return is zero up to float noise; noise / noise gave a Sharpe of ~75.
    return float(np.mean(ex) / sd * np.sqrt(TRADING_DAYS)) if sd > _SD_EPS else 0.0


def max_drawdown(nav: np.ndarray, base: float = NAV_BASE) -> float:
    """Most negative peak-to-trough drawdown (<= 0), the peak starting at
    `base` so a loss on the first session counts."""
    nav = np.asarray(nav, dtype=float)
    if len(nav) == 0:
        return 0.0
    peak = np.maximum.accumulate(np.concatenate([[base], nav]))[1:]
    with np.errstate(divide="ignore", invalid="ignore"):
        dd = np.where(peak > 0, nav / peak - 1.0, 0.0)
    return float(np.min(dd))


def calmar(cagr_value: float, mdd: float) -> float:
    return float(cagr_value / abs(mdd)) if mdd < 0 else 0.0


def yearly_returns(nav: np.ndarray, dates: list[date]) -> dict[int, float]:
    out: dict[int, float] = {}
    prev_nav = NAV_BASE
    year = dates[0].year if dates else None
    for i in range(len(nav)):
        if dates[i].year != year:
            out[year] = float(nav[i - 1] / prev_nav - 1.0)
            prev_nav = nav[i - 1]
            year = dates[i].year
    if year is not None:
        out[year] = float(nav[-1] / prev_nav - 1.0)
    return out


def monthly_returns(nav: np.ndarray, dates: list[date]) -> dict[tuple[int, int], float]:
    out: dict[tuple[int, int], float] = {}
    if len(nav) == 0:
        return out
    prev_nav = NAV_BASE
    key = (dates[0].year, dates[0].month)
    for i in range(len(nav)):
        k = (dates[i].year, dates[i].month)
        if k != key:
            out[key] = float(nav[i - 1] / prev_nav - 1.0)
            prev_nav = nav[i - 1]
            key = k
    out[key] = float(nav[-1] / prev_nav - 1.0)
    return out


def capture_ratios(strat_m: dict, bm_m: dict) -> tuple[float, float]:
    """(up capture, down capture) on common months, as ratios of mean returns."""
    keys = [k for k in bm_m if k in strat_m]
    ups = [k for k in keys if bm_m[k] > 0]
    downs = [k for k in keys if bm_m[k] < 0]

    def _ratio(ks):
        if not ks:
            return float("nan")
        b = np.mean([bm_m[k] for k in ks])
        s = np.mean([strat_m[k] for k in ks])
        return float(s / b) if b != 0 else float("nan")

    return _ratio(ups), _ratio(downs)


def beta_alpha(strat_rets: np.ndarray, bm_rets: np.ndarray, rf_period: np.ndarray) -> tuple[float, float]:
    """Daily excess-return regression strat = alpha + beta x bm; alpha annualised."""
    ys = np.asarray(strat_rets, dtype=float) - np.asarray(rf_period, dtype=float)
    xs = np.asarray(bm_rets, dtype=float) - np.asarray(rf_period, dtype=float)
    n = min(len(xs), len(ys))
    if n < 3:
        return float("nan"), float("nan")
    xs, ys = xs[:n], ys[:n]
    var = np.var(xs, ddof=1)
    # Same float-noise floor as sharpe / information_ratio: a benchmark that is flat up to
    # rounding gives no beta worth reporting (code review/gemini.md 2026-12-19).
    if var <= _SD_EPS ** 2:
        return float("nan"), float("nan")
    beta = float(np.cov(xs, ys, ddof=1)[0, 1] / var)
    alpha = float((np.mean(ys) - beta * np.mean(xs)) * TRADING_DAYS)
    return beta, alpha


def information_ratio(strat_rets: np.ndarray, bm_rets: np.ndarray) -> float:
    d = np.asarray(strat_rets, dtype=float) - np.asarray(bm_rets, dtype=float)
    if len(d) < 3:
        return 0.0
    sd = np.std(d, ddof=1)
    # Same float-noise floor as sharpe (review 2026-11-20 L3): a tracking spread <= 1e-12 a day
    # is two identical series up to rounding, not a ratio worth reporting.
    return float(np.mean(d) / sd * np.sqrt(TRADING_DAYS)) if sd > _SD_EPS else 0.0


def period_returns(nav: np.ndarray, dates: list[date], periods=PERIODS) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    years = np.array([d.year for d in dates])
    for label, y0, y1 in periods:
        idx = np.flatnonzero((years >= y0) & (years <= y1))
        if idx.size == 0:
            out[label] = None
            continue
        i0, i1 = idx[0], idx[-1]
        base = nav[i0 - 1] if i0 > 0 else NAV_BASE
        out[label] = float(nav[i1] / base - 1.0) if base > 0 else None
    return out


def trade_stats(res: BacktestResult) -> dict:
    real = [t for t in res.trades if t.reason not in (TRIM_REASON, WEIGHT_TRIM_REASON)]
    n = len(real)
    wins = sum(1 for t in real if t.pnl > 0)
    avg_hold = float(np.mean([t.holding_days for t in real])) if real else 0.0
    return {"n_trades": n, "win_rate": (wins / n) if n else 0.0, "avg_holding_days": avg_hold}


def cash_flow_ledger(res: BacktestResult) -> dict:
    """Year-end withdrawals and deposits per year (spec 9-2 operating rule,
    reported per spec 9-27). Reporting only: reads the engine's ledger, changes
    nothing. All amounts in KRW.

    ``years[y]``: ``start`` (the value y starts from), ``end_pre`` (y's value
    at its last close after the year-end trim, before banking or topping up;
    the final value for the last year), ``banked`` / ``topped_up`` (the
    engine's figures), ``net_flow`` (banked - topped_up) and
    ``residual`` (value right after the reset - seed, the integer-share
    leftover). ``reset`` is False for the last year (never reset: the data
    ends) and for every year of a run without annual reset; those years have
    ``net_flow`` / ``residual`` None. ``final_diff`` = final value - seed and
    ``total_pnl`` = sum banked - sum topped_up + final_diff.

    ``end_pre / start - 1`` is ``yearly_returns`` exactly, and the sum of
    ``end_pre - start`` over the years equals ``total_pnl`` exactly. (Until
    2026-11-15 the engine left the trim's fill-vs-close difference out of the
    NAV chain, so a ``fill_gap`` field had to close this sum; spec 9-28.)
    """
    dates = list(res.dates)
    seed = float((res.params or {}).get("seed_krw", 0.0)) or float(res.year_start_equity_by_year.get(
        dates[0].year if dates else 0, 0.0))
    eq = np.asarray(res.equity, dtype=float)
    last_idx: dict[int, int] = {}
    for i, d in enumerate(dates):
        last_idx[d.year] = i
    years: dict[int, dict] = {}
    prev_end = seed
    for y in sorted(last_idx):
        start = res.year_start_equity_by_year.get(y, prev_end)
        reset = y in res.year_end_equity_by_year
        end_pre = float(res.year_end_equity_by_year[y]) if reset else float(eq[last_idx[y]])
        banked = float(res.banked_by_year.get(y, 0.0))
        topped = float(res.topup_by_year.get(y, 0.0))
        nxt = res.year_start_equity_by_year.get(y + 1) if reset else None
        if reset and nxt is None:       # a calendar gap: the next start sits under the next year present
            nxt = next((res.year_start_equity_by_year[k] for k in sorted(res.year_start_equity_by_year) if k > y), None)
        years[y] = {
            "start": float(start), "end_pre": end_pre, "banked": banked, "topped_up": topped,
            "net_flow": (banked - topped) if reset else None,
            "residual": (float(nxt) - seed) if nxt is not None else None,
            "reset": reset,
        }
        prev_end = float(nxt) if nxt is not None else end_pre
    final = float(eq[-1]) if len(eq) else seed
    total_banked = float(sum(res.banked_by_year.values()))
    total_topped = float(sum(res.topup_by_year.values()))
    final_diff = final - seed
    return {
        "seed": seed,
        "years": years,
        "final_year": max(last_idx) if last_idx else None,
        "final_diff": final_diff,
        "banked": total_banked,
        "topped_up": total_topped,
        "total_pnl": total_banked - total_topped + final_diff,
    }


def _years(dates: list[date]) -> float:
    if len(dates) < 2:
        return 0.0
    return max((dates[-1] - dates[0]).days / 365.0, 1e-9)


def summarize_run(res: BacktestResult, bm1: BacktestResult | None = None,
                  bm3: BacktestResult | None = None) -> dict:
    """The 6-4 scorecard for one run (plus the BM1/BM3-relative block)."""
    nav, dates = res.nav, res.dates
    rets = nav_returns(nav)
    rf = session_rf(res.rf_period)
    c = cagr(nav, dates)
    mdd = max_drawdown(nav)
    years = _years(dates)
    mean_equity = float(np.nanmean(res.equity)) if len(res.equity) else 0.0
    costs = res.total_costs
    out = {
        "id": res.id,
        "cost_multiplier": res.cost_multiplier,
        "total_return": total_return(nav),
        "cagr": c,
        "vol": annual_vol(rets),
        "sharpe": sharpe(rets, rf),
        "mdd": mdd,
        "calmar": calmar(c, mdd),
        "yearly": yearly_returns(nav, dates),
        "periods": period_returns(nav, dates),
        # Round-trip turnover: the engine's traded value counts both the buy and
        # the sell leg, so halve it (spec 4-1 "20 turns a year" is round trips).
        "turnover": (res.total_traded_value / 2.0 / mean_equity / years) if mean_equity > 0 and years > 0 else 0.0,
        "cost_total": costs.total,
        "cost_commission": costs.commission,
        "cost_tax": costs.tax,
        "cost_slippage": costs.slippage,
        "cost_pct_per_year": (costs.total / mean_equity / years) if mean_equity > 0 and years > 0 else 0.0,
        "avg_cash_weight": float(1.0 - np.nanmean(res.exposure)) if len(res.exposure) else 1.0,
        "banked": float(sum(res.banked_by_year.values())),
        "topped_up": float(sum(res.topup_by_year.values())),
        "cash_flows_by_year": cash_flow_ledger(res),
        "open_positions": len(res.open_positions),
    }
    out.update(trade_stats(res))
    for prefix, bm in (("bm1", bm1), ("bm3", bm3)):
        if bm is None or len(bm.nav) != len(nav):
            continue
        b_rets = nav_returns(bm.nav)
        beta, alpha = beta_alpha(rets, b_rets, rf)
        up, down = capture_ratios(monthly_returns(nav, dates), monthly_returns(bm.nav, bm.dates))
        b_cagr = cagr(bm.nav, bm.dates)
        b_mdd = max_drawdown(bm.nav)
        b_periods = period_returns(bm.nav, bm.dates)
        out[f"{prefix}_excess_cagr"] = c - b_cagr
        out[f"{prefix}_ir"] = information_ratio(rets, b_rets)
        out[f"{prefix}_beta"] = beta
        out[f"{prefix}_alpha"] = alpha
        out[f"{prefix}_up_capture"] = up
        out[f"{prefix}_down_capture"] = down
        out[f"{prefix}_period_win"] = {
            k: (None if v is None or b_periods.get(k) is None else v > b_periods[k]) for k, v in out["periods"].items()
        }
        out[f"{prefix}_beats_risk_adjusted"] = bool(
            out["sharpe"] > sharpe(b_rets, session_rf(bm.rf_period)) and out["calmar"] > calmar(b_cagr, b_mdd))
    return out
