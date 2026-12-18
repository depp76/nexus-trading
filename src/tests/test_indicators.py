"""tests/test_indicators.py — fetch_historical_changes modes and the small
data.cache helpers (is_kr_code, start_date), roadmap 6-3b.
"""
import unittest
from datetime import date, datetime, timedelta, timezone

import polars as pl

from unittest.mock import patch

from data.indicators import fetch_historical_changes, _current_session_index, _session_clock, period_start
from data.cache import is_kr_code, is_us_market, start_date
from data.collectors.naver import _parse_marcap_krw


def _history_ending(end, n=130, start_close=100.0, step=1.0):
    """n business-day rows ending on `end` (a date), Close rising by step per row."""
    dates = []
    d = end
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    closes = [start_close + i * step for i in range(n)]
    return pl.DataFrame({"Date": dates, "Close": closes,
                         "Open": closes, "High": closes, "Low": closes,
                         "Volume": [1000.0] * n})


def _close_on_or_before(df, day):
    """The last close dated on or before `day`: what a calendar period compares with (docs/ui.md 8.170)."""
    rows = df.filter(pl.col("Date") <= day)
    return float(rows.get_column("Close")[-1]) if rows.height else None


class TestPeriodStart(unittest.TestCase):
    """docs/ui.md 8.170: the calendar periods count back from the session's day."""

    def test_weeks_and_months(self):
        d = date(2026, 12, 15)
        self.assertEqual([period_start(d, k) for k in ("1w", "2w", "1m", "3m", "6m")],
                         [date(2026, 12, 8), date(2026, 12, 1), date(2026, 11, 15),
                          date(2026, 9, 15), date(2026, 6, 15)])

    def test_month_end_is_clamped_and_years_roll_back(self):
        self.assertEqual(period_start(date(2026, 5, 31), "1m"), date(2026, 4, 30))
        self.assertEqual(period_start(date(2026, 3, 31), "1m"), date(2026, 2, 28))
        self.assertEqual(period_start(date(2026, 2, 10), "6m"), date(2025, 8, 10))


class TestCalendarPeriodsOverAHoliday(unittest.TestCase):
    """A week of holidays (Chuseok) inside the month: 20 sessions reached back
    five weeks; the calendar month stays a month (docs/ui.md 8.170)."""

    def test_one_month_is_the_close_a_month_ago(self):
        holiday = {date(2026, 9, d) for d in range(24, 29)} | {date(2026, 9, 29), date(2026, 9, 30)}
        dates, d = [], date(2026, 6, 1)
        while d <= date(2026, 10, 16):
            if d.weekday() < 5 and d not in holiday:
                dates.append(d)
            d += timedelta(days=1)
        closes = [100.0 + i for i in range(len(dates))]
        df = pl.DataFrame({"Date": dates, "Close": closes, "Open": closes, "High": closes, "Low": closes,
                           "Volume": [1000.0] * len(dates)})
        with patch("data.indicators.datetime") as mdt:
            mdt.now.return_value = datetime(2026, 10, 16, 16, 0)       # Friday, after the close
            ch = fetch_historical_changes("005930", closes[-1], df, mode="pct")
        ref = _close_on_or_before(df, date(2026, 9, 16))
        self.assertAlmostEqual(ch["1m"], (closes[-1] - ref) / ref * 100)
        twenty_sessions = closes[-21]                                    # 2026-09-11: five weeks back
        self.assertNotAlmostEqual(ch["1m"], (closes[-1] - twenty_sessions) / twenty_sessions * 100)


