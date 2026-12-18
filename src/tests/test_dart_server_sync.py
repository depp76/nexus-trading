"""DART auto collection on the web server (desktop removal stage A, 2026-12-18):
services/dart_sync.py (the rules of ui/dart_sync_thread.py without Qt), server/dart_state.py
and the server's dart_loop. docs/dart_db_plan_2026-11-26.md 11, docs/ui.md 8.33."""
import asyncio
import datetime as dt
import threading
import unittest
from unittest.mock import patch

from data.dart import sync as dart_sync
from data.dart.sync import SyncResult
from server.auth import Auth
from server.dart_state import DartState, enabled_from_env
from server.state import UniverseState
from services import dart_sync as svc

KST = dart_sync._KST


def _info(**kw):
    base = {"last_run": None, "last_status": None, "last_error": None, "last_auto_error": None,
            "last_trigger": None, "last_run_status": None, "list_done": True, "periods_total": 1000,
            "periods_pending": 0, "calls_today": 10, "calls_left": 18990, "last_added": 0, "last_calls": 0}
    base.update(kw)
    return base


def _result(status="done", **kw):
    return SyncResult(status, "run-1", **kw)


class TestRunOnce(unittest.TestCase):
    def _run(self, info, *, at_start=True, force=False, due=True, result=None, raises=None, codes=None):
        calls, started = [], []

        def runner(mode, trigger, **kw):
            calls.append((mode, trigger, kw))
            if raises:
                raise raises
            return result or _result(filings_added=3)
        order = []
        out = svc.run_once(at_start, force, cancel="CANCEL", on_started=started.append,
                           on_progress="PROGRESS", universe_codes=codes, runner=runner,
                           status_reader=lambda: order.append("status") or info,
                           due=lambda *a: order.append(("due", a[3])) or due,
                           schema_check=lambda: order.append("schema"))
        return out, calls, started, order

    def test_the_schema_first_then_the_status_then_the_daily_rule(self):
        out, calls, started, order = self._run(_info(), codes=["005930"])
        self.assertEqual(order[:3], ["schema", "status", ("due", True)])
        self.assertEqual(out["status"], "done")
        self.assertEqual(calls, [("auto", "server", {"cancel": "CANCEL", "on_progress": "PROGRESS",
                                                     "universe_codes": ["005930"]})])
        self.assertEqual(len(started), 1)

    def test_no_universe_codes_leaves_run_sync_its_cache_file(self):
        _out, calls, _s, _o = self._run(_info())
        self.assertNotIn("universe_codes", calls[0][2])

    def test_spent_calls_stop_before_anything_is_asked(self):
        out, calls, started, order = self._run(_info(calls_left=0))
        self.assertEqual((out["status"], calls, started), ("limit", [], []))
        self.assertNotIn(("due", True), order)

    def test_not_due_runs_nothing_unless_forced(self):
        out, calls, _s, _o = self._run(_info(), due=False)
        self.assertEqual((out["status"], calls), ("not_due", []))
        out, calls, _s, order = self._run(_info(), due=False, force=True)
        self.assertEqual(out["status"], "done")
        self.assertFalse(any(isinstance(o, tuple) for o in order))      # the rule is not even asked

    def test_a_failure_is_the_outcome(self):
        out, _c, _s, _o = self._run(_info(), raises=RuntimeError("boom"))
        self.assertEqual(out["status"], "failed")
        self.assertIn("boom", out["error"])


