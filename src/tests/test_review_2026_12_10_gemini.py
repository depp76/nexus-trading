"""tests/test_review_2026_12_10_gemini.py — the Universe findings of code
review/gemini.md 2026-12-10 that were taken up, and the S&P 500's class shares
found while checking them (docs/ui.md 8.129)."""
import pytest
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import polars as pl
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from data import indicators
from data.cache import refresh_row_cap
from data.collectors import naver, yahoo
from data.quotes import Quote
from threads import universe_threads
from ui.universe_table import StockTable, trend_path
from ui.universe_views import matches

_app = QApplication.instance() or QApplication([])

WED, THU = date(2026, 12, 9), date(2026, 12, 10)
KST, NY = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")


def _frame(closes, end=WED):
    days = [end - timedelta(days=len(closes) - 1 - i) for i in range(len(closes))]
    c = [float(x) for x in closes]
    return pl.DataFrame({"Date": days, "Open": c, "High": c, "Low": c, "Close": c, "Volume": [1.0] * len(c)})


class TestClassShares(unittest.TestCase):
    def test_the_listing_spelling_becomes_the_yahoo_one(self):
        listing = pd.DataFrame({"Symbol": ["AAPL", "BRKB", "BFB", "FOXA"], "Name": list("ABCD")})
        with patch.object(yahoo, "get_stock_listing", return_value=listing), \
                patch.object(yahoo, "get_usd_krw_rate", return_value=1000.0), \
                patch.object(yahoo, "fetch_us_stock_data_bulk", return_value=[]) as bulk:
            yahoo.fetch_us_market_data("S&P500", 510)
        self.assertEqual([s for s, _ in bulk.call_args.args[0]], ["AAPL", "BRK.B", "BF.B", "FOXA"])


class TestNaverCapExchanges(unittest.TestCase):
    def _asked(self, market):
        urls = []

        def get(url, timeout):
            urls.append(url)
            return SimpleNamespace(json=lambda: {"stocks": []})
        with patch.object(yahoo._NAVER_SESSION, "get", side_effect=get):
            yahoo._prefetch_naver_us_market_caps(market, 100)
        return {u.split("/exchange/")[1].split("/")[0] for u in urls}

    def test_each_market_asks_its_exchanges(self):
        self.assertEqual(self._asked("S&P500"), {"NYSE", "NASDAQ"})
        self.assertEqual(self._asked("NASDAQ 100"), {"NASDAQ"})


class TestUsBookAnswers(unittest.TestCase):
    OK = SimpleNamespace(status_code=200, json=lambda: {
        "closePriceRaw": "100", "stockItemTotalInfos": [{"code": "pbr", "value": "4.0"}]})

    def setUp(self):
        for cache in (naver._BOOK_DAY_CACHE, naver._NAVER_US_CODES):
            p = patch.dict(cache, clear=True)
            p.start()
            self.addCleanup(p.stop)

    def _ask(self, *replies):
        with patch.object(naver._NAVER_SESSION, "get", side_effect=list(replies)) as get:
            return naver.fetch_naver_us_bps_batch(["AAPL"])["AAPL"], get.call_count

    def test_a_refusal_is_asked_again(self):
        for status in (429, 503):
            self.assertEqual(self._ask(SimpleNamespace(status_code=status)), (None, 1))
        self.assertEqual(self._ask(self.OK), (25.0, 1))

    def test_no_such_code_is_kept_for_the_day(self):
        self.assertEqual(self._ask(*[SimpleNamespace(status_code=409)] * 3), (None, 3))
        self.assertEqual(self._ask(), (None, 0))


