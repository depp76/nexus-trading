"""tests/test_review_2026_12_12_codex_gemini.py — the second code review of
2026-12-12 (code review/codex.md, code review/gemini.md) on the return maths
(docs/ui.md 8.143):

1. this year's TWR of a history that began this year is the whole of it,
   the first deposit's own day included;
2. the TWR chain leaves out the deposit interest not paid yet, not every
   payment ever made, and a day that ends below zero adds nothing;
3. the XIRR's span runs between the days with money, a growth on the last
   grid point is found, and two rates inside one grid step are counted;
4. an infinite price is no price (the series, the live overlay);
5. a lot sold in more shares than it was bought in (a split no price series
   settles) takes its cost off once;
6. the weekly rows' KOSPI base in USD uses the rate of the day its close is of;
7. Trading History's P/L rate is colored by the rate as shown;
8. a sold lot's "since the sale" % is against the sell price in today's
   shares: the sale is tested for a split against its day's close, in the
   price thread, with one history per stock.
No network; temporary DB."""
import pytest
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

import trade_db
from portfolio.assets_calc import (
    Series, build, chain_twr, daily_values, mwr, summary, weekly_rows, xirr,
)
from tests.test_trade_db import TempDBMixin

app = QApplication.instance() or QApplication([])


def _row(date, securities, flow=0.0, fx=None, **extra):
    return {"date": date, "securities": securities, "flow": flow, "fx": fx, "total": securities,
            "principal": 0.0, "withdrawal": 0.0, "principal_usd": 0.0, **extra}


def _flow(date, amount, kind="deposit", id_=1):
    return {"id": id_, "date": date, "kind": kind, "amount": amount, "source": "manual"}


def _lot(ticker, date, price, qty, **sold):
    return {"ticker": ticker, "company": ticker, "market": "KOSPI", "buy_date": date, "buy_price": price,
            "qty": qty, "buy_amount": price * qty, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0, **sold}


# ---1. this year's TWR ---
class TestTwrThisYear(unittest.TestCase):

    def test_a_history_that_began_this_year_is_the_whole_of_it(self):
        # 10,000 in and bought on the first day, 10,200 at its close, flat after.
        daily = chain_twr([_row("2026-01-05", 10_200.0, 10_000.0, fx=1_000.0),
                           _row("2026-01-06", 10_200.0, fx=1_000.0)])
        s = summary(daily, Series({}), "2026")
        self.assertAlmostEqual(s["twr"], 0.02)
        self.assertAlmostEqual(s["twr_ytd"], 0.02)                 # was 0: divided by the first day's own growth
        self.assertAlmostEqual(s["twr_usd"], 0.02)
        self.assertAlmostEqual(s["twr_usd_ytd"], 0.02)

    def test_a_history_from_last_year_starts_at_its_last_close(self):
        daily = chain_twr([_row("2025-12-30", 110.0, 100.0), _row("2026-01-05", 121.0)])
        s = summary(daily, Series({}), "2026")
        self.assertAlmostEqual(s["twr"], 0.21)
        self.assertAlmostEqual(s["twr_ytd"], 0.10)


