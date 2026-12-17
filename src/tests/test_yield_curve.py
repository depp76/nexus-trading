"""The US Treasury yield curve on the Dashboard (docs/ui.md 8.171):
data.yield_curve (CSV, comparisons, the ask schedule and the disk cache), its
ride on the US 10Y index row, dashboard_calc.yield_curve and the chart."""
import pytest
import datetime as dt
import os
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

import paths
from data import yield_curve as yc

app = QApplication.instance() or QApplication([])

_HEAD = 'Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"'


def _row(day: dt.date, base: float) -> str:
    vals = [base + i * 0.05 for i in range(14)]
    return day.strftime("%m/%d/%Y") + "," + ",".join(f"{v:.2f}" for v in vals)


def _csv(days: list, base=4.0) -> str:
    return "\n".join([_HEAD] + [_row(d, base) for d in sorted(days, reverse=True)])


def _weekdays(start: dt.date, end: dt.date) -> list:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


class TestParse(unittest.TestCase):

    def test_columns_by_name_and_iso_dates(self):
        days = yc.parse_csv(_HEAD + "\n12/14/2026,4.29,4.34,4.39,4.39,4.50,4.58,4.69,4.72,4.70,4.70,4.76,4.86,5.28,5.24")
        self.assertEqual(list(days), ["2026-12-14"])
        self.assertEqual(dict(zip(yc.LABELS, days["2026-12-14"])),
                         {"1M": 4.29, "3M": 4.39, "6M": 4.58, "1Y": 4.69, "2Y": 4.72, "3Y": 4.70, "5Y": 4.70,
                          "7Y": 4.76, "10Y": 4.86, "20Y": 5.28, "30Y": 5.24})

    def test_a_missing_column_or_cell_is_none(self):
        # An older year has no 1.5-month bill; an empty cell is a day a maturity was not quoted.
        text = 'Date,"1 Mo","3 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr"\n' \
               "12/12/2025,3.7,3.6,,3.5,3.5,3.6,3.7,3.9,4.2,4.8\nnot a date,1,2"
        curve = yc.parse_csv(text)["2025-12-12"]
        self.assertIsNone(curve[yc.LABELS.index("6M")])
        self.assertIsNone(curve[yc.LABELS.index("30Y")])
        self.assertEqual(curve[yc.LABELS.index("10Y")], 4.2)
        self.assertEqual(yc.parse_csv(""), {})


class TestBuild(unittest.TestCase):

    def test_month_and_year_ago_are_the_last_day_on_or_before(self):
        days = {d.isoformat(): [1.0] * len(yc.TENORS) for d in _weekdays(dt.date(2025, 11, 1), dt.date(2026, 12, 14))}
        out = yc.build(days)
        self.assertEqual(out["date"], "2026-12-14")
        self.assertEqual(out["month_ago"]["date"], "2026-11-13")     # 11-14 is a Saturday
        self.assertEqual(out["months3_ago"]["date"], "2026-09-14")   # 8.173
        self.assertEqual(out["months6_ago"]["date"], "2026-06-12")   # 06-14 is a Sunday
        self.assertEqual(out["year_ago"]["date"], "2025-12-12")      # 2025-12-14 is a Sunday
        self.assertEqual(out["tenors"], list(yc.LABELS))

    def test_a_short_history_has_no_comparison(self):
        out = yc.build({"2026-12-14": [1.0] * len(yc.TENORS)})
        for field in ("month_ago", "months3_ago", "months6_ago", "year_ago"):
            self.assertIsNone(out[field])
        self.assertIsNone(yc.build({}))


