"""Segment revenue from a document's note tables (the segment note, product and region tables).

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import re

from data.dart import documents as docs
from data.dart.segments.base import (
    _ADJ, _AXIS_WORDS, _BLOCK, _CTX_COST, _CTX_CUSTOMER, _CTX_ORDER, _CTX_PRODUCT, _CTX_REGION, _CTX_REVENUE,
    _CTX_SECTION, _CUR_MARK, _CUSTOMER_AXIS, _EXTERNAL, _FOOTNOTE, _HEADING, _INSTANT, _INTERNAL, _NOTE_HEADING,
    _NOT_REVENUE, _OP_LABEL, _PERIOD, _PREV_MARK, _PRODUCT_CONTEXT, _PRODUCT_WORDS, _RAW_HEADING, _REGION_LABEL,
    _REVENUE_LABEL, _SINGLE, _SPLIT, _TERM, _YEAR, _clean, _is_revenue_caption, is_total,
)
from data.dart.segments.candidates import (
    Candidate,
)


def _notes_range(doc: str, consolidated: bool, titles: list | None = None) -> tuple[int, int]:
    """(start, end) of the (consolidated or separate) notes in a document;
    the other kind when the wanted one is not there."""
    found = _notes_range_of(doc, consolidated, titles)
    return found if found[1] > found[0] else _notes_range_of(doc, not consolidated, titles)


def doc_titles(doc: str) -> list[tuple[int, int, str]]:
    """(start, end, text without spaces) of every <TITLE> of a document, in
    order. The region finders below take it from a caller that needs several
    of them on one document (slices.slice_document), so a 3-15 MB document is
    scanned for its titles once, not once per finder (code review/gemini.md
    2026-12-12 P0)."""
    return [(m.start(), m.end(), _SPLIT.sub("", docs._text(m.group(1)))) for m in docs._TITLE.finditer(doc)]


_TOP_ITEM = re.compile(r"^(\d+|[IVX]+)\.")
_SUB_ITEM = re.compile(r"^\d+\.\d")
_KIND_TAIL = re.compile(r"\((연결|별도)\)$")


def _notes_range_of(doc: str, consolidated: bool, titles: list | None = None) -> tuple[int, int]:
    if titles is None:
        titles = doc_titles(doc)
    key = "연결재무제표주석" if consolidated else "재무제표주석"
    start = None
    for i, (pos, _end, t) in enumerate(titles):
        if t.endswith(key) and (consolidated or "연결" not in t):
            start = pos
            # The notes end at the next top-level item ("4.재무제표", "IV.이사의...").
            for pos2, _end2, t2 in titles[i + 1:]:
                if _TOP_ITEM.match(t2) and not _KIND_TAIL.search(t2) \
                        and not _SUB_ITEM.match(t2) and ("주석" in t2 or "재무제표" in t2 or t2[:2] in ("IV", "V.")):
                    return start, pos2
            return start, len(doc)
    return 0, 0


MAX_REGIONS = 4
_SINGLE_WORD = re.compile(r"단일|하나의")


def segment_regions(doc: str, consolidated: bool) -> list[str]:
    """The text of segment_spans' places."""
    return [doc[a:b] for a, b in segment_spans(doc, consolidated)]


