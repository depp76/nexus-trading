"""tests/test_trade_dialogs.py — TradeEntryDialog (the edit dialogs were removed on 2026-12-03, docs/ui.md 8.54)
input validation and the amount = price x qty fallback, headless."""
import pytest
import unittest
from unittest.mock import patch, MagicMock

from PyQt6.QtWidgets import QApplication, QMessageBox

app = QApplication.instance() or QApplication([])

from ui.dialogs.trade_edit import TradeEntryDialog  # noqa: E402

# Every test here builds Qt widgets (TESTING.md 1: `-m "not ui"` leaves them out).
pytestmark = pytest.mark.ui


class TestTradeEntryDialog(unittest.TestCase):

    def setUp(self):
        # The save asks once before it is final (code review 2026-12-12; the
        # confirmation itself is tested in test_review_2026_12_12_inputs.py).
        patcher = patch("ui.dialogs.trade_edit.QMessageBox.question",
                        return_value=QMessageBox.StandardButton.Yes)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _dlg(self):
        dlg = TradeEntryDialog()
        dlg.ticker_edit.setText("005930")
        dlg.buy_date_edit.setText("2026-01-05")
        dlg.buy_price_edit.setText("70,000")
        dlg.qty_edit.setText("10")
        return dlg

    def test_missing_ticker_is_rejected_before_validation(self):
        dlg = self._dlg()
        dlg.ticker_edit.setText("")
        with patch("ui.dialogs.trade_edit.QMessageBox.warning") as warn, \
             patch("ui.dialogs.trade_edit.TickerValidateThread") as thread_cls:
            dlg.on_save()
        warn.assert_called_once()
        thread_cls.assert_not_called()

    def test_save_validates_the_ticker_off_thread_then_fills_the_record(self):
        dlg = self._dlg()
        with patch("ui.dialogs.trade_edit.TickerValidateThread") as thread_cls:
            thread_cls.return_value = MagicMock()
            dlg.on_save()
            thread_cls.assert_called_once_with("KOSPI", "005930")
            self.assertTrue(thread_cls.return_value.start.called)
            self.assertFalse(dlg.save_btn.isEnabled())   # locked while the lookup runs

        dlg._on_ticker_validated(True, "Samsung Electronics", "")
        self.assertTrue(dlg.save_btn.isEnabled())
        r = dlg.result_data
        self.assertEqual((r["ticker"], r["company"], r["market"]), ("005930", "Samsung Electronics", "KOSPI"))
        self.assertEqual(r["buy_amount"], 700000.0)      # blank amount -> price x qty
        self.assertEqual(r["sell_date"], "")

    def test_us_is_one_choice_stored_as_us(self):
        """2026-11-15: KOSPI / KOSDAQ / 미국 (was NASDAQ, NASDAQ 100, NYSE, AMEX)."""
        dlg = self._dlg()
        combo = dlg.market_combo
        self.assertEqual([combo.itemData(i) for i in range(combo.count())], ["KOSPI", "KOSDAQ", "US"])
        self.assertEqual(combo.itemText(2), "미국")
        combo.setCurrentIndex(combo.findData("US"))
        dlg.ticker_edit.setText("qqqm")
        with patch("ui.dialogs.trade_edit.TickerValidateThread") as thread_cls:
            thread_cls.return_value = MagicMock()
            dlg.on_save()
            thread_cls.assert_called_once_with("US", "QQQM")
        dlg._on_ticker_validated(True, "Invesco NASDAQ 100 ETF", "")
        self.assertEqual(dlg.result_data["market"], "US")

    def test_unknown_ticker_keeps_the_dialog_open(self):
        dlg = self._dlg()
        with patch("ui.dialogs.trade_edit.TickerValidateThread"):
            dlg.on_save()
        with patch("ui.dialogs.trade_edit.QMessageBox.warning") as warn:
            dlg._on_ticker_validated(False, "", "not found")
        warn.assert_called_once()
        self.assertIsNone(dlg.result_data)
        self.assertTrue(dlg.save_btn.isEnabled())
        self.assertTrue(dlg.ticker_edit.isEnabled())

    def test_reply_builds_the_record_from_the_inputs_it_validated(self):
        """review_codex.md #3: inputs changed while the check runs must not
        reach the record (the reply is for the ticker that was sent)."""
        dlg = self._dlg()
        with patch("ui.dialogs.trade_edit.TickerValidateThread"):
            dlg.on_save()
        self.assertFalse(dlg.ticker_edit.isEnabled())   # inputs locked while pending
        dlg.ticker_edit.setText("000660")
        dlg.buy_price_edit.setText("1")
        dlg.qty_edit.setText("999")
        dlg.buy_date_edit.setText("2020-01-01")
        dlg._on_ticker_validated(True, "Samsung Electronics", "")
        r = dlg.result_data
        self.assertEqual((r["ticker"], r["company"]), ("005930", "Samsung Electronics"))
        self.assertEqual((r["buy_date"], r["buy_price"], r["qty"]), ("2026-01-05", 70000.0, 10.0))

    def test_stray_reply_without_a_pending_request_is_ignored(self):
        dlg = self._dlg()
        dlg._on_ticker_validated(True, "Samsung Electronics", "")
        self.assertIsNone(dlg.result_data)


class TestEntryDialogKeepsPrecision(unittest.TestCase):
    """review_codex.md #4 (was on the removed edit dialogs, 2026-12-03): a price
    field keeps the decimals typed into it."""

    def test_buy_price_accepts_typed_decimals(self):
        dlg = TradeEntryDialog()
        dlg.buy_price_edit.textEdited.emit("1234.")
        dlg.buy_price_edit.setText(dlg.buy_price_edit.text() + "5")
        dlg.buy_price_edit.textEdited.emit(dlg.buy_price_edit.text())
        self.assertEqual(dlg.buy_price_edit.text(), "1,234.5")


if __name__ == "__main__":
    unittest.main()