class TestNextRun(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 18, 23, 59, 30, tzinfo=KST)

    def test_after_a_skip_look_again_in_five_minutes(self):
        self.assertEqual(svc.next_run({"status": "skipped"}), (300.0, True, False))

    def test_a_forced_run_skipped_for_the_lock_stays_forced(self):
        """codex.md 2026-12-18 P1: 19:01 done, 19:02 the backlog run meets another collector's lock;
        the 19:07 retry must not meet the daily rule (tonight's run done) and wait for tomorrow."""
        self.assertEqual(svc.next_run({"status": "skipped"}, forced=True), (300.0, True, True))

    def test_spent_limit_waits_for_a_minute_past_midnight(self):
        for out in ({"status": "limit"},
                    {"status": "partial", "result": _result("partial", stop_reason="daily_limit")},
                    {"status": "partial", "result": _result("partial", stop_reason="server_limit")}):
            self.assertEqual(svc.next_run(out, self.NOW), (90.0, False, True))

    def test_a_run_that_got_something_is_followed_a_minute_later(self):
        # 19:00 passed and work is left: the backlog goes on run after run.
        for kw in ({"filings_added": 1}, {"periods_fetched": 2}, {"segments_done": 1}):
            self.assertEqual(svc.next_run({"status": "done", "result": _result(**kw)}), (60.0, False, True))
        partial = {"status": "partial", "result": _result("partial", periods_fetched=5, stop_reason="budget")}
        self.assertEqual(svc.next_run(partial), (60.0, False, True))

    def test_nothing_new_cancelled_or_failed_waits_for_the_check(self):
        for out in ({"status": "done", "result": _result()}, {"status": "not_due"}, {"status": "failed"},
                    {"status": "no_key"},
                    {"status": "partial", "result": _result("partial", periods_fetched=5, stop_reason="cancelled")}):
            self.assertEqual(svc.next_run(out), (1800.0, False, False), out)

    def test_seconds_until_limit_reset(self):
        self.assertEqual(svc.seconds_until_limit_reset(dt.datetime(2026, 12, 18, 12, 0, tzinfo=KST)),
                         12 * 3600 + 60)


class TestView(unittest.TestCase):
    def test_running_initial_load_and_daily_count(self):
        initial = _info(list_done=False, periods_total=1000, periods_pending=900)
        self.assertEqual(svc.running_view(initial, None)["text"], "DART 초기 수집 10%")
        self.assertEqual(svc.running_view(initial, (50, 900, "financials 50/900"))["text"], "DART 초기 수집 15%")
        # The daily phase's progress does not move the share.
        self.assertEqual(svc.running_view(initial, (3, 4, "new financials 3/4"))["text"], "DART 초기 수집 10%")
        self.assertEqual(svc.running_view(_info(), (1234, 2000, "financials ..."))["text"], "DART 수집 중 1,234건")
        self.assertEqual(svc.running_view(_info(), (1, 2, "filing list 1/2"))["text"], "DART 수집 중")

    def test_done_partial_failed_no_key(self):
        info = _info(last_run="2026-12-18T19:42:00", calls_left=18000, periods_pending=12)
        done = svc.done_view({"status": "done", "result": _result(filings_added=7, calls=30), "info": info})
        self.assertEqual(done["text"], "DART 12-18 19:42")
        self.assertIn("새 공시 7건 · 호출 30건 · 오늘 남은 한도 18,000건", done["tip"])
        self.assertIn("재무 미수집 12기간", done["tip"])
        self.assertEqual(svc.done_view({"status": "partial", "error": "x", "result": _result("partial")})["tone"], "warn")
        failed = svc.done_view({"status": "failed", "error": "RuntimeError: boom\nmore"})
        self.assertEqual((failed["text"], failed["tip"], failed["tone"]), ("DART 실패", "RuntimeError: boom", "danger"))
        self.assertEqual(svc.done_view({"status": "no_key"})["text"], "DART 키 없음")

    def test_limit_lines(self):
        ours = svc.done_view({"status": "partial", "result": _result("partial", stop_reason="daily_limit"),
                              "info": _info(calls_today=19000)})
        self.assertEqual((ours["text"], ours["tone"]), ("DART 한도 소진", "warn"))
        self.assertIn("한도(19,000건)", ours["limit"])
        server = svc.done_view({"status": "partial", "result": _result("partial", stop_reason="server_limit")})
        self.assertIn("(020)", server["limit"])
        self.assertEqual(svc.done_view({"status": "limit", "info": _info(calls_left=0)})["text"], "DART 한도 소진")

    def test_not_due_shows_the_newest_run_and_who_ran_it(self):
        info = _info(last_run="2026-12-18T19:05:00", last_run_status="done", last_trigger="app", last_added=4)
        got = svc.done_view({"status": "not_due", "info": info})
        self.assertEqual(got["text"], "DART 12-18 19:05")
        self.assertIn("새 공시 4건", got["tip"])
        self.assertIn("실행: 앱", got["tip"])
        info["last_trigger"] = "server"
        self.assertIn("실행: 서버", svc.done_view({"status": "not_due", "info": info})["tip"])

    def test_a_skip_keeps_the_line_shown(self):
        self.assertEqual(svc.done_view({"status": "skipped"}, "DART 12-18 19:05")["text"], "DART 12-18 19:05")
        self.assertEqual(svc.done_view({"status": "skipped"})["text"], "DART 대기")


