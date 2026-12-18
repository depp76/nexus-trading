"""tests/test_market_fill.py — a saved trade's blank market (docs/ui.md 8.55):
data.listing.kr_markets_of (KRX listing -> ETF listing -> the Universe's saved
list) and Trading History filling the blank markets after a KIS 조회."""
import json
import logging
import unittest
from unittest.mock import patch

import pandas as pd

import paths
from data import listing


KRX = pd.DataFrame({"Code": ["010120", "000660", "91990"], "Name": ["LS", "SK", "X"],
                    "Market": ["KOSPI", "KOSPI", "KOSDAQ GLOBAL"]})
ETF = pd.DataFrame({"Symbol": ["069500"], "Name": ["KODEX 200"]})
UNIVERSE = [{"ticker": "KS11", "market": "Index", "is_index": True},
            {"ticker": "069500", "market": "KOSPI"}, {"ticker": "247540", "market": "KOSDAQ"}]


class TestKrMarketsOf(unittest.TestCase):

    def setUp(self):
        with open(paths.UNIVERSE_CACHE_FILE, "w", encoding="utf-8") as f:     # a temporary file (conftest)
            json.dump(UNIVERSE, f)

    def test_listings_first_etfs_as_etf_kosdaq_global_as_kosdaq(self):
        with patch.object(listing, "get_stock_listing", side_effect=lambda m: {"KRX-DESC": KRX, "ETF/KR": ETF}[m]):
            got = listing.kr_markets_of({"010120", "069500", "091990"})
        self.assertEqual(got, {"010120": "KOSPI", "069500": "ETF", "091990": "KOSDAQ"})

    def test_the_universe_list_fills_in_when_the_listings_are_down(self):
        # 2026-12-02: the listing download failed and two KIS imports were saved without a market.
        with patch.object(listing, "get_stock_listing", side_effect=OSError("HTTP Error 404")), \
                self.assertLogs("data.listing", logging.WARNING) as logs:
            got = listing.kr_markets_of({"247540", "123456"})
        self.assertEqual(got, {"247540": "KOSDAQ"})
        self.assertTrue(any("123456" in line and "left blank" in line for line in logs.output))

    def test_the_etf_listing_wins_over_the_universe_that_files_etfs_under_kospi(self):
        with patch.object(listing, "get_stock_listing",
                          side_effect=lambda m: ETF if m == "ETF/KR" else (_ for _ in ()).throw(OSError("down"))), \
                self.assertLogs("data.listing", logging.WARNING):
            self.assertEqual(listing.kr_markets_of({"069500"}), {"069500": "ETF"})


if __name__ == "__main__":
    unittest.main()
