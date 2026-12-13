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
        # A series without today's row gets none (code review 2026-12-09): it stays
        # stale, so _get_kr3y_df reads the daily pages again and fills a missed day.
        short = df.iloc[:2]
        cache._KR3Y_CACHE["df"] = short
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(DETAIL)):
            self.assertEqual(naver.get_kr3y_quote(), (3.656, date(2026, 12, 9)))
        self.assertIs(cache._KR3Y_CACHE["df"], short)
        self.assertEqual([str(d.date()) for d in short.index], ["2026-12-07", "2026-12-08"])

    def test_an_older_quote_leaves_a_newer_series_alone(self):
        cache._KR3Y_CACHE["df"] = pd.DataFrame({"Close": [3.683, 3.70]},
                                               index=pd.to_datetime(["2026-12-08", "2026-12-10"]))
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(DETAIL)):
            naver.get_kr3y_quote()
        self.assertEqual(list(cache._KR3Y_CACHE["df"]["Close"]), [3.683, 3.70])

    def test_an_item_without_a_date_or_a_finite_close_is_skipped(self):
        # pd.Timestamp("") is NaT, not an error (code review 2026-12-09).
        rows = naver._kr3y_rows([{"localTradedAt": "", "closePrice": "3.65"},
                                 {"closePrice": "3.65"},
                                 {"localTradedAt": "2026-12-09T15:00:00+09:00", "closePrice": "NaN"},
                                 {"localTradedAt": "2026-12-08T16:00:00+09:00", "closePrice": "3.683"}])
        self.assertEqual(rows, {pd.Timestamp("2026-12-08"): 3.683})
        cache._KR3Y_CACHE["df"] = None
        with patch.object(naver._NAVER_SESSION, "get",
                          return_value=_reply({"result": {"localTradedAt": "", "closePrice": "3.656"}})):
            self.assertIsNone(naver.get_kr3y_quote())

    # Saturday 2026-12-12: Naver's detail gave Friday's close stamped with the time asked (8.152).
    SAT = {"result": {"localTradedAt": "2026-12-12T11:58:13+09:00", "closePrice": "3.5570",
                      "fluctuations": "-0.0690", "delayTime": 0, "marketStatus": "CLOSE"}}

    def test_a_restamped_close_is_the_day_it_traded(self):
        cache._KR3Y_CACHE["df"] = pd.DataFrame(
            {"Close": [3.626, 3.557]}, index=pd.to_datetime(["2026-12-10", "2026-12-11"]))
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(self.SAT)):
            self.assertEqual(naver.get_kr3y_quote(), (3.557, date(2026, 12, 11)))
        self.assertEqual(len(cache._KR3Y_CACHE["df"]), 2)

    def test_full_refresh_adds_no_weekend_row(self):
        cache._KR3Y_CACHE["df"] = None
        cache._KR3Y_CACHE.pop("tried", None)
        daily = [{"localTradedAt": "2026-12-11", "closePrice": "3.557"},
                 {"localTradedAt": "2026-12-10", "closePrice": "3.626"}]

        def get(url, **kw):
            if url.endswith("/productDetail"):
                return _reply(self.SAT)
            return _reply({"result": daily if kw["params"]["page"] == 1 else []})
        with patch.object(naver._NAVER_SESSION, "get", side_effect=get):
            df = naver._get_kr3y_df()
        self.assertEqual([str(d.date()) for d in df.index], ["2026-12-10", "2026-12-11"])
        self.assertEqual(list(df["Close"]), [3.626, 3.557])

    def test_detail_row_rules(self):
        rows = {pd.Timestamp("2026-12-10"): 3.626, pd.Timestamp("2026-12-11"): 3.557}
        sat, fri = pd.Timestamp("2026-12-12"), pd.Timestamp("2026-12-11")
        self.assertEqual(naver._kr3y_detail_row(self.SAT["result"], rows), (fri, 3.557))
        # A new session that happens to close at the same yield moved 0, not Friday's -6.9 bp.
        mon = {"localTradedAt": "2026-12-14T15:30:00+09:00", "closePrice": "3.557", "fluctuations": "0.0000"}
        self.assertEqual(naver._kr3y_detail_row(mon, rows), (pd.Timestamp("2026-12-14"), 3.557))
        # A different figure is that day's, whatever the day.
        live = {"localTradedAt": "2026-12-14T10:00:00+09:00", "closePrice": "3.540", "fluctuations": "-0.017"}
        self.assertEqual(naver._kr3y_detail_row(live, rows), (pd.Timestamp("2026-12-14"), 3.54))
        # No change to compare: only a weekend day is put back.
        bare = {"localTradedAt": "2026-12-12T11:58:13+09:00", "closePrice": "3.557"}
        self.assertEqual(naver._kr3y_detail_row(bare, rows), (fri, 3.557))
        self.assertEqual(naver._kr3y_detail_row({**bare, "localTradedAt": "2026-12-14"}, rows),
                         (pd.Timestamp("2026-12-14"), 3.557))
        self.assertEqual(naver._kr3y_detail_row(self.SAT["result"], {}), (sat, 3.557))
        self.assertIsNone(naver._kr3y_detail_row({"closePrice": "-"}, rows))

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
        from threads.universe_threads import _new_quote_day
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