def segment_spans(doc: str, consolidated: bool, titles: list | None = None) -> list[tuple[int, int]]:
    """(start, end) of the places that may hold the segment note, most likely first: note titles
    ("4.영업부문(연결)"), headings inside the notes text ("29.부문별보고",
    also split over spans), and as a last resort the text around a statement
    that there is a single segment. Each is the heading plus the tables that
    follow (~80k characters at most). An accounting-policy item about segments
    ("저. 영업부문") also looks like a heading, so several places are kept and
    their tables all become candidates -- the check picks. `titles`:
    doc_titles(doc) when the caller has it."""
    if titles is None:
        titles = doc_titles(doc)
    start, end = _notes_range(doc, consolidated, titles)
    if end <= start:
        return []
    starts: list[int] = []
    # The titles inside [start, end): `start` is a title's own start and `end`
    # one's or the document's end, so these are what a scan of that window finds.
    inside = [x for x in titles if x[0] >= start and x[1] <= end]
    for i, (a, b, t) in enumerate(inside):
        if _HEADING.search(t) and len(t) < 40:
            return [(a, inside[i + 1][0] if i + 1 < len(inside) else min(end, b + 80_000))]
    for m in _BLOCK.finditer(doc, start, end):
        if _NOTE_HEADING.match(_SPLIT.sub("", docs._text(m.group(2)))):   # "29.부문별보고:..." may run on
            starts.append(m.start())
    starts += [m.start() for m in _RAW_HEADING.finditer(doc, start, end)]
    out, last = [], -1
    for pos in sorted(set(starts)):
        if pos < last:
            continue                          # inside a region already taken
        out.append((pos, min(end, pos + 80_000)))
        last = pos + 80_000
        if len(out) >= MAX_REGIONS:
            break
    for m in _SINGLE_WORD.finditer(doc, start, end):
        around = _SPLIT.sub("", docs._text(doc[m.start():min(end, m.start() + 400)]))
        if _SINGLE.search(around):
            out.append((max(start, m.start() - 200), min(end, m.start() + 2000)))
            break
    return out


def segment_region(doc: str, consolidated: bool) -> str:
    """The most likely place of the segment note (see segment_regions)."""
    regions = segment_regions(doc, consolidated)
    return regions[0] if regions else ""


def _unit_before(region: str, pos: int) -> float:
    found = re.findall(r"단위[:：]?([^)\]]{1,15})", _SPLIT.sub("", docs._text(region[max(0, pos - 3000):pos])))
    u = found[-1] if found else ""
    return 1e8 if "억" in u else 1e6 if "백만" in u else 1e3 if "천" in u else 1.0


def _header_split(grid):
    first = next((i for i, row in enumerate(grid)
                  if any(docs._amount(b) is not None for a, _e, b in row if a > 0)), len(grid))
    return grid[:first], grid[first:]


def _column_labels(header, ncols):
    """Per column: the path of header labels above it. A unit caption
    ("(단위:백만원)") or a remark row inside the header is not a label."""
    paths = [[] for _ in range(ncols)]
    for row in header:
        for a, b, body in row:
            t = _clean(body)
            if not t or "단위" in t or t.startswith("(*"):
                continue
            for c in range(a, min(b, ncols - 1) + 1):
                paths[c].append(t)
    return paths


def _data_tables(region: str):
    """(table match, context) of a region's tables. The context is the last two
    captions or sentences before the table (their last 80 characters, without
    unit captions and footnotes): "가. 매출실적", "(2) 수주현황", "<전기>". A
    one-row table is a caption itself (DART wraps "(단위: 백만원)" in one)."""
    prev_end = 0
    for tm in docs._TABLE.finditer(region):
        if len(docs._TR.findall(tm.group(0))) < 2:
            continue
        blocks = [docs._text(b) for _tag, b in _BLOCK.findall(region[prev_end:tm.start()])]
        keep = [b for b in blocks if b and not ("단위" in b and len(b) < 40) and not _FOOTNOTE.match(b)]
        yield tm, [_CTX_SECTION.sub("", b)[-80:] for b in keep[-2:]]
        prev_end = tm.end()


def _context_kind(context: list[str]) -> str | None:
    """What the text before a table says it is: "customer", "order", "cost"
    (expenses, purchases, prices), "product" or "revenue"; None when it says
    nothing. The nearest caption that says anything decides."""
    for t in reversed(context):
        if _CTX_CUSTOMER.search(t):
            return "customer"
        revenue = bool(_CTX_REVENUE.search(t))
        if _CTX_ORDER.search(t) and not revenue:
            return "order"
        if _CTX_COST.search(t) and not revenue:
            return "cost"
        if _CTX_PRODUCT.search(t):
            return "product"
        if revenue:
            return "revenue"
    return None


