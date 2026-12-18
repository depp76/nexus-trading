"""tests/test_ported_misc.py -- kept (web-server side) code that only desktop tests
executed, tested without Qt: Trading History's P/L maths, the Dashboard's HY OAS
tip, the language setting, the KIS balance collector, Total Asset's KIS-check
rows and amounts, the Nasdaq/S&P members guard, DART's restated annual quarter,
and the Trend Following research / registry / signal seams.

Ported on 2026-12-18; each test names the desktop test it was ported from and
asserts on the kept function the desktop widget or thread called. No network."""
import datetime as dt
import logging
import math
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import polars as pl

import trade_db
from portfolio.history_calc import build_monthly_rows, compute_pl_fields


# ---------------------------------------------------------------------------
# portfolio.history_calc (TradingHistoryTab._compute_pl_fields / _build_monthly_rows)
# ---------------------------------------------------------------------------
def _rec(**kw):
    base = {
        "company": "X", "buy_date": "2026-01-10", "buy_price": 100.0, "qty": 10.0,
        "buy_amount": 1000.0, "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0,
        "sell_amount": 0.0,
    }
    base.update(kw)
    return base


class TestComputePlFields(unittest.TestCase):

    def test_partial_sale_prorates_cost_basis(self):
        """Ported from tests.desktop.test_history_calc.TestComputePlFields.
        test_partial_sale_prorates_cost_basis: sold 4 of 10 shares, so the cost
        basis for P/L is 40% of the buy amount."""
        rec = _rec(sell_date="2026-02-09", sell_price=150.0, sell_qty=4.0, sell_amount=600.0)
        compute_pl_fields(rec)
        self.assertAlmostEqual(rec["pl"], 600.0 - 400.0)
        self.assertAlmostEqual(rec["pl_pct"], 50.0)

    def test_bad_date_does_not_raise(self):
        """Ported from tests.desktop.test_history_calc.TestComputePlFields.test_bad_date_does_not_raise."""
        rec = _rec(buy_date="not-a-date")
        with self.assertLogs("portfolio.history_calc", level=logging.DEBUG):
            compute_pl_fields(rec)  # must not raise
        self.assertNotIn("days_held", rec)


class TestBuildMonthlyRows(unittest.TestCase):

    def test_monthly_rows_of_the_history_toolbar_fixture(self):
        """Ported from tests.desktop.test_history_toolbar.TestHistoryToolbar (its setUp
        records, which the tab grouped by month through build_monthly_rows; the
        desktop test itself checked the toolbar's button widths)."""
        today = dt.date(2026, 12, 18)

        def rec(i, company, ticker, closed, days):
            r = {"orig_key": f"k{i}", "company": company, "ticker": ticker, "market": "KOSPI",
                 "buy_date": (today - dt.timedelta(days=days)).isoformat(), "buy_price": 1000.0, "qty": 10.0,
                 "buy_amount": 10000.0, "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0,
                 "curr_price": 1100.0, "wk1": 1.0, "wk2": -2.0, "mth1": 3.0, "curr_pl": 1000.0, "curr_pl_pct": 10.0}
            if closed:
                r.update(sell_date=(today - dt.timedelta(days=max(days - 3, 0))).isoformat(), sell_price=1200.0,
                         sell_qty=10.0, sell_amount=12000.0)
            compute_pl_fields(r)
            return r
        recs = [("closed", rec(1, "Samsung", "005930", True, 200)), ("closed", rec(2, "Naver", "035420", True, 10)),
                ("open", rec(3, "Samsung", "005930", False, 5)), ("open", rec(4, "Kakao", "035720", False, 100))]
        recs.sort(key=lambda kr: kr[1]["buy_date"], reverse=True)
        rows = build_monthly_rows(recs)
        self.assertEqual([k for k, _ in rows].count("monthly"), 3)            # 2026-12, 2026-09, 2026-06
        months = {r["buy_date"]: r for k, r in rows if k == "monthly"}
        self.assertEqual(sorted(months), ["2026-06", "2026-09", "2026-12"])
        dec = months["2026-12"]                       # Naver (closed, +2,000) and Samsung (open, +1,000)
        self.assertEqual((dec["trade_count"], dec["buy_amount"], dec["pl"]), (2, 20000.0, 2000.0 + 1000.0 + 1000.0))
        self.assertEqual(dec["win_rate_pct"], 100.0)
        self.assertIsNone(months["2026-09"]["win_rate_pct"])                  # Kakao: open only
        self.assertEqual(dec["company"], "Monthly Summary [2026-12]")
        # Each month's summary right after its rows.
        self.assertEqual([k for k, _ in rows], ["open", "closed", "monthly", "open", "monthly", "closed", "monthly"])


