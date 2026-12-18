"""tests/test_review_2026_12_18_portfolio.py — the 2026-12-18 code review's fixes in
portfolio/, trade_db and i18n:

1. stored ledger memos are one language whatever the UI language (user decision
   2026-12-18: "저장은 한 언어 또는 코드값으로, 번역은 표시할 때만"), shown through
   cash_flow_calc.memo_display;
2. trade_db.add_cash_flow_once: one ledger row per request id;
3. assets_calc._LotBook going back in time;
4. cum_dividend_day with the KRX calendar;
5. trade dates normalised / required in trade_db;
6. add_trade_once under concurrent calls with one request id;
8. KOSPI's comparison base is the close before the first day with money.
No network."""
import threading
import unittest

import i18n
import trade_db
from portfolio import cash_flow_calc as cfc
from portfolio.assets_calc import Series, _LotBook, chain_twr, summary
from tests.test_trade_db import TempDBMixin


def _with_language(lang, fn):
    i18n.set_language(lang)
    try:
        return fn()
    finally:
        i18n.set_language(i18n.DEFAULT_LANGUAGE)


# ---1. stored memos ---
class TestStoredMemos(unittest.TestCase):

    RESULT = {"deposit_gap": 2_000_000.0 + 84_600.0, "cma_gap": 3_000.0, "expected_cma": 10_000_000.0}
    DIVIDENDS = [{"date": "2026-11-20", "ticker": "005930", "name": "삼성전자", "qty": 100.0, "per_share": 1_000.0,
                  "gross": 100_000.0, "amount": 84_600.0, "basis": "schedule"},
                 {"date": "2026-11-21", "ticker": "000660", "name": "SK하이닉스", "qty": None, "per_share": None,
                  "gross": 5_000.0, "amount": 4_230.0, "basis": "rights"}]

    def _compute(self):
        proposals = cfc.suggest(self.RESULT, "2026-12-18", self.DIVIDENDS, cma_days=30)
        auto, rest = cfc.split_auto(proposals)
        return [p["memo"] for p in proposals], [p["memo"] for p in auto], [p["memo"] for p in rest]

    def test_a_stored_memo_does_not_depend_on_the_language(self):
        ko = _with_language("ko", self._compute)
        en = _with_language("en", self._compute)
        self.assertEqual(ko, en)
        memos = ko[0]
        self.assertIn("배당일정 추정: 100주 × 1,000원 − 원천징수 15.4%", memos)
        self.assertIn(cfc.MEMO_RIGHTS, memos)
        self.assertIn(cfc.MEMO_KIS_GAP, memos)
        self.assertEqual(ko[1], [cfc.MEMO_AUTO])                         # the CMA interest, recorded unasked

    def test_display_translates_the_known_forms_only(self):
        tax_free = cfc.schedule_memo(12, 361, tax_free=True)
        withheld = cfc.schedule_memo(1_200, 1_444, tax_free=False)
        for memo in (cfc.MEMO_RIGHTS, cfc.MEMO_KIS_GAP, cfc.MEMO_AUTO, tax_free, withheld, "내가 적은 메모", ""):
            self.assertEqual(cfc.memo_display(memo), memo)              # Korean: as stored
        en = _with_language("en", lambda: [cfc.memo_display(m) for m in (
            cfc.MEMO_RIGHTS, cfc.MEMO_KIS_GAP, cfc.MEMO_AUTO, tax_free, withheld, "내가 적은 메모")])
        self.assertEqual(en, ["KIS rights", "Gap found by the KIS check", "Recorded automatically (KIS check)",
                              "Schedule estimate: 12 sh x 361 KRW (looks tax-free)",
                              "Schedule estimate: 1,200 sh x 1,444 KRW - 15.4% withholding",
                              "내가 적은 메모"])
        self.assertEqual(cfc.memo_display(None), "")

    def test_the_ledger_cell_shows_the_memo_in_the_language(self):
        row = {"kind": "dividend", "name": "삼성전자", "memo": cfc.schedule_memo(100, 1_000, False)}
        detail = {"qty": 100.0, "per_share": 1_000.0}
        self.assertEqual(cfc.ledger_memo(row, detail), "삼성전자 · 배당일정 추정: 100주 × 1,000원 − 원천징수 15.4%")
        self.assertEqual(_with_language("en", lambda: cfc.ledger_memo(row, detail)),
                         "삼성전자 · Schedule estimate: 100 sh x 1,000 KRW - 15.4% withholding")


