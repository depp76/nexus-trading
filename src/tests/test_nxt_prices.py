"""NXT (Nextrade) prices in the live displays (docs/ui.md 8.97): Naver's polling
reply carries the KRX price (closePrice) and, for a stock NXT trades, NXT's
(overMarketPriceInfo.overPrice); the latter is taken only with nxt=True and only
in NXT's pre- / after-market. Reply shapes as captured on 2026-12-07 16:13."""
import unittest
from unittest import mock

from data.collectors import naver


def _quote_price(item, nxt):
    """The display price of one polling item (naver._naver_quote's price), None when unreadable."""
    quote = naver._naver_quote(item, nxt)
    return None if quote is None else quote.price


def _realtime_prices(codes, nxt=False):
    """{code: price} of naver.fetch_naver_realtime_quotes."""
    return {code: q.price for code, q in naver.fetch_naver_realtime_quotes(codes, nxt=nxt).items()}


def _item(code="005930", close="186,900", session="AFTER_MARKET", over="187,000"):
    item = {"itemCode": code, "closePrice": close, "marketSessionType": "afterMarket"}
    if session is not None:
        item["overMarketPriceInfo"] = {"tradingSessionType": session, "overMarketStatus": "OPEN",
                                       "overPrice": over}
    return item


class TestNaverQuotePrice(unittest.TestCase):
    def test_krx_price_without_nxt(self):
        self.assertEqual(_quote_price(_item(), nxt=False), 186900.0)

    def test_nxt_price_in_after_and_pre_market(self):
        self.assertEqual(_quote_price(_item(), nxt=True), 187000.0)
        self.assertEqual(_quote_price(_item(session="PRE_MARKET", over="188,500"), nxt=True), 188500.0)

    def test_krx_price_in_the_regular_session(self):
        self.assertEqual(_quote_price(_item(session="REGULAR_MARKET"), nxt=True), 186900.0)

    def test_stock_not_traded_on_nxt_keeps_the_krx_price(self):
        self.assertEqual(_quote_price(_item(code="092070", close="10,380", session=None), nxt=True), 10380.0)
        self.assertEqual(_quote_price(_item(over=""), nxt=True), 186900.0)        # no NXT trade yet

    def test_unreadable_price_is_skipped(self):
        self.assertIsNone(_quote_price(_item(close="-", session=None), nxt=True))


class TestFetchNaverRealtimeQuotePrices(unittest.TestCase):
    def _fetch(self, nxt):
        reply = mock.Mock(status_code=200)
        reply.json.return_value = {"datas": [_item(), _item(code="092070", close="10,380", session=None)]}
        with mock.patch.object(naver._NAVER_SESSION, "get", return_value=reply):
            return _realtime_prices(["005930", "092070"], nxt=nxt)

    def test_default_is_krx(self):
        self.assertEqual(self._fetch(False), {"005930": 186900.0, "092070": 10380.0})

    def test_nxt_for_the_live_displays(self):
        self.assertEqual(self._fetch(True), {"005930": 187000.0, "092070": 10380.0})


class TestCallersAskForNxt(unittest.TestCase):
    """Universe, Trading History and (since docs/ui.md 8.107) Total Asset ask for NXT."""

    def test_history_and_total_asset_ask_for_nxt(self):
        import inspect
        from threads import account_threads
        src = inspect.getsource(account_threads)
        self.assertIn("get_kr_prices(unique_codes, nxt=True)", src)     # History positions
        self.assertIn("live.update(get_kr_prices(kr, nxt=True))", src)   # Total Asset too (8.107)

    def test_universe_and_realtime_thread_ask_for_nxt(self):
        import inspect
        from data import market
        from threads import realtime, universe_threads
        # Since the codex review of 2026-12-07 the Universe asks for the whole quote (the
        # NXT price with the KRX price beside it) and the realtime thread passes the
        # holiday-aware session check; both still ask for NXT (test_review_2026_12_07_codex).
        # Since 8.102 all of them go through data.quotes (Naver, then KIS).
        self.assertIn("get_kr_quotes(kr_tickers, nxt=True)", inspect.getsource(universe_threads))
        # The universe build, a single added stock and an off market's index members (8.131).
        self.assertEqual(inspect.getsource(market).count("nxt=True"), 3)
        self.assertIn("get_kr_prices(self.kr_tickers, nxt=True)", inspect.getsource(realtime))


if __name__ == "__main__":
    unittest.main()
