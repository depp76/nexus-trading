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
import unittest
from unittest.mock import patch

import polars as pl
from PyQt6.QtWidgets import QApplication

import trade_db
from portfolio.assets_calc import (
    build,
)

app = QApplication.instance() or QApplication([])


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
                    patch("services.account.get_historical_data", return_value=index), \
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
