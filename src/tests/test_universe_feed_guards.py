"""docs/ui.md 8.136: what one bad reply of a Universe feed may cost -- a failed
listing page, an unusable live price, one missing index, no daily bars, a broken
cache or listing file, a part of an index's members."""
import pytest
import json
import os
import tempfile
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import pandas as pd
import polars as pl
import requests
from PyQt6.QtWidgets import QApplication

from data import listing, market, quotes
from data.collectors import krx, naver, yahoo
from data.quotes import Quote
from threads import universe_threads

_app = QApplication.instance() or QApplication([])
DAY = date(2026, 12, 10)


def _reply(payload, status=200):
    r = MagicMock(status_code=status)
    r.json.return_value = payload
    return r


class TestListingPages(unittest.TestCase):
    def setUp(self):
        p = patch.object(naver.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def _fetch(self, top_n, total=500, bad=None, overlap=False, call=naver._fetch_kr_listing_naver):
        """`bad`: {page: [what its tries give]}: a status, an exception or "empty"."""
        bad = {k: list(v) for k, v in (bad or {}).items()}

        def get(url, timeout=None):
            page = int(url.split("page=")[1].split("&")[0])
            what = bad[page].pop(0) if bad.get(page) else 200
            if isinstance(what, Exception):
                raise what
            first = (page - 1) * 100 + (0 if overlap and page > 1 else 1)
            codes = [] if what == "empty" else range(first, min(page * 100, total) + 1)
            return _reply({"stocks": [{"itemCode": str(c), "stockName": f"S{c}", "marketValueRaw": 1} for c in codes],
                           "totalCount": total}, 200 if what == "empty" else what)
        with patch.object(naver._NAVER_SESSION, "get", side_effect=get):
            return call("KOSPI", top_n)

    def test_a_failed_page_is_asked_again(self):
        for what in (503, requests.ConnectionError("cut"), "empty"):
            rows = self._fetch(200, bad={2: [what, what]})
            self.assertEqual((len(rows), rows[-1]["Code"]), (200, "000200"))

    def test_a_page_that_stays_failed_fails_the_market_without_fdr(self):
        with patch.object(listing, "_fetch_kr_listing_fdr_fallback") as fdr_listing:
            with self.assertRaises(naver.IncompleteListing):
                self._fetch(200, bad={2: [503] * 9}, call=market._kr_listing)
            self.assertEqual(self._fetch(200, bad={2: [503] * 9}, call=market.fetch_kr_market_data), [])
            fdr_listing.assert_not_called()

    def test_no_page_at_all_fails_the_market_without_fdr(self):
        # Until code review 2026-12-12 P2 a listing with no page read went to FDR's
        # (no ETFs) without a word; now it fails like a partial one (user decision).
        with patch.object(listing, "_fetch_kr_listing_fdr_fallback") as fdr_listing:
            with self.assertRaises(naver.IncompleteListing):
                self._fetch(200, bad={1: [503] * 9, 2: [503] * 9}, call=market._kr_listing)
            self.assertEqual(self._fetch(200, bad={1: [503] * 9, 2: [503] * 9},
                                         call=market.fetch_kr_market_data), [])
            fdr_listing.assert_not_called()

    def test_a_short_market_is_complete(self):
        self.assertEqual(len(self._fetch(500, total=150)), 150)

    def test_a_stock_on_two_pages_is_one_row(self):
        codes = [r["Code"] for r in self._fetch(300, overlap=True)]
        self.assertEqual(len(codes), len(set(codes)))


class TestLivePrices(unittest.TestCase):
    BAD = (None, "", "-", "0", "NaN", "inf", "-5")

    def test_naver_stock(self):
        items = [{"itemCode": f"B{i}", "closePrice": v} for i, v in enumerate(self.BAD)]
        items += [{"itemCode": "NONE"}, {"itemCode": "005930", "closePrice": "70,000"}]
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply({"datas": items})):
            self.assertEqual({c: q.price for c, q in naver.fetch_naver_realtime_quotes(["005930"]).items()}, {"005930": 70000.0})

    def test_nxt_price_stands_without_the_krx_one(self):
        quote = naver._naver_quote({"closePrice": "0", "overMarketPriceInfo": {
            "tradingSessionType": "AFTER_MARKET", "overPrice": "71,000", "localTradedAt": "2026-12-10T17:00:00"}}, True)
        self.assertEqual(quote, (71000.0, None, DAY))

    def test_an_unusable_index_level_goes_to_kis(self):
        quotes.reset()
        self.addCleanup(quotes.reset)
        for bad in ("0", "NaN", "-"):
            with patch.object(naver._NAVER_SESSION, "get",
                              return_value=_reply({"datas": [{"itemCode": "KOSPI", "closePriceRaw": bad}]})), \
                    patch.object(quotes.kis, "fetch_kis_index_prices", return_value={"KOSPI": 5000.0}):
                self.assertEqual(quotes.get_kr_index_prices(["KOSPI"])["^KS11"], 5000.0)

    def test_yahoo_leaves_out_only_the_bad_symbol(self):
        bad = {f"B{i}": {"regularMarketPrice": v} for i, v in enumerate(("N/A", 0, float("nan"), float("inf"), -1.5, None))}
        batch = {**bad, "AAPL": {"regularMarketPrice": 123.0}, "CL=F": {"regularMarketPrice": -37.6}}
        with patch.object(yahoo, "yf_quote_batch", return_value=batch):
            self.assertEqual(yahoo.fetch_us_realtime_prices(list(batch)), {"AAPL": 123.0, "CL=F": -37.6})

    def _tick(self, rows, kr=None, us=None):
        done, failed = [], []
        t = universe_threads.UniverseLightweightFetchThread(rows)
        t.finished_all.connect(done.append)
        t.failed.connect(failed.append)
        with patch("data_fetcher.get_kr_quotes", return_value=kr or {}), \
                patch("data_fetcher.fetch_us_quotes", return_value=us or {}), \
                patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
                patch("data_fetcher.session_settled", return_value=False), \
                patch("data_fetcher.fetch_historical_changes", return_value={"1d": 1.0}):
            t.run()
        self.assertEqual(failed, [])
        return {r["ticker"]: r for r in done[0]}

    def test_the_tick_keeps_a_rows_won_rate(self):
        row = {"ticker": "AAPL", "market": "S&P500", "currency": "$", "price": 145000.0, "usd_price": 100.0,
               "cap_price": 100.0, "market_cap": 1.45e12, "usd_market_cap": 1e9, "changes": {}}
        kr = {"ticker": "005930", "market": "KOSPI", "currency": "₩", "price": 100.0, "changes": {}}
        for bad in (0.0, float("nan"), -1.0):
            rows = self._tick([row, kr], {"005930": Quote(110.0, 110.0, DAY, "naver")}, {"AAPL": (bad, DAY)})
            self.assertEqual(rows["AAPL"], row)
            self.assertEqual(rows["005930"]["price"], 110.0)
        after = self._tick([rows["AAPL"]], us={"AAPL": (101.0, DAY)})["AAPL"]
        self.assertAlmostEqual(after["price"], 146450.0)
        self.assertAlmostEqual(after["market_cap"], 1.4645e12)

    def test_an_index_row_may_go_negative(self):
        row = {"ticker": "CL=F", "is_index": True, "market": "Index", "price": 10.0, "changes": {}, "change_mode": "abs"}
        self.assertEqual(self._tick([row], us={"CL=F": (-37.6, None)})["CL=F"]["price"], -37.6)


