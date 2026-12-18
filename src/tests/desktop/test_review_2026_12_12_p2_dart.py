"""The DART P2 findings of reviews/review_fable_2026-12-12.md that were fixed:
a given-up correction counted as still to fetch, a short fiscal year's annual
XBRL segments, a manual run taken for the evening run, the fin_std rcept_no
index; and the two the user decided on: the originals of periods corrected
before they were collected, and fin_raw dropped (schema 22)."""
import datetime as dt
import sqlite3
import unittest


from tests.test_dart import _TmpMixin

TODAY = dt.date(2025, 11, 26)


# ---- a correction past CORRECTION_GIVE_UP_DAYS is not "still to fetch" ----


# ---- a short fiscal year's annual XBRL context ----


# ---- only the full collection is the evening run ----

class TestManualRunIsNotTheEveningRun(_TmpMixin, unittest.TestCase):
    def _state(self):
        check = sqlite3.connect(self.db)
        try:
            return dict(check.execute("SELECT key, value FROM sync_state WHERE key LIKE 'last_run%'"))
        finally:
            check.close()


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


# ---- originals of periods corrected before they were collected ----

ORIGINAL, CORRECTION = "20250814000002", "20250901000004"     # Samsung 2025 H1 in the fake OpenDART


# ---- fin_raw dropped (schema 22) ----


if __name__ == "__main__":
    unittest.main()
