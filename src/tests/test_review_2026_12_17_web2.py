"""The fixes of the second web review of 2026-12-17 (code review/codex.md, code review/gemini.md).

codex.md: a stale book after a failed reload (P0), the cash-check list named by a token
(P0), 마감 갱신 against what was shown (P0), 거래 추가 saved once per request (P0), the
ledger's edits and deletes against the row as read (P0), a failure after the cash
rows' save (P1), 예수금 not saved (P1), JSON true as a number (P1), a stale KIS apply
token leaving the newer preview (P1).
gemini.md: 마감 갱신's dicts replaced under the lock, the writes answering before the
prices and Total Asset, the markets route in one order, apply_markets' failed parts and
network check, one send at a time per WebSocket, HistoryState.now.
"""
import asyncio
import datetime as dt
import sqlite3
import time
import unittest
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient

import app_settings
import trade_db
from server.app import Hub, create_app
from server.assets_state import AssetState
from server.auth import Auth
from server.history_state import HistoryState
from server.state import UniverseState
from services import assets as asset_svc
from tests.test_kis_sync import ex
from tests.test_server_assets import _clock as _asset_clock
from tests.test_server_assets import _db_job
from tests.test_server_history import _kis, _loaded, _prices, _seed
from tests.test_web_highlights import _TempSettings


def _sells(state: HistoryState, fills) -> bool:
    """One unattended import of `fills` (its interval reset first)."""
    state._kis_auto_last = None
    with patch("services.account.fetch_kis_account", return_value=_kis(fills, auto=True)):
        return state.auto_sync()


class TestStaleBook(unittest.TestCase):
    """codex P0: a reload that failed after an import left the lots before the sale."""

    def setUp(self):
        _seed()
        patcher = patch("services.account.PositionPriceJob.run_job", _prices)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = _loaded()

    def test_a_failed_reload_is_read_again_before_the_next_plan(self):
        first = [ex("2026-12-16", "1", "005930", "sell", 4, 80000.0, name="삼성전자")]
        real = trade_db.load_all_trades
        calls = {"n": 0}

        def fail_once():
            calls["n"] += 1
            if calls["n"] == 1:
                raise sqlite3.OperationalError("database is locked")
            return real()
        with patch("trade_db.load_all_trades", side_effect=fail_once):
            self.assertTrue(_sells(self.state, first))
        self.assertTrue(self.state._stale)
        both = first + [ex("2026-12-17", "2", "005930", "sell", 2, 81000.0, name="삼성전자")]
        self.assertTrue(_sells(self.state, both))
        self.assertFalse(self.state._stale)
        lots = [t for t in trade_db.load_all_trades() if t["ticker"] == "005930"]
        sold = sum(t["qty"] for t in lots if t.get("sell_date"))
        held = sum(t["qty"] for t in lots if not t.get("sell_date"))
        self.assertEqual((sold, held), (6.0, 4.0))
        self.assertEqual(len(trade_db.load_kis_imports()), 2)

    def test_a_book_that_stays_unreadable_plans_nothing(self):
        self.state._stale = True
        with patch("trade_db.load_all_trades", side_effect=sqlite3.OperationalError("locked")), \
                patch("services.account.fetch_kis_account") as fetch:
            out = self.state.kis_preview()
            self.assertFalse(_sells(self.state, []))
        fetch.assert_not_called()
        self.assertEqual(out["status"], "error")
        self.assertIn("보유분을 다시 읽지 못했습니다", out["message"])

    def test_the_writes_answer_before_the_prices(self):
        """gemini P1: the prices and Total Asset come after, in the background."""
        with patch("services.universe.validate_ticker", return_value=(True, "Invesco QQQM", "")), \
                patch.object(self.state, "fetch_prices") as prices:
            self.state.add_trade({"market": "US", "ticker": "QQQM", "buy_date": "2026-12-01",
                                  "buy_price": "210.5", "qty": "3", "buy_amount": ""}, True, "r1")
        prices.assert_not_called()
        self.assertTrue(self.state.view()["loaded"])


