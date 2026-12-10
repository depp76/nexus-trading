"""tests/test_fetch_thread_helpers.py — the pure steps of the Universe fetch threads
(threads.universe_threads): merging market rows, routing quotes, applying a quote."""
import unittest

from threads.universe_threads import _apply_quote, _merge_market_rows, _quote_sources


class TestMergeMarketRows(unittest.TestCase):
    def test_duplicate_ticker_is_one_row_under_the_first_market(self):
        all_data = [{"ticker": "^IXIC", "is_index": True}]
        results = {
            "NASDAQ 100": [{"ticker": "AAPL", "market": "NASDAQ 100"}],
            "S&P500": [{"ticker": "AAPL", "market": "S&P500"}, {"ticker": "XOM", "market": "S&P500"}],
        }
        empty = _merge_market_rows(all_data, results, ("NASDAQ 100", "S&P500"))
        self.assertEqual(empty, [])
        self.assertEqual([r["ticker"] for r in all_data], ["^IXIC", "AAPL", "XOM"])
        self.assertEqual(all_data[1]["market"], "NASDAQ 100")
        self.assertEqual(all_data[1]["also_in"], ["S&P500"])

    def test_empty_or_missing_market_is_reported(self):
        all_data = []
        empty = _merge_market_rows(all_data, {"KOSPI": [{"ticker": "005930", "market": "KOSPI"}], "KOSDAQ": []},
                                   ("KOSPI", "KOSDAQ", "S&P500"))
        self.assertEqual(empty, ["KOSDAQ", "S&P500"])
        self.assertEqual(len(all_data), 1)


class TestQuoteSources(unittest.TestCase):
    def test_rows_are_routed_by_market_and_index_kind(self):
        rows = [
            {"ticker": "005930", "market": "KOSPI"},
            {"ticker": "247540", "market": "KOSDAQ"},
            {"ticker": "AAPL", "market": "NASDAQ 100"},
            {"ticker": "^KS11", "is_index": True},
            {"ticker": "^GSPC", "is_index": True},
            {"ticker": "CL=F", "is_index": True},
            {"ticker": "KR3YT", "is_index": True},      # a bond row: no live quote source
            {"ticker": ""},
        ]
        kr, kr_index, yahoo = _quote_sources(rows)
        self.assertEqual(kr, ["005930", "247540"])
        self.assertEqual(kr_index, ["^KS11"])
        self.assertEqual(yahoo, ["AAPL", "^GSPC", "CL=F"])


class TestApplyQuote(unittest.TestCase):
    def test_krw_row(self):
        row = {"ticker": "005930", "price": 70000.0}
        self.assertTrue(_apply_quote(row, 71000.0))
        self.assertEqual(row["price"], 71000.0)
        self.assertFalse(_apply_quote(row, 71000.0))

    def test_usd_row_keeps_its_krw_rate(self):
        row = {"ticker": "AAPL", "currency": "$", "price": 280000.0, "usd_price": 200.0}
        self.assertTrue(_apply_quote(row, 210.0))
        self.assertEqual(row["usd_price"], 210.0)
        self.assertAlmostEqual(row["price"], 294000.0)
        self.assertFalse(_apply_quote(row, 210.0))

    def test_usd_row_without_a_previous_price(self):
        row = {"ticker": "NEW", "currency": "$"}
        self.assertTrue(_apply_quote(row, 12.5))
        self.assertEqual((row["price"], row["usd_price"]), (12.5, 12.5))


if __name__ == "__main__":
    unittest.main()
