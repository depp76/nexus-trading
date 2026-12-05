"""tests/test_dart_fiscal_calendar.py -- code review/codex.md 2026-12-06 P0 1
(docs/ui.md 8.90): reports are classified by the fiscal year they fall in, so a
changed fiscal month never puts two years' reports in one period; companies
filing annual reports more than once a year (REITs) are not collected."""
import itertools
import unittest

from data.dart import filings as fil
from data.dart import financials as fin
from data.dart import query
from data.dart import sync as dsync
from data.dart.migrations import connect
from data.dart.store import set_state
from tests.test_dart import FakeDart, _is_rows, _TmpMixin

CORP = "00888888"
REIT = "00666666"
lr = FakeDart._lr


def _rows(corp, stock, names, start=1):
    """list.json rows, one receipt per name, numbered in name order from `start`."""
    return [lr(corp, stock, "x", "K", name, f"20200101{i:06d}") for i, name in enumerate(names, start=start)]


class TestFiscalCalendar(unittest.TestCase):

    def test_a_regular_company_is_classified_as_before(self):
        # Every fiscal month, annual reports every year: the calendar gives what
        # the single-month rule gave, quarterly reports of any month included.
        for fm in range(1, 13):
            cal = fil.FiscalCalendar([y * 12 + fm - 1 for y in range(2019, 2026)], fm)
            for year, month in itertools.product(range(2018, 2028), range(1, 13)):
                for kind in ("분기보고서", "반기보고서"):
                    self.assertEqual(cal.classify(kind, year, month), fil.classify(kind, year, month, fm),
                                     (fm, kind, year, month))
            for year in range(2019, 2026):
                self.assertEqual(cal.classify("사업보고서", year, fm), fil.classify("사업보고서", year, fm, fm))

    def test_no_annual_report_yet_uses_the_fallback_month(self):
        cal = fil.FiscalCalendar([], 3)
        self.assertEqual(cal.classify("분기보고서", 2020, 12), (2021, 3, fil.REPRT_Q3))

    def test_short_cycle_and_change(self):
        idx = fil._month_idx
        self.assertTrue(fil.FiscalCalendar([idx(2024, 6), idx(2024, 12), idx(2025, 6)]).short_cycle)
        changed = fil.FiscalCalendar([idx(2022, 3), idx(2023, 3), idx(2023, 12), idx(2024, 12)])
        self.assertFalse(changed.short_cycle)
        self.assertTrue(changed.irregular)


