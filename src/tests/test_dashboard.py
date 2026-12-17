"""The Dashboard tab (docs/ui.md 8.76): its figures are what Trading Universe
and Total Asset computed, matched by ticker, each area failing on its own."""
import pytest
import math
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

from tests.test_assets_trend_calc import FLOWS, FX, KOSPI, PRICES, TRADES
from portfolio.assets_calc import build, week_pl
from portfolio.dashboard_calc import asset_series, composition, market_cards, perf_series

app = QApplication.instance() or QApplication([])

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
        self.assertEqual((format_price(cards["^VIX"]), format_change(cards["^VIX"])), ("15.10", "-0.40"))
        self.assertEqual((format_price(cards["CL=F"]), format_change(cards["CL=F"])), ("$71.20", "-$0.45"))
        self.assertEqual(format_change(cards["VKOSPI"]), "+1.50")                   # abs by default
        self.assertEqual((format_price(cards["^KS11"]), format_change(cards["^KS11"])), ("-", "-"))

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

    def test_colors_follow_the_shown_value(self):
        """docs/ui.md 8.73 (code review/gemini.md 2026-12-05 P1): no profit /
        loss color on a value shown as 0 -- "+0", "+0.0%"."""
        from ui.asset_kpis import fill_asset_kpis
        from ui.colors import LOSS, PROFIT
        result = _result()
        result["summary"].update(total_pl=0.2, stock_pl=-0.4, twr=0.0001, twr_ytd=-0.0004, mwr_cum=0.0006)
        got = {}
        fill_asset_kpis(lambda key, text, color=None, tooltip=None: got.__setitem__(key, (text, color)),
                        result, "2026-01-16")
        self.assertEqual(got["total_pl"], ("+0", None))
        self.assertEqual(got["stock_pl"][1], None)
        self.assertEqual(got["twr"], ("+0.0%", None))
        self.assertEqual(got["twr_ytd"], ("-0.0%", None))
        self.assertEqual(got["mwr_cum"], ("+0.1%", PROFIT))                   # rounds to 0.1%: colored
        result["summary"].update(total_pl=-0.6)
        fill_asset_kpis(lambda key, text, color=None, tooltip=None: got.__setitem__(key, (text, color)),
                        result, "2026-01-16")
        self.assertEqual(got["total_pl"], ("-1", LOSS))

    @pytest.mark.ui
    def test_axis_from_january_2025_by_month(self):
        # 8.80: ticks every month from 2025-01, the year on January.
        import matplotlib.dates as mdates

        from ui.dashboard_charts import PerfChart, _month_label
        chart = PerfChart()
        chart.show_data({"dates": ["2025-03-07", "2025-06-27"], "twr": [1.0, 2.0], "mwr": [1.0, 2.0],
                         "kospi": [0.5, 1.0]})
        ax = chart.fig.axes[0]
        left, right = (mdates.num2date(v).date().isoformat() for v in ax.get_xlim())
        self.assertEqual((left, right), ("2025-01-01", "2025-07-01"))
        chart.canvas.draw()
        ticks = [mdates.num2date(v).date().isoformat() for v in ax.get_xticks()]
        self.assertEqual(ticks[0], "2025-01-01")
        self.assertEqual(len(ticks), 7)                                          # 2025-01 .. 2025-07
        self.assertEqual(_month_label(mdates.date2num(__import__("datetime").date(2026, 1, 1))), "26.01")
        self.assertEqual(_month_label(mdates.date2num(__import__("datetime").date(2026, 2, 1))), "02")


