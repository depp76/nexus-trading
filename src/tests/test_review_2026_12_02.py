"""tests/test_review_2026_12_02.py — the fixes from the 2026-12-02 Codex / Gemini reviews
(code review/codex.md, gemini.md): the KIS cash check (an unreadable deposit, negative gaps,
future-dated rows), the P/L breakdown's years and future sales, the USD principal and the
weekly TWR at their edges, the ledger window on a failing DB, thread interruption, the account
number in KIS error messages and the small guards in data/. Synthetic data, no network."""
import pytest
import datetime as dt
import json
import logging
import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import requests
from PyQt6.QtWidgets import QApplication, QMessageBox

import trade_db
from tests.test_trade_db import TempDBMixin
from portfolio import assets_calc
from portfolio.cash_flow_calc import check_proposals, check_summary, reconcile, split_auto, suggest

app = QApplication.instance() or QApplication([])
NAN = float("nan")


def _f(date, kind, amount, i=0):
    return {"id": i, "date": date, "kind": kind, "amount": amount, "source": "manual"}


class _HistoryTab(TempDBMixin):
    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab


class TestCashCheck(unittest.TestCase):

    def test_summary_with_an_unreadable_deposit(self):
        result = {"deposit": NAN, "cma": 100.0}
        text = check_summary(result, reconcile([], [], deposit=NAN, cma=100.0))
        self.assertIn("예수금을 읽지 못했습니다", text)
        self.assertIn("CMA 잔고 100", text)

    def test_negative_gaps_are_never_recorded_unasked(self):
        rows = suggest({"deposit_gap": -5_000, "cma_gap": -500_000}, "2026-12-02")
        auto, rest = split_auto(rows)
        self.assertEqual(auto, [])
        # Money that left the CMA is a withdrawal whatever its size, not negative interest.
        self.assertEqual([(r["kind"], r["amount"]) for r in rest],
                         [("interest", -5_000), ("from_cma", 500_000), ("withdrawal", 500_000)])

    def test_small_positive_gaps_are_still_interest(self):
        auto, rest = split_auto(suggest({"deposit_gap": 1_234, "cma_gap": 6_618}, "2026-12-02"))
        self.assertEqual([(r["kind"], r["amount"]) for r in auto], [("interest", 1_234), ("cma_interest", 6_618)])
        self.assertEqual(rest, [])

    def test_rows_dated_after_today_are_not_in_the_balances_yet(self):
        flows = [_f("2026-12-01", "deposit", 1_000, 1), _f("2027-01-05", "deposit", 5_000, 2),
                 _f("2027-01-05", "to_cma", 700, 3)]
        trades = [{"buy_date": "2026-12-01", "buy_amount": 400.0, "sell_date": "2027-01-06", "sell_amount": 900.0},
                  {"buy_date": "2027-01-07", "buy_amount": 300.0}]
        r = reconcile(flows, trades, deposit=600.0, cma=0.0, today="2026-12-02")
        self.assertEqual((r["deposit_gap"], r["cma_gap"]), (0, 0))
        result = {"deposit": 600.0, "cma": 0.0, "rights": [], "schedule": {}}
        check, proposals = check_proposals(result, flows, trades, "2026-12-02")
        self.assertEqual(proposals, [])
        # Without a day the whole ledger counts, as before.
        self.assertEqual(reconcile(flows, trades, deposit=600.0, cma=0.0)["deposit_gap"], 600 - (6_000 - 700 - 700 + 900))