# ---2. the TWR chain's guards ---
class TestTwrGuards(unittest.TestCase):

    def test_paid_interest_is_money_in_the_account(self):
        # 10,000,000 in, 50,000 of deposit interest paid, 10,000,000 out; the
        # 50,000 left buy a stock that rises 20%. With every payment ever made
        # taken off the base, the base was 0 and the chain stopped for good.
        flows = [_flow("2026-01-02", 10_000_000.0), _flow("2026-01-12", 50_000.0, "interest", 2),
                 _flow("2026-01-13", 10_000_000.0, "withdrawal", 3)]
        prices = {"AAA": Series({"2026-01-14": 50_000.0, "2026-01-15": 60_000.0})}
        days = ["2026-01-02", "2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15"]
        daily = chain_twr(daily_values(flows, [_lot("AAA", "2026-01-14", 50_000.0, 1.0)], prices, Series({}),
                                       days, set()))
        self.assertEqual([round(r["accrued"]) for r in daily][1:], [50_000] * 4)       # the snapshots' figure stays
        self.assertEqual([round(r["accruing"]) for r in daily][1:], [0] * 4)           # nothing unpaid after the payment
        self.assertAlmostEqual((1 + daily[4]["twr"]) / (1 + daily[3]["twr"]), 1.2)

    def test_interest_not_paid_yet_is_still_left_out(self):
        # Code review 2026-12-09: an emptied account whose only content is the
        # interest building up towards a later payment does not chain on it.
        flows = [_flow("2026-01-02", 1_000_000.0), _flow("2026-01-05", 1_000_000.0, "withdrawal", 2),
                 _flow("2026-03-05", 900.0, "interest", 3)]
        days = ["2026-01-02", "2026-01-05", "2026-02-02", "2026-03-04", "2026-03-05", "2026-03-06"]
        daily = chain_twr(daily_values(flows, [], {}, Series({}), days, set()))
        self.assertGreater(daily[2]["accruing"], 0.0)
        self.assertEqual(daily[4]["accruing"], 0.0)
        self.assertAlmostEqual(daily[2]["twr"], daily[1]["twr"])
        self.assertAlmostEqual(daily[5]["twr"], daily[1]["twr"])
        self.assertLess(daily[5]["twr"], 0.001)

    def test_a_day_below_zero_does_not_turn_the_growth_negative(self):
        # A buy entered before its deposit, then a fall: the securities end the
        # day below zero. The growth went negative and stayed there (-122%).
        daily = chain_twr([_row("2026-01-05", 5_000_000.0, 5_000_000.0),
                           _row("2026-01-06", -1_000_000.0),
                           _row("2026-01-07", 94_000_000.0, 95_000_000.0),
                           _row("2026-01-08", 103_400_000.0)])
        self.assertTrue(all(1 + r["twr"] > 0 for r in daily))
        self.assertAlmostEqual((1 + daily[3]["twr"]) / (1 + daily[2]["twr"]), 1.1)

    def test_a_day_that_ends_at_zero_adds_nothing(self):
        # User decision 2026-12-12: zero is skipped like a negative end, so the
        # growth stays above 0 and the days after it chain on.
        daily = chain_twr([_row("2026-01-05", 100.0, 100.0), _row("2026-01-06", 0.0),
                           _row("2026-01-07", 100.0, 100.0), _row("2026-01-08", 105.0)])
        self.assertEqual([round(r["twr"], 9) for r in daily], [0.0, 0.0, 0.0, 0.05])
        # A withdrawal of everything is no loss: the money left at the close.
        daily = chain_twr([_row("2026-01-05", 100.0, 100.0), _row("2026-01-06", 0.0, -110.0)])
        self.assertAlmostEqual(daily[1]["twr"], 0.10)


# ---3. the XIRR ---
class TestXirr(unittest.TestCase):

    def test_an_empty_start_is_not_in_the_span(self):
        # Last year's close of an emptied account, 10,000,000 in on 1 March,
        # 11,000,000 at the year's end: +10%, not +12.1% over 365 days.
        g, days = xirr([("2025-12-31", -0.0), ("2026-03-01", -10_000_000.0), ("2026-12-31", 11_000_000.0)])
        self.assertAlmostEqual(g, 1.1, places=9)
        self.assertEqual(days, 305)

    def test_an_empty_end_is_not_in_the_span(self):
        # Everything withdrawn on 1 March; the empty months after it made +10% read +80%.
        g, days = xirr([("2026-01-01", -10_000_000.0), ("2026-03-01", 11_000_000.0), ("2026-12-31", 0.0)])
        self.assertAlmostEqual(g, 1.1, places=9)
        self.assertEqual(days, 59)

    def test_mwr_from_an_empty_year_end(self):
        daily = [_row("2025-12-31", 0.0), _row("2026-03-01", 10_000_000.0, 10_000_000.0),
                 _row("2026-12-31", 11_000_000.0)]
        g, _ = mwr(daily, daily[0])
        self.assertAlmostEqual(g - 1.0, 0.10, places=9)

    def test_only_zero_days_left_is_no_rate(self):
        self.assertEqual(xirr([("2026-01-01", -100.0), ("2026-02-01", 0.0)]), (None, 0))

    def test_the_last_grid_point_is_a_rate(self):
        # 100 in, 10,000 the next day: a growth of 100, the top of the range.
        self.assertEqual(xirr([("2026-01-05", -100.0), ("2026-01-06", 10_000.0)]), (100.0, 1))

    def test_two_rates_inside_one_grid_step_are_counted(self):
        # (x - 1.001)(x - 1.002)(x - 1.2) per day: growths 1.001^3, 1.002^3 and
        # 1.2^3 over the three days. The first two sit in one grid step, so
        # only the third showed a sign change and +72.8% was reported.
        flows = [("2026-01-05", -1_000_000_000.0), ("2026-01-06", 3_203_000_000.0),
                 ("2026-01-07", -3_406_602_000.0), ("2026-01-08", 1_203_602_400.0)]
        self.assertEqual(xirr(flows), (None, 3))

    def test_one_change_of_sign_keeps_its_rate(self):
        g, days = xirr([("2026-01-01", -100.0), ("2026-07-01", -100.0), ("2027-01-01", 220.0)])
        self.assertEqual(days, 365)
        self.assertAlmostEqual(-100.0 - 100.0 / g ** (181 / 365) + 220.0 / g, 0.0, places=6)