# ---------------------------------------------------------------------------
# portfolio.dashboard_calc (DashboardTab.set_index_rows)
# ---------------------------------------------------------------------------
class TestHyOasTip(unittest.TestCase):

    def test_hy_oas_tip(self):
        """Ported from tests.desktop.test_dashboard.TestDashboardTab.test_breadth_and_foreign_flows
        (its US 10Y tooltip, docs/ui.md 8.108)."""
        from portfolio.dashboard_calc import hy_oas_tip
        hy = {"date": "2026-12-04", "bp": 355.0, "chg_5d": 7.0}
        tip = hy_oas_tip([{"ticker": "^TNX", "price": 4.2, "changes": {"1d": 1.0}, "change_mode": "bp",
                           "currency": "%", "hy_oas": hy}])
        self.assertIn("355bp", tip)
        self.assertIn("5일 +7bp", tip)
        self.assertIn("2026-12-04", tip)
        self.assertIn("5일 -", hy_oas_tip([{"ticker": "^TNX", "hy_oas": dict(hy, chg_5d=None)}]))
        self.assertEqual(hy_oas_tip([{"ticker": "^TNX", "price": 4.2}]), "")          # no pulse


# ---------------------------------------------------------------------------
# i18n
# ---------------------------------------------------------------------------
class TestSavedLanguageLogs(unittest.TestCase):

    def test_a_failing_settings_backend_is_logged_with_its_traceback(self):
        """Ported from tests.desktop.test_review_2026_12_02.TestSavedLanguageLogs.
        test_a_failing_settings_backend_is_logged_with_its_traceback."""
        import i18n
        with patch.object(i18n, "_settings", side_effect=RuntimeError("backend")), \
                self.assertLogs("i18n", level=logging.DEBUG) as logs:
            self.assertEqual(i18n.saved_language(), i18n.DEFAULT_LANGUAGE)
        self.assertIsNotNone(logs.records[0].exc_info)