class TestUniverseCodes(unittest.TestCase):
    def test_kospi_and_kosdaq_stocks_in_table_order(self):
        rows = [{"ticker": "^KS11", "is_index": True, "market": "KOSPI"},
                {"ticker": "5930", "market": "KOSPI"}, {"ticker": "AAPL", "market": "NASDAQ 100"},
                {"ticker": "035720", "market": "KOSDAQ"}, {"ticker": "005930", "market": "KOSPI"}]
        self.assertEqual(svc.universe_codes(rows), ["005930", "035720"])

    def test_run_sync_takes_them_in_place_of_the_cache_file(self):
        job = dart_sync._Job(None, object(), dt.date(2026, 12, 18), 5, None, None, None, None,
                             universe_codes=["000660", "5930"])
        with patch.object(dart_sync, "universe_priority", side_effect=AssertionError("cache read")):
            self.assertEqual(job.segment_targets()[:2], ["000660", "005930"])
            rank = job._rank({"005930"})
        self.assertEqual((rank("000660"), rank("005930")), (0, 1))


class TestDartState(unittest.TestCase):
    def test_a_run_updates_the_line_and_its_version(self):
        def run(at_start, force, *, cancel, on_started, on_progress, universe_codes):
            on_started(_info())
            on_progress(10, 20, "financials 10/20")
            return {"status": "done", "result": _result(filings_added=2), "info": _info(last_run="2026-12-18T19:00:00")}
        state = DartState(enabled=True, run=run, universe_codes=lambda: ["005930"])
        before = state.notice()["version"]
        out = state.run(True)
        self.assertEqual(out["status"], "done")
        notice = state.notice()
        self.assertGreater(notice["version"], before)
        self.assertEqual((notice["type"], notice["text"], notice["running"]), ("dart", "DART 12-18 19:00", False))
        self.assertEqual(state.next_run(), (60.0, False, True))

    def test_a_skip_keeps_the_line_shown_before_the_run(self):
        """gemini.md 2026-12-18 P1: on_started put up "수집 중" and the skip kept that for 5 minutes."""
        outs = [{"status": "done", "result": _result(filings_added=1), "info": _info(last_run="2026-12-18T19:05:00")},
                {"status": "skipped"}]

        def run(at_start, force, *, cancel, on_started, on_progress, universe_codes):
            on_started(_info())
            return outs.pop(0)
        state = DartState(enabled=True, run=run)
        state.run(True)
        self.assertEqual(state.notice()["text"], "DART 12-18 19:05")
        state.run(False, True)
        self.assertEqual((state.notice()["text"], state.notice()["running"]), ("DART 12-18 19:05", False))
        self.assertEqual(state.next_run(), (300.0, True, True))            # still forced

    def test_stop_cancels_the_run_and_no_other_starts(self):
        entered, seen = threading.Event(), []

        def run(at_start, force, *, cancel, on_started, on_progress, universe_codes):
            entered.set()
            seen.append(cancel.wait(5))
            return {"status": "partial", "error": "cancelled", "result": _result("partial", stop_reason="cancelled")}
        state = DartState(enabled=True, run=run)
        worker = threading.Thread(target=state.run, args=(True,))
        worker.start()
        self.assertTrue(entered.wait(5))
        self.assertTrue(state.is_running())
        state.stop()
        self.assertTrue(state.wait_idle(5))
        worker.join(5)
        self.assertEqual(seen, [True])
        self.assertEqual(state.run(False)["error"], "cancelled")        # none after the stop
        self.assertEqual(len(seen), 1)

    def test_on_unless_the_variable_says_off(self):
        # User decision 2026-12-18: on by default once dart.db moved to the Mac mini
        # (was off unless "1"); behaviour change, so the expectations changed with it.
        for value, want in ((None, True), ("", True), ("1", True), ("0", False), ("false", False),
                            ("OFF", False), ("no", False)):
            env = {} if value is None else {"NEXUS_DART_SYNC": value}
            with patch.dict("os.environ", env, clear=False):
                if value is None:
                    import os
                    os.environ.pop("NEXUS_DART_SYNC", None)
                self.assertEqual(enabled_from_env(), want, value)


