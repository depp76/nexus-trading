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
from data.dart.segments.base import _ADJ as _ADJ_WORDS
from data.dart.segments.base import is_total, normalise
from data.dart.segments.candidates import Candidate, is_segment_reading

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
    """One table offered to the model: `public` is what the model sees; the rest stays here. `kind`, `caption`
    and `by_region` are what the text before the table says, as the note reader takes it (`tables`):
    customer / order / cost / product / revenue, its (when, span) and whether it is captioned by region."""
    no: int
    html: str
    unit: float
    public: dict
    kind: str | None = None
    caption: tuple = (None, None)
    by_region: bool = False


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
            ctx = list(context)
            by_region = any(tables._CTX_REGION.search(t.replace(" ", "")) for t in ctx[-1:])
            out.append(TableRef(len(out), table, tables._unit_before(region, tm.start()), public,
                                tables._context_kind(ctx), tables._context_period(ctx), by_region))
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


_AMBIGUOUS = object()


def _find(pool: dict, name: str):
    """The one item of `pool` (key -> list of (name, value)) the model's name meets; None when none does,
    _AMBIGUOUS when it meets two (two rows of one name, or a path whose parts name different rows)."""
    found = []
    for k in _keys(name):
        for item in pool.get(k, ()):
            if item not in found:
                found.append(item)
    if len(found) > 1:
        return _AMBIGUOUS
    return found[0] if found else None


def _line_matches(label: str, line: str, last: str) -> bool:
    """Whether a parser reading's label ("row 순매출액", "col 당분기 매출액") is at the model's amount line."""
    tokens = label.split(" ")[1:]
    keys = {normalise(t) for t in tokens} | {normalise("".join(tokens))}
    return bool(line or last) and (line in keys or last in keys)


# The net revenue line: the rules' external-sales words (`base._EXTERNAL`) and the net operating revenue an agency
# shows (제일기획 "순영업수익" beside "총영업수익").
_NET = re.compile(r"(외부|순매출|순영업수익|순수익)")
# A revenue line the net one may stand in for ("총매출액", "수익(매출액)", "총부문수익"); never 내부매출 or a profit line.
_GROSS = re.compile(r"(매출|수익)")


def _group(ref: TableRef, name: str) -> bool:
    """Whether the model's name is a heading over two or more of the table's columns or rows -- "부문간 제거한
    금액" above one elimination column per segment (한솔케미칼, 2026-12-19 pilot) -- not a line of its own."""
    key = _key(name)
    paths = [*ref.public["columns"], *ref.public["rows"]]
    return sum(1 for p in paths if key in {_key(x) for x in p.split(" > ")[:-1]}) >= 2


def _readings(ref: TableRef, unit: float, rows: bool, seg_names: list, adj_names: list, line: str,
              last: str) -> list:
    """The parser's readings of the table at the model's amount line that hold every named segment once.
    Periods are the table's own (its caption and column marks, never the model's guess); a prior period's
    reading never counts. An adjustment the reading does not hold is left out -- the check still has to
    pass exactly."""
    out = []
    for c in tables.table_candidates(ref.html, unit, True, ref.caption, ref.by_region):
        if c.label.startswith("row ") == rows:
            continue                             # "col X" readings list the rows, "row X" ones the columns
        if c.when == "prev" or not _line_matches(c.label, line, last):
            continue
        # Roles kept: a segment is one of the reading's items, never a row it reads as an adjustment.
        segs: dict = {}
        pool: dict = {}
        for item in c.items:
            segs.setdefault(_key(item[0]), []).append(item)
        for item in [*c.items, *c.adjust]:
            pool.setdefault(_key(item[0]), []).append(item)
        items = [_find(segs, n) for n in seg_names]
        if any(_find(pool, n) is _AMBIGUOUS for n in seg_names):
            continue
        adjust = [_find(pool, n) for n in adj_names]
        if any(x is None or x is _AMBIGUOUS for x in items) or any(x is _AMBIGUOUS for x in adjust):
            continue
        if any(x is None and _group(ref, n) for x, n in zip(adjust, adj_names)):
            # A heading named for its elimination lines: the reading's own adjustments under it are taken.
            adjust = [x for x in adjust if x is not None]
            adjust += [x for x in c.adjust if x not in adjust and _ADJ_WORDS.search(x[0].replace(" ", ""))]
        adjust = [x for x in adjust if x is not None]
        if not _distinct(items + adjust):
            continue
        out.append(Candidate("html_segment", items, adjust, c.total, label=f"llm {c.label}",
                             ops={n: c.ops[n] for n, _v in items if n in c.ops}, when=c.when, span=c.span,
                             hint=c.hint))
    return out


def _distinct(lines: list) -> bool:
    """No line of the table taken twice (as two segments, or as a segment and an adjustment)."""
    seen = [id(x) for x in lines]
    return len(seen) == len(set(seen))


