"""Spec 9-31 (2026-12-09): Naver halt bars fixed in the PriceBook, the KRX limit
price on its tick grid, a name whose own market is shut judged on its last
session, and the dividend warning. All on synthetic data."""
import random
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import numpy as np
import polars as pl

from strategy.common.prices import PriceBook, fix_halt_bars
from strategy.trend_following.config import StrategyParams, get_variant
from strategy.trend_following.costs import CostModel, tick_size
from strategy.trend_following.dataset import build_dataset
from strategy.trend_following.research import ResearchRequest, run_research
from strategy.trend_following.runner import run_backtest
from strategy.trend_following.scoring import compute_scores
from strategy.trend_following.signals import _traded, compute_features
from strategy.trend_following.snapshot import dataset_sha256, load_snapshot, read_manifest, save_snapshot
from tests.strategy.trend_following.helpers import business_days, make_frame, path, synthetic_dataset

FX = 1300.0


def _with_halt(frame: pl.DataFrame, rows: range) -> pl.DataFrame:
    """Naver's halt bars on `rows`: O/H/L = 0, close = the last close before them, volume 0."""
    o, h, lo, c, v = (frame.get_column(k).to_numpy().copy() for k in ("Open", "High", "Low", "Close", "Volume"))
    last = c[rows.start - 1]
    for i in rows:
        o[i] = h[i] = lo[i] = 0.0
        c[i] = last
        v[i] = 0.0
    return frame.with_columns(pl.Series("Open", o), pl.Series("High", h), pl.Series("Low", lo),
                              pl.Series("Close", c), pl.Series("Volume", v))


def _flat_at_close(frame: pl.DataFrame, rows: range) -> pl.DataFrame:
    """The same halt written as a flat bar at the close (what the fix should produce)."""
    halted = _with_halt(frame, rows)
    c = halted.get_column("Close").to_numpy()
    o, h, lo = (halted.get_column(k).to_numpy().copy() for k in ("Open", "High", "Low"))
    for i in rows:
        o[i] = h[i] = lo[i] = c[i]
    return halted.with_columns(pl.Series("Open", o), pl.Series("High", h), pl.Series("Low", lo))


class TestFixHaltBars(unittest.TestCase):
    def setUp(self):
        self.dates = business_days(date(2020, 1, 2), 60)
        self.frame = make_frame(self.dates, path(10_000.0, [(60, 0.002)]))
        self.halt = range(30, 33)

    def test_from_frames_replaces_zero_ohl_by_the_close_and_keeps_volume_zero(self):
        book = PriceBook.from_frames({"X": _with_halt(self.frame, self.halt)}, self.dates)
        for i in self.halt:
            c = book.close[i, 0]
            self.assertGreater(c, 0)
            self.assertEqual((book.open[i, 0], book.high[i, 0], book.low[i, 0]), (c, c, c))
            self.assertEqual(book.volume[i, 0], 0.0)
        # other bars untouched
        ref = PriceBook.from_frames({"X": self.frame}, self.dates)
        other = [i for i in range(60) if i not in self.halt]
        for f in ("open", "high", "low", "close", "volume"):
            self.assertTrue(np.array_equal(getattr(book, f)[other], getattr(ref, f)[other]), f)

    def test_counts_cells_is_idempotent_and_leaves_missing_bars(self):
        raw = PriceBook(dates=self.dates[:3], tickers=["A", "B"],
                        open=np.array([[0.0, np.nan], [5.0, 0.0], [-1.0, 3.0]]),
                        high=np.array([[0.0, np.nan], [6.0, 0.0], [7.0, 3.0]]),
                        low=np.array([[0.0, np.nan], [4.0, 0.0], [4.0, 3.0]]),
                        close=np.array([[9.0, np.nan], [5.0, 0.0], [6.0, 3.0]]),
                        volume=np.array([[0.0, np.nan], [10.0, 0.0], [10.0, 1.0]]))
        self.assertEqual(fix_halt_bars(raw), 4)        # A row 0: 3 cells, A row 2: open
        self.assertEqual(raw.open[0, 0], 9.0)
        self.assertEqual(raw.open[2, 0], 6.0)
        self.assertTrue(np.isnan(raw.open[0, 1]))       # no bar: left NaN
        self.assertEqual(raw.low[1, 1], 0.0)             # close 0 is not "positive": left as is
        self.assertEqual(fix_halt_bars(raw), 0)

    def test_donchian_exit_atr_and_range_low_after_a_halt(self):
        """The 0 low used to sit in the Donchian-10 low (no exit for 10 sessions), ATR20
        and the 52-week low; with the fix the halt equals a flat bar at the close."""
        dates = business_days(date(2020, 1, 2), 400)
        closes = path(10_000.0, [(300, 0.003), (100, -0.01)])
        frame = make_frame(dates, closes)
        halt = range(298, 301)
        start = date(2020, 6, 1)
        idx = 2000.0 * np.cumprod(np.full(len(dates), 1.0005))
        got = build_dataset(dates, idx, {"X": _with_halt(frame, halt)}, start, {"X": "KOSPI"}, {"X": "X"})
        want = build_dataset(dates, idx, {"X": _flat_at_close(frame, halt)}, start, {"X": "KOSPI"}, {"X": "X"})
        p = StrategyParams()
        fg, fw = compute_features(got, p), compute_features(want, p)
        self.assertTrue(np.array_equal(fg.exit_channel, fw.exit_channel))
        self.assertTrue(np.allclose(fg.atr, fw.atr, equal_nan=True))
        # the exit fires within 10 sessions of the halt (prices fall from session 300)
        self.assertTrue(fg.exit_channel[301:311, 0].any())
        sg, sw = compute_scores(got.stocks, p), compute_scores(want.stocks, p)
        self.assertTrue(np.allclose(sg.range52, sw.range52, equal_nan=True))
        self.assertGreater(np.nanmin(got.stocks.low), 0.0)

    def test_load_daily_inputs_goes_through_the_fix(self):
        from strategy.common import inputs
        halted = _with_halt(self.frame, self.halt)
        idx = pl.DataFrame({"Date": self.dates, "Close": np.full(60, 2000.0)})
        with patch.object(inputs, "get_historical_data", lambda tk, _s: idx if tk == "KS11" else halted):
            got = inputs.load_daily_inputs([{"ticker": "000001", "name": "X", "market": "KOSPI"}], start="2020-01-01")
        self.assertGreater(np.nanmin(got.book.low), 0.0)
        self.assertEqual(got.book.volume[31, 0], 0.0)