# ---4. an infinite price ---
class TestInfinitePrice(unittest.TestCase):

    def test_the_series_drops_it(self):
        s = Series({"2026-01-05": 100.0, "2026-01-06": float("inf"), "2026-01-07": float("nan")})
        self.assertEqual(s.dates, ["2026-01-05"])
        self.assertEqual(s.at("2026-01-08"), 100.0)

    def test_the_live_overlay_drops_it(self):
        from threads.account_threads import AssetTrendThread
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1},
                  {"ticker": "QQQM", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {"2026-01-09": 100.0}, "QQQM": {"2026-01-09": 200.0}}
        kospi = {"2026-01-09": 3_000.0}
        with patch("data_fetcher.get_kr_prices", return_value={"005930": float("inf")}), \
                patch("data_fetcher.yf_quote_batch", return_value={"QQQM": {"regularMarketPrice": float("inf")}}), \
                patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": float("inf")}):
            AssetTrendThread()._overlay_live(trades, prices, kospi, "2026-01-12")
        self.assertEqual(prices, {"005930": {"2026-01-09": 100.0}, "QQQM": {"2026-01-09": 200.0}})
        self.assertEqual(kospi, {"2026-01-09": 3_000.0})


# ---5. a sale in more shares than the lot was bought in ---
class TestSoldInSplitShares(unittest.TestCase):

    def test_the_cost_comes_off_once(self):
        # 10 bought for 1,000,000; after a 5-for-1 split 50 sold for 1,200,000.
        # No price series, so nothing puts the lot in the new shares.
        lot = _lot("ZZZ", "2026-01-05", 100_000.0, 10.0, sell_date="2026-01-08", sell_qty=50.0,
                   sell_price=24_000.0, sell_amount=1_200_000.0)
        days = {"2026-01-05": 100.0, "2026-01-08": 100.0, "2026-01-09": 100.0}
        out = build({"flows": [_flow("2026-01-05", 1_000_000.0)], "trades": [lot], "prices": {}, "kospi": days,
                     "fx": {}}, "2026-01-09")
        total = out["breakdown"]["total"]
        self.assertAlmostEqual(total["realized"], 200_000.0)                # was -3,800,000
        self.assertAlmostEqual(total["sum"], out["summary"]["total_pl"])    # the TESTING.md invariant

    def test_a_part_sale_is_unchanged(self):
        lot = _lot("ZZZ", "2026-01-05", 100.0, 10.0, sell_date="2026-01-08", sell_qty=4.0, sell_price=150.0,
                   sell_amount=600.0)
        days = {"2026-01-05": 100.0, "2026-01-08": 100.0, "2026-01-09": 100.0}
        out = build({"flows": [_flow("2026-01-05", 1_000.0)], "trades": [lot],
                     "prices": {"ZZZ": {"2026-01-05": 100.0, "2026-01-08": 150.0, "2026-01-09": 150.0}},
                     "kospi": days, "fx": {}}, "2026-01-09")
        total = out["breakdown"]["total"]
        self.assertAlmostEqual(total["realized"], 200.0)
        self.assertAlmostEqual(total["unrealized"], 300.0)
        self.assertAlmostEqual(total["sum"], out["summary"]["total_pl"])