@pytest.mark.ui
class TestCashCheckInTheTab(TempDBMixin, unittest.TestCase):
    """The cash check runs on Total Asset since 2026-12-04 (docs/ui.md 8.66)."""

    def _tab(self):
        from ui.assets_tab import TradingRecordTab
        return TradingRecordTab()

    def test_an_unreadable_deposit_still_checks_the_cma(self):
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 1_000.0},
                                 {"date": "2026-12-01", "kind": "to_cma", "amount": 1_000.0}])
        tab = self._tab()
        tab._on_cash_checked({"deposit": NAN, "cma": 1_050.0, "cma_error": "", "rights": [], "schedule": {},
                              "dividend_error": "", "auto": True}, "")
        self.assertIn("읽지 못했습니다", tab._cash_summary)
        self.assertEqual([(f["kind"], f["amount"]) for f in trade_db.load_cash_flows()][2:], [("cma_interest", 50.0)])

    def test_a_negative_cma_gap_waits_for_the_user(self):
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 900_000.0},
                                 {"date": "2026-12-01", "kind": "to_cma", "amount": 900_000.0}])
        tab = self._tab()
        tab._on_cash_checked({"deposit": 0.0, "cma": 400_000.0, "cma_error": "", "rights": [], "schedule": {},
                              "dividend_error": "", "auto": True}, "")
        self.assertEqual(len(trade_db.load_cash_flows()), 2)                       # nothing recorded
        self.assertEqual([r["kind"] for r in tab._cash_pending], ["from_cma", "withdrawal"])

    def test_pending_rows_survive_a_language_switch(self):
        tab = self._tab()
        tab._cash_summary = "summary"
        tab._set_cash_pending([{"date": "2026-12-02", "kind": "deposit", "amount": 5.0}])
        state = tab.export_state()
        other = self._tab()
        other.import_state(state)
        self.assertEqual(other._cash_pending, [{"date": "2026-12-02", "kind": "deposit", "amount": 5.0}])
        self.assertEqual(other._cash_summary, "summary")
        self.assertFalse(other._cash_pending_btn.isHidden())
        self.assertIn("(1)", other._cash_pending_btn.text())


class TestCashFlowRows(TempDBMixin, unittest.TestCase):

    @pytest.mark.ui
    def test_a_basic_iso_date_is_stored_extended(self):
        trade_db.add_cash_flows([{"date": "20260105", "kind": "deposit", "amount": 10.0}])
        row = trade_db.load_cash_flows()[0]
        self.assertEqual(row["date"], "2026-01-05")
        trade_db.update_cash_flow(row["id"], {"date": "20260106", "kind": "deposit", "amount": 10.0})
        self.assertEqual(trade_db.load_cash_flows()[0]["date"], "2026-01-06")

    def test_an_amount_that_is_no_number_is_a_value_error(self):
        for amount in (None, "abc", [1]):
            with self.assertRaises(ValueError):
                trade_db.add_cash_flows([{"date": "2026-01-05", "kind": "deposit", "amount": amount}])
        self.assertEqual(trade_db.load_cash_flows(), [])


@pytest.mark.ui
class TestCashLedgerDbErrors(TempDBMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        trade_db.add_cash_flows([{"date": "2026-12-01", "kind": "deposit", "amount": 100.0}])
        from ui.dialogs import CashLedgerDialog
        self.dlg = CashLedgerDialog()
        self.locked = sqlite3.OperationalError("database is locked")

    def test_delete_save_and_load_warn_instead_of_raising(self):
        dlg = self.dlg
        dlg._table.selectRow(0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "delete_cash_flows", side_effect=self.locked):
            dlg._delete_selected()
        self.assertEqual(warn.call_count, 1)
        self.assertIn("locked", warn.call_args[0][2])
        self.assertEqual(dlg._table.rowCount(), 1)
        with patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "add_cash_flows", side_effect=self.locked):
            self.assertFalse(dlg._save_new([{"date": "2026-12-02", "kind": "deposit", "amount": 1.0}]))
        self.assertEqual(warn.call_count, 1)
        with patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "load_cash_flows", side_effect=self.locked):
            dlg.load()
        self.assertEqual(warn.call_count, 1)
        self.assertEqual(dlg._table.rowCount(), 1)                 # what it showed stays

    def test_edit_warns_instead_of_raising(self):
        from ui.dialogs import cash_ledger
        fake = MagicMock()
        fake.exec.return_value = True
        fake.values.return_value = {"date": "2026-12-01", "kind": "deposit", "amount": 5.0}
        with patch.object(cash_ledger, "CashFlowDialog", return_value=fake), \
                patch.object(QMessageBox, "warning") as warn, \
                patch.object(trade_db, "update_cash_flow", side_effect=self.locked):
            self.dlg._edit_row(0)
        self.assertEqual(warn.call_count, 1)