class TestSnapshotHashOfRawArrays(unittest.TestCase):
    def test_a_snapshot_with_raw_halt_bars_loads_fixed_and_its_hash_stays_valid(self):
        ds = synthetic_dataset()
        j = ds.stocks.col("UP")
        for f in (ds.stocks.open, ds.stocks.high, ds.stocks.low):
            f[100:103, j] = 0.0                       # a snapshot saved before the fix
        ds.stocks.volume[100:103, j] = 0.0
        raw_hash = dataset_sha256(ds)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "snap"
            man = save_snapshot(ds, folder)
            self.assertEqual(man["sha256"], raw_hash)
            self.assertEqual(read_manifest(folder)["sha256"], raw_hash)
            back = load_snapshot(folder)            # verifies against the raw arrays, then fixes
        c = back.stocks.close[100:103, j]
        for f in ("open", "high", "low"):
            self.assertTrue(np.array_equal(getattr(back.stocks, f)[100:103, j], c), f)
        self.assertTrue(np.array_equal(back.stocks.volume[100:103, j], np.zeros(3)))


class TestLimitPricesOnTheTickGrid(unittest.TestCase):
    def test_upper_limit_crossing_into_a_coarser_band(self):
        cm = CostModel()
        d = date(2024, 3, 4)
        self.assertEqual(cm.limit_prices(d, "KOSPI", 1_996), (1_398.0, 2_590.0))   # was 2,591

    def test_known_values_unchanged(self):
        cm = CostModel()
        pre, post = date(2022, 3, 4), date(2024, 3, 4)
        self.assertEqual(cm.limit_prices(pre, "KOSPI", 1_030), (721.0, 1_335.0))
        self.assertEqual(cm.limit_prices(pre, "KOSPI", 10_000), (7_000.0, 13_000.0))
        self.assertEqual(cm.limit_prices(post, "KOSPI", 12_340)[1], 16_040.0)

    def test_random_prices_land_on_the_grid_inside_the_band(self):
        cm = CostModel()
        rng = random.Random(7)
        for _ in range(2000):
            d = rng.choice([date(2022, 6, 1), date(2024, 6, 1)])
            m = rng.choice(["KOSPI", "KOSDAQ"])
            tick0 = tick_size(d, m, 10 ** rng.uniform(2.5, 6))
            prev = float(max(1, round(10 ** rng.uniform(2.5, 6) / tick0)) * tick0)
            down, up = cm.limit_prices(d, m, prev)
            ut, dt = tick_size(d, m, up), tick_size(d, m, down)
            self.assertAlmostEqual(up / ut, round(up / ut), places=6, msg=(d, m, prev, up))
            self.assertAlmostEqual(down / dt, round(down / dt), places=6, msg=(d, m, prev, down))
            self.assertLessEqual(up, prev * 1.3 + 1e-6)
            self.assertGreaterEqual(down, prev * 0.7 - 1e-6)
            self.assertGreater(up + tick_size(d, m, prev * 1.3), prev * 1.3)   # the largest such price
            self.assertLess(down - tick_size(d, m, prev * 0.7), prev * 0.7)


def _index_frame(dates, closes):
    return pl.DataFrame({"Date": dates, "Close": np.asarray(closes, dtype=float)})


