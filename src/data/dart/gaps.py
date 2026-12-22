"""Why DART data is missing from the 기업 정보 tab, counted by cause (docs/dart_llm_plan.md 2).

Read-only over dart.db (the caller opens it with `readonly.open_readonly`); no LLM, no DART call. The
causes (plan 2):

- E1 no DART financials at all: a listed company's stock without a company row (no 고유번호 yet -- a new
  listing) or a company with no statement row yet. Codes that are no company's common stock are set apart
  (`Gaps.excluded`): ETFs / ETNs (not in KRX's stock listing), preferred shares and SPACs.
- E2 a company whose fiscal year is not twelve months (company.unsupported).
- E3 blank cells of the results table: a filed period of the window whose statement reading is not in
  (fin_fetch no_data / awaiting_correction / error / unmapped / not asked yet) or whose revenue or
  operating income is empty -- not a financial filer's revenue, empty by design (revenue_na; counted apart,
  `Gaps.by_design`). The reason names the empty cells and the issue that explains them, if one does.
- S1 segments "확인 필요" (seg_fetch review) -- split by whether the product breakdown is in (the tab then
  shows it) or nothing is; S2 "합계 불일치" (sum_mismatch), S3 "읽기 실패" (error).
- S4 "기간 미확정": a period whose segment rows reconcile with no basis (check ok, basis NULL).
- S5 "분류 미확인": a period stored with axis 'unknown' (segment and product levels apart).
- S6 a break between two years: consecutive annual periods whose segment codes differ -- split into an axis
  change, single <-> several segments, segments added only, dropped only, and names that changed (with the
  same reading source: a rename candidate; with another source: a reading difference).
- S7 no segments though the financials are in: a target not read yet (companies outside the targets, whose
  financials alone are collected, are counted apart: `Gaps.outside`).

`llm_periods(gap)` is the part of a cause the LLM tasks of plan 5 address (S1 with nothing in, S2, S4, S5,
S6 renames and reading differences).

Periods are counted in the segment window (`sync.SEGMENT_QUARTER_YEARS` fiscal years up to this one), the
newest receipt of each, for the target companies (the Universe's KOSPI / KOSDAQ stocks and
segment_targets.json) -- S7's first line is the only count outside them.
"""
from __future__ import annotations

import datetime as _dt
import re
from collections import defaultdict
from dataclasses import dataclass, field

from data.dart import filings as fil

CODES = ("E1", "E2", "E3", "S1", "S2", "S3", "S4", "S5", "S6", "S7")
TITLES = {
    "E1": "DART 재무 데이터 없음",
    "E2": "결산 주기 12개월 아님",
    "E3": "매출 · 손익 표의 빈 칸",
    "S1": "사업부 확인 필요 (review)",
    "S2": "사업부 합계 불일치 (sum_mismatch)",
    "S3": "사업부 읽기 실패 (error)",
    "S4": "사업부 기간 미확정 (basis NULL)",
    "S5": "분류 미확인 (axis unknown)",
    "S6": "연도 사이 부문 구성 변경",
    "S7": "사업부 자료 없음 (재무는 있음)",
}
LLM_TARGETS = ("S1", "S2", "S4", "S5", "S6")
EXAMPLES = 5
_BLANK_FETCH = ("no_data", "awaiting_correction", "error", "unmapped")
# fin_issue kinds that only describe a reading (where it came from, a derived value), never a blank cell.
_INFO_ISSUES = ("revenue_na", "from_document", "owners_from_net_income", "fs_div_change")

