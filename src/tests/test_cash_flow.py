"""tests/test_cash_flow.py — the Cash Flow ledger (docs/ui.md 8.39): the
re-deposit rule and the KIS check (portfolio.cash_flow_calc), the cash_flows table
(trade_db), the Kiwoom statement parser (data.kiwoom_statement) and the tab.
Synthetic data only; no network, no PDF."""
import pytest
import math
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QMessageBox

import trade_db
from data.kiwoom_statement import check_balances, ledger_entries, parse_statement_text
from tests.test_trade_db import TempDBMixin
from portfolio.cash_flow_calc import (
    check_proposals, dividend_detail, expected_dividends, ledger_memo, merge_dividends, name_tickers, reconcile, replay,
    rights_dividends, split_auto, suggest, withholding_net,
)

app = QApplication.instance() or QApplication([])


def _f(date, kind, amount, i=0, **kw):
    return dict({"id": i, "date": date, "kind": kind, "amount": amount, "source": "manual"}, **kw)


class TestReplay(unittest.TestCase):

    def test_a_deposit_pays_back_withdrawals_before_it_adds_principal(self):
        rows, t = replay([_f("2025-01-01", "deposit", 100, 1), _f("2025-02-01", "withdrawal", 30, 2),
                          _f("2025-03-01", "deposit", 50, 3)])
        self.assertEqual((t["principal"], t["withdrawal"]), (120, 0))     # 30 paid back, 20 new
        self.assertEqual(rows[-1]["redeposit"], 30)
        self.assertEqual((t["deposits"], t["withdrawals"]), (150, 30))

    def test_a_same_day_round_trip_changes_nothing(self):
        # Stored in deposit-first order; the withdrawal still goes first.
        _rows, t = replay([_f("2025-01-01", "deposit", 100, 1), _f("2025-04-14", "deposit", 10, 3),
                           _f("2025-04-14", "withdrawal", 10, 2)])
        self.assertEqual((t["principal"], t["withdrawal"]), (100, 0))

    def test_cma_moves_and_income(self):
        _rows, t = replay([_f("2026-12-01", "deposit", 200, 1), _f("2026-12-01", "to_cma", 100, 2),
                           _f("2026-12-02", "from_cma", 30, 3), _f("2026-12-02", "dividend", 5, 4),
                           _f("2026-12-02", "interest", -1, 5), _f("2026-12-03", "cma_interest", 2, 6)])
        self.assertEqual(t["cma_principal"], 70)
        self.assertEqual((t["dividend"], t["interest"], t["cma_interest"]), (5, -1, 2))
        self.assertEqual(t["principal"], 200)                             # income is not principal

    def test_broker_change_through_the_bank_nets_out(self):
        """Kiwoom -> bank -> KIS: a withdrawal and a deposit, principal unchanged."""
        _rows, t = replay([_f("2025-01-01", "deposit", 350, 1), _f("2026-09-07", "withdrawal", 500, 2),
                           _f("2026-12-01", "deposit", 200, 3)])
        self.assertEqual((t["principal"], t["withdrawal"]), (350, 300))

    def test_split_auto_keeps_only_interest(self):
        rows = suggest({"deposit_gap": 1_234, "cma_gap": 6_618}, "2026-12-02")
        auto, rest = split_auto(rows)
        self.assertEqual([r["kind"] for r in auto], ["interest", "cma_interest"])
        self.assertIn("자동 기록", auto[0]["memo"])
        self.assertEqual(rest, [])
        auto, rest = split_auto(suggest({"deposit_gap": 5_000_000, "cma_gap": 0}, "2026-12-02"))
        self.assertEqual((auto, [r["kind"] for r in rest]), ([], ["deposit"]))


