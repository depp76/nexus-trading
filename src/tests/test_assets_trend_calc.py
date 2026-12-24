"""tests/test_assets_trend_calc.py — the Total Assets tab (docs/ui.md 8.40, 8.44;
the Asset Trend tab until 2026-12-02): daily values rebuilt from the ledger
and the trades, the TWR chain in KRW and USD, the weekly rows and the summary
(portfolio.assets_calc), and the tab on made-up inputs. No network."""
import unittest


from portfolio.assets_calc import (
    PL_MONTH_START, PL_PARTS, Series, build, chain_twr, daily_values, pl_breakdown, summary,
    valuation_days, weekly_rows,
)


# Mon 2026-01-05 .. Fri 2026-01-16, two weeks of trading days.
CAL = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09",
       "2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15", "2026-01-16"]
FLOWS = [{"id": 1, "date": "2026-01-05", "kind": "deposit", "amount": 1000.0, "source": "manual"},
         {"id": 2, "date": "2026-01-12", "kind": "deposit", "amount": 1000.0, "source": "manual"},
         {"id": 3, "date": "2026-01-14", "kind": "to_cma", "amount": 500.0, "source": "manual"},
         {"id": 4, "date": "2026-01-15", "kind": "withdrawal", "amount": 300.0, "source": "manual"},
         {"id": 5, "date": "2026-01-16", "kind": "cma_interest", "amount": 5.0, "source": "kis_check"}]
TRADES = [{"ticker": "AAA", "market": "KOSPI", "buy_date": "2026-01-06", "buy_price": 100.0, "qty": 10.0,
           "buy_amount": 1001.0, "sell_date": "2026-01-13", "sell_qty": 5.0, "sell_amount": 599.0},
          {"ticker": "QQQM", "market": "US", "buy_date": "2026-01-12", "buy_price": 1400.0, "qty": 1.0,
           "buy_amount": 1400.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0},
          {"ticker": "ZZZ", "market": "KOSPI", "buy_date": "2026-01-16", "buy_price": 50.0, "qty": 1.0,
           "buy_amount": 50.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0}]
PRICES = {"AAA": {"2026-01-06": 100.0, "2026-01-09": 110.0, "2026-01-13": 120.0, "2026-01-16": 130.0},
          "QQQM": {"2026-01-12": 1.0, "2026-01-16": 1.1}, "ZZZ": {}}
FX = {"2026-01-02": 1400.0, "2026-01-16": 1500.0}
KOSPI = {d: 100.0 + i for i, d in enumerate(CAL)}


def _daily():
    days = valuation_days(FLOWS, TRADES, CAL, "2026-01-16")
    prices = {t: Series(p) for t, p in PRICES.items()}
    return chain_twr(daily_values(FLOWS, TRADES, prices, Series(FX), days, {"QQQM"}))