def _us_holiday_mondays_dataset():
    """KOSPI + NASDAQ, both rising, three names each (<= max_positions, so B holds all six);
    the US is shut on every third Monday (the weekly check day), Korea always open."""
    days = business_days(date(2020, 1, 2), 700)
    mondays = [d for d in days if d.weekday() == 0]
    us_closed = set(mondays[::3])
    us_days = [d for d in days if d not in us_closed]
    n_kr, n_us = len(days), len(us_days)
    kr = {f"00{i}000": 0.0015 + 0.0004 * i for i in range(1, 4)}
    us = {f"US{i}": 0.0015 + 0.0004 * i for i in range(1, 4)}
    frames = {tk: make_frame(days, path(50_000.0, [(n_kr, g)])) for tk, g in kr.items()}
    frames.update({tk: make_frame(us_days, path(100.0, [(n_us, g)])) for tk, g in us.items()})
    markets = {**{tk: "KOSPI" for tk in kr}, **{tk: "NASDAQ" for tk in us}}
    ds = build_dataset(
        days, None, frames, date(2021, 1, 4), markets, {tk: tk for tk in markets},
        bm_frames={"278530": make_frame(days, path(10_000.0, [(n_kr, 0.0005)])),
                   "QQQ": make_frame(us_days, path(300.0, [(n_us, 0.0005)]))},
        bm_markets={"278530": "ETF", "QQQ": "NASDAQ"},
        market_index_frames={"KOSPI": _index_frame(days, 2000.0 * np.cumprod(np.full(n_kr, 1.0005))),
                             "NASDAQ": _index_frame(us_days, 10000.0 * np.cumprod(np.full(n_us, 1.0005)))},
        fx_frame=pl.DataFrame({"Date": days, "Close": np.full(len(days), FX)}),
        info={"markets": ["KOSPI", "NASDAQ"]},
    )
    return ds, set(us), us_closed


class TestOwnMarketClosedIsNotHalted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds, cls.us, cls.us_closed = _us_holiday_mondays_dataset()
        cls.feats = compute_features(cls.ds, StrategyParams())

    def test_traded_on_a_closed_day_is_the_last_session(self):
        b, f = self.ds.stocks, self.feats
        j = b.col("US1")
        closed = [t for t, d in enumerate(b.dates) if d in self.us_closed and t > 0]
        self.assertTrue(closed)
        self.assertTrue((b.volume[closed, j] == 0).all())          # filled closed days
        self.assertTrue(f.traded[closed, j].all())                  # but not "halted"
        self.assertFalse(self.ds.open_cols[closed, j].any())
        self.assertTrue(self.ds.open_cols[:, b.col("001000")].all())

    def test_traded_helper(self):
        vol = np.array([[5.0, 0.0], [0.0, 0.0], [0.0, 3.0], [4.0, 0.0]])
        open_cols = np.array([[True, True], [True, False], [False, False], [True, True]])
        got = _traded(vol, open_cols)
        # col 0: halted on row 1 (market open, volume 0); row 2 closed -> row 1's False
        # col 1: row 0 halted (False); rows 1-2 closed -> False carried; row 3 halted
        self.assertEqual(got.tolist(), [[True, False], [False, False], [False, False], [True, False]])
        self.assertTrue(np.array_equal(_traded(vol, None), vol != 0))
        self.assertTrue(np.array_equal(_traded(vol, np.ones_like(open_cols)), vol != 0))

    def test_b_keeps_us_holdings_over_a_us_holiday_check_day(self):
        res = run_backtest(self.ds, self.feats, StrategyParams(), get_variant("B"), CostModel())
        us_bought = [t for t in res.trades if t.ticker in self.us]
        self.assertTrue(us_bought)                                  # B does hold US names
        rank_out = [t for t in res.trades if t.reason == "rank_out"]
        self.assertEqual(rank_out, [])

    def test_b_used_to_sell_them(self):
        """Control: with the plain volume test the same data sells US names as rank_out."""
        from strategy.trend_following import signals
        with patch.object(signals, "_traded", lambda vol, _cols: ~(vol == 0)):
            feats = compute_features(self.ds, StrategyParams())
        res = run_backtest(self.ds, feats, StrategyParams(), get_variant("B"), CostModel())
        self.assertTrue({t.ticker for t in res.trades if t.reason == "rank_out"} & self.us)

    def test_kospi_alone_has_no_open_cols(self):
        ds = synthetic_dataset()
        self.assertIsNone(ds.open_cols)
        f = compute_features(ds, StrategyParams())
        self.assertTrue(np.array_equal(f.traded, ~(ds.stocks.volume == 0)))


class TestDividendWarning(unittest.TestCase):
    def test_report_warns_that_the_strategy_gets_no_dividends(self):
        res = run_research(synthetic_dataset(), ResearchRequest(start=date(2021, 1, 4), variant_ids=("A0",),
                                                                cost_multipliers=(1.0,), run_event_study=False))
        self.assertTrue(any("no cash dividends" in w and "BM2" in w for w in res.warnings), res.warnings)


if __name__ == "__main__":
    unittest.main()