# ---the Total Assets maths ---
def _build(flows, trades, prices, today, fx=None, kospi=None):
    return assets_calc.build({"flows": flows, "trades": trades, "prices": prices, "kospi": kospi or {},
                              "fx": fx or {}}, today)


_LOT = {"ticker": "A", "company": "A Co", "market": "KOSPI", "buy_date": "2024-06-03", "qty": 1,
        "buy_price": 100.0, "buy_amount": 100.0}
_PRICES = {"A": {"2024-06-03": 100.0, "2024-12-30": 110.0, "2025-12-30": 105.0, "2026-12-02": 120.0}}


_MONTHS = [f"{y}-{m:02d}" for y in (2025, 2026) for m in range(1, 13)]      # 2025-01 .. 2026-12


class TestBreakdownYears(unittest.TestCase):
    """The review's cases, in the monthly shape the breakdown took on
    2026-12-02 (user direction: one row per month from 2025-01, what came
    before in one leading row). Each still checks what it checked per year."""

    def _check_total(self, r):
        last = r["daily"][-1]
        b = r["breakdown"]
        self.assertAlmostEqual(b["total"]["sum"], last["total"] - last["principal"])
        for k in (*assets_calc.PL_PARTS, "sum"):                   # the rows are the total, part by part
            self.assertAlmostEqual(sum(m[k] for m in b["months"]), b["total"][k], msg=k)

    @staticmethod
    def _by_year(b, key):
        out = {}
        for m in b["months"]:
            year = "2024" if m["month"] == assets_calc.PL_BEFORE else m["month"][:4]
            out[year] = out.get(year, 0.0) + m[key]
        return out

    def test_a_lot_held_over_years_without_a_sale_or_income(self):
        r = _build([_f("2024-06-01", "deposit", 100.0, 1)], [_LOT], _PRICES, "2026-12-02")
        b = r["breakdown"]
        self.assertEqual([m["month"] for m in b["months"]], [assets_calc.PL_BEFORE, *_MONTHS])
        # 110 at the end of 2024, 105 from 2025-12-30, 120 on 2026-12-02: each change in its own month.
        self.assertEqual({m["month"]: m["unrealized"] for m in b["months"] if m["unrealized"]},
                         {assets_calc.PL_BEFORE: 10.0, "2025-12": -5.0, "2026-12": 15.0})
        self.assertEqual(self._by_year(b, "unrealized"), {"2024": 10.0, "2025": -5.0, "2026": 15.0})
        self.assertEqual((b["total"]["unrealized"], b["total"]["sum"]), (20.0, 20.0))
        self._check_total(r)

    def test_months_between_events_get_their_own_row(self):
        flows = [_f("2024-06-01", "deposit", 100.0, 1), _f("2024-07-01", "dividend", 3.0, 2)]
        r = _build(flows, [_LOT], _PRICES, "2026-12-02")
        months = r["breakdown"]["months"]
        self.assertEqual([m["month"] for m in months], [assets_calc.PL_BEFORE, *_MONTHS])
        self.assertEqual(months[0]["sum"], 13.0)                    # 2024: +10 unrealized, 3 of dividend
        self.assertEqual(months[0]["dividend"], 3.0)
        self._check_total(r)

    def test_a_sale_dated_after_today_has_not_happened(self):
        lot = dict(_LOT, sell_date="2027-01-05", sell_qty=1, sell_price=160.0, sell_amount=160.0)
        r = _build([_f("2024-06-01", "deposit", 100.0, 1)], [lot], _PRICES, "2026-12-02")
        b = r["breakdown"]
        self.assertEqual((b["total"]["realized"], b["total"]["unrealized"], b["total"]["sum"]), (0.0, 20.0, 20.0))
        self.assertEqual([m["month"] for m in b["months"]], [assets_calc.PL_BEFORE, *_MONTHS])   # no 2027-01 row
        self.assertTrue(all(m["realized"] == 0.0 for m in b["months"]))
        self.assertEqual((b["stocks"][0]["realized"], b["stocks"][0]["unrealized"]), (0.0, 20.0))
        self._check_total(r)

    def test_a_sale_by_today_is_realized_in_its_month(self):
        lot = dict(_LOT, sell_date="2025-03-03", sell_qty=1, sell_price=130.0, sell_amount=130.0)
        prices = {"A": dict(_PRICES["A"], **{"2025-03-03": 130.0})}
        r = _build([_f("2024-06-01", "deposit", 100.0, 1)], [lot], prices, "2026-12-02")
        months = {m["month"]: m for m in r["breakdown"]["months"]}
        self.assertEqual((months[assets_calc.PL_BEFORE]["unrealized"], months["2025-03"]["realized"],
                          months["2025-03"]["unrealized"]), (10.0, 30.0, -10.0))
        self.assertEqual(months["2025-03"]["sum"], 20.0)
        for month in _MONTHS:
            if month != "2025-03":
                self.assertEqual(months[month]["sum"], 0.0, month)
        self.assertEqual(self._by_year(r["breakdown"], "sum")["2026"], 0.0)
        self._check_total(r)

    def test_a_sale_before_the_first_month_goes_to_the_leading_row(self):
        lot = dict(_LOT, sell_date="2024-12-30", sell_qty=1, sell_price=110.0, sell_amount=110.0)
        flows = [_f("2024-06-01", "deposit", 100.0, 1), _f("2025-02-14", "interest", 2.0, 2)]
        r = _build(flows, [lot], _PRICES, "2026-12-02")
        months = {m["month"]: m for m in r["breakdown"]["months"]}
        self.assertEqual((months[assets_calc.PL_BEFORE]["realized"], months[assets_calc.PL_BEFORE]["unrealized"]),
                         (10.0, 0.0))
        # Deposit interest builds up from the ledger's first day (2024-06-01) to its
        # paying day: 214 of its 259 days before 2025, 31 in January, 14 in February (docs/ui.md 8.61).
        self.assertAlmostEqual(months[assets_calc.PL_BEFORE]["interest"], 2.0 * 214 / 259)
        self.assertAlmostEqual(months["2025-01"]["interest"], 2.0 * 31 / 259)
        self.assertAlmostEqual(months["2025-02"]["interest"], 2.0 * 14 / 259)
        self.assertEqual(r["breakdown"]["total"]["sum"], 12.0)
        self._check_total(r)

    def test_records_from_the_first_month_on_have_no_leading_row(self):
        lot = dict(_LOT, buy_date="2025-01-02")
        prices = {"A": {"2025-01-02": 100.0, "2025-01-31": 104.0, "2025-02-28": 101.0, "2026-12-02": 120.0}}
        r = _build([_f("2025-01-02", "deposit", 100.0, 1)], [lot], prices, "2026-12-02")
        months = r["breakdown"]["months"]
        self.assertEqual([m["month"] for m in months], _MONTHS)
        self.assertEqual([m["unrealized"] for m in months[:3]], [4.0, -3.0, 0.0])     # month-end to month-end
        self.assertEqual(months[-1]["unrealized"], 19.0)                              # 101 -> 120 by today
        self._check_total(r)

    def test_today_before_the_first_month_is_one_leading_row(self):
        r = _build([_f("2024-06-01", "deposit", 100.0, 1)], [_LOT], _PRICES, "2024-12-30")
        months = r["breakdown"]["months"]
        self.assertEqual([(m["month"], m["unrealized"]) for m in months], [(assets_calc.PL_BEFORE, 10.0)])
        self._check_total(r)

    def test_nothing_recorded_gives_no_months(self):
        self.assertEqual(_build([], [], {}, "2026-12-02")["breakdown"]["months"], [])


