"""The KR 3Y yield on the 60 s refresh (docs/ui.md 8.123): Naver's live
productDetail quote, its day passed to the change table, and the day-cached
series' row of that day kept in step."""
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import pandas as pd
import requests

from data import cache
from data.collectors import naver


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


if __name__ == "__main__":
    unittest.main()
