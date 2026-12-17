"""tests/test_review_2026_12_09_portfolio.py — the code review of 2026-12-09 on
the portfolio tabs: the split price test (phantom splits, the nearest step,
the KIS import on a guessed factor), the cash check (transfers, the CMA
interest bound, stale proposals, a check asked for while one runs), the
Universe's user-added tickers, start-up cache and status filter, Trading
History's exact ticker filter and hand-added trade, the language-switch state
and the TWR of an emptied account. No network; temporary DB and files."""
import pytest
import datetime as dt
import json
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

import paths
import trade_db
from portfolio.assets_calc import Series, build, split_adjusted
from portfolio.cash_flow_calc import (
    cma_interest_cap, cma_interest_days, check_proposals, kis_check_key, split_auto, still_proposed, suggest,
)
from portfolio.kis_sync import plan_kis_import
from portfolio.split_calc import set_split, split_factor
from tests.test_kis_sync import ex, lot
from tests.test_trade_db import TempDBMixin

app = QApplication.instance() or QApplication([])


# ---1. the split price test ---
class TestPhantomSplits(unittest.TestCase):

    def test_nearest_step_wins(self):
        # x5.58 is within the tolerance of both 5 and 6; 6 is the nearer.
        self.assertEqual(split_factor(558.0, 100.0), 6.0)
        self.assertEqual(split_factor(520.0, 100.0), 5.0)
        self.assertEqual(split_factor(320000, 62200), 5.0)          # the real LS ELECTRIC day still holds

    def test_a_sold_lot_keeps_no_phantom_shares(self):
        """Bought at 30,000 on a day that closed at 20,000 (an IPO day), sold
        all 10 at 21,000 a week later: no split, nothing left held."""
        t = {"orig_key": "a", "ticker": "123456", "market": "KOSPI", "buy_date": "2026-03-02", "buy_price": 30000.0,
             "qty": 10.0, "buy_amount": 300000.0, "sell_date": "2026-03-09", "sell_price": 21000.0,
             "sell_qty": 10.0, "sell_amount": 210000.0}
        prices = {"123456": Series({"2026-03-02": 20000.0, "2026-03-09": 21000.0})}
        [a] = split_adjusted([t], prices, Series({}), set())
        self.assertIs(a, t)                                           # passed through, 1 / 1

    def test_a_real_split_between_buy_and_sale_still_applies(self):
        t = {"orig_key": "a", "ticker": "123456", "market": "KOSPI", "buy_date": "2026-03-02", "buy_price": 100.0,
             "qty": 10.0, "buy_amount": 1000.0, "sell_date": "2026-04-01", "sell_price": 60.0,
             "sell_qty": 20.0, "sell_amount": 1200.0}
        prices = {"123456": Series({"2026-03-02": 50.0, "2026-04-01": 60.0})}
        [a] = split_adjusted([t], prices, Series({}), set())
        self.assertEqual(a["split_factor"], (2.0, 1.0))
        self.assertEqual((a["qty"], a["sell_qty"]), (20.0, 20.0))


class TestKisImportOnAGuessedFactor(unittest.TestCase):

    def _guessed(self, factor):
        rec = lot("a", "123456", "2026-03-02", 10, 30000.0)
        set_split(rec, factor)                     # the price test's answer, not settled by KIS
        return rec

    def test_recorded_shares_when_the_balance_says_no_split(self):
        rec = self._guessed(1.5)                   # shown as 15
        plan = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 10, 21000.0)], {}, [rec],
                               holdings=[], unsettled={"123456"})
        [r] = plan.records
        self.assertEqual((r["qty"], r["sell_qty"], r["buy_price"]), (10.0, 10.0, 30000.0))
        self.assertNotIn("split", r)               # written in the recorded shares
        self.assertEqual(plan.warnings, [])
        # The old behaviour (no `unsettled`) wrote the guess: 10 of 15 sold, 5 phantom left.
        old = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 10, 21000.0)], {}, [rec], holdings=[])
        self.assertTrue(any(x["qty"] == 5.0 and not x["sell_date"] for x in old.records))

    def test_the_factor_when_the_balance_confirms_it(self):
        rec = self._guessed(2.0)                   # shown as 20
        holdings = [{"ticker": "123456", "name": "N", "qty": 15.0}]
        plan = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 5, 16000.0)], {}, [rec],
                               holdings=holdings, unsettled={"123456"})
        self.assertEqual(sorted((r["qty"], r["sell_qty"]) for r in plan.records), [(5.0, 5.0), (15.0, 0.0)])
        self.assertEqual(plan.warnings, [])

    def test_held_back_when_the_balance_confirms_neither(self):
        rec = self._guessed(2.0)
        holdings = [{"ticker": "123456", "name": "N", "qty": 7.0}]
        with self.assertLogs("portfolio.kis_sync", "WARNING"):
            plan = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 5, 16000.0)], {}, [rec],
                                   holdings=holdings, unsettled={"123456"})
        self.assertEqual(plan.records, [])
        self.assertFalse(plan.rows[0].applied)
        self.assertIn("분할", plan.rows[0].note)
        self.assertEqual(plan.skipped, [("2026-03-09:1", "2026-03-09")])


