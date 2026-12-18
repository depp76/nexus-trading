"""tests/test_dashboard_flows.py — the Dashboard's Korea strip of docs/ui.md
8.114: institutional, KOSPI 200 futures and program trading cells beside the
foreign flows, and the US indices on their own strip."""
import unittest


from portfolio.dashboard_calc import futures_tip, program_tip


FUT = {"bizdate": "2026-12-08", "foreign": -6238, "foreign_5d": 10565, "institutional": 5940,
       "institutional_5d": None, "personal": 363, "personal_5d": 906}
KS = {"rise": 724, "steady": 28, "fall": 158, "upper": 1, "lower": 0, "ratio": 724 / 910,
      "bizdate": "2026-12-08", "foreign": -10376, "foreign_5d": -9306, "institutional": 2962,
      "institutional_5d": 1500, "program": -1928, "program_arb": -413, "program_nonarb": -1514,
      "futures": FUT}
KQ = {"rise": 400, "steady": 50, "fall": 550, "upper": 0, "lower": 0, "ratio": 0.4,
      "bizdate": "2026-12-08", "foreign": -932, "foreign_5d": None, "institutional": 876,
      "institutional_5d": None, "program": -757, "program_arb": 4, "program_nonarb": -762}
ROWS = [{"ticker": "^KS11", "price": 5223.94, "changes": {"1d": 1.0}, "pulse": KS},
        {"ticker": "^KQ11", "price": 1100.0, "changes": {"1d": 0.5}, "pulse": KQ}]


class TestCalc(unittest.TestCase):

    def test_futures_tip(self):
        tip = futures_tip(FUT)
        self.assertIn("외국인 2026-12-08 -6,238억 · 5일 합계 +10,565억", tip)
        self.assertIn("기관 2026-12-08 +5,940억 · 5일 합계 -억", tip)       # one session missing
        self.assertIn("개인 2026-12-08 +363억", tip)
        self.assertEqual(futures_tip(None), "")

    def test_program_tip(self):
        self.assertEqual(program_tip(KS), "2026-12-08 차익 -413억 · 비차익 -1,514억 · 합계 -1,928억")
        self.assertEqual(program_tip(None), "")


if __name__ == "__main__":
    unittest.main()
