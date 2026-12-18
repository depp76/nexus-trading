"""tests/test_server_strategy.py — the web Strategy tab (roadmap 4-1 step 3, 2026-12-17):
services/strategy.py (the conditions, the request, the result as plain values, the
report), server/strategy_state.py StrategyState (one run at a time, progress, cancel,
a failure keeps the last result) and the routes of server/routes_strategy.py.
No network: the research runs on the synthetic dataset of the strategy tests, or a
stand-in runner."""
import dataclasses
import datetime as dt
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from server.strategy_state import HOLDOUT_SOURCE, HoldoutNotConfirmed, StrategyState
from services import strategy as svc
from strategy.common.prices import ResearchCancelled
from strategy.trend_following import DEV_END, ResearchRequest, run_research
from tests.strategy.trend_following.helpers import synthetic_dataset


def _clock():
    return dt.datetime(2026, 12, 17, 10, 0, 0)


_RESULT = None


def _result():
    """One research result on the synthetic dataset (A0 and C1, both cost choices' 1x)."""
    global _RESULT
    if _RESULT is None:
        ds = synthetic_dataset()
        _RESULT = run_research(ds, ResearchRequest(start=dt.date(2021, 1, 4), variant_ids=("A0", "C1"),
                                                   cost_multipliers=(1.0,), run_event_study=False))
    return _RESULT


def _runner(result=None, before=None):
    """A run_research_job stand-in that records its call and gives `result`."""
    calls = []

    def run(req, progress=None, should_stop=None, source="", settings=None):
        calls.append({"req": req, "source": source, "settings": settings})
        if progress:
            progress("데이터 불러오는 중")
        if before:
            before(should_stop)
        return result if result is not None else _result()
    run.calls = calls
    return run


COND = {"variant_ids": ["C1", "A0"], "universe_size": 100, "min_liquidity_eok": 50, "max_positions": 8,
        "check_weekday": 1, "cost_choice": 1, "target_sharpe": 1.2}


