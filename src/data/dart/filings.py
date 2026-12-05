"""list.json -> filing (docs/dart_db_plan_2026-11-26.md 2, 3, 4-5, 4-7).

Periodic reports (``pblntf_ty=A``) of KOSPI (``corp_cls=Y``) and KOSDAQ (``K``)
companies. Without a corp code DART limits a search to three months, so the
market-wide backfill walks calendar quarters; a per-company search (``--tickers``)
has no such limit.

Fiscal year / quarter (plan 4-7): a report name carries its period end, e.g.
"분기보고서 (2025.09)". With the company's fiscal (year-end) month m, a period
ending in month p is quarter ((p - m) mod 12) / 3 (0 -> 4) of the fiscal year
that ends in the calendar year of p (p <= m) or the next one (p > m). The fiscal
month is learnt from the company's annual reports ("사업보고서 (2025.03)" -> 3);
12 until one is seen, and a company's filings are re-classified when it changes.

A fiscal month that changed (code review/codex.md 2026-12-06 P0, 1): every
report is classified by the fiscal year it falls in -- the one closed by the
first annual report ending on or after it (`FiscalCalendar`) -- not by the
company's current month, so a December annual and the next March annual are
two fiscal years, never one report and its correction. The fiscal year
between the two is short (3-9 months); its quarters count from its start.
Fiscal-year labels are the calendar year the year ends in, made unique from
the newest year back (an earlier year ending in the same calendar year takes
the year before). Such a company's years are kept in `fiscal_period` (end
month, length), which places its quarters on the calendar.

A company whose annual reports come more than once a year (REITs closing
every six or three months) does not fit fiscal years of four quarters: it is
marked `company.unsupported` and nothing of it is collected (user decision
2026-12-06, docs/ui.md 8.90).

Corrections (plan 4-5): every report keeps its own row; within one
(company, fiscal year, report code) all but the newest receipt number get
``superseded_by`` = the newest.
"""
from __future__ import annotations

import bisect
import datetime as _dt
import re

from data.dart.client import DartApiError
from data.dart.store import now_iso

REPRT_ANNUAL, REPRT_HALF, REPRT_Q1, REPRT_Q3 = "11011", "11012", "11013", "11014"
REPRT_BY_Q = {1: REPRT_Q1, 2: REPRT_HALF, 3: REPRT_Q3, 4: REPRT_ANNUAL}
Q_BY_REPRT = {v: k for k, v in REPRT_BY_Q.items()}
MARKET_BY_CLS = {"Y": "KOSPI", "K": "KOSDAQ"}

_NAME_RE = re.compile(r"^\s*((?:\[[^\]]*\]\s*)*)(사업보고서|반기보고서|분기보고서)\s*\((\d{4})\.(\d{2})\)")
_KIND_ANNUAL = "사업보고서"


def parse_report_name(name: str):
    """(kind, period year, period month, correction tags) of a periodic report
    name, or None for any other report (결산서류 etc.)."""
    m = _NAME_RE.match(name or "")
    if not m:
        return None
    tags = re.findall(r"\[([^\]]*)\]", m.group(1))
    return m.group(2), int(m.group(3)), int(m.group(4)), tags


def classify(kind: str, period_year: int, period_month: int, fiscal_month: int):
    """(fiscal_year, fiscal_q, reprt_code) of a report; see the module docstring."""
    fm = fiscal_month or 12
    if kind == _KIND_ANNUAL:
        q = 4
    else:
        q = ((period_month - fm) % 12) // 3 or 4
        if q == 4:          # a quarterly report ending on the year-end month: treat as Q3 of a short year
            q = 3
        if kind == "반기보고서":
            q = 2
    fiscal_year = period_year if period_month <= fm else period_year + 1
    return fiscal_year, q, REPRT_BY_Q[q]


def quarter_windows(start: _dt.date, end: _dt.date) -> list[tuple[_dt.date, _dt.date]]:
    """Calendar-quarter windows [(first day, last day)] covering start..end."""
    out = []
    y, q0 = start.year, (start.month - 1) // 3
    while True:
        first = _dt.date(y, q0 * 3 + 1, 1)
        if first > end:
            break
        nxt = _dt.date(y + (q0 == 3), (q0 + 1) % 4 * 3 + 1, 1)
        out.append((max(first, start), min(nxt - _dt.timedelta(days=1), end)))
        y, q0 = nxt.year, (nxt.month - 1) // 3
    return out


