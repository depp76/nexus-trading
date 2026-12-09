"""tests/test_dart_fable_review.py -- code review fable 2026-12-09 of the DART
package: a reply of another period is never stored (#1), the closest
reconciling segment reading (#2), the business section's date columns and
column periods (#3), a three-month amount equal to its cumulative (#4), the
reader version in seg_fetch (#5), short fiscal years (#6), the atomic stale
lock take-over (#7), the unit check per currency with a level change (#8) --
and the schema 19 migration that fixes the stored data."""
import json
import os
import unittest
from unittest import mock

from data.dart import financials as fin
from data.dart import lock as lockmod
from data.dart import query
from data.dart import segments as seg
from data.dart.lock import LockLost, SyncLock
from data.dart.migrations import connect
from data.dart.segments import versions
from data.dart.store import SCHEMA_VERSION
from tests.test_dart import SAMSUNG, FakeDart, _doc, _is_rows, _TmpMixin
from tests.test_dart_segments import _biz_doc, _table

CORP, STOCK = "00777777", "777777"
Q1, H1, Q3, ANNUAL = "11013", "11012", "11014", "11011"


class _Db(_TmpMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.conn = connect(self.db)
        self.addCleanup(self.conn.close)
        self.conn.execute("INSERT INTO company(corp_code, stock_code, corp_name, fiscal_month) "
                          "VALUES (?, ?, 'x', 12)", (CORP, STOCK))

    def filing(self, rcept, year, reprt):
        self.conn.execute("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt) "
                          "VALUES (?, ?, ?, ?, ?)", (rcept, CORP, reprt, year,
                                                     f"{rcept[:4]}-{rcept[4:6]}-{rcept[6:8]}"))

    def reopen_at(self, version: int):
        """The DB as a collector of schema `version` left it, opened again."""
        self.conn.execute("UPDATE sync_state SET value = ? WHERE key = 'schema_version'", (str(version),))
        self.conn.commit()
        self.conn.close()
        self.conn = connect(self.db)
        self.addCleanup(self.conn.close)

    def rows(self, year, q, metric="revenue"):
        return [tuple(r) for r in self.conn.execute(
            "SELECT value_q, value_ytd, rcept_no FROM fin_std WHERE corp_code = ? AND fiscal_year = ? "
            "AND fiscal_q = ? AND metric = ? ORDER BY rcept_no", (CORP, year, q, metric))]


# ---- #1: the period check for every filer ---------------------------------------------

class TestPeriodCheckForDecemberFilers(_TmpMixin, unittest.TestCase):
    """웹케시 2022 Q1: the API answered with the 2023 Q1 report. Its amounts are
    not stored as 2022 Q1; the receipt's own document is read instead."""

    def setUp(self):
        super().setUp()
        self.fake.list_rows.append(FakeDart._lr(SAMSUNG, "005930", "삼성전자", "Y", "분기보고서 (2024.03)",
                                                "20240515000011"))
        # bsns_year 2024 Q1 answered with the 2025 Q1 receipt (listed as 2025 Q1).
        self.fake.fin[(SAMSUNG, "2024", Q1, "CFS")] = _is_rows("999", "99", "9", "9", "20250515000001")

    def test_a_reply_of_another_period_goes_to_the_document(self):
        self.fake.documents["20240515000011"] = _doc()
        self.assertEqual(self.sync("backfill", tickers=["005930"]).status, "done")
        conn = connect(self.db)
        self.addCleanup(conn.close)
        got = {r[0] for r in conn.execute("SELECT rcept_no FROM fin_std WHERE fiscal_year = 2024 AND fiscal_q = 1")}
        self.assertEqual(got, {"20240515000011"})
        self.assertEqual(conn.execute("SELECT status, src_rcept_no FROM fin_fetch WHERE rcept_no = '20240515000011'")
                         .fetchone()[:], ("document", "20240515000011"))
        # 2025 Q1 itself is untouched.
        rev = [r for r in query.get_financials("005930", conn=conn, metrics=["revenue"])
               if (r["fiscal_year"], r["fiscal_q"]) == (2025, 1)]
        self.assertEqual(rev[0]["value_q"], 100.0)

    def test_without_a_document_the_period_has_no_data(self):
        self.assertEqual(self.sync("backfill", tickers=["005930"]).status, "done")
        conn = connect(self.db)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM fin_std WHERE fiscal_year = 2024").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT status FROM fin_fetch WHERE rcept_no = '20240515000011'").fetchone()[0],
                         "no_data")