# ---2. one ledger row per request ---
class TestAddCashFlowOnce(TempDBMixin, unittest.TestCase):

    ROW = {"date": "2026-12-18", "kind": "deposit", "amount": 1_000_000.0, "memo": "급여"}

    def test_the_same_request_saves_once(self):
        first = trade_db.add_cash_flow_once(dict(self.ROW), "req-1")
        again = trade_db.add_cash_flow_once(dict(self.ROW), "req-1")
        self.assertTrue(first[1])
        self.assertEqual(again, (first[0], False))
        self.assertEqual(len(trade_db.load_cash_flows()), 1)

    def test_the_same_request_with_another_row_is_a_conflict(self):
        trade_db.add_cash_flow_once(dict(self.ROW), "req-1")
        with self.assertRaises(trade_db.CashFlowConflict):
            trade_db.add_cash_flow_once(dict(self.ROW, amount=2_000_000.0), "req-1")
        self.assertEqual([f["amount"] for f in trade_db.load_cash_flows()], [1_000_000.0])

    def test_two_requests_may_save_equal_rows(self):
        a = trade_db.add_cash_flow_once(dict(self.ROW), "req-1")
        b = trade_db.add_cash_flow_once(dict(self.ROW), "req-2")
        self.assertTrue(a[1] and b[1])
        self.assertNotEqual(a[0], b[0])
        self.assertEqual(len(trade_db.load_cash_flows()), 2)

    def test_an_ext_key_already_in_the_ledger_is_not_added_again(self):
        trade_db.add_cash_flows([dict(self.ROW, ext_key="kis_check:x")])
        row_id, created = trade_db.add_cash_flow_once(dict(self.ROW, ext_key="kis_check:x"), "req-1")
        self.assertFalse(created)
        self.assertEqual(row_id, trade_db.load_cash_flows()[0]["id"])
        self.assertEqual(len(trade_db.load_cash_flows()), 1)

    def test_a_bad_row_or_no_request_id_writes_nothing(self):
        with self.assertRaises(ValueError):
            trade_db.add_cash_flow_once(dict(self.ROW, amount=0), "req-1")
        with self.assertRaises(ValueError):
            trade_db.add_cash_flow_once(dict(self.ROW), "")
        self.assertEqual(trade_db.load_cash_flows(), [])
        self.assertTrue(trade_db.add_cash_flow_once(dict(self.ROW), "req-1")[1])     # the id was not taken


# ---3. the lot book going back ---
class TestLotBookRewind(unittest.TestCase):

    def test_a_day_before_every_event_holds_nothing(self):
        lot = {"ticker": "005930", "buy_date": "2026-01-10", "qty": 10.0, "buy_price": 100.0, "buy_amount": 1000.0,
               "sell_date": "", "sell_qty": 0.0}
        book = _LotBook([lot], {}, set())
        self.assertNotEqual(book.value("2026-01-15", None)[0], 0.0)
        self.assertEqual(book.value("2026-01-05", None), (0.0, 0.0, 0))


# ---4. the last cum-dividend day with the KRX calendar ---
class TestCumDividendDay(unittest.TestCase):

    # 2025-10-03 .. 10-09: National Foundation Day, Chuseok, Hangul Day (KRX shut).
    SESSIONS = ["2025-09-29", "2025-09-30", "2025-10-01", "2025-10-02", "2025-10-10", "2025-10-13"]

    def test_holidays_count_when_the_sessions_are_given(self):
        self.assertEqual(cfc.cum_dividend_day("2025-10-10"), "2025-10-08")           # weekdays only
        self.assertEqual(cfc.cum_dividend_day("2025-10-10", self.SESSIONS), "2025-10-01")
        from datetime import date
        as_dates = [date.fromisoformat(d) for d in self.SESSIONS]
        self.assertEqual(cfc.cum_dividend_day("2025-10-10", as_dates), "2025-10-01")

    def test_outside_the_sessions_the_old_rule(self):
        self.assertEqual(cfc.cum_dividend_day("2024-12-31", self.SESSIONS), "2024-12-26")

    def test_the_check_reads_the_results_sessions(self):
        trades = [{"ticker": "005930", "company": "삼성전자", "buy_date": "2025-10-02", "qty": 10.0},
                  {"ticker": "005930", "company": "삼성전자", "buy_date": "2025-09-01", "qty": 5.0}]
        sched = {"005930": [{"record_date": "2025-10-10", "pay_date": "2026-11-20", "per_share": 1000.0}]}
        result = {"deposit": float("nan"), "cma": float("nan"), "schedule": sched}
        _check, without = cfc.check_proposals(result, [], trades, "2026-12-18")
        _check, with_cal = cfc.check_proposals(dict(result, sessions=self.SESSIONS), [], trades, "2026-12-18")
        self.assertIn("15주", without[0]["memo"])                       # 10-08: both lots
        self.assertIn("5주", with_cal[0]["memo"])                        # 10-01: the 10-02 buy settles too late
        self.assertNotIn("15주", with_cal[0]["memo"])


