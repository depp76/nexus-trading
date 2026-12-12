"""Segment, region and product revenue from the XBRL-tagged value cells of a document.

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import re

from data.dart import documents as docs
from data.dart.segments.base import (
    _ADJ, _ADJ_NAMES, _OTHER_MEMBER, _OTHER_NAME, _PERIOD, _SPLIT, _clean,
)
from data.dart.segments.candidates import (
    Candidate,
)
from data.dart.segments.tables import (
    _is_axis,
)

# A filer that tags its notes in XBRL (large companies from the 2023 annual
# report, smaller ones later; 기아 from the 2025 half year) has its document.xml
# value cells carry the fact: ACODE the account, ACONTEXT the period and the
# dimension members ("CFY2025dHYA_ifrs-full_GeographicalAreasAxis_
# ifrs-full_CountryOfDomicileMember_ifrs-full_SegmentConsolidationItemsAxis_
# ifrs-full_OperatingSegmentsMember"). Each cell says what it is, so the table's
# layout -- regions as columns, a tree of row labels, gross | eliminations | net
# under each region -- no longer has to be worked out (2026-11-27; idea from
# eddmpython/dartlab's decodeAcontext). The member names are the filer's own
# English tokens, so a member's name is taken from the table's labels around its
# cells: the series then runs on from years read from untagged tables.

_TAG_REVENUE = ("ifrs-full_Revenue", "ifrs-full_RevenueFromContractsWithCustomers")
_TAG_OP = "dart_OperatingIncomeLoss"
_TAG_CONTEXT = 3000              # characters before a tagged table read for its unit caption

# A unit caption of amounts: "원", "천원", "백만원", "억원", "천USD"; "%" and "천주" are not.
_MONEY_UNIT = re.compile(r"^(?:KRW)?(십억|억|백만|천)?(?:원|USD|US\$|달러|엔|JPY|위안|CNY|RMB|EUR|유로)", re.I)
_TAG_PERIOD = re.compile(r"^(C|P|BP)FY(\d{4})d(FY|HY|TQ|FQ)(A|Q)?$")
_TAG_PART = re.compile(r"_(?=(?:ifrs-full|dart|entity\d+)_)")     # a member token may hold "_" (udf_NOTE_...)
_TAG_BREAKDOWN = {"SegmentsAxis": "tag_segment", "GeographicalAreasAxis": "tag_region",
                  "ProductsAndServicesAxis": "tag_product"}

# IFRS's kinds of sale on the products axis: a breakdown by kind, not by product line.
_TAG_KIND = re.compile(r"^(SalesOfGoods|RenderingOfServices|Royalties|Rental|Interest|Dividend|Construction|"
                       r"Commission|FeeAndCommission|OtherRevenue|Other(Goods|Services)?Member)")
_TAG_ALLOWED = {"ConsolidatedAndSeparateFinancialStatementsAxis", "SegmentConsolidationItemsAxis"}
_TAG_GROSS = {"OperatingSegmentsMember", "ReportableSegmentsMember"}
_TAG_ADJUST = {"EliminationOfIntersegmentAmountsMember", "MaterialReconcilingItemsMember", "ReconcilingItemsMember",
               "UnallocatedAmountsMember", "CorporateMember"}


def parse_tag_context(ctx: str):
    """(when, span, {axis: member}) of an ACONTEXT, or None for an instant or an
    unknown period. "C" is the report's period, "P"/"BP" earlier ones; "A" a
    cumulative span, "Q" three months, an annual "FY" cumulative."""
    head, _sep, rest = ctx.partition("_")
    m = _TAG_PERIOD.match(head)
    if not m:
        return None
    when = "cur" if m.group(1) == "C" else "prev"
    span = "q" if m.group(4) == "Q" else "ytd" if (m.group(4) == "A" or m.group(3) == "FY") else None
    dims, axis = {}, None
    for part in _TAG_PART.split("_" + rest):
        ns, _sep, name = part.lstrip("_").partition("_")
        if not name:
            continue
        if name.endswith("Axis"):
            axis = name
        elif axis is not None:
            dims[axis] = f"{ns}_{name}" if ns.startswith("entity") else name
            axis = None
    return when, span, dims


def _tag_cells(table: str):
    """(first row, last row, first column, last column, attrs, body) of every
    cell of a table, laid out as docs._grid does (row / column spans resolved)."""
    out, carry = [], {}
    for r, tr in enumerate(docs._TR.findall(table)):
        col = 0
        for attrs, body in docs._CELL_TAG.findall(tr):
            while carry.get(col, 0) > 0:
                col += 1
            spans = {k.upper(): int(v) for k, v in docs._SPAN.findall(attrs)}
            width, height = max(1, spans.get("COLSPAN", 1)), max(1, spans.get("ROWSPAN", 1))
            out.append((r, r + height - 1, col, col + width - 1, attrs, body))
            if height > 1:
                for c in range(col, col + width):
                    carry[c] = height
            col += width
        for c in list(carry):
            carry[c] -= 1
            if carry[c] <= 0:
                del carry[c]
    return out


def _member_stem(member: str) -> str:
    """"entity00106641_KusMmeberOfAmericaMemberOf..." -> "Kus";
    "ifrs-full CountryOfDomicileMember" -> "CountryOfDomicile"."""
    name = member.split("_", 1)[-1]
    first = re.split(r"M(?:em|me)ber", name)[0]
    return first if first else name


def _money_unit(text: str) -> float | None:
    """The multiplier of the last unit caption of amounts in `text` (spaces
    removed): "(단위: 백만원)" 1e6. None without one -- "단위: %", "단위: 천주"
    and a sentence with "영업단위" say nothing about the amounts."""
    for u in reversed(re.findall(r"단위[:：]?([^)\]]{1,15})", text)):
        m = _MONEY_UNIT.match(u)
        if m:
            return {"십억": 1e9, "억": 1e8, "백만": 1e6, "천": 1e3}.get(m.group(1) or "", 1.0)
    return None


_ACODE = re.compile(r'ACODE="([^"]*)"')
_ACONTEXT = re.compile(r'ACONTEXT="([^"]*)"')
_ADECIMAL = re.compile(r'ADECIMAL="(-?\d+)"')


def _tag_facts(cells, unit: float | None, fs_div: str) -> tuple[list, list]:
    """The tagged revenue cells as (when, span, dims, value, label path) and
    the tagged operating-income cells as (when, span, dims, value), of the
    wanted statement (consolidated / separate)."""
    labels = [(r0, r1, c0, c1, _clean(body)) for r0, r1, c0, c1, attrs, body in cells
              if "ACONTEXT" not in attrs and docs._amount(body) is None and _clean(body)]

    def path(r, c):
        above = [(r0, t) for r0, r1, c0, c1, t in labels if c0 <= c <= c1 and r1 < r]
        left = [(c0, t) for r0, r1, c0, c1, t in labels if r0 <= r <= r1 and c1 < c]
        return [t for _k, t in sorted(above)] + [t for _k, t in sorted(left)]

    want = "SeparateMember" if fs_div == "OFS" else "ConsolidatedMember"
    facts = []
    op_facts = []
    for r0, _r1, c0, _c1, attrs, body in cells:
        code = _ACODE.search(attrs)
        ctx = _ACONTEXT.search(attrs)
        if not code or not ctx or (code.group(1) not in _TAG_REVENUE and code.group(1) != _TAG_OP):
            continue
        parsed = parse_tag_context(ctx.group(1))
        v = docs._amount(body)
        if parsed is None or v is None:
            continue
        when, span, dims = parsed
        if dims.get("ConsolidatedAndSeparateFinancialStatementsAxis", want) != want:
            continue
        dec = _ADECIMAL.search(attrs)
        scale = unit if unit is not None else 10.0 ** -int(dec.group(1)) if dec else 1.0
        if code.group(1) == _TAG_OP:
            op_facts.append((when, span, dims, v * scale))
        else:
            facts.append((when, span, dims, v * scale, path(r0, c0)))
    return facts, op_facts


def _tag_period_reading(axis: str, when, span, mine, rest, op_facts, members, parts, names) -> tuple:
    """One axis and period of a tagged table: (items, adjustments, total,
    operating incomes). See tag_table_candidates for what a member's amount is."""
    items, adjust, total, ops = [], [], None, {}
    for m in members:
        if m in parts:
            continue
        if m in _TAG_ADJUST or m == "EliminationOfIntersegmentAmountsMember":
            adjust += [(_ADJ_NAMES.get(m, "조정 항목"), f[3]) for f in mine
                       if f[0] == when and f[1] == span and f[2][axis] == m
                       and f[2].get("SegmentConsolidationItemsAxis") is None]
            continue
        vals = [f for f in mine if f[0] == when and f[1] == span and f[2][axis] == m]
        plain = [f[3] for f in vals if "SegmentConsolidationItemsAxis" not in f[2]]
        gross = [f[3] for f in vals if f[2].get("SegmentConsolidationItemsAxis") in _TAG_GROSS]
        own_adj = [f[3] for f in vals if f[2].get("SegmentConsolidationItemsAxis") in _TAG_ADJUST]
        if plain:
            items.append((names[m], plain[0]))
        elif gross:
            items.append((names[m], gross[0] + sum(own_adj)))
        else:
            continue
        # The member's operating income: its own, else the segments' (gross) one.
        op = [f for f in op_facts if f[0] == when and f[1] == span and f[2].get(axis) == m
              and set(f[2]) - {axis} <= _TAG_ALLOWED]
        own = [f[3] for f in op if "SegmentConsolidationItemsAxis" not in f[2]] or \
            [f[3] for f in op if f[2].get("SegmentConsolidationItemsAxis") in _TAG_GROSS]
        if own:
            ops[names[m]] = own[0]
    for f in rest:
        if f[0] != when or f[1] != span:
            continue
        ci = f[2].get("SegmentConsolidationItemsAxis")
        if ci in _TAG_ADJUST:
            adjust.append((_ADJ_NAMES.get(ci, "조정 항목"), f[3]))
        elif ci is None and total is None:
            total = f[3]
    return items, adjust, total, ops


