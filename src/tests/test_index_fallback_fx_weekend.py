"""docs/ui.md 8.124 (code review 2026-12-09): the KOSPI / KOSDAQ index rows
take get_historical_data's Yahoo fallback, and a round-the-clock instrument's
Sunday evening in New York is its Monday session, not a closed weekend."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import polars as pl

from data import history, market
from data.indicators import _current_session_index, _round_clock, _weekend_closed, fetch_historical_changes


def _frame(end: date, closes: list[float]) -> pl.DataFrame:
    dates, d = [], end
    while len(dates) < len(closes):
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    return pl.DataFrame({"Date": dates, "Close": closes, "Open": closes, "High": closes, "Low": closes,
                         "Volume": [0.0] * len(closes)})


class TestKrIndexFallback(unittest.TestCase):

    def test_index_row_goes_through_get_historical_data(self):
        df = _frame(date(2026, 12, 8), [2600.0] * 69 + [2612.35])
        with patch.object(market, "get_historical_data", return_value=df) as hist, \
                patch.object(market, "_fast_kr_history") as fast, \
                patch.object(market, "get_kr_index_prices", return_value={}):
            row = market.fetch_indice_as_stock(("KOSPI", market.INDEX_TICKERS["KOSPI"]))
        hist.assert_called_once()
        self.assertEqual(hist.call_args.args[0], "^KS11")
        fast.assert_not_called()
        self.assertEqual(row["ticker"], "^KS11")
        self.assertAlmostEqual(row["price"], 2612.35)

    def test_naver_outage_falls_back_to_yahoo(self):
        # get_historical_data's own path: Naver empty -> Yahoo's ^KQ11.
        yahoo = _frame(date(2026, 12, 8), [850.0] * 70)
        with patch.object(history, "_fast_kr_history", return_value=pl.DataFrame()) as fast, \
                patch.object(history, "yf_bulk_get", return_value=yahoo):
            df = history._fetch_historical_uncached("^KQ11", "2025-10-25")
        fast.assert_called_once()
        self.assertIs(df, yahoo)


class TestRoundClockWeekend(unittest.TestCase):
    """KRW=X / CL=F / DX-Y.NYB trade from Sunday 18:00 ET (08:00 KST Monday in winter)."""

    FRIDAY = date(2026, 12, 4)
    SUNDAY_EVENING = datetime(2026, 12, 6, 18, 30)      # New York time (_session_clock)
    SUNDAY_NOON = datetime(2026, 12, 6, 12, 0)
    SATURDAY = datetime(2026, 12, 5, 20, 0)

    def test_which_tickers(self):
        for t in ("KRW=X", "CL=F", "DX-Y.NYB", "EURUSD=X", "GC=F"):
            self.assertTrue(_round_clock(t), t)
        for t in ("^GSPC", "^VIX", "^TNX", "AAPL", "005930", "^KS11"):
            self.assertFalse(_round_clock(t), t)

    def test_weekend_rule(self):
        self.assertTrue(_weekend_closed(self.SATURDAY, True))
        self.assertTrue(_weekend_closed(self.SUNDAY_NOON, True))
        self.assertFalse(_weekend_closed(self.SUNDAY_EVENING, True))
        self.assertTrue(_weekend_closed(self.SUNDAY_EVENING, False))         # a stock / index: still closed
        self.assertFalse(_weekend_closed(datetime(2026, 12, 7, 1, 0), False))

    def test_sunday_evening_is_a_new_session_for_fx(self):
        # The cached frame ends Friday; the quote has moved since: 1d is against Friday.
        self.assertEqual(_current_session_index(self.FRIDAY, 1470.0, 1475.0, 10, self.SUNDAY_EVENING,
                                                round_clock=True), 10)
        # Unchanged since Friday: still Friday's session.
        self.assertEqual(_current_session_index(self.FRIDAY, 1470.0, 1470.0, 10, self.SUNDAY_EVENING,
                                                round_clock=True), 9)
        # Before 18:00 ET, and for anything else, the weekend rule as before.
        self.assertEqual(_current_session_index(self.FRIDAY, 1470.0, 1475.0, 10, self.SUNDAY_NOON,
                                                round_clock=True), 9)
        self.assertEqual(_current_session_index(self.FRIDAY, 1470.0, 1475.0, 10, self.SUNDAY_EVENING), 9)

    def test_usd_krw_one_session_change_on_monday_morning_kst(self):
        # Thursday 1460, Friday 1470; Sunday 18:30 ET (Monday 08:30 KST) quote 1475.
        df = _frame(self.FRIDAY, [1450.0] * 68 + [1460.0, 1470.0])
        with patch("data.indicators._session_clock", return_value=self.SUNDAY_EVENING):
            fx = fetch_historical_changes("KRW=X", 1475.0, df, mode="abs")
            spx = fetch_historical_changes("^GSPC", 1475.0, df, mode="abs")
        self.assertAlmostEqual(fx["1d"], 5.0)            # vs Friday, not Thursday's +15
        self.assertAlmostEqual(spx["1d"], 15.0)          # an index: Sunday is no session, as before


if __name__ == "__main__":
    unittest.main()