class TestGetYieldCurve(unittest.TestCase):
    TODAY = dt.date(2026, 12, 15)

    def setUp(self):
        yc.reset()
        self.asked = []
        self.fail = set()
        self.files = {2025: _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31)), 3.5),
                      2026: _csv(_weekdays(dt.date(2026, 1, 2), dt.date(2026, 12, 14)), 4.0)}
        p = patch.object(yc, "_ask", side_effect=self._ask)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(yc.reset)

    def _ask(self, year):
        self.asked.append(year)
        if year in self.fail:
            import requests
            raise requests.ConnectionError("down")
        return yc.parse_csv(self.files[year])

    def test_both_years_then_only_the_current_after_the_refresh_interval(self):
        out = yc.get_yield_curve(self.TODAY, now=0.0)
        self.assertEqual(sorted(self.asked), [2025, 2026])
        self.assertEqual((out["date"], out["year_ago"]["date"]), ("2026-12-14", "2025-12-12"))
        yc.get_yield_curve(self.TODAY, now=60.0)
        self.assertEqual(len(self.asked), 2)                          # within the interval: nothing asked
        yc.get_yield_curve(self.TODAY, now=yc._REFRESH_S + 1)
        self.assertEqual(self.asked[2:], [2026])                       # a past year is final
        self.assertTrue(os.path.exists(paths.US_YIELD_CURVE_CACHE_FILE))

    def test_a_failure_keeps_the_last_curve_and_waits_before_asking_again(self):
        yc.get_yield_curve(self.TODAY, now=0.0)
        self.fail = {2026}
        out = yc.get_yield_curve(self.TODAY, now=yc._REFRESH_S + 1)
        self.assertEqual(out["date"], "2026-12-14")
        n = len(self.asked)
        yc.get_yield_curve(self.TODAY, now=yc._REFRESH_S + 60)
        self.assertEqual(len(self.asked), n)                           # within _RETRY_S
        yc.get_yield_curve(self.TODAY, now=yc._REFRESH_S + yc._RETRY_S + 2)
        self.assertEqual(len(self.asked), n + 1)

    def test_the_disk_serves_a_new_process_whose_request_fails(self):
        yc.get_yield_curve(self.TODAY, now=0.0)
        yc.reset()                                                     # a new process
        self.fail = {2025, 2026}
        self.asked.clear()
        out = yc.get_yield_curve(self.TODAY, now=0.0)
        self.assertEqual(self.asked, [2026])                           # last year from the disk
        self.assertEqual((out["date"], out["month_ago"]["date"]), ("2026-12-14", "2026-11-13"))


