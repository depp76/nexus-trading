"""tests/test_weekly_returns.py — Trading History's 주간 수익률 (docs/ui.md 8.221): portfolio/weekly_returns.py's
arithmetic on synthetic lots, the raw-close cache (data.raw_prices.get_krx_raw_closes), the server state and
route. No network and no user data (TESTING.md 4): the user's figures on the 2026-12-20 export are checked by
tools/weekly_returns_verify.py; lot 2256 is here as a fixture of its reference-day closes."""
import datetime as dt
import time
import unittest
from unittest.mock import patch

import polars as pl
from fastapi.testclient import TestClient

from data import raw_prices
from portfolio import weekly_returns as calc
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from server.weekly_state import WeeklyState

# Lot 2256 of the brief (005930, 2025-02-24 -> 2025-05-12, 35 shares at 57,300; KRX closes as traded): the buy
# day and each week's reference day, all a lot's weeks read.
LOT_2256_CLOSES = {"2025-02-24": 57300.0, "2025-02-28": 54500.0, "2025-03-07": 53700.0, "2025-03-14": 54700.0,
                   "2025-03-21": 61700.0, "2025-03-28": 60200.0, "2025-04-04": 56100.0, "2025-04-11": 55200.0,
                   "2025-04-18": 55300.0, "2025-04-25": 55700.0, "2025-05-02": 54300.0, "2025-05-09": 54800.0,
                   "2025-05-12": 57600.0}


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


class TestLivePrices(unittest.TestCase):
    """docs/ui.md 8.227: the held lots end at the live price while a session trades."""
    CLOSES = {"2026-12-14": 100.0, "2026-12-18": 110.0, "2026-12-21": 121.0}      # Mon, Fri, Mon

    def _lots(self, trades, closes, day="2026-12-22", price=132.0, ticker="005930"):
        return calc.weekly_lots(trades, {ticker: closes}, live={ticker: (price, day, "2026-12-22 13:05")})

    def test_the_week_under_way_ends_at_the_live_price(self):
        held, sold = self._lots([_trade(1, "2026-12-14", 10, 1000.0),
                                 _trade(2, "2026-12-14", 10, 1000.0, "2026-12-21", 10, 1200.0)], self.CLOSES)
        self.assertEqual([(w.ref, w.kind) for w in held.weeks], [("2026-12-18", "week"), ("2026-12-22", "open")])
        last = held.weeks[-1]
        self.assertAlmostEqual(last.wk, 132 / 110 - 1)
        self.assertAlmostEqual(last.cum, 0.32)
        self.assertAlmostEqual(last.pl, 320.0)
        self.assertEqual(last.label, "2026-12-22 현재가 (13:05 조회)")
        self.assertEqual((sold.weeks[-1].kind, sold.weeks[-1].pl, sold.weeks[-1].live), ("sell", 200.0, ""))
        view = calc.to_view([held, sold], "2026-12-21")
        self.assertEqual((view["live_at"], view["held"][0]["weeks"][-1]["live"]), ("2026-12-22 13:05",) * 2)

    def test_a_new_week_starts_with_its_first_quote(self):
        closes = {d: c for d, c in self.CLOSES.items() if d < "2026-12-21"}
        lot = self._lots([_trade(1, "2026-12-14", 10, 1000.0)], closes, day="2026-12-21")[0]
        self.assertEqual([(w.kind, w.live) for w in lot.weeks], [("week", ""), ("open", "2026-12-22 13:05")])
        self.assertAlmostEqual(lot.weeks[1].wk, 0.2)

    def test_the_day_s_close_replaces_the_quote(self):
        for day in ("2026-12-21", "2026-12-18"):
            lot = self._lots([_trade(1, "2026-12-14", 10, 1000.0)], self.CLOSES, day=day)[0]
            self.assertEqual((lot.weeks[-1].live, round(lot.weeks[-1].pl)), ("", 210))

    def test_a_lot_bought_today_has_its_first_week(self):
        lot = self._lots([_trade(1, "2026-12-22", 10, 1200.0)], {})[0]
        self.assertEqual((len(lot.weeks), lot.note), (1, ""))
        self.assertAlmostEqual(lot.weeks[0].cum, 0.1)

    def test_a_us_lot_keeps_its_buy_day_rate(self):
        trade = _trade(1, "2026-12-14", 10, 1400000.0, ticker="QQQM", market="US")      # 140,000 won at $100
        lot = self._lots([trade], self.CLOSES, ticker="QQQM")[0]
        self.assertAlmostEqual(lot.weeks[-1].cum, 0.32)
        bought_now = self._lots([dict(trade, buy_date="2026-12-22")], self.CLOSES, ticker="QQQM")[0]
        self.assertEqual((bought_now.weeks, bought_now.note), ([], "첫 종가 전"))      # no buy-day close, no rate

    def test_a_split_today_and_a_quote_no_split_explains(self):
        trade = _trade(1, "2026-12-14", 10, 1000.0)
        lot = self._lots([trade], self.CLOSES, price=26.4)[0]                             # 1 -> 5, then 132 / 5
        self.assertAlmostEqual(lot.weeks[-1].cum, 0.32)
        lot = self._lots([trade], self.CLOSES, price=121 * 2 / 7)[0]
        self.assertEqual((lot.weeks[-1].ref, lot.weeks[-1].live, lot.note), ("2026-12-21", "", ""))

    def test_the_view_follows_the_quotes_without_a_new_computation(self):
        quotes, builds = {}, []
        trades = [_trade(1, "2026-12-14", 10, 1000.0)]

        def fetch(trades, now):
            builds.append(now)
            return {"005930": self.CLOSES}, {}
        state = WeeklyState(clock=lambda: dt.datetime(2026, 12, 22, 13, 5), load_trades=lambda: list(trades),
                            quotes=lambda: dict(quotes))
        with patch("services.weekly_returns.fetch_closes", side_effect=fetch):
            self.assertIsNone(state.view()["result"])
            state.compute()
            pl = lambda: round(state.view()["result"]["held"][0]["weeks"][-1]["pl"])      # noqa: E731
            self.assertEqual((pl(), state.view()["result"]["live_at"]), (210, ""))
            for price in (132.0, 125.0):
                quotes["005930"] = (price, "2026-12-22", "2026-12-22 13:05")
                self.assertEqual(pl(), round(price * 10 - 1000))
                self.assertFalse(state.due())
            self.assertNotIn("inputs", state.view()["result"])
            quotes["005930"] = ("?", "2026-12-22", "2026-12-22 13:06")
            with self.assertLogs("server.weekly_state", "ERROR"):
                self.assertEqual(pl(), 210)                                               # the closes' result stays
        self.assertEqual(len(builds), 1)


