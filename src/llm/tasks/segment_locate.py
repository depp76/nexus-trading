"""segment_locate (docs/dart_llm_plan.md 5, S1 / S2): where a report's revenue by operating segment is.

Input: the tables of the segment note in the saved document slice (cache/dart/seg_doc, `segments.load_slice`)
-- each one's number, the captions and the paragraph before it, its column labels and its row names, with
every amount cell left out -- and the period's revenue. Answer (SCHEMA): the table, whether the segments are
its rows or its columns, the segment names and the adjustment names as written, the line holding the
revenue, the unit and the period (current / prior, 3 months / cumulative).

The answer places; the amounts are read by the note parser (`segments.table_candidates`) from that table at
those names, and the reading is kept only when it passes the parser's own check (segments plus adjustments
within 1 % of the period's revenue, `Candidate.check`) -- `read_answer`. Nothing here writes to dart.db.
"""
from __future__ import annotations

import html as _html
import json
import re
from dataclasses import dataclass

from data.dart import documents as docs
from data.dart.segments import tables
from data.dart.segments.base import normalise
from data.dart.segments.candidates import Candidate

TASK = "segment_locate"
TASK_VERSION = 1

MAX_TABLES = 30          # tables offered at most (the note runs on into the next notes)
MAX_ROWS = 50            # row names a table at most
MAX_COLUMNS = 30
CONTEXT_CHARS = 240      # the text before a table

UNIT_FACTORS = {"won": 1.0, "thousand": 1e3, "million": 1e6, "hundred_million": 1e8}

SCHEMA = {
    "type": "object",
    "properties": {
        "table": {"type": "integer", "minimum": -1},
        "segments_are": {"type": "string", "enum": ["rows", "columns"]},
        "segment_names": {"type": "array", "items": {"type": "string"}, "maxItems": 40},
        "adjustment_names": {"type": "array", "items": {"type": "string"}, "maxItems": 20},
        "amount_line": {"type": "string"},
        "unit": {"type": "string", "enum": ["won", "thousand", "million", "hundred_million", "unknown"]},
        "when": {"type": "string", "enum": ["cur", "prev", "unknown"]},
        "span": {"type": "string", "enum": ["q", "ytd", "unknown"]},
    },
    "required": ["table", "segments_are", "segment_names", "adjustment_names", "amount_line", "unit", "when",
                 "span"],
    "additionalProperties": False,
}

_SYSTEM = """You read the notes of Korean DART periodic reports (분기보고서 / 반기보고서 / 사업보고서).
You are given the tables found near a report's operating segment note (영업부문 / 부문별 정보), WITHOUT their
amounts: each table's number, the text before it, its column labels and its row names.

Find the ONE table that discloses revenue by operating segment for the report's own period, and answer:
- table: its number; -1 when no table discloses revenue by operating segment.
- segments_are: "rows" when the segments are the table's rows, "columns" when they are its columns.
- segment_names: every operating segment of that table, copied EXACTLY as written in its rows or columns.
  Not totals (합계, 계, 총계, 연결), not the adjustment lines.
- adjustment_names: the lines between the segments' sum and consolidated revenue (내부거래 제거,
  연결조정, 부문간 제거, ...), copied exactly; [] when there are none.
- amount_line: the column label (segments as rows) or the row name (segments as columns) holding the
  revenue to read (매출액, 외부고객으로부터의 수익, 순매출액, ...), copied exactly.
- unit: the unit of the table's amounts from its 단위 note: won (원), thousand (천원), million (백만원),
  hundred_million (억원), or unknown.
- when: "cur" for the report's own period, "prev" for a prior period; span: "q" for a 3-month amount,
  "ytd" for a cumulative one (누적, 6개월, 9개월, a full year), "unknown" when the table does not say.

Never invent a name; never answer an amount. Answer with JSON only."""


@dataclass
class TableRef:
    """One table offered to the model: `public` is what the model sees; `html` and `unit` stay here."""
    no: int
    html: str
    unit: float
    public: dict


_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_NUMBERISH = re.compile(r"^[\s\d.,%()△▲\-+]*$")
_UNIT = re.compile(r"단위\s*[:：]?\s*([^)\]\n]{1,15})")


def _plain(fragment: str) -> str:
    return _WS.sub(" ", _html.unescape(docs.LINE_BREAK.sub(" ", _TAGS.sub(" ", fragment)))).strip()


def _label(cell: str) -> str:
    """A cell's text as a label, "" for an amount or a number-only cell (the model never sees amounts)."""
    if docs._amount(cell) is not None:
        return ""
    text = _plain(cell)
    return "" if _NUMBERISH.match(text) else text