@pytest.mark.ui
class TestDashboardTab(unittest.TestCase):

    def setUp(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        self.tab = DashboardTab()

    def _price(self, i):
        return self.tab.market_cell(i)[0].text()

    def test_markets_fill_and_a_failure_keeps_the_values(self):
        self.tab.set_index_rows(ROWS)
        self.assertEqual(self._price(0), "2,612.35")
        self.assertEqual(self._price(1), "-")
        self.assertEqual(self.tab._market_status.text(), "")                        # the time is the header's (8.100)
        self.tab.set_market_failed("timeout")
        self.assertEqual(self._price(0), "2,612.35")                                # last values stay
        self.assertIn("갱신 실패", self.tab._market_status.text())
        self.tab.set_index_rows(ROWS)
        self.assertNotIn("갱신 실패", self.tab._market_status.text())

    def test_same_figures_as_total_asset(self):
        from ui.assets_tab import TradingRecordTab
        assets = TradingRecordTab()
        assets.result_ready.connect(self.tab.set_asset_result)
        assets.show_result(_result())
        s = assets._result["summary"]
        cells = self.tab.kpi_cells
        self.assertEqual(cells["total"][0].text(), f"{s['total']:,.0f}")
        self.assertEqual(cells["total_pl"][0].text(), f"{s['total_pl']:+,.0f}")
        self.assertEqual(cells["mwr_ytd"][0].text(), f"{s['mwr_ytd'] * 100:+.1f}%")
        # The weekly table's last row and this week's P/L agree.
        got = week_pl(assets._result["weekly"], s["total_pl"], __import__("datetime").date.today().isoformat())
        self.assertEqual(cells["week_pl"][0].text(), f"{got[0]:+,.0f}" if got else "-")
        self.assertEqual(self.tab._asset_status.text(), "")                         # the time is the header's (8.100)
        self.assertIn("평가 기준일 2026-01-16", self.tab._kpi.toolTip())

    def test_asset_failure_marks_only_its_area(self):
        self.tab.set_index_rows(ROWS)
        self.tab.set_asset_result(_result())
        total = self.tab._kpi.cells["total"][0].text()
        self.tab.set_asset_failed("network")
        self.assertEqual(self.tab._kpi.cells["total"][0].text(), total)
        self.assertIn("계산 실패", self.tab._asset_status.text())
        self.assertNotIn("실패", self.tab._market_status.text())
        self.tab.set_asset_result({"summary": {}, "daily": [], "weekly": []})          # empty ledger clears
        self.assertEqual(self.tab._kpi.cells["total"][0].text(), "-")

    def test_donut_labels_sit_on_the_chart(self):
        # 8.78: name, amount and share on the ring, or just outside a thin slice.
        from ui.dashboard_charts import short_amount
        self.assertEqual(short_amount(100_021_025), "1.00억")
        self.assertEqual(short_amount(93_934_925), "9,393만")
        self.assertEqual(short_amount(512), "512")
        self.tab._comp_chart.show_data({"kind": "donut", "date": "2026-12-04", "total": 1000.0,
                                        "parts": [("stocks", 30.0, 0.03), ("cash", 470.0, 0.47), ("cma", 500.0, 0.5)]})
        ax = self.tab._comp_chart.fig.axes[0]
        texts = [t.get_text() for t in ax.texts]
        self.assertIn("예수금\n470\n47%", texts)
        self.assertIn("주식\n30\n3%", texts)                                  # outside, with a leader line
        self.assertIsNone(ax.get_legend())

    def test_donut_labels_leave_a_thin_ring(self):
        # 8.81: a label that does not fit the ring's thickness goes outside;
        # a resize that changes that redraws the chart.
        from ui.dashboard_charts import CompositionChart
        chart = CompositionChart()

        def size(w, h):
            chart.resize(w, h)
            app.processEvents()                                               # the canvas follows its widget
        chart.show()
        size(1400, 900)
        comp = {"kind": "donut", "date": "x", "total": 200_588_950.0,
                "parts": [("stocks", 6_633_000.0, 0.033), ("cash", 93_934_925.0, 0.468), ("cma", 100_021_025.0, 0.499)]}
        chart.show_data(comp)
        self.assertEqual(chart.inside, (False, True, True))                   # 3%: always outside
        drawn = chart.draw_count
        size(300, 170)
        self.assertEqual(chart.inside, (False, False, False))                 # too thin for any label
        size(1400, 900)
        self.assertEqual(chart.inside, (False, True, True))
        self.assertEqual(chart.draw_count, drawn)                             # a resize is not new data

    def test_twr_marker_follows_the_mouse(self):
        chart = self.tab._perf_chart
        chart.show_data({"dates": ["2026-01-09", "2026-01-16"], "twr": [10.0, 20.0], "mwr": [12.0, 25.5],
                         "kospi": [4.0, None]})
        chart.show_hover(1)
        vline, dots, box = chart._hover
        self.assertEqual([k for k, _d in dots], ["twr", "mwr", "kospi"])
        self.assertIn("누적 MWR  +25.5%", box.get_text())
        self.assertTrue(box.get_visible())
        self.assertIn("2026-01-16", box.get_text())
        self.assertIn("+20.0%", box.get_text())
        self.assertIn("KOSPI  -", box.get_text())                                      # no close that week
        chart.show_hover(None)
        self.assertFalse(box.get_visible())

    def test_asset_chart_stacks_and_marks_the_week(self):
        # docs/ui.md 8.88: securities + withdrawn as stacked areas in 100M won.
        chart = self.tab._asset_chart
        chart.show_data({"dates": ["2026-01-09", "2026-01-16"], "securities": [2e8, 2.5e8],
                         "total": [3e8, 3.2e8], "week_pl": [1_000_000.0, None]})
        ax = chart.fig.axes[0]
        self.assertEqual(ax.get_legend_handles_labels()[1], ["증권 계좌", "출금 (다른 자산)"])
        self.assertEqual(ax.yaxis.get_major_formatter()(3, 0), "3억")
        chart.show_hover(1)
        vline, dots, box = chart._hover
        self.assertEqual([(k, d.get_ydata()[0]) for k, d in dots], [("securities", 2.5), ("total", 3.2)])
        text = box.get_text()
        for part in ("2026-01-16", "총자산  320,000,000", "증권 계좌  250,000,000", "출금  70,000,000", "주간 손익  -"):
            self.assertIn(part, text)
        chart.show_hover(None)
        self.assertFalse(box.get_visible())

    def test_asset_chart_follows_the_result(self):
        self.tab.set_asset_result(_result())
        drawn = self.tab._asset_chart.draw_count
        self.assertEqual(self.tab._asset_chart._series, asset_series(_result(), "2025-01-01"))
        self.tab.set_asset_result(_result())                                          # same values
        self.assertEqual(self.tab._asset_chart.draw_count, drawn)

    def _weeks(self, first: str, n: int) -> list:
        import datetime as dt
        d0 = dt.date.fromisoformat(first)
        dates = [(d0 + dt.timedelta(weeks=i)).isoformat() for i in range(n)]
        return dates

    def test_weekly_charts_show_two_years_and_scroll(self):
        # docs/ui.md 8.89: 24 months in view, a scroll bar over a longer span,
        # both weekly charts on the same months.
        import datetime as dt
        tab = self.tab
        dates = self._weeks("2025-02-28", 140)                                 # to 2027-10
        n = len(dates)
        tab._asset_chart.show_data({"dates": dates, "securities": [1e8] * n, "total": [2e8] * n,
                                    "week_pl": [0.0] * n})
        tab._perf_chart.show_data({"dates": dates, "twr": [1.0] * n, "mwr": [1.0] * n, "kospi": [0.5] * n})
        for chart in (tab._asset_chart, tab._perf_chart):
            self.assertFalse(chart.scroll.isHidden())
            self.assertEqual(chart.view_range(), (dt.date(2025, 11, 1), dt.date(2027, 11, 1)))   # newest months
        tab._asset_chart.scroll.setValue(0)
        for chart in (tab._asset_chart, tab._perf_chart):
            self.assertEqual(chart.view_range(), (dt.date(2025, 1, 1), dt.date(2027, 1, 1)))
        # A new result keeps a scrolled-back window; one at the newest months follows the data.
        tab._perf_chart.show_data({"dates": dates, "twr": [2.0] * n, "mwr": [1.0] * n, "kospi": [0.5] * n})
        self.assertEqual(tab._perf_chart.view_range()[0], dt.date(2025, 1, 1))
        tab._perf_chart.scroll.setValue(tab._perf_chart.scroll.maximum())
        more = self._weeks("2025-02-28", 150)
        m = len(more)
        tab._perf_chart.show_data({"dates": more, "twr": [1.0] * m, "mwr": [1.0] * m, "kospi": [0.5] * m})
        self.assertEqual(tab._perf_chart.view_range()[1], dt.date(2028, 2, 1))       # last week 2028-01-06

    def test_two_years_or_less_has_no_scroll_bar(self):
        import datetime as dt
        chart = self.tab._asset_chart
        dates = self._weeks("2025-02-28", 95)                                  # to 2026-12
        n = len(dates)
        chart.show_data({"dates": dates, "securities": [1e8] * n, "total": [2e8] * n, "week_pl": [0.0] * n})
        self.assertTrue(chart.scroll.isHidden())
        self.assertEqual(chart.view_range(), (dt.date(2025, 1, 1), dt.date(2027, 1, 1)))

    def test_nothing_moves_when_the_data_arrives(self):
        # docs/ui.md 8.79: cards, strips and charts keep their geometry through
        # the empty start, quotes, a result, failures, a long message and an
        # empty ledger; the message no longer opens a footer row.
        from PyQt6.QtWidgets import QApplication
        tab = self.tab
        tab.resize(1600, 760)
        tab.show()

        def geometry():
            QApplication.processEvents()
            boxes = [tab._market.geometry(), tab._us.geometry(), tab._kpi.geometry(), tab._perf.geometry(),
                      tab._comp_chart.parentWidget().geometry(), tab._asset_chart.parentWidget().geometry(),
                      tab._perf_chart.parentWidget().geometry()]
            return [b.getRect() for b in boxes]
        base = geometry()
        rows = [{"ticker": "^KS11", "price": 2612.35, "changes": {"1d": 0.83}},
                {"ticker": "CL=F", "price": 71.2, "changes": {"1d": -0.45}, "change_mode": "abs", "currency": "$"}]
        result = _result()
        # A few synthetic weeks annualise to millions of percent; a real rate
        # fits the reserved +000.0% (a wider one widens its cell by design, 8.75).
        result["summary"].update(twr_annual=0.742, mwr_annual=1.28)
        for step in (lambda: tab.set_index_rows(rows), lambda: tab.set_asset_result(result),
                     lambda: tab.set_market_failed("timeout " * 30), lambda: tab.set_asset_failed("network " * 30),
                     lambda: tab.show_status_message("총자산 계산 완료 " * 20),
                     lambda: tab.set_asset_result({"summary": {}, "daily": [], "weekly": []})):
            step()
            self.assertEqual(geometry(), base)
        self.assertIn("총자산 계산 완료", tab._message.text())
        tab._clear_message()
        self.assertEqual(tab._message.text(), "")

    def test_donut_keeps_its_size(self):
        # 8.79: a thin slice's outside label no longer shrinks the ring.
        chart = self.tab._comp_chart
        chart.resize(500, 300)

        def box(parts):
            chart.show_data({"kind": "donut", "date": "x", "total": 100.0, "parts": parts})
            chart.canvas.draw()
            return tuple(round(v, 3) for v in chart.fig.axes[0].get_window_extent().bounds)
        self.assertEqual(box([("stocks", 30.0, 0.3), ("cash", 40.0, 0.4), ("cma", 30.0, 0.3)]),
                         box([("stocks", 3.0, 0.03), ("cash", 47.0, 0.47), ("cma", 50.0, 0.5)]))

    def test_charts_redraw_only_on_their_own_change(self):
        self.tab.set_asset_result(_result())
        drawn = (self.tab._comp_chart.draw_count, self.tab._perf_chart.draw_count)
        self.tab.set_asset_result(_result())                                          # same values
        self.tab.set_index_rows(ROWS)                                                 # markets only
        self.assertEqual((self.tab._comp_chart.draw_count, self.tab._perf_chart.draw_count), drawn)

    def test_shown_first_asks_for_the_assets_once(self):
        from ui.assets_tab import TradingRecordTab
        assets = TradingRecordTab()
        self.tab.assets_needed.connect(assets.ensure_loaded)
        with patch("ui.assets_tab.AssetTrendThread.start") as start:
            self.tab.show()
            self.addCleanup(self.tab.close)
            app.processEvents()
            assets.show()                                       # then Total Asset: no second computation
            self.addCleanup(assets.close)
            app.processEvents()
        self.assertEqual(start.call_count, 1)

    def test_market_strip_has_the_wealth_strips_frame(self):
        # 8.100 / 8.108 / 8.114: three strips, each as wide and as tall as the wealth strip;
        # 8.116: one strip a country, Korea with its flows, then the US.
        self.tab.resize(1600, 700)
        self.tab.show()
        self.addCleanup(self.tab.close)
        self.tab.set_index_rows(ROWS)
        app.processEvents()
        kpi = self.tab._kpi.geometry()
        for strip in (self.tab._market, self.tab._us):
            g = strip.geometry()
            self.assertEqual((g.x(), g.width(), g.height()), (kpi.x(), kpi.width(), kpi.height()))
        self.assertEqual(list(self.tab._market.cells),
                         ["^KS11", "^KQ11", "VKOSPI", "KRW=X", "KR3YT",
                          "breadth", "foreign", "institutional", "futures", "program"])
        self.assertEqual(list(self.tab._us.cells),                                  # the Dow since 8.139
                         ["^GSPC", "^IXIC", "^DJI", "^VIX", "DX-Y.NYB", "^TNX", "curve", "^SOX", "CL=F"])   # 8.172
        # Every market card is on a strip, once.
        from portfolio.dashboard_calc import MARKET_INDICES
        from portfolio.dashboard_calc import PULSE_CARDS
        tickers = [k for s in (self.tab._market, self.tab._us) for k in s.cells
                   if k not in PULSE_CARDS and k != "curve"]
        self.assertEqual(sorted(tickers), sorted(t for _label, t in MARKET_INDICES))
        # 8.110: one cell width over both market strips, so their columns line up.
        widths = {w.width() for s in (self.tab._market, self.tab._us) for w in s.cell_widgets.values()}
        self.assertEqual(len(widths), 1)
        # The columns line up, the dividers too; 8.140: the same kind of figure in both countries.
        def xs(strip):
            return [w.mapTo(self.tab, w.rect().topLeft()).x() for w in strip.cell_widgets.values()]
        kr, us = xs(self.tab._market), xs(self.tab._us)
        self.assertEqual(kr[:8], us[:2] + us[3:])                    # a blank cell over the Dow
        self.assertEqual(len(self.tab._market.blanks), 1)
        for kr, us in (("^KS11", "^GSPC"), ("^KQ11", "^IXIC"), ("VKOSPI", "^VIX"), ("KRW=X", "DX-Y.NYB"),
                       ("KR3YT", "^TNX")):
            a, b = self.tab._market.cell_widgets[kr], self.tab._us.cell_widgets[us]
            self.assertEqual(a.mapTo(self.tab, a.rect().topLeft()).x(), b.mapTo(self.tab, b.rect().topLeft()).x(), kr)
        # 8.140: a pair cell holds two five-digit figures whole.
        from PyQt6.QtGui import QFontMetrics
        value = self.tab._market.cells["futures"][0]
        self.assertGreaterEqual(value.parentWidget().width(),
                                QFontMetrics(value.font()).horizontalAdvance("-12,345 · +12,345"))
        widths = {w.width() for s in (self.tab._kpi, self.tab._perf) for w in s.cell_widgets.values()}
        self.assertEqual(len(widths), 1)

    def test_breadth_and_foreign_flows(self):
        # 8.108: KOSPI · KOSDAQ on one cell, each number in its own color, the counts in the tooltip.
        ks = {"rise": 724, "steady": 28, "fall": 158, "upper": 1, "lower": 0, "ratio": 724 / 910,
              "bizdate": "2026-12-08", "foreign": -10050, "foreign_5d": -9306}
        kq = {"rise": 400, "steady": 50, "fall": 550, "upper": 0, "lower": 0, "ratio": 0.4,
              "bizdate": "2026-12-08", "foreign": 776, "foreign_5d": None}
        hy = {"date": "2026-12-04", "bp": 355.0, "chg_5d": 7.0}
        self.tab.set_index_rows([{"ticker": "^KS11", "price": 5328.41, "changes": {"1d": 2.0}, "pulse": ks},
                                 {"ticker": "^KQ11", "price": 1100.0, "changes": {"1d": 1.0}, "pulse": kq},
                                 {"ticker": "^TNX", "price": 4.2, "changes": {"1d": 1.0}, "change_mode": "bp",
                                  "currency": "%", "hy_oas": hy}])
        breadth, _ = self.tab._market.cells["breadth"]
        foreign, _ = self.tab._market.cells["foreign"]
        self.assertIn("79.6%", breadth.text())
        self.assertIn("40.0%", breadth.text())
        from ui.colors import LOSS, PROFIT
        self.assertIn(f'color:{PROFIT}">79.6%', breadth.text())
        self.assertIn(f'color:{LOSS}">40.0%', breadth.text())
        self.assertIn("상승 724", breadth.toolTip())
        self.assertIn(f'color:{LOSS}">-10,050', foreign.text())
        self.assertIn(f'color:{PROFIT}">+776', foreign.text())
        self.assertIn("5일 합계 -9,306억", foreign.toolTip())
        self.assertIn("5일 합계 -억", foreign.toolTip())                    # one session missing: no sum
        self.assertIn("355bp", self.tab._market_cells["^TNX"][0].toolTip())
        self.assertIn("2026-12-04", self.tab._market_cells["^TNX"][0].toolTip())
        self.tab.set_index_rows(ROWS)                                         # no pulse: dashes
        self.assertNotIn("%", breadth.text())
        self.assertEqual(self.tab._market_cells["^TNX"][0].toolTip(), "")

    def test_a_flat_bp_change_is_not_colored(self):
        # 8.73: "+0.0bp" has no color; "+0.1bp" has.
        sub = self.tab._market_cells["^TNX"][1]                     # US 10Y
        for change, colored in ((0.04, False), (0.06, True)):
            self.tab.set_index_rows([{"ticker": "^TNX", "price": 4.25, "changes": {"1d": change},
                                      "change_mode": "bp", "currency": "%"}])
            self.assertEqual("color:" in sub.styleSheet(), colored, change)

    def test_the_whole_ledger_cell_opens_the_ledger(self):
        """code review/gemini.md 2026-12-05 P1: the caption of 원금 / 출금
        opened Total Asset instead of the ledger; only the value did."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QLabel
        opened, tabs = [], []
        self.tab.ledger_requested.connect(lambda: opened.append(1))
        self.tab.open_tab_requested.connect(tabs.append)
        for key in ("principal", "withdrawal"):
            for label in self.tab._kpi.cell_widgets[key].findChildren(QLabel):
                QTest.mouseClick(label, Qt.MouseButton.LeftButton)
        self.assertEqual(len(opened), 6)                                      # caption, value, sub-label x 2
        self.assertEqual(tabs, [])
        QTest.mouseClick(self.tab._kpi.cells["total"][0], Qt.MouseButton.LeftButton)
        self.assertEqual(len(opened), 6)                                      # any other cell: not the ledger

    def test_an_index_cell_opens_its_ma_chart(self):
        # 8.119: an index cell (caption, level or change) asks for that index's MA chart;
        # the breadth / flow cells and the strip's gaps still open the Universe.
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QLabel
        charts, tabs = [], []
        self.tab.ma_chart_requested.connect(charts.append)
        self.tab.open_tab_requested.connect(tabs.append)
        for key in ("^KS11", "VKOSPI", "^SOX", "CL=F"):
            cell = self._strip_cell(key)
            for label in cell.findChildren(QLabel):
                QTest.mouseClick(label, Qt.MouseButton.LeftButton)
        self.assertEqual(set(charts), {"^KS11", "VKOSPI", "^SOX", "CL=F"})
        self.assertEqual(tabs, [])
        self.assertIn("이평 차트", self._strip_cell("^GSPC").toolTip())
        QTest.mouseClick(self.tab._market.cells["foreign"][0], Qt.MouseButton.LeftButton)
        self.assertEqual(tabs, ["universe"])

    def _strip_cell(self, key):
        return self.tab._strip_of(key).cell_widgets[key]

    def test_failures_survive_a_language_switch(self):
        from ui.dashboard_tab import DashboardTab
        self.tab.set_index_rows(ROWS)
        self.tab.set_asset_result(_result())
        self.tab.set_market_failed("timeout")
        self.tab.set_asset_failed("network")
        again = DashboardTab()
        again.import_state(self.tab.export_state())
        self.assertIn("갱신 실패", again._market_status.text())
        self.assertIn("계산 실패", again._asset_status.text())
        fresh = DashboardTab()
        fresh.import_state({"market_error": "timeout", "asset_error": "network"})       # failed before any value
        self.assertIn("계산 실패", fresh._asset_status.text())

    def test_state_survives_a_language_switch(self):
        from ui.dashboard_tab import DashboardTab
        self.tab.set_index_rows(ROWS)
        self.tab.set_asset_result(_result())
        again = DashboardTab()
        again.import_state(self.tab.export_state())
        self.assertEqual(again.market_cell(0)[0].text(), "2,612.35")
        self.assertEqual(again._kpi.cells["total"][0].text(), self.tab._kpi.cells["total"][0].text())


@pytest.mark.ui
class TestMainWindowWiring(unittest.TestCase):

    def test_dashboard_is_the_first_tab(self):
        import main
        w = main.MainWindow(initial_refresh=False, run_backup=False)
        self.addCleanup(w.close)
        self.assertEqual(w.tabs.tabText(0), "Dashboard")
        self.assertIs(w.tabs.currentWidget(), w.dashboard_tab)
        w.dashboard_tab.open_tab_requested.emit("assets")
        self.assertIs(w.tabs.currentWidget(), w.trading_record_tab)
        rows = [{"ticker": "^KS11", "price": 2600.0, "changes": {"1d": 1.0}, "is_index": True}]
        w.universe_tab.all_data = rows
        w.universe_tab.update_last_sync_time()
        self.assertEqual(w.dashboard_tab.market_cell(0)[0].text(), "2,600.00")
        # 8.119: an index cell opens the Universe row's MA chart; without the row, a message.
        with patch.object(w.universe_tab, "_show_stock_ma") as show:
            w.dashboard_tab.ma_chart_requested.emit("^KS11")
            show.assert_called_once()
            self.assertEqual(show.call_args.args[0], "^KS11")
            w.dashboard_tab.ma_chart_requested.emit("^SOX")
            show.assert_called_once()
        self.assertIn("차트", w.dashboard_tab._message.text())

    def test_auto_update_always_runs(self):
        """8.162: no 자동 갱신 check box; the per-minute timer runs from the start and a
        language switch's state (old ones with "auto_refresh" included) keeps it on."""
        import main
        from PyQt6.QtWidgets import QCheckBox
        w = main.MainWindow(initial_refresh=False, run_backup=False)
        self.addCleanup(w.close)
        self.assertTrue(w.global_auto_timer.isActive())
        # On the minute since 8.178: single-shot up to the next xx:00, never more than a minute and a second away.
        self.assertTrue(w.global_auto_timer.isSingleShot())
        self.assertLessEqual(w.global_auto_timer.interval(), main.MainWindow.AUTO_REFRESH_MS + 1000)
        self.assertFalse(hasattr(w, "auto_refresh_cb"))
        self.assertFalse(any("갱신" in cb.text() for cb in w._status_corner.findChildren(QCheckBox)))
        state = w.export_state()
        self.assertNotIn("auto_refresh", state)
        w.import_state({**state, "auto_refresh": False})
        self.assertTrue(w.global_auto_timer.isActive())

    def test_history_row_opens_the_chart(self):
        """8.138: a held stock's chart opens from its Universe row, or from the
        trade's own name and market when the Universe does not list it."""
        import main
        w = main.MainWindow(initial_refresh=False, run_backup=False)
        self.addCleanup(w.close)
        w.universe_tab.all_data = [{"ticker": "005930", "name": "Samsung", "market": "KOSPI"}]
        ask = w.trading_history_tab.ma_chart_requested.emit
        with patch.object(w.universe_tab, "_show_stock_ma") as show:
            ask("005930", "Other name", "KOSPI")
            ask("360750", "An ETF", "ETF")
            ask("QQQM", "Invesco", "US")
        self.assertEqual([c.args[:3] for c in show.call_args_list],
                         [("005930", "Samsung", "KOSPI"), ("360750", "An ETF", "KOSPI"), ("QQQM", "Invesco", "US")])


if __name__ == "__main__":
    unittest.main()
