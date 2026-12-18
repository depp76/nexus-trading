"""tests/test_review_2026_12_18_fable.py — the server / services fixes of the 2026-12-18 review
round (Fable 5.2 review, code review/codex.md and gemini.md of the same day): the WebSocket
closed at the session's end, the login lockout, the ledger's request_id, the cash lock around
a manual ledger write, the retry that met a busy load, the History price fetch tried again,
the ticker check, the buy amount's bounds, universe_cache.json written again, the backups'
exact names and a dart.db path with '#', DART forced runs after a failure and a backlog at
start. No network; portfolio.db and the data folders are the test's own (conftest)."""
import datetime as dt
import gzip
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import paths
import trade_db
from server import auth as auth_mod
from server.app import create_app
from server.assets_state import AssetState
from server.auth import Auth
from server.history_state import HistoryState
from server.state import UniverseState
from services import backup
from services import dart_sync
from services import history as history_svc
from services import universe as universe_svc

ROWS = [{"ticker": "^KS11", "is_index": True, "price": 2600.0},
        {"ticker": "005930", "market": "KOSPI", "price": 70000.0}]


class _Clock:
    def __init__(self, t: float, running: bool = False):
        self.t = t
        self._since = time.monotonic() if running else None

    def __call__(self) -> float:
        # `running`: real time goes on from t (the socket's wait is real seconds).
        return self.t + (time.monotonic() - self._since if self._since is not None else 0.0)


def _app(auth: Auth, **kw):
    universe = UniverseState(("KOSPI",))
    universe.rows, universe.loaded, universe.version = list(ROWS), True, 1
    return create_app(universe, auth, start_loop=False, **kw)


class TestLoginLockout(unittest.TestCase):
    def test_five_wrong_passwords_lock_the_login_and_a_right_one_clears_the_count(self):
        clock = _Clock(1_000_000.0)
        a = Auth(password="pw", secret="s", clock=clock)
        for _ in range(auth_mod.LOCK_AFTER - 1):
            a.note_login(False)
        a.note_login(True)                       # a right password: the count starts again
        for _ in range(auth_mod.LOCK_AFTER - 1):
            a.note_login(False)
        self.assertEqual(a.locked_for(), 0.0)
        a.note_login(False)
        self.assertAlmostEqual(a.locked_for(), auth_mod.LOCK_S)
        clock.t += auth_mod.LOCK_S + 1
        self.assertEqual(a.locked_for(), 0.0)

    def test_old_failures_fall_out_of_the_window(self):
        clock = _Clock(1_000_000.0)
        a = Auth(password="pw", secret="s", clock=clock)
        for _ in range(auth_mod.LOCK_AFTER - 1):
            a.note_login(False)
        clock.t += auth_mod.LOCK_WINDOW_S + 1
        a.note_login(False)
        self.assertEqual(a.locked_for(), 0.0)

    def test_the_route_answers_429_while_locked_even_to_the_right_password(self):
        a = Auth(password="pw", secret="s")
        with patch("server.app.time.sleep"), TestClient(_app(a)) as client:
            for _ in range(auth_mod.LOCK_AFTER):
                self.assertEqual(client.post("/api/login", json={"password": "nope"}).status_code, 401)
            res = client.post("/api/login", json={"password": "pw"})
            self.assertEqual(res.status_code, 429)
            self.assertNotIn(auth_mod.COOKIE, res.cookies)


