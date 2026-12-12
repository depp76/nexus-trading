"""strategy/trend_following/signals.py — Layer signals of trend_following.md
(2-1 market regime, 2-2 stock trend, 2-3 entry trigger, 2-4 ranking inputs,
3 exit conditions) computed as date x ticker arrays.

Everything here is vectorised over a ``Dataset`` (see dataset.py): the engine
in backtest.py only indexes these arrays at decision time. Rolling windows use
``min_periods == window`` so the first rows are NaN, which every comparison
turns into False -- a name with too little history can neither pass a filter
nor trigger an entry. Flow-based signals stay all-False (and the strength all
NaN) when the dataset has no investor-flow data.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import date

import numpy as np
import pandas as pd

from strategy.trend_following.config import StrategyParams


# ---------------------------------------------------------------------------
# Rolling helpers (pandas does the windowing; inputs/outputs are numpy)
# ---------------------------------------------------------------------------
def rolling(a: np.ndarray, window: int, fn: str, min_periods: int | None = None) -> np.ndarray:
    """Rolling `fn` ('mean' | 'sum' | 'max' | 'min' | 'std') along axis 0."""
    arr = np.asarray(a, dtype=float)
    two_d = arr.ndim == 2
    frame = pd.DataFrame(arr if two_d else arr[:, None])
    out = getattr(frame.rolling(window, min_periods=min_periods or window), fn)().to_numpy()
    return out if two_d else out[:, 0]


def shift(a: np.ndarray, n: int) -> np.ndarray:
    """Shift along axis 0 by n rows (positive = look back), NaN-filled."""
    arr = np.asarray(a, dtype=float)
    out = np.full_like(arr, np.nan)
    if n <= 0:
        return arr.copy() if n == 0 else out
    if n < arr.shape[0]:
        out[n:] = arr[:-n]
    return out


def lead(a: np.ndarray, n: int) -> np.ndarray:
    """Look ahead by n rows along axis 0 (row t holds the value of t+n), NaN-filled at the tail."""
    arr = np.asarray(a, dtype=float)
    out = np.full_like(arr, np.nan)
    if 0 < n < arr.shape[0]:
        out[:-n] = arr[n:]
    return out


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    prev_close = shift(close, 1)
    hl = high - low
    hc = np.abs(high - prev_close)
    lc = np.abs(low - prev_close)
    return np.fmax(hl, np.fmax(hc, lc))


def atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, window: int) -> np.ndarray:
    """Average True Range as a simple rolling mean of the true range."""
    return rolling(true_range(high, low, close), window, "mean")


# ---------------------------------------------------------------------------
# 2-1 L1 market regime (weekly check)
# ---------------------------------------------------------------------------
def weekly_check_days(dates: list[date], weekday: int) -> np.ndarray:
    """Boolean mask of the one trading day per ISO week on which the weekly
    checks run: the first trading day whose weekday is >= `weekday`
    (0=Mon .. 4=Fri), or the week's last trading day if that weekday and every
    later one were holidays."""
    n = len(dates)
    mask = np.zeros(n, dtype=bool)
    if n == 0:
        return mask
    weekday = int(min(max(weekday, 0), 4))
    start = 0
    while start < n:
        y, w, _ = dates[start].isocalendar()
        end = start
        while end + 1 < n and dates[end + 1].isocalendar()[:2] == (y, w):
            end += 1
        pick = end
        for i in range(start, end + 1):
            if dates[i].weekday() >= weekday:
                pick = i
                break
        mask[pick] = True
        start = end + 1
    return mask


def regime_state(index_close: np.ndarray, dates: list[date], params: StrategyParams) -> tuple[np.ndarray, np.ndarray]:
    """(regime_on, check_day): risk-on when KOSPI close > MA60 and MA60 is
    above its value 5 sessions earlier, evaluated on the weekly check day and
    held until the next one (2-1)."""
    close = np.asarray(index_close, dtype=float)
    ma = rolling(close, params.regime_ma, "mean")
    raw_ok = (close > ma) & (ma > shift(ma, params.regime_slope_lookback))
    check_day = weekly_check_days(dates, params.check_weekday)
    state = np.zeros(len(close), dtype=bool)
    current = False
    seen_check = False
    for t in range(len(close)):
        if check_day[t] or not seen_check:
            current = bool(raw_ok[t])
            seen_check = seen_check or check_day[t]
        state[t] = current
    return state, check_day


# ---------------------------------------------------------------------------
# Feature bundle
# ---------------------------------------------------------------------------
@dataclass
class Features:
    """date x ticker signal arrays (bool unless noted) plus the 1-D regime."""
    trend_ok: np.ndarray        # 2-2 L2: close > MA60, MA60 rising, MA20 > MA60
    breakout: np.ndarray        # 2-3 price condition: close > prior 20-session high
    vol_ok: np.ndarray          # 2-3 V
    flow_ok: np.ndarray         # 2-3 F
    liquid: np.ndarray          # 2-0 liquidity floor on 20-day average trading value
    traded: np.ndarray          # 2-0 halted names out: False on a session whose volume is 0 (_traded)
    exit_channel: np.ndarray    # 3-1: close < prior 10-session low
    flow_exit: np.ndarray       # 3-3 FX: 10-day net sell and close < MA20
    atr: np.ndarray             # float: ATR20
    adv: np.ndarray             # float: 20-day average trading value (KRW)
    flow_strength: np.ndarray   # float: 20-day FI net buy / 20-day avg trading value (NaN without flows)
    rs: np.ndarray              # float: 60-day return minus KOSPI 60-day return
    high52_prox: np.ndarray     # float: close / 252-session high (variant B)
    ma_short: np.ndarray        # float: MA20
    regime_on: np.ndarray       # 1-D bool, weekly-held L1 state
    check_day: np.ndarray       # 1-D bool, weekly check days
    has_flows: bool
    flow_coverage: float        # fraction of (date, ticker) cells with a flow value
    # T x N bool: the L1 state of each name's own market (spec 9-25). With one market every
    # column equals regime_on; regime_on is then "any selected market risk-on".
    regime_cols: np.ndarray | None = None


def _relative_strength(ds, close: np.ndarray, idx: np.ndarray, by_market, p: StrategyParams) -> np.ndarray:
    """2-4 RS: each name's `rs_window` return minus its index's (its own market's index per
    column with several markets, spec 9-25; else the one KOSPI series)."""
    ret_w = close / shift(close, p.rs_window) - 1.0
    if by_market:
        idx_cols = ds.index_cols()
        return ret_w - (idx_cols / shift(idx_cols, p.rs_window) - 1.0)
    idx_ret = idx / shift(idx, p.rs_window) - 1.0
    return ret_w - idx_ret[:, None]


def _flow_features(ds, close: np.ndarray, adv: np.ndarray, ma_s: np.ndarray, p: StrategyParams,
                   flow_lead: int) -> tuple[bool, np.ndarray, np.ndarray, np.ndarray, float]:
    """(has_flows, flow_strength, flow_ok, flow_exit, flow_coverage): the 2-3 F filter, the
    3-3 FX exit and the 2-4 flow strength; all-False / NaN when the dataset has no flows."""
    fi = getattr(ds, "flow_fi", None)
    has_flows = fi is not None and bool(np.isfinite(fi).any())
    if not has_flows:
        return (False, np.full(close.shape, np.nan), np.zeros(close.shape, dtype=bool),
                np.zeros(close.shape, dtype=bool), 0.0)
    fi = np.asarray(fi, dtype=float)
    if flow_lead > 0:
        # Validation-only contamination (checklist A2, NEX-28): row t holds the flow of
        # t+flow_lead (look-ahead). Never set in a real run; default 0 = spec 5 convention.
        fi = lead(fi, flow_lead)
    flow_long = rolling(fi, p.flow_long_window, "sum")
    flow_short = rolling(fi, p.flow_short_window, "sum")
    flow_exit_sum = rolling(fi, p.flow_exit_window, "sum")
    with np.errstate(divide="ignore", invalid="ignore"):
        flow_strength = np.where(adv > 0, flow_long / adv, np.nan)
    flow_ok = (flow_long > 0) & (flow_short > 0)
    flow_exit = (flow_exit_sum < 0) & (close < ma_s)
    flow_coverage = float(np.isfinite(fi).mean()) if fi.size else 0.0
    return True, flow_strength, flow_ok, flow_exit, flow_coverage


def _regime_features(b, idx: np.ndarray, by_market, p: StrategyParams,
                     shape: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(regime_on, check_day, regime_cols): the 2-1 L1 state. With several markets (spec 9-25)
    each column follows its own market's index and regime_on is "any market risk-on"."""
    if by_market:
        states = {m: regime_state(arr, b.dates, p) for m, arr in by_market.items()}
        check_day = next(iter(states.values()))[1]
        regime_cols = np.empty(shape, dtype=bool)
        base_state = regime_state(idx, b.dates, p)[0]
        for j, tk in enumerate(b.tickers):
            st = states.get(b.market_of(tk))
            regime_cols[:, j] = st[0] if st is not None else base_state
        regime_on = np.any(np.stack([st[0] for st in states.values()]), axis=0)
    else:
        regime_on, check_day = regime_state(idx, b.dates, p)
        regime_cols = np.repeat(regime_on[:, None], shape[1], axis=1)
    return regime_on, check_day, regime_cols


