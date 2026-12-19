"""Why DART data is missing from the 기업 정보 tab, counted by cause (docs/dart_llm_plan.md 2).

Read-only over dart.db (the caller opens it with `readonly.open_readonly`); no LLM, no DART call. The
causes (plan 2):

- E1 no DART financials at all: a target stock without a company row (no 고유번호 for the code -- ETF,
  SPAC, preferred share, a new listing) or a company with no statement row yet.
- E2 a company whose fiscal year is not twelve months (company.unsupported).
- E3 blank cells of the results table: a filed period of the window whose statement reading is not in
  (fin_fetch no_data / awaiting_correction / error / unmapped / not asked yet) or whose revenue or
  operating income is empty.
- S1 segments "확인 필요" (seg_fetch review), S2 "합계 불일치" (sum_mismatch), S3 "읽기 실패" (error).
- S4 "기간 미확정": a period whose segment rows reconcile with no basis (check ok, basis NULL).
- S5 "분류 미확인": a period stored with axis 'unknown' (segment and product levels apart).
- S6 a break between two years: consecutive annual periods whose segment codes differ.
- S7 no segments though the financials are in: a company outside the targets, or a target not read yet.

Periods are counted in the segment window (`sync.SEGMENT_QUARTER_YEARS` fiscal years up to this one), the
newest receipt of each, for the target companies (the Universe's KOSPI / KOSDAQ stocks and
segment_targets.json) -- S7's first line is the only count outside them.
"""
from __future__ import annotations

import datetime as _dt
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


