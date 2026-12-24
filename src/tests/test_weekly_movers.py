"""Trading Universe's 주간 등락 window (docs/ui.md 8.182): services/weekly_movers.py and its route.
No network: the history reads are patched."""
import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

import polars as pl
from fastapi.testclient import TestClient

import paths
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from data.listing import FundCodes
from server.jsonable import to_jsonable
from services import weekly_movers as wm

D = dt.date


class TestWeeks(unittest.TestCase):
    def test_week_start_and_months_back(self):
        self.assertEqual(wm.week_start(D(2026, 12, 18)), D(2026, 12, 14))       # Friday -> Monday
        self.assertEqual(wm.week_start(D(2026, 12, 20)), D(2026, 12, 14))       # Sunday
        self.assertEqual(wm.months_back(D(2026, 12, 18), 3), D(2026, 9, 18))
        self.assertEqual(wm.months_back(D(2026, 5, 31), 3), D(2026, 2, 28))
        self.assertEqual(wm.months_back(D(2026, 2, 15), 3), D(2025, 11, 15))

    def test_weekly_closes_take_each_weeks_last_bar(self):
        bars = [(D(2026, 12, 7), 100.0), (D(2026, 12, 11), 110.0), (D(2026, 12, 10), 105.0),
                (D(2026, 12, 14), 0.0), (D(2026, 12, 15), float("nan")), (D(2026, 12, 16), 99.0),
                (dt.datetime(2026, 12, 17), 121.0), (None, 1.0), (D(2026, 12, 18), None)]
        self.assertEqual(wm.weekly_closes(bars), {D(2026, 12, 7): (D(2026, 12, 11), 110.0),
                                                  D(2026, 12, 14): (D(2026, 12, 17), 121.0)})

    def test_returns_need_the_week_before(self):
        closes = {D(2026, 11, 30): (D(2026, 12, 4), 100.0), D(2026, 12, 7): (D(2026, 12, 11), 110.0),
                  D(2026, 12, 21): (D(2026, 12, 24), 99.0)}           # no bar the week of 12-14
        got = wm.weekly_returns(closes, [D(2026, 12, 7), D(2026, 12, 14), D(2026, 12, 21)])
        self.assertEqual(list(got), [D(2026, 12, 7)])
        self.assertAlmostEqual(got[D(2026, 12, 7)][0], 10.0)
        self.assertEqual(got[D(2026, 12, 7)][1:], (110.0, D(2026, 12, 11), 100.0))

    def test_rank_top_and_bottom(self):
        monday = D(2026, 12, 14)
        stocks = [({"ticker": f"{i:06d}", "name": f"S{i}"}, {monday: (float(i - 12), 1000.0 + i, D(2026, 12, 18), 900.0)})
                  for i in range(25)]
        stocks.append(({"ticker": "999999"}, {}))
        (week,) = wm.rank_weeks(stocks, [D(2026, 12, 7), monday], today=D(2026, 12, 18), top_n=10)
        self.assertEqual(week["start"], monday)
        self.assertEqual(week["end"], D(2026, 12, 18))
        self.assertTrue(week["partial"])
        self.assertEqual(week["count"], 25)
        self.assertEqual([e["ret"] for e in week["top"]], [12.0 - i for i in range(10)])
        self.assertEqual([e["ret"] for e in week["bottom"]], [-12.0 + i for i in range(10)])
        self.assertEqual(week["top"][0], {"ticker": "000024", "name": "S24", "ret": 12.0, "base": 900.0, "close": 1024.0})
        # The week is over on Saturday.
        many = [({"ticker": f"{i:06d}", "name": f"S{i}"}, {monday: (float(i - 30), 1000.0 + i, D(2026, 12, 18), 900.0)})
                for i in range(70)]
        (week,) = wm.rank_weeks(many, [monday], today=D(2026, 12, 19))
        self.assertFalse(week["partial"])
        self.assertEqual(wm.TOP_N, 30)
        self.assertEqual((len(week["top"]), len(week["bottom"])), (30, 30))    # TOP_N a side

    def test_in_market(self):
        self.assertTrue(wm.in_market({"market": "KOSPI"}, "KOSPI"))
        self.assertTrue(wm.in_market({"market": "NASDAQ 100", "also_in": ["S&P500"]}, "S&P500"))
        self.assertFalse(wm.in_market({"market": "KOSPI", "is_index": True}, "KOSPI"))
        self.assertFalse(wm.in_market({"market": "NASDAQ"}, "NASDAQ 100"))


