"""The server fixes of the 2026-12-19 review (code review/codex.md, code review/gemini.md).

- HistoryState: a book never read (the first load failed or has not run) plans no KIS
  import; the unattended import asks for a preview and its interval again under _kis_lock.
- AssetState: a refresh asked for between the run's last check and its release is run;
  the Dashboard's version is read with the result it shows.
- Auth: the lock, the password and the count in one hold of the lock.
- The Strategy / 전략 신호 runs are scheduled before the announce.
- The ledger's delete ids are strict integers within SQLite's range.
"""
import sqlite3
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import trade_db
from server import auth as auth_mod
from server import routes_strategy, routes_universe
from server.app import create_app
from server.assets_state import AssetState
from server.auth import Auth
from server.deps import Deps
from server.history_state import HistoryState
from server.state import UniverseState
from tests.test_kis_sync import ex
from tests.test_server_assets import _clock as _asset_clock
from tests.test_server_assets import _db_job
from tests.test_server_history import _clock, _kis, _prices, _seed


class _HookedLock:
    """A lock that runs `on_acquire` before taking it, or `on_release` before giving it up (once each)."""

    def __init__(self, on_acquire=None, on_release=None):
        self._lock = threading.Lock()
        self.on_acquire, self.on_release = on_acquire, on_release

    def acquire(self, blocking=True, timeout=-1):
        hook, self.on_acquire = self.on_acquire, None
        if hook:
            hook()
        return self._lock.acquire(blocking, timeout)

    def release(self):
        hook, self.on_release = self.on_release, None
        if hook:
            hook()
        self._lock.release()

    def locked(self):
        return self._lock.locked()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


class TestUnreadBook(unittest.TestCase):
    """codex: _ensure_book answered True for a book never loaded, so a KIS import planned
    the fills against no lots."""
    SELL = [ex("2026-12-16", "1", "005930", "sell", 4, 80000.0, name="삼성전자")]

    def setUp(self):
        _seed()
        patcher = patch("services.account.PositionPriceJob.run_job", _prices)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = HistoryState(None, clock=_clock, monotonic=time.monotonic)     # never loaded
        self.before = trade_db.load_all_trades()

    def test_a_book_that_cannot_be_read_plans_and_writes_nothing(self):
        with patch("trade_db.load_all_trades", side_effect=sqlite3.OperationalError("locked")), \
                patch("services.account.fetch_kis_account", return_value=_kis(self.SELL, auto=True)) as fetch, \
                patch("trade_db.apply_kis_import") as save:
            self.assertFalse(self.state.auto_sync())
            out = self.state.kis_preview()
        fetch.assert_not_called()
        save.assert_not_called()
        self.assertEqual(out["status"], "error")
        self.assertFalse(self.state.loaded)
        self.assertEqual(trade_db.load_all_trades(), self.before)
        self.assertEqual(trade_db.load_kis_imports(), {})

    def test_a_book_not_yet_read_is_read_before_the_plan(self):
        with patch("services.account.fetch_kis_account", return_value=_kis(self.SELL, auto=True)):
            self.assertTrue(self.state.auto_sync())
        lots = [t for t in trade_db.load_all_trades() if t["ticker"] == "005930"]
        sold = sum(t["qty"] for t in lots if t.get("sell_date"))
        held = sum(t["qty"] for t in lots if not t.get("sell_date"))
        self.assertEqual((sold, held), (4.0, 6.0))       # the seeded lot of 10, not a sale of nothing

    def test_a_preview_cannot_be_applied_on_a_book_not_read(self):
        self.state._preview = {"token": "t", "plan": MagicMock(applicable=True), "result": {}, "deposit_msg": "",
                               "generation": 0, "at": time.monotonic()}
        with patch("trade_db.apply_kis_import") as save, self.assertRaises(LookupError):
            self.state.kis_apply("t")
        save.assert_not_called()


class TestAutoSyncRecheck(unittest.TestCase):
    """codex: a preview made between auto_sync's check and its acquire of _kis_lock did not stop it."""

    def setUp(self):
        _seed()
        patcher = patch("services.account.PositionPriceJob.run_job", _prices)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = HistoryState(None, clock=_clock, monotonic=time.monotonic)
        self.state.reload()

    def _preview_appears(self):
        self.state._preview = {"token": "t", "plan": None, "result": {}, "deposit_msg": "",
                               "generation": self.state._generation, "at": time.monotonic()}

    def test_a_preview_made_meanwhile_stops_the_unattended_import(self):
        self.state._kis_lock = _HookedLock(on_acquire=self._preview_appears)
        with patch("services.account.fetch_kis_account") as fetch:
            self.assertFalse(self.state.auto_sync())
        fetch.assert_not_called()
        self.assertIsNone(self.state._kis_auto_last)

    def test_a_query_meanwhile_restarts_the_interval(self):
        def query_ran():
            self.state._kis_auto_last = time.monotonic()
        self.state._kis_lock = _HookedLock(on_acquire=query_ran)
        with patch("services.account.fetch_kis_account") as fetch:
            self.assertFalse(self.state.auto_sync())
        fetch.assert_not_called()