def fetch_filing_list(client, bgn: _dt.date, end: _dt.date, *, corp_cls: str | None = None,
                      corp_code: str | None = None, cacheable: bool = False, check=None) -> list[dict]:
    """Every periodic-report row DART lists for the window (all pages). Past
    windows (`cacheable`) are served from the cache on a rerun. `check()` runs
    before every page (run_sync's cancel check: a market-wide quarter is ~15
    pages, too long to wait for when the app closes)."""
    rows, page = [], 1
    while True:
        if check:
            check()
        params = {"bgn_de": bgn.strftime("%Y%m%d"), "end_de": end.strftime("%Y%m%d"),
                  "pblntf_ty": "A", "last_reprt_at": "N", "page_no": page, "page_count": 100}
        if corp_cls:
            params["corp_cls"] = corp_cls
        if corp_code:
            params["corp_code"] = corp_code
        data = _get_list_page(client, params, cacheable)
        if data.get("status") != "000":
            break
        rows.extend(data["list"])
        if page >= int(data.get("total_page") or 1):
            break
        page += 1
    return rows


LIST_PAGE_TRIES = 3


def check_list_page(data: dict) -> None:
    """Raise DartApiError("bad_reply") for a "000" list.json page that is not
    whole: `list` missing or not a list, a page count that is not a number,
    or no rows although total_count says there are some (code review/codex.md
    2026-12-06 P1 6: such a page was taken as empty, cached, and the backfill
    cursor moved past filings it never stored)."""
    if str(data.get("status", "")) != "000":
        return
    rows = data.get("list")
    try:
        total = int(data.get("total_count") or 0)
        int(data.get("total_page") or 1)
    except (TypeError, ValueError):
        raise DartApiError("bad_reply", "list.json page without a page count") from None
    if not isinstance(rows, list) or (total > 0 and not rows):
        raise DartApiError("bad_reply", f"list.json page without its rows (total_count {total})")


def _get_list_page(client, params: dict, cacheable: bool) -> dict:
    """One list.json page, asked again (up to LIST_PAGE_TRIES) while it comes
    back incomplete; the last failure is raised, so the run stops before the
    backfill cursor moves past the window."""
    for attempt in range(LIST_PAGE_TRIES):
        try:
            return client.get_json("list.json", params, cache_tag="list" if cacheable else None,
                                   validate=check_list_page)
        except DartApiError as e:
            if e.status != "bad_reply" or attempt == LIST_PAGE_TRIES - 1:
                raise
    raise AssertionError("unreachable")


# Filings are kept from one fiscal year before the window: a non-December
# filer's first reports arrive before its first annual report tells the fiscal
# month, so they are classified with month 12 at first and can look a year too
# early ("분기보고서 (2020.12)" of a March year end is FY2021 Q3). Dropping them
# then would lose them for good; the financial fetch still starts at the
# window's first year (review_agy H4).
KEEP_YEARS_BEFORE = 1


UNSUPPORTED_SHORT_CYCLE = "short_fiscal_period"
SHORT_YEARS_FOR_CYCLE = 2       # this many fiscal years under 12 months: annual reports come more than once a year


def _month_idx(year: int, month: int) -> int:
    return year * 12 + month - 1


