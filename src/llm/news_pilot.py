"""The news pilot (docs/news_llm_plan.md 9, stage 0): titles -> candidates -> the local LLM's events ->
checks -> the final ten, with the figures of plan 9.1. Writes only to the pilot's own folder.

A person marks the real events on a sheet of *all* titles before any model answer is read; `score` then
says which of them the result misses and at which step each was first lost.
"""
from __future__ import annotations

import csv
import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from llm.store import extract
from llm.tasks import news_events as task
from services import news

FINAL_EVENTS = 10
SAME_EVENT = 0.5             # likeness of two summaries of one category to be one event
SAME_EVENT_DAYS = 7          # ... told again at most this long after
ERRORS_TO_STOP = 3           # calls without an answer in a row: the model is given up
STEPS = ("거르기", "묶기 · 접기 · 주간 상한", "모델 응답 오류", "모델 선택", "검증 탈락", "최종 10건 제한")
SHEET_FIELDS = ("사건번호", "종목코드", "종목명", "시각", "언론사", "제목", "ID")


class ModelStopped(RuntimeError):
    """The model gave no answer several times in a row."""


@dataclass
class Call:
    outcome: str                 # ok / rejected / invalid / error / split (too long: asked again in halves)
    cached: bool
    seconds: float | None
    request_tokens: int | None
    response_tokens: int | None
    error: str = ""


@dataclass
class StockResult:
    company: news.Company
    selection: news.Selection
    final: list = field(default_factory=list)         # shown, newest first
    beyond: list = field(default_factory=list)        # passed, past the final ten
    rejected: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    status: str = "complete"                          # the collection's (data.news.kis_titles.Progress)
    gaps: list = field(default_factory=list)
    unread: set = field(default_factory=set)          # title ids whose request got an unusable answer

    @property
    def failed(self) -> int:
        """Requests whose titles no answer covers."""
        return sum(c.outcome in ("invalid", "error") for c in self.calls)

    @property
    def unanswered(self) -> int:
        """Those the model never answered (down, timeout): run again, not the model's judgement."""
        return sum(c.outcome == "error" for c in self.calls)


@dataclass
class Sheet:
    """A filled evaluation sheet, by stock code."""
    events: dict = field(default_factory=dict)        # {code: {event number: ids of its titles}}
    titles: dict = field(default_factory=dict)        # {code: ids of every title on it}


@dataclass
class Asker:
    """One model over the whole sample: counts the errors in a row across stocks."""
    client: object
    store: object
    errors: int = 0

    def ask(self, groups: list, company: news.Company, result: StockResult) -> list:
        ex = extract(self.store, self.client, task, task.build_messages(groups, company.name))
        call = Call(ex.outcome, ex.cached, ex.seconds, ex.request_tokens, ex.response_tokens, ex.error)
        result.calls.append(call)
        if ex.outcome == "error" and ex.request_tokens is not None and len(groups) > 1:
            call.outcome = "split"
            half = len(groups) // 2                   # did not fit the context: two shorter inputs
            return self.ask(groups[:half], company, result) + self.ask(groups[half:], company, result)
        if ex.outcome == "error":
            self.errors += 1
            if self.errors >= ERRORS_TO_STOP:
                raise ModelStopped(ex.error)
            return []
        self.errors = 0
        if ex.data is None:
            result.unread.update(i for g in groups for i in g.ids)
            return []
        answer = task.read_answer(ex.data, groups)
        call.outcome = "rejected" if answer.rejected and not answer.events else "ok"
        self.store.set_outcome(ex.id, call.outcome)
        result.rejected += answer.rejected
        return answer.events


_PARTY = re.compile(r"(\S{2,}?)(?:와의|과의|와|과|에게|으로부터|로부터)(?=\s)")


def _one_event(a, b) -> bool:
    """Whether two events worded alike may be one: they do not name different counterparties, and
    share evidence or were told within SAME_EVENT_DAYS."""
    pa, pb = set(_PARTY.findall(a.summary)), set(_PARTY.findall(b.summary))
    if pa and pb and not pa & pb:
        return False
    if a.ids & b.ids:
        return True
    gap = max(a.first, b.first) - min(max(g.latest for g in e.groups) for e in (a, b))
    return gap <= timedelta(days=SAME_EVENT_DAYS)


def merge_events(events: list) -> list:
    """Events of one category worded alike and in the same state (signed / cancelled) as one, with the
    evidence of both: a month's end or a split batch may report one event twice. In doubt they stay
    two: a repeated line is seen, a swallowed event is not."""
    out: list = []
    for e in sorted(events, key=lambda e: (e.first, e.summary)):
        state, grams = news.shape(e.summary)
        for i, (kept, kept_state, kept_grams) in enumerate(out):
            if kept.category == e.category and kept.status == e.status and kept_state == state \
                    and task.numbers(kept.summary) == task.numbers(e.summary) \
                    and news.alike(kept_grams, grams) >= SAME_EVENT and _one_event(kept, e):
                groups = kept.groups + [g for g in e.groups if g not in kept.groups]
                merged = task.Event(kept.category, kept.summary, kept.status, max(kept.importance, e.importance),
                                    sorted(groups, key=lambda g: g.first))
                out[i] = (merged, kept_state, kept_grams)
                break
        else:
            out.append((e, state, grams))
    return [e for e, _, _ in out]