# A prior-period column label: the word alone ("전기", "전분기 누적", "(전기말)"), never inside a name -- "충전기부문",
# "전기차" are segments.
_PRIOR = re.compile(r"(^|[\s(\[])(전기말?|전분기|전반기|전년(도|동기)?|prior|previous)([\s)\]]|$)", re.I)


def _covering(row, col):
    for a, b, cell in row:
        if a <= col <= b:
            return cell
    return None


def _label_hits(grid, name: str) -> list:
    """The distinct places (row index, a, b) of the label cells (no amount) the model's name meets."""
    keys = _keys(name)
    out = []
    for i, row in enumerate(grid):
        for a, b, cell in row:
            if docs._amount(cell) is None and _key(cell) in keys and (i, a, b) not in out:
                out.append((i, a, b))
    return out


def _cell_readings(ref: TableRef, unit: float, rows: bool, seg_names: list, adj_names: list, last: str) -> list:
    """Readings taken from the table's cells at the place the model names, for tables whose layout the note
    parser splits otherwise (a caption row inside the table, a "-" row taken for the header, sub-columns
    per period): the amount line's row (segments as columns) or column (segments as rows) crossed with each
    named line. Each name must meet one label cell, and no two names the same; a column under a prior-period
    label, or a table captioned as a prior period, is never read. Numbers still come from the cells."""
    if not last or ref.caption[0] == "prev":
        return []
    grid = docs._grid(ref.html)
    places = {}
    for n in seg_names + adj_names:
        hits = _label_hits(grid, n)
        if len(hits) > 1:
            return []                            # ambiguous: two cells of that name
        if hits:
            places[n] = hits[0]
    if any(n not in places for n in seg_names) or len(set(places.values())) < len(places):
        return []
    out = []
    if not rows:
        width = max(b - a for _i, a, b in places.values()) + 1
        for r, row in enumerate(grid):
            if not any(docs._amount(c) is None and _key(c) == last for _a, _b, c in row):
                continue
            for k in range(width):
                vals = {}
                for n, (_i, a, b) in places.items():
                    col = a + min(k, b - a)
                    if any(_PRIOR.search(_plain(_covering(grid[h], col) or "")) for h in range(r)):
                        break
                    cell = _covering(row, col)
                    v = docs._amount(cell) if cell is not None else None
                    vals[n] = None if v is None else v * unit
                else:
                    out.append(Candidate("html_segment", [(n, vals[n]) for n in seg_names],
                                         [(n, vals[n]) for n in adj_names if vals.get(n) is not None], None,
                                         label=f"llm cells row {r} +{k}", hint="region" if ref.by_region else None))
    else:
        top = min(places[n][0] for n in seg_names)
        ncols = max((b for row in grid for _a, b, _x in row), default=0) + 1
        for col in range(ncols):
            path = [_plain(_covering(grid[h], col) or "") for h in range(top)]
            if not any(_key(p) == last for p in path) or any(_PRIOR.search(p) for p in path):
                continue
            vals = {}
            for n, (r, _a, _b) in places.items():
                cell = _covering(grid[r], col)
                v = docs._amount(cell) if cell is not None else None
                vals[n] = None if v is None else v * unit
            out.append(Candidate("html_segment", [(n, vals[n]) for n in seg_names],
                                 [(n, vals[n]) for n in adj_names if vals.get(n) is not None], None,
                                 label=f"llm cells col {col}", hint="region" if ref.by_region else None))
    return out


def _acceptable(reading: Candidate) -> str:
    """Why a reconciling reading may still not stand as the company's segments ("" when it may): the rules'
    own test (`is_segment_reading`: never kinds of sale; regions only from the segment note) and never a list
    of customers -- adding up to the revenue says nothing about what a table lists (review 2026-12-19)."""
    if reading.customers():
        return "customers"
    if not is_segment_reading(reading):
        return f"not segments ({reading.axis()})"
    return ""


def _net_of(ref: TableRef, units: list, rows: bool, seg_names: list, gross: Candidate, basis, revenue_q,
            revenue_ytd, fiscal_q):
    """(reading, hit) of the same segments on the table's external-revenue line ("순매출액", "외부고객으로부터의
    수익") that adds up to the revenue on its own, at `basis` (any when None) -- the net line beside the gross
    one the model named, as the rules take it (`segments.candidates._net_reading`) -- else None. Only a line so
    labelled: another line that happens to add up is not the model's place."""
    for u in units:
        for c in tables.table_candidates(ref.html, u, True, ref.caption, ref.by_region):
            if c.label.startswith("row ") == rows or c.when == "prev" or c.label == gross.label[4:] \
                    or not _NET.search(c.label.replace(" ", "")):
                continue
            segs: dict = {}
            for item in c.items:
                segs.setdefault(_key(item[0]), []).append(item)
            items = [_find(segs, n) for n in seg_names]
            if any(x is None or x is _AMBIGUOUS for x in items) or not _distinct(items):
                continue
            net = Candidate("html_segment", items, (), c.total, label=f"llm {c.label} (net)", when=c.when,
                            span=c.span, hint=c.hint)
            hit = net.check(revenue_q, revenue_ytd, fiscal_q)
            if hit is not None and not hit[1] and (basis is None or hit[0] == basis) and not _acceptable(net):
                return net, hit
    return None


