"""The Dashboard tab (docs/ui.md 8.76): its figures are what Trading Universe
and Total Asset computed, matched by ticker, each area failing on its own."""
import math
import unittest
from unittest.mock import patch


from tests.test_assets_trend_calc import FLOWS, FX, KOSPI, PRICES, TRADES
from portfolio.assets_calc import build, week_pl
from portfolio.dashboard_calc import asset_series, composition, market_cards, perf_series


ROWS = [{"ticker": "^IXIC", "price": 19812.1, "changes": {"1d": 0.6}},
        {"ticker": "^NDX", "price": 21000.0, "changes": {"1d": 9.9}},          # Nasdaq-100: not a card
        {"ticker": "^KS11", "price": 2612.35, "changes": {"1d": 0.83}},
        {"ticker": "^GSPC", "price": 6021.6, "changes": {"1d": -0.42}}]       # no KOSDAQ row


def _result():
    return build({"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": FX}, "2026-01-16")


class TestDashboardCalc(unittest.TestCase):

    def test_market_cards_by_ticker_in_a_fixed_order(self):
        cards = market_cards(ROWS)
        self.assertEqual([c["label"] for c in cards],
                         ["KOSPI", "KOSDAQ", "S&P500", "NASDAQ", "DOW", "SOX", "USD/KRW", "DXY", "US 10Y", "KR 3Y",
                          "VIX", "VKOSPI", "WTI"])                                        # 8.108, 8.110, 8.139
        self.assertEqual((cards[0]["price"], cards[0]["change"]), (2612.35, 0.83))
        self.assertEqual((cards[1]["price"], cards[1]["change"]), (None, None))     # missing row
        self.assertEqual(cards[3]["price"], 19812.1)                                 # ^IXIC, not ^NDX
        self.assertEqual(market_cards(list(reversed(ROWS))), cards)                  # order does not matter
        bad = market_cards([{"ticker": "^KS11", "price": 0.0, "changes": {"1d": 0.0}}])
        self.assertEqual((bad[0]["price"], bad[0]["change"]), (None, None))         # no price: not a 0% day

    def test_each_card_in_its_own_unit(self):
        # docs/ui.md 8.78: the 10Y yield in % and bp, VIX / VKOSPI in points, WTI in dollars.
        from portfolio.dashboard_calc import format_change, format_price
        rows = [{"ticker": "^TNX", "price": 4.253, "changes": {"1d": 3.2}, "change_mode": "bp", "currency": "%"},
                {"ticker": "^VIX", "price": 15.1, "changes": {"1d": -0.4}, "change_mode": "abs", "currency": ""},
                {"ticker": "CL=F", "price": 71.2, "changes": {"1d": -0.45}, "change_mode": "abs", "currency": "$"},
                {"ticker": "VKOSPI", "price": 20.0, "changes": {"1d": 1.5}}]                # an older cache row
        cards = {c["ticker"]: c for c in market_cards(rows)}
        self.assertEqual((format_price(cards["^TNX"]), format_change(cards["^TNX"])), ("4.25%", "+3.2bp"))
        self.assertEqual((format_price(cards["^VIX"]), format_change(cards["^VIX"])), ("15.10", "-0.40p"))
        self.assertEqual((format_price(cards["CL=F"]), format_change(cards["CL=F"])), ("$71.20", "-$0.45"))
        self.assertEqual(format_change(cards["VKOSPI"]), "+1.50p")                  # abs by default
        self.assertEqual((format_price(cards["^KS11"]), format_change(cards["^KS11"])), ("-", "-"))
        won, = [c for c in market_cards([{"ticker": "KRW=X", "price": 1332.78, "changes": {"1d": -3.47}}]) if c["ticker"] == "KRW=X"]
        self.assertEqual(format_change(won), "-3.47")                               # no unit, docs/ui.md 8.247

    def test_mwr_cum_is_the_span_growth(self):
        # 8.78: the cumulative MWR is G - 1 of the same XIRR the annualised one is G^(365/days) - 1 of.
        from portfolio.assets_calc import annual_rate, mwr
        result = _result()
        s = result["summary"]
        g, days = mwr(result["daily"])
        self.assertAlmostEqual(s["mwr_cum"], g - 1)
        self.assertAlmostEqual(s["mwr_annual"], annual_rate(g, days))

    def test_week_pl_against_the_last_earlier_week(self):
        weekly = [{"date": "2026-01-09", "cum_pl": 99.0}, {"date": "2026-01-16", "cum_pl": 503.0}]
        self.assertEqual(week_pl(weekly, 503.0, "2026-01-16"), (404.0, "2026-01-09"))
        self.assertIsNone(week_pl(weekly[:1], 99.0, "2026-01-09"))                   # no earlier week
        # 8.85: on a Saturday the week is the new one, against the Friday just gone.
        self.assertEqual(week_pl(weekly, 510.0, "2026-01-17"), (7.0, "2026-01-16"))

    def test_composition_kinds(self):
        def res(**last):
            return {"daily": [dict({"date": "2026-01-16", "stocks": 0.0, "cash": 0.0, "cma": 0.0}, **last)]}
        donut = composition(res(stocks=600.0, cash=250.0, cma=150.0))
        self.assertEqual(donut["kind"], "donut")
        self.assertEqual(donut["total"], 1000.0)
        self.assertEqual([round(s, 2) for _k, _v, s in donut["parts"]], [0.6, 0.25, 0.15])
        self.assertEqual(composition(res())["kind"], "zero")
        table = composition(res(stocks=2350.0, cash=-652.0, cma=505.0))                # negative cash
        self.assertEqual(table["kind"], "table")
        self.assertEqual([s for _k, _v, s in table["parts"]], [None, None, None])     # no shares from |values|
        self.assertEqual(composition(res(cash=math.nan))["kind"], "missing")
        self.assertEqual(composition({})["kind"], "missing")

    def test_perf_series_breaks_on_a_missing_kospi(self):
        series = perf_series({"weekly": [{"date": "2026-01-09", "twr": 0.1, "kospi_cum": 0.04},
                                         {"date": "2026-01-16", "twr": 0.2, "kospi_cum": None}]})
        self.assertEqual(series["twr"], [10.0, 20.0])
        self.assertEqual(series["kospi"][1], None)
        self.assertEqual(series["mwr"], [None, None])                        # no daily rows
        self.assertEqual(perf_series({"weekly": []})["dates"], [])

    def test_asset_series_takes_the_weekly_amounts(self):
        # docs/ui.md 8.88: Total Asset's chart window moved here.
        s = asset_series({"weekly": [{"date": "2026-01-09", "securities": 2e8, "total": 3e8, "week_pl": 1e6},
                                     {"date": "2026-01-16", "securities": float("nan"), "total": 3.1e8,
                                      "week_pl": -5e5}]})
        self.assertEqual(s, {"dates": ["2026-01-09", "2026-01-16"], "securities": [2e8, None],
                             "total": [3e8, 3.1e8], "week_pl": [1e6, -5e5]})
        self.assertEqual(asset_series(None)["dates"], [])

    def test_asset_series_starts_at_zero_from_the_axis_start(self):
        # 8.100: the weeks from `start` to the first row, a week apart, at 0 won.
        s = asset_series({"weekly": [{"date": "2025-02-28", "securities": 5e7, "total": 5e7, "week_pl": 1e5}]},
                         "2025-02-01")
        self.assertEqual(s["dates"], ["2025-02-07", "2025-02-14", "2025-02-21", "2025-02-28"])
        self.assertEqual(s["securities"], [0.0, 0.0, 0.0, 5e7])
        self.assertEqual(s["total"], [0.0, 0.0, 0.0, 5e7])
        self.assertEqual(s["week_pl"], [None, None, None, 1e5])
        self.assertEqual(asset_series({"weekly": []}, "2025-01-01")["dates"], [])

    def test_charts_from_2025_w01(self):
        # 8.118: both weekly charts take Total Asset's table rows (8.117), from 2025-W01.
        from portfolio.assets_calc import build
        kospi = {"2024-12-27": 2430.0, "2025-01-03": 2441.0, "2025-02-21": 2650.0, "2025-02-24": 2645.0,
                 "2025-02-28": 2532.0}
        flows = [{"id": 1, "date": "2025-02-24", "kind": "deposit", "amount": 100.0, "source": "manual"}]
        result = build({"flows": flows, "trades": [], "prices": {}, "kospi": kospi, "fx": {"2024-12-01": 1400.0}},
                       "2025-03-04")
        perf = perf_series(result)
        self.assertEqual(perf["dates"][:3], ["2025-01-03", "2025-02-21", "2025-02-28"])   # then today's week
        self.assertEqual(perf["twr"][:2], [0.0, 0.0])                       # no money, no return
        self.assertEqual(perf["mwr"][:2], [0.0, 0.0])
        self.assertAlmostEqual(perf["kospi"][0], (2441 / 2430 - 1) * 100)  # on the 2025-W01 base
        self.assertAlmostEqual(perf["kospi"][2], (2532 / 2430 - 1) * 100)
        assets = asset_series(result, "2025-01-01")
        self.assertEqual(assets["dates"], perf["dates"])
        self.assertEqual(assets["total"][:2], [0.0, 0.0])
        self.assertEqual(assets["week_pl"][:2], [None, None])
        self.assertEqual(assets["total"][2], 100.0)

    def test_mwr_series_ends_at_the_mwr_cell(self):
        # 8.80: the line's last point is the MWR (누적) cell's value.
        from portfolio.dashboard_calc import mwr_series
        result = _result()
        dates = [w["date"] for w in result["weekly"]]
        values = mwr_series(result["daily"], dates)
        self.assertEqual(len(values), len(dates))
        self.assertAlmostEqual(values[-1], result["summary"]["mwr_cum"] * 100)
        self.assertEqual(mwr_series(result["daily"], ["1999-01-01"]), [None])

    def test_mwr_series_solves_only_what_changed(self):
        """code review/gemini.md 2026-12-05 P1: the 60-second update moves
        today's row only; the weeks before it keep their values instead of
        an XIRR per week on the UI thread."""
        from portfolio import dashboard_calc
        result = _result()
        daily, dates = result["daily"], [w["date"] for w in result["weekly"]]
        first = dashboard_calc.mwr_series(daily, dates)
        live = [dict(r) for r in daily]
        live[-1]["securities"] += 50.0                                        # a live tick on the last day
        with patch.object(dashboard_calc, "mwr", wraps=dashboard_calc.mwr) as solve:
            again = dashboard_calc.mwr_series(live, dates, prev=(daily, dates, first))
        self.assertEqual(solve.call_count, 1)                                 # the last week alone
        self.assertEqual(again[:-1], first[:-1])
        self.assertEqual(again, dashboard_calc.mwr_series(live, dates))       # same as solving every week
        early = [dict(r) for r in daily]
        early[0]["flow"] += 1.0                                               # an old row changed: all again
        with patch.object(dashboard_calc, "mwr", wraps=dashboard_calc.mwr) as solve:
            dashboard_calc.mwr_series(early, dates, prev=(daily, dates, first))
        self.assertEqual(solve.call_count, len(dates))


if __name__ == "__main__":
    unittest.main()