class TestFiftyTwoWeekRange(unittest.TestCase):
    def _changes(self, price, closes=(90, 100, 95), **kw):
        with patch.object(indicators, "_session_clock", return_value=datetime(2026, 12, 10, 10, 0)):
            return indicators.fetch_historical_changes("005930", price, _frame(closes), **kw)

    def test_the_current_price_can_be_the_end(self):
        up, down, inside = self._changes(110.0), self._changes(80.0), self._changes(96.0)
        self.assertEqual((up["52w_high"], up["52w_high_diff"], up["52w_low"]), (110.0, 0.0, 90.0))
        self.assertEqual((down["52w_low"], down["52w_low_diff"], down["52w_high"]), (80.0, 0.0, 100.0))
        self.assertEqual((inside["52w_low"], inside["52w_high"]), (90.0, 100.0))

    def test_no_history_stays_empty(self):
        ch = indicators.fetch_historical_changes("005930", 110.0, pl.DataFrame())
        self.assertEqual((ch["52w_low"], ch["52w_high"]), (0.0, 0.0))


class TestMarketCapFollowsThePrice(unittest.TestCase):
    def test_kr_moves_with_the_krx_price(self):
        row = {"currency": "₩", "price": 130.0, "market_cap": 1e12, "cap_price": 100.0}
        refresh_row_cap(row, 110.0)
        self.assertAlmostEqual(row["market_cap"], 1.1e12)
        refresh_row_cap(row, 100.0)
        self.assertAlmostEqual(row["market_cap"], 1e12)

    def test_us_keeps_the_row_rate(self):
        row = {"currency": "$", "usd_price": 110.0, "price": 110.0 * 1300, "usd_market_cap": 1e9,
               "market_cap": 1.3e12, "cap_price": 100.0}
        refresh_row_cap(row, 110.0)
        self.assertAlmostEqual(row["usd_market_cap"], 1.1e9)
        self.assertAlmostEqual(row["market_cap"], 1.1e9 * 1300)

    def test_unusable_input_leaves_the_row(self):
        for row, price in (({"market_cap": 1e12}, 110.0), ({"market_cap": 0, "cap_price": 100.0}, 110.0),
                           ({"market_cap": 1e12, "cap_price": 100.0}, None),
                           ({"market_cap": 1e12, "cap_price": 100.0}, float("inf"))):
            before = dict(row)
            refresh_row_cap(row, price)
            self.assertEqual(row, before)


class _Tick(unittest.TestCase):
    def _tick(self, rows, quotes, now, history=None):
        done = []
        t = universe_threads.UniverseLightweightFetchThread(rows)
        t.finished_all.connect(done.append)
        real = indicators.session_settled
        with patch("data_fetcher.get_kr_quotes", return_value=quotes), \
                patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
                patch("data_fetcher.session_settled", side_effect=lambda tk, d: real(tk, d, now)), \
                patch.object(indicators, "_session_clock", return_value=now.replace(tzinfo=None)), \
                patch("data_fetcher.fetch_historical_changes",
                      return_value={"1d": 1.0, "reversal": {"date": THU.isoformat(), "code": 1}}) as changes:
            t.run()
        return done[0], changes.call_count


class TestTick(_Tick):
    def _row(self, **kw):
        return {"ticker": "005930", "market": "KOSPI", "price": 100.0, "currency": "₩", "market_cap": 1e12,
                "cap_price": 100.0, "quote_day": THU.isoformat(),
                "changes": {"1d": 1.0, "reversal": {"date": WED.isoformat(), "code": 0}}, **kw}

    def test_cap_follows_the_krx_price_at_an_unchanged_shown_price(self):
        noon = datetime(2026, 12, 10, 12, 0, tzinfo=KST)
        (row,), calls = self._tick([self._row()], {"005930": Quote(100.0, 98.0, THU, "naver")}, noon)
        self.assertAlmostEqual(row["market_cap"], 0.98e12)
        self.assertEqual(calls, 0)

    def test_reversal_is_brought_up_once_after_the_close(self):
        quotes = {"005930": Quote(100.0, 100.0, THU, "naver")}
        evening = datetime(2026, 12, 10, 20, 45, tzinfo=KST)
        (row,), calls = self._tick([self._row()], quotes, evening - timedelta(hours=1))
        self.assertEqual((calls, row["changes"]["reversal"]["date"]), (0, WED.isoformat()))
        (row,), calls = self._tick([row], quotes, evening)
        self.assertEqual((calls, row["changes"]["reversal"]["code"]), (1, 1))
        # A session the pattern cannot be judged on is not asked again either.
        row["changes"] = {"reversal": None}
        self.assertEqual(self._tick([row], quotes, evening)[1], 0)

    def test_rows_are_spread_over_ticks(self):
        n = universe_threads.REVERSAL_ROWS_PER_TICK + 5
        rows = [self._row(ticker=f"{i:06d}") for i in range(n)]
        quotes = {r["ticker"]: Quote(100.0, 100.0, THU, "naver") for r in rows}
        evening = datetime(2026, 12, 10, 20, 45, tzinfo=KST)
        rows, first = self._tick(rows, quotes, evening)
        self.assertEqual((first, self._tick(rows, quotes, evening)[1]), (n - 5, 5))

    def test_the_tab_takes_the_new_fields_over(self):
        from ui.universe_tab import UniverseTab
        self.assertLessEqual({"market_cap", "usd_market_cap", "cap_price", "reversal_day"}, set(UniverseTab._LW_FIELDS))