class TestForeignPeriodMigration(_Db):
    """Schema 19: rows a collector of 18 stored under another period's receipt."""

    def test_rows_of_another_period_are_taken_out_and_asked_again(self):
        self.filing("20230515000001", 2023, Q1)
        self.filing("20240515000002", 2024, Q1)
        fin.store_period(self.conn, CORP, 2024, Q1, "OFS", _is_rows("150", "15", "10", "", "20240515000002"))
        # The old collector stored 2023 Q1 from the 2024 Q1 reply.
        fin.store_period(self.conn, CORP, 2023, Q1, "OFS", _is_rows("150", "15", "10", "", "20240515000002"))
        self.conn.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div) "
                          "VALUES ('20230515000001', 'ok', '20240515000002', 'OFS')")
        self.conn.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div) "
                          "VALUES ('20240515000002', 'ok', '20240515000002', 'OFS')")
        self.reopen_at(18)
        self.assertEqual(self.rows(2023, 1), [])
        self.assertEqual(self.rows(2024, 1), [(150.0, 150.0, "20240515000002")])
        self.assertEqual([r[0] for r in self.conn.execute("SELECT rcept_no FROM fin_fetch")], ["20240515000002"])
        self.assertEqual(self.conn.execute("SELECT value FROM sync_state WHERE key = 'schema_version'").fetchone()[0],
                         str(SCHEMA_VERSION))


# ---- #2: the closest reconciling reading -----------------------------------------------

class TestClosestReading(unittest.TestCase):

    def test_an_exact_reading_wins_over_one_within_the_tolerance(self):
        # 삼성에스디에스 2025: gross segments 0.54 % off, external revenue exact.
        gross = seg.Candidate("xbrl", [("IT서비스", 7717.5), ("물류", 7979.5)], [("내부거래 제거", -1842.7)])
        net = seg.Candidate("xbrl", [("IT서비스", 6543.5), ("물류서비스", 7386.4)])
        c, basis, residual, status = seg.choose([gross, net], None, 13929.9, 4)
        self.assertEqual((c.items, basis, residual, status), (net.items, "ytd", 0.0, "ok"))

    def test_a_tie_keeps_the_order_read(self):
        a = seg.Candidate("xbrl", [("A", 60.0), ("B", 40.0)])
        b = seg.Candidate("xbrl", [("C", 30.0), ("D", 70.0)])
        self.assertIs(seg.choose([a, b], None, 100.0, 4)[0], a)

    def test_a_lower_rank_is_not_preferred_for_being_closer(self):
        segments = seg.Candidate("html_segment", [("가부문", 60.0), ("나부문", 39.5)])
        regions = seg.Candidate("html_segment", [("국내", 60.0), ("해외", 40.0)])
        self.assertIs(seg.choose([regions, segments], None, 100.0, 4)[0], segments)

    def test_the_net_reading_is_taken_under_renamed_members(self):
        gross = seg.Candidate("xbrl", [("IT", 60.0), ("물류", 50.0)], [("내부거래 제거", -10.0)])
        net = seg.Candidate("xbrl", [("IT서비스", 55.0), ("물류서비스", 45.0)])
        self.assertIs(seg.choose([gross, net], None, 100.0, 4)[0], net)
        other = seg.Candidate("xbrl", [("반도체", 55.0), ("디스플레이", 45.0)])
        self.assertIs(seg.choose([gross, other], None, 100.0, 4)[0], gross)      # other segments: no swap


# ---- #3: the business section's columns -----------------------------------------------

def _sales(head, rows):
    return "<P>가. 매출실적</P><P>(단위 : 원)</P>" + _table(rows, [head])