@pytest.mark.ui
class TestMissingIndex(unittest.TestCase):
    def setUp(self):
        from ui.universe_tab import UniverseTab
        self.tab = UniverseTab()
        self.addCleanup(self.tab.deleteLater)

    @staticmethod
    def _index(ticker, price):
        return {"ticker": ticker, "name": ticker, "is_index": True, "market": "Index", "price": price, "changes": {}}

    def _refresh(self, previous, fresh):
        self.tab._prev_data = previous
        self.tab.fetch_thread = None
        with patch("ui.universe_tab.stale_sender", return_value=False), \
                patch.object(self.tab, "_save_universe_cache"), patch.object(self.tab, "_fetch_missing_markets"):
            self.tab.on_finished_all(fresh)
        return {r["ticker"]: r["price"] for r in self.tab.all_data}

    def test_its_previous_row_stays_and_nothing_failed(self):
        failures = []
        self.tab.refresh_failed.connect(failures.append)
        prices = self._refresh([self._index("^KS11", 1.0), self._index("VKOSPI", 20.0), self._index("OLD", 3.0)],
                               [self._index("^KS11", 2.0)])
        self.assertEqual(prices, {"^KS11": 2.0, "VKOSPI": 20.0})     # an index the app no longer has goes
        self.assertEqual(failures, [])
        self.assertIsNotNone(self.tab._full_ok_day)

    def test_an_index_never_there_is_not_invented(self):
        self.assertEqual(self._refresh([], [self._index("^KS11", 2.0)]), {"^KS11": 2.0})


