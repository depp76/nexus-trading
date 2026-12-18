"""The KR 3Y yield on the 60 s refresh (docs/ui.md 8.123): Naver's live
productDetail quote, its day passed to the change table, and the day-cached
series' row of that day kept in step."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import polars as pl
from PyQt6.QtWidgets import QApplication

from threads.universe_threads import UniverseLightweightFetchThread
from services.universe import _has_kr3y

app = QApplication.instance() or QApplication([])


DETAIL = {"result": {"localTradedAt": "2026-12-09T15:13:09+09:00", "closePrice": "3.6560",
                     "delayTime": 0, "marketStatus": "OPEN"}}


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

    def test_kr3y_alone_does_not_hide_a_total_quote_failure(self):
        # Every stock / index quote failed; only Naver's bond quote answered.
        rows = [{"ticker": "005930", "market": "KOSPI", "price": 100.0, "changes": {}}, dict(self.ROW)]
        failures, out = [], []
        with patch("data_fetcher.get_kr_quotes", return_value={}), \
                patch("data_fetcher.get_kr3y_quote", return_value=(3.656, date(2026, 12, 9))), \
                patch("data_fetcher.attach_market_pulse", return_value=False), \
                patch("data.indicators.get_historical_data", return_value=_history(date(2026, 12, 8), [3.7, 3.683])):
            t = UniverseLightweightFetchThread(rows)
            t.failed.connect(failures.append)
            t.finished_all.connect(out.append)
            t.run()
        self.assertEqual(len(failures), 1)
        self.assertEqual(out[0][1]["price"], 3.656)                          # the yield still moves

    def test_a_new_session_at_the_last_close_recomputes_the_change(self):
        # 12-09 ended at 3.656 (-2.7 bp); 12-10 opens at 3.656: the price is the same,
        # the session is not, so 1d is 0 bp, not the last session's -2.7 (code review 2026-12-09).
        row = dict(self.ROW, price=3.656, usd_price=3.656, changes={"1d": -2.7}, quote_day="2026-12-09")
        history = _history(date(2026, 12, 9), [3.683, 3.656])
        out = []
        with patch("data_fetcher.get_kr3y_quote", return_value=(3.656, date(2026, 12, 10))), \
                patch("data_fetcher.attach_market_pulse", return_value=False), \
                patch("data.indicators.get_historical_data", return_value=history), \
                patch("data.indicators.datetime") as mdt:
            mdt.now.return_value = datetime(2026, 12, 10, 9, 1)
            t = UniverseLightweightFetchThread([row])
            t.finished_all.connect(out.append)
            t.run()
        new = out[0][0]
        self.assertEqual(new["quote_day"], "2026-12-10")
        self.assertAlmostEqual(new["changes"]["1d"], 0.0, places=6)

    def test_the_first_quote_only_stores_its_day(self):
        from services.universe import _new_quote_day
        row = {}
        self.assertFalse(_new_quote_day(row, date(2026, 12, 9)))
        self.assertEqual(row["quote_day"], "2026-12-09")
        self.assertFalse(_new_quote_day(row, date(2026, 12, 9)))
        self.assertFalse(_new_quote_day(row, None))
        self.assertEqual(row["quote_day"], "2026-12-09")
        self.assertTrue(_new_quote_day(row, date(2026, 12, 10)))
        from ui.universe_tab import UniverseTab
        self.assertIn("quote_day", UniverseTab._LW_FIELDS)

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