class TestGetYieldCurveReview(unittest.TestCase):
    """code review/codex.md 2026-12-15, the P1 findings on data.yield_curve."""

    def setUp(self):
        yc.reset()
        self.asked = []
        self.replies = {}            # year -> CSV text, or an exception to raise
        p = patch.object(yc, "_ask", side_effect=self._ask)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(yc.reset)

    def _ask(self, year):
        self.asked.append(year)
        reply = self.replies[year]
        if isinstance(reply, Exception):
            raise reply
        return yc.parse_csv(reply)

    def _down(self):
        import requests
        return requests.ConnectionError("down")

    def test_last_year_read_before_it_ended_is_read_again_after(self):
        # Cached up to 2025-10-31, restarted 2026-01-15: 2025 is asked again and its
        # December fills the month-ago curve.
        self.replies = {2025: _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 10, 31))),
                        2026: _csv(_weekdays(dt.date(2026, 1, 2), dt.date(2026, 1, 14)))}
        yc.get_yield_curve(dt.date(2025, 10, 31), now=0.0)
        yc.reset()                                                     # restart
        self.replies[2025] = _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31)))
        self.asked.clear()
        out = yc.get_yield_curve(dt.date(2026, 1, 15), now=0.0)
        self.assertEqual(sorted(self.asked), [2025, 2026])
        self.assertEqual((out["date"], out["month_ago"]["date"]), ("2026-01-14", "2025-12-12"))
        # Final now: a later call (or a restart) does not ask for 2025 again.
        yc.reset()
        self.asked.clear()
        yc.get_yield_curve(dt.date(2026, 1, 15), now=0.0)
        self.assertEqual(self.asked, [2026])

    def test_the_year_turning_while_running_reads_last_year_once_more(self):
        self.replies = {2025: _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 30))),
                        2024: _csv(_weekdays(dt.date(2024, 1, 2), dt.date(2024, 12, 31)))}
        yc.get_yield_curve(dt.date(2025, 12, 31), now=0.0)
        self.replies[2025] = _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31)))
        self.replies[2026] = _csv([])                                  # no business day yet
        self.asked.clear()
        out = yc.get_yield_curve(dt.date(2026, 1, 1), now=60.0)
        self.assertEqual(sorted(self.asked), [2025, 2026])
        self.assertEqual(out["date"], "2025-12-31")

    def test_an_empty_reply_keeps_what_there_is_and_is_asked_again(self):
        days = _weekdays(dt.date(2026, 1, 2), dt.date(2026, 1, 12))
        self.replies = {2025: _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31))), 2026: _csv(days)}
        yc.get_yield_curve(dt.date(2026, 1, 12), now=0.0)
        self.replies[2026] = _csv([])                                  # 200 with a header only
        out = yc.get_yield_curve(dt.date(2026, 1, 13), now=yc._REFRESH_S + 1)
        self.assertEqual(out["date"], "2026-01-12")
        yc.reset()                                                     # restart: the disk still has the 12th
        self.replies[2026] = self._down()
        self.assertEqual(yc.get_yield_curve(dt.date(2026, 1, 13), now=0.0)["date"], "2026-01-12")

    def test_an_empty_last_year_is_not_final(self):
        self.replies = {2025: _csv([]), 2026: _csv(_weekdays(dt.date(2026, 1, 2), dt.date(2026, 3, 2)))}
        yc.get_yield_curve(dt.date(2026, 3, 3), now=0.0)
        self.replies[2025] = _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31)))
        self.asked.clear()
        yc.get_yield_curve(dt.date(2026, 3, 3), now=60.0)
        self.assertEqual(self.asked, [])                               # within _RETRY_S
        out = yc.get_yield_curve(dt.date(2026, 3, 3), now=yc._RETRY_S + 1)
        self.assertEqual(self.asked, [2025])
        self.assertEqual(out["year_ago"]["date"], "2025-02-28")        # 2025-03-02 is a Sunday

    def test_a_short_reply_adds_days_and_a_nan_day_is_not_the_latest(self):
        self.replies = {2025: _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31))),
                        2026: _csv(_weekdays(dt.date(2026, 1, 2), dt.date(2026, 12, 14)))}
        yc.get_yield_curve(dt.date(2026, 12, 15), now=0.0)
        nan_row = dt.date(2026, 12, 16).strftime("%m/%d/%Y") + "," + ",".join(["nan"] * 14)
        self.replies[2026] = "\n".join([_HEAD, nan_row, _row(dt.date(2026, 12, 15), 4.0)])
        out = yc.get_yield_curve(dt.date(2026, 12, 16), now=yc._REFRESH_S + 1)
        self.assertEqual((out["date"], out["month_ago"]["date"]), ("2026-12-15", "2026-11-13"))

    def test_each_year_keeps_its_own_retry(self):
        for ok, bad in ((2025, 2026), (2026, 2025)):
            with self.subTest(failed=bad):
                yc.reset()
                if os.path.exists(paths.US_YIELD_CURVE_CACHE_FILE):
                    os.remove(paths.US_YIELD_CURVE_CACHE_FILE)        # a fresh process without a cache
                # A past year is complete only to its end (8.175); its latest day then calls for 2024.
                end = dt.date(ok, 12, 31) if ok < 2026 else dt.date(ok, 3, 2)
                self.replies = {ok: _csv(_weekdays(dt.date(ok, 1, 2), end)), bad: self._down(),
                                2024: _csv(_weekdays(dt.date(2024, 1, 2), dt.date(2024, 12, 31)))}
                yc.get_yield_curve(dt.date(2026, 3, 3), now=0.0)
                self.asked.clear()
                yc.get_yield_curve(dt.date(2026, 3, 3), now=60.0)
                self.assertEqual(self.asked, [])
                yc.get_yield_curve(dt.date(2026, 3, 3), now=yc._RETRY_S + 1)
                self.assertEqual(self.asked, [bad])

    def test_a_damaged_disk_year_is_asked_again(self):
        import json
        os.makedirs(os.path.dirname(paths.US_YIELD_CURVE_CACHE_FILE), exist_ok=True)
        good = {d.isoformat(): [4.0] * len(yc.TENORS) for d in _weekdays(dt.date(2026, 1, 2), dt.date(2026, 3, 2))}
        with open(paths.US_YIELD_CURVE_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"years": {"2025": {"oops": [1.0] * len(yc.TENORS)}, "2026": good}, "final": [2025]}, f)
        self.replies = {2025: _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31))),
                        2026: _csv(_weekdays(dt.date(2026, 1, 2), dt.date(2026, 3, 2)))}
        out = yc.get_yield_curve(dt.date(2026, 3, 3), now=0.0)
        self.assertEqual(sorted(self.asked), [2025, 2026])
        self.assertEqual((out["date"], out["year_ago"]["date"]), ("2026-03-02", "2025-02-28"))
        # A key of another year or a curve of the wrong length is damage too.
        self.assertIsNone(yc._valid_year(2025, {"2026-01-02": [1.0] * len(yc.TENORS)}))
        self.assertIsNone(yc._valid_year(2025, {"2025-01-02": [1.0]}))
        self.assertIsNone(yc._valid_year(2025, {"2025-01-02": ["x"] * len(yc.TENORS)}))