class TestAddTradeOnce(unittest.TestCase):
    """codex P0: the confirmed request sent again saved a second buy."""
    FIELDS = {"market": "US", "ticker": "QQQM", "buy_date": "2026-12-01", "buy_price": "210.5", "qty": "3",
              "buy_amount": ""}

    def setUp(self):
        _seed()
        self.state = HistoryState(None, clock=lambda: dt.datetime(2026, 12, 17, 10), monotonic=time.monotonic)

    def _add(self, request_id):
        with patch("services.universe.validate_ticker", return_value=(True, "Invesco QQQM", "")):
            return self.state.add_trade(dict(self.FIELDS), True, request_id)

    def test_the_same_request_saves_once_and_a_new_one_saves_again(self):
        first = self._add("req-1")
        again = self._add("req-1")
        self.assertEqual((again["orig_key"], again["duplicate"]), (first["orig_key"], True))
        self.assertEqual(len([t for t in trade_db.load_all_trades() if t["ticker"] == "QQQM"]), 1)
        other = self._add("req-2")                        # the same buy, confirmed again on purpose
        self.assertFalse(other["duplicate"])
        self.assertEqual(len([t for t in trade_db.load_all_trades() if t["ticker"] == "QQQM"]), 2)

    def test_the_route_runs_the_rest_in_the_background_and_rejects_true(self):
        app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False,
                         assets=MagicMock(), history=self.state)
        client = TestClient(app)
        client.post("/api/login", json={"password": "pw"})
        for field in ("qty", "buy_price", "buy_amount"):
            r = client.post("/api/history/trades", json=dict(self.FIELDS, **{field: True}, confirm=True))
            self.assertEqual(r.status_code, 422, field)
        self.assertEqual(len(trade_db.load_all_trades()), 3)


class TestCashCheckToken(unittest.TestCase):
    """codex P0 / P1: the list's name survives no restart; a failure after the save."""
    KIS = {"deposit": 500000.0, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
           "dividend_error": "", "auto": False}

    def setUp(self):
        trade_db.init_db()

    def _checked(self, deposit) -> AssetState:
        state = AssetState(clock=_asset_clock("2026-12-17"), job=_db_job())
        with patch("services.account.fetch_kis_cash", return_value=(dict(self.KIS, deposit=deposit), "")):
            state.run_cash_check(None, [], unattended=False)
        return state

    def test_a_list_from_before_a_restart_is_refused(self):
        before = self._checked(500000.0)
        after = self._checked(800000.0)          # the server again, another check
        old = before.cash_pending()
        self.assertEqual(len(old["rows"]), 1)
        with self.assertRaises(LookupError):
            after.record_cash(old["token"], [{"checked": True, "values": None}])
        self.assertEqual(trade_db.load_cash_flows(), [])

    def test_a_failure_after_the_save_is_no_failure_of_the_save(self):
        state = self._checked(500000.0)
        row = dict(state.cash_pending()["rows"][0])
        row.pop("kind_label", None)
        with state._state_lock:
            state._set_pending([row, dict(row, date="2026-12-16")])
        token = state.cash_pending()["token"]
        real = asset_svc.cash_rows_still_proposed
        calls = {"n": 0}

        def second_fails(rows, kis, today):
            calls["n"] += 1
            if calls["n"] == 2:
                raise sqlite3.OperationalError("database is locked")
            return real(rows, kis, today)
        with patch("services.assets.cash_rows_still_proposed", side_effect=second_fails):
            out = state.record_cash(token, [{"checked": True, "values": None}, {"checked": False, "values": None}])
        self.assertEqual((out["saved"], out["recheck"]), (1, True))
        self.assertEqual(len(trade_db.load_cash_flows()), 1)
        after = state.cash_pending()
        self.assertEqual(after["rows"], [])
        self.assertNotEqual(after["token"], token)