# ---------------------------------------------------------------------------
# data.collectors.kis.fetch_account_balance
# ---------------------------------------------------------------------------
class TestKisBalance(unittest.TestCase):

    def _reply(self, output2):
        r = MagicMock()
        r.json.return_value = {"rt_cd": "0", "output1": [], "output2": output2}
        r.headers = {}
        return r

    def _balance(self, output2):
        from data.collectors import kis
        with patch.object(kis, "_get_kis_account", return_value=("12345678", "01")), \
                patch.object(kis, "_kis_get", return_value=self._reply(output2)):
            return kis.fetch_account_balance()

    def test_deposit_unreadable(self):
        """Ported from tests.desktop.test_review_2026_11_20_history.TestDepositUnreadable.test_collector."""
        self.assertTrue(math.isnan(self._balance([])["deposit"]))
        self.assertTrue(math.isnan(self._balance([{"dnca_tot_amt": "abc"}])["deposit"]))
        self.assertEqual(self._balance([{"dnca_tot_amt": "0"}])["deposit"], 0.0)
        self.assertEqual(self._balance([{"dnca_tot_amt": "0", "prvs_rcdl_excc_amt": "1,500"}])["deposit"], 1500.0)

    def test_balance_paging_cut_off_is_flagged(self):
        """Ported from tests.desktop.test_review_2026_11_20_history.TestHoldingsReconciliation.
        test_balance_paging_cut_off_is_flagged."""
        from data.collectors import kis

        def page(*_a, **_k):
            r = MagicMock()
            r.json.return_value = {"rt_cd": "0", "output1": [{"pdno": "000001", "prdt_name": "000001", "hldg_qty": "1"}],
                                   "output2": [{"dnca_tot_amt": "10"}], "ctx_area_fk100": "F", "ctx_area_nk100": "N"}
            r.headers = {"tr_cont": "M"}
            return r
        with patch.object(kis, "_get_kis_account", return_value=("12345678", "01")), \
                patch.object(kis, "_kis_get", side_effect=page), \
                patch.object(kis, "_BALANCE_MAX_PAGES", 2), patch.object(kis.time, "sleep"), \
                self.assertLogs("data.collectors.kis", level=logging.WARNING) as logs:
            bal = kis.fetch_account_balance()
        self.assertFalse(bal["holdings_complete"])
        self.assertEqual(len(bal["holdings"]), 2)
        self.assertTrue(any("holdings may be incomplete" in line for line in logs.output))