class TestGetYieldCurveReview2(unittest.TestCase):
    """code review/codex.md, second pass (2026-12-15, docs/ui.md 8.175)."""

    def setUp(self):
        yc.reset()
        self.asked = []
        self.replies = {}
        p = patch.object(yc, "_ask", side_effect=self._ask)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(yc.reset)

    def _ask(self, year):
        self.asked.append(year)
        return yc.parse_csv(self.replies[year])

    def _full(self, year, end=None):
        return _csv(_weekdays(dt.date(year, 1, 2), end or dt.date(year, 12, 31)))

    def test_a_hole_leaves_the_comparisons_out_until_it_is_filled(self):
        # P1 1: last year whole, this year one row: no 1 / 3 / 6-month curve from 2025-12-31.
        self.replies = {2025: self._full(2025), 2026: _csv([dt.date(2026, 12, 14)])}
        out = yc.get_yield_curve(dt.date(2026, 12, 15), now=0.0)
        self.assertEqual(out["date"], "2026-12-14")
        for field in ("month_ago", "months3_ago", "months6_ago"):
            self.assertIsNone(out[field], field)
        self.assertEqual(out["year_ago"]["date"], "2025-12-12")
        self.replies[2026] = self._full(2026, dt.date(2026, 12, 14))
        self.asked.clear()
        out = yc.get_yield_curve(dt.date(2026, 12, 15), now=yc._RETRY_S + 1)   # asked again, not after 3 h
        self.assertEqual(self.asked, [2026])
        self.assertEqual([out[f]["date"] for f in ("month_ago", "months3_ago", "months6_ago")],
                         ["2026-11-13", "2026-09-14", "2026-06-12"])

    def test_a_partial_reply_keeps_the_other_maturities(self):
        # P1 2: the 14th with 11 maturities, then a reply of the 1M and 3M columns only.
        self.replies = {2025: self._full(2025), 2026: self._full(2026, dt.date(2026, 12, 14))}
        before = yc.get_yield_curve(dt.date(2026, 12, 15), now=0.0)["curve"]
        self.replies[2026] = 'Date,"1 Mo","3 Mo"\n12/14/2026,9.99,9.98'
        out = yc.get_yield_curve(dt.date(2026, 12, 15), now=yc._REFRESH_S + 1)
        self.assertEqual(out["curve"][2:], before[2:])                 # 6M .. 30Y kept
        self.assertEqual(out["curve"][:2], [9.99, 9.98])
        self.replies[2026] = self._full(2026, dt.date(2026, 12, 14))
        self.asked.clear()
        yc.get_yield_curve(dt.date(2026, 12, 15), now=yc._REFRESH_S + yc._RETRY_S + 2)
        self.assertEqual(self.asked, [2026])                           # the partial reply is asked again
        self.assertTrue(yc._merge({"d": [1.0, 2.0] + [3.0] * 9}, {"d": [5.0, None] + [3.0] * 9})[1])

    def test_last_year_of_one_row_is_not_final(self):
        # P1 3: 2025 read as its 31 December alone is asked again, also after a restart.
        self.replies = {2025: _csv([dt.date(2025, 12, 31)]), 2026: self._full(2026, dt.date(2026, 12, 14))}
        out = yc.get_yield_curve(dt.date(2026, 12, 15), now=0.0)
        self.assertIsNone(out["year_ago"])                             # 2025-12-31 is not "a year ago"
        yc.reset()                                                     # restart: not final on the disk
        self.replies[2025] = self._full(2025)
        self.asked.clear()
        out = yc.get_yield_curve(dt.date(2026, 12, 15), now=0.0)
        self.assertIn(2025, self.asked)
        self.assertEqual(out["year_ago"]["date"], "2025-12-12")
        yc.reset()
        self.asked.clear()
        yc.get_yield_curve(dt.date(2026, 12, 15), now=0.0)
        self.assertEqual(self.asked, [2026])                           # final now

    def test_new_years_day_reads_the_year_before_last(self):
        # P1 4: 2026-01-01, nothing published yet: the latest is 2025-12-31, a year before it 2024-12-31.
        self.replies = {2024: self._full(2024), 2025: self._full(2025), 2026: _csv([])}
        out = yc.get_yield_curve(dt.date(2026, 1, 1), now=0.0)
        self.assertIn(2024, self.asked)
        self.assertEqual((out["date"], out["year_ago"]["date"]), ("2025-12-31", "2024-12-31"))
        from portfolio.dashboard_calc import yield_curve
        lines = yield_curve([{"ticker": "^TNX", "yield_curve": out}])["lines"]
        self.assertEqual(lines[-1][:2], ("y1", "2024-12-31"))          # the hover box's date