class TestSessionEnd(unittest.TestCase):
    def test_expiry_is_the_token_s_end_and_none_once_passed(self):
        clock = _Clock(1_000_000.0)
        a = Auth(password="pw", secret="s", clock=clock)
        token = a.new_session()
        self.assertEqual(a.expiry(token), 1_000_000 + auth_mod.SESSION_SECONDS)
        self.assertTrue(a.valid(token))
        clock.t = a.expiry(token)
        self.assertIsNone(a.expiry(token))
        self.assertFalse(a.valid(token))
        self.assertIsNone(a.expiry("1.bad"))

    def test_an_open_socket_is_closed_with_4401_when_the_session_ends(self):
        # codex.md 2026-12-18 P0: the socket used to go on hearing notices after the cookie expired.
        clock = _Clock(1_000_000.0, running=True)
        a = Auth(password="pw", secret="s", clock=clock)
        with TestClient(_app(a)) as client:
            self.assertEqual(client.post("/api/login", json={"password": "pw"}).status_code, 200)
            clock.t += auth_mod.SESSION_SECONDS - 0.5      # about half a second of the session left
            with client.websocket_connect("/ws") as ws:
                with self.assertRaises(WebSocketDisconnect) as got:
                    for _ in range(50):
                        ws.receive_json()
                self.assertEqual(got.exception.code, 4401)


class TestLedgerRequestId(unittest.TestCase):
    def setUp(self):
        trade_db.init_db()
        self.assets = AssetState(clock=lambda: dt.datetime(2026, 12, 17, 10),
                                 job=lambda: ({"flows": [], "trades": [], "prices": {}, "kospi": {}, "fx": {},
                                               "fx_source": "base", "splits": {}, "snapshots": {}}, ""))
        self.ctx = TestClient(_app(Auth(password="pw", secret="s"), assets=self.assets))
        self.client = self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)
        self.assertEqual(self.client.post("/api/login", json={"password": "pw"}).status_code, 200)

    def test_the_same_request_is_saved_once_and_other_values_under_it_are_refused(self):
        # Fable review / codex.md 2026-12-18 P0: a deposit sent again after a lost answer was saved twice.
        entry = {"date": "2026-12-01", "kind": "deposit", "amount": 500000, "request_id": "a1b2c3d4e5f6a7b8"}
        self.assertEqual(self.client.post("/api/ledger", json=entry).status_code, 200)
        self.assertEqual(self.client.post("/api/ledger", json=entry).status_code, 200)
        self.assertEqual([f["amount"] for f in trade_db.load_cash_flows()], [500000.0])
        other = dict(entry, amount=600000)
        self.assertEqual(self.client.post("/api/ledger", json=other).status_code, 409)
        self.assertEqual(len(trade_db.load_cash_flows()), 1)
        # Another request with equal values is another deposit.
        again = dict(entry, request_id="ffffeeeeddddcccc")
        self.assertEqual(self.client.post("/api/ledger", json=again).status_code, 200)
        self.assertEqual(len(trade_db.load_cash_flows()), 2)

    def test_a_short_request_id_is_refused(self):
        entry = {"date": "2026-12-01", "kind": "deposit", "amount": 1, "request_id": "x"}
        self.assertEqual(self.client.post("/api/ledger", json=entry).status_code, 422)
        self.assertEqual(trade_db.load_cash_flows(), [])

    def test_a_manual_write_runs_under_the_cash_check_lock(self):
        # codex.md 2026-12-18 P0: a ledger write raced the KIS check's save.
        held = []
        self.assets.ledger_write(lambda: held.append(self.assets._cash_lock.locked()))
        self.assertEqual(held, [True])
        self.assertFalse(self.assets._cash_lock.locked())


class TestRetryMeetsABusyLoad(unittest.TestCase):
    def test_the_retry_is_put_later_instead_of_waking_again_at_once(self):
        now = dt.datetime(2026, 12, 18, 10, 0, 0)
        state = UniverseState(("KOSPI",), clock=lambda: now)
        state._retry_at = now - dt.timedelta(seconds=1)
        state._lock.acquire()
        try:
            self.assertFalse(state.tick(quotes=False))
        finally:
            state._lock.release()
        self.assertEqual(state._retry_at, now + dt.timedelta(seconds=UniverseState.RETRY_BUSY_S))
        self.assertGreater(state.seconds_to_retry(now), 0)


class _Job:
    def __init__(self, results):
        self.results = results

    def run_job(self):
        return self.results


