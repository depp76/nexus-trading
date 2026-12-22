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
            ("C4", "000004", "라", None), ("C9", "000009", "밖", None), ("C5", "000005", "은행", None)])
        filings = [("R1A", "C1", "11011", 2025), ("R1B", "C1", "11014", 2026), ("R1C", "C1", "11011", 2024),
                   ("R1D", "C1", "11011", 2023),
                   ("R4A", "C4", "11011", 2025), ("R4B", "C4", "11011", 2024), ("R5A", "C5", "11011", 2025)]
        c.executemany("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm) "
                      "VALUES (?, ?, ?, ?, '2026-03-10', '사업보고서')", filings)
        for r, corp, _rc, fy in filings:
            q = 4 if _rc == "11011" else 3
            status = "no_data" if r == "R1B" else "ok"
            c.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div) VALUES (?, ?, ?, 'CFS')",
                      (r, status, r))
            if status == "ok":
                for m in (("op_income",) if corp == "C5" else ("revenue", "op_income")):
                    c.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, "
                              "value_ytd, rcept_no, rcept_dt) VALUES (?, ?, ?, 'CFS', ?, 1, 4, ?, '2026-03-10')",
                              (corp, fy, q, m, r))
        c.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, "
                  "rcept_no, rcept_dt) VALUES ('C9', 2025, 4, 'CFS', 'revenue', 1, 4, 'R9', '2026-03-10')")
        # A financial filer: revenue empty by design, operating income in.
        c.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, "
                  "rcept_no, rcept_dt) VALUES ('C5', 2025, 4, 'CFS', 'revenue', NULL, NULL, 'R5A', '2026-03-10')")
        c.execute("INSERT INTO fin_issue(rcept_no, corp_code, fiscal_year, fiscal_q, kind) "
                  "VALUES ('R5A', 'C5', 2025, 4, 'revenue_na')")
        # C1 2023: operating income empty, explained only by an informative issue.
        c.execute("UPDATE fin_std SET value_q = NULL WHERE rcept_no = 'R1D' AND metric = 'op_income'")
        c.execute("INSERT INTO fin_issue(rcept_no, corp_code, fiscal_year, fiscal_q, kind) "
                  "VALUES ('R1D', 'C1', 2023, 4, 'from_document')")
        c.executemany("INSERT INTO seg_fetch(rcept_no, status, source) VALUES (?, ?, ?)", [
            ("R1A", "sum_mismatch", "xbrl"), ("R1C", "review", "html_segment"), ("R1D", "review", None),
            ("R4A", "ok", "html_segment"), ("R4B", "ok", "html_segment")])
        rows = [("C4", 2025, 4, "A", "R4A", "ytd", "segment"), ("C4", 2025, 4, "B", "R4A", "ytd", "segment"),
                ("C4", 2024, 4, "A", "R4B", None, "segment"), ("C4", 2024, 4, "C", "R4B", None, "segment"),
                ("C1", 2024, 4, "P", "R1C", "ytd", "product")]
        for corp, fy, q, code, r, basis, level in rows:
            c.execute("INSERT INTO segment_rev(corp_code, fiscal_year, fiscal_q, level, segment_raw, segment_code, "
                      "revenue, basis, source, check_status, rcept_no, rcept_dt, axis) VALUES (?, ?, ?, ?, ?, ?, 1, ?, "
                      "'html_segment', 'ok', ?, '2026-03-10', 'segment')", (corp, fy, q, level, code, code, basis, r))
        c.commit()

    def tearDown(self):
        self.db.close()
        self.dir.cleanup()

    def test_the_queries_grow_with_the_companies_not_with_the_filings(self):
        """code review/codex.md 2026-12-22 R08."""
        def selects() -> int:
            seen = []
            self.db.set_trace_callback(seen.append)
            gaps.count_gaps(self.db, ["000001", "000004"], TODAY, years=12)
            self.db.set_trace_callback(None)
            return sum(q.lstrip().startswith("SELECT") for q in seen)
        before = selects()
        for year in range(2015, 2023):
            self.db.execute("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm) "
                            "VALUES (?, 'C1', '11011', ?, '2026-03-10', '사업보고서')", (f"X{year}", year))
            self.db.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div) VALUES (?, 'ok', ?, 'CFS')",
                            (f"X{year}", f"X{year}"))
        self.assertEqual(selects(), before)

    def test_each_cause(self):
        listing = {"000001": "가", "000003": "다", "000004": "라", "000006": "신규", "000007": "가우",
                   "000008": "하나스팩1호"}
        targets = ["000001", "000002", "000003", "000004", "000005", "000006", "000007", "000008", "069500"]
        g = gaps.count_gaps(self.db, targets, TODAY, years=4, listing=listing)
        stocks = {code: sorted(g.gaps[code].stocks) for code in gaps.CODES}
        self.assertEqual(stocks["E1"], ["000003", "000006"])       # no statements / a listed stock not registered
        self.assertEqual(dict(g.gaps["E1"].reasons), {gaps.E1_NO_ROWS: 1, gaps.E1_NEW: 1})
        self.assertEqual(g.excluded, {gaps.EX_PREFERRED: ["000007"], gaps.EX_SPAC: ["000008"],
                                      gaps.EX_ETF: ["069500"]})
        self.assertEqual(stocks["E2"], ["000002"])
        self.assertEqual(sorted(g.gaps["E3"].periods),
                         [("000001", 2023, 4, "영업이익 빈 칸 (원인 기록 없음)"), ("000001", 2026, 3, "no_data")])
        self.assertEqual(g.by_design, [("000005", 2025, 4)])        # the bank's revenue: not a gap
        self.assertEqual(sorted(g.gaps["S1"].periods),
                         [("000001", 2023, 4, gaps.S1_EMPTY), ("000001", 2024, 4, gaps.S1_PRODUCT)])
        self.assertEqual(gaps.llm_periods(g.gaps["S1"]), 1)
        self.assertEqual(g.gaps["S2"].periods, [("000001", 2025, 4, "sum_mismatch")])
        self.assertEqual(g.gaps["S4"].periods, [("000004", 2024, 4, "basis NULL")])
        self.assertEqual(g.gaps["S6"].periods, [("000004", 2025, 4, gaps.S6_RENAME)])
        self.assertEqual(gaps.llm_periods(g.gaps["S6"]), 1)
        self.assertEqual(g.outside, 1)                               # C9: financials, not a target
        text = gaps.render_markdown(g, TODAY)
        self.assertIn("| S2 | 사업부 합계 불일치 (sum_mismatch) | 1 | 1 | 1 |", text)
        self.assertIn("| S1 | 사업부 확인 필요 (review) | 1 | 2 | 1 |", text)
        self.assertIn("- 000001 가: 2025 연간", text)
        self.assertIn("회사 주식이 아닌 대상 3종목", text)
        self.assertIn("대상 종목 밖 회사 1곳", text)

    def test_s4_needs_every_row_reconciled(self):
        # Review 2026-12-19 (gemini P1): MIN over the status text took 'ok' beside 'sum_mismatch'.
        self.db.execute("INSERT INTO segment_rev(corp_code, fiscal_year, fiscal_q, level, segment_raw, segment_code, "
                        "revenue, basis, source, check_status, rcept_no, rcept_dt, axis) VALUES ('C4', 2024, 4, "
                        "'segment', 'D', 'D', 1, NULL, 'html_segment', 'sum_mismatch', 'R4B', '2026-03-10', 'segment')")
        g = gaps.count_gaps(self.db, ["000004"], TODAY, years=4)
        self.assertEqual(g.gaps["S4"].periods, [])

    def test_the_listings_codes_are_six_characters(self):
        import sys
        from pathlib import Path
        from unittest.mock import patch
        import pandas as pd
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        try:
            import dart_gaps
        finally:
            sys.path.pop(0)
        frame = pd.DataFrame({"Code": [5930, "000660"], "Name": ["삼성전자", "SK하이닉스"]})
        with patch("data.listing.get_stock_listing", return_value=frame):
            self.assertEqual(dart_gaps.krx_listing(), {"005930": "삼성전자", "000660": "SK하이닉스"})
        with patch("data.listing.get_stock_listing", side_effect=RuntimeError("down")):
            self.assertIsNone(dart_gaps.krx_listing())

    def test_without_a_listing_nothing_is_set_apart(self):
        g = gaps.count_gaps(self.db, ["069500"], TODAY)
        self.assertEqual(dict(g.gaps["E1"].reasons), {gaps.E1_UNKNOWN: 1})
        self.assertEqual(g.excluded, {})

    def test_s6_kinds(self):
        def years(*sets):
            return {2023 + i: (set(c), {"segment"}, set(src)) for i, (c, src) in enumerate(sets)}
        cases = [((("A", "B"), ("x",)), (("A", "B", "C"), ("x",)), gaps.S6_ADDED),
                 ((("A", "B"), ("x",)), (("A",), ("x",)), gaps.S6_DROPPED),
                 ((("A", "B"), ("x",)), (("A", "D"), ("y",)), gaps.S6_SOURCE),
                 ((("단일",), ("single",)), (("A", "D"), ("x",)), gaps.S6_SINGLE)]
        for before, after, want in cases:
            with self.subTest(want=want):
                gap = gaps.Gap("S6")
                rows = [{"fiscal_year": fy, "segment_code": code, "axis": "segment", "source": next(iter(src))}
                        for fy, (codes, _a, src) in years(before, after).items() for code in codes]
                gaps._breaks(_Rows(rows), "C", "000001", 2023, gap)
                self.assertEqual([p[3] for p in gap.periods], [want])

    def test_the_window(self):
        g = gaps.count_gaps(self.db, ["000001"], TODAY, years=2)
        self.assertEqual(g.gaps["S1"].periods, [])                  # 2024 is before 2025-2026


class _Rows:
    """A connection stand-in whose execute returns the given rows."""

    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_args):
        return iter(self.rows)


if __name__ == "__main__":
    unittest.main()
