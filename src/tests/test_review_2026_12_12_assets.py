"""tests/test_review_2026_12_12_assets.py — the code review of 2026-12-12 on
Total Asset's maths (portfolio.assets_calc):

1. the TWR chain takes a net deposit at the start of its day (it is invested
   the same day) and a net withdrawal at the close, and counts the first
   deposit's own day;
2. a closed week is not frozen, nor held against its snapshot, when the
   trading calendar (KOSPI's daily history) is missing or does not reach it;
3. a deposit-interest payment, which spreads back over the days since the
   payment before it, is no difference to the closed weeks' snapshots.
No network; temporary DB."""
import pytest
import datetime as dt
import sqlite3
import unittest
from unittest.mock import patch

import polars as pl
from PyQt6.QtWidgets import QApplication

import trade_db
from portfolio.assets_calc import (
    Series, build, calendar_gaps, chain_twr, reconcile_snapshots, snapshot_accrued, snapshot_differs, snapshot_of,
    week_key,
)

app = QApplication.instance() or QApplication([])


def _row(date, securities, flow=0.0, fx=None, accrued=0.0):
    return {"date": date, "securities": securities, "flow": flow, "fx": fx, "accrued": accrued}


def _weekdays(first: str, last: str) -> list[str]:
    day, end, out = dt.date.fromisoformat(first), dt.date.fromisoformat(last), []
    while day <= end:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += dt.timedelta(days=1)
    return out


def _deposit(date, amount, id_=1):
    return {"id": id_, "date": date, "kind": "deposit", "amount": amount, "source": "manual"}


def _lot(ticker, date, price, qty):
    return {"ticker": ticker, "market": "KOSPI", "buy_date": date, "buy_price": price, "qty": qty,
            "buy_amount": price * qty, "sell_date": "", "sell_qty": 0.0, "sell_amount": 0.0}


