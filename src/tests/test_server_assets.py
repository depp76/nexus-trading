"""tests/test_server_assets.py — the web Dashboard and Total Asset (roadmap 4-1 step 3,
2026-12-17): services.dashboard / services.assets (what the desktop tabs do between a
result and the screen), server.assets_state.AssetState and the routes of
server/routes_assets.py. No network: the asset job and the KIS calls are stand-ins;
portfolio.db is the test's own (conftest)."""
import datetime as dt
import math
import sqlite3
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import trade_db
from portfolio.assets_calc import build, week_key
from server.app import create_app
from server.assets_state import AssetState
from server.auth import Auth
from server.state import UniverseState
from services import assets as svc
from services import dashboard
from tests.test_assets_trend_calc import FLOWS, FX, KOSPI, PRICES, TRADES

TODAY = "2026-01-16"
INDEX_ROWS = [
    {"ticker": "^KS11", "is_index": True, "price": 2612.35, "changes": {"1d": 0.83},
     "pulse": {"ratio": 0.796, "rise": 700, "steady": 50, "fall": 130, "foreign": 3083.0, "institutional": -1200.0,
               "program": 0.0}},
    {"ticker": "^KQ11", "is_index": True, "price": 870.1, "changes": {"1d": -0.004}},
    {"ticker": "^TNX", "is_index": True, "price": 4.253, "changes": {"1d": 3.2}, "change_mode": "bp", "currency": "%",
     "yield_curve": {"date": "2026-12-16", "tenors": ["3M", "2Y", "10Y"], "curve": [4.5, 4.0, 4.25],
                     "month_ago": {"date": "2026-11-16", "curve": [4.6, 4.1, 4.2]}}},
    {"ticker": "CL=F", "is_index": True, "price": 71.2, "changes": {"1d": -0.45}, "change_mode": "abs", "currency": "$"},
    {"ticker": "005930", "market": "KOSPI", "price": 70000.0},
]


