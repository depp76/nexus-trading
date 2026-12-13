"""The DART speed-ups of code review/gemini.md (2026-12-12): the same results,
less work.

- Schema 23: indexes on fin_issue(corp_code, fiscal_year, fiscal_q),
  fin_fetch(src_rcept_no) and segment_rev(rcept_no); the lookups use them and
  the migration changes no row.
- slice_document: the titles are scanned once and handed to the region
  finders, the last table tags found without upper-case copies -- the slice is
  the one the old code cut.
- biz_candidates: each business-section table is laid out once.
- company_financials: segment_periods once.
"""
import os
import random
import re
import sqlite3
import tempfile
import unittest
from unittest import mock

from data.dart import documents as docs
from data.dart import migrations, query, store
from data.dart import segments as seg
from data.dart.segments import business, slices, tables
from data.dart.segments.base import _SPLIT
from data.dart.segments.tags import _TAG_CONTEXT, _tagged_tables
from tests import test_dart_segments
from tests.test_dart_segments import _SAMSUNG_SALES, _biz_doc, _table


# ---- the code before the change, kept here as the reference ---------------------------

def _old_notes_range_of(doc, consolidated):
    titles = [(m.start(), _SPLIT.sub("", docs._text(m.group(1)))) for m in docs._TITLE.finditer(doc)]
    key = "연결재무제표주석" if consolidated else "재무제표주석"
    for i, (pos, t) in enumerate(titles):
        if t.endswith(key) and (consolidated or "연결" not in t):
            for pos2, t2 in titles[i + 1:]:
                if re.match(r"^(\d+|[IVX]+)\.", t2) and not re.search(r"\((연결|별도)\)$", t2) \
                        and not re.match(r"^\d+\.\d", t2) and ("주석" in t2 or "재무제표" in t2 or t2[:2] in ("IV", "V.")):
                    return pos, pos2
            return pos, len(doc)
    return 0, 0


def _old_segment_spans(doc, consolidated):
    found = _old_notes_range_of(doc, consolidated)
    start, end = found if found[1] > found[0] else _old_notes_range_of(doc, not consolidated)
    if end <= start:
        return []
    for m in docs._TITLE.finditer(doc, start, end):
        t = _SPLIT.sub("", docs._text(m.group(1)))
        if tables._HEADING.search(t) and len(t) < 40:
            nxt = docs._TITLE.search(doc, m.end(), end)
            return [(m.start(), nxt.start() if nxt else min(end, m.end() + 80_000))]
    # The rest of segment_spans did not change: what follows the title loop is the same code.
    with mock.patch.object(tables, "_notes_range", lambda *_a: (start, end)):
        return tables.segment_spans(doc, consolidated, [])


def _old_biz_spans(doc):
    titles = list(docs._TITLE.finditer(doc))
    notes_at = min((s for s in (_old_notes_range_of(doc, True)[0], _old_notes_range_of(doc, False)[0]) if s > 0),
                   default=len(doc))
    out = []
    for i, m in enumerate(titles):
        if m.start() >= notes_at:
            break
        t = _SPLIT.sub("", docs._text(m.group(1)))
        if business._BIZ_TITLE.search(t) and len(t) < 40:
            end = titles[i + 1].start() if i + 1 < len(titles) else min(len(doc), m.end() + 80_000)
            out.append((m.start(), min(end, m.start() + 120_000)))
    return out


def _old_slice_document(doc):
    spans = [(m.start(), m.end()) for m in docs._TITLE.finditer(doc)]
    spans += _old_biz_spans(doc)
    for consolidated in (True, False):
        spans += _old_segment_spans(doc, consolidated)
    spans += [(max(0, tm.start() - _TAG_CONTEXT), tm.end()) for tm in _tagged_tables(doc)]
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    parts = []
    for a, b in merged:
        part = doc[a:b]
        if part.upper().rfind("<TABLE") > part.upper().rfind("</TABLE>"):
            part += "</TABLE>"
        parts.append(part)
    return slices._SLICE_CUT.join(parts)


def _old_biz_candidates(doc, first_year=None):
    out = []
    regions = business.biz_regions(doc)
    cur_term = business.report_term(regions, first_year)
    for region in regions:
        title = docs._TITLE.match(region)
        section = docs._text(title.group(1)) if title else ""
        for tm, context in tables._data_tables(region):
            out.extend(business.biz_table_candidates(tm.group(0), tables._unit_before(region, tm.start()), context,
                                                     section, first_year, cur_term))
    return [c for c in out if business.is_product_breakdown(c)]


