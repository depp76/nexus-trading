"""The DART P2 findings of reviews/review_fable_2026-12-12.md that were fixed:
a given-up correction counted as still to fetch, a short fiscal year's annual
XBRL segments, a manual run taken for the evening run, the fin_std rcept_no
index; and the two the user decided on: the originals of periods corrected
before they were collected, and fin_raw dropped (schema 22)."""
import datetime as dt
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from data.dart import migrations, store
from data.dart import segments as seg
from data.dart import sync as dart_sync
from data.dart.segments.candidates import Candidate

from data.dart import query
from tests.test_dart import _TmpMixin, _table

TODAY = dt.date(2025, 11, 26)


class _Db(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = os.path.join(self._tmp.name, "dart.db")

    def _connect(self):
        conn = migrations.connect(self.db)
        self.addCleanup(conn.close)
        return conn


# ---- a correction past CORRECTION_GIVE_UP_DAYS is not "still to fetch" ----

class TestGivenUpCorrection(_Db):
    def _period(self, conn, corp, rcept_dt, status):
        conn.execute("INSERT INTO company(corp_code, stock_code, corp_name, fiscal_month) VALUES (?, ?, ?, 12)",
                     (corp, corp[-6:], corp))
        conn.execute("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm, "
                     "is_correction) VALUES (?, ?, '11011', 2023, ?, '[기재정정]사업보고서 (2023.12)', 1)",
                     (corp + "R", corp, rcept_dt))
        conn.execute("INSERT INTO fin_fetch(rcept_no, status, retry_after) VALUES (?, ?, '2025-12-01')",
                     (corp + "R", status))

    def test_only_a_correction_still_asked_for_counts_as_pending(self):
        conn = self._connect()
        give_up = TODAY - dt.timedelta(days=dart_sync.CORRECTION_GIVE_UP_DAYS)
        self._period(conn, "C0000001", (give_up - dt.timedelta(days=1)).isoformat(), "awaiting_correction")
        self._period(conn, "C0000002", give_up.isoformat(), "awaiting_correction")
        self._period(conn, "C0000003", "2024-03-20", "ok")
        conn.commit()
        st = dart_sync.collection_status(self.db, today=TODAY)
        self.assertEqual((st["periods_total"], st["periods_pending"]), (3, 1))


# ---- a short fiscal year's annual XBRL context ----

class TestShortYearBases(unittest.TestCase):
    def test_the_annual_context_of_a_short_year_is_its_cumulative(self):
        c = Candidate("xbrl", [("A", 60.0), ("B", 30.0)], months=9)
        self.assertEqual(c.bases(4), ())                 # a 12-month year: not this period
        c.year_months = 9
        self.assertEqual(c.bases(4), ("ytd",))
        self.assertEqual(c.bases(3), ("ytd",))           # the quarters are unchanged
        twelve = Candidate("xbrl", [("A", 60.0)], months=12)
        twelve.year_months = 9
        self.assertEqual(twelve.bases(4), ())

    def test_a_three_month_year_is_its_quarter_and_its_cumulative(self):
        c = Candidate("xbrl", [("A", 60.0)], months=3)
        self.assertEqual(c.bases(4), ("q",))
        c.year_months = 3
        self.assertEqual(c.bases(4), ("q", "ytd"))

    def test_the_sync_checks_a_short_years_annual_xbrl_segments(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = migrations.connect(os.path.join(tmp.name, "dart.db"))
        self.addCleanup(conn.close)
        corp, rcept = "C0000009", "20230321000001"
        conn.execute("INSERT INTO company(corp_code, stock_code, corp_name, fiscal_month) "
                     "VALUES (?, '000009', 'x', 12)", (corp,))
        conn.execute("INSERT INTO fiscal_period(corp_code, fiscal_year, end_idx, months) VALUES (?, 2022, ?, 9)",
                     (corp, 2022 * 12 + 11))
        conn.execute("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm) "
                     "VALUES (?, ?, '11011', 2022, '2023-03-21', '사업보고서 (2022.12)')", (rcept, corp))
        conn.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div) VALUES (?, 'ok', ?, 'CFS')",
                     (rcept, rcept))
        conn.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, "
                     "rcept_no, rcept_dt) VALUES (?, 2022, 4, 'CFS', 'revenue', 25, 90, ?, '2023-03-21')",
                     (corp, rcept))
        conn.commit()
        job = dart_sync._Job(conn, object(), TODAY, 5, None, None, None, [])
        nine = Candidate("xbrl", [("A", 60.0), ("B", 30.0)], months=9, label="2022-04-01..2022-12-31")
        with patch.object(seg, "fetch_xbrl", return_value=[nine]), \
                patch.object(seg, "fetch_document", return_value=([], False, [], [])):
            self.assertTrue(job._segment_period({"corp_code": corp, "bsns_year": 2022, "reprt_code": "11011",
                                                 "rcept_no": rcept, "stock_code": "000009"}))
        row = conn.execute("SELECT status, source FROM seg_fetch WHERE rcept_no = ?", (rcept,)).fetchone()
        self.assertEqual(tuple(row), ("ok", "xbrl"))
        self.assertEqual(job._first_year(("사업보고서", 2022, 12, []), corp, 2022, 4), 2022)


