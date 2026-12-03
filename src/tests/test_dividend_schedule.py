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
            ds.get_dividend_schedule("005930", ["2026-04-17"], today="2026-12-03")   # missing, but fetched today
        self.assertEqual(fetch.call_count, 1)

    def test_failure_serves_the_cache_or_raises_without_one(self):
        with patch.object(ds, "fetch_ksd_dividends", side_effect=RuntimeError("500")):
            with self.assertRaises(RuntimeError):
                ds.get_dividend_schedule("005930", ["2026-08-28"], today="2026-12-03")
        with patch.object(ds, "fetch_ksd_dividends", return_value=[ROW]):
            ds.get_dividend_schedule("005930", ["2026-08-28"], today="2026-12-03")
        with patch.object(ds, "fetch_ksd_dividends", side_effect=RuntimeError("500")):
            self.assertEqual(ds.get_dividend_schedule("005930", ["2026-04-17"], today="2026-12-05"), [ROW])
