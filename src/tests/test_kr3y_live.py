"""The KR 3Y yield on the 60 s refresh (docs/ui.md 8.123): Naver's live
productDetail quote, its day passed to the change table, and the day-cached
series' row of that day kept in step."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
import polars as pl
import requests
from PyQt6.QtWidgets import QApplication

from data import cache
from data.collectors import naver
from threads.universe_threads import UniverseLightweightFetchThread, _has_kr3y

app = QApplication.instance() or QApplication([])


def _reply(body):
    r = MagicMock()
    r.raise_for_status.return_value = None
    r.json.return_value = body
    return r


DETAIL = {"result": {"localTradedAt": "2026-12-09T15:13:09+09:00", "closePrice": "3.6560",
                     "delayTime": 0, "marketStatus": "OPEN"}}


class TestKr3yQuote(unittest.TestCase):

    def setUp(self):
        self._saved = cache._KR3Y_CACHE["df"]
        self.addCleanup(cache._KR3Y_CACHE.__setitem__, "df", self._saved)

    def test_quote_and_its_day(self):
        cache._KR3Y_CACHE["df"] = None
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(DETAIL)) as get:
            self.assertEqual(naver.get_kr3y_quote(), (3.656, date(2026, 12, 9)))
        self.assertTrue(get.call_args.args[0].endswith("/productDetail"))
        self.assertEqual(get.call_args.kwargs["params"]["reutersCode"], "KR3YT=RR")
        self.assertIsNone(cache._KR3Y_CACHE["df"])                 # no series to keep in step

    def test_the_series_row_of_that_day_takes_the_quote(self):
        # The full refresh stored the morning's figure as today's row.
        cache._KR3Y_CACHE["df"] = pd.DataFrame(
            {"Close": [3.702, 3.683, 3.690]}, index=pd.to_datetime(["2026-12-07", "2026-12-08", "2026-12-09"]))
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(DETAIL)):
            naver.get_kr3y_quote()
        df = cache._KR3Y_CACHE["df"]
        self.assertEqual(list(df["Close"]), [3.702, 3.683, 3.656])
        # A series without today's row gets it appended.
        cache._KR3Y_CACHE["df"] = df.iloc[:2]
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(DETAIL)):
            naver.get_kr3y_quote()
        df = cache._KR3Y_CACHE["df"]
        self.assertEqual([str(d.date()) for d in df.index], ["2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(df["Close"].iloc[-1], 3.656)

    def test_an_older_quote_leaves_a_newer_series_alone(self):
        cache._KR3Y_CACHE["df"] = pd.DataFrame({"Close": [3.683, 3.70]},
                                               index=pd.to_datetime(["2026-12-08", "2026-12-10"]))
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(DETAIL)):
            naver.get_kr3y_quote()
        self.assertEqual(list(cache._KR3Y_CACHE["df"]["Close"]), [3.683, 3.70])

    def test_failure_or_no_figure_is_none(self):
        gone = MagicMock()
        gone.raise_for_status.side_effect = requests.HTTPError("503")
        with patch.object(naver._NAVER_SESSION, "get", return_value=gone):
            self.assertIsNone(naver.get_kr3y_quote())
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply({"result": {"closePrice": "-"}})):
            self.assertIsNone(naver.get_kr3y_quote())


def _history(end: date, last_two) -> pl.DataFrame:
    dates, d = [], end
    while len(dates) < 70:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    closes = [3.7] * 68 + list(last_two)
    return pl.DataFrame({"Date": dates, "Close": closes, "Open": closes, "High": closes, "Low": closes,
                         "Volume": [0.0] * 70})


class TestLightweightTick(unittest.TestCase):
    """UniverseLightweightFetchThread imports from the data_fetcher facade inside
    run(), so the facade names are patched (as in test_refresh_status.py)."""

    ROW = {"ticker": "KR3YT", "is_index": True, "is_bond": True, "price": 3.683, "usd_price": 3.683,
           "currency": "%", "change_mode": "bp", "changes": {"1d": -1.9}}

    def _run(self, rows, quote, history):
        out = []
        with patch("data_fetcher.get_kr3y_quote", return_value=quote) as q, \
                patch("data_fetcher.attach_market_pulse", return_value=False), \
                patch("data.indicators.get_historical_data", return_value=history), \
                patch("data.indicators.datetime") as mdt:
            mdt.now.return_value = datetime(2026, 12, 9, 15, 13)
            t = UniverseLightweightFetchThread(rows)
            t.finished_all.connect(out.append)
            t.run()
        return out[0], q

    def test_tick_moves_the_yield_and_its_bp_change(self):
        # The series' last bar is yesterday's close: the quote is today's session.
        rows, q = self._run([dict(self.ROW)], (3.656, date(2026, 12, 9)),
                            _history(date(2026, 12, 8), [3.702, 3.683]))
        self.assertEqual(q.call_count, 1)
        row = rows[0]
        self.assertEqual(row["price"], 3.656)
        self.assertEqual(row["usd_price"], 3.656)
        self.assertAlmostEqual(row["changes"]["1d"], -2.7, places=6)         # vs 12-08, not 12-05

    def test_series_with_todays_row_compares_with_yesterday(self):
        # The full refresh already put the morning's figure on today's bar.
        rows, _q = self._run([dict(self.ROW)], (3.656, date(2026, 12, 9)),
                             _history(date(2026, 12, 9), [3.683, 3.690]))
        self.assertAlmostEqual(rows[0]["changes"]["1d"], -2.7, places=6)

    def test_no_kr3y_row_no_call_and_a_failed_quote_keeps_the_row(self):
        kr = [{"ticker": "^KS11", "is_index": True, "price": 1.0, "changes": {}}]
        with patch("data_fetcher.get_kr_index_prices", return_value={}):
            _rows, q = self._run(kr, (3.656, date(2026, 12, 9)), _history(date(2026, 12, 8), [3.7, 3.7]))
        self.assertEqual(q.call_count, 0)
        self.assertFalse(_has_kr3y(kr))
        self.assertFalse(_has_kr3y([{"ticker": "KR3YT"}]))                   # a stock-like row is not the index
        rows, _q = self._run([dict(self.ROW)], None, _history(date(2026, 12, 8), [3.7, 3.7]))
        self.assertEqual(rows[0]["price"], 3.683)
        self.assertEqual(rows[0]["changes"], {"1d": -1.9})


if __name__ == "__main__":
    unittest.main()