class TestUsdPrincipalAndWeeklyRate(unittest.TestCase):

    def test_principal_of_a_day_without_a_rate_is_added_at_the_next_rate(self):
        r = _build([_f("2026-01-05", "deposit", 1_400.0, 1)], [], {}, "2026-01-06", fx={"2026-01-06": 1_400.0})
        s = r["summary"]
        self.assertAlmostEqual(s["principal_usd"], 1.0)
        self.assertAlmostEqual(s["total_pl_usd"], 0.0)                 # was +1 dollar of "profit"
        self.assertEqual(r["daily"][0]["principal_usd"], 0.0)          # nothing to convert it with yet

    def test_each_deposit_still_takes_its_own_days_rate(self):
        flows = [_f("2026-01-05", "deposit", 1_000.0, 1), _f("2026-01-06", "deposit", 2_000.0, 2)]
        r = _build(flows, [], {}, "2026-01-06", fx={"2026-01-05": 1_000.0, "2026-01-06": 2_000.0})
        self.assertAlmostEqual(r["summary"]["principal_usd"], 2.0)

    def test_a_week_after_a_total_loss_has_no_weekly_rate(self):
        flows = [_f("2026-11-02", "deposit", 1_000.0, 1), _f("2026-11-04", "other", -1_000.0, 2)]
        kospi = {"2026-11-02": 1.0, "2026-11-10": 1.0, "2026-12-02": 1.0}
        r = _build(flows, [], {}, "2026-12-02", kospi=kospi, fx={"2026-11-01": 1_000.0})
        weekly = r["weekly"]
        self.assertGreater(len(weekly), 1)
        # Since 2026-12-12 (user decision, docs/ui.md 8.143) a day that ends at
        # 0 is not chained -- the growth never reaches 0 through build -- so the
        # week keeps its TWR and the weeks after it have a rate. (Was: -100%,
        # then no weekly rate.)
        self.assertEqual(weekly[0]["twr"], 0.0)
        self.assertTrue(all(w["week_twr"] == 0.0 and w["week_twr_usd"] == 0.0 for w in weekly[1:]))
        # weekly_rows itself still gives no weekly rate after a growth of 0.
        from portfolio.assets_calc import Series, weekly_rows
        lost = [dict(d, twr=-1.0, twr_usd=-1.0) for d in r["daily"]]
        rows = weekly_rows(lost, Series(kospi))
        self.assertTrue(all(w["week_twr"] is None and w["week_twr_usd"] is None for w in rows[1:]))

    @pytest.mark.ui
    def test_the_tab_shows_that_week_and_clears_its_kpis_for_an_empty_result(self):
        from ui.assets_tab import COL, TradingRecordTab
        flows = [_f("2026-11-02", "deposit", 1_000.0, 1), _f("2026-11-04", "other", -1_000.0, 2)]
        kospi = {"2026-11-02": 1.0, "2026-11-10": 1.0, "2026-12-02": 1.0}
        from ui.dashboard_tab import DashboardTab
        tab = TradingRecordTab()
        dash = DashboardTab()                                        # the KPIs are the Dashboard's (8.77)
        tab.result_ready.connect(dash.set_asset_result)
        result = _build(flows, [], {}, "2026-12-02", kospi=kospi)
        # A week without a weekly rate (a growth of 0 before it; chain_twr gives
        # none since 2026-12-12, so the rows are given one here).
        for row in result["table"]:
            row["week_twr"] = None
        tab.show_result(result)
        self.assertEqual(tab._table.item(0, COL["week_twr"]).text(), "-")
        self.assertEqual(dash.kpi_cells["principal"][0].text(), "1,000")
        tab.show_result(_build([], [], {}, "2026-12-02"))           # the last rows were deleted
        for key in ("stock_account", "stock_pl", "cma", "cma_interest", "withdrawal", "principal", "total_pl", "twr",
                    "twr_annual", "twr_ytd", "mwr_annual", "mwr_ytd", "kospi_ytd"):
            self.assertEqual(dash.kpi_cells[key][0].text(), "-", key)