class TestBusinessColumns(unittest.TestCase):

    def test_a_date_column_is_no_amount(self):
        # 넥스틴: "생산(판매)개시일" 2016.09 ... was added up as revenue.
        by_head = _sales(["품목", "생산(판매)개시일", "매출액"], [["가", "2016.09", "60"], ["나", "2021.06", "40"]])
        self.assertEqual([c.label for c in seg.biz_candidates(_biz_doc("", by_head))], ["biz 품목 / 매출액"])
        by_cells = _sales(["품목", "출시", "매출액"], [["가", "2016.09", "60"], ["나", "2021.06.30", "40"]])
        self.assertEqual([c.label for c in seg.biz_candidates(_biz_doc("", by_cells))], ["biz 품목 / 매출액"])

    def test_dashes_make_the_current_column_an_amount_column(self):
        # LB세미콘 2025: the current column held "-" in most lines and was taken
        # for a label column, the prior term's column for the current one.
        t = _sales(["매출유형", "품목", "제26기", "제25기"],
                   [["용역", "반도체", "421,800", "290,355"], ["제품", "반도체", "-", "-"],
                    ["제품", "모듈", "-", "100"], ["상품", "기타", "-", "-"], ["제품", "2차전지", "5,164", "11,809"]])
        cands = {c.label: c.when for c in seg.biz_candidates(_biz_doc("", t), first_year=2025)}
        self.assertEqual(cands, {"biz 품목 / 제26기": "cur", "biz 품목 / 제25기": "prev"})

    def test_a_term_or_year_before_the_reports_is_a_prior_period(self):
        price = "<P>나. 가격변동추이</P>" + _table([["반도체", "10"]], [["품목", "제26기"]])
        only_prev = _sales(["품목", "제25기"], [["반도체", "437,351"], ["2차전지", "13,514"]])
        cands = seg.biz_candidates(_biz_doc(price, only_prev))
        self.assertEqual([c.when for c in cands], ["prev"])
        self.assertIsNone(seg.choose_biz(cands, None, 479_782.0, fiscal_q=4))       # no 15 % residual either
        by_year = _sales(["품목", "2023년"], [["A", "54,354"], ["B", "21,023"]])
        self.assertEqual([c.when for c in seg.biz_candidates(_biz_doc("", by_year), first_year=2024)], ["prev"])
        self.assertEqual([c.when for c in seg.biz_candidates(_biz_doc("", by_year))], [None])   # period unknown
        paired = _sales(["품목", "2024년(제15기)"], [["A", "54,354"], ["B", "21,023"]])
        self.assertEqual([c.when for c in seg.biz_candidates(_biz_doc("", paired), first_year=2025)], ["prev"])

    def test_no_residual_for_an_unstated_column_beside_a_current_one(self):
        t = _sales(["품목", "당기", "매출액"], [["A", "30", "50"], ["B", "20", "45"]])
        cands = seg.biz_candidates(_biz_doc("", t))
        self.assertEqual({c.label: c.residual_ok for c in cands}, {"biz 품목 / 당기": True, "biz 품목 / 매출액": False})
        self.assertIsNone(seg.choose_biz(cands, None, 110.0, fiscal_q=4))
        alone = seg.biz_candidates(_biz_doc("", _sales(["품목", "매출액"], [["A", "50"], ["B", "45"]])))
        self.assertIsNotNone(seg.choose_biz(alone, None, 110.0, fiscal_q=4))       # nothing says it is another period
        restored = seg._from_json(seg._to_json(cands))
        self.assertEqual([c.residual_ok for c in restored], [c.residual_ok for c in cands])


# ---- #4: a three-month amount equal to its cumulative ----------------------------------

