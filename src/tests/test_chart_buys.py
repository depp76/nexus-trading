"""tests/test_chart_buys.py — the MA chart's stars for the purchases still held
(docs/ui.md 8.137): which lots, their price in the chart's units, and where the
dialog draws them. Synthetic data only; no network."""
import pytest
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import numpy as np
import polars as pl
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

import trade_db  # noqa: E402
from portfolio.chart_buys import ChartBuy, chart_buys, open_lots  # noqa: E402
from tests.test_stock_ma_dialog import _df  # noqa: E402
from threads.chart_threads import held_buys  # noqa: E402
from ui.dialogs.stock_ma import StockMaDialog  # noqa: E402


def _lot(day, price, qty=10.0, ticker="005930", market="KOSPI", key=None, **kw):
    return {"orig_key": key or f"{ticker}{day}{price}{qty}", "ticker": ticker, "market": market, "company": ticker,
            "buy_date": day, "buy_price": price, "qty": qty, "buy_amount": price * qty, **kw}


class TestChartBuys(unittest.TestCase):

    def test_only_the_open_lots_of_the_ticker(self):
        held = _lot("2026-12-02", 197700.0)
        trades = [held, _lot("2026-12-01", 1.0, sell_date="2026-12-04", sell_price=2.0),
                  _lot("2026-12-02", 24500.0, ticker="011200"), _lot("2026-12-02", 1.0, ticker="")]
        self.assertEqual(open_lots(trades, "005930"), [held])
        self.assertEqual(open_lots(trades, ""), [])

    def test_same_day_and_price_is_one_star(self):
        lots = [_lot("2026-12-03", 100.0, 5, key="c"), _lot("2026-12-02", 100.0, 3, key="a"),
                _lot("2026-12-02", 100.0, 4, key="b"), _lot("2026-12-02", 101.0, 1, key="d")]
        self.assertEqual(chart_buys(lots, {"2026-12-01": 100.0}),
                         [ChartBuy("2026-12-02", 100.0, 7), ChartBuy("2026-12-02", 101.0, 1),
                          ChartBuy("2026-12-03", 100.0, 5)])

    def test_a_split_moves_the_star_onto_the_adjusted_closes(self):
        lot = _lot("2025-10-20", 320000.0, 10, key="k")
        self.assertEqual(chart_buys([lot], {"2025-10-20": 62200.0}), [ChartBuy("2025-10-20", 64000.0, 50)])
        # What the KIS balance settled wins over the price test.
        self.assertEqual(chart_buys([lot], {"2025-10-20": 62200.0}, splits={"k": 1.0}),
                         [ChartBuy("2025-10-20", 320000.0, 10)])

    def test_a_us_lot_is_put_in_dollars(self):
        lot = _lot("2026-04-21", 390000.0, 2, ticker="QQQM", market="US")
        self.assertEqual(chart_buys([lot], {"2026-04-20": 258.0}, {"2026-04-20": 1500.0}),
                         [ChartBuy("2026-04-21", 260.0, 2)])
        self.assertEqual(chart_buys([lot], {"2026-04-20": 258.0}), [])        # no rate: no place on the axis