class TestReviewFixes(unittest.TestCase):
    """code review/codex.md 2026-12-21."""

    def test_lot_2256_of_the_brief(self):
        trade = {**_trade(2256, "2025-02-24", 35, 2005800.0, "2025-05-12", 35, 1939319.0), "buy_price": 57300.0}
        lot = calc.weekly_lots([trade], {"005930": LOT_2256_CLOSES})[0]
        self.assertEqual([f"{w.wk * 100:+.2f}" for w in lot.weeks],
                         ["-4.90", "-1.47", "+1.86", "+12.80", "-2.43", "-6.81", "-1.60", "+0.18", "+0.72",
                          "-2.51", "+0.92", "+1.11"])
        self.assertEqual([f"{w.cum * 100:+.2f}" for w in lot.weeks],
                         ["-4.90", "-6.30", "-4.55", "+7.66", "+5.05", "-2.11", "-3.68", "-3.50", "-2.81",
                          "-5.25", "-4.38", "-3.31"])
        self.assertEqual((round(lot.weeks[-1].pl), lot.weeks[-1].kind), (-66481, "sell"))

    def _split_closes(self, after: float) -> dict:
        # 140,000 in the week of 2025-03-03, `after` (as traded) from the split on 2025-03-10 on.
        return {**{d: 140000.0 for d in _sessions("2025-03-03", "2025-03-07")},
                **{d: after for d in _sessions("2025-03-10", "2025-03-14")},
                **{d: after * 1.1 for d in _sessions("2025-03-17", "2025-03-19")}}

    def test_a_split_in_the_holding_keeps_the_value(self):
        # #1: 1 share at 140,000, a 2:1 split to 70,000, sold for 154,000: 0 %, 0 %, +10 %.
        trade = _trade(1, "2025-03-03", 1, 140000.0, "2025-03-19", 1, 154000.0, buy_price=140000.0)
        lot = calc.weekly_lots([trade], {"005930": self._split_closes(70000.0)})[0]
        self.assertEqual([round(w.wk * 100, 6) for w in lot.weeks], [0.0, 0.0, 10.0])

    def test_a_record_already_in_the_split_shares(self):
        # A KIS import may rewrite a lot bought before a split in today's shares (2 at 70,000).
        trade = _trade(1, "2025-03-03", 2, 140000.0, buy_price=70000.0)
        lot = calc.weekly_lots([trade], {"005930": self._split_closes(70000.0)})[0]
        self.assertEqual([round(w.cum * 100, 6) for w in lot.weeks], [0.0, 0.0, 10.0])

    def test_a_move_no_split_explains_holds_the_lot(self):
        lot = calc.weekly_lots([_trade(1, "2025-03-03", 1, 140000.0, buy_price=140000.0)],
                               {"005930": self._split_closes(40000.0)})[0]
        self.assertEqual((lot.weeks, lot.note), ([], "분할 비율 확인 불가 (2025-03-10)"))

    def test_a_limit_down_day_is_not_a_split(self):
        closes = {**self._split_closes(140000.0), "2025-03-12": 98000.0, "2025-03-13": 127400.0}   # -30 %, +30 %
        lot = calc.weekly_lots([_trade(1, "2025-03-03", 1, 140000.0, buy_price=140000.0)], {"005930": closes})[0]
        self.assertAlmostEqual(lot.weeks[1].wk, 0.0)                          # 03-14 is back at 140,000

    def test_missing_closes_are_not_one_week_of_the_whole_return(self):
        # #4: a lot bought 12-17 and sold 12-28 with no closes: no "+10 %" first week, the ticker counted.
        errors: dict = {}
        lots = calc.weekly_lots([_trade(1, "2026-12-17", 1, 100.0, "2026-12-28", 1, 110.0),
                                 _trade(2, "2026-12-01", 1, 100.0, ticker="000660")],
                                {"005930": {}, "000660": {"2026-12-01": 100.0, "2026-12-29": 100.0}}, errors=errors)
        lot = next(x for x in lots if x.ticker == "005930")
        self.assertEqual((lot.weeks, lot.note), ([], "가격 없음"))
        self.assertEqual(errors, {"005930": "종가 없음"})

    def test_a_lot_bought_after_the_newest_close_waits(self):
        errors: dict = {}
        lots = calc.weekly_lots([_trade(1, "2026-12-21", 1, 100.0), _trade(2, "2026-12-01", 1, 100.0, ticker="000660")],
                                {"005930": {}, "000660": {"2026-12-01": 100.0, "2026-12-18": 100.0}}, errors=errors)
        self.assertEqual((lots[1].note, errors), ("첫 종가 전", {}))

    def test_a_us_lot_without_its_buy_day_close_waits_for_none(self):
        # #5: a neighbouring day's close is not used, whatever else the series holds.
        trade = _trade(1, "2026-04-21", 1, 280_000.0, ticker="QQQM", market="US", buy_price=280_000.0)
        for closes in ({"2026-04-22": 200.0, "2026-04-24": 210.0},
                       {"2026-04-20": 199.0, "2026-04-22": 200.0, "2026-04-24": 210.0}):
            lot = calc.weekly_lots([trade], {"QQQM": closes})[0]
            self.assertEqual((lot.weeks, lot.note), ([], "매수일 달러 종가 없음"))

    def test_dividend_adjusted_closes_are_not_used(self):
        # #6: get_valuation_history's fallback to the dividend-adjusted closes makes the ticker "no prices".
        from services import weekly_returns as svc
        frame = pl.DataFrame({"Date": [dt.date(2026, 4, 21)], "Close": [200.0]})
        with patch.object(svc, "get_valuation_history", return_value=frame), \
                patch.object(svc, "adjusted_fallback_tickers", return_value={"QQQM"}):
            closes, errors = svc.fetch_closes([_trade(1, "2026-04-21", 1, 1.0, ticker="QQQM", market="US")],
                                              dt.datetime(2026, 12, 21, 10))
        self.assertEqual((closes, errors), ({}, {"QQQM": "상장 종가 없음"}))

    def test_the_us_close_settles_on_its_own_clock(self):
        # #3: computed 12-18 18:00 KST (the US 12-18 session not yet closed), asked 12-19 10:00 KST: due.
        from services import weekly_returns as svc
        us = [_trade(1, "2026-12-01", 1, 1.0, ticker="QQQM", market="US")]
        kr = [_trade(1, "2026-12-01", 1, 1.0)]
        self.assertEqual(svc.settled_days(us, dt.datetime(2026, 12, 18, 18)), (dt.date(2026, 12, 18), dt.date(2026, 12, 17)))
        self.assertEqual(svc.settled_days(us, dt.datetime(2026, 12, 19, 10)), (dt.date(2026, 12, 18), dt.date(2026, 12, 18)))
        self.assertEqual(svc.settled_days(kr, dt.datetime(2026, 12, 19, 10)), (dt.date(2026, 12, 18), None))
        for trades, due in ((us, True), (kr, False)):
            now = [dt.datetime(2026, 12, 18, 18)]
            state = WeeklyState(clock=lambda now=now: now[0], load_trades=lambda trades=trades: trades,
                                build=lambda t, n: {"errors": {}})
            state.compute()
            now[0] = dt.datetime(2026, 12, 19, 10)
            self.assertEqual(state.due(), due)

    def test_failed_tickers_are_tried_again_after_the_retry_time(self):
        # #7
        now = [dt.datetime(2026, 12, 21, 17)]
        results = [{"errors": {"005930": "KIS 500"}}, {"errors": {}}]
        trades = [_trade(1, "2026-12-01", 1, 1.0)]
        state = WeeklyState(clock=lambda: now[0], load_trades=lambda: list(trades), build=lambda t, n: results.pop(0))
        state.compute()
        self.assertFalse(state.due())
        now[0] += WeeklyState.RETRY
        self.assertTrue(state.due())
        state.compute()
        self.assertEqual(state.view()["result"]["errors"], {})
        now[0] += WeeklyState.RETRY
        self.assertFalse(state.due())

    def test_new_trades_do_not_wait_for_a_ticker_s_retry(self):
        now = [dt.datetime(2026, 12, 21, 17)]
        trades = [_trade(1, "2026-12-01", 1, 1.0)]
        state = WeeklyState(clock=lambda: now[0], load_trades=lambda: list(trades),
                            build=lambda t, n: {"errors": {"005930": "KIS 500"}})
        state.compute()
        trades.append(_trade(2, "2026-12-02", 1, 1.0))
        self.assertTrue(state.due())

    def test_a_failed_computation_waits_for_its_retry_time(self):
        # #8: a portfolio.db that keeps failing is not read again at every notice.
        now = [dt.datetime(2026, 12, 21, 17)]

        def broken():
            raise OSError("disk I/O error")

        state = WeeklyState(clock=lambda: now[0], load_trades=broken, build=lambda t, n: {})
        state.compute()
        self.assertIn("disk I/O error", state.view()["error"])
        self.assertFalse(state.due())
        now[0] += WeeklyState.RETRY - dt.timedelta(seconds=1)
        self.assertFalse(state.due())
        now[0] += dt.timedelta(seconds=1)
        self.assertTrue(state.due())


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

    def _asks(self, holidays=()):
        """(the asks made, a stand-in for _get_daily_prices without the bars of `holidays`)."""
        asked = []

        def fake(ticker, first, last, stop, **kw):
            asked.append((first.isoformat(), last.isoformat()))
            days = [dt.date.fromisoformat(d) for d in _sessions(first.isoformat(), last.isoformat(), holidays)]
            return pl.DataFrame({"Date": days, "Close": [1000.0] * len(days)},
                                schema={"Date": pl.Date, "Close": pl.Float64})
        return asked, patch.object(raw_prices, "_get_daily_prices", side_effect=fake)

    def test_a_stock_sold_out_is_never_asked_again(self):
        asked, patched = self._asks()
        first, end = dt.date(2025, 3, 3), dt.date(2025, 3, 7)
        with patched:
            for day in (12, 13, 14):
                got = raw_prices.get_krx_raw_closes("005930", first, dt.datetime(2025, 3, day, 17), end=end)
                self.assertEqual((min(got), max(got)), ("2025-03-03", "2025-03-07"))
            self.assertEqual(asked, [("2025-03-03", "2025-03-07")])
            # Bought again: the closes go on from the sell day, without a gap.
            got = raw_prices.get_krx_raw_closes("005930", first, dt.datetime(2025, 3, 14, 17))
        self.assertEqual(asked[1:], [("2025-03-08", "2025-03-14")])
        self.assertEqual(sorted(got), _sessions("2025-03-03", "2025-03-14"))

    def test_an_earlier_start_leaves_no_gap_before_the_closes_kept(self):
        asked, patched = self._asks()
        now = dt.datetime(2025, 3, 14, 17)
        with patched:
            raw_prices.get_krx_raw_closes("005930", dt.date(2025, 3, 10), now)
            raw_prices.get_krx_raw_closes("005930", dt.date(2025, 2, 3), now, end=dt.date(2025, 2, 5))
            got = raw_prices.get_krx_raw_closes("005930", dt.date(2025, 2, 3), now)
        self.assertEqual(asked[1:], [("2025-02-03", "2025-03-09")])
        self.assertEqual(sorted(got), _sessions("2025-02-03", "2025-03-14"))

    def test_a_past_holiday_is_asked_once_and_today_until_its_bar_is_there(self):
        holidays = ["2025-03-14"]
        asked, patched = self._asks(holidays)
        first = dt.date(2025, 3, 10)
        with patched:
            for _ in range(2):                                      # the 14th, no bar yet: KIS may be late
                raw_prices.get_krx_raw_closes("005930", first, dt.datetime(2025, 3, 14, 16))
            self.assertEqual(asked, [("2025-03-10", "2025-03-14"), ("2025-03-14", "2025-03-14")])
            asked.clear()
            for _ in range(2):                                      # the 15th: the 14th had none
                raw_prices.get_krx_raw_closes("005930", first, dt.datetime(2025, 3, 15, 10))
            self.assertEqual(asked, [("2025-03-14", "2025-03-14")])
            asked.clear()
            holidays.clear()                                        # KIS has it after all: found with the next day
            got = raw_prices.get_krx_raw_closes("005930", first, dt.datetime(2025, 3, 17, 17))
        self.assertEqual(asked, [("2025-03-14", "2025-03-17")])
        self.assertIn("2025-03-14", got)

    def test_a_file_without_until_is_read(self):
        raw_prices.save_json_cache(raw_prices.raw_closes_path("005930"),
                                   {"since": "2025-03-10", "closes": {"2025-03-10": 1.0, "2025-03-11": 2.0}},
                                   log=raw_prices.logger, what="test")
        asked, patched = self._asks()
        with patched:
            got = raw_prices.get_krx_raw_closes("005930", dt.date(2025, 3, 10), dt.datetime(2025, 3, 12, 17))
        self.assertEqual((asked, got["2025-03-10"]), ([("2025-03-12", "2025-03-12")], 1.0))


