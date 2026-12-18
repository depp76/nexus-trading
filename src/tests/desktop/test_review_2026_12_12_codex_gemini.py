"""tests/test_review_2026_12_12_codex_gemini.py — the second code review of
2026-12-12 (code review/codex.md, code review/gemini.md) on the return maths
(docs/ui.md 8.143):

1. this year's TWR of a history that began this year is the whole of it,
   the first deposit's own day included;
2. the TWR chain leaves out the deposit interest not paid yet, not every
   payment ever made, and a day that ends below zero adds nothing;
3. the XIRR's span runs between the days with money, a growth on the last
   grid point is found, and two rates inside one grid step are counted;
4. an infinite price is no price (the series, the live overlay);
5. a lot sold in more shares than it was bought in (a split no price series
   settles) takes its cost off once;
6. the weekly rows' KOSPI base in USD uses the rate of the day its close is of;
7. Trading History's P/L rate is colored by the rate as shown;
8. a sold lot's "since the sale" % is against the sell price in today's
   shares: the sale is tested for a split against its day's close, in the
   price thread, with one history per stock.
No network; temporary DB."""
import pytest
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

import trade_db
from tests.test_trade_db import TempDBMixin

app = QApplication.instance() or QApplication([])


# ---1. this year's TWR ---


# ---2. the TWR chain's guards ---


# ---3. the XIRR ---


# ---4. an infinite price ---
class TestInfinitePrice(unittest.TestCase):


    def test_the_live_overlay_drops_it(self):
        from threads.account_threads import AssetTrendThread
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 1},
                  {"ticker": "QQQM", "buy_date": "2026-01-02", "qty": 1}]
        prices = {"005930": {"2026-01-09": 100.0}, "QQQM": {"2026-01-09": 200.0}}
        kospi = {"2026-01-09": 3_000.0}
        with patch("data_fetcher.get_kr_prices", return_value={"005930": float("inf")}), \
                patch("data_fetcher.yf_quote_batch", return_value={"QQQM": {"regularMarketPrice": float("inf")}}), \
                patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": float("inf")}):
            AssetTrendThread()._overlay_live(trades, prices, kospi, "2026-01-12")
        self.assertEqual(prices, {"005930": {"2026-01-09": 100.0}, "QQQM": {"2026-01-09": 200.0}})
        self.assertEqual(kospi, {"2026-01-09": 3_000.0})


# ---5. a sale in more shares than the lot was bought in ---


# ---6. the weekly rows' KOSPI base ---


