"""code review/codex.md, 2026-12-07: six P1 findings on the NXT live prices
(docs/ui.md 8.97). One class per finding; each test failed before its fix."""
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

import polars as pl
import requests

from data import krx_calendar
from data.collectors import kis, naver
from data.collectors.naver import NaverQuote, _naver_quote, fetch_naver_realtime_quotes
from data.indicators import _current_session_index, fetch_historical_changes


def _item(code="005930", close="186,900", session="AFTER_MARKET", over="187,000",
          traded="2026-12-07T16:42:13.857593+09:00", over_traded="2026-12-07T16:42:13.857704+09:00"):
    item = {"itemCode": code, "closePrice": close, "localTradedAt": traded}
    if session is not None:
        item["overMarketPriceInfo"] = {"tradingSessionType": session, "overMarketStatus": "OPEN",
                                       "overPrice": over, "localTradedAt": over_traded}
    return item


def _flat_history(end: date, n: int = 70, close: float = 100.0, last_two=None) -> pl.DataFrame:
    """n business-day bars ending on `end`, every close `close` (or the last two as given)."""
    dates, d = [], end
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    closes = [close] * n
    if last_two:
        closes[-2:] = last_two
    return pl.DataFrame({"Date": dates, "Close": closes, "Open": closes, "High": closes, "Low": closes,
                         "Volume": [1000.0] * n})


def _naver_reply(*items):
    reply = mock.Mock(status_code=200)
    reply.json.return_value = {"datas": list(items)}
    return reply


class TestFinding1UnusableNxtPrice(unittest.TestCase):
    """naver.py: only a finite positive NXT price replaces the KRX one."""

    def test_unusable_nxt_values_fall_back_to_the_same_replys_krx_price(self):
        for over in ("-", "0", "NaN", "-1", "", None, "inf"):
            with self.subTest(over=over):
                self.assertEqual(_naver_quote(_item(over=over), nxt=True).price, 186900.0)

    def test_batch_keeps_the_stock(self):
        reply = _naver_reply(_item(over="-"), _item(code="000660", close="500,000", over="0"))
        with mock.patch.object(naver._NAVER_SESSION, "get", return_value=reply):
            self.assertEqual({c: q.price for c, q in fetch_naver_realtime_quotes(["005930", "000660"], nxt=True).items()},
                             {"005930": 186900.0, "000660": 500000.0})

    def test_quote_carries_both_prices_and_the_trade_day(self):
        self.assertEqual(_naver_quote(_item(), nxt=True), NaverQuote(187000.0, 186900.0, date(2026, 12, 7)))
        self.assertEqual(_naver_quote(_item(), nxt=False), NaverQuote(186900.0, 186900.0, date(2026, 12, 7)))
        fell_back = _naver_quote(_item(over="-", over_traded="2026-12-04T19:59:00+09:00"), nxt=True)
        self.assertEqual(fell_back, NaverQuote(186900.0, 186900.0, date(2026, 12, 7)))   # the KRX quote's own day
        self.assertIsNone(_naver_quote(_item(traded=None, session=None), nxt=True).traded_on)


class TestFinding2PreMarketSession(unittest.TestCase):
    """indicators.py: a quote traded after the last bar's day is a new session
    even at the previous close's price."""

    FRIDAY = date(2026, 12, 4)
    MONDAY_0815 = datetime(2026, 12, 7, 8, 15)

    def test_index_follows_the_quote_day_not_the_price(self):
        mon = self.MONDAY_0815
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 100.0, 10, mon, quote_date=mon.date()), 10)
        # A quote of the last bar's own day (NXT's after-market close, seen the next morning).
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 100.5, 10, mon, quote_date=self.FRIDAY), 9)
        # No day known (Yahoo, indices): the price rule, as before.
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 100.0, 10, mon), 9)
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 101.0, 10, mon), 10)
        # Today's bar or a weekend still wins.
        self.assertEqual(_current_session_index(mon.date(), 100.0, 100.0, 10, mon, quote_date=mon.date()), 9)
        saturday = datetime(2026, 12, 5, 12, 0)
        self.assertEqual(_current_session_index(self.FRIDAY, 100.0, 100.0, 10, saturday, quote_date=self.FRIDAY), 9)

    def test_pre_market_price_equal_to_fridays_close_is_a_zero_change(self):
        df = _flat_history(self.FRIDAY, last_two=[90.0, 100.0])
        with mock.patch("data.indicators.datetime") as mdt:
            mdt.now.return_value = self.MONDAY_0815
            ch = fetch_historical_changes("005930", 100.0, df, quote_date=self.MONDAY_0815.date())
            old = fetch_historical_changes("005930", 100.0, df)
        self.assertAlmostEqual(ch["1d"], 0.0)
        self.assertAlmostEqual(old["1d"], (100.0 - 90.0) / 90.0 * 100)      # the price rule alone: +11.11 %


