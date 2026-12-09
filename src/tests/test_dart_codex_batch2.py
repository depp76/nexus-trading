"""tests/test_dart_codex_batch2.py -- code review/codex.md 2026-12-06, second
batch (docs/ui.md 8.91): a correction whose own document cannot be read is not
closed with the original's numbers (P0 5), an incomplete list page is never
cached or skipped (P1 6), a long run keeps its lock (P1 7)."""
import json
import os
import unittest

from data.dart import filings as fil
from data.dart import query
from data.dart.client import DartApiError
from data.dart.lock import BEAT_EVERY, STALE_AFTER, LockLost, SyncLock
from data.dart.migrations import connect
from data.dart.store import get_state
from tests.test_dart import BANK, FakeDart, FakeResp, _doc, _is_rows, _TmpMixin

ORIGINAL, CORRECTION = "20250814000020", "20250825000021"


class TestUnreadableCorrection(_TmpMixin, unittest.TestCase):
    """P0 5: the API has no statements (013) and the correction's document has
    no readable income statement -- the original's are stored under the
    original, and the correction waits for its own numbers."""

    def setUp(self):
        super().setUp()
        lr = FakeDart._lr
        self.fake.list_rows += [lr(BANK, "105560", "은행지주", "Y", "반기보고서 (2025.06)", ORIGINAL),
                                lr(BANK, "105560", "은행지주", "Y", "[기재정정]반기보고서 (2025.06)", CORRECTION)]
        self.fake.documents[ORIGINAL] = _doc()

    def _conn(self):
        conn = connect(self.db)
        self.addCleanup(conn.close)
        return conn

    def test_the_correction_stays_open_and_takes_its_numbers_later(self):
        res = self.sync("backfill", tickers=["105560"])
        self.assertEqual(res.status, "done", res.error)
        conn = self._conn()
        got = {r["metric"]: r for r in query.get_financials("105560", conn=conn)}
        self.assertEqual(got["op_income"]["rcept_no"], ORIGINAL)             # under the receipt it was read from
        fetch = {r[0]: r[1] for r in conn.execute("SELECT rcept_no, status FROM fin_fetch")}
        self.assertEqual(fetch, {ORIGINAL: "document", CORRECTION: "awaiting_correction"})
        issue = conn.execute("SELECT detail FROM fin_issue WHERE kind = 'correction_not_served'").fetchone()[0]
        self.assertIn("no readable income statement", issue)
        # The next run after the retry day: the API now serves the correction.
        self.fake.fin[(BANK, "2025", "11012", "CFS")] = _is_rows("120", "12", "9", "8", CORRECTION,
                                                                 add={"rev": "220", "op": "22", "ni": "17", "own": "15"})
        conn.execute("UPDATE fin_fetch SET retry_after = '' WHERE rcept_no = ?", (CORRECTION,))
        conn.commit()
        res = self.sync("backfill", tickers=["105560"])
        self.assertEqual(res.status, "done", res.error)
        got = {r["metric"]: r for r in query.get_financials("105560", conn=conn)}
        self.assertEqual((got["op_income"]["rcept_no"], got["op_income"]["value_q"]), (CORRECTION, 12.0))
        self.assertEqual(conn.execute("SELECT status FROM fin_fetch WHERE rcept_no = ?", (CORRECTION,)).fetchone()[0],
                         "ok")

    def test_a_retry_with_nothing_readable_keeps_waiting(self):
        self.sync("backfill", tickers=["105560"])
        conn = self._conn()
        conn.execute("UPDATE fin_fetch SET retry_after = '' WHERE rcept_no = ?", (CORRECTION,))
        conn.commit()
        self.sync("backfill", tickers=["105560"])                            # still no statements anywhere
        self.assertEqual(conn.execute("SELECT status FROM fin_fetch WHERE rcept_no = ?", (CORRECTION,)).fetchone()[0],
                         "awaiting_correction")                              # not closed as "no data"
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM fin_issue WHERE kind = 'no_data'").fetchone()[0], 0)


