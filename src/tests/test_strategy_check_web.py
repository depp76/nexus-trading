"""The MA chart's 전략 점검 on the web (desktop removal stage A, 2026-12-18): services/strategy_check.py,
GET /api/universe/check and the SignalsState runs it reads ranks from
(ui/strategy_check_section.py on the desktop, user direction 2026-11-16)."""
import datetime as dt
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from server.auth import COOKIE, Auth
from server.signals_state import SignalsState
from server.state import UniverseState
from services import strategy_check as sc
from strategy.signal_api import CheckRow, Metric, StockCheck


def _check(vid="A0", ticker="005930"):
    return StockCheck(vid, ticker, dt.date(2026, 12, 18), "entry", "신규 진입 신호",
                      entry=[CheckRow("추세: 종가 > 60일선", True, "103.2%")], exit=[CheckRow("손절", False)],
                      note="참고", score="+0.42", score_caption="주간 평균", score_hint="상위 3",
                      metrics=[Metric("MA60Div", "1.03", "60일선 대비")])


class TestCheckView(unittest.TestCase):
    def test_offered_variants_follow_the_market(self):
        got = sc.check_view("AAPL", "NASDAQ 100")
        self.assertEqual((got["variants"], got["variant"], got["check"]), ([], "", None))
        ids = [v["id"] for v in sc.offered("KOSPI")]
        self.assertIn("A0", ids)
        self.assertIn("C1", ids)

    def test_the_default_or_an_unknown_variant_falls_back(self):
        self.assertEqual(sc.pick_variant("KOSPI", "A2"), "A2")
        self.assertEqual(sc.pick_variant("KOSPI", "nope"), sc.pick_variant("KOSPI"))

    def test_a_universe_variant_without_todays_run_asks_for_one(self):
        got = sc.check_view("005930", "KOSPI", variant="C1", picks_for=lambda vid: None,
                            run_check=lambda *a: self.fail("a C row is never checked alone"))
        self.assertEqual((got["variant"], got["needs_run"], got["check"], got["markets"]),
                         ("C1", True, None, "KOSPI/KOSDAQ"))

    def test_a_universe_variant_reads_todays_run(self):
        seen = []

        def from_picks(vid, ticker, picks):
            seen.append((vid, ticker, picks))
            return _check(vid, ticker)
        got = sc.check_view("005930", "KOSPI", variant="C2", picks_for=lambda vid: f"picks-{vid}",
                            check_from_picks=from_picks)
        self.assertEqual(seen, [("C2", "005930", "picks-C2")])
        self.assertFalse(got["needs_run"])
        self.assertEqual(got["check"]["verdict"], "entry")
        self.assertEqual(got["check"]["entry"], [{"label": "추세: 종가 > 60일선", "ok": True, "value": "103.2%"}])
        self.assertEqual(got["check"]["metrics"][0]["help"], "60일선 대비")

    def test_another_variant_is_checked_for_the_stock_alone(self):
        seen = []

        def run(item, vid, picks):
            seen.append((item, vid, picks))
            return _check(vid)
        got = sc.check_view("005930", "KOSPI", "삼성전자", "A1", picks_for=lambda vid: None, run_check=run)
        self.assertEqual(seen, [({"ticker": "005930", "name": "삼성전자", "market": "KOSPI"}, "A1", None)])
        self.assertEqual(got["check"]["variant_id"], "A1")

    def test_a_failure_is_its_message(self):
        got = sc.check_view("005930", "KOSPI", variant="A1",
                            run_check=lambda *a: (_ for _ in ()).throw(RuntimeError("no bars")))
        self.assertEqual((got["check"], got["error"]), (None, "계산 실패: no bars"))


class TestSignalsKeepThePicks(unittest.TestCase):
    def test_todays_run_only(self):
        now = [dt.datetime(2026, 12, 18, 10, 0)]
        state = SignalsState(lambda: [{"ticker": "005930", "market": "KOSPI"}], clock=lambda: now[0],
                             runner=lambda items, vid, n, progress: _Picks(vid))
        with patch("server.signals_state.picks_view", return_value={"top": []}):
            self.assertEqual(state.start("C1"), "started")
            state.run("C1")
        self.assertEqual(state.picks_for("C1").variant_id, "C1")
        self.assertIsNone(state.picks_for("C2"))
        now[0] = dt.datetime(2026, 12, 19, 9, 0)
        self.assertIsNone(state.picks_for("C1"))                  # yesterday's prices


class _Picks:
    def __init__(self, vid):
        self.variant_id = vid


class TestRoute(unittest.TestCase):
    def test_answers_after_login_from_a_worker(self):
        from server.app import create_app
        app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False)
        client = TestClient(app)
        self.assertEqual(client.get("/api/universe/check", params={"ticker": "005930", "market": "KOSPI"}).status_code,
                         401)
        client.cookies.set(COOKIE, Auth(password="pw", secret="s").new_session())
        with patch("strategy.signal_api.run_check", return_value=_check("A1")) as run:
            got = client.get("/api/universe/check",
                             params={"ticker": " 005930 ", "market": "KOSPI", "name": "삼성전자", "variant": "A1"})
        self.assertEqual(got.status_code, 200)
        body = got.json()
        self.assertEqual((body["variant"], body["check"]["as_of"], body["check"]["score"]), ("A1", "2026-12-18", "+0.42"))
        self.assertEqual(run.call_args[0][0], {"ticker": "005930", "name": "삼성전자", "market": "KOSPI"})


if __name__ == "__main__":
    unittest.main()


class TestWebFilesCacheRules(unittest.TestCase):
    """The page is asked again on every load (a deploy reaches the browser); hashed assets are kept."""

    def test_index_no_cache_assets_immutable(self):
        import os
        import tempfile

        from server.app import create_app
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "assets"))
            for name, text in (("index.html", "<html>page</html>"), ("assets/index-abc123.js", "x"),
                               ("favicon.svg", "<svg/>")):
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                    f.write(text)
            app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False,
                             static_dir=tmp)
            client = TestClient(app)
            for path in ("/", "/index.html", "/favicon.svg"):
                got = client.get(path)
                self.assertEqual((got.status_code, got.headers["cache-control"]), (200, "no-cache"), path)
            got = client.get("/assets/index-abc123.js")
            self.assertEqual(got.headers["cache-control"], "public, max-age=31536000, immutable")
            again = client.get("/", headers={"if-none-match": client.get("/").headers["etag"]})
            self.assertEqual(again.status_code, 304)