def _traded(vol: np.ndarray, open_cols: np.ndarray | None) -> np.ndarray:
    """2-0 halted names out: False on a session whose volume is 0. NaN volume (no bar)
    stays True -- the other filters already fail on it. On a session the name's own
    market was shut (several markets, `open_cols` False) the name is judged on its last
    session of its market instead (spec 9-31): a US name on a US holiday that is a KRX
    weekly check day is not "halted" (variant B used to sell every US holding there).
    With one market (`open_cols` None) this is exactly ``vol != 0``."""
    traded = ~(vol == 0)
    if open_cols is None:
        return traded
    open_cols = np.asarray(open_cols, dtype=bool)
    if open_cols.all():
        return traded
    vals = pd.DataFrame(np.where(open_cols, traded, np.nan)).ffill().to_numpy()
    held = np.where(np.isnan(vals), traded, vals == 1.0)
    return np.where(open_cols, traded, held)


def compute_features(ds, params: StrategyParams, flow_lead: int = 0) -> Features:
    """All layer signals for `ds` (a dataset.Dataset) under `params`."""
    b = ds.stocks
    close, high, low, vol = b.close, b.high, b.low, b.volume
    p = params

    value = close * vol
    adv = rolling(value, p.volume_window, "mean")
    liquid = adv >= p.min_avg_trading_value
    traded = _traded(vol, getattr(ds, "open_cols", None))

    ma_s = rolling(close, p.trend_ma_short, "mean")
    ma_l = rolling(close, p.trend_ma_long, "mean")
    trend_ok = (close > ma_l) & (ma_l > shift(ma_l, p.trend_slope_lookback)) & (ma_s > ma_l)

    prev_high = shift(rolling(high, p.breakout_window, "max"), 1)
    breakout = close > prev_high

    vol_avg_prev = shift(rolling(vol, p.volume_window, "mean"), 1)
    vol_ok = vol >= p.volume_ratio_min * vol_avg_prev

    prev_low = shift(rolling(low, p.exit_window, "min"), 1)
    exit_channel = close < prev_low

    atr_arr = atr(high, low, close, p.atr_window)

    idx = np.asarray(ds.index_close, dtype=float)
    by_market = getattr(ds, "index_by_market", None)
    rs = _relative_strength(ds, close, idx, by_market, p)

    high52 = rolling(high, p.high_52w_window, "max", min_periods=max(20, int(p.high_52w_window * 0.8)))
    high52_prox = close / high52

    has_flows, flow_strength, flow_ok, flow_exit, flow_coverage = _flow_features(ds, close, adv, ma_s, p, flow_lead)
    regime_on, check_day, regime_cols = _regime_features(b, idx, by_market, p, close.shape)

    return Features(
        trend_ok=trend_ok, breakout=breakout, vol_ok=vol_ok, flow_ok=flow_ok, liquid=liquid, traded=traded,
        exit_channel=exit_channel, flow_exit=flow_exit, atr=atr_arr, adv=adv,
        flow_strength=flow_strength, rs=rs, high52_prox=high52_prox, ma_short=ma_s,
        regime_on=regime_on, check_day=check_day, has_flows=has_flows, flow_coverage=flow_coverage,
        regime_cols=regime_cols,
    )


