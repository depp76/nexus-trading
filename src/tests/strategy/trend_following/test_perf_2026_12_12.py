"""Speed-ups of the research path (trend_following.md 9-37, code review/gemini.md 2026-12-12):
every result must be exactly the former one. Each test keeps a copy of the code as it was
(the per-session entry masks, the pandas reindex, the per-call score arrays, the full feature
rebuild, the sorted tax table) and compares with ==, never approximately."""
import math
import unittest
from dataclasses import fields, replace
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import polars as pl

from strategy.common.prices import PriceBook, align_frame, calendar_keys
from strategy.trend_following.backtest import Engine, Order, TrendFollowingPolicy
from strategy.trend_following.config import E2_NEIGHBORS, VARIANTS, StrategyParams, get_variant
from strategy.trend_following.costs import CostModel, normalize_market
from strategy.trend_following.dataset import build_dataset
from strategy.trend_following.research import SCORE_MEMO_KEY, ResearchRequest, cached_scores, run_research
from strategy.trend_following.robustness import RobustnessRequest, run_robustness
from strategy.trend_following.scoring import ScoreMemo, compute_scores
from strategy.trend_following.scoring_policy import ScoringPolicy
from strategy.trend_following.signals import compute_features, entry_regime, rank_desc_score, with_params
from tests.strategy.trend_following.helpers import business_days, flow_frame, make_frame, synthetic_dataset
from tests.strategy.trend_following.test_markets import _two_market_dataset

START = date(2021, 1, 4)


def _random_dataset(seed: int = 7, n_names: int = 24, n_days: int = 720):
    """Random walks with trends, volume spikes and flows: more breakouts than slots, so the
    ranking, the slot count and the weekly score buys are all exercised."""
    rng = np.random.default_rng(seed)
    dates = business_days(date(2020, 1, 2), n_days)
    n = len(dates)
    frames, flows = {}, {}
    for j in range(n_names):
        drift = rng.normal(0.0008, 0.0015)
        rets = rng.normal(drift, 0.02, n)
        closes = 10_000.0 * np.cumprod(1.0 + rets)
        tk = f"S{j:02d}"
        frame = make_frame(dates, np.round(closes), volume=float(rng.integers(5e5, 5e6)),
                           spread=0.01, volume_spikes={int(i): 3.0 for i in rng.integers(0, n, 40)})
        halted = np.zeros(n, dtype=bool)
        halted[rng.integers(0, n, 60)] = True                  # halt sessions: volume 0 (the traded flag)
        frames[tk] = frame.with_columns(pl.when(pl.Series(halted)).then(0.0).otherwise(pl.col("Volume")).alias("Volume"))
        segs = [(int(k), float(v)) for k, v in zip(rng.integers(20, 120, 12), rng.normal(0, 3000, 12))]
        flows[tk] = flow_frame(dates, closes, segs, retail=-100.0)
    index_close = 2000.0 * np.cumprod(1.0 + rng.normal(0.0003, 0.01, n))
    return build_dataset(
        dates, index_close, frames, START, {k: "KOSPI" for k in frames}, {k: k for k in frames},
        bm_frame=make_frame(dates, 30_000.0 * np.cumprod(1.0 + rng.normal(0.0003, 0.01, n))),
        bm_ticker="ETF_TR", bm_is_total_return=True, flow_frames=flows,
        rf_frame=pl.DataFrame({"Date": dates, "Rate": np.full(n, 3.0)}), rf_source="test")


def _datasets():
    return {"random": _random_dataset(), "synthetic": synthetic_dataset(with_flows=True),
            "two_market": _two_market_dataset()}


