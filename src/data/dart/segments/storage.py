"""Storing chosen segment rows (segment_rev, segment_map, seg_fetch).

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations


from data.dart.store import now_iso
from data.dart.segments import versions
from data.dart.segments.base import (
    normalise,
)
from data.dart.segments.candidates import (
    Candidate,
)


def store_segments(conn, corp_code: str, fiscal_year: int, fiscal_q: int, rcept_no: str, rcept_dt: str,
                   chosen: Candidate | None, basis: str | None, residual: float, status: str, source: str,
                   level: str = "segment") -> int:
    """Replace the period's rows of this receipt at `level` ("segment", or
    "product" for the business section's product breakdown); returns the
    items stored. Not committed.

    ``axis`` is the chosen reading's (Candidate.axis): what the items are,
    whatever the level and the source. ``basis`` None with status "ok": the
    amounts reconcile but the table does not say for which period (check).
    ``op_source``: where an operating income came from -- the reading's own
    source, or the one it was filled in from (fill_ops)."""
    conn.execute("DELETE FROM segment_rev WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND rcept_no = ? "
                 "AND level = ?", (corp_code, fiscal_year, fiscal_q, rcept_no, level))
    if chosen is None:
        return 0
    rows = []
    axis = chosen.axis()
    for name, v in chosen.items:
        op = chosen.ops.get(name)
        rows.append((name, _segment_code(conn, corp_code, name, fiscal_year), v, op,
                     None if op is None else chosen.op_sources.get(name, source)))
    for name, v in chosen.adjust:
        rows.append((name, "_adj", v, None, None))
    if residual and abs(residual) > 0:
        rows.append(("기타·조정(차액)", "_residual", residual, None, None))
    seen = set()
    for raw, code, rev, op, op_source in rows:
        key = raw
        n = 2
        while key in seen:                  # the same name twice in one table (sub-rows)
            key, n = f"{raw} ({n})", n + 1
        seen.add(key)
        conn.execute(
            "INSERT OR REPLACE INTO segment_rev(corp_code, fiscal_year, fiscal_q, level, segment_raw, segment_code, "
            "revenue, op_income, basis, source, check_status, rcept_no, rcept_dt, axis, op_source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (corp_code, fiscal_year, fiscal_q, level, key, code, rev, op, basis, source, status, rcept_no, rcept_dt,
             axis, op_source))
    return len(chosen.items)


def _segment_code(conn, corp_code: str, raw: str, fiscal_year: int) -> str:
    """segment_map's code for a reported name; a new name gets a draft row
    (normalised name, note 'auto'), an auto row widens its year range."""
    row = conn.execute("SELECT segment_code, valid_from, valid_to, note FROM segment_map WHERE corp_code = ? "
                       "AND segment_raw = ?", (corp_code, raw)).fetchone()
    if row is None:
        code = normalise(raw)
        conn.execute("INSERT INTO segment_map(corp_code, segment_raw, segment_code, valid_from, valid_to, note) "
                     "VALUES (?, ?, ?, ?, ?, 'auto')", (corp_code, raw, code, fiscal_year, fiscal_year))
        return code
    if row["note"] == "auto":
        conn.execute("UPDATE segment_map SET valid_from = MIN(valid_from, ?), valid_to = MAX(valid_to, ?) "
                     "WHERE corp_code = ? AND segment_raw = ?", (fiscal_year, fiscal_year, corp_code, raw))
    return row["segment_code"]


def unmatched_codes(conn, corp_code: str) -> list[dict]:
    """Segment codes of a company that do not run through its years: present
    in some fiscal years of its segment data but missing in others between its
    first and last year (a reorganisation or renaming to map by hand, plan 5-4)."""
    rows = conn.execute(
        "SELECT level, segment_code, MIN(segment_raw) AS raw, GROUP_CONCAT(DISTINCT fiscal_year) AS years "
        "FROM segment_rev WHERE corp_code = ? AND segment_code NOT LIKE '\\_%' ESCAPE '\\' "
        "AND check_status IN ('ok', 'sum_mismatch') AND source <> 'single' GROUP BY level, segment_code",
        (corp_code,)).fetchall()
    out = []
    for level in sorted({r["level"] for r in rows}, reverse=True):          # segment first
        mine = [r for r in rows if r["level"] == level]
        all_years = {int(y) for r in mine for y in str(r["years"]).split(",")}
        if len(all_years) < 2:
            continue
        for r in mine:
            years = {int(y) for y in str(r["years"]).split(",")}
            if years != all_years:
                out.append({"segment_code": r["segment_code"], "segment_raw": r["raw"], "years": sorted(years),
                            "missing": sorted(all_years - years), "level": level})
    return out


def single_segment(revenue_q, revenue_ytd, reprt_code: str) -> tuple[Candidate, str]:
    """The one-segment reading of a company with a single operating segment."""
    if reprt_code != "11011" and revenue_q is not None:
        return Candidate("single", [("단일부문", revenue_q)]), "q"
    return Candidate("single", [("단일부문", revenue_ytd)]), "ytd"


def record_fetch(conn, rcept_no: str, status: str, source: str | None, detail: str = "") -> None:
    """One seg_fetch row, with the reader version that read the period (versions.read_version)."""
    conn.execute("INSERT OR REPLACE INTO seg_fetch(rcept_no, status, source, detail, fetched_at, version) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (rcept_no, status, source, detail, now_iso(), versions.read_version()))