class TestDailyValues(unittest.TestCase):

    def test_cash_stocks_cma_and_total(self):
        d = {r["date"]: r for r in _daily()}
        r = d["2026-01-09"]
        self.assertEqual((r["cash"], r["stocks"]), (-1.0, 1100.0))            # 1000 - 1001; 10 x 110
        r = d["2026-01-16"]
        # cash: 1000 - 1001 + 1000 - 1400 + 599 - 500 - 300 - 50 = -652
        self.assertEqual(r["cash"], -652.0)
        # AAA 5 x 130 + QQQM 1 x 1.1 x 1500 + ZZZ at its buy price (no prices)
        self.assertAlmostEqual(r["stocks"], 650 + 1650 + 50)
        self.assertEqual(r["stale"], 1)
        self.assertEqual(r["cma"], 505.0)
        self.assertAlmostEqual(r["securities"], -652 + 2350 + 505)
        self.assertEqual((r["principal"], r["withdrawal"]), (2000.0, 300.0))
        self.assertAlmostEqual(r["total"], r["securities"] + 300)

    def test_twr_ignores_flows_and_internal_moves(self):
        d = {r["date"]: r for r in _daily()}
        # Week 1: 1000 in, AAA 100 -> 110 on 10 shares, fee 1: (1099 / 1000) - 1
        self.assertAlmostEqual(d["2026-01-09"]["twr"], 0.099)
        # The 01-12 deposit, the CMA move and the withdrawal change the securities but not the growth.
        prev, row = d["2026-01-09"], d["2026-01-12"]
        self.assertAlmostEqual((1 + row["twr"]) / (1 + prev["twr"]),
                               (row["securities"] - 1000) / prev["securities"])
        cma_day, before = d["2026-01-14"], d["2026-01-13"]
        self.assertAlmostEqual((1 + cma_day["twr"]) / (1 + before["twr"]), cma_day["securities"] / before["securities"])

    def test_weeks_and_summary(self):
        daily = _daily()
        weeks = weekly_rows(daily, Series(KOSPI))
        self.assertEqual([w["date"] for w in weeks], ["2026-01-09", "2026-01-16"])
        self.assertEqual([w["week"] for w in weeks], ["W02", "W03"])
        self.assertEqual([w["week_flow"] for w in weeks], [1000.0, 700.0])
        self.assertAlmostEqual((1 + weeks[0]["week_twr"]) * (1 + weeks[1]["week_twr"]) - 1, weeks[1]["twr"])
        self.assertAlmostEqual(weeks[1]["kospi_cum"], 109 / 100 - 1)            # from the first day's close
        self.assertAlmostEqual(weeks[1]["kospi_week"], 109 / 104 - 1)
        self.assertAlmostEqual(weeks[1]["excess"], weeks[1]["twr"] - weeks[1]["kospi_cum"])
        s = summary(daily, Series(KOSPI), "2026")
        self.assertEqual((s["since"], s["date"]), ("2026-01-05", "2026-01-16"))
        self.assertAlmostEqual(s["total_pl"], s["total"] - 2000)
        self.assertAlmostEqual(s["twr_ytd"], s["twr"])                          # no earlier year
        self.assertAlmostEqual(s["kospi"], 109 / 100 - 1)

    def test_an_overflowing_annual_rate_is_none(self):
        # 100 -> 800 in one day: 8 ** 365 overflows a float (code review/codex.md P0).
        flows = [{"id": 1, "date": "2026-01-05", "kind": "deposit", "amount": 100.0, "source": "manual"}]
        trades = [{"ticker": "AAA", "market": "KOSPI", "buy_date": "2026-01-05", "buy_price": 100.0, "qty": 1.0,
                   "buy_amount": 100.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0}]
        out = build({"flows": flows, "trades": trades, "kospi": {"2026-01-05": 100.0, "2026-01-06": 101.0},
                     "prices": {"AAA": {"2026-01-05": 100.0, "2026-01-06": 800.0}},
                     "fx": {"2026-01-02": 1400.0}}, "2026-01-06")
        s = out["summary"]
        self.assertAlmostEqual(s["total"], 800.0)
        self.assertAlmostEqual(s["twr"], 7.0)
        self.assertIsNone(s["twr_annual"])
        self.assertIsNone(s["twr_usd_annual"])

    def test_missing_is_the_held_lots_valued_at_cost(self):
        # code review/codex.md: a US holding without a rate is valued at cost and listed;
        # a sold-out ticker without prices is not held on the last day and is not.
        trades = [{"ticker": "QQQM", "market": "US", "buy_date": "2026-01-05", "buy_price": 1400.0, "qty": 1.0,
                   "buy_amount": 1400.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0},
                  {"ticker": "GONE", "market": "KOSPI", "buy_date": "2026-01-05", "buy_price": 50.0, "qty": 1.0,
                   "buy_amount": 50.0, "sell_date": "2026-01-07", "sell_qty": 1.0, "sell_amount": 55.0}]
        out = build({"flows": FLOWS, "trades": trades, "kospi": KOSPI, "fx": {},
                     "prices": {"QQQM": {"2026-01-05": 1.0, "2026-01-16": 1.1}, "GONE": {}}}, "2026-01-16")
        self.assertEqual(out["missing"], ["QQQM"])

    def test_build_from_thread_inputs(self):
        out = build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                    "2026-01-16")
        self.assertEqual(out["missing"], ["ZZZ"])
        self.assertEqual(len(out["weekly"]), 2)
        self.assertEqual(build({}, "2026-01-16")["daily"], [])


class TestWeeklyPlAndUsd(unittest.TestCase):

    def test_weekly_pl_leaves_flows_out(self):
        weeks = weekly_rows(_daily(), Series(KOSPI))
        # The first week's P/L is its total minus the principal put in.
        self.assertAlmostEqual(weeks[0]["week_pl"], weeks[0]["total"] - 1000)
        # Week 2 had 1000 of new principal and a withdrawal: neither is profit.
        self.assertAlmostEqual(weeks[1]["week_pl"], (weeks[1]["total"] - 2000) - (weeks[0]["total"] - 1000))
        self.assertAlmostEqual(sum(w["week_pl"] for w in weeks), weeks[-1]["cum_pl"])

    def test_the_week_s_change_of_the_total(self):
        # docs/ui.md 8.241: week 2 had 1000 of new principal and a withdrawal of 300; the withdrawn money
        # stays in the total, so the change is not the net flow plus the P/L.
        weeks = weekly_rows(_daily(), Series(KOSPI))
        self.assertAlmostEqual(weeks[0]["week_change"], weeks[0]["total"])
        self.assertAlmostEqual(weeks[1]["week_change"], weeks[1]["total"] - weeks[0]["total"])
        self.assertAlmostEqual(weeks[1]["week_change"], 1000.0 + weeks[1]["week_pl"])
        self.assertAlmostEqual(weeks[1]["week_flow"], 700.0)

    def test_usd_figures(self):
        daily = _daily()
        d = {r["date"]: r for r in daily}
        # Both deposits went in at 1400 (the rate on or before their day).
        self.assertAlmostEqual(d["2026-01-16"]["principal_usd"], 2000 / 1400)
        # The rate held at 1400 for week 1, so the USD TWR is the KRW one.
        self.assertAlmostEqual(d["2026-01-09"]["twr_usd"], d["2026-01-09"]["twr"])
        # 01-16 is valued at 1500: the USD growth of that day carries the rate's move.
        prev, row = d["2026-01-15"], d["2026-01-16"]
        self.assertAlmostEqual((1 + row["twr_usd"]) / (1 + prev["twr_usd"]),
                               ((row["securities"] - row["flow"]) / 1500) / (prev["securities"] / 1400))
        weeks = weekly_rows(daily, Series(KOSPI))
        self.assertAlmostEqual(weeks[1]["total_usd"], weeks[1]["total"] / 1500)
        self.assertAlmostEqual(weeks[1]["cum_pl_usd"], weeks[1]["total"] / 1500 - 2000 / 1400)
        self.assertAlmostEqual(weeks[1]["kospi_cum_usd"], (109 / 1500) / (100 / 1400) - 1)
        s = summary(daily, Series(KOSPI), "2026")
        self.assertAlmostEqual(s["total_pl_usd"], s["total"] / 1500 - 2000 / 1400)
        self.assertAlmostEqual(s["twr_usd"], row["twr_usd"])
        self.assertAlmostEqual(s["kospi_usd"], (109 / 1500) / (100 / 1400) - 1)


