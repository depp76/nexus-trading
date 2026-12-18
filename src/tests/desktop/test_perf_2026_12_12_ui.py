"""Performance review 2026-12-12 (code review/codex.md, gemini.md), UI tabs and
tables: each change keeps the old results (same rows, order, filter outcome,
overlay, chart) and does less work, counted here."""
import pytest
import os
import random
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from ui.universe_columns import COL_IDENTITY, COL_PRICE, _RANGE_FILTER_COLS  # noqa: E402
from ui.universe_table import StockTable  # noqa: E402
from ui.universe_views import matches  # noqa: E402

_RANGE_COLS = set(_RANGE_FILTER_COLS.values())


def _row(i, rnd):
    """A Universe row with gaps: missing changes, no 52W range, a US cap, a
    loss-making PER, bp-mode yields, duplicated prices (sort ties)."""
    price = rnd.choice([100.0, 200.0, 300.0, rnd.uniform(50, 500)])
    changes = {k: (None if rnd.random() < 0.15 else rnd.uniform(-20, 20))
               for k in ("1d", "1w", "2w", "1m", "3m", "6m")}
    if rnd.random() < 0.8:
        changes["52w_low"], changes["52w_high"] = price * 0.7, price * 1.2
    if rnd.random() < 0.2:
        changes["reversal"] = {"code": rnd.choice([1, 2]), "date": "2026-12-11", "prev_date": "2026-12-10",
                               "high": 2.0, "prev_high": 1.0, "close": 1.0, "prev_close": 2.0,
                               "volume": 2.0, "prev_volume": 1.0, "prev_low": 1.0}
    row = {"name": f"N{rnd.randrange(40):02d}", "ticker": f"{i:06d}",
           "market": rnd.choice(["KOSPI", "KOSDAQ", "NASDAQ 100"]),
           "market_cap": rnd.choice([0, rnd.randint(1, 10 ** 5) * 10 ** 8]),
           "trailing_per": rnd.choice([None, rnd.uniform(-10, 90)]),
           "forward_per": rnd.choice([None, rnd.uniform(1, 40)]),
           "trailing_pbr": rnd.uniform(0.1, 6), "price": price, "currency": "",
           "change_mode": rnd.choice(["pct", "pct", "pct", "bp"]), "changes": changes,
           "ma20_div": rnd.choice([0.0, rnd.uniform(80, 120)])}
    if row["market"] == "NASDAQ 100":
        row.update(currency="$", usd_price=price / 1400)
    return row


def _data(n=120, seed=5):
    rnd = random.Random(seed)
    return [_row(i, rnd) for i in range(n)]


def _order(table):
    return [table.item(r, COL_IDENTITY).data(Qt.ItemDataRole.UserRole)["ticker"] for r in range(table.rowCount())]


def _overlay_matches(test, table):
    main = [table.item(r, 0).text() for r in range(table.rowCount())]
    frozen = [table._frozen.item(r, 0).text() for r in range(table._frozen.rowCount())]
    test.assertEqual(frozen, main)
    test.assertEqual([table._frozen.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in range(table.rowCount())],
                     [table.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in range(table.rowCount())])
    test.assertEqual([table._frozen.isRowHidden(r) for r in range(table.rowCount())],
                     [table.isRowHidden(r) for r in range(table.rowCount())])


STATES = [
    {"search": "n1"},
    {"search": "00004", "status": "On"},
    {"market": ["KOSPI"], "ranges": {"tper": [0, 12]}},
    {"ranges": {"cap": [100, None], "w1": [None, 5]}},
    {"ranges": {"chg": [-2, 2], "range52w": [50, None]}},
    {"ranges": {"reversal": [1, None]}},
    {"ranges": {"tper": [None, None], "ma20div": [100, None]}},
    {"market": ["KOSDAQ", "NASDAQ 100"], "search": "N0", "ranges": {"m6": [0, None], "fper": [None, 20]}},
]


