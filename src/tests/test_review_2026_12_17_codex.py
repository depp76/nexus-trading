"""tests/test_review_2026_12_17_codex.py — code review/codex.md 2026-12-17, the four
findings on the server migration prep (NEXUS_*_DIR, paths.py):

1. the DART collector's lock follows dart.db, not the cache folder;
2. a NEXUS_*_DIR value that names another one uses the value in effect (environment
   before .env), and a variable that is not set stops the start-up;
3. a test run -- conftest and the child-process isolation -- never opens the real .env;
4. outside Windows the runtime folders made at start-up are 0700 and the KIS token 0600.
"""
import datetime as dt
import os
import unittest
from unittest import mock


import paths
from data.dart import sync as dart_sync
from data.dart.lock import SyncLock, lock_path_for
from data.dart.sync import run_sync
from tests.test_dart import DartClient, _TmpMixin

_VARS = ("NEXUS_DATA_DIR", "NEXUS_CACHE_DIR", "NEXUS_LOG_DIR", "NEXUS_HOLDOUT_DIR")
_SRC = os.path.dirname(os.path.abspath(paths.__file__))
_REAL_ENV_FILE = os.path.join(os.path.dirname(_SRC), ".env")


# ---------------------------------------------------------------------------
# 1. One lock per dart.db
# ---------------------------------------------------------------------------
class TestDartLockFollowsTheDatabase(_TmpMixin, unittest.TestCase):
    def _run(self, cache, client_factory):
        # No lock_path: the collectors' own choice of lock is what is under test.
        return run_sync("auto", "cli", api_key="k" * 40, db_path=self.db, cache_dir=cache,
                        today=dt.date(2025, 11, 26), priority=[], client_factory=client_factory)

    def test_the_lock_is_named_by_the_database_alone(self):
        base = os.path.join(self.dir, "repo")
        self.assertEqual(lock_path_for(os.path.join(base, "dart.db")),
                         os.path.join(base, "cache", "dart", "sync.lock"))      # where it always was
        self.assertEqual(lock_path_for(paths.DART_DB_FILE),
                         os.path.join(os.path.dirname(paths.DART_DB_FILE), "cache", "dart", "sync.lock"))

    def test_a_collector_with_another_cache_folder_meets_the_same_lock(self):
        other_cache = os.path.join(self.dir, "other_cache")
        seen = {}

        def other_factory(conn, key, run_id):
            return DartClient(conn, key, other_cache, run_id=run_id, session=self.fake, min_interval=0, backoff=0)

        def first_factory(conn, key, run_id):
            # The first run holds its lock and has recorded its 'running' row. A second
            # collector on the same dart.db with its own cache folder starts now, then a vacuum.
            seen["second"] = self._run(other_cache, other_factory).status
            with mock.patch.object(paths, "DART_CACHE_DIR", os.path.join(self.dir, "third_cache")):
                seen["vacuum"] = dart_sync.vacuum(self.db)
            seen["first_row"] = conn.execute("SELECT status FROM sync_run WHERE run_id = ?",
                                             (run_id,)).fetchone()[0]
            seen["requests"] = len(self.fake.requests)
            return self.factory()(conn, key, run_id)

        res = self._run(self.cache, first_factory)
        self.assertEqual(seen["second"], "skipped")
        self.assertIsNone(seen["vacuum"])
        self.assertEqual(seen["first_row"], "running")          # not closed as interrupted by the second
        self.assertEqual(seen["requests"], 0)                   # the second made no API call
        self.assertEqual(res.status, "done", res.error)
        self.assertFalse(os.path.exists(lock_path_for(self.db)))        # released at the end

    def test_run_and_vacuum_respect_a_lock_held_beside_the_database(self):
        held = SyncLock(lock_path_for(self.db))
        self.assertTrue(held.acquire())
        try:
            self.assertEqual(self._run(self.cache, self.factory()).status, "skipped")
            self.assertIsNone(dart_sync.vacuum(self.db))
        finally:
            held.release()
        self.assertEqual(self._run(self.cache, self.factory()).status, "done")
