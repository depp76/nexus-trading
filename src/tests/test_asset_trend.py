"""tests/test_asset_trend.py — the Asset Trend tab (docs/ui.md 8.40): daily
values rebuilt from the ledger and the trades, the TWR chain, the weekly rows
and the summary (ui.asset_trend_calc), and the tab on made-up inputs. No network."""
import unittest

from PyQt6.QtWidgets import QApplication

from ui.asset_trend_calc import (
    PL_PARTS, Series, build, chain_twr, daily_values, pl_breakdown, summary, valuation_days, weekly_rows,
)

app = QApplication.instance() or QApplication([])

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
        weeks = weekly_rows(daily, Series(KOSPI), {"2026-01-09": 1234.0})
        self.assertEqual([w["date"] for w in weeks], ["2026-01-09", "2026-01-16"])
        self.assertEqual([w["week_flow"] for w in weeks], [1000.0, 700.0])
        self.assertEqual(weeks[0]["old_total"], 1234.0)
        self.assertIsNone(weeks[1]["old_total"])
        self.assertAlmostEqual((1 + weeks[0]["week_twr"]) * (1 + weeks[1]["week_twr"]) - 1, weeks[1]["twr"])
        self.assertAlmostEqual(weeks[1]["kospi_cum"], 109 / 104 - 1)            # from the first week's close
        s = summary(daily, Series(KOSPI), "2026")
        self.assertEqual((s["since"], s["date"]), ("2026-01-05", "2026-01-16"))
        self.assertAlmostEqual(s["total_pl"], s["total"] - 2000)
        self.assertAlmostEqual(s["twr_ytd"], s["twr"])                          # no earlier year
        self.assertAlmostEqual(s["kospi"], 109 / 100 - 1)

    def test_build_from_thread_inputs(self):
        out = build({"flows": FLOWS, "trades": TRADES, "old": {}, "prices": PRICES, "kospi": KOSPI, "fx": FX},
                    "2026-01-16")
        self.assertEqual(out["missing"], ["ZZZ"])
        self.assertEqual(len(out["weekly"]), 2)
        self.assertEqual(build({}, "2026-01-16")["daily"], [])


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

    def test_years_and_stocks(self):
        _, b = self._run()
        y = {r["year"]: r for r in b["years"]}
        self.assertEqual(sorted(y), ["2025", "2026"])
        self.assertAlmostEqual(y["2025"]["unrealized"], 8.0)                    # OLD 4 x 12 - 40 at 2025-12-31
        self.assertAlmostEqual(y["2025"]["unrealized"] + y["2026"]["unrealized"], b["total"]["unrealized"])
        self.assertEqual(y["2025"]["dividend"], 7.0)
        s = {r["ticker"]: r for r in b["stocks"]}
        self.assertAlmostEqual(s["AAA"]["sum"], 98.5 + 149.5 + 7)
        self.assertEqual(s["OLD"]["name"], "Old Co")
        self.assertEqual(s["Gone Co"]["dividend"], 3.0)                         # a dividend with no trade keeps its name
        self.assertEqual([r["ticker"] for r in b["stocks"]][:2], ["AAA", "QQQM"])  # 255 > 250, largest first


class TestAssetTrendTab(unittest.TestCase):

    def test_show_result(self):
        from ui.asset_trend_tab import AssetTrendTab
        tab = AssetTrendTab()
        tab.show_result(build({"flows": FLOWS, "trades": TRADES, "old": {"2026-01-09": 1000.0}, "prices": PRICES,
                               "kospi": KOSPI, "fx": FX}, "2026-01-16"))
        self.assertEqual(tab._table.rowCount(), 2)
        self.assertEqual(tab._table.item(0, 0).text(), "2026-01-16")             # newest first
        self.assertEqual(tab._table.item(1, 12).text(), "1,000")                 # old record
        self.assertEqual(tab._kpi.cells["principal"][0].text(), "2,000")
        self.assertIn("ZZZ", tab._footer.text())
        self.assertEqual(len(tab.fig.axes), 2)
        self.assertEqual(tab._pl_table.item(tab._pl_table.rowCount() - 1, 0).text(), "전체")
        self.assertEqual(tab._stock_table.rowCount(), 3)
        self.assertEqual(tab._stock_table.item(0, 1).text(), "QQQM")            # largest total first