def count_gaps(conn, targets: list[str], today: _dt.date | None = None, years: int | None = None) -> Gaps:
    """The causes above, counted over `targets` (stock codes)."""
    from data.dart.sync import SEGMENT_QUARTER_YEARS
    today = today or _dt.date.today()
    years = years or SEGMENT_QUARTER_YEARS
    first_year = today.year - years + 1
    gaps = {c: Gap(c) for c in CODES}
    targets = list(dict.fromkeys(str(t).zfill(6) for t in targets))
    names: dict = {}
    corps: dict = {}                                      # corp_code -> stock code, the ones with financials
    for stock in targets:
        row = conn.execute("SELECT corp_code, corp_name, unsupported FROM company WHERE stock_code = ?",
                           (stock,)).fetchone()
        if row is None:
            gaps["E1"].stocks.add(stock)
            gaps["E1"].reasons["고유번호 없음 (ETF · 스팩 · 우선주 · 신규 상장 등)"] += 1
            continue
        names[stock] = row["corp_name"]
        if row["unsupported"]:
            gaps["E2"].stocks.add(stock)
            gaps["E2"].reasons[row["unsupported"]] += 1
            continue
        if conn.execute("SELECT 1 FROM fin_std WHERE corp_code = ? LIMIT 1", (row["corp_code"],)).fetchone() is None:
            gaps["E1"].stocks.add(stock)
            gaps["E1"].reasons["재무 행 없음 (수집 전)"] += 1
            continue
        corps[row["corp_code"]] = stock

    filed = _latest_filings(conn, corps, first_year)
    seg_seen: set = set()
    na = 0
    for stock, corp, fy, q, rcept in filed:
        ff = conn.execute("SELECT status FROM fin_fetch WHERE rcept_no = ?", (rcept,)).fetchone()
        reason = None
        if ff is None:
            reason = "not_read"
        elif ff["status"] in _BLANK_FETCH:
            reason = ff["status"]
        else:
            vals = {r["metric"]: r["value_q"] for r in conn.execute(
                "SELECT metric, value_q FROM v_fin_latest WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? "
                "AND metric IN ('revenue', 'op_income')", (corp, fy, q))}
            if not vals:
                reason = "no_rows"
            elif any(vals.get(m) is None for m in ("revenue", "op_income")):
                issue = conn.execute("SELECT kind FROM fin_issue WHERE corp_code = ? AND fiscal_year = ? "
                                     "AND fiscal_q = ? ORDER BY kind LIMIT 1", (corp, fy, q)).fetchone()
                reason = f"empty_value ({issue['kind']})" if issue else "empty_value"
        if reason:
            _add(gaps["E3"], stock, fy, q, reason)
        sf = conn.execute("SELECT status FROM seg_fetch WHERE rcept_no = ?", (rcept,)).fetchone()
        if sf is not None:
            seg_seen.add(corp)
            code = {"review": "S1", "sum_mismatch": "S2", "error": "S3"}.get(sf["status"])
            if code:
                _add(gaps[code], stock, fy, q, sf["status"])
            na += sf["status"] == "na"

    for corp, stock in corps.items():
        for r in conn.execute(
                "SELECT fiscal_year, fiscal_q, level, MIN(COALESCE(check_status, '')) AS st, "
                "SUM(basis IS NOT NULL) AS based, SUM(axis = 'unknown') AS unknown FROM segment_rev "
                "WHERE corp_code = ? AND fiscal_year >= ? AND rcept_no = (SELECT MAX(t.rcept_no) FROM segment_rev t "
                "WHERE t.corp_code = segment_rev.corp_code AND t.fiscal_year = segment_rev.fiscal_year "
                "AND t.fiscal_q = segment_rev.fiscal_q AND t.level = segment_rev.level) "
                "GROUP BY fiscal_year, fiscal_q, level", (corp, first_year)):
            if r["level"] == "segment" and r["st"] == "ok" and not r["based"]:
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
    if outside:
        gaps["S7"].reasons["대상 종목 밖 (재무만 수집)"] += outside
    return Gaps(len(targets), (first_year, today.year), gaps, names, outside=outside, na=na)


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
    """S6: consecutive annual periods, both reconciled, whose segment codes are not the same set."""
    sets: dict = {}
    for r in conn.execute(
            "SELECT fiscal_year, segment_code, axis FROM segment_rev WHERE corp_code = ? AND fiscal_q = 4 "
            "AND level = 'segment' AND check_status = 'ok' AND fiscal_year >= ? AND segment_code NOT LIKE '\\_%' "
            "ESCAPE '\\' AND rcept_no = (SELECT MAX(t.rcept_no) FROM segment_rev t WHERE t.corp_code = segment_rev.corp_code "
            "AND t.fiscal_year = segment_rev.fiscal_year AND t.fiscal_q = 4 AND t.level = 'segment')",
            (corp, first_year - 1)):
        sets.setdefault(r["fiscal_year"], (set(), r["axis"]))[0].add(r["segment_code"])
    for fy in sorted(sets):
        if fy - 1 in sets and fy >= first_year and sets[fy][0] != sets[fy - 1][0]:
            reason = "axis change" if sets[fy][1] != sets[fy - 1][1] else "segment names"
            _add(gap, stock, fy, 4, reason)


def render_markdown(g: Gaps, today: _dt.date | None = None) -> str:
    """The report: a count per cause (stocks, periods), its reasons and five example stocks each."""
    today = today or _dt.date.today()
    lines = [f"# DART 자료 공백 진단 ({today.isoformat()})", "",
             f"대상 종목 {g.targets}개 (Universe KOSPI · KOSDAQ + segment_targets.json), "
             f"기간 {g.window[0]}~{g.window[1]} 회계연도, 기간마다 최신 접수 1건. LLM 없음. "
             "정의: `src/data/dart/gaps.py` · `docs/dart_llm_plan.md` 2장.", "",
             "| 구분 | 내용 | 종목 수 | 기간 수 | LLM 대상 |", "|---|---|---:|---:|---|"]
    for code in CODES:
        gap = g.gaps[code]
        periods = len(gap.periods) if code not in ("E1", "E2") else "-"
        stocks = len(gap.stocks) + (g.outside if code == "S7" else 0)
        lines.append(f"| {code} | {TITLES[code]} | {stocks} | {periods} | {'예' if code in LLM_TARGETS else '아니오'} |")
    llm = sum(len(g.gaps[c].periods) for c in LLM_TARGETS)
    lines += ["", f"LLM이 고칠 수 있는 몫(S1 · S2 · S4 · S5 · S6): 기간 {llm}건. 금융업 등 매출 검산 불가(na) 기간 {g.na}건은 "
              "세지 않았다.", ""]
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
    return "\n".join(lines)