def _frame(closes):
    """Daily bars from Monday 2026-09-14, five a week."""
    days, day = [], D(2026, 9, 14)
    while len(days) < len(closes):
        if day.weekday() < 5:
            days.append(day)
        day += dt.timedelta(days=1)
    return pl.DataFrame({"Date": days, "Close": closes})


class TestWeeklyMovers(unittest.TestCase):
    def test_market_window_and_routing(self):
        rows = [{"ticker": "005930", "name": "삼성전자", "market": "KOSPI"},
                {"ticker": "000660", "name": "SK하이닉스", "market": "KOSPI"},
                {"ticker": "035720", "name": "카카오", "market": "KOSDAQ"},
                {"ticker": "000001", "name": "빈 종목", "market": "KOSPI"}]
        frames = {"005930": _frame([100.0 + i for i in range(70)]), "000660": _frame([200.0 - i for i in range(70)]),
                  "000001": pl.DataFrame()}
        with patch.object(wm, "get_historical_data", side_effect=lambda t, s: frames[t]) as read, \
                patch.object(wm, "get_valuation_history") as us, patch.object(wm, "kr_fund_codes", return_value=FundCodes(set(), True)):
            got = wm.weekly_movers(rows, "KOSPI", today=D(2026, 12, 18))
        us.assert_not_called()
        self.assertEqual(sorted(c.args[0] for c in read.call_args_list), ["000001", "000660", "005930"])
        self.assertEqual((got["stocks"], got["missing"], got["from"]), (3, 1, D(2026, 9, 14)))
        weeks = got["weeks"]
        self.assertEqual(weeks[0]["start"], D(2026, 9, 21))            # 9-14 has no week before it
        self.assertEqual(weeks[-1]["start"], D(2026, 12, 14))
        self.assertEqual(weeks[-1]["end"], D(2026, 12, 18))
        last = weeks[-1]
        self.assertEqual([e["ticker"] for e in last["top"]], ["005930", "000660"])
        self.assertEqual((last["top"][0]["base"], last["top"][0]["close"]), (164.0, 169.0))
        self.assertAlmostEqual(last["top"][0]["ret"], (169 / 164 - 1) * 100)
        self.assertEqual([e["ticker"] for e in last["bottom"]], ["000660", "005930"])

    def test_us_stocks_read_the_unadjusted_closes(self):
        rows = [{"ticker": "AAPL", "market": "NASDAQ 100", "also_in": ["S&P500"]}]
        with patch.object(wm, "get_valuation_history", return_value=_frame([1.0] * 70)) as read, \
                patch.object(wm, "get_historical_data") as kr, patch.object(wm, "kr_fund_codes") as funds:
            got = wm.weekly_movers(rows, "S&P500", today=D(2026, 12, 18))
        kr.assert_not_called()
        funds.assert_not_called()                                      # no KR code to look up
        read.assert_called_once()
        self.assertEqual(got["weeks"][-1]["top"][0]["ret"], 0.0)

    def test_a_failing_read_leaves_the_stock_out(self):
        rows = [{"ticker": "005930", "market": "KOSPI"}]
        with patch.object(wm, "get_historical_data", side_effect=RuntimeError("down")):
            got = wm.weekly_movers(rows, "KOSPI", today=D(2026, 12, 18), exclude_funds=False)
        self.assertEqual((got["weeks"], got["missing"]), ([], 1))

    def test_etfs_and_etns_left_out_unless_asked(self):
        rows = [{"ticker": "005930", "market": "KOSPI"}, {"ticker": "069500", "name": "KODEX 200", "market": "KOSPI"},
                {"ticker": "610063", "market": "KOSPI"}]
        frame = _frame([100.0 + i for i in range(70)])
        with patch.object(wm, "get_historical_data", return_value=frame) as read, \
                patch.object(wm, "kr_fund_codes", return_value=FundCodes({"069500", "610063"}, True)) as funds:
            got = wm.weekly_movers(rows, "KOSPI", today=D(2026, 12, 18))
            self.assertEqual([c.args[0] for c in read.call_args_list], ["005930"])
            self.assertEqual((got["stocks"], got["excluded"], got["funds_unknown"]), (1, 2, False))
            self.assertEqual(sorted(funds.call_args.args[0]), ["005930", "069500", "610063"])
            kept = wm.weekly_movers(rows, "KOSPI", today=D(2026, 12, 18), exclude_funds=False)
        self.assertEqual((kept["stocks"], kept["excluded"]), (3, 0))
        # The ETF listing could not be read: the ETN still goes, and the window says ETFs may be left.
        with patch.object(wm, "get_historical_data", return_value=frame), \
                patch.object(wm, "kr_fund_codes", return_value=FundCodes({"610063"}, False)):
            got = wm.weekly_movers(rows, "KOSPI", today=D(2026, 12, 18))
        self.assertEqual((got["stocks"], got["excluded"], got["funds_unknown"]), (2, 1, True))

    def test_an_infinite_close_never_reaches_the_ranking(self):
        """codex.md 2026-12-18 P0: +inf passed `close > 0`; its close and return went out as null and the
        window's signed() failed on them."""
        rows = [{"ticker": "005930", "name": "정상", "market": "KOSPI"}, {"ticker": "000660", "name": "무한", "market": "KOSPI"},
                {"ticker": "000020", "name": "넘침", "market": "KOSPI"}]
        broken = _frame([100.0] * 69 + [float("inf")])
        tiny = _frame([5e-324] * 65 + [1e300] * 5)                    # finite closes, an overflowing return
        frames = {"005930": _frame([100.0 + i for i in range(70)]), "000660": broken, "000020": tiny}
        with patch.object(wm, "get_historical_data", side_effect=lambda t, s: frames[t]):
            got = to_jsonable(wm.weekly_movers(rows, "KOSPI", today=D(2026, 12, 18), exclude_funds=False))
        last = {e["ticker"]: e for e in got["weeks"][-1]["top"]}
        # The infinite bar is dropped; 000660 stands on the week's last good close. 000020's return overflows: out.
        self.assertEqual(sorted(last), ["000660", "005930"])
        self.assertEqual((last["000660"]["close"], last["000660"]["ret"]), (100.0, 0.0))
        for week in got["weeks"]:
            for e in week["top"] + week["bottom"]:
                self.assertTrue(all(isinstance(e[k], float) for k in ("ret", "base", "close")), e)


