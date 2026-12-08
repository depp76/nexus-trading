"""tests/test_kr_history_fallback.py — KIS's daily bars when Naver gives none (docs/ui.md 8.104)."""
import datetime as dt
import threading
import unittest
from unittest.mock import MagicMock, patch

import polars as pl
import requests

from data import history, raw_prices

NAVER = pl.DataFrame({"Date": [dt.date(2026, 12, 8)], "Close": [1.0]})
KIS = pl.DataFrame({"Date": [dt.date(2026, 12, 8)], "Close": [2.0]})


class TestKrDailyHistory(unittest.TestCase):

    def _run(self, naver, kis=None, allowed=True):
        kis_kw = {"return_value": KIS} if kis is None else kis
        with patch.object(history, "_fast_kr_history", return_value=naver), \
                patch.object(history, "get_kis_daily_history", **kis_kw) as k:
            if allowed:
                with history.kis_history_fallback():
                    got = history.kr_daily_history("005930", "2026-01-01")
            else:
                got = history.kr_daily_history("005930", "2026-01-01")
        return got, k.call_count

    def test_naver_first(self):
        got, calls = self._run(NAVER)
        self.assertEqual((got["Close"][0], calls), (1.0, 0))

    def test_kis_inside_the_context(self):
        got, calls = self._run(pl.DataFrame())
        self.assertEqual((got["Close"][0], calls), (2.0, 1))

    def test_no_kis_outside_it(self):
        # The Universe refresh and the strategy datasets: no KIS storm when Naver is blocked.
        got, calls = self._run(pl.DataFrame(), allowed=False)
        self.assertEqual((got.is_empty(), calls), (True, 0))

    def test_kis_failure_is_an_empty_frame(self):
        got, _ = self._run(pl.DataFrame(), {"side_effect": requests.Timeout("down")})
        self.assertTrue(got.is_empty())

    def test_the_context_is_per_thread(self):
        seen = []
        with history.kis_history_fallback():
            t = threading.Thread(target=lambda: seen.append(history._KIS_FALLBACK.get()))
            t.start()
            t.join()
            seen.append(history._KIS_FALLBACK.get())
        seen.append(history._KIS_FALLBACK.get())
        self.assertEqual(seen, [False, True, False])

    def test_get_historical_data_uses_it_for_kr_codes(self):
        with patch.object(history, "_fast_kr_history", return_value=pl.DataFrame()), \
                patch.object(history, "get_kis_daily_history", return_value=KIS):
            with history.kis_history_fallback():
                got = history._fetch_historical_uncached("005930", "2026-01-01")
        self.assertEqual(got["Close"][0], 2.0)


class TestKisDailyHistory(unittest.TestCase):

    def test_pages_up_to_today_in_naver_shape(self):
        today = dt.date.today()
        rows = [{"stck_bsop_date": (today - dt.timedelta(days=i)).strftime("%Y%m%d"), "stck_oprc": "100",
                 "stck_hgpr": "110", "stck_lwpr": "90", "stck_clpr": str(100 + i), "acml_vol": "5",
                 "acml_tr_pbmn": "500"} for i in range(3)]
        reply = MagicMock()
        reply.json.return_value = {"rt_cd": "0", "output2": rows}
        start = (today - dt.timedelta(days=2)).isoformat()
        with patch.object(raw_prices, "_kis_get", return_value=reply) as get:
            df = raw_prices.get_kis_daily_history("005930", start)
        self.assertEqual(df.columns, ["Date", "Open", "High", "Low", "Close", "Volume"])
        self.assertEqual(df["Close"].to_list(), [102.0, 101.0, 100.0])
        self.assertEqual(df["Date"][-1], today)                       # no development-window cut
        params = get.call_args.args[2]
        self.assertEqual((params["FID_ORG_ADJ_PRC"], params["FID_COND_MRKT_DIV_CODE"], get.call_count), ("0", "UN", 1))


if __name__ == "__main__":
    unittest.main()
