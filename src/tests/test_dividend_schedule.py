"""tests/test_dividend_schedule.py — data.dividend_schedule's disk cache (docs/ui.md 8.50)."""
import os
import tempfile
import unittest
from unittest.mock import patch

from data import dividend_schedule as ds

ROW = {"record_date": "2026-06-30", "pay_date": "2026-08-28", "per_share": 374.0, "kind": "", "name": "삼성전자"}


class TestDividendScheduleCache(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(ds.paths, "KSD_DIVIDEND_CACHE_FILE", os.path.join(tmp.name, "ksd.json"))
        p.start()
        self.addCleanup(p.stop)

    def test_fetches_once_then_serves_the_cache(self):
        with patch.object(ds, "fetch_ksd_dividends", return_value=[ROW]) as fetch:
            self.assertEqual(ds.get_dividend_schedule("005930", ["2026-08-28"], today="2026-12-03"), [ROW])
            self.assertEqual(ds.get_dividend_schedule("005930", ["2026-08-27"], today="2026-12-04"), [ROW])
            # Missing, but fetched today and inside the window already asked for.
            ds.get_dividend_schedule("005930", ["2026-11-20"], today="2026-12-03")
        self.assertEqual(fetch.call_count, 1)

    def test_older_window_is_fetched_on_the_same_day(self):
        # The once-a-day throttle covers only the stored window ("since"): a pay day whose
        # look-back reaches further back is fetched although the stock was fetched today.
        old = dict(ROW, record_date="2025-12-31", pay_date="2026-04-17")
        with patch.object(ds, "fetch_ksd_dividends", side_effect=[[ROW], [old, ROW]]) as fetch:
            ds.get_dividend_schedule("005930", ["2026-08-28"], today="2026-12-03")
            self.assertEqual(ds.get_dividend_schedule("005930", ["2026-04-17"], today="2026-12-03"), [old, ROW])
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(fetch.call_args.args[1], "2025-03-13")           # 400 days before 2026-04-17
            ds.get_dividend_schedule("005930", ["2026-06-01"], today="2026-12-03")   # inside the new window
            self.assertEqual(fetch.call_count, 2)

    def test_failure_serves_the_cache_or_raises_without_one(self):
        with patch.object(ds, "fetch_ksd_dividends", side_effect=RuntimeError("500")):
            with self.assertRaises(RuntimeError):
                ds.get_dividend_schedule("005930", ["2026-08-28"], today="2026-12-03")
        with patch.object(ds, "fetch_ksd_dividends", return_value=[ROW]):
            ds.get_dividend_schedule("005930", ["2026-08-28"], today="2026-12-03")
        with patch.object(ds, "fetch_ksd_dividends", side_effect=RuntimeError("500")):
            self.assertEqual(ds.get_dividend_schedule("005930", ["2026-04-17"], today="2026-12-05"), [ROW])

    def test_since_asks_kis_once_a_day(self):
        # docs/ui.md 8.103: the cash check every 30 minutes asks KIS once a day a stock.
        old = dict(ROW, record_date="2025-12-31", pay_date="2026-04-17")
        with patch.object(ds, "fetch_ksd_dividends", return_value=[old, ROW]) as fetch:
            self.assertEqual(ds.get_dividend_schedule_since("005930", "2026-03-15", today="2026-12-08"), [ROW])
            ds.get_dividend_schedule_since("005930", "2026-03-15", today="2026-12-08")
            self.assertEqual(fetch.call_count, 1)
            ds.get_dividend_schedule_since("005930", "2025-01-01", today="2026-12-08")      # earlier: asks again
            self.assertEqual(fetch.call_count, 2)
            ds.get_dividend_schedule_since("005930", "2026-03-15", today="2026-12-09")      # next day
            self.assertEqual(fetch.call_count, 3)

    def test_since_serves_the_cache_on_failure(self):
        with patch.object(ds, "fetch_ksd_dividends", side_effect=RuntimeError("500")):
            with self.assertRaises(RuntimeError):
                ds.get_dividend_schedule_since("005930", "2026-03-15", today="2026-12-08")
        with patch.object(ds, "fetch_ksd_dividends", return_value=[ROW]):
            ds.get_dividend_schedule_since("005930", "2026-03-15", today="2026-12-08")
        with patch.object(ds, "fetch_ksd_dividends", side_effect=RuntimeError("500")):
            self.assertEqual(ds.get_dividend_schedule_since("005930", "2026-03-15", today="2026-12-09"), [ROW])


class TestInvestorTrendOrder(unittest.TestCase):
    """docs/ui.md 8.103: Naver first, KIS only when Naver gives nothing."""

    def test_naver_first(self):
        from data import flows
        with patch.object(flows, "_fetch_investor_trend_naver", return_value=[{"Date": "2026.12.08"}]), \
                patch.object(flows.kis, "fetch_kis_investor_trend") as kis_call:
            self.assertEqual(flows.fetch_investor_trend("5930"), [{"Date": "2026.12.08"}])
        kis_call.assert_not_called()

    def test_kis_when_naver_gives_nothing(self):
        from data import flows
        with patch.object(flows, "_fetch_investor_trend_naver", return_value=[]) as naver, \
                patch.object(flows.kis, "fetch_kis_investor_trend", return_value=[{"Date": "k"}]):
            self.assertEqual(flows.fetch_investor_trend("005930"), [{"Date": "k"}])
        naver.assert_called_once_with("005930", 60)

    def test_index_goes_to_the_index_trend(self):
        from data import flows
        with patch.object(flows, "_fetch_index_investor_trend", return_value=["i"]) as idx:
            self.assertEqual(flows.fetch_investor_trend("^KQ11", 20), ["i"])
        idx.assert_called_once_with("KOSDAQ", 20)
