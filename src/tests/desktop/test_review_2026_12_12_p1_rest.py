"""The four P1 findings of reviews/review_fable_2026-12-12.md left open by
docs/ui.md 8.142 (#8, #9, #11, #12); docs/ui.md 8.144."""
import os
import sqlite3
import tempfile
import unittest


from data.dart import migrations, store


# ---- #8: the 52-week range and today's intraday bar ----


# ---- #9: the day's final bar before the TTL ----


class _Db(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = os.path.join(self._tmp.name, "dart.db")

    def _connect(self):
        conn = migrations.connect(self.db)
        self.addCleanup(conn.close)
        return conn

    def _version(self):
        check = sqlite3.connect(self.db)
        try:
            return check.execute("SELECT value FROM sync_state WHERE key = 'schema_version'").fetchone()[0]
        finally:
            check.close()

    def _set_version(self, version):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE sync_state SET value = ? WHERE key = 'schema_version'", (str(version),))
        conn.commit()
        conn.close()

    def _schema_13(self):
        """A file at schema 13: fin_std without q_derived (_add_q_derived)."""
        conn = sqlite3.connect(self.db)
        conn.executescript("\n".join(line for line in store._SCHEMA.splitlines()
                                     if not line.startswith("  q_derived INTEGER")) + store._VIEWS)
        conn.execute("INSERT INTO sync_state(key, value) VALUES ('schema_version', '13')")
        conn.commit()
        conn.close()


# ---- #11: migrations in one transaction, readers never migrate ----

class TestMigrationTransaction(_Db):
    def _fin_std_cols(self):
        check = sqlite3.connect(self.db)
        try:
            return {r[1] for r in check.execute("PRAGMA table_info(fin_std)")}
        finally:
            check.close()


    def test_the_app_thread_migrates_before_reading_the_status(self):
        from ui.dart_sync_thread import DartSyncThread
        calls = []
        t = DartSyncThread(status_reader=lambda: calls.append("status") or {"calls_left": 0},
                           schema_check=lambda: calls.append("schema"))
        t.run()
        self.assertEqual(calls, ["schema", "status"])


# ---- #12: a negative computed Q4 revenue ----


if __name__ == "__main__":
    unittest.main()
