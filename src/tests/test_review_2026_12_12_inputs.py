"""tests/test_review_2026_12_12_inputs.py — the code review of 2026-12-12 on
what the user types and what a reload keeps: Trading History's quotes across
`load_from_db`, the cash check's edited rows, and the trade entry dialog's
quantity, date and last confirmation. No network; temporary DB and files."""
import pytest
import datetime as dt
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

import trade_db
from portfolio.cash_flow_calc import PROPOSED_KEY, edited_proposal, proposal_ident, still_proposed
from tests.test_kis_sync import lot
from tests.test_trade_db import TempDBMixin

app = QApplication.instance() or QApplication([])


# ---1. Trading History: a reload keeps the quotes ---
@pytest.mark.ui
class TestReloadKeepsQuotes(TempDBMixin, unittest.TestCase):

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)   # no price thread
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def _priced(self, tab, **extra):
        [rec] = tab._open_data
        tab._price_req_id = 1
        tab._price_req = [(rec, rec["company"], rec["ticker"])]
        tab._on_prices_ready([{"index": 0, "curr_price": 120_000.0, **extra}], 1)
        return rec

    def _kpi(self, tab, key):
        return tab._kpi.cells[key][0].text()

    def test_valuation_stays_at_the_last_price_while_the_fetch_is_pending(self):
        trade_db.upsert_trades([lot("a", "005930", "2026-03-02", 10, 100_000.0)])
        tab = self._tab()
        tab.load_from_db()
        old = self._priced(tab, wk1=1.5, wk2=-2.0, mth1=3.0)
        self.assertEqual(self._kpi(tab, "eval_total"), "1,200,000")
        tab.load_from_db()                       # a day change, the retry, a KIS import
        [rec] = tab._open_data
        self.assertIsNot(rec, old)
        self.assertEqual((rec["curr_price"], rec["wk1"], rec["wk2"], rec["mth1"]), (120_000.0, 1.5, -2.0, 3.0))
        self.assertEqual(rec["curr_pl"], 200_000.0)
        self.assertEqual(self._kpi(tab, "eval_total"), "1,200,000")
        self.assertEqual(self._kpi(tab, "pos_pl"), "+200,000")

    def test_a_failed_fetch_after_the_reload_keeps_it_too(self):
        trade_db.upsert_trades([lot("a", "005930", "2026-03-02", 10, 100_000.0)])
        tab = self._tab()
        tab.load_from_db()
        self._priced(tab)
        tab.load_from_db()
        [rec] = tab._open_data
        tab._price_req_id = 2
        tab._price_req = [(rec, rec["company"], rec["ticker"])]
        tab._on_prices_ready([{"index": 0, "curr_price": 0.0}], 2)       # no quote
        self.assertEqual(rec["curr_price"], 120_000.0)
        self.assertEqual(self._kpi(tab, "eval_total"), "1,200,000")
        self.assertEqual(self._kpi(tab, "pos_pl"), "+200,000")

    def test_a_split_lot_keeps_its_shares_and_the_quote(self):
        trade_db.upsert_trades([lot("a", "005930", "2026-03-02", 10, 100_000.0)])
        tab = self._tab()
        tab.load_from_db()
        self._priced(tab, split=2.0)             # 20 shares now, quoted per current share
        tab.load_from_db()
        [rec] = tab._open_data
        self.assertEqual((rec["qty"], rec["curr_price"]), (20.0, 120_000.0))
        self.assertEqual(self._kpi(tab, "eval_total"), "2,400,000")

    def test_a_new_lot_starts_without_a_quote_and_a_closed_one_keeps_its_own(self):
        closed = dict(lot("c", "000660", "2026-03-02", 10, 50_000.0), sell_date="2026-03-09", sell_price=60_000.0,
                      sell_qty=10.0, sell_amount=600_000.0)
        trade_db.upsert_trades([closed])
        tab = self._tab()
        tab.load_from_db()
        tab._closed_data[0]["curr_price"] = 66_000.0
        trade_db.upsert_trades([lot("n", "005930", "2026-03-10", 1, 100.0)])
        tab.load_from_db()
        self.assertEqual(tab._open_data[0].get("curr_price", 0.0), 0.0)
        self.assertEqual(tab._closed_data[0]["curr_price"], 66_000.0)
        self.assertAlmostEqual(tab._closed_data[0]["curr_pl_pct"], 10.0)