class TestPlBreakdown(unittest.TestCase):

    FLOWS = FLOWS + [{"id": 6, "date": "2025-12-30", "kind": "deposit", "amount": 100.0, "source": "manual"},
                     {"id": 7, "date": "2025-12-31", "kind": "dividend", "amount": 7.0, "name": "AAA"},
                     {"id": 8, "date": "2026-01-15", "kind": "dividend", "amount": 3.0, "name": "Gone Co"},
                     {"id": 9, "date": "2026-01-16", "kind": "interest", "amount": -1.0}]
    TRADES = TRADES + [{"ticker": "OLD", "company": "Old Co", "market": "KOSPI", "buy_date": "2025-12-30",
                        "buy_price": 10.0, "qty": 4.0, "buy_amount": 40.0, "sell_date": "2026-01-05",
                        "sell_qty": 4.0, "sell_amount": 30.0}]
    PRICES = dict(PRICES, OLD={"2025-12-30": 10.0, "2025-12-31": 12.0})

    def _run(self):
        prices = {t: Series(p) for t, p in self.PRICES.items()}
        return prices, pl_breakdown(self.FLOWS, self.TRADES, prices, Series(FX), {"QQQM"}, "2026-01-16")

    def test_parts_add_up_to_total_pl(self):
        prices, b = self._run()
        days = valuation_days(self.FLOWS, self.TRADES, CAL, "2026-01-16")
        last = daily_values(self.FLOWS, self.TRADES, prices, Series(FX), days, {"QQQM"})[-1]
        self.assertAlmostEqual(b["total"]["sum"], last["total"] - last["principal"])
        self.assertAlmostEqual(b["total"]["sum"], sum(b["total"][k] for k in PL_PARTS))
        # AAA: 5 sold for 599 against half of 1001; OLD: 30 against 40.
        self.assertAlmostEqual(b["total"]["realized"], (599 - 500.5) + (30 - 40))
        # Held: AAA 5 x 130 - 500.5, QQQM 1650 - 1400, ZZZ at cost.
        self.assertAlmostEqual(b["total"]["unrealized"], (650 - 500.5) + 250)
        self.assertEqual((b["total"]["dividend"], b["total"]["interest"], b["total"]["cma_interest"]), (10.0, -1.0, 5.0))

    def test_months_and_stocks(self):
        """One row per month from PL_MONTH_START to today's (user direction
        2026-12-02; one row per year before)."""
        _, b = self._run()
        self.assertEqual(PL_MONTH_START, "2025-01")
        labels = [r["month"] for r in b["months"]]
        self.assertEqual(labels, [f"2025-{m:02d}" for m in range(1, 13)] + ["2026-01"])   # nothing before 2025
        y = {r["month"]: r for r in b["months"]}
        self.assertAlmostEqual(y["2025-12"]["unrealized"], 8.0)                 # OLD 4 x 12 - 40 at 2025-12-31
        self.assertAlmostEqual(y["2025-12"]["unrealized"] + y["2026-01"]["unrealized"], b["total"]["unrealized"])
        self.assertEqual(y["2025-12"]["dividend"], 7.0)                         # income in the month of its date
        # The deposit interest paid 2026-01-16 built up from the ledger's first day,
        # 2025-12-30: 2 of its 18 days fall in December (docs/ui.md 8.61).
        self.assertAlmostEqual(y["2025-12"]["interest"], -2 / 18)
        self.assertAlmostEqual(y["2025-12"]["sum"], 15.0 - 2 / 18)
        # January 2026: both sales, the other dividend, the rest of the interest and the CMA interest.
        jan = y["2026-01"]
        self.assertAlmostEqual(jan["realized"], (599 - 500.5) + (30 - 40))
        self.assertEqual((jan["dividend"], jan["cma_interest"]), (3.0, 5.0))
        self.assertAlmostEqual(jan["interest"], -16 / 18)
        self.assertAlmostEqual(jan["unrealized"], b["total"]["unrealized"] - 8.0)   # the change over the month
        for month in labels[:11]:                                               # nothing happened before December
            self.assertEqual(y[month]["sum"], 0.0, month)
        for k in (*PL_PARTS, "sum"):                                            # the rows add up to the total row
            self.assertAlmostEqual(sum(r[k] for r in b["months"]), b["total"][k], msg=k)
        s = {r["ticker"]: r for r in b["stocks"]}
        self.assertAlmostEqual(s["AAA"]["sum"], 98.5 + 149.5 + 7)
        self.assertEqual(s["OLD"]["name"], "Old Co")
        self.assertEqual(s["Gone Co"]["dividend"], 3.0)                         # a dividend with no trade keeps its name
        self.assertEqual([r["ticker"] for r in b["stocks"]][:2], ["AAA", "QQQM"])  # 255 > 250, largest first