# ---threads ---
class TestCancelThread(unittest.TestCase):

    def test_a_running_worker_sees_the_interruption_request(self):
        # Qt records the request only on a running thread, so the worker runs:
        # its loop is the one KisCashThread and AssetTrendThread have.
        from PyQt6.QtCore import QThread
        from ui.thread_owner import cancel_thread

        class Loop(QThread):
            stopped = False

            def run(self):
                for _ in range(3000):                              # 30 s at most
                    if self.isInterruptionRequested():
                        self.stopped = True
                        return
                    self.msleep(10)

        thread = Loop()
        thread.start()
        try:
            deadline = time.time() + 5
            while not thread.isRunning() and time.time() < deadline:
                time.sleep(0.01)
            cancel_thread(thread)
            self.assertTrue(thread.wait(5000))
        finally:
            thread.requestInterruption()
            thread.wait(5000)
        self.assertTrue(thread.stopped)
        cancel_thread(object())                                     # not a thread: still a no-op

    def test_the_two_fetch_loops_check_the_request(self):
        import inspect
        from services import account
        from threads.account_threads import AssetTrendThread, KisCashThread
        # The loops are services.account's since 2026-12-17: each asks its caller's
        # stop check, which the threads answer with isInterruptionRequested.
        for fn in (AssetTrendThread._stopped, KisCashThread.run):
            self.assertIn("isInterruptionRequested", inspect.getsource(fn), fn.__qualname__)
        self.assertIn("if self._stopped():", inspect.getsource(AssetTrendThread._run))
        self.assertIn("should_stop()", inspect.getsource(account.fetch_kis_cash))