# ---5. trade dates ---
class TestTradeDates(TempDBMixin, unittest.TestCase):

    def _rec(self, **kw):
        base = {"company": "삼성전자", "ticker": "005930", "market": "KOSPI", "buy_date": "2026-01-05",
                "buy_price": 100.0, "qty": 1.0, "buy_amount": 100.0}
        base.update(kw)
        return base

    def test_dates_are_stored_as_iso(self):
        trade_db.upsert_trades([self._rec(buy_date="20260105", sell_date="2026.02.03", sell_qty=1.0)])
        t = trade_db.load_all_trades()[0]
        self.assertEqual((t["buy_date"], t["sell_date"]), ("2026-01-05", "2026-02-03"))
        self.assertEqual(t["orig_key"], "삼성전자_2026-01-05_1.0")

    def test_empty_company_or_buy_date_and_bad_dates_are_refused(self):
        for bad in (dict(company=""), dict(company="  "), dict(buy_date=""), dict(buy_date=None),
                    dict(buy_date="2026-13-01"), dict(sell_date="soon")):
            with self.assertRaises(ValueError, msg=str(bad)):
                trade_db.upsert_trade(self._rec(**bad))
        self.assertEqual(trade_db.load_all_trades(), [])

    def test_an_open_lot_keeps_an_empty_sell_date(self):
        trade_db.upsert_trade(self._rec(sell_date=None))
        self.assertEqual(trade_db.load_all_trades()[0]["sell_date"], "")


# ---6. add_trade_once, two connections at once ---
class TestAddTradeOnceConcurrent(TempDBMixin, unittest.TestCase):

    def test_one_request_id_saves_one_trade(self):
        rec = {"company": "삼성전자", "ticker": "005930", "buy_date": "2026-01-05", "qty": 1.0, "buy_price": 1.0}
        barrier = threading.Barrier(4)
        results, errors = [], []

        def go():
            barrier.wait()
            try:
                results.append(trade_db.add_trade_once(dict(rec), "same"))
            except Exception as e:  # kept broad: any error is the test's failure, reported below
                errors.append(e)
        threads = [threading.Thread(target=go) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(created for _k, created in results), [False, False, False, True])
        self.assertEqual(len({k for k, _c in results}), 1)
        self.assertEqual(len(trade_db.load_all_trades()), 1)


# ---8. KOSPI from the close before the first deposit ---
class TestKospiBase(unittest.TestCase):

    def test_the_first_days_kospi_move_is_in(self):
        def row(date, securities, flow=0.0):
            return {"date": date, "securities": securities, "flow": flow, "fx": 1_000.0, "total": securities,
                    "principal": 0.0, "withdrawal": 0.0, "principal_usd": 0.0}
        # 100 deposited on 01-05 and worth 110 at that close: the TWR counts the day.
        daily = chain_twr([row("2026-01-05", 110.0, 100.0), row("2026-01-06", 110.0)])
        kospi = Series({"2026-01-02": 2_000.0, "2026-01-05": 2_200.0, "2026-01-06": 2_200.0})
        s = summary(daily, kospi, "2026")
        self.assertAlmostEqual(s["twr"], 0.10)
        self.assertAlmostEqual(s["kospi"], 0.10)                         # 2,200 / 2,000 (01-02)
        self.assertAlmostEqual(s["kospi_ytd"], 0.10)                     # the history began this year
        self.assertAlmostEqual(s["kospi_usd"], 0.10)


if __name__ == "__main__":
    unittest.main()