class TestCache(unittest.TestCase):
    """codex.md 2026-12-18 P1: the cache was keyed by the market alone, so a window opened while the
    market loaded showed nothing for five minutes, and a removed stock stayed."""
    def setUp(self):
        for d in (wm._cache, wm._wanted):
            d.clear()
            self.addCleanup(d.clear)

    def build(self, rows, market, today=None, exclude_funds=True):
        return {"tickers": [r["ticker"] for r in wm.market_members(rows, market)]}

    def test_each_answer_is_for_the_stocks_asked_with(self):
        a = {"ticker": "005930", "name": "삼성전자", "market": "KOSPI"}
        b = {"ticker": "000660", "name": "SK하이닉스", "market": "KOSPI"}
        today = D(2026, 12, 18)
        with patch.object(wm, "weekly_movers", side_effect=self.build) as run:
            self.assertEqual(wm.cached_weekly_movers([], "KOSPI", today=today)["tickers"], [])
            self.assertEqual(wm.cached_weekly_movers([a], "KOSPI", today=today)["tickers"], ["005930"])
            self.assertEqual(wm.cached_weekly_movers([dict(a, price=2.0)], "KOSPI", today=today)["tickers"], ["005930"])
            self.assertEqual(wm.cached_weekly_movers([b], "KOSPI", today=today)["tickers"], ["000660"])
            self.assertEqual(wm.cached_weekly_movers([b], "KOSPI", today=D(2026, 12, 19))["tickers"], ["000660"])
            self.assertEqual(wm.cached_weekly_movers([b], "KOSPI", today=D(2026, 12, 19))["tickers"], ["000660"])
        # Empty (never kept), A, A again with a new price (kept), B, B on a new day, B again (kept).
        self.assertEqual(run.call_count, 4)

    def test_a_late_answer_for_earlier_stocks_does_not_replace_the_newer(self):
        a = {"ticker": "005930", "name": "삼성전자", "market": "KOSPI"}
        b = {"ticker": "000660", "name": "SK하이닉스", "market": "KOSPI"}
        today = D(2026, 12, 18)

        def slow(rows, market, today=None, exclude_funds=True):
            if rows == [a]:              # while A's answer is computed, B is asked for and kept
                with patch.object(wm, "weekly_movers", side_effect=self.build):
                    wm.cached_weekly_movers([b], "KOSPI", today=today)
            return self.build(rows, market)
        with patch.object(wm, "weekly_movers", side_effect=slow):
            self.assertEqual(wm.cached_weekly_movers([a], "KOSPI", today=today)["tickers"], ["005930"])
        with patch.object(wm, "weekly_movers") as run:
            self.assertEqual(wm.cached_weekly_movers([b], "KOSPI", today=today)["tickers"], ["000660"])
        run.assert_not_called()