def _inputs() -> dict:
    return {"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX}


def _clock(day: str = TODAY):
    return lambda: dt.datetime.fromisoformat(day + "T10:00:00")


def _db_job():
    """An asset job that reads the test's ledger (no trades, no prices)."""
    def job():
        return {"flows": trade_db.load_cash_flows(), "trades": [], "prices": {}, "kospi": dict(KOSPI),
                "fx": dict(FX), "fx_source": "base", "splits": {},
                "snapshots": trade_db.load_weekly_snapshots()}, ""
    return job


class TestDashboardView(unittest.TestCase):
    def test_market_strips_are_the_desktop_s_cells(self):
        view = dashboard.market_view(INDEX_ROWS)
        self.assertEqual([[[c["key"] for c in group] for group in strip] for strip in view["strips"]],
                         [[["^KS11", "^KQ11", ""], ["VKOSPI", "KRW=X", "KR3YT"],
                           ["breadth", "foreign", "institutional", "futures", "program"]],
                          [["^GSPC", "^IXIC", "^DJI"], ["^VIX", "DX-Y.NYB", "^TNX"], ["curve", "^SOX", "CL=F"]]])
        cells = {c["key"]: c for strip in view["strips"] for group in strip for c in group}
        self.assertEqual((cells["^KS11"]["value"], cells["^KS11"]["sub"], cells["^KS11"]["sub_sign"]),
                         ("2,612.35", "+0.83%", 1))
        # docs/ui.md 8.73: a change shown as 0 has no color.
        self.assertEqual((cells["^KQ11"]["sub"], cells["^KQ11"]["sub_sign"]), ("-0.00%", 0))
        self.assertEqual((cells["^TNX"]["value"], cells["^TNX"]["sub"]), ("4.25%", "+3.2bp"))
        self.assertEqual((cells["CL=F"]["value"], cells["CL=F"]["sub"], cells["CL=F"]["sub_sign"]),
                         ("$71.20", "-$0.45", -1))
        self.assertEqual((cells["^GSPC"]["value"], cells["^GSPC"]["sub"]), ("-", "-"))       # no row
        self.assertEqual(cells["breadth"]["parts"], [{"text": "79.6%", "sign": 1}, {"text": "-", "sign": 0}])
        self.assertEqual(cells["foreign"]["parts"], [{"text": "+3,083", "sign": 1}, {"text": "-", "sign": 0}])
        self.assertEqual(cells["institutional"]["parts"][0], {"text": "-1,200", "sign": -1})
        self.assertEqual(cells["program"]["parts"][0], {"text": "+0", "sign": 0})
        self.assertIn("700", cells["breadth"]["value_tip"])
        # The curve cell: 10Y-2Y +25bp, 10Y-3M -25bp (inverted), and the chart's lines.
        self.assertEqual(cells["curve"]["parts"], [{"text": "+25", "sign": 1}, {"text": "-25", "sign": -1}])
        self.assertEqual([(line["key"], line["date"]) for line in view["curve"]["lines"]],
                         [("now", "2026-12-16"), ("m1", "2026-11-16")])
        self.assertEqual(view["curve"]["tenors"], ["3M", "2Y", "10Y"])

    def test_no_rows_is_dashes_not_an_error(self):
        view = dashboard.market_view(None)
        cells = [c for strip in view["strips"] for group in strip for c in group if c["kind"] == "index"]
        self.assertEqual({c["value"] for c in cells}, {"-"})
        self.assertIsNone(view["curve"])

    def test_asset_view_is_the_kpi_fill_and_the_chart_series(self):
        from portfolio.dashboard_calc import asset_series, composition, perf_series
        from services.asset_kpis import fill_asset_kpis
        result = build(_inputs(), TODAY)
        view, cache = dashboard.asset_view(result, TODAY)
        want = {}
        fill_asset_kpis(lambda key, text, color=None, tooltip=None: want.__setitem__(key, (text, color, tooltip or "")),
                        result, TODAY)
        got = {c["key"]: (c["text"], c["color"], c["tooltip"]) for strip in (view["wealth"], view["perf"])
               for group in strip for c in group}
        self.assertEqual(got, want)
        self.assertEqual([len(g) for g in view["wealth"]], [5, 2, 2])
        self.assertEqual([len(g) for g in view["perf"]], [3, 3, 1])
        self.assertEqual({c["key"] for g in view["wealth"] for c in g if c["ledger"]}, {"principal", "withdrawal"})
        self.assertEqual(view["assets"], asset_series(result, dashboard.AXIS_START))
        self.assertEqual(view["returns"], perf_series(result))
        comp = composition(result)
        self.assertEqual((view["composition"]["kind"], view["composition"]["total"]), (comp["kind"], comp["total"]))
        self.assertEqual([p["key"] for p in view["composition"]["parts"]], ["stocks", "cash", "cma"])
        self.assertEqual(view["valued"], result["summary"]["date"])
        # The weekly MWR is kept while the daily rows stay the same.
        with patch("services.dashboard.mwr_series") as solve:
            again, cache2 = dashboard.asset_view(result, TODAY, cache)
        solve.assert_not_called()
        self.assertEqual((again["returns"], cache2), (view["returns"], cache))

    def test_asset_view_without_a_result_is_dashes(self):
        view, _cache = dashboard.asset_view(None, TODAY)
        self.assertEqual({c["text"] for strip in (view["wealth"], view["perf"]) for g in strip for c in g}, {"-"})
        self.assertFalse(view["has_result"])
        self.assertIsNone(view["composition"])

    def test_kpi_colors_are_names_for_the_web_and_hex_for_the_desktop(self):
        from services.asset_kpis import fill_asset_kpis
        result = build(_inputs(), TODAY)
        result["summary"].update(total_pl=0.2, mwr_cum=0.0006)
        got = {}
        fill_asset_kpis(lambda key, text, color=None, tooltip=None: got.__setitem__(key, (text, color)), result, TODAY)
        self.assertEqual(got["total_pl"], ("+0", None))
        self.assertEqual(got["mwr_cum"], ("+0.1%", "profit"))


class TestAssetsView(unittest.TestCase):
    def test_rows_breakdown_and_notes(self):
        result = build(_inputs(), TODAY)
        view = svc.assets_view(result)
        table = result["table"]
        self.assertEqual([r["date"] for r in view["table"]], [w["date"] for w in table])
        last, src = view["table"][-1], table[-1]
        for key in ("total", "twr", "kospi_cum", "principal", "principal_usd", "fx", "week_change", "week_flow"):
            self.assertEqual(last[key], src.get(key), key)
        self.assertIn("진행 중인 주", last["note"])
        self.assertEqual([r["lead"] for r in view["table"]], [bool(w.get("lead")) for w in table])
        for row in view["table"]:
            self.assertEqual("장부 첫 기록 전" in row["note"], row["lead"])
        self.assertEqual(view["months"][0]["label"], "전체")
        self.assertEqual(view["months"][0]["sum"], result["breakdown"]["total"]["sum"])
        self.assertEqual([m["label"] for m in view["months"][1:]],
                         [("2025년 이전" if r["month"] == "before" else r["month"])
                          for r in reversed(result["breakdown"]["months"])])
        self.assertEqual(view["stocks"], result["breakdown"]["stocks"])
        self.assertTrue(view["rate_label"].startswith("매매기준율: "))
        self.assertIsNone(svc.assets_view(None))

    def test_a_closed_week_that_differs_is_marked_and_listed(self):
        result = build(_inputs(), TODAY)
        closed = next(w for w in result["weekly"] if svc.week_closed(w["date"], TODAY))
        key = week_key(closed["date"])
        snap = dict(svc.snapshot_of(closed), total=closed["total"] - 1000.0, saved_at="2026-01-05T09:00:00")
        result["snapshots"] = {key: snap}
        result["snapshot_diffs"] = {key: snap}
        view = svc.assets_view(result)
        row = next(r for r in view["table"] if r["date"] == closed["date"])
        self.assertTrue(row["warn"])
        self.assertIn("차이 +1,000", row["diff_tip"])
        self.assertIn("다름", row["note"])
        self.assertEqual(view["diffs"], [{"week": key, "date": closed["date"], "saved": snap["total"],
                                          "now": closed["total"]}])

    def test_accept_snapshot_diffs_saves_the_current_values(self):
        trade_db.init_db()
        result = build(_inputs(), TODAY)
        closed = next(w for w in result["weekly"] if svc.week_closed(w["date"], TODAY))
        key = week_key(closed["date"])
        result["snapshot_diffs"] = {key: dict(svc.snapshot_of(closed), total=1.0)}
        self.assertEqual(svc.accept_snapshot_diffs(result, ["1999-W01"]), (0, None))   # not a week the user saw
        token = svc.snapshot_token(result)
        with self.assertRaises(LookupError):                                       # not what the page showed
            svc.accept_snapshot_diffs(result, [key], "other")
        n, fields = svc.accept_snapshot_diffs(result, [key], token)
        self.assertEqual(n, 1)
        self.assertEqual(fields["snapshot_diffs"], {})
        self.assertIn(key, result["snapshot_diffs"])           # the result is not changed in place
        self.assertEqual(trade_db.load_weekly_snapshots()[key]["total"], closed["total"])


class TestCashFlowRules(unittest.TestCase):
    """CashFlowDialog's rules, checked by the server for a typed entry."""

    def test_check_cash_flow(self):
        ok = {"date": "2026-01-10", "kind": "deposit", "amount": "1,234,567", "name": " x ", "memo": ""}
        self.assertEqual(svc.check_cash_flow(ok, TODAY),
                         ({"date": "2026-01-10", "kind": "deposit", "amount": 1234567.0, "name": "x", "memo": ""}, ""))
        for change, text in (({"date": "2026-01-17"}, "오늘까지만"), ({"date": "nope"}, "YYYY-MM-DD"),
                             ({"amount": "0"}, "금액을 입력"), ({"amount": "1e9"}, "금액을 입력"),
                             ({"amount": "nan"}, "금액을 입력"), ({"amount": math.inf}, "금액을 입력"),
                             ({"amount": True}, "금액을 입력"), ({"amount": "-5"}, "양수로"),
                             ({"kind": "gift"}, "종류")):
            values, why = svc.check_cash_flow(dict(ok, **change), TODAY)
            self.assertIsNone(values, change)
            self.assertIn(text, why, change)
        # Income may be negative (a tax withheld); a number is taken as it is.
        values, why = svc.check_cash_flow(dict(ok, kind="dividend", amount=-12.5), TODAY)
        self.assertEqual((values["amount"], why), (-12.5, ""))

    def test_commas_only_as_thousands_separators(self):
        # code review/codex.md 2026-12-19: every comma was stripped before the check.
        for text in ("12,50", "1,2,3", ",123", "1,23", "1234,567", "1,234,", "1,,234"):
            self.assertIsNone(svc.parse_amount(text), text)
        self.assertEqual(svc.parse_amount("1,234.50"), 1234.5)
        self.assertEqual(svc.parse_amount("-1,234"), -1234.0)
        self.assertEqual(svc.parse_amount("1234"), 1234.0)

    def test_a_huge_int_amount_is_no_amount(self):
        # codex.md 2026-12-19: math.isfinite(10**400) raised OverflowError -> 500.
        ok = {"date": "2026-01-10", "kind": "deposit", "amount": 10 ** 400, "name": "", "memo": ""}
        values, why = svc.check_cash_flow(ok, TODAY)
        self.assertIsNone(values)
        self.assertIn("금액을 입력", why)

    def test_a_date_before_1900_is_refused(self):
        # codex.md 2026-12-19: 0001-01-01 later overflowed Total Asset's start - 10 days.
        ok = {"date": "0001-01-01", "kind": "deposit", "amount": "1,000", "name": "", "memo": ""}
        values, why = svc.check_cash_flow(ok, TODAY)
        self.assertIsNone(values)
        self.assertIn("1900-01-01", why)
        self.assertIsNotNone(svc.check_cash_flow(dict(ok, date="1900-01-01"), TODAY)[0])

    def test_the_dialog_uses_the_same_parser(self):
        from services.assets import parse_amount
        self.assertIs(parse_amount, svc.parse_amount)


class TestAssetState(unittest.TestCase):
    def setUp(self):
        trade_db.init_db()

    def test_refresh_builds_saves_closed_weeks_and_counts_changes(self):
        calls = []

        def job():
            calls.append(1)
            return dict(_inputs(), snapshots=trade_db.load_weekly_snapshots()), ""
        state = AssetState(clock=_clock(), job=job)
        self.assertEqual(state.notice(), {"type": "assets", "version": 0, "error": "", "pending": 0})
        self.assertTrue(state.refresh())
        self.assertEqual(state.version, 1)
        saved = trade_db.load_weekly_snapshots()
        closed = [week_key(w["date"]) for w in state.result["weekly"] if svc.week_closed(w["date"], TODAY)]
        self.assertTrue(closed)
        self.assertEqual(sorted(saved), sorted(closed))                 # every closed week was frozen (8.59)
        first_update = state.updated_at
        self.assertFalse(state.refresh())                               # the same numbers: no new version
        self.assertEqual((state.version, state.updated_at), (1, first_update))
        self.assertEqual(len(calls), 2)

    def test_a_failed_refresh_keeps_the_result_and_says_why(self):
        answers = [(dict(_inputs()), ""), ({}, "no network"), (dict(_inputs()), "")]
        state = AssetState(clock=_clock(), job=lambda: answers.pop(0))
        state.refresh()
        result = state.result
        self.assertFalse(state.refresh())
        self.assertIs(state.result, result)
        self.assertEqual((state.error, state.notice()["error"]), ("no network", "no network"))
        state.refresh()
        self.assertEqual(state.error, "")                               # the recovery clears it

    def test_a_refresh_asked_for_while_one_runs_runs_once_more(self):
        import threading
        started, go, runs = threading.Event(), threading.Event(), []

        def job():
            runs.append(1)
            started.set()
            go.wait(5)
            return dict(_inputs()), ""
        state = AssetState(clock=_clock(), job=job)
        worker = threading.Thread(target=state.refresh)
        worker.start()
        self.assertTrue(started.wait(5))
        self.assertFalse(state.refresh())                               # asked while the first reads
        go.set()
        worker.join(5)
        self.assertEqual(len(runs), 2)

    def test_a_stopped_job_changes_nothing(self):
        state = AssetState(clock=_clock(), job=lambda: None)
        self.assertFalse(state.refresh())
        self.assertEqual((state.version, state.error, state.result), (0, "", None))

    def test_cash_check_pending_rows_and_their_record(self):
        state = AssetState(clock=_clock("2026-12-17"), job=_db_job())
        kis = {"deposit": 500000.0, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
               "dividend_error": "", "auto": False}
        with patch("services.account.fetch_kis_cash", return_value=(kis, "")) as fetch:
            out = state.run_cash_check(None, ["005930"], unattended=False)
        self.assertEqual(fetch.call_args.args[0], ["005930"])
        self.assertEqual((out["error"], out["pending"], out["saved"]), ("", 1, 0))
        pending = state.cash_pending()
        self.assertEqual([(r["kind"], r["amount"], r["kind_label"]) for r in pending["rows"]],
                         [("deposit", 500000.0, "입금")])
        self.assertIn("주식 계좌 예수금 500,000", pending["summary"])
        self.assertEqual(state.notice()["pending"], 1)
        with self.assertRaises(LookupError):                            # not the list the page showed
            state.record_cash("other", [{"checked": True, "values": None}])
        with self.assertRaises(ValueError):                             # an edit the ledger cannot hold
            state.record_cash(pending["token"], [{"checked": True, "values": {
                "date": "2026-12-17", "kind": "deposit", "amount": "-1", "name": "", "memo": ""}}])
        self.assertEqual(trade_db.load_cash_flows(), [])
        out = state.record_cash(pending["token"], [{"checked": True, "values": None}])
        self.assertEqual(out, {"saved": 1, "dropped": 0, "recheck": False})
        flows = trade_db.load_cash_flows()
        self.assertEqual([(f["kind"], f["amount"], f["source"]) for f in flows], [("deposit", 500000.0, "kis_check")])
        self.assertTrue(flows[0]["ext_key"].startswith("kis_check:2026-12-17:deposit:500000"))
        self.assertEqual(state.cash_pending()["rows"], [])

    def test_an_unticked_row_stays_and_a_row_the_ledger_explains_is_dropped(self):
        state = AssetState(clock=_clock("2026-12-17"), job=_db_job())
        kis = {"deposit": 500000.0, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
               "dividend_error": "", "auto": False}
        with patch("services.account.fetch_kis_cash", return_value=(kis, "")):
            state.run_cash_check(None, [], unattended=False)
        gen = state.cash_pending()["token"]
        self.assertEqual(state.record_cash(gen, [{"checked": False, "values": None}]),
                         {"saved": 0, "dropped": 0, "recheck": False})
        self.assertEqual(len(state.cash_pending()["rows"]), 1)
        # Recorded by hand meanwhile: the ticked row is no longer proposed, so it is not saved twice.
        trade_db.add_cash_flows([{"date": "2026-12-17", "kind": "deposit", "amount": 500000.0}])
        gen = state.cash_pending()["token"]
        self.assertEqual(state.record_cash(gen, [{"checked": True, "values": None}]),
                         {"saved": 0, "dropped": 1, "recheck": False})
        self.assertEqual(len(trade_db.load_cash_flows()), 1)

    def test_an_unattended_check_records_interest_itself(self):
        state = AssetState(clock=_clock("2026-12-17"), job=_db_job())
        kis = {"deposit": 1200.0, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
               "dividend_error": "", "auto": True}
        with patch("services.account.fetch_kis_cash", return_value=(kis, "")):
            out = state.run_cash_check(None, [], unattended=True)
        self.assertEqual((out["saved"], out["pending"]), (1, 0))
        self.assertEqual([(f["kind"], f["amount"]) for f in trade_db.load_cash_flows()], [("interest", 1200.0)])

    def test_the_cash_check_reads_only_what_the_import_did_not(self):
        """docs/ui.md 8.226: the deposit asked for twice within a second drew EGW00215."""
        nan = float("nan")
        both = {"deposit": 1200.0, "cma": 0.0, "cma_error": ""}
        for given, deposits, cmas in ((None, 1, 1), (both, 0, 0),
                                      (dict(both, cma=nan, auto=True), 0, 1),          # the unattended import
                                      (dict(both, cma=nan, cma_error="KIS 500"), 0, 1),
                                      (dict(both, deposit=nan), 1, 0), (dict(both, deposit=nan, cma=nan), 1, 1)):
            state = AssetState(clock=_clock("2026-12-17"), job=_db_job())
            with self.subTest(given=given), \
                    patch("data_fetcher.fetch_account_balance", return_value={"deposit": 1200.0}) as deposit, \
                    patch("data_fetcher.fetch_cma_balance", return_value=0.0) as cma, \
                    patch("data_fetcher.fetch_kis_period_rights", return_value=[]), \
                    patch("data_fetcher.get_krx_sessions", return_value=[]):
                out = state.run_cash_check(given, [], unattended=False)
                self.assertEqual((deposit.call_count, cma.call_count), (deposits, cmas))
                self.assertEqual(out["error"], "")
                self.assertIn("주식 계좌 예수금 1,200", out["summary"])

    def test_a_failed_kis_read_is_an_error_text(self):
        state = AssetState(clock=_clock(), job=_db_job())
        with patch("services.account.fetch_kis_cash", return_value=({"auto": False}, "KIS 500")):
            self.assertEqual(state.run_cash_check(None, [], False)["error"], "KIS 500")

    def test_ledger_details_add_the_dividend_schedule_to_the_memo(self):
        trade_db.upsert_trade({"company": "삼성전자", "ticker": "005930", "market": "KOSPI", "buy_date": "2026-01-02",
                               "buy_price": 70000.0, "qty": 10.0, "buy_amount": 700000.0})
        trade_db.add_cash_flows([{"date": "2026-04-17", "kind": "dividend", "amount": 3610.0, "name": "삼성전자"}])
        state = AssetState(clock=_clock("2026-12-17"), job=_db_job())
        plain = state.ledger()
        self.assertEqual(plain["rows"][0]["memo_text"], "삼성전자")
        self.assertEqual(plain["dividend_days"], {"005930": ["2026-04-17"]})
        schedule = {"005930": [{"pay_date": "2026-04-17", "record_date": "2026-03-31", "per_share": 361.0}]}
        with patch("services.account.fetch_dividend_schedules", return_value=(schedule, "")) as fetch:
            detailed = state.ledger(details=True)
        fetch.assert_called_once_with({"005930": ["2026-04-17"]})
        self.assertEqual(detailed["rows"][0]["memo_text"], "삼성전자 · 10주 × 361원")


def _wait(app, seconds: float = 5.0) -> None:
    """Until the background steps the routes started are done."""
    end = time.monotonic() + seconds
    while app.state.background_tasks and time.monotonic() < end:
        time.sleep(0.01)
    assert not app.state.background_tasks


class TestAssetRoutes(unittest.TestCase):
    def setUp(self):
        trade_db.init_db()
        self.universe = UniverseState(("KOSPI",))
        self.universe.rows, self.universe.loaded, self.universe.version = INDEX_ROWS, True, 3
        self.assets = AssetState(clock=_clock("2026-12-17"), job=_db_job())
        self.app = create_app(self.universe, Auth(password="pw", secret="s"), start_loop=False, assets=self.assets)
        self._ctx = TestClient(self.app)
        self.client = self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)

    def _login(self):
        self.assertEqual(self.client.post("/api/login", json={"password": "pw"}).status_code, 200)

    def test_every_route_needs_the_session(self):
        for method, path in (("get", "/api/dashboard"), ("get", "/api/assets"), ("get", "/api/ledger"),
                             ("get", "/api/cash-check"), ("post", "/api/cash-check/run")):
            self.assertEqual(getattr(self.client, method)(path).status_code, 401, path)
        entry = {"date": "2026-12-01", "kind": "deposit", "amount": 1000}
        self.assertEqual(self.client.post("/api/ledger", json=entry).status_code, 401)
        self.assertEqual(self.client.put("/api/ledger/1", json=entry).status_code, 401)
        self.assertEqual(self.client.post("/api/ledger/delete", json={"ids": [1]}).status_code, 401)
        self.assertEqual(self.client.post("/api/assets/snapshots", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/cash-check/record", json={"token": "x", "picks": []}).status_code, 401)
        self.assertEqual(trade_db.load_cash_flows(), [])

    def test_dashboard_has_both_halves(self):
        self._login()
        got = self.client.get("/api/dashboard").json()
        self.assertEqual(got["market"]["strips"][0][0][0]["value"], "2,612.35")
        self.assertEqual((got["market"]["loaded"], got["market"]["version"]), (True, 3))
        self.assertEqual((got["assets"]["has_result"], got["assets"]["loaded"]), (False, False))
        self.assertEqual(got["assets"]["wealth"][0][0]["text"], "-")
        self.assets.refresh()
        got = self.client.get("/api/dashboard").json()
        self.assertTrue(got["assets"]["has_result"])
        self.assertEqual(got["assets"]["version"], 1)

    def test_ledger_add_edit_delete_and_the_recomputation(self):
        self._login()
        with self.client.websocket_connect("/ws") as ws:
            # At the connect every state says where it stands.
            first = {}
            while "assets" not in first:
                heard = ws.receive_json()
                first[heard["type"]] = heard
            self.assertEqual(first["assets"], {"type": "assets", "version": 0, "error": "", "pending": 0})
            res = self.client.post("/api/ledger", json={"date": "2026-12-01", "kind": "deposit",
                                                        "amount": "10,000,000", "memo": "첫 입금"})
            self.assertEqual(res.status_code, 200)
            # The write is followed by a recomputation, announced when it is done.
            heard = ws.receive_json()
            while heard["type"] != "assets":
                heard = ws.receive_json()
            self.assertEqual(heard, {"type": "assets", "version": 1, "error": "", "pending": 0})
        _wait(self.app)
        ledger = self.client.get("/api/ledger").json()
        self.assertEqual([(r["date"], r["kind_label"], r["amount"], r["principal"], r["memo_text"])
                          for r in ledger["rows"]], [("2026-12-01", "입금", 10000000.0, 10000000.0, "첫 입금")])
        self.assertEqual(ledger["totals"]["principal"], 10000000.0)
        self.assertEqual([k["key"] for k in ledger["kinds"]], list(trade_db.CASH_FLOW_KINDS))
        self.assertEqual(trade_db.load_cash_flows()[0]["source"], "manual")
        view = self.client.get("/api/assets").json()
        self.assertEqual((view["version"], view["view"]["table"][-1]["principal"]), (1, 10000000.0))
        row_id = ledger["rows"][0]["id"]
        res = self.client.put(f"/api/ledger/{row_id}", json={"date": "2026-12-02", "kind": "deposit", "amount": 5000})
        self.assertEqual(res.status_code, 200)
        _wait(self.app)
        self.assertEqual([(f["date"], f["amount"]) for f in trade_db.load_cash_flows()], [("2026-12-02", 5000.0)])
        self.assertEqual(self.client.post("/api/ledger/delete", json={"ids": [row_id]}).json(),
                         {"ok": True, "deleted": 1})
        _wait(self.app)
        self.assertEqual(trade_db.load_cash_flows(), [])

    def test_a_bad_entry_is_refused_with_the_dialog_s_text(self):
        self._login()
        for entry, text in (({"date": "2026-12-18", "kind": "deposit", "amount": 1}, "오늘까지만"),
                            ({"date": "2026-12-01", "kind": "withdrawal", "amount": -5}, "양수로"),
                            ({"date": "2026-12-01", "kind": "deposit", "amount": "abc"}, "금액을 입력")):
            res = self.client.post("/api/ledger", json=entry)
            self.assertEqual(res.status_code, 422, entry)
            self.assertIn(text, res.json()["detail"])
            self.assertEqual(self.client.put("/api/ledger/1", json=entry).status_code, 422)
        self.assertEqual(trade_db.load_cash_flows(), [])

    def test_a_db_failure_is_a_503_not_a_crash(self):
        self._login()
        with patch("trade_db.add_cash_flows", side_effect=sqlite3.OperationalError("database is locked")):
            res = self.client.post("/api/ledger", json={"date": "2026-12-01", "kind": "deposit", "amount": 1})
        self.assertEqual(res.status_code, 503)
        self.assertIn("locked", res.json()["detail"])

    def test_snapshots_route_accepts_the_weeks_shown(self):
        self._login()
        self.assets._job = lambda: (dict(_inputs(), snapshots=trade_db.load_weekly_snapshots()), "")
        self.assets._clock = _clock()
        self.assets.refresh()
        closed = next(w for w in self.assets.result["weekly"] if svc.week_closed(w["date"], TODAY))
        key = week_key(closed["date"])
        self.assets.result["snapshot_diffs"] = {key: dict(svc.snapshot_of(closed), total=1.0)}
        self.assertEqual(len(self.client.get("/api/assets").json()["view"]["diffs"]), 1)
        self.assertEqual(self.client.post("/api/assets/snapshots", json={"weeks": [key]}).json(),
                         {"ok": True, "saved": 1})
        self.assertEqual(self.client.get("/api/assets").json()["view"]["diffs"], [])

    def test_cash_check_run_and_record(self):
        self._login()
        kis = {"deposit": 500000.0, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
               "dividend_error": "", "auto": False}
        with patch("services.account.fetch_kis_cash", return_value=(kis, "")):
            out = self.client.post("/api/cash-check/run").json()
        self.assertEqual((out["error"], out["pending"]), ("", 1))
        pending = self.client.get("/api/cash-check").json()
        self.assertEqual(len(pending["rows"]), 1)
        stale = self.client.post("/api/cash-check/record", json={"token": pending["token"] + "x",
                                                                 "picks": [{"checked": True}]})
        self.assertEqual(stale.status_code, 409)
        edit = {"date": "2026-12-16", "kind": "deposit", "amount": "500,000", "name": "", "memo": "급여"}
        res = self.client.post("/api/cash-check/record", json={"token": pending["token"],
                                                               "picks": [{"checked": True, "values": edit}]})
        self.assertEqual(res.json(), {"saved": 1, "dropped": 0, "recheck": False})
        _wait(self.app)
        self.assertEqual([(f["date"], f["memo"], f["source"]) for f in trade_db.load_cash_flows()],
                         [("2026-12-16", "급여", "kis_check")])
        self.assertEqual(self.client.get("/api/cash-check").json()["rows"], [])


class TestAssetsLoop(unittest.TestCase):
    def test_the_loop_computes_after_the_network_wait(self):
        trade_db.init_db()
        universe = UniverseState(("KOSPI",))
        assets = AssetState(job=_db_job())
        app = create_app(universe, Auth(password="pw", secret="s"), start_loop=True, assets=assets)
        with patch("services.network.wait_for_dns", return_value=True), \
                patch("services.network.dns_ready", return_value=True), \
                patch("services.universe.load_universe", return_value=([], [])), \
                patch("services.universe.index_members", return_value={}), \
                patch("services.backup.DailyBackup.due", return_value=False):
            with TestClient(app):
                end = time.monotonic() + 5
                while assets.version == 0 and time.monotonic() < end:
                    time.sleep(0.01)
        self.assertEqual(assets.version, 1)


if __name__ == "__main__":
    unittest.main()
