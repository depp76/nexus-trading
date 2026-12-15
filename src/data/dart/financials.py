"""fnlttSinglAcntAll -> fin_std (docs/dart_db_plan_2026-11-26.md 4; the raw replies stay in the
reply cache under cache/dart/, fin_raw was dropped at schema 22).

One fetch per (company, fiscal year, report code):

- 4-4 consolidated first: CFS, and OFS only when CFS answers 013. The statement
  actually used is ``fs_div``; a change from the company's previous period is
  logged as a warning.
- The API serves the newest version of a period, so its rows carry the receipt
  number of the latest correction; the numbers are stored under that receipt
  (a stub filing is added if the list did not have it), and every pending
  filing of the period is marked fetched (``fin_fetch``). The original numbers
  of a corrected report are not available from this endpoint.
- 4-1 accounts by ``account_id`` (IFRS tag) first, then the company's entries in
  ``account_map.json``, then Korean account names; a metric that none of them
  find is listed in ``fin_unmapped``.
- 4-2 IS first, CIS when the metric is not in IS.
- 4-3 quarter values: Q1 = thstrm; half / Q3 store the 3-month thstrm and the
  cumulative thstrm_add (a missing one is derived from the previous quarter);
  Q4 = annual - Q3 cumulative (same fs_div, latest Q3 received by the annual's
  date), ``derived = 1``. ``derived`` is what the screens mark as computed and
  also covers the owners' profit read from the net income line; a half / Q3
  three-month value that is a subtraction carries ``q_derived = 1`` as well,
  and only those rows are computed again when an earlier quarter is stored.
- 4-6 amounts are in the reported currency's unit; ``currency`` is kept in fin_std.
- A reply whose amounts are a unit off (``unit_suspect``: 10^4 times the company's other
  receipts, or above 1경; or more than 100 times both receipts of other periods around it,
  docs/ui.md 8.158) is not stored, with a ``unit_suspect`` issue (docs/ui.md 8.96).
"""
from __future__ import annotations

import json
import logging
import math
import os
import re

from data.dart.filings import Q_BY_REPRT, ensure_filing, link_corrections

logger = logging.getLogger(__name__)

METRICS = ("revenue", "op_income", "net_income", "net_income_owners")

ACCOUNT_IDS = {
    "revenue": ("ifrs-full_Revenue", "ifrs_Revenue",
                "ifrs-full_RevenueFromContractsWithCustomers", "ifrs_RevenueFromContractsWithCustomers"),
    "op_income": ("dart_OperatingIncomeLoss",),
    "net_income": ("ifrs-full_ProfitLoss", "ifrs_ProfitLoss"),
    "net_income_owners": ("ifrs-full_ProfitLossAttributableToOwnersOfParent",
                          "ifrs_ProfitLossAttributableToOwnersOfParent"),
}
# Korean account names (spaces removed) for filers without standard tags; the
# financial-company revenue names ("영업수익") are here too (plan 4-1).
ACCOUNT_NAMES = {
    "revenue": ("매출액", "매출", "수익(매출액)", "매출액(수익)", "영업수익", "매출및지분법손익", "영업수익(매출액)"),
    "op_income": ("영업이익", "영업이익(손실)", "영업손익", "영업손실", "영업이익(영업손실)"),
}
# Net income is named by period and statement ("연결분기순이익(손실)", "반기순손익", ...).
_NET_INCOME_NAME = re.compile(r"^(연결)?(당기|분기|반기|당분기|당반기)(연결)?순(이익|손익|손실)(\(손실\))?$")
_ACCOUNT_MAP_FILE = os.path.join(os.path.dirname(__file__), "account_map.json")
_account_map_cache: dict | None = None


def load_account_map() -> dict:
    """{corp_code: {metric: [account_id, ...]}} from account_map.json (plan 4-1)."""
    global _account_map_cache
    if _account_map_cache is None:
        try:
            with open(_ACCOUNT_MAP_FILE, encoding="utf-8") as f:
                data = json.load(f)
            _account_map_cache = {k: v for k, v in data.items() if not k.startswith("_")}
        except (OSError, ValueError):
            logger.warning("account_map.json unreadable; using the built-in rules only", exc_info=True)
            _account_map_cache = {}
    return _account_map_cache