# ---------------------------------------------------------------------------
# The former code, kept verbatim for the comparisons
# ---------------------------------------------------------------------------
class _OldTrendFollowingPolicy(TrendFollowingPolicy):
    """``decide`` with the entry and variant-B masks built on every session, as before 9-37."""

    def decide(self, t, eng):
        f, p, v, b = self.f, self.p, self.v, eng.book
        orders = []
        exiting, trimming = self.pending_sells(eng)
        for tk, pos in eng.positions.items():
            if tk in exiting:
                continue
            j = pos.col
            c = b.close[t, j]
            if not np.isfinite(c):
                continue
            reason = None
            if f.exit_channel[t, j]:
                reason = "channel"
            elif pos.stop_price is not None and c < pos.stop_price:
                reason = "stop"
            elif v.flow_exit and f.flow_exit[t, j]:
                reason = "flow"
            if reason:
                orders.append(self.full_exit(eng, tk, reason))
                exiting.add(tk)
                trimming.discard(tk)
        if f.check_day[t]:
            orders.extend(self._weight_trims(t, eng, exiting | trimming))
        pending_buys = {o.ticker for o in eng.pending if o.side == "buy"}
        staying = len([tk for tk in eng.positions if tk not in exiting])
        slots = p.max_positions - staying - len(pending_buys)
        entry_ok = entry_regime(f, t, b.N) if v.regime else np.ones(b.N, dtype=bool)
        if not entry_ok.any():
            return orders
        if v.mode == "high52":
            rebalance = self._old_high52(t, eng, exiting, pending_buys, entry_ok)
            ranked_out = {o.ticker for o in rebalance if o.reason == "rank_out"}
            return [o for o in orders if o.reason != "weight_trim" or o.ticker not in ranked_out] + rebalance
        if slots <= 0:
            return orders
        held = np.zeros(b.N, dtype=bool)
        for pos in eng.positions.values():
            held[pos.col] = True
        for tk in pending_buys:
            if tk in b._col:
                held[b.col(tk)] = True
        mask = f.trend_ok[t] & f.breakout[t] & f.liquid[t] & f.traded[t] & ~held & entry_ok
        if v.volume:
            mask &= f.vol_ok[t]
        if v.flow:
            mask &= f.flow_ok[t]
        cands = np.flatnonzero(mask)
        if cands.size == 0:
            return orders
        if cands.size > slots:
            score = rank_desc_score(f.flow_strength[t, cands], f.rs[t, cands])
            rs_c = np.where(np.isfinite(f.rs[t, cands]), f.rs[t, cands], -np.inf)
            cands = cands[np.lexsort((-rs_c, -score))][:slots]
        equity = eng.equity_now
        for j in cands:
            qty = self._size(t, j, equity, b.close[t, j])
            if qty > 0:
                orders.append(Order(b.tickers[j], "buy", qty, "entry", stop_offset=p.stop_atr_multiple * f.atr[t, j],
                                    weight_cap=p.max_weight))
        return orders

    def _old_high52(self, t, eng, exiting, pending_buys, entry_ok):
        f, p, b = self.f, self.p, eng.book
        if not f.check_day[t]:
            return []
        prox = np.where(np.isfinite(f.high52_prox[t]), f.high52_prox[t], -np.inf)
        eligible = f.trend_ok[t] & f.liquid[t] & f.traded[t] & np.isfinite(f.high52_prox[t])
        eligible &= entry_ok
        cands = np.flatnonzero(eligible)
        if cands.size == 0:
            return []
        target_cols = cands[np.argsort(-prox[cands], kind="stable")][:p.max_positions]
        target = {b.tickers[j] for j in target_cols}
        orders = []
        for tk in list(eng.positions):
            if tk not in target and tk not in exiting:
                orders.append(self.full_exit(eng, tk, "rank_out"))
                exiting.add(tk)
        equity = eng.equity_now
        for j in target_cols:
            tk = b.tickers[j]
            if tk in eng.positions or tk in pending_buys:
                continue
            qty = self._equal_size(equity, b.close[t, j])
            if qty > 0:
                orders.append(Order(tk, "buy", qty, "entry", stop_offset=p.stop_atr_multiple * f.atr[t, j],
                                    weight_cap=p.max_weight))
        return orders


