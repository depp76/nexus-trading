"""tests/test_review_2026_12_08_gemini.py — the fixes of code review/gemini.md
(2026-12-08, the KIS / Naver price changes of docs/ui.md 8.101-8.107; 8.109)."""
import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import polars as pl
import requests

import data.collectors.kis as kis
from data import cache as dcache
from data import dividend_schedule as ds
from data import history, quotes, raw_prices
from data import provider_check as pc
from data.collectors import naver
from data.indicators import _current_session_index


def _reply(body: dict, status: int = 200):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    r.url = "https://x/uapi/path"
    if status >= 400:
        r.raise_for_status.side_effect = requests.HTTPError(f"{status}", response=r)
    return r


class TestHistoryCacheAfterTheClose(unittest.TestCase):
    """A frame with today's bar read intraday is fetched once more after 20:10 (P2)."""

    TODAY = dt.date(2026, 12, 8)          # a Tuesday

    def _stale(self, fetched_at, now):
        df = pl.DataFrame({"Date": [self.TODAY - dt.timedelta(days=1), self.TODAY], "Close": [1.0, 2.0]})
        with patch("data.cache.datetime") as mdt:
            mdt.now.return_value = now
            return dcache._hist_df_is_stale(df, fetched_at)

    def test_intraday_bar_is_fetched_again_after_the_close(self):
        at = lambda h, m=0: dt.datetime(2026, 12, 8, h, m)      # noqa: E731
        self.assertTrue(self._stale(at(10), at(20, 30)))
        self.assertFalse(self._stale(at(10), at(19, 0)))          # still trading
        self.assertFalse(self._stale(at(20, 20), at(21, 0)))      # read after the close already
        # Read at 20:00, before the close settled: fetched again at 20:15 although within
        # the TTL (review fable 2026-12-12 #9, docs/ui.md 8.144; was assertFalse).
        self.assertTrue(self._stale(at(20, 0), at(20, 15)))


class TestNaverQuotes(unittest.TestCase):

    def test_an_item_without_its_code_is_skipped(self):
        item = {"itemCode": "", "closePriceRaw": "100"}
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply({"datas": [item]})), \
                patch.object(naver, "_naver_quote", return_value=naver.NaverQuote(100.0, 100.0, None)):
            self.assertEqual(naver.fetch_naver_realtime_quotes(["005930"]), {})

    def test_a_non_200_reply_is_a_failure_and_an_empty_one_is_not(self):
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply({}, 503)):
            with self.assertRaises(requests.HTTPError):
                naver.fetch_naver_realtime_quotes(["005930"])
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply({"datas": []})):
            self.assertEqual(naver.fetch_naver_realtime_quotes(["005930"]), {})

    def test_a_missing_item_code_falls_back_to_kis(self):
        item = {"itemCode": None}
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply({"datas": [item, item]})), \
                patch.object(naver, "_naver_quote", return_value=naver.NaverQuote(1.0, 1.0, None)), \
                patch.object(kis, "fetch_kis_multi_quotes", return_value={"005930": (2.0, 2.0), "000660": (3.0, 3.0)}):
            got = quotes.get_kr_quotes(["005930", "000660"])
        self.assertEqual({c: q.source for c, q in got.items()}, {"005930": "kis", "000660": "kis"})


class TestKisPartialAnswers(unittest.TestCase):

    def test_a_failed_chunk_keeps_the_others(self):
        codes = [f"{i:06d}" for i in range(60)]

        def batch(chunk, market):
            if chunk[0] == codes[30]:
                raise requests.Timeout("slow")
            return {c: 1.0 for c in chunk}
        with patch.object(kis, "_multi_quote_batch", side_effect=batch):
            got = kis.fetch_kis_multi_quotes(codes)
        self.assertEqual(sorted(got), codes[:30])
        with patch.object(kis, "_multi_quote_batch", side_effect=requests.Timeout("down")):
            with self.assertRaises(requests.Timeout):
                kis.fetch_kis_multi_quotes(codes)

    def test_a_failed_index_keeps_the_other(self):
        ok = _reply({"rt_cd": "0", "output": {"bstp_nmix_prpr": "2500.5"}})
        with patch.object(kis, "_kis_get", side_effect=[ok, requests.Timeout("slow")]):
            self.assertEqual(kis.fetch_kis_index_prices(), {"KOSPI": 2500.5})
        with patch.object(kis, "_kis_get", side_effect=requests.Timeout("down")):
            with self.assertRaises(requests.Timeout):
                kis.fetch_kis_index_prices()