class TestDividends(unittest.TestCase):
    """docs/ui.md 8.42: dividends found from the KIS schedule / rights."""
    TRADES = [{"ticker": "005930", "company": "삼성전자", "buy_date": "2026-09-20", "qty": 850.0,
               "sell_date": "", "sell_qty": 0.0},
              {"ticker": "316140", "company": "우리금융지주", "buy_date": "2026-09-20", "qty": 800.0,
               "sell_date": "2026-10-05", "sell_qty": 800.0}]
    SCHEDULE = {"005930": [{"record_date": "2026-09-30", "pay_date": "2026-11-27", "per_share": 374.0, "kind": "분기"},
                           {"record_date": "2026-12-31", "pay_date": "", "per_share": 0.0, "kind": "결산"}],
                "316140": [{"record_date": "2026-09-30", "pay_date": "2026-11-20", "per_share": 760.0, "kind": "분기"}]}

    def test_withholding_matches_real_kiwoom_dividends(self):
        # 2026-08-28 삼성전자 850 x 374, 2025-04-18 DB하이텍 60 x 1230 (actual ledger amounts).
        self.assertEqual(withholding_net(850 * 374), 268_950)
        self.assertEqual(withholding_net(60 * 1230), 62_440)

    def test_schedule_estimate(self):
        divs = expected_dividends(self.SCHEDULE, self.TRADES, [], start="2026-09-13", today="2026-12-02")
        self.assertEqual([(d["date"], d["name"], d["qty"], d["amount"]) for d in divs],
                         [("2026-11-20", "우리금융지주", 800.0, withholding_net(608_000)),
                          ("2026-11-27", "삼성전자", 850.0, 268_950)])
        # Held on 09-28 (two weekdays before the record day) even though sold later.
        recorded = [{"date": "2026-11-26", "kind": "dividend", "amount": 1.0, "name": "삼성전자"}]
        divs = expected_dividends(self.SCHEDULE, self.TRADES, recorded, start="2026-09-13", today="2026-12-02")
        self.assertEqual([d["name"] for d in divs], ["우리금융지주"])
        self.assertEqual(expected_dividends(self.SCHEDULE, self.TRADES, [], start="2026-09-13", today="2026-11-25")[0]
                         ["name"], "우리금융지주")                                 # not paid yet: left out

    def test_suggest_takes_dividends_out_of_the_gap(self):
        divs = expected_dividends(self.SCHEDULE, self.TRADES, [], start="2026-09-13", today="2026-12-02")
        gap = 608_000 + 268_950 + 1_234                                       # Woori tax-free, plus interest
        rows = suggest({"deposit_gap": gap, "cma_gap": 0}, "2026-12-02", divs)
        self.assertEqual([(r["kind"], r["amount"], r.get("name", "")) for r in rows],
                         [("dividend", 608_000, "우리금융지주"), ("dividend", 268_950, "삼성전자"),
                          ("interest", 1_234, "")])
        self.assertIn("비과세", rows[0]["memo"])
        self.assertTrue(all(r["source"] == "kis_check" for r in rows))
        # Without the dividends the same gap would have been a deposit.
        self.assertEqual(suggest({"deposit_gap": gap, "cma_gap": 0}, "2026-12-02")[0]["kind"], "deposit")

    def test_rights_rows_win_over_the_schedule(self):
        rights = rights_dividends([{"pdno": "005930", "prdt_name": "삼성전자", "cash_dfrm_dt": "20261127",
                                    "last_alct_amt": "317900", "tax_amt": "48950"},
                                   {"pdno": "005930", "cash_dfrm_dt": "", "last_alct_amt": "5"}],
                                  self.TRADES, [], start="2026-09-13", today="2026-12-02")
        self.assertEqual([(d["date"], d["amount"], d["basis"]) for d in rights], [("2026-11-27", 268_950, "rights")])
        sched = expected_dividends(self.SCHEDULE, self.TRADES, [], start="2026-09-13", today="2026-12-02")
        merged = merge_dividends(rights, sched)
        self.assertEqual([(d["name"], d["basis"]) for d in merged],
                         [("우리금융지주", "schedule"), ("삼성전자", "rights")])