class TestAssetRefreshRerun(unittest.TestCase):
    """codex: a refresh asked for after the run's last check, before its release, was lost."""

    def test_a_request_just_before_the_release_is_run(self):
        trade_db.init_db()
        calls = []
        job = _db_job()

        def counted():
            calls.append(1)
            return job()
        state = AssetState(job=counted, clock=_asset_clock())
        asked = []
        state._lock = _HookedLock(on_release=lambda: asked.append(state.refresh()))
        state.refresh()
        self.assertEqual(asked, [False])          # the late request found the run held ...
        self.assertEqual(len(calls), 2)           # ... and the holder ran it after its release
        self.assertFalse(state.rerun_pending())

    def test_the_dashboard_s_version_is_the_one_of_its_result(self):
        trade_db.init_db()
        state = AssetState(job=_db_job(), clock=_asset_clock())
        state.refresh()
        version = state.version

        def later(result, today, cache):
            state.version += 1                    # a refresh lands while the view is built
            return {}, cache
        with patch("services.dashboard.asset_view", side_effect=later):
            self.assertEqual(state.dashboard()["version"], version)


class TestLoginAtomic(unittest.TestCase):
    """codex: concurrent logins all passed the lock check before any failure was counted."""

    def test_concurrent_wrong_passwords_get_at_most_lock_after_compares(self):
        a = Auth(password="pw", secret="s")
        compares = []
        real = a.check_password

        def slow(given):
            compares.append(given)
            time.sleep(0.01)                      # widens the window the old separate calls left
            return real(given)
        a.check_password = slow
        results = []
        start = threading.Barrier(20)

        def attempt():
            start.wait()
            results.append(a.try_login("nope"))
        threads = [threading.Thread(target=attempt) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(compares), auth_mod.LOCK_AFTER)
        self.assertEqual(sum(1 for ok, wait in results if wait > 0), 20 - auth_mod.LOCK_AFTER)
        self.assertFalse(any(ok for ok, _ in results))
        self.assertEqual(a.try_login("pw")[0], False)     # locked: even the right one

    def test_the_route_counts_through_try_login(self):
        a = Auth(password="pw", secret="s")
        app = create_app(UniverseState(("KOSPI",)), a, start_loop=False)
        with patch("server.app.time.sleep"), TestClient(app) as client:
            codes = [client.post("/api/login", json={"password": "nope"}).status_code
                     for _ in range(auth_mod.LOCK_AFTER + 2)]
        self.assertEqual(codes, [401] * auth_mod.LOCK_AFTER + [429, 429])


class TestRunBeforeAnnounce(unittest.TestCase):
    """codex: an announce that failed (or was cancelled) left the run "running" with nothing running it."""

    def _deps(self, **more):
        def announce():
            raise RuntimeError("announce failed")
        background = MagicMock()
        deps = Deps(require_session=lambda request: None, announce=announce,
                    run_and_announce=MagicMock(), background=background, universe=MagicMock(),
                    assets=MagicMock(), **more)
        return deps, background

    def test_the_strategy_run_is_scheduled_first(self):
        strategy = MagicMock()
        strategy.notice.return_value = {"running": False}
        deps, background = self._deps(strategy=strategy)
        app = FastAPI()
        app.state.background_tasks = set()
        routes_strategy.register(app, deps)
        with TestClient(app, raise_server_exceptions=False) as client:
            client.post("/api/strategy/run", json={"conditions": {}, "markets": ["KOSPI"],
                                                  "start": "2021-01-01", "end": "2024-12-31"})
        strategy.start.assert_called_once()
        background.assert_called_once_with(strategy.run)

    def test_the_signals_run_is_scheduled_first(self):
        signals = MagicMock()
        signals.start.return_value = "started"
        signals.notice.return_value = {"running": False}
        deps, background = self._deps()
        app = FastAPI()
        app.state.background_tasks = set()
        routes_universe.register(app, deps, signals, MagicMock())
        with TestClient(app, raise_server_exceptions=False) as client:
            client.post("/api/universe/signals", json={"variant": "C1"})
        background.assert_called_once()


class TestStrictDeleteIds(unittest.TestCase):
    """codex: ids typed list[int] took a JSON true as row 1."""

    def setUp(self):
        trade_db.init_db()
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 1000.0, "memo": "a"},
                                 {"date": "2026-12-02", "kind": "deposit", "amount": 2000.0, "memo": "b"}])
        app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False,
                         assets=AssetState(job=_db_job()))
        self.client = TestClient(app)
        self.client.post("/api/login", json={"password": "pw"})

    def test_true_zero_and_too_large_are_refused_and_no_row_goes(self):
        rows = trade_db.load_cash_flows()
        second = rows[1]["id"]
        for ids in ([second, True], [0], [2 ** 63], ["1"]):
            r = self.client.post("/api/ledger/delete", json={"ids": ids})
            self.assertEqual(r.status_code, 422, ids)
        self.assertEqual(len(trade_db.load_cash_flows()), 2)


if __name__ == "__main__":
    unittest.main()
