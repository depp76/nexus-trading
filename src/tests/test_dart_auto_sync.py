import datetime as dt
import os
import tempfile
import unittest


from data.dart.migrations import connect
from data.dart.sync import collection_status, is_due, is_initial_load

_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = dt.timezone(dt.timedelta(hours=9))


def _kst(h, m=0, day=26):
    return dt.datetime(2026, 11, day, h, m, tzinfo=KST)


class TestDueRule(unittest.TestCase):
    def test_start_runs_unless_done_after_evening(self):
        self.assertTrue(is_due(None, None, _kst(9), at_start=True))
        self.assertTrue(is_due(_kst(8).isoformat(), "done", _kst(9), at_start=True))
        self.assertTrue(is_due(_kst(20, day=25).isoformat(), "done", _kst(9), at_start=True))
        self.assertFalse(is_due(_kst(19, 30).isoformat(), "done", _kst(21), at_start=True))
        self.assertFalse(is_due(_kst(19, 30).isoformat(), "partial", _kst(21), at_start=True))
        self.assertTrue(is_due(_kst(19, 30).isoformat(), "failed", _kst(21), at_start=True))

    def test_check_timer_runs_once_after_evening(self):
        self.assertFalse(is_due(_kst(9).isoformat(), "done", _kst(18, 59), at_start=False))
        self.assertTrue(is_due(_kst(9).isoformat(), "done", _kst(19, 1), at_start=False))
        self.assertFalse(is_due(_kst(19, 5).isoformat(), "done", _kst(19, 35), at_start=False))

    def test_naive_local_time_is_read_as_kst(self):
        self.assertFalse(is_due("2026-11-26T19:42:00", "done", _kst(22), at_start=True))

    def test_cancelled_evening_run_resumes_but_a_spent_limit_does_not(self):
        """review_agy M2: closing the app mid-collection after 19:00 must not
        count as tonight's run; a run stopped by the limit has nothing left."""
        last = _kst(19, 30).isoformat()
        self.assertTrue(is_due(last, "partial", _kst(19, 40), True, "cancelled"))
        self.assertTrue(is_due(last, "partial", _kst(19, 40), True, "interrupted: the process ended during the run"))
        self.assertTrue(is_due(last, "partial", _kst(20), False, "cancelled"))
        self.assertFalse(is_due(last, "partial", _kst(19, 40), True, "daily limit of 19000 calls reached"))
        self.assertFalse(is_due(last, "partial", _kst(19, 40), True, "run budget of 30 calls used"))
        self.assertFalse(is_due(last, "done", _kst(19, 40), True, None))


class TestCollectionStatus(unittest.TestCase):
    def test_counts_periods_and_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "dart.db")
            conn = connect(db)
            conn.executemany("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt) "
                             "VALUES (?, 'C1', ?, 2025, '2025-05-15')",
                             [("r1", "11013"), ("r2", "11012"), ("r3", "11012")])
            conn.execute("INSERT INTO fin_fetch(rcept_no, status) VALUES ('r1', 'ok')")
            conn.execute("INSERT INTO api_usage VALUES ('2026-11-26', 100)")
            conn.execute("INSERT INTO sync_state(key, value) VALUES ('list_backfill_done', '1')")
            conn.commit()
            conn.close()
            st = collection_status(db, today=dt.date(2026, 11, 26))
        self.assertEqual((st["periods_total"], st["periods_pending"]), (2, 1))
        self.assertEqual((st["calls_today"], st["calls_left"]), (100, 18_900))
        self.assertTrue(st["list_done"])
        self.assertFalse(is_initial_load(st))
        self.assertTrue(is_initial_load({"list_done": False}))
        self.assertTrue(is_initial_load({"list_done": True, "periods_pending": 5000}))


_INFO = {"last_run": "2026-11-26T19:42:00+09:00", "last_status": "done", "list_done": True,
         "periods_total": 1000, "periods_pending": 0, "calls_left": 18_000, "last_added": 3, "last_calls": 9}


if __name__ == "__main__":
    unittest.main()


