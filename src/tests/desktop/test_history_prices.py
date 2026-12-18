"""tests/test_history_prices.py — Trading History price results and edits
(review_codex.md C10-C12).

C10: a position price fetch's results are applied to the records it was asked
for, never to whatever sits at the same list position when they land.
C11: company/ticker/buy edits reach the record only after the DB write
succeeded. C12: a realtime answer that is only partly there keeps the
failure indicator on.
"""
import pytest
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])


def _rec(key, company, ticker, **extra):
    r = {"orig_key": key, "company": company, "ticker": ticker, "market": "KOSPI",
         "buy_date": "2026-01-01", "buy_price": 100.0, "qty": 1.0, "buy_amount": 100.0,
         "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0,
         "curr_price": 0.0}
    r.update(extra)
    return r


def _res(index, company, ticker, price):
    return {"index": index, "ticker": ticker, "market": "KOSPI", "name": company,
            "curr_price": price, "curr_pl": 0.0, "curr_pl_pct": 0.0,
            "wk1": 1.0, "wk2": 0.0, "mth1": 0.0}


class _TabCase(unittest.TestCase):
    def setUp(self):
        from ui.history_tab import TradingHistoryTab
        self.tab = TradingHistoryTab()
        self.addCleanup(self.tab._settings_save_timer.stop)
        for name in ("_refresh_summary", "_apply_filter"):
            p = patch.object(self.tab, name)
            p.start()
            self.addCleanup(p.stop)

    def start_fetch(self):
        """Run _start_price_fetch with the thread class stubbed; returns the
        request id the thread was given."""
        with patch("ui.history_tab.PositionPriceFetchThread") as cls, \
             patch.object(self.tab, "_track_thread", side_effect=lambda t, attr=None: t):
            self.tab._start_price_fetch()
        return cls.call_args.kwargs["request_id"]


@pytest.mark.ui
class TestPriceResultsFollowTheRecord(_TabCase):
    """C10."""

    def test_delete_during_fetch_does_not_shift_results(self):
        a, b = _rec("A", "A", "AAA"), _rec("B", "B", "BBB")
        self.tab._open_data = [a, b]
        req = self.start_fetch()
        self.tab._open_data = [b]                        # A deleted while the fetch ran
        self.tab._on_prices_ready([_res(0, "A", "AAA", 100.0), _res(1, "B", "BBB", 200.0)], req)
        self.assertEqual((b["company"], b["ticker"], b["curr_price"]), ("B", "BBB", 200.0))
        self.assertEqual(self.tab._open_data, [b])

    def test_record_sold_during_fetch_gets_its_own_price_as_closed(self):
        a, b = _rec("A", "A", "AAA"), _rec("B", "B", "BBB")
        self.tab._open_data = [a, b]
        req = self.start_fetch()
        a.update(sell_date="2026-02-01", sell_price=80.0)   # sell confirmed: open -> closed
        self.tab._open_data = [b]
        self.tab._closed_data = [a]
        self.tab._on_prices_ready([_res(0, "A", "AAA", 100.0), _res(1, "B", "BBB", 200.0)], req)
        self.assertEqual(a["curr_price"], 100.0)
        self.assertAlmostEqual(a["curr_pl_pct"], 25.0)       # vs the sell price
        self.assertEqual(b["curr_price"], 200.0)

    def test_closed_then_open_indexing(self):
        c, o = _rec("C", "C", "CCC", sell_date="2026-02-01", sell_price=50.0), _rec("O", "O", "OOO")
        self.tab._closed_data = [c]
        self.tab._open_data = [o]
        req = self.start_fetch()
        self.tab._on_prices_ready([_res(0, "C", "CCC", 60.0), _res(1, "O", "OOO", 70.0)], req)
        self.assertEqual((c["curr_price"], o["curr_price"]), (60.0, 70.0))
        self.assertAlmostEqual(c["curr_pl_pct"], 20.0)
        self.assertEqual(o["wk1"], 1.0)

    def test_older_run_is_dropped(self):
        a = _rec("A", "A", "AAA")
        self.tab._open_data = [a]
        old = self.start_fetch()
        new = self.start_fetch()
        self.tab._on_prices_ready([_res(0, "A", "AAA", 1.0)], old)
        self.assertEqual(a["curr_price"], 0.0)
        self.tab._on_prices_ready([_res(0, "A", "AAA", 2.0)], new)
        self.assertEqual(a["curr_price"], 2.0)

    def test_record_edited_since_the_request_is_skipped(self):
        a, b = _rec("A", "A", "AAA"), _rec("B", "B", "BBB")
        self.tab._open_data = [a, b]
        req = self.start_fetch()
        a["company"] = "A renamed"
        b["ticker"] = "BBX"
        self.tab._on_prices_ready([_res(0, "A", "AAA", 1.0), _res(1, "B", "BBB", 2.0)], req)
        self.assertEqual((a["company"], a["ticker"], a["curr_price"]), ("A renamed", "AAA", 0.0))
        self.assertEqual((b["company"], b["ticker"], b["curr_price"]), ("B", "BBX", 0.0))

    def test_reloaded_lists_are_not_touched(self):
        self.tab._open_data = [_rec("A", "A", "AAA")]
        req = self.start_fetch()
        fresh = _rec("A", "A", "AAA")                     # same trade, new dict (reload)
        self.tab._open_data = [fresh]
        self.tab._on_prices_ready([_res(0, "A", "AAA", 9.0)], req)
        self.assertEqual(fresh["curr_price"], 0.0)

    def test_thread_echoes_request_id(self):
        from threads.account_threads import PositionPriceFetchThread
        t = PositionPriceFetchThread([""], [""], [""], [0], [0], [0], [True], [True], request_id=7)
        got = []
        t.prices_ready.connect(lambda res, rid: got.append((len(res), rid)))
        with patch("data_fetcher._get_listing_with_norm", side_effect=RuntimeError("offline")), \
             patch("data_fetcher.get_kr_prices", return_value={}):
            t.run()
        self.assertEqual(got, [(1, 7)])