class TestCumulativeAsQuarter(_Db):
    """DL 2024: H1's three-month column holds the half's total, Q3's the nine months'."""

    def test_the_quarter_is_the_cumulative_minus_the_quarter_before(self):
        fin.store_period(self.conn, CORP, 2024, Q1, "OFS", _is_rows("100", "10", "8", "", "20240515000001"))
        fin.store_period(self.conn, CORP, 2024, H1, "OFS", _is_rows("220", "22", "17", "", "20240814000002",
                                                                     add={"rev": "220", "op": "22", "ni": "17"}))
        fin.store_period(self.conn, CORP, 2024, Q3, "OFS", _is_rows("350", "30", "20", "", "20241114000003",
                                                                     add={"rev": "350", "op": "30", "ni": "20"}))
        self.assertEqual(self.rows(2024, 2), [(120.0, 220.0, "20240814000002")])
        self.assertEqual(self.rows(2024, 3), [(130.0, 350.0, "20241114000003")])
        self.assertEqual(self.conn.execute("SELECT q_derived FROM fin_std WHERE fiscal_q = 3 AND metric = 'revenue'")
                         .fetchone()[0], 1)

    def test_a_quarter_before_received_later_fixes_it(self):
        fin.store_period(self.conn, CORP, 2024, H1, "OFS", _is_rows("220", "22", "17", "", "20240814000002",
                                                                     add={"rev": "220", "op": "22", "ni": "17"}))
        self.assertEqual(self.rows(2024, 2), [(220.0, 220.0, "20240814000002")])      # nothing to subtract yet
        fin.store_period(self.conn, CORP, 2024, Q1, "OFS", _is_rows("100", "10", "8", "", "20240515000001"))
        self.assertEqual(self.rows(2024, 2), [(120.0, 220.0, "20240814000002")])

    def test_a_first_half_with_an_empty_first_quarter_is_kept(self):
        fin.store_period(self.conn, CORP, 2024, Q1, "OFS", _is_rows("0", "10", "8", "", "20240515000001"))
        fin.store_period(self.conn, CORP, 2024, H1, "OFS", _is_rows("220", "22", "17", "", "20240814000002",
                                                                     add={"rev": "220", "op": "32", "ni": "25"}))
        self.assertEqual(self.rows(2024, 2), [(220.0, 220.0, "20240814000002")])

    def test_schema_19_fixes_the_stored_rows(self):
        fin.store_period(self.conn, CORP, 2024, Q1, "OFS", _is_rows("100", "10", "8", "", "20240515000001"))
        fin.store_period(self.conn, CORP, 2024, H1, "OFS", _is_rows("220", "22", "17", "", "20240814000002",
                                                                     add={"rev": "220", "op": "22", "ni": "17"}))
        self.conn.execute("UPDATE fin_std SET value_q = value_ytd, derived = 0, q_derived = 0 WHERE fiscal_q = 2")
        self.reopen_at(18)
        self.assertEqual(self.rows(2024, 2), [(120.0, 220.0, "20240814000002")])


# ---- #5: the reader version in seg_fetch -----------------------------------------------
# The sync side (a period read by an older reader is read again from its slice)
# is TestSegmentSync.test_an_old_reading_is_read_again_from_the_slice.

class TestReaderVersionColumn(_TmpMixin, unittest.TestCase):

    def test_schema_19_adds_the_column(self):
        conn = connect(self.db)
        conn.executescript("DROP TABLE seg_fetch; CREATE TABLE seg_fetch (rcept_no TEXT PRIMARY KEY, "
                           "status TEXT NOT NULL, source TEXT, detail TEXT, fetched_at TEXT);"
                           "INSERT INTO seg_fetch VALUES ('r1', 'ok', 'xbrl', '', '');"
                           "UPDATE sync_state SET value = '18' WHERE key = 'schema_version';")
        conn.close()
        conn = connect(self.db)
        self.addCleanup(conn.close)
        self.assertEqual(tuple(conn.execute("SELECT rcept_no, version FROM seg_fetch").fetchone()), ("r1", None))
        seg.record_fetch(conn, "r2", "ok", "xbrl")
        self.assertEqual(conn.execute("SELECT version FROM seg_fetch WHERE rcept_no = 'r2'").fetchone()[0],
                         versions.read_version())


# ---- #6: short fiscal years --------------------------------------------------------------

