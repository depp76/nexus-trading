"""tests/test_position_calc.py — threads.position_calc, the pure parts of
PositionPriceFetchThread (code review gemini.md #1, 2026-12-03)."""
import unittest

import pandas as pd

from services.position_calc import empty_row, match_listing, position_row, us_quote_targets


class TestMatchListing(unittest.TestCase):
    KRX = pd.DataFrame({"NameNorm": ["삼성전자", "삼성전자우", "SK하이닉스"], "Code": ["5930", "5935", "000660"],
                        "Market": ["KOSPI", "KOSPI", "KOSDAQ GLOBAL"]})
    ETF = pd.DataFrame({"NameNorm": ["KODEX200"], "Symbol": ["069500"]})

    def test_exact_name_before_a_partial_one_and_codes_padded(self):
        self.assertEqual(match_listing("삼성전자", self.KRX, self.ETF), {"code": "005930", "market": "KOSPI"})
        self.assertEqual(match_listing("삼성", self.KRX, self.ETF)["code"], "005930")    # first partial match

    def test_kosdaq_global_is_kosdaq_and_etfs_follow_krx(self):
        self.assertEqual(match_listing("SK 하이닉스", self.KRX, self.ETF)["market"], "KOSDAQ")
        self.assertEqual(match_listing("kodex_200", self.KRX, self.ETF), {"code": "069500", "market": "ETF"})
        self.assertIsNone(match_listing("Apple", self.KRX, self.ETF))


class TestUsQuoteTargets(unittest.TestCase):
    def test_unresolved_names_once_each_by_ticker_or_name(self):
        names, symbols = us_quote_targets(["Apple", "삼성전자", "Apple", "", "nvidia"], ["aapl", "", "", "", ""],
                                          {"삼성전자": {"code": "005930"}})
        self.assertEqual(names, ["Apple", "nvidia"])
        self.assertEqual(symbols, ["AAPL", "NVIDIA"])


class TestPositionRow(unittest.TestCase):
    def test_kr_position_price_and_pl(self):
        row, hist = position_row(0, "삼성전자", {"code": "005930", "market": "KOSPI"}, {"005930": 70000.0}, {}, {},
                                 True, 10, 600000.0)
        self.assertEqual((row["ticker"], row["curr_price"], row["curr_pl"]), ("005930", 70000.0, 100000.0))
        self.assertAlmostEqual(row["curr_pl_pct"], 100000 / 600000 * 100)
        self.assertEqual(hist, 70000.0)

    def test_us_position_shows_won_and_measures_changes_in_dollars(self):
        row, hist = position_row(2, "Apple", {"code": "AAPL", "market": "US", "name": "Apple Inc."}, {},
                                 {"Apple": 280000.0}, {"Apple": 200.0}, True, 1, 250000.0)
        self.assertEqual((row["curr_price"], row["curr_pl"], row["name"], hist), (280000.0, 30000.0, "Apple Inc.", 200.0))

    def test_closed_or_priceless_positions_have_no_pl(self):
        closed, _ = position_row(0, "A", {"code": "1", "market": "KOSPI"}, {"1": 10.0}, {}, {}, False, 5, 40.0)
        unpriced, hist = position_row(0, "B", None, {}, {}, {}, True, 5, 40.0)
        self.assertEqual((closed["curr_price"], closed["curr_pl"]), (10.0, 0.0))
        self.assertEqual((unpriced["ticker"], unpriced["curr_price"], unpriced["curr_pl"], hist), ("", 0.0, 0.0, 0.0))
        self.assertEqual(set(empty_row(3)), set(closed))