class _OldScoringPolicy(ScoringPolicy):
    """ScoringPolicy whose weekly buy mask is built on every check day, as before 9-37."""

    def decide(self, t, eng):
        f, p, sb, b = self.f, self.p, self.sb, eng.book
        orders = []
        weekly = bool(f.check_day[t])
        exiting, trimming = self.pending_sells(eng)
        for tk, pos in eng.positions.items():
            if tk in exiting:
                continue
            j = pos.col
            c = b.close[t, j]
            if not np.isfinite(c):
                continue
            reason = None
            if sb.ma50_div[t, j] < 0:
                reason = "ma50_exit"
            elif pos.stop_price is not None and c < pos.stop_price:
                reason = "stop"
            elif weekly and sb.gate[t, j] and sb.total_rank[t, j] < p.score_sell_pct:
                reason = "score_rank_out"
            if reason:
                orders.append(self.full_exit(eng, tk, reason))
                exiting.add(tk)
                trimming.discard(tk)
        if weekly:
            orders.extend(self._weight_trims(t, eng, exiting | trimming))
        entry_ok = entry_regime(f, t, eng.book.N)
        if not weekly or not entry_ok.any():
            return orders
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
        rank = sb.total_rank[t]
        with np.errstate(invalid="ignore"):
            mask = sb.gate[t] & (rank >= p.score_buy_pct) & f.traded[t] & ~held & entry_ok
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


def _old_align(df, calendar, cols):
    """align_frame before 9-37 (the pandas reindex)."""
    if df is None or df.is_empty() or "Date" not in df.columns:
        return {c: np.full(len(calendar), np.nan) for c in cols}
    present = [c for c in cols if c in df.columns]
    pdf = df.select(["Date"] + present).to_pandas()
    pdf["Date"] = pd.to_datetime(pdf["Date"]).dt.date
    pdf = pdf.drop_duplicates("Date", keep="last").set_index("Date").reindex(calendar)
    out = {}
    for c in cols:
        if c in present:
            out[c] = pd.to_numeric(pdf[c], errors="coerce").to_numpy(dtype=float)
        else:
            out[c] = np.full(len(calendar), np.nan)
    return out


def _old_compute_scores(book, p):
    """compute_scores before 9-37 (every array computed on every call)."""
    from strategy.trend_following.scoring import REFERENCE_R10_WINDOW, pct_rank_rows
    from strategy.trend_following.signals import atr, rolling, shift
    close, high, low, vol = book.close, book.high, book.low, book.volume
    adv = rolling(close * vol, p.volume_window, "mean")
    with np.errstate(invalid="ignore"):
        liquid = adv >= p.min_avg_trading_value
    ma_l = rolling(close, p.score_ma_long, "mean")
    ma_s = rolling(close, p.score_ma_short, "mean")
    with np.errstate(divide="ignore", invalid="ignore"):
        ma50_div = close / ma_l - 1.0
        ma20_div = close / ma_s - 1.0
        r10 = close / shift(close, REFERENCE_R10_WINDOW) - 1.0
        r3 = close / shift(close, p.score_r_short) - 1.0
        min_periods = max(20, int(p.score_range_window * 0.8))
        hi = rolling(high, p.score_range_window, "max", min_periods=min_periods)
        lo = rolling(low, p.score_range_window, "min", min_periods=min_periods)
        if p.score_range_mode == "high52_prox":
            range52 = close / hi
        else:
            range52 = np.where(hi > lo, (close - lo) / (hi - lo), np.nan)
        atr_pct = atr(high, low, close, p.atr_window) / close
        if p.score_vol_normalize:
            scale = np.where(atr_pct > 0, atr_pct, np.nan)
            ma20_n, r10_n, r3_n = ma20_div / scale, r10 / scale, r3 / scale
        else:
            ma20_n, r10_n, r3_n = ma20_div, r10, r3
    pct = {"ma50_div": pct_rank_rows(ma50_div, liquid), "range52": pct_rank_rows(range52, liquid),
           "ma20_div": pct_rank_rows(ma20_n, liquid), "r10": pct_rank_rows(r10_n, liquid),
           "r3": pct_rank_rows(r3_n, liquid)}
    with np.errstate(invalid="ignore"):
        overheated = liquid & (pct["ma20_div"] > p.gate_overheat_pct)
        gate = liquid & (ma50_div > 0) & (range52 >= p.gate_range_min) & ~overheated
    total = pct["ma50_div"] + pct["range52"] - pct["r3"]
    return dict(ma50_div=ma50_div, range52=range52, ma20_div=ma20_div, r10=r10, r3=r3, atr_pct=atr_pct,
                liquid=liquid, overheated=overheated, gate=gate, trend_score=pct["ma50_div"] + pct["range52"],
                timing_score=-pct["r3"], total=total, total_rank=pct_rank_rows(total, gate), pct=pct)