class TestConditions(unittest.TestCase):
    def test_from_dict_orders_the_rules_and_checks_ranges(self):
        c = svc.TrendConditions.from_dict(COND)
        self.assertEqual(c.variant_ids, ("A0", "C1"))          # VARIANTS order
        self.assertEqual(c.params().min_avg_trading_value, 50e8)
        self.assertEqual(c.cost_multipliers(), (1.0,))
        for bad in ({"universe_size": 10}, {"max_positions": 99}, {"check_weekday": 5}, {"cost_choice": 2},
                    {"target_sharpe": 9}, {"target_sharpe": "nan"}, {"variant_ids": ["Z9"]},
                    {"variant_ids": "A0"}, {"universe_size": "many"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                svc.TrendConditions.from_dict({**COND, **bad})


    def test_request_flows_and_holdout(self):
        c = svc.TrendConditions.from_dict({**COND, "variant_ids": ["A3"]})
        req = svc.build_request(c, ["KOSDAQ", "KOSPI"], dt.date(2021, 1, 1), DEV_END)
        self.assertTrue(req.include_flows)
        self.assertFalse(req.allow_holdout)
        self.assertFalse(req.run_event_study)
        self.assertEqual(req.markets, ("KOSPI", "KOSDAQ"))
        req = svc.build_request(c, ["KOSPI"], dt.date(2021, 1, 1), DEV_END + dt.timedelta(days=1))
        self.assertTrue(req.allow_holdout)
        with self.assertRaises(ValueError):
            svc.build_request(c, [], dt.date(2021, 1, 1), DEV_END)
        with self.assertRaises(ValueError):
            svc.build_request(c, ["TSE"], dt.date(2021, 1, 1), DEV_END)

    def test_run_job_writes_the_ledger_with_the_source(self):
        """The load layer records the hold-out; the job only names the screen."""
        req = svc.build_request(svc.TrendConditions(variant_ids=("A0",)), ["KOSPI"], dt.date(2021, 1, 1),
                                dt.date(2025, 3, 31))
        with patch("services.strategy.load_dataset", return_value="ds") as load, \
                patch("services.strategy.run_research", return_value="res") as run:
            self.assertEqual(svc.run_research_job(req, source=HOLDOUT_SOURCE), "res")
        kw = load.call_args.kwargs
        self.assertTrue(kw["allow_holdout"])
        self.assertEqual(kw["holdout_record"], {"source": HOLDOUT_SOURCE, "variants": ["A0"],
                                                "cost_multipliers": [0.0, 1.0, 2.0]})
        self.assertIs(run.call_args.args[1], req)


    def test_run_job_adds_the_settings(self):
        req = svc.build_request(svc.TrendConditions(variant_ids=("A0",)), ["KOSPI"], dt.date(2021, 1, 1),
                                dt.date(2025, 3, 31))
        with patch("services.strategy.load_dataset", return_value="ds") as load, \
                patch("services.strategy.run_research", return_value="res"):
            svc.run_research_job(req, source=HOLDOUT_SOURCE, settings={"confirmed_at": "t"})
        self.assertEqual(load.call_args.kwargs["holdout_record"]["settings"], {"confirmed_at": "t"})


class TestResultValues(unittest.TestCase):
    def test_result_view(self):
        view = svc.result_view(_result())
        ids = {(r["id"], r["cost_mult"]) for r in view["runs"]}
        self.assertIn(("A0", 1.0), ids)
        self.assertIn(("BM1", 1.0), ids)
        a0 = next(r for r in view["runs"] if r["id"] == "A0")
        self.assertEqual(len(a0["dates"]), len(a0["nav"]))
        self.assertEqual(a0["summary"][:2], ["A0", "1x"])
        self.assertEqual(len(a0["summary"]), len(view["summary_headers"]))
        self.assertIn("sharpe", a0["metrics"])
        self.assertEqual(view["request"]["variant_ids"], ["A0", "C1"])

    def test_run_detail(self):
        d = svc.run_detail(_result(), "A0", 1.0)
        self.assertTrue(d["years"])
        self.assertEqual(len(d["years"][0]["months"]), 12)
        exits = [t["exit_date"] for t in d["trades"]]
        self.assertEqual(exits, sorted(exits, reverse=True))      # newest exit first
        for t in d["trades"]:
            self.assertEqual(t["reason_label"], svc.reason_label(t["reason"]))
        self.assertEqual(svc.run_detail(_result(), "BM1", 1.0)["trades"], [])
        self.assertIsNone(svc.run_detail(_result(), "A0", 2.0))

    def test_report_names_the_holdout(self):
        res = _result()
        self.assertNotIn("hold-out (after", svc.report_markdown(res))
        opened = dataclasses.replace(res, request=dataclasses.replace(res.request, end=None))
        object.__setattr__(opened.request, "allow_holdout", True)
        self.assertIn("hold-out (after", svc.report_markdown(opened))
        self.assertIn(svc.holdout_note(), svc.warning_lines(opened)[0])


class TestStrategyState(unittest.TestCase):
    def _state(self, runner=None):
        return StrategyState(clock=_clock, runner=runner or _runner())

    def test_start_checks_the_form(self):
        st = self._state()
        with self.assertRaises(ValueError):
            st.start({**COND, "variant_ids": []}, ["KOSPI"], dt.date(2021, 1, 1), DEV_END)
        with self.assertRaises(ValueError):
            st.start(COND, ["KOSPI"], DEV_END, dt.date(2021, 1, 1))
        with self.assertRaises(ValueError):                         # past today
            st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), dt.date(2026, 12, 18))
        self.assertFalse(st.is_running())

    def test_run_keeps_the_result_and_its_target(self):
        runner = _runner()
        st = self._state(runner)
        with self.assertRaises(HoldoutNotConfirmed):                 # docs/ui.md 8.185
            st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), dt.date(2025, 6, 30))
        self.assertFalse(st.is_running())
        st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), dt.date(2025, 6, 30), holdout_confirmed=True)
        self.assertTrue(st.notice()["running"])
        with self.assertRaises(RuntimeError):
            st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), DEV_END)
        st.run()
        self.assertEqual(runner.calls[0]["source"], HOLDOUT_SOURCE)
        self.assertTrue(runner.calls[0]["req"].allow_holdout)
        settings = runner.calls[0]["settings"]
        self.assertEqual(settings["confirmed_at"], "2026-12-17T10:00:00")
        self.assertEqual(settings["conditions"]["variant_ids"], ("A0", "C1"))
        view = st.view()
        self.assertFalse(view["running"])
        self.assertEqual(view["target_sharpe"], 1.2)
        self.assertIsNotNone(view["result"])
        self.assertTrue(view["message"].startswith("완료"))
        self.assertIsNotNone(st.detail("A0", 1.0))
        name, text = st.report()
        self.assertTrue(name.startswith("trend_following_") and name.endswith(".md"))
        self.assertIn("A0", text)

    def test_dev_window_run_needs_no_confirmation(self):
        runner = _runner()
        st = self._state(runner)
        st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), DEV_END)
        st.run()
        self.assertFalse(runner.calls[0]["req"].allow_holdout)
        self.assertIsNone(runner.calls[0]["settings"])

    def test_failure_and_cancel_keep_the_last_result(self):
        st = self._state()
        st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), DEV_END)
        st.run()
        shown = st.view()["result"]

        def boom(_stop):
            raise RuntimeError("no data")
        st._runner = _runner(before=boom)
        st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), DEV_END)
        st.run()
        self.assertEqual(st.error, "no data")
        self.assertIs(st.view()["result"], shown)

        def wait_for_cancel(should_stop):
            if should_stop():
                raise ResearchCancelled("cancelled")
        st._runner = _runner(before=wait_for_cancel)
        st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), DEV_END)
        self.assertTrue(st.cancel())
        st.run()
        self.assertEqual(st.view()["message"], svc.cancelled_message())
        self.assertEqual(st.error, "")
        self.assertIs(st.view()["result"], shown)
        self.assertFalse(st.cancel())

    def test_clear(self):
        st = self._state()
        st.start(COND, ["KOSPI"], dt.date(2021, 1, 1), DEV_END)
        with self.assertRaises(RuntimeError):
            st.clear()
        st.run()
        st.clear()
        self.assertIsNone(st.view()["result"])
        self.assertIsNone(st.report())
        self.assertEqual(st.view()["target_sharpe"], svc.DEFAULT_TARGET_SHARPE)