# ---------------------------------------------------------------------------
# Total Asset: the KIS-check rows (services.assets / portfolio.cash_flow_calc) and amounts
# ---------------------------------------------------------------------------
class TestCashCheckRows(unittest.TestCase):

    def setUp(self):
        trade_db.init_db()

    def test_the_same_check_row_saved_twice_is_one_row(self):
        """Ported from tests.desktop.test_review_2026_12_09_portfolio.TestStaleCashProposals.
        test_the_same_check_row_saved_twice_is_one_row (TradingRecordTab._save_cash_rows,
        whose body is services.assets.save_cash_rows). Spec changed by user decision
        2026-12-12 ("KIS 입금은 모두 처리"): a row saved without reconciliation keeps
        its key and is added once; a row a check on the current ledger still proposes
        (checked=True) gets the next key."""
        from portfolio.cash_flow_calc import kis_check_key
        from services.assets import save_cash_rows
        row = {"date": "2026-12-09", "kind": "cma_interest", "amount": 7_000, "source": "kis_check"}
        self.assertEqual(save_cash_rows([row]), 1)
        self.assertEqual(save_cash_rows([dict(row)]), 0)
        self.assertEqual(len(trade_db.load_cash_flows()), 1)
        self.assertEqual(trade_db.load_cash_flows()[0]["ext_key"], kis_check_key(row))
        self.assertEqual(save_cash_rows([dict(row)], checked=True), 1)
        self.assertEqual([f["ext_key"] for f in trade_db.load_cash_flows()],
                         [kis_check_key(row), kis_check_key(row) + ":2"])

    def test_interest_waits_cma_interest_does_not(self):
        """Ported from tests.desktop.test_cash_flow.TestSplitAutoWithoutDividends.
        test_interest_waits_cma_interest_does_not (review fable 2026-12-13 money #5)."""
        from portfolio.cash_flow_calc import split_auto
        rows = [{"date": "2026-12-13", "kind": "interest", "amount": 8_000.0},
                {"date": "2026-12-13", "kind": "cma_interest", "amount": 7_209.0}]
        auto, rest = split_auto(rows, dividends_known=False)
        self.assertEqual([r["kind"] for r in auto], ["cma_interest"])
        self.assertEqual([r["kind"] for r in rest], ["interest"])
        auto, rest = split_auto(rows)
        self.assertEqual(len(auto), 2)

    def test_parts_in_dollars(self):
        """Ported from tests.desktop.test_assets_trend_calc.TestTotalAssetsTab.
        test_currency_button_switches_only_the_parts_group (구성(USD): the parts in
        dollars at the row's rate through services.asset_kpis.fmt_amount; the tab
        also asked trade_db.read_only_reason, "" off the read-only desktop)."""
        from portfolio.assets_calc import build
        from services.asset_kpis import fmt_amount
        cal = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09",
               "2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15", "2026-01-16"]
        flows = [{"id": 1, "date": "2026-01-05", "kind": "deposit", "amount": 1000.0, "source": "manual"},
                 {"id": 2, "date": "2026-01-12", "kind": "deposit", "amount": 1000.0, "source": "manual"},
                 {"id": 3, "date": "2026-01-14", "kind": "to_cma", "amount": 500.0, "source": "manual"},
                 {"id": 4, "date": "2026-01-15", "kind": "withdrawal", "amount": 300.0, "source": "manual"},
                 {"id": 5, "date": "2026-01-16", "kind": "cma_interest", "amount": 5.0, "source": "kis_check"}]
        trades = [{"ticker": "AAA", "market": "KOSPI", "buy_date": "2026-01-06", "buy_price": 100.0, "qty": 10.0,
                   "buy_amount": 1001.0, "sell_date": "2026-01-13", "sell_qty": 5.0, "sell_amount": 599.0},
                  {"ticker": "QQQM", "market": "US", "buy_date": "2026-01-12", "buy_price": 1400.0, "qty": 1.0,
                   "buy_amount": 1400.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0},
                  {"ticker": "ZZZ", "market": "KOSPI", "buy_date": "2026-01-16", "buy_price": 50.0, "qty": 1.0,
                   "buy_amount": 50.0, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0}]
        prices = {"AAA": {"2026-01-06": 100.0, "2026-01-09": 110.0, "2026-01-13": 120.0, "2026-01-16": 130.0},
                  "QQQM": {"2026-01-12": 1.0, "2026-01-16": 1.1}, "ZZZ": {}}
        fx = {"2026-01-02": 1400.0, "2026-01-16": 1500.0}
        kospi = {d: 100.0 + i for i, d in enumerate(cal)}
        self.assertEqual(trade_db.read_only_reason(), "")
        weekly = build({"flows": flows, "trades": trades, "prices": prices, "kospi": kospi, "fx": fx},
                       "2026-01-16")["weekly"]
        w = weekly[-1]                                                         # 2026-01-16, rate 1500
        self.assertEqual((w["date"], w["fx"]), ("2026-01-16", 1500.0))
        self.assertEqual(fmt_amount(w["stocks"] / 1500, usd=True), f"${w['stocks'] / 1500:,.0f}")     # $2
        self.assertEqual(round(w["cash"]), -652)
        self.assertEqual(fmt_amount(w["cash"] / 1500, usd=True), "$0")        # -652 won: no "-$0"
        self.assertEqual(fmt_amount(w["cma"] / 1500, usd=True), f"${505 / 1500:,.0f}")
        self.assertEqual(fmt_amount(w["withdrawal"] / 1500, usd=True), f"${300 / 1500:,.0f}")
        self.assertEqual(fmt_amount(w["principal_usd"], usd=True), f"${w['principal_usd']:,.0f}")
        old = weekly[0]                                    # the older week at its own day's rate (1400)
        self.assertEqual((old["date"], old["fx"]), ("2026-01-09", 1400.0))
        self.assertEqual(fmt_amount(old["stocks"] / 1400, usd=True), f"${old['stocks'] / 1400:,.0f}")
        self.assertEqual(fmt_amount(w["principal"]), "2,000")
        self.assertEqual(fmt_amount(-1500.0, signed=True, usd=True), "-$1,500")


