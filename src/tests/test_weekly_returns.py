"""tests/test_weekly_returns.py — Trading History's 주간 수익률 (docs/ui.md 8.221): portfolio/weekly_returns.py's
arithmetic on synthetic lots, the raw-close cache (data.raw_prices.get_krx_raw_closes), the server state and
route, and -- when the 2026-12-20 export is on this machine -- the user's regression figures on real trades.

No network, and never the real portfolio.db: the export's portfolio_snapshot.db is opened read-only."""
import datetime as dt
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

import polars as pl
from fastapi.testclient import TestClient

from data import raw_prices
from portfolio import weekly_returns as calc
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from server.weekly_state import WeeklyState

EXPORT = Path(__file__).resolve().parents[2] / "export" / "pnl_analysis" / "20261220"


def _sessions(first: str, last: str, closed=()) -> list[str]:
    d, end, out = dt.date.fromisoformat(first), dt.date.fromisoformat(last), []
    while d <= end:
        if d.weekday() < 5 and d.isoformat() not in closed:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def _trade(id_, buy_date, qty, buy_amount, sell_date="", sell_qty=0, sell_amount=0, ticker="005930",
           market="KOSPI", buy_price=None):
    return {"id": id_, "ticker": ticker, "company": "삼성전자", "market": market, "buy_date": buy_date, "qty": qty,
            "buy_price": buy_amount / qty if buy_price is None else buy_price, "buy_amount": buy_amount,
            "sell_date": sell_date, "sell_qty": sell_qty, "sell_amount": sell_amount}


