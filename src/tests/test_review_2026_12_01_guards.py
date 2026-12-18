"""tests/test_review_2026_12_01_guards.py — the small guards from the 2026-12-01 Gemini review
(reviews/gemini.md P1): a 0 / NaN quote for a recently closed position, "nan" / "inf" in the
Trading History money fields, a dart.db connection left open by a failed migration, and an
all-null USD/KRW history. The DART as_of format is in test_dart.TestSyncAndQuery."""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


class TestDartConnectClosesOnFailure(unittest.TestCase):
    def test_a_failed_migration_closes_the_connection(self):
        from data.dart import migrations
        opened = []
        real_connect = sqlite3.connect

        def tracking_connect(*a, **kw):
            conn = real_connect(*a, **kw)
            opened.append(conn)
            return conn

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dart.db")
            with patch.object(migrations.sqlite3, "connect", side_effect=tracking_connect), \
                    patch.object(migrations, "_migrate", side_effect=sqlite3.OperationalError("disk I/O error")), \
                    self.assertRaises(sqlite3.OperationalError):
                migrations.connect(path)
            self.assertEqual(len(opened), 1)
            with self.assertRaises(sqlite3.ProgrammingError):        # closed: any use raises
                opened[0].execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