# ---------------------------------------------------------------------------
# data.collectors.yahoo.fetch_index_members (IndexMembersThread)
# ---------------------------------------------------------------------------
class TestIndexMembersGuard(unittest.TestCase):

    def test_one_failed_chunk_is_a_failure(self):
        """Ported from tests.desktop.test_universe_feed_guards.TestIndexMembers.
        test_one_failed_chunk_is_a_failure (docs/ui.md 8.136): quotes for too few
        members raise, which data.market.fetch_index_members answers with []."""
        from data import market
        from data.collectors import yahoo
        names = [(f"S{i}", "n") for i in range(503)]
        got = {s: {"regularMarketPrice": 10.0, "marketCap": 100.0} for s, _n in names[:453]}
        with patch.object(yahoo, "_us_listing_symbols", return_value=names), \
                patch.object(yahoo, "yf_quote_batch", return_value=got), \
                patch.object(yahoo, "quote_current_year_eps", return_value={}), \
                patch.object(yahoo, "fetch_naver_us_bps_batch", return_value={}):
            self.assertEqual(market.fetch_index_members("S&P500", 510), [])


# ---------------------------------------------------------------------------
# services.dart_financials (the 기업 정보 tab's maths)
# ---------------------------------------------------------------------------
class TestAnnualRestated(unittest.TestCase):
    """Ported from tests.desktop.test_dart_financials_tab.TestAnnualRestated (docs/ui.md
    8.145): a Q4 whose revenue cannot be computed because the annual total is below
    the Q3 cumulative is marked "연간 재작성"."""

    @staticmethod
    def _rev(fq, value_q, value_ytd, derived=0, fs_div="CFS"):
        return {"fiscal_year": 2024, "fiscal_q": fq, "metric": "revenue", "fs_div": fs_div, "currency": "KRW",
                "value_q": value_q, "value_ytd": value_ytd, "derived": derived, "rcept_no": f"r{fq}",
                "rcept_dt": "2025-03-10", "period_end": f"2024-{fq * 3:02d}-30", "yoy": None, "qoq": None,
                "turn": None}

    def _q4(self, q4_value, annual, q3_ytd=300.0, q3_fs="CFS"):
        from services import dart_financials as fm
        rows = [self._rev(3, 100.0, q3_ytd, fs_div=q3_fs), self._rev(4, q4_value, annual, derived=1)]
        return fm.quarter_rows({"rows": rows})[-1]

    def test_flag(self):
        """Ported from ...TestAnnualRestated.test_flag."""
        from services import dart_financials as fm
        self.assertTrue(self._q4(None, 200.0)["annual_restated"])       # stored empty (8.144)
        self.assertTrue(self._q4(-100.0, 200.0)["annual_restated"])     # a file not yet migrated
        self.assertFalse(self._q4(100.0, 400.0)["annual_restated"])     # annual above the Q3 cumulative
        self.assertFalse(self._q4(None, 200.0, q3_ytd=None)["annual_restated"])    # Q3 unknown
        self.assertFalse(self._q4(None, 200.0, q3_fs="OFS")["annual_restated"])    # another basis
        q3 = fm.quarter_rows({"rows": [self._rev(3, 100.0, 300.0)]})[-1]
        self.assertFalse(q3["annual_restated"])

    def test_issue(self):
        """Ported from ...TestAnnualRestated.test_issue_and_note (its derived_issue part;
        the note row is the desktop tab's)."""
        from services import dart_financials as fm
        self.assertIn("연간 재작성", fm.derived_issue(self._q4(None, 200.0)))
        self.assertNotIn("연간 재작성", fm.derived_issue(self._q4(100.0, 400.0)) or "")