# ---- only the full collection is the evening run ----

class TestManualRunIsNotTheEveningRun(_TmpMixin, unittest.TestCase):
    def _state(self):
        check = sqlite3.connect(self.db)
        try:
            return dict(check.execute("SELECT key, value FROM sync_state WHERE key LIKE 'last_run%'"))
        finally:
            check.close()

    def test_a_backfill_run_leaves_last_run_as_it_was(self):
        self.assertEqual(self.sync("auto").status, "done")
        before = self._state()
        self.assertEqual((before["last_run_status"], before["last_run_error"]), ("done", ""))
        with patch.object(dart_sync, "kst_now", return_value=dt.datetime(2025, 11, 26, 21, 0,
                                                                          tzinfo=dart_sync._KST)):
            self.sync("backfill")
            self.sync("auto", tickers=["005930"])
        self.assertEqual(self._state(), before)

    def test_the_app_pairs_the_auto_runs_status_with_its_own_error(self):
        from ui.dart_sync_thread import DartSyncThread
        seen = []
        info = {"last_run": "2025-11-26T19:30:00+09:00", "last_status": "partial", "calls_left": 100,
                "last_error": None, "last_auto_error": "cancelled"}       # a CLI run after it had no error
        t = DartSyncThread(status_reader=lambda: info, schema_check=lambda: None,
                           due=lambda *a: seen.append(a) or False)
        t.run()
        self.assertEqual(seen[0][-1], "cancelled")
        info.pop("last_auto_error")                                       # a file from before: last_error
        info["last_error"] = "daily limit"
        DartSyncThread(status_reader=lambda: info, schema_check=lambda: None,
                       due=lambda *a: seen.append(a) or False).run()
        self.assertEqual(seen[1][-1], "daily limit")


# ---- the fin_std rcept_no index ----