def _old_tax_rate(cm, trade_date, market):
    if not cm.tax_table:
        return 0.0
    years = sorted(cm.tax_table)
    year = trade_date.year
    if year not in cm.tax_table:
        year = years[0] if year < years[0] else years[-1]
    m = str(market or "").strip().upper()
    m = m if m in ("KOSDAQ", "ETF", "NASDAQ", "NYSE") else "KOSPI"
    return float(cm.tax_table[year].get(m, 0.0))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _same(a: np.ndarray, b: np.ndarray) -> bool:
    """Bit-for-bit equal (NaN where NaN), same dtype and shape."""
    a, b = np.asarray(a), np.asarray(b)
    if a.dtype != b.dtype or a.shape != b.shape:
        return False
    if a.dtype.kind == "f":
        return bool(np.array_equal(np.isnan(a), np.isnan(b)) and a[~np.isnan(a)].tobytes() == b[~np.isnan(b)].tobytes())
    return a.tobytes() == b.tobytes()


def _assert_results_equal(tc, a, b, label):
    tc.assertTrue(_same(a.nav, b.nav), label)
    tc.assertTrue(_same(a.equity, b.equity), label)
    tc.assertTrue(_same(a.cash, b.cash), label)
    tc.assertEqual(a.trades, b.trades, label)
    tc.assertEqual(a.costs_by_year, b.costs_by_year, label)
    tc.assertEqual(a.open_positions, b.open_positions, label)


def _run(ds, feats, params, vid, cm, policy_cls=None, scoring_cls=None):
    v = get_variant(vid)
    if v.mode == "score":
        pv = v.apply(params)
        eng = Engine(ds.stocks, ds.rf_period, pv, cm, ds.start_idx, vid, adv=feats.adv)
        return eng.run((scoring_cls or ScoringPolicy)(feats, pv, v, compute_scores(ds.stocks, pv)))
    eng = Engine(ds.stocks, ds.rf_period, params, cm, ds.start_idx, vid, adv=feats.adv)
    return eng.run((policy_cls or TrendFollowingPolicy)(feats, params, v))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
class TestEngineUnchanged(unittest.TestCase):
    """The precomputed entry / B / score-buy masks, math.isfinite on scalars and the unread
    _mark total leave every fill, trade and NAV of every 6-2 row as it was."""

    def test_every_variant_on_every_dataset(self):
        p = StrategyParams()
        for name, ds in _datasets().items():
            feats = compute_features(ds, p)
            for vid in VARIANTS:
                v = get_variant(vid)
                if v.needs_flows and not feats.has_flows:
                    continue
                for mult in (0.0, 1.0, 2.0):
                    cm = CostModel().scaled(mult)
                    new = _run(ds, feats, p, vid, cm)
                    old = _run(ds, feats, p, vid, cm, _OldTrendFollowingPolicy, _OldScoringPolicy)
                    _assert_results_equal(self, new, old, (name, vid, mult))
                    if name == "random":
                        self.assertGreater(len(new.trades), 0, (vid, mult))     # the rows really trade

    def test_cached_mask_is_never_written(self):
        ds = _random_dataset(seed=3)
        feats = compute_features(ds, StrategyParams())
        pol = TrendFollowingPolicy(feats, StrategyParams(), get_variant("B"))
        eng = Engine(ds.stocks, ds.rf_period, StrategyParams(), CostModel(), ds.start_idx, "B", adv=feats.adv)
        eng.run(pol)
        prox, eligible = pol.high52_base()
        fin = np.isfinite(feats.high52_prox)
        np.testing.assert_array_equal(eligible, feats.trend_ok & feats.liquid & feats.traded & fin)
        np.testing.assert_array_equal(prox, np.where(fin, feats.high52_prox, -np.inf))