class TestSnapshotToken(unittest.TestCase):
    """codex P0 / gemini P1: 마감 갱신 against what the window showed, dicts replaced."""

    def setUp(self):
        trade_db.init_db()
        self.state = AssetState(clock=_asset_clock("2026-12-17"), job=_db_job())
        trade_db.add_cash_flows([{"date": "2026-11-02", "kind": "deposit", "amount": 1000.0}])
        self.state.refresh()
        result = self.state.result
        closed = next(w for w in result["weekly"] if asset_svc.week_closed(w["date"], "2026-12-17"))
        self.key = asset_svc.week_key(closed["date"])
        self.closed = closed
        result["snapshot_diffs"] = {self.key: dict(asset_svc.snapshot_of(closed), total=1099.0)}

    def test_a_result_changed_since_is_refused(self):
        token = self.state.view()["view"]["diffs_token"]
        self.state.result["snapshot_diffs"] = {self.key: dict(asset_svc.snapshot_of(self.closed), total=1599.0)}
        with self.assertRaises(LookupError):
            self.state.accept_snapshot_diffs([self.key], token)
        self.assertNotIn(self.key, trade_db.load_weekly_snapshots())

    def test_the_shown_token_saves_and_replaces_the_dicts(self):
        old = self.state.result
        old_diffs = old["snapshot_diffs"]
        token = self.state.view()["view"]["diffs_token"]
        self.assertEqual(self.state.accept_snapshot_diffs([self.key], token), 1)
        self.assertIsNot(self.state.result, old)
        self.assertIn(self.key, old_diffs)                 # a reader of the old result saw no change
        self.assertEqual(self.state.result["snapshot_diffs"], {})
        self.assertIn(self.key, trade_db.load_weekly_snapshots())


class TestLedgerConflicts(unittest.TestCase):
    """codex P0: an edit or delete against a row another window changed or deleted."""

    def setUp(self):
        trade_db.init_db()
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 1000.0, "memo": "a"}])
        self.row = trade_db.load_cash_flows()[0]
        self.read = {k: self.row[k] for k in ("date", "kind", "amount", "name", "memo")}
        app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False,
                         assets=AssetState(job=_db_job()))
        self.client = TestClient(app)
        self.client.post("/api/login", json={"password": "pw"})

    def test_an_edit_on_an_old_reading_is_refused(self):
        rid = self.row["id"]
        ok = self.client.put(f"/api/ledger/{rid}", json=dict(self.read, amount=2000, read=self.read))
        self.assertEqual(ok.status_code, 200)
        stale = self.client.put(f"/api/ledger/{rid}", json=dict(self.read, memo="b", read=self.read))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(trade_db.load_cash_flows()[0]["amount"], 2000.0)      # the first change stays
        gone = self.client.post("/api/ledger/delete", json={"ids": [rid], "read": [self.read]})
        self.assertEqual(gone.status_code, 409)
        self.assertEqual(len(trade_db.load_cash_flows()), 1)

    def test_a_deleted_row_cannot_be_edited(self):
        rid = self.row["id"]
        self.assertEqual(self.client.post("/api/ledger/delete", json={"ids": [rid], "read": [self.read]}).status_code, 200)
        r = self.client.put(f"/api/ledger/{rid}", json=dict(self.read, read=self.read))
        self.assertEqual(r.status_code, 409)
        with self.assertRaises(trade_db.CashFlowConflict):
            trade_db.update_cash_flow(rid, self.read)          # even without the reading

    def test_true_is_no_amount(self):
        r = self.client.post("/api/ledger", json={"date": "2026-12-02", "kind": "deposit", "amount": True})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(len(trade_db.load_cash_flows()), 1)


class TestDepositSave(unittest.TestCase):
    """codex / gemini P1: 예수금 that could not be saved is not shown as saved."""

    def setUp(self):
        trade_db.init_db()
        app_settings.set_value(app_settings.KEY_DEPOSIT, "100,000")
        self.state = HistoryState(None)

    def test_false_and_oserror_keep_the_old_value(self):
        for failure in ({"return_value": False}, {"side_effect": OSError("disk full")}):
            with patch("app_settings.set_value", **failure):
                text = self.state._set_deposit(200000.0)
            self.assertIn("저장하지 못해", text)
            self.assertEqual(self.state.deposit(), 100000.0)