class TestHistoryPricesTriedAgain(unittest.TestCase):
    def test_a_fetch_that_priced_nothing_is_due_again_after_the_wait(self):
        now = [dt.datetime(2026, 12, 18, 10, 0)]
        state = HistoryState(clock=lambda: now[0])
        applied = []
        with patch.object(state.book, "price_job", return_value=(_Job([{"curr_price": 0.0}]), "req")), \
                patch.object(state.book, "apply_prices", side_effect=lambda r, q: applied.append(r) or True):
            state.fetch_prices()
            self.assertTrue(state._prices_due)
            with patch.object(state, "fetch_prices") as fetch, patch.object(state, "tick_quotes", return_value=False), \
                    patch.object(state, "auto_sync", return_value=False):
                state.loaded, state._loaded_day = True, now[0].date()
                state.tick()
                fetch.assert_not_called()                       # not before PRICES_RETRY_S
                now[0] += dt.timedelta(seconds=HistoryState.PRICES_RETRY_S)
                state.tick()
                fetch.assert_called_once()
        with patch.object(state.book, "price_job", return_value=(_Job([{"curr_price": 70000.0}]), "req")), \
                patch.object(state.book, "apply_prices", return_value=True):
            self.assertTrue(state.fetch_prices())
        self.assertFalse(state._prices_due)
        self.assertIsNone(state._prices_retry_at)


class TestTickerAndAmountChecks(unittest.TestCase):
    def test_the_chart_route_refuses_what_is_no_ticker(self):
        with TestClient(_app(Auth(password="pw", secret="s"))) as client:
            client.post("/api/login", json={"password": "pw"})
            for bad in ("../x", "a b", "x" * 33, ""):
                with self.subTest(bad=bad):
                    self.assertEqual(client.get("/api/chart", params={"ticker": bad, "market": "KOSPI"}).status_code,
                                     400)

    def test_the_saved_amount_must_be_above_zero_and_finite(self):
        # codex.md 2026-12-18 P1: 1e-300 x 1e-30 was saved as 0, 1e308 x 10 passed as inf.
        base = {"market": "KOSPI", "ticker": "005930", "buy_date": "2026-12-01"}
        for price, qty in ((1e-300, 1e-30), (1e308, 10)):
            with self.subTest(price=price, qty=qty):
                trade, why = history_svc.check_new_trade(dict(base, buy_price=price, qty=qty), "2026-12-18")
                self.assertIsNone(trade)
                self.assertTrue(why)
        trade, why = history_svc.check_new_trade(dict(base, buy_price=10 ** 400, qty=1), "2026-12-18")
        self.assertIsNone(trade)
        trade, _ = history_svc.check_new_trade(dict(base, buy_price="70,000", qty=2), "2026-12-18")
        self.assertEqual(trade["buy_amount"], 140000.0)


class TestUniverseListWritten(unittest.TestCase):
    def test_the_full_load_s_list_is_what_the_readers_take(self):
        # Fable review 2026-12-18: nothing wrote universe_cache.json after the desktop's removal.
        from data import listing
        rows = [{"ticker": "^KS11", "is_index": True, "market": "KOSPI"},
                {"ticker": "005930", "market": "KOSPI", "price": 1.0},
                {"ticker": "035720", "market": "KOSDAQ"}, {"ticker": "AAPL", "market": "NASDAQ"}]
        self.assertTrue(universe_svc.save_universe_list(rows))
        self.assertEqual(listing._universe_markets(), {"005930": "KOSPI", "035720": "KOSDAQ"})
        from data.dart import sync
        self.assertEqual(sync.universe_priority(), ["005930", "035720"])


