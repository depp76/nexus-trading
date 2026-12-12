"""tests/test_review_2026_12_12_data.py -- code review 2026-12-12 A, the DART
collector: a period whose reply or document makes a reader raise (IndexError,
ValueError, ... -- not a DartApiError) no longer fails the run. It is counted
as failed, the periods after it are collected, and it is marked so the next
run does not start with it again: fin_fetch 'error' with a retry day for
financials, seg_fetch 'error' with the reader version for segments. The stops
of a whole run (the daily limit) still stop it."""
import datetime as dt
import unittest
from unittest import mock

from data.dart import financials as fin
from data.dart import segments as seg
from data.dart.client import DartBudgetExceeded
from data.dart.migrations import connect
from data.dart.segments import versions
from data.dart.sync import CORRECTION_RETRY_DAYS, run_sync
from tests.test_dart import SAMSUNG, _TmpMixin

Q1, H1, Q3 = "11013", "11012", "11014"
Q1_RCEPT, Q3_RCEPT = "20250515000001", "20251114000003"
TODAY = dt.date(2025, 11, 26)


class _Base(_TmpMixin, unittest.TestCase):

    def _conn(self):
        conn = connect(self.db)
        self.addCleanup(conn.close)
        return conn

    def run_on(self, mode, today, **kw):
        return run_sync(mode, "cli", api_key="k" * 40, db_path=self.db, cache_dir=self.cache, lock_path=self.lock,
                        today=today, client_factory=self.factory(), priority=[], **kw)


class TestUnreadableFinancialPeriod(_Base):
    """Samsung 2025: Q1, H1, Q3 in that order; reading Q1 raises."""

    def poisoned(self, asked: list, broken=True):
        real = fin.fetch_period

        def fetch_period(client, corp, year, reprt, **kw):
            asked.append(reprt)
            if broken and reprt == Q1:
                raise IndexError("list index out of range")      # what a reader raises on a reply of another shape
            return real(client, corp, year, reprt, **kw)
        return mock.patch.object(fin, "fetch_period", fetch_period)

    def test_the_run_goes_on_and_counts_the_period(self):
        asked: list = []
        with self.poisoned(asked):
            res = self.sync("backfill", tickers=["005930"])
        self.assertEqual(res.status, "partial", res.error)
        self.assertIn("read errors: 1 financial", res.error)
        self.assertEqual((res.periods_failed, res.periods_fetched), (1, 2))
        self.assertEqual(asked[0], Q1)
        self.assertLessEqual({H1, Q3}, set(asked))                 # the periods after it were asked for
        conn = self._conn()
        got = {r[0] for r in conn.execute("SELECT DISTINCT fiscal_q FROM fin_std WHERE corp_code = ?", (SAMSUNG,))}
        self.assertEqual(got, {2, 3})
        status, retry = conn.execute("SELECT status, retry_after FROM fin_fetch WHERE rcept_no = ?",
                                     (Q1_RCEPT,)).fetchone()
        self.assertEqual((status, retry), ("error", (TODAY + dt.timedelta(days=CORRECTION_RETRY_DAYS)).isoformat()))

    def test_the_period_is_not_asked_again_before_its_retry_day(self):
        with self.poisoned([]):
            self.sync("backfill", tickers=["005930"])
        asked: list = []
        with self.poisoned(asked):
            res = self.sync("backfill", tickers=["005930"])
            later = self.run_on("backfill", TODAY + dt.timedelta(days=CORRECTION_RETRY_DAYS - 1), tickers=["005930"])
        self.assertEqual(asked, [])
        self.assertEqual((res.status, res.periods_failed, res.pending_left), ("done", 0, 0))
        self.assertEqual(later.status, "done", later.error)

    def test_it_is_read_from_its_retry_day(self):
        with self.poisoned([]):
            self.sync("backfill", tickers=["005930"])
        asked: list = []
        with self.poisoned(asked, broken=False):                    # the reader was fixed meanwhile
            res = self.run_on("backfill", TODAY + dt.timedelta(days=CORRECTION_RETRY_DAYS), tickers=["005930"])
        self.assertEqual((res.status, res.periods_fetched, asked), ("done", 1, [Q1]))
        conn = self._conn()
        self.assertEqual(conn.execute("SELECT status FROM fin_fetch WHERE rcept_no = ?", (Q1_RCEPT,)).fetchone()[0],
                         "ok")
        self.assertEqual(conn.execute("SELECT value_q FROM fin_std WHERE fiscal_q = 1 AND metric = 'revenue'")
                         .fetchone()[0], 100.0)

    def test_a_still_broken_period_fails_once_per_retry_not_the_run(self):
        with self.poisoned([]):
            self.sync("backfill", tickers=["005930"])
            res = self.run_on("backfill", TODAY + dt.timedelta(days=CORRECTION_RETRY_DAYS), tickers=["005930"])
        self.assertEqual((res.status, res.periods_failed), ("partial", 1))
        retry = self._conn().execute("SELECT retry_after FROM fin_fetch WHERE rcept_no = ?", (Q1_RCEPT,)).fetchone()[0]
        self.assertEqual(retry, (TODAY + dt.timedelta(days=2 * CORRECTION_RETRY_DAYS)).isoformat())

    def test_the_daily_limit_still_stops_the_run(self):
        def fetch_period(*_a, **_kw):
            raise DartBudgetExceeded("daily limit reached")
        with mock.patch.object(fin, "fetch_period", fetch_period):
            res = self.sync("backfill", tickers=["005930"])
        self.assertEqual((res.status, res.stop_reason, res.periods_failed), ("partial", "daily_limit", 0))
        self.assertEqual(self._conn().execute("SELECT COUNT(*) FROM fin_fetch").fetchone()[0], 0)


