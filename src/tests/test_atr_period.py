"""ATR period choice, 14 or 20 sessions (docs/ui.md 8.181): both figures in a row's
changes, the Universe toolbar combo, the column / filter / chart following it."""
import unittest
from unittest.mock import patch


from tests.test_universe_atr import _ohlc, _reference


class TestAtrPeriodFigures(unittest.TestCase):
    def test_fourteen_matches_the_plain_calculation(self):
        from data.indicators import atr_percentile
        df = _ohlc()
        got = atr_percentile(df, "005930", period=14)
        now, rank, low, high, n = _reference(df, period=14)
        for key, want in (("pct", now), ("rank", rank), ("low", low), ("high", high)):
            self.assertAlmostEqual(got[key], want, places=10, msg=key)
        self.assertEqual((got["n"], got["period"]), (n, 14))
        self.assertNotAlmostEqual(got["pct"], atr_percentile(df, "005930")["pct"], places=6)

    def test_fourteen_needs_fewer_bars(self):
        from data.indicators import ATR_MIN_SESSIONS, atr_percentile
        df = _ohlc().tail(14 + ATR_MIN_SESSIONS)
        self.assertIsNone(atr_percentile(df, "005930"))
        self.assertEqual(atr_percentile(df, "005930", period=14)["n"], ATR_MIN_SESSIONS)

    def test_keys_and_changes_hold_both(self):
        from datetime import date, timedelta
        from data.indicators import atr_key, fetch_historical_changes
        self.assertEqual((atr_key(20), atr_key(14)), ("atr", "atr14"))
        df = _ohlc(end=date.today() - timedelta(days=7))
        changes = fetch_historical_changes("005930", float(df["Close"][-1]), df)
        self.assertEqual((changes["atr"]["period"], changes["atr14"]["period"]), (20, 14))
        short = fetch_historical_changes("005930", float(df["Close"][-1]), df.tail(50))   # keys, no figure
        self.assertEqual((short["atr"], short["atr14"]), (None, None))

    def test_history_carries_its_period(self):
        from data.indicators import atr_history
        got = atr_history(_ohlc(), "005930", period=14)
        self.assertEqual((got["period"], got["rank"]["period"]), (14, 14))
        self.assertAlmostEqual(got["pct"][-1], _reference(_ohlc(), period=14)[0], places=10)


class TestCachedRowsCatchUp(unittest.TestCase):
    def test_a_row_without_the_fourteen_key_is_read_again_once(self):
        from services.universe import _reversal_due
        day = "2026-12-15"
        never = lambda t, d: False  # noqa: E731 -- not settled: only the missing key counts
        old = {"ticker": "005930", "quote_day": day, "reversal_day": day,
               "changes": {"reversal": {"date": day}, "atr": {"date": day}}}
        self.assertTrue(_reversal_due(old, never))
        new = {**old, "changes": {**old["changes"], "atr14": {"date": day}}}
        self.assertFalse(_reversal_due(new, never))
        self.assertFalse(_reversal_due({**old, "change_mode": "bp"}, never))
        self.assertFalse(_reversal_due({**old, "is_index": True}, never))


class TestReviewCodex(unittest.TestCase):
    """code review/codex.md 2026-12-16 on the period choice (docs/ui.md 8.181)."""

    THU = "2026-12-10"
    WED = "2026-12-09"


    def test_3_both_periods_end_on_one_session(self):
        from data import indicators
        df = _ohlc()
        with patch.object(indicators, "session_settled", side_effect=[False, True]) as settled:
            got = indicators.atr_percentiles(df, "005930")
        self.assertEqual(settled.call_count, 1)
        self.assertEqual(got[14]["date"], got[20]["date"])
        self.assertEqual(got[14]["date"], "2025-12-30")                   # the unsettled 12-31 is out for both


