"""dart.db: schema and small helpers (docs/dart_db_plan_2026-11-26.md 3).

Every table of plan section 3 is created here, plus two bookkeeping tables the
plan's collection rules need (recorded in plan 3, "구현 메모"):

- ``fin_fetch``: one row per filing whose financials were requested, so a run
  that stops anywhere resumes with the filings still missing (plan 3: commit per
  report; 11-3: resume).
- ``fin_unmapped``: (filing, metric) pairs no account rule matched (plan 4-1:
  "매핑되지 않은 회사는 목록으로 남긴다").

The read-write connection and the migrations are ``migrations.connect``, the
read side is ``readonly.open_readonly`` (since 2026-12-04, code review/gemini.md
P0): this module imports no other module of the package, so every layer can
use it. The collector's connection is opened in WAL mode so a reader is never
blocked (plan 3); the schema script (tables, views, migrations) runs only when
the stored ``schema_version`` is older than ``SCHEMA_VERSION``, and the read
side never writes: a query no longer takes the write lock or recreates the
views while a collector is running (review_agy H1).
"""
from __future__ import annotations

import datetime as _dt
import json
import sqlite3

# 2 (2026-11-26): fin_issue; periods marked no_data are retried (document fallback).
# 3 (2026-11-26): periods with unmapped metrics are re-evaluated (financial revenue
#   not applicable, wider owners / net income names); their replies come from the cache.
# 4 (2026-11-26, review_agy): fin_std.currency (plan 4-6), fetch_log index,
#   v_fin_latest without the self-join, growth only between equal fs_div.
# 5 (2026-11-26, review_codex): fin_std.avail_dt -- the day a derived value became
#   knowable (a Q4 resting on a Q3 received after the annual report); growth only
#   between equal currencies.
# 6 (2026-11-26, stage 4): seg_fetch -- which filings' segment revenue was read.
# 7 (2026-11-26, review_codex 2): a Q4 row per Q3 version (fin_std.derived = 2 under the
#   late Q3's receipt) instead of one value with an availability day; Q4 rows re-derived.
# 10 (2026-11-27): segments read again once -- the business section's product /
#   segment tables (segments.biz_candidates).
# 11 (2026-11-27): segment_rev.level -- a period keeps its segment breakdown and,
#   where the business section has one, its product breakdown (read again once).
# 12 (2026-11-27, review_codex 5): segments read again once -- order-book, cost and
#   customer tables are no longer taken for revenue breakdowns, a candidate is checked
#   against its own period only, a product sold by several segments is added up.
# 13 also (2026-11-27, review_agy 2; the branch was not merged, so no 14):
#   segment_rev.axis -- what the items are (segment / product / region / sales_type /
#   unknown), apart from the source -- and segment_rev.op_source, where an operating
#   income came from; the stored rows get their axis from their names at once.
# 14 (2026-12-02, review gemini P0): fin_std.q_derived -- a half / Q3 three-month value
#   taken as cumulative minus the quarter before, apart from `derived` (which also marks
#   the owners' profit read from the net income line). Only q_derived rows are computed
#   again when an earlier quarter is stored; the stored rows are classified at once and
#   an owners' value emptied by the old rule is put back (_add_q_derived).
# 18 (2026-12-07, docs/ui.md 8.96): receipts whose amounts are a unit off (financials.unit_suspect)
#   lose their fin_std rows and get a unit_suspect issue; the quarters computed from them again.
# 19 (2026-12-09, code review fable): seg_fetch.version -- the reader version a period was
#   read with; periods read by another one are read again from their saved slices. Data
#   fixes: statement rows stored under another period's receipt are taken out and their
#   periods asked again, a half / Q3 three-month amount equal to its cumulative becomes
#   the cumulative minus the quarter before, short fiscal years get their last quarter,
#   the unit check runs again per currency with a level change kept.
# 20 (2026-12-12, review fable #12, docs/ui.md 8.144): a computed Q4 revenue below zero
#   (annual total < Q3 cumulative) is stored empty with a q4_negative_revenue issue; the
#   years that have such a row are derived again. Since 20 a migration is one transaction
#   and a file of a newer version is never touched (review fable #11).
# 21 (2026-12-12, review fable P2): index ix_fin_std_rcept on fin_std(rcept_no) -- a receipt's rows
#   were found by a scan of the whole table (filings._forget_receipt). No data changes.
# 22 (2026-12-12, user decision on review fable P2): fin_raw is dropped (6.4M rows, most of the
#   file; only migrations read it) and no longer written. The space comes back after the
#   migration commits: sync.ensure_schema compacts a file that is mostly free pages
#   (sync.vacuum), and `tools/dart_sync.py --vacuum` does it on request.
# 23 (2026-12-12, code review/gemini.md P0): indexes ix_fin_issue_period on fin_issue(corp_code,
#   fiscal_year, fiscal_q), ix_fin_fetch_src on fin_fetch(src_rcept_no) and ix_segment_rev_rcept on
#   segment_rev(rcept_no) -- a company's issues (derive_q4, the unit check), the fetch marks
#   pointing at a receipt and a receipt's segment rows were found by scans of the whole tables
#   (store_period, filings._forget_receipt). No data changes.
# 24 (2026-12-13, review fable dart #2 / #5, docs/ui.md 8.158): receipts more than 100 times both
#   receipts of other periods around them (amounts typed in won under a thousand-won caption) lose
#   their rows (financials.drop_bracket_suspects); unit-suspect receipts lose their segment rows.
# 25 (2026-12-13, review fable dart #3, docs/ui.md 8.159): a Q4 version with a q4_negative_revenue
#   issue stores every metric's value_q empty, not only the revenue (financials._empty_restated_q4).
SCHEMA_VERSION = 25