class TestKisBackOffHoldsEveryThread(unittest.TestCase):

    def test_a_rate_limited_reply_pushes_the_shared_slot_back(self):
        limit = _reply({"rt_cd": "1", "msg_cd": "EGW00201"}, 500)
        slot = [0.0]
        with patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"}), \
                patch.object(kis, "_KIS_RATE_RETRY_WAITS", (0.5, 1.0)), \
                patch.object(kis, "_KIS_NEXT_SLOT", slot), \
                patch.object(kis.time, "monotonic", return_value=100.0), \
                patch.object(kis.time, "sleep"), \
                patch.object(kis._KIS_SESSION, "get", side_effect=[limit, _reply({"rt_cd": "0"})]):
            kis._kis_get("/p", "TR", {}, 1)
        self.assertGreaterEqual(slot[0], 100.5)        # another thread's next call waits out the back-off


class TestRawPricesPaging(unittest.TestCase):

    def test_missing_key_files_are_not_retried(self):
        with patch.object(raw_prices, "_kis_get", side_effect=FileNotFoundError("kis_appkey.txt")) as get, \
                patch.object(raw_prices.time, "sleep") as sleep:
            with self.assertRaises(FileNotFoundError):
                raw_prices._get_page("005930", dt.date(2026, 1, 2), dt.date(2026, 3, 2))
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()

    def test_a_page_of_zero_rows_does_not_end_the_paging(self):
        def row(d, price):
            p = str(price)
            return {"stck_bsop_date": d.strftime("%Y%m%d"), "stck_oprc": p, "stck_hgpr": p, "stck_lwpr": p,
                    "stck_clpr": p, "acml_vol": "1", "acml_tr_pbmn": "1"}
        suspended = [row(dt.date(2026, 3, 1) + dt.timedelta(days=i), 0) for i in range(5)]
        earlier = [row(dt.date(2026, 2, 1) + dt.timedelta(days=i), 100) for i in range(5)]
        pages = [{"output2": suspended}, {"output2": earlier}, {"output2": []}]
        with patch.object(raw_prices, "_get_page", side_effect=pages):
            df = raw_prices._get_daily_prices("005930", dt.date(2026, 1, 1), dt.date(2026, 3, 10),
                                              dt.date(2026, 12, 31), pause=0.0, adjusted=True)
        self.assertEqual(df.height, 5)
        self.assertEqual(df.get_column("Date")[0], dt.date(2026, 2, 1))