class TestSessionSettled(unittest.TestCase):
    def test_half_an_hour_after_the_final_bar(self):
        def at(ticker, *hm, day=THU, tz=KST):
            return indicators.session_settled(ticker, THU, datetime(day.year, day.month, day.day, *hm, tzinfo=tz))
        self.assertFalse(at("005930", 20, 30))      # a frame read at 20:05 is still served
        self.assertTrue(at("005930", 20, 40))
        self.assertTrue(at("005930", 8, 0, day=date(2026, 12, 11)))
        self.assertFalse(at("AAPL", 16, 30, tz=NY))
        self.assertTrue(at("AAPL", 16, 45, tz=NY))


@pytest.mark.ui
class TestCapCell(unittest.TestCase):
    def test_no_cap_is_a_dash_and_no_match(self):
        table = StockTable()
        self.addCleanup(table.deleteLater)
        base = {"market": "KOSPI", "price": 100.0, "currency": "₩", "changes": {}}
        table.load_data([dict(base, ticker="ETF", name="ETF", market_cap=0),
                         dict(base, ticker="CO", name="CO", market_cap=3e11)], {})
        values = {r["ticker"]: r for r in (table.row_values(i) for i in range(table.rowCount()))}
        self.assertIsNone(values["ETF"]["values"]["cap"])
        self.assertEqual([t for t, r in values.items() if matches(r, {"market": "ALL", "ranges": {"cap": [None, 5000]}})],
                         ["CO"])