def _documents():
    """Documents with notes of both kinds, the business section, tagged and
    untagged tables, lower-case tags and a table cut by a region's end."""
    long_doc = test_dart_segments.TestReviewAgy._long_doc(None)
    note = "<P>(단위 : 원)</P>" + _table([["가부문", "70"], ["나부문", "30"], ["합계", "100"]], [["구분", "매출액"]])
    lower = _biz_doc("<p>p</p>" + _SAMSUNG_SALES.lower(), _SAMSUNG_SALES, note).replace("<TITLE>4. 재무제표", "<title>4. 재무제표")
    # A segment note running past the next title's reach: its region ends inside a table.
    cut = ('<DOCUMENT><TITLE ATOC="Y">3. 연결재무제표 주석</TITLE><P>29. 부문별 보고</P><TABLE><TR><TD>가</TD><TD>1</TD></TR>'
           + "<TR><TD>나</TD><TD>2</TD></TR>" * 9000 + "</TABLE><TITLE>4. 재무제표</TITLE></DOCUMENT>")
    no_notes = "<DOCUMENT><TITLE>1. 회사의 개요</TITLE><P>본문</P></DOCUMENT>"
    separate = long_doc.replace("3. 연결재무제표 주석", "3. 재무제표 주석")
    return [long_doc, lower, cut, no_notes, separate, _biz_doc("", _SAMSUNG_SALES), ""]


class TestSliceIsUnchanged(unittest.TestCase):
    def test_slice_document_cuts_what_the_old_code_cut(self):
        for i, doc in enumerate(_documents()):
            self.assertEqual(seg.slice_document(doc), _old_slice_document(doc), i)
            cut = seg.slice_document(doc)
            self.assertEqual(seg.slice_document(cut), _old_slice_document(cut), i)

    def test_the_region_finders_give_the_old_spans_with_and_without_titles(self):
        for i, doc in enumerate(_documents()):
            titles = tables.doc_titles(doc)
            self.assertEqual(business.biz_spans(doc), _old_biz_spans(doc), i)
            self.assertEqual(business.biz_spans(doc, titles), _old_biz_spans(doc), i)
            for consolidated in (True, False):
                old = _old_segment_spans(doc, consolidated)
                self.assertEqual(tables.segment_spans(doc, consolidated), old, (i, consolidated))
                self.assertEqual(tables.segment_spans(doc, consolidated, titles), old, (i, consolidated))
                self.assertEqual(tables._notes_range_of(doc, consolidated, titles),
                                 _old_notes_range_of(doc, consolidated))

    def test_the_titles_are_scanned_once(self):
        doc = test_dart_segments.TestReviewAgy._long_doc(None)
        real = tables.doc_titles
        with mock.patch.object(tables, "doc_titles", wraps=real) as titles, \
                mock.patch.object(slices, "doc_titles", wraps=real) as slice_titles, \
                mock.patch.object(business, "doc_titles", wraps=real) as biz_titles:
            seg.slice_document(doc)
        self.assertEqual((slice_titles.call_count, titles.call_count, biz_titles.call_count), (1, 0, 0))

    def test_the_last_table_tags_are_found_as_upper_rfind_found_them(self):
        rnd = random.Random(20261212)
        pieces = ["<TABLE>", "<table border=1>", "</TABLE>", "</table>", "<TABLE-GROUP>", "</TaBlE>", "<TR>", "가",
                  "x", "<TITLE>", "ß", "ﬆ", "ı"]
        for _ in range(2000):
            text = "".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 12)))
            up = text.upper()
            self.assertEqual(slices._last(slices._TABLE_OPEN, text) > slices._last(slices._TABLE_CLOSE, text),
                             up.rfind("<TABLE") > up.rfind("</TABLE>"), text)


class TestBusinessTablesOnce(unittest.TestCase):
    def test_biz_candidates_are_the_old_ones(self):
        for i, doc in enumerate(_documents()):
            for first_year in (None, 2025, 2026):
                self.assertEqual(seg._to_json(seg.biz_candidates(doc, first_year)),
                                 seg._to_json(_old_biz_candidates(doc, first_year)), (i, first_year))

    def test_each_table_is_laid_out_once(self):
        doc = _biz_doc("", _SAMSUNG_SALES)
        with mock.patch.object(business, "_matrix_cells", wraps=business._matrix_cells) as cells:
            seg.biz_candidates(doc, 2026)
        n_tables = sum(1 for region in business.biz_regions(doc) for _tm in tables._data_tables(region))
        self.assertEqual(cells.call_count, n_tables)
        self.assertGreater(n_tables, 1)


# ---- schema 23: the lookup indexes -------------------------------------------------------

