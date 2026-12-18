"""Fable 5.2 review of the changes since 2c746cb (2026-12-15, docs/ui.md 8.176):
the P2 findings fixed, one test or more each."""
import datetime as dt
import unittest
from unittest.mock import patch


from data import yield_curve as yc
from data.dart import financials as fin
from data.dart import query
from tests.test_dart import _is_rows
from tests.test_dart_fable_review import CORP, H1, Q1, Q3, STOCK, _Db

ANNUAL = "11011"


class TestData(unittest.TestCase):

    def test_round_clock_sunday_evening_is_mondays_session(self):
        # data 1: USD/KRW, WTI, DXY count 1W .. 6M back from Monday on Sunday from 18:00 ET.
        from data.indicators import _clock_session_day
        sunday = dt.datetime(2026, 12, 13, 19, 0)
        self.assertEqual(_clock_session_day("KRW=X", sunday), dt.date(2026, 12, 14))
        self.assertEqual(_clock_session_day("CL=F", sunday), dt.date(2026, 12, 14))
        self.assertEqual(_clock_session_day("KRW=X", sunday.replace(hour=17)), dt.date(2026, 12, 13))
        self.assertEqual(_clock_session_day("^GSPC", sunday), dt.date(2026, 12, 13))


def _csv(days, base=4.0):
    head = 'Date,"1 Mo","3 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"'
    rows = [d.strftime("%m/%d/%Y") + "," + ",".join(f"{base + i * 0.05:.2f}" for i in range(11))
            for d in sorted(days, reverse=True)]
    return "\n".join([head] + rows)


def _weekdays(start, end):
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


class TestYieldCurveYearEnd(unittest.TestCase):
    # dashboard 1: a past year read on New Year's morning without its 31 December is not final.

    def setUp(self):
        yc.reset()
        self.replies = {}
        self.asked = []
        p = patch.object(yc, "_ask", side_effect=lambda y: (self.asked.append(y), yc.parse_csv(self.replies[y]))[1])
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(yc.reset)

    def test_the_last_session_arrives_after_new_years_morning(self):
        self.replies = {2025: _csv(_weekdays(dt.date(2025, 1, 2), dt.date(2025, 12, 31))),
                        2026: _csv(_weekdays(dt.date(2026, 1, 2), dt.date(2026, 12, 30))),
                        2027: _csv([])}
        out = yc.get_yield_curve(dt.date(2027, 1, 1), now=0.0)
        self.assertEqual(out["date"], "2026-12-30")
        self.assertFalse(yc._YEARS[2026]["final"])
        self.replies[2026] = _csv(_weekdays(dt.date(2026, 1, 2), dt.date(2026, 12, 31)))
        out = yc.get_yield_curve(dt.date(2027, 1, 1), now=yc._REFRESH_S + 1)
        self.assertEqual(out["date"], "2026-12-31")
        self.assertTrue(yc._YEARS[2026]["final"])

    def test_year_closed(self):
        days = {d.isoformat(): [] for d in _weekdays(dt.date(2027, 1, 4), dt.date(2027, 12, 31))}
        self.assertTrue(yc._year_closed(2027, days, dt.date(2028, 1, 2)))          # 31 Dec 2027: a Friday
        self.assertTrue(yc._year_closed(2028, {"2028-12-29": []}, dt.date(2029, 1, 1)))   # 30-31 Dec 2028: weekend
        self.assertTrue(yc._year_closed(2026, {"2026-12-30": []}, dt.date(2027, 1, 8)))   # a week on: final
        self.assertFalse(yc._year_closed(2026, {"2026-12-30": []}, dt.date(2027, 1, 2)))


class TestDart(_Db):

    def store(self, year, reprt, rev, rcept):
        fin.store_period(self.conn, CORP, year, reprt, "OFS", _is_rows(rev, "1", "1", "", rcept))


    def test_a_q4_without_its_q3_says_why(self):
        # DART 1 / 2 / 5: the Q4 after a unit-suspect Q3 is marked, the gap's tip is neutral.
        from services import dart_financials as fm
        self.store(2024, Q1, "3,000,000,000", "20240515000001")
        self.store(2024, H1, "3,000,000,000", "20240814000002")
        self.store(2024, Q3, "3,100,000,000,000", "20241114000003")
        self.store(2024, ANNUAL, "12,000,000,000", "20250320000004")
        self.store(2025, Q1, "3,000,000,000", "20250515000005")
        quarters = fm.quarter_rows(query.company_financials(STOCK, conn=self.conn))
        q4 = next(q for q in quarters if (q["fiscal_year"], q["fiscal_q"]) == (2024, 4))
        q3 = next(q for q in quarters if (q["fiscal_year"], q["fiscal_q"]) == (2024, 3))
        self.assertTrue(q3["unit_suspect"])
        self.assertIsNone(q4["revenue"])
        self.assertTrue(q4.get("q3_unit_suspect"))
        self.assertEqual(fm.derived_issue(q4), fm.Q3_UNIT_SUSPECT_TIP)
        self.assertNotIn("100", fm.UNIT_SUSPECT_TIP)


if __name__ == "__main__":
    unittest.main()
