"""Trading Universe's Beta column (docs/ui.md 8.166): data.indicators.market_beta,
data.market.attach_betas and its two callers, and the StockTable cell / range filter."""
import pytest
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import numpy as np
import polars as pl
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])


def _weekdays(n: int, end: date = date(2025, 12, 31)) -> list:
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return days[::-1]


def _frame(days, rets, start=100.0) -> pl.DataFrame:
    closes = start * np.exp(np.concatenate([[0.0], np.cumsum(rets)]))
    return pl.DataFrame({"Date": days, "Close": closes})


def _pair(n=300, beta=1.5, seed=7, end=date(2025, 12, 31)):
    rng = np.random.default_rng(seed)
    b = rng.normal(0, 0.01, n - 1)
    s = beta * b + rng.normal(0, 0.002, n - 1)
    days = _weekdays(n, end)
    return _frame(days, s), _frame(days, b)


class TestMarketBeta(unittest.TestCase):
    def test_slope_on_the_last_252_returns(self):
        from data.indicators import BETA_SESSIONS, market_beta
        stock, bench = _pair()
        beta, n = market_beta(stock, bench, "005930")
        self.assertEqual(n, BETA_SESSIONS)
        self.assertAlmostEqual(beta, 1.5, delta=0.05)

    def test_matches_the_plain_regression(self):
        from data.indicators import market_beta
        stock, bench = _pair(n=200, beta=0.4, seed=3)
        s = np.diff(np.log(stock["Close"].to_numpy()))
        b = np.diff(np.log(bench["Close"].to_numpy()))
        beta, n = market_beta(stock, bench, "AAPL")
        self.assertEqual(n, 199)
        self.assertAlmostEqual(beta, float(np.cov(s, b)[0, 1] / np.var(b, ddof=1)), places=12)

    def test_only_common_dates_count(self):
        from data.indicators import market_beta
        stock, bench = _pair()
        # Every third stock bar missing (a halt): the returns span the same days on both sides.
        sparse = stock.with_row_index().filter(pl.col("index") % 3 != 0).drop("index")
        beta, n = market_beta(sparse, bench, "005930")
        self.assertEqual(n, sparse.height - 1)
        self.assertGreater(beta, 1.2)

    def test_too_few_sessions_is_none(self):
        from data.indicators import BETA_MIN_SESSIONS, market_beta
        stock, bench = _pair(n=BETA_MIN_SESSIONS)          # one return short
        self.assertIsNone(market_beta(stock, bench, "005930"))
        stock, bench = _pair(n=BETA_MIN_SESSIONS + 1)
        self.assertIsNotNone(market_beta(stock, bench, "005930"))

    def test_empty_flat_or_missing_frames_are_none(self):
        from data.indicators import market_beta
        stock, bench = _pair()
        self.assertIsNone(market_beta(pl.DataFrame(), bench, "005930"))
        self.assertIsNone(market_beta(stock, pl.DataFrame(), "005930"))
        flat = bench.with_columns(pl.lit(100.0).alias("Close"))
        self.assertIsNone(market_beta(stock, flat, "005930"))

    def test_todays_unsettled_bar_is_left_out(self):
        from data.indicators import market_beta
        today = date(2026, 12, 15)                         # a Tuesday
        stock, bench = _pair(n=200, end=today)
        during = datetime(2026, 12, 15, 11, 0)             # KST, before NXT's close
        after = datetime(2026, 12, 15, 21, 0)
        self.assertEqual(market_beta(stock, bench, "005930", now=during)[1], 198)
        self.assertEqual(market_beta(stock, bench, "005930", now=after)[1], 199)

    def test_a_kr_step_beyond_the_daily_limit_is_dropped(self):
        from data.indicators import market_beta
        stock, bench = _pair(n=200)
        closes = stock["Close"].to_numpy().copy()
        closes[150:] *= 0.5                                 # an unadjusted 2-for-1 split
        jumped = stock.with_columns(pl.Series("Close", closes))
        beta, n = market_beta(jumped, bench, "005930")
        self.assertEqual(n, 198)
        self.assertAlmostEqual(beta, market_beta(stock, bench, "005930")[0], delta=0.02)
        # A US ticker has no daily limit: the step stays in.
        self.assertEqual(market_beta(jumped, bench, "AAPL")[1], 199)


