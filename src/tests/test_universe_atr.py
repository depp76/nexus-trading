"""Trading Universe's ATR% Rank column (docs/ui.md 8.167): data.indicators.atr_percentile,
its place in fetch_historical_changes, and the StockTable bar / range filter / column order."""
import unittest
from datetime import date, datetime, timedelta

import numpy as np
import polars as pl
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])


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

    def test_exactly_seventy_percent_passes_seventy_and_up(self):
        from data.indicators import atr_percentile
        from ui.universe_views import matches
        got = atr_percentile(_ohlc(n=221, seed=125), "005930")
        self.assertEqual((got["n"], got["rank"]), (201, 0.7))
        state = lambda key, lo, hi=None: {"market": "ALL", "status": "", "search": "",  # noqa: E731
                                           "ranges": {key: [lo, hi]}}
        row = lambda key, v: {"market": "KOSPI", "status": "", "name": "A", "ticker": "A",  # noqa: E731
                              "mode": "pct", "values": {key: v}}
        for key in ("atr", "range52w"):
            with self.subTest(key=key):
                self.assertTrue(matches(row(key, got["rank"]), state(key, 70)))
                self.assertTrue(matches(row(key, (170 - 100) / (200 - 100)), state(key, 70)))
                self.assertFalse(matches(row(key, 0.695), state(key, 70)))
                self.assertTrue(matches(row(key, 0.7), state(key, None, 70)))
                self.assertFalse(matches(row(key, 0.705), state(key, None, 70)))

    def test_settled_session_recomputes_an_atr_one_day_behind(self):
        from data.indicators import session_settled
        from threads.universe_threads import _reversal_due
        for ticker, day, before, after in (("005930", "2026-12-15", datetime(2026, 12, 15, 20, 20),
                                            datetime(2026, 12, 15, 20, 45)),
                                           ("AAPL", "2026-12-14", datetime(2026, 12, 14, 16, 25),
                                            datetime(2026, 12, 14, 16, 50))):
            with self.subTest(ticker=ticker):
                prev = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
                item = {"ticker": ticker, "quote_day": day,
                        "changes": {"reversal": {"date": day}, "atr": {"date": prev}}}
                at = lambda now: (lambda t, d: session_settled(t, d, now=now))  # noqa: E731
                self.assertFalse(_reversal_due(item, at(before)))      # not final yet
                self.assertTrue(_reversal_due(item, at(after)))
                item["reversal_day"] = day                              # done once this session
                self.assertFalse(_reversal_due(item, at(after)))
                current = {**item, "reversal_day": None, "changes": {"reversal": {"date": day}, "atr": {"date": day}}}
                self.assertFalse(_reversal_due(current, at(after)))
                no_atr = {**current, "changes": {"reversal": {"date": day}, "atr": None}}
                self.assertFalse(_reversal_due(no_atr, at(after)))


