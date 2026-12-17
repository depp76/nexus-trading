"""docs/ui.md 8.133: the NASDAQ 100 market is the index's own constituents."""
import pytest
import json
import os
import unittest
from unittest.mock import MagicMock, patch

import requests
from PyQt6.QtWidgets import QApplication

import paths
from data import listing
from data.collectors import yahoo

_app = QApplication.instance() or QApplication([])


def _reply(n=101):
    rows = [{"symbol": f"S{i}", "companyName": f"Company {i}"} for i in range(n)]
    return MagicMock(json=MagicMock(return_value={"data": {"data": {"rows": rows}}}))


class TestConstituents(unittest.TestCase):
    def test_asked_once_a_day_and_kept(self):
        with patch.object(listing.requests, "get", return_value=_reply()) as get:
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
            with patch.object(listing.requests, "get", **bad):
                self.assertEqual(listing.get_nasdaq100(), [("AAPL", "Apple")])

    def test_nothing_without_a_list(self):
        with patch.object(listing.requests, "get", side_effect=requests.ConnectionError("down")):
            self.assertEqual(listing.get_nasdaq100(), [])

    def test_the_market_is_the_constituents_not_the_exchange_listing(self):
        with patch.object(yahoo, "get_nasdaq100", return_value=[("AAPL", "Apple")]), \
                patch.object(yahoo, "get_stock_listing", side_effect=AssertionError("not the listing")):
            self.assertEqual(yahoo._us_listing_symbols("NASDAQ 100", 110), [("AAPL", "Apple")])


class TestIndexRows(unittest.TestCase):
    @pytest.mark.ui
    def test_the_members_value_ndx_not_the_composite(self):
        from ui.index_valuation import MIN_MEMBERS, apply_index_valuation
        rows = [{"ticker": f"S{i}", "name": f"S{i}", "market": "NASDAQ 100", "currency": "$", "usd_price": 100.0,
                 "cap_price": 100.0, "market_cap": 1000.0, "eps_trailing": 5.0, "bps_trailing": 20.0}
                for i in range(MIN_MEMBERS)]
        ndx, composite = {"ticker": "^NDX", "is_index": True}, {"ticker": "^IXIC", "is_index": True}
        apply_index_valuation([composite, ndx] + rows)
        self.assertEqual((ndx["trailing_per"], ndx["trailing_pbr"]), (20.0, 5.0))
        self.assertNotIn("trailing_per", composite)

    def test_a_saved_composite_row_loses_its_old_approximation(self):
        from ui.index_valuation import apply_index_valuation
        row = {"ticker": "^IXIC", "is_index": True, "trailing_per": 28.6, "trailing_pbr": 7.75,
               "per_basis": {"market": "NASDAQ 100", "n": 149}, "pbr_basis": {"market": "NASDAQ 100", "n": 149}}
        self.assertEqual(apply_index_valuation([row]), [0])
        self.assertEqual((row["trailing_per"], row["trailing_pbr"], row["per_basis"]), (None, None, None))
        self.assertEqual(apply_index_valuation([row]), [])

    @pytest.mark.ui
    def test_an_empty_us_forward_pbr_says_why(self):
        from ui.universe_columns import COL_FPBR
        from ui.universe_table import StockTable
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.setRowCount(4)
        for i, item in enumerate(({"currency": "$"}, {"is_index": True, "pbr_basis": {"market": "S&P500"}},
                                  {"currency": "₩"}, {"is_index": True, "currency": "$"})):
            table._set_pbr_cells(i, item)
        self.assertEqual(["추정 BPS" in table.item(i, COL_FPBR).toolTip() for i in range(4)],
                         [True, True, False, False])


if __name__ == "__main__":
    unittest.main()