_YTD_MARK = re.compile(r"(누적|누계|[69]개월|12개월)")


def _marks(labels) -> tuple:
    """(when, span, term, year) of a column's header labels: "prev" / "cur"
    from 전기 / 당기 marks, "q" / "ytd" from "3개월" / "누적", the fiscal term
    ("제58기") and the calendar year named."""
    when = span = term = year = None
    for raw in labels:
        t = (raw or "").replace(" ", "")
        if _PREV_MARK.search(t):
            when = "prev"
        elif _CUR_MARK.search(t) and when is None:
            when = "cur"
        if "3개월" in t:
            span = "q"
        elif _YTD_MARK.search(t) and span is None:
            span = "ytd"
        m = _TERM.search(t)
        if m and term is None:
            term = int(m.group(1))
        m = _YEAR.search(t)
        if m and year is None:
            year = int(m.group(1))
    return when, span, term, year


def _periods(marks: dict, context=(None, None), first_year: int | None = None,
             cur_term: int | None = None) -> dict:
    """{column: (when, span)} from each column's marks: a column of an older
    fiscal term or year than another column of the table is a prior period,
    and a column that says nothing takes the caption's ("<전기>" above the table).

    With the report's own period (code review fable 2026-12-09 #3: LB세미콘
    2025's "제25기" column, the only full amount column of its table, was read
    as 2025): `first_year`, the calendar year the report's period starts in,
    and `cur_term`, the fiscal term the report is about (the highest term its
    business section names). A column of an older term or of a year before
    `first_year` is a prior period even with no newer column beside it; with
    `first_year` known, one of the current term or year is the current
    period ("cur")."""
    terms = [m[2] for m in marks.values() if m[2] is not None]
    years = [m[3] for m in marks.values() if m[3] is not None]
    top_term = max(terms + ([cur_term] if cur_term is not None else []), default=None)
    out = {}
    for c, (when, span, term, year) in marks.items():
        if when is None:
            if first_year is not None and year is not None and year < first_year:
                when = "prev"
            elif term is not None and term < top_term:
                when = "prev"
            elif term is None and year is not None and year < max(years):
                when = "prev"
            elif first_year is not None and (year is not None
                                             or (term is not None and cur_term is not None and term >= cur_term)):
                when = "cur"
        out[c] = (when or context[0], span or context[1])
    return out


def _context_period(context: list[str]) -> tuple:
    """(when, span) a short caption right before a table gives it: "(2) 전기",
    "[제79기 3분기 누계]", "<당분기 3개월>"."""
    if not context or len(context[-1]) > 25:
        return None, None
    when, span, _term, _year = _marks([context[-1]])
    return when, span


def table_candidates(table: str, unit: float, product: bool, caption=(None, None),
                     region: bool = False) -> list[Candidate]:
    """Candidates of one table in both orientations (see the module docstring).
    A unit caption inside the table's own header wins over `unit` (the last
    one before the table). `caption`: the (when, span) the table's caption
    gives; a column's own header marks win over it. `region`: the caption
    says the table is by region (the candidates' hint; a 지역 / 국가 axis
    label in the table says so too)."""
    grid = docs._grid(table)
    if len(grid) < 2:
        return []
    header, body = _header_split(grid)
    if not body:
        return []
    inner = re.findall(r"단위[:：]?([^)\]]{1,15})", _SPLIT.sub("", " ".join(docs._text(x) for row in header
                                                                          for _a, _b, x in row)))
    if inner:
        u = inner[-1]
        unit = 1e8 if "억" in u else 1e6 if "백만" in u else 1e3 if "천" in u else 1.0
    ncols = max((b for row in grid for _a, b, _x in row), default=0) + 1
    paths = _column_labels(header, ncols)
    source = "html_product" if product else "html_segment"
    # Under a product or region caption every amount column is a candidate
    # ("구분 | 당기 | 전기": the caption says what the amounts are).
    out = _table_readings(grid, header, body, ncols, paths, source, unit, caption, product or region)
    # What the table itself calls its items (the candidates' hint): the caption
    # ("지역별 매출"), else a 지역 / 국가 axis label on the items' side -- over
    # the columns when the items are columns (기아's annual note: "영업부문 >
    # 지역 > 외국 > KUS"), in the first column when they are rows (its
    # quarterly one: "지역 | 외국 | 북중미 | KUS"). The label on the other side
    # heads a segments-by-region matrix and says nothing about the items.
    def is_region(text) -> bool:
        return bool(_REGION_LABEL.match(_clean(text).replace(" ", "")))
    rows_region = region or any(is_region(row[0][2]) for row in grid if row and row[0][0] == 0)
    cols_region = region or any(is_region(t) for c in range(1, ncols) for t in paths[c])
    for c in out:
        if cols_region if c.label.startswith("row ") else rows_region:
            c.hint = "region"
    return out


