"""dart.db: the read-write connection and the migrations (docs/dart_db_plan_2026-11-26.md 3).

``connect`` is the collector's connection: it brings a DB at another
``store.SCHEMA_VERSION`` up to date before anything else touches it. The
migrations are data fixes as much as schema changes, and the fixes need the
domain rules (a report name's corrections, the Q4 derivation, a breakdown's
axis), so they sit here, above ``filings``, ``financials`` and ``segments``,
while ``store`` keeps the schema and the helpers every layer uses. They were in
``store`` until 2026-12-04 and imported those modules inside functions, which
made one import cycle of the whole package (code review/gemini.md P0).

Only the collector (``sync``: ``run_sync`` and ``ensure_schema``) reaches this
module; readers never migrate (review fable 2026-12-12 #11). A migration runs
in one ``BEGIN IMMEDIATE`` transaction -- a failure leaves the file as it was,
and of two processes the second waits and finds the file current -- and a file
of a newer version than this code's is never touched (``SchemaTooNew``).
"""
from __future__ import annotations

import sqlite3

from data.dart import filings as fil
from data.dart.filings import is_attachment_only
from data.dart.financials import (
    derive_q4, derive_short_years, drop_bracket_suspects, drop_foreign_period_rows, drop_unit_suspects,
    fix_cumulative_quarters,
    has_fin_raw, release_unit_suspects,
)
from data.dart.segments.candidates import Candidate
from data.dart.store import (
    _SCHEMA, _VIEWS, SCHEMA_VERSION, _add_q_derived, _add_segment_level, _stored_version, run_script, set_state,
)


class SchemaTooNew(sqlite3.DatabaseError):
    """dart.db was written by a newer version of the app: this code neither
    migrates it back nor writes to it (review fable 2026-12-12 #11)."""

    def __init__(self, stored: int):
        super().__init__(f"dart.db is at schema {stored}, newer than this app's {SCHEMA_VERSION}: left untouched")
        self.stored = stored


