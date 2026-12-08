"""tests/test_provider_check.py — the provider check tool (docs/ui.md 8.105), offline."""
import unittest
from unittest.mock import patch

import polars as pl
import requests

from data import provider_check as pc


class TestProviderCheck(unittest.TestCase):

    def test_a_failing_naver_is_shown_and_sets_the_exit_code(self):
        empty = pl.DataFrame()
        with patch.object(pc.naver, "fetch_naver_realtime_quotes", side_effect=requests.ConnectionError("blocked")), \
                patch.object(pc.naver, "fetch_naver_realtime_index_prices", return_value={"KOSPI": 1.0}), \
                patch.object(pc.naver, "_fast_kr_history", return_value=empty), \
                patch.object(pc.naver, "_fetch_investor_trend_naver", return_value=[{"Date": "2026.12.08"}]), \
                patch.object(pc.kis, "fetch_kis_multi_quotes", return_value={"005930": (1.0, 1.0)}), \
                patch.object(pc.kis, "fetch_kis_index_prices", return_value={"KOSPI": 1.0}), \
                patch.object(pc, "get_kis_daily_history", return_value=empty), \
                patch.object(pc.kis, "fetch_kis_investor_trend", return_value=[]):
            rows = pc.run_checks(["005930"])
            code = pc.main(["005930"])
        ok = {(r["feed"], r["provider"]): r["ok"] for r in rows}
        self.assertEqual(ok[("stock quote", "naver")], False)
        self.assertEqual(ok[("stock quote", "kis")], True)
        self.assertEqual(ok[("daily bars", "naver")], False)
        self.assertIn("ConnectionError", rows[0]["value"])
        self.assertIn("FAIL", pc.render(rows))
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