class TestStrength(unittest.TestCase):
    """주간 강세 (docs/ui.md 8.225): risers in two of the last four finished weeks, fallers in none."""
    W = [D(2026, 11, 23), D(2026, 11, 30), D(2026, 12, 7), D(2026, 12, 14)]

    def week(self, monday, top=(), bottom=()):
        def side(items):
            return [{"ticker": t, "name": t, "ret": r, "base": 100.0, "close": 100.0 + r} for t, r in items]
        return {"start": monday, "end": monday + dt.timedelta(days=4), "partial": False, "count": 9,
                "top": side(top), "bottom": side(bottom)}

    def test_finished_weeks(self):
        self.assertEqual(wm.finished_weeks("KOSPI", D(2026, 12, 22)), self.W)            # Tuesday: this week is not over
        self.assertEqual(wm.finished_weeks("KOSPI", D(2026, 12, 18))[-1], D(2026, 12, 7))
        self.assertEqual(wm.finished_weeks("KOSPI", D(2026, 12, 19)), self.W)            # Saturday
        # Friday's US session is still open on Saturday morning in Korea.
        self.assertEqual(wm.finished_weeks("S&P500", D(2026, 12, 19))[-1], D(2026, 12, 7))
        self.assertEqual(wm.finished_weeks("S&P500", D(2026, 12, 20)), self.W)

    def test_two_risers_weeks_and_no_fallers_week(self):
        answer = {"weeks": [
            self.week(D(2026, 11, 16), top=[("OLD", 9.0)]),                              # before the window
            self.week(self.W[0], top=[("A", 9.0), ("B", 8.0), ("OLD", 7.0), ("FLAT", 0.0)]),
            self.week(self.W[1], top=[("B", 9.0), ("A", 3.0), ("C", 2.0), ("FLAT", 0.0)], bottom=[("D", -5.0)]),
            self.week(self.W[2], top=[("C", 9.0), ("D", 8.0)], bottom=[("A", 1.0)]),      # up, though in the bottom list
            self.week(self.W[3], top=[("D", 9.0), ("B", 8.0)], bottom=[("C", -1.0)]),
            self.week(D(2026, 12, 21), top=[("OLD", 9.0)], bottom=[("B", -9.0)]),         # the running week: not looked at
        ]}
        got = wm.strong_stocks(answer, self.W)
        self.assertEqual([(s["ticker"], s["count"]) for s in got], [("B", 3), ("A", 2)])
        self.assertEqual(got[1]["hits"], [
            {"start": self.W[0], "end": D(2026, 11, 27), "rank": 1, "ret": 9.0},
            {"start": self.W[1], "end": D(2026, 12, 4), "rank": 2, "ret": 3.0}])

    def test_each_market_from_the_window_s_own_answer(self):
        answers = {"KOSPI": {"weeks": [self.week(w, top=[("A", 1.0)]) for w in self.W], "funds_unknown": True},
                   "S&P500": {"weeks": [], "funds_unknown": False}}
        with patch.object(wm, "cached_weekly_movers", side_effect=lambda rows, m, today: answers[m]) as asked:
            got = wm.weekly_strength([], ("KOSPI", "S&P500"), today=D(2026, 12, 22))
        self.assertEqual([c.args[1] for c in asked.call_args_list], ["KOSPI", "S&P500"])
        self.assertEqual((got["weeks"], got["top_n"]), (4, 30))
        self.assertEqual([s["count"] for s in got["markets"]["KOSPI"]["stocks"]], [4])
        self.assertTrue(got["markets"]["KOSPI"]["funds_unknown"])
        self.assertEqual(got["markets"]["S&P500"], {"from": self.W[0], "to": D(2026, 12, 18), "stocks": [],
                                                    "funds_unknown": False})

    def test_the_weeks_move_on_when_a_week_ends(self):
        """docs/ui.md 8.236: a stock falls out, another comes in, on Saturday (KR) / Sunday (US)."""
        new = D(2026, 12, 21)
        answer = {"funds_unknown": False, "weeks": [
            self.week(self.W[0], top=[("OLD", 9.0)]), self.week(self.W[1], top=[("OLD", 9.0)]),
            self.week(self.W[3], top=[("NEW", 9.0)]), self.week(new, top=[("NEW", 9.0)])]}

        def at(day):
            with patch.object(wm, "cached_weekly_movers", return_value=answer):
                got = wm.weekly_strength([], ("KOSPI", "S&P500"), today=day)["markets"]
            return [(m["from"], m["to"], [s["ticker"] for s in m["stocks"]]) for m in got.values()]
        before = (self.W[0], D(2026, 12, 18), ["OLD"])
        after = (self.W[1], D(2026, 12, 25), ["NEW"])
        self.assertEqual(at(D(2026, 12, 25)), [before, before])      # Friday
        self.assertEqual(at(D(2026, 12, 26)), [after, before])       # Saturday
        self.assertEqual(at(D(2026, 12, 27)), [after, after])        # Sunday


