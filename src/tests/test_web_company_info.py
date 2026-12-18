"""The MA chart's 기업 정보 tab on the web (user report 2026-12-17: it did not show).

services/company_info.py builds the tab from dart.db as the desktop's StockFinancialsTab does
(services/dart_financials.py, moved from ui/dart_financials_model.py the same day -- the old
name is the same module); GET /api/company-info serves it.
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from data.dart import query
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from services import company_info as ci
from services import dart_financials
from tests.test_dart_financials_tab import _db


class TestCompanyInfo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "dart.db")
        _db(self.db)
        self.data = query.company_financials("005930", db_path=self.db)

    def _info(self, data):
        with patch("services.company_info.company_financials", return_value=data):
            return ci.company_info("005930")

    def test_the_old_module_name_is_the_same_module(self):
        from services import dart_financials as dart_financials_model
        self.assertIs(dart_financials_model, dart_financials)

    def test_both_views_and_their_segments(self):
        info = self._info(self.data)
        self.assertEqual(info["status"], "ok")
        self.assertIn("기준 2025 3분기보고서", info["basis"])
        self.assertEqual(info["unit"], "단위 억원")
        self.assertEqual(len(info["kpis"]), 4)
        q, y = info["views"]["q"], info["views"]["y"]
        self.assertEqual(q["ticks"][:5], ["Q1\n2024", "Q2", "Q3", "Q4", "Q1\n2025"])
        self.assertEqual(len(q["bars"]), len(q["periods"]))
        self.assertEqual(q["periods"][3]["label"], "2024 4Q†")                 # Q4 = annual - Q3 cumulative
        self.assertIn("4분기", q["periods"][3]["tip"])
        self.assertEqual(q["table"][1]["name"], "YoY")
        self.assertTrue(q["table"][1]["sub"])
        self.assertEqual(len(q["table"][0]["cells"]), len(q["periods"]))
        self.assertEqual(q["table"][2]["cells"][1]["color"], "loss")            # 2024 Q2 operating loss
        self.assertEqual(y["ticks"], ["2024", "2025 3Q누적"])
        self.assertEqual(info["levels"], ["segment"])
        seg = y["segments"]["segment"]
        self.assertEqual(seg["headers"][-1], "연평균")                          # CAGR in the annual view
        self.assertEqual([r["name"] for r in seg["rows"]], [s["name"] for s in seg["series"]])
        self.assertEqual(len(seg["check"]), len(y["periods"]))
        self.assertEqual(len(info["views"]["q"]["segments"]["segment"]["headers"]), len(q["periods"]))

    def test_no_data_and_unsupported(self):
        self.assertEqual(self._info(None)["status"], "empty")
        self.assertEqual(self._info({"company": {"unsupported": 1}, "rows": [{}]})["status"], "unsupported")

    def test_more_segments_than_colors_are_summed(self):
        segs = [{"name": f"S{i}", "values": [float(i)], "yoy": [None], "shares": [None], "cagr": None,
                 "code": str(i)} for i in range(10)]
        view = {"columns": [{"fiscal_year": 2025, "fiscal_q": 4, "label": "2025", "gross": False, "partial": False,
                             "status": "ok", "source": "xbrl", "axis": None}],
                "segments": segs, "currency": "KRW", "has_values": True, "levels": ["segment"], "level": "segment"}
        with patch("services.dart_financials.segment_view", return_value=view):
            got = ci._segments({}, "y", [(2025, 4)], "segment", ["2025"])
        self.assertEqual(len(got["series"]), 9)
        self.assertEqual((got["series"][-1]["name"], got["series"][-1]["color"]), ("외 2개", -1))
        self.assertEqual(len(got["rows"]), 10)                                   # the table lists every line


class TestRoute(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"),
                                            start_loop=False))

    def test_needs_the_session_and_says_a_read_failure(self):
        self.assertEqual(self.client.get("/api/company-info?ticker=005930").status_code, 401)
        self.client.post("/api/login", json={"password": "pw"})
        with patch("services.company_info.company_financials", return_value=None):
            self.assertEqual(self.client.get("/api/company-info?ticker=005930").json()["status"], "empty")
        with patch("services.company_info.company_financials", side_effect=RuntimeError("locked")):
            r = self.client.get("/api/company-info?ticker=005930")
        self.assertEqual(r.status_code, 503)
        self.assertIn("locked", r.json()["detail"])
        self.assertEqual(self.client.get("/api/company-info?ticker=" + "x" * 40).status_code, 400)


if __name__ == "__main__":
    unittest.main()