E1_NEW = "고유번호 없음 (상장 주식: 신규 상장 등)"
E1_UNKNOWN = "고유번호 없음 (상장 목록을 못 읽어 분류 못 함)"
E1_NO_ROWS = "재무 행 없음 (수집 전)"
EX_ETF = "ETF · ETN 등 (KRX 주식 목록에 없음)"
EX_PREFERRED = "우선주"
EX_SPAC = "스팩"
S1_PRODUCT = "제품별은 있음 (화면에 제품 매출 표시)"
S1_EMPTY = "부문 · 제품 모두 없음"
S6_AXIS = "축 변경"
S6_SINGLE = "단일 ↔ 복수 부문"
S6_ADDED = "부문 추가만"
S6_DROPPED = "부문 삭제 · 매각만"
S6_RENAME = "이름 변경 후보 (같은 판독 출처)"
S6_SOURCE = "이름 차이 (판독 출처 변경)"
# The reasons each LLM task addresses (plan 5): None = every period of the cause.
LLM_REASONS = {"S1": (S1_EMPTY,), "S2": None, "S4": None, "S5": None, "S6": (S6_RENAME, S6_SOURCE)}
_PREFERRED_NAME = re.compile(r"\d?우[A-C]?(\(전환\))?$")


@dataclass
class Gap:
    code: str
    stocks: set = field(default_factory=set)              # stock codes (or corp codes for S7 outside)
    periods: list = field(default_factory=list)           # (stock, fiscal_year, fiscal_q, reason)
    reasons: dict = field(default_factory=lambda: defaultdict(int))


@dataclass
class Gaps:
    targets: int
    window: tuple
    gaps: dict                                            # code -> Gap
    names: dict                                           # stock code -> company name
    outside: int = 0                                      # S7: companies with financials outside the targets
    na: int = 0                                           # periods of financial filers (no revenue to check)
    excluded: dict = field(default_factory=dict)          # kind -> stock codes that are no company's stock
    by_design: list = field(default_factory=list)         # (stock, fy, q): a financial filer's empty revenue


def llm_periods(gap: Gap) -> int:
    """The periods of a cause the LLM tasks address (0 for a cause they do not)."""
    if gap.code not in LLM_REASONS:
        return 0
    reasons = LLM_REASONS[gap.code]
    return sum(1 for p in gap.periods if reasons is None or p[3] in reasons)


def _not_a_company(stock: str, listing: dict | None) -> str | None:
    """Why a code without a company row is no company's common stock, or None (a listed stock)."""
    if listing is None:
        return None
    name = listing.get(stock)
    if name is None:
        return EX_ETF
    if "스팩" in name:
        return EX_SPAC
    if _PREFERRED_NAME.search(name):
        return EX_PREFERRED
    return None


def _period(q: int) -> str:
    return {1: "1Q", 2: "2Q", 3: "3Q", 4: "연간"}.get(q, str(q))


def _latest_filings(conn, corps: dict, first_year: int) -> list:
    """(stock, corp, bsns_year, q, rcept_no) of each filed period of the window: its newest receipt."""
    out = []
    q_of = fil.Q_BY_REPRT
    for corp, stock in corps.items():
        rows = conn.execute("SELECT bsns_year, reprt_code, MAX(rcept_no) AS rcept_no FROM filing "
                            "WHERE corp_code = ? AND bsns_year >= ? GROUP BY bsns_year, reprt_code",
                            (corp, first_year)).fetchall()
        for r in rows:
            q = q_of.get(r["reprt_code"])
            if q is not None:
                out.append((stock, corp, r["bsns_year"], q, r["rcept_no"]))
    return out


def _collected(conn, corp: str, first_year: int) -> tuple:
    """What the collector has of one company: (receipt -> fin_fetch status, receipt -> seg_fetch status,
    (fy, q) -> {metric: value_q}, (fy, q) -> issue kinds, the receipts with a reconciled product breakdown).
    Read at once a company: a query or five for each filing before (code review/codex.md 2026-12-22 R08)."""
    def statuses(table: str) -> dict:
        return {r["rcept_no"]: r["status"] for r in conn.execute(
            f"SELECT rcept_no, status FROM {table} WHERE rcept_no IN "
            "(SELECT rcept_no FROM filing WHERE corp_code = ? AND bsns_year >= ?)", (corp, first_year))}
    vals: dict = defaultdict(dict)
    for r in conn.execute("SELECT fiscal_year, fiscal_q, metric, value_q FROM v_fin_latest WHERE corp_code = ? "
                          "AND fiscal_year >= ? AND metric IN ('revenue', 'op_income')", (corp, first_year)):
        vals[r["fiscal_year"], r["fiscal_q"]][r["metric"]] = r["value_q"]
    kinds: dict = defaultdict(set)
    for r in conn.execute("SELECT DISTINCT fiscal_year, fiscal_q, kind FROM fin_issue WHERE corp_code = ?", (corp,)):
        kinds[r["fiscal_year"], r["fiscal_q"]].add(r["kind"])
    products = {r["rcept_no"] for r in conn.execute(
        "SELECT DISTINCT rcept_no FROM segment_rev WHERE corp_code = ? AND level = 'product' AND check_status = 'ok'",
        (corp,))}
    return statuses("fin_fetch"), statuses("seg_fetch"), vals, kinds, products