# ---7. Trading History's P/L rate color ---
@pytest.mark.ui
class TestHistoryRateColor(TempDBMixin, unittest.TestCase):

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        trade_db.init_db()
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def test_a_rate_shown_as_zero_is_plain(self):
        from ui.theme import TEXT
        tab = self._tab()
        rec = {"company": "A", "market": "KOSPI", "buy_date": "2026-01-01", "orig_key": "k1",
               "buy_price": 1_000_000.0, "qty": 100.0, "buy_amount": 100_000_000.0, "curr_price": 1_000_100.0,
               "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}
        tab._open_data, tab._closed_data = [rec], []
        tab._refresh_summary()
        amount, rate = tab._kpi_labels["pos_pl"][0], tab._kpi_labels["pos_pl_pct"][0]
        self.assertEqual(amount.text(), "+10,000")
        self.assertNotIn(TEXT, amount.styleSheet())                 # the amount is a profit
        self.assertEqual(rate.text(), "+0.0%")
        self.assertIn(TEXT, rate.styleSheet())                      # the rate as shown is 0 (8.73)
        tab._open_data = [dict(rec, curr_price=1_100_000.0)]
        tab._refresh_summary()
        self.assertEqual(rate.text(), "+10.0%")
        self.assertNotIn(TEXT, rate.styleSheet())


# ---8. a sold lot's % since the sale, after a split ---
class TestSoldLotSplit(TempDBMixin, unittest.TestCase):


    def _thread(self, days, prices):
        from threads.account_threads import PositionPriceFetchThread
        n = len(days)
        return PositionPriceFetchThread(["LS"] * n, ["010120"] * n, ["KOSPI"] * n, prices, [0] * n, [0] * n,
                                        [False] * n, [True] * n, buy_dates=days, split_check=[True] * n)

    @pytest.mark.ui
    def test_the_thread_tests_a_closed_lots_sale(self):
        import polars as pl
        frame = pl.DataFrame({"Date": ["2025-03-07", "2025-10-20"], "Close": [40_000.0, 62_200.0]})
        info = {"LS": {"code": "010120", "market": "KOSPI", "name": "LS"}}
        t = self._thread(["2025-10-21", "2025-03-10"], [320_000.0, 41_000.0])
        with patch("services.account.get_valuation_history", return_value=frame) as hist:
            rows = [t._compute_pl(i, "LS", info, {"010120": 64_000.0}, {}, {}) for i in range(2)]
        self.assertEqual([r["split"] for r in rows], [5.0, 1.0])
        self.assertEqual([r["curr_price"] for r in rows], [64_000.0, 64_000.0])
        # One history for both lots: the same start, the stock's earliest sale less ten days.
        self.assertEqual([c.args for c in hist.call_args_list], [("010120", "2025-02-28")] * 2)

    def test_a_close_more_than_ten_days_before_the_sale_is_none(self):
        import polars as pl
        frame = pl.DataFrame({"Date": ["2025-03-07"], "Close": [40_000.0]})      # the long history's only bar
        t = self._thread(["2025-10-21", "2025-03-10"], [320_000.0, 41_000.0])
        with patch("services.account.get_valuation_history", return_value=frame):
            self.assertIsNone(t._split_of(0, "010120", "KOSPI"))
            self.assertEqual(t._split_of(1, "010120", "KOSPI"), 1.0)

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        self._fetch = TradingHistoryTab._start_price_fetch
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        trade_db.init_db()
        trade_db.upsert_trades([{"company": "LS", "ticker": "010120", "market": "KOSPI", "buy_date": "2025-09-01",
                                 "buy_price": 300_000.0, "qty": 10.0, "buy_amount": 3_000_000.0,
                                 "sell_date": "2025-10-21", "sell_price": 320_000.0, "sell_qty": 10.0,
                                 "sell_amount": 3_200_000.0}])
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def _answer(self, tab, **result):
        rec = tab._closed_data[0]
        tab._price_req_id = 1
        tab._price_req = [(rec, rec.get("company"), rec.get("ticker", ""))]
        tab._on_prices_ready([{"index": 0, "ticker": "010120", "market": "KOSPI", "name": "LS", "curr_pl": 0.0,
                               "curr_pl_pct": 0.0, "wk1": 0.0, "wk2": 0.0, "mth1": 0.0, **result}], 1)
        return rec

    @pytest.mark.ui
    def test_the_tab_corrects_the_closed_row_and_keeps_it(self):
        tab = self._tab()
        rec = self._answer(tab, curr_price=64_000.0)                      # no split answer: as recorded
        self.assertAlmostEqual(rec["curr_pl_pct"], -80.0)
        rec = self._answer(tab, curr_price=0.0, split=5.0)                # the factor alone corrects the held quote
        self.assertAlmostEqual(rec["curr_pl_pct"], 0.0)
        self.assertEqual(rec["sell_price"], 320_000.0)                    # the record keeps its day's price
        tab.load_from_db()                                                # a reload keeps the factor
        again = tab._closed_data[0]
        self.assertIsNot(again, rec)
        self.assertAlmostEqual(again["curr_pl_pct"], 0.0)
        again["curr_days"] = 5                                            # the 60 s quote of a recent sale
        tab._on_realtime_prices_fetched({"010120": 70_400.0})
        self.assertAlmostEqual(again["curr_pl_pct"], 10.0)

    @pytest.mark.ui
    def test_the_price_fetch_hands_the_sale_to_the_thread(self):
        tab = self._tab()
        with patch("ui.history_tab.PositionPriceFetchThread") as thread, patch.object(tab, "_track_thread",
                                                                                     lambda t, attr=None: t):
            self._fetch(tab)
        args, kwargs = thread.call_args
        self.assertEqual(args[3], [320_000.0])                            # the fill price to test: the sale's
        self.assertEqual(kwargs["buy_dates"], ["2025-10-21"])
        self.assertEqual(kwargs["split_check"], [True])
        self.assertEqual(args[6], [False])                                # still a closed lot


if __name__ == "__main__":
    unittest.main()
