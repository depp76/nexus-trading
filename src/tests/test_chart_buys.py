"""tests/test_chart_buys.py — the MA chart's stars for the purchases still held
(docs/ui.md 8.137): which lots, their price in the chart's units, and where the
dialog draws them. Synthetic data only; no network."""
import unittest
from datetime import date
from unittest.mock import patch

import polars as pl


import trade_db  # noqa: E402
from portfolio.chart_buys import ChartBuy, ChartTrade, chart_buys, chart_sold, open_lots, sold_lots  # noqa: E402
from services.chart import held_buys, sold_trades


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


class TestSoldLots(unittest.TestCase):
    """docs/ui.md 8.194: Trading History's sold rows open the chart with their buy and sell."""

    def test_only_the_sold_lots(self):
        sold = _lot("2026-12-01", 100.0, sell_date="2026-12-04", sell_price=110.0, sell_qty=10.0)
        self.assertEqual(sold_lots([_lot("2026-12-02", 100.0), sold, {**sold, "ticker": "000660"}], "005930"), [sold])

    def test_buy_and_sell_points_in_the_charts_units(self):
        lot = _lot("2025-10-01", 320000.0, 10, sell_date="2025-10-20", sell_price=330000.0, sell_qty=10.0)
        self.assertEqual(chart_sold([lot], {"2025-10-01": 64000.0, "2025-10-20": 66000.0}),
                         [ChartTrade("buy", "2025-10-01", 64000.0, 50), ChartTrade("sell", "2025-10-20", 66000.0, 50)])
        plain = _lot("2026-12-01", 100.0, 3, sell_date="2026-12-04", sell_price=110.0, sell_qty=3.0)
        self.assertEqual(chart_sold([plain, {**plain, "orig_key": "x"}], {"2026-12-01": 100.0}),
                         [ChartTrade("buy", "2026-12-01", 100.0, 6), ChartTrade("sell", "2026-12-04", 110.0, 6)])

    def test_reads_the_records(self):
        trade_db.init_db()
        df = pl.DataFrame({"Date": [date(2026, 12, 1)], "Close": [100.0]})
        trade_db.upsert_trades([_lot("2026-12-01", 100.0, 3, sell_date="2026-12-04", sell_price=110.0, sell_qty=3.0)])
        self.assertEqual([m.side for m in sold_trades("005930", df)], ["buy", "sell"])
        self.assertEqual(held_buys("005930", df), [])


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


if __name__ == "__main__":
    unittest.main()