def parse_amount(value):
    """A DART amount string ("1,234", "-5", "", "-", None) as a float or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    s = str(value).strip().replace(",", "")
    if s in ("", "-"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    try:
        v = float(s)
    except ValueError:
        return None
    if not math.isfinite(v):            # float() reads "NaN" / "INF" / "Infinity": text, not an amount
        return None
    return -v if neg else v


_NUMBERING = re.compile(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX\d]+[.)]")      # "XⅢ." mixes both kinds of numeral
_NOTE_REF = re.compile(r"\((?:주|주석|Note)[^)]*\)$")


def _norm(name: str) -> str:
    return "".join((name or "").split())


def account_name(name: str) -> str:
    """An account name as the rules compare it: no spaces, no leading item
    number ("III. 영업이익", "Ⅵ.반기순이익", "1. 지배기업소유지분") and no
    trailing note reference ("매출액(주27)")."""
    return _NOTE_REF.sub("", _NUMBERING.sub("", _norm(name)))


def is_owners_name(name: str) -> bool:
    """Owners-of-parent profit line: "지배기업 소유주지분", "지배회사소유주지분순이익",
    "지배주주순이익", ... but not a non-controlling or comprehensive-income line."""
    n = account_name(name)
    if "비지배" in n or "포괄" in n or n.endswith("자본"):      # "...에 귀속되는 자본" is the balance sheet's
        return False
    return any(k in n for k in ("지배기업", "지배회사", "지배주주")) and any(k in n for k in ("소유주", "지분", "주주", "순이익"))


def is_net_income_name(name: str) -> bool:
    """"당기순이익(손실)", "분기연결순이익", "연결당반기순이익", "당(분)기연결순이익", ..."""
    return bool(_NET_INCOME_NAME.match(account_name(name).replace("(분)", "분").replace("(반)", "반")))


# Accounts only a financial-sector filer (bank, insurer, financial holding)
# has; such a filer presents no revenue line, so a missing revenue is "not
# applicable" there, not unmapped (user decision 2026-11-26, plan 4-1 note).
_FIN_IDS = {"ifrs-full_RevenueFromInterest", "ifrs-full_InterestRevenueExpense", "ifrs-full_InsuranceRevenue",
            "ifrs-full_InsuranceServiceResult", "dart_InsuranceRevenueExpense", "ifrs-full_FeeAndCommissionIncome",
            "ifrs-full_InterestRevenueCalculatedUsingEffectiveInterestMethod", "dart_InvestmentIncomeExpenses",
            "dart_OperatingIncomeInsurance"}
_FIN_NAMES = ("이자수익", "순이자이익", "보험수익", "보험서비스결과", "수수료수익", "투자서비스수익", "보험료수익")


def is_financial(rows: list[dict]) -> bool:
    for r in rows:
        if r.get("sj_div") not in ("IS", "CIS"):
            continue
        if (r.get("account_id") or "").strip() in _FIN_IDS or _norm(r.get("account_nm")) in _FIN_NAMES:
            return True
    return False


def has_nci_line(rows: list[dict]) -> bool:
    """Whether the income statement splits profit to non-controlling interests."""
    return any(r.get("sj_div") in ("IS", "CIS") and ("비지배" in _norm(r.get("account_nm"))
               or "NoncontrollingInterests" in (r.get("account_id") or "")) for r in rows)


def record_issue(conn, rcept_no, corp_code, fiscal_year, fiscal_q, kind, detail="") -> None:
    """One line in fin_issue (plan 4-1 / 4-4 lists); not committed."""
    conn.execute("INSERT OR IGNORE INTO fin_issue(rcept_no, corp_code, fiscal_year, fiscal_q, kind, detail) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (rcept_no, corp_code, fiscal_year, fiscal_q, kind, detail or ""))


def find_metric(rows: list[dict], metric: str, extra_ids=()) -> dict | None:
    """The row for `metric`: IS before CIS; within a statement the first (by
    ord) row whose account_id matches, else whose name matches."""
    ids = tuple(extra_ids) + ACCOUNT_IDS[metric]
    for sj in ("IS", "CIS"):
        stmt = sorted((r for r in rows if r.get("sj_div") == sj), key=lambda r: int(r.get("ord") or 0))
        if not stmt:
            continue
        for aid in ids:
            for r in stmt:
                if (r.get("account_id") or "").strip() == aid:
                    return r
        for r in stmt:
            n = account_name(r.get("account_nm"))
            if metric == "net_income_owners":
                if is_owners_name(n) and "ComprehensiveIncome" not in (r.get("account_id") or ""):
                    return r
            elif metric == "net_income":
                if is_net_income_name(n):
                    return r
            elif n in ACCOUNT_NAMES.get(metric, ()):
                return r
    return None


def fetch_period(client, corp_code: str, api_year: int, reprt_code: str, cache_tag: str | None):
    """(fs_div, rows) of the period: CFS, else OFS on 013; (None, []) when neither has data.
    `cache_tag=None` (no cache read or write) for a period with a report
    received in the last few days: DART lists a report at once but loads its
    statements hours later, so a reply in between -- a 013, or still the
    numbers of the version before a correction -- must not be kept and served
    again (review_agy M4, review_codex P1)."""
    for fs_div in ("CFS", "OFS"):
        data = client.get_json("fnlttSinglAcntAll.json",
                               {"corp_code": corp_code, "bsns_year": str(api_year),
                                "reprt_code": reprt_code, "fs_div": fs_div},
                               cache_tag=cache_tag)
        if data.get("status") == "000" and data.get("list"):
            return fs_div, data["list"]
    return None, []


def store_period(conn, corp_code: str, fiscal_year: int, reprt_code: str, fs_div: str,
                 rows: list[dict], account_map: dict | None = None, *,
                 financial: bool | None = None, nci: bool | None = None,
                 fallback_rcept: str | None = None) -> tuple[str, list[str]]:
    """Store one fetched period in fin_std; returns (the receipt number the
    numbers belong to, metrics not found). Not committed. `financial` / `nci`
    override what is read from the rows (a document's reading).
    The rows themselves are not kept (fin_raw was dropped at schema 22).

    - A financial-sector filer without a revenue line: no revenue row, a
      ``revenue_na`` issue instead of an unmapped one.
    - Consolidated statements without any non-controlling line: the owners'
      profit is the whole net income (derived = 1, issue ``owners_from_net_income``).
    - The receipt's earlier fin_unmapped / fin_issue lines are replaced, so a
      period re-parsed after account_map.json was extended drops out of the
      lists (review_agy M5).
    - `fallback_rcept` is the receipt to store under when no row carries one."""
    src = source_receipt(rows) or fallback_rcept
    if not src:
        raise ValueError(f"financial rows of {corp_code} {fiscal_year} {reprt_code} carry no receipt number")
    ensure_filing(conn, src, corp_code, fiscal_year, reprt_code)
    link_corrections(conn, corp_code)
    rcept_dt = conn.execute("SELECT rcept_dt FROM filing WHERE rcept_no = ?", (src,)).fetchone()[0]
    conn.execute("DELETE FROM fin_unmapped WHERE rcept_no = ?", (src,))
    conn.execute("DELETE FROM fin_issue WHERE rcept_no = ?", (src,))
    # The receipt's metric set is replaced as a whole: a metric found the last
    # time but not in this reply must not keep its old amount (review_codex 3 P1).
    conn.execute("DELETE FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND rcept_no = ?",
                 (corp_code, fiscal_year, Q_BY_REPRT[reprt_code], src))
    currency = next((str(r["currency"]).strip() for r in rows if (r.get("currency") or "").strip()), "KRW")
    q = Q_BY_REPRT[reprt_code]
    extra = (account_map or {}).get(corp_code, {})
    found = [find_metric(rows, m, extra.get(m, ())) for m in METRICS]
    scale = max((abs(v) for r in found if r is not None
                 for v in (parse_amount(r.get("thstrm_amount")), parse_amount(r.get("thstrm_add_amount")))
                 if v is not None), default=None)
    near = level_neighbours(conn, corp_code, src, fiscal_year, q) if scale else []
    suspect = (unit_suspect(scale, currency, receipt_scales(conn, corp_code, exclude=src, currency=currency),
                            [s for _r, s, _stored in near])
               or bracket_suspect(scale, src, near))
    if scale and not suspect:
        # A receipt put aside next to this one at the same scale was a change of level: read again.
        release_level_suspects(conn, corp_code, near, scale)

    missing = []
    if suspect:
        # The reply's amounts are off by a unit (docs/ui.md 8.96): nothing is stored for
        # the receipt, so the period shows the version before it, or nothing.
        record_issue(conn, src, corp_code, fiscal_year, q, "unit_suspect", suspect)
        drop_receipt_segments(conn, src)
        logger.warning("DART %s %s Q%s (%s): amounts look unit-shifted, not stored: %s",
                       corp_code, fiscal_year, q, src, suspect)
    else:
        _warn_fs_div_change(conn, corp_code, fiscal_year, q, fs_div, src)
    financial = is_financial(rows) if financial is None else financial
    nci = has_nci_line(rows) if nci is None else nci
    for metric, row in () if suspect else zip(METRICS, found):     # find_metric's rows, found above
        derived = 0
        if row is None and metric == "revenue" and financial:
            record_issue(conn, src, corp_code, fiscal_year, q, "revenue_na", "financial-sector statement")
            continue
        if row is None and metric == "net_income_owners" and fs_div == "CFS" and not nci:
            row = find_metric(rows, "net_income", extra.get("net_income", ()))
            if row is not None:
                derived = 1
                record_issue(conn, src, corp_code, fiscal_year, q, "owners_from_net_income", "no non-controlling line")
        if row is None:
            if metric != "net_income_owners" or fs_div == "CFS":
                missing.append(metric)
            continue
        cur = parse_amount(row.get("thstrm_amount"))
        add = parse_amount(row.get("thstrm_add_amount"))
        ytd_derived = q_derived = 0
        if q == 1:
            value_q, ytd = cur, add if add is not None else cur
        elif q == 4:
            value_q, ytd = None, cur          # filled by derive_q4
        else:
            value_q, ytd = cur, add
            prev = _ytd(conn, corp_code, fiscal_year, q - 1, metric, fs_div, rcept_dt, currency)
            if ytd is None and value_q is not None and prev is not None:
                ytd, ytd_derived = prev + value_q, 1
            elif value_q is None and ytd is not None and prev is not None:
                value_q, derived, q_derived = ytd - prev, 1, 1
            elif cumulative_as_quarter(value_q, ytd, prev):
                # The cumulative typed into the three-month column too (DL 2024:
                # H1 = the half's total, Q3 = nine months): the quarter is the
                # cumulative minus the quarter before (code review fable 2026-12-09 #4).
                value_q, derived, q_derived = ytd - prev, 1, 1
        if value_q is None and ytd is None:
            continue                          # the account is there but blank (e.g. OFS owners' line)
        conn.execute(
            "INSERT OR REPLACE INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, "
            "derived, rcept_no, rcept_dt, currency, ytd_derived, q_derived) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (corp_code, fiscal_year, q, fs_div, metric, value_q, ytd, derived, src, rcept_dt, currency, ytd_derived,
             q_derived))
    if q in (1, 2):
        rederive_following(conn, corp_code, fiscal_year, q)
    if q in (1, 2):
        _recompute_derived_following(conn, corp_code, fiscal_year, q)
    derive_q4(conn, corp_code, fiscal_year)
    conn.executemany("INSERT OR IGNORE INTO fin_unmapped(rcept_no, corp_code, metric) VALUES (?, ?, ?)",
                     [(src, corp_code, m) for m in missing])
    if scale and not suspect:
        # A stored receipt next to this one may now sit between two far smaller
        # ones -- and so may every other receipt of that neighbour's period: an
        # erroneous original followed by its correction is never adjacent to the
        # next period's receipt, the correction sits between them, and stayed
        # stored where the schema 24 fix would drop it (code review fable
        # 2026-12-15 DART 4).
        rechecked = set()
        for r, _s, stored in near:
            if not stored:
                continue
            for (other,) in conn.execute(
                    "SELECT DISTINCT b.rcept_no FROM fin_std a JOIN fin_std b ON b.corp_code = a.corp_code "
                    "AND b.fiscal_year = a.fiscal_year AND b.fiscal_q = a.fiscal_q "
                    "AND COALESCE(b.derived, 0) <> 2 WHERE a.corp_code = ? AND a.rcept_no = ? "
                    "AND COALESCE(a.derived, 0) <> 2", (corp_code, r)).fetchall():
                if other not in rechecked:
                    rechecked.add(other)
                    drop_bracket_suspect(conn, corp_code, other)
    return src, missing


def cumulative_as_quarter(value_q, ytd, prev) -> bool:
    """Whether a half / Q3 row's three-month amount is its cumulative one: the
    two are equal and not zero while the quarter before has a cumulative of
    its own that is not zero -- the three months cannot be the whole year to
    date then."""
    return value_q is not None and ytd is not None and value_q == ytd and value_q != 0 \
        and prev is not None and prev != 0


def source_receipt(rows: list[dict]) -> str | None:
    """The newest receipt number carried by a reply's rows, or None."""
    found = [str(r["rcept_no"]) for r in rows if r.get("rcept_no")]
    return max(found) if found else None


def rederive_following(conn, corp_code: str, fiscal_year: int, q: int) -> None:
    """After quarter `q` (1 or 2) was stored: fill the half / Q3 rows of the
    year that were stored with only one of (3-month value, cumulative) because
    their previous quarter was not there yet -- a document-sourced period has
    the cumulative only (review_agy M7). Each row uses the previous quarter
    known on its own receipt date. A row whose three-month amount is its
    cumulative (cumulative_as_quarter) gets the subtraction once the quarter
    before is there (code review fable 2026-12-09 #4)."""
    for nq in range(q + 1, 4):
        for r in conn.execute(
                "SELECT metric, fs_div, currency, value_q, value_ytd, rcept_no, rcept_dt FROM fin_std "
                "WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND ((value_q IS NULL) <> (value_ytd IS NULL) "
                "OR (value_q = value_ytd AND value_q <> 0 AND COALESCE(q_derived, 0) = 0 "
                "AND COALESCE(ytd_derived, 0) = 0))",
                (corp_code, fiscal_year, nq)).fetchall():
            prev = _ytd(conn, corp_code, fiscal_year, nq - 1, r["metric"], r["fs_div"], r["rcept_dt"], r["currency"])
            if prev is None:
                continue
            if r["value_q"] is not None and r["value_ytd"] is not None:
                if cumulative_as_quarter(r["value_q"], r["value_ytd"], prev):
                    conn.execute("UPDATE fin_std SET value_q = ?, derived = 1, q_derived = 1 "
                                 "WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND metric = ? "
                                 "AND rcept_no = ?",
                                 (r["value_ytd"] - prev, corp_code, fiscal_year, nq, r["metric"], r["rcept_no"]))
                continue
            if r["value_q"] is None:
                conn.execute("UPDATE fin_std SET value_q = ?, derived = 1, q_derived = 1 "
                             "WHERE corp_code = ? AND fiscal_year = ? "
                             "AND fiscal_q = ? AND metric = ? AND rcept_no = ?",
                             (r["value_ytd"] - prev, corp_code, fiscal_year, nq, r["metric"], r["rcept_no"]))
            else:
                conn.execute("UPDATE fin_std SET value_ytd = ?, ytd_derived = 1 WHERE corp_code = ? AND fiscal_year = ? "
                             "AND fiscal_q = ? AND metric = ? AND rcept_no = ?",
                             (prev + r["value_q"], corp_code, fiscal_year, nq, r["metric"], r["rcept_no"]))


def _recompute_derived_following(conn, corp_code: str, fiscal_year: int, q: int) -> None:
    """After quarter `q` was (re)stored: what the half / Q3 rows computed from
    the quarter before is computed again from what is stored now, each with the
    previous quarter known on its own receipt date -- a three-month value taken
    as cumulative minus the quarter before (review_codex 3 P1) and a cumulative
    taken as the quarter before plus the reported three months (review_codex 4
    P2); empty when that quarter has no value any more. Quarters are redone in
    order, so a Q3 uses the half just recomputed.

    Only the rows flagged for it are touched: ``q_derived`` (value_q came from
    a subtraction) and ``ytd_derived``. ``derived = 1`` alone also marks an
    owners' profit read from the net income line, whose reported three-month
    value must never be replaced or emptied here (review 2026-12-02)."""
    for nq in range(q + 1, 4):
        for r in conn.execute(
                "SELECT metric, fs_div, currency, value_q, rcept_no, rcept_dt FROM fin_std "
                "WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND ytd_derived = 1 AND value_q IS NOT NULL",
                (corp_code, fiscal_year, nq)).fetchall():
            prev = _ytd(conn, corp_code, fiscal_year, nq - 1, r["metric"], r["fs_div"], r["rcept_dt"], r["currency"])
            conn.execute("UPDATE fin_std SET value_ytd = ? WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? "
                         "AND metric = ? AND rcept_no = ?",
                         (None if prev is None else prev + r["value_q"], corp_code, fiscal_year, nq,
                          r["metric"], r["rcept_no"]))
        for r in conn.execute(
                "SELECT metric, fs_div, currency, value_ytd, rcept_no, rcept_dt FROM fin_std "
                "WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND q_derived = 1 AND value_ytd IS NOT NULL",
                (corp_code, fiscal_year, nq)).fetchall():
            prev = _ytd(conn, corp_code, fiscal_year, nq - 1, r["metric"], r["fs_div"], r["rcept_dt"], r["currency"])
            conn.execute("UPDATE fin_std SET value_q = ? WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? "
                         "AND metric = ? AND rcept_no = ?",
                         (None if prev is None else r["value_ytd"] - prev, corp_code, fiscal_year, nq,
                          r["metric"], r["rcept_no"]))


DERIVED_BASE = 1          # Q4 under the annual report's receipt
DERIVED_LATER_Q3 = 2      # Q4 restated under the receipt of a Q3 correction that came after the annual
# fin_issue kinds derive_q4 records; it rebuilds them on every call.
_Q4_ISSUES = ("q4_uses_later_q3", "q4_negative_revenue")


def _q4_value(conn, metric, value, rcept_no, corp_code, fiscal_year):
    """A computed Q4 three-month value as stored. Revenue below zero means the
    annual total and the Q3 cumulative do not fit together (one of them was
    restated): it is stored empty with a ``q4_negative_revenue`` issue, so no
    YoY, margin or trailing sum is built on it (review fable 2026-12-12 #12,
    docs/ui.md 8.144). A negative operating or net income is a loss, a real
    figure, and is kept -- but not one from the same pair: _empty_restated_q4
    empties the version's other metrics after it (docs/ui.md 8.159)."""
    if metric == "revenue" and value is not None and value < 0:
        record_issue(conn, rcept_no, corp_code, fiscal_year, 4, "q4_negative_revenue", f"{value:g}")
        return None
    return value


def _empty_restated_q4(conn, corp_code: str, fiscal_year: int) -> None:
    """Every metric of a Q4 version whose revenue pair does not fit (a
    q4_negative_revenue issue under its receipt) is stored empty: operating
    and net income are annual minus Q3 cumulative from the same two filings
    that do not fit together, so they are artefacts too (review fable
    2026-12-13 dart #3, docs/ui.md 8.159; 다이나맥 2024 showed a Q4 operating
    profit of +39억 from an annual of -49억 restated against a Q3 of -88억)."""
    conn.execute(
        "UPDATE fin_std SET value_q = NULL WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = 4 "
        "AND rcept_no IN (SELECT rcept_no FROM fin_issue WHERE corp_code = ? AND fiscal_year = ? "
        "AND fiscal_q = 4 AND kind = 'q4_negative_revenue')", (corp_code, fiscal_year, corp_code, fiscal_year))


def derive_q4(conn, corp_code: str, fiscal_year: int) -> None:
    """Q4 value = annual - Q3 cumulative (same fs_div and reporting currency --
    amounts of different currencies are never subtracted; review_codex P1).

    Every version of the pair is kept as its own row, keyed by the receipt that
    made it knowable, so an as-of query never changes when later filings are
    loaded (review_codex 2 P1):

    - the base row, under each annual receipt (``derived = 1``): the annual
      total with the newest Q3 received on or before the annual's date; its
      value_q is empty when no Q3 was known that day;
    - one row per Q3 received after an annual report (``derived = 2``), under
      that Q3's receipt number and date: the newest annual total known on that
      day minus this Q3. Each gets a ``q4_uses_later_q3`` issue.

    ``query.get_financials(as_of=...)`` then simply returns the newest row
    received by that day: only the annual total before the first late Q3, each
    restated Q4 from its own date on. Everything is rebuilt on every call, so
    the result does not depend on the order periods arrive in."""
    conn.execute("DELETE FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = 4 AND derived = ?",
                 (corp_code, fiscal_year, DERIVED_LATER_Q3))
    conn.execute("DELETE FROM fin_issue WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = 4 "
                 f"AND kind IN ({', '.join('?' * len(_Q4_ISSUES))})", (corp_code, fiscal_year, *_Q4_ISSUES))
    bases = conn.execute(
        "SELECT metric, fs_div, COALESCE(currency, 'KRW') AS currency, value_ytd, rcept_no, rcept_dt FROM fin_std "
        "WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = 4 ORDER BY rcept_no", (corp_code, fiscal_year)).fetchall()
    # A short fiscal year (a changed fiscal month: 3, 6 or 9 months, fiscal_period)
    # has no Q3: its last quarter is the annual total minus the cumulative of
    # its last quarterly report, or the whole total in a three-month year
    # (code review fable 2026-12-09 #6).
    last_q = _last_quarter(conn, corp_code, fiscal_year)
    for r in bases:
        if last_q == 0:
            value_q = r["value_ytd"]
        else:
            q3 = _ytd_row(conn, corp_code, fiscal_year, last_q, r["metric"], r["fs_div"], r["rcept_dt"],
                          r["currency"])
            q3_ytd = q3["value_ytd"] if q3 is not None else None
            value_q = r["value_ytd"] - q3_ytd if (r["value_ytd"] is not None and q3_ytd is not None) else None
            value_q = _q4_value(conn, r["metric"], value_q, r["rcept_no"], corp_code, fiscal_year)
        conn.execute(
            "UPDATE fin_std SET value_q = ?, derived = ?, avail_dt = NULL WHERE corp_code = ? AND fiscal_year = ? "
            "AND fiscal_q = 4 AND metric = ? AND rcept_no = ?",
            (value_q, DERIVED_BASE, corp_code, fiscal_year, r["metric"], r["rcept_no"]))
    later = [] if last_q == 0 else conn.execute(
        "SELECT metric, fs_div, COALESCE(currency, 'KRW') AS currency, value_ytd, rcept_no, rcept_dt FROM fin_std "
        "WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND value_ytd IS NOT NULL ORDER BY rcept_no",
        (corp_code, fiscal_year, last_q)).fetchall()
    for q in later:
        # The annual version in force on this Q3's day, and only its own row of
        # the metric: a metric an annual correction dropped is not brought back
        # from the original (code review/codex.md 2026-12-06 P0 3). An annual
        # received the same day counts (code review fable 2026-12-08 DART D1:
        # strictly before it passed over a same-day annual correction and
        # restated Q4 from the original) -- and then this Q3 needs no row of
        # its own: that annual's base row already takes the day's newest Q3.
        version = _version(conn, corp_code, fiscal_year, 4, q["rcept_dt"])
        if version is not None and _receipt_day(conn, corp_code, fiscal_year, version) == q["rcept_dt"]:
            continue
        annual = next((r for r in bases if r["rcept_no"] == version
                       and (r["metric"], r["fs_div"], r["currency"]) == (q["metric"], q["fs_div"], q["currency"])
                       and r["value_ytd"] is not None), None)
        if annual is None:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, "
            "derived, rcept_no, rcept_dt, currency) VALUES (?, ?, 4, ?, ?, ?, ?, ?, ?, ?, ?)",
            (corp_code, fiscal_year, q["fs_div"], q["metric"],
             _q4_value(conn, q["metric"], annual["value_ytd"] - q["value_ytd"], q["rcept_no"], corp_code, fiscal_year),
             annual["value_ytd"], DERIVED_LATER_Q3, q["rcept_no"], q["rcept_dt"], q["currency"]))
        record_issue(conn, q["rcept_no"], corp_code, fiscal_year, 4, "q4_uses_later_q3", q["metric"])
    _empty_restated_q4(conn, corp_code, fiscal_year)