class TestCurrentSessionIndex(unittest.TestCase):
    """review_agy.md 2.3: which close plays 'the current session' for the
    N-session changes when the history may or may not have a bar for today."""

    MONDAY = datetime(2026, 9, 28, 10, 0)
    FRIDAY = date(2026, 9, 25)

    def test_last_bar_dated_today_is_current(self):
        self.assertEqual(_current_session_index(self.MONDAY.date(), 100.0, 101.0, 10, self.MONDAY), 9)

    def test_new_session_when_price_moved_since_last_bar(self):
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 101.0, 10, self.MONDAY), 10)

    def test_no_trade_since_last_bar_keeps_it_current(self):
        # pre-open / holiday / US-hours instrument during the Korean day
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 100.0, 10, self.MONDAY), 9)

    def test_float32_close_still_counts_as_equal(self):
        self.assertEqual(_current_session_index(self.FRIDAY, 512.3399963378906, 512.34, 10, self.MONDAY), 9)

    def test_weekend_keeps_last_bar_current(self):
        saturday = datetime(2026, 9, 26, 12, 0)
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 101.0, 10, saturday), 9)


class TestFetchHistoricalChangesWithoutTodaysBar(unittest.TestCase):
    """fetch_historical_changes end to end when the history stops before today
    (review_agy.md 2.3). Before the fix 1d was measured against the bar *before*
    the last one, i.e. a two-session change."""

    MONDAY = datetime(2026, 9, 28, 10, 0)

    def setUp(self):
        self.df = _history_ending(date(2026, 9, 25))     # ends Friday
        self.closes = self.df.get_column("Close").to_list()
        self.n = len(self.closes)
        p = patch("data.indicators.datetime")
        mdt = p.start()
        self.addCleanup(p.stop)
        mdt.now.return_value = self.MONDAY

    def test_trading_session_compares_against_last_bar(self):
        cp = self.closes[-1] + 10.0
        ch = fetch_historical_changes("T", cp, self.df, mode="pct")
        last = self.closes[-1]
        self.assertAlmostEqual(ch["1d"], (cp - last) / last * 100)
        # A new session (Monday 09-28): the periods count back from Monday.
        week = _close_on_or_before(self.df, date(2026, 9, 21))
        self.assertAlmostEqual(ch["1w"], (cp - week) / week * 100)
        month3 = _close_on_or_before(self.df, date(2026, 6, 28))
        self.assertAlmostEqual(ch["3m"], (cp - month3) / month3 * 100)
        self.assertIsNone(ch["6m"])          # 130 sessions start after 2026-03-28

    def test_pre_open_price_equal_to_last_close_reports_last_sessions_move(self):
        cp = self.closes[-1]
        ch = fetch_historical_changes("T", cp, self.df, mode="pct")
        prev = self.closes[-2]
        self.assertAlmostEqual(ch["1d"], (cp - prev) / prev * 100)
        # Friday's bar is the current session: the periods count back from Friday.
        week = _close_on_or_before(self.df, date(2026, 9, 18))
        self.assertAlmostEqual(ch["1w"], (cp - week) / week * 100)

    def test_short_history_new_session_uses_last_bar_for_1d_only(self):
        df = _history_ending(date(2026, 9, 25), n=3)
        closes = df.get_column("Close").to_list()
        ch = fetch_historical_changes("T", closes[-1] + 1.0, df, mode="pct")
        self.assertNotEqual(ch["1d"], 0.0)
        self.assertIsNone(ch["1w"])             # missing, not "did not move" (docs/ui.md 8.128)


