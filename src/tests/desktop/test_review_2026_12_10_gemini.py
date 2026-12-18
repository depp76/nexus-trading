"""tests/test_review_2026_12_10_gemini.py — the Universe findings of code
review/gemini.md 2026-12-10 that were taken up, and the S&P 500's class shares
found while checking them (docs/ui.md 8.129)."""
import pytest
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from data import indicators
from data.quotes import Quote
from threads import universe_threads
from ui.universe_table import StockTable, trend_path
from ui.universe_views import matches

_app = QApplication.instance() or QApplication([])

WED, THU = date(2026, 12, 9), date(2026, 12, 10)
KST, NY = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")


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
        from services.index_valuation import apply_index_valuation
        index = {"ticker": ticker, "is_index": True}
        apply_index_valuation([index] + stocks)
        return index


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
