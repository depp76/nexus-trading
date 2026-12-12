"""Segment and product revenue from the business section ("II. 사업의 내용").

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import re

from data.dart import documents as docs
from data.dart.segments.base import (
    MAX_RESIDUAL_SHARE, _ADJ, _CTX_PRODUCT, _CUSTOMER_HEAD, _DESCRIPTION_HEAD, _GEO, _ORDER_HEAD, _PRODUCT_HEAD,
    _SPLIT, _SUBTOTAL, _clean, _is_revenue_caption, is_total,
)
from data.dart.segments.candidates import (
    Candidate,
)
from data.dart.segments.tables import (
    _context_kind, _context_period, _data_tables, _marks, _notes_range_of, _periods, _unit_before, doc_titles,
)

# Plan 5-1's third source, made the first choice for a product breakdown (user
# direction 2026-11-27): "2. 주요 제품 및 서비스" and "4. 매출 및 수주상황" list
# revenue by business segment and often by product line, as the company itself
# divides its business -- where the notes have a single segment (SK hynix, HD
# Hyundai Electric) or the reader took a geographic table for segments. The
# tables have label columns on the left (사업부문 | 매출유형 | 품목 | 수출/내수)
# with row spans, and amount columns per period (the current one cumulative).
# Every label column gives a candidate (items keyed by that column), and the
# usual check against the income statement's revenue decides.

_BIZ_TITLE = re.compile(r"(주요제품|매출및수주|매출에관한사항|매출실적)")
_SEGMENT_HEAD = re.compile(r"(부문|사업)")
_LEADING_MARKS = re.compile(r"^[-–·•ㆍ\s]+")
_PCT_TAIL = re.compile(r"\(\s*-?[\d.,]+\s*%\s*\)$")        # "(64.7%)" after an amount; "(50)" is a negative


def biz_regions(doc: str) -> list[str]:
    """The business section's "주요 제품 및 서비스" and "매출 및 수주상황"
    sections (title to the next title), before the financial notes."""
    return [doc[a:b] for a, b in biz_spans(doc)]


def biz_spans(doc: str, titles: list | None = None) -> list[tuple[int, int]]:
    """(start, end) of biz_regions' sections. `titles`: tables.doc_titles(doc)
    when the caller has it."""
    if titles is None:
        titles = doc_titles(doc)
    notes_at = min((s for s in (_notes_range_of(doc, True, titles)[0], _notes_range_of(doc, False, titles)[0])
                    if s > 0), default=len(doc))
    out = []
    for i, (start, end, t) in enumerate(titles):
        if start >= notes_at:
            break
        if _BIZ_TITLE.search(t) and len(t) < 40:
            nxt = titles[i + 1][0] if i + 1 < len(titles) else min(len(doc), end + 80_000)
            out.append((start, min(nxt, start + 120_000)))
    return out


def _matrix(table: str) -> list[list[str]]:
    """The table as a full text matrix: a cell spanning rows or columns is
    repeated in every position it covers (so a row knows its segment)."""
    return [[body for body, _origin in row] for row in _matrix_cells(table)]


def _matrix_cells(table: str) -> list[list[tuple]]:
    """_matrix with every position as (cell html, origin): the origin (row,
    column of the source cell) is the same in all the positions one spanning
    cell covers, so an amount cell spanning rows can be counted once."""
    rows, carry = [], {}                 # carry: column -> [cell, rows left]
    for tr in docs._TR.findall(table):
        row: dict = {}
        col = 0
        for attrs, body in docs._CELL_TAG.findall(tr):
            while col in carry:
                row[col] = carry[col][0]
                carry[col][1] -= 1
                if carry[col][1] <= 0:
                    del carry[col]
                col += 1
            spans = {k.upper(): int(v) for k, v in docs._SPAN.findall(attrs)}
            width, height = max(1, spans.get("COLSPAN", 1)), max(1, spans.get("ROWSPAN", 1))
            cell = (body, (len(rows), col))
            for c in range(col, col + width):
                row[c] = cell
                if height > 1:
                    carry[c] = [cell, height - 1]
            col += width
        for c in sorted(k for k in carry if k >= col):
            row[c] = carry[c][0]
            carry[c][1] -= 1
            if carry[c][1] <= 0:
                del carry[c]
        n = max(row) + 1 if row else 0
        rows.append([row.get(c, ("", None)) for c in range(n)])
    width = max((len(r) for r in rows), default=0)
    return [r + [("", None)] * (width - len(r)) for r in rows]


def _biz_amount(cell: str):
    """An amount, also "2,173,111(64.7%)" (amount with its share); a share
    alone ("30.5%") is not an amount."""
    t = docs._text(cell)
    if "%" in t and not _PCT_TAIL.search(t):
        return None
    return docs._amount(_PCT_TAIL.sub("", t))


def _biz_name(text: str) -> str:
    return _LEADING_MARKS.sub("", docs._text(text))


def _block_value(block: dict) -> float:
    """Revenue of one block of rows of an item: its own total row, else its
    sub-totals (the outermost ones) plus the rows no sub-total covers."""
    if block["total"] is not None:
        return block["total"]
    subs = block["subs"]
    tops = [p for p in subs if not any(q != p and p[:len(q)] == q for q in subs)]
    return sum(subs[p] for p in tops) + sum(v for sub, v in block["leaves"]
                                            if not any(sub[:len(p)] == p for p in tops))


def _is_sum(name: str) -> bool:
    return is_total(name) or bool(_SUBTOTAL.search(name))


def _header_unit(header, unit: float) -> float:
    """The unit a table states in its own header ("(단위: 백만원)"), else `unit`."""
    inner = re.findall(r"단위[:：]?([^)\]]{1,15})", _SPLIT.sub("", " ".join(docs._text(x) for r in header for x in r)))
    if not inner:
        return unit
    u = inner[-1]
    return 1e8 if "억" in u else 1e6 if "백만" in u else 1e3 if "천" in u else 1.0


def _is_dash(cell: str) -> bool:
    """A cell holding a dash only: no amount in that period ("-")."""
    return bool(_DASH.match(docs._text(cell)))


def _date_column(body, c: int, head: str) -> bool:
    """Whether a column holds dates, not amounts: its header names a day or a
    time ("생산(판매)개시일", "출시시기", "계약일자"), or most of its cells read
    "2016.09" / "2021.06.30" (넥스틴: the launch months were added up as
    revenue; code review fable 2026-12-09 #3)."""
    if _DATE_HEAD.search(head.replace(" ", "")):
        return True
    cells = [docs._text(r[c]).replace(" ", "") for r in body]
    filled = [t for t in cells if t and not _DASH.match(t)]
    return bool(filled) and sum(bool(_DATE_CELL.match(t)) for t in filled) * 2 > len(filled)


_DASH = re.compile(r"^\s*[-–—－]\s*$")
_DATE_HEAD = re.compile(r"(일자|개시일|시기|시점|연월|년월|일$)")
_DATE_CELL = re.compile(r"^(19|20)\d\d[.\-/]\d{1,2}(?:[.\-/]\d{1,2})?\.?$")


_PRICE_HEAD = re.compile(r"(단가|가격|수량)")
_SHARE_HEAD = re.compile(r"(비율|비중|구성비|%)")
_AMOUNT_HEAD = re.compile(r"(매출|금액)")
_REMARK = re.compile(r"\([^)]*\)")
_CONSOLIDATED_PREFIX = re.compile(r"^연결(기준)?")


def _biz_amount_columns(body, heads: list[str]) -> list[int]:
    """The columns of amounts: numbers in at least half the rows -- a dash
    ("-": none in that period) counts with them when the column has a number
    at all, so a current column of a few lines is not taken for a label
    column (LB세미콘 2025) -- and not a price, quantity, order-book, share or
    date column."""
    return [c for c in range(len(heads))
            if any(_biz_amount(r[c]) is not None for r in body)
            and sum(_biz_amount(r[c]) is not None or _is_dash(r[c]) for r in body) * 2 >= len(body)
            and not _PRICE_HEAD.search(heads[c])
            and not _ORDER_HEAD.search(heads[c])
            and not (_SHARE_HEAD.search(heads[c]) and not _AMOUNT_HEAD.search(heads[c]))
            and not _date_column(body, c, heads[c])]


def _biz_column_items(body, body_cells, k: int, c: int, label_cols: list[int], unit: float) -> tuple:
    """Label column `k` read against amount column `c`: (items, adjustments,
    the table's total or None). See biz_table_candidates for the block rule."""
    deeper = [x for x in label_cols if x > k]
    upper = [x for x in label_cols if x < k]
    groups: dict = {}                      # item -> {labels left of it: block}
    total = None
    adjust: list = []
    counted = set()
    for r, rc in zip(body, body_cells):
        key = _biz_name(r[k])
        v = _biz_amount(r[c])
        if not key or v is None:
            continue
        v *= unit
        sub = [s for s in (_biz_name(r[x]) for x in deeper) if s and s != key]
        if _SUBTOTAL.search(key) or not _REMARK.sub("", key):
            continue                       # a subtotal (its lines are rows of their own) or a mark "(가)"
        if is_total(key) or _is_revenue_caption(_CONSOLIDATED_PREFIX.sub("", key)):
            if total is None and (not sub or is_total(sub[-1])):
                total = v                  # "합계 | 수출" is a part of the total, "합계 | 합계" the total
            continue
        if any(_ADJ.search(p) for p in [key, *sub]):
            adjust.append((key, v))
            continue
        origin = rc[c][1]
        if origin in counted:
            continue                       # one amount cell spanning several rows
        counted.add(origin)
        parent = tuple(_biz_name(r[x]) for x in upper)
        block = groups.setdefault(key, {}).setdefault(parent, {"total": None, "subs": {}, "leaves": []})
        cut = next((i for i, name in enumerate(sub) if _is_sum(name)), None)
        if cut is None:
            block["leaves"].append((tuple(sub), v))
        elif not all(_is_sum(name) for name in sub[cut:]):
            continue                       # "합계 | 수출": a part of a sub-total, its rows are counted
        elif cut == 0:
            if block["total"] is None:
                block["total"] = v
        else:
            block["subs"].setdefault(tuple(sub[:cut]), v)
    items = []
    for name, blocks in groups.items():
        if name.replace(" ", "") in _GEO:
            continue                       # "국내 / 해외" rows among products: a split of a line
        v = sum(_block_value(b) for b in blocks.values())
        # A negative line ("기타" under the segments: consolidation adjustments) is no business.
        (adjust if v < 0 else items).append((name, v))
    return items, adjust, total


def _lists_something(k: int, heads: list[str], label_cols: list[int], about_products: bool) -> bool:
    """Whether label column `k` says what it lists: a segment or product
    header, or -- for a header that says nothing ("구분") -- the caption, the
    section title or another label column saying so."""
    if _SEGMENT_HEAD.search(heads[k]) or _PRODUCT_HEAD.search(heads[k]) or about_products:
        return True
    return any(_PRODUCT_HEAD.search(heads[x]) or _SEGMENT_HEAD.search(heads[x])
               for x in label_cols if x != k and not _CUSTOMER_HEAD.search(heads[x]))


def _unique_readings(cands: list) -> list:
    """The same breakdown read through a second label column (품목 next to its
    부문, one product list per segment) is the segment reading again: one
    reading per amounts and period. Of two with the same amounts the one that
    can be a product breakdown is kept -- a kind-of-sale or region column left
    of the item column used to win and was then filtered out, leaving no
    product level (셀트리온 2026: 매출유형 "제품 및 용역 등" beside 품목 "CT-P13
    바이오시밀러 외" with the same amounts, docs/ui.md 8.84)."""
    at: dict = {}
    unique: list = []
    for cand in cands:
        sig = (tuple(round(v) for _n, v in cand.items), cand.label.split(" / ")[-1])
        i = at.get(sig)
        if i is None:
            at[sig] = len(unique)
            unique.append(cand)
        elif not is_product_breakdown(unique[i]) and is_product_breakdown(cand):
            unique[i] = cand
    return unique


def biz_table_candidates(table: str, unit: float, context=(), section_title: str = "",
                         first_year: int | None = None, cur_term: int | None = None,
                         cells: list | None = None) -> list[Candidate]:
    """Candidates of one business-section table: per label column (the item
    level) and amount column (the period).

    What is left out before any check against revenue (review_codex 5 P1):
    an order-book table or column (수주총액 / 기납품액 / 수주잔고, told by the
    column's whole header path or the caption before the table), a price or
    purchase table, a customer table (caption "주요 매출처", name column headed
    매출처 / 고객 / 거래처) and a name column with a header that says nothing
    ("구분") unless the caption, the section title or another label column
    says the table is about products, services or business lines. An amount
    column of an older fiscal term or year than another one is a prior period.

    An item's revenue is the sum over its blocks of rows (review_codex 5 P2:
    one product sold by two segments is two blocks); in a block the item's own
    total row is taken ("수출 | 내수 | 합계"), else its rows are added up, an
    amount cell spanning rows once.

    `first_year` / `cur_term`: the report's own period (tables._periods) --
    a column of an older year or term is a prior period even alone. A
    column whose period is not stated, in a table another column of which
    names the current period, may not be short of revenue by a residual
    (Candidate.residual_ok; code review fable 2026-12-09 #3). `cells`:
    _matrix_cells(table) when the caller has it (biz_candidates)."""
    if cells is None:
        cells = _matrix_cells(table)
    m = [[body for body, _origin in row] for row in cells]
    if len(m) < 2:
        return []
    first = next((i for i, r in enumerate(m) if any(_biz_amount(x) is not None for x in r[1:])), None)
    if first is None:
        return []
    kind = _context_kind(list(context))
    if kind in ("customer", "order", "cost"):
        return []
    header, body, body_cells = m[:first], m[first:], cells[first:]
    unit = _header_unit(header, unit)
    ncols = len(m[0])
    head_labels = [list(dict.fromkeys(_clean(r[c]) for r in header if _clean(r[c]) and "단위" not in _clean(r[c])))
                   for c in range(ncols)]
    heads = [" ".join(labels) for labels in head_labels]
    amount_cols = _biz_amount_columns(body, heads)
    if not amount_cols:
        return []
    label_cols = [c for c in range(min(amount_cols))]
    period = _periods({c: _marks(head_labels[c]) for c in amount_cols}, _context_period(list(context)),
                      first_year, cur_term)
    names_cur = any(period[c][0] == "cur" for c in amount_cols)
    about_products = kind == "product" or bool(_CTX_PRODUCT.search(_SPLIT.sub("", section_title)))
    out: list[Candidate] = []
    n_segments: dict = {}                          # amount column -> items of the segment reading
    for k in label_cols:
        if _CUSTOMER_HEAD.search(heads[k]) or _DESCRIPTION_HEAD.search(heads[k]):
            continue                               # sales by customer, or a description of the row
        if not _lists_something(k, heads, label_cols, about_products):
            continue                               # "구분" and nothing saying what is listed
        segment_level = bool(_SEGMENT_HEAD.search(heads[k]))
        source = "biz_segment" if segment_level else "biz_product"
        for c in amount_cols:
            items, adjust, total = _biz_column_items(body, body_cells, k, c, label_cols, unit)
            if segment_level:
                n_segments[c] = max(n_segments.get(c, 0), len(items))
            elif "주요" in heads[k] and len(items) < n_segments.get(c, 0):
                continue                           # "주요제품" beside the segments: fewer names than segments,
                #                                    a description shared by some of them, not a finer breakdown
            if len(items) >= 2:
                cand = Candidate(source, items, adjust, total, label=f"biz {heads[k]} / {heads[c]}".strip(),
                                 when=period[c][0], span=period[c][1])
                cand.residual_ok = not (period[c][0] is None and names_cur)
                out.append(cand)
    return _unique_readings(out)


def _header_marks(table: str, m: list | None = None) -> list[tuple]:
    """(term, year) pairs of a table's header cells (the rows before its first
    amount row). `m`: _matrix(table) when the caller has it."""
    if m is None:
        m = _matrix(table)
    first = next((i for i, r in enumerate(m) if any(_biz_amount(x) is not None for x in r[1:])), len(m))
    out = []
    for row in m[:first]:
        for cell in row:
            _w, _s, term, year = _marks([_clean(cell)])
            if term is not None or year is not None:
                out.append((term, year))
    return out


def report_term(regions, first_year: int | None) -> int | None:
    """The fiscal term the report is about, from the business section's table
    headers: a header naming a year with its term ("2024년(제15기)") gives the
    term of `first_year`; else the highest term named."""
    return _term_of([mk for region in regions for tm, _ctx in _data_tables(region)
                     for mk in _header_marks(tm.group(0))], first_year)


def _term_of(marks: list[tuple], first_year: int | None) -> int | None:
    """report_term from the tables' (term, year) header marks."""
    if first_year is not None:
        paired = [t + first_year - y for t, y in marks if t is not None and y is not None]
        if paired:
            return max(paired)
    terms = [t for t, _y in marks if t is not None]
    return max(terms) if terms else None


def biz_candidates(doc: str, first_year: int | None = None) -> list[Candidate]:
    """Candidates of the business section's tables, a product breakdown
    (item column not headed 부문 / 사업) before a segment one. `first_year`:
    the calendar year the report's period starts in, when known. Each table is
    found and laid out once, for report_term's header marks and for its
    candidates (code review/gemini.md 2026-12-12 P0)."""
    out = []
    regions = [(region, [(tm, context, _matrix_cells(tm.group(0))) for tm, context in _data_tables(region)])
               for region in biz_regions(doc)]
    cur_term = _term_of([mk for _region, tabs in regions for tm, _ctx, cells in tabs
                         for mk in _header_marks(tm.group(0), [[body for body, _o in row] for row in cells])],
                        first_year)
    for region, tabs in regions:
        title = docs._TITLE.match(region)
        section = docs._text(title.group(1)) if title else ""
        for tm, context, cells in tabs:
            out.extend(biz_table_candidates(tm.group(0), _unit_before(region, tm.start()), context, section,
                                            first_year, cur_term, cells))
    return [c for c in out if is_product_breakdown(c)]


def is_product_breakdown(c: Candidate) -> bool:
    """Whether a candidate's items are business lines or products: not regions,
    kinds of sale, companies, customers, or rows of a non-revenue table."""
    return not (c.geographic() or c.sales_types() or c.entities() or c.customers() or c.not_revenue())


def choose_biz(candidates: list[Candidate], revenue_q, revenue_ytd, source: str | None = None,
               fiscal_q: int | None = None):
    """(candidate, basis, residual) of the finest business-section breakdown
    that reconciles with revenue -- a product table first, then the one with
    more items -- or None. A product table may leave out minor lines
    (Samsung lists four product groups): their sum below revenue by at most
    MAX_RESIDUAL_SHARE is kept with the difference as a residual row."""
    best = None
    for c in candidates:
        if source is not None and c.source != source:
            continue
        hit = c.check(revenue_q, revenue_ytd, fiscal_q)
        if hit is None and c.source == "biz_product" and not c.adjust and c.total is None \
                and c.residual_ok and not c.not_revenue():
            seg = c.sums()[0]
            for basis in c.bases(fiscal_q):          # the candidate's own period only
                rev = revenue_q if basis == "q" else revenue_ytd
                if rev and rev > 0 and 0 < rev - seg <= rev * MAX_RESIDUAL_SHARE:
                    hit = (basis, rev - seg)
                    break
        if hit is None:
            continue
        # A reading whose period is settled before one that fits both bases (check).
        rank = (c.source == "biz_product", hit[0] is not None, hit[1] == 0, len(c.items))
        if best is None or rank > best[0]:
            best = (rank, c, hit)
    return (best[1], best[2][0], best[2][1]) if best else None