# ---1. the TWR chain ---
class TestTwrFlowTiming(unittest.TestCase):

    def test_a_large_deposit_on_a_small_balance(self):
        # 5,000 held; 100,000,000 deposited and bought the same day, +1% at the
        # close. Taken at the close, the 1,000,000 was divided by 5,000: +20,000%.
        daily = chain_twr([_row("2026-01-05", 5_000.0, 5_000.0),
                           _row("2026-01-06", 5_000.0 + 101_000_000.0, 100_000_000.0)])
        self.assertAlmostEqual(daily[0]["twr"], 0.0)
        self.assertAlmostEqual(daily[1]["twr"], 1_000_000.0 / 100_005_000.0)
        self.assertLess(daily[1]["twr"], 0.0101)

    def test_the_first_deposits_day_counts(self):
        # Deposited and bought on the first day, +2% at its close: 2%, not 0.
        daily = chain_twr([_row("2026-01-05", 102.0, 100.0), _row("2026-01-06", 102.0)])
        self.assertAlmostEqual(daily[0]["twr"], 0.02)
        self.assertAlmostEqual(daily[1]["twr"], 0.02)

    def test_a_deposit_as_large_as_the_balance_blends(self):
        # 100,000,000 held flat; 100,000,000 more bought at once, +3% on it:
        # 3,000,000 over the 200,000,000 the day worked with.
        daily = chain_twr([_row("2026-01-05", 100_000_000.0, 100_000_000.0),
                           _row("2026-01-06", 203_000_000.0, 100_000_000.0)])
        self.assertAlmostEqual(daily[1]["twr"], 0.015)

    def test_a_withdrawal_leaves_at_the_close(self):
        # 200 held, +5% on the day, then 100 out: (110 + 100) / 200.
        daily = chain_twr([_row("2026-01-05", 200.0, 200.0), _row("2026-01-06", 110.0, -100.0)])
        self.assertAlmostEqual(daily[1]["twr"], 0.05)

    def test_usd_takes_the_deposit_at_the_days_rate(self):
        daily = chain_twr([_row("2026-01-05", 1_020.0, 1_000.0, fx=1_000.0),              # +2%, first day
                           _row("2026-01-06", 1_020.0 + 2_500.0, 2_500.0, fx=1_250.0)])    # flat in won
        self.assertAlmostEqual(daily[0]["twr_usd"], 0.02)
        self.assertAlmostEqual(daily[1]["twr"], 0.02)
        # 1.02 USD held + 2 USD in at 1,250; 3,520 won = 2.816 USD at the close.
        self.assertAlmostEqual((1 + daily[1]["twr_usd"]) / 1.02, 2.816 / 3.02)
        # A day without a rate carries the USD growth over.
        daily = chain_twr([_row("2026-01-05", 100.0, 100.0, fx=1_000.0), _row("2026-01-06", 110.0),
                           _row("2026-01-07", 121.0, fx=1_000.0)])
        self.assertEqual([round(r["twr_usd"], 6) for r in daily], [0.0, 0.0, 0.0])
        self.assertAlmostEqual(daily[2]["twr"], 0.21)

    def test_a_deposit_into_an_emptied_account_counts(self):
        # Only accruing interest left (code review 2026-12-09: no chaining on
        # it), then new money bought the same day, +1%.
        daily = chain_twr([_row("2026-01-05", 1_000.0, 1_000.0),
                           _row("2026-01-06", 0.5, -1_000.0, accrued=0.5),
                           _row("2026-01-07", 1.0, accrued=1.0),                 # the accrual alone doubles
                           _row("2026-01-08", 1.5 + 1_010.0, 1_000.0, accrued=1.5)])
        self.assertAlmostEqual(daily[1]["twr"], 0.0005)
        self.assertAlmostEqual(daily[2]["twr"], 0.0005)
        self.assertAlmostEqual((1 + daily[3]["twr"]) / (1 + daily[2]["twr"]), 1_011.5 / 1_001.0)

    def test_no_money_adds_nothing(self):
        daily = chain_twr([_row("2026-01-05", 0.0), _row("2026-01-06", 0.0), _row("2026-01-07", 100.0, 100.0)])
        self.assertEqual([r["twr"] for r in daily], [0.0, 0.0, 0.0])

    def test_through_build(self):
        cal = _weekdays("2026-01-05", "2026-01-07")
        flows = [_deposit("2026-01-05", 5_000.0), _deposit("2026-01-06", 100_000_000.0, 2)]
        out = build({"flows": flows, "trades": [_lot("AAA", "2026-01-06", 100_000.0, 1_000.0)],
                     "prices": {"AAA": {"2026-01-05": 100_000.0, "2026-01-06": 101_000.0, "2026-01-07": 101_000.0}},
                     "kospi": dict.fromkeys(cal, 100.0), "fx": {}}, "2026-01-07")
        self.assertAlmostEqual(out["summary"]["twr"], 1_000_000.0 / 100_005_000.0)


# ---2. the trading calendar ---
CAL = _weekdays("2026-01-05", "2026-01-16")
FLOWS = [_deposit("2026-01-05", 1_000_000.0), _deposit("2026-01-07", 500_000.0, 2)]
TRADES = [_lot("AAA", "2026-01-07", 100.0, 10_000.0)]
PRICES = {"AAA": {d: 100.0 + i for i, d in enumerate(CAL)}}
KOSPI = {d: 3_000.0 + i for i, d in enumerate(CAL)}


def _inputs(**over):
    return {"flows": FLOWS, "trades": TRADES, "prices": PRICES, "kospi": KOSPI, "fx": {}, **over}