class TestAtrColumn(unittest.TestCase):
    def test_order_groups_and_bar_delegate(self):
        from ui.universe_columns import (COLUMNS, COL_ATR, COL_BETA, COL_MA20DIV, COL_PRICE, COL_RANGE52W,
                                         GROUP_START_COLS)
        from ui.universe_table import StockTable
        self.assertEqual([c.key for c in COLUMNS[COL_BETA:COL_PRICE + 2]],
                         ["beta", "atr", "range52w", "ma20div", "ma60div", "price", "chg"])   # 8.172
        self.assertEqual((COL_ATR, COL_RANGE52W), (COL_BETA + 1, COL_BETA + 2))
        self.assertIn(COL_ATR, GROUP_START_COLS)
        self.assertIn(COL_MA20DIV, GROUP_START_COLS)
        self.assertNotIn(COL_RANGE52W, GROUP_START_COLS)
        table = StockTable()
        self.assertIs(table.itemDelegateForColumn(COL_ATR), table.itemDelegateForColumn(COL_RANGE52W))

    def test_bar_payload_color_and_tooltip(self):
        from ui.colors import WARN
        from ui.theme import TEXT, TEXT_FAINT
        from ui.universe_columns import COL_ATR
        from ui.universe_table import StockTable
        table = StockTable()
        table.setRowCount(4)
        base = {"pct": 6.449, "low": 2.808, "high": 12.09, "n": 252, "date": "2026-12-14"}
        for row, rank in enumerate((0.633, 0.95, 0.1)):
            table._set_atr_cell(row, {}, {"atr": {**base, "rank": rank}})
        data = table.item(0, COL_ATR).data(Qt.ItemDataRole.UserRole)
        self.assertEqual((data["low"], data["high"], data["pos_label"]), ("2.8%", "12.1%", "63%"))
        self.assertAlmostEqual(data["pos"], 0.633)
        self.assertEqual([table.item(r, COL_ATR).data(Qt.ItemDataRole.UserRole)["color"] for r in range(3)],
                         [TEXT, WARN, TEXT_FAINT])
        tip = table.item(0, COL_ATR).toolTip()
        for part in ("6.45%", "2026-12-14", "252", "63%"):
            self.assertIn(part, tip)
        table._set_atr_cell(3, {"is_index": True}, {"atr": {**base, "rank": 0.5}})
        self.assertIsNone(table.item(3, COL_ATR).data(Qt.ItemDataRole.UserRole))

    def test_floored_columns_hand_their_share_back(self):
        # Every min_width fits but some columns' weighted share is below theirs: the
        # floors are taken from the others, not added on top (no scrollbar).
        from ui.universe_columns import COLUMNS
        from ui.universe_table import StockTable
        floor = sum(c.min_width for c in COLUMNS)
        for width in (floor + 40, floor + 120):
            with self.subTest(width=width):
                table = StockTable()
                table.resize(width, 600)
                table.show()
                table.load_data([{"ticker": "000001", "name": "A", "market": "KOSPI", "price": 1.0, "changes": {}}])
                app.processEvents()
                widths = [table.columnWidth(c) for c in range(table.columnCount())]
                self.assertEqual(sum(widths), table.viewport().width())
                self.assertTrue(all(w >= c.min_width for w, c in zip(widths, COLUMNS)))

    def test_header_and_the_ma_div_floor(self):
        # docs/ui.md 8.169: the header is "ATR%(20)", and MA20 / MA60 Div keep 76 px
        # (53 px of bold text + 8 px padding each side + the sort arrow; measured on
        # Windows -- the offscreen test platform has no real font metrics) even at
        # the narrowest layout, where they had 58 px and read "MA2...".
        from ui.universe_columns import COLUMNS, COL_ATR, COL_MA20DIV, COL_MA60DIV
        from ui.universe_table import StockTable
        self.assertEqual(COLUMNS[COL_ATR].label, "ATR%(20)")
        floor = sum(c.min_width for c in COLUMNS)
        for width in (floor + 4, floor + 400):
            with self.subTest(width=width):
                table = StockTable()
                table.resize(width, 600)
                table.show()
                table.load_data([{"ticker": "000001", "name": "A", "market": "KOSPI", "price": 1.0, "changes": {}}])
                app.processEvents()
                for col in (COL_MA20DIV, COL_MA60DIV):
                    self.assertGreaterEqual(table.columnWidth(col), 76)
                from ui.universe_columns import COL_W1
                self.assertGreater(table.columnWidth(COL_MA20DIV), table.columnWidth(COL_W1))

    def test_range_filter_reads_the_rank(self):
        from ui.universe_table import StockTable
        from ui.universe_views import matches
        atr = {"pct": 5.0, "low": 2.0, "high": 9.0, "n": 252, "date": "2026-12-14"}
        table = StockTable()
        table.load_data([
            {"ticker": "A", "name": "A", "market": "KOSPI", "price": 1.0, "changes": {"atr": {**atr, "rank": 0.9}}},
            {"ticker": "B", "name": "B", "market": "KOSPI", "price": 1.0, "changes": {"atr": {**atr, "rank": 0.4}}},
            {"ticker": "C", "name": "C", "market": "KOSPI", "price": 1.0, "changes": {}},
        ])
        state = {"market": "ALL", "status": "", "search": "", "ranges": {"atr": [80, None]}}
        kept = sorted(v["ticker"] for v in table.all_row_values() if matches(v, state))
        self.assertEqual(kept, ["A"])
        low = {"market": "ALL", "status": "", "search": "", "ranges": {"atr": [None, 50]}}
        self.assertEqual(sorted(v["ticker"] for v in table.all_row_values() if matches(v, low)), ["B"])


if __name__ == "__main__":
    unittest.main()
