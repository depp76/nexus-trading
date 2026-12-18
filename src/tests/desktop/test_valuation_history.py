"""tests/test_valuation_history.py — the closes Total Assets and the split
test value holdings with (docs/ui.md 8.60): split-adjusted, not
dividend-adjusted, so a later ex-dividend day does not change a past week.
No network: yfinance and the fetchers are patched."""
import datetime as dt
import unittest
from unittest.mock import patch

import polars as pl

import data.cache as dcache
import data.history as dh


def _reset_hist_cache():
    dcache._HIST_CACHE.clear()
    dcache._HIST_CACHE_FETCHED_AT.clear()


def _kr_frame(closes: dict) -> pl.DataFrame:
    """A Naver-shaped KR daily frame (Date as pl.Date, prices as floats)."""
    days = [dt.date.fromisoformat(d) for d in closes]
    vals = [float(v) for v in closes.values()]
    return pl.DataFrame({"Date": days, "Open": vals, "High": vals, "Low": vals, "Close": vals,
                         "Volume": [1.0] * len(vals)})


class TestKrxClosesForHoldings(unittest.TestCase):
    """docs/ui.md 8.156: a KR holding is valued at KRX's close. Naver's bars are
    KRX's up to 2026-09-11 and combined KRX + NXT from 2026-09-14, so from then
    on the closes come from KIS's KRX-only ("J") daily bars."""

    def setUp(self):
        _reset_hist_cache()
        dh._EMPTY_AT.clear()
        self.addCleanup(_reset_hist_cache)
        self.naver = _kr_frame({"2026-09-10": 100, "2026-09-11": 101, "2026-12-10": 190_900, "2026-12-11": 179_500})


    def test_the_thread_asks_krx_for_kr_lots_held_from_the_boundary(self):
        from threads.account_threads import AssetTrendThread
        trades = [{"ticker": "005930", "buy_date": "2026-12-02"},                            # held
                  {"ticker": "000660", "buy_date": "2026-08-01", "sell_date": "2026-09-14"},  # sold on it
                  {"ticker": "011200", "buy_date": "2026-01-02", "sell_date": "2026-09-11"},  # sold before
                  {"ticker": "QQQM", "buy_date": "2026-12-01"}]                               # not KR
        self.assertEqual(AssetTrendThread.krx_valued(trades), {"005930", "000660"})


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
                patch("services.account.get_valuation_history", return_value=raw) as valuation, \
                patch("services.account.get_historical_data", return_value=index) as history, \
                patch("data_fetcher.get_usd_krw_base_history", return_value={"2026-04-21": 1480.0}), \
                patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                patch.object(AssetTrendThread, "_overlay_live"):
            t.run()
        self.assertEqual(got["e"], "")
        self.assertEqual(got["r"]["prices"], {"QQQM": {"2026-04-21": 265.0}})
        valuation.assert_called_once_with("QQQM", "2026-04-21", False)      # a US ticker: no KRX closes (8.156)
        self.assertEqual([c.args[0] for c in history.call_args_list], ["KS11"])     # the index only


class TestUniverseUsRowsArePriceMoves(unittest.TestCase):
    """Trading Universe's US stock rows read the listed closes too (docs/ui.md
    8.154): JPM's 120D was -8.49 % on the dividend-adjusted closes for a -9.35 %
    price move, and NVDA's 52-week high 238.86 for a traded 239.24."""


    def test_tick_reads_them_for_us_stocks_only(self):
        from threads.universe_threads import UniverseLightweightFetchThread
        rows = [{"ticker": "JPM", "market": "S&P500", "price": 4e5, "usd_price": 300.0, "currency": "$",
                 "changes": {}},
                {"ticker": "005930", "market": "KOSPI", "price": 100.0, "currency": "₩", "changes": {}},
                {"ticker": "^GSPC", "market": "Index", "is_index": True, "price": 7000.0, "changes": {}}]
        seen = {}

        def changes(ticker, price, df_pd=None, mode="pct", quote_date=None):
            seen[ticker] = df_pd
            return {"1d": 0.0}
        listed = pl.DataFrame({"Date": [dt.date(2026, 12, 11)], "Close": [302.9]})
        from data.quotes import Quote
        with patch("data_fetcher.get_kr_quotes", return_value={"005930": Quote(101.0, 101.0, None, "naver")}), \
                patch("data_fetcher.fetch_us_quotes", return_value={"JPM": (302.9, None), "^GSPC": (7010.0, None)}), \
                patch("data_fetcher.get_kr_index_prices", return_value={}), \
                patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
                patch("data_fetcher.fetch_historical_changes", side_effect=changes), \
                patch("data_fetcher.get_valuation_history", return_value=listed) as val:
            UniverseLightweightFetchThread(rows).run()
        self.assertIs(seen["JPM"], listed)
        self.assertIsNone(seen["005930"])
        self.assertIsNone(seen["^GSPC"])
        self.assertEqual([c.args[0] for c in val.call_args_list], ["JPM"])


if __name__ == "__main__":
    unittest.main()