class TestDividendCache(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(ds.paths, "KSD_DIVIDEND_CACHE_FILE", os.path.join(tmp.name, "ksd.json"))
        p.start()
        self.addCleanup(p.stop)

    def test_a_cached_no_dividend_answer_is_served_when_kis_fails(self):
        with patch.object(ds, "fetch_ksd_dividends", return_value=[]):
            self.assertEqual(ds.get_dividend_schedule_since("005930", "2026-01-01", today="2026-12-07"), [])
        with patch.object(ds, "fetch_ksd_dividends", side_effect=RuntimeError("500")):
            self.assertEqual(ds.get_dividend_schedule_since("005930", "2026-01-01", today="2026-12-08"), [])

    def test_a_pay_date_filled_in_later_replaces_the_blank_row(self):
        blank = {"record_date": "2026-09-30", "kind": "", "pay_date": "", "per_share": 361.0}
        dated = dict(blank, pay_date="2026-11-20")
        self.assertEqual(ds._merge([blank], [dated]), [dated])
        self.assertEqual(ds._merge([dated], [blank]), [dated])


class TestSessionIndexBeforeTheOpen(unittest.TestCase):
    """A KIS quote (no trade day) before 08:00 or on a KRX holiday is the last session's (P1)."""

    def test_a_tick_off_kis_quote_before_08_is_the_last_session(self):
        early = dt.datetime(2026, 12, 8, 7, 30)
        last = dt.date(2026, 12, 7)
        self.assertEqual(_current_session_index(last, 100.0, 100.15, 50, early, None, kr=True), 49)
        self.assertEqual(_current_session_index(last, 100.0, 100.15, 50, early, None, kr=False), 50)

    def test_a_krx_holiday(self):
        noon = dt.datetime(2026, 12, 8, 12, 0)
        last = dt.date(2026, 12, 7)
        with patch("data.krx_calendar.is_krx_open_day", return_value=False):
            self.assertEqual(_current_session_index(last, 100.0, 100.15, 50, noon, None, kr=True), 49)
        with patch("data.krx_calendar.is_krx_open_day", return_value=None):      # unknown: price rule
            self.assertEqual(_current_session_index(last, 100.0, 100.15, 50, noon, None, kr=True), 50)


class TestOverlayLive(unittest.TestCase):

    def test_a_failed_us_quote_keeps_the_kr_price_and_kospi(self):
        from threads.account_threads import AssetTrendThread
        today = "2026-12-08"
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1},
                  {"ticker": "AAPL", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {"2026-12-07": 189000.0}, "AAPL": {"2026-12-07": 280.0}}   # live goes onto a history
        kospi = {}
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 190000.0}), \
                patch("data_fetcher.yf_quote_batch", side_effect=ValueError("yahoo")), \
                patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": 2500.0}):
            AssetTrendThread._overlay_live(MagicMock(held_tickers=AssetTrendThread.held_tickers),
                                           trades, prices, kospi, today)
        self.assertEqual(prices["005930"][today], 190000.0)
        self.assertEqual(kospi[today], 2500.0)
        self.assertEqual(prices["AAPL"], {"2026-12-07": 280.0})


class TestKrHistoryStopsAtNaverAndKis(unittest.TestCase):

    def test_no_yahoo_or_fdr_for_a_kr_code(self):
        with patch.object(history, "kr_daily_history", return_value=pl.DataFrame()), \
                patch.object(history, "yf_bulk_get") as yf, \
                patch.object(history.fdr, "DataReader") as fdr:
            df = history._fetch_historical_uncached("005930", "2026-01-01")
        self.assertTrue(df.is_empty())
        yf.assert_not_called()
        fdr.assert_not_called()


class TestProviderCheck(unittest.TestCase):

    def test_no_codes_uses_the_defaults_and_kis_gets_the_nxt_rule(self):
        empty = pl.DataFrame()
        with patch.object(pc.naver, "fetch_naver_realtime_quotes", return_value={}), \
                patch.object(pc.naver, "fetch_naver_realtime_index_prices", return_value={}), \
                patch.object(pc.naver, "_fast_kr_history", return_value=empty), \
                patch.object(pc.naver, "_fetch_investor_trend_naver", return_value=[]), \
                patch.object(pc.kis, "fetch_kis_multi_quotes", return_value={}) as multi, \
                patch.object(pc.kis, "fetch_kis_index_prices", return_value={}), \
                patch.object(pc, "get_kis_daily_history", return_value=empty), \
                patch.object(pc.kis, "fetch_kis_investor_trend", return_value=[]), \
                patch("data.krx_calendar.is_krx_session_open", return_value=False):
            rows = pc.run_checks([])
        self.assertTrue(rows)
        multi.assert_called_once_with(pc._DEFAULT_CODES, nxt=True)


if __name__ == "__main__":
    unittest.main()
