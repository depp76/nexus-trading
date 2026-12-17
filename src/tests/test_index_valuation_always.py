"""docs/ui.md 8.131: the index rows' PER / PBR for markets that are switched off,
their uncolored cells and the forward ratio's tooltip."""
import pytest
import unittest
from unittest.mock import patch

import pandas as pd
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication

from ui.index_valuation import MIN_MEMBERS, apply_index_valuation

_app = QApplication.instance() or QApplication([])


def _row(ticker, market="S&P500", cap=1000.0, eps=10.0, feps=20.0, pbr=2.0, **kw):
    return {"ticker": ticker, "name": ticker, "market": market, "currency": "$", "price": 100.0, "usd_price": 100.0,
            "cap_price": 100.0, "market_cap": cap, "eps_trailing": eps, "eps_forward": feps,
            "bps_trailing": 100.0 / pbr, "changes": {}, **kw}


def _members(n=MIN_MEMBERS, **kw):
    return [_row(f"M{i}", **kw) for i in range(n)]


def _index(ticker="^GSPC"):
    return {"ticker": ticker, "name": ticker, "is_index": True, "market": "Index", "price": 5000.0, "changes": {}}


class TestApply(unittest.TestCase):
    def test_given_members_stand_in_for_an_off_market(self):
        index = _index()
        overlap = [_row(f"N{i}", market="NASDAQ 100", eps=1.0, also_in=["S&P500"]) for i in range(MIN_MEMBERS)]
        apply_index_valuation([index] + overlap, {"S&P500": _members()})
        self.assertEqual((index["trailing_per"], index["forward_per"], index["trailing_pbr"]), (10.0, 5.0, 2.0))

    def test_an_off_market_not_fetched_yet_is_empty(self):
        index = _index()
        overlap = [_row(f"N{i}", market="NASDAQ 100", also_in=["S&P500"]) for i in range(MIN_MEMBERS)]
        apply_index_valuation([index] + overlap, {"S&P500": []})
        self.assertIsNone(index["trailing_per"])

    def test_forward_basis_compares_the_same_companies(self):
        index = _index()
        apply_index_valuation([index] + _members(cap=3000.0, eps=5.0) + [_row("X", cap=50000.0, feps=None)])
        basis = index["per_basis"]
        self.assertEqual((basis["fn"], basis["f_trailing"], basis["f_share"]), (MIN_MEMBERS, 20.0, 0.75))


@pytest.mark.ui
class TestCells(unittest.TestCase):
    def test_index_cells_are_uncolored_and_explain_the_forward_ratio(self):
        from ui.colors import OK
        from ui.universe_columns import COL_FPER, COL_TPBR, COL_TPER
        from ui.universe_table import StockTable
        index = _index()
        stock = _row("S", eps=20.0, trailing_per=5.0)
        apply_index_valuation([index], {"S&P500": _members(eps=20.0, pbr=0.5)})
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.load_data([index, stock], {})
        self.assertEqual(table.item(0, COL_TPER).text(), "5.0")
        for col in (COL_TPER, COL_TPBR):
            self.assertNotEqual(table.item(0, col).foreground().color(), QColor(OK))
        self.assertEqual(table.item(1, COL_TPER).foreground().color(), QColor(OK))
        self.assertIn("시총의 100% · 같은 종목의 tPER 5.0", table.item(0, COL_FPER).toolTip())
        self.assertNotIn("추정치", table.item(0, COL_TPER).toolTip())