class TestReconcile(unittest.TestCase):
    FLOWS = [_f("2026-09-07", "withdrawal", 999, 1, source="kiwoom"),    # Kiwoom rows never count
             _f("2026-09-13", "deposit", 13_712_346, 2), _f("2026-12-01", "deposit", 136_355_875, 3),
             _f("2026-12-01", "to_cma", 100_000_000, 4), _f("2026-12-01", "deposit", 49_931_779, 5)]
    TRADES = [{"buy_date": "2026-12-02", "buy_amount": 7_671_000.0, "sell_date": "", "sell_amount": 0.0},
              {"buy_date": "2026-12-02", "buy_amount": 7_891_020.0, "sell_date": "", "sell_amount": 0.0},
              {"buy_date": "2026-12-02", "buy_amount": 6_920_470.0, "sell_date": "", "sell_amount": 0.0},
              {"buy_date": "2025-05-01", "buy_amount": 5.0, "sell_date": "2025-06-01", "sell_amount": 9.0}]

    def test_the_real_2026_12_02_state_matches(self):
        """User's figures of 2026-12-02: KIS deposit 77,517,510, CMA 100,006,618."""
        r = reconcile(self.FLOWS, self.TRADES, deposit=77_517_510.0, cma=100_006_618.0)
        self.assertEqual(r["deposit_gap"], 0)
        self.assertEqual(r["cma_gap"], 6_618)
        self.assertEqual(suggest(r, "2026-12-02"),
                         [{"date": "2026-12-02", "kind": "cma_interest", "amount": 6_618, "source": "kis_check",
                           "memo": "KIS 대조로 찾은 차이"}])

    def test_a_sell_and_an_unrecorded_deposit(self):
        trades = self.TRADES + [{"buy_date": "2026-12-02", "buy_amount": 0.0,
                                 "sell_date": "2026-12-03", "sell_amount": 1_000_000.0}]
        r = reconcile(self.FLOWS, trades, deposit=77_517_510.0 + 1_000_000 + 30_000_000, cma=math.nan)
        self.assertEqual(r["deposit_gap"], 30_000_000)
        self.assertIsNone(r["cma_gap"])
        self.assertEqual([(s["kind"], s["amount"]) for s in suggest(r, "2026-12-05")], [("deposit", 30_000_000)])

    def test_gap_kinds(self):
        self.assertEqual([(s["kind"], s["amount"]) for s in suggest({"deposit_gap": 2_000}, "d")], [("interest", 2_000)])
        self.assertEqual([(s["kind"], s["amount"]) for s in suggest({"deposit_gap": -50_000}, "d")],
                         [("withdrawal", 50_000)])
        self.assertEqual([s["kind"] for s in suggest({"cma_gap": 5_000_000}, "d")], ["deposit", "to_cma"])
        self.assertEqual([s["kind"] for s in suggest({"cma_gap": -5_000_000}, "d")], ["from_cma", "withdrawal"])
        self.assertEqual(suggest({"deposit_gap": 0, "cma_gap": None}, "d"), [])