class TestIndexPer(unittest.TestCase):
    """docs/ui.md 8.130: total market cap / total earnings, losses included."""

    @staticmethod
    def _stock(market="KOSPI", cap=1000.0, price=100.0, eps=10.0, feps=None, **kw):
        return {"market": market, "currency": "₩", "market_cap": cap, "price": price, "cap_price": price,
                "eps_trailing": eps, "eps_forward": feps, **kw}

    def _index(self, stocks, ticker="^KS11"):
        from ui.index_valuation import apply_index_valuation
        index = {"ticker": ticker, "is_index": True}
        apply_index_valuation([index] + stocks)
        return index

    def test_losses_count_and_rows_without_eps_do_not(self):
        stocks = [self._stock() for _ in range(50)] + [self._stock(eps=-100.0), self._stock(eps=None, cap=1e9)]
        index = self._index(stocks)
        # 51 caps of 1,000 over 50 x 100 - 1,000 of earnings.
        self.assertEqual(index["trailing_per"], round(51 * 1000 / 4000, 1))
        self.assertIsNone(index["forward_per"])
        self.assertEqual(index["per_basis"], {"market": "KOSPI", "n": 51, "fn": 0, "f_trailing": None, "f_share": None})

    def test_the_shown_price_moves_the_value_not_the_earnings(self):
        stocks = [self._stock(feps=20.0) for _ in range(50)]
        for s in stocks:
            s["price"] = 110.0                  # NXT's, with the cap still at KRX's 100
        index = self._index(stocks)
        self.assertEqual((index["trailing_per"], index["forward_per"]), (11.0, 5.5))

    def test_us_rows_use_the_dollar_price_and_one_class_per_company(self):
        def us(name, cap, price, eps):
            return self._stock("S&P500", cap * 1300, price * 1300, eps, name=name, currency="$", usd_price=price,
                               ) | {"cap_price": price}
        stocks = [us(f"Co {i}", 1000.0, 100.0, 5.0) for i in range(50)]
        both = [us("Alphabet", 9000.0, 300.0, 10.0), us("Alphabet", 8900.0, 299.0, 10.0)]
        index = self._index(stocks + both, "^GSPC")
        self.assertEqual(index["trailing_per"], round((50 * 1000 + 9000) / (50 * 50 + 300), 1))
        self.assertEqual(index["per_basis"]["n"], 51)

    def test_no_profit_or_too_few_rows_is_empty(self):
        self.assertIsNone(self._index([self._stock(eps=-1.0) for _ in range(60)])["trailing_per"])
        self.assertIsNone(self._index([self._stock() for _ in range(49)])["trailing_per"])

    @pytest.mark.ui
    def test_the_cell_says_what_it_is_summed_from(self):
        from ui.universe_columns import COL_FPER, COL_TPER
        index = self._index([self._stock() for _ in range(50)])
        table = StockTable()
        self.addCleanup(table.deleteLater)
        table.load_data([dict(index, name="KOSPI", market="Index", price=5000.0, changes={})], {})
        self.assertEqual((table.item(0, COL_TPER).text(), table.item(0, COL_FPER).text()), ("10.0", "-"))
        self.assertEqual(table.item(0, COL_TPER).toolTip(), "KOSPI 50종목의 시총 합 ÷ 순이익 합 (적자 포함)")


class TestTrendPath(unittest.TestCase):
    @pytest.mark.ui
    def test_oldest_to_now(self):
        """3D -5 %, 20D -15 %, 120D +30 %: up, then down into the present."""
        path = trend_path([-5.0, -10.0, -15.0, 10.0, 30.0], "pct")
        self.assertEqual(len(path), 6)
        self.assertAlmostEqual(path[0], 1 / 1.3)
        self.assertAlmostEqual(path[2], 1 / 0.85)
        self.assertEqual(path[-1], 1.0)
        self.assertEqual(max(path), path[2])
        self.assertEqual(sorted(path[2:], reverse=True), path[2:])

    def test_levels_and_yields_are_differences(self):
        for mode in ("bp", "abs"):
            self.assertEqual(trend_path([1.0, 2.0, 3.0, 4.0, -5.0], mode), [5.0, -4.0, -3.0, -2.0, -1.0, 0.0])

    def test_missing(self):
        self.assertEqual(trend_path([None] * 5, "pct"), [None] * 6)
        self.assertEqual(trend_path([0.0, None, None, None, -100.0], "pct"), [None, None, None, None, 1.0, 1.0])

    def test_a_flat_path_is_drawn_at_mid_height(self):
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QColor, QImage, QPainter, QStandardItem, QStandardItemModel
        from PyQt6.QtWidgets import QStyleOptionViewItem
        from ui.delegates import TrendDelegate
        model = QStandardItemModel()
        item = QStandardItem()
        item.setData({"points": [1.0] * 6, "color": "#ff0000"}, Qt.ItemDataRole.UserRole)
        model.appendRow(item)
        image = QImage(80, 28, QImage.Format.Format_RGB32)
        image.fill(QColor("black"))
        option = QStyleOptionViewItem()
        option.rect = QRect(0, 0, 80, 28)
        painter = QPainter(image)
        TrendDelegate().paint(painter, option, model.index(0, 0))
        painter.end()
        red = [y for y in range(28) if QColor(image.pixel(40, y)).red() > 150 and QColor(image.pixel(40, y)).blue() < 90]
        self.assertTrue(red and all(12 <= y <= 16 for y in red), red)


if __name__ == "__main__":
    unittest.main()