class TestCostsUnchanged(unittest.TestCase):
    def test_tax_rate_and_market_names(self):
        for cm in (CostModel(), CostModel(tax_table={2023: {"KOSPI": 0.002}, 2021: {"KOSPI": 0.003, "KOSDAQ": 0.001}})):
            for y in range(2015, 2031):
                for mk in ("KOSPI", "kosdaq", " ETF ", "NASDAQ", "nyse", "", None, "KONEX", 5):
                    d = date(y, 6, 1)
                    self.assertEqual(cm.tax_rate(d, mk), _old_tax_rate(cm, d, mk), (y, mk))
        self.assertEqual(CostModel(tax_table={}).tax_rate(date(2024, 1, 2), "KOSPI"), 0.0)
        for mk in ("kospi", "Kosdaq", "etf", "nasdaq", "NYSE", "x", "", None, 1.5):
            for _ in range(2):          # second call answers from the memo
                want = str(mk or "").strip().upper()
                want = want if want in ("KOSDAQ", "ETF", "NASDAQ", "NYSE") else "KOSPI"
                self.assertEqual(normalize_market(mk), want)


class TestAlignFrame(unittest.TestCase):
    def _check(self, df, calendar, cols=("Open", "High", "Low", "Close", "Volume", "Absent")):
        want = _old_align(df, calendar, list(cols))
        got = align_frame(df, calendar, list(cols))
        self.assertEqual(list(want), list(got))
        for c in cols:
            self.assertTrue(_same(got[c], want[c]), c)

    def test_random_frames(self):
        rng = np.random.default_rng(5)
        base = date(2020, 1, 1)
        for it in range(300):
            cal = sorted(base + timedelta(days=int(x)) for x in rng.choice(120, int(rng.integers(0, 60)), replace=False))
            if it % 7 == 0:
                cal = cal[::-1] + cal[:2]               # unsorted, repeated sessions
            n = int(rng.integers(1, 80))
            days = [base + timedelta(days=int(x)) for x in rng.integers(-10, 130, n)]   # duplicates, outside dates
            if it % 3 == 1:
                dcol = pl.Series("Date", [datetime(d.year, d.month, d.day, int(rng.integers(0, 24))) for d in days])
            else:
                dcol = pl.Series("Date", days, dtype=pl.Date)
            if it % 5 == 2:
                dcol = pl.Series("Date", [None if rng.random() < 0.2 else v for v in dcol.to_list()], dtype=dcol.dtype)
            vals = rng.normal(100, 30, n)
            df = pl.DataFrame({
                "Date": dcol,
                "Close": vals,
                "Open": pl.Series(rng.integers(-1000, 1000, n), dtype=pl.Int64),
                "High": pl.Series([None if rng.random() < 0.2 else float(v) for v in vals], dtype=pl.Float64),
                "Low": pl.Series([None if rng.random() < 0.2 else int(v) for v in vals], dtype=pl.Int32),
                "Volume": pl.Series(vals.astype(np.float32)),
            })
            self._check(df, cal)

    def test_frames_the_fast_path_hands_back(self):
        cal = [date(2020, 1, 2), date(2020, 1, 3), date(2020, 1, 6)]
        # strings (pd.to_numeric coerces), a time-zone-aware Date, a datetime calendar
        self._check(pl.DataFrame({"Date": ["2020-01-02", "2020-01-03"], "Close": ["1", "x"]}), cal, ("Close",))
        tz = pl.DataFrame({"Date": [datetime(2020, 1, 2, 15), datetime(2020, 1, 3, 15)], "Close": [1.0, 2.0]}
                          ).with_columns(pl.col("Date").dt.replace_time_zone("UTC"))
        self._check(tz, cal, ("Close",))
        dated = pl.DataFrame({"Date": cal, "Close": [1.0, 2.0, 3.0], "Flag": [True, False, True]})
        self._check(dated, [datetime(2020, 1, 2), datetime(2020, 1, 3)], ("Close",))
        self._check(dated, cal, ("Close", "Flag"))
        self.assertIsNone(calendar_keys([datetime(2020, 1, 2)]))
        self._check(None, cal, ("Close",))
        self._check(pl.DataFrame({"Date": [], "Close": []}, schema={"Date": pl.Date, "Close": pl.Float64}), cal, ("Close",))

    def test_price_book_from_frames(self):
        rng = np.random.default_rng(11)
        cal = business_days(date(2021, 1, 4), 300)
        frames = {}
        for j in range(12):
            n = 300 - int(rng.integers(0, 120))
            sub = cal[-n:]
            frames[f"T{j}"] = make_frame(sub + sub[-3:], rng.normal(100, 5, n + 3))  # repeated last dates
        frames["T0"] = frames["T0"].with_columns(pl.lit(0.0).alias("Low"))          # halt-bar fix still applies
        book = PriceBook.from_frames(frames, cal)
        for j, tk in enumerate(frames):
            want = _old_align(frames[tk], cal, ["Open", "High", "Low", "Close", "Volume"])
            self.assertTrue(_same(book.close[:, j], want["Close"]), tk)
            self.assertTrue(_same(book.volume[:, j], want["Volume"]), tk)
            if tk != "T0":
                self.assertTrue(_same(book.low[:, j], want["Low"]), tk)
        self.assertTrue(_same(book.low[:, 0], np.where(np.isfinite(book.close[:, 0]), book.close[:, 0], np.nan)))


