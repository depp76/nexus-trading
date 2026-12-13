"""The four P1 findings of reviews/review_fable_2026-12-12.md left open by
docs/ui.md 8.142 (#8, #9, #11, #12); docs/ui.md 8.144."""
import datetime as dt
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import polars as pl

from data import cache as dcache
from data import indicators
from data.dart import financials as fin
from data.dart import migrations, query, readonly, store
from data.dart import sync as dart_sync

from tests.test_dart import SAMSUNG, _is_rows


# ---- #8: the 52-week range and today's intraday bar ----

class TestFiftyTwoWeekWithTodaysBar(unittest.TestCase):
    TODAY = dt.date(2026, 12, 11)

    def _changes(self, price, closes, now):
        days = [self.TODAY - dt.timedelta(days=len(closes) - 1 - i) for i in range(len(closes))]
        c = [float(x) for x in closes]
        df = pl.DataFrame({"Date": days, "Open": c, "High": c, "Low": c, "Close": c, "Volume": [1.0] * len(c)})
        with patch.object(indicators, "_session_clock", return_value=now):
            return indicators.fetch_historical_changes("005930", price, df)

    def test_a_stale_intraday_bar_is_not_a_52_week_high(self):
        # Today's bar was cached at 110 during the day; the price is 102 now.
        ch = self._changes(102.0, (90, 100, 110), dt.datetime(2026, 12, 11, 15, 0))
        self.assertEqual((ch["52w_high"], ch["52w_low"]), (102.0, 90.0))

    def test_a_stale_intraday_bar_is_not_a_52_week_low(self):
        ch = self._changes(102.0, (95, 100, 80), dt.datetime(2026, 12, 11, 15, 0))
        self.assertEqual((ch["52w_high"], ch["52w_low"]), (102.0, 95.0))

    def test_only_todays_bar_gives_the_current_price(self):
        ch = self._changes(102.0, (110,), dt.datetime(2026, 12, 11, 15, 0))
        self.assertEqual((ch["52w_high"], ch["52w_low"]), (102.0, 102.0))

    def test_bars_before_today_are_kept(self):
        # Before the day's first bar exists, yesterday's 110 is a real close.
        ch = self._changes(102.0, (90, 100, 110), dt.datetime(2026, 12, 12, 9, 0))
        self.assertEqual((ch["52w_high"], ch["52w_low"]), (110.0, 90.0))


# ---- #9: the day's final bar before the TTL ----

