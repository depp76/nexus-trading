"""The MA chart's 재무 tab (docs/dart_db_plan_2026-11-26.md 13, stage 5;
docs/ui.md 8.34): the pure view model and the tab built on a small dart.db."""
import pytest
import datetime as dt
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QCoreApplication, Qt
from PyQt6.QtWidgets import QApplication, QLabel

from data.dart import financials as fin
from data.dart import query
from data.dart import segments as seg
from data.dart.migrations import connect
from tests.test_dart import SAMSUNG, _is_rows
from ui import dart_financials_model as fm

_APP = QApplication.instance() or QApplication([])


def _pump(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _db(path):
    """Samsung 2024 Q1..Q4 and 2025 Q1..Q3 (Q4 2024 derived), segments for the 2024 annual report
    (external revenue) and 2025 Q3 (gross, with an elimination)."""
    conn = connect(path)
    conn.execute("INSERT INTO company(corp_code, stock_code, corp_name, market, fiscal_month) VALUES "
                 "(?, '005930', '삼성전자', 'KOSPI', 12)", (SAMSUNG,))
    q = [("11013", 2024, "100", "10", "8", "7", None, "20240515000001"),
         ("11012", 2024, "110", "-5", "-4", "-4", {"rev": "210", "op": "5", "ni": "4", "own": "3"}, "20240814000001"),
         ("11014", 2024, "120", "12", "9", "8", {"rev": "330", "op": "17", "ni": "13", "own": "11"}, "20241114000001"),
         ("11011", 2024, "460", "30", "20", "18", None, "20250310000001"),
         ("11013", 2025, "130", "13", "10", "9", None, "20250515000001"),
         ("11012", 2025, "140", "14", "11", "10", {"rev": "270", "op": "27", "ni": "21", "own": "19"}, "20250814000001"),
         ("11014", 2025, "150", "15", "12", "11", {"rev": "420", "op": "42", "ni": "33", "own": "30"}, "20251114000001")]
    for reprt, fy, rev, op, ni, own, add, rc in q:
        fin.store_period(conn, SAMSUNG, fy, reprt, "CFS", _is_rows(rev, op, ni, own, rc, add=add))
    conn.execute("UPDATE filing SET is_correction = 1 WHERE rcept_no = '20250814000001'")
    for fy, fq, rc, items, adj in ((2024, 4, "20250310000001", [("DX 부문", 300.0), ("DS 부문", 160.0)], []),
                                   (2025, 3, "20251114000001", [("DX 부문", 100.0), ("DS 부문", 60.0)],
                                    [("부문간 내부거래 제거", -10.0)])):
        c = seg.Candidate("xbrl", items, adj)
        seg.store_segments(conn, SAMSUNG, fy, fq, rc, "2025-01-01", c, "q" if fq != 4 else "ytd", 0.0, "ok", "xbrl")
        seg.record_fetch(conn, rc, "ok", "xbrl")
    conn.commit()
    conn.close()


class TestModel(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = os.path.join(self._tmp.name, "dart.db")
        _db(self.db)
        self.data = query.company_financials("005930", db_path=self.db)

    def test_quarters_and_kpis(self):
        qs = fm.quarter_rows(self.data)
        self.assertEqual([(q["fiscal_year"], q["fiscal_q"]) for q in qs][-3:], [(2025, 1), (2025, 2), (2025, 3)])
        q4 = next(q for q in qs if (q["fiscal_year"], q["fiscal_q"]) == (2024, 4))
        self.assertEqual((q4["revenue"], q4["derived"]), (130.0, True))        # 460 - 330
        h1 = next(q for q in qs if (q["fiscal_year"], q["fiscal_q"]) == (2025, 2))
        self.assertTrue(h1["corrected"])
        k = fm.kpis(qs)
        self.assertEqual(k["quarter"], (2025, 3))
        self.assertAlmostEqual(k["last"]["revenue_yoy"], 150 / 120 - 1)
        self.assertEqual(k["ttm"], 130 + 130 + 140 + 150)
        self.assertIsNone(k["ttm_growth"])                 # 7 quarters: no previous four to compare
        self.assertAlmostEqual(k["margin_change"], 15 / 150 - 12 / 120)

    def test_annual_rows(self):
        rows = fm.annual_rows(fm.quarter_rows(self.data))
        y24, y25 = rows
        self.assertEqual((y24["fiscal_year"], y24["partial_q"], y24["revenue"]), (2024, None, 460.0))
        self.assertEqual((y25["partial_q"], y25["revenue"]), (3, 420.0))
        self.assertAlmostEqual(y25["revenue_yoy"], 420 / 330 - 1)               # vs the same cumulative

    def test_segment_view(self):
        sv = fm.segment_view(self.data)
        self.assertEqual([c["label"] for c in sv["columns"]], ["2024", "2025 3Q누적"])
        self.assertEqual([c["gross"] for c in sv["columns"]], [False, True])
        dx = next(s for s in sv["segments"] if s["code"] == "DX")
        # The year in progress is its cumulative: a 3-month Q3 without Q1 / Q2 gives none.
        self.assertEqual(dx["values"], [300.0, None])
        self.assertEqual(dx["yoy"], [None, None])
        self.assertAlmostEqual(dx["shares"][0], 300 / 460)

    def test_columns_follow_the_results_periods(self):
        """One 실적 card: the segment columns are the results' periods, slot
        for slot; a period without segment data is an empty column."""
        keys = [(2024, 3), (2024, 4), (2025, 1), (2025, 2), (2025, 3)]
        sv = fm.segment_view(self.data, mode="q", keys=keys)
        self.assertEqual([c["label"] for c in sv["columns"]], ["2024 3Q", "2024 4Q", "2025 1Q", "2025 2Q", "2025 3Q"])
        dx = next(s for s in sv["segments"] if s["code"] == "DX")
        self.assertEqual(dx["values"], [None, None, None, None, 100.0])
        self.assertTrue(sv["has_values"])
        ann = fm.segment_view(self.data, keys=[(2023, 4), (2024, 4), (2025, 3)])
        self.assertEqual([c["label"] for c in ann["columns"]], ["2023", "2024", "2025 3Q누적"])
        self.assertEqual([c["partial"] for c in ann["columns"]], [False, False, True])

    def test_comparable_years_and_cagr(self):
        def col(fy, gross):
            return [{"fiscal_year": fy, "fiscal_q": 4, "segment_raw": "A", "segment_code": "A", "revenue": 100.0 * (fy - 2020),
                     "basis": "ytd", "check_status": "ok", "source": "x"},
                    *([{"fiscal_year": fy, "fiscal_q": 4, "segment_raw": "제거", "segment_code": "_adj",
                        "revenue": -50.0, "basis": "ytd", "check_status": "ok", "source": "x"}] if gross else [])]
        data = {"segments": col(2021, False) + col(2022, False) + col(2023, True) + col(2024, True)}
        a = fm.segment_view(data)["segments"][0]
        self.assertEqual([None if g is None else round(g, 3) for g in a["yoy"]], [None, 1.0, None, 0.333])
        self.assertAlmostEqual(a["cagr"], 400 / 300 - 1)                   # the newest run on one basis

    def test_units(self):
        self.assertEqual(fm.unit_of("KRW")[:2], (1e8, "억원"))
        self.assertEqual(fm.unit_of("USD")[:2], (1e6, "백만 USD"))


def _q(fy, fq, rev, currency="KRW", fs_div="CFS", op=None):
    return {"fiscal_year": fy, "fiscal_q": fq, "revenue": rev, "op_income": op, "op_margin": None,
            "currency": currency, "fs_div": fs_div, "ytd": {"revenue": rev, "op_income": op, "net_income": None},
            "rcept_dt": "2026-01-01", "corrected": False}


def _seg_row(fy, fq, raw, rev, source="biz_product", basis="ytd", level="product"):
    return {"fiscal_year": fy, "fiscal_q": fq, "segment_raw": raw, "segment_code": raw, "revenue": rev,
            "basis": basis, "check_status": "ok", "source": source, "level": level}


class TestQuarterlySegments(unittest.TestCase):
    """User direction 2026-11-27: quarterly amounts from the business section's
    cumulative figures, their share of revenue and YoY."""

    def _data(self):
        ytd = {(2024, 1): (50, 30), (2024, 2): (110, 70), (2024, 3): (180, 100),
               (2025, 1): (60, 40), (2025, 2): (130, 90), (2025, 3): (200, 150)}
        segs = [_seg_row(fy, fq, n, float(v)) for (fy, fq), vals in ytd.items() for n, v in zip("AB", vals)]
        revenue = [{"fiscal_year": fy, "fiscal_q": fq, "metric": "revenue", "value_q": 100.0, "value_ytd": 100.0 * fq,
                    "currency": "KRW"} for fy, fq in ytd]
        return {"segments": segs, "rows": revenue}

    def test_quarters_are_cumulatives_differenced(self):
        sv = fm.segment_view(self._data(), mode="q")
        self.assertEqual([c["label"] for c in sv["columns"]][-3:], ["2025 1Q", "2025 2Q", "2025 3Q"])
        a = next(s for s in sv["segments"] if s["code"] == "A")
        self.assertEqual(a["values"][-3:], [60.0, 70.0, 70.0])                # 60, 130 - 60, 200 - 130
        self.assertAlmostEqual(a["yoy"][-2], 70 / 60 - 1)                      # vs 2024 Q2 = 110 - 50
        self.assertAlmostEqual(a["shares"][-1], 0.70)                          # of the quarter's revenue (100)
        self.assertIsNone(a["cagr"])

    def test_a_missing_quarter_leaves_the_next_one_unsplit(self):
        data = self._data()
        data["segments"] = [r for r in data["segments"] if (r["fiscal_year"], r["fiscal_q"]) != (2025, 2)]
        sv = fm.segment_view(data, mode="q")
        self.assertEqual(sv["columns"][-1]["label"], "2025 1Q")                # 2025 Q3 has no Q2 to subtract
        a = next(s for s in sv["segments"] if s["code"] == "A")
        self.assertEqual(a["values"][-1], 60.0)

    def test_one_breakdown_for_every_column(self):
        """Products where the business section has them, else segments; a
        year without the chosen breakdown is not filled from the other one."""
        data = self._data()
        data["segments"] += [_seg_row(2024, 3, "X", 280.0, "xbrl", level="segment"),
                             _seg_row(2025, 3, "X", 350.0, "xbrl", level="segment"),
                             _seg_row(2023, 4, "X", 300.0, "xbrl", level="segment")]
        self.assertEqual(fm.segment_levels(data), ["product", "segment"])
        prod = fm.segment_view(data)
        self.assertEqual((prod["level"], [c["fiscal_year"] for c in prod["columns"]]), ("product", [2024, 2025]))
        seg_ = fm.segment_view(data, level="segment")
        self.assertEqual([s["code"] for s in seg_["segments"]], ["X"])
        self.assertEqual([c["fiscal_year"] for c in seg_["columns"]], [2023, 2024, 2025])

    def test_annual_view_marks_the_year_in_progress(self):
        sv = fm.segment_view(self._data())
        self.assertEqual([(c["label"], c["partial"]) for c in sv["columns"]],
                         [("2024 3Q누적", True), ("2025 3Q누적", True)])
        a = next(s for s in sv["segments"] if s["code"] == "A")
        self.assertAlmostEqual(a["shares"][-1], 200 / 300)                    # of the cumulative revenue

    def test_long_product_lists_are_shortened(self):
        self.assertEqual(fm._display_name("설화수,헤라,아이오페,라네즈 등"), "설화수,헤라 등")
        self.assertEqual(fm._display_name("TV,모니터등"), "TV,모니터등")


class TestReviewCodex5Model(unittest.TestCase):
    """review_codex 5 P1: an amount that failed the check against revenue is
    shown as disclosed and enters no calculation."""

    def _row(self, fy, fq, rev, status="ok", basis="ytd"):
        return {**_seg_row(fy, fq, "A", rev, source="html_segment", basis=basis, level="segment"),
                "check_status": status}

    def test_unverified_quarter_is_not_subtracted(self):
        data = {"segments": [self._row(2025, 1, 80.0, "sum_mismatch", None), self._row(2025, 2, 100.0)]}
        keys = [(2025, 1), (2025, 2)]
        q = fm.segment_view(data, mode="q", keys=keys)
        self.assertEqual(q["segments"][0]["values"], [80.0, None])           # Q1 as disclosed, Q2 alone unknown
        self.assertEqual([c["verified"] for c in q["columns"]], [False, True])
        y = fm.segment_view(data, keys=keys)
        self.assertEqual(y["segments"][0]["values"], [80.0, 100.0])          # the half-year cumulative shows
        # Verified on both sides: the split works as before.
        ok = {"segments": [self._row(2025, 1, 80.0), self._row(2025, 2, 100.0)]}
        self.assertEqual(fm.segment_view(ok, mode="q", keys=keys)["segments"][0]["values"], [80.0, 20.0])
        # A 3-month figure is not added to an unverified cumulative either.
        q_basis = {"segments": [self._row(2025, 1, 80.0, "sum_mismatch", None), self._row(2025, 2, 20.0, basis="q")]}
        self.assertEqual(fm.segment_view(q_basis, keys=keys)["segments"][0]["values"], [80.0, None])
        self.assertEqual(fm.segment_view(q_basis, mode="q", keys=keys)["segments"][0]["values"], [80.0, 20.0])
        # Later in the year an amount of unknown basis is no quarter amount.
        late = {"segments": [self._row(2025, 1, 80.0), self._row(2025, 2, 100.0, "sum_mismatch", None)]}
        self.assertEqual(fm.segment_view(late, mode="q", keys=keys)["segments"][0]["values"], [80.0, None])

    def test_unverified_periods_give_no_growth(self):
        data = {"segments": [self._row(2023, 4, 100.0), self._row(2024, 4, 150.0, "sum_mismatch", None),
                             self._row(2025, 4, 200.0)]}
        a = fm.segment_view(data)["segments"][0]
        self.assertEqual(a["values"], [100.0, 150.0, 200.0])
        self.assertEqual(a["yoy"], [None, None, None])                       # neither from nor against 2024
        self.assertIsNone(a["cagr"])                                         # the run of verified years is one year
        quarters = {"segments": [self._row(2024, 1, 50.0, "sum_mismatch", None), self._row(2025, 1, 80.0)]}
        q = fm.segment_view(quarters, mode="q", keys=[(2024, 1), (2025, 1)])["segments"][0]
        self.assertEqual((q["values"], q["yoy"]), ([50.0, 80.0], [None, None]))
        both = {"segments": [self._row(2024, 1, 50.0), self._row(2025, 1, 80.0)]}
        self.assertAlmostEqual(fm.segment_view(both, mode="q", keys=[(2024, 1), (2025, 1)])["segments"][0]["yoy"][1], 0.6)


class TestReviewAgyModel(unittest.TestCase):
    """review_agy P1-7: segment amounts checked against a consolidated statement
    and against a separate one (or in another currency) are not one series."""

    @staticmethod
    def _data(statements):
        rows = [{"fiscal_year": fy, "fiscal_q": fq, "metric": "revenue", "value_q": None, "value_ytd": v, **extra}
                for (fy, fq, v), extra in statements]
        segs = [{**_seg_row(fy, fq, "A", v, source="html_segment", basis="ytd", level="segment"), "check_status": "ok"}
                for (fy, fq, v), _extra in statements]
        return {"rows": rows, "segments": segs}

    def test_a_change_of_statement_or_currency_ends_the_comparison(self):
        periods = [(2025, 1, 80.0), (2025, 2, 100.0)]
        cfs, ofs = {"fs_div": "CFS", "currency": "KRW"}, {"fs_div": "OFS", "currency": "KRW"}
        keys = [(2025, 1), (2025, 2)]
        same = self._data(list(zip(periods, (cfs, cfs))))
        self.assertEqual(fm.segment_view(same, mode="q", keys=keys)["segments"][0]["values"], [80.0, 20.0])
        for other in (ofs, {"fs_div": "CFS", "currency": "USD"}):
            changed = self._data(list(zip(periods, (cfs, other))))
            self.assertEqual(fm.segment_view(changed, mode="q", keys=keys)["segments"][0]["values"], [80.0, None])
        # A row that does not say (older data) is compared as before.
        unknown = self._data(list(zip(periods, (cfs, {}))))
        self.assertEqual(fm.segment_view(unknown, mode="q", keys=keys)["segments"][0]["values"], [80.0, 20.0])

    def test_annual_growth_stays_on_one_statement(self):
        years = [(2023, 4, 100.0), (2024, 4, 120.0), (2025, 4, 150.0)]
        cfs, ofs = {"fs_div": "CFS", "currency": "KRW"}, {"fs_div": "OFS", "currency": "KRW"}
        a = fm.segment_view(self._data(list(zip(years, (cfs, cfs, cfs)))))["segments"][0]
        self.assertAlmostEqual(a["yoy"][2], 0.25)
        self.assertAlmostEqual(a["cagr"], 1.5 ** 0.5 - 1)
        b = fm.segment_view(self._data(list(zip(years, (ofs, cfs, cfs)))))["segments"][0]
        self.assertEqual(b["yoy"][1], None)
        self.assertAlmostEqual(b["yoy"][2], 0.25)
        self.assertAlmostEqual(b["cagr"], 0.25)                               # the run of consolidated years only


class TestReviewCodex2Model(unittest.TestCase):
    """review_codex.md, second round: the tab's own sums and comparisons."""

    def test_ttm_needs_four_consecutive_quarters(self):
        qs = [_q(2024, 4, 100.0), _q(2025, 1, 100.0), _q(2025, 3, 100.0), _q(2025, 4, 100.0)]   # 2025 Q2 missing
        self.assertIsNone(fm.kpis(qs)["ttm"])                                     # was 400
        qs.insert(2, _q(2025, 2, 100.0))
        self.assertEqual(fm.kpis(qs)["ttm"], 400.0)
        self.assertIsNone(fm.kpis(qs)["ttm_growth"])                              # no four quarters before

    def test_ttm_and_annual_change_stay_on_one_currency_and_statement(self):
        qs = [_q(2025, q, 100.0) for q in (1, 2, 3)] + [_q(2025, 4, 100.0, currency="USD")]
        self.assertIsNone(fm.kpis(qs)["ttm"])
        a = fm.annual_rows([_q(2024, 4, 100.0), _q(2025, 4, 200.0, currency="USD")])
        self.assertEqual((a[1]["revenue_yoy"], a[1]["basis_changed"]), (None, True))      # was +100 %
        b = fm.annual_rows([_q(2024, 4, 100.0, fs_div="OFS"), _q(2025, 4, 150.0)])
        self.assertEqual((b[1]["revenue_yoy"], b[1]["basis_changed"]), (None, True))
        ok = fm.annual_rows([_q(2024, 4, 100.0), _q(2025, 4, 150.0)])
        self.assertAlmostEqual(ok[1]["revenue_yoy"], 0.5)

    def test_segment_yoy_needs_the_year_before(self):
        def col(fy, v):
            return {"fiscal_year": fy, "fiscal_q": 4, "segment_raw": "A", "segment_code": "A", "revenue": v,
                    "basis": "ytd", "check_status": "ok", "source": "x"}
        a = fm.segment_view({"segments": [col(2023, 100.0), col(2025, 150.0)]})["segments"][0]
        self.assertEqual(a["yoy"], [None, None])                                  # was +50 % over two years
        self.assertIsNone(a["cagr"])
        b = fm.segment_view({"segments": [col(2023, 100.0), col(2024, 120.0), col(2025, 150.0)]})["segments"][0]
        self.assertAlmostEqual(b["yoy"][2], 0.25)


class TestTab(unittest.TestCase):
    def setUp(self):
        import paths
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = os.path.join(self._tmp.name, "dart.db")
        _db(self.db)
        self._old = paths.DART_DB_FILE
        paths.DART_DB_FILE = self.db
        self.addCleanup(setattr, paths, "DART_DB_FILE", self._old)

    def _tab(self, code="005930"):
        from ui.dialogs.stock_financials import StockFinancialsTab
        # Wait for the tab to have handled the load result (not for a fixed time
        # after the thread ended): the slot runs when the UI thread gets the signal.
        handled = []
        on_loaded = StockFinancialsTab._on_loaded

        def record(tab, *args):
            on_loaded(tab, *args)
            handled.append(tab)

        with patch.object(StockFinancialsTab, "_on_loaded", record):
            t = StockFinancialsTab(code, "x", "KOSPI")
            self.addCleanup(t.deleteLater)
            self.addCleanup(t.shutdown)
            t.ensure_loaded()
            self.assertTrue(_pump(lambda: bool(handled)), "the tab never handled the load result")
        return t

    @pytest.mark.ui
    def test_a_failed_read_shows_the_error_instead_of_the_loading_text(self):
        """The load thread reports a failure through its signal; the tab must say
        so (a different state from "no data yet") and stop saying it is loading."""
        with patch("data_fetcher.company_financials", side_effect=RuntimeError("database is locked")):
            t = self._tab()
        text = t._scroll.widget().text()
        self.assertIn("재무 데이터를 읽지 못했습니다", text)
        self.assertIn("database is locked", text)
        self.assertNotIn("불러오는 중", text)
        self.assertIsNone(t._data)

    @pytest.mark.ui
    def test_check_row_names_another_axis_and_an_unsettled_period(self):
        """review_agy 2: regions stored as the segments say so, and a period
        whose table names no period is not shown as a plain "ok"."""
        from data.dart.migrations import connect
        conn = connect(self.db)
        conn.execute("UPDATE segment_rev SET axis = 'region' WHERE fiscal_year = 2024")
        conn.execute("UPDATE segment_rev SET basis = NULL WHERE fiscal_year = 2025")
        conn.commit()
        conn.close()
        st = self._tab().segment_table
        check = st.rowCount() - 1
        self.assertEqual(st.verticalHeaderItem(check).text(), "검산")
        cells = [st.item(check, j) for j in range(st.columnCount()) if st.item(check, j).text()]
        self.assertEqual([c.text() for c in cells], ["ok · 지역", "기간 미확정"])      # 2024 4Q, 2025 3Q
        self.assertIn("지역", cells[0].toolTip())
        self.assertIn("3개월", cells[1].toolTip())

    @pytest.mark.ui
    def test_tab_shows_kpis_results_and_segments(self):
        t = self._tab()
        self.assertEqual([c.value.text() for c in t.kpi_cards], ["0", "0 (10.0%)", "0", "0"])   # 억원 of tiny values
        self.assertIn("2025 3Q", t.kpi_cards[0].label.text())
        # Transposed: items down the side (the vertical header, frozen while
        # scrolling sideways), periods across (oldest first, opened at the newest).
        tb = t._table
        self.assertEqual(t._table_title.text(), "실적")
        # Chart and table share one card, so one 분기 | 연간 switch drives both.
        self.assertIs(t._canvas.parentWidget(), t._table.parentWidget())
        self.assertEqual(tb.rowCount(), 9)
        self.assertEqual(tb.columnCount(), 7)
        self.assertTrue(tb.verticalHeader().isVisibleTo(tb))
        self.assertEqual([tb.verticalHeaderItem(i).text().strip() for i in range(9)],
                         ["매출", "YoY", "영업이익", "YoY", "이익률", "지배순이익", "YoY", "비고", "접수일"])
        self.assertEqual(tb.horizontalHeaderItem(6).text(), "2025 3Q")
        self.assertEqual(tb.horizontalHeaderItem(3).text(), "2024 4Q†")
        # docs/ui.md 8.82: Q1-Q4 under every bar, the year under its first quarter.
        ticks = [lbl.get_text() for lbl in t._fig.axes[0].get_xticklabels()]
        self.assertEqual(ticks, ["Q1\n2024", "Q2", "Q3", "Q4", "Q1\n2025", "Q2", "Q3"])
        self.assertIn("ⓡ", tb.item(7, 5).text())
        self.assertTrue(tb.item(3, 6).text().endswith("%") or tb.item(3, 6).text() == "—")   # op income YoY
        # Qt's sideways bar is off; ours mirrors it and starts after the frozen item names.
        self.assertEqual(tb.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        t.resize(500, 900)
        t.show()
        self.addCleanup(t.close)
        QApplication.processEvents()
        self.assertEqual(t._results_scroll.lead.width(), tb.frameWidth() + tb.verticalHeader().width())
        inner = tb.horizontalScrollBar()
        self.assertGreater(inner.maximum(), 0)
        self.assertEqual(inner.value(), inner.maximum())                    # opened at the newest
        t.results_hbar.triggerAction(t.results_hbar.SliderAction.SliderToMinimum)
        QApplication.processEvents()
        self.assertEqual(inner.value(), 0)
        self.assertFalse(t._results_scroll.at_end)
        # Marker: hovering a bar shows the band, the margin dot and the value
        # box, and selects the same period's column in the table.
        class _Ev:
            def __init__(self, ax, x):
                self.inaxes, self.xdata = ax, x
        t._on_chart_motion(_Ev(t._marker_ax, 6.1))                          # the newest bar, 2025 3Q
        self.assertTrue(t._marker_band.get_visible())
        self.assertTrue(t._marker_box.get_visible())
        self.assertTrue(t._marker_box.get_text().startswith("2025 3Q"))
        self.assertIn("영업이익률", t._marker_box.get_text())
        self.assertEqual({i.column() for i in tb.selectedIndexes()}, {6})
        self.assertEqual(inner.value(), 0)                                  # selecting does not scroll
        t._on_chart_motion(_Ev(t._marker_ax, 5.5))                          # between two bars
        self.assertFalse(t._marker_box.get_visible())
        self.assertFalse(tb.selectedIndexes())
        t.set_mode("y")
        self.assertEqual(tb.columnCount(), 2)
        self.assertEqual(tb.horizontalHeaderItem(1).text(), "2025 3Q누적")
        self.assertTrue(t.mode_buttons["y"].isChecked())
        # One 실적 card (user direction 2026-11-27): the segment section sits
        # under the results in the same card, on the results' periods slot for
        # slot; items down the frozen side, CAGR last in the annual view.
        st = t.segment_table
        self.assertEqual(t._seg_title.text(), "사업부별")
        self.assertIs(t._seg_canvas.parentWidget(), t._canvas.parentWidget())  # one card
        self.assertEqual(st.rowCount(), 3)                                    # DX, DS, check
        self.assertEqual([st.verticalHeaderItem(i).text() for i in range(3)], ["DX 부문", "DS 부문", "검산"])
        self.assertTrue(st.verticalHeader().isVisibleTo(st))
        self.assertEqual([st.horizontalHeaderItem(j).text() for j in range(3)], ["2024", "2025 3Q누적*", "연평균"])
        dx = st.item(0, 0).text()                                             # 2024: amount, share of revenue
        self.assertTrue(dx.endswith("65%"), dx)                               # 300 / 460
        self.assertEqual(st.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assertEqual(t._seg_marker_ax.get_xlim(), t._results_ax.get_xlim())
        self.assertEqual(t._seg_marker_ax.get_position().bounds, t._results_ax.get_position().bounds)
        t._on_seg_motion(_Ev(t._seg_marker_ax, 1.0))                          # hover 2025 (cumulative)
        self.assertTrue(t._seg_marker_box.get_visible())
        self.assertTrue(t._seg_marker_box.get_text().startswith("2025 3Q누적*"))
        self.assertEqual({i.column() for i in st.selectedIndexes()}, {1})
        self.assertEqual({i.column() for i in tb.selectedIndexes()}, {1})      # the results too
        self.assertTrue(t._marker_band.get_visible())
        t._on_seg_motion(_Ev(t._seg_marker_ax, 0.5))
        self.assertFalse(t._seg_marker_box.get_visible())
        self.assertFalse(t._marker_box.get_visible())
        # The same 분기 | 연간 switch: the results' seven quarters, segment data in 2025 Q3 only.
        t.set_mode("q")
        self.assertEqual(t.segment_data["mode"], "q")
        self.assertEqual(st.columnCount(), tb.columnCount())                  # no CAGR
        self.assertEqual(st.horizontalHeaderItem(6).text(), "2025 3Q*")         # gross (elimination)
        self.assertEqual(st.item(0, 0).text(), "—")
        t._on_chart_motion(_Ev(t._marker_ax, 6.0))                            # hover on the results chart
        self.assertEqual({i.column() for i in st.selectedIndexes()}, {6})
        self.assertEqual(t.level_buttons, {})                                 # segments only: no switch

    @pytest.mark.ui
    def test_products_first_with_a_switch_to_segments(self):
        conn = connect(self.db)
        c = seg.Candidate("biz_product", [("메모리", 300.0), ("스마트폰", 150.0)])
        seg.store_segments(conn, SAMSUNG, 2024, 4, "20250310000001", "2025-03-10", c, "ytd", 10.0, "ok",
                           "biz_product", level="product")
        conn.commit()
        conn.close()
        t = self._tab()
        self.assertEqual(set(t.level_buttons), {"product", "segment"})
        self.assertTrue(t.segment_no_data)                                    # products: annual only here
        t.set_mode("y")
        self.assertFalse(t.segment_no_data)
        self.assertTrue(t.level_buttons["product"].isChecked())
        st = t.segment_table
        self.assertEqual({st.verticalHeaderItem(i).text() for i in range(2)}, {"메모리", "스마트폰"})
        t.set_segment_level("segment")
        self.assertEqual({st.verticalHeaderItem(i).text() for i in range(2)}, {"DX 부문", "DS 부문"})

    @pytest.mark.ui
    def test_switching_views_moves_no_chart_or_table(self):
        """User direction 2026-11-27: 분기 | 연간 and 제품별 | 부문별 change the
        content, never where the charts and tables sit; no caption or notes
        under the segment section."""
        conn = connect(self.db)
        c = seg.Candidate("biz_product", [("아주 긴 제품 이름이 들어간 품목", 300.0), ("스마트폰", 150.0)])
        seg.store_segments(conn, SAMSUNG, 2024, 4, "20250310000001", "2025-03-10", c, "ytd", 10.0, "ok",
                           "biz_product", level="product")
        conn.commit()
        conn.close()
        t = self._tab()
        t.resize(1400, 1200)
        t.show()
        self.addCleanup(t.close)
        QApplication.processEvents()

        def where():
            QApplication.processEvents()
            out = []
            for w in (t._canvas, t._table, t._seg_canvas, t.segment_table):
                out.append(w.mapTo(t, w.rect().topLeft()))
                out.append(w.size())
            for tbl in (t._table, t.segment_table):
                out.append(tbl.verticalHeader().width())
                out.append(tbl.columnWidth(0))
            out.append(t._results_ax.get_position().bounds)
            out.append(t._seg_marker_ax.get_position().bounds)
            return out

        first = where()
        for step in (lambda: t.set_mode("y"), lambda: t.set_segment_level("segment"), lambda: t.set_mode("q"),
                     lambda: t.set_segment_level("product")):
            step()
            self.assertEqual(where(), first)
        # The two charts' plot areas coincide.
        self.assertEqual(t._results_ax.get_position().bounds, t._seg_marker_ax.get_position().bounds)
        labels = [w.text() for w in t._seg_canvas.parentWidget().findChildren(QLabel)]
        self.assertFalse([x for x in labels if "누적 차이" in x or "검산" in x])

    @pytest.mark.ui
    def test_top_line_is_the_basis_only_and_no_footnotes(self):
        """User direction 2026-12-07 (docs/ui.md 8.98): the top line shows the
        basis report alone -- no period, unit or DART time chip -- and nothing
        stands under the card; the unit moved beside the 실적 title and the
        marks are explained by tooltips."""
        t = self._tab()
        page = t._scroll.widget()
        self.assertEqual(t.basis_label.text(), "기준 2025 3분기보고서 · 접수 2025-11-14 · 연결")
        bar = page.layout().itemAt(0).layout()
        widgets = [bar.itemAt(i).widget() for i in range(bar.count()) if bar.itemAt(i).widget() is not None]
        self.assertEqual(widgets, [t.basis_label])
        texts = [w.text() for w in page.findChildren(QLabel)]
        for gone in ("기간 ", "DART ", "†", "‡", "OpenDART"):
            self.assertFalse([x for x in texts if gone in x], gone)
        self.assertEqual([x for x in texts if x.startswith("단위")], ["단위 억원"])
        self.assertEqual(t.unit_label.text(), "단위 억원")
        self.assertIs(t.unit_label.parentWidget(), t._table_title.parentWidget())
        # The card is the last widget of the page (only the stretch follows).
        col = page.layout()
        last = [col.itemAt(i).widget() for i in range(col.count()) if col.itemAt(i).widget() is not None][-1]
        self.assertIs(last, t._canvas.parentWidget())
        tb = t._table
        self.assertIn("3분기 누적", tb.horizontalHeaderItem(3).toolTip())      # 2024 4Q†
        self.assertEqual(tb.horizontalHeaderItem(6).toolTip(), "")
        self.assertIn("정정보고서", tb.item(7, 5).toolTip())                   # ⓡ

    @pytest.mark.ui
    def test_legends_sit_above_the_plot_area_and_the_unit_is_on_the_axis(self):
        """8.98: the legend lay over the bars (SK스퀘어) and the y label with
        the unit fell off the canvas; both charts keep the legend in the band
        above the plot area and the label a fixed distance inside the edge."""
        t = self._tab()
        t.resize(1180, 900)
        t.show()
        self.addCleanup(t.close)
        QApplication.processEvents()
        for canvas, ax, legend in ((t._canvas, t._results_ax, t.results_legend),
                                   (t._seg_canvas, t._seg_marker_ax, t.segment_legend)):
            canvas.draw()
            r = canvas.get_renderer()
            fig_box, ax_box = canvas.figure.bbox, ax.get_window_extent(r)
            box = legend.get_window_extent(r)
            self.assertIs(ax.get_legend(), legend)
            self.assertGreaterEqual(box.y0, ax_box.y1)                # above the plot area, not over a bar
            self.assertLessEqual(box.y1, fig_box.y1)
            self.assertGreaterEqual(box.x0, ax_box.x0 - 1)
            self.assertLessEqual(box.x1, fig_box.x1)
            self.assertEqual(ax.get_ylabel(), "매출 (억원)")
            label = ax.yaxis.label.get_window_extent(r)
            self.assertGreaterEqual(label.x0, 0)                      # whole label on the canvas
            ticks = [x.get_window_extent(r) for x in ax.get_yticklabels() if x.get_text()]
            self.assertLessEqual(label.x1, min(b.x0 for b in ticks))  # and clear of the tick labels
        self.assertEqual([x.get_text() for x in t.segment_legend.get_texts()], ["DX 부문", "DS 부문"])
        # A resize re-places them (the legend is fitted to the canvas width).
        before = t.segment_legend
        t.resize(900, 900)
        QApplication.processEvents()
        t._seg_canvas.draw()
        self.assertIsNot(t.segment_legend, before)
        self.assertIs(t._seg_marker_ax.get_legend(), t.segment_legend)

    def test_margins_are_logical_pixels(self):
        """8.98: the plot margins were device pixels, so a 175 % display left
        the y labels 60 logical pixels and cut the unit off."""
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from ui.dialogs import stock_financials as sf
        fig = Figure(figsize=(6, 3), dpi=100)
        FigureCanvasAgg(fig)
        sf._pin_margins(fig)
        self.assertAlmostEqual(fig.subplotpars.left, sf._MARGINS[0] / 600)
        with patch.object(sf, "_px_scale", return_value=2.0):       # twice the device pixels per logical pixel
            fig.set_dpi(200)
            sf._pin_margins(fig)
        self.assertAlmostEqual(fig.subplotpars.left, sf._MARGINS[0] / 600)
        self.assertAlmostEqual(1 - fig.subplotpars.top, sf._MARGINS[3] / 300)

    def test_many_lines_are_summed_into_one_series_and_the_legend_is_cut(self):
        """8.98: a holding company's forty lines -- eight bars in their own
        color and the rest as one gray series; the legend never lists more
        than its band holds."""
        from ui.colors import SERIES_PALETTE
        from ui.dialogs.stock_financials import chart_series, legend_entries, segment_color
        from ui.theme import TEXT_EMPTY
        segs = [{"name": f"S{i}", "values": [float(i), None, 1.0]} for i in range(11)]
        series = chart_series(segs)
        self.assertEqual([n for n, _v, _c in series], [*[f"S{i}" for i in range(8)], "외 3개"])
        self.assertEqual(series[-1][1], [8.0 + 9.0 + 10.0, None, 3.0])
        self.assertEqual([c for _n, _v, c in series], [*SERIES_PALETTE, TEXT_EMPTY])
        self.assertEqual(len(chart_series(segs[:8])), 8)                     # nothing summed
        self.assertEqual((segment_color(7), segment_color(8)), (SERIES_PALETTE[7], TEXT_EMPTY))
        entries = [("아주 긴 이름의 사업부문 이름입니다", "c0"), ("B", "c1"), ("C", "c2"), ("D", "c3")]
        self.assertEqual(legend_entries(entries, 4, 8), [("아주 긴 이름…", "c0"), ("B", "c1"), ("C", "c2"), ("D", "c3")])
        self.assertEqual(legend_entries(entries, 3, 8), [("아주 긴 이름…", "c0"), ("B", "c1"), ("외 2개", None)])

    @pytest.mark.ui
    def test_a_long_segment_list_is_drawn_as_eight_bars_and_the_rest(self):
        conn = connect(self.db)
        items = [(f"아주 긴 이름의 제품 품목 {i:02d}번", float(60 - i)) for i in range(12)]
        c = seg.Candidate("biz_product", items)
        seg.store_segments(conn, SAMSUNG, 2024, 4, "20250310000001", "2025-03-10", c, "ytd", 10.0, "ok",
                           "biz_product", level="product")
        conn.commit()
        conn.close()
        t = self._tab()
        t.resize(1180, 900)
        t.show()
        self.addCleanup(t.close)
        QApplication.processEvents()
        t.set_mode("y")
        t._seg_canvas.draw()
        self.assertEqual(len(t.segment_data["segments"]), 12)
        self.assertEqual(len(t.segment_series), 9)
        self.assertEqual(t.segment_series[-1][0], "외 4개")
        self.assertEqual(t.segment_table.rowCount(), 13)                      # the table lists every line
        r = t._seg_canvas.get_renderer()
        box, ax_box = t.segment_legend.get_window_extent(r), t._seg_marker_ax.get_window_extent(r)
        self.assertGreaterEqual(box.y0, ax_box.y1)
        self.assertLessEqual(box.x1, t._seg_fig.bbox.x1)
        self.assertLessEqual(len(t.segment_legend.get_texts()), 9)
        # The hover box names at most ten lines and counts the rest.
        class _Ev:
            def __init__(self, ax, x):
                self.inaxes, self.xdata = ax, x
        t._on_seg_motion(_Ev(t._seg_marker_ax, 0.0))
        lines = t._seg_marker_box.get_text().split("\n")
        self.assertEqual(len(lines), 12)
        self.assertEqual(lines[-1], "외 2개")

    def test_quarter_tick_labels(self):
        # 8.82: a series that starts mid-year still names its first year.
        from ui.dialogs.stock_financials import quarter_tick_labels
        self.assertEqual(quarter_tick_labels([(2024, 3), (2024, 4), (2025, 1), (2025, 2)]),
                         ["Q3\n2024", "Q4", "Q1\n2025", "Q2"])
        self.assertEqual(quarter_tick_labels([]), [])

    @pytest.mark.ui
    def test_unknown_stock_shows_a_message(self):
        t = self._tab("999999")
        self.assertIn("DART 재무 데이터가 아직 없습니다", t._scroll.widget().text())

    @pytest.mark.ui
    def test_only_korean_stocks_get_the_tab(self):
        import polars as pl
        from ui.dialogs.stock_ma import StockMaDialog
        df = pl.DataFrame({"Date": [dt.date(2025, 1, 2)], "Close": [1.0]})
        kr = StockMaDialog("005930", "삼성전자", "KOSPI", df)
        us = StockMaDialog("AAPL", "Apple", "NASDAQ 100", df)
        self.addCleanup(kr.close)
        self.addCleanup(us.close)
        self.assertEqual([kr.tabs.tabText(i) for i in range(kr.tabs.count())], ["차트", "기업 정보"])
        bar = kr.tabs.tabBar()
        self.assertEqual(bar.tabSizeHint(0).width(), bar.tabSizeHint(1).width())   # equal tab widths
        self.assertIsNone(us.tabs)
        kr.tabs.setCurrentIndex(1)
        self.assertTrue(_pump(lambda: kr.financials_tab._data is not None))


class TestDerivedQuarterLook(unittest.TestCase):
    """docs/ui.md 8.125 (user direction 2026-12-09): a computed quarter is drawn
    like a reported one; only a doubtful one stays hatched."""

    BASE = {"fiscal_year": 2024, "fiscal_q": 4, "revenue": 130.0, "derived": True, "lookahead": False}

    def test_derived_issue(self):
        self.assertIsNone(fm.derived_issue(self.BASE))                             # agrees: no issue
        self.assertIsNone(fm.derived_issue(dict(self.BASE, derived=False, revenue=-5.0)))   # reported
        self.assertIn("정정", fm.derived_issue(dict(self.BASE, lookahead=True)))
        self.assertIn("음수", fm.derived_issue(dict(self.BASE, revenue=-5.0)))
        self.assertIsNone(fm.derived_issue(dict(self.BASE, revenue=None)))         # no revenue (financial filer)
        self.assertIsNone(fm.derived_issue(dict(self.BASE, revenue=0.0)))


@pytest.mark.ui
class TestDerivedQuarterChart(unittest.TestCase):
    """The chart side of 8.125, on the Samsung fixture (Q4 2024 = 460 - 330)."""

    setUp = TestTab.setUp
    _tab = TestTab._tab

    def _hatches(self, t):
        return [p.get_hatch() for p in t._results_ax.patches]

    def test_a_sound_q4_is_drawn_like_the_others(self):
        t = self._tab()
        self.assertEqual(t._mode, "q")
        q4 = next(r for r in t._marker_rows if (r["fiscal_year"], r["fiscal_q"]) == (2024, 4))
        self.assertTrue(q4["derived"])
        self.assertEqual(self._hatches(t), [None] * len(t._results_ax.patches))
        # The table still marks it as computed.
        idx = t._marker_rows.index(q4)
        self.assertTrue(t._table.horizontalHeaderItem(idx).text().endswith("†"))

    def test_a_doubtful_q4_stays_hatched_and_says_why(self):
        t = self._tab()
        rows = [dict(r) for r in t._marker_rows]
        idx = next(i for i, r in enumerate(rows) if (r["fiscal_year"], r["fiscal_q"]) == (2024, 4))
        rows[idx]["lookahead"] = True
        t._draw_results_chart(rows)
        hatches = self._hatches(t)
        self.assertEqual(hatches[idx], "////")
        self.assertEqual([h for i, h in enumerate(hatches) if i != idx], [None] * (len(hatches) - 1))

        class _Ev:
            def __init__(self, ax, x):
                self.inaxes, self.xdata = ax, x
        t._on_chart_motion(_Ev(t._marker_ax, idx + 0.1))
        self.assertIn("빗금: 사업보고서 이후 정정된 3분기로 계산", t._marker_box.get_text())

    def test_the_year_in_progress_stays_hatched_in_the_annual_view(self):
        t = self._tab()
        t.set_mode("y")
        rows = t._marker_rows
        self.assertTrue(rows[-1].get("partial_q"))
        self.assertEqual(self._hatches(t)[-1], "////")


class TestAnnualRestated(unittest.TestCase):
    """docs/ui.md 8.145 (user direction 2026-12-12): a Q4 whose revenue cannot
    be computed because the annual total is below the Q3 cumulative (stored
    empty since 8.144) is marked "연간 재작성" in the chart, the hover box and
    the notes row."""

    @staticmethod
    def _rev(fq, value_q, value_ytd, derived=0, fs_div="CFS"):
        return {"fiscal_year": 2024, "fiscal_q": fq, "metric": "revenue", "fs_div": fs_div, "currency": "KRW",
                "value_q": value_q, "value_ytd": value_ytd, "derived": derived, "rcept_no": f"r{fq}",
                "rcept_dt": "2025-03-10", "period_end": f"2024-{fq * 3:02d}-30", "yoy": None, "qoq": None,
                "turn": None}

    def _q4(self, q4_value, annual, q3_ytd=300.0, q3_fs="CFS"):
        rows = [self._rev(3, 100.0, q3_ytd, fs_div=q3_fs), self._rev(4, q4_value, annual, derived=1)]
        return fm.quarter_rows({"rows": rows})[-1]

    def test_flag(self):
        self.assertTrue(self._q4(None, 200.0)["annual_restated"])       # stored empty (8.144)
        self.assertTrue(self._q4(-100.0, 200.0)["annual_restated"])     # a file not yet migrated
        self.assertFalse(self._q4(100.0, 400.0)["annual_restated"])     # annual above the Q3 cumulative
        self.assertFalse(self._q4(None, 200.0, q3_ytd=None)["annual_restated"])    # Q3 unknown
        self.assertFalse(self._q4(None, 200.0, q3_fs="OFS")["annual_restated"])    # another basis
        q3 = fm.quarter_rows({"rows": [self._rev(3, 100.0, 300.0)]})[-1]
        self.assertFalse(q3["annual_restated"])

    def test_issue_and_note(self):
        from ui.dialogs.stock_financials import StockFinancialsTab
        r = self._q4(None, 200.0)
        self.assertIn("연간 재작성", fm.derived_issue(r))
        self.assertIn("연간 재작성", StockFinancialsTab._note(r)[0])
        self.assertNotIn("연간 재작성", StockFinancialsTab._note(self._q4(100.0, 400.0))[0])

    setUp = TestTab.setUp
    _tab = TestTab._tab

    @pytest.mark.ui
    def test_the_empty_bar_is_labelled(self):
        t = self._tab()
        rows = [dict(r) for r in t._marker_rows]
        idx = next(i for i, r in enumerate(rows) if (r["fiscal_year"], r["fiscal_q"]) == (2024, 4))
        rows[idx].update(revenue=None, op_margin=None, annual_restated=True)
        t._draw_results_chart(rows)
        labels = [a for a in t._results_ax.texts if a.get_text() == "연간 재작성"]
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels[0].xy[0], idx)
        self.assertEqual(len(t._results_ax.patches), len(rows) - 1)     # no bar for it

        class _Ev:
            def __init__(self, ax, x):
                self.inaxes, self.xdata = ax, x
        t._on_chart_motion(_Ev(t._marker_ax, idx + 0.1))
        self.assertIn("빈칸: 연간 재작성", t._marker_box.get_text())


class TestReviewAgy2Model(unittest.TestCase):
    """review_agy 2 (2026-11-27): periods join only on the same breakdown axis,
    a period of unsettled basis derives nothing, and the CAGR ends at the
    newest full year."""

    @staticmethod
    def _row(fy, fq, rev, axis="segment", raw="A", status="ok", basis="ytd"):
        return {**_seg_row(fy, fq, raw, rev, source="html_segment", basis=basis, level="segment"),
                "check_status": status, "axis": axis}

    def _years(self, *values, **kw):
        rows = [self._row(2023 + i, 4, v, **kw) for i, v in enumerate(values) if v is not None]
        keys = [(2023 + i, 4) for i in range(len(values))]
        return fm.segment_view({"segments": rows}, keys=keys)["segments"][0]

    def test_cagr_ends_at_the_newest_year(self):
        self.assertAlmostEqual(self._years(100.0, 120.0, 150.0)["cagr"], 1.5 ** 0.5 - 1)
        # The review's cases: an end of zero is -100 %, not the +20 % of the two years before.
        zero = self._years(100.0, 120.0, 0.0)
        self.assertEqual((zero["yoy"][2], zero["cagr"]), (-1.0, -1.0))
        # The newest year missing: no CAGR (an older stretch is not the current one).
        self.assertIsNone(self._years(100.0, 120.0, None)["cagr"])
        # ... or unverified.
        rows = [self._row(2023, 4, 100.0), self._row(2024, 4, 120.0), self._row(2025, 4, 150.0, status="sum_mismatch")]
        self.assertIsNone(fm.segment_view({"segments": rows})["segments"][0]["cagr"])
        # The run ends at a year that is missing, so the CAGR starts after it.
        self.assertAlmostEqual(self._years(50.0, None, 100.0, 120.0)["cagr"], 0.2)
        # A start of zero has no rate; a zero in between does not end the run.
        self.assertIsNone(self._years(0.0, 120.0, 150.0)["cagr"])
        self.assertAlmostEqual(self._years(100.0, 0.0, 121.0)["cagr"], 0.1)
        # The year in progress is not the end year.
        rows = [self._row(2023, 4, 100.0), self._row(2024, 4, 121.0), self._row(2025, 2, 10.0)]
        self.assertAlmostEqual(fm.segment_view({"segments": rows})["segments"][0]["cagr"], 0.21)

    def test_periods_join_only_on_the_same_axis(self):
        # Regions one year, business segments the next, both with a "기타".
        rows = [self._row(2023, 4, 100.0, "region", raw="기타"), self._row(2024, 4, 120.0, "region", raw="기타"),
                self._row(2025, 4, 150.0, "segment", raw="기타")]
        sv = fm.segment_view({"segments": rows})
        a = sv["segments"][0]
        self.assertEqual([c["axis"] for c in sv["columns"]], ["region", "region", "segment"])
        self.assertEqual(a["values"], [100.0, 120.0, 150.0])                  # shown as disclosed
        self.assertAlmostEqual(a["yoy"][1], 0.2)
        self.assertIsNone(a["yoy"][2])                                        # not region -> segment
        self.assertIsNone(a["cagr"])                                          # the run on the newest axis is one year
        # The quarter split and the quarterly YoY stay on one axis too.
        q = [self._row(2025, 1, 80.0, "sales_type"), self._row(2025, 2, 100.0, "segment"),
             self._row(2024, 2, 30.0, "segment", basis="q")]
        b = fm.segment_view({"segments": q}, mode="q", keys=[(2024, 2), (2025, 1), (2025, 2)])["segments"][0]
        self.assertEqual((b["values"], b["yoy"]), ([30.0, 80.0, None], [None, None, None]))
        # Rows stored before the axis was kept say nothing and join as before.
        old = [self._row(2023, 4, 100.0, None), self._row(2024, 4, 120.0, "segment")]
        self.assertAlmostEqual(fm.segment_view({"segments": old})["segments"][0]["yoy"][1], 0.2)

    def test_axis_label_only_where_it_differs_from_the_level(self):
        self.assertIsNone(fm.axis_label({"axis": "segment", "level": "segment", "source": "xbrl"}))
        self.assertIsNone(fm.axis_label({"axis": "product", "level": "product", "source": "biz_product"}))
        self.assertIsNone(fm.axis_label({"axis": None, "level": "segment", "source": "xbrl"}))
        self.assertIsNone(fm.axis_label({"axis": "segment", "level": "segment", "source": "single"}))
        self.assertEqual(fm.axis_label({"axis": "region", "level": "segment", "source": "html_segment"}), "지역")
        self.assertEqual(fm.axis_label({"axis": "product", "level": "segment", "source": "html_product"}), "제품")
        self.assertEqual(fm.axis_label({"axis": "sales_type", "level": "segment", "source": "html_product"}), "매출 유형")

    def test_a_period_of_unsettled_basis_derives_nothing(self):
        """The amounts reconcile (status ok) but the table names no period (basis None)."""
        rows = [self._row(2025, 1, 60.0, basis="q"), self._row(2025, 2, 100.0, basis=None),
                self._row(2025, 3, 180.0), self._row(2024, 2, 50.0, basis="q")]
        keys = [(2024, 2), (2025, 1), (2025, 2), (2025, 3)]
        sv = fm.segment_view({"segments": rows}, mode="q", keys=keys)
        self.assertEqual([(c["status"], c["verified"]) for c in sv["columns"]],
                         [("ok", True), ("ok", True), ("basis_unknown", False), ("ok", True)])
        a = sv["segments"][0]
        # Neither Q2 itself (3-month or cumulative?) nor Q3 = 180 - Q2 is derived, and no YoY.
        self.assertEqual((a["values"], a["yoy"]), ([50.0, 60.0, None, None], [None, None, None, None]))
        # The annual view shows the amount as disclosed and compares nothing with it.
        years = [self._row(2024, 4, 100.0), self._row(2025, 4, 120.0, basis=None)]
        b = fm.segment_view({"segments": years})
        self.assertEqual((b["segments"][0]["values"], b["segments"][0]["yoy"], b["segments"][0]["cagr"]),
                         ([100.0, 120.0], [None, None], None))
        self.assertEqual(b["columns"][1]["status"], "basis_unknown")
        self.assertEqual(fm.CHECK_LABELS["basis_unknown"][0], "기간 미확정")


if __name__ == "__main__":
    unittest.main()


class TestRegroupedSegmentsAreNotDifferenced(unittest.TestCase):
    """Review fable 2026-12-13 dart #1: a half-year table that regroups the
    lines (A takes B in, C is new) gave A's Q2 = 30 - 10 = 20 of a 17 quarter."""

    @staticmethod
    def _data(h1_codes):
        def seg(fq, code, rev, basis):
            return {"fiscal_year": 2025, "fiscal_q": fq, "level": "segment", "segment_raw": code,
                    "segment_code": code, "revenue": rev, "op_income": None, "basis": basis,
                    "source": "html_segment", "check_status": "ok", "rcept_no": f"r{fq}",
                    "rcept_dt": "2025-05-15", "axis": "segment"}

        def rev(fq, q, ytd):
            return {"fiscal_year": 2025, "fiscal_q": fq, "metric": "revenue", "value_q": q, "value_ytd": ytd,
                    "fs_div": "CFS", "currency": "KRW", "derived": 0, "rcept_no": f"r{fq}",
                    "rcept_dt": "2025-05-15", "period_end": f"2025-0{3 * fq}", "yoy": None, "qoq": None, "turn": None}
        return {"rows": [rev(1, 18, 18), rev(2, 17, 35)],
                "segments": [seg(1, "A", 10, "q"), seg(1, "B", 8, "q")]
                + [seg(2, c, v, "ytd") for c, v in h1_codes],
                "segment_status": {(2025, 1): ("ok", "html_segment"), (2025, 2): ("ok", "html_segment")}}

    def test_regrouped_lines_leave_the_quarter_empty(self):
        from ui import dart_financials_model as fm
        view = fm.segment_view(self._data([("A", 30), ("C", 5)]), mode="q", level="segment")
        self.assertEqual([c["label"] for c in view["columns"]], ["2025 1Q"])

    def test_the_same_lines_are_differenced(self):
        from ui import dart_financials_model as fm
        view = fm.segment_view(self._data([("A", 21), ("B", 14)]), mode="q", level="segment")
        values = {s["name"]: s["values"] for s in view["segments"]}
        self.assertEqual(values["A"], [10, 11])
        self.assertEqual(values["B"], [8, 6])


class TestUnitSuspectGap(unittest.TestCase):
    """docs/ui.md 8.161: a period not stored for its unit error is an empty,
    marked quarter between real ones -- never the first or the latest."""

    @staticmethod
    def _rev(fy, fq):
        return {"fiscal_year": fy, "fiscal_q": fq, "metric": "revenue", "value_q": 10.0, "value_ytd": 10.0 * fq,
                "fs_div": "CFS", "currency": "KRW", "derived": 0, "rcept_no": f"r{fy}{fq}",
                "rcept_dt": f"{fy}-05-15", "period_end": f"{fy}-0{3 * fq}", "yoy": None, "qoq": None, "turn": None}

    def test_only_inner_gaps_and_the_year_row_says_so(self):
        from ui import dart_financials_model as fm
        rows = [self._rev(2023, q) for q in (1, 2, 3)] + [self._rev(2024, 1)]
        data = {"rows": rows, "unit_suspects": [(2022, 4), (2023, 4), (2024, 2)]}
        quarters = fm.quarter_rows(data)
        self.assertEqual([(q["fiscal_year"], q["fiscal_q"]) for q in quarters if q.get("unit_suspect")], [(2023, 4)])
        years = {y["fiscal_year"]: y for y in fm.annual_rows(quarters)}
        self.assertTrue(years[2023]["unit_suspect"])
        self.assertIsNone(years[2023]["revenue"])
        self.assertFalse(years[2024]["unit_suspect"])
        self.assertFalse(years[2024]["basis_changed"])

    @pytest.mark.ui
    def test_the_note_cell(self):
        from ui.dialogs.stock_financials import StockFinancialsTab
        self.assertIn("단위 오류", StockFinancialsTab._note({"unit_suspect": True})[0])