class TestUsSessionAfterKstMidnight(unittest.TestCase):
    """Code review fable 2026-12-08 data 2: at 01:00 KST Tuesday the US Monday
    session is live and Yahoo's last bar is that partial Monday bar. Read on
    the KST date it looked like an old bar, so 1d was measured against it."""

    KST = datetime(2026, 9, 29, 1, 0)        # Tuesday 01:00 KST
    NEW_YORK = datetime(2026, 9, 28, 12, 0)  # Monday noon in New York

    def setUp(self):
        p = patch("data.indicators.datetime")
        mdt = p.start()
        self.addCleanup(p.stop)
        # One instant on every clock asked: the Korean one (data.cache.now_kst asks with a
        # KST zone since 2026-12-18; naive is the KST machine's local time) and New York's.
        instant = self.KST.replace(tzinfo=timezone(timedelta(hours=9)))
        mdt.now.side_effect = lambda tz=None: instant.astimezone(tz) if tz else self.KST

    def test_us_partial_bar_is_the_live_session(self):
        df = _history_ending(date(2026, 9, 28))          # ends with Monday's partial bar
        closes = df.get_column("Close").to_list()
        cp = closes[-1] + 0.5                            # the live quote moved on since the bar was read
        ch = fetch_historical_changes("AAPL", cp, df, mode="pct")
        self.assertAlmostEqual(ch["1d"], (cp - closes[-2]) / closes[-2] * 100)   # against Friday

    def test_kr_index_keeps_the_korean_day(self):
        df = _history_ending(date(2026, 9, 28))
        closes = df.get_column("Close").to_list()
        cp = closes[-1] + 0.5
        ch = fetch_historical_changes("^KS11", cp, df, mode="pct")
        self.assertAlmostEqual(ch["1d"], (cp - closes[-1]) / closes[-1] * 100)   # Tuesday against Monday


def _history(n=130, start_close=100.0, step=1.0):
    """n business-day rows ending today, Close rising by step per row."""
    today = date.today()
    dates = []
    d = today
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    closes = [start_close + i * step for i in range(n)]
    return pl.DataFrame({"Date": dates, "Close": closes,
                         "Open": closes, "High": closes, "Low": closes,
                         "Volume": [1000.0] * n})


class TestFetchHistoricalChanges(unittest.TestCase):

    def setUp(self):
        self.df = _history()
        self.closes = self.df.get_column("Close").to_list()
        self.n = len(self.closes)

    def _week_ago(self):
        """The close a calendar week before the last bar (the current session here)."""
        return _close_on_or_before(self.df, self.df.get_column("Date")[-1] - timedelta(days=7))

    def test_pct_mode(self):
        cp = self.closes[-1] + 10.0
        ch = fetch_historical_changes("T", cp, self.df, mode="pct")
        week = self._week_ago()
        self.assertAlmostEqual(ch["1w"], (cp - week) / week * 100)
        # cp is above every close: the new high is the end of the range (docs/ui.md 8.129).
        self.assertAlmostEqual(ch["52w_high"], cp)
        self.assertEqual(ch["52w_high_diff"], 0.0)
        self.assertAlmostEqual(ch["52w_low_diff"], (cp - min(self.closes)) / min(self.closes) * 100)
        below = fetch_historical_changes("T", self.closes[-1] - 10.0, self.df, mode="pct")
        # A bar dated today is the current session and left out of the range (docs/ui.md
        # 8.144); _history ends today, so on a weekday the last close is not in it.
        # "Today" is on the ticker's clock (New York for "T"): before 14:00 KST it is still
        # the day before there, and that day's bar is left out too.
        dates = self.df.get_column("Date").to_list()
        high = max(c for d, c in zip(dates, self.closes) if d < _session_clock("T").date())
        self.assertAlmostEqual(below["52w_high"], high)
        self.assertAlmostEqual(below["52w_high_diff"], (self.closes[-1] - 10.0 - high) / high * 100)
        # The last bar is the current session: its close in the MA windows is cp, not the
        # bar's (possibly stale intraday) close (fable data-layer review 2026-12-09, fix 9).
        self.assertAlmostEqual(ch["ma20_div"], cp / ((sum(self.closes[-20:-1]) + cp) / 20) * 100)
        self.assertAlmostEqual(ch["ma60_div"], cp / ((sum(self.closes[-60:-1]) + cp) / 60) * 100)   # MA50 until 2026-11-18
        self.assertNotIn("ma50_div", ch)
        self.assertNotEqual(ch["ma20_roc_1w"], 0.0)

    def test_bp_mode_is_absolute_times_100(self):
        cp = self.closes[-1] + 0.25
        ch = fetch_historical_changes("KR3YT", cp, self.df, mode="bp")
        self.assertAlmostEqual(ch["1w"], (cp - self._week_ago()) * 100)
        self.assertEqual(ch["52w_high_diff"], 0.0)      # a new high (docs/ui.md 8.129)
        self.assertAlmostEqual(ch["52w_low_diff"], (cp - min(self.closes)) * 100)
        # MA divergence is a pct-mode-only concept
        self.assertEqual(ch["ma20_div"], 0.0)
        self.assertEqual(ch["ma60_div"], 0.0)
        self.assertEqual(ch["ma20_roc_1w"], 0.0)

    def test_abs_mode_reports_level_deltas(self):
        cp = self.closes[-1] + 3.0
        ch = fetch_historical_changes("VIX", cp, self.df, mode="abs")
        # abs mode: period columns are the change in the instrument's own unit
        self.assertAlmostEqual(ch["1w"], cp - self._week_ago())
        self.assertEqual(ch["52w_high_diff"], 0.0)      # a new high (docs/ui.md 8.129)
        self.assertAlmostEqual(ch["52w_low_diff"], cp - min(self.closes))
        self.assertEqual(ch["ma20_div"], 0.0)

    def test_non_positive_price_returns_nothing_without_fetch(self):
        """The period changes are missing (None, docs/ui.md 8.128), the 52-week and MA figures 0."""
        ch = fetch_historical_changes("T", 0.0, self.df)
        periods = {"1d", "1w", "2w", "1m", "3m", "6m"}
        self.assertTrue(all(ch[k] is None for k in periods))
        self.assertTrue(all(v == 0.0 for k, v in ch.items() if k not in periods))

    def test_short_history_skips_unavailable_windows(self):
        df = _history(n=8)                       # a week and a half of sessions
        ch = fetch_historical_changes("T", 200.0, df, mode="pct")
        self.assertIsNotNone(ch["1w"])
        self.assertIsNone(ch["2w"])
        self.assertEqual(ch["ma20_div"], 0.0)

    def test_empty_history(self):
        ch = fetch_historical_changes("T", 100.0, pl.DataFrame())
        self.assertIsNone(ch["1w"])
        self.assertEqual(ch["52w_high"], 0.0)