def run_stock(asker: Asker, company: news.Company, titles: list, num_ctx: int) -> StockResult:
    result = StockResult(company, news.select(titles, company))
    events: list = []
    for batch in task.batches(result.selection.groups, company.name, num_ctx):
        events += asker.ask(batch, company, result)
    ranked = sorted(merge_events(events), key=lambda e: (-e.importance, -len(e.outlets), -e.first.timestamp(), e.summary))
    result.final = sorted(ranked[:FINAL_EVENTS], key=lambda e: e.first, reverse=True)
    result.beyond = ranked[FINAL_EVENTS:]
    return result


# ---- the evaluation sheet --------------------------------------------------------------------

def _cell(text: str) -> str:
    """A title as a spreadsheet cell: never read as a formula."""
    return "'" + text if text[:1] in "=+-@\t" else text


def write_sheet(path: str, stocks: list) -> int:
    """Every title of `stocks` ((Company, titles) pairs), unfiltered, with an empty 사건번호 to fill in."""
    n = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(SHEET_FIELDS)
        for company, titles in stocks:
            for t in titles:
                # The id is long digits: with its prefix a spreadsheet keeps it as text.
                out.writerow(["", "A" + company.code, company.name, t.at.strftime("%Y-%m-%d %H:%M"), _cell(t.outlet),
                              _cell(t.title), "id:" + t.id])
                n += 1
    return n


def _read_rows(path: str) -> list:
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except UnicodeDecodeError:                        # Excel on a Korean Windows saves CSV as cp949
        with open(path, encoding="cp949", newline="") as f:
            return list(csv.DictReader(f))


def read_sheet(path: str) -> Sheet:
    """A filled sheet. ValueError when it is not one."""
    out = Sheet()
    rows = _read_rows(path)
    if rows and not {"사건번호", "종목코드", "ID"} <= set(rows[0]):
        raise ValueError(f"not an evaluation sheet: {path}")
    for row in rows:
        code, rid = (row["종목코드"] or "").removeprefix("A"), (row["ID"] or "").removeprefix("id:")
        out.titles.setdefault(code, set()).add(rid)
        events = out.events.setdefault(code, {})
        for number in _numbers_of(row["사건번호"] or ""):
            events.setdefault(number, set()).add(rid)
    return out


def _numbers_of(text: str) -> list:
    """The event numbers of a cell: "1", "1, 2"."""
    return [p for p in text.replace(",", " ").split() if p]


def lost_at(ids: set, result: StockResult) -> str:
    """The step that first lost the marked event of these titles; "" when the final list has it."""
    if any(ids & e.ids for e in result.final):
        return ""
    if ids <= set(result.selection.dropped):
        return STEPS[0]
    if not any(ids & g.ids for g in result.selection.groups):
        return STEPS[1]
    if any(ids & e.ids for e in result.beyond):
        return STEPS[5]
    if any(ids & e.ids for e in result.rejected):
        return STEPS[4]
    return STEPS[2] if ids & result.unread else STEPS[3]


# ---- the report ------------------------------------------------------------------------------

def _percentile(values: list, share: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * share) - 1)]


def _md(text: str) -> str:
    """Text of outside as plain Markdown table text."""
    for ch in "\\`*_[]<>|":
        text = text.replace(ch, "\\" + ch)
    return " ".join(text.split())


