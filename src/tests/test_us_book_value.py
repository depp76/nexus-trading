"""docs/ui.md 8.134: a US stock's book value is Yahoo's where it is the traded
share's, else Naver's."""
import unittest
from unittest.mock import patch

import polars as pl

from data import market
from data.collectors import yahoo


def _quote(price=100.0, bps=20.0, fin="USD", **kw):
    return {"regularMarketPrice": price, "bookValue": bps, "currency": "USD", "financialCurrency": fin, **kw}


class TestQuoteBps(unittest.TestCase):
    def test_a_dollar_filer(self):
        self.assertEqual(yahoo.quote_bps(_quote()), 20.0)
        self.assertEqual(yahoo.quote_bps(_quote(bps=-5.0)), -5.0)            # negative equity is real

    def test_unusable_figures(self):
        for q in (_quote(fin="EUR"), _quote(fin=None), _quote(bps=None), _quote(bps=0), _quote(price=None),
                  _quote(price=571.0, bps=536_000.0), {}):                   # the last: BRK-B on a BRK-A share
            self.assertIsNone(yahoo.quote_bps(q), q)


class TestFill(unittest.TestCase):
    def test_naver_is_asked_only_for_the_missing(self):
        with patch.object(yahoo, "fetch_naver_us_bps_batch", return_value={"ASML": 50.0}) as naver:
            out = yahoo.fill_missing_bps({"AAPL": 5.0, "ASML": None}, True)
        self.assertEqual(naver.call_args.args[0], ["ASML"])
        self.assertEqual(out, {"AAPL": 5.0, "ASML": 50.0})

    def test_a_naver_failure_keeps_yahoos(self):
        with patch.object(yahoo, "fetch_naver_us_bps_batch", side_effect=RuntimeError("down")):
            self.assertEqual(yahoo.fill_missing_bps({"AAPL": 5.0, "ASML": None}, True), {"AAPL": 5.0, "ASML": None})


class TestRows(unittest.TestCase):
    def test_bulk_rows(self):
        quotes = {"VST": _quote(120.0, 10.0), "ASML": _quote(1000.0, 0.9, fin="EUR")}
        with patch.object(yahoo, "_prefetch_naver_us_market_caps", return_value={}), \
                patch.object(yahoo, "_prefetch_chunk_history"), patch.object(yahoo, "_apply_yq_fallback"), \
                patch.object(yahoo, "yf_quote_batch", return_value=quotes), \
                patch.object(yahoo, "quote_current_year_eps", return_value={}), \
                patch.object(yahoo, "_resolve_us_market_cap", return_value=1e9), \
                patch.object(yahoo, "get_valuation_history", return_value=pl.DataFrame()), \
                patch.object(yahoo, "fetch_historical_changes", return_value={}), \
                patch.object(yahoo, "fetch_naver_us_bps_batch", return_value={"ASML": 50.0}) as naver:
            rows = {r["ticker"]: r for r in yahoo.fetch_us_stock_data_bulk([("VST", "V"), ("ASML", "A")], "NASDAQ 100", 1.0)}
        self.assertEqual(naver.call_args.args[0], ["ASML"])
        self.assertEqual((rows["VST"]["trailing_pbr"], rows["ASML"]["trailing_pbr"]), (12.0, 20.0))

    def _single(self, country):
        inf = _quote(80.0, 12.0, country=country)           # HSBC-like: five ordinary shares, 60 of book
        with patch.object(market, "get_usd_krw_rate", return_value=1000.0), \
                patch.object(market, "_fetch_us_close", return_value=(None, 80.0)), \
                patch.object(market, "_yf_name_and_marcap", return_value=("X", 1e9, inf)), \
                patch.object(market, "fetch_historical_changes", return_value={}), \
                patch.object(market, "quote_current_year_eps", return_value={}), \
                patch.object(yahoo, "fetch_naver_us_bps_batch", side_effect=lambda syms, *_: dict.fromkeys(syms, 60.0)):
            return market._fetch_single_us("US", "X")[0]["bps_trailing"]

    def test_an_added_stock_uses_yahoo_only_for_an_american_company(self):
        self.assertEqual(self._single("United States"), 12.0)
        self.assertEqual(self._single("United Kingdom"), 60.0)


if __name__ == "__main__":
    unittest.main()