def tag_table_candidates(table: str, unit: float | None, fs_div: str = "CFS") -> list[Candidate]:
    """Candidates of one tagged table: per breakdown axis (segments, regions,
    products) and period, an item per member -- its own amount, else its gross
    amount plus its own eliminations (기아: each region's 영업부문 and
    부문간제거한금액) -- with the table-level eliminations and reconciling items
    as adjustments and the revenue without a member as the total. A member's
    tagged operating income (dart_OperatingIncomeLoss) goes with it. `unit`:
    the table's caption when it is one of amounts ("단위: 백만원" -- what the
    cells are shown in), None without one: each cell's ADECIMAL then.

    The member names are the table's (_tag_names)."""
    facts, op_facts = _tag_facts(_tag_cells(table), unit, fs_div)
    out = []
    for axis, source in _TAG_BREAKDOWN.items():
        mine = [f for f in facts if axis in f[2] and set(f[2]) - {axis} <= _TAG_ALLOWED]
        if not mine:
            continue
        rest = [f for f in facts if axis not in f[2] and set(f[2]) <= _TAG_ALLOWED]
        members = list(dict.fromkeys(f[2][axis] for f in mine))
        # A member whose name says it is part of another present member
        # ("MemoryMemberOfDsSegmentsMember"): the parent's amount holds it.
        stems = {m: _member_stem(m) for m in members}
        parts = {m for m in members for n in members
                 if n != m and f"Of{stems[n]}M" in m.split("_", 1)[-1]}
        kinds = sum(1 for m in members if _TAG_KIND.match(m.split("_", 1)[-1]))
        if axis == "ProductsAndServicesAxis" and kinds * 2 > len(members):
            continue                 # kinds of sale, standard or wrapped in the filer's own member (기아)
        names = _tag_names(mine, axis, members)
        for when, span in dict.fromkeys((f[0], f[1]) for f in mine):
            items, adjust, total, ops = _tag_period_reading(axis, when, span, mine, rest, op_facts, members, parts,
                                                            names)
            if len(items) >= 2:
                out.append(Candidate(source, items, adjust, total, label=f"tag {axis}", ops=ops, when=when,
                                     span=span))
    return out