class TestBetaEdgesCodexReview(unittest.TestCase):
    """code review/codex.md 2026-12-15: a limit day is a real move, an inf close is no data."""

    def _kr_with_step(self, step):
        rng = np.random.default_rng(11)
        b = rng.normal(0, 0.01, 120)
        days = _weekdays(121)
        bench = _frame(days, b)
        closes = [1000.0]
        for i, r in enumerate(1.2 * b):
            closes.append(closes[-1] * (1 + step) if i == 60 else round(closes[-1] * np.exp(r), 4))
        # The step day priced exactly as KRX would: 1,000 -> 1,300 / 700 (or 1,310 / 690).
        closes[60], closes[61] = 1000.0, 1000.0 * (1 + step)
        for k in range(62, 121):
            closes[k] = closes[k - 1] * np.exp(1.2 * b[k - 1])
        return pl.DataFrame({"Date": days, "Close": closes}), bench

    def test_an_exact_limit_day_stays_and_a_larger_step_goes(self):
        from data.indicators import market_beta
        for step, expected in ((0.30, 120), (-0.30, 120), (0.31, None), (-0.31, None)):
            with self.subTest(step=step):
                stock, bench = self._kr_with_step(step)
                got = market_beta(stock, bench, "005930")
                self.assertEqual(got[1] if got else None, expected)

    def test_an_infinite_close_is_left_out(self):
        from data.indicators import market_beta
        stock, bench = _pair(n=121)
        closes = stock["Close"].to_numpy().copy()
        closes[50] = np.inf
        broken = stock.with_columns(pl.Series("Close", closes))
        self.assertIsNone(market_beta(broken, bench, "AAPL"))      # 119 returns left: too few
        self.assertEqual(market_beta(stock, bench, "AAPL")[1], 120)


class TestAttachBetas(unittest.TestCase):
    def test_each_stock_row_against_its_market_index(self):
        from data import market
        stock, bench = _pair()
        asked = []

        def hist(ticker, _start):
            asked.append(ticker)
            return bench if ticker == "^KQ11" else stock

        rows = [{"ticker": "247540"}, {"ticker": "KOSDAQ", "is_index": True}]
        with patch.object(market, "get_historical_data", side_effect=hist):
            market.attach_betas(rows, "KOSDAQ")
        self.assertEqual(asked, ["^KQ11", "247540"])
        self.assertAlmostEqual(rows[0]["beta"], 1.5, delta=0.05)
        self.assertEqual(rows[0]["beta_n"], 252)
        self.assertNotIn("beta", rows[1])

    def test_us_rows_read_the_closes_without_dividends(self):
        from data import market
        stock, bench = _pair()
        with patch.object(market, "get_historical_data", return_value=bench) as kr, \
                patch.object(market, "get_valuation_history", return_value=stock) as us:
            rows = market.attach_betas([{"ticker": "NVDA"}], "NASDAQ 100")
        kr.assert_called_once()
        self.assertEqual(kr.call_args[0][0], "^NDX")
        self.assertEqual(us.call_args[0][0], "NVDA")
        self.assertIsNotNone(rows[0]["beta"])

    def test_no_index_history_leaves_the_rows(self):
        from data import market
        rows = [{"ticker": "005930"}]
        with patch.object(market, "get_historical_data", return_value=pl.DataFrame()):
            market.attach_betas(rows, "KOSPI")
        self.assertEqual(rows, [{"ticker": "005930"}])
        with patch.object(market, "get_historical_data") as hist:
            market.attach_betas(rows, "NYSE")
        hist.assert_not_called()

    def test_a_short_listing_gets_none(self):
        from data import market
        stock, bench = _pair()
        with patch.object(market, "get_historical_data", side_effect=lambda t, _s: bench if t == "^KS11"
                          else stock.tail(30)):
            rows = market.attach_betas([{"ticker": "005930"}], "KOSPI")
        self.assertEqual((rows[0]["beta"], rows[0]["beta_n"]), (None, None))

    def test_market_build_and_single_stock_attach_them(self):
        from data import market
        with patch.object(market, "fetch_kr_market_data", return_value=[{"ticker": "005930"}]), \
                patch.object(market, "attach_betas", side_effect=lambda rows, m: rows) as attach:
            market.fetch_market_data("KOSPI", 10)
        attach.assert_called_once_with([{"ticker": "005930"}], "KOSPI")
        row = {"ticker": "AAPL", "market": "S&P500"}
        with patch.object(market, "_fetch_single_us", return_value=(row, None)), \
                patch.object(market, "attach_betas") as attach:
            self.assertEqual(market.fetch_single_stock("S&P500", "AAPL"), (row, None))
        attach.assert_called_once_with([row], "S&P500")