def _add_segment_axis(conn: sqlite3.Connection) -> None:
    """segment_rev.axis / op_source (schema 13, review_agy 2). The rows already
    stored get the axis their names and source give (Candidate.axis), so the
    screen stops joining a year of kinds of sale to a year of segments before
    the periods are read again; op_source stays empty until then."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(segment_rev)")}
    if "op_source" not in cols:
        conn.execute("ALTER TABLE segment_rev ADD COLUMN op_source TEXT")
    if "axis" in cols:
        return
    conn.execute("ALTER TABLE segment_rev ADD COLUMN axis TEXT")
    groups: dict = {}
    for r in conn.execute("SELECT rcept_no, level, source, segment_raw, revenue, segment_code "
                          "FROM segment_rev").fetchall():
        if not str(r[5] or "").startswith("_"):            # adjustment rows take their segments' axis
            groups.setdefault((r[0], r[1], r[2]), []).append((r[3], r[4]))
    conn.executemany("UPDATE segment_rev SET axis = ? WHERE rcept_no = ? AND level = ? AND source IS ?",
                     [(Candidate(source or "", items).axis(), rcept, level, source)
                      for (rcept, level, source), items in groups.items()])


def _fix_fiscal_calendars(conn: sqlite3.Connection) -> None:
    """16 (2026-12-06, code review/codex.md P0 1): every company with annual
    reports of more than one period-end month is classified again with its
    fiscal calendar -- a changed fiscal month re-files its reports (and drops
    what was stored, fetched again from the cached replies), annual reports
    more than once a year mark it unsupported (docs/ui.md 8.90)."""
    for (corp,) in conn.execute("SELECT DISTINCT corp_code FROM filing WHERE reprt_code = ?",
                                (fil.REPRT_ANNUAL,)).fetchall():
        if len({e % 12 for e in fil.annual_ends(conn, corp)}) > 1:
            fil.reclassify_company(conn, corp)
            fil.link_corrections(conn, corp)


def _migrate(conn: sqlite3.Connection, old: int | None) -> None:
    """Bring the DB to SCHEMA_VERSION: tables, column additions, data fixes,
    views. Inside the caller's transaction: nothing here commits."""
    _add_segment_level(conn)
    run_script(conn, _SCHEMA)
    _add_segment_axis(conn)
    if "currency" not in {r[1] for r in conn.execute("PRAGMA table_info(fin_std)")}:
        conn.execute("ALTER TABLE fin_std ADD COLUMN currency TEXT DEFAULT 'KRW'")
        # A file this old still has fin_raw (dropped at the end of this migration).
        if has_fin_raw(conn):
            conn.execute(
                "UPDATE fin_std SET currency = COALESCE((SELECT r.currency FROM fin_raw r "
                "WHERE r.rcept_no = fin_std.rcept_no AND r.currency IS NOT NULL AND r.currency <> '' LIMIT 1), 'KRW')")
    if "avail_dt" not in {r[1] for r in conn.execute("PRAGMA table_info(fin_std)")}:
        conn.execute("ALTER TABLE fin_std ADD COLUMN avail_dt TEXT")
    if "ytd_derived" not in {r[1] for r in conn.execute("PRAGMA table_info(fin_std)")}:
        conn.execute("ALTER TABLE fin_std ADD COLUMN ytd_derived INTEGER DEFAULT 0")
    _add_q_derived(conn)
    if "retry_after" not in {r[1] for r in conn.execute("PRAGMA table_info(fin_fetch)")}:
        conn.execute("ALTER TABLE fin_fetch ADD COLUMN retry_after TEXT")
    if "unsupported" not in {r[1] for r in conn.execute("PRAGMA table_info(company)")}:
        conn.execute("ALTER TABLE company ADD COLUMN unsupported TEXT")
    if old is not None and old < 16:
        _fix_fiscal_calendars(conn)
    if old is not None and 13 <= old < 17:
        # 17 (2026-12-06, docs/ui.md 8.93): total rows named "연결후금액",
        # "연결장부가액", ... and the single-segment statement outside the
        # consolidated notes. Only the periods left unsettled are read again, from
        # their saved slices (no DART calls); an older DB rereads everything above.
        conn.execute("DELETE FROM seg_fetch WHERE status IN ('review', 'sum_mismatch')")
    if old is not None and old < 12:
        # Every period's segments are read again (the stored rows stay shown until
        # then); the XBRL replies are cached, the documents are asked for again.
        # 11: the level column; 12: the review_codex 5 reading rules -- seg_fetch
        # skips a receipt already read, so a new parser version alone would leave
        # the misread rows (order books, cost tables, customers) in place.
        conn.execute("DELETE FROM seg_fetch")
    elif old is not None and old < 13:
        # 13 (2026-11-27, 기아): segment note tables whose labels run over several
        # row columns, a region's own eliminations inside its total, and the
        # document's XBRL-tagged cells as a source ahead of the table readers --
        # every period not settled by the XBRL package is read again (a tagged
        # product breakdown may fill the product level of those too: all of them).
        # Also the review_agy readings of the same day ("all other segments",
        # account names and instant columns left out, "&cr;", the net reading
        # before the gross one, operating income filled in) and of review_agy 2
        # (kinds of sale and regions are not taken for operating segments, a
        # period no table settles keeps basis NULL). This reread asks
        # for each document once more and saves its slice (segments.slice_document);
        # a later change of the readers is read from the slices.
        conn.execute("DELETE FROM seg_fetch")
    if old is not None and 13 <= old < 15:
        # 15 (2026-12-04, docs/ui.md 8.84, 셀트리온 2026): a business-section
        # product column with the same amounts as a kind-of-sale column beside it
        # was dropped as a duplicate (segments.business._unique_readings). Only
        # the receipts that may have lost a product reading are read again --
        # those without a business-section product breakdown, apart from "na"
        # (financial filers, nothing to read); their slices are saved, so the
        # reread asks DART for (almost) nothing. Older DBs reread everything above.
        conn.execute(
            "DELETE FROM seg_fetch WHERE status <> 'na' AND rcept_no NOT IN "
            "(SELECT rcept_no FROM segment_rev WHERE level = 'product' AND source = 'biz_product')")
    if "version" not in {r[1] for r in conn.execute("PRAGMA table_info(seg_fetch)")}:
        # 19: the reader version of a segment reading. The rows read before have
        # none, so sync._segment_pending reads them again from their saved slices.
        conn.execute("ALTER TABLE seg_fetch ADD COLUMN version TEXT")
    if old is not None and old < 19:
        # 19 (2026-12-09, code review fable): rows stored under another period's
        # receipt out, their periods asked again (#1); a three-month amount equal
        # to its cumulative (#4); short fiscal years' last quarter (#6); the unit
        # check per currency, a level change kept (#8). The order matters: the
        # quarters are fixed before the unit check reads the receipts' scales.
        drop_foreign_period_rows(conn)
        fix_cumulative_quarters(conn)
        derive_short_years(conn)
        release_unit_suspects(conn)
    if old is not None and old < 19:
        # 18 (2026-12-07, docs/ui.md 8.96): amounts typed a unit off (소노스퀘어 2024 Q3
        # revenue 100경) are taken out; the quarters derived from them are computed again.
        # Run again at 19: per currency, a level change kept (code review fable #8).
        drop_unit_suspects(conn)
    if old is not None and old < 8:
        # A correction marked done although the numbers stored for it came from an
        # older receipt (closed after the 7-day wait before schema 8) is asked
        # again once; attachment-only corrections change no statement and stay
        # done (review_codex 3 P1).
        stale = [r[0] for r in conn.execute(
            "SELECT x.rcept_no, f.report_nm FROM fin_fetch x JOIN filing f ON f.rcept_no = x.rcept_no "
            "WHERE x.status IN ('ok', 'unmapped') AND x.src_rcept_no IS NOT NULL AND x.src_rcept_no < x.rcept_no "
            "AND f.is_correction = 1").fetchall() if not is_attachment_only(r[1])]
        conn.executemany("UPDATE fin_fetch SET status = 'awaiting_correction', retry_after = '' WHERE rcept_no = ?",
                         [(r,) for r in stale])
    if old is not None and old < 7:
        # Periods closed as "no data" / "review" may have been closed by a failed
        # request (review_codex 2 P1): look at them once more. A confirmed "no
        # file" answer is in the negative cache, so this costs (almost) no calls.
        conn.execute("DELETE FROM fin_fetch WHERE status = 'no_data'")
        conn.execute("DELETE FROM seg_fetch WHERE status = 'review'")
        # Q4 rows are rebuilt (currency-aware bases; one row per later Q3 version).
        for corp, year in conn.execute(
                "SELECT DISTINCT corp_code, fiscal_year FROM fin_std WHERE fiscal_q = 4").fetchall():
            derive_q4(conn, corp, year)
    if old is not None and 7 <= old < 20:
        # 20 (2026-12-12, review fable #12, docs/ui.md 8.144): a computed Q4
        # revenue below zero is stored empty with a q4_negative_revenue issue;
        # the years holding one are derived again (below 7 every year is, above).
        for corp, year in conn.execute(
                "SELECT DISTINCT corp_code, fiscal_year FROM fin_std WHERE fiscal_q = 4 AND metric = 'revenue' "
                "AND COALESCE(derived, 0) IN (1, 2) AND value_q < 0").fetchall():
            derive_q4(conn, corp, year)
    if old is not None and 20 <= old < 25:
        # 25 (2026-12-13, review fable dart #3, docs/ui.md 8.159): a Q4 whose
        # revenue pair does not fit loses its operating and net income too
        # (below 20 the step above derives those years again).
        for corp, year in conn.execute(
                "SELECT DISTINCT corp_code, fiscal_year FROM fin_issue WHERE kind = 'q4_negative_revenue'").fetchall():
            derive_q4(conn, corp, year)
    if old is not None and old < 24:
        # 24 (2026-12-13, review fable dart #2 / #5, docs/ui.md 8.158): receipts a
        # thousand times above the receipts around them are taken out (the
        # bracket rule), and unit-suspect receipts lose their segment readings.
        drop_bracket_suspects(conn)
    if old is not None and old < 2:
        conn.execute("DELETE FROM fin_fetch WHERE status = 'no_data'")
    if old is not None and old < 3:
        conn.execute("DELETE FROM fin_fetch WHERE status = 'unmapped'")
        conn.execute("DELETE FROM fin_unmapped")
    # 22 (user decision 2026-12-12): fin_raw out, after every step above that
    # read it. Its pages go to the free list; sync.ensure_schema (or
    # `tools/dart_sync.py --vacuum`) gives them back to the disk after the
    # commit (VACUUM cannot run in this transaction).
    conn.execute("DROP TABLE IF EXISTS fin_raw")
    run_script(conn, _VIEWS)
    set_state(conn, "schema_version", str(SCHEMA_VERSION))


def _check_not_newer(old: int | None) -> None:
    if old is not None and old > SCHEMA_VERSION:
        raise SchemaTooNew(old)


def connect(path: str) -> sqlite3.Connection:
    """A read-write dart.db (WAL, rows by name) for the collector. The schema
    script and migrations run only when the stored version is older, in one
    BEGIN IMMEDIATE transaction; the version is read again inside it, so a
    migration another process finished meanwhile is not run twice. A newer
    file raises SchemaTooNew without a write (review fable 2026-12-12 #11)."""
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        old = _stored_version(conn)
        _check_not_newer(old)
        if old != SCHEMA_VERSION:
            conn.execute("PRAGMA journal_mode=WAL")     # not inside a transaction
            conn.execute("BEGIN IMMEDIATE")
            try:
                old = _stored_version(conn)
                _check_not_newer(old)
                if old != SCHEMA_VERSION:
                    _migrate(conn, old)
                conn.commit()
            except BaseException:   # kept broad: roll back and re-raise
                conn.rollback()
                raise
    except BaseException:       # kept broad: cleanup and re-raise (code review/gemini.md 2026-12-04 P2-5)
        conn.close()            # a failed migration must not leave the file open (reviews/gemini.md 2026-12-01)
        raise
    return conn