class TestAccruedInterest(unittest.TestCase):
    """docs/ui.md 8.61: deposit interest builds up over the days since the last
    payment instead of landing on its paying day."""

    FLOWS = [{"id": 1, "date": "2026-01-01", "kind": "deposit", "amount": 1000.0, "source": "manual"},
             {"id": 2, "date": "2026-01-11", "kind": "interest", "amount": 10.0},
             {"id": 3, "date": "2026-01-31", "kind": "interest", "amount": 22.0},
             {"id": 4, "date": "2026-01-31", "kind": "interest", "amount": -2.0},        # the tax line
             {"id": 5, "date": "2026-01-21", "kind": "cma_interest", "amount": 4.0}]

    def test_periods_and_accrual(self):
        from portfolio.assets_calc import accrual_periods, accrued
        periods = accrual_periods(self.FLOWS, "2026-02-28")
        self.assertEqual(periods, [("2025-12-31", "2026-01-11", 10.0), ("2026-01-11", "2026-01-31", 20.0)])
        self.assertAlmostEqual(accrued(periods, "2025-12-31"), 0.0)
        self.assertAlmostEqual(accrued(periods, "2026-01-06"), 10.0 * 6 / 11)
        self.assertAlmostEqual(accrued(periods, "2026-01-11"), 10.0)
        self.assertAlmostEqual(accrued(periods, "2026-01-21"), 10.0 + 20.0 * 10 / 20)
        self.assertAlmostEqual(accrued(periods, "2026-02-01"), 30.0)
        self.assertEqual(accrual_periods(self.FLOWS, "2026-01-20"), [("2025-12-31", "2026-01-11", 10.0)])

    def test_daily_cash_and_an_even_twr(self):
        days = [f"2026-01-{d:02d}" for d in range(1, 32)]
        daily = chain_twr(daily_values(self.FLOWS, [], {}, Series({}), days, set()))
        d = {r["date"]: r for r in daily}
        self.assertAlmostEqual(d["2026-01-06"]["cash"], 1000 + 10 * 6 / 11)
        self.assertAlmostEqual(d["2026-01-31"]["cash"], 1030.0)                 # all of it by the paying day
        self.assertAlmostEqual(d["2026-01-31"]["cma"], 4.0)                      # CMA interest stays on its day
        # No jump on a paying day: the 30 spreads over the month.
        r_pay = (1 + d["2026-01-31"]["twr"]) / (1 + d["2026-01-30"]["twr"]) - 1
        self.assertLess(r_pay, 0.0015)

    def test_breakdown_splits_by_month_and_keeps_the_total(self):
        flows = self.FLOWS + [{"id": 6, "date": "2026-02-10", "kind": "interest", "amount": 10.0}]
        b = pl_breakdown(flows, [], {}, Series({}), set(), "2026-02-28")
        m = {r["month"]: r for r in b["months"]}
        self.assertAlmostEqual(m["2026-01"]["interest"], 30.0)
        self.assertAlmostEqual(m["2026-02"]["interest"], 10.0 * 10 / 10)        # 2026-02-01..10 are all February
        self.assertAlmostEqual(b["total"]["interest"], 40.0)
        b = pl_breakdown(flows + [{"id": 7, "date": "2026-03-05", "kind": "interest", "amount": 25.0}],
                         [], {}, Series({}), set(), "2026-03-31")
        m = {r["month"]: r for r in b["months"]}
        self.assertAlmostEqual(m["2026-02"]["interest"], 10.0 + 25.0 * 18 / 23)   # 02-11..02-28
        self.assertAlmostEqual(m["2026-03"]["interest"], 25.0 * 5 / 23)


