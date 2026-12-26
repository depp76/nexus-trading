"""tests/test_universe_tab.py — UniverseTab behaviour that does not need the
network: the startup re-fetch of user-added tickers renders once per batch."""
import unittest


if __name__ == "__main__":
    unittest.main()


class TestNasdaqKeyMigration(unittest.TestCase):
    """2026-12-10 (user direction): the market key "NASDAQ 150" (2026-11-26) became
    "NASDAQ 100"; saved settings and cached rows are migrated on load."""


    def test_market_index_overlay_maps_to_ndx(self):
        from data.market import INDEX_TICKERS, MARKET_INDEX_LABELS
        self.assertEqual(INDEX_TICKERS[MARKET_INDEX_LABELS["NASDAQ 100"]][0], "^NDX")
        self.assertEqual(INDEX_TICKERS[MARKET_INDEX_LABELS["US"]][0], "^GSPC")