class TestLots(unittest.TestCase):
    def test_buy_order_numbers_the_lots_and_a_partial_sale_is_two(self):
        lots = calc.split_lots([_trade(9, "2025-03-02", 10, 1000.0),
                                _trade(4, "2025-03-02", 10, 1000.0, "2025-04-01", 4, 500.0),
                                _trade(1, "2025-01-02", 5, 500.0, "2025-02-03", 5, 600.0)])
        self.assertEqual([(lot.seq, lot.trade_id, lot.part, lot.closed) for lot in lots],
                         [(1, 1, "", True), (2, 4, "sold", True), (2, 4, "held", False), (3, 9, "", False)])
        sold, held = lots[1], lots[2]
        self.assertEqual((sold.qty, sold.cost, sold.sell_amount), (4, 400.0, 500.0))
        self.assertEqual((held.qty, held.cost), (6, 600.0))

    def test_a_closed_lot_s_weeks_compound_to_its_realized_return(self):
        days = _sessions("2025-03-03", "2025-04-30")
        closes = {d: 100.0 + i * (3 if i % 3 else -5) for i, d in enumerate(days)}
        lot = calc.split_lots([_trade(1, "2025-03-05", 10, 1003.0, "2025-04-22", 10, 1101.5)])[0]
        weeks = calc.lot_weeks(lot, closes)
        product = 1.0
        for w in weeks:
            product *= 1 + w.wk
        realized = (1101.5 - 1003.0) / 1003.0
        self.assertAlmostEqual(product - 1, realized, delta=1e-9)
        self.assertAlmostEqual(weeks[-1].cum, realized, delta=1e-12)
        self.assertEqual((weeks[-1].kind, weeks[-1].ref), ("sell", "2025-04-22"))
        self.assertEqual(weeks[0].ref, "2025-03-07")            # the first week: buy cost -> that Friday
        self.assertAlmostEqual(weeks[0].wk, 10 * closes["2025-03-07"] / 1003.0 - 1, delta=1e-12)

    def test_a_held_lot_ends_at_the_newest_close_without_a_sell_fee(self):
        days = _sessions("2025-03-03", "2025-03-19")
        closes = {d: 50.0 + i for i, d in enumerate(days)}
        lot = calc.split_lots([_trade(1, "2025-03-04", 3, 152.0)])[0]
        weeks = calc.lot_weeks(lot, closes)
        self.assertEqual((weeks[-1].kind, weeks[-1].ref), ("open", "2025-03-19"))
        self.assertAlmostEqual(weeks[-1].cum, (3 * closes["2025-03-19"] - 152.0) / 152.0, delta=1e-12)
        self.assertEqual(weeks[-1].pl, 3 * closes["2025-03-19"] - 152.0)

    def test_a_closed_friday_takes_the_week_s_last_session(self):
        # 2025-06-06 (Memorial Day) was a KRX holiday: that week's reference is Thursday 06-05.
        days = _sessions("2025-06-02", "2025-06-20", closed={"2025-06-03", "2025-06-06"})
        closes = {d: 100.0 for d in days}
        lot = calc.split_lots([_trade(1, "2025-06-02", 1, 100.0, "2025-06-18", 1, 100.0)])[0]
        weeks = calc.lot_weeks(lot, closes)
        self.assertEqual([(w.ref, w.friday_closed) for w in weeks],
                         [("2025-06-05", True), ("2025-06-13", False), ("2025-06-18", False)])
        self.assertEqual(weeks[0].label, "2025-06-05 (금 휴장 → 목)")
        self.assertEqual(weeks[1].label, "2025-06-13 (금)")
        self.assertEqual(weeks[2].label, "2025-06-18 매도")

    def test_a_sale_on_monday_is_a_week_of_its_own(self):
        closes = {d: 10.0 for d in _sessions("2025-03-03", "2025-03-10")}
        lot = calc.split_lots([_trade(1, "2025-03-05", 1, 10.0, "2025-03-10", 1, 11.0)])[0]
        self.assertEqual([w.ref for w in calc.lot_weeks(lot, closes)], ["2025-03-07", "2025-03-10"])

    def test_a_us_lot_uses_the_buy_day_s_rate_throughout(self):
        closes = {"2026-04-21": 200.0, "2026-04-24": 210.0, "2026-04-29": 190.0}
        trade = _trade(1, "2026-04-21", 2, 2 * 280_000.0 + 500, ticker="QQQM", market="US", buy_price=280_000.0)
        lot = calc.weekly_lots([trade], {"QQQM": closes})[0]
        rate = 280_000.0 / 200.0
        self.assertEqual(lot.weeks[0].ref, "2026-04-24")
        self.assertAlmostEqual(lot.weeks[0].pl, 2 * 210.0 * rate - lot.cost, delta=1e-6)
        self.assertAlmostEqual(lot.weeks[-1].pl, 2 * 190.0 * rate - lot.cost, delta=1e-6)

    def test_a_ticker_without_closes_leaves_a_note(self):
        lots = calc.weekly_lots([_trade(1, "2025-03-04", 1, 1.0)], {}, errors={"005930": "KIS 500"})
        self.assertEqual((lots[0].weeks, lots[0].note), ([], "가격 없음 (KIS 500)"))
        lots = calc.weekly_lots([_trade(1, "2025-03-04", 1, 1.0)], {"005930": {}})
        self.assertEqual(lots[0].note, "첫 종가 전")

    def test_the_view_splits_held_and_closed_and_counts_the_columns(self):
        closes = {d: 10.0 for d in _sessions("2025-03-03", "2025-03-28")}
        lots = calc.weekly_lots([_trade(1, "2025-03-03", 1, 10.0, "2025-03-12", 1, 10.0),
                                 _trade(2, "2025-03-04", 1, 10.0)], {"005930": closes})
        view = calc.to_view(lots, "2025-03-28")
        self.assertEqual(([x["seq"] for x in view["held"]], [x["seq"] for x in view["closed"]]), ([2], [1]))
        self.assertEqual(view["max_weeks"], 4)

    def test_the_columns_grow_with_the_longest_holding(self):
        # A lot held past the longest so far adds its weeks: the columns follow max_weeks (no fixed limit).
        closes = {d: 10.0 for d in _sessions("2025-01-06", "2025-12-31")}
        lots = calc.weekly_lots([_trade(1, "2025-01-06", 1, 10.0, "2025-03-28", 1, 10.0),
                                 _trade(2, "2025-01-06", 1, 10.0)], {"005930": closes})
        view = calc.to_view(lots)
        self.assertEqual((len(view["closed"][0]["weeks"]), len(view["held"][0]["weeks"])), (12, 52))
        self.assertEqual(view["max_weeks"], 52)

    def test_the_view_lists_the_newest_buy_first(self):
        closes = {d: 10.0 for d in _sessions("2025-03-03", "2025-03-28")}
        lots = calc.weekly_lots([_trade(1, "2025-03-03", 1, 10.0, "2025-03-12", 1, 10.0),
                                 _trade(2, "2025-03-04", 1, 10.0, "2025-03-13", 1, 10.0),
                                 _trade(3, "2025-03-05", 2, 20.0, "2025-03-14", 1, 10.0)], {"005930": closes})
        view = calc.to_view(lots)
        self.assertEqual([(x["seq"], x["part"]) for x in view["closed"]], [(3, "sold"), (2, ""), (1, "")])
        self.assertEqual([(x["seq"], x["part"]) for x in view["held"]], [(3, "held")])