class TestKisApplyToken(unittest.TestCase):
    """codex P1: browser A's old token must not drop browser B's newer preview."""

    def setUp(self):
        _seed()
        patcher = patch("services.account.PositionPriceJob.run_job", _prices)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assets = MagicMock()
        self.assets.run_cash_check.return_value = {"pending": 0}
        self.state = _loaded(self.assets)

    def test_the_newer_preview_stays(self):
        fills = [ex("2026-12-16", "7", "035720", "buy", 4, 50000.0, name="카카오")]
        with patch("services.account.fetch_kis_account", return_value=_kis(fills)):
            a = self.state.kis_preview()
            b = self.state.kis_preview()
        with self.assertRaises(LookupError):
            self.state.kis_apply(a["token"])
        self.assertEqual(self.state.kis_apply(b["token"])["applied"], 1)
        with self.assertRaises(LookupError):
            self.state.kis_apply(b["token"])
        self.assertEqual(len([t for t in trade_db.load_all_trades() if t["ticker"] == "035720"]), 1)

    def test_now_is_the_states_clock(self):
        self.assertEqual(HistoryState(None, clock=lambda: dt.datetime(2026, 1, 2)).now(), dt.datetime(2026, 1, 2))


class TestApplyMarketsParts(_TempSettings):
    """gemini P1: a switched-off market's failure goes; a failed load checks the network."""

    def _state(self, network_ok=lambda: True):
        state = UniverseState(("KOSPI", "S&P500"), network_ok=network_ok)
        state.rows = [{"ticker": "^KS11", "market": "Index", "is_index": True},
                      {"ticker": "005930", "market": "KOSPI"}]
        state.loaded, state.version = True, 1
        return state

    def test_switching_off_a_failed_market_ends_its_retry(self):
        state = self._state()
        with patch("services.universe.load_universe", return_value=([], ["S&P500"])):
            state.apply_markets()
        self.assertEqual(state.retry_status()["failed_parts"], ["S&P500"])
        state.set_markets(("KOSPI",))
        state.apply_markets()
        status = state.retry_status()
        self.assertEqual((status["failed_parts"], status["next_retry_at"]), ([], None))
        self.assertEqual(state.error, "")

    def test_a_load_without_the_network_is_marked(self):
        state = self._state(network_ok=lambda: False)
        with patch("services.universe.load_universe", return_value=([], ["S&P500"])):
            state.apply_markets()
        self.assertTrue(state.retry_status()["network_down"])


class TestMarketsRouteOrder(_TempSettings):
    """gemini P1: two requests at once leave the file and the state alike."""

    def test_the_last_request_wins_in_both(self):
        from services import highlights as hl
        state = UniverseState(("KOSPI",))
        state.loaded = True
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=False)
        real = hl.save_markets

        def slow_first(markets):
            if list(markets) == ["KOSDAQ"]:
                time.sleep(0.3)
            return real(markets)

        async def run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                await client.post("/api/login", json={"password": "pw"})
                first = asyncio.create_task(client.post("/api/universe/markets", json={"markets": ["KOSDAQ"]}))
                await asyncio.sleep(0.05)
                second = asyncio.create_task(client.post("/api/universe/markets", json={"markets": ["S&P500"]}))
                await asyncio.gather(first, second)
                for task in list(app.state.background_tasks):
                    task.cancel()
        with patch("services.highlights.save_markets", side_effect=slow_first), \
                patch("services.universe.load_universe", return_value=([], [])):
            asyncio.run(run())
        self.assertEqual(self.read()["markets"], ["S&P500"])
        self.assertEqual(state.markets, ("S&P500",))


class TestHubSendsOneAtATime(unittest.TestCase):
    """gemini P1: a broadcast waits for the connect's first notices on that socket."""

    def test_a_broadcast_waits_for_the_socket(self):
        sent = []

        class Socket:
            async def send_json(self, message):
                sent.append(message)

            async def close(self):
                pass

        async def run():
            hub = Hub(send_timeout=2.0)
            ws = Socket()
            hub.add(ws)
            async with hub.lock(ws):
                task = asyncio.create_task(hub.broadcast({"type": "x"}))
                await asyncio.sleep(0.05)
                self.assertEqual(sent, [])              # held while the first notices go
                await ws.send_json({"type": "first"})
            await task
            self.assertIn(ws, hub.sockets)
        asyncio.run(run())
        self.assertEqual(sent, [{"type": "first"}, {"type": "x"}])


if __name__ == "__main__":
    unittest.main()