class TestFinStdReceiptIndex(_Db):
    def _indexes(self):
        check = sqlite3.connect(self.db)
        try:
            return {r[0] for r in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'fin_std'")}
        finally:
            check.close()

    def test_a_new_file_and_a_schema_20_file_get_it(self):
        conn = self._connect()
        self.assertIn("ix_fin_std_rcept", self._indexes())
        conn.execute("DROP INDEX ix_fin_std_rcept")
        store.set_state(conn, "schema_version", "20")
        conn.commit()
        conn.close()
        self.assertTrue(dart_sync.ensure_schema(self.db))
        self.assertIn("ix_fin_std_rcept", self._indexes())
        plan = sqlite3.connect(self.db)
        self.addCleanup(plan.close)
        detail = " ".join(r[-1] for r in plan.execute(
            "EXPLAIN QUERY PLAN DELETE FROM fin_std WHERE rcept_no = 'x'"))
        self.assertIn("ix_fin_std_rcept", detail)


# ---- originals of periods corrected before they were collected ----

ORIGINAL, CORRECTION = "20250814000002", "20250901000004"     # Samsung 2025 H1 in the fake OpenDART


class TestOriginalsOfCorrectedPeriods(_TmpMixin, unittest.TestCase):
    def _h1(self, as_of=None):
        return {r["metric"]: (r["value_q"], r["value_ytd"], r["rcept_no"])
                for r in query.get_financials("005930", as_of, db_path=self.db) if r["fiscal_q"] == 2}

    def _document_requests(self, rcept):
        return [p for ep, p in self.fake.requests if ep == "document.xml" and p.get("rcept_no") == rcept]

    def _db(self):
        conn = migrations.connect(self.db)
        self.addCleanup(conn.close)
        return conn

    def test_the_original_is_read_from_its_document_and_kept_under_its_own_date(self):
        self.fake.documents[ORIGINAL] = _table(
            [["매출액", "110", "210", "100", "200"], ["영업이익", "11", "21", "9", "19"],
             ["당기순이익", "8", "16", "7", "15"], ["지배기업 소유주지분", "7", "14", "6", "13"]], unit="원")
        res = self.sync("backfill")
        self.assertEqual((res.status, res.originals_filled), ("done", 1), res.error)
        # Before the correction: the original's figures, from the original's date.
        self.assertEqual(self._h1("2025-08-14")["revenue"], (110.0, 210.0, ORIGINAL))
        self.assertEqual(self._h1("2025-08-13"), {})                     # no look-ahead
        # From the correction on, and without a date: the correction's.
        self.assertEqual(self._h1("2025-09-01")["revenue"], (120.0, 220.0, CORRECTION))
        self.assertEqual(self._h1()["revenue"], (120.0, 220.0, CORRECTION))
        conn = self._db()
        self.assertEqual(tuple(conn.execute("SELECT status, src_rcept_no FROM fin_fetch WHERE rcept_no = ?",
                                            (ORIGINAL,)).fetchone()), ("document", ORIGINAL))
        self.assertIn("from_document", {r[0] for r in conn.execute(
            "SELECT kind FROM fin_issue WHERE rcept_no = ?", (ORIGINAL,))})
        # Idempotent: the next run asks for nothing more.
        self.assertEqual(len(self._document_requests(ORIGINAL)), 1)
        res = self.sync("backfill")
        self.assertEqual((res.status, res.originals_filled), ("done", 0))
        self.assertEqual(len(self._document_requests(ORIGINAL)), 1)

    def test_an_unreadable_original_is_recorded_and_not_asked_again(self):
        res = self.sync("auto")                                  # the fake has no document for it
        self.assertEqual((res.status, res.originals_filled), ("done", 0), res.error)
        conn = self._db()
        self.assertEqual([r[0] for r in conn.execute("SELECT kind FROM fin_issue WHERE rcept_no = ?", (ORIGINAL,))],
                         ["original_unreadable"])
        self.assertEqual(self._h1("2025-08-20"), {})
        self.sync("auto")
        self.assertEqual(len(self._document_requests(ORIGINAL)), 1)

    def test_a_failed_request_is_asked_again_next_run(self):
        calls = {"n": 0}

        def hook(ep, params):
            from tests.test_dart import FakeResp
            if ep == "document.xml" and params.get("rcept_no") == ORIGINAL and calls["n"] == 0:
                calls["n"] += 1
                return FakeResp(content=b"not a zip")            # a broken reply, not "no file"
            return None
        self.fake.hook = hook
        res = self.sync("backfill")
        self.assertEqual(res.status, "partial")
        conn = self._db()
        self.assertIsNone(conn.execute("SELECT 1 FROM fin_issue WHERE rcept_no = ? AND kind = 'original_unreadable'",
                                       (ORIGINAL,)).fetchone())
        conn.close()
        self.fake.documents[ORIGINAL] = _table([["매출액", "110", "210", "100", "200"]], unit="원")
        res = self.sync("backfill")
        self.assertEqual(res.originals_filled, 1, res.error)


# ---- fin_raw dropped (schema 22) ----

class TestFinRawDropped(_Db):
    def _tables(self):
        check = sqlite3.connect(self.db)
        try:
            return {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            check.close()

    def test_a_schema_21_file_loses_fin_raw_and_a_new_one_never_has_it(self):
        conn = self._connect()
        self.assertNotIn("fin_raw", self._tables())
        conn.execute("CREATE TABLE fin_raw (rcept_no TEXT, fs_div TEXT, sj_div TEXT, ord INTEGER, currency TEXT)")
        conn.executemany("INSERT INTO fin_raw VALUES (?, 'CFS', 'IS', ?, 'KRW')", [("r1", i) for i in range(500)])
        store.set_state(conn, "schema_version", "21")
        conn.commit()
        conn.close()
        self.assertTrue(dart_sync.ensure_schema(self.db))
        self.assertNotIn("fin_raw", self._tables())

    def test_the_unit_check_reads_the_currency_without_fin_raw(self):
        from data.dart import financials as fin
        conn = self._connect()
        conn.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, "
                     "rcept_no, rcept_dt, currency) VALUES ('C1', 2025, 1, 'CFS', 'revenue', 1, 1, 'r1', "
                     "'2025-05-15', 'USD')")
        self.assertEqual((fin.receipt_currency(conn, "r1"), fin.receipt_currency(conn, "r2")), ("USD", "KRW"))
        conn.execute("CREATE TABLE fin_raw (rcept_no TEXT, currency TEXT)")      # an old file mid-migration
        conn.execute("INSERT INTO fin_raw VALUES ('r2', 'JPY')")
        self.assertEqual(fin.receipt_currency(conn, "r2"), "JPY")

    def test_vacuum_gives_the_pages_back_and_respects_the_lock(self):
        conn = self._connect()
        conn.execute("CREATE TABLE fin_raw (rcept_no TEXT, pad TEXT)")
        conn.executemany("INSERT INTO fin_raw VALUES (?, ?)", [(str(i), "x" * 2000) for i in range(2000)])
        store.set_state(conn, "schema_version", "21")
        conn.commit()
        conn.close()
        lock = os.path.join(self._tmp.name, "sync.lock")
        from data.dart.lock import SyncLock
        held = SyncLock(lock)
        self.assertTrue(held.acquire())
        self.assertIsNone(dart_sync.vacuum(self.db, lock_path=lock))      # another collector: not touched
        held.release()
        before, after = dart_sync.vacuum(self.db, lock_path=lock)
        self.assertLess(after, before / 4)
        self.assertNotIn("fin_raw", self._tables())
        self.assertIsNone(dart_sync.vacuum(os.path.join(self._tmp.name, "none.db"), lock_path=lock))

    def test_ensure_schema_compacts_a_file_left_mostly_free(self):
        conn = self._connect()
        conn.execute("CREATE TABLE fin_raw (rcept_no TEXT, pad TEXT)")
        conn.executemany("INSERT INTO fin_raw VALUES (?, ?)", [(str(i), "x" * 2000) for i in range(2000)])
        store.set_state(conn, "schema_version", "21")
        conn.commit()
        conn.close()
        before = os.path.getsize(self.db)
        with patch.object(dart_sync, "COMPACT_FREE_BYTES", 1024 * 1024):
            self.assertTrue(dart_sync.ensure_schema(self.db))
        self.assertLess(os.path.getsize(self.db), before / 4)
        with patch.object(dart_sync, "vacuum") as vac:                  # nothing left to free: not again
            self.assertTrue(dart_sync.ensure_schema(self.db))
        vac.assert_not_called()


if __name__ == "__main__":
    unittest.main()
