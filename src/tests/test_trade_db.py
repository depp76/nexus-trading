"""
tests/test_trade_db.py — SQLite CRUD, index, and batch upsert tests
Uses a temporary DB so the real portfolio.db is never touched.
"""
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import trade_db


class TempDBMixin:
    """Each test uses an isolated temporary DB.

    Also points _ASSET_JSON at a nonexistent path so
    _migrate_asset_records_json can't read the real project JSON file.
    """

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self._tmp.close()
        # Isolate DB path
        self._orig_db        = trade_db._DB_FILE
        self._orig_asset     = trade_db._ASSET_JSON
        trade_db._DB_FILE       = self._tmp.name
        trade_db._ASSET_JSON    = self._tmp.name + ".assets.json"     # does not exist
        trade_db.init_db()

    def tearDown(self):
        trade_db._DB_FILE        = self._orig_db
        trade_db._ASSET_JSON     = self._orig_asset
        os.unlink(self._tmp.name)
        for suffix in ("-wal", "-shm", ".assets.json"):
            if os.path.exists(self._tmp.name + suffix):
                os.unlink(self._tmp.name + suffix)


def _make_record(**kwargs) -> dict:
    base = {
        "company":     "Test Stock",
        "market":      "KOSPI",
        "ticker":      "005930",
        "buy_date":    "2024-01-10",
        "buy_price":   70000.0,
        "qty":         10.0,
        "buy_amount":  700000.0,
        "sell_date":   "",
        "sell_price":  0.0,
        "sell_qty":    0.0,
        "sell_amount": 0.0,
    }
    base.update(kwargs)
    return base


def _get_trade(orig_key: str) -> dict | None:
    """The stored trade with this key, None when there is none."""
    return next((t for t in trade_db.load_all_trades() if t["orig_key"] == orig_key), None)


class TestInitDb(TempDBMixin, unittest.TestCase):

    def test_table_exists(self):
        conn = sqlite3.connect(trade_db._DB_FILE)
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()]
        conn.close()
        self.assertIn("trades", tables)

    def test_index_buy_date_exists(self):
        conn = sqlite3.connect(trade_db._DB_FILE)
        indices = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        ).fetchall()]
        conn.close()
        self.assertIn("idx_trades_buy_date", indices)

    def test_index_sell_date_exists(self):
        conn = sqlite3.connect(trade_db._DB_FILE)
        indices = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        ).fetchall()]
        conn.close()
        self.assertIn("idx_trades_sell_date", indices)

    def test_init_db_idempotent(self):
        trade_db.init_db()
        self.test_table_exists()


class TestUpsertAndGet(TempDBMixin, unittest.TestCase):

    def test_insert_returns_key(self):
        key = trade_db.upsert_trade(_make_record())
        self.assertIsInstance(key, str)
        self.assertTrue(len(key) > 0)

    def test_insert_and_retrieve(self):
        rec = _make_record(company="Samsung Electronics", buy_date="2024-02-01", qty=5.0)
        key = trade_db.upsert_trade(rec)
        fetched = _get_trade(key)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["company"], "Samsung Electronics")
        self.assertEqual(fetched["buy_date"], "2024-02-01")
        self.assertAlmostEqual(fetched["qty"], 5.0)

    def test_update_on_conflict(self):
        key = trade_db.upsert_trade(_make_record())
        trade_db.upsert_trade(_make_record(orig_key=key, buy_price=80000.0))
        self.assertAlmostEqual(_get_trade(key)["buy_price"], 80000.0)

    def test_get_nonexistent_returns_none(self):
        self.assertIsNone(_get_trade("nonexistent_key_9999"))

    def test_orig_key_auto_generated(self):
        key = trade_db.upsert_trade(_make_record(company="Hyundai Motor", buy_date="2024-03-01", qty=3.0))
        self.assertIn("Hyundai Motor", key)
        self.assertIn("2024-03-01", key)

    def test_orig_key_collision_avoidance_on_new_insert(self):
        # When two records with the exact same natural parameters are inserted without orig_key,
        # the second record must not overwrite the first one.
        key1 = trade_db.upsert_trade(_make_record(company="Hyundai Motor", buy_date="2024-03-01", qty=3.0, buy_price=100000.0))
        key2 = trade_db.upsert_trade(_make_record(company="Hyundai Motor", buy_date="2024-03-01", qty=3.0, buy_price=150000.0))
        self.assertNotEqual(key1, key2)
        all_trades = trade_db.load_all_trades()
        self.assertEqual(len(all_trades), 2)
        rec1 = _get_trade(key1)
        rec2 = _get_trade(key2)
        self.assertAlmostEqual(rec1["buy_price"], 100000.0)
        self.assertAlmostEqual(rec2["buy_price"], 150000.0)

    def test_row_to_dict_has_runtime_fields(self):
        key = trade_db.upsert_trade(_make_record())
        fetched = _get_trade(key)
        for field in ("pl", "pl_pct", "days_held", "curr_price", "curr_pl"):
            self.assertIn(field, fetched)