@pytest.mark.ui
class TestTab(unittest.TestCase):
    def setUp(self):
        from ui.universe_tab import UniverseTab
        self.tab = UniverseTab()
        self.addCleanup(self.tab.deleteLater)
        self.tab.all_data = [_index()]
        self.tab._reload_table()

    def test_only_due_switched_off_markets_are_fetched(self):
        with patch("ui.universe_tab.IndexMembersThread") as thread:
            thread.return_value.isRunning.return_value = False
            self.tab._fetch_index_members()
            self.assertEqual(thread.call_args.args[0], ["S&P500", "NASDAQ 100"])
            self.tab._fetch_index_members()
            self.assertEqual(thread.call_count, 1)                  # not due again yet

    def test_members_fill_the_cells_without_adding_rows_and_survive_a_failure(self):
        from ui.universe_columns import COL_TPER
        self.tab._on_index_members({"S&P500": _members(), "NASDAQ 100": []})
        self.assertEqual(len(self.tab.all_data), 1)
        self.assertEqual(self.tab.table.item(0, COL_TPER).text(), "10.0")
        self.tab._on_index_members({"S&P500": []})
        self.assertEqual(self.tab.all_data[0]["trailing_per"], 10.0)

    def test_a_market_switched_on_uses_the_members_until_its_rows_load(self):
        self.tab._on_index_members({"S&P500": _members()})
        self.tab._markets = {"S&P500"}
        self.tab._value_indices()
        self.assertEqual(self.tab.all_data[0]["trailing_per"], 10.0)
        self.tab.all_data += _members(eps=5.0)
        self.tab._value_indices()
        self.assertEqual(self.tab.all_data[0]["trailing_per"], 20.0)

    def test_members_survive_the_language_switch(self):
        from ui.universe_tab import UniverseTab
        self.tab._on_index_members({"S&P500": _members()})
        other = UniverseTab()
        self.addCleanup(other.deleteLater)
        other.import_state(self.tab.export_state())
        self.assertEqual(other.all_data[0]["trailing_per"], 10.0)


class TestFetch(unittest.TestCase):
    @pytest.mark.ui
    def test_us_members_need_quotes_and_book_values_only(self):
        from data import market
        from data.collectors import yahoo
        listing = pd.DataFrame({"Symbol": ["AAPL", "BRKB", "NOCAP"], "Name": ["Apple", "Berkshire", "X"]})
        quotes = {"AAPL": {"regularMarketPrice": 200.0, "marketCap": 3000.0, "epsTrailingTwelveMonths": 8.0,
                           "epsCurrentYear": 10.0, "longName": "Apple Inc."},
                  "BRK-B": {"regularMarketPrice": 500.0, "marketCap": 1000.0},
                  "NOCAP": {"regularMarketPrice": 5.0}}
        with patch.object(yahoo, "get_stock_listing", return_value=listing), \
                patch.object(yahoo, "yf_quote_batch", return_value=quotes), \
                patch.object(yahoo, "get_valuation_history", side_effect=AssertionError("no daily bars")), \
                patch.object(yahoo, "fetch_naver_us_bps_batch", return_value={"AAPL": 50.0, "BRK.B": None}):     # no bookValue
            rows = market.fetch_index_members("S&P500", 510)
        self.assertEqual([r["ticker"] for r in rows], ["AAPL", "BRK.B"])
        self.assertEqual((rows[0]["eps_trailing"], rows[0]["eps_forward"], rows[0]["trailing_pbr"]), (8.0, 10.0, 4.0))
        self.assertIsNone(rows[1]["eps_trailing"])

    def test_kr_members_and_a_failure(self):
        from data import market
        from data.quotes import Quote
        with patch.object(market, "_kr_listing", return_value=[{"Code": "005930", "Name": "S", "Marcap": 1000}]), \
                patch.object(market, "get_kr_quotes", return_value={"005930": Quote(110.0, 100.0, None, "naver")}), \
                patch.object(market, "fetch_historical_changes", side_effect=AssertionError("no daily bars")), \
                patch.object(market, "fetch_naver_per_batch", return_value={"005930": {"eps": 10.0, "bps": 50.0}}), \
                patch.object(market, "fetch_naver_annual_consensus_batch", return_value={}):
            (row,) = market.fetch_index_members("KOSPI", 500)
        self.assertEqual((row["cap_price"], row["eps_trailing"], row["bps_trailing"]), (100.0, 10.0, 50.0))
        with patch.object(market, "fetch_us_index_members", side_effect=OSError("down")):
            self.assertEqual(market.fetch_index_members("S&P500", 510), [])


if __name__ == "__main__":
    unittest.main()
