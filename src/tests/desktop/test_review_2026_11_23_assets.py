"""tests/test_review_2026_11_23_assets.py — Trading History's prices (review
2026-11-23 #2): a failed quote never wipes a price the lot already has. The
"no total valued at cost before the first quotes" part went with the total
History sent to Total Assets (2026-12-04, docs/ui.md 8.66). #1 (the D+2
deposit) is in test_review_2026_11_20_history.TestDepositUnreadable."""
import pytest
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

import trade_db  # noqa: E402
from tests.test_review_2026_11_20_history import lot  # noqa: E402
from tests.desktop.test_review_2026_11_20_history import _TabMixin  # noqa: E402

# Every test here builds Qt widgets (TESTING.md 1: `-m "not ui"` leaves them out).
pytestmark = pytest.mark.ui

app = QApplication.instance() or QApplication([])


class TestQuotesKeepTheLastPrice(_TabMixin, unittest.TestCase):

    def _tab_with_lot(self):
        trade_db.upsert_trades([lot("k1", "005930", "2026-11-02", 10, 100.0)])
        tab = self._tab()                       # load_from_db; the fetch is patched out
        tab._deposit_lbl.setText("500")        # not read from the machine's QSettings
        tab._settings_save_timer.stop()
        return tab

    @staticmethod
    def _answer(tab, price):
        """The price fetch's answer for the one open lot (the fetch itself is patched out)."""
        rec = tab._open_data[0]
        tab._price_req = [(rec, rec["company"], rec["ticker"])]
        tab._on_prices_ready([{"index": 0, "curr_price": price, "ticker": "005930", "market": "KOSPI"}],
                             tab._price_req_id)

    def test_failed_quote_keeps_the_last_price(self):
        tab = self._tab_with_lot()
        self._answer(tab, 120.0)
        self._answer(tab, 0.0)                  # next refresh: this quote failed
        self.assertEqual(tab._open_data[0]["curr_price"], 120.0)
        tab._refresh_summary()
        self.assertEqual(tab._kpi_labels["stock_account"][0].text(), "1,700")    # 10 x 120 + 500

    def test_realtime_zero_keeps_the_last_price(self):
        tab = self._tab_with_lot()
        self._answer(tab, 120.0)
        tab._on_realtime_prices_fetched({"005930": 0.0})
        self.assertEqual(tab._open_data[0]["curr_price"], 120.0)
        tab._on_realtime_prices_fetched({"005930": 130.0})
        self.assertEqual(tab._open_data[0]["curr_price"], 130.0)


if __name__ == "__main__":
    unittest.main()