class TestScoreMemo(unittest.TestCase):
    def test_score_books_with_and_without_the_memo(self):
        ds = _random_dataset(seed=9)
        memo = ScoreMemo()
        for ma in (60, 50, 80):
            for vid in ("C1", "C2", "C3"):
                p = get_variant(vid).apply(replace(StrategyParams(), score_ma_long=ma))
                old = _old_compute_scores(ds.stocks, p)
                for sb in (compute_scores(ds.stocks, p), compute_scores(ds.stocks, p, memo=memo),
                           compute_scores(ds.stocks, p, memo=memo, include_reference_r10=False)):
                    for k, want in old.items():
                        if k == "pct":
                            continue
                        self.assertTrue(_same(getattr(sb, k), want), (vid, ma, k))
                    self.assertLessEqual(set(sb.pct), set(old["pct"]))
                    for k in sb.pct:
                        self.assertTrue(_same(sb.pct[k], old["pct"][k]), (vid, ma, k))
                self.assertNotIn("r10", compute_scores(ds.stocks, p, memo=memo, include_reference_r10=False).pct)

    def test_memo_follows_the_book(self):
        a, b = _random_dataset(seed=1), _random_dataset(seed=2)
        memo = ScoreMemo()
        p = StrategyParams()
        compute_scores(a.stocks, p, memo=memo)
        sb = compute_scores(b.stocks, p, memo=memo)
        self.assertTrue(_same(sb.total, _old_compute_scores(b.stocks, p)["total"]))

    def test_cached_scores_share_one_memo(self):
        ds = _random_dataset(seed=4)
        cache: dict = {}
        p1 = get_variant("C1").apply(StrategyParams())
        p2 = get_variant("C2").apply(StrategyParams())
        s1, s2 = cached_scores(ds, p1, cache), cached_scores(ds, p2, cache)
        self.assertIsInstance(cache[SCORE_MEMO_KEY], ScoreMemo)
        self.assertIs(s1.liquid, s2.liquid)          # shared, not recomputed
        self.assertTrue(_same(s2.total, _old_compute_scores(ds.stocks, p2)["total"]))


