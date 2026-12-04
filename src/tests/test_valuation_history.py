"""tests/test_valuation_history.py — the closes Total Assets and the split
test value holdings with (docs/ui.md 8.60): split-adjusted, not
dividend-adjusted, so a later ex-dividend day does not change a past week.
No network: yfinance and the fetchers are patched."""
import datetime as dt
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd
import polars as pl

import data.cache as dcache
import data.history as dh
from portfolio.assets_calc import build, reconcile_snapshots


def _reset_hist_cache():
    dcache._HIST_CACHE.clear()
    dcache._HIST_CACHE_FETCHED_AT.clear()


def _yahoo_frame(closes: dict, adj: float = 1.0) -> pd.DataFrame:
    """A yfinance .history(auto_adjust=False) frame: Close as listed, Adj Close lower."""
    idx = pd.DatetimeIndex(list(closes), tz="America/New_York", name="Date")
    return pd.DataFrame({"Open": list(closes.values()), "Close": list(closes.values()),
                         "Adj Close": [c * adj for c in closes.values()]}, index=idx)


class TestGetValuationHistory(unittest.TestCase):

    def setUp(self):
        _reset_hist_cache()
        self.addCleanup(_reset_hist_cache)

    def test_kr_code_is_get_historical_data_unchanged(self):
        frame = pl.DataFrame({"Date": [dt.date(2026, 1, 5)], "Close": [70000.0]})
        with patch("data.history._fetch_historical_uncached", return_value=frame) as fetch, \
                patch("data.history._fetch_unadjusted_uncached") as raw:
            got = dh.get_valuation_history("005930", "2026-01-01")
        self.assertEqual(got["Close"].to_list(), [70000.0])
        fetch.assert_called_once_with("005930", "2026-01-01")
        raw.assert_not_called()

    def test_us_ticker_asks_yahoo_for_unadjusted_closes(self):
        ticker = MagicMock()
        ticker.history.return_value = _yahoo_frame({"2026-06-18": 303.85, "2026-06-22": 303.58}, adj=0.998)
        with patch("yfinance.Ticker", return_value=ticker) as make, \
                patch("data.history._fetch_historical_uncached") as adjusted:
            got = dh.get_valuation_history("BRK.B", "2026-06-01")
        make.assert_called_once_with("BRK-B")
        self.assertIs(ticker.history.call_args.kwargs["auto_adjust"], False)
        self.assertEqual(ticker.history.call_args.kwargs["start"], "2026-06-01")
        self.assertEqual(got["Close"].to_list(), [303.85, 303.58])          # Close, not Adj Close
        self.assertEqual([str(d) for d in got["Date"]], ["2026-06-18", "2026-06-22"])
        adjusted.assert_not_called()

    def test_cached_under_its_own_key(self):
        """The chart's adjusted frame and the valuation frame of one ticker never mix."""
        today = dt.date.today()
        adjusted = pl.DataFrame({"Date": [today], "Close": [99.0]})
        raw = pl.DataFrame({"Date": [today], "Close": [100.0]})
        with patch("data.history._fetch_historical_uncached", return_value=adjusted) as f_adj, \
                patch("data.history._fetch_unadjusted_uncached", return_value=raw) as f_raw:
            for _ in range(2):
                self.assertEqual(dh.get_historical_data("QQQM", "2026-01-01")["Close"].to_list(), [99.0])
                self.assertEqual(dh.get_valuation_history("QQQM", "2026-01-01")["Close"].to_list(), [100.0])
        f_adj.assert_called_once()
        f_raw.assert_called_once()
        self.assertIn(("QQQM", "2026-01-01"), dcache._HIST_CACHE)
        self.assertIn(("QQQM", "2026-01-01", "valuation"), dcache._HIST_CACHE)

    def test_failed_unadjusted_fetch_falls_back_to_the_adjusted_series(self):
        adjusted = pl.DataFrame({"Date": [dt.date(2026, 6, 18)], "Close": [303.0]})
        with patch("yfinance.Ticker", side_effect=RuntimeError("yahoo down")), \
                patch("data.history._fetch_historical_uncached", return_value=adjusted):
            with self.assertLogs("data.history", level="WARNING"):
                got = dh.get_valuation_history("QQQM", "2026-06-01")
        self.assertEqual(got["Close"].to_list(), [303.0])
        self.assertNotIn(("QQQM", "2026-06-01", "valuation"), dcache._HIST_CACHE)   # an empty frame is not cached

    def test_facade_exports_it(self):
        import data_fetcher
        self.assertIs(data_fetcher.get_valuation_history, dh.get_valuation_history)