def _last_quarter(conn, corp_code, fiscal_year) -> int:
    """The quarter of the fiscal year's last quarterly report: 3, or for a
    short year (fiscal_period.months 3 / 6 / 9) 0 / 1 / 2."""
    row = conn.execute("SELECT months FROM fiscal_period WHERE corp_code = ? AND fiscal_year = ?",
                       (corp_code, fiscal_year)).fetchone()
    months = row[0] if row and row[0] else 12
    return max(0, min(3, months // 3 - 1))


def _receipt_day(conn, corp_code, fiscal_year, rcept_no):
    """The receipt date of an annual (Q4) version's rows."""
    row = conn.execute("SELECT rcept_dt FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = 4 "
                       "AND rcept_no = ? LIMIT 1", (corp_code, fiscal_year, rcept_no)).fetchone()
    return row[0] if row else None


def _version(conn, corp_code, fiscal_year, q, as_of_dt):
    """The quarter's statement version on `as_of_dt`: the newest receipt
    received by then that stored the quarter's own rows -- the rule
    query.get_financials and v_fin_version use. None when there is none."""
    return conn.execute(
        "SELECT MAX(rcept_no) FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? "
        "AND COALESCE(derived, 0) <> 2 AND rcept_dt <= ?", (corp_code, fiscal_year, q, as_of_dt)).fetchone()[0]


def _ytd_row(conn, corp_code, fiscal_year, q, metric, fs_div, as_of_dt, currency="KRW"):
    """The (quarter, metric) row of the quarter's version on `as_of_dt`, in the
    same statement kind and reporting currency; None when that version has no
    such row. A metric a correction dropped is not taken from the original
    (code review/codex.md 2026-12-06 P0 2): the amount subtracted is always
    the one the query shows for that day."""
    version = _version(conn, corp_code, fiscal_year, q, as_of_dt)
    if version is None:
        return None
    return conn.execute(
        "SELECT value_ytd, rcept_dt FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? "
        "AND metric = ? AND fs_div = ? AND COALESCE(currency, 'KRW') = ? AND rcept_no = ?",
        (corp_code, fiscal_year, q, metric, fs_div, currency or "KRW", version)).fetchone()


def _ytd(conn, corp_code, fiscal_year, q, metric, fs_div, as_of_dt, currency="KRW"):
    row = _ytd_row(conn, corp_code, fiscal_year, q, metric, fs_div, as_of_dt, currency)
    return row[0] if row else None


# Unit check (docs/ui.md 8.96): a few filers typed amounts in won into the
# statement in a unit a million times too big (소노스퀘어 2024 Q3 revenue 100경).
# A receipt is not stored when its largest reported amount is this many times
# the median scale of the company's other receipts -- the errors are 10^6, a
# real jump (a licence fee at a biotech) stays far below -- or, for a company
# with no other receipt to compare with, above the KRW ceiling (1경; 삼성전자's
# revenue, the largest amount stored, was 500조 for 2026 Q1-Q3).
UNIT_SUSPECT_RATIO = 1e4
KRW_CEILING = 1e16


def receipt_scales(conn, corp_code: str, exclude: str | None = None, currency: str | None = None) -> dict:
    """receipt -> its largest reported amount (|value|) among the company's
    stored statement rows; computed values (a subtraction, a cumulative from
    the quarter before, a restated Q4) are left out, so one bad receipt does
    not make its neighbours look big too."""
    return {r[0]: r[1] for r in conn.execute(
        # two-argument MAX is NULL when either is: each side defaults to 0 (a Q4 has no reported value_q)
        "SELECT rcept_no, NULLIF(MAX(COALESCE(MAX(CASE WHEN fiscal_q < 4 AND COALESCE(q_derived, 0) = 0 "
        "THEN ABS(value_q) END), 0), COALESCE(MAX(CASE WHEN COALESCE(ytd_derived, 0) = 0 "
        "THEN ABS(value_ytd) END), 0)), 0) FROM fin_std "
        "WHERE corp_code = ? AND COALESCE(derived, 0) <> 2 AND rcept_no <> ? "
        + ("AND COALESCE(currency, 'KRW') = ? " if currency is not None else "") + "GROUP BY rcept_no",
        (corp_code, exclude or "", *(() if currency is None else (currency or "KRW",))))
        if r[1] is not None}


def unit_suspect(scale: float | None, currency: str | None, others: dict, neighbours=()) -> str | None:
    """Why a receipt whose largest amount is `scale` looks unit-shifted, or None.
    `others`: receipt_scales of the company's other receipts in the same
    currency (amounts of two currencies are no measure of each other, code
    review fable 2026-12-09 #8). `neighbours`: the scales of the receipts of
    other periods next to it (level_neighbours) -- one of them at the same
    scale makes a jump a change of level (a SPAC merging, a business bought),
    not a unit error, and the median rule is not applied."""
    if scale is None:
        return None
    if (currency or "KRW") == "KRW" and scale > KRW_CEILING:
        return f"largest amount {scale:.3g} above {KRW_CEILING:.0e}"
    ref = sorted(v for v in others.values() if v > 0)
    if ref:
        median = ref[len(ref) // 2]
        if scale > median * UNIT_SUSPECT_RATIO:
            if any(n and scale / LEVEL_BAND <= n <= scale * LEVEL_BAND for n in neighbours):
                return None
            return f"largest amount {scale:.3g} vs median {median:.3g} of {len(ref)} other receipts"
    return None


# Bracket rule (review fable 2026-12-13 dart #2, docs/ui.md 8.158): the median
# rule above misses errors of 10^3 -- a filer typing won amounts under a
# "(단위: 천원)" caption -- which stay below UNIT_SUSPECT_RATIO (대산F&B 2023 Q4
# revenue 128.7조 between quarters of 308억). A receipt whose largest amount is
# more than this many times both the receipt of another period right before it
# and the one right after it (receipt order) is such an error: a real change of
# level (a SPAC merging) stays up in the receipt after it. On the 2026-12-13
# dart.db the bracketed receipts were 216-2,300 times the larger neighbour (a
# first quarter after an annual report: about 1000 / 4), every other receipt
# 43 times or less.
BRACKET_RATIO = 100.0


def bracket_suspect(scale: float | None, rcept_no: str, near) -> str | None:
    """Why a receipt of largest amount `scale` stands far above both of its
    neighbours (`near`: level_neighbours of it), or None. Without a receipt
    on each side it is not judged."""
    before = [s for r, s, _st in near if r < rcept_no and s]
    after = [s for r, s, _st in near if r > rcept_no and s]
    if not (scale and before and after) or scale <= BRACKET_RATIO * max(before[0], after[0]):
        return None
    return f"largest amount {scale:.3g} vs {before[0]:.3g} before and {after[0]:.3g} after"


def drop_receipt_segments(conn, rcept_no: str) -> None:
    """A unit-suspect receipt's segment readings go with its statements: they
    were checked against the revenue that is not stored (review fable
    2026-12-13 dart #5). Its seg_fetch mark stays, so it is not read again."""
    conn.execute("DELETE FROM segment_rev WHERE rcept_no = ?", (rcept_no,))


def drop_bracket_suspect(conn, corp_code: str, rcept_no: str) -> str | None:
    """Take a stored receipt out when bracket_suspect flags it now: its rows
    removed, a unit_suspect issue recorded, its segments dropped and the
    quarters computed from it derived again. Returns the reason, or None."""
    row = conn.execute(
        "SELECT MIN(fiscal_year), MIN(fiscal_q) FROM fin_std WHERE corp_code = ? AND rcept_no = ? "
        "AND COALESCE(derived, 0) <> 2", (corp_code, rcept_no)).fetchone()
    if not row or row[0] is None:
        return None
    scale = receipt_scales(conn, corp_code).get(rcept_no)
    why = bracket_suspect(scale, rcept_no, level_neighbours(conn, corp_code, rcept_no, row[0], row[1]))
    if not why:
        return None
    periods = conn.execute("SELECT DISTINCT fiscal_year, fiscal_q FROM fin_std WHERE corp_code = ? AND rcept_no = ? "
                           "AND COALESCE(derived, 0) <> 2", (corp_code, rcept_no)).fetchall()
    for fy, q in periods:
        conn.execute("DELETE FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND rcept_no = ?",
                     (corp_code, fy, q, rcept_no))
    conn.execute("DELETE FROM fin_issue WHERE rcept_no = ?", (rcept_no,))
    conn.execute("DELETE FROM fin_unmapped WHERE rcept_no = ?", (rcept_no,))
    for fy, q in periods:
        record_issue(conn, rcept_no, corp_code, fy, q, "unit_suspect", why)
    drop_receipt_segments(conn, rcept_no)
    logger.warning("DART %s %s: amounts look unit-shifted, taken out: %s", corp_code, rcept_no, why)
    for fy in sorted({p[0] for p in periods}):
        _recompute_derived_following(conn, corp_code, fy, 1)
        derive_q4(conn, corp_code, fy)
    return why


def drop_bracket_suspects(conn) -> list[tuple]:
    """Schema 24 data fix: every stored receipt bracket_suspect flags, judged
    against the data as it stands before any is taken out, is taken out; the
    segments of receipts put aside before go too. Returns (corp, receipt)."""
    found = []
    for (corp,) in conn.execute("SELECT DISTINCT corp_code FROM fin_std").fetchall():
        for rcept, scale in receipt_scales(conn, corp).items():
            fy, q = conn.execute("SELECT MIN(fiscal_year), MIN(fiscal_q) FROM fin_std WHERE corp_code = ? "
                                 "AND rcept_no = ?", (corp, rcept)).fetchone()
            if bracket_suspect(scale, rcept, level_neighbours(conn, corp, rcept, fy, q)):
                found.append((corp, rcept))
    dropped = [(corp, rcept) for corp, rcept in found if drop_bracket_suspect(conn, corp, rcept)]
    for (rcept,) in conn.execute("SELECT DISTINCT rcept_no FROM fin_issue WHERE kind = 'unit_suspect'").fetchall():
        drop_receipt_segments(conn, rcept)
    return dropped


# Two receipts in a row within this factor of each other are one level (unit_suspect).
LEVEL_BAND = 10.0
_SUSPECT_SCALE = re.compile(r"^largest amount ([0-9.eE+-]+) vs median")


def _suspect_scales(conn, corp_code: str) -> dict:
    """receipt -> (fiscal year, quarter, scale) of the company's receipts put
    aside by the median rule (their scale is in the issue's text)."""
    out = {}
    for rcept, fy, q, detail in conn.execute(
            "SELECT rcept_no, fiscal_year, fiscal_q, detail FROM fin_issue WHERE corp_code = ? "
            "AND kind = 'unit_suspect'", (corp_code,)):
        m = _SUSPECT_SCALE.match(detail or "")
        if m:
            try:
                out[rcept] = (fy, q, float(m.group(1)))
            except ValueError:
                continue
    return out


def level_neighbours(conn, corp_code: str, rcept_no: str, fiscal_year: int, fiscal_q: int) -> list[tuple]:
    """(receipt, scale, stored) of the company's receipts of other periods
    right before and right after `rcept_no` in receipt order -- stored ones
    and ones put aside as unit-suspect alike."""
    points = {r[0]: (r[1], r[2], r[3], True) for r in conn.execute(
        "SELECT rcept_no, MIN(fiscal_year), MIN(fiscal_q), MAX(COALESCE(MAX(CASE WHEN fiscal_q < 4 "
        "AND COALESCE(q_derived, 0) = 0 THEN ABS(value_q) END), 0), COALESCE(MAX(CASE WHEN "
        "COALESCE(ytd_derived, 0) = 0 THEN ABS(value_ytd) END), 0)) FROM fin_std WHERE corp_code = ? "
        "AND COALESCE(derived, 0) <> 2 GROUP BY rcept_no", (corp_code,))}
    for rcept, (fy, q, scale) in _suspect_scales(conn, corp_code).items():
        points.setdefault(rcept, (fy, q, scale, False))
    others = sorted((r, p) for r, p in points.items()
                    if r != rcept_no and (p[0], p[1]) != (fiscal_year, fiscal_q) and p[2])
    before = [x for x in others if x[0] < rcept_no][-1:]
    after = [x for x in others if x[0] > rcept_no][:1]
    return [(r, p[2], p[3]) for r, p in before + after]


def release_level_suspects(conn, corp_code: str, near: list[tuple], scale: float) -> list[str]:
    """Receipts put aside by the median rule that turn out to be one level with
    a receipt just stored (`near`: level_neighbours of it, `scale` its scale):
    their issue is removed and their fin_fetch rows too, so the next run reads
    them again (from the cached reply)."""
    freed = [r for r, s, stored in near if not stored and scale / LEVEL_BAND <= s <= scale * LEVEL_BAND]
    for r in freed:
        conn.execute("DELETE FROM fin_issue WHERE rcept_no = ? AND kind = 'unit_suspect'", (r,))
        conn.execute("DELETE FROM fin_fetch WHERE rcept_no = ? OR src_rcept_no = ?", (r, r))
    return freed


def drop_unit_suspects(conn) -> list[tuple]:
    """Remove the stored rows of every receipt unit_suspect flags against the
    company's other receipts in its currency (schema 18 data fix; schema 19:
    per currency, a level change kept) and compute the quarters that depended
    on them again; returns (corp, year, q, receipt, why)."""
    dropped = []
    corps = [r[0] for r in conn.execute("SELECT DISTINCT corp_code FROM fin_std")]
    for corp in corps:
        scales = receipt_scales(conn, corp)
        for rcept, scale in scales.items():
            cur, fy0, q0 = conn.execute(
                "SELECT COALESCE(MAX(currency), 'KRW'), MIN(fiscal_year), MIN(fiscal_q) FROM fin_std "
                "WHERE rcept_no = ? AND corp_code = ?", (rcept, corp)).fetchone()
            same = receipt_scales(conn, corp, exclude=rcept, currency=cur)
            near = [s for _r, s, _st in level_neighbours(conn, corp, rcept, fy0, q0)]
            why = unit_suspect(scale, cur, same, near)
            if why:
                for fy, q in conn.execute("SELECT DISTINCT fiscal_year, fiscal_q FROM fin_std WHERE corp_code = ? "
                                          "AND rcept_no = ? AND COALESCE(derived, 0) <> 2", (corp, rcept)).fetchall():
                    dropped.append((corp, fy, q, rcept, why))
        for _corp, fy, q, rcept, why in [d for d in dropped if d[0] == corp]:
            conn.execute("DELETE FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND rcept_no = ?",
                         (corp, fy, q, rcept))
            conn.execute("DELETE FROM fin_issue WHERE rcept_no = ? AND kind <> 'unit_suspect'", (rcept,))
            conn.execute("DELETE FROM fin_unmapped WHERE rcept_no = ?", (rcept,))
            record_issue(conn, rcept, corp, fy, q, "unit_suspect", why)
        for fy in sorted({d[1] for d in dropped if d[0] == corp}):
            _recompute_derived_following(conn, corp, fy, 1)
            derive_q4(conn, corp, fy)
    return dropped


_Q_OF_REPRT_SQL = "CASE f.reprt_code WHEN '11013' THEN 1 WHEN '11012' THEN 2 WHEN '11014' THEN 3 ELSE 4 END"


def drop_foreign_period_rows(conn) -> list[tuple]:
    """Schema 19 data fix (code review fable 2026-12-09 #1): statement rows
    stored for a period under the receipt of another one (the API answered a
    December filer's period with another period's report, which was not
    checked) are taken out, and the receipts of the period that were closed
    with them are opened again -- the next run asks for them once more, and
    the period check sends them to their own documents. The quarters that
    rested on the rows are computed again. Returns (corp, year, q, receipt)."""
    bad = [tuple(r) for r in conn.execute(
        "SELECT DISTINCT s.corp_code, s.fiscal_year, s.fiscal_q, s.rcept_no FROM fin_std s "
        "JOIN filing f ON f.rcept_no = s.rcept_no WHERE COALESCE(s.derived, 0) <> 2 "
        f"AND (s.fiscal_year <> f.bsns_year OR s.fiscal_q <> {_Q_OF_REPRT_SQL})").fetchall()]
    for corp, fy, q, rcept in bad:
        conn.execute("DELETE FROM fin_std WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND rcept_no = ?",
                     (corp, fy, q, rcept))
        conn.execute("DELETE FROM fin_issue WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? AND rcept_no = ?",
                     (corp, fy, q, rcept))
    conn.execute(
        "DELETE FROM fin_fetch WHERE rcept_no IN (SELECT x.rcept_no FROM fin_fetch x "
        "JOIN filing m ON m.rcept_no = x.rcept_no JOIN filing f ON f.rcept_no = x.src_rcept_no "
        "WHERE m.bsns_year <> f.bsns_year OR m.reprt_code <> f.reprt_code)")
    for corp, fy in sorted({(b[0], b[1]) for b in bad}):
        _recompute_derived_following(conn, corp, fy, 1)
        derive_q4(conn, corp, fy)
    return bad


def fix_cumulative_quarters(conn) -> list[tuple]:
    """Schema 19 data fix (code review fable 2026-12-09 #4): half / Q3 rows
    whose three-month amount is their cumulative (cumulative_as_quarter) get
    the cumulative minus the quarter before. Returns the (corp, year) pairs
    looked at."""
    pairs = [tuple(r) for r in conn.execute(
        "SELECT DISTINCT corp_code, fiscal_year FROM fin_std WHERE fiscal_q IN (2, 3) AND value_q = value_ytd "
        "AND value_q <> 0 AND COALESCE(q_derived, 0) = 0 AND COALESCE(ytd_derived, 0) = 0").fetchall()]
    for corp, fy in pairs:
        rederive_following(conn, corp, fy, 1)
    return pairs


def derive_short_years(conn) -> list[tuple]:
    """Schema 19 data fix (code review fable 2026-12-09 #6): the last quarter
    of every short fiscal year computed again (derive_q4). Returns the years."""
    years = [tuple(r) for r in conn.execute(
        "SELECT corp_code, fiscal_year FROM fiscal_period WHERE months < 12").fetchall()]
    for corp, fy in years:
        derive_q4(conn, corp, fy)
    return years


def has_fin_raw(conn) -> bool:
    """Whether the file still has fin_raw: an old one inside its migration,
    before schema 22 drops the table."""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'fin_raw'").fetchone() is not None


def receipt_currency(conn, rcept: str) -> str:
    """A receipt's reporting currency: from fin_raw while an old file still has
    it (the migrations before 22), else from the receipt's fin_std rows, else KRW
    (a unit-suspect receipt stored nothing; its reply was in KRW but for a few
    foreign filers)."""
    if has_fin_raw(conn):
        cur = conn.execute("SELECT currency FROM fin_raw WHERE rcept_no = ? AND currency IS NOT NULL "
                           "AND currency <> '' LIMIT 1", (rcept,)).fetchone()
    else:
        cur = conn.execute("SELECT currency FROM fin_std WHERE rcept_no = ? AND currency IS NOT NULL "
                           "AND currency <> '' LIMIT 1", (rcept,)).fetchone()
    return (cur[0] if cur else "KRW").strip() or "KRW"


def release_unit_suspects(conn) -> list[str]:
    """Schema 19 data fix (code review fable 2026-12-09 #8): receipts put aside
    by the median rule that pass it now -- compared within their currency, or
    one level with a receipt next to them -- lose their issue and fin_fetch
    rows, so the next run stores them (from the cached reply)."""
    freed = []
    for corp, rcept, fy, q, detail in conn.execute(
            "SELECT corp_code, rcept_no, fiscal_year, fiscal_q, detail FROM fin_issue "
            "WHERE kind = 'unit_suspect'").fetchall():
        m = _SUSPECT_SCALE.match(detail or "")
        if not m:
            continue
        scale = float(m.group(1))
        currency = receipt_currency(conn, rcept)
        near = [s for _r, s, _st in level_neighbours(conn, corp, rcept, fy, q)]
        if unit_suspect(scale, currency, receipt_scales(conn, corp, exclude=rcept, currency=currency), near) is None:
            conn.execute("DELETE FROM fin_issue WHERE rcept_no = ? AND kind = 'unit_suspect'", (rcept,))
            conn.execute("DELETE FROM fin_fetch WHERE rcept_no = ? OR src_rcept_no = ?", (rcept, rcept))
            freed.append(rcept)
    return freed


def _warn_fs_div_change(conn, corp_code, fiscal_year, q, fs_div, rcept_no) -> None:
    row = conn.execute(
        "SELECT fs_div, fiscal_year, fiscal_q FROM fin_std WHERE corp_code = ? AND (fiscal_year < ? OR "
        "(fiscal_year = ? AND fiscal_q < ?)) ORDER BY fiscal_year DESC, fiscal_q DESC LIMIT 1",
        (corp_code, fiscal_year, fiscal_year, q)).fetchone()
    if row and row["fs_div"] != fs_div:
        record_issue(conn, rcept_no, corp_code, fiscal_year, q, "fs_div_change",
                     f"{row['fs_div']} ({row['fiscal_year']} Q{row['fiscal_q']}) -> {fs_div}")
        logger.warning("DART %s: statement changed %s (%s Q%s) -> %s (%s Q%s)", corp_code, row["fs_div"],
                       row["fiscal_year"], row["fiscal_q"], fs_div, fiscal_year, q)