@pytest.mark.ui
class TestUniverseFilter(unittest.TestCase):
    """codex P1 universe_table.py:1050 / gemini P0 apply_col_filters."""

    def setUp(self):
        self.table = StockTable()
        self.table.load_data(_data(), {"000003": "On", "000040": "On", "000007": "Tg"})

    def _apply(self, st):
        self.table.apply_col_filters(st.get("search", ""), status=st.get("status", ""),
                                     market=st.get("market", "ALL"), ranges=st.get("ranges"))

    def test_rows_shown_are_those_of_every_column_read(self):
        # The old path read every range column per row (row_values() without keys).
        for st in STATES:
            self._apply(st)
            state = {"market": st.get("market", "ALL"), "status": st.get("status", ""),
                     "search": st.get("search", ""), "ranges": st.get("ranges") or {}}
            expected = [not matches(self.table.row_values(r), state) for r in range(self.table.rowCount())]
            self.assertEqual([self.table.isRowHidden(r) for r in range(self.table.rowCount())], expected, st)
            _overlay_matches(self, self.table)

    def test_a_name_search_reads_no_range_cell(self):
        reads = []
        real = self.table.item

        def item(r, c):
            reads.append(c)
            return real(r, c)
        with patch.object(self.table, "item", side_effect=item):
            self.table.apply_col_filters("N1")
        self.assertFalse(_RANGE_COLS & set(reads))
        reads.clear()
        with patch.object(self.table, "item", side_effect=item):
            self.table.apply_col_filters("", ranges={"tper": [0, 12]})
        self.assertEqual(_RANGE_COLS & set(reads), {_RANGE_FILTER_COLS["tper"]})

    def test_filtering_does_not_resort(self):
        table = self.table
        table._filter_header.setSortIndicator(COL_PRICE, Qt.SortOrder.DescendingOrder)
        app.processEvents()
        before = _order(table)
        with patch.object(table, "setSortingEnabled") as toggle, \
                patch.object(table.model(), "sort", wraps=table.model().sort) as sort:
            table.apply_col_filters("N2")
        toggle.assert_not_called()
        sort.assert_not_called()
        self.assertEqual(_order(table), before)

    def test_the_old_resort_would_not_have_moved_a_row(self):
        # Why dropping the off/on toggle shows the same order: the table is
        # always in its sort order when a filter runs, ties included (duplicate
        # prices, statuses written under an identity-column sort).
        table = self.table
        data = _data()
        rnd = random.Random(9)
        for col, order in ((COL_PRICE, Qt.SortOrder.AscendingOrder), (COL_IDENTITY, Qt.SortOrder.DescendingOrder)):
            table._filter_header.setSortIndicator(col, order)
            app.processEvents()
            for _ in range(5):
                idx = set(rnd.sample(range(len(data)), 8))
                for i in idx:
                    data[i] = dict(data[i], price=rnd.choice([100.0, 200.0, data[i]["price"] * 1.01]))
                table.update_changed_rows(data, idx)
                table.update_row_statuses({data[i]["ticker"]: rnd.choice(["On", "Tg", "-"]) for i in idx})
                table.apply_col_filters("N")
                shown = _order(table)
                table.setSortingEnabled(False)          # the old apply_col_filters' toggle
                table.setSortingEnabled(True)
                self.assertEqual(_order(table), shown)


@pytest.mark.ui
class TestFrozenOverlay(unittest.TestCase):
    """codex P1 universe_table.py:815 / gemini P0 _sync_frozen_column."""

    def setUp(self):
        self.data = _data(200, seed=11)
        self.table = StockTable()
        self.table.load_data(self.data)
        self.table._filter_header.setSortIndicator(COL_PRICE, Qt.SortOrder.AscendingOrder)
        app.processEvents()

    def _count_overlay_writes(self, fn):
        real = self.table._frozen.setItem
        with patch.object(self.table._frozen, "setItem", side_effect=real) as write:
            fn()
        return write.call_count

    def test_a_tick_rewrites_only_the_rows_that_moved_or_changed(self):
        table, data = self.table, self.data
        i = next(k for k, r in enumerate(data) if r["price"] == 100.0 and r["currency"] == ""
                 and r["change_mode"] == "pct")
        data[i] = dict(data[i], price=9999.0, name="ZZ moved")        # moves to the bottom of a price sort
        before = _order(table)

        def tick():
            table.update_changed_rows(data, {i})
            table.apply_col_filters("N")
        writes = self._count_overlay_writes(tick)
        moved = sum(a != b for a, b in zip(before, _order(table)))
        self.assertGreater(moved, 0)
        self.assertLessEqual(writes, moved)            # the old sync wrote every row twice (2 x 200)
        _overlay_matches(self, table)

    def test_a_search_writes_no_overlay_cell(self):
        self.assertEqual(self._count_overlay_writes(lambda: self.table.apply_col_filters("N3")), 0)
        _overlay_matches(self, self.table)
        self.assertEqual(self._count_overlay_writes(lambda: self.table.apply_col_filters("")), 0)
        _overlay_matches(self, self.table)

    def test_a_header_sort_still_resyncs_the_overlay(self):
        table = self.table
        table.apply_col_filters("N1")
        table.sortItems(COL_IDENTITY, Qt.SortOrder.DescendingOrder)
        app.processEvents()                          # the deferred sync after a header sort
        _overlay_matches(self, table)

    def test_overlay_repaints_are_held_while_it_syncs(self):
        table = self.table
        seen = []
        real = table._frozen.setItem

        def write(*a):
            seen.append(table._frozen.updatesEnabled())
            return real(*a)
        table._frozen.setItem(0, 0, None)            # one stale mirror cell
        with patch.object(table._frozen, "setItem", side_effect=write):
            table._sync_frozen_column()
        self.assertEqual(seen, [False])
        self.assertTrue(table._frozen.updatesEnabled())
        _overlay_matches(self, table)