_SCHEMA = """
CREATE TABLE IF NOT EXISTS company (
  corp_code TEXT PRIMARY KEY,
  stock_code TEXT,
  corp_name TEXT NOT NULL,
  market TEXT,
  fiscal_month INTEGER,
  updated_at TEXT,
  unsupported TEXT
);
CREATE INDEX IF NOT EXISTS ix_company_stock ON company(stock_code);

-- The fiscal years of a company whose fiscal month changed (filings.FiscalCalendar,
-- code review/codex.md 2026-12-06 P0 1): end month index (year * 12 + month - 1)
-- and length in months; quarters of a short year count from its start.
CREATE TABLE IF NOT EXISTS fiscal_period (
  corp_code TEXT NOT NULL,
  fiscal_year INTEGER NOT NULL,
  end_idx INTEGER NOT NULL,
  months INTEGER NOT NULL,
  PRIMARY KEY (corp_code, fiscal_year)
);

CREATE TABLE IF NOT EXISTS filing (
  rcept_no TEXT PRIMARY KEY,
  corp_code TEXT NOT NULL REFERENCES company,
  reprt_code TEXT NOT NULL,
  bsns_year INTEGER NOT NULL,
  rcept_dt TEXT NOT NULL,
  report_nm TEXT,
  is_correction INTEGER DEFAULT 0,
  superseded_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_filing_period ON filing(corp_code, bsns_year, reprt_code);

CREATE TABLE IF NOT EXISTS fin_std (
  corp_code TEXT NOT NULL,
  fiscal_year INTEGER NOT NULL,
  fiscal_q INTEGER NOT NULL,
  fs_div TEXT NOT NULL,
  metric TEXT NOT NULL,
  value_q REAL,
  value_ytd REAL,
  derived INTEGER DEFAULT 0,         -- 1: computed (Q4 = annual - Q3, a quarter from cumulatives, the owners'
                                     -- profit taken from the net income line) -- what the screens mark;
                                     -- 2: Q4 restated under a Q3 correction received after the annual
  rcept_no TEXT NOT NULL,
  rcept_dt TEXT NOT NULL,
  currency TEXT DEFAULT 'KRW',       -- reporting currency (plan 4-6); amounts are never converted
  avail_dt TEXT,                     -- unused since schema 7 (a late Q3 gives its own Q4 row, derived = 2)
  ytd_derived INTEGER DEFAULT 0,     -- 1: value_ytd = the quarter before + value_q (the reply had no cumulative)
  q_derived INTEGER DEFAULT 0,       -- 1: value_q = value_ytd - the quarter before's cumulative (half / Q3);
                                     -- the only rows a re-stored earlier quarter computes again
  PRIMARY KEY (corp_code, fiscal_year, fiscal_q, metric, rcept_no)
);
CREATE INDEX IF NOT EXISTS ix_fin_std_rcept ON fin_std(rcept_no);

CREATE TABLE IF NOT EXISTS segment_rev (
  corp_code TEXT NOT NULL,
  fiscal_year INTEGER NOT NULL,
  fiscal_q INTEGER NOT NULL,
  level TEXT NOT NULL DEFAULT 'segment',   -- segment / product (the business section's product table)
  segment_raw TEXT NOT NULL,
  segment_code TEXT,
  revenue REAL,
  op_income REAL,
  basis TEXT,
  source TEXT,
  check_status TEXT,
  rcept_no TEXT NOT NULL,
  rcept_dt TEXT NOT NULL,
  axis TEXT,                               -- segment / product / region / sales_type / unknown (Candidate.axis)
  op_source TEXT,                          -- the source op_income was read from (segments.fill_ops)
  PRIMARY KEY (corp_code, fiscal_year, fiscal_q, level, segment_raw, rcept_no)
);

CREATE TABLE IF NOT EXISTS segment_map (
  corp_code TEXT NOT NULL,
  segment_raw TEXT NOT NULL,
  segment_code TEXT NOT NULL,
  valid_from INTEGER, valid_to INTEGER,
  note TEXT,
  PRIMARY KEY (corp_code, segment_raw)
);

CREATE TABLE IF NOT EXISTS fetch_log (
  endpoint TEXT, params TEXT, status TEXT, fetched_at TEXT, error TEXT,
  run_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_fetch_log_at ON fetch_log(fetched_at);

CREATE TABLE IF NOT EXISTS api_usage (
  kst_date TEXT PRIMARY KEY,
  calls INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sync_state (
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS sync_run (
  run_id TEXT PRIMARY KEY,
  trigger TEXT NOT NULL,
  mode TEXT NOT NULL,
  started_at TEXT, finished_at TEXT,
  status TEXT,
  calls INTEGER, filings_added INTEGER, error TEXT
);

CREATE TABLE IF NOT EXISTS fin_fetch (
  rcept_no TEXT PRIMARY KEY,
  status TEXT NOT NULL,              -- ok / unmapped / document / no_data / awaiting_correction /
                                     -- error (a reader raised on the period; asked again from retry_after)
  src_rcept_no TEXT,                 -- the filing the API's numbers came from
  fs_div TEXT,
  fetched_at TEXT,
  retry_after TEXT                   -- awaiting_correction / error: asked again from this day (schema 8)
);
CREATE INDEX IF NOT EXISTS ix_fin_fetch_src ON fin_fetch(src_rcept_no);

-- Segment revenue requests (stage 4): one row per filing (the newest receipt
-- of a period) whose segments were read, so a run resumes with the rest.
CREATE TABLE IF NOT EXISTS seg_fetch (
  rcept_no TEXT PRIMARY KEY,
  status TEXT NOT NULL,              -- ok / sum_mismatch / review / na (no revenue to check against) /
                                     -- error (a reader raised; read again by another reader version)
  source TEXT,                       -- xbrl / tag_segment / tag_region / biz_segment / html_segment / html_product / single (product level: biz_product / tag_product / html_product)
  detail TEXT,
  fetched_at TEXT,
  version TEXT                       -- segments.versions.read_version() of the reading (schema 19)
);
CREATE INDEX IF NOT EXISTS ix_segment_rev_period ON segment_rev(corp_code, fiscal_year, fiscal_q);
CREATE INDEX IF NOT EXISTS ix_segment_rev_rcept ON segment_rev(rcept_no);

CREATE TABLE IF NOT EXISTS fin_unmapped (
  rcept_no TEXT NOT NULL,
  corp_code TEXT NOT NULL,
  metric TEXT NOT NULL,
  PRIMARY KEY (rcept_no, metric)
);

CREATE TABLE IF NOT EXISTS fin_issue (
  rcept_no TEXT NOT NULL,
  corp_code TEXT NOT NULL,
  fiscal_year INTEGER, fiscal_q INTEGER,
  kind TEXT NOT NULL,                -- revenue_na / owners_from_net_income / fs_div_change / from_document /
                                     -- no_data / q4_uses_later_q3 / unit_suspect /
                                     -- q4_negative_revenue / original_unreadable (fill_originals: the first
                                     -- receipt's document has no readable income statement)
  detail TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (rcept_no, kind, detail)
);
CREATE INDEX IF NOT EXISTS ix_fin_issue_period ON fin_issue(corp_code, fiscal_year, fiscal_q);

"""