@pytest.mark.ui
class TestHistoryImportOnAGuessedFactor(TempDBMixin, unittest.TestCase):

    def test_the_tab_passes_the_price_tests_factor_as_unsettled(self):
        from ui.history_tab import TradingHistoryTab
        trade_db.upsert_trades([lot("a", "123456", "2026-03-02", 10, 30000.0)])
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)   # no price thread
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        tab.load_from_db()
        self.addCleanup(tab._settings_save_timer.stop)
        [rec] = tab._open_data
        tab._price_req_id = 1
        tab._price_req = [(rec, rec["company"], rec["ticker"])]
        tab._on_prices_ready([{"index": 0, "curr_price": 21000.0, "split": 1.5}], 1)
        self.assertEqual(rec["qty"], 15.0)
        result = {"deposit": 1.0, "holdings": [], "executions": [ex("2026-03-09", "1", "123456", "sell", 10, 21000.0)],
                  "markets": {"123456": "KOSPI"}, "exec_error": ""}
        with patch("ui.history_tab.KisSyncDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab._on_kis_account_fetched(result, "")
        [row] = trade_db.load_all_trades()
        self.assertEqual((row["qty"], row["sell_qty"], row["sell_date"]), (10.0, 10.0, "2026-03-09"))
        self.assertEqual(tab._open_data, [])


# ---2. the cash check's proposals (user decision 2026-12-09) ---
class TestTransfersAndCmaInterest(unittest.TestCase):

    def test_offsetting_gaps_are_a_transfer(self):
        rows = suggest({"deposit_gap": -5_000_000, "cma_gap": 5_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([(r["kind"], r["amount"]) for r in rows], [("to_cma", 5_000_000)])
        rows = suggest({"deposit_gap": 3_000_000, "cma_gap": -3_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([(r["kind"], r["amount"]) for r in rows], [("from_cma", 3_000_000)])
        # Within the tolerance: the CMA's figure moved, the won left over is the stock account's.
        near = suggest({"deposit_gap": 3_000_001, "cma_gap": -3_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([(r["kind"], r["amount"]) for r in near], [("from_cma", 3_000_000), ("interest", 1)])
        auto, rest = split_auto(rows)
        self.assertEqual(auto, [])                                    # never recorded unasked
        self.assertEqual(len(rest), 1)

    def test_gaps_that_do_not_offset_keep_their_own_rules(self):
        rows = suggest({"deposit_gap": -5_000_000, "cma_gap": 4_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([r["kind"] for r in rows], ["withdrawal", "deposit", "to_cma"])

    def test_cma_interest_is_bounded_by_balance_and_days(self):
        self.assertAlmostEqual(cma_interest_cap(100_000_000, 1), 100_000_000 * 0.05 / 365)
        self.assertEqual(cma_interest_cap(0, 30), 10_000)                       # the floor
        r = {"deposit_gap": 0, "cma_gap": 7_000, "expected_cma": 100_000_000}
        self.assertEqual([x["kind"] for x in suggest(r, "d", cma_days=1)], ["cma_interest"])
        r["cma_gap"] = 200_000                                                  # under the old 1,000,000 rule
        rows = suggest(r, "d", cma_days=1)
        self.assertEqual([x["kind"] for x in rows], ["deposit", "to_cma"])
        self.assertEqual(split_auto(rows)[0], [])

    def test_days_since_the_last_cma_interest(self):
        flows = [{"date": "2026-11-01", "kind": "to_cma", "amount": 1.0},
                 {"date": "2026-12-01", "kind": "cma_interest", "amount": 1.0},
                 {"date": "2026-12-20", "kind": "cma_interest", "amount": 1.0}]       # after today: not yet
        self.assertEqual(cma_interest_days(flows, "2026-12-09"), 8)
        self.assertEqual(cma_interest_days(flows[:1], "2026-12-09"), 38)
        self.assertIsNone(cma_interest_days([], "2026-12-09"))

    def test_check_proposals_uses_the_bound(self):
        flows = [{"date": "2026-11-01", "kind": "deposit", "amount": 100_000_000.0},
                 {"date": "2026-11-01", "kind": "to_cma", "amount": 100_000_000.0},
                 {"date": "2026-12-08", "kind": "cma_interest", "amount": 7_000.0}]
        result = {"deposit": 0.0, "cma": 100_007_000.0 + 500_000, "rights": [], "schedule": {}}
        _check, rows = check_proposals(result, flows, [], "2026-12-09")
        self.assertEqual([(r["kind"], r["amount"]) for r in rows], [("deposit", 500_000), ("to_cma", 500_000)])


class TestStaleCashProposals(TempDBMixin, unittest.TestCase):

    def _tab(self):
        from ui.assets_tab import TradingRecordTab
        return TradingRecordTab()

    @pytest.mark.ui
    def test_rows_the_ledger_explains_by_now_are_not_saved(self):
        trade_db.add_cash_flows([{"date": "2026-11-01", "kind": "deposit", "amount": 1_000_000.0}])
        tab = self._tab()
        result = {"deposit": 6_000_000.0, "cma": 0.0, "cma_error": "", "rights": [], "schedule": {},
                  "dividend_error": "", "auto": True}
        tab._on_cash_checked(result, "")
        self.assertEqual([(r["kind"], r["amount"]) for r in tab._cash_pending], [("deposit", 5_000_000)])
        # The user records the deposit by hand before reviewing the waiting row.
        trade_db.add_cash_flows([{"date": "2026-12-08", "kind": "deposit", "amount": 5_000_000.0}])
        with patch("ui.dialogs.cash_check.CashCheckDialog.exec", return_value=QDialog.DialogCode.Accepted):
            tab.review_cash_pending()
        deposits = [f for f in trade_db.load_cash_flows() if f["kind"] == "deposit"]
        self.assertEqual(len(deposits), 2)                            # not a second 5,000,000
        self.assertEqual(tab._cash_pending, [])

    @pytest.mark.ui
    def test_the_same_check_row_saved_twice_is_one_row(self):
        # Spec changed by user decision 2026-12-12 ("KIS 입금은 모두 처리"): a
        # row saved without reconciliation keeps its key and is added once; a
        # row a check on the current ledger still proposes (checked=True) is
        # money the ledger does not explain yet and gets the next key.
        tab = self._tab()
        row = {"date": "2026-12-09", "kind": "cma_interest", "amount": 7_000, "source": "kis_check"}
        self.assertEqual(tab._save_cash_rows([row]), 1)
        self.assertEqual(tab._save_cash_rows([dict(row)]), 0)
        self.assertEqual(len(trade_db.load_cash_flows()), 1)
        self.assertEqual(trade_db.load_cash_flows()[0]["ext_key"], kis_check_key(row))
        self.assertEqual(tab._save_cash_rows([dict(row)], checked=True), 1)
        self.assertEqual([f["ext_key"] for f in trade_db.load_cash_flows()],
                         [kis_check_key(row), kis_check_key(row) + ":2"])

    def test_still_proposed_matches_one_for_one(self):
        rows = [{"date": "a", "kind": "deposit", "amount": 5}, {"date": "a", "kind": "deposit", "amount": 5}]
        fresh = [{"date": "b", "kind": "deposit", "amount": 5}]
        self.assertEqual(still_proposed(rows, fresh), rows[:1])

    @pytest.mark.ui
    def test_a_check_asked_for_while_one_runs_runs_after_it(self):
        tab = self._tab()
        tab._cash_thread = MagicMock()
        tab._cash_thread.isRunning.return_value = True
        tab.run_cash_check(None, ["005930"], True)
        tab.run_cash_check({"deposit": 1.0}, ["000660"], False)      # interactive wins
        tab.run_cash_check(None, ["035420"], True)
        self.assertEqual(tab._cash_rerun, (None, ["035420"], False))
        with patch.object(tab, "run_cash_check") as again:
            tab._on_cash_checked({}, "boom")
        again.assert_called_once_with(None, ["035420"], False, _rerun=True)
        self.assertIsNone(tab._cash_rerun)


# ---4, 7, 8, 9: Trading Universe ---
class _UniverseMixin:

    def _universe(self):
        from ui.universe_tab import UniverseTab
        return UniverseTab()

    def _write_settings(self, data):
        from ui import universe_tab
        with open(universe_tab.CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def _added(self, tab):
        tab.load_custom_settings()
        return [x["ticker"] for x in tab.custom_settings.get("added", [])]


@pytest.mark.ui
class TestUserAddedTickers(_UniverseMixin, unittest.TestCase):

    def test_a_network_error_keeps_the_ticker_and_its_row(self):
        self._write_settings({"added": [{"market": "NASDAQ 100", "ticker": "ON"}]})
        tab = self._universe()
        prev = {"ticker": "ON", "market": "NASDAQ 100", "name": "ON Semi"}
        tab._prev_data = [prev]
        tab._on_startup_stock_loaded(None, "Read timed out", "ON")
        self.assertEqual(self._added(tab), ["ON"])
        self.assertIn(prev, tab.all_data)

    def test_not_found_drops_it_unless_the_refresh_failed(self):
        self._write_settings({"added": [{"market": "NASDAQ 100", "ticker": "ON"}]})
        tab = self._universe()
        tab._added_refresh_failed = True
        tab._on_startup_stock_loaded(None, "", "ON")
        self.assertEqual(self._added(tab), ["ON"])
        tab._added_refresh_failed = False
        tab._on_startup_stock_loaded(None, "", "ON")
        self.assertEqual(self._added(tab), [])


@pytest.mark.ui
class TestUniverseStatusAndState(_UniverseMixin, unittest.TestCase):

    def test_status_change_reapplies_an_active_status_filter(self):
        tab = self._universe()
        with patch.object(tab, "filter_table") as refilter:
            tab.toggle_stock("005930")
            tab.sync_held_tickers(["000660"])
        refilter.assert_not_called()                                 # 종목(전체): nothing to re-apply
        tab._status_filter_idx = 1                                   # 종목(보유)
        with patch.object(tab, "filter_table") as refilter:
            tab.toggle_stock("005930")
            tab.sync_held_tickers([])
        self.assertEqual(refilter.call_count, 2)

    def test_language_switch_carries_the_full_refresh_state(self):
        tab = self._universe()
        tab._full_ok_day = dt.date(2026, 12, 9)
        tab._full_started_at = dt.datetime(2026, 12, 9, 9, 0)
        new = self._universe()
        new.import_state(tab.export_state())
        self.assertEqual((new._full_ok_day, new._full_started_at), (tab._full_ok_day, tab._full_started_at))


@pytest.mark.ui
class TestUniverseStartupCache(_UniverseMixin, unittest.TestCase):
    ROWS = [{"ticker": "000660", "market": "KOSPI", "name": "SK", "market_cap": 100.0},
            {"ticker": "005930", "market": "KOSPI", "name": "Samsung", "market_cap": 500.0,
             "signal_tag": "Top 1 (9.0)", "signal_tip": "old pin"},
            {"ticker": "035720", "market": "KOSPI", "name": "Kakao", "market_cap": 300.0}]

    def setUp(self):
        with open(paths.UNIVERSE_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(self.ROWS, f)
        self._write_settings({"deleted": ["035720"]})

    def test_cache_drops_deleted_sorts_and_clears_pins(self):
        tab = self._universe()
        self.assertEqual([x["ticker"] for x in tab.all_data], ["005930", "000660"])
        self.assertFalse(any("signal_tag" in x or "signal_tip" in x for x in tab.all_data))

    def test_delete_saves_the_cache(self):
        tab = self._universe()
        with patch("ui.universe_tab.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            tab.delete_stock("000660")
        with open(paths.UNIVERSE_CACHE_FILE, encoding="utf-8") as f:
            self.assertEqual([x["ticker"] for x in json.load(f)], ["005930"])


# ---5, 6, 8: Trading History ---
@pytest.mark.ui
class TestHistoryTab(TempDBMixin, unittest.TestCase):

    def _tab(self):
        from ui.history_tab import TradingHistoryTab
        patcher = patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None)   # no price thread
        patcher.start()
        self.addCleanup(patcher.stop)
        tab = TradingHistoryTab()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def test_show_stock_trades_matches_the_ticker_whole(self):
        tab = self._tab()
        tab._open_data = [lot("a", "ON", "2026-03-02", 1, 10.0, name="ON Semiconductor"),
                          lot("b", "MON", "2026-03-02", 1, 10.0, name="Monday"),
                          lot("c", "TSLA", "2026-03-02", 1, 10.0, name="Tesla ON")]
        for r in tab._open_data:
            r.update(curr_price=11.0, wk1=0.0, wk2=0.0, mth1=0.0)
            tab._compute_pl_fields(r)
        with patch.object(tab, "_start_price_fetch", lambda: None):
            tab.show_stock_trades("on")
            self.assertEqual([r.get("ticker") for _k, r in tab._row_data if _k != "monthly"], ["ON"])
            tab.set_stock_filter("on")                                   # free text: still a substring
            self.assertEqual(len([1 for _k, _r in tab._row_data if _k != "monthly"]), 3)

    def test_a_hand_added_trade_tells_total_asset(self):
        tab = self._tab()
        fake = MagicMock()
        fake.exec.return_value = QDialog.DialogCode.Accepted
        fake.result_data = {"company": "Samsung", "market": "KOSPI", "ticker": "005930", "buy_date": "2026-03-02",
                            "buy_price": 100.0, "qty": 1.0, "buy_amount": 100.0, "sell_date": "",
                            "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}
        seen = []
        tab.trades_changed.connect(lambda: seen.append(True))
        with patch("ui.history_tab.TradeEntryDialog", return_value=fake), \
                patch.object(tab, "_start_price_fetch", lambda: None):
            tab._show_add_trade_dialog()
        self.assertEqual(seen, [True])
        self.assertEqual(len(trade_db.load_all_trades()), 1)

    def test_language_switch_carries_the_kis_auto_spacing(self):
        tab = self._tab()
        tab._kis_auto_last = 12345.0
        new = self._tab()
        new.import_state(tab.export_state())
        self.assertEqual(new._kis_auto_last, 12345.0)


# ---10. the TWR of an emptied account ---
@pytest.mark.ui
class TestTwrAfterAFullWithdrawal(unittest.TestCase):

    def test_accruing_interest_does_not_compound(self):
        flows = [{"id": 1, "date": "2026-01-02", "kind": "deposit", "amount": 1_000_000.0, "source": "manual"},
                 {"id": 2, "date": "2026-01-30", "kind": "withdrawal", "amount": 1_000_000.0, "source": "manual"},
                 {"id": 3, "date": "2026-03-31", "kind": "interest", "amount": 900.0, "source": "manual"}]
        day, kospi = dt.date(2026, 1, 2), {}
        while day <= dt.date(2026, 3, 31):
            if day.weekday() < 5:
                kospi[day.isoformat()] = 100.0
            day += dt.timedelta(days=1)
        res = build({"flows": flows, "trades": [], "prices": {}, "kospi": kospi, "fx": {}}, "2026-03-31")
        last = res["daily"][-1]
        self.assertLess(abs(last["twr"]), 0.01, last["twr"])


if __name__ == "__main__":
    unittest.main()