class TestBatchUpsert(TempDBMixin, unittest.TestCase):

    def _make_batch(self, n):
        return [_make_record(company=f"Stock{i}", buy_date=f"2024-01-{i+1:02d}", qty=float(i+1)) for i in range(n)]

    def test_batch_insert_returns_keys(self):
        self.assertEqual(len(trade_db.upsert_trades(self._make_batch(5))), 5)

    def test_batch_all_rows_saved(self):
        trade_db.upsert_trades(self._make_batch(10))
        self.assertEqual(len(trade_db.load_all_trades()), 10)

    def test_batch_empty_list(self):
        self.assertEqual(trade_db.upsert_trades([]), [])

    def test_batch_idempotent(self):
        records = self._make_batch(3)
        trade_db.upsert_trades(records)
        trade_db.upsert_trades(records)
        self.assertEqual(len(trade_db.load_all_trades()), 3)

    def test_batch_update_existing(self):
        keys = trade_db.upsert_trades(self._make_batch(3))
        trade_db.upsert_trades([_make_record(orig_key=keys[0], buy_price=99999.0)])
        self.assertAlmostEqual(_get_trade(keys[0])["buy_price"], 99999.0)

    def test_batch_upsert_collision_avoidance(self):
        rec1 = _make_record(company="Same Stock", buy_date="2024-05-01", qty=10.0, buy_price=50000.0)
        rec2 = _make_record(company="Same Stock", buy_date="2024-05-01", qty=10.0, buy_price=52000.0)
        keys = trade_db.upsert_trades([rec1, rec2])
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1])
        all_trades = trade_db.load_all_trades()
        self.assertEqual(len(all_trades), 2)