class TestShortFiscalYears(_Db):

    def short_year(self, year, end_month, months):
        self.conn.execute("INSERT INTO fiscal_period(corp_code, fiscal_year, end_idx, months) VALUES (?, ?, ?, ?)",
                          (CORP, year, year * 12 + end_month - 1, months))

    def test_a_nine_month_year_subtracts_its_last_quarterly_report(self):
        self.short_year(2022, 12, 9)
        fin.store_period(self.conn, CORP, 2022, Q1, "OFS", _is_rows("100", "10", "8", "", "20220815000001"))
        fin.store_period(self.conn, CORP, 2022, H1, "OFS", _is_rows("120", "12", "9", "", "20221114000002",
                                                                     add={"rev": "220", "op": "22", "ni": "17"}))
        fin.store_period(self.conn, CORP, 2022, ANNUAL, "OFS", _is_rows("360", "40", "30", "", "20230320000003"))
        self.assertEqual(self.rows(2022, 4), [(140.0, 360.0, "20230320000003")])

    def test_a_three_month_year_is_its_own_last_quarter(self):
        self.short_year(2025, 12, 3)
        fin.store_period(self.conn, CORP, 2025, ANNUAL, "OFS", _is_rows("90", "9", "5", "", "20260320000001"))
        self.assertEqual(self.rows(2025, 4), [(90.0, 90.0, "20260320000001")])

    def test_a_quarterly_report_received_after_the_annual_restates_it(self):
        self.short_year(2023, 12, 6)
        fin.store_period(self.conn, CORP, 2023, ANNUAL, "OFS", _is_rows("200", "20", "10", "", "20240320000002"))
        self.assertEqual(self.rows(2023, 4), [(None, 200.0, "20240320000002")])
        fin.store_period(self.conn, CORP, 2023, Q1, "OFS", _is_rows("80", "8", "4", "", "20240401000003"))
        self.assertEqual(self.rows(2023, 4), [(None, 200.0, "20240320000002"), (120.0, 200.0, "20240401000003")])

    def test_schema_19_derives_the_stored_short_years(self):
        self.short_year(2025, 12, 3)
        fin.store_period(self.conn, CORP, 2025, ANNUAL, "OFS", _is_rows("90", "9", "5", "", "20260320000001"))
        self.conn.execute("UPDATE fin_std SET value_q = NULL WHERE fiscal_q = 4")
        self.reopen_at(18)
        self.assertEqual(self.rows(2025, 4), [(90.0, 90.0, "20260320000001")])

    def test_no_growth_across_a_change_of_fiscal_month(self):
        # FY2024 ran April 2024 - March 2025 (fiscal month 3); FY2025 is the
        # nine months to December 2025. Their fourth quarters end 9 months apart.
        self.conn.execute("UPDATE company SET fiscal_month = 12 WHERE corp_code = ?", (CORP,))
        self.conn.execute("INSERT INTO fiscal_period(corp_code, fiscal_year, end_idx, months) VALUES (?, 2024, ?, 12)",
                          (CORP, 2025 * 12 + 2))
        self.short_year(2025, 12, 9)
        fin.store_period(self.conn, CORP, 2024, Q3, "OFS", _is_rows("50", "5", "3", "", "20250214000001",
                                                                     add={"rev": "150", "op": "15", "ni": "9"}))
        fin.store_period(self.conn, CORP, 2024, ANNUAL, "OFS", _is_rows("200", "20", "12", "", "20250620000002"))
        fin.store_period(self.conn, CORP, 2025, H1, "OFS", _is_rows("60", "6", "4", "", "20251114000003",
                                                                     add={"rev": "110", "op": "11", "ni": "7"}))
        fin.store_period(self.conn, CORP, 2025, ANNUAL, "OFS", _is_rows("180", "18", "11", "", "20260320000004"))
        rows = {(r["fiscal_year"], r["fiscal_q"]): r for r in query.get_financials(STOCK, conn=self.conn,
                                                                                   metrics=["revenue"])}
        self.assertEqual(rows[(2025, 4)]["value_q"], 70.0)
        self.assertEqual(rows[(2024, 4)]["value_q"], 50.0)
        self.assertIsNone(rows[(2025, 4)]["yoy"])                  # FY2024 Q4 ended March 2025, not Dec 2024
        self.assertIsNone(rows[(2025, 4)]["turn"])


# ---- #7: the stale lock ----------------------------------------------------------------