# ---------------------------------------------------------------------------
# Trend Following: dataset guard, research report, registry, run conditions, signals
# ---------------------------------------------------------------------------
class TestStrategySeams(unittest.TestCase):

    def test_an_all_null_fx_history_is_the_intended_runtime_error(self):
        """Ported from tests.desktop.test_review_2026_12_01_guards.TestFxAllNull.
        test_an_all_null_history_is_the_intended_runtime_error."""
        import strategy.trend_following.dataset as dsmod
        fx = pl.DataFrame({"Date": [date(2024, 1, 2), date(2024, 1, 3)], "Close": [None, None]},
                          schema={"Date": pl.Date, "Close": pl.Float64})
        said = []
        with patch.object(dsmod, "get_usd_krw_history", return_value=fx), \
                self.assertRaisesRegex(RuntimeError, "USD/KRW history unavailable"):
            dsmod._load_fx(("NASDAQ",), date(2024, 12, 31), lambda *a: said.append(a))
        self.assertEqual(said, [("USD/KRW 환율 이력 불러오는 중...",)])

    def test_skipped_variants_are_named_in_the_report(self):
        """Ported from tests.desktop.test_strategy_tab.TestTrendFollowingTab.
        test_skipped_variants_and_warnings_are_shown_without_saving (review_codex.md
        S1/S3; its research part -- the warning tab is the desktop screen's)."""
        from strategy.trend_following import ResearchRequest, run_research
        from tests.strategy.trend_following.helpers import synthetic_dataset
        ds = synthetic_dataset()             # no flows
        req = ResearchRequest(start=date(2021, 1, 4), variant_ids=("A0", "A3"), cost_multipliers=(1.0,),
                              include_flows=True, run_event_study=False)
        result = run_research(ds, req)
        self.assertEqual(result.skipped, {"A3": "no investor-flow data"})
        self.assertNotIn("A3", {r.id for r in result.runs})
        self.assertIn("- Requested but not run: A3 (no investor-flow data)", result.to_markdown())

    def test_registry_titles(self):
        """Ported from tests.desktop.strategy.trend_following.test_signal_provider.TestSignalApi.
        test_registry_is_the_one_strategy_list (the Strategy tab's pages are titled
        StrategyEntry.title(), which follows the language)."""
        import i18n
        from strategy.registry import STRATEGIES
        self.assertEqual([e.title() for e in STRATEGIES if e.page], ["추세추종"])
        i18n.set_language("en")
        try:
            self.assertEqual([e.title() for e in STRATEGIES if e.page], ["Trend Following"])
        finally:
            i18n.set_language(i18n.DEFAULT_LANGUAGE)

    def test_cost_label(self):
        """Ported from tests.desktop.test_strategy_tab.TestTrendFollowingTab.
        test_run_starts_a_tracked_worker_and_disables_the_button (the run's status
        line names TrendConditions.cost_label())."""
        from services.strategy import TrendConditions, cost_choices
        self.assertEqual(TrendConditions().cost_label(), "0·1·2배 비교")
        self.assertEqual(TrendConditions(cost_choice=1).cost_label(), "1배만")
        self.assertEqual(TrendConditions(cost_choice=1).cost_multipliers(), (1.0,))
        self.assertEqual(len(cost_choices()), 2)

    def test_overheated_name_fails_that_gate(self):
        """Ported from tests.desktop.test_stock_ma_dialog.TestStrategyCheckSection.
        test_overheated_name_fails_that_gate (docs/ui.md 8.22): the MA chart's
        "전략 점검" reads a C row's check from the universe run (check_from_picks)
        and sizes itself by the variant's templates."""
        from strategy import signal_api
        from strategy.trend_following.signal_provider import pick_signals
        from tests.strategy.trend_following.test_scoring import score_book
        book, _ = score_book()
        picks = pick_signals("C1", book, None)
        check = signal_api.check_from_picks("C1", "SPIKE", picks)
        gate = {row.label: row.ok for row in check.entry}
        self.assertIs(gate["과열 아님"], False)
        self.assertIn("하위", check.score_hint)
        self.assertEqual(check.verdict, "exit")
        self.assertTrue(check.verdict_text.startswith("약세 (하위 "))
        templates = signal_api.templates("C1")
        self.assertTrue(templates)
        self.assertTrue(all(t.variant_id == "C1" for t in templates))


if __name__ == "__main__":
    unittest.main()