class TestCalendarGuard(unittest.TestCase):

    def setUp(self):
        trade_db.init_db()

    def test_a_full_calendar_freezes_the_week_as_before(self):
        out = build(_inputs(), "2026-01-16")
        self.assertEqual([(n["week"], n["date"]) for n in out["snapshot_new"]], [("2026-W02", "2026-01-09")])
        self.assertFalse(out["kospi_missing"])
        self.assertEqual(out["calendar_gaps"], [])
        self.assertEqual([w["calendar_gap"] for w in out["weekly"]], [False, False])

    def test_an_empty_kospi_freezes_nothing(self):
        # The valuation days shrink to the ledger's and the trades' own: the
        # week "ended" on Wednesday 01-07 and was saved at that day's value.
        out = build(_inputs(kospi={}), "2026-01-16")
        self.assertEqual(out["weekly"][0]["date"], "2026-01-07")
        self.assertEqual(out["snapshot_new"], [])
        self.assertTrue(out["kospi_missing"])
        self.assertEqual(out["calendar_gaps"], ["2026-W02"])
        # The thread's flag alone does it too (its live point is no calendar).
        out = build(_inputs(kospi={"2026-01-16": 3_000.0}, kospi_missing=True), "2026-01-16")
        self.assertEqual(out["snapshot_new"], [])
        self.assertTrue(out["kospi_missing"])
        self.assertFalse(build({}, "2026-01-16")["kospi_missing"])              # nothing recorded: nothing to say

    def test_a_saved_week_is_not_held_against_a_row_without_a_calendar(self):
        good = build(_inputs(), "2026-01-16")
        saved = {s["week"]: s for s in good["snapshot_new"]}
        out = build(_inputs(kospi={}, snapshots=saved), "2026-01-16")
        self.assertEqual(out["snapshot_diffs"], {})                             # 마감 갱신 must not overwrite it
        self.assertEqual(out["snapshot_accrued"], {})

    def test_a_calendar_that_does_not_reach_the_week(self):
        # Only today's live point: no session in the closed week, none before it.
        out = build(_inputs(kospi={"2026-01-16": 3_010.0}), "2026-01-16")
        self.assertEqual((out["snapshot_new"], out["calendar_gaps"]), ([], ["2026-W02"]))
        # KOSPI stops on Tuesday 01-06; AAA's series goes on to Friday 01-09.
        short = {d: v for d, v in KOSPI.items() if d <= "2026-01-06" or d >= "2026-01-12"}
        out = build(_inputs(kospi=short), "2026-01-16")
        self.assertEqual(out["weekly"][0]["date"], "2026-01-07")                # the trade's day, not the Friday
        self.assertEqual((out["snapshot_new"], out["calendar_gaps"]), ([], ["2026-W02"]))

    def test_a_week_of_holidays_is_not_a_gap(self):
        weekly = [{"date": "2026-01-14"}]                                       # a ledger entry on a holiday
        kospi = Series({"2026-01-09": 1.0, "2026-01-19": 1.0})
        self.assertEqual(calendar_gaps(weekly, kospi, []), {"2026-W03": False})
        self.assertEqual(calendar_gaps(weekly, kospi, ["2026-01-15"]), {"2026-W03": True})    # a KR stock traded
        self.assertEqual(calendar_gaps(weekly, Series({"2026-01-09": 1.0}), []), {"2026-W03": True})
        self.assertEqual(calendar_gaps(weekly, Series({}), []), {"2026-W03": True})

    def test_reconcile_skips_a_marked_row(self):
        row = dict(build(_inputs(), "2026-01-16")["weekly"][0])
        self.assertEqual(len(reconcile_snapshots([row], {}, "2026-01-16")[0]), 1)
        row["calendar_gap"] = True
        other = {"2026-W02": dict(snapshot_of(row), total=1.0)}
        self.assertEqual(reconcile_snapshots([row], {}, "2026-01-16"), ([], {}))
        self.assertEqual(reconcile_snapshots([row], other, "2026-01-16"), ([], {}))

    @pytest.mark.ui
    def test_the_thread_reports_an_empty_kospi(self):
        from threads.account_threads import AssetTrendThread

        def run(index):
            got = {}
            t = AssetTrendThread()
            t.finished.connect(lambda r, e: got.update(r=r, e=e))
            with patch.object(trade_db, "load_cash_flows", return_value=FLOWS), \
                    patch.object(trade_db, "load_all_trades", return_value=[]), \
                    patch.object(trade_db, "load_split_factors", return_value={}), \
                    patch.object(trade_db, "load_weekly_snapshots", return_value={}), \
                    patch("threads.account_threads.get_historical_data", return_value=index), \
                    patch("data_fetcher.get_usd_krw_base_history", return_value={"2026-01-05": 1480.0}), \
                    patch("data_fetcher.get_usd_krw_history", return_value=pl.DataFrame()), \
                    patch("data_fetcher.get_kr_index_prices", return_value={"KOSPI": 3_050.0}):
                t.run()
            self.assertEqual(got["e"], "")
            return got["r"]
        r = run(pl.DataFrame())
        self.assertTrue(r["kospi_missing"])
        self.assertEqual(list(r["kospi"].values()), [3_050.0])                  # the live point alone
        self.assertEqual(build(r, dt.date.today().isoformat())["snapshot_new"], [])
        r = run(pl.DataFrame({"Date": [dt.date(2026, 1, 5)], "Close": [3_000.0]}))
        self.assertFalse(r["kospi_missing"])

    @pytest.mark.ui
    def test_the_tab_saves_nothing_and_says_so(self):
        from ui.assets_tab import COL, TradingRecordTab
        tab = TradingRecordTab()
        said = []
        tab.status_message.connect(said.append)
        tab.show_result(build(_inputs(kospi={}), "2026-01-16"), auto=True)      # the 60 s tick
        self.assertEqual(trade_db.load_weekly_snapshots(), {})
        self.assertEqual(len(said), 1)
        self.assertIn("KOSPI 일봉을 읽지 못함", said[0])
        self.assertTrue(tab._resnap_btn.isHidden())
        rows = {tab._table.item(r, COL["date"]).text(): r for r in range(tab._table.rowCount())}
        self.assertIn("저장 · 비교하지 않음", tab._table.item(rows["2026-01-07"], COL["date"]).toolTip())
        tab.show_result(build(_inputs(kospi={}), "2026-01-16"), auto=True)      # the same again: said once
        self.assertEqual(len(said), 1)
        tab.show_result(build(_inputs(), "2026-01-16"), auto=True)              # the calendar is back
        self.assertEqual(set(trade_db.load_weekly_snapshots()), {"2026-W02"})
        self.assertEqual(trade_db.load_weekly_snapshots()["2026-W02"]["date"], "2026-01-09")
        self.assertEqual(len(said), 1)