class TestFinalBarBeforeTtl(unittest.TestCase):
    TODAY = dt.date(2026, 12, 8)          # a Tuesday

    def _stale(self, fetched_at, now, last=None):
        last = last or self.TODAY
        df = pl.DataFrame({"Date": [last - dt.timedelta(days=1), last], "Close": [1.0, 2.0]})
        with patch("data.cache.datetime") as mdt:
            mdt.now.return_value = now
            return dcache._hist_df_is_stale(df, fetched_at)

    def test_a_snapshot_read_just_before_the_close_is_fetched_again_after_it(self):
        at = lambda h, m=0: dt.datetime(2026, 12, 8, h, m)      # noqa: E731
        self.assertTrue(self._stale(at(19, 50), at(20, 12)))
        self.assertFalse(self._stale(at(20, 11), at(20, 12)))      # read after the close already
        self.assertFalse(self._stale(at(19, 50), at(20, 5)))       # still trading, within the TTL

    def test_a_friday_frame_read_just_before_saturday_8_is_fetched_again(self):
        sat = dt.date(2026, 12, 12)
        self.assertTrue(self._stale(dt.datetime(2026, 12, 12, 7, 50), dt.datetime(2026, 12, 12, 8, 5),
                                    last=sat - dt.timedelta(days=1)))

    def test_the_ttl_still_holds_a_frame_without_todays_bar(self):
        yesterday = self.TODAY - dt.timedelta(days=1)
        self.assertFalse(self._stale(dt.datetime(2026, 12, 8, 9, 0), dt.datetime(2026, 12, 8, 9, 20),
                                     last=yesterday))
        self.assertTrue(self._stale(dt.datetime(2026, 12, 8, 9, 0), dt.datetime(2026, 12, 8, 9, 40),
                                    last=yesterday))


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

    def test_a_failed_migration_leaves_the_file_as_it_was(self):
        self._schema_13()
        with patch.object(migrations, "drop_foreign_period_rows", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                migrations.connect(self.db)
        self.assertEqual(self._version(), "13")
        self.assertNotIn("q_derived", self._fin_std_cols())      # the column step before it is rolled back
        conn = self._connect()                                   # and the next connect migrates it whole
        self.assertTrue(store.schema_is_current(conn))
        self.assertIn("q_derived", self._fin_std_cols())

    def test_a_newer_file_is_not_touched(self):
        self._connect().close()
        self._set_version(store.SCHEMA_VERSION + 1)
        with self.assertRaises(migrations.SchemaTooNew):
            migrations.connect(self.db)
        self.assertEqual(self._version(), str(store.SCHEMA_VERSION + 1))

    def test_run_sync_reports_a_newer_file_instead_of_writing_to_it(self):
        self._connect().close()
        self._set_version(store.SCHEMA_VERSION + 1)
        res = dart_sync.run_sync("auto", "cli", api_key="k" * 40, db_path=self.db,
                                 cache_dir=os.path.join(self._tmp.name, "cache"), today=dt.date(2025, 11, 26))
        self.assertEqual(res.status, "failed")
        self.assertIn("newer", res.error)
        check = sqlite3.connect(self.db)
        self.addCleanup(check.close)
        self.assertEqual(check.execute("SELECT COUNT(*) FROM sync_run").fetchone()[0], 0)

    def test_a_reader_does_not_migrate_an_old_file(self):
        self._schema_13()
        ro = readonly.open_readonly(self.db)
        self.addCleanup(ro.close)
        self.assertFalse(store.schema_is_current(ro))
        self.assertEqual(ro.execute("SELECT COUNT(*) FROM v_fin_latest").fetchone()[0], 0)   # reads what is there
        self.assertEqual(self._version(), "13")
        self.assertNotIn("q_derived", self._fin_std_cols())

    def test_ensure_schema_migrates_and_skips_a_missing_file(self):
        self.assertFalse(dart_sync.ensure_schema(self.db))       # no dart.db yet: nothing created
        self.assertFalse(os.path.exists(self.db))
        self._schema_13()
        self.assertTrue(dart_sync.ensure_schema(self.db))
        self.assertEqual(self._version(), str(store.SCHEMA_VERSION))
        self._set_version(store.SCHEMA_VERSION + 1)
        self.assertFalse(dart_sync.ensure_schema(self.db))       # newer: left alone, no exception
        self.assertEqual(self._version(), str(store.SCHEMA_VERSION + 1))

    def test_the_app_thread_migrates_before_reading_the_status(self):
        from ui.dart_sync_thread import DartSyncThread
        calls = []
        t = DartSyncThread(status_reader=lambda: calls.append("status") or {"calls_left": 0},
                           schema_check=lambda: calls.append("schema"))
        t.run()
        self.assertEqual(calls, ["schema", "status"])


# ---- #12: a negative computed Q4 revenue ----

class TestNegativeQ4Revenue(_Db):
    def _q4(self, conn, metric):
        return [(r["value_q"], r["derived"]) for r in conn.execute(
            "SELECT value_q, derived FROM fin_std WHERE fiscal_q = 4 AND metric = ? ORDER BY rcept_no", (metric,))]

    def _issues(self, conn):
        return [tuple(r) for r in conn.execute(
            "SELECT rcept_no, fiscal_q, kind FROM fin_issue WHERE kind = 'q4_negative_revenue'")]

    def test_annual_below_q3_cumulative_stores_no_revenue_and_says_so(self):
        conn = self._connect()
        fin.store_period(conn, SAMSUNG, 2025, "11014", "CFS",
                         _is_rows("50", "3", "2", "2", "20251114000001",
                                  add={"rev": "150", "op": "12", "ni": "6", "own": "5"}))
        fin.store_period(conn, SAMSUNG, 2025, "11011", "CFS", _is_rows("130", "10", "4", "4", "20260310000002"))
        self.assertEqual(self._q4(conn, "revenue"), [(None, 1)])
        # Not from the pair that does not fit either (review fable 2026-12-13 dart #3, docs/ui.md 8.159).
        self.assertEqual(self._q4(conn, "op_income"), [(None, 1)])
        self.assertEqual(self._q4(conn, "net_income"), [(None, 1)])
        self.assertEqual(self._issues(conn), [("20260310000002", 4, "q4_negative_revenue")])
        rows = [r for r in query.get_financials(SAMSUNG, conn=conn) if r["fiscal_q"] == 4]
        self.assertEqual({r["metric"]: r["value_q"] for r in rows}["revenue"], None)
        # A later annual that fits again clears the issue.
        fin.store_period(conn, SAMSUNG, 2025, "11011", "CFS", _is_rows("190", "10", "4", "4", "20260310000002"))
        self.assertEqual(self._q4(conn, "revenue"), [(40.0, 1)])
        self.assertEqual(self._q4(conn, "op_income"), [(-2.0, 1)])      # a loss is a real Q4 figure
        self.assertEqual(self._issues(conn), [])

    def test_a_later_q3_above_the_annual_stores_no_revenue(self):
        conn = self._connect()
        fin.store_period(conn, SAMSUNG, 2024, "11011", "CFS", _is_rows("130", "10", "-1", "1", "20250310000002"))
        fin.store_period(conn, SAMSUNG, 2024, "11014", "CFS",       # a Q3 correction after the annual
                         _is_rows("50", "3", "2", "2", "20250620000009",
                                  add={"rev": "150", "op": "9", "ni": "6", "own": "5"}))
        self.assertEqual(self._q4(conn, "revenue"), [(None, 1), (None, 2)])
        self.assertEqual(self._q4(conn, "op_income"), [(None, 1), (None, 2)])   # no Q3 known at the annual; the late pair does not fit
        self.assertEqual(self._issues(conn), [("20250620000009", 4, "q4_negative_revenue")])

    def test_the_migration_empties_the_stored_negative_rows(self):
        conn = self._connect()
        fin.store_period(conn, SAMSUNG, 2025, "11014", "CFS",
                         _is_rows("50", "3", "2", "2", "20251114000001",
                                  add={"rev": "150", "op": "12", "ni": "6", "own": "5"}))
        fin.store_period(conn, SAMSUNG, 2025, "11011", "CFS", _is_rows("130", "10", "4", "4", "20260310000002"))
        # What the old rule left: the negative value, no issue, schema 19.
        conn.execute("UPDATE fin_std SET value_q = -20 WHERE fiscal_q = 4 AND metric = 'revenue'")
        conn.execute("DELETE FROM fin_issue")
        store.set_state(conn, "schema_version", "19")
        conn.commit()
        conn.close()
        again = self._connect()
        self.assertEqual(self._q4(again, "revenue"), [(None, 1)])
        self.assertEqual(self._q4(again, "op_income"), [(None, 1)])
        self.assertEqual(self._issues(again), [("20260310000002", 4, "q4_negative_revenue")])

    def test_the_schema_25_migration_empties_the_profit_of_a_restated_q4(self):
        conn = self._connect()
        fin.store_period(conn, SAMSUNG, 2025, "11014", "CFS",
                         _is_rows("50", "3", "2", "2", "20251114000001",
                                  add={"rev": "150", "op": "12", "ni": "6", "own": "5"}))
        fin.store_period(conn, SAMSUNG, 2025, "11011", "CFS", _is_rows("130", "10", "4", "4", "20260310000002"))
        # What schema 24 left: the revenue empty, the profit from the same pair kept.
        conn.execute("UPDATE fin_std SET value_q = -2 WHERE fiscal_q = 4 AND metric = 'op_income'")
        store.set_state(conn, "schema_version", "24")
        conn.commit()
        conn.close()
        again = self._connect()
        self.assertEqual(self._q4(again, "op_income"), [(None, 1)])
        self.assertEqual(self._q4(again, "revenue"), [(None, 1)])


if __name__ == "__main__":
    unittest.main()