class TestIncompleteListPage(_TmpMixin, unittest.TestCase):
    """P1 6: a "000" list page without its rows is asked again, never cached,
    and the backfill cursor does not move past it."""

    def _bad_list_replies(self, n, window=""):
        """The next `n` list pages (of windows starting with `window`) come back without rows."""
        state = {"left": n}

        def hook(ep, params):
            if ep == "list.json" and state["left"] and params["bgn_de"].startswith(window):
                state["left"] -= 1
                return FakeResp({"status": "000", "total_count": 3, "total_page": 1})
            return None
        self.fake.hook = hook

    def _filings(self):
        conn = connect(self.db)
        try:
            return conn.execute("SELECT COUNT(*) FROM filing").fetchone()[0], get_state(conn, "list_backfill_cursor")
        finally:
            conn.close()

    def test_an_incomplete_page_is_asked_again(self):
        self.sync("auto")
        expected = self._filings()[0]
        self.setUp()                                                          # a fresh DB and cache
        self._bad_list_replies(1, window="202507")                          # the quarter with Samsung's H1 and Q3
        res = self.sync("auto")
        self.assertIn(res.status, ("done", "partial"), res.error)
        self.assertEqual(self._filings()[0], expected)

    def test_a_page_that_stays_incomplete_stops_the_run_before_the_cursor_moves(self):
        self._bad_list_replies(10_000)
        res = self.sync("auto")
        self.assertEqual(res.status, "failed")
        self.assertIn("without its rows", res.error)
        self.assertEqual(self._filings(), (0, None))
        cached = [f for _d, _s, files in os.walk(self.cache) for f in files if f.endswith(".json")]
        self.assertEqual(cached, [])                                         # nothing incomplete was cached
        self.fake.hook = None
        self.sync("auto")
        self.assertGreater(self._filings()[0], 0)

    def test_check_list_page(self):
        fil.check_list_page({"status": "000", "total_count": 0, "total_page": 1, "list": []})
        fil.check_list_page({"status": "013"})
        for bad in ({"status": "000", "total_count": 3, "total_page": 1},
                    {"status": "000", "total_count": 3, "total_page": 1, "list": []},
                    {"status": "000", "total_page": "x", "list": []},
                    {"status": "000", "list": "rows"}):
            with self.assertRaises(DartApiError):
                fil.check_list_page(bad)


class TestLockHeartbeat(_TmpMixin, unittest.TestCase):
    """P1 7: a live collector that keeps renewing its lock is never taken over."""

    def _lock(self, clock):
        os.makedirs(self.cache, exist_ok=True)
        return SyncLock(self.lock, clock=lambda: clock[0])

    def test_a_renewed_lock_outlives_the_stale_age(self):
        clock = [1000.0]
        first = self._lock(clock)
        self.assertTrue(first.acquire())
        for _ in range(int(STALE_AFTER / BEAT_EVERY) + 5):                  # a run longer than STALE_AFTER
            clock[0] += BEAT_EVERY
            first.refresh()
        self.assertFalse(self._lock(clock).acquire())                       # the second collector skips
        self.assertTrue(first.held)
        first.release()
        self.assertFalse(os.path.exists(self.lock))                          # still ours to remove

    def test_a_lock_not_renewed_for_the_stale_age_is_taken_over(self):
        clock = [1000.0]
        first = self._lock(clock)
        self.assertTrue(first.acquire())
        clock[0] += STALE_AFTER + 1
        second = self._lock(clock)
        self.assertTrue(second.acquire())
        with self.assertRaises(LockLost):                                    # no longer ours: left alone,
            first.refresh()                                                  # and the run stops (fable #7)
        self.assertFalse(first.held)
        with open(self.lock, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["nonce"], second._token["nonce"])

    def test_renewals_are_spaced(self):
        clock = [1000.0]
        lock = self._lock(clock)
        lock.acquire()
        before = os.path.getmtime(self.lock), dict(lock._token)
        clock[0] += BEAT_EVERY - 1
        lock.refresh()
        self.assertEqual(lock._token, before[1])                             # too soon: not rewritten

    def test_a_run_renews_its_lock(self):
        from unittest import mock
        with mock.patch.object(SyncLock, "refresh") as refresh:
            self.assertEqual(self.sync("auto").status, "done")
        self.assertGreater(refresh.call_count, 0)


if __name__ == "__main__":
    unittest.main()