# ---2. the cash check: an edited row is still the proposal it was ---
class TestEditedProposalIdentity(unittest.TestCase):

    ROW = {"date": "2026-12-08", "kind": "deposit", "amount": 5_000_000, "name": "", "memo": ""}

    def test_an_edit_keeps_the_proposals_identity(self):
        for change in ({"kind": "from_cma"}, {"amount": 3_000_000.0}, {"name": "Samsung"}):
            row = edited_proposal(self.ROW, change)
            self.assertEqual(proposal_ident(row), ("deposit", 5_000_000, ""))
            self.assertEqual(still_proposed([row], [dict(self.ROW, date="2026-12-12")]), [row])
            self.assertEqual({k: row[k] for k in change}, change)

    def test_date_and_memo_alone_add_no_key_and_an_edit_back_drops_it(self):
        row = edited_proposal(self.ROW, {"date": "2026-12-01", "memo": "x"})
        self.assertNotIn(PROPOSED_KEY, row)
        row = edited_proposal(edited_proposal(self.ROW, {"amount": 1.0}), {"amount": 5_000_000.0})
        self.assertNotIn(PROPOSED_KEY, row)

    def test_a_second_edit_keeps_the_first_identity(self):
        row = edited_proposal(edited_proposal(self.ROW, {"amount": 1.0}), {"kind": "other"})
        self.assertEqual(proposal_ident(row), ("deposit", 5_000_000, ""))

    @pytest.mark.ui
    def test_an_edited_row_the_ledger_explains_is_dropped(self):
        row = edited_proposal(self.ROW, {"amount": 3_000_000.0})
        self.assertEqual(still_proposed([row], []), [])
        # ... and its edited amount does not claim another proposal.
        self.assertEqual(still_proposed([row], [dict(self.ROW, amount=3_000_000)]), [])


@pytest.mark.ui
class TestCashCheckEditedRows(TempDBMixin, unittest.TestCase):

    RESULT = {"deposit": 6_000_000.0, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
              "dividend_error": "", "auto": True}

    def _tab(self):
        from ui.assets_tab import TradingRecordTab
        trade_db.add_cash_flows([{"date": "2026-11-01", "kind": "deposit", "amount": 1_000_000.0}])
        tab = TradingRecordTab()
        self.messages = []
        tab.status_message.connect(self.messages.append)
        tab._on_cash_checked(dict(self.RESULT), "")
        self.assertEqual([(r["kind"], r["amount"]) for r in tab._cash_pending], [("deposit", 5_000_000)])
        self.messages.clear()
        return tab

    def _review(self, tab, values, tick=True):
        """Open the window, change row 0 to `values` in its edit form, press 기록."""
        from ui.dialogs.cash_check import CashCheckDialog
        form = MagicMock()
        form.exec.return_value = True
        form.values.return_value = values

        def run(dlg):
            dlg._edit_row(0)
            if not tick:
                from PyQt6.QtCore import Qt
                dlg.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
            return QDialog.DialogCode.Accepted
        with patch("ui.dialogs.cash_check.CashFlowDialog", return_value=form), \
                patch.object(CashCheckDialog, "exec", run):
            tab.review_cash_pending()

    def _values(self, **change):
        return {"date": "2026-12-08", "kind": "deposit", "amount": 5_000_000.0, "name": "", "memo": "", **change}

    def _recorded(self):
        return [(f["date"], f["kind"], f["amount"], f["name"], f["memo"])
                for f in trade_db.load_cash_flows() if f["source"] == "kis_check"]

    def test_an_edited_amount_is_recorded_as_edited(self):
        tab = self._tab()
        self._review(tab, self._values(amount=3_000_000.0, memo="part"))
        self.assertEqual(self._recorded(), [("2026-12-08", "deposit", 3_000_000.0, "", "part")])
        self.assertEqual(self.messages, ["입출금: 1건 기록"])
        self.assertEqual(tab._cash_pending, [])

    def test_an_edited_kind_is_recorded_as_edited(self):
        tab = self._tab()
        self._review(tab, self._values(kind="from_cma"))
        self.assertEqual([r[1:3] for r in self._recorded()], [("from_cma", 5_000_000.0)])
        self.assertEqual(self.messages, ["입출금: 1건 기록"])

    def test_an_edited_name_is_recorded_as_edited(self):
        tab = self._tab()
        self._review(tab, self._values(kind="dividend", name="Samsung"))
        self.assertEqual([r[1:4] for r in self._recorded()], [("dividend", 5_000_000.0, "Samsung")])
        self.assertEqual(self.messages, ["입출금: 1건 기록"])

    def test_an_edited_row_left_for_later_stays_pending_as_edited(self):
        tab = self._tab()
        self._review(tab, self._values(amount=3_000_000.0), tick=False)
        self.assertEqual(self._recorded(), [])
        self.assertEqual([(r["kind"], r["amount"]) for r in tab._cash_pending], [("deposit", 3_000_000.0)])
        self.assertEqual(self.messages, [])
        self._review(tab, self._values(amount=3_000_000.0))          # the next visit records it
        self.assertEqual([r[1:3] for r in self._recorded()], [("deposit", 3_000_000.0)])

    def test_an_edited_row_the_ledger_explains_is_still_dropped(self):
        tab = self._tab()
        trade_db.add_cash_flows([{"date": "2026-12-08", "kind": "deposit", "amount": 5_000_000.0}])
        self._review(tab, self._values(amount=3_000_000.0))
        self.assertEqual(self._recorded(), [])
        self.assertEqual(self.messages, ["입출금: 1건은 장부에 이미 반영되어 기록하지 않았습니다"])
        self.assertEqual(tab._cash_pending, [])

    def test_the_identity_key_is_not_part_of_the_ledger_key(self):
        tab = self._tab()
        self._review(tab, self._values(amount=3_000_000.0))
        [flow] = [f for f in trade_db.load_cash_flows() if f["source"] == "kis_check"]
        self.assertEqual(flow["ext_key"], "kis_check:2026-12-08:deposit:3000000:")