def count_gaps(conn, targets: list[str], today: _dt.date | None = None, years: int | None = None,
               listing: dict | None = None) -> Gaps:
    """The causes above, counted over `targets` (stock codes). `listing` is KRX's stock listing {code: name}
    (ETFs are not in it); without it the codes with no company row are not told apart."""
    from data.dart.sync import SEGMENT_QUARTER_YEARS
    today = today or _dt.date.today()
    years = years or SEGMENT_QUARTER_YEARS
    first_year = today.year - years + 1
    gaps = {c: Gap(c) for c in CODES}
    targets = list(dict.fromkeys(str(t).zfill(6) for t in targets))
    names: dict = {}
    excluded: dict = defaultdict(list)
    corps: dict = {}                                      # corp_code -> stock code, the ones with financials
    for stock in targets:
        row = conn.execute("SELECT corp_code, corp_name, unsupported FROM company WHERE stock_code = ?",
                           (stock,)).fetchone()
        if row is None:
            if listing and listing.get(stock):
                names[stock] = listing[stock]
            kind = _not_a_company(stock, listing)
            if kind:
                excluded[kind].append(stock)
                continue
            gaps["E1"].stocks.add(stock)
            gaps["E1"].reasons[E1_NEW if listing is not None else E1_UNKNOWN] += 1
            continue
        names[stock] = row["corp_name"]
        if row["unsupported"]:
            gaps["E2"].stocks.add(stock)
            gaps["E2"].reasons[row["unsupported"]] += 1
            continue
        if conn.execute("SELECT 1 FROM fin_std WHERE corp_code = ? LIMIT 1", (row["corp_code"],)).fetchone() is None:
            gaps["E1"].stocks.add(stock)
            gaps["E1"].reasons[E1_NO_ROWS] += 1
            continue
        corps[row["corp_code"]] = stock

    filed = _latest_filings(conn, corps, first_year)
    seg_seen: set = set()
    na = 0
    by_design: list = []
    of = None                                             # the company `have` is of: `filed` goes company by company
    for stock, corp, fy, q, rcept in filed:
        if corp != of:
            of, have = corp, _collected(conn, corp, first_year)
        fin_fetch, seg_fetch, values, issues, products = have
        ff = fin_fetch.get(rcept)
        reason = None
        if rcept not in fin_fetch:
            reason = "not_read"
        elif ff in _BLANK_FETCH:
            reason = ff
        else:
            vals = values.get((fy, q))
            if not vals:
                reason = "no_rows"
            else:
                kinds = issues.get((fy, q), set())
                empty = [m for m in ("revenue", "op_income") if vals.get(m) is None]
                if "revenue" in empty and "revenue_na" in kinds:
                    empty.remove("revenue")
                    by_design.append((stock, fy, q))
                if empty:
                    cells = " · ".join({"revenue": "매출", "op_income": "영업이익"}[m] for m in empty)
                    causes = sorted(kinds.difference(_INFO_ISSUES))
                    reason = f"{cells} 빈 칸 ({', '.join(causes) if causes else '원인 기록 없음'})"
        if reason:
            _add(gaps["E3"], stock, fy, q, reason)
        if rcept in seg_fetch:
            sf = seg_fetch[rcept]
            seg_seen.add(corp)
            code = {"review": "S1", "sum_mismatch": "S2", "error": "S3"}.get(sf)
            if code == "S1":
                _add(gaps[code], stock, fy, q, S1_PRODUCT if rcept in products else S1_EMPTY)
            elif code:
                _add(gaps[code], stock, fy, q, sf)
            na += sf == "na"

    for corp, stock in corps.items():
        for r in conn.execute(
                "SELECT fiscal_year, fiscal_q, level, SUM(COALESCE(check_status, '') <> 'ok') AS not_ok, "
                "SUM(basis IS NOT NULL) AS based, SUM(axis = 'unknown') AS unknown FROM segment_rev "
                "WHERE corp_code = ? AND fiscal_year >= ? AND rcept_no = (SELECT MAX(t.rcept_no) FROM segment_rev t "
                "WHERE t.corp_code = segment_rev.corp_code AND t.fiscal_year = segment_rev.fiscal_year "
                "AND t.fiscal_q = segment_rev.fiscal_q AND t.level = segment_rev.level) "
                "GROUP BY fiscal_year, fiscal_q, level", (corp, first_year)):
            # Every row of the period reconciled (a MIN over the status text took 'ok' beside 'sum_mismatch').
            if r["level"] == "segment" and not r["not_ok"] and not r["based"]:
                _add(gaps["S4"], stock, r["fiscal_year"], r["fiscal_q"], "basis NULL")
            if r["unknown"]:
                _add(gaps["S5"], stock, r["fiscal_year"], r["fiscal_q"], f"{r['level']} level")
        _breaks(conn, corp, stock, first_year, gaps["S6"])
        if corp not in seg_seen:
            gaps["S7"].stocks.add(stock)
            gaps["S7"].reasons["대상이지만 아직 사업부 판독 전"] += 1

    # S7 outside the targets: companies whose statements are collected (the whole market) but whose
    # segments are not read, since only the targets' are (plan 5-5).
    wanted = set(targets)
    target_corps = {r[0] for r in conn.execute("SELECT corp_code, stock_code FROM company") if r[1] in wanted}
    with_fin = {r[0] for r in conn.execute("SELECT DISTINCT corp_code FROM fin_std")}
    outside = len(with_fin - target_corps)
    return Gaps(len(targets), (first_year, today.year), gaps, names, outside=outside, na=na,
                excluded=dict(excluded), by_design=by_design)