class TestOnTheIndexRow(unittest.TestCase):

    def test_attach_writes_the_curve_on_the_us_10y_row(self):
        from data import market_pulse
        curve = {"tenors": ["2Y", "10Y"], "date": "2026-12-14", "curve": [4.7, 4.9]}
        rows = [{"ticker": "^TNX", "is_index": True}]
        with patch.object(market_pulse, "get_yield_curve", return_value=curve):
            market_pulse.attach_market_pulse(rows)
        self.assertEqual(rows[0]["yield_curve"], curve)
        with patch.object(market_pulse, "get_yield_curve", return_value=None):
            market_pulse.attach_market_pulse(rows)
        self.assertEqual(rows[0]["yield_curve"], curve)                # a failure keeps the last one

    def test_the_universe_hands_it_to_the_dashboard(self):
        from ui.universe_tab import UniverseTab
        self.assertIn("yield_curve", UniverseTab._LW_FIELDS)
        tab = UniverseTab.__new__(UniverseTab)
        tab.all_data = [{"ticker": "^TNX", "is_index": True, "price": 4.1, "yield_curve": {"date": "x"}}]
        self.assertEqual(tab.index_rows()[0]["yield_curve"], {"date": "x"})


def _stored(month=True, year=True, quarters=True):
    tenors = list(yc.LABELS)
    out = {"tenors": tenors, "date": "2026-12-14", "curve": [4.29, 4.39, 4.58, 4.69, 4.72, 4.70, 4.70, 4.76, 4.86,
                                                             5.28, 5.24]}
    out["month_ago"] = {"date": "2026-11-13", "curve": [4.1] * 11} if month else None
    out["year_ago"] = {"date": "2025-12-12", "curve": [3.6, None] + [3.8] * 9} if year else None
    out["months3_ago"] = {"date": "2026-09-14", "curve": [4.3] * 11} if quarters else None
    out["months6_ago"] = {"date": "2026-06-12", "curve": [4.5] * 11} if quarters else None
    return out