class TestUnreadableSegmentPeriod(_Base):
    """Samsung's segment periods are read newest first: Q3, H1, Q1; the Q3
    document makes a reader raise."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.sync("auto").status, "done")          # the financials the segment check needs

    def poisoned(self, asked: list, broken=True):
        real = seg.fetch_document

        def fetch_document(client, rcept, *a, **kw):
            asked.append(rcept)
            if broken and rcept == Q3_RCEPT:
                raise ValueError("could not convert string to float: '-'")
            return real(client, rcept, *a, **kw)
        return mock.patch.object(seg, "fetch_document", fetch_document)

    def seg_rows(self):
        return {r[0]: (r[1], r[2]) for r in self._conn().execute("SELECT rcept_no, status, version FROM seg_fetch")}

    def test_the_run_goes_on_and_counts_the_period(self):
        asked: list = []
        with self.poisoned(asked):
            res = self.sync("segments", tickers=["005930"])
        self.assertEqual(res.status, "partial", res.error)
        self.assertIn("1 segment", res.error)
        self.assertEqual((res.segments_failed, res.segments_done), (1, 2))
        self.assertEqual((asked[0], len(asked)), (Q3_RCEPT, 3))     # the two periods after it were read
        rows = self.seg_rows()
        self.assertEqual(rows[Q3_RCEPT], ("error", versions.read_version()))
        self.assertEqual(len(rows), 3)
        self.assertNotIn("error", {s for r, (s, _v) in rows.items() if r != Q3_RCEPT})
        detail = self._conn().execute("SELECT detail FROM seg_fetch WHERE rcept_no = ?", (Q3_RCEPT,)).fetchone()[0]
        self.assertIn("ValueError", detail)

    def test_the_period_is_not_read_again_by_the_same_reader_version(self):
        with self.poisoned([]):
            self.sync("segments", tickers=["005930"])
        asked: list = []
        with self.poisoned(asked):
            res = self.sync("segments", tickers=["005930"])
        self.assertEqual(asked, [])
        self.assertEqual((res.status, res.segments_failed), ("done", 0))

    def test_another_reader_version_reads_it_again(self):
        with self.poisoned([]):
            self.sync("segments", tickers=["005930"])
        asked: list = []
        with mock.patch.object(versions, "DOC_PARSER_VERSION", versions.DOC_PARSER_VERSION + 1), \
                self.poisoned(asked, broken=False):
            res = self.sync("segments", tickers=["005930"])
            current = versions.read_version()
        self.assertIn(Q3_RCEPT, asked)                              # no slice was saved, and still read again
        self.assertEqual((res.status, res.segments_failed), ("done", 0))
        status, version = self.seg_rows()[Q3_RCEPT]
        self.assertNotEqual(status, "error")
        self.assertEqual(version, current)

    def test_a_period_read_before_keeps_its_status_and_rows(self):
        self.sync("segments", tickers=["005930"])
        before = self.seg_rows()[Q3_RCEPT][0]
        conn = self._conn()
        conn.execute("UPDATE seg_fetch SET version = 'old' WHERE rcept_no = ?", (Q3_RCEPT,))
        conn.commit()
        asked: list = []
        with mock.patch.object(seg, "has_slice", lambda _cache, _rcept: True), self.poisoned(asked):
            res = self.sync("segments", tickers=["005930"])
        self.assertEqual((asked, res.segments_failed), ([Q3_RCEPT], 1))
        self.assertEqual(self.seg_rows()[Q3_RCEPT], (before, versions.read_version()))

    def test_the_daily_limit_still_stops_the_run(self):
        def fetch_document(*_a, **_kw):
            raise DartBudgetExceeded("daily limit reached")
        with mock.patch.object(seg, "fetch_document", fetch_document):
            res = self.sync("segments", tickers=["005930"])
        self.assertEqual((res.status, res.stop_reason, res.segments_failed), ("partial", "daily_limit", 0))
        self.assertEqual(self.seg_rows(), {})


if __name__ == "__main__":
    unittest.main()