class FiscalCalendar:
    """A company's fiscal years from the period ends of its annual reports
    (month indices year * 12 + month - 1). Without any, reports are
    classified with `fallback_month` as before (`classify`)."""

    def __init__(self, ends, fallback_month: int | None = None):
        self.ends = sorted(set(ends))
        self.fallback_month = fallback_month or 12
        gaps = [b - a for a, b in zip(self.ends, self.ends[1:])]
        self.short_cycle = sum(g < 12 for g in gaps) >= SHORT_YEARS_FOR_CYCLE
        self.irregular = len({e % 12 for e in self.ends}) > 1
        self.labels, self.months, nxt = {}, {}, None
        for i in range(len(self.ends) - 1, -1, -1):
            e = self.ends[i]
            self.labels[e] = e // 12 if nxt is None else min(e // 12, nxt - 1)
            nxt = self.labels[e]
            self.months[e] = min(e - self.ends[i - 1], 12) if i else 12

    def year_of(self, p: int) -> tuple[int, int, int]:
        """(fiscal-year label, end month index, length in months) of the
        fiscal year that month `p` falls in."""
        ends = self.ends
        i = bisect.bisect_left(ends, p)
        if i == len(ends):
            k = -(-(p - ends[-1]) // 12)
            return self.labels[ends[-1]] + k, ends[-1] + 12 * k, 12
        e = ends[i]
        if e - p < self.months[e]:
            return self.labels[e], e, self.months[e]
        k = (e - p) // 12                       # before the first known year, or a year with no annual stored
        return self.labels[e] - k, e - 12 * k, 12

    def year_period(self, fiscal_year: int) -> tuple[int, int]:
        """(end month index, length in months) of fiscal year `fiscal_year`."""
        for e, label in self.labels.items():
            if label == fiscal_year:
                return e, self.months[e]
        later = [e for e in self.ends if self.labels[e] > fiscal_year]
        e = later[0] if later else self.ends[-1]
        return e - 12 * (self.labels[e] - fiscal_year), 12

    def classify(self, kind: str, period_year: int, period_month: int):
        """(fiscal_year, fiscal_q, reprt_code) of a report."""
        if not self.ends:
            return classify(kind, period_year, period_month, self.fallback_month)
        p = _month_idx(period_year, period_month)
        fy, end, months = self.year_of(p)
        if kind == _KIND_ANNUAL:
            q = 4
        else:
            # Quarters count from the year's start (a short year has fewer);
            # a quarterly report ending on the year-end month is Q3 as before.
            q = ((months - (end - p)) % 12) // 3 or 4
            if q == 4:
                q = 3
            if kind == "반기보고서":
                q = 2
        return fy, q, REPRT_BY_Q[q]


def annual_ends(conn, corp_code: str) -> set[int]:
    """Period ends (month indices) of the company's stored annual reports."""
    out = set()
    for (name,) in conn.execute("SELECT report_nm FROM filing WHERE corp_code = ? AND reprt_code = ?",
                                (corp_code, REPRT_ANNUAL)):
        parsed = parse_report_name(name or "")
        if parsed and parsed[0] == _KIND_ANNUAL:
            out.add(_month_idx(parsed[1], parsed[2]))
    return out


def calendar_for(conn, corp_code: str, extra_ends=()) -> FiscalCalendar:
    return FiscalCalendar(annual_ends(conn, corp_code) | set(extra_ends), _fiscal_month(conn, corp_code))


def store_filings(conn, rows: list[dict], first_year: int) -> int:
    """Store the periodic reports among `rows` (list.json items) whose fiscal
    year is `first_year - KEEP_YEARS_BEFORE` or later, with their companies;
    returns new filings. Rows are taken oldest first (list.json answers newest
    first), so a company's name and market end as its newest report has them
    (review_agy M8)."""
    periodic = []
    for r in rows:
        parsed = parse_report_name(r.get("report_nm", ""))
        if parsed and r.get("corp_code") and r.get("rcept_no"):
            periodic.append((r, parsed))
    if not periodic:
        return 0
    periodic.sort(key=lambda x: str(x[0]["rcept_no"]))

    now = now_iso()
    new_ends: dict[str, set] = {}
    for r, (kind, py, pm, _tags) in periodic:
        market = MARKET_BY_CLS.get(r.get("corp_cls", ""))
        stock = (r.get("stock_code") or "").strip() or None
        conn.execute(
            "INSERT INTO company(corp_code, stock_code, corp_name, market, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(corp_code) DO UPDATE SET stock_code = COALESCE(excluded.stock_code, company.stock_code), "
            "corp_name = excluded.corp_name, market = COALESCE(excluded.market, company.market), "
            "updated_at = excluded.updated_at",
            (r["corp_code"], stock, r.get("corp_name") or r["corp_code"], market, now))
        if kind == _KIND_ANNUAL:
            cur = conn.execute("SELECT fiscal_month FROM company WHERE corp_code = ?", (r["corp_code"],)).fetchone()
            if cur[0] != pm:
                conn.execute("UPDATE company SET fiscal_month = ? WHERE corp_code = ?", (pm, r["corp_code"]))
            new_ends.setdefault(r["corp_code"], set()).add(_month_idx(py, pm))

    # A company is classified with every annual report known -- these rows'
    # too -- and re-classified when one of them was not stored before.
    calendars, touched = {}, set()
    for corp, ends in new_ends.items():
        known = annual_ends(conn, corp)
        if not ends <= known:
            touched.add(corp)
        calendars[corp] = FiscalCalendar(known | ends, _fiscal_month(conn, corp))
    added = 0
    corps = set()
    for r, (kind, py, pm, tags) in periodic:
        cal = calendars.get(r["corp_code"])
        if cal is None:
            cal = calendars[r["corp_code"]] = calendar_for(conn, r["corp_code"])
        fy, _q, reprt = cal.classify(kind, py, pm)
        if fy < first_year - KEEP_YEARS_BEFORE:
            continue
        rcept_dt = _fmt_date(r.get("rcept_dt") or r["rcept_no"][:8])
        if _complete_stub(conn, r["rcept_no"], r.get("report_nm"), int(bool(tags)), fy, reprt, rcept_dt):
            corps.add(r["corp_code"])
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm, is_correction) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (r["rcept_no"], r["corp_code"], reprt, fy, rcept_dt, r.get("report_nm"), int(bool(tags))))
        added += cur.rowcount
        corps.add(r["corp_code"])
    for corp in touched:
        reclassify_company(conn, corp)
    for corp in corps | touched:
        link_corrections(conn, corp)
    return added


