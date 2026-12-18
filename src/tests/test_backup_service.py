"""tests/test_backup_service.py — services/backup.py (roadmap 4-1 step 1, 2026-12-17):
the automatic backup as a Qt-free function (the desktop's AutoBackupThread calls it),
its once-a-day schedule and the web server's backup loop."""
import asyncio
import datetime as _dt
import os
import sqlite3
import threading
import unittest

from fastapi.testclient import TestClient

import services.backup as backup
import trade_db
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState


def _prepare(with_settings=True):
    """A portfolio.db with one trade and a settings file, in the test's own folder."""
    trade_db.init_db()
    trade_db.upsert_trade({"company": "A", "market": "KOSPI", "buy_date": "2026-01-02", "buy_price": 100.0,
                           "qty": 1.0, "buy_amount": 100.0})
    if with_settings:
        with open(backup.CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
            f.write('{"markets": ["KOSPI"]}')


def _archive() -> list:
    return sorted(os.listdir(backup.ARCHIVE_DIR)) if os.path.isdir(backup.ARCHIVE_DIR) else []


class TestRunBackup(unittest.TestCase):
    def test_nothing_to_back_up_makes_no_folder(self):
        self.assertIsNone(backup.run_backup())
        self.assertEqual(_archive(), [])

    def test_copies_the_database_and_the_settings(self):
        _prepare()
        got = backup.run_backup(_dt.datetime(2026, 12, 17, 9, 30, 5))
        self.assertEqual(os.path.basename(got.dest_dir), "auto_20261217_093005")
        self.assertEqual(got.rel_dest, os.path.join("archive", "auto_20261217_093005"))
        self.assertEqual(set(got.files), {"portfolio.db", "custom_settings.json"})
        self.assertEqual(_archive(), ["auto_20261217_093005"])          # no .tmp_auto_ folder left
        con = sqlite3.connect(os.path.join(got.dest_dir, "portfolio.db"))
        try:
            self.assertEqual(con.execute("SELECT company FROM trades").fetchall(), [("A",)])
        finally:
            con.close()
        with open(os.path.join(got.dest_dir, "custom_settings.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"markets": ["KOSPI"]}')

    def test_the_app_settings_file_is_in_the_copy(self):
        import app_settings
        _prepare(with_settings=False)
        app_settings.set_value("trading_history/deposit", "7,000")
        got = backup.run_backup(_dt.datetime(2026, 12, 17, 9, 30, 5))
        self.assertEqual(set(got.files), {"portfolio.db", "app_settings.json"})
        with open(os.path.join(got.dest_dir, "app_settings.json"), encoding="utf-8") as f:
            self.assertIn("7,000", f.read())

    def test_prunes_only_the_auto_folders(self):
        _prepare(with_settings=False)
        os.makedirs(os.path.join(backup.ARCHIVE_DIR, "backup_20260101_000000"))     # a manual copy
        os.makedirs(os.path.join(backup.ARCHIVE_DIR, "notes"))
        with open(os.path.join(backup.ARCHIVE_DIR, "auto_readme.txt"), "w") as f:  # a file, not a folder
            f.write("x")
        os.makedirs(os.path.join(backup.ARCHIVE_DIR, ".tmp_auto_20261101_000000"))  # an unfinished run
        for day in range(1, 10):
            backup.run_backup(_dt.datetime(2026, 12, day, 0, 0, 0), keep=3)
        self.assertEqual(_archive(), ["auto_20261207_000000", "auto_20261208_000000", "auto_20261209_000000",
                                      "auto_readme.txt", "backup_20260101_000000", "notes"])

    def test_a_failed_copy_leaves_no_auto_folder(self):
        _prepare()

        def boom(_dest):
            raise sqlite3.OperationalError("disk I/O error")
        original, trade_db.backup_to = trade_db.backup_to, boom
        try:
            with self.assertRaises(sqlite3.OperationalError):
                backup.run_backup(_dt.datetime(2026, 12, 17, 0, 0, 0))
        finally:
            trade_db.backup_to = original
        self.assertEqual([d for d in _archive() if d.startswith("auto_")], [])
        backup.run_backup(_dt.datetime(2026, 12, 17, 0, 1, 0))         # ... and the next run clears the rest
        self.assertEqual(_archive(), ["auto_20261217_000100"])

    def test_the_desktop_thread_calls_the_service(self):
        from threads.fetch_threads import AutoBackupThread
        _prepare()
        heard = []
        thread = AutoBackupThread()
        thread.backup_done.connect(heard.append)
        thread.run()                                                   # in this thread: no event loop needed
        self.assertEqual(len(_archive()), 1)
        self.assertEqual(len(heard), 1)
        self.assertIn(os.path.join("archive", _archive()[0]), heard[0])
        self.assertTrue(heard[0].startswith("자동 백업 완료"))


def _at(day, hour, minute, second=0):
    return _dt.datetime(2026, 12, day, hour, minute, second)


class TestDailyBackup(unittest.TestCase):
    """User decision 2026-12-17: once a day at 04:30; at the start only when the newest
    backup is older than 24 hours (or there is none); the last 7 kept."""

    def _daily(self, calls):
        return backup.DailyBackup(backup=lambda now, keep: calls.append((now, keep)))

    def _started(self, calls, last, now):
        """A schedule whose start (at `now`) found the newest backup made at `last`."""
        if last is not None:
            os.makedirs(os.path.join(backup.ARCHIVE_DIR, last.strftime("auto_%Y%m%d_%H%M%S")))
        daily = self._daily(calls)
        return daily, daily.due(now)

    def test_the_time_and_the_kept_count(self):
        self.assertEqual(backup.BACKUP_TIME, _dt.time(4, 30))
        self.assertEqual(backup.START_MAX_AGE, _dt.timedelta(hours=24))
        self.assertEqual(backup.DailyBackup().keep, 7)

    def test_start_without_any_backup_makes_one(self):
        calls = []
        daily, due = self._started(calls, None, _at(17, 1, 0))
        self.assertTrue(due)
        daily.run(_at(17, 1, 0))
        self.assertEqual(calls, [(_at(17, 1, 0), 7)])
        self.assertFalse(daily.due(_at(17, 1, 1)))

    def test_start_with_a_recent_backup_makes_none(self):
        for last, now in ((_at(17, 4, 30), _at(17, 10, 0)),            # today's, a restart later in the day
                          (_at(16, 4, 30, 1), _at(17, 4, 29)),         # yesterday's, 23 h 59 min old
                          (_at(17, 9, 59), _at(17, 10, 0))):           # a minute old: a crash loop
            with self.subTest(last=last, now=now):
                import shutil
                shutil.rmtree(backup.ARCHIVE_DIR, ignore_errors=True)
                _daily, due = self._started([], last, now)
                self.assertFalse(due)

    def test_start_with_a_backup_older_than_a_day_makes_one(self):
        calls = []
        daily, due = self._started(calls, _at(15, 4, 30), _at(17, 2, 0))
        self.assertTrue(due)                                           # 45.5 h old, before today's 04:30
        daily.run(_at(17, 2, 0))
        self.assertFalse(daily.due(_at(17, 2, 1)))
        self.assertFalse(daily.due(_at(17, 4, 29, 59)))
        self.assertTrue(daily.due(_at(17, 4, 30)))                     # ... and the morning's is still made

    def test_before_the_time_nothing_then_once_a_day(self):
        calls = []
        daily, due = self._started(calls, _at(16, 4, 30), _at(16, 20, 0))
        self.assertFalse(due)
        now = _at(16, 20, 0)
        while now < _at(19, 12, 0):                                    # every minute tick for three days
            if daily.due(now):
                daily.run(now)
            now += _dt.timedelta(minutes=1)
        self.assertEqual([t for t, _keep in calls], [_at(17, 4, 30), _at(18, 4, 30), _at(19, 4, 30)])

    def test_a_server_that_was_down_at_the_time_makes_it_when_it_is_back(self):
        calls = []
        daily, due = self._started(calls, _at(16, 4, 30, 2), _at(17, 5, 0))    # 24.5 h old
        self.assertTrue(due)
        daily.run(_at(17, 5, 0))
        self.assertFalse(daily.due(_at(17, 5, 1)))
        # 23 h old at a start after today's 04:30: the start rule says no, the day's rule yes.
        import shutil
        shutil.rmtree(backup.ARCHIVE_DIR)
        _daily, due = self._started([], _at(16, 12, 0), _at(17, 11, 0))
        self.assertTrue(due)

    def test_a_folder_named_by_hand_is_no_time(self):
        os.makedirs(os.path.join(backup.ARCHIVE_DIR, "auto_before_import"))
        self.assertIsNone(backup.last_backup_time())
        os.makedirs(os.path.join(backup.ARCHIVE_DIR, "auto_20261216_235900"))
        self.assertEqual(backup.last_backup_time(), _at(16, 23, 59))

    def test_a_failure_is_logged_and_waits_for_the_next_morning(self):
        def boom(now, keep):
            raise OSError("disk full")
        daily = backup.DailyBackup(backup=boom)
        self.assertTrue(daily.due(_at(17, 4, 30)))
        with self.assertLogs("services.backup", level="WARNING") as logs:
            self.assertIsNone(daily.run(_at(17, 4, 30)))
        self.assertIn("Auto-backup failed", logs.output[0])
        self.assertFalse(daily.due(_at(17, 4, 31)))
        self.assertFalse(daily.due(_at(18, 4, 29)))
        self.assertTrue(daily.due(_at(18, 4, 30)))

    def test_the_real_backup_keeps_the_last_seven(self):
        _prepare(with_settings=False)
        daily = backup.DailyBackup()
        for day in range(1, 11):
            self.assertTrue(daily.due(_at(day, 4, 30)))
            daily.run(_at(day, 4, 30))
        self.assertEqual(_archive(), [f"auto_202612{day:02d}_043000" for day in range(4, 11)])


def _make_dart_db(rows=50):
    """A small dart.db at the test's path, with something in it."""
    import paths
    con = sqlite3.connect(paths.DART_DB_FILE)
    try:
        con.execute("CREATE TABLE fin_std (code TEXT, v REAL)")
        con.executemany("INSERT INTO fin_std VALUES (?, ?)", [(f"{i:06d}", i * 1.5) for i in range(rows)])
        con.commit()
    finally:
        con.close()


class TestDartBackup(unittest.TestCase):
    """The weekly compressed dart.db copy (user decision 2026-12-18)."""

    def test_no_dart_db_is_neither_due_nor_written(self):
        now = _dt.datetime(2026, 12, 20, 4, 30)
        self.assertFalse(backup.dart_backup_due(now))
        self.assertIsNone(backup.run_dart_backup(now))
        self.assertEqual(_archive(), [])

    def test_writes_a_gzip_that_opens_as_the_same_database(self):
        import gzip
        _make_dart_db()
        dest = backup.run_dart_backup(_dt.datetime(2026, 12, 20, 4, 30, 1))
        self.assertEqual(_archive(), ["dart_20261220_043001.db.gz"])     # no .tmp_dart_ file left
        restored = os.path.join(os.path.dirname(backup.ARCHIVE_DIR), "restored.db")
        with gzip.open(dest, "rb") as fin, open(restored, "wb") as fout:
            fout.write(fin.read())
        con = sqlite3.connect(restored)
        try:
            self.assertEqual(con.execute("SELECT COUNT(*), SUM(v) FROM fin_std").fetchone(),
                             (50, sum(i * 1.5 for i in range(50))))
        finally:
            con.close()

    def test_due_once_a_week(self):
        _make_dart_db()
        first = _dt.datetime(2026, 12, 20, 4, 30, 3)
        self.assertTrue(backup.dart_backup_due(first))                  # none yet
        backup.run_dart_backup(first)
        self.assertFalse(backup.dart_backup_due(first + _dt.timedelta(days=6)))
        # the 04:30 tick a week later is due though the last one ran seconds after its 04:30
        self.assertTrue(backup.dart_backup_due(_dt.datetime(2026, 12, 27, 4, 30)))

    def test_keeps_the_newest_four_and_never_touches_the_daily_folders(self):
        _prepare()
        backup.run_backup(_dt.datetime(2026, 12, 1, 4, 30))
        _make_dart_db(rows=3)
        for week in range(6):
            backup.run_dart_backup(_dt.datetime(2026, 11, 1, 4, 30) + _dt.timedelta(weeks=week))
        with open(os.path.join(backup.ARCHIVE_DIR, ".tmp_dart_20261101_000000.db"), "wb") as f:
            f.write(b"torn")                                             # a run that was killed
        backup.prune_dart_backups()
        self.assertEqual(_archive(), ["auto_20261201_043000", "dart_20261115_043000.db.gz",
                                      "dart_20261122_043000.db.gz", "dart_20261129_043000.db.gz",
                                      "dart_20261206_043000.db.gz"])

    def test_daily_run_asks_for_it_and_a_dart_failure_keeps_the_daily_result(self):
        calls = []

        def broken(now):
            calls.append(now)
            raise sqlite3.DatabaseError("disk image is malformed")

        sched = backup.DailyBackup(backup=lambda now, keep: "daily", dart_backup=broken, dart_due=lambda now: True)
        now = _dt.datetime(2026, 12, 20, 4, 30)
        with self.assertLogs("services.backup", level="WARNING"):
            self.assertEqual(sched.run(now), "daily")
        self.assertEqual(calls, [now])

    def test_daily_run_skips_it_when_not_due(self):
        calls = []
        sched = backup.DailyBackup(backup=lambda now, keep: "daily", dart_backup=calls.append,
                                   dart_due=lambda now: False)
        self.assertEqual(sched.run(_dt.datetime(2026, 12, 21, 4, 30)), "daily")
        self.assertEqual(calls, [])


class _Blocking(backup.DailyBackup):
    """A schedule whose backup waits until the test lets it go."""
    def __init__(self):
        self.started, self.release, self.done = threading.Event(), threading.Event(), threading.Event()
        super().__init__(backup=self._wait)

    def _wait(self, now, keep):
        self.started.set()
        self.release.wait(10)
        self.done.set()


def _state():
    state = UniverseState(("KOSPI",))
    state.full_load = lambda: False            # no network: the minute loop has nothing to do
    state.tick = lambda: False
    state.refresh_index_members = lambda: False
    return state


class TestServerBackupLoop(unittest.TestCase):
    def test_the_start_runs_the_backup_without_blocking_the_server(self):
        daily = _Blocking()
        app = create_app(_state(), Auth(password="pw", secret="s"), start_loop=True, backup=daily)
        try:
            with TestClient(app) as client:
                self.assertTrue(daily.started.wait(5))                 # the start asked for it
                self.assertFalse(daily.done.is_set())                  # ... and it is still copying
                self.assertEqual(client.get("/api/health").status_code, 200)       # the server answers meanwhile
                daily.release.set()
                self.assertTrue(daily.done.wait(5))
        finally:
            daily.release.set()

    def test_no_loop_no_backup(self):
        daily = _Blocking()
        daily.release.set()
        with TestClient(create_app(_state(), Auth(password="pw", secret="s"), start_loop=False, backup=daily)):
            pass
        self.assertFalse(daily.started.is_set())

    def test_the_loop_follows_the_clock_and_ends_with_the_app(self):
        """One backup at the start (none on disk), the next at 04:30, no third; the
        cancelled task is awaited when the app stops (what SIGTERM does through uvicorn)."""
        # The loop's readings in order: the start's check, the one after its copy (10 ms to
        # the minute), then 04:30 -- scripted, so nothing depends on the test's timing.
        late, morning = _dt.datetime(2026, 12, 17, 4, 29, 59, 990000), _dt.datetime(2026, 12, 17, 4, 30, 0)
        readings = [late, late]
        ran = []
        daily = backup.DailyBackup(backup=lambda now, keep: ran.append(now))

        def clock():
            return readings.pop(0) if readings else morning
        app = create_app(_state(), Auth(password="pw", secret="s"), start_loop=True, backup=daily, clock=clock)

        async def run():
            async with app.router.lifespan_context(app):
                task = app.state.backup_task
                for _ in range(500):
                    if len(ran) == 2:
                        break
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)                              # no third one
                self.assertFalse(task.done())
            return task.done(), app.state.loop_task.done()
        self.assertEqual(asyncio.run(run()), (True, True))
        self.assertEqual(ran, [late, morning])


if __name__ == "__main__":
    unittest.main()
