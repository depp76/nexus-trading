"""tests/test_review_2026_12_12_p2_dialogs.py — the UI dialog findings of the
2026-12-12 full code review (P2): the strategy trade list's row -> trade
lookup, the ledger's one-transaction delete and its title, the cash-flow
form's amount / date checks, the MA chart's as-of date, volume colours and
initial show, and the financials hover's unit. Synthetic data only."""
import pytest
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import numpy as np
import polars as pl
from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

app = QApplication.instance() or QApplication([])

import trade_db  # noqa: E402
from strategy.trend_following.backtest import Trade  # noqa: E402
from strategy.trend_following.costs import TradeCost  # noqa: E402
from tests.test_trade_db import TempDBMixin  # noqa: E402
from tests.strategy.trend_following.helpers import business_days  # noqa: E402
from ui.dialogs.stock_ma_helpers import volume_up  # noqa: E402


def _trades(n: int) -> list:
    out = []
    for i in range(n):
        e = date(2021, 1, 4) + timedelta(days=i)
        out.append(Trade(f"{i:06d}", e, e + timedelta(days=5), 100.0, 110.0, 1, float(i), 1.0,
                         "EXIT_L2" if i % 2 else "STOP", 5, TradeCost()))
    return out


@pytest.mark.ui
class TestTradeListRowLookup(unittest.TestCase):

    def test_every_row_finds_its_own_trade_after_a_resort(self):
        from ui.dialogs.strategy_trades import COL_TICKER, StrategyTradesView
        trades = _trades(50)
        v = StrategyTradesView()
        v.set_trades(trades)
        v.table.sortItems(COL_TICKER, Qt.SortOrder.DescendingOrder)
        for row in range(v.table.rowCount()):
            self.assertEqual(v._row_trade(row).ticker, v.table.item(row, COL_TICKER).text())

    def test_two_trades_with_the_same_key_are_both_counted(self):
        # Same ticker and dates: the text-key search returned the first one for both rows.
        from ui.dialogs.strategy_trades import StrategyTradesView
        a, b = _trades(1)[0], _trades(1)[0]
        b = Trade(b.ticker, b.entry_date, b.exit_date, 100.0, 90.0, 1, -10.0, -10.0, "STOP", 5, TradeCost())
        v = StrategyTradesView()
        v.set_trades([a, b])
        self.assertEqual(sorted(v._row_trade(r).pnl for r in range(2)), sorted([a.pnl, b.pnl]))


class TestLedgerDelete(TempDBMixin, unittest.TestCase):

    def test_delete_cash_flows_is_one_transaction(self):
        trade_db.add_cash_flows([{"date": f"2026-12-0{d}", "kind": "deposit", "amount": 10.0 * d}
                                 for d in (1, 2, 3)])
        ids = [r["id"] for r in trade_db.load_cash_flows()]
        self.assertEqual(trade_db.delete_cash_flows(ids[:2]), 2)
        self.assertEqual([r["id"] for r in trade_db.load_cash_flows()], ids[2:])
        self.assertEqual(trade_db.delete_cash_flows([]), 0)

    @pytest.mark.ui
    def test_the_ledger_deletes_a_selection_in_one_call_titled_total_asset(self):
        from ui.dialogs import CashLedgerDialog
        from ui.dialogs import cash_ledger
        self.assertEqual(cash_ledger._TITLE, "Total Asset")
        trade_db.add_cash_flows([{"date": f"2026-12-0{d}", "kind": "deposit", "amount": 10.0 * d}
                                 for d in (1, 2, 3)])
        dlg = CashLedgerDialog()
        dlg._table.selectAll()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as ask, \
                patch.object(trade_db, "delete_cash_flows", wraps=trade_db.delete_cash_flows) as delete:
            dlg._delete_selected()
        self.assertEqual(delete.call_count, 1)
        self.assertEqual(len(delete.call_args[0][0]), 3)
        self.assertEqual(ask.call_args[0][1], "Total Asset")
        self.assertEqual(trade_db.load_cash_flows(), [])
        dlg.close()


class TestCashFlowForm(unittest.TestCase):

    def test_exponent_and_special_values_are_no_amount(self):
        from ui.dialogs.cash_flow import parse_amount
        for text in ("1e9", "1E3", "inf", "nan", "1,2e3", "+5", "--1", "1.", ".5", ""):
            self.assertIsNone(parse_amount(text), text)
        self.assertEqual(parse_amount("1,234,567"), 1234567.0)
        self.assertEqual(parse_amount("-12.5"), -12.5)

    @pytest.mark.ui
    def test_an_unchanged_edit_keeps_the_decimals(self):
        from ui.dialogs.cash_flow import CashFlowDialog
        dlg = CashFlowDialog({"date": "2026-12-01", "kind": "interest", "amount": 1234.56})
        self.assertEqual(dlg.amount_edit.text(), "1,234.56")
        self.assertEqual(dlg.values()["amount"], 1234.56)
        dlg.close()

    @pytest.mark.ui
    def test_a_date_after_today_cannot_be_saved(self):
        from ui.dialogs.cash_flow import CashFlowDialog
        dlg = CashFlowDialog({"date": "2026-12-01", "kind": "deposit", "amount": 100.0})
        self.assertTrue(dlg.save_btn.isEnabled())
        dlg.date_edit.setDate(QDate.currentDate().addDays(1))
        self.assertFalse(dlg.save_btn.isEnabled())
        self.assertIn("오늘까지", dlg.hint.text())
        dlg.date_edit.setDate(QDate.currentDate())
        self.assertTrue(dlg.save_btn.isEnabled())
        dlg.close()