class TestCashFlowTable(TempDBMixin, unittest.TestCase):

    def test_add_skips_a_known_key_and_checks_every_row_first(self):
        rows = [{"date": "2025-01-01", "kind": "deposit", "amount": 10.0, "ext_key": "k1"},
                {"date": "2025-01-02", "kind": "dividend", "amount": -1.0, "name": "A"}]
        self.assertEqual(trade_db.add_cash_flows(rows), 2)
        self.assertEqual(trade_db.add_cash_flows(rows[:1]), 0)               # same ext_key
        with self.assertRaises(ValueError):                                  # a withdrawal is positive
            trade_db.add_cash_flows([{"date": "2025-01-03", "kind": "deposit", "amount": 1.0},
                                     {"date": "2025-01-03", "kind": "withdrawal", "amount": -1.0}])
        for bad in ({"date": "2025-13-01", "kind": "deposit", "amount": 1.0},
                    {"date": "2025-01-01", "kind": "gift", "amount": 1.0},
                    {"date": "2025-01-01", "kind": "deposit", "amount": 0.0}):
            with self.assertRaises(ValueError):
                trade_db.add_cash_flows([bad])
        flows = trade_db.load_cash_flows()
        self.assertEqual([(f["kind"], f["amount"], f["source"]) for f in flows],
                         [("deposit", 10.0, "manual"), ("dividend", -1.0, "manual")])

    def test_update_and_delete(self):
        trade_db.add_cash_flows([{"date": "2025-01-01", "kind": "deposit", "amount": 10.0, "source": "kiwoom",
                                  "ext_key": "k"}])
        fid = trade_db.load_cash_flows()[0]["id"]
        trade_db.update_cash_flow(fid, {"date": "2025-01-05", "kind": "withdrawal", "amount": 3.0, "memo": "m"})
        f = trade_db.load_cash_flows()[0]
        self.assertEqual((f["date"], f["kind"], f["amount"], f["memo"], f["source"], f["ext_key"]),
                         ("2025-01-05", "withdrawal", 3.0, "m", "kiwoom", "k"))
        self.assertTrue(trade_db.delete_cash_flow(fid))
        self.assertEqual(trade_db.load_cash_flows(), [])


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


class TestKiwoomStatement(unittest.TestCase):

    def test_2025_layout(self):
        recs = parse_statement_text(_TEXT_2025, "a")
        self.assertEqual(check_balances(recs), [])
        self.assertEqual([(e["date"], e["kind"], e["amount"], e["name"]) for e in ledger_entries(recs)],
                         [("2025-02-24", "deposit", 20_000_000, ""), ("2025-03-10", "withdrawal", 5_000_000, ""),
                          ("2025-04-18", "dividend", 62_440, "DB하이텍"), ("2025-10-22", "other", 1, "")])
        self.assertEqual(ledger_entries(recs)[0]["ext_key"], "kiwoom:a:2025-02-24:1")

    def test_2026_layout_net_of_tax_and_usd_rows_followed(self):
        recs = parse_statement_text(_TEXT_2026, "b")
        self.assertEqual(check_balances(recs), [])                         # the USD tax row kept the chain
        self.assertEqual([(e["kind"], e["amount"], e["name"]) for e in ledger_entries(recs)],
                         [("deposit", 10_000_000, ""), ("dividend", 258_000, "KB금융"),
                          ("interest", -340, ""), ("withdrawal", 50_000_000, "")])

    def test_a_misread_amount_is_caught(self):
        recs = parse_statement_text(_TEXT_2025.replace("62,440 0 0.00", "62,400 0 0.00"), "a")
        self.assertEqual([r["date"] for r in check_balances(recs)], ["2025-04-18"])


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