def default_targets() -> list[str]:
    """The segment targets as the collector takes them without --tickers (sync._Job.segment_targets): the
    Universe cache's KOSPI / KOSDAQ codes, then segment_targets.json's."""
    import json
    from data.dart import sync
    codes = sync.universe_priority()
    try:
        with open(sync._SEGMENT_TARGETS_FILE, encoding="utf-8") as f:
            extra = [str(c).zfill(6) for c in json.load(f).get("stocks", [])]
    except (OSError, ValueError, AttributeError):
        extra = []
    return list(dict.fromkeys(codes + extra))


def _add(gap: Gap, stock: str, fy: int, q: int, reason: str) -> None:
    gap.stocks.add(stock)
    gap.periods.append((stock, fy, q, reason))
    gap.reasons[reason] += 1


def _breaks(conn, corp: str, stock: str, first_year: int, gap: Gap) -> None:
    """S6: consecutive annual periods, both reconciled, whose segment codes are not the same set -- and why."""
    sets: dict = {}
    for r in conn.execute(
            "SELECT fiscal_year, segment_code, axis, source FROM segment_rev WHERE corp_code = ? AND fiscal_q = 4 "
            "AND level = 'segment' AND check_status = 'ok' AND fiscal_year >= ? AND segment_code NOT LIKE '\\_%' "
            "ESCAPE '\\' AND rcept_no = (SELECT MAX(t.rcept_no) FROM segment_rev t WHERE t.corp_code = segment_rev.corp_code "
            "AND t.fiscal_year = segment_rev.fiscal_year AND t.fiscal_q = 4 AND t.level = 'segment')",
            (corp, first_year - 1)):
        year = sets.setdefault(r["fiscal_year"], (set(), set(), set()))
        year[0].add(r["segment_code"])
        year[1].add(r["axis"])
        year[2].add(r["source"])
    for fy in sorted(sets):
        if fy - 1 not in sets or fy < first_year or sets[fy][0] == sets[fy - 1][0]:
            continue
        (before, axes0, src0), (after, axes1, src1) = sets[fy - 1], sets[fy]
        if axes0 != axes1:
            reason = S6_AXIS
        elif "single" in src0 | src1:
            reason = S6_SINGLE
        elif not before - after:
            reason = S6_ADDED
        elif not after - before:
            reason = S6_DROPPED
        else:
            reason = S6_RENAME if src0 == src1 else S6_SOURCE
        _add(gap, stock, fy, 4, reason)