class TestWithParams(unittest.TestCase):
    def _assert_features_equal(self, a, b, label):
        for f in fields(a):
            x, y = getattr(a, f.name), getattr(b, f.name)
            if isinstance(x, np.ndarray):
                self.assertTrue(_same(x, y), (label, f.name))
            else:
                self.assertEqual(x, y, (label, f.name))

    def test_every_e2_neighbour_and_combinations(self):
        p = StrategyParams()
        for name, ds in _datasets().items():
            base = compute_features(ds, p)
            moves = [{f: v} for _, f, v, _ in E2_NEIGHBORS] + [
                {"breakout_window": 25, "trend_ma_long": 120, "regime_ma": 20},
                {"trend_slope_lookback": 3, "regime_slope_lookback": 10, "check_weekday": 2},
                {"volume_window": 10},                                   # not partial: full rebuild
                {"breakout_window": 15, "rs_window": 120},               # mixed: full rebuild
            ]
            for mv in moves:
                pn = replace(p, **mv)
                self._assert_features_equal(with_params(base, ds, p, pn), compute_features(ds, pn), (name, mv))

    def test_score_only_change_returns_the_same_bundle(self):
        ds = synthetic_dataset(with_flows=True)
        base = compute_features(ds, StrategyParams())
        self.assertIs(with_params(base, ds, StrategyParams(), replace(StrategyParams(), score_ma_long=80,
                                                                       gate_range_min=0.5)), base)


class TestRunnersUnchanged(unittest.TestCase):
    """Research and robustness on a dataset with every variant runnable: the shared memo and the
    partial E2 rebuilds give the numbers a fresh computation per run gives."""

    def test_research_and_robustness(self):
        ds = _random_dataset(seed=13)
        req = ResearchRequest(start=START, variant_ids=tuple(VARIANTS), cost_multipliers=(1.0,),
                              run_event_study=False, include_flows=True)
        res = run_robustness(ds, RobustnessRequest(req))
        fresh = run_research(ds, req)
        for a, b in zip(res.research.runs, fresh.runs):
            self.assertEqual((a.id, a.kind), (b.id, b.kind))
            self.assertTrue(_same(a.nav, b.nav), a.id)
            self.assertEqual(a.trades, b.trades, a.id)
        p, cm = StrategyParams(), CostModel()
        from strategy.trend_following.metrics import summarize_run
        from strategy.trend_following.robustness import (
            neighbor_params, period_stats, stats_from_metrics, variant_for_neighbor,
        )
        from strategy.trend_following.runner import run_backtest
        self.assertTrue(res.neighbor_runs)
        for r in res.neighbor_runs:
            pn = neighbor_params(p, r.field, r.value)
            v = variant_for_neighbor(r.variant, r.field)
            scores = _old_scorebook(ds, v.apply(pn)) if v.mode == "score" else None
            out = run_backtest(ds, compute_features(ds, pn), pn, v, cm, scores=scores)
            self.assertEqual(r.whole, stats_from_metrics(summarize_run(out)), (r.nid, r.variant))
            self.assertEqual(r.periods, period_stats(out.nav, out.dates, out.rf_period), (r.nid, r.variant))


def _old_scorebook(ds, p):
    from strategy.trend_following.scoring import ScoreBook
    d = _old_compute_scores(ds.stocks, p)
    return ScoreBook(dates=list(ds.stocks.dates), tickers=list(ds.stocks.tickers), **d)


class TestScalarFinite(unittest.TestCase):
    def test_math_isfinite_matches_numpy_on_engine_values(self):
        for x in (np.float64(1.0), np.float64("nan"), np.float64("inf"), -np.float64("inf"), 0.0, np.float32(2.5)):
            self.assertEqual(math.isfinite(x), bool(np.isfinite(x)))


if __name__ == "__main__":
    unittest.main()