def read_answer(answer: dict, refs: list[TableRef], revenue_q, revenue_ytd, fiscal_q: int) -> Reading:
    """The amounts at the place `answer` names, read by code and checked against revenue.

    Binding: the model's table, orientation, segment names and amount line. Its unit is tried first, then the
    parser's; its period is never used (the table's caption and column marks are -- the model follows a label,
    "당분기" over a cumulative amount). A pass is the segments plus the named adjustments within 1 % of the
    revenue themselves (never a residual against the table's total), each named line met once and only once,
    and a reading that may stand as operating segments (`_acceptable`)."""
    t = answer.get("table", -1)
    if t == -1:
        return Reading("no_table", "the model found no segment revenue table")
    if not 0 <= t < len(refs):
        return Reading("bad_answer", f"no table {t}")
    seg_names, adj_names = list(answer.get("segment_names") or []), list(answer.get("adjustment_names") or [])
    if len(seg_names) < 2:
        return Reading("bad_answer", "fewer than two segments named")
    if any(_ADJ_WORDS.search(_plain(n).replace(" ", "")) or is_total(n) for n in seg_names):
        return Reading("bad_answer", "an adjustment or a total is named as a segment")
    keys = [_key(n) for n in seg_names + adj_names]
    if len(set(keys)) < len(keys):
        return Reading("bad_answer", "a line is named twice (as two segments, or as a segment and an adjustment)")
    ref = refs[t]
    if ref.kind in ("order", "cost"):
        # Order books and costs are no revenue breakdown. A "customer" caption is not refused: the segment
        # note's opening sentence names the main customers (NHN, 아이티센엔텍, 2026-12-19 pilot); a list of
        # customers is told by its own names (`_acceptable`).
        return Reading("fail", f"the table is captioned as {ref.kind}s, not segments")
    unit = UNIT_FACTORS.get(answer.get("unit"), ref.unit)
    rows = answer.get("segments_are") == "rows"
    amount_line = answer.get("amount_line") or ""
    line, last = _key(amount_line), _key(amount_line.split(" > ")[-1])
    units = list(dict.fromkeys([unit, ref.unit]))
    attempts = [_readings(ref, u, rows, seg_names, adj_names, line, last) for u in units]
    attempts += [_cell_readings(ref, u, rows, seg_names, adj_names, last) for u in units]
    first = next((r for found in attempts for r in found), None)
    count = max((len(found) for found in attempts), default=0)
    passed, refused = [], ""
    for t_i, found in enumerate(attempts):
        for i, reading in enumerate(found):
            hit = reading.check(revenue_q, revenue_ytd, fiscal_q)
            if hit is None or hit[1]:
                continue                         # no residual: the named lines themselves add up
            why = _acceptable(reading)
            if why:
                refused = refused or why
                continue
            passed.append(((len(reading.adjust), t_i, i), reading, hit))
    if passed:
        # The net reading (external revenue, no adjustment) over the gross one with eliminations, as the rules
        # choose (`segments.decide`): gross amounts are not each segment's revenue. Then the model's own unit,
        # then the parser's order.
        _rank, reading, hit = min(passed, key=lambda x: x[0])
        if reading.adjust:
            net = _net_of(ref, units, rows, seg_names, reading, hit[0], revenue_q, revenue_ytd, fiscal_q)
            if net is not None:
                reading, hit = net
        return Reading("pass", "", reading, hit[0], hit[1], count)
    if refused:
        return Reading("fail", f"reconciles, but {refused}", matched=count)
    if first is None:
        return Reading("fail", "the named lines are not all met, once each, at the amount line")
    if _GROSS.search(last) and not _NET.search(last) and "내부" not in last:
        # The gross line named without its eliminations (기아, 휴림로봇): the same segments' net line, alone.
        net = _net_of(ref, units, rows, seg_names, first, None, revenue_q, revenue_ytd, fiscal_q)
        if net is not None:
            return Reading("pass", "", net[0], net[1][0], net[1][1], count)
    seg, total = first.sums()
    return Reading("fail", f"does not reconcile: segments {seg / 1e8:,.0f} + adjustments = {total / 1e8:,.0f} 억원 "
                           f"vs revenue {_amount_text(revenue_q)} / {_amount_text(revenue_ytd)}",
                   first, matched=count)