def with_check_weekday(f: Features, ds, params: StrategyParams) -> Features:
    """`f` (``compute_features(ds, q)`` for some q) recomputed for ``params.check_weekday``:
    the weekday only enters the 2-1 L1 regime (``regime_state``: check days and the state
    held between them), so only regime_on / check_day / regime_cols are rebuilt and every
    other array is shared with `f`. Equal to ``compute_features(ds, params)`` when `params`
    differs from q in check_weekday alone (the robustness E1 runs, review 2026-11-20 M11;
    test_robustness_cache.py checks the equality)."""
    idx = np.asarray(ds.index_close, dtype=float)
    regime_on, check_day, regime_cols = _regime_features(
        ds.stocks, idx, getattr(ds, "index_by_market", None), params, f.liquid.shape)
    return replace(f, regime_on=regime_on, check_day=check_day, regime_cols=regime_cols)


# Fields whose change rebuilds only some feature arrays (``with_params``, spec 9-37): the
# breakout channel, the L2 trend (its long MA and slope; the short MA is shared), the L1 regime.
_PARTIAL_FIELDS = {
    "breakout_window": "breakout",
    "trend_ma_long": "trend", "trend_slope_lookback": "trend",
    "regime_ma": "regime", "regime_slope_lookback": "regime", "check_weekday": "regime",
}
# Fields compute_features never reads (the 2-5 score fields; test_robustness_cache.py checks it).
FEATURE_FREE_PREFIXES = ("score_", "gate_")