def _rows():
    return [{"ticker": "^KS11", "is_index": True, "price": 2500.0},
            {"ticker": "005930", "market": "KOSPI", "price": 100.0}]


class TestServerLoop(unittest.TestCase):
    """The loop in server/app.py: after the first Universe load, run after run, cancelled at shutdown."""

    def _serve(self, dart, until):
        from server.app import create_app
        state = UniverseState(("KOSPI",))
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=True, dart=dart)

        async def run():
            async with app.router.lifespan_context(app):
                await asyncio.to_thread(until.wait, 10)
        with patch("services.universe.load_universe", return_value=(_rows(), [])), \
                patch("services.universe.refresh_quotes", return_value=""), \
                patch("services.universe.index_members", return_value={}), \
                patch.object(svc, "START_DELAY_S", 0), patch.object(svc, "CONTINUE_S", 0):
            asyncio.run(run())
        return app

    def test_runs_follow_each_other_and_the_shutdown_waits_for_the_cancelled_one(self):
        calls, second = [], threading.Event()

        def run(at_start, force, *, cancel, on_started, on_progress, universe_codes):
            calls.append((at_start, force, universe_codes, cancel.is_set()))
            if len(calls) == 1:
                return {"status": "done", "result": _result(filings_added=5), "info": _info()}
            second.set()
            cancel.wait(10)                       # a long run: ends when the server stops
            return {"status": "partial", "error": "cancelled", "result": _result("partial", stop_reason="cancelled")}
        dart = DartState(enabled=True, run=run,
                         universe_codes=lambda: ["005930"])
        self._serve(dart, second)
        self.assertEqual(calls[0], (True, False, ["005930"], False))     # the start's run
        self.assertEqual(calls[1][:2], (False, True))                    # the backlog goes on
        self.assertFalse(dart.is_running())                              # waited for at shutdown
        self.assertEqual(dart.last_out["status"], "partial")

    def test_off_runs_nothing(self):
        calls = []
        dart = DartState(enabled=False, run=lambda *a, **k: calls.append(a))
        done = threading.Event()
        threading.Timer(1.0, done.set).start()
        self._serve(dart, done)
        self.assertEqual(calls, [])

    def test_the_default_state_uses_the_server_rows(self):
        from server.app import create_app
        state = UniverseState(("KOSPI",))
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=False)
        self.assertFalse(app.state.dart.enabled)
        self.assertIsNone(app.state.dart._universe_codes())               # nothing loaded yet
        state.rows, state.loaded = _rows(), True
        self.assertEqual(app.state.dart._universe_codes(), ["005930"])


if __name__ == "__main__":
    unittest.main()