class TestDividendMemo(unittest.TestCase):
    """docs/ui.md 8.50: the ledger's memo names the stock, and a dividend's
    shares x dividend per share from the KIS schedule."""

    ROWS = [{"record_date": "2026-06-30", "pay_date": "2026-08-28", "per_share": 374.0},
            {"record_date": "2026-03-31", "pay_date": "2026-05-29", "per_share": 372.0}]

    def test_quantity_reproduces_the_amount_after_withholding(self):
        flow = {"date": "2026-08-27", "kind": "dividend", "amount": 268_950.0, "name": "삼성전자"}
        self.assertEqual(dividend_detail(flow, self.ROWS, [], "005930"), {"qty": 850.0, "per_share": 374.0})

    def test_tax_free_amount_and_no_schedule_match(self):
        free = {"date": "2026-05-29", "kind": "dividend", "amount": 372.0 * 800, "name": "X"}
        self.assertEqual(dividend_detail(free, self.ROWS, [], "X")["qty"], 800.0)
        far = {"date": "2026-07-15", "kind": "dividend", "amount": 1000.0, "name": "X"}
        self.assertIsNone(dividend_detail(far, self.ROWS, [], "X"))

    def test_falls_back_to_shares_held_before_the_record_day(self):
        trades = [{"ticker": "005930", "buy_date": "2026-01-02", "qty": 10}]
        flow = {"date": "2026-08-28", "kind": "dividend", "amount": 1.0, "name": "삼성전자"}
        self.assertEqual(dividend_detail(flow, self.ROWS, trades, "005930"), {"qty": 10.0, "per_share": 374.0})

    def test_memo_text(self):
        detail = {"qty": 850.0, "per_share": 374.0}
        self.assertEqual(ledger_memo({"kind": "dividend", "name": "삼성전자", "memo": "분기"}, detail),
                         "삼성전자 · 850주 × 374원 · 분기")
        self.assertEqual(ledger_memo({"kind": "dividend", "name": "삼성전자"}), "삼성전자")
        kis = {"kind": "dividend", "name": "삼성전자", "memo": "배당일정 추정: 850주 × 374원 − 원천징수 15.4%"}
        self.assertEqual(ledger_memo(kis, detail), "삼성전자 · " + kis["memo"])     # not repeated
        self.assertEqual(ledger_memo({"kind": "deposit", "redeposit": 5000.0, "memo": "m"}), "재입금 5,000 · m")
        self.assertEqual(name_tickers([{"company": "삼성전자", "ticker": "005930"}, {"company": "", "ticker": "1"}]),
                         {"삼성전자": "005930"})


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
        dlg._on_dividend_schedule({"005930": TestDividendMemo.ROWS}, "")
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

    def test_check_proposals_puts_the_dividend_first(self):
        trades = [{"ticker": "005930", "company": "삼성전자", "buy_date": "2026-09-20", "qty": 850.0,
                   "sell_date": "", "sell_qty": 0.0, "buy_amount": 0.0}]
        result = self._result(100_000_000.0 + 268_950, 100_000_000.0, auto=False)
        result["schedule"] = {"005930": [{"record_date": "2026-09-30", "pay_date": "2026-11-27",
                                          "per_share": 374.0}]}
        _check, rows = check_proposals(result, trade_db.load_cash_flows(), trades, "2026-12-02")
        self.assertEqual([(r["kind"], r["amount"], r.get("name")) for r in rows],
                         [("dividend", 268_950, "삼성전자")])


class TestCumDividendDay(unittest.TestCase):
    """Review fable 2026-12-13 money #4: a record date that is no session (Dec 31,
    a weekend) moves to the last session first, then two sessions back (T+2)."""

    def test_record_dates(self):
        from portfolio.cash_flow_calc import cum_dividend_day
        self.assertEqual(cum_dividend_day("2024-12-31"), "2024-12-26")   # Tue, KRX shut -> Mon 30 -> Thu 26
        self.assertEqual(cum_dividend_day("2024-06-30"), "2024-06-26")   # Sun -> Fri 28 -> Wed 26
        self.assertEqual(cum_dividend_day("2025-03-31"), "2025-03-27")   # a Monday session: Thu before
        self.assertEqual(cum_dividend_day("2025-06-30"), "2025-06-26")

    def test_a_lot_bought_on_the_ex_date_gets_no_estimate(self):
        from portfolio.cash_flow_calc import expected_dividends
        schedule = {"005930": [{"record_date": "2024-12-31", "pay_date": "2025-04-18", "per_share": 363.0}]}
        ex_day_buy = [{"ticker": "005930", "company": "삼성전자", "buy_date": "2024-12-27", "qty": 100.0}]
        cum_day_sale = [{"ticker": "005930", "company": "삼성전자", "buy_date": "2024-01-02", "qty": 100.0,
                         "sell_date": "2024-12-27", "sell_qty": 100.0}]
        args = dict(start="2025-01-01", today="2025-12-31")
        self.assertEqual(expected_dividends(schedule, ex_day_buy, [], **args), [])
        self.assertEqual([d["qty"] for d in expected_dividends(schedule, cum_day_sale, [], **args)], [100.0])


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