def with_params(f: Features, ds, base: StrategyParams, params: StrategyParams) -> Features:
    """``compute_features(ds, params)`` from `f` = ``compute_features(ds, base)``: when `params`
    differs from `base` only in the fields of ``_PARTIAL_FIELDS`` (and score-only fields), only
    the arrays those fields feed are rebuilt -- with the same expressions as compute_features, so
    the result is bit-identical -- and the rest is shared with `f`; any other difference falls
    back to a full ``compute_features``. `f` itself when nothing it holds changes. The robustness
    E2 neighbours N1-N5 move one such field each (spec 9-37)."""
    changed = {fl.name for fl in fields(StrategyParams) if getattr(base, fl.name) != getattr(params, fl.name)}
    changed = {c for c in changed if not c.startswith(FEATURE_FREE_PREFIXES)}
    if not changed:
        return f
    if not changed <= set(_PARTIAL_FIELDS):
        return compute_features(ds, params)
    parts = {_PARTIAL_FIELDS[c] for c in changed}
    b = ds.stocks
    close = b.close
    p = params
    upd = {}
    if "breakout" in parts:
        prev_high = shift(rolling(b.high, p.breakout_window, "max"), 1)
        upd["breakout"] = close > prev_high
    if "trend" in parts:
        ma_s = f.ma_short
        ma_l = rolling(close, p.trend_ma_long, "mean")
        upd["trend_ok"] = (close > ma_l) & (ma_l > shift(ma_l, p.trend_slope_lookback)) & (ma_s > ma_l)
    if "regime" in parts:
        idx = np.asarray(ds.index_close, dtype=float)
        upd["regime_on"], upd["check_day"], upd["regime_cols"] = _regime_features(
            b, idx, getattr(ds, "index_by_market", None), p, close.shape)
    return replace(f, **upd)


def entry_regime(f, t: int, n: int) -> np.ndarray:
    """Per-name L1 state on session t: `f.regime_cols[t]` when the features carry it
    (several markets, spec 9-25), else the single `regime_on[t]` for every name."""
    cols = getattr(f, "regime_cols", None)
    if cols is not None:
        return np.asarray(cols[t], dtype=bool)
    return np.full(n, bool(f.regime_on[t]))


def rank_desc_score(*columns: np.ndarray) -> np.ndarray:
    """2-4 ranking score: sum of ascending ranks (1 = lowest) of each column,
    so the best candidate has the highest score.

    Missing values (spec 9-32): a column with no finite value adds nothing, so
    without investor flows the score is the relative-strength rank alone. In a
    column that has finite values the k non-finite entries share the lowest
    rank, the average (k + 1) / 2 of the places 1..k, whatever their position;
    the finite entries take k+1..n. Ties among finite values keep the stable
    ordinal ranks (the earlier position ranks lower): that rule is unchanged
    and still a pending user decision (9-31)."""
    if not columns:
        return np.zeros(0)
    n = len(columns[0])
    score = np.zeros(n, dtype=float)
    for col in columns:
        finite = np.isfinite(col)
        k = n - int(finite.sum())
        if k == n:
            continue
        v = np.where(finite, col, -np.inf)
        order = np.argsort(v, kind="stable")
        ranks = np.empty(n, dtype=float)
        ranks[order] = np.arange(1, n + 1, dtype=float)
        if k:
            ranks[~finite] = (k + 1) / 2.0
        score += ranks
    return score
