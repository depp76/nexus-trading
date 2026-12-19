"""data.dart.gaps (docs/dart_llm_plan.md 2): the causes counted on a small dart.db."""
import datetime as dt
import tempfile
import unittest

from data.dart import gaps, migrations

TODAY = dt.date(2026, 12, 19)


class TestGaps(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = migrations.connect(f"{self.dir.name}/dart.db")
        c = self.db
        c.executemany("INSERT INTO company(corp_code, stock_code, corp_name, unsupported) VALUES (?, ?, ?, ?)", [
            ("C1", "000001", "가", None), ("C2", "000002", "나", "fiscal_months"), ("C3", "000003", "다", None),
            ("C4", "000004", "라", None), ("C9", "000009", "밖", None)])
        filings = [("R1A", "C1", "11011", 2025), ("R1B", "C1", "11014", 2026), ("R1C", "C1", "11011", 2024),
                   ("R4A", "C4", "11011", 2025), ("R4B", "C4", "11011", 2024)]
        c.executemany("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm) "
                      "VALUES (?, ?, ?, ?, '2026-03-10', '사업보고서')", filings)
        for r, corp, _rc, fy in filings:
            q = 4 if _rc == "11011" else 3
            status = "no_data" if r == "R1B" else "ok"
            c.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div) VALUES (?, ?, ?, 'CFS')",
                      (r, status, r))
            if status == "ok":
                for m in ("revenue", "op_income"):
                    c.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, "
                              "value_ytd, rcept_no, rcept_dt) VALUES (?, ?, ?, 'CFS', ?, 1, 4, ?, '2026-03-10')",
                              (corp, fy, q, m, r))
        c.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, "
                  "rcept_no, rcept_dt) VALUES ('C9', 2025, 4, 'CFS', 'revenue', 1, 4, 'R9', '2026-03-10')")
        c.executemany("INSERT INTO seg_fetch(rcept_no, status, source) VALUES (?, ?, ?)", [
            ("R1A", "sum_mismatch", "xbrl"), ("R1C", "review", "html_segment"),
            ("R4A", "ok", "html_segment"), ("R4B", "ok", "html_segment")])
        rows = [("C4", 2025, 4, "A", "R4A", "ytd"), ("C4", 2025, 4, "B", "R4A", "ytd"),
                ("C4", 2024, 4, "A", "R4B", None), ("C4", 2024, 4, "C", "R4B", None)]
        for corp, fy, q, code, r, basis in rows:
            c.execute("INSERT INTO segment_rev(corp_code, fiscal_year, fiscal_q, level, segment_raw, segment_code, "
                      "revenue, basis, source, check_status, rcept_no, rcept_dt, axis) VALUES (?, ?, ?, 'segment', ?, ?, 1, ?, "
                      "'html_segment', 'ok', ?, '2026-03-10', 'segment')", (corp, fy, q, code, code, basis, r))
        c.commit()

    def tearDown(self):
        self.db.close()
        self.dir.cleanup()

    def test_each_cause(self):
        g = gaps.count_gaps(self.db, ["000001", "000002", "000003", "000004", "000005"], TODAY, years=3)
        stocks = {code: sorted(g.gaps[code].stocks) for code in gaps.CODES}
        self.assertEqual(stocks["E1"], ["000003", "000005"])       # no statements / no company row
        self.assertEqual(stocks["E2"], ["000002"])
        self.assertEqual(g.gaps["E3"].periods, [("000001", 2026, 3, "no_data")])
        self.assertEqual(g.gaps["S1"].periods, [("000001", 2024, 4, "review")])
        self.assertEqual(g.gaps["S2"].periods, [("000001", 2025, 4, "sum_mismatch")])
        self.assertEqual(g.gaps["S4"].periods, [("000004", 2024, 4, "basis NULL")])
        self.assertEqual(g.gaps["S6"].periods, [("000004", 2025, 4, "segment names")])
        self.assertEqual(g.outside, 1)                               # C9: financials, not a target
        text = gaps.render_markdown(g, TODAY)
        self.assertIn("| S2 | 사업부 합계 불일치 (sum_mismatch) | 1 | 1 | 예 |", text)
        self.assertIn("- 000001 가: 2025 연간", text)

    def test_the_window(self):
        g = gaps.count_gaps(self.db, ["000001"], TODAY, years=2)
        self.assertEqual(g.gaps["S1"].periods, [])                  # 2024 is before 2025-2026


if __name__ == "__main__":
    unittest.main()