def reclassify_company(conn, corp_code: str) -> None:
    """Recompute bsns_year / reprt_code of a company's filings from its fiscal
    calendar (after a new annual report or a fiscal month change). When any
    filing's period moved, everything standardised for the company is dropped
    (fin_std, issues, segment rows, the fetch marks) and stored again by the
    next run -- Q4 and the quarter amounts are differences between periods,
    so a moved period touches its neighbours too (review_agy H4, code
    review/codex.md 2026-12-06 P0 1). The replies are cached: this costs
    (almost) no calls. A company with annual reports more than once a year is
    marked unsupported instead (`mark_unsupported`)."""
    cal = calendar_for(conn, corp_code)
    if cal.short_cycle:
        mark_unsupported(conn, corp_code)
        return
    rows = conn.execute("SELECT rcept_no, report_nm, bsns_year, reprt_code FROM filing WHERE corp_code = ?",
                        (corp_code,)).fetchall()
    moved = False
    for row in rows:
        parsed = parse_report_name(row["report_nm"] or "")
        if not parsed:
            continue
        fy, _q, reprt = cal.classify(parsed[0], parsed[1], parsed[2])
        if (fy, reprt) != (row["bsns_year"], row["reprt_code"]):
            conn.execute("UPDATE filing SET bsns_year = ?, reprt_code = ? WHERE rcept_no = ?",
                         (fy, reprt, row["rcept_no"]))
            moved = True
    if moved:
        _forget_company(conn, corp_code)
    store_fiscal_periods(conn, corp_code, cal)


def store_fiscal_periods(conn, corp_code: str, cal: FiscalCalendar) -> None:
    """`fiscal_period` rows (end month index, months) for every fiscal year
    of a company whose fiscal month changed; none for any other company
    (its quarters are placed from company.fiscal_month)."""
    conn.execute("DELETE FROM fiscal_period WHERE corp_code = ?", (corp_code,))
    if not cal.irregular or cal.short_cycle:
        return
    years = conn.execute("SELECT MIN(bsns_year), MAX(bsns_year) FROM filing WHERE corp_code = ?",
                         (corp_code,)).fetchone()
    if years[0] is None:
        return
    conn.executemany("INSERT INTO fiscal_period(corp_code, fiscal_year, end_idx, months) VALUES (?, ?, ?, ?)",
                     [(corp_code, fy, *cal.year_period(fy)) for fy in range(years[0], years[1] + 1)])


def mark_unsupported(conn, corp_code: str, reason: str = UNSUPPORTED_SHORT_CYCLE) -> None:
    """Stop collecting a company (its filings stay listed) and drop what was
    stored for it: amounts read into four quarters of a fiscal year that is
    not twelve months long are wrong (docs/ui.md 8.90)."""
    conn.execute("UPDATE company SET unsupported = ? WHERE corp_code = ?", (reason, corp_code))
    _forget_company(conn, corp_code)
    conn.execute("DELETE FROM fiscal_period WHERE corp_code = ?", (corp_code,))