def _chart_frame(n=80, last_close_null=False, with_open=True, open_nulls=()):
    from data.indicators import _compute_indicators, add_chart_mas
    days = business_days(date(2025, 1, 2), n)
    close = 1000 * np.cumprod(1 + np.random.default_rng(1).normal(0.0, 0.02, n))
    cols = {"Date": days, "High": close * 1.01, "Low": close * 0.99, "Close": close,
            "Volume": np.full(n, 1e6)}
    if with_open:
        opens = close * 0.995
        cols["Open"] = [None if i in open_nulls else float(v) for i, v in enumerate(opens)]
    df = pl.DataFrame(cols).with_columns(pl.col("Date").cast(pl.Datetime))
    df = add_chart_mas(_compute_indicators(df, (20,)))
    if last_close_null:
        df = df.with_columns(pl.when(pl.int_range(pl.len()) == n - 1).then(None)
                             .otherwise(pl.col("Close")).alias("Close"))
    return df


class TestStockMaDialog(unittest.TestCase):

    @pytest.mark.ui
    def test_the_as_of_date_is_the_last_close_s_day(self):
        from ui.dialogs.stock_ma import StockMaDialog
        df = _chart_frame(last_close_null=True)
        d = StockMaDialog("005930", "Samsung", "KOSPI", df)
        day = df.get_column("Date")[-2]
        self.assertEqual(d._as_of_lbl.text(), f"{day:%Y-%m-%d} 기준")
        self.assertEqual(d._price_lbl.text(), d._fmt_price(float(df.get_column("Close")[-2])))
        d.close()

    @pytest.mark.ui
    def test_the_constructor_does_not_show_the_window(self):
        from ui.dialogs.stock_ma import StockMaDialog
        d = StockMaDialog("005930", "Samsung", "KOSPI", _chart_frame())
        self.assertFalse(d.isVisible())
        self.assertTrue(d.windowState() & Qt.WindowState.WindowMaximized)
        d.show()
        self.assertTrue(d.isVisible())
        d.close()

    @pytest.mark.ui
    def test_volume_bars_without_an_open_column_or_with_a_null_open(self):
        from ui.dialogs.stock_ma import StockMaDialog
        for df in (_chart_frame(with_open=False), _chart_frame(open_nulls=(10, 11))):
            d = StockMaDialog("005930", "Samsung", "KOSPI", df)
            bars = sum(len(c.get_paths()) for c in d._panel_axes["vol"].collections)
            self.assertEqual(bars, df.height)              # every bar drawn
            d.close()

    def test_volume_up_rule(self):
        close = [10.0, 11.0, 9.0, np.nan, 12.0]
        np.testing.assert_array_equal(volume_up(close), [True, True, False, True, True])
        np.testing.assert_array_equal(volume_up(close, [11.0, np.nan, 8.0, 5.0, 13.0]),
                                      [False, True, True, True, False])


@pytest.mark.ui
class TestFinancialsHoverUnit(unittest.TestCase):

    def test_a_period_in_another_currency_is_shown_in_its_own_unit(self):
        from ui.dialogs.stock_financials import StockFinancialsTab
        tab = StockFinancialsTab.__new__(StockFinancialsTab)
        calls = []

        class _Box:
            def set_text(self, text):
                calls.append(text)

            def __getattr__(self, _name):
                return lambda *a, **k: None

        class _Any:
            def __getattr__(self, _name):
                return lambda *a, **k: None

        def row(currency, revenue):
            return {"fiscal_year": 2024, "fiscal_q": 4, "currency": currency, "revenue": revenue,
                    "revenue_yoy": None, "op_income": revenue / 10, "op_yoy": None, "op_margin": 0.1,
                    "net_income": None, "derived": False}

        tab._marker_rows = [row("USD", 5e6), row("KRW", 3e9)]
        tab._marker_div, tab._marker_idx = 1e8, None
        tab._marker_band, tab._marker_dot, tab._marker_box = _Any(), None, _Box()
        tab._table, tab._canvas, tab._mode = _Any(), _Any(), "a"
        tab._period_label = lambda r: str(r["fiscal_year"])
        with patch("ui.dialogs.stock_financials._select_column"):
            tab._set_chart_marker(0)
        text = calls[-1]
        self.assertIn("단위 백만 USD", text)
        self.assertIn("5", text.split("\n")[2])             # 5e6 / 1e6 USD, not 5e6 / 1e8 KRW
        self.assertNotIn("0.05", text)


if __name__ == "__main__":
    unittest.main()
