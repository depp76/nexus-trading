"""Trading Universe's ATR% Rank column (docs/ui.md 8.167): data.indicators.atr_percentile,
its place in fetch_historical_changes, and the StockTable bar / range filter / column order."""
import unittest
from unittest.mock import MagicMock, patch
from datetime import date, datetime, timedelta

import numpy as np
import polars as pl


def _weekdays(n: int, end: date = date(2025, 12, 31)) -> list:
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return days[::-1]


def _ohlc(n=300, seed=5, end=date(2025, 12, 31)) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    spread = np.abs(rng.normal(0, 0.015, n)) * close * np.linspace(0.5, 1.5, n)
    high = close + spread * rng.uniform(0.2, 1.0, n)
    low = close - spread * rng.uniform(0.2, 1.0, n)
    return pl.DataFrame({"Date": _weekdays(n, end), "Open": close, "High": high, "Low": low,
                         "Close": close, "Volume": [1000.0] * n})


def _reference(df: pl.DataFrame, period=20, window=252):
    """The same ATR% written out plainly: Wilder's average seeded with the first `period` ranges."""
    h, lo, c = (df[k].to_list() for k in ("High", "Low", "Close"))
    tr = [max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))]
    atr = [sum(tr[:period]) / period]
    for r in tr[period:]:
        atr.append((atr[-1] * (period - 1) + r) / period)
    pct = [a / c[i + period] * 100 for i, a in enumerate(atr)][-window:]
    now = pct[-1]
    return now, sum(1 for p in pct if p < now) / (len(pct) - 1), min(pct), max(pct), len(pct)


class TestAtrPercentile(unittest.TestCase):
    def test_matches_the_plain_calculation(self):
        from data.indicators import atr_percentile
        df = _ohlc()
        got = atr_percentile(df, "005930")
        now, rank, low, high, n = _reference(df)
        self.assertEqual(n, 252)
        for key, want in (("pct", now), ("rank", rank), ("low", low), ("high", high)):
            self.assertAlmostEqual(got[key], want, places=10, msg=key)
        self.assertEqual((got["n"], got["date"]), (252, "2025-12-31"))

    def test_rank_ends_are_the_years_lowest_and_highest(self):
        from data.indicators import atr_percentile
        df = _ohlc()
        base = atr_percentile(df, "AAPL")
        self.assertTrue(0.0 <= base["rank"] <= 1.0)
        # A last day ten times as wide puts today's ATR% at the top of the year.
        wide = df.with_columns(
            pl.when(pl.col("Date") == pl.col("Date").max()).then(pl.col("Close") * 1.5)
            .otherwise(pl.col("High")).alias("High"))
        top = atr_percentile(wide, "AAPL")
        self.assertEqual(top["rank"], 1.0)
        self.assertAlmostEqual(top["high"], top["pct"])

    def test_an_unsettled_bar_is_left_out(self):
        from data.indicators import atr_percentile
        today = date(2026, 12, 15)
        df = _ohlc(end=today)
        during = atr_percentile(df, "005930", now=datetime(2026, 12, 15, 11, 0))
        after = atr_percentile(df, "005930", now=datetime(2026, 12, 15, 21, 0))
        self.assertEqual(during["date"], "2026-12-14")
        self.assertEqual(after["date"], "2026-12-15")
        self.assertAlmostEqual(during["pct"], _reference(df.head(df.height - 1))[0], places=10)

    def test_too_few_bars_or_no_high_low_is_none(self):
        from data.indicators import ATR_MIN_SESSIONS, ATR_PERIOD, atr_percentile
        df = _ohlc()
        self.assertIsNone(atr_percentile(df.tail(ATR_PERIOD + ATR_MIN_SESSIONS - 1), "005930"))
        self.assertEqual(atr_percentile(df.tail(ATR_PERIOD + ATR_MIN_SESSIONS), "005930")["n"], ATR_MIN_SESSIONS)
        self.assertIsNone(atr_percentile(df.drop("High"), "005930"))
        self.assertIsNone(atr_percentile(pl.DataFrame(), "005930"))

    def test_bad_bars_are_left_out(self):
        from data.indicators import atr_percentile
        df = _ohlc()
        bad = df.with_columns(pl.when(pl.int_range(pl.len()) == 100).then(float("inf"))
                              .otherwise(pl.col("High")).alias("High"))
        got = atr_percentile(bad, "005930")
        want = _reference(df.with_row_index().filter(pl.col("index") != 100).drop("index"))
        self.assertAlmostEqual(got["pct"], want[0], places=10)
        self.assertTrue(np.isfinite(got["high"]))

    def test_in_the_changes_of_pct_rows_only(self):
        from data.indicators import fetch_historical_changes
        df = _ohlc(end=date.today() - timedelta(days=7))
        last = float(df["Close"][-1])
        self.assertEqual(fetch_historical_changes("005930", last, df)["atr"]["n"], 252)
        self.assertNotIn("atr", fetch_historical_changes("^TNX", last, df, mode="bp"))