class TestSplitAdjustedLots(unittest.TestCase):
    """docs/ui.md 8.57: the closes are split-adjusted, the trades are not.
    The LS ELECTRIC case: bought at 320,000 and sold at 459,500 before a
    5-for-1 split, the series shows 64,000 / 91,900 for those days."""

    LS_CAL = ["2025-10-21", "2025-10-24", "2025-12-26", "2026-02-02", "2026-02-03"]
    LS_PRICES = {"010120": {"2025-10-21": 64000.0, "2025-10-24": 66000.0, "2025-12-26": 91900.0,
                            "2026-02-02": 95000.0, "2026-02-03": 96000.0}}
    LS_FLOWS = [{"id": 1, "date": "2025-10-21", "kind": "deposit", "amount": 4_000_000.0, "source": "manual"}]
    LS_TRADE = {"ticker": "010120", "market": "KOSPI", "buy_date": "2025-10-21", "buy_price": 320000.0,
                "qty": 10.0, "buy_amount": 3_200_480.0, "sell_date": "2025-12-26", "sell_qty": 10.0,
                "sell_price": 459500.0, "sell_amount": 4_585_000.0}

    def test_split_factor_steps(self):
        from portfolio.assets_calc import split_factor
        self.assertEqual(split_factor(320000, 62200), 5.0)          # the real LS ELECTRIC day
        self.assertEqual(split_factor(476500, 96000), 5.0)
        self.assertEqual(split_factor(100, 50.5), 2.0)
        self.assertEqual(split_factor(100, 1010), 0.1)              # a 1-for-10 reverse split
        self.assertEqual(split_factor(130, 100), 1.0)               # a wild day, not a split
        self.assertEqual(split_factor(76, 100), 1.0)
        self.assertEqual(split_factor(350, 100), 1.0)               # x3.5: between 3 and 4, no step fits
        self.assertEqual(split_factor(100, None), 1.0)
        self.assertEqual(split_factor(0, 100), 1.0)

    def test_lots_before_a_split_are_valued_at_the_real_price(self):
        def run(trade):
            return build({"flows": self.LS_FLOWS, "trades": [trade], "prices": self.LS_PRICES,
                          "kospi": {d: 100.0 for d in self.LS_CAL}, "fx": {}}, "2026-02-03")
        res = run(self.LS_TRADE)
        d = {r["date"]: r for r in res["daily"]}
        self.assertAlmostEqual(d["2025-10-24"]["stocks"], 50 * 66000.0)     # 10 old shares = 50 series shares
        self.assertAlmostEqual(d["2025-10-21"]["stocks"], 50 * 64000.0)
        # The buy day loses only the gap to the close and the fee, not four fifths of the lot.
        self.assertAlmostEqual(d["2025-10-21"]["total"], 4_000_000 - 3_200_480 + 50 * 64000)
        self.assertEqual(d["2025-12-26"]["stocks"], 0.0)                    # all 50 sold
        # The realized P/L is the recorded amounts: unchanged by the scaling.
        self.assertAlmostEqual(res["breakdown"]["total"]["realized"], 4_585_000 - 3_200_480)
        # Weekly P/L adds up to the final P/L, with no fake gain on the sale.
        weeks = res["weekly"]
        self.assertAlmostEqual(sum(w["week_pl"] for w in weeks), weeks[-1]["cum_pl"])
        sale_week = next(w for w in weeks if w["date"] >= "2025-12-26")
        self.assertAlmostEqual(sale_week["week_pl"], 4_585_000 - 50 * 66000)   # from the last close held

    def test_a_sale_after_the_split_in_new_shares(self):
        """Bought 10 before the split, sold the 50 new shares after it."""
        from portfolio.assets_calc import split_adjusted
        t = dict(self.LS_TRADE, sell_date="2026-02-03", sell_qty=50.0, sell_price=96000.0, sell_amount=4_790_000.0)
        prices = {k: Series(v) for k, v in self.LS_PRICES.items()}
        [a] = split_adjusted([t], prices, Series({}), set())
        self.assertEqual((a["qty"], a["sell_qty"], a["buy_price"]), (50.0, 50.0, 64000.0))
        self.assertEqual(a["split_factor"], (5.0, 1.0))
        self.assertEqual((a["buy_amount"], a["sell_amount"]), (t["buy_amount"], t["sell_amount"]))
        self.assertEqual(t["qty"], 10.0)                                     # the input is not changed

    def test_lots_without_a_split_pass_through(self):
        from portfolio.assets_calc import split_adjusted
        prices = {t: Series(p) for t, p in PRICES.items()}
        out = split_adjusted(TRADES, prices, Series(FX), {"QQQM"})
        self.assertTrue(all(a is t for a, t in zip(out, TRADES)))           # US lots compared in won