# ---3. the trade entry dialog ---
@pytest.mark.ui
class TestTradeEntryInputs(unittest.TestCase):

    def _dlg(self, date="2026-01-05"):
        from ui.dialogs.trade_edit import TradeEntryDialog
        dlg = TradeEntryDialog()
        dlg.market_combo.setCurrentIndex(dlg.market_combo.findData("US"))
        dlg.ticker_edit.setText("QQQM")
        dlg.buy_date_edit.setText(date)
        dlg.buy_price_edit.setText("200")
        return dlg

    def _save(self, dlg, answer=QMessageBox.StandardButton.Yes):
        with patch("ui.dialogs.trade_edit.TickerValidateThread", return_value=MagicMock()) as thread_cls, \
                patch("ui.dialogs.trade_edit.QMessageBox.warning") as warn, \
                patch("ui.dialogs.trade_edit.QMessageBox.question", return_value=answer) as ask:
            dlg.on_save()
            if thread_cls.called:
                dlg._on_ticker_validated(True, "Invesco NASDAQ 100 ETF", "")
        return warn, ask

    def test_a_typed_fractional_quantity_stays_fractional(self):
        dlg = self._dlg()
        QTest.keyClicks(dlg.qty_edit, "1.5")
        self.assertEqual(dlg.qty_edit.text(), "1.5")
        self._save(dlg)
        self.assertEqual((dlg.result_data["qty"], dlg.result_data["buy_amount"]), (1.5, 300.0))

    def test_whole_quantities_keep_their_separators(self):
        dlg = self._dlg()
        QTest.keyClicks(dlg.qty_edit, "12345")
        self.assertEqual(dlg.qty_edit.text(), "12,345")
        QTest.keyClicks(dlg.qty_edit, ".25")
        self.assertEqual(dlg.qty_edit.text(), "12,345.25")

    def test_a_future_buy_date_is_rejected(self):
        tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        for date in ("2099-01-01", tomorrow):
            dlg = self._dlg(date)
            dlg.qty_edit.setText("1")
            warn, ask = self._save(dlg)
            warn.assert_called_once()
            ask.assert_not_called()
            self.assertIsNone(dlg.result_data)
            self.assertIn("미래", dlg.buy_date_edit.toolTip())

    def test_today_is_accepted(self):
        dlg = self._dlg(dt.date.today().isoformat())
        dlg.qty_edit.setText("1")
        warn, _ask = self._save(dlg)
        warn.assert_not_called()
        self.assertIsNotNone(dlg.result_data)

    def test_the_save_is_confirmed_with_the_record_on_one_line(self):
        dlg = self._dlg()
        dlg.qty_edit.setText("1.5")
        _warn, ask = self._save(dlg)
        ask.assert_called_once()
        parent, title, text = ask.call_args.args
        self.assertIs(parent, dlg)
        self.assertEqual(title, "Trading History")
        self.assertEqual(text.splitlines()[0], "Invesco NASDAQ 100 ETF (QQQM) · 수량 1.5 · 단가 200 · 금액 300")
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)

    def test_declining_keeps_the_form_open_and_saves_nothing(self):
        dlg = self._dlg()
        dlg.qty_edit.setText("1.5")
        self._save(dlg, QMessageBox.StandardButton.No)
        self.assertIsNone(dlg.result_data)
        self.assertNotEqual(dlg.result(), QDialog.DialogCode.Accepted)
        self.assertTrue(dlg.save_btn.isEnabled())
        self.assertEqual(dlg.qty_edit.text(), "1.5")


if __name__ == "__main__":
    unittest.main()