class TestThreadsUseIt(unittest.TestCase):

    def test_asset_trend_thread_values_with_the_valuation_series(self):
        import trade_db
        from threads.account_threads import AssetTrendThread
        trades = [{"orig_key": "q", "ticker": "QQQM", "market": "US", "company": "QQQM", "buy_date": "2026-04-21",
                   "buy_price": 392000.0, "qty": 10.0, "buy_amount": 3_920_000.0, "sell_date": ""}]
        raw = pl.DataFrame({"Date": [dt.date(2026, 4, 21)], "Close": [265.0]})
        index = pl.DataFrame({"Date": [dt.date(2026, 4, 21)], "Close": [3000.0]})
        got = {}
        t = AssetTrendThread()
        t.finished.connect(lambda r, e: got.update(r=r, e=e))
        with patch.object(trade_db, "load_cash_flows", return_value=[]), \
                patch.object(trade_db, "load_all_trades", return_value=trades), \
                patch.object(trade_db, "load_split_factors", return_value={}), \
                patch.object(trade_db, "load_weekly_snapshots", return_value={}), \
                patch("threads.account_threads.get_valuation_history", return_value=raw) as valuation, \
                patch("threads.account_threads.get_historical_data", return_value=index) as history, \
                patch("data_fetcher.get_usd_krw_base_history", return_value={"2026-04-21": 1480.0}), \
                patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                patch.object(AssetTrendThread, "_overlay_live"):
            t.run()
        self.assertEqual(got["e"], "")
        self.assertEqual(got["r"]["prices"], {"QQQM": {"2026-04-21": 265.0}})
        valuation.assert_called_once_with("QQQM", "2026-04-21")
        self.assertEqual([c.args[0] for c in history.call_args_list], ["KS11"])     # the index only


class TestExDividendLeavesClosedWeeksAlone(unittest.TestCase):
    """The reason for the series: with dividend-adjusted closes every earlier
    close drops at an ex-dividend day and each closed week holding the stock
    differed from its snapshot (14 weeks of QQQM, 2026-W17..W30, by about
    45,000 won each). The listed closes of past days never change."""
    FLOWS = [{"id": 1, "date": "2026-04-20", "kind": "deposit", "amount": 5e6, "source": "manual"}]
    TRADES = [{"orig_key": "q", "ticker": "QQQM", "market": "US", "company": "QQQM", "buy_date": "2026-04-21",
               "buy_price": 392200.0, "qty": 10.0, "buy_amount": 3_922_000.0, "sell_date": "",
               "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}]
    FX = {"2026-04-20": 1480.0, "2026-04-21": 1480.0, "2026-04-24": 1480.0, "2026-05-01": 1480.0}
    KOSPI = {d: 3000.0 for d in FX}
    LISTED = {"2026-04-21": 265.0, "2026-04-24": 268.0, "2026-05-01": 270.0}

    def _weekly(self, prices, snapshots=None, today="2026-05-11"):
        return build({"flows": self.FLOWS, "trades": self.TRADES, "prices": {"QQQM": prices}, "kospi": self.KOSPI,
                      "fx": self.FX, "snapshots": snapshots or {}}, today)

    def test_adjusted_closes_differ_after_a_dividend_and_listed_ones_do_not(self):
        first = self._weekly(self.LISTED)
        saved = {s["week"]: s for s in first["snapshot_new"]}
        self.assertEqual(len(saved), 2)                      # W17 and W18 are closed
        # Later, after an ex-dividend day: the listed closes of April are what they were.
        later = dict(self.LISTED, **{"2026-06-22": 280.0})
        self.assertEqual(self._weekly(later, saved, "2026-06-29")["snapshot_diffs"], {})
        # The dividend-adjusted series would have moved them (0.1%).
        adjusted = {d: c * 0.999 for d, c in self.LISTED.items()}
        weekly = self._weekly(adjusted, saved, "2026-06-29")["weekly"]
        _new, diffs = reconcile_snapshots(weekly, saved, "2026-06-29")
        self.assertEqual(sorted(diffs), sorted(saved))


if __name__ == "__main__":
    unittest.main()