class TestWeeklySnapshots(unittest.TestCase):
    """docs/ui.md 8.59: a week is frozen once it has ended; a later change to
    the records shows as a difference until it is accepted."""

    def setUp(self):
        import trade_db
        trade_db.init_db()

    def test_week_closes_on_the_monday_after(self):
        from portfolio.assets_calc import week_closed, week_key
        self.assertEqual(week_key("2026-01-09"), "2026-W02")
        self.assertFalse(week_closed("2026-01-09", "2026-01-10"))     # Saturday
        self.assertFalse(week_closed("2026-01-09", "2026-01-11"))     # Sunday: a weekend entry can still land
        self.assertTrue(week_closed("2026-01-09", "2026-01-12"))      # Monday

    def test_weeks_end_on_friday(self):
        """docs/ui.md 8.85: a weekend day opens the next week, so a week ends
        on its Friday and closes on the Monday after it."""
        from portfolio.assets_calc import week_closed, week_key
        self.assertEqual(week_key("2026-01-10"), "2026-W03")                # Saturday -> next week
        self.assertEqual(week_key("2026-01-11"), "2026-W03")                # Sunday -> next week
        self.assertEqual(week_key("2026-12-27"), "2026-W53")                # 2026 has 53 ISO weeks
        self.assertEqual(week_key("2027-01-02"), "2027-W01")                # across the year end
        self.assertFalse(week_closed("2026-01-10", "2026-01-12"))           # its week ends on 01-16
        self.assertTrue(week_closed("2026-01-10", "2026-01-19"))

    def test_weekend_flow_opens_next_week(self):
        """A Saturday deposit (or the CMA's weekend interest) no longer moves
        the Friday value: it is in the next week's flow."""
        sat = FLOWS + [{"id": 9, "date": "2026-01-10", "kind": "deposit", "amount": 100.0, "source": "manual"}]
        weeks = build({"flows": sat, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                      "2026-01-16")["weekly"]
        base = build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                     "2026-01-16")["weekly"]
        self.assertEqual([w["date"] for w in weeks], ["2026-01-09", "2026-01-16"])
        self.assertEqual(weeks[0]["total"], base[0]["total"])
        self.assertEqual([w["week_flow"] for w in weeks], [1000.0, 800.0])
        self.assertAlmostEqual(weeks[1]["total"], base[1]["total"] + 100)

    def test_us_close_on_a_krx_holiday_friday(self):
        """A Friday the KRX is shut on still ends the week when a US series
        has that day: the US lot is valued at the Friday close."""
        cal = CAL[:-1]                                                      # 01-16 is a KRX holiday
        kospi = {d: KOSPI[d] for d in cal}
        prices = dict(PRICES, QQQM={"2026-01-12": 1.0, "2026-01-15": 1.0, "2026-01-16": 1.2})
        out = build({"flows": FLOWS[:-1], "trades": TRADES[:2], "prices": prices, "kospi": kospi, "fx": FX},
                    "2026-01-19")
        self.assertEqual([w["date"] for w in out["weekly"]], ["2026-01-09", "2026-01-16", "2026-01-19"])
        self.assertAlmostEqual(out["weekly"][1]["stocks"], 5 * 130 + 1.2 * 1500)

    def test_snapshot_with_another_date_differs(self):
        """A snapshot taken before 8.85 on a weekend date is flagged even when
        its total is the same, so 마감 갱신 moves it to the Friday."""
        from portfolio.assets_calc import reconcile_snapshots, snapshot_of
        first = build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                      "2026-01-16")["weekly"][0]
        saved = {"2026-W02": dict(snapshot_of(first), date="2026-01-11")}
        self.assertEqual(reconcile_snapshots([first], saved, "2026-01-16")[1], saved)

    def test_reconcile(self):
        from portfolio.assets_calc import reconcile_snapshots, snapshot_of
        weekly = build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                       "2026-01-16")["weekly"]
        first, last = weekly
        new, diffs = reconcile_snapshots(weekly, {}, "2026-01-16")
        self.assertEqual([n["week"] for n in new], ["2026-W02"])               # the open week is not frozen
        self.assertEqual(new[0]["total"], first["total"])
        self.assertEqual(reconcile_snapshots(weekly, {}, "2026-01-16", fx_source="yahoo"), ([], {}))
        stale = [dict(first, stale=1), last]
        self.assertEqual(reconcile_snapshots(stale, {}, "2026-01-16"), ([], {}))
        saved = {"2026-W02": snapshot_of(first)}
        self.assertEqual(reconcile_snapshots(weekly, saved, "2026-01-16"), ([], {}))
        moved = {"2026-W02": dict(snapshot_of(first), total=first["total"] - 5)}
        self.assertEqual(reconcile_snapshots(weekly, moved, "2026-01-16")[1], moved)
        tiny = {"2026-W02": dict(snapshot_of(first), total=first["total"] + 0.2)}   # under a won
        self.assertEqual(reconcile_snapshots(weekly, tiny, "2026-01-16")[1], {})

    def test_a_lagging_series_waits_a_week_past_the_close(self):
        """docs/ui.md 8.99: AAA's series stops on Tuesday 01-06 while KOSPI goes
        on to Friday 01-09. Its value carries the Tuesday close, so the week
        is not saved before LAG_GRACE_DAYS past its closing Monday (01-12), and
        is then (a halted stock never catches up)."""
        from portfolio.assets_calc import reconcile_snapshots
        prices = dict(PRICES, AAA={"2026-01-06": 100.0})
        weekly = build({"flows": FLOWS, "trades": TRADES, "prices": prices, "kospi": KOSPI, "fx": FX},
                       "2026-01-16")["weekly"]
        self.assertEqual(weekly[0]["lagging"], ["AAA"])
        self.assertFalse(weekly[0]["stale"])
        self.assertEqual(reconcile_snapshots(weekly[:1], {}, "2026-01-12"), ([], {}))
        self.assertEqual(reconcile_snapshots(weekly[:1], {}, "2026-01-18"), ([], {}))
        self.assertEqual([n["week"] for n in reconcile_snapshots(weekly[:1], {}, "2026-01-19")[0]], ["2026-W02"])
        # The full series lags nowhere.
        full = build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                     "2026-01-16")["weekly"]
        self.assertEqual([w["lagging"] for w in full], [[], []])

    def test_store_round_trip(self):
        import trade_db
        from portfolio.assets_calc import snapshot_of
        row = build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                    "2026-01-16")["weekly"][0]
        trade_db.save_weekly_snapshots([snapshot_of(row)])
        got = trade_db.load_weekly_snapshots()["2026-W02"]
        self.assertEqual((got["date"], got["total"]), (row["date"], row["total"]))
        trade_db.save_weekly_snapshots([dict(snapshot_of(row), total=1.0)])
        self.assertEqual(trade_db.load_weekly_snapshots()["2026-W02"]["total"], 1.0)


