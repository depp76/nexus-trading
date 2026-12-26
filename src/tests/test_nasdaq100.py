"""docs/ui.md 8.133: the NASDAQ 100 market is the index's own constituents."""
import json
import os
import unittest
from unittest.mock import MagicMock, patch

import requests

import paths
from data import listing
from data.collectors import yahoo


def _reply(n=101):
    rows = [{"symbol": f"S{i}", "companyName": f"Company {i}"} for i in range(n)]
    return MagicMock(json=MagicMock(return_value={"data": {"data": {"rows": rows}}}))


class TestConstituents(unittest.TestCase):
    def test_asked_once_a_day_and_kept(self):
        with patch.object(listing._HTTP_SESSION, "get", return_value=_reply()) as get:
            first, again = listing.get_nasdaq100(), listing.get_nasdaq100()
        self.assertEqual(get.call_count, 1)
        self.assertEqual((len(first), first[0]), (101, ("S0", "Company 0")))
        self.assertEqual(again, first)

    def test_the_last_list_stands_in_when_the_request_fails(self):
        os.makedirs(os.path.dirname(paths.NASDAQ100_CACHE_FILE), exist_ok=True)
        with open(paths.NASDAQ100_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"date": "2026-01-02", "symbols": [["AAPL", "Apple"]]}, f)
        for bad in ({"side_effect": requests.ConnectionError("down")}, {"return_value": _reply(3)},
                    {"return_value": MagicMock(json=MagicMock(return_value={"data": None}))}):
            with patch.object(listing._HTTP_SESSION, "get", **bad):
                self.assertEqual(listing.get_nasdaq100(), [("AAPL", "Apple")])

    def test_nothing_without_a_list(self):
        with patch.object(listing._HTTP_SESSION, "get", side_effect=requests.ConnectionError("down")):
            self.assertEqual(listing.get_nasdaq100(), [])

    def test_the_market_is_the_constituents_not_the_exchange_listing(self):
        with patch.object(yahoo, "get_nasdaq100", return_value=[("AAPL", "Apple")]), \
                patch.object(yahoo, "get_stock_listing", side_effect=AssertionError("not the listing")):
            self.assertEqual(yahoo._us_listing_symbols("NASDAQ 100", 110), [("AAPL", "Apple")])


class TestUsMarket(unittest.TestCase):
    """docs/ui.md 8.242: the one US market is both indices' constituents, each once."""
    LISTS = {"S&P500": [("AAPL", "Apple"), ("JPM", "JPMorgan")], "NASDAQ 100": [("AAPL", "Apple Inc."), ("ASML", "ASML")]}

    def _lists(self, lists):
        return patch.object(yahoo, "_us_listing_symbols", side_effect=lambda index, top_n: lists[index])

    def test_the_union_with_each_name_s_indices(self):
        def bulk(symbols, market, fx, progress):
            return [{"ticker": s, "market": market} for s, _ in symbols]
        with self._lists(self.LISTS), patch.object(yahoo, "get_usd_krw_rate", return_value=1300.0), \
                patch.object(yahoo, "fetch_us_stock_data_bulk", side_effect=bulk):
            rows = yahoo.fetch_us_market_data("US", 620)
        self.assertEqual([(r["ticker"], r["market"], r["indices"]) for r in rows], [
            ("AAPL", "US", ["S&P500", "NASDAQ 100"]), ("JPM", "US", ["S&P500"]), ("ASML", "US", ["NASDAQ 100"])])

    def test_the_indices_members_name_their_indices(self):
        quote = {"regularMarketPrice": 10.0, "marketCap": 100.0, "epsForward": 0.5, "epsCurrentYear": 0.4}
        with self._lists(self.LISTS), patch.object(yahoo, "fetch_dow_symbols", return_value=["AAPL", "JPM"]), \
                patch.object(yahoo, "yf_quote_batch", side_effect=lambda syms: {s: dict(quote) for s in syms}):
            rows = yahoo.fetch_us_index_members(620)
        self.assertEqual({r["ticker"]: r["indices"] for r in rows},
                         {"AAPL": ["S&P500", "NASDAQ 100", "Dow Jones"], "JPM": ["S&P500", "Dow Jones"], "ASML": ["NASDAQ 100"]})
        self.assertEqual({r["eps_forward"] for r in rows}, {0.5})        # next year's, docs/ui.md 8.245

    def test_one_missing_list_fails_the_market(self):
        with self._lists({**self.LISTS, "NASDAQ 100": []}), \
                patch.object(yahoo, "fetch_us_stock_data_bulk", side_effect=AssertionError("half a market")):
            self.assertEqual(yahoo.fetch_us_market_data("US", 620), [])


class TestIndexRows(unittest.TestCase):

    def test_a_saved_composite_row_loses_its_old_approximation(self):
        from services.index_valuation import apply_index_valuation
        row = {"ticker": "^IXIC", "is_index": True, "trailing_per": 28.6, "trailing_pbr": 7.75,
               "per_basis": {"market": "NASDAQ 100", "n": 149}, "pbr_basis": {"market": "NASDAQ 100", "n": 149}}
        self.assertEqual(apply_index_valuation([row]), [0])
        self.assertEqual((row["trailing_per"], row["trailing_pbr"], row["per_basis"]), (None, None, None))
        self.assertEqual(apply_index_valuation([row]), [])


if __name__ == "__main__":
    unittest.main()