def _tag_names(facts, axis: str, members: list[str]) -> dict:
    """Per member, its name from the table: the labels over or beside all its
    cells that not every member's cells share (기아: "KUS" under
    "지역 > 외국 > 북중미"), the deepest one; the member's own token when the
    table names none."""
    shared: dict = {}
    for m in members:
        paths = [f[4] for f in facts if f[2][axis] == m]
        common = set(paths[0])
        for p in paths[1:]:
            common &= set(p)
        shared[m] = (paths[0], common)
    everywhere = set.intersection(*(c for _p, c in shared.values())) if len(shared) > 1 else set()
    out = {}
    for m, (first, common) in shared.items():
        own = [t for t in first if t in common and t not in everywhere and not _is_axis(t) and not _ADJ.search(t)
               and not _PERIOD.match(t.replace(" ", ""))]
        # IFRS's "all other segments" has no name of the filer's: "기타".
        out[m] = own[-1] if own else _OTHER_NAME if m == _OTHER_MEMBER else _member_stem(m)
    return out


def tag_candidates(doc: str, fs_div: str = "CFS") -> list[Candidate]:
    """Candidates of every tagged table of a document with revenue by segment,
    region or product (the note tables mostly, the business section's too)."""
    out = []
    for tm in _tagged_tables(doc):
        t = tm.group(0)
        # The unit: a caption of amounts in the table, else the last one before
        # it; any other "단위" ("단위: %", "천주", "영업단위") does not override
        # the cells' own ADECIMAL (review_agy P1-6).
        unit = _money_unit(_SPLIT.sub("", docs._text(t)))
        if unit is None:
            unit = _money_unit(_SPLIT.sub("", docs._text(doc[max(0, tm.start() - _TAG_CONTEXT):tm.start()])))
        out.extend(tag_table_candidates(t, unit, fs_div))
    return out


def _tagged_tables(doc: str):
    """The tables with tagged revenue cells on a breakdown axis."""
    for tm in docs._TABLE.finditer(doc):
        t = tm.group(0)
        if "ACONTEXT" in t and any(a in t for a in _TAG_BREAKDOWN) and any(c in t for c in _TAG_REVENUE):
            yield tm