class TestRoutes(unittest.TestCase):
    def setUp(self):
        self.gate = threading.Event()

        def hold(_stop):
            self.gate.wait(5)
        self.strategy = StrategyState(clock=_clock, runner=_runner(before=hold))
        self.app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False,
                              strategy=self.strategy)
        self._ctx = TestClient(self.app)
        self.client = self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.addCleanup(self.gate.set)

    def _login(self):
        self.assertEqual(self.client.post("/api/login", json={"password": "pw"}).status_code, 200)

    def _body(self, **more):
        return {"conditions": COND, "markets": ["KOSPI"], "start": "2021-01-01", "end": "2024-12-31", **more}

    def _wait_done(self):
        for _ in range(200):
            if not self.client.get("/api/strategy").json()["running"]:
                return
            time.sleep(0.02)
        self.fail("the run did not finish")

    def test_every_route_needs_the_session(self):
        for path in ("/api/strategy", "/api/strategy/meta", "/api/strategy/report", "/api/strategy/run?id=A0&cost=1"):
            self.assertEqual(self.client.get(path).status_code, 401, path)
        for path in ("/api/strategy/cancel", "/api/strategy/clear"):
            self.assertEqual(self.client.post(path).status_code, 401, path)
        self.assertEqual(self.client.post("/api/strategy/run", json=self._body()).status_code, 401)
        self.assertFalse(self.strategy.is_running())

    def test_holdout_run_needs_the_confirmation(self):
        """docs/ui.md 8.185: 428 without it, the count from the ledger for the window."""
        self.assertEqual(self.client.get("/api/strategy/holdout").status_code, 401)
        self._login()
        self.assertEqual(self.client.get("/api/strategy/holdout").json()["count"], 0)
        past = self._body(end="2025-06-30")
        self.assertEqual(self.client.post("/api/strategy/run", json=past).status_code, 428)
        self.assertFalse(self.strategy.is_running())
        self.assertEqual(self.client.post("/api/strategy/run", json={**past, "holdout_confirmed": True}).status_code, 202)
        self.gate.set()
        self._wait_done()

    def test_meta(self):
        self._login()
        meta = self.client.get("/api/strategy/meta").json()
        self.assertEqual(meta["dev_end"], DEV_END.isoformat())
        self.assertIn("KOSPI", meta["markets"])
        self.assertEqual([v["id"] for v in meta["variants"]][:2], ["A0", "A1"])
        self.assertTrue(meta["variants"][0]["sections"])
        quoted = self.client.get("/api/strategy/meta?min_liquidity_eok=70").json()
        self.assertTrue(any("70억" in line for v in quoted["variants"][:1]
                            for s in v["sections"] for line in s["lines"]))
        self.assertEqual(self.client.get("/api/strategy/meta?universe_size=5").status_code, 422)

    def test_run_cancel_detail_report_clear(self):
        self._login()
        self.assertEqual(self.client.post("/api/strategy/run", json=self._body(conditions={**COND, "variant_ids": []})).status_code, 422)
        self.assertEqual(self.client.post("/api/strategy/run", json=self._body()).status_code, 202)
        self.assertEqual(self.client.post("/api/strategy/run", json=self._body()).status_code, 409)
        self.assertEqual(self.client.post("/api/strategy/clear").status_code, 409)
        self.assertEqual(self.client.get("/api/strategy/report").status_code, 404)
        self.gate.set()
        self._wait_done()
        got = self.client.get("/api/strategy").json()
        self.assertIsNotNone(got["result"])
        detail = self.client.get("/api/strategy/run?id=A0&cost=1").json()
        self.assertEqual(detail["id"], "A0")
        self.assertEqual(self.client.get("/api/strategy/run?id=ZZ&cost=1").status_code, 404)
        rep = self.client.get("/api/strategy/report")
        self.assertEqual(rep.status_code, 200)
        self.assertIn("attachment", rep.headers["content-disposition"])
        self.assertIn("# ", rep.text)
        self.assertEqual(self.client.post("/api/strategy/clear").status_code, 200)
        self.assertIsNone(self.client.get("/api/strategy").json()["result"])

    def test_notice_carries_the_progress(self):
        self._login()
        with self.client.websocket_connect("/ws") as ws:
            first = {}
            for _ in range(4):
                n = ws.receive_json()
                first[n["type"]] = n
            self.assertEqual(first["strategy"]["running"], False)
            self.client.post("/api/strategy/run", json=self._body())
            seen = ws.receive_json()
            while seen["type"] != "strategy":
                seen = ws.receive_json()
            self.assertTrue(seen["running"])
            self.gate.set()
            self._wait_done()