# Views are kept apart from the tables: they are dropped and recreated on a
# schema change only (after the column migrations).
_VIEWS = """
-- One statement version per (company, fiscal quarter): the newest receipt that
-- stored the quarter's statement rows (derived <> 2), and only the metrics of
-- that receipt -- a metric a correction no longer has is not taken from the
-- original (review_codex 4 P1). A Q4 restated under a later Q3 correction
-- (derived = 2) is kept on its own and replaces that metric when it is newer.
-- With the calendar position of the quarter (plan 4-7): period_end 'YYYY-MM'
-- and its calendar year / quarter, from the company's fiscal month (12 when unknown),
-- or from fiscal_period for a company whose fiscal month changed.
DROP VIEW IF EXISTS v_fin_growth;
DROP VIEW IF EXISTS v_fin_latest;
DROP VIEW IF EXISTS v_fin_version;
CREATE VIEW v_fin_version AS
SELECT corp_code, fiscal_year, fiscal_q, MAX(rcept_no) AS rcept_no FROM fin_std
WHERE COALESCE(derived, 0) <> 2 GROUP BY corp_code, fiscal_year, fiscal_q;

CREATE VIEW v_fin_latest AS
SELECT s.*,
       printf('%04d-%02d', (CASE WHEN fp.end_idx IS NULL THEN s.fiscal_year * 12 + COALESCE(c.fiscal_month, 12) - 1 - 3 * (4 - s.fiscal_q) WHEN s.fiscal_q = 4 THEN fp.end_idx ELSE fp.end_idx - fp.months + 3 * s.fiscal_q END) / 12, (CASE WHEN fp.end_idx IS NULL THEN s.fiscal_year * 12 + COALESCE(c.fiscal_month, 12) - 1 - 3 * (4 - s.fiscal_q) WHEN s.fiscal_q = 4 THEN fp.end_idx ELSE fp.end_idx - fp.months + 3 * s.fiscal_q END) % 12 + 1) AS period_end,
       (CASE WHEN fp.end_idx IS NULL THEN s.fiscal_year * 12 + COALESCE(c.fiscal_month, 12) - 1 - 3 * (4 - s.fiscal_q) WHEN s.fiscal_q = 4 THEN fp.end_idx ELSE fp.end_idx - fp.months + 3 * s.fiscal_q END) / 12 AS cal_year,
       ((CASE WHEN fp.end_idx IS NULL THEN s.fiscal_year * 12 + COALESCE(c.fiscal_month, 12) - 1 - 3 * (4 - s.fiscal_q) WHEN s.fiscal_q = 4 THEN fp.end_idx ELSE fp.end_idx - fp.months + 3 * s.fiscal_q END) % 12) / 3 + 1 AS cal_q
FROM fin_std s
JOIN v_fin_version v ON v.corp_code = s.corp_code AND v.fiscal_year = s.fiscal_year AND v.fiscal_q = s.fiscal_q
LEFT JOIN company c ON c.corp_code = s.corp_code
LEFT JOIN fiscal_period fp ON fp.corp_code = s.corp_code AND fp.fiscal_year = s.fiscal_year
WHERE (COALESCE(s.derived, 0) <> 2 AND s.rcept_no = v.rcept_no
       AND NOT EXISTS (SELECT 1 FROM fin_std t WHERE t.corp_code = s.corp_code AND t.fiscal_year = s.fiscal_year
                       AND t.fiscal_q = s.fiscal_q AND t.metric = s.metric AND t.derived = 2
                       AND t.rcept_no > v.rcept_no))
   OR (s.derived = 2 AND s.rcept_no > v.rcept_no
       AND s.rcept_no = (SELECT MAX(t.rcept_no) FROM fin_std t WHERE t.corp_code = s.corp_code
                         AND t.fiscal_year = s.fiscal_year AND t.fiscal_q = s.fiscal_q
                         AND t.metric = s.metric AND t.derived = 2));

-- Growth is computed only against a base of the same statement kind and the
-- same reporting currency (a company moving OFS -> CFS, or KRW -> USD, would
-- otherwise show a jump that is not growth); fs_div_changed / currency_changed
-- mark the rows whose year-ago base was left out for that.
CREATE VIEW v_fin_growth AS
SELECT c.corp_code, c.fiscal_year, c.fiscal_q, c.metric, c.fs_div, c.currency,
       c.value_q, c.value_ytd, c.derived, c.rcept_no, c.rcept_dt,
       c.period_end, c.cal_year, c.cal_q,
       y.value_q AS value_q_prev_year,
       p.value_q AS value_q_prev_q,
       CASE WHEN y.value_q > 0 AND y.fs_div = c.fs_div AND COALESCE(y.currency, 'KRW') = COALESCE(c.currency, 'KRW')
            THEN c.value_q / y.value_q - 1 END AS yoy,
       CASE WHEN p.value_q > 0 AND p.fs_div = c.fs_div AND COALESCE(p.currency, 'KRW') = COALESCE(c.currency, 'KRW')
            THEN c.value_q / p.value_q - 1 END AS qoq,
       CASE
         WHEN c.metric = 'revenue' OR c.value_q IS NULL OR y.value_q IS NULL OR y.fs_div <> c.fs_div
              OR COALESCE(y.currency, 'KRW') <> COALESCE(c.currency, 'KRW') THEN NULL
         WHEN y.value_q <= 0 AND c.value_q > 0 THEN 'turn_profit'
         WHEN y.value_q > 0 AND c.value_q <= 0 THEN 'turn_loss'
         WHEN y.value_q <= 0 AND c.value_q <= 0 THEN 'loss_continued'
       END AS turn,
       CASE WHEN y.fs_div IS NOT NULL AND y.fs_div <> c.fs_div THEN 1 ELSE 0 END AS fs_div_changed,
       CASE WHEN y.rcept_no IS NOT NULL AND COALESCE(y.currency, 'KRW') <> COALESCE(c.currency, 'KRW')
            THEN 1 ELSE 0 END AS currency_changed
FROM v_fin_latest c
LEFT JOIN v_fin_latest y
  ON y.corp_code = c.corp_code AND y.metric = c.metric
 AND y.fiscal_year = c.fiscal_year - 1 AND y.fiscal_q = c.fiscal_q
LEFT JOIN v_fin_latest p
  ON p.corp_code = c.corp_code AND p.metric = c.metric
 AND ((c.fiscal_q > 1 AND p.fiscal_year = c.fiscal_year AND p.fiscal_q = c.fiscal_q - 1)
   OR (c.fiscal_q = 1 AND p.fiscal_year = c.fiscal_year - 1 AND p.fiscal_q = 4));
"""