class TestFundCodes(unittest.TestCase):
    """ETFs from the ETF listing, ETNs by their code; a stock listing is never asked (codex.md 2026-12-18
    P1: with only the ETF listing an ETN stayed, and a day-old stock listing took a stock listed today
    for an ETN)."""
    def listing(self, etfs):
        from data import listing
        frame = pl.DataFrame({"Symbol": etfs}, schema={"Symbol": pl.Utf8}).to_pandas()
        return patch.object(listing, "get_stock_listing", side_effect=lambda m: {"ETF/KR": frame}[m])

    def test_etfs_and_etns(self):
        from data import listing
        tickers = ["005930", "069500", "610063", "530031", "760009", "0001A0", "475150"]
        with self.listing(["069500"]):
            got = listing.kr_fund_codes(tickers)
        # 0001A0 / 475150: stocks a day-old listing may not have yet -- kept.
        self.assertEqual(got, listing.FundCodes({"069500", "610063", "530031", "760009"}, True))

    def test_without_the_etf_listing_the_etns_still_go(self):
        from data import listing
        with self.listing([]):
            got = listing.kr_fund_codes(["005930", "069500", "610063"])
        self.assertEqual(got, listing.FundCodes({"610063"}, False))


class TestRoute(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        patcher = patch.object(paths, "CUSTOM_SETTINGS_FILE", os.path.join(self.dir.name, "custom_settings.json"))
        patcher.start()
        self.addCleanup(patcher.stop)
        for d in (wm._cache, wm._wanted):
            d.clear()
            self.addCleanup(d.clear)
        state = UniverseState(("KOSPI",))
        state.rows = [{"ticker": "^KS11", "is_index": True, "market": "Index"},
                      {"ticker": "005930", "name": "삼성전자", "market": "KOSPI"}]
        state.loaded = True
        self.client = TestClient(create_app(state, Auth(password="pw", secret="s"), start_loop=False))

    def test_route(self):
        self.assertEqual(self.client.get("/api/universe/weekly-movers?market=KOSPI").status_code, 401)
        self.client.post("/api/login", json={"password": "pw"})
        self.assertEqual(self.client.get("/api/universe/weekly-movers?market=NYSE").status_code, 400)
        answer = {"market": "KOSPI", "from": D(2026, 9, 14), "weeks": [], "stocks": 1, "missing": 0}
        with patch.object(wm, "weekly_movers", return_value=answer) as build:
            first = self.client.get("/api/universe/weekly-movers", params={"market": "KOSPI"}).json()
            self.client.get("/api/universe/weekly-movers", params={"market": "KOSPI"})
            build.assert_called_once()                                 # the second from the cache
            self.assertTrue(build.call_args.kwargs["exclude_funds"])   # ETFs left out by default
            self.client.get("/api/universe/weekly-movers", params={"market": "KOSPI", "etf": 1})
            self.assertFalse(build.call_args.kwargs["exclude_funds"])
        self.assertEqual([r["ticker"] for r in build.call_args.args[0]], ["005930"])
        self.assertEqual(first["from"], "2026-09-14")

    def test_strength_route(self):
        self.assertEqual(self.client.get("/api/universe/weekly-strength").status_code, 401)
        self.client.post("/api/login", json={"password": "pw"})
        with patch.object(wm, "weekly_movers", return_value={"weeks": [], "funds_unknown": False}) as build:
            got = self.client.get("/api/universe/weekly-strength").json()
        span = got["markets"]["KOSPI"]
        self.assertEqual(D.fromisoformat(span.pop("to")) - D.fromisoformat(span.pop("from")), dt.timedelta(days=25))
        self.assertEqual(got, {"weeks": 4, "top_n": 30, "markets": {"KOSPI": {"stocks": [], "funds_unknown": False}}})
        self.assertTrue(build.call_args.kwargs["exclude_funds"])


if __name__ == "__main__":
    unittest.main()