class TestDashboardCalc(unittest.TestCase):

    def test_lines_and_spreads(self):
        from portfolio.dashboard_calc import yield_curve
        got = yield_curve([{"ticker": "^GSPC"}, {"ticker": "^TNX", "yield_curve": _stored()}])
        self.assertEqual([k for k, _d, _v in got["lines"]], ["now", "m1", "m3", "m6", "y1"])
        self.assertAlmostEqual(got["spreads"]["10Y-2Y"], 14.0)
        self.assertAlmostEqual(got["spreads"]["10Y-3M"], 47.0)
        self.assertIsNone(got["lines"][4][2][1])                       # a year ago: no 3M quote

    def test_missing_comparisons_and_curve(self):
        from portfolio.dashboard_calc import yield_curve
        got = yield_curve([{"ticker": "^TNX", "yield_curve": _stored(month=False, year=False, quarters=False)}])
        self.assertEqual([k for k, _d, _v in got["lines"]], ["now"])
        self.assertIsNone(yield_curve([{"ticker": "^TNX"}]))
        self.assertIsNone(yield_curve([]))
        bad = _stored()
        bad["curve"] = [float("nan")] * 11
        self.assertIsNone(yield_curve([{"ticker": "^TNX", "yield_curve": bad}]))    # no yield: no curve
        partial = _stored()
        partial["curve"][yc.LABELS.index("2Y")] = None
        self.assertEqual(yield_curve([{"ticker": "^TNX", "yield_curve": partial}])["spreads"]["10Y-2Y"], None)

    def test_a_damaged_cache_row_is_no_curve_or_no_line_never_an_error(self):
        # code review/codex.md 2026-12-15 P0: the row comes from universe_cache.json at start-up.
        from portfolio.dashboard_calc import yield_curve
        for field, value in (("tenors", 5), ("tenors", [1, 2]), ("curve", 4.5), ("curve", [4.5]),
                             ("curve", ["4.5"] * 11)):
            with self.subTest(field=field, value=value):
                bad = _stored()
                bad[field] = value
                self.assertIsNone(yield_curve([{"ticker": "^TNX", "yield_curve": bad}]))
        for value in (4.1, {"curve": 4.1}, {"curve": [True] * 11}, "x"):
            with self.subTest(month_ago=value):
                bad = _stored()
                bad["month_ago"] = value
                got = yield_curve([{"ticker": "^TNX", "yield_curve": bad}])
                self.assertEqual([k for k, _d, _v in got["lines"]], ["now", "m3", "m6", "y1"])
        self.assertIsNone(yield_curve([{"ticker": "^TNX", "yield_curve": [1, 2]}]))