class TestBackupNames(unittest.TestCase):
    def test_only_exact_stamps_count(self):
        self.assertTrue(backup._stamped("auto_20261218_043000", "auto_"))
        self.assertTrue(backup._stamped("dart_20261218_043000.db.gz", "dart_", ".db.gz"))
        for name in ("auto_20261218_043000_manual", "auto_manual", "auto_20261318_043000",
                     "dart_20261218_043000.db.gz.bak", "xdart_20261218_043000.db.gz"):
            with self.subTest(name=name):
                self.assertFalse(backup._stamped(name, "dart_" if "dart" in name else "auto_",
                                                 ".db.gz" if "dart" in name else ""))

    def test_a_hand_named_folder_is_never_pruned(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("auto_20261210_043000", "auto_20261211_043000", "auto_20261212_043000", "auto_keep_me"):
                os.makedirs(os.path.join(root, name))
            backup.prune_old_backups(keep=1, archive_dir=root)
            self.assertEqual(sorted(os.listdir(root)), ["auto_20261212_043000", "auto_keep_me"])

    def test_a_dart_db_path_with_a_hash_is_copied_read_only(self):
        # codex.md 2026-12-18 P0: the path went into the URI as it was; '#' cut it off.
        with tempfile.TemporaryDirectory() as root:
            folder = os.path.join(root, "data #1")
            os.makedirs(folder)
            db = os.path.join(folder, "dart.db")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE filing (x INTEGER)")
            conn.execute("INSERT INTO filing VALUES (1)")
            conn.commit()
            conn.close()
            with patch.object(paths, "DART_DB_FILE", db):
                out = backup.run_dart_backup(dt.datetime(2026, 12, 18, 4, 30))
            self.assertTrue(out and os.path.exists(out))
            with gzip.open(out, "rb") as f:
                self.assertTrue(f.read(16).startswith(b"SQLite format 3"))


class TestDartForcedRuns(unittest.TestCase):
    def test_a_forced_run_that_failed_stays_forced(self):
        wait, at_start, force = dart_sync.next_run({"status": "failed"}, forced=True)
        self.assertEqual((wait, at_start, force), (float(dart_sync.CHECK_INTERVAL_S), False, True))
        self.assertFalse(dart_sync.next_run({"status": "failed"}, forced=False)[2])

    def test_a_start_with_a_backlog_runs_without_the_daily_rule(self):
        ran = []

        class _Res:
            status, error = "done", None

        def runner(mode, trigger, **kw):
            ran.append(mode)
            return _Res()

        info = {"calls_left": 100, "periods_pending": 3, "list_done": True}
        out = dart_sync.run_once(True, runner=runner, status_reader=lambda: info, due=lambda *a: False,
                                 schema_check=lambda: None)
        self.assertEqual((out["status"], ran), ("done", ["auto"]))
        # Not at the start, or with nothing left: the daily rule decides.
        out = dart_sync.run_once(False, runner=runner, status_reader=lambda: info, due=lambda *a: False,
                                 schema_check=lambda: None)
        self.assertEqual(out["status"], "not_due")
        info = {"calls_left": 100, "periods_pending": 0, "list_done": True}
        out = dart_sync.run_once(True, runner=runner, status_reader=lambda: info, due=lambda *a: False,
                                 schema_check=lambda: None)
        self.assertEqual(out["status"], "not_due")


class TestDartRunEndsBeforeIdle(unittest.TestCase):
    def test_wait_idle_sees_the_finished_view_and_a_crash_is_a_failed_run(self):
        # gemini.md 2026-12-18 P1: _idle was set before last_out and the view were.
        from server.dart_state import DartState
        def boom(*a, **kw):
            raise RuntimeError("bug")

        state = DartState(enabled=True, run=boom, universe_codes=list)
        seen = []
        t = threading.Thread(target=lambda: state.run(True, False))
        t.start()
        t.join(5)
        self.assertTrue(state.wait_idle(5))
        seen.append(state.last_out)
        self.assertEqual((seen[0]["status"], seen[0]["error"]), ("failed", "bug"))
        self.assertFalse(state.is_running())


if __name__ == "__main__":
    unittest.main()