class TestSingleAdd(unittest.TestCase):
    def _add(self, bars, info):
        with patch.object(market, "get_usd_krw_rate", return_value=1000.0), \
                patch.object(market, "get_historical_data", return_value=bars), \
                patch("data.indicators.get_historical_data", return_value=bars), \
                patch.object(market, "_yf_name_and_marcap", return_value=("X", 1e9, info)), \
                patch.object(market, "quote_current_year_eps", return_value={}), \
                patch("data.collectors.yahoo.fetch_naver_us_bps_batch", return_value={}):
            return market.fetch_single_stock("NASDAQ 100", "X")

    def test_the_live_quote_alone_is_enough(self):
        row, err = self._add(pl.DataFrame(), {"currentPrice": 100.0})
        self.assertIsNone(err)
        self.assertEqual((row["usd_price"], row["price"], row["changes"]["1d"]), (100.0, 100000.0, None))

    def test_no_bars_and_no_quote(self):
        row, err = self._add(pl.DataFrame(), {})
        self.assertIsNone(row)
        self.assertIn("Could not fetch price", err)


class TestFiles(unittest.TestCase):
    def test_a_misshapen_jp10y_cache_is_downloaded_again(self):
        fresh = pd.DataFrame({"Close": [1.5]}, index=pd.to_datetime(["2026-12-09"]))
        for content in (["bad"], {"bad-date": "x"}, {"2026-12-09": "x"}, {}):
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "jp10y.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(content, f)
                with patch.object(krx, "JP10Y_CACHE_FILE", path), \
                        patch.dict(krx._JP10Y_CACHE, {"df": None}), \
                        patch.object(krx, "_download_jp10y", return_value=fresh) as download:
                    self.assertIs(krx._get_jp10y_df(), fresh)
                    download.assert_called_once_with(None)

    def _listing(self, first_day, call):
        good = "idx,Code,Name,Market,MarketId,Marcap\n0,005930,S,KOSPI,STK,1000\n"

        def get(url, timeout=None):
            if "2026-12-09" in url and isinstance(first_day, Exception):
                raise first_day
            return MagicMock(status_code=200, text=first_day if "2026-12-09" in url else good)
        with patch("data.listing.requests.get", side_effect=get):
            return call(today=DAY)

    def test_an_unusable_listing_file_is_passed_over(self):
        header = "idx,Code,Name,Market,MarketId,Marcap\n"
        for text in (header, "", "idx,Other\n0,1\n"):
            df = self._listing(text, lambda today: listing._earlier_krx_listing("KOSPI", today=today))
            self.assertEqual(df.attrs[listing._FALLBACK_ATTR], "2026-12-08")
            self.assertEqual(self._listing(text, listing._fetch_recent_marcaps), ("2026-12-08", {"005930": 1000.0}))

    def test_a_failed_request_ends_the_search(self):
        down = requests.ConnectionError("down")
        self.assertIsNone(self._listing(down, lambda today: listing._earlier_krx_listing("KOSPI", today=today)))
        self.assertEqual(self._listing(down, listing._fetch_recent_marcaps), (None, {}))


class TestIndexMembers(unittest.TestCase):
    def _members(self, answered, total=503):
        names = [(f"S{i}", "n") for i in range(total)]
        got = {s: {"regularMarketPrice": 10.0, "marketCap": 100.0} for s, _n in names[:answered]}
        with patch.object(yahoo, "_us_listing_symbols", return_value=names), \
                patch.object(yahoo, "yf_quote_batch", return_value=got), \
                patch.object(yahoo, "quote_current_year_eps", return_value={}), \
                patch.object(yahoo, "fetch_naver_us_bps_batch", return_value={}):
            return market.fetch_index_members("S&P500", 510)

    @pytest.mark.ui
    def test_one_failed_chunk_is_a_failure(self):
        self.assertEqual(self._members(453), [])

    def test_a_few_names_without_a_quote_are_not(self):
        self.assertEqual(len(self._members(500)), 500)


if __name__ == "__main__":
    unittest.main()