class TestRawClosesCache(unittest.TestCase):
    """data.raw_prices.get_krx_raw_closes: past closes kept, only the missing sessions asked."""

    def _frame(self, first, last):
        days = [dt.date.fromisoformat(d) for d in _sessions(first, last)]
        return pl.DataFrame({"Date": days, "Close": [1000 + i for i in range(len(days))]})

    def test_it_asks_only_what_it_lacks_and_never_an_unsettled_day(self):
        asked = []

        def fake(ticker, first, last, stop, **kw):
            asked.append((first.isoformat(), last.isoformat(), kw["adjusted"], kw["market_div"]))
            return self._frame(first.isoformat(), last.isoformat())

        with patch.object(raw_prices, "_get_daily_prices", side_effect=fake):
            # 15:00 on a session day: that day is not settled yet.
            got = raw_prices.get_krx_raw_closes("005930", dt.date(2025, 3, 3), dt.datetime(2025, 3, 12, 15))
            self.assertEqual(asked, [("2025-03-03", "2025-03-11", False, "J")])
            self.assertEqual(max(got), "2025-03-11")
            asked.clear()
            got = raw_prices.get_krx_raw_closes("005930", dt.date(2025, 3, 3), dt.datetime(2025, 3, 12, 17))
            self.assertEqual(asked, [("2025-03-12", "2025-03-12", False, "J")])
            self.assertEqual(max(got), "2025-03-12")
            asked.clear()
            got = raw_prices.get_krx_raw_closes("005930", dt.date(2025, 2, 24), dt.datetime(2025, 3, 12, 17))
            self.assertEqual(asked, [("2025-02-24", "2025-03-02", False, "J")])
            self.assertEqual(min(got), "2025-02-24")
            asked.clear()
            raw_prices.get_krx_raw_closes("005930", dt.date(2025, 3, 3), dt.datetime(2025, 3, 12, 18))
            self.assertEqual(asked, [])                             # nothing new: no KIS call


class TestWeeklyState(unittest.TestCase):
    def setUp(self):
        self.trades = [_trade(1, "2025-03-04", 1, 10.0)]
        self.builds = []
        self.now = [dt.datetime(2025, 3, 12, 17)]

        def build(trades, now):
            self.builds.append(now)
            return {"held": [], "closed": [], "max_weeks": 0, "as_of": "x"}

        self.state = WeeklyState(clock=lambda: self.now[0], load_trades=lambda: list(self.trades), build=build)

    def test_it_computes_again_only_when_the_trades_or_the_settled_day_change(self):
        self.assertTrue(self.state.due())
        self.assertTrue(self.state.compute())
        self.assertFalse(self.state.due())
        self.now[0] = dt.datetime(2025, 3, 13, 10)        # before 16:00: still the 12th's closes
        self.assertFalse(self.state.due())
        self.now[0] = dt.datetime(2025, 3, 13, 16, 5)
        self.assertTrue(self.state.due())
        self.state.compute()
        self.trades.append(_trade(2, "2025-03-05", 1, 10.0))
        self.assertTrue(self.state.due())
        self.assertEqual(self.state.view()["result"]["as_of"], "x")

    def test_a_failure_keeps_the_last_result_and_says_why(self):
        self.state.compute()
        self.state._build = lambda trades, now: 1 / 0
        self.trades.append(_trade(2, "2025-03-05", 1, 10.0))
        self.state.compute()
        view = self.state.view()
        self.assertEqual(view["result"]["as_of"], "x")
        self.assertIn("ZeroDivisionError", view["error"])
        self.assertTrue(self.state.due())

    def test_the_route_needs_the_session_and_starts_the_computation(self):
        app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False,
                         weekly=self.state)
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/history/weekly").status_code, 401)
            self.assertEqual(client.post("/api/login", json={"password": "pw"}).status_code, 200)
            first = client.get("/api/history/weekly").json()
            self.assertIn("result", first)
            second = client.get("/api/history/weekly").json()
        self.assertEqual(len(self.builds), 1)
        self.assertEqual(second["result"]["as_of"], "x")