# ---6. the weekly rows' KOSPI base ---
class TestWeeklyKospiBase(unittest.TestCase):

    def test_the_usd_base_uses_the_rate_of_the_close_it_is_of(self):
        # KOSPI has no close by the first day (a Sunday entry); the base falls
        # back to the first week's last day, whose rate is 1,250, not 1,000.
        daily = chain_twr([_row("2026-01-04", 100.0, 100.0, fx=1_000.0), _row("2026-01-09", 100.0, fx=1_250.0),
                           _row("2026-01-16", 100.0, fx=1_250.0)])
        rows = weekly_rows(daily, Series({"2026-01-09": 3_000.0, "2026-01-16": 3_300.0}))
        self.assertAlmostEqual(rows[-1]["kospi_cum"], 0.10)
        self.assertAlmostEqual(rows[-1]["kospi_cum_usd"], 0.10)            # was +37.5%
        self.assertAlmostEqual(rows[0]["kospi_cum_usd"], 0.0)

    def test_the_base_is_the_first_day_with_money_as_in_the_summary(self):
        daily = chain_twr([_row("2026-01-05", 0.0, fx=1_000.0), _row("2026-01-12", 100.0, 100.0, fx=1_000.0),
                           _row("2026-01-19", 100.0, fx=1_000.0)])
        kospi = Series({"2026-01-05": 2_000.0, "2026-01-12": 3_000.0, "2026-01-19": 3_300.0})
        rows = weekly_rows(daily, kospi)
        self.assertAlmostEqual(rows[-1]["kospi_cum"], 0.10)
        self.assertAlmostEqual(rows[-1]["kospi_cum"], summary(daily, kospi, "2026")["kospi"])