class TestBetaPerMarket(unittest.TestCase):
    """A name in NASDAQ 100 and S&P500 is one row: switching its market switches
    the beta to that market's index (code review/codex.md 2026-12-15 #1)."""

    @staticmethod
    def _rows():
        nasdaq = {"ticker": "AAPL", "name": "Apple", "market": "NASDAQ 100", "price": 1.0, "changes": {},
                  "beta": 0.8, "beta_n": 252, "betas": {"NASDAQ 100": [0.8, 252]}}
        sp = {"ticker": "AAPL", "name": "Apple", "market": "S&P500", "price": 1.0, "changes": {},
              "beta": 1.4, "beta_n": 223, "betas": {"S&P500": [1.4, 223]}}
        return nasdaq, sp

    def test_attach_records_the_pair_under_its_market(self):
        from data import market
        stock, bench = _pair()
        with patch.object(market, "get_historical_data", return_value=bench), \
                patch.object(market, "get_valuation_history", return_value=stock):
            row = market.attach_betas([{"ticker": "AAPL"}], "S&P500")[0]
        self.assertEqual(row["betas"], {"S&P500": [row["beta"], row["beta_n"]]})

    @pytest.mark.ui
    def test_switching_off_nasdaq_shows_the_sp500_beta(self):
        from types import SimpleNamespace
        from threads.universe_threads import _merge_market_rows
        from ui.universe_columns import COL_BETA
        from ui.universe_tab import UniverseTab
        from ui.universe_table import StockTable
        from ui.universe_views import matches
        nasdaq, sp = self._rows()
        all_data = []
        _merge_market_rows(all_data, {"NASDAQ 100": [nasdaq], "S&P500": [sp]}, ["NASDAQ 100", "S&P500"])
        self.assertEqual(len(all_data), 1)
        self.assertEqual((all_data[0]["beta"], all_data[0]["betas"]["S&P500"]), (0.8, [1.4, 223]))
        tab = SimpleNamespace(_markets={"S&P500"}, _added_tickers=lambda: set())
        rows = UniverseTab._rows_for_markets(tab, all_data)
        self.assertEqual((rows[0]["market"], rows[0]["beta"], rows[0]["beta_n"]), ("S&P500", 1.4, 223))
        table = StockTable()
        table.load_data(rows)
        cell = table.item(0, COL_BETA)
        self.assertEqual(cell.text(), "1.40")
        self.assertIn("S&P 500", cell.toolTip())
        self.assertIn("223", cell.toolTip())
        state = {"market": "ALL", "status": "", "search": "", "ranges": {"beta": [1.0, None]}}
        self.assertTrue(matches(table.row_values(0), state))
        # And back: NASDAQ 100 on, S&P500 off.
        tab._markets = {"NASDAQ 100"}
        rows = UniverseTab._rows_for_markets(tab, rows)
        self.assertEqual((rows[0]["beta"], rows[0]["beta_n"]), (0.8, 252))

    def test_a_market_without_a_pair_shows_none(self):
        from data.market import use_market_beta
        row = {"beta": 0.8, "beta_n": 252, "betas": {"NASDAQ 100": [0.8, 252]}}
        use_market_beta(row, "S&P500")
        self.assertEqual((row["beta"], row["beta_n"]), (None, None))
        cached = {"beta": 0.8, "beta_n": 252}          # a row saved before "betas"
        use_market_beta(cached, "S&P500")
        self.assertEqual((cached["beta"], cached["beta_n"]), (None, None))

    def test_merge_keeps_the_rows_own_pair(self):
        from data.market import merge_market_betas
        nasdaq, sp = self._rows()
        merge_market_betas(nasdaq, sp)
        merge_market_betas(nasdaq, {"betas": {"NASDAQ 100": [9.9, 9]}})
        self.assertEqual(nasdaq["betas"], {"NASDAQ 100": [0.8, 252], "S&P500": [1.4, 223]})
        self.assertEqual(nasdaq["beta"], 0.8)


@pytest.mark.ui
class TestBetaCell(unittest.TestCase):
    def test_text_tooltip_and_empty_cells(self):
        from ui.universe_columns import COL_BETA
        from ui.universe_table import StockTable
        table = StockTable()
        table.setRowCount(3)
        table._set_beta_cell(0, {"market": "KOSPI", "beta": 1.234, "beta_n": 252})
        table._set_beta_cell(1, {"market": "KOSPI", "beta": None})
        table._set_beta_cell(2, {"market": "Index", "is_index": True, "beta": 1.0})
        self.assertEqual(table.item(0, COL_BETA).text(), "1.23")
        self.assertIn("KOSPI", table.item(0, COL_BETA).toolTip())
        self.assertIn("252", table.item(0, COL_BETA).toolTip())
        self.assertEqual([table.item(r, COL_BETA).text() for r in (1, 2)], ["-", "-"])

    def test_range_filter_reads_the_cell(self):
        from ui.universe_table import StockTable
        from ui.universe_views import matches
        table = StockTable()
        table.load_data([
            {"ticker": "A", "name": "A", "market": "KOSPI", "price": 1.0, "changes": {}, "beta": 1.4, "beta_n": 252},
            {"ticker": "B", "name": "B", "market": "KOSPI", "price": 1.0, "changes": {}, "beta": 0.6, "beta_n": 252},
            {"ticker": "C", "name": "C", "market": "KOSPI", "price": 1.0, "changes": {}},
        ])
        state = {"market": "ALL", "status": "", "search": "", "ranges": {"beta": [1.0, None]}}
        kept = sorted(v["ticker"] for v in table.all_row_values() if matches(v, state))
        self.assertEqual(kept, ["A"])


if __name__ == "__main__":
    unittest.main()