# ---3. accrued interest and the snapshots ---
LONG_CAL = _weekdays("2026-01-05", "2026-04-17")
LONG_KOSPI = dict.fromkeys(LONG_CAL, 3_000.0)
TODAY = "2026-04-20"                                                            # the Monday after: 15 closed weeks
INTEREST = {"id": 5, "date": "2026-04-17", "kind": "interest", "amount": 30_000.0, "source": "kis_check"}


def _long(flows, snapshots=None):
    return build({"flows": flows, "trades": [], "prices": {}, "kospi": LONG_KOSPI, "fx": {},
                  "snapshots": snapshots or {}}, TODAY)


class TestAccruedInSnapshots(unittest.TestCase):

    def setUp(self):
        trade_db.init_db()
        self.flows = [_deposit("2026-01-05", 10_000_000.0)]
        first = _long(self.flows)
        self.saved = {s["week"]: s for s in first["snapshot_new"]}

    def test_an_interest_payment_is_no_difference(self):
        self.assertEqual(len(self.saved), 15)
        self.assertEqual({s["accrued"] for s in self.saved.values()}, {0.0})
        out = _long(self.flows + [INTEREST], self.saved)
        # Every closed week's total rose by its share of the 30,000 ...
        w = {week_key(r["date"]): r for r in out["weekly"]}
        self.assertGreater(w["2026-W03"]["total"], self.saved["2026-W03"]["total"] + 1_000)
        self.assertAlmostEqual(w["2026-W16"]["total"], self.saved["2026-W16"]["total"] + 30_000)
        # ... and none of them differs: the rise is all accrued interest.
        self.assertEqual(out["snapshot_diffs"], {})
        self.assertEqual(out["snapshot_accrued"], {})

    def test_a_real_change_still_differs(self):
        late = self.flows + [INTEREST, _deposit("2026-03-11", 100.0, 9)]
        out = _long(late, self.saved)
        self.assertEqual(sorted(out["snapshot_diffs"]), [f"2026-W{n:02d}" for n in range(11, 17)])
        # A snapshot taken with interest in it compares the same way.
        with_interest = {s["week"]: s for s in _long(self.flows + [INTEREST])["snapshot_new"]}
        self.assertGreater(with_interest["2026-W10"]["accrued"], 0)
        more = self.flows + [dict(INTEREST, amount=45_000.0)]
        self.assertEqual(_long(more, with_interest)["snapshot_diffs"], {})

    def test_a_snapshot_from_before_the_column(self):
        legacy = {k: dict(v, accrued=None) for k, v in self.saved.items()}
        # Unchanged records: nothing differs at the upgrade, and each takes its row's accrued.
        out = _long(self.flows, legacy)
        self.assertEqual(out["snapshot_diffs"], {})
        self.assertEqual(out["snapshot_accrued"], dict.fromkeys(legacy, 0.0))
        # Not filled yet, it is compared on the whole total, as it always was.
        out = _long(self.flows + [INTEREST], legacy)
        self.assertEqual(len(out["snapshot_diffs"]), 15)
        self.assertEqual(out["snapshot_accrued"], {})
        row = out["weekly"][3]
        self.assertTrue(snapshot_differs(legacy[week_key(row["date"])], row))
        self.assertFalse(snapshot_differs(self.saved[week_key(row["date"])], row))
        self.assertEqual(snapshot_accrued([row], {}, TODAY), {})

    def test_the_column_is_added_to_an_old_table(self):
        with trade_db._open() as conn:
            with conn:
                conn.execute("DROP TABLE weekly_snapshots")
                conn.execute("""CREATE TABLE weekly_snapshots (week TEXT PRIMARY KEY, date TEXT NOT NULL,
                    total REAL NOT NULL, principal REAL NOT NULL, withdrawal REAL NOT NULL, securities REAL NOT NULL,
                    stocks REAL NOT NULL, cash REAL NOT NULL, cma REAL NOT NULL, cum_pl REAL NOT NULL,
                    twr REAL NOT NULL, saved_at TEXT NOT NULL)""")
                conn.execute("INSERT INTO weekly_snapshots VALUES ('2026-W02', '2026-01-09', 10, 10, 0, 10, 0, 10, 0, "
                             "0, 0, '2026-01-12 09:00:00')")
        with self.assertRaises(sqlite3.OperationalError):
            trade_db.load_weekly_snapshots()
        trade_db.init_db()
        trade_db.init_db()                                                      # twice: the column is added once
        old = trade_db.load_weekly_snapshots()["2026-W02"]
        self.assertIsNone(old["accrued"])
        self.assertEqual((old["total"], old["saved_at"]), (10.0, "2026-01-12 09:00:00"))
        trade_db.save_weekly_snapshots([self.saved["2026-W03"], dict(self.saved["2026-W04"], accrued=7.5)])
        trade_db.fill_snapshot_accrued({"2026-W02": 2.5, "2026-W04": 99.0})
        got = trade_db.load_weekly_snapshots()
        self.assertEqual([got[k]["accrued"] for k in ("2026-W02", "2026-W03", "2026-W04")], [2.5, 0.0, 7.5])
        self.assertEqual(got["2026-W02"]["saved_at"], "2026-01-12 09:00:00")    # filled, not saved again

    @pytest.mark.ui
    def test_the_tab_fills_old_snapshots_and_stays_quiet_after_a_payment(self):
        from ui.assets_tab import TradingRecordTab
        trade_db.save_weekly_snapshots([{k: v for k, v in s.items() if k != "accrued"} for s in self.saved.values()])
        self.assertEqual({s["accrued"] for s in trade_db.load_weekly_snapshots().values()}, {None})
        tab = TradingRecordTab()
        tab.show_result(_long(self.flows, trade_db.load_weekly_snapshots()))
        stored = trade_db.load_weekly_snapshots()
        self.assertEqual({s["accrued"] for s in stored.values()}, {0.0})
        self.assertEqual({s["accrued"] for s in tab._result["snapshots"].values()}, {0.0})
        tab.show_result(_long(self.flows + [INTEREST], stored), auto=True)
        self.assertTrue(tab._resnap_btn.isHidden())
        self.assertEqual(trade_db.load_weekly_snapshots(), stored)              # nothing rewritten


if __name__ == "__main__":
    unittest.main()