def _cell(row, col):
    for a, b, x in row:
        if a <= col <= b:
            return x
    return None


def _value(row, col, unit: float):
    x = _cell(row, col)
    v = docs._amount(x) if x is not None else None
    return None if v is None else v * unit


def _row_name(row) -> str:
    return _clean(row[0][2]) if row and row[0][0] == 0 else ""


def _flat_items(rows, c: int, op_col, unit: float) -> tuple:
    """(items, adjustments, total, operating incomes) of amount column `c`
    with one item per row."""
    items, adjust, total = [], [], None
    ops = {}
    for name, r in rows:
        v = _value(r, c, unit)
        if v is None:
            continue
        if is_total(name):
            total = v if total is None else total
        elif _ADJ.search(name):
            adjust.append((name, v))
        else:
            items.append((name, v))
            if op_col is not None:
                ov = _value(r, op_col, unit)
                if ov is not None:
                    ops[name] = ov
    return items, adjust, total, ops


def _row_item_readings(rows, body, ncols, paths, source, unit, caption, any_amount: bool) -> list:
    """Orientation A: items are rows, one candidate per numeric column (revenue-like
    header first; for a product table every amount column is a candidate)."""
    out: list[Candidate] = []
    cols = []
    for c in range(1, ncols):
        label = " ".join(paths[c])
        if any(_value(r, c, unit) is not None for _, r in rows):
            cols.append((c, label))
    # A column of balances at a date ("당분기말") is no revenue of the period.
    cols = [(c, lab) for c, lab in cols if not any(_INSTANT.match(p.replace(" ", "")) for p in paths[c])]
    rev_cols = [(c, lab) for c, lab in cols if _REVENUE_LABEL.search(lab) and not _NOT_REVENUE.search(lab)
                and not _INTERNAL.search(lab)]
    rev_cols.sort(key=lambda cl: 0 if _EXTERNAL.search(cl[1]) else 1)
    if not rev_cols and (any_amount or any(t in " ".join(" ".join(p) for p in paths) for t in _PRODUCT_WORDS)):
        rev_cols = [(c, lab) for c, lab in cols if not _NOT_REVENUE.search(lab)]
    op_col = next((c for c, lab in cols if _OP_LABEL.search(lab.replace(" ", ""))), None)
    col_period = _periods({c: _marks(paths[c]) for c, _lab in cols}, caption)
    first_value = min((a for row in body for a, _b, x in row if a > 0 and docs._amount(x) is not None),
                      default=ncols)
    tree = _row_paths(body, first_value)
    for c, lab in rev_cols:
        if tree:
            entries = [(names, _value(r, c, unit), None if op_col is None else _value(r, op_col, unit))
                       for names, r in tree]
            items, adjust, total, ops = _tree_items([e for e in entries if e[1] is not None])
        else:
            items, adjust, total, ops = _flat_items(rows, c, op_col, unit)
        if items:
            out.append(Candidate(source, items, adjust, total, label=f"col {lab}", ops=ops,
                                 when=col_period[c][0], span=col_period[c][1]))
    return out