def _forget_company(conn, corp_code: str) -> None:
    """_forget_receipt for every receipt of a company, a table at a time (one
    statement per table, not one per receipt: fin_std has no rcept_no index)."""
    receipts = "(SELECT rcept_no FROM filing WHERE corp_code = ?)"
    for table in ("fin_std", "fin_issue", "fin_unmapped", "segment_rev"):
        conn.execute(f"DELETE FROM {table} WHERE corp_code = ?", (corp_code,))
    conn.execute(f"DELETE FROM fin_fetch WHERE rcept_no IN {receipts} OR src_rcept_no IN {receipts}",
                 (corp_code, corp_code))
    conn.execute(f"DELETE FROM seg_fetch WHERE rcept_no IN {receipts}", (corp_code,))


def _forget_receipt(conn, r: str) -> None:
    """Drop what was standardised under receipt `r` and the fetch marks that
    point at it, so the next run stores it again under its (new) period."""
    conn.execute("DELETE FROM fin_std WHERE rcept_no = ?", (r,))
    conn.execute("DELETE FROM fin_issue WHERE rcept_no = ?", (r,))
    conn.execute("DELETE FROM fin_unmapped WHERE rcept_no = ?", (r,))
    conn.execute("DELETE FROM fin_fetch WHERE rcept_no = ? OR src_rcept_no = ?", (r, r))
    # Segment amounts sit under the old fiscal quarter and their fetch mark
    # would keep the right quarter from ever being read (review_codex 2 P2).
    conn.execute("DELETE FROM segment_rev WHERE rcept_no = ?", (r,))
    conn.execute("DELETE FROM seg_fetch WHERE rcept_no = ?", (r,))


def _complete_stub(conn, rcept_no, report_nm, is_correction, fy, reprt, rcept_dt) -> bool:
    """A receipt first seen in a financial reply is a stub (no report name;
    ensure_filing). When the list brings it, fill in its name, correction flag
    and period; if the stub's guessed period was wrong, what was stored under
    it is dropped and fetched again under the right one (review_codex 3 P2).
    True when `rcept_no` was a stub."""
    row = conn.execute("SELECT bsns_year, reprt_code FROM filing WHERE rcept_no = ? AND report_nm IS NULL",
                       (rcept_no,)).fetchone()
    if row is None:
        return False
    conn.execute("UPDATE filing SET report_nm = ?, is_correction = ?, bsns_year = ?, reprt_code = ?, rcept_dt = ? "
                 "WHERE rcept_no = ?", (report_nm, is_correction, fy, reprt, rcept_dt, rcept_no))
    if (row[0], row[1]) != (fy, reprt):
        _forget_receipt(conn, rcept_no)
    return True


ATTACHMENT_ONLY_TAGS = frozenset({"첨부정정", "첨부추가"})   # corrections that change no statement


def is_attachment_only(report_nm: str | None) -> bool:
    """Whether a report is a correction of attachments only ("[첨부정정]...")."""
    parsed = parse_report_name(report_nm or "")
    return bool(parsed and parsed[3]) and set(parsed[3]) <= ATTACHMENT_ONLY_TAGS


def link_corrections(conn, corp_code: str) -> None:
    """superseded_by = the newest receipt of the same period, NULL on the newest itself."""
    conn.execute(
        "UPDATE filing SET superseded_by = ("
        "  SELECT MAX(f2.rcept_no) FROM filing f2 WHERE f2.corp_code = filing.corp_code "
        "  AND f2.bsns_year = filing.bsns_year AND f2.reprt_code = filing.reprt_code) "
        "WHERE corp_code = ?", (corp_code,))
    conn.execute("UPDATE filing SET superseded_by = NULL WHERE corp_code = ? AND superseded_by = rcept_no",
                 (corp_code,))


def ensure_filing(conn, rcept_no: str, corp_code: str, fiscal_year: int, reprt_code: str) -> bool:
    """Add a stub filing for a receipt number the financial API answered with but
    the filing list did not contain (its date is the receipt number's first eight
    digits); True when a row was added."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm, is_correction) "
        "VALUES (?, ?, ?, ?, ?, NULL, 0)",
        (rcept_no, corp_code, reprt_code, fiscal_year, _fmt_date(rcept_no[:8])))
    if cur.rowcount:
        link_corrections(conn, corp_code)
    return bool(cur.rowcount)


def _fiscal_month(conn, corp_code: str) -> int:
    row = conn.execute("SELECT fiscal_month FROM company WHERE corp_code = ?", (corp_code,)).fetchone()
    return int(row[0]) if row and row[0] else 12


def _fmt_date(yyyymmdd: str) -> str:
    s = str(yyyymmdd).replace("-", "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