class TestQueries(TempDBMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        trade_db.upsert_trade(_make_record(company="OpenA", buy_date="2024-01-01", qty=1.0))
        trade_db.upsert_trade(_make_record(company="OpenB", buy_date="2024-01-02", qty=2.0))
        trade_db.upsert_trade(_make_record(company="ClosedC", buy_date="2023-06-01", qty=3.0,
            sell_date="2024-01-15", sell_price=75000.0, sell_qty=3.0, sell_amount=225000.0))

    def test_load_all_trades_count(self):
        self.assertEqual(len(trade_db.load_all_trades()), 3)

    def test_load_all_trades_sorted(self):
        trades = trade_db.load_all_trades()
        dates = [t["buy_date"] for t in trades]
        self.assertEqual(dates, sorted(dates))

class TestDeleteTrade(TempDBMixin, unittest.TestCase):

    def test_delete_existing(self):
        key = trade_db.upsert_trade(_make_record())
        self.assertTrue(trade_db.delete_trade(key))
        self.assertIsNone(_get_trade(key))

    def test_delete_nonexistent(self):
        self.assertFalse(trade_db.delete_trade("nonexistent_key_xyz"))

    def test_delete_does_not_affect_others(self):
        k1 = trade_db.upsert_trade(_make_record(company="A", buy_date="2024-01-01", qty=1.0))
        k2 = trade_db.upsert_trade(_make_record(company="B", buy_date="2024-01-02", qty=2.0))
        trade_db.delete_trade(k1)
        self.assertIsNotNone(_get_trade(k2))


class TestDbPath(TempDBMixin, unittest.TestCase):

    def test_returns_string(self):
        self.assertIsInstance(trade_db.db_path(), str)

    def test_file_exists(self):
        self.assertTrue(os.path.exists(trade_db.db_path()))


class TestAssetRecords(TempDBMixin, unittest.TestCase):
    """asset_records replaces trading_record.json (review 2026-09-19 #5)."""

    def test_round_trip_sorted_by_date(self):
        self.assertEqual(trade_db.load_asset_records(), [])
        trade_db.save_asset_records([
            {"date": "2026-08-14", "total": 120_000_000.0, "manual": True},
            {"date": "2026-08-07", "total": 118_000_000.0, "manual": False},
        ])
        self.assertEqual(trade_db.load_asset_records(), [
            {"date": "2026-08-07", "total": 118_000_000.0, "manual": False},
            {"date": "2026-08-14", "total": 120_000_000.0, "manual": True},
        ])
        # Saving is a full replace: a dropped row disappears.
        trade_db.save_asset_records([{"date": "2026-08-14", "total": 121_000_000.0, "manual": True}])
        self.assertEqual([r["date"] for r in trade_db.load_asset_records()], ["2026-08-14"])

    def test_legacy_json_is_imported_once(self):
        import json
        with open(trade_db._ASSET_JSON, "w", encoding="utf-8") as f:
            json.dump([{"date": "2026-01-02", "total": 100.0, "manual": True},
                       {"date": "2026-01-09", "total": 101.0}], f)
        trade_db.init_db()
        self.assertEqual([r["date"] for r in trade_db.load_asset_records()], ["2026-01-02", "2026-01-09"])
        # The table is no longer empty, so a second init_db() does not re-apply the file.
        trade_db.save_asset_records([{"date": "2026-01-09", "total": 999.0, "manual": True}])
        trade_db.init_db()
        self.assertEqual(trade_db.load_asset_records(), [{"date": "2026-01-09", "total": 999.0, "manual": True}])

    def test_emptied_table_is_not_refilled_from_the_json(self):
        """review_codex.md #2: deleting every snapshot must stick."""
        import json
        with open(trade_db._ASSET_JSON, "w", encoding="utf-8") as f:
            json.dump([{"date": "2026-01-02", "total": 100.0}], f)
        trade_db.init_db()
        self.assertEqual(len(trade_db.load_asset_records()), 1)
        trade_db.save_asset_records([])
        trade_db.init_db()
        self.assertEqual(trade_db.load_asset_records(), [])

    def test_rows_from_before_the_migrations_table_count_as_migrated(self):
        import json
        trade_db.save_asset_records([{"date": "2026-01-09", "total": 5.0, "manual": True}])
        with open(trade_db._ASSET_JSON, "w", encoding="utf-8") as f:
            json.dump([{"date": "2026-01-02", "total": 100.0}], f)
        trade_db.init_db()
        trade_db.save_asset_records([])
        trade_db.init_db()
        self.assertEqual(trade_db.load_asset_records(), [])

    def test_non_finite_total_is_rejected_before_the_replace(self):
        trade_db.save_asset_records([{"date": "2026-01-09", "total": 5.0, "manual": True}])
        for bad in (float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                trade_db.save_asset_records([{"date": "2026-01-16", "total": bad, "manual": True}])
        self.assertEqual([r["date"] for r in trade_db.load_asset_records()], ["2026-01-09"])


class TestWriteValidation(TempDBMixin, unittest.TestCase):

    def test_failed_commit_leaves_no_key_and_retry_keeps_both_trades(self):
        """review_codex.md R3: a generated key reaches the record only after the commit."""
        failed = _make_record(buy_price=100.0)
        conn = trade_db._connect()
        spy = MagicMock(wraps=conn)
        spy.commit.side_effect = sqlite3.OperationalError("disk I/O error")
        with patch.object(trade_db, "_connect", return_value=spy):
            with self.assertRaises(sqlite3.OperationalError):
                trade_db.upsert_trade(failed)
        self.assertNotIn("orig_key", failed)
        spy.close.assert_called_once()                      # trade_db._open closes it on the error too (gemini.md #9)

        trade_db.upsert_trade(_make_record(buy_price=200.0))
        trade_db.upsert_trade(failed)
        trades = trade_db.load_all_trades()
        self.assertEqual(sorted(t["buy_price"] for t in trades), [100.0, 200.0])
        self.assertEqual(len({t["orig_key"] for t in trades}), 2)

    def test_not_null_violation_fails_instead_of_retrying_forever(self):
        """review_codex.md #7: only an orig_key collision is retried."""
        conn = trade_db._connect()
        spy = MagicMock(wraps=conn)
        try:
            tail = (None, "KOSPI", "005930", "2024-01-01", 1.0, 1.0, 1.0, "", 0.0, 0.0, 0.0, "t", "t")
            with self.assertRaises(sqlite3.IntegrityError):
                trade_db._insert_with_generated_key(spy, "k", tail)
            self.assertEqual(spy.execute.call_count, 1)
        finally:
            conn.close()

    def test_none_company_is_rejected(self):
        with self.assertRaises(ValueError):
            trade_db.upsert_trade(_make_record(company=None))
        self.assertEqual(trade_db.load_all_trades(), [])

    def test_non_finite_numbers_are_rejected(self):
        for field in ("buy_price", "qty", "buy_amount", "sell_price", "sell_qty", "sell_amount"):
            for bad in (float("inf"), float("-inf"), float("nan")):
                with self.assertRaises(ValueError, msg=f"{field}={bad}"):
                    trade_db.upsert_trades([_make_record(**{field: bad})])
        self.assertEqual(trade_db.load_all_trades(), [])

    def test_real_collision_still_gets_a_distinct_key(self):
        k1 = trade_db.upsert_trades([_make_record()])[0]
        k2 = trade_db.upsert_trades([_make_record()])[0]
        self.assertNotEqual(k1, k2)


class TestBackupTo(TempDBMixin, unittest.TestCase):
    """backup_to() (AutoBackupThread's DB path) must produce a standalone,
    consistent copy that includes rows still sitting in the WAL sidecar."""

    def test_backup_contains_every_committed_row(self):
        trade_db.upsert_trades([_make_record(ticker="005930"), _make_record(ticker="000660", buy_date="2024-02-01")])
        dest = self._tmp.name + ".backup.db"
        try:
            trade_db.backup_to(dest)
            conn = sqlite3.connect(dest)
            try:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                tickers = sorted(r[0] for r in conn.execute("SELECT ticker FROM trades"))
            finally:
                conn.close()
            self.assertEqual(tickers, ["000660", "005930"])
        finally:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(dest + suffix):
                    os.unlink(dest + suffix)

    @staticmethod
    def _tickers(path: str) -> list:
        conn = sqlite3.connect(path)
        try:
            return sorted(r[0] for r in conn.execute("SELECT ticker FROM trades"))
        finally:
            conn.close()

    def test_backup_includes_a_commit_that_is_only_in_the_wal(self):
        """While the app has the DB open, a commit stays in the -wal file (the
        main file gets it at a checkpoint). A copy of the main file misses it;
        the backup must not (test_behavior_review 2026-11-30 #2)."""
        holder = sqlite3.connect(trade_db._DB_FILE)          # the running app: the DB is never closed
        holder.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        holder.execute("SELECT COUNT(*) FROM trades").fetchall()
        trade_db.upsert_trades([_make_record(ticker="WALONLY")])     # committed; no checkpoint while `holder` lives
        plain_copy = self._tmp.name + ".plain.db"
        dest = self._tmp.name + ".backup.db"
        try:
            shutil.copyfile(trade_db._DB_FILE, plain_copy)
            self.assertEqual(self._tickers(plain_copy), [])          # the setup really left the row in the WAL
            trade_db.backup_to(dest)
            self.assertEqual(self._tickers(dest), ["WALONLY"])
            conn = sqlite3.connect(dest)
            try:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                conn.close()
        finally:
            holder.close()                                   # before tearDown deletes the DB file
            for path in (plain_copy, dest):
                for suffix in ("", "-wal", "-shm"):
                    if os.path.exists(path + suffix):
                        os.unlink(path + suffix)


if __name__ == "__main__":
    unittest.main()