def _column_item_readings(rows, ncols, paths, source, unit, caption) -> list:
    """Orientation B: items are columns; one candidate per revenue-like row and
    period. A column's path of header labels ends with its period ("3개월",
    "누적", "당기"...) when the table shows several; the label before it is
    the item (see _tree_items for totals and parts)."""
    out: list[Candidate] = []
    columns = []
    for c in range(1, ncols):
        path = [p for p in paths[c] if p]
        if not path:
            continue
        period = tuple(p for p in path if _PERIOD.match(p.replace(" ", "")))
        names = [p for p in path if not _PERIOD.match(p.replace(" ", ""))]
        if not names:
            continue
        columns.append((c, names, period))
    rev_rows = [(n, r) for n, r in rows if _REVENUE_LABEL.search(n) and not _NOT_REVENUE.search(n)
                and not _INTERNAL.search(n)]
    rev_rows.sort(key=lambda nr: 0 if _EXTERNAL.search(nr[0]) else 1)
    op_row = next((r for n, r in rows if _OP_LABEL.search(n.replace(" ", ""))), None)
    periods = sorted({p for _c, _n, p in columns if not any(_INSTANT.match(x.replace(" ", "")) for x in p)},
                     key=lambda p: [x for x in p])
    if any(_CUSTOMER_AXIS.search(n.replace(" ", "")) for _c, names, _p in columns for n in names):
        periods = []                               # columns are customers ("... | 고객합계"), not segments
    row_period = _periods({p: _marks(p) for p in periods}, caption)
    for rname, r in rev_rows:
        for period in periods:
            entries = [(names, _value(r, c, unit), None if op_row is None else _value(op_row, c, unit))
                       for c, names, p in columns if p == period]
            items, adjust, total, ops = _tree_items([e for e in entries if e[1] is not None])
            if items:
                out.append(Candidate(source, items, adjust, total, label=f"row {rname} {' '.join(period)}".strip(),
                                     ops=ops, when=row_period[period][0], span=row_period[period][1]))
    return out


def _table_readings(grid, header, body, ncols, paths, source, unit, caption, any_amount: bool) -> list:
    """table_candidates' readings of a table split into header and body."""
    rows = [(_row_name(r), r) for r in body if _row_name(r)]
    return (_row_item_readings(rows, body, ncols, paths, source, unit, caption, any_amount)
            + _column_item_readings(rows, ncols, paths, source, unit, caption))


def _is_axis(name: str) -> bool:
    return name.replace(" ", "") in _AXIS_WORDS or is_total(name)


def _real_parents(names) -> list[str]:
    """The segment-like labels above a path's leaf (axis words, totals and
    elimination groups are not segments)."""
    return [n for n in names[:-1] if not _is_axis(n) and not _ADJ.search(n)]


def _tree_items(entries) -> tuple[list, list, float | None, dict]:
    """(items, adjust, total, ops) of one period's amounts, each given with the
    path of labels that names it -- a column's header path, or a row's labels
    across the table's label columns (_row_paths). A total at the top ("계(*)",
    "지역합계") is the table's total; a total under a parent ("DS부문 > 계",
    "KUS > 기업전체총계합계") is that parent's own amount, and the parent's other
    entries -- its parts (반도체, DP), its gross amount and its own eliminations
    (기아: "KUS > 기업전체총계 > 영업부문 | 중요한조정사항 > 부문간제거한금액") --
    are already in it, not segments or adjustments of the table."""
    parent_totals = set()
    for names, _v, _o in entries:
        if is_total(names[-1]) and not any(_ADJ.search(n) for n in names):
            rp = _real_parents(names)
            if rp:
                parent_totals.add(rp[-1])
    items, adjust, adj_total, total, ops = [], [], None, None, {}
    for names, v, ov in entries:
        leaf = names[-1]
        in_adj = any(_ADJ.search(n) for n in names)
        rp = _real_parents(names)
        if is_total(leaf):
            if in_adj:
                adj_total = v                      # an elimination group's own total
            elif rp:
                items.append((rp[-1], v))          # a segment's own total
                if ov is not None:
                    ops[rp[-1]] = ov
            else:
                total = v                          # the last total: the grand total
            continue
        if any(p in parent_totals for p in rp):
            continue                               # part of a segment shown with its total
        if in_adj:
            adjust.append((f"{leaf} 제거" if not _ADJ.search(leaf) else leaf, v))
            continue
        if _is_revenue_caption(leaf):
            continue                               # "외부고객으로부터의 수익" over the columns, not a segment
        name = rp[-1] if _is_axis(leaf) and rp else leaf     # "KUS > 영업부문": the segment is KUS
        items.append((name, v))
        if ov is not None:
            ops[name] = ov
    if adj_total is not None and not adjust:
        adjust = [("부문간 제거", adj_total)]
    return items, adjust, total, ops


