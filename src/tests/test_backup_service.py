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


class TestDailyBackup(unittest.TestCase):
    def test_once_a_day_with_a_fake_clock(self):
        calls = []
        daily = backup.DailyBackup(keep=5, backup=lambda now, keep: calls.append((now, keep)))
        t = _dt.datetime(2026, 12, 17, 8, 0, 0)
        self.assertTrue(daily.due(t))                                  # the start: no backup yet
        daily.run(t)
        self.assertEqual(calls, [(t, 5)])
        for minute in (1, 2, 900):
            self.assertFalse(daily.due(t + _dt.timedelta(minutes=minute)))
        midnight = _dt.datetime(2026, 12, 18, 0, 0, 0)
        self.assertFalse(daily.due(midnight - _dt.timedelta(seconds=1)))
        self.assertTrue(daily.due(midnight))                           # the first tick of the new day
        daily.run(midnight)
        self.assertFalse(daily.due(midnight + _dt.timedelta(minutes=1)))
        self.assertEqual(len(calls), 2)

    def test_a_restart_on_a_day_with_a_backup_makes_no_other(self):
        _prepare()
        backup.run_backup(_dt.datetime(2026, 12, 17, 0, 0, 0))
        restarted = backup.DailyBackup()                               # a new process the same day
        self.assertFalse(restarted.due(_dt.datetime(2026, 12, 17, 13, 0, 0)))
        self.assertTrue(restarted.due(_dt.datetime(2026, 12, 18, 0, 0, 0)))

    def test_a_folder_named_by_hand_is_not_a_day(self):
        os.makedirs(os.path.join(backup.ARCHIVE_DIR, "auto_before_import"))
        self.assertIsNone(backup.last_backup_day())
        os.makedirs(os.path.join(backup.ARCHIVE_DIR, "auto_20261216_235900"))
        self.assertEqual(backup.last_backup_day(), _dt.date(2026, 12, 16))

    def test_a_failure_is_logged_and_waits_for_the_next_day(self):
        def boom(now, keep):
            raise OSError("disk full")
        daily = backup.DailyBackup(backup=boom)
        t = _dt.datetime(2026, 12, 17, 8, 0, 0)
        with self.assertLogs("services.backup", level="WARNING") as logs:
            self.assertIsNone(daily.run(t))
        self.assertIn("Auto-backup failed", logs.output[0])
        self.assertFalse(daily.due(t + _dt.timedelta(minutes=1)))
        self.assertTrue(daily.due(t + _dt.timedelta(days=1)))

    def test_the_server_keeps_more_days_than_the_desktop(self):
        _prepare(with_settings=False)
        daily = backup.DailyBackup()
        for day in range(1, 10):
            daily.run(_dt.datetime(2026, 12, day, 0, 0, 0))
        self.assertEqual(len(_archive()), 9)                           # the desktop's 7 would have pruned two
        self.assertGreater(backup.SERVER_BACKUP_MAX_KEEP, backup.AUTO_BACKUP_MAX_KEEP)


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
        """One backup at the start, none in the same day, one after midnight; the
        cancelled task is awaited when the app stops (what SIGTERM does through uvicorn)."""
        # The loop's readings in order: the start's check, the one after its copy (10 ms to
        # the minute), then the new day's -- scripted, so nothing depends on the test's timing.
        late, midnight = _dt.datetime(2026, 12, 17, 23, 59, 59, 990000), _dt.datetime(2026, 12, 18, 0, 0, 0)
        readings = [late, late]
        ran = []
        daily = backup.DailyBackup(backup=lambda now, keep: ran.append(now))

        def clock():
            return readings.pop(0) if readings else midnight
        app = create_app(_state(), Auth(password="pw", secret="s"), start_loop=True, backup=daily, clock=clock)

        async def run():
            async with app.router.lifespan_context(app):
                task = app.state.backup_task
                for _ in range(500):
                    if len(ran) == 2:
                        break
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)                              # no third one in the same day
                self.assertFalse(task.done())
            return task.done(), app.state.loop_task.done()
        self.assertEqual(asyncio.run(run()), (True, True))
        self.assertEqual([t.date() for t in ran], [_dt.date(2026, 12, 17), _dt.date(2026, 12, 18)])


if __name__ == "__main__":
    unittest.main()