@pytest.mark.ui
class TestChartOnTheDashboard(unittest.TestCase):

    def test_set_index_rows_survives_a_damaged_curve(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        dash = DashboardTab()
        self.addCleanup(dash.deleteLater)
        bad = _stored()
        bad["tenors"] = 7
        dash.set_index_rows([{"ticker": "^TNX", "price": 4.86, "changes": {"1d": -2.0}, "change_mode": "bp",
                              "yield_curve": bad},
                             {"ticker": "^GSPC", "price": 6000.0, "changes": {"1d": 0.5}, "change_mode": "pct"}])
        self.assertEqual(dash._us.cells["^TNX"][0].text(), "4.86%")

    def test_the_cell_shows_the_spreads_and_a_click_opens_the_curve(self):
        # docs/ui.md 8.172: the curve cell left of SOX; the curve itself in a window.
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtTest import QTest
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab, _MARKET_ROWS, _PULSE_LABELS
        self.assertEqual(_PULSE_LABELS["curve"], "Yield Curve")      # 8.173
        self.assertEqual(_MARKET_ROWS[1][2][:2], ("curve", "^SOX"))
        dash = DashboardTab()
        self.addCleanup(dash.deleteLater)
        dash.resize(1600, 1000)
        dash.show()
        app.processEvents()
        self.assertEqual(dash._us.cells["curve"][0].text(), "-")
        rows = [{"ticker": "^TNX", "price": 4.86, "changes": {"1d": -2.0}, "change_mode": "bp",
                 "yield_curve": _stored()}]
        dash.set_index_rows(rows)
        value = dash._us.cells["curve"][0]
        self.assertIn("+14", value.text())
        self.assertIn("+47", value.text())
        self.assertIn("2026-12-14", value.toolTip())
        self.assertIsNone(dash._curve_dialog)
        QTest.mouseClick(value, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
        dialog = dash._curve_dialog
        self.assertIsNotNone(dialog)
        self.addCleanup(dialog.close)
        self.assertTrue(dialog.isVisible())
        chart = dialog.chart
        drawn = chart.draw_count
        dash.set_index_rows(rows)                                      # the same curve: not drawn again
        self.assertEqual(chart.draw_count, drawn)
        inverted = _stored()
        inverted["curve"][yc.LABELS.index("10Y")] = 4.5
        dash.set_index_rows([dict(rows[0], yield_curve=inverted)])     # a new curve reaches the open window
        self.assertEqual(chart.draw_count, drawn + 1)
        self.assertIn("-22", dash._us.cells["curve"][0].text())        # 4.50 - 4.72: inverted
        dash.open_yield_curve()
        self.assertIs(dash._curve_dialog, dialog)                      # one window
        self.assertEqual(dialog.chart.canvas.minimumHeight(), 630)    # 150 % of the first window (8.173)

    def test_the_hover_reads_each_line(self):
        from portfolio.dashboard_calc import yield_curve
        from ui.dialogs import YieldCurveDialog
        dialog = YieldCurveDialog()
        self.addCleanup(dialog.deleteLater)
        dialog.set_data(yield_curve([{"ticker": "^TNX", "yield_curve": _stored()}]))
        chart = dialog.chart
        chart.show_hover(yc.LABELS.index("10Y"))
        text = chart.hover_text(yc.LABELS.index("10Y"))
        self.assertIn("4.86%", text)
        self.assertIn("(+76bp)", text)                                 # against the month: 4.10%
        for label, diff in (("3개월 전", "(+56bp)"), ("6개월 전", "(+36bp)"), ("1년 전", "(+106bp)")):
            self.assertIn(label, text)                                 # five curves (8.173)
            self.assertIn(diff, text)
        self.assertFalse(chart._spreads.get_visible())
        chart.show_hover(None)
        self.assertTrue(chart._spreads.get_visible())
        self.assertIn("10Y−2Y +14bp", chart._spreads.get_text())
        self.assertIn("1개월 전 (26.11.13)", text)                       # the dates moved here (8.174)
        dialog.set_data(None)
        self.assertIsNone(chart._ax)                                   # waiting message

    def test_each_curve_is_named_above_its_30y_point(self):
        # docs/ui.md 8.174: no legend; 현재 / 1개월 전 ... over the 30Y, pushed apart.
        from portfolio.dashboard_calc import yield_curve
        from ui.dialogs import YieldCurveDialog
        dialog = YieldCurveDialog()
        self.addCleanup(dialog.close)
        stored = _stored()
        stored["months3_ago"]["curve"] = [4.86] * 11                   # 30Y one bp from the latest
        dialog.set_data(yield_curve([{"ticker": "^TNX", "yield_curve": stored}]))
        dialog.show()
        chart = dialog.chart
        for _ in range(3):
            chart.canvas.draw()
            app.processEvents()
        ax = chart._ax
        self.assertIsNone(ax.get_legend())
        labels = chart.end_labels
        self.assertEqual({k: t.get_text() for k, t in labels.items()},
                         {"now": "현재", "m1": "1개월 전", "m3": "3개월 전", "m6": "6개월 전", "y1": "1년 전"})
        last = len(yc.LABELS) - 1
        self.assertTrue(all(t.xy[0] == last for t in labels.values()))   # on the 30Y
        renderer = chart.canvas.get_renderer()
        boxes = sorted((t.get_window_extent(renderer) for t in labels.values()), key=lambda b: b.y0)
        for low, high in zip(boxes, boxes[1:]):
            self.assertGreaterEqual(high.y0, low.y1 - 1)               # none overlaps the next
        top = ax.get_window_extent().y1
        self.assertLessEqual(boxes[-1].y1, top + 1)                    # all inside the axes


if __name__ == "__main__":
    unittest.main()