# ---7. Trading History's P/L rate color ---
@pytest.mark.ui
class TestHistoryRateColor(TempDBMixin, unittest.TestCase):

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        trade_db.init_db()
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def test_a_rate_shown_as_zero_is_plain(self):
        from ui.theme import TEXT
        tab = self._tab()
        rec = {"company": "A", "market": "KOSPI", "buy_date": "2026-01-01", "orig_key": "k1",
               "buy_price": 1_000_000.0, "qty": 100.0, "buy_amount": 100_000_000.0, "curr_price": 1_000_100.0,
               "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}
        tab._open_data, tab._closed_data = [rec], []
        tab._refresh_summary()
        amount, rate = tab._kpi_labels["pos_pl"][0], tab._kpi_labels["pos_pl_pct"][0]
        self.assertEqual(amount.text(), "+10,000")
        self.assertNotIn(TEXT, amount.styleSheet())                 # the amount is a profit
        self.assertEqual(rate.text(), "+0.0%")
        self.assertIn(TEXT, rate.styleSheet())                      # the rate as shown is 0 (8.73)
        tab._open_data = [dict(rec, curr_price=1_100_000.0)]
        tab._refresh_summary()
        self.assertEqual(rate.text(), "+10.0%")
        self.assertNotIn(TEXT, rate.styleSheet())


# ---8. a sold lot's % since the sale, after a split ---
class TestSoldLotSplit(TempDBMixin, unittest.TestCase):

    def test_the_rate_is_against_the_sell_price_in_todays_shares(self):
        from portfolio.history_calc import opportunity_pct
        self.assertAlmostEqual(opportunity_pct(64_000.0, 320_000.0), -80.0)          # the old figure
        self.assertAlmostEqual(opportunity_pct(64_000.0, 320_000.0, 5.0), 0.0)
        self.assertAlmostEqual(opportunity_pct(70_400.0, 320_000.0, 5.0), 10.0)
        self.assertEqual(opportunity_pct(64_000.0, 0.0, 5.0), 0.0)

    def _thread(self, days, prices):
        from threads.account_threads import PositionPriceFetchThread
        n = len(days)
        return PositionPriceFetchThread(["LS"] * n, ["010120"] * n, ["KOSPI"] * n, prices, [0] * n, [0] * n,
                                        [False] * n, [True] * n, buy_dates=days, split_check=[True] * n)

    @pytest.mark.ui
    def test_the_thread_tests_a_closed_lots_sale(self):
        import polars as pl
        frame = pl.DataFrame({"Date": ["2025-03-07", "2025-10-20"], "Close": [40_000.0, 62_200.0]})
        info = {"LS": {"code": "010120", "market": "KOSPI", "name": "LS"}}
        t = self._thread(["2025-10-21", "2025-03-10"], [320_000.0, 41_000.0])
        with patch("threads.account_threads.get_valuation_history", return_value=frame) as hist:
            rows = [t._compute_pl(i, "LS", info, {"010120": 64_000.0}, {}, {}) for i in range(2)]
        self.assertEqual([r["split"] for r in rows], [5.0, 1.0])
        self.assertEqual([r["curr_price"] for r in rows], [64_000.0, 64_000.0])
        # One history for both lots: the same start, the stock's earliest sale less ten days.
        self.assertEqual([c.args for c in hist.call_args_list], [("010120", "2025-02-28")] * 2)

    def test_a_close_more_than_ten_days_before_the_sale_is_none(self):
        import polars as pl
        frame = pl.DataFrame({"Date": ["2025-03-07"], "Close": [40_000.0]})      # the long history's only bar
        t = self._thread(["2025-10-21", "2025-03-10"], [320_000.0, 41_000.0])
        with patch("threads.account_threads.get_valuation_history", return_value=frame):
            self.assertIsNone(t._split_of(0, "010120", "KOSPI"))
            self.assertEqual(t._split_of(1, "010120", "KOSPI"), 1.0)

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        self._fetch = TradingHistoryTab._start_price_fetch
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        trade_db.init_db()
        trade_db.upsert_trades([{"company": "LS", "ticker": "010120", "market": "KOSPI", "buy_date": "2025-09-01",
                                 "buy_price": 300_000.0, "qty": 10.0, "buy_amount": 3_000_000.0,
                                 "sell_date": "2025-10-21", "sell_price": 320_000.0, "sell_qty": 10.0,
                                 "sell_amount": 3_200_000.0}])
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def _answer(self, tab, **result):
        rec = tab._closed_data[0]
        tab._price_req_id = 1
        tab._price_req = [(rec, rec.get("company"), rec.get("ticker", ""))]
        tab._on_prices_ready([{"index": 0, "ticker": "010120", "market": "KOSPI", "name": "LS", "curr_pl": 0.0,
                               "curr_pl_pct": 0.0, "wk1": 0.0, "wk2": 0.0, "mth1": 0.0, **result}], 1)
        return rec

    @pytest.mark.ui
    def test_the_tab_corrects_the_closed_row_and_keeps_it(self):
        tab = self._tab()
        rec = self._answer(tab, curr_price=64_000.0)                      # no split answer: as recorded
        self.assertAlmostEqual(rec["curr_pl_pct"], -80.0)
        rec = self._answer(tab, curr_price=0.0, split=5.0)                # the factor alone corrects the held quote
        self.assertAlmostEqual(rec["curr_pl_pct"], 0.0)
        self.assertEqual(rec["sell_price"], 320_000.0)                    # the record keeps its day's price
        tab.load_from_db()                                                # a reload keeps the factor
        again = tab._closed_data[0]
        self.assertIsNot(again, rec)
        self.assertAlmostEqual(again["curr_pl_pct"], 0.0)
        again["curr_days"] = 5                                            # the 60 s quote of a recent sale
        tab._on_realtime_prices_fetched({"010120": 70_400.0})
        self.assertAlmostEqual(again["curr_pl_pct"], 10.0)

    @pytest.mark.ui
    def test_the_price_fetch_hands_the_sale_to_the_thread(self):
        tab = self._tab()
        with patch("ui.history_tab.PositionPriceFetchThread") as thread, patch.object(tab, "_track_thread",
                                                                                     lambda t, attr=None: t):
            self._fetch(tab)
        args, kwargs = thread.call_args
        self.assertEqual(args[3], [320_000.0])                            # the fill price to test: the sale's
        self.assertEqual(kwargs["buy_dates"], ["2025-10-21"])
        self.assertEqual(kwargs["split_check"], [True])
        self.assertEqual(args[6], [False])                                # still a closed lot


if __name__ == "__main__":
    unittest.main()