class TestCacheHelpers(unittest.TestCase):

    def test_is_kr_code(self):
        self.assertTrue(is_kr_code("005930"))
        self.assertTrue(is_kr_code("00088K"))   # letter suffix (preferred/ETN)
        self.assertFalse(is_kr_code("AAPL"))
        self.assertFalse(is_kr_code("BRK.B"))
        self.assertFalse(is_kr_code("^KS11"))
        self.assertFalse(is_kr_code("ABCDEF"))  # 6 chars but no digit
        self.assertFalse(is_kr_code(""))

    def test_is_us_market(self):
        for m in ("US", "NASDAQ", "NYSE", "AMEX", "NASDAQ 150", "NASDAQ 100", "S&P500", "S&P 500"):
            self.assertTrue(is_us_market(m), m)
        for m in ("KOSPI", "KOSDAQ", "KRX", "ETF", "", None, "Index"):
            self.assertFalse(is_us_market(m), repr(m))
        self.assertFalse(is_kr_code(None))

    def test_start_date_is_410_days_back(self):
        s = start_date()
        parsed = datetime.strptime(s, "%Y-%m-%d").date()
        self.assertEqual((date.today() - parsed).days, 410)

    def test_parse_marcap_krw(self):
        self.assertEqual(_parse_marcap_krw("12조3,456"), (12 * 10000 + 3456) * 100_000_000)
        self.assertEqual(_parse_marcap_krw("3,456"), 3456 * 100_000_000)
        self.assertEqual(_parse_marcap_krw("5조"), 5 * 10000 * 100_000_000)
        self.assertEqual(_parse_marcap_krw(""), 0)
        self.assertEqual(_parse_marcap_krw("-"), 0)


if __name__ == "__main__":
    unittest.main()