class TestFiscalMonthChange(_TmpMixin, unittest.TestCase):

    def _conn(self):
        conn = connect(self.db)
        self.addCleanup(conn.close)
        return conn

    def _periods(self, conn, corp):
        return {r[0]: (r[1], r[2], r[3]) for r in conn.execute(
            "SELECT report_nm, bsns_year, reprt_code, superseded_by FROM filing WHERE corp_code = ?", (corp,))}

    def test_december_then_march_annual_reports_are_two_years(self):
        # The Codex case: 사업보고서 (2024.12) and (2025.03) were both FY2025
        # annual and the first was taken for a correction of the second.
        conn = self._conn()
        fil.store_filings(conn, _rows(CORP, "111111", ["분기보고서 (2024.09)", "사업보고서 (2024.12)",
                                                       "사업보고서 (2025.03)"]), 2021)
        got = self._periods(conn, CORP)
        self.assertEqual(got["사업보고서 (2024.12)"], (2024, fil.REPRT_ANNUAL, None))
        self.assertEqual(got["사업보고서 (2025.03)"], (2025, fil.REPRT_ANNUAL, None))
        self.assertEqual(got["분기보고서 (2024.09)"], (2024, fil.REPRT_Q3, None))

    def test_march_to_december_files_each_report_in_its_own_year(self):
        # HLB이노베이션-like: March year ends until 2023.03, a nine-month year
        # to 2023.12, December after. Labels are unique from the newest back.
        conn = self._conn()
        names = ["사업보고서 (2022.03)", "분기보고서 (2022.06)", "반기보고서 (2022.09)", "분기보고서 (2022.12)",
                 "사업보고서 (2023.03)", "분기보고서 (2023.06)", "반기보고서 (2023.09)", "사업보고서 (2023.12)",
                 "분기보고서 (2024.03)"]
        fil.store_filings(conn, _rows(CORP, "111111", names), 2021)
        got = {k: v[:2] for k, v in self._periods(conn, CORP).items()}
        self.assertEqual(got, {
            "사업보고서 (2022.03)": (2021, fil.REPRT_ANNUAL),
            "분기보고서 (2022.06)": (2022, fil.REPRT_Q1), "반기보고서 (2022.09)": (2022, fil.REPRT_HALF),
            "분기보고서 (2022.12)": (2022, fil.REPRT_Q3), "사업보고서 (2023.03)": (2022, fil.REPRT_ANNUAL),
            "분기보고서 (2023.06)": (2023, fil.REPRT_Q1), "반기보고서 (2023.09)": (2023, fil.REPRT_HALF),
            "사업보고서 (2023.12)": (2023, fil.REPRT_ANNUAL), "분기보고서 (2024.03)": (2024, fil.REPRT_Q1)})
        self.assertFalse(any(v[2] for v in self._periods(conn, CORP).values()))     # no report supersedes another
        # Calendar placement: the nine-month year's quarters count from its start.
        periods = {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT fiscal_year, end_idx, months FROM fiscal_period WHERE corp_code = ?", (CORP,))}
        self.assertEqual(periods[2023], (fil._month_idx(2023, 12), 9))
        self.assertEqual(query.calendar_period(2023, 1, 12, periods[2023])[0], "2023-06")
        self.assertEqual(query.calendar_period(2023, 2, 12, periods[2023])[0], "2023-09")
        self.assertEqual(query.calendar_period(2022, 4, 12, periods[2022])[0], "2023-03")
        self.assertEqual(query.calendar_period(2022, 1, 12, periods[2022])[0], "2022-06")
        self.assertEqual(query.calendar_period(2024, 1, 12, periods[2024])[0], "2024-03")

    def test_quarters_are_placed_by_their_own_year(self):
        conn = self._conn()
        names = ["사업보고서 (2023.03)", "분기보고서 (2023.06)", "사업보고서 (2023.12)"]
        rows = _rows(CORP, "111111", names)
        fil.store_filings(conn, rows, 2021)
        fin.store_period(conn, CORP, 2023, fil.REPRT_Q1, "OFS", _is_rows("50", "5", "4", "", rows[1]["rcept_no"]))
        fin.store_period(conn, CORP, 2022, fil.REPRT_ANNUAL, "OFS",
                         _is_rows("200", "20", "16", "", rows[0]["rcept_no"]))
        ends = {(r["fiscal_year"], r["fiscal_q"]): r["period_end"]
                for r in query.get_financials(CORP, conn=conn, metrics=["revenue"])}
        self.assertEqual(ends, {(2023, 1): "2023-06", (2022, 4): "2023-03"})
        view = {(r[0], r[1]): r[2] for r in conn.execute(
            "SELECT fiscal_year, fiscal_q, period_end FROM v_fin_latest WHERE corp_code = ? AND metric = 'revenue'",
            (CORP,))}
        self.assertEqual(view, ends)

    def test_a_new_annual_report_refiles_and_drops_what_was_stored(self):
        conn = self._conn()
        rows = _rows(CORP, "111111", ["사업보고서 (2023.03)", "분기보고서 (2023.06)", "사업보고서 (2023.12)"])
        fil.store_filings(conn, rows[:2], 2021)                            # still a March filer
        self.assertEqual(self._periods(conn, CORP)["분기보고서 (2023.06)"][:2], (2024, fil.REPRT_Q1))
        fin.store_period(conn, CORP, 2024, fil.REPRT_Q1, "OFS", _is_rows("50", "5", "4", "", rows[1]["rcept_no"]))
        fil.store_filings(conn, rows[2:], 2021)                            # the December annual arrives
        self.assertEqual(self._periods(conn, CORP)["분기보고서 (2023.06)"][:2], (2023, fil.REPRT_Q1))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM fin_std").fetchone()[0], 0)   # fetched again

    def test_migration_refiles_an_old_database(self):
        conn = self._conn()
        names = ["사업보고서 (2023.03)", "분기보고서 (2023.06)", "사업보고서 (2023.12)"]
        fil.store_filings(conn, _rows(CORP, "111111", names), 2021)
        # As schema 15 left it: everything under the current (December) month.
        conn.execute("UPDATE filing SET bsns_year = 2023, reprt_code = '11011' WHERE report_nm LIKE '사업%'")
        conn.execute("DELETE FROM fiscal_period")
        set_state(conn, "schema_version", "15")
        conn.commit()
        conn.close()
        conn = self._conn()
        got = self._periods(conn, CORP)
        self.assertEqual(got["사업보고서 (2023.03)"], (2022, fil.REPRT_ANNUAL, None))
        self.assertEqual(got["사업보고서 (2023.12)"], (2023, fil.REPRT_ANNUAL, None))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM fiscal_period").fetchone()[0], 2)


class TestShortFiscalCycle(_TmpMixin, unittest.TestCase):
    """Six-month REITs: not collected, nothing of them kept (user decision 2026-12-06)."""

    def test_a_reit_is_marked_unsupported_and_purged(self):
        conn = connect(self.db)
        self.addCleanup(conn.close)
        rows = _rows(REIT, "330590", ["사업보고서 (2024.06)", "반기보고서 (2024.09)", "사업보고서 (2024.12)"])
        fil.store_filings(conn, rows, 2021)
        fin.store_period(conn, REIT, 2024, fil.REPRT_ANNUAL, "OFS", _is_rows("60", "6", "5", "", rows[2]["rcept_no"]))
        conn.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no) VALUES (?, 'ok', ?)",
                     (rows[2]["rcept_no"],) * 2)
        conn.commit()
        self.assertIsNone(conn.execute("SELECT unsupported FROM company").fetchone()[0])   # one short year so far
        fil.store_filings(conn, _rows(REIT, "330590", ["사업보고서 (2025.06)"], start=4), 2021)
        self.assertEqual(conn.execute("SELECT unsupported FROM company").fetchone()[0], fil.UNSUPPORTED_SHORT_CYCLE)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM fin_std").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM fin_fetch").fetchone()[0], 0)
        conn.commit()
        # Nothing is pending for it, and the status counts no period of it.
        self.assertEqual(dsync.collection_status(db_path=self.db)["periods_total"], 0)
        data = query.company_financials("330590", conn=conn)
        self.assertEqual((data["company"]["unsupported"], data["rows"]), (fil.UNSUPPORTED_SHORT_CYCLE, []))


if __name__ == "__main__":
    unittest.main()