# ---KIS ---
class TestKisBoundary(unittest.TestCase):
    CANO = "87654321"

    def _get(self, **kw):
        from data.collectors import kis
        with patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"}), \
                patch.object(kis._KIS_SESSION, "get", **kw):
            return kis._kis_get("/uapi/x", "TR", {"CANO": self.CANO, "ACNT_PRDT_CD": "01"}, timeout=1)

    def test_http_error_message_has_no_account_number(self):
        resp = requests.Response()
        resp.status_code = 503
        resp.reason = "Service Unavailable"
        resp.url = f"https://host:9443/uapi/x?CANO={self.CANO}&ACNT_PRDT_CD=01"
        resp._content = b"{}"
        r = self._get(return_value=resp)
        with self.assertRaises(requests.HTTPError) as ctx:
            r.raise_for_status()
        self.assertNotIn(self.CANO, str(ctx.exception))
        self.assertIn("/uapi/x", str(ctx.exception))

    def test_transport_error_message_has_no_account_number(self):
        boom = requests.ConnectionError(
            f"HTTPSConnectionPool(host='h', port=9443): Max retries exceeded with url: /uapi/x?CANO={self.CANO}"
            "&ACNT_PRDT_CD=01 (Caused by NewConnectionError('refused'))")
        with self.assertRaises(requests.ConnectionError) as ctx:
            self._get(side_effect=boom)
        self.assertNotIn(self.CANO, str(ctx.exception))
        self.assertIn("/uapi/x", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)          # a traceback does not print the original
        plain = requests.Timeout("read timed out")
        with self.assertRaises(requests.Timeout) as ctx:
            self._get(side_effect=plain)
        self.assertIs(ctx.exception, plain)                          # nothing to cut: raised as it is

    def test_the_account_thread_logs_and_reports_no_account_number(self):
        from data.collectors import kis
        from threads.account_threads import KisCashThread
        resp = requests.Response()
        resp.status_code = 503
        resp.url = f"https://host:9443/uapi/x?CANO={self.CANO}&ACNT_PRDT_CD=01"
        resp._content = b"{}"
        got = []
        thread = KisCashThread()
        thread.finished.connect(lambda result, err: got.append(err))
        with patch.object(kis, "_get_kis_account", return_value=(self.CANO, "01")), \
                patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"}), \
                patch.object(kis._KIS_SESSION, "get", return_value=resp), \
                self.assertLogs("services.account", level=logging.WARNING) as logs:
            thread.run()
        self.assertTrue(got and "503" in got[0])
        self.assertNotIn(self.CANO, got[0])
        text = "\n".join(logs.output + [logging.Formatter().formatException(r.exc_info)
                                        for r in logs.records if r.exc_info])
        # An HTTP failure is one line since 2026-12-03 (user direction: the
        # messages were too long): status and endpoint, no traceback.
        self.assertIn("KIS deposit fetch failed: KIS 503 x", text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn(self.CANO, text)

    def test_investor_trend_with_a_null_output_is_an_error(self):
        # Since 8.103 KIS is the fallback (data.flows.fetch_investor_trend): its
        # unusable reply raises, and the caller ends with what Naver gave.
        from data import flows
        from data.collectors import kis
        reply = MagicMock()
        for output in (None, {"not": "a list"}):
            reply.json.return_value = {"rt_cd": "0", "output": output}
            with patch.object(kis, "_kis_get", return_value=reply):
                with self.assertRaises(ValueError):
                    kis.fetch_kis_investor_trend("005930")
                with patch.object(flows, "_fetch_investor_trend_naver", return_value=[]):
                    self.assertEqual(flows.fetch_investor_trend("005930"), [])

    def test_raw_prices_reissue_a_refused_token(self):
        # Since 8.104 the page goes through kis._kis_get, which reissues the token.
        from data import raw_prices
        from data.collectors import kis
        refused, fine = MagicMock(), MagicMock()
        refused.status_code, fine.status_code = 200, 200
        refused.json.return_value = {"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "expired"}
        fine.json.return_value = {"rt_cd": "0", "output2": []}
        tokens = iter(["old", "new"])
        sent = []

        def get(url, headers, params, timeout):
            sent.append(headers["authorization"])
            return refused if headers["authorization"] == "Bearer old" else fine
        with patch.object(kis, "_kis_headers", side_effect=lambda _tr: {"authorization": f"Bearer {next(tokens)}"}), \
                patch.object(kis, "_drop_kis_token") as drop, \
                patch.object(kis._KIS_SESSION, "get", side_effect=get), \
                patch.object(raw_prices.time, "sleep") as sleep:
            body = raw_prices._get_page("005930", dt.date(2024, 1, 2), dt.date(2024, 1, 5))
        self.assertEqual(body["rt_cd"], "0")
        self.assertEqual(sent, ["Bearer old", "Bearer new"])
        drop.assert_called_once_with("old")
        sleep.assert_not_called()


# ---data guards ---
class TestBaseRateGap(unittest.TestCase):

    def test_a_failed_page_leaves_no_hole_behind(self):
        import data.fx as fx
        import paths
        today = dt.date.today()
        days = [(today - dt.timedelta(days=i)).isoformat() for i in range(200)]
        pages = [dict.fromkeys(days[i:i + 60], 1300.0) for i in range(0, 200, 60)]
        old = {d: 1200.0 for d in days[150:]}                     # a cache last refreshed 150 days ago
        fail = [True]

        def page(n):
            if n == 2 and fail[0]:
                raise requests.Timeout("slow")
            return pages[n - 1] if n <= len(pages) else {}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(paths, "USD_KRW_BASE_CACHE_FILE", os.path.join(tmp, "fx.json")), \
                patch.object(fx, "fetch_naver_usd_krw_base_page", page), \
                patch.object(fx, "_load_base_cache", lambda: dict(old)), \
                patch.dict(fx._BASE_MEMO, {"rows": None, "fetched_at": None}):
            got = fx.get_usd_krw_base_history(days[199])
            self.assertEqual(max(got), days[150])                 # page 1 alone is not kept
            self.assertFalse(os.path.exists(paths.USD_KRW_BASE_CACHE_FILE))
            fail[0] = False
            fx._BASE_MEMO.update(fetched_at=None)                  # the memo has aged
            got = fx.get_usd_krw_base_history(days[199])
            self.assertEqual(sorted(got), sorted(days))           # every day in between is there


class TestDartGuards(unittest.TestCase):

    def test_nan_and_inf_are_not_amounts(self):
        from data.dart import documents, financials
        for text in ("NaN", "INF", "-inf", "Infinity"):
            self.assertIsNone(financials.parse_amount(text), text)
            self.assertIsNone(documents._amount(f"<TD>{text}</TD>"), text)
        self.assertIsNone(financials.parse_amount(float("inf")))
        self.assertIsNone(financials.parse_amount(float("nan")))
        self.assertEqual((financials.parse_amount("1,234"), documents._amount("<TD>(1,234)</TD>")), (1234.0, -1234.0))

    def test_a_lock_of_the_wrong_shape_is_judged_by_its_age(self):
        from data.dart.lock import SyncLock
        with tempfile.TemporaryDirectory() as tmp:
            for content in ({"pid": None, "started": "bad"}, {"pid": "x", "started": None}, ["list"]):
                path = os.path.join(tmp, "sync.lock")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(content, f)
                self.assertFalse(SyncLock(path).acquire(), content)          # just written: maybe a writer's
                old = time.time() - 120
                os.utime(path, (old, old))
                lock = SyncLock(path)
                self.assertTrue(lock.acquire(), content)
                lock.release()
                self.assertFalse(os.path.exists(path))

    def test_backfill_order_with_a_company_without_a_stock_code(self):
        from data.dart import sync
        job = MagicMock()
        job._pending_groups.return_value = {
            ("c1", 2025, "11013"): [{"stock_code": None}],
            ("c2", 2025, "11013"): [{"stock_code": "999999"}],
            ("c3", 2025, "11013"): [{"stock_code": "000010"}],
        }
        job.segment_targets.return_value = []
        job._rank.return_value = lambda _stock: 0                 # all outside the order: a three-way tie
        sync._Job.backfill_by_stock(job)
        self.assertEqual([c.args[0][0] for c in job._financial_step.call_args_list], ["c1", "c3", "c2"])


    def test_backfill_reads_the_pending_segments_once(self):
        # Code review fable 2026-12-08 DART D2: once per stock it took tens of
        # seconds a run even with nothing pending.
        from data.dart import sync
        job = MagicMock()
        job._pending_groups.return_value = {}
        job.segment_targets.return_value = ["000010", "000020", "000030"]
        job._segment_pending.return_value = [
            {"stock_code": "000020", "bsns_year": 2025, "reprt_code": "11013"},
            {"stock_code": "000010", "bsns_year": 2025, "reprt_code": "11013"},
        ]
        sync._Job.backfill_by_stock(job)
        job._segment_pending.assert_called_once_with(["000010", "000020", "000030"])
        self.assertEqual([c.args[0]["stock_code"] for c in job._segment_step.call_args_list], ["000010", "000020"])


@pytest.mark.ui
class TestSavedLanguageLogs(unittest.TestCase):

    def test_a_failing_settings_backend_is_logged_with_its_traceback(self):
        import i18n
        with patch.object(i18n, "_settings", side_effect=RuntimeError("backend")), \
                self.assertLogs("i18n", level=logging.DEBUG) as logs:
            self.assertEqual(i18n.saved_language(), i18n.DEFAULT_LANGUAGE)
        self.assertIsNotNone(logs.records[0].exc_info)


if __name__ == "__main__":
    unittest.main()
