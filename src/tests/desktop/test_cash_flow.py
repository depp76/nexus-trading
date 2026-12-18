"""tests/test_cash_flow.py — the Cash Flow ledger (docs/ui.md 8.39): the
re-deposit rule and the KIS check (portfolio.cash_flow_calc), the cash_flows table
(trade_db), the Kiwoom statement parser (data.kiwoom_statement) and the tab.
Synthetic data only; no network, no PDF."""
import pytest
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QMessageBox

import trade_db
from tests.test_trade_db import TempDBMixin
import tests.test_cash_flow as _kept  # its TestDividendMemo (collected there)

app = QApplication.instance() or QApplication([])


# Lines shaped like the two statement layouts (pdfplumber text), numbers made up.
_TEXT_2025 = """\
거래일자 거래번호 적요명 신용거래구분 정산금액 대출금상환 거래금액(외) 정산금액(외) 예수금잔고
2025/02/24 1 이체입금(지급결제) 20,000,000 0 0.00 0.00 20,000,054
KRW 입출금 20,000,000 0 0 0.00 0 0.00
2025/02/26 1 장내매수 보통매매 2,005,800 0 0.00 0.00 17,994,254
KRW 매매 삼성전자 2,005,500 0 0 0.00 0 0.00
2025/03/10 1 이체출금 5,000,000 0 0.00 0.00 12,994,254
KRW 입출금 5,000,000 0 0 0.00 0 0.00
2025/04/18 1 배당금입금 62,440 0 0.00 0.00 13,056,694
KRW 입출금 DB하이텍 73,800 0 0 0.00 0 0.00
2025/10/22 2 소액이체인증입금 1 0 0.00 0.00 13,056,695
KRW 입출금 1 0 0 0.00 0 0.00
"""
_TEXT_2026 = """\
2026/01/02 삼성전자 250 29,725,000 4,310 0 82,782,389
KRW 장내매수 118,900 0.00 0 0 0.00
2026/01/10 0 10,000,000 0 0 92,782,389
KRW 이체입금(지급결제) 0 0.00 0 0 0.00
2026/04/15 KB금융 0 304,950 0 0 93,040,389
KRW 배당금입금 0 0.00 0 46,950 0.00
2026/04/24 나스닥 100 인베스코 ETF 50 0 33.72 0.00 0
USD 매수 269.8300 13,491.50 0.00 0 0.01
2026/07/12 0 345 0.00 0.00 93,040,734
USD 세금외화매도 1,504 0.23 0.00 0 31.21
2026/07/12 0 340 0 0 93,040,394
KRW 예탁금이용료이자세금출금 0 0.00 0 340 0.00
2026/09/07 0 50,000,000 0 0 43,040,394
KRW 이체출금 0 0.00 0 0 0.00
"""


class _Ledger(TempDBMixin):
    FLOWS = [{"date": "2026-09-13", "kind": "deposit", "amount": 13_712_346.0},
             {"date": "2026-12-01", "kind": "deposit", "amount": 136_355_875.0},
             {"date": "2026-12-01", "kind": "to_cma", "amount": 100_000_000.0},
             {"date": "2026-12-01", "kind": "deposit", "amount": 49_931_779.0}]

    def setUp(self):
        super().setUp()
        trade_db.add_cash_flows(self.FLOWS)