def candidate_tables(doc: str, consolidated: bool) -> list[TableRef]:
    """The tables of the segment note's places (`segments.segment_regions`), in document order, each once."""
    out: list[TableRef] = []
    seen: set[str] = set()
    for region in tables.segment_regions(doc, consolidated):
        for tm, context in tables._data_tables(region):
            table = tm.group(0)
            if table in seen:
                continue
            seen.add(table)
            grid = docs._grid(table)
            header, body = tables._header_split(grid)
            ncols = max((b for row in grid for _a, b, _x in row), default=0) + 1
            columns: list[str] = []
            for c in range(ncols):
                path = [_label(x) for row in header for a, b, x in row if a <= c <= b]
                path = [p for i, p in enumerate(path) if p and (i == 0 or p != path[i - 1])]
                if path:
                    columns.append(" > ".join(path))
            columns = list(dict.fromkeys(columns))
            rows = [" > ".join(labels) for labels in
                    ([_label(x) for _a, _b, x in row if _label(x)] for row in body) if labels]
            # The text since the table before (never that table's cells: no amount reaches the model).
            prev_end = max(region.rfind("</TABLE>", 0, tm.start()), region.rfind("</table>", 0, tm.start()))
            start = max(0, tm.start() - 1500, prev_end + len("</TABLE>") if prev_end >= 0 else 0)
            before = _plain(region[start:tm.start()])[-CONTEXT_CHARS:]
            units = _UNIT.findall(before + " " + " ".join(_plain(x) for row in header for _a, _b, x in row))
            public = {"no": len(out), "before": before, "captions": list(context),
                      "unit_note": units[-1].strip() if units else "",
                      "columns": columns[:MAX_COLUMNS], "rows": rows[:MAX_ROWS]}
            if len(rows) > MAX_ROWS:
                public["rows_left_out"] = len(rows) - MAX_ROWS
            out.append(TableRef(len(out), table, tables._unit_before(region, tm.start()), public))
            if len(out) >= MAX_TABLES:
                return out
    return out


def _amount_text(value) -> str:
    return "unknown" if not value else f"{value / 1e8:,.0f} 억원"


def build_messages(refs: list[TableRef], company: str, fiscal_year: int, fiscal_q: int,
                   revenue_q=None, revenue_ytd=None) -> list[dict]:
    """The chat messages for one report. The period's revenue is given as context only: the model sees no
    table amount to compare it with."""
    period = {1: "1분기", 2: "반기", 3: "3분기", 4: "연간"}.get(fiscal_q, str(fiscal_q))
    payload = {"company": company, "report": f"{fiscal_year} {period}",
               "revenue_of_the_period": {"3_months": _amount_text(revenue_q), "cumulative": _amount_text(revenue_ytd)},
               "tables": [r.public for r in refs]}
    return [{"role": "system", "content": _SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


@dataclass
class Reading:
    status: str                      # pass / fail / no_table / bad_answer
    reason: str = ""
    candidate: Candidate | None = None
    basis: str | None = None
    residual: float = 0.0
    matched: int = 0                 # the parser's readings of the table that hold every named line


def _key(name: str) -> str:
    return normalise(_plain(name))


def _keys(name: str) -> set[str]:
    """The ways a model's name may meet a parser's item: the whole label, and each part of a path."""
    parts = [p for p in name.split(" > ") if p.strip()]
    return {_key(name)} | {_key(p) for p in parts}


def _find(pool: dict, name: str):
    for k in _keys(name):
        if k in pool:
            return pool[k]
    return None


def read_answer(answer: dict, refs: list[TableRef], revenue_q, revenue_ytd, fiscal_q: int) -> Reading:
    """The amounts at the place `answer` names, read by the note parser and checked against revenue."""
    t = answer.get("table", -1)
    if t == -1:
        return Reading("no_table", "the model found no segment revenue table")
    if not 0 <= t < len(refs):
        return Reading("bad_answer", f"no table {t}")
    seg_names, adj_names = list(answer.get("segment_names") or []), list(answer.get("adjustment_names") or [])
    if len(seg_names) < 2:
        return Reading("bad_answer", "fewer than two segments named")
    ref = refs[t]
    when = None if answer.get("when") == "unknown" else answer.get("when")
    span = None if answer.get("span") == "unknown" else answer.get("span")
    unit = UNIT_FACTORS.get(answer.get("unit"), ref.unit)
    rows = answer.get("segments_are") == "rows"
    line = _key(answer.get("amount_line") or "")
    found: list[Candidate] = []
    for c in tables.table_candidates(ref.html, unit, True, (when, span)):
        if c.label.startswith("row ") == rows:
            continue                             # "col X" readings list the rows, "row X" ones the columns
        if (when and c.when not in (None, when)) or (span and c.span not in (None, span)):
            continue
        pool = {_key(n): (n, v) for n, v in [*c.items, *c.adjust]}
        items = [_find(pool, n) for n in seg_names]
        adjust = [_find(pool, n) for n in adj_names]
        if any(x is None for x in items + adjust):
            continue
        reading = Candidate("html_segment", items, adjust, c.total, label=f"llm {c.label}",
                            ops={n: c.ops[n] for n, _v in items if n in c.ops}, when=c.when or when,
                            span=c.span or span)
        found.append((line and line in _key(c.label.split(" ", 1)[-1]), reading))
    if not found:
        return Reading("fail", "the named lines are not all in one reading of the table")
    # The model's amount line first, then the parser's order.
    found.sort(key=lambda x: not x[0])
    for _on_line, reading in found:
        hit = reading.check(revenue_q, revenue_ytd, fiscal_q)
        if hit is not None:
            return Reading("pass", "", reading, hit[0], hit[1], len(found))
    seg, total = found[0][1].sums()
    return Reading("fail", f"does not reconcile: segments {seg / 1e8:,.0f} + adjustments = {total / 1e8:,.0f} 억원 "
                           f"vs revenue {_amount_text(revenue_q)} / {_amount_text(revenue_ytd)}",
                   found[0][1], matched=len(found))
