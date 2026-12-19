"""The segment_locate pilot (docs/dart_llm_plan.md 6): the LLM places, the note parser reads, the check decides.

Cases are periods the rules left as S2 (sum_mismatch), then S1 (review) with nothing in -- `gaps.count_gaps`,
`problem_cases` -- or, for the
regression run, periods the rules read from a note table and reconciled (`regression_cases`). For each:
the saved document slice (never a DART call: a period without one is skipped), the period's revenue from
dart.db, `segment_locate`'s answer (llm.db: an input answered before is not asked again) and the parser's
reading at the place it names (`segment_locate.read_answer`). Nothing is written to dart.db; the outcome is
kept in llm.db (ok / rejected) and the report is a markdown table.

The regression set: the plan's 58 sample periods were never saved as a list, so `regression_cases` takes up
to 58 rule-ok note readings spread evenly over the targets in receipt order (or the receipts of a file).
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass

from data.dart import gaps as gaps_mod
from data.dart.filings import Q_BY_REPRT, REPRT_BY_Q
from data.dart.segments.base import normalise
from data.dart.segments.slices import load_slice
from llm import store as store_mod
from llm.tasks import segment_locate as task

REGRESSION_SIZE = 58


@dataclass
class Case:
    stock: str
    corp: str
    name: str
    fiscal_year: int
    fiscal_q: int
    rcept_no: str
    rule: str                    # what the rules gave: review / sum_mismatch / ok


@dataclass
class Result:
    case: Case
    outcome: str                 # 통과 / 거부 / 형식 오류 / 오류 / 건너뜀
    detail: str = ""
    seconds: float | None = None
    prompt_tokens: int | None = None
    cached: bool = False
    table: int | None = None
    regression: str = ""         # same / changed / lost (regression cases only)


def _case(conn, stock, corp, fy, q, rule, names) -> Case | None:
    reprt = REPRT_BY_Q[q]
    row = conn.execute("SELECT MAX(rcept_no) FROM filing WHERE corp_code = ? AND bsns_year = ? AND reprt_code = ?",
                       (corp, fy, reprt)).fetchone()
    return Case(stock, corp, names.get(stock, ""), fy, q, row[0], rule) if row and row[0] else None


def _spread(periods: list) -> list:
    """Each stock's newest period first, then each one's next: a sample of many companies, not a few."""
    by_stock: dict = {}
    for p in sorted(periods, key=lambda p: (-p[1], -p[2])):
        by_stock.setdefault(p[0], []).append(p)
    rounds = max((len(v) for v in by_stock.values()), default=0)
    return [ps[i] for i in range(rounds) for _s, ps in sorted(by_stock.items()) if i < len(ps)]


def problem_cases(conn, targets: list[str], limit: int, today: _dt.date | None = None,
                  listing: dict | None = None) -> list[Case]:
    """Up to `limit` periods: S2 first (a table was read and does not add up -- the locate task's best case),
    then S1 periods with nothing in (an S1 period whose product breakdown is in is already on the tab)."""
    g = gaps_mod.count_gaps(conn, targets, today, listing=listing)
    corps = {r["stock_code"]: r["corp_code"] for r in conn.execute("SELECT stock_code, corp_code FROM company")}
    s2 = [(p, "sum_mismatch") for p in _spread(g.gaps["S2"].periods)]
    s1 = [(p, "review") for p in _spread([p for p in g.gaps["S1"].periods if p[3] == gaps_mod.S1_EMPTY])]
    out: list[Case] = []
    for (s, fy, q, _r), rule in s2 + s1:
        if len(out) >= limit:
            break
        case = _case(conn, s, corps.get(s), fy, q, rule, g.names)
        if case:
            out.append(case)
    return out


def regression_cases(conn, targets: list[str], size: int = REGRESSION_SIZE, receipts: list[str] | None = None) \
        -> list[Case]:
    """Rule-ok periods read from the segment note (source html_segment): the given receipts, else `size` of
    the targets' spread evenly in receipt order."""
    targets = [str(t).zfill(6) for t in targets]
    sql = ("SELECT c.stock_code, c.corp_code, c.corp_name, f.bsns_year, f.reprt_code, s.rcept_no FROM seg_fetch s "
           "JOIN filing f ON f.rcept_no = s.rcept_no JOIN company c ON c.corp_code = f.corp_code "
           "WHERE s.status = 'ok' AND s.source = 'html_segment'")
    rows = conn.execute(sql + " ORDER BY s.rcept_no").fetchall()
    if receipts is not None:
        wanted = set(receipts)
        rows = [r for r in rows if r["rcept_no"] in wanted]
    else:
        keep = set(targets)
        rows = [r for r in rows if r["stock_code"] in keep]
        if len(rows) > size:
            step = len(rows) / size
            rows = [rows[int(i * step)] for i in range(size)]
    return [Case(r["stock_code"], r["corp_code"], r["corp_name"], r["bsns_year"], Q_BY_REPRT[r["reprt_code"]],
                 r["rcept_no"], "ok") for r in rows if r["reprt_code"] in Q_BY_REPRT]


def _revenue(conn, case: Case):
    """(value_q, value_ytd, fs_div) of the receipt's own statements, as the collector checks against."""
    ff = conn.execute("SELECT src_rcept_no FROM fin_fetch WHERE rcept_no = ?", (case.rcept_no,)).fetchone()
    if ff is None or not ff["src_rcept_no"]:
        return None
    return conn.execute("SELECT value_q, value_ytd, fs_div FROM fin_std WHERE corp_code = ? AND fiscal_year = ? "
                        "AND fiscal_q = ? AND metric = 'revenue' AND rcept_no = ?",
                        (case.corp, case.fiscal_year, case.fiscal_q, ff["src_rcept_no"])).fetchone()


def _lost(conn, case: Case) -> str:
    """lost, or lost_region when the rules stored a regional breakdown (a company of one operating segment
    and its entity-wide region table): the task looks for operating segments only, so the model answering
    "no segment table" there is not a miss (2026-12-19 pilot)."""
    axes = {r[0] for r in conn.execute("SELECT DISTINCT axis FROM segment_rev WHERE rcept_no = ? AND level = 'segment' "
                                       "AND segment_code NOT LIKE '\\_%' ESCAPE '\\'", (case.rcept_no,))}
    return "lost_region" if axes == {"region"} else "lost"


def _same_as_stored(conn, case: Case, reading) -> str:
    """same / changed: the LLM's reading against the rules' stored segment rows of that receipt."""
    stored = {normalise(r["segment_raw"]): r["revenue"] for r in conn.execute(
        "SELECT segment_raw, revenue FROM segment_rev WHERE rcept_no = ? AND level = 'segment' "
        "AND segment_code NOT LIKE '\\_%' ESCAPE '\\'", (case.rcept_no,))}
    got = {normalise(n): v for n, v in reading.candidate.items}
    if set(stored) != set(got):
        return "changed"
    close = all(abs((got[k] or 0) - (stored[k] or 0)) <= max(1.0, abs(stored[k] or 0) * 1e-6) for k in got)
    return "same" if close else "changed"


def run_case(conn, cache_dir: str, client, store, case: Case, regression: bool = False) -> Result:
    rev = _revenue(conn, case)
    if rev is None:
        return Result(case, "건너뜀", "매출 행 없음")
    doc = load_slice(cache_dir, case.rcept_no)
    if doc is None:
        return Result(case, "건너뜀", "원문 슬라이스 없음 (DART에 다시 묻지 않음)")
    refs = task.candidate_tables(doc, rev["fs_div"] == "CFS")
    if not refs:
        return Result(case, "거부", "부문 주석에 표 없음",
                      regression=_lost(conn, case) if regression else "")
    messages = task.build_messages(refs, case.name, case.fiscal_year, case.fiscal_q, rev["value_q"], rev["value_ytd"])
    meta = {"rcept_no": case.rcept_no, "corp_code": case.corp, "fiscal_year": case.fiscal_year,
            "fiscal_q": case.fiscal_q}
    ex = store_mod.extract(store, client, task, messages, meta)
    base = {"seconds": ex.seconds, "prompt_tokens": ex.request_tokens, "cached": ex.cached}
    if ex.outcome == "invalid":
        return Result(case, "형식 오류", ex.error or "JSON 형식 오류", **base, regression=_lost(conn, case) if regression else "")
    if ex.outcome == "error" or ex.data is None:
        return Result(case, "오류", ex.error or "응답 없음", **base, regression=_lost(conn, case) if regression else "")
    reading = task.read_answer(ex.data, refs, rev["value_q"], rev["value_ytd"], case.fiscal_q)
    store.set_outcome(ex.id, "ok" if reading.status == "pass" else "rejected")
    table = ex.data.get("table")
    if reading.status != "pass":
        return Result(case, "거부", f"{reading.status}: {reading.reason}", **base, table=table,
                      regression=_lost(conn, case) if regression else "")
    items = ", ".join(n for n, _v in reading.candidate.items[:6])
    detail = f"basis {reading.basis or '미확정'}; {items}" + (" …" if len(reading.candidate.items) > 6 else "")
    return Result(case, "통과", detail, **base, table=table,
                  regression=_same_as_stored(conn, case, reading) if regression else "")


def render_markdown(results: list[Result], model: str, regression: bool, today: _dt.date | None = None) -> str:
    today = today or _dt.date.today()
    title = "회귀 (규칙 ok 건)" if regression else "S1 · S2"
    counts: dict = {}
    for r in results:
        counts[r.outcome] = counts.get(r.outcome, 0) + 1
    timed = [r.seconds for r in results if r.seconds is not None and not r.cached]
    tokens = [r.prompt_tokens for r in results if r.prompt_tokens is not None]
    lines = [f"# LLM 파일럿: segment_locate {title} ({today.isoformat()})", "",
             f"모델 `{model}`, 작업 판 {task.TASK_VERSION}, {len(results)}건. 금액은 기존 파서가 읽고 기존 검산"
             "(부문 합 + 조정 ≈ 매출, 1%)을 통과해야 통과. dart.db에는 쓰지 않음.", "",
             "| 결과 | 건수 |", "|---|---:|"]
    lines += [f"| {k} | {v} |" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
    if timed:
        lines.append(f"\n건당 시간(새 호출 {len(timed)}건): 평균 {sum(timed) / len(timed):.1f}초, 최대 {max(timed):.1f}초")
    if tokens:
        lines.append(f"입력 토큰: 평균 {sum(tokens) / len(tokens):,.0f}, 최대 {max(tokens):,}")
    if regression:
        reg: dict = {}
        for r in results:
            reg[r.regression or "-"] = reg.get(r.regression or "-", 0) + 1
        lines.append("\n회귀: " + ", ".join(f"{k} {v}" for k, v in sorted(reg.items())) +
                     " (same = 규칙의 저장 결과와 같은 부문 · 금액; lost_region = 규칙은 지역 표를 저장한 건 -- 영업부문이 "
                     "하나인 회사 등, 이 작업은 영업부문 표만 찾으므로 놓친 것이 아님)")
    lines += ["", "| 종목 | 회사 | 기간 | 규칙 | 결과 | 표 | 시간(초) | 입력 토큰 | 내용 |" + (" 회귀 |" if regression else ""),
              "|---|---|---|---|---|---:|---:|---:|---|" + ("---|" if regression else "")]
    for r in results:
        c = r.case
        secs = "캐시" if r.cached else ("" if r.seconds is None else f"{r.seconds:.1f}")
        row = (f"| {c.stock} | {c.name} | {c.fiscal_year} {gaps_mod._period(c.fiscal_q)} | {c.rule} | {r.outcome} | "
               f"{'' if r.table is None else r.table} | {secs} | {'' if r.prompt_tokens is None else r.prompt_tokens} | "
               f"{r.detail.replace('|', '/')} |")
        lines.append(row + (f" {r.regression} |" if regression else ""))
    return "\n".join(lines) + "\n"