def render_markdown(g: Gaps, today: _dt.date | None = None) -> str:
    """The report: a count per cause (stocks, periods), its reasons and five example stocks each."""
    today = today or _dt.date.today()
    lines = [f"# DART 자료 공백 진단 ({today.isoformat()})", "",
             f"대상 종목 {g.targets}개 (Universe KOSPI · KOSDAQ + segment_targets.json), "
             f"{g.window[0]} 회계연도부터 공시된 기간 (3 · 6월 결산 회사는 {g.window[1] + 1} 회계연도가 진행 중일 수 있음), "
             "기간마다 최신 접수 1건. LLM 없음. 정의: `src/data/dart/gaps.py` · `docs/dart_llm_plan.md` 2장.", "",
             "| 구분 | 내용 | 종목 수 | 기간 수 | LLM 대상 기간 |", "|---|---|---:|---:|---:|"]
    for code in CODES:
        gap = g.gaps[code]
        periods = len(gap.periods) if code not in ("E1", "E2") else "-"
        llm = llm_periods(gap) if code in LLM_TARGETS else "-"
        lines.append(f"| {code} | {TITLES[code]} | {len(gap.stocks)} | {periods} | {llm} |")
    total = sum(llm_periods(g.gaps[c]) for c in LLM_TARGETS)
    excluded = sum(len(v) for v in g.excluded.values())
    lines += ["", f"LLM이 고칠 수 있는 몫: 기간 {total}건 (S1은 부문 · 제품 모두 없는 기간, S6은 이름 변경 후보와 판독 출처 "
              "차이만).", "",
              "세지 않은 것:",
              f"- 회사 주식이 아닌 대상 {excluded}종목"
              + (" (" + ", ".join(f"{k} {len(v)}" for k, v in sorted(g.excluded.items())) + ")" if excluded else ""),
              f"- 금융업의 매출 빈 칸(설계상 해당 없음, revenue_na) {len(g.by_design)}기간 "
              f"({len({p[0] for p in g.by_design})}종목)",
              f"- 금융업 등 사업부 매출 검산 불가(na) {g.na}기간",
              f"- 대상 종목 밖 회사 {g.outside}곳 (재무만 수집, 사업부는 읽지 않음)", ""]
    for code in CODES:
        gap = g.gaps[code]
        if not gap.stocks and not gap.reasons:
            continue
        lines += [f"## {code} {TITLES[code]}", ""]
        for reason, n in sorted(gap.reasons.items(), key=lambda kv: -kv[1]):
            lines.append(f"- {reason}: {n}")
        by_stock = defaultdict(list)
        for stock, fy, q, _r in gap.periods:
            by_stock[stock].append(f"{fy} {_period(q)}")
        examples = sorted(gap.stocks, key=lambda s: -len(by_stock.get(s, [])))[:EXAMPLES]
        if examples:
            lines += ["", "예시:"]
            for s in examples:
                ps = by_stock.get(s, [])
                more = f" 외 {len(ps) - 4}" if len(ps) > 4 else ""
                lines.append(f"- {s} {g.names.get(s, '')}" + (f": {', '.join(sorted(ps)[-4:])}{more}" if ps else ""))
        lines.append("")
    if g.excluded:
        lines += ["## 회사 주식이 아닌 대상 (세지 않음)", ""]
        for kind, stocks in sorted(g.excluded.items()):
            shown = ", ".join(f"{s} {g.names.get(s, '')}".strip() for s in stocks[:EXAMPLES])
            lines.append(f"- {kind}: {len(stocks)} (예: {shown})")
        lines.append("")
    return "\n".join(lines)
