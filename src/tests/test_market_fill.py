"""tests/test_market_fill.py — a saved trade's blank market (docs/ui.md 8.55):
data.listing.kr_markets_of (KRX listing -> ETF listing -> the Universe's saved
list) and Trading History filling the blank markets after a KIS 조회."""
import pytest
import json
import logging
import unittest
from unittest.mock import patch

import pandas as pd
from PyQt6.QtWidgets import QApplication

import paths
from data import listing

app = QApplication.instance() or QApplication([])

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


@pytest.mark.ui
class TestHistoryFillsBlankMarkets(unittest.TestCase):

    def setUp(self):
        import trade_db
        from ui.history_tab import TradingHistoryTab
        trade_db.init_db()
        self.trade_db = trade_db
        base = {"buy_date": "2026-12-02", "buy_price": 1.0, "qty": 1.0, "buy_amount": 1.0}
        for company, market, ticker in (("LS", "", "010120"), ("SK", "", "000660"), ("Q", "", "QQQM"),
                                        ("S", "KOSPI", "005930")):
            trade_db.upsert_trade(dict(base, company=company, market=market, ticker=ticker))
        fetch = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        fetch.start()
        self.addCleanup(fetch.stop)
        self.tab = TradingHistoryTab()
        self.addCleanup(self.tab._settings_save_timer.stop)
        self.tab.load_from_db()

    def _markets(self):
        return {t["ticker"]: t["market"] for t in self.trade_db.load_all_trades()}

    def test_only_blank_kr_trades_are_asked_for(self):
        self.assertEqual(self.tab._blank_market_tickers(), {"010120", "000660"})

    def test_found_markets_are_saved_and_shown(self):
        self.tab._fill_blank_markets({"010120": "KOSPI", "005930": "KOSDAQ", "QQQM": "KOSPI"})
        self.assertEqual(self._markets(), {"010120": "KOSPI", "000660": "", "QQQM": "", "005930": "KOSPI"})
        shown = {r["ticker"]: r["market"] for r in self.tab._open_data}
        self.assertEqual(shown["010120"], "KOSPI")
        self.assertEqual(self.tab._blank_market_tickers(), {"000660"})

    def test_a_failed_save_changes_nothing(self):
        import sqlite3
        with patch("ui.history_tab.trade_db.upsert_trades", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs("ui.history_tab", logging.ERROR):
            self.tab._fill_blank_markets({"010120": "KOSPI"})
        self.assertEqual(self._markets()["010120"], "")
        self.assertIn("010120", self.tab._blank_market_tickers())

    def test_the_kis_reply_fills_them_before_the_import(self):
        reply = {"deposit": 0.0, "cma": float("nan"), "holdings": [], "holdings_complete": True,
                 "executions": [], "costs": [], "markets": {"000660": "KOSPI"}, "exec_error": "",
                 "cma_error": "", "auto": True}
        self.tab._deposit_thread = None
        with patch.object(self.tab, "_start_cash_check"):
            self.tab._on_kis_account_fetched(reply, "")
        self.assertEqual(self._markets()["000660"], "KOSPI")


@pytest.mark.ui
class TestKisThreadLooksUpBlankMarkets(unittest.TestCase):
    def test_blank_tickers_join_the_executions_lookup(self):
        from threads.account_threads import KisAccountThread
        out = []
        thread = KisAccountThread(None, auto=True, blank_markets={"000660"})
        thread.finished.connect(lambda r, e: out.append(r))
        bal = {"deposit": 1.0, "holdings": []}
        with patch("data_fetcher.fetch_account_balance", return_value=bal), \
                patch("data_fetcher.fetch_kis_executions", return_value=[{"ticker": "010120"}]), \
                patch("data_fetcher.fetch_kis_trade_costs", return_value=[]), \
                patch("data_fetcher.kr_markets_of", side_effect=lambda t: {x: "KOSPI" for x in t}) as lookup:
            thread.run()
        self.assertEqual(lookup.call_args.args[0], {"000660", "010120"})
        self.assertEqual(out[0]["markets"], {"000660": "KOSPI", "010120": "KOSPI"})


if __name__ == "__main__":
    unittest.main()