class TestHeldBuys(unittest.TestCase):

    def setUp(self):
        trade_db.init_db()          # conftest: a temporary portfolio.db

    def test_reads_the_records(self):
        df = pl.DataFrame({"Date": [date(2026, 12, 2)], "Close": [200000.0]})
        self.assertEqual(held_buys("005930", df), [])
        trade_db.upsert_trades([_lot("2026-12-02", 197700.0, 15)])
        with patch("data_fetcher.get_valuation_history") as hist:
            self.assertEqual(held_buys("005930", df), [ChartBuy("2026-12-02", 197700.0, 15)])
        hist.assert_not_called()                                              # a KR stock needs no fetch
        self.assertEqual(held_buys("005930", None), [])

    def test_us_stock_uses_the_unadjusted_closes_and_the_days_rate(self):
        trade_db.upsert_trades([_lot("2026-04-21", 390000.0, 2, ticker="QQQM", market="US")])
        listed = pl.DataFrame({"Date": [date(2026, 4, 21)], "Close": [258.0]})
        with patch("data_fetcher.get_valuation_history", return_value=listed) as hist, \
                patch("data_fetcher.get_usd_krw_base_history", return_value={"2026-04-21": 1500.0}):
            buys = held_buys("QQQM", pl.DataFrame({"Date": [date(2026, 4, 21)], "Close": [100.0]}))
        self.assertEqual(buys, [ChartBuy("2026-04-21", 260.0, 2)])
        hist.assert_called_once_with("QQQM", "2026-04-11")

    def test_a_failure_leaves_the_chart_without_stars(self):
        df = pl.DataFrame({"Date": [date(2026, 12, 2)], "Close": [200000.0]})
        with patch("trade_db.load_all_trades", side_effect=RuntimeError("boom")), self.assertLogs(level="WARNING"):
            self.assertEqual(held_buys("005930", df), [])


@pytest.mark.ui
class TestStars(unittest.TestCase):
    """_df(): 400 daily bars from 2025-01-01."""

    def _dialog(self, *buys, df=None):
        return StockMaDialog("005930", "Samsung", "KOSPI", _df() if df is None else df, buys=list(buys))

    @staticmethod
    def _day(i):
        return (date(2025, 1, 1) + timedelta(days=i)).isoformat()

    @staticmethod
    def _stars(d):
        return [(round(float(x)), float(y)) for x, y in d._buy_stars.get_xydata()]

    def test_no_purchase_no_star(self):
        self.assertIsNone(self._dialog()._buy_stars)

    def test_star_sits_at_the_day_and_price(self):
        d = self._dialog(ChartBuy(self._day(390), 100500.0, 3))
        self.assertEqual(d._buy_stars.get_marker(), "*")
        self.assertEqual(self._stars(d), [(round(float(d._x[390])), 100500.0)])

    def test_days_without_a_bar(self):
        """After the last bar: the last one. Before the first: none."""
        d = self._dialog(ChartBuy(self._day(-5), 100500.0, 3), ChartBuy(self._day(402), 100600.0, 3))
        d._apply_period("All")
        self.assertEqual(self._stars(d), [(round(float(d._x[399])), 100600.0)])
        # A holiday takes the bar before it.
        d = self._dialog(ChartBuy(self._day(390), 100500.0, 3),
                         df=_df().filter(pl.col("Date").dt.date() != date(2025, 1, 1) + timedelta(days=390)))
        self.assertEqual(self._stars(d)[0][0], round(float(d._x[389])))

    def test_stars_follow_the_view_and_fit_the_axis(self):
        close = _df()["Close"].to_numpy()
        high = float(close.max()) * 1.5
        d = self._dialog(ChartBuy(self._day(395), high, 3), ChartBuy(self._day(10), 100500.0, 3))
        d._apply_period("1M")
        self.assertEqual([y for _x, y in self._stars(d)], [high])
        self.assertGreater(d._panel_axes["price"].get_ylim()[1], high)
        d._apply_period("All")
        self.assertEqual(sorted(y for _x, y in self._stars(d)), sorted([high, 100500.0]))
        d._set_xlim(float(d._x[100]), float(d._x[200]))
        self.assertEqual(self._stars(d), [])
        self.assertLess(d._panel_axes["price"].get_ylim()[1], high)
        self.assertTrue(np.isfinite(d._panel_axes["price"].get_ylim()).all())

    def test_hover_names_the_purchase(self):
        d = self._dialog(ChartBuy(self._day(390), 100500.0, 3))
        d._set_cursor(390)
        marker, ann = d._hover["BUY0"]
        self.assertEqual(ann.get_text(), f"매입 {self._day(390)} · 100,500 · 3주")
        self.assertTrue(ann.get_visible())
        self.assertFalse(marker.get_visible())            # the star is the marker
        d._set_cursor(300)
        self.assertFalse(ann.get_visible())


if __name__ == "__main__":
    unittest.main()