def now_iso() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def _stored_version(conn: sqlite3.Connection) -> int | None:
    """schema_version of an open DB; None for a new (or pre-version) file --
    one without the sync_state table. Any other error (a locked or damaged file)
    is raised: taken for a new file, it would have the schema script run over it
    (code review 2026-12-18)."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sync_state'").fetchone()
    if not has_table:
        return None
    row = conn.execute("SELECT value FROM sync_state WHERE key = 'schema_version'").fetchone()
    try:
        return int(row[0]) if row else None
    except (TypeError, ValueError):
        return None


def run_script(conn: sqlite3.Connection, script: str) -> None:
    """Run an SQL script statement by statement inside the caller's
    transaction. ``executescript`` commits first, which split a migration into
    pieces a failure left half applied (review fable 2026-12-12 #11)."""
    pending = ""
    for part in script.split(";"):
        pending += part + ";"
        if sqlite3.complete_statement(pending):
            conn.execute(pending)
            pending = ""
    # What is left after the last ";" is whitespace and comments only.


def _add_segment_level(conn: sqlite3.Connection) -> None:
    """segment_rev before schema 11 had no level and a key without it: rebuilt
    with every existing row at the segment level."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(segment_rev)")]
    if not cols or "level" in cols:
        return
    conn.execute("ALTER TABLE segment_rev RENAME TO segment_rev_old")
    conn.execute("DROP INDEX IF EXISTS ix_segment_rev_period")
    run_script(conn, _SCHEMA)
    keep = ", ".join(cols)
    conn.execute(f"INSERT INTO segment_rev({keep}, level) SELECT {keep}, "
                 "CASE WHEN source = 'biz_product' THEN 'product' ELSE 'segment' END FROM segment_rev_old")
    conn.execute("DROP TABLE segment_rev_old")


_OWNERS_ISSUE = (
    "EXISTS (SELECT 1 FROM fin_issue i WHERE i.rcept_no = fin_std.rcept_no AND i.corp_code = fin_std.corp_code "
    "AND i.fiscal_year = fin_std.fiscal_year AND i.fiscal_q = fin_std.fiscal_q AND i.kind = 'owners_from_net_income')")
# The net income row of the same receipt and period: the line an owners_from_net_income row was read from.
_NET_SIBLING = (
    "FROM fin_std n WHERE n.corp_code = fin_std.corp_code AND n.fiscal_year = fin_std.fiscal_year "
    "AND n.fiscal_q = fin_std.fiscal_q AND n.rcept_no = fin_std.rcept_no AND n.fs_div = fin_std.fs_div "
    "AND n.metric = 'net_income'")


def _add_q_derived(conn: sqlite3.Connection) -> None:
    """Schema 14: add fin_std.q_derived and classify the rows already stored.

    Before it, ``derived = 1`` on a half / Q3 row meant either "value_q =
    cumulative - the quarter before" or "the owners' profit is the net income
    line" (no non-controlling line), and storing an earlier quarter computed
    every such row again -- emptying a reported owners' value when the quarter
    before had no row of the same statement kind.

    - Every half / Q3 row with derived = 1 that is not an owners-from-net-income
      row was a subtraction: q_derived = 1.
    - An owners-from-net-income row was read from the receipt's net income
      line, so it is a subtraction exactly when that line's row is one
      (derived = 1) or has no three-month value at all; with no such row to
      tell, it stays 0 -- the side that is never computed again.
    - An owners' value the old rule emptied is the three-month value of that
      same net income line when it was reported: put back.

    No row is deleted and nothing is asked from the API again."""
    if "q_derived" in {r[1] for r in conn.execute("PRAGMA table_info(fin_std)")}:
        return
    conn.execute("ALTER TABLE fin_std ADD COLUMN q_derived INTEGER DEFAULT 0")
    conn.execute(
        "UPDATE fin_std SET q_derived = 1 WHERE fiscal_q IN (2, 3) AND derived = 1 "
        f"AND NOT (metric = 'net_income_owners' AND {_OWNERS_ISSUE})")
    conn.execute(
        "UPDATE fin_std SET q_derived = 1 WHERE fiscal_q IN (2, 3) AND derived = 1 AND metric = 'net_income_owners' "
        f"AND {_OWNERS_ISSUE} AND EXISTS (SELECT 1 {_NET_SIBLING} AND (n.derived = 1 OR n.value_q IS NULL))")
    conn.execute(
        f"UPDATE fin_std SET value_q = (SELECT n.value_q {_NET_SIBLING}) "
        "WHERE fiscal_q IN (2, 3) AND derived = 1 AND metric = 'net_income_owners' AND value_q IS NULL "
        f"AND q_derived = 0 AND {_OWNERS_ISSUE} "
        f"AND EXISTS (SELECT 1 {_NET_SIBLING} AND COALESCE(n.derived, 0) = 0 AND n.value_q IS NOT NULL)")


def schema_is_current(conn: sqlite3.Connection) -> bool:
    return _stored_version(conn) == SCHEMA_VERSION


def get_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_state(conn: sqlite3.Connection, key: str, value) -> None:
    """Store `value` (str, or anything JSON-serialisable) under `key`; not committed."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    conn.execute(
        "INSERT INTO sync_state(key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, text, now_iso()))