class TestLockTakeOver(_TmpMixin, unittest.TestCase):

    def _lock(self, clock):
        os.makedirs(self.cache, exist_ok=True)
        return SyncLock(self.lock, clock=lambda: clock[0])

    def test_a_lock_rewritten_during_the_take_over_is_put_back(self):
        clock = [1000.0]
        stale = self._lock(clock)
        self.assertTrue(stale.acquire())
        clock[0] += lockmod.STALE_AFTER + 1
        fresh = {"pid": os.getpid(), "started": clock[0], "beat": clock[0], "nonce": "fresh"}
        real_rename = os.rename

        def rename(src, dst):
            # Another collector took the stale lock over and wrote its own
            # between our judging the file and our renaming it.
            with open(src, "w", encoding="utf-8") as f:
                json.dump(fresh, f)
            real_rename(src, dst)

        third = self._lock(clock)
        with mock.patch.object(lockmod.os, "rename", side_effect=rename):
            self.assertFalse(third.acquire())
        with open(self.lock, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["nonce"], "fresh")
        self.assertEqual(sorted(os.listdir(self.cache)), ["sync.lock"])       # nothing left aside

    def test_a_stale_lock_is_taken_over_once(self):
        clock = [1000.0]
        self.assertTrue(self._lock(clock).acquire())
        clock[0] += lockmod.STALE_AFTER + 1
        second = self._lock(clock)
        self.assertTrue(second.acquire())
        self.assertFalse(self._lock(clock).acquire())                          # the new lock is live
        self.assertEqual(sorted(os.listdir(self.cache)), ["sync.lock"])

    def test_a_run_that_lost_its_lock_stops(self):
        with mock.patch.object(SyncLock, "refresh", side_effect=LockLost("taken over")):
            res = self.sync("auto")
        self.assertEqual((res.status, res.stop_reason), ("partial", "lock_lost"))
        self.assertFalse(os.path.exists(self.lock))


# ---- #8: the unit check ----------------------------------------------------------------

class TestUnitCheck(_Db):

    def store(self, year, reprt, rev, rcept, currency="KRW"):
        rows = _is_rows(rev, "1", "1", "", rcept)
        for r in rows:
            r["currency"] = currency
        fin.store_period(self.conn, CORP, year, reprt, "OFS", rows)

    def test_amounts_are_compared_within_their_currency(self):
        for i, (year, reprt) in enumerate([(2022, Q1), (2022, H1), (2022, Q3)]):
            self.store(year, reprt, "10,000,000", f"2022{i + 5:02d}15000001", "USD")
        self.store(2023, Q1, "12,000,000,000,000", "20230515000002", "KRW")    # moved to KRW
        self.assertEqual(self.rows(2023, 1)[0][0], 12e12)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM fin_issue WHERE kind = 'unit_suspect'").fetchone()[0],
                         0)

    def test_two_receipts_in_a_row_at_one_scale_are_a_level_change(self):
        for i, (year, reprt) in enumerate([(2022, Q1), (2022, H1), (2022, Q3)]):
            self.store(year, reprt, "50,000,000", f"2022{i + 5:02d}15000001")
        self.store(2023, Q1, "900,000,000,000", "20230515000002")             # a SPAC merged: put aside first
        self.conn.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no) "
                          "VALUES ('20230515000002', 'ok', '20230515000002')")
        self.assertEqual(self.rows(2023, 1), [])
        self.store(2023, H1, "950,000,000,000", "20230814000003")              # the next period at the same level
        self.assertEqual(self.rows(2023, 2)[0][2], "20230814000003")
        # The one put aside is asked again and stored now.
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM fin_fetch WHERE rcept_no = '20230515000002'")
                         .fetchone()[0], 0)
        self.store(2023, Q1, "900,000,000,000", "20230515000002")
        self.assertEqual(self.rows(2023, 1)[0][2], "20230515000002")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM fin_issue WHERE kind = 'unit_suspect'").fetchone()[0],
                         0)

    def test_a_single_jump_is_still_put_aside(self):
        for i, (year, reprt) in enumerate([(2022, Q1), (2022, H1), (2022, Q3)]):
            self.store(year, reprt, "50,000,000", f"2022{i + 5:02d}15000001")
        self.store(2023, Q1, "900,000,000,000", "20230515000002")
        self.store(2023, H1, "60,000,000", "20230814000003")
        self.assertEqual(self.rows(2023, 1), [])
        self.assertEqual(self.conn.execute("SELECT rcept_no FROM fin_issue WHERE kind = 'unit_suspect'")
                         .fetchone()[0], "20230515000002")


if __name__ == "__main__":
    unittest.main()