def render_markdown(results: list, model: str, period: str, peak_bytes: int = 0, marked: Sheet | None = None) -> str:
    calls = [c for r in results for c in r.calls]
    outcomes = Counter(c.outcome for c in calls)
    seconds = [c.seconds for c in calls if c.seconds is not None and c.outcome not in ("error", "split")]
    lines = [f"# 뉴스 정리 파일럿 — {model}", "", f"기간 {period} · 종목 {len(results)}개 · 작업 버전 {task.TASK_VERSION}", "",
             "| 항목 | 값 |", "|---|---|",
             f"| 요청 | {len(calls)} (저장된 답 {sum(c.cached for c in calls)}) |",
             "| 결과 | " + " · ".join(f"{k} {outcomes[k]}" for k in ("ok", "rejected", "invalid", "error", "split")) + " |",
             f"| 입력 / 출력 토큰 | {sum(c.request_tokens or 0 for c in calls):,} / "
             f"{sum(c.response_tokens or 0 for c in calls):,} |"]
    if seconds:
        lines.append(f"| 처리 시간 | 중앙값 {statistics.median(seconds):.1f}초 · 95백분위 {_percentile(seconds, 0.95):.1f}초 |")
    lines.append(f"| 최대 메모리 | {f'{peak_bytes / 1e9:.1f} GB' if peak_bytes else '모름'} |")
    reasons = Counter(e.reason.split(":")[0] for r in results for e in r.rejected)
    lines.append("| 검증 탈락 | " + (" · ".join(f"{k} {v}" for k, v in reasons.most_common()) or "0") + " |")

    lines += ["", "## 종목별", "", "| 종목 | 제목 | 거른 뒤 | 후보 묶음(공시) | 상한으로 뺀 묶음 | 사건 | 탈락 | 수집 |",
              "|---|---:|---:|---:|---:|---:|---:|---|"]
    for r in results:
        s = r.selection
        state = {"complete": "완료", "provider_end": "제공처 끝", "partial": "일부"}.get(r.status, r.status)
        lines.append(f"| {_md(r.company.name)} | {s.total} | {s.total - len(s.dropped)} | {len(s.groups)} "
                     f"({sum(g.disclosure for g in s.groups)}) | {len(s.cut)} | {len(r.final)} | {len(r.rejected)} "
                     f"| {state}{f' · 공백 {len(r.gaps)}초' if r.gaps else ''} |")
    drops = sum((r.selection.drop_counts() for r in results), Counter())
    lines += ["", "거른 이유: " + (" · ".join(f"{k} {v}" for k, v in drops.most_common()) or "없음")]

    if marked is not None:
        lines += _score_lines(results, marked)

    lines += ["", "## 정리 결과", "", "사람이 확인할 것: 근거 제목에 없는 사실 · 수치 · 확정 표현, 다른 회사의 기사."]
    for r in results:
        lines += ["", f"### {_md(r.company.name)} ({r.company.code})", ""]
        if r.failed:
            lines += [f"요청 {r.failed}건 실패: 이 종목의 결과는 일부입니다.", ""]
        if not r.final:
            lines.append("선정된 사건 없음" if not r.failed else "결과 없음")
        for e in r.final:
            lines.append(f"- **{e.first:%m.%d} {e.category}** {_md(e.summary)} ({e.status}, 중요도 {e.importance}, "
                         f"언론사 {len(e.outlets)})")
            lines += [f"  - {t.at:%m.%d %H:%M} {_md(t.outlet)}: {_md(t.title)}" for g in e.groups for t in g.shown]
        if r.rejected:
            lines += ["", "검증 탈락:"]
            lines += [f"- {_md(e.summary)} — {_md(e.reason)}" for e in r.rejected]
    return "\n".join(lines) + "\n"


def _not_scorable(r: StockResult, marked: Sheet) -> str:
    """Why the share of missed events would be wrong for this stock ("" when it would not)."""
    if r.unanswered:
        return f"모델이 답하지 않은 요청 {r.unanswered}건"
    ids_here = set(r.selection.dropped) | {i for g in r.selection.groups + r.selection.cut + r.selection.folded for i in g.ids}
    on_sheet = marked.titles.get(r.company.code, set())
    if ids_here != on_sheet:
        return f"평가표와 표본이 다름(평가표에만 {len(on_sheet - ids_here)}건, 표본에만 {len(ids_here - on_sheet)}건)"
    return ""


def _score_lines(results: list, marked: Sheet) -> list:
    lost: Counter = Counter()
    total = 0
    rows, misses, held = [], [], []
    for r in results:
        why = _not_scorable(r, marked)
        if why:
            held.append(f"- {_md(r.company.name)}: {why}")
            continue
        events = marked.events.get(r.company.code, {})
        if not events:
            continue
        steps = {n: lost_at(ids, r) for n, ids in events.items()}
        missed = {n: s for n, s in steps.items() if s}
        total += len(events)
        lost.update(missed.values())
        rows.append(f"| {_md(r.company.name)} | {len(events)} | {len(missed)} |")
        misses += [f"- {_md(r.company.name)} 사건 {_md(n)}: {s}" for n, s in missed.items()]
    head = ["", "## 주요 사건 누락률", ""]
    if held:
        return head + ["**평가 보류**: 표본이 온전하지 않은 종목이 있어 누락률을 내지 않습니다.", "", *held]
    if not total:
        return head + ["평가 불가: 이 기간에 표시한 사건이 없습니다."]
    n = sum(lost.values())
    return head + [f"**{n} / {total} = {100 * n / total:.1f}%** (기준 10% 이하)", "",
                   "처음 빠진 단계: " + (" · ".join(f"{s} {lost[s]}" for s in STEPS if lost[s]) or "없음"), "",
                   "| 종목 | 표시한 사건 | 누락 |", "|---|---:|---:|", *rows, "", *misses]