class TestLookupIndexes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "dart.db")

    def _plan(self, conn, sql, args):
        return " ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, args))

    def test_the_lookups_use_the_indexes(self):
        conn = migrations.connect(self.db)
        self.addCleanup(conn.close)
        self.assertEqual(store.SCHEMA_VERSION, 25)   # 25: docs/ui.md 8.159
        self.assertIn("ix_fin_issue_period", self._plan(
            conn, "DELETE FROM fin_issue WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = 4 AND kind IN (?, ?)",
            ("C", 2025, "a", "b")))
        self.assertIn("ix_fin_issue_period", self._plan(
            conn, "SELECT rcept_no FROM fin_issue WHERE corp_code = ? AND kind = 'unit_suspect'", ("C",)))
        self.assertIn("ix_fin_fetch_src", self._plan(
            conn, "DELETE FROM fin_fetch WHERE rcept_no = ? OR src_rcept_no = ?", ("R", "R")))
        self.assertIn("ix_segment_rev_rcept", self._plan(conn, "DELETE FROM segment_rev WHERE rcept_no = ?", ("R",)))

    def test_a_schema_22_file_gets_them_and_keeps_its_rows(self):
        conn = migrations.connect(self.db)
        conn.execute("INSERT INTO fin_issue VALUES ('R1', 'C1', 2025, 3, 'no_data', '')")
        conn.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no) VALUES ('R2', 'ok', 'R1')")
        conn.execute("INSERT INTO segment_rev(corp_code, fiscal_year, fiscal_q, segment_raw, rcept_no, rcept_dt) "
                     "VALUES ('C1', 2025, 3, 'A', 'R1', '2025-11-14')")
        for name in ("ix_fin_issue_period", "ix_fin_fetch_src", "ix_segment_rev_rcept"):
            conn.execute(f"DROP INDEX {name}")
        store.set_state(conn, "schema_version", "22")
        conn.commit()
        before = {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                  for t in ("fin_issue", "fin_fetch", "segment_rev")}
        conn.close()
        conn = migrations.connect(self.db)
        self.addCleanup(conn.close)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        self.assertLessEqual({"ix_fin_issue_period", "ix_fin_fetch_src", "ix_segment_rev_rcept"}, names)
        self.assertEqual({t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in before}, before)
        self.assertEqual(store.get_state(conn, "schema_version"), str(store.SCHEMA_VERSION))

    def test_a_reader_does_not_add_them(self):
        conn = migrations.connect(self.db)
        conn.execute("DROP INDEX ix_segment_rev_rcept")
        store.set_state(conn, "schema_version", "22")
        conn.commit()
        conn.close()
        query.get_segments("00000001", db_path=self.db)
        ro = sqlite3.connect(self.db)
        self.addCleanup(ro.close)
        self.assertIsNone(ro.execute("SELECT 1 FROM sqlite_master WHERE name = 'ix_segment_rev_rcept'").fetchone())


# ---- company_financials reads segment_periods once ---------------------------------------

class TestCompanyFinancials(unittest.TestCase):
    def test_segment_periods_once_and_the_same_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "dart.db")
        conn = migrations.connect(db)
        conn.execute("INSERT INTO company(corp_code, stock_code, corp_name, fiscal_month) VALUES ('00000001', '000001', 'A', 12)")
        for rcept, dt_, q, reprt in (("20250515000001", "2025-05-15", 1, "11013"),
                                     ("20250814000001", "2025-08-14", 2, "11012"),
                                     ("20250820000001", "2025-08-20", 2, "11012")):
            conn.execute("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt) VALUES (?, '00000001', ?, 2025, ?)",
                         (rcept, reprt, dt_))
            conn.execute("INSERT INTO seg_fetch(rcept_no, status, source) VALUES (?, 'ok', 'xbrl')", (rcept,))
            for name, code, rev in (("가", "가", 70.0), ("나", "나", 30.0), ("조정", "_adj", -5.0)):
                conn.execute("INSERT INTO segment_rev(corp_code, fiscal_year, fiscal_q, segment_raw, segment_code, "
                             "revenue, rcept_no, rcept_dt) VALUES ('00000001', 2025, ?, ?, ?, ?, ?, ?)",
                             (q, name, code, rev + int(rcept[-6:]), rcept, dt_))
        conn.commit()
        conn.close()
        with mock.patch.object(query, "segment_periods", wraps=query.segment_periods) as periods:
            out = query.company_financials("000001", db_path=db)
        self.assertEqual(periods.call_count, 1)
        self.assertEqual(out["segments"], query.get_segments("000001", include_adjustments=True, db_path=db))
        self.assertEqual({r["rcept_no"] for r in out["segments"]}, {"20250515000001", "20250820000001"})
        self.assertEqual(len(out["segments"]), 6)
        self.assertEqual(set(out["segment_status"]), {(2025, 1), (2025, 2)})


if __name__ == "__main__":
    unittest.main()