class TestLeadWeeks(unittest.TestCase):
    """docs/ui.md 8.112: the weekly table starts at 2025-W01, before the ledger."""

    KOSPI = {"2024-12-27": 2430.0, "2024-12-30": 2399.0, "2025-01-02": 2398.0, "2025-01-03": 2441.0,
             "2025-01-10": 2515.0, "2025-02-21": 2650.0, "2025-02-24": 2645.0, "2025-02-28": 2532.0}
    FLOWS = [{"id": 1, "date": "2025-02-24", "kind": "deposit", "amount": 100.0, "source": "manual"}]

    def _build(self):
        return build({"flows": self.FLOWS, "trades": [], "prices": {}, "kospi": self.KOSPI,
                      "fx": {"2024-12-01": 1400.0}}, "2025-03-04")

    def test_lead_weeks_carry_kospi_only(self):
        out = self._build()
        lead = out["lead_weeks"]
        self.assertEqual([r["week"] for r in lead], ["W01", "W02", "W08"])
        self.assertEqual(lead[0]["date"], "2025-01-03")                 # the week's last session
        self.assertAlmostEqual(lead[0]["kospi_week"], 2441 / 2430 - 1)  # against the Friday before
        self.assertTrue(all(r["lead"] and r["total"] == 0 and r["twr"] is None and r["kospi_cum"] is None
                            for r in lead))

    def test_lead_weeks_change_nothing_else(self):
        out = self._build()
        self.assertEqual(out["weekly"][0]["week"], "W09")
        # The base stays the first deposit's: the close before its day (2025-02-21; since
        # 2026-12-18, assets_calc.kospi_base -- 2645, that day's own close, before).
        self.assertAlmostEqual(out["weekly"][0]["kospi_cum"], 2532 / 2650 - 1)
        self.assertNotIn("2025-W01", {s["week"] for s in out["snapshot_new"]})

    def test_table_rows_from_2025_w01(self):
        # docs/ui.md 8.117: every figure that can be had, on a 2025-W01 base.
        out = self._build()
        rows = {r["week"]: r for r in out["table"]}
        base = 2430.0                                                   # 2024-12-27, the Friday before W01
        w01, w08, w09 = rows["W01"], rows["W08"], rows["W09"]
        self.assertAlmostEqual(w01["kospi_cum"], 2441 / base - 1)
        self.assertAlmostEqual(w01["kospi_cum"], w01["kospi_week"])     # the first week: both against the base
        self.assertEqual((w01["week_change"], w09["week_change"]), (0.0, w09["total"]))
        self.assertEqual((w01["twr"], w01["week_twr"]), (0.0, 0.0))       # no money, no return
        self.assertAlmostEqual(w08["excess"], -(2650 / base - 1))
        self.assertAlmostEqual(w09["kospi_cum"], 2532 / base - 1)
        self.assertAlmostEqual(w09["kospi_week"], 2532 / 2650 - 1)      # against the lead week before it
        self.assertAlmostEqual(w09["excess"], w09["twr"] - (2532 / base - 1))
        # The table's copies only: the weekly rows, snapshots and Dashboard keep the first deposit.
        self.assertAlmostEqual(out["weekly"][0]["kospi_cum"], 2532 / 2650 - 1)   # the close before 02-24
        self.assertIsNone(out["weekly"][0]["kospi_week"])
        self.assertIsNone(out["lead_weeks"][0]["twr"])

    def test_table_rows_without_the_base_close_keep_their_own(self):
        kospi = {d: v for d, v in self.KOSPI.items() if d >= "2025-02-24"}
        out = build({"flows": self.FLOWS, "trades": [], "prices": {}, "kospi": kospi, "fx": {"2024-12-01": 1400.0}},
                    "2025-03-04")
        self.assertAlmostEqual(out["table"][-1]["kospi_cum"], out["weekly"][-1]["kospi_cum"])

    def test_no_lead_weeks_after_a_ledger_from_2025_w01(self):
        flows = [dict(self.FLOWS[0], date="2025-01-02")]
        out = build({"flows": flows, "trades": [], "prices": {}, "kospi": self.KOSPI, "fx": {"2024-12-01": 1400.0}},
                    "2025-03-04")
        self.assertEqual(out["lead_weeks"], [])


class TestBaseRateSource(unittest.TestCase):
    """USD/KRW is the day's 매매기준율 (user direction 2026-12-02)."""


    def test_history_reads_only_new_pages_and_keeps_the_cache(self):
        import datetime as dt
        import json
        import os
        import tempfile
        from unittest.mock import patch
        import data.fx as fx
        import paths
        today = dt.date.today()
        days = [(today - dt.timedelta(days=i)).isoformat() for i in range(200)]
        pages = [dict.fromkeys(days[i:i + 60], 1300.0) for i in range(0, 200, 60)]
        calls = []

        def page(n):
            calls.append(n)
            return pages[n - 1] if n <= len(pages) else {}
        with tempfile.TemporaryDirectory() as tmp,                 patch.object(paths, "USD_KRW_BASE_CACHE_FILE", os.path.join(tmp, "fx.json")),                 patch.object(fx, "fetch_naver_usd_krw_base_page", page),                 patch.dict(fx._BASE_MEMO, {"rows": None, "fetched_at": None}):
            got = fx.get_usd_krw_base_history(days[150])
            self.assertEqual(calls, [1, 2, 3])
            self.assertEqual(min(got), days[150])
            with open(paths.USD_KRW_BASE_CACHE_FILE, encoding="utf-8") as f:
                self.assertNotIn(today.isoformat(), json.load(f))             # today's notice is re-read
            fx._BASE_MEMO.update(rows=None, fetched_at=None)                   # a new session: cache on disk only
            calls.clear()
            fx.get_usd_krw_base_history(days[150])
            self.assertEqual(calls, [1])