@pytest.mark.ui
class TestRowStatuses(unittest.TestCase):
    """gemini P0: sync_held_tickers marked each ticker with its own row scan and overlay sync."""

    def test_batch_equals_one_by_one(self):
        data = _data(150, seed=3)
        statuses = {r["ticker"]: s for r, s in zip(data[::7], ["On", "Tg", "-"] * 10)}
        one, batch = StockTable(), StockTable()
        for t in (one, batch):
            t.load_data(data)
            t.sortItems(COL_IDENTITY, Qt.SortOrder.AscendingOrder)       # a status write can move a row here
        for ticker, status in statuses.items():
            one.update_row_status(ticker, status)
        with patch.object(batch, "_sync_frozen_column", wraps=batch._sync_frozen_column) as sync:
            batch.update_row_statuses(statuses)
        self.assertEqual(sync.call_count, 1)
        self.assertEqual([batch.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in range(batch.rowCount())],
                         [one.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in range(one.rowCount())])
        _overlay_matches(self, batch)

    def test_unknown_tickers_change_nothing(self):
        table = StockTable()
        table.load_data(_data(10))
        with patch.object(table, "_sync_frozen_column") as sync:
            table.update_row_statuses({"NOPE": "On"})
            table.update_row_statuses({})
        sync.assert_not_called()


class TestUniverseCacheSave(unittest.TestCase):
    """gemini P1 universe_tab._save_universe_cache: compact JSON through the C encoder."""

    def test_same_content_compact_and_indented(self):
        import json
        from ui.json_store import atomic_save_json
        data = _data(50)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "u.json")
            atomic_save_json(path, data)
            with open(path, encoding="utf-8") as f:
                indented = f.read()
            atomic_save_json(path, data, indent=None)
            with open(path, encoding="utf-8") as f:
                compact = f.read()
        self.assertEqual(json.loads(compact), json.loads(indented))
        self.assertEqual(indented, json.dumps(data, ensure_ascii=False, indent=2))   # what json.dump wrote
        self.assertNotIn("\n", compact)

    def test_unserialisable_data_writes_nothing(self):
        from ui.json_store import atomic_save_json
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "u.json")
            with self.assertRaises(TypeError):
                atomic_save_json(path, {"x": object()}, indent=None)
            self.assertEqual(os.listdir(tmp), [])

    def test_universe_tab_saves_compact(self):
        from ui import universe_tab
        tab = universe_tab.UniverseTab.__new__(universe_tab.UniverseTab)
        tab.all_data = [{"ticker": "A"}]
        with patch.object(universe_tab, "atomic_save_json") as save:
            universe_tab.UniverseTab._save_universe_cache(tab)
        self.assertIsNone(save.call_args.kwargs["indent"])


@pytest.mark.ui
class TestDashboardMwrCache(unittest.TestCase):
    """gemini P1 dashboard _perf_series: a language switch kept the result but
    solved every week's XIRR again on the UI thread."""

    def test_language_switch_carries_the_mwr_cache(self):
        from tests.test_dashboard import _result
        from ui.dashboard_tab import DashboardTab
        old = DashboardTab()
        old.set_asset_result(_result())
        expected = old._perf_series()
        new = DashboardTab()
        with patch("ui.dashboard_tab.mwr_series") as solve:
            new.import_state(old.export_state())
            got = new._perf_series()
        solve.assert_not_called()
        self.assertEqual(got, expected)

    def test_a_stale_cache_is_not_used(self):
        from tests.test_dashboard import _result
        from ui.dashboard_tab import DashboardTab
        old = DashboardTab()
        old.set_asset_result(_result())
        state = old.export_state()
        result = _result()
        result["daily"] = result["daily"][:-1]        # another result than the cache's
        fresh = DashboardTab()
        fresh._result = result
        expected = fresh._perf_series()
        new = DashboardTab()
        new.import_state(dict(state, result=result))
        self.assertEqual(new._perf_series(), expected)


@pytest.mark.ui
class TestTrendImportStateRedraw(unittest.TestCase):
    """gemini P2 trend_following_tab.import_state: populate, set_cost and
    set_selection each redrew the chart."""

    def _lines(self, tab):
        return [(tuple(line.get_xdata()), tuple(line.get_ydata()), line.get_color(), line.get_linewidth())
                for ax in (tab.ax, tab.ax_dd) for line in ax.get_lines()]

    def test_one_redraw_and_the_same_chart(self):
        from tests.desktop.test_strategy_tab import _result
        from ui.trend_following_tab import TrendFollowingTab
        result = _result(("A0", "A1"), (1.0, 2.0))
        old = TrendFollowingTab()
        old._result = result
        old.populate(result)
        old.set_cost(2.0)
        old.set_selection(["A1", "BM1", "A0"], focus="A0")
        old.show_all_cb.setChecked(True)
        state = old.export_state()
        new = TrendFollowingTab()
        real = new._redraw_chart
        drawn = []

        def redraw(*a):
            drawn.append(new._hold_redraw)
            return real(*a)
        with patch.object(new, "_redraw_chart", side_effect=redraw):
            new.import_state(state)
        self.assertEqual(drawn.count(False), 1)          # one real draw, after the state is in
        self.assertEqual(self._lines(new), self._lines(old))
        self.assertEqual((new._sel_ids, new._sel_id, new._mult), (old._sel_ids, old._sel_id, old._mult))


if __name__ == "__main__":
    unittest.main()