class TestAtrReviewCodex(unittest.TestCase):
    """code review/codex.md 2026-12-15 (ATR% rank), checked with Fable 5.2."""

    def test_a_text_cell_drops_its_bar_not_the_rows_changes(self):
        from data.indicators import atr_percentile, fetch_historical_changes
        df = _ohlc(end=date.today() - timedelta(days=7))
        text = df.with_columns(pl.col("High").cast(pl.Utf8))
        text = text.with_columns(pl.when(pl.int_range(pl.len()) == 100).then(pl.lit("bad"))
                                 .otherwise(pl.col("High")).alias("High"))
        want = _reference(df.with_row_index().filter(pl.col("index") != 100).drop("index"))
        self.assertAlmostEqual(atr_percentile(text, "005930")["pct"], want[0], places=10)
        last = float(df["Close"][-1]) * 1.01
        clean, broken = fetch_historical_changes("005930", last, df), fetch_historical_changes("005930", last, text)
        for key in ("1d", "1m", "ma20_div", "ma60_div"):
            self.assertAlmostEqual(broken[key], clean[key], places=10, msg=key)

    def test_a_bar_whose_close_is_outside_its_range_is_left_out(self):
        from data.indicators import atr_percentile
        df = _ohlc()
        last = df.height - 1
        bad = df.with_columns(pl.when(pl.int_range(pl.len()) == last).then(1.0)
                              .otherwise(pl.col("High")).alias("High"))
        got = atr_percentile(bad, "005930")
        want = _reference(df.head(last))
        self.assertEqual(got["date"], df["Date"][last - 1].isoformat())
        self.assertAlmostEqual(got["pct"], want[0], places=10)
        self.assertAlmostEqual(got["rank"], want[1], places=10)


    def test_settled_session_recomputes_an_atr_one_day_behind(self):
        from data.indicators import session_settled
        from services.universe import _reversal_due
        for ticker, day, before, after in (("005930", "2026-12-15", datetime(2026, 12, 15, 20, 20),
                                            datetime(2026, 12, 15, 20, 45)),
                                           ("AAPL", "2026-12-14", datetime(2026, 12, 14, 16, 25),
                                            datetime(2026, 12, 14, 16, 50))):
            with self.subTest(ticker=ticker):
                prev = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
                item = {"ticker": ticker, "quote_day": day,
                        "changes": {"reversal": {"date": day}, "atr": {"date": prev}, "atr14": {"date": prev}}}
                at = lambda now: (lambda t, d: session_settled(t, d, now=now))  # noqa: E731
                self.assertFalse(_reversal_due(item, at(before)))      # not final yet
                self.assertTrue(_reversal_due(item, at(after)))
                item["reversal_day"] = day                              # done once this session
                self.assertFalse(_reversal_due(item, at(after)))
                current = {**item, "reversal_day": None, "changes": {"reversal": {"date": day}, "atr": {"date": day},
                                                                   "atr14": {"date": day}}}
                self.assertFalse(_reversal_due(current, at(after)))
                no_atr = {**current, "changes": {"reversal": {"date": day}, "atr": None, "atr14": None}}
                self.assertFalse(_reversal_due(no_atr, at(after)))


if __name__ == "__main__":
    unittest.main()


# ── docs/ui.md 8.177: the ATR%(20) chart window ────────────────────────────
class TestAtrHistory(unittest.TestCase):
    def test_last_year_ending_on_the_columns_figure(self):
        from data.indicators import ATR_PERIOD, atr_history, atr_percentile
        df = _ohlc()
        got = atr_history(df, "005930")
        self.assertEqual(len(got["pct"]), 252)
        self.assertEqual(got["rank"], atr_percentile(df, "005930"))
        self.assertAlmostEqual(got["pct"][-1], got["rank"]["pct"], places=12)
        self.assertEqual(got["dates"][-1], date(2025, 12, 31))
        closes = df["Close"].to_list()[-252:]
        self.assertEqual(got["close"], closes)
        for a, c, p in zip(got["atr"], got["close"], got["pct"]):
            self.assertAlmostEqual(a / c * 100, p, places=10)
        # The first ATR belongs to bar ATR_PERIOD: with a short frame the dates start there.
        short = atr_history(_ohlc(n=ATR_PERIOD + 130), "005930")
        self.assertEqual(short["dates"][0], _weekdays(ATR_PERIOD + 130)[ATR_PERIOD])

    def test_none_where_the_column_has_none(self):
        from data.indicators import atr_history
        self.assertIsNone(atr_history(_ohlc(n=100), "005930"))


class _FakeThread:
    def __init__(self, *args):
        self.args = args
        self.finished = MagicMock()

    def start(self):
        pass


class TestAtrChartReviewCodex(unittest.TestCase):
    """code review/codex.md 2026-12-16 (docs/ui.md 8.177)."""


    def test_3_bars_are_read_once_for_rank_and_line(self):
        from data import indicators
        df = _ohlc(n=200)
        with patch.object(indicators, "session_settled", side_effect=[False, True]) as settled:
            got = indicators.atr_history(df, "005930")
        self.assertEqual(settled.call_count, 1)
        rank = got["rank"]
        self.assertEqual(rank["date"], got["dates"][-1].isoformat())
        self.assertEqual(rank["n"], len(got["pct"]))
        self.assertEqual(rank["pct"], got["pct"][-1])