class TestMwr(unittest.TestCase):
    """The money-weighted return (docs/ui.md 8.62) on the
    document's check cases."""

    def _annual(self, cf):
        from portfolio.assets_calc import annual_rate, xirr
        return annual_rate(*xirr(cf))

    def test_one_deposit_ten_percent(self):
        self.assertAlmostEqual(self._annual([("2023-01-01", -1e6), ("2024-01-01", 1.1e6)]), 0.10, places=9)

    def test_a_later_deposit_runs_for_less_time(self):
        cf = [("2023-01-01", -1e6), ("2024-01-01", -5e5), ("2024-12-31", 1.76e6)]
        self.assertAlmostEqual(self._annual(cf), 0.10, places=9)

    def test_same_day_amounts_are_netted(self):
        # 400k withdrawn and 700k left on the last day: 1.1M back, 10%.
        cf = [("2023-01-01", -1e6), ("2024-01-01", 4e5), ("2024-01-01", 7e5)]
        self.assertAlmostEqual(self._annual(cf), 0.10, places=9)


    def test_a_few_days_are_solved_on_the_span(self):
        from portfolio.assets_calc import xirr
        growth, days = xirr([("2026-01-02", -100), ("2026-01-05", 105)])
        self.assertEqual(days, 3)
        self.assertAlmostEqual(growth, 1.05)

    def _row(self, date, securities, flow=0.0):
        return {"date": date, "securities": securities, "flow": flow}

    def test_daily_rows_use_the_securities_and_the_flows(self):
        from portfolio.assets_calc import annual_rate, mwr
        # Withdrawn money is not part of the end value (the screen's total would give 50%).
        daily = [self._row("2023-01-01", 1e6, 1e6), self._row("2023-06-01", 1.05e6),
                 self._row("2024-01-01", 7e5, -4e5)]
        self.assertAlmostEqual(annual_rate(*mwr(daily)), 0.10, places=9)
        # From a start row: its value goes in, its own flow is left out.
        growth, days = mwr(daily, daily[1])
        self.assertEqual(days, 214)
        self.assertAlmostEqual(growth, 1.1e6 / 1.05e6)

    def test_account_pl_ignores_moves_between_the_accounts(self):
        """docs/ui.md 8.70: a move between the stock account and the CMA changes
        each account's value and net money in by the same amount, so neither
        P/L nor the CMA's yield moves with it."""
        from portfolio.assets_calc import cma_yield

        def day(date, cash, stocks, cma, cma_in, flow=0.0):
            return {"date": date, "cash": cash, "stocks": stocks, "cma": cma, "cma_principal": cma_in,
                    "stock_cost": 40.0 if stocks else 0.0,
                    "securities": cash + stocks + cma, "flow": flow, "principal": 1000.0, "withdrawal": 0.0,
                    "total": cash + stocks + cma, "twr": 0.0, "twr_usd": 0.0, "principal_usd": 0.0, "fx": None}
        # 1,000 in; 600 to the CMA on day 1; 10 of interest by day 366; 300 back to stocks on day 366.
        before = [day("2025-01-01", 1000, 0, 0, 0, 1000), day("2025-01-02", 400, 0, 600, 600),
                  day("2026-01-02", 400, 50, 610, 600)]
        after = before[:-1] + [day("2026-01-02", 700, 50, 310, 300)]
        a, b = summary(before, Series({}), "2026"), summary(after, Series({}), "2026")
        # 주식 손익 is the held lots' value - cost (8.71): 50 - 40.
        self.assertEqual((a["stock_pl"], a["cma_interest"]), (10.0, 10.0))
        self.assertEqual((b["stock_pl"], b["cma_interest"]), (10.0, 10.0))
        self.assertEqual((a["stock_in"], b["stock_in"]), (400.0, 700.0))       # only the ledger fact moves
        self.assertAlmostEqual(cma_yield(before), 10 / 600)                     # 365 days at 600
        self.assertIsNone(cma_yield(before[:1]))

    def test_summary_has_the_mwr(self):
        daily = [dict(self._row("2025-01-01", 1e6, 1e6), twr=0.0, twr_usd=0.0, total=1e6, withdrawal=0.0,
                      principal=1e6, principal_usd=0.0, fx=None),
                 dict(self._row("2025-12-31", 1.1e6), twr=0.1, twr_usd=0.1, total=1.1e6, withdrawal=0.0,
                      principal=1e6, principal_usd=0.0, fx=None),
                 dict(self._row("2026-07-02", 1.21e6 + 5e5, 5e5), twr=0.21, twr_usd=0.21, total=1.71e6,
                      withdrawal=0.0, principal=1.5e6, principal_usd=0.0, fx=None)]
        s = summary(daily, Series({}), "2026")
        self.assertIsNotNone(s["mwr_annual"])
        self.assertAlmostEqual(s["mwr_ytd"], 0.10, places=9)     # 1.1M -> 1.21M, the deposit came on the last day