@pytest.mark.ui
class TestTradesAreReadOnly(_TabCase):
    """docs/ui.md 8.54 (user decision 2026-12-03): a double-click or Enter on a
    trade edits nothing; no menu entry or key deletes a trade. 8.138 (user
    direction 2026-12-11): on a stock still held it opens the MA chart, on
    any other it says that trades are read-only."""

    def setUp(self):
        super().setUp()
        self.rec = _rec("K", "Before", "005930", sell_date="2026-02-01", sell_price=110.0)
        self.tab._closed_data = [self.rec]
        self.tab._row_data = [("closed", self.rec), ("monthly", {})]
        self.charts = []
        self.tab.ma_chart_requested.connect(lambda *a: self.charts.append(a))

    def test_double_click_on_any_column_changes_nothing_and_says_why(self):
        before = dict(self.rec)
        msgs = []
        self.tab.status_message.connect(msgs.append)
        with patch("trade_db.upsert_trades") as many, patch("trade_db.upsert_trade") as one:
            for col in range(self.tab._table.columnCount()):
                self.tab._on_cell_double_clicked(0, col)
            self.tab._on_cell_double_clicked(1, 0)                 # a month row: silent
            self.tab._on_cell_double_clicked(5, 0)                 # past the last row: silent
        many.assert_not_called()
        one.assert_not_called()
        self.assertEqual(self.rec, before)
        self.assertEqual(len(msgs), self.tab._table.columnCount())
        self.assertIn("수정할 수 없습니다", msgs[0])
        self.assertEqual(self.charts, [])

    def test_double_click_on_a_held_stock_opens_its_chart(self):
        held = _rec("H", "Held", "005930")
        before = dict(held)
        self.tab._open_data = [held]
        self.tab._row_data = [("open", held), ("monthly", {}), ("closed", self.rec)]
        msgs = []
        self.tab.status_message.connect(msgs.append)
        self.tab._on_cell_double_clicked(0, 5)
        self.tab._on_cell_double_clicked(1, 0)                     # a month row: nothing
        self.assertEqual(self.charts, [("005930", "Held", "KOSPI")])
        self.assertIn("이평 차트", msgs[0])
        self.tab._on_cell_double_clicked(2, 0)                     # a sold lot of the held stock
        self.assertEqual(self.charts[1:], [("005930", "Before", "KOSPI")])
        self.assertEqual(held, before)

    def test_no_cell_editor_opens(self):
        """Qt's own in-place editor: the table must have no edit trigger, and a
        real double-click must leave no editor behind."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QAbstractItemView, QLineEdit
        from ui.history_table import fill_table_rows
        held = _rec("H", "Held", "005930", wk1=0.0, wk2=0.0, mth1=0.0)
        self.tab._open_data, self.tab._closed_data = [held], []
        tbl = self.tab._table
        self.tab._row_data = fill_table_rows(tbl, [("open", held)])     # _TabCase stubs _apply_filter
        self.assertEqual(tbl.editTriggers(), QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tab.resize(1600, 600)
        self.tab.show()
        app.processEvents()
        pos = tbl.visualItemRect(tbl.item(0, 2)).center()
        QTest.mouseClick(tbl.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        QTest.mouseDClick(tbl.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        self.assertEqual(tbl.viewport().findChildren(QLineEdit), [])
        self.assertEqual(self.charts, [("005930", "Held", "KOSPI")])

    def test_no_delete_in_the_menu_or_on_the_delete_key(self):
        import trade_db
        from PyQt6.QtGui import QKeySequence, QShortcut
        self.assertFalse(hasattr(trade_db, "delete_trade"))
        self.assertFalse(hasattr(self.tab, "_delete_selected_trades"))
        delete = QKeySequence(QKeySequence.StandardKey.Delete)
        self.assertFalse([sc for sc in self.tab._table.findChildren(QShortcut) if sc.key() == delete])
        with patch("ui.history_tab.QMenu") as menu_cls,                 patch.object(self.tab, "_selected_trade_records", return_value=[("open", self.rec)]):
            menu_cls.return_value.exec.return_value = None
            self.tab._on_table_context_menu(self.tab._table.rect().center())
        labels = [c.args[0] for c in menu_cls.return_value.addAction.call_args_list]
        self.assertEqual(labels, ["종목 거래 이력"])


class TestRealtimePartialFailure(unittest.TestCase):
    """C12."""

    def _run(self, kr, us):
        from threads.realtime import RealtimePriceThread
        t = RealtimePriceThread(["005930"], ["AAPL"])
        failures, fetched = [], []
        t.failed.connect(failures.append)
        t.prices_fetched.connect(lambda p, complete: fetched.append((p, complete)))
        with patch("data_fetcher.get_kr_prices", **kr), \
             patch("data_fetcher.fetch_us_realtime_prices", **us), \
             patch("data_fetcher.get_usd_krw_rate", return_value=1400.0):
            t.run()
        return failures, fetched

    def test_kr_ok_us_raises(self):
        failures, fetched = self._run({"return_value": {"005930": 100.0}},
                                      {"side_effect": RuntimeError("US unavailable")})
        self.assertEqual(failures, ["US unavailable"])
        self.assertEqual(fetched, [({"005930": 100.0}, False)])

    def test_kr_ok_us_empty(self):
        failures, fetched = self._run({"return_value": {"005930": 100.0}}, {"return_value": {}})
        self.assertEqual(failures, ["미국 시세를 받지 못함 (Yahoo)"])
        self.assertEqual(fetched, [({"005930": 100.0}, False)])

    def test_kr_empty_us_ok(self):
        failures, fetched = self._run({"return_value": {}}, {"return_value": {"AAPL": 2.0}})
        self.assertEqual(failures, ["국내 시세를 받지 못함 (Naver/KIS)"])
        self.assertEqual(fetched, [({"AAPL": 2800.0}, False)])

    def test_both_ok_and_a_missing_name_is_not_a_failure(self):
        from threads.realtime import RealtimePriceThread
        t = RealtimePriceThread(["005930", "000660"], ["AAPL"])
        failures, fetched = [], []
        t.failed.connect(failures.append)
        t.prices_fetched.connect(lambda p, complete: fetched.append(complete))
        with patch("data_fetcher.get_kr_prices", return_value={"005930": 1.0}), \
             patch("data_fetcher.fetch_us_realtime_prices", return_value={"AAPL": 1.0}), \
             patch("data_fetcher.get_usd_krw_rate", return_value=1400.0):
            t.run()
        self.assertEqual((failures, fetched), ([], [True]))

    @pytest.mark.ui
    def test_partial_answer_is_applied_but_does_not_clear_the_failure(self):
        from ui.history_tab import TradingHistoryTab
        tab = TradingHistoryTab()
        self.addCleanup(tab._settings_save_timer.stop)
        rec = _rec("K", "Samsung", "005930")
        tab._open_data = [rec]
        oks = []
        tab.price_refresh_ok.connect(lambda: oks.append(1))
        with patch.object(tab, "_refresh_summary"), patch.object(tab, "_apply_filter"):
            tab._on_realtime_prices_fetched({"005930": 123.0}, False)
            self.assertEqual((rec["curr_price"], oks), (123.0, []))
            tab._on_realtime_prices_fetched({"005930": 124.0}, True)   # next full answer clears it
        self.assertEqual((rec["curr_price"], oks), (124.0, [1]))


if __name__ == "__main__":
    unittest.main()