class TestSoldOut(unittest.TestCase):
    """docs/ui.md 8.240: a stock sold out is read up to its last sell day, then from the kept closes."""

    def test_only_a_ticker_with_no_share_left_ends(self):
        from services import weekly_returns as svc
        ends = {}
        trades = [_trade(1, "2026-03-02", 1, 1.0, "2026-03-10", 1, 1.0),
                  _trade(2, "2026-04-01", 1, 1.0, "2026-04-08", 1, 1.0),
                  _trade(3, "2026-03-02", 2, 1.0, "2026-03-10", 1, 1.0, ticker="000660"),
                  _trade(4, "2026-03-02", 1, 1.0, "2026-03-10", 1, 1.0, ticker="035420"),
                  _trade(5, "2026-04-02", 1, 1.0, ticker="035420")]
        with patch.object(svc, "get_krx_raw_closes",
                          side_effect=lambda t, start, now, end=None: ends.update({t: end}) or {}):
            svc.fetch_closes(trades, dt.datetime(2026, 12, 21, 17))
        self.assertEqual(ends, {"005930": dt.date(2026, 4, 8), "000660": None, "035420": None})

    def _us(self, days, trades, now):
        from services import weekly_returns as svc
        frame = pl.DataFrame({"Date": [dt.date.fromisoformat(d) for d in days], "Close": [200.0] * len(days)})
        with patch.object(svc, "get_valuation_history", return_value=frame) as fetch, \
                patch.object(svc, "adjusted_fallback_tickers", return_value=set()):
            closes, errors = svc.fetch_closes(trades, now)
        self.assertEqual(errors, {})
        return closes["QQQM"], fetch.call_count

    def test_a_us_stock_sold_out_is_kept_once_its_closes_cover_the_holding(self):
        now = dt.datetime(2026, 5, 20, 10)
        sold = [_trade(1, "2026-04-21", 1, 1.0, "2026-04-28", 1, 1.0, ticker="QQQM", market="US")]
        # The sell day's close is not there yet: asked again.
        self.assertEqual(self._us(_sessions("2026-04-21", "2026-04-27"), sold, now)[1], 1)
        whole = _sessions("2026-04-21", "2026-04-29")
        self.assertEqual(self._us(whole, sold, now)[1], 1)
        got, calls = self._us([], sold, now)
        self.assertEqual((sorted(got), calls), (whole, 0))
        # An earlier lot, or a new one, is not covered by the closes kept.
        earlier = [*sold, _trade(2, "2026-04-01", 1, 1.0, "2026-04-08", 1, 1.0, ticker="QQQM", market="US")]
        self.assertEqual(self._us(whole, earlier, now)[1], 1)
        again = [*sold, _trade(3, "2026-05-18", 1, 1.0, ticker="QQQM", market="US")]
        self.assertEqual(self._us(whole, again, now)[1], 1)

    def test_a_held_lot_without_closes_is_not_waiting_when_the_others_are_sold(self):
        trades = [_trade(1, "2026-03-02", 1, 100.0, "2026-03-06", 1, 100.0, ticker="000660"),
                  _trade(2, "2026-12-01", 1, 100.0)]
        closes = {"000660": dict.fromkeys(_sessions("2026-03-02", "2026-03-06"), 100.0), "005930": {}}
        for settled, note in (("2026-12-18", "가격 없음"), ("2026-11-30", "첫 종가 전")):
            lot = calc.weekly_lots(trades, closes, settled=settled)[1]
            self.assertEqual(lot.note, note)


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
        self.assertFalse(self.state.due())                  # not before the retry time (codex.md #8)
        self.now[0] += WeeklyState.RETRY
        self.assertTrue(self.state.due())

    def test_a_lasting_failure_is_asked_ever_less_often(self):
        self.state._build = lambda trades, now: {"errors": {"005930": "KIS 500"}}
        waits = []
        for _ in range(5):
            self.state.compute()
            waits.append(self.state._retry_at - self.now[0])
            self.now[0] = self.state._retry_at
        self.assertEqual([w.total_seconds() / 60 for w in waits], [10, 20, 40, 60, 60])
        self.state._build = lambda trades, now: {"errors": {}}
        self.state.compute()
        self.assertIsNone(self.state._retry_at)
        self.state._build = lambda trades, now: 1 / 0
        self.state.compute()
        self.assertEqual(self.state._retry_at - self.now[0], WeeklyState.RETRY)

    def test_the_server_computes_before_the_page_asks(self):
        state = UniverseState(("KOSPI",))
        with patch.object(state, "wait_for_network"), patch.object(state, "full_load"), \
                patch.object(state, "refresh_index_members"):
            app = create_app(state, Auth(password="pw", secret="s"), start_loop=True, weekly=self.state)
            with TestClient(app):
                deadline = time.monotonic() + 10
                while not self.builds and time.monotonic() < deadline:
                    time.sleep(0.01)
        self.assertEqual(len(self.builds), 1)
        self.assertEqual(self.state.view()["result"]["as_of"], "x")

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


if __name__ == "__main__":
    unittest.main()