def _row_paths(body, first_value: int) -> list:
    """(labels, row) of each body row when the row labels run over several
    columns, a level per column with row spans (기아's segment note 2025 1-3Q:
    "지역 | 외국 | 북중미 | KUS | 기업전체총계 | 영업부문 | amount"); a label is
    carried down to the rows it spans and a new label at a level clears the
    deeper ones. None when the labels sit in the first column only."""
    stack: dict[int, str] = {}
    out, deep = [], False
    for row in body:
        labels = [(a, b, _clean(x)) for a, b, x in row if b < first_value and _clean(x)]
        for a, _b, _t in labels:
            for k in [k for k in stack if k >= a]:
                del stack[k]
        for a, _b, t in labels:
            stack[a] = t
        deep = deep or any(a > 0 for a, _b, _t in labels) or len(labels) > 1
        if stack:
            out.append(([stack[k] for k in sorted(stack)], row))
    return out if deep else None


def document_candidates(region: str) -> tuple[list[Candidate], bool]:  # one region
    """(candidates of the segment note's tables, the note says a single segment)."""
    if not region:
        return [], False
    text = _SPLIT.sub("", docs._text(region[:20_000]))
    single = bool(_SINGLE.search(text))
    out = []
    for tm, context in _data_tables(region):
        # The single-segment sentence tells how many segments the company has,
        # not what a table is (review_codex 5 P1: the region runs on into the
        # next notes, and the expenses-by-nature table was read as products).
        # Each table is judged by its own caption and item names.
        kind = _context_kind(context)
        if kind in ("customer", "order", "cost"):
            continue
        before = _SPLIT.sub("", docs._text(region[max(0, tm.start() - 600):tm.start()]))
        # A table captioned by region ("지역별 매출액 정보는 다음과 같습니다") is the
        # note's geographic table, whatever product words stand near it -- for
        # a company that states no single segment: the regions may then be its
        # only segment disclosure. Beside the statement it stays what it was
        # read as before (a table of the single segment's revenue).
        by_region = not single and any(_CTX_REGION.search(t.replace(" ", "")) for t in context[-1:])
        product = not by_region and (bool(_PRODUCT_CONTEXT.search(before[-150:]))
                                     or (single and kind in ("product", "revenue")))
        unit, caption = _unit_before(region, tm.start()), _context_period(context)
        found = table_candidates(tm.group(0), unit, product, caption, by_region)
        if single and not product:
            # No caption to go by: a table whose rows are named as revenue
            # ("제품매출 | 상품매출 | 용역매출") is still the single segment's breakdown.
            have = {c.label for c in found}
            found += [c for c in table_candidates(tm.group(0), unit, True, caption, by_region)
                      if c.label not in have and c.revenue_named()]
        out.extend(c for c in found if not c.customers())
    # Segment tables before product tables: plan 5-1 order.
    out.sort(key=lambda c: 0 if c.source == "html_segment" else 1)
    return out, single