@unittest.skipUnless((EXPORT / "portfolio_snapshot.db").exists(), "the 2026-12-20 export is not on this machine")
class TestExportRegression(unittest.TestCase):
    """The user's figures on the real trades (the 2026-12-20 export, read-only; never committed)."""

    @classmethod
    def setUpClass(cls):
        conn = sqlite3.connect(f"file:{EXPORT / 'portfolio_snapshot.db'}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            cls.trades = [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY buy_date, id")]
        finally:
            conn.close()
        raw = pl.read_parquet(EXPORT / "prices_daily_raw.parquet")
        cls.closes = {}
        for (ticker,), g in raw.group_by("ticker"):
            cls.closes[ticker] = {str(d)[:10]: float(c) for d, c in zip(g["date"], g["close"])}
        cls.lots = calc.weekly_lots(cls.trades, cls.closes)

    def test_lot_2256(self):
        lot = next(x for x in self.lots if x.trade_id == 2256)
        self.assertEqual([f"{w.wk * 100:+.2f}" for w in lot.weeks],
                         ["-4.90", "-1.47", "+1.86", "+12.80", "-2.43", "-6.81", "-1.60", "+0.18", "+0.72",
                          "-2.51", "+0.92", "+1.11"])
        self.assertEqual([f"{w.cum * 100:+.2f}" for w in lot.weeks],
                         ["-4.90", "-6.30", "-4.55", "+7.66", "+5.05", "-2.11", "-3.68", "-3.50", "-2.81",
                          "-5.25", "-4.38", "-3.31"])
        self.assertEqual(round(lot.weeks[-1].pl), -66481)
        self.assertEqual(lot.weeks[-1].kind, "sell")

    def test_every_closed_lot_compounds_to_its_realized_return(self):
        closed = [x for x in self.lots if x.closed]
        self.assertEqual(len(closed), 94)
        for lot in closed:
            product = 1.0
            for w in lot.weeks:
                product *= 1 + w.wk
            realized = (lot.sell_amount - lot.cost) / lot.cost
            self.assertAlmostEqual(product - 1, realized, delta=1e-6, msg=lot.trade_id)
            self.assertAlmostEqual(lot.weeks[-1].cum, realized, delta=1e-6, msg=lot.trade_id)

    def test_held_lots_end_at_the_newest_close(self):
        for lot in (x for x in self.lots if not x.closed):
            closes = self.closes[lot.ticker]
            newest = max(closes)
            fx = 1.0
            if lot.market == "US":
                fx = calc.usd_rate(lot, next(t["buy_price"] for t in self.trades if t["id"] == lot.trade_id), closes)
            self.assertAlmostEqual(lot.weeks[-1].cum, (lot.qty * closes[newest] * fx - lot.cost) / lot.cost,
                                   delta=1e-9)

    def test_week_counts(self):
        closed = [x for x in self.lots if x.closed]
        self.assertEqual(sum(len(x.weeks) for x in closed), 779)
        self.assertEqual(sum(1 for x in closed for w in x.weeks if w.friday_closed), 30)


if __name__ == "__main__":
    unittest.main()
