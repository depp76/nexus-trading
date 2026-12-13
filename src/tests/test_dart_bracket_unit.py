"""tests/test_dart_bracket_unit.py -- review fable 2026-12-13 dart #2 / #5
(docs/ui.md 8.158): a receipt far above the receipts of other periods on
both sides of it (amounts typed in won under a thousand-won caption) is taken
out, at store time and by the schema 24 migration; a unit-suspect receipt's
segment rows go with it."""
import unittest
from unittest import mock

from data.dart import financials as fin
from data.dart import query
from data.dart.store import SCHEMA_VERSION
from tests.test_dart_fable_review import CORP, H1, Q1, Q3, STOCK, _Db
from tests.test_dart import _is_rows

Q2_2024 = "20240814000002"


class TestBracketRule(_Db):

    def store(self, year, reprt, rev, rcept):
        fin.store_period(self.conn, CORP, year, reprt, "OFS", _is_rows(rev, "1", "1", "", rcept))

    def suspects(self):
        return [r[0] for r in self.conn.execute("SELECT rcept_no FROM fin_issue WHERE kind = 'unit_suspect'")]

    def segment(self, rcept, year=2024, q=2):
        self.conn.execute("INSERT INTO segment_rev(corp_code, fiscal_year, fiscal_q, segment_raw, segment_code, "
                          "revenue, rcept_no, rcept_dt) VALUES (?, ?, ?, '단일부문', 'single', 1, ?, '2024-08-14')",
                          (CORP, year, q, rcept))

    def test_a_thousandfold_quarter_is_taken_out_once_the_next_one_comes(self):
        self.store(2024, Q1, "3,000,000,000", "20240515000001")
        self.store(2024, H1, "3,200,000,000,000", Q2_2024)          # 1000x: nothing after it yet
        self.assertEqual(self.rows(2024, 2)[0][2], Q2_2024)
        self.segment(Q2_2024)
        self.store(2024, Q3, "3,100,000,000", "20241114000003")
        self.assertEqual(self.rows(2024, 2), [])
        self.assertEqual(self.suspects(), [Q2_2024])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM segment_rev").fetchone()[0], 0)

    def test_the_tab_gets_the_period_as_a_marked_gap(self):
        # docs/ui.md 8.161: the 기업 정보 tab skipped the quarter (대산F&B 2023 Q4).
        from ui import dart_financials_model as fm
        self.store(2024, Q1, "3,000,000,000", "20240515000001")
        self.store(2024, Q3, "3,100,000,000", "20241114000003")
        self.store(2024, H1, "3,200,000,000,000", Q2_2024)
        data = query.company_financials(STOCK, conn=self.conn)
        self.assertEqual(data["unit_suspects"], [(2024, 2)])
        quarters = fm.quarter_rows(data)
        self.assertEqual([(q["fiscal_year"], q["fiscal_q"], q.get("unit_suspect", False)) for q in quarters],
                         [(2024, 1, False), (2024, 2, True), (2024, 3, False)])
        gap = quarters[1]
        self.assertIsNone(gap["revenue"])
        self.assertEqual(gap["fs_div"], quarters[0]["fs_div"])
        self.assertTrue(fm.derived_issue(gap).startswith("단위 오류"))
        self.assertEqual(fm.kpis(quarters)["quarter"], (2024, 3))

    def test_a_late_receipt_between_two_small_ones_is_not_stored(self):
        self.store(2024, Q1, "3,000,000,000", "20240515000001")
        self.store(2024, Q3, "3,100,000,000", "20241114000003")
        self.store(2024, H1, "3,200,000,000,000", Q2_2024)
        self.assertEqual(self.rows(2024, 2), [])
        self.assertEqual(self.suspects(), [Q2_2024])

    def test_a_level_change_and_a_real_jump_stay(self):
        self.store(2024, Q1, "3,000,000,000", "20240515000001")
        self.store(2024, H1, "120,000,000,000", Q2_2024)            # 40x, below the ratio
        self.store(2024, Q3, "3,100,000,000", "20241114000003")
        self.assertEqual(self.rows(2024, 2)[0][2], Q2_2024)
        self.store(2025, Q1, "900,000,000,000", "20250515000004")   # up and staying up
        self.store(2025, H1, "950,000,000,000", "20250814000005")
        self.assertEqual(self.rows(2025, 1)[0][2], "20250515000004")
        self.assertEqual(self.suspects(), [])

    def test_the_schema_24_migration_takes_stored_ones_out(self):
        self.assertGreaterEqual(SCHEMA_VERSION, 24)
        with mock.patch.object(fin, "BRACKET_RATIO", 1e9):          # stored as a collector before 24 did
            self.store(2024, Q1, "3,000,000,000", "20240515000001")
            self.store(2024, H1, "3,200,000,000,000", Q2_2024)
            self.store(2024, Q3, "3,100,000,000", "20241114000003")
        self.segment(Q2_2024)
        fin.record_issue(self.conn, "20230515000009", CORP, 2023, 1, "unit_suspect", "x")   # put aside before
        self.segment("20230515000009", 2023, 1)
        self.assertEqual(self.rows(2024, 2)[0][2], Q2_2024)
        self.reopen_at(23)
        self.assertEqual(self.rows(2024, 2), [])
        self.assertEqual(sorted(self.suspects()), ["20230515000009", Q2_2024])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM segment_rev").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
