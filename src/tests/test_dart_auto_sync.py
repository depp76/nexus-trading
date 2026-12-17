"""DART collection at app start (docs/dart_db_plan_2026-11-26.md 8 and 11;
docs/ui.md 8.33): the once-a-day rule, the collection status read, the
DartSyncThread signals and cancel, DartAutoSync's start condition and label,
and the main window stopping a running collection within 2 s when it closes."""
import pytest
import datetime as dt
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from PyQt6.QtCore import QCoreApplication
from PyQt6.QtWidgets import QApplication

from data.dart.migrations import connect
from data.dart.sync import SyncResult, collection_status, is_due, is_initial_load
from ui.colors import DANGER, WARN
from ui.dart_sync_thread import DartAutoSync, DartSyncThread
from tests.subprocess_isolation import child_env

_APP = QApplication.instance() or QApplication([])
_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = dt.timezone(dt.timedelta(hours=9))


def _pump(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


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


class TestThread(unittest.TestCase):
    def _thread(self, runner, due=True, at_start=True):
        t = DartSyncThread(at_start, runner=runner, status_reader=lambda: dict(_INFO), due=lambda *a: due)
        got = {"started": [], "progress": [], "done": []}
        t.started_info.connect(lambda i: got["started"].append(i))
        t.progress.connect(lambda *a: got["progress"].append(a))
        t.sync_done.connect(lambda o: got["done"].append(o))
        self.addCleanup(t.wait, 3000)
        return t, got

    def test_start_then_done_signals(self):
        def runner(mode, trigger, cancel, on_progress):
            self.assertEqual((mode, trigger), ("auto", "app"))
            on_progress(1, 2, "financials 005930 2025 11013")
            return SyncResult("done", "r", calls=4, filings_added=2)
        t, got = self._thread(runner)
        t.start()
        self.assertTrue(_pump(lambda: got["done"]))
        self.assertEqual(len(got["started"]), 1)
        self.assertEqual(got["progress"], [(1, 2, "financials 005930 2025 11013")])
        self.assertEqual(got["done"][0]["status"], "done")

    def test_not_due_skips_the_run(self):
        calls = []
        t, got = self._thread(lambda *a, **k: calls.append(1), due=False)
        t.start()
        self.assertTrue(_pump(lambda: got["done"]))
        self.assertEqual((got["done"][0]["status"], calls, got["started"]), ("not_due", [], []))

    def test_runner_exception_is_failed(self):
        def runner(*a, **k):
            raise RuntimeError("boom")
        t, got = self._thread(runner)
        t.start()
        self.assertTrue(_pump(lambda: got["done"]))
        self.assertEqual(got["done"][0]["status"], "failed")
        self.assertIn("boom", got["done"][0]["error"])

    def test_cancel_stops_quickly(self):
        def runner(mode, trigger, cancel, on_progress):
            while not cancel.is_set():
                time.sleep(0.01)
            return SyncResult("partial", "r", error="cancelled")
        t, got = self._thread(runner)
        t.start()
        self.assertTrue(_pump(lambda: got["started"]))
        t0 = time.monotonic()
        t.cancel()
        self.assertTrue(t.wait(2000))
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertTrue(_pump(lambda: got["done"]))
        self.assertEqual(got["done"][0]["status"], "partial")


class _FakeThread(DartSyncThread):
    runs: list = []

    def __init__(self, at_start):
        super().__init__(at_start, runner=self._run, status_reader=lambda: dict(self.info), due=lambda *a: True)

    info = dict(_INFO)
    result = SyncResult("done", "r", calls=7, filings_added=12)

    def _run(self, mode, trigger, cancel, on_progress):
        _FakeThread.runs.append(self.at_start)
        on_progress(10, 40, "financials x")
        return self.result


@pytest.mark.ui
class TestAutoSync(unittest.TestCase):
    def setUp(self):
        _FakeThread.runs = []
        _FakeThread.info = dict(_INFO)
        _FakeThread.result = SyncResult("done", "r", calls=7, filings_added=12)

    def _sync(self, **kw):
        s = DartAutoSync(thread_factory=_FakeThread, start_delay_ms=50, check_interval_ms=60_000, **kw)
        self.addCleanup(lambda: [t.wait(3000) for t in s.threads()])
        msgs = []
        s.status_message.connect(msgs.append)
        return s, msgs

    def test_waits_for_both_universe_and_delay(self):
        s, _ = self._sync()
        s.arm(universe_ready=False)
        _pump(lambda: False, 0.3)                       # delay passed, Universe not refreshed
        self.assertEqual(_FakeThread.runs, [])
        s.on_universe_refreshed("09:00")
        self.assertTrue(_pump(lambda: _FakeThread.runs and not s.is_running()))
        self.assertEqual(_FakeThread.runs, [True])

    def test_universe_first_then_delay(self):
        s, _ = self._sync()
        s.arm(universe_ready=False)
        s.on_universe_refreshed()
        self.assertEqual(_FakeThread.runs, [])          # 10 s (here 50 ms) not over yet
        self.assertTrue(_pump(lambda: _FakeThread.runs))

    def test_done_label_and_status_message(self):
        s, msgs = self._sync()
        s.arm(universe_ready=True)
        self.assertTrue(_pump(lambda: _FakeThread.runs and s.label.text().startswith("DART 11-26")))
        self.assertEqual(s.label.text(), "DART 11-26 19:42")
        self.assertIn("새 공시 12건", s.label.toolTip())
        self.assertIn("18,000", s.label.toolTip())
        self.assertEqual(msgs, ["DART 새 공시 12건 반영"])

    def test_progress_labels(self):
        s, _ = self._sync()
        s._on_started(dict(_INFO, periods_pending=0))
        s._on_progress(1234, 2000, "financials a")
        self.assertEqual(s.label.text(), "DART 수집 중 1,234건")
        s._on_started(dict(_INFO, list_done=True, periods_total=10_000, periods_pending=6_000))
        self.assertEqual(s.label.text(), "DART 초기 수집 40%")
        s._on_progress(1_700, 6_000, "financials a")       # 4,300 left of 10,000
        self.assertEqual(s.label.text(), "DART 초기 수집 57%")
        s._on_progress(3, 9, "filing list 2025-01-01..2025-03-31")
        self.assertEqual(s.label.text(), "DART 초기 수집 57%")

    def test_initial_percentage_on_the_first_run_and_through_the_daily_phase(self):
        """review_agy M3: the status read at start is empty on the very first
        run, and the daily phase (a handful of periods) must not move the figure."""
        s, _ = self._sync()
        s._on_started({"list_done": False, "periods_total": 0, "periods_pending": 0})
        self.assertEqual(s.label.text(), "DART 초기 수집 0%")
        s._on_progress(15_000, 60_000, "financials 005930 2021 11013")
        self.assertEqual(s.label.text(), "DART 초기 수집 25%")           # was stuck at 0%
        s._on_started(dict(_INFO, periods_total=60_000, periods_pending=40_000))
        self.assertEqual(s.label.text(), "DART 초기 수집 33%")
        s._on_progress(4, 5, "new financials 005930 2026 11014")
        self.assertEqual(s.label.text(), "DART 초기 수집 33%")           # was 99%
        s._on_progress(10_000, 40_000, "financials 000660 2021 11013")
        self.assertEqual(s.label.text(), "DART 초기 수집 50%")

    def test_daily_phase_counts_when_not_initial(self):
        s, _ = self._sync()
        s._on_started(dict(_INFO, periods_pending=3))
        s._on_progress(2, 3, "new financials 005930 2026 11014")
        self.assertEqual(s.label.text(), "DART 수집 중 2건")

    def test_state_is_carried_over_a_language_switch(self):
        """review_agy L1: the new window shows the last outcome at once and
        does not post the status-bar message again."""
        old, _ = self._sync()
        old._on_done({"status": "done", "info": dict(_INFO), "result": SyncResult("done", "r", 7, 12)})
        new, msgs = self._sync()
        new.import_state(old.export_state())
        self.assertEqual(new.label.text(), "DART 11-26 19:42")
        self.assertIn("새 공시 12건", new.label.toolTip())
        self.assertEqual(msgs, [])
        new.import_state(None)                               # nothing to carry over: unchanged
        self.assertEqual(new.label.text(), "DART 11-26 19:42")

    def test_partial_failed_no_key_labels(self):
        s, msgs = self._sync()
        s._on_done({"status": "partial", "error": "cancelled", "info": _INFO})
        self.assertEqual(s.label.text(), "DART 일부 수집")
        self.assertIn(WARN, s.label.styleSheet())
        s._on_done({"status": "failed", "error": "HTTPError: 500\nmore", "info": _INFO})
        self.assertEqual((s.label.text(), s.label.toolTip()), ("DART 실패", "HTTPError: 500"))
        self.assertIn(DANGER, s.label.styleSheet())
        s._on_done({"status": "no_key", "info": _INFO})
        self.assertEqual(s.label.text(), "DART 키 없음")
        self.assertIn("DART_API_KEY", s.label.toolTip())
        self.assertEqual(msgs, [])

    def test_not_due_shows_the_newest_run_of_any_runner(self):
        s, msgs = self._sync()
        cli = dict(_INFO, last_run_status="partial", last_trigger="cli", last_error="daily limit")
        s._on_done({"status": "not_due", "info": cli})
        self.assertEqual(s.label.text(), "DART 일부 수집")
        self.assertIn("실행: CLI", s.label.toolTip())
        sched = dict(_INFO, last_run_status="done", last_trigger="scheduler")
        s._on_done({"status": "not_due", "info": sched})
        self.assertEqual(s.label.text(), "DART 11-26 19:42")
        self.assertIn("실행: 스케줄러", s.label.toolTip())
        self.assertEqual(msgs, [])                  # only the app's own runs post a status-bar message

    def test_skip_retries_after_a_while(self):
        s = DartAutoSync(thread_factory=_FakeThread, start_delay_ms=10, check_interval_ms=60_000, retry_ms=50)
        self.addCleanup(lambda: [t.wait(3000) for t in s.threads()])
        s._started_once = True
        s._on_done({"status": "skipped", "info": {}})
        self.assertEqual(s.label.text(), "DART 대기")
        self.assertTrue(_pump(lambda: _FakeThread.runs == [True]))

    def test_disabled_never_runs(self):
        s, _ = self._sync(enabled=False)
        s.arm(universe_ready=True)
        _pump(lambda: False, 0.3)
        self.assertEqual(_FakeThread.runs, [])
        self.assertTrue(s.label.isHidden())

    def test_check_timer_runs_with_at_start_false_and_stop_ends_it(self):
        _FakeThread.result = SyncResult("done", "r", calls=7)     # nothing got: no continuation run
        s = DartAutoSync(thread_factory=_FakeThread, start_delay_ms=10, check_interval_ms=100)
        self.addCleanup(lambda: [t.wait(3000) for t in s.threads()])
        s.arm(universe_ready=True)
        self.assertTrue(_pump(lambda: len(_FakeThread.runs) >= 2, 3.0))
        self.assertEqual(_FakeThread.runs[:2], [True, False])
        s.stop()
        _pump(lambda: not s.is_running())
        n = len(_FakeThread.runs)
        _pump(lambda: False, 0.4)
        self.assertEqual(len(_FakeThread.runs), n)


_CLOSE_SCRIPT = textwrap.dedent(r'''
    import os, sys, time
    tmp = sys.argv[1]
    sys.path.insert(0, sys.argv[2])
    # QSettings(org, app) ignores setDefaultFormat and goes to the registry: the class
    # itself is swapped, with the paths and the secrets (reviews/gemini.md 2026-12-01 P0).
    from tests.subprocess_isolation import isolate, isolation_flag
    isolate(tmp)
    import paths, trade_db
    paths.UNIVERSE_CACHE_FILE = os.path.join(tmp, "universe_cache.json")
    paths.CUSTOM_SETTINGS_FILE = os.path.join(tmp, "custom_settings.json")
    paths.DART_DB_FILE = os.path.join(tmp, "dart.db")
    paths.DART_CACHE_DIR = os.path.join(tmp, "dart")
    trade_db._DB_FILE = os.path.join(tmp, "portfolio.db")
    trade_db._ASSET_JSON = os.path.join(tmp, "trading_record.json")     # the name init_db() reads
    import data.dart.sync as ds
    from data.dart.sync import SyncResult
    state = {"started": False}

    def fake_run(mode, trigger, cancel=None, on_progress=None, **kw):
        state["started"] = True
        while not cancel.is_set():          # a long collection: one report every 0.2 s
            time.sleep(0.2)
            on_progress(1, 100, "financials x")
        return SyncResult("partial", "r", error="cancelled")
    ds.run_sync = fake_run
    ds.collection_status = lambda *a, **k: {"list_done": True, "periods_pending": 0}
    ds.is_due = lambda *a, **k: True
    import ui.dart_sync_thread as dst
    dst.START_DELAY_MS = 0
    import main
    # No other worker may reach the network: the tabs' own threads (asset metrics
    # -> Yahoo FX, prices, ...) would make the 2 s shutdown wait depend on the
    # connection (review_agy tests #2). Only the DART thread really runs.
    from PyQt6.QtCore import QThread
    for _name, _mod in list(sys.modules.items()):
        if _name.startswith("threads."):
            for _cls in vars(_mod).values():
                if isinstance(_cls, type) and issubclass(_cls, QThread) and _cls is not QThread:
                    _cls.run = lambda self: None
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    w = main.MainWindow(initial_refresh=False, run_backup=False)
    w.global_auto_timer.stop()
    w.dart_sync._delay_timer.setInterval(0)
    w.show()
    end = time.monotonic() + 10
    while time.monotonic() < end and not (state["started"] and w.dart_sync.is_running()):
        app.processEvents(); time.sleep(0.01)
    print(isolation_flag(tmp))
    print("RUNNING", w.dart_sync.is_running())
    t = w.dart_sync.thread
    t0 = time.monotonic()
    w.close()
    print("CLOSE_FAST", (time.monotonic() - t0) < 2.0)
    print("STOPPED", not t.isRunning())
    sys.stdout.flush()
    os._exit(0)
''')


class TestMainWindowClose(unittest.TestCase):
    def test_closing_the_window_stops_collection_within_2s(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = child_env(tmp)
            proc = subprocess.run([sys.executable, "-c", _CLOSE_SCRIPT, tmp, _SRC], cwd=_SRC, env=env,
                                  capture_output=True, text=True, encoding="utf-8", timeout=120)
        for flag in ("ISOLATED", "RUNNING", "CLOSE_FAST", "STOPPED"):
            self.assertIn(f"{flag} True", proc.stdout,
                          f"{flag} failed\n--- stdout\n{proc.stdout}\n--- stderr\n{proc.stderr[-3000:]}")


if __name__ == "__main__":
    unittest.main()


class TestContinuousCollection(unittest.TestCase):
    """User direction 2026-11-26: keep collecting while the app is open; stop
    at the daily limit with a status-bar line and resume after midnight KST."""

    def setUp(self):
        _FakeThread.runs = []
        _FakeThread.info = dict(_INFO)

    def _sync(self, **kw):
        kw.setdefault("continue_ms", 30)
        s = DartAutoSync(thread_factory=_FakeThread, start_delay_ms=10, check_interval_ms=60_000, **kw)
        self.addCleanup(s.stop)
        self.addCleanup(lambda: [t.wait(3000) for t in s.threads()])
        return s

    @pytest.mark.ui
    def test_a_run_that_got_something_is_followed_by_another(self):
        results = [SyncResult("done", "r", periods_fetched=40), SyncResult("done", "r", segments_done=3),
                   SyncResult("done", "r")]
        _FakeThread.result = property(lambda self: results[min(len(_FakeThread.runs), len(results)) - 1])
        try:
            s = self._sync()
            s.arm(universe_ready=True)
            self.assertTrue(_pump(lambda: len(_FakeThread.runs) >= 3 and not s.is_running(), 3.0))
            _pump(lambda: False, 0.2)
            self.assertEqual(_FakeThread.runs, [True, False, False])          # the third got nothing: stops
            self.assertFalse(s._continue_timer.isActive())
        finally:
            _FakeThread.result = SyncResult("done", "r", calls=7, filings_added=12)

    @pytest.mark.ui
    def test_spent_limit_shows_the_status_bar_line_and_waits_for_midnight(self):
        s = self._sync(reset_ms=lambda: 200)
        s._on_done({"status": "partial", "error": "daily limit of 19000 calls reached (2026-11-26 KST)",
                    "info": dict(_INFO, calls_today=19_000, calls_left=0),
                    "result": SyncResult("partial", "r", periods_fetched=900)})
        self.assertEqual(s.label.text(), "DART 한도 소진")
        self.assertFalse(s.limit_label.isHidden())
        self.assertIn("19,000건", s.limit_label.text())
        self.assertIn("자정", s.limit_label.text())
        self.assertTrue(s._reset_timer.isActive())
        self.assertFalse(s._continue_timer.isActive())                     # no retry before midnight
        s._on_check_timer()
        self.assertEqual(_FakeThread.runs, [])                              # the 30-min check waits too
        _FakeThread.result = SyncResult("done", "r")
        try:
            self.assertTrue(_pump(lambda: _FakeThread.runs == [False] and not s.is_running(), 3.0))
            self.assertTrue(_pump(lambda: s.limit_label.isHidden(), 2.0))  # cleared when the new day's run starts
        finally:
            _FakeThread.result = SyncResult("done", "r", calls=7, filings_added=12)

    def test_no_calls_left_at_start_does_not_run(self):
        calls = []
        t = DartSyncThread(True, runner=lambda *a, **k: calls.append(1),
                           status_reader=lambda: dict(_INFO, calls_left=0), due=lambda *a: True)
        got = []
        t.sync_done.connect(got.append)
        self.addCleanup(t.wait, 3000)
        t.start()
        self.assertTrue(_pump(lambda: got))
        self.assertEqual((got[0]["status"], calls), ("limit", []))

    @pytest.mark.ui
    def test_limit_survives_a_language_switch(self):
        old = self._sync(reset_ms=lambda: 60_000)
        old._on_done({"status": "limit", "info": dict(_INFO, calls_left=0, calls_today=19_000)})
        new = self._sync(reset_ms=lambda: 60_000)
        new.import_state(old.export_state())
        self.assertFalse(new.limit_label.isHidden())
        self.assertTrue(new._reset_timer.isActive())

    def test_reset_is_a_minute_past_midnight_kst(self):
        from ui.dart_sync_thread import ms_until_limit_reset
        self.assertEqual(ms_until_limit_reset(_kst(23, 59)), 120_000)
        self.assertEqual(ms_until_limit_reset(_kst(15, 28)), (8 * 3600 + 32 * 60 + 60) * 1000)