class TestFinding3KrxHoliday(unittest.TestCase):
    """kis.py / krx_calendar.py: a weekday holiday is not a KRX session."""

    NOON = datetime(2026, 12, 25, 12, 0, tzinfo=kis._KST)        # a Friday

    def setUp(self):
        krx_calendar._OPEN_DAY_MEMO.clear()
        self.addCleanup(krx_calendar._OPEN_DAY_MEMO.clear)
        p = mock.patch("data.collectors.kis.datetime")
        p.start().now.return_value = self.NOON
        self.addCleanup(p.stop)
        p = mock.patch.object(krx_calendar, "_today", return_value=self.NOON.date())
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def _batch(codes, market_div):
        return {c: 70500.0 if market_div == "NX" else 70000.0 for c in codes}

    def test_hours_rule_alone_calls_the_holiday_open(self):
        self.assertTrue(kis.is_krx_market_open())

    # Since 8.102 the KIS quotes are data.quotes' fallback: Naver answers nothing here.


    def test_no_calendar_answer_keeps_the_weekday_rule_and_is_retried_later(self):
        with mock.patch.object(krx_calendar, "get_krx_sessions", side_effect=RuntimeError("no answer")) as sessions:
            self.assertIsNone(krx_calendar.is_krx_open_day())
            self.assertTrue(krx_calendar.is_krx_session_open())
            self.assertEqual(sessions.call_count, 1)                 # not asked again right away
            day, (answer, asked) = next(iter(krx_calendar._OPEN_DAY_MEMO.items()))
            krx_calendar._OPEN_DAY_MEMO[day] = (answer, asked - krx_calendar._OPEN_DAY_RETRY_SEC - 1)
            krx_calendar.is_krx_open_day()
            self.assertEqual(sessions.call_count, 2)

    def test_outside_the_hours_the_calendar_is_not_asked(self):
        kis.datetime.now.return_value = self.NOON.replace(hour=18)
        with mock.patch.object(krx_calendar, "get_krx_sessions") as sessions:
            self.assertFalse(krx_calendar.is_krx_session_open())
        sessions.assert_not_called()


class TestFinding4NxtRequestFails(unittest.TestCase):
    """kis.py: a failed NXT lookup still gets the stock its KRX quote (since
    8.102 in fetch_kis_multi_quotes, data.quotes' KIS fallback)."""

    @staticmethod
    def _batch(nx_error):
        def batch(codes, market_div):
            if market_div == "NX":
                raise nx_error
            return {c: 100.0 for c in codes}
        return batch

    def test_nx_timeout_falls_back_to_the_krx_quote(self):
        with mock.patch("data.collectors.kis._multi_quote_batch", side_effect=self._batch(requests.Timeout("NX"))):
            self.assertEqual(kis.fetch_kis_multi_quotes(["005930", "000660"], nxt=True),
                             {"005930": (100.0, 100.0), "000660": (100.0, 100.0)})

    def test_unparseable_nx_reply_falls_back_too(self):
        with mock.patch("data.collectors.kis._multi_quote_batch", side_effect=self._batch(ValueError("bad"))):
            self.assertEqual(kis.fetch_kis_multi_quotes(["005930"], nxt=True), {"005930": (100.0, 100.0)})

    def test_both_failing_raises(self):
        with mock.patch("data.collectors.kis._multi_quote_batch", side_effect=requests.Timeout("down")):
            with self.assertRaises(requests.Timeout):
                kis.fetch_kis_multi_quotes(["005930"], nxt=True)


# The shown price 105 over flat 100 bars: the current session's close in the MA windows is
# that price too (fable data-layer review 2026-12-09, fix 9), so MA20 = (19 x 100 + 105) / 20.
_DIV20 = 105.0 / ((19 * 100.0 + 105.0) / 20) * 100
_DIV60 = 105.0 / ((59 * 100.0 + 105.0) / 60) * 100


class TestQuotesFetch(unittest.TestCase):
    def test_empty_and_failed_requests_give_nothing(self):
        self.assertEqual(fetch_naver_realtime_quotes([]), {})
        # A failed request is raised, not {} (code review/gemini.md 2026-12-08 P1): data.quotes
        # counts it against Naver, while a reply without the code's quote is {}.
        with mock.patch.object(naver._NAVER_SESSION, "get", side_effect=requests.ConnectionError("down")):
            with self.assertRaises(requests.ConnectionError):
                fetch_naver_realtime_quotes(["005930"], nxt=True)


if __name__ == "__main__":
    unittest.main()