@pytest.mark.ui
class TestCashLedgerDialog(_Ledger, unittest.TestCase):

    def test_figures_table_and_changed(self):
        from ui.dialogs import CashLedgerDialog
        dlg = CashLedgerDialog()
        self.assertEqual(dlg._kpi.cells["principal"][0].text(), "200,000,000")
        self.assertEqual(dlg._kpi.cells["cma_principal"][0].text(), "100,000,000")
        self.assertEqual(dlg._table.rowCount(), 4)
        self.assertEqual(dlg._table.item(0, 0).text(), "2026-12-01")        # newest first
        changed = []
        dlg.changed.connect(lambda: changed.append(1))
        dlg._table.selectRow(0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            dlg._delete_selected()
        self.assertEqual((len(trade_db.load_cash_flows()), changed), (4, []))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dlg._delete_selected()
        self.assertEqual((len(trade_db.load_cash_flows()), changed), (3, [1]))


@pytest.mark.ui
class TestLedgerDividendColumns(TempDBMixin, unittest.TestCase):

    def test_no_stock_column_centered_date_and_memo_after_the_schedule(self):
        from PyQt6.QtCore import Qt
        from ui.dialogs import CashLedgerDialog, cash_ledger
        trade_db.add_cash_flows([{"date": "2026-08-28", "kind": "dividend", "amount": 268_950.0, "name": "삼성전자"}])
        trade_db.upsert_trade({"company": "삼성전자", "ticker": "005930", "market": "KOSPI", "buy_date": "2026-01-02",
                               "buy_price": 50_000.0, "qty": 850})
        with patch.object(cash_ledger.DividendScheduleThread, "start") as start:
            dlg = CashLedgerDialog()
        start.assert_called_once()
        self.assertEqual(dlg._table.columnCount(), 7)
        self.assertEqual(dlg._table.horizontalHeaderItem(6).text(), "메모")
        self.assertEqual(dlg._table.item(0, 0).textAlignment(), Qt.AlignmentFlag.AlignCenter)
        self.assertEqual(dlg._table.item(0, 1).textAlignment(), Qt.AlignmentFlag.AlignCenter)
        self.assertEqual(dlg._table.item(0, 6).text(), "삼성전자")
        dlg._on_dividend_schedule({"005930": _kept.TestDividendMemo.ROWS}, "")
        self.assertEqual(dlg._table.item(0, 6).text(), "삼성전자 · 850주 × 374원")


class TestTotalAssetCashCheck(_Ledger, unittest.TestCase):
    """The check after a KIS 조회 (docs/ui.md 8.43): Trading History hands it
    over, Total Asset runs it and keeps the rows left for later (8.66)."""

    def _tab(self):
        from ui.assets_tab import TradingRecordTab
        return TradingRecordTab()

    @staticmethod
    def _result(deposit, cma, auto):
        return {"deposit": deposit, "cma": cma, "cma_error": "", "rights": [], "schedule": {},
                "dividend_error": "", "auto": auto}

    @pytest.mark.ui
    def test_history_hands_the_check_to_total_asset(self):
        from ui.history_tab import TradingHistoryTab
        with patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None):
            history = TradingHistoryTab()
        self.addCleanup(history._settings_save_timer.stop)
        history._open_data = [{"ticker": "005930"}, {"ticker": "QQQM"}]
        history._closed_data = [{"ticker": "000660", "sell_date": "2026-01-02"},     # before KIS_START
                                {"ticker": "035420", "sell_date": "2026-10-01"}]
        sent = []
        history.cash_check_requested.connect(lambda b, t, u: sent.append((b, t, u)))
        history._start_cash_check({"deposit": 1.0}, unattended=True)
        self.assertEqual(sent, [({"deposit": 1.0}, ["005930", "035420"], True)])
        self.assertFalse(hasattr(history, "_cash_pending_btn"))

    @pytest.mark.ui
    def test_unattended_check_records_interest_and_leaves_the_rest(self):
        tab = self._tab()
        # expected deposit 99,999,9xx: 200M in - 100M to the CMA; +1,234 interest and a 5M deposit nobody recorded.
        tab._on_cash_checked(self._result(100_000_000.0 + 5_000_000, 100_006_618.0, auto=True), "")
        kinds = [f["kind"] for f in trade_db.load_cash_flows()]
        self.assertEqual(kinds.count("cma_interest"), 1)
        self.assertNotIn("deposit", kinds[4:])
        self.assertEqual([r["kind"] for r in tab._cash_pending], ["deposit"])
        self.assertFalse(tab._cash_pending_btn.isHidden())
        self.assertIn("(1)", tab._cash_pending_btn.text())

    @pytest.mark.ui
    def test_manual_check_opens_one_window_and_saves_the_ticked_rows(self):
        tab = self._tab()
        seen = []

        def fake_exec(dlg):
            seen.append([r["kind"] for r in dlg._rows])
            from PyQt6.QtCore import Qt
            dlg.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)       # leave the deposit for later
            return 1
        with patch("ui.dialogs.cash_check.CashCheckDialog.exec", fake_exec):
            tab._on_cash_checked(self._result(100_000_000.0 + 5_000_000, 100_006_618.0, auto=False), "")
        self.assertEqual(seen, [["deposit", "cma_interest"]])
        self.assertEqual(trade_db.load_cash_flows()[-1]["kind"], "cma_interest")
        self.assertEqual(len(trade_db.load_cash_flows()), 5)
        self.assertEqual([r["kind"] for r in tab._cash_pending], ["deposit"])

    @pytest.mark.ui
    def test_in_balance_clears_the_pending_rows(self):
        tab = self._tab()
        tab._set_cash_pending([{"date": "2026-12-02", "kind": "deposit", "amount": 1.0}])
        tab._on_cash_checked(self._result(100_000_000.0, 100_000_000.0, auto=False), "")
        self.assertEqual(tab._cash_pending, [])
        self.assertTrue(tab._cash_pending_btn.isHidden())


@pytest.mark.ui
class TestSplitAutoWithoutDividends(unittest.TestCase):
    """Review fable 2026-12-13 money #5: with the dividend lookup failed, a
    small stock-account gap may be a dividend and is not recorded as interest."""

    def test_interest_waits_cma_interest_does_not(self):
        from portfolio.cash_flow_calc import split_auto
        rows = [{"date": "2026-12-13", "kind": "interest", "amount": 8_000.0},
                {"date": "2026-12-13", "kind": "cma_interest", "amount": 7_209.0}]
        auto, rest = split_auto(rows, dividends_known=False)
        self.assertEqual([r["kind"] for r in auto], ["cma_interest"])
        self.assertEqual([r["kind"] for r in rest], ["interest"])
        auto, rest = split_auto(rows)
        self.assertEqual(len(auto), 2)
