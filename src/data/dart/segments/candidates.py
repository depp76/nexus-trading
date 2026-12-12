"""A reading of segment revenue (Candidate) and the check against the income statement's revenue.

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import re

from data.dart.segments.base import (
    MAX_RESIDUAL_SHARE, TOLERANCE, _ACCOUNT_NAME, _BALANCE, _COST_NAME, _CUSTOMER_NAME, _ENTITY, _GEO, _KIND_WORDS,
    _ORDER_NAME, _REST_NAME, _REVENUE_NAME, _ROLL_NAME, _SALES_KINDS, _TIMING, normalise,
)



_REMARK = re.compile(r"\([^)]*\)")
_WHITESPACE = re.compile(r"\s")

class Candidate:
    """One way of reading a table (or the XBRL facts): segments, adjustments,
    the table's total, and where it came from."""

    def __init__(self, source: str, items, adjust=(), total=None, label: str = "", ops=None,
                 when: str | None = None, span: str | None = None, months: int | None = None,
                 hint: str | None = None):
        self.source = source
        self.items = [(n, v) for n, v in items if v is not None]
        self.adjust = [(n, v) for n, v in adjust if v is not None]
        self.total = total
        self.label = label
        self.ops = ops or {}
        # The period the amounts were disclosed for (review_codex 5 P1): `when`
        # "cur" / "prev" (a 전기 column or table), `span` "q" (3 months) / "ytd"
        # (cumulative), `months` the length of an XBRL context. None: not stated.
        self.when = when
        self.span = span
        self.months = months
        # What the table itself says it lists, where it does: "region" (a 지역
        # axis label or a "지역별 매출" caption -- 기아's regions are named KUS,
        # "KUS 이외"...). None: the names and the source decide (axis).
        self.hint = hint
        # {item: source} of an operating income taken from another reading (fill_ops).
        self.op_sources: dict = {}
        # Whether a business-section product reading may fall short of revenue by a
        # residual (choose_biz): not a column whose period is unstated beside one
        # that names the current period (code review fable 2026-12-09 #3).
        self.residual_ok = True
        # The length in months of the fiscal year the report closes: 12, or a
        # short year's own length (fiscal_period), which its annual report's
        # cumulative XBRL context covers (review fable 2026-12-12 P2).
        self.year_months = 12

    def open_basis(self, fiscal_q: int | None = None) -> bool:
        """Whether nothing says if the amounts are the quarter's or the
        cumulative ones (no "3개월" / "누적" header, no XBRL dates) in a report
        where the two differ -- a half-year, third-quarter or annual one."""
        return fiscal_q in (2, 3, 4) and self.bases(fiscal_q) == ("q", "ytd")

    def axis(self) -> str:
        """What the items are (review_agy 2 P1), apart from where they were read
        (`source`): "segment" (operating segments), "product", "region",
        "sales_type" (제품 / 상품 / 용역, 재화의 판매 / 용역의 제공) or "unknown".

        The names decide first -- regions and kinds of sale are what they are
        whatever table or XBRL axis lists them (기아's operating segments on
        SegmentsAxis are regions) -- then the evidence of the source: SegmentsAxis
        (xbrl, tag_segment), a 부문 / 사업 column of the business section and a
        table of the segment note are segments; ProductsAndServicesAxis, a
        product column and a note table captioned as product revenue are
        products. Whether a region breakdown may stand as the company's
        operating segments is another question: `is_segment_reading`."""
        if self.source == "single":
            return "segment"
        if self.source == "tag_region" or self.hint == "region" or self.geographic():
            return "region"
        if self.sales_types():
            return "sales_type"
        if self.source in ("xbrl", "tag_segment", "biz_segment", "html_segment"):
            return "segment"
        if self.source in ("biz_product", "tag_product", "html_product"):
            return "unknown" if self.entities() or self.customers() else "product"
        return "unknown"

    def bases(self, fiscal_q: int | None = None) -> tuple:
        """The revenue bases ("q", "ytd") the candidate may be checked against:
        its own period's only. A prior-period column has none; a 3-month figure
        is the cumulative one as well in the first quarter."""
        if self.when == "prev":
            return ()
        if self.months is not None:
            ytd_months = self.year_months if fiscal_q == 4 else 3 * (fiscal_q or 0)
            if self.months == 3:
                return ("q", "ytd") if fiscal_q == 1 or ytd_months == 3 else ("q",)
            return ("ytd",) if fiscal_q is None or self.months == ytd_months else ()
        if self.span == "q":
            return ("q", "ytd") if fiscal_q == 1 else ("q",)
        if self.span == "ytd":
            return ("ytd",)
        return ("q", "ytd")

    def sums(self) -> tuple[float, float]:
        s = sum(v for _, v in self.items)
        return s, s + sum(v for _, v in self.adjust)

    def geographic(self) -> bool:
        """Whether most items are regions (a geographic breakdown, which the
        segment note often shows next to the operating segments)."""
        names = [n.replace(" ", "") for n, _ in self.items]
        named = [n for n in names if not _REST_NAME.match(n)]
        geo = sum(1 for n in named if any(w in n for w in _GEO))
        return bool(named) and geo * 2 > len(named)

    def balance_items(self) -> bool:
        """Whether an item is a balance-sheet figure ("예금잔액", "차입금",
        "부채비율": a capital-management table that happened to add up to the
        quarter's revenue, HD현대일렉트릭 2025)."""
        return any(_BALANCE.search(n.replace(" ", "")) for n, _ in self.items)

    def account_items(self) -> bool:
        """Whether an item is an account of a results summary ("영업이익",
        "총자산", "당기순이익", "EBITDA"), not something sold."""
        return any(_ACCOUNT_NAME.search(n.replace(" ", "")) for n, _ in self.items)

    def net(self) -> bool:
        """Whether the items are external revenue as they stand: no adjustment
        rows to speak of (the same 1 % the screen calls gross)."""
        seg, with_adj = self.sums()
        return abs(with_adj - seg) <= abs(seg) * TOLERANCE

    def names(self) -> frozenset:
        return frozenset(normalise(n) for n, _ in self.items)

    def cost_items(self) -> bool:
        """Whether half the items or more are costs ("인건비", "상품매출원가",
        "감가상각비": an expenses-by-nature table, SK바이오사이언스 2021)."""
        costs = sum(1 for n, _ in self.items if _COST_NAME.search(n.replace(" ", "")))
        return bool(self.items) and costs * 2 >= len(self.items)

    def order_items(self) -> bool:
        """Whether the items are an order book ("수주잔고", "기초 / 수주 / 기말")."""
        names = [n.replace(" ", "") for n, _ in self.items]
        return any(_ORDER_NAME.search(n) for n in names) or \
            (bool(names) and sum(1 for n in names if _ROLL_NAME.match(n)) * 2 >= len(names))

    def customers(self) -> bool:
        """Whether half the items or more are customers ("주요고객 A사", "매출처 B")."""
        hits = sum(1 for n, _ in self.items if _CUSTOMER_NAME.search(n.replace(" ", "")))
        return bool(self.items) and hits * 2 >= len(self.items)

    def revenue_named(self) -> bool:
        """Whether most items are named as revenue ("제품매출", "용역수익")."""
        hits = sum(1 for n, _ in self.items if _REVENUE_NAME.search(n.replace(" ", "")))
        return bool(self.items) and hits * 2 > len(self.items)

    def not_revenue(self) -> bool:
        """Read from a table that is no revenue breakdown at all, whatever it adds up to."""
        return self.balance_items() or self.account_items() or self.cost_items() or self.order_items()

    def entities(self) -> bool:
        """Whether most items are companies (a breakdown by subsidiary)."""
        ents = sum(1 for n, _ in self.items if _ENTITY.search(n))
        return bool(self.items) and ents * 2 > len(self.items)

    def sales_types(self) -> bool:
        """Whether most items are kinds of sale (제품 / 상품 / 용역 / 기타), not
        business lines -- a breakdown the business section shows next to them."""
        def is_kind(name: str) -> bool:
            n = _REMARK.sub("", _WHITESPACE.sub("", name))
            return bool(n) and (n in _SALES_KINDS or not _KIND_WORDS.sub("", n) or bool(_TIMING.search(n)))
        kinds = sum(1 for n, _ in self.items if is_kind(n))
        return bool(self.items) and kinds * 2 > len(self.items)

    def check(self, revenue_q, revenue_ytd, fiscal_q: int | None = None):
        """(basis, residual) when the candidate reconciles with revenue, else None.
        A breakdown needs two items at least: a one-row table equal to the
        revenue tells nothing (the single-segment case is decided apart).
        Only the bases of the candidate's own period are tried (`bases`), a
        plain sum before one that needs a residual.

        The basis is None -- reconciled, period not settled -- when nothing
        says which period the table is for (`open_basis`) and it fits both the
        quarter's and the cumulative revenue (review_agy 2 P1): the company's
        first quarter being about nothing does not make each segment's so, and
        a guess would be differenced as if it were known. The amounts are kept
        as disclosed and nothing is derived from them. With the quarter not
        given, or in a first quarter (the two are one), the closer basis is
        taken as before."""
        best, hits = self._hits(revenue_q, revenue_ytd, fiscal_q)
        if best is None:
            return None
        if self.open_basis(fiscal_q) and len({h[3] for h in hits}) > 1:
            return None, best[4]
        return best[3], best[4]

    def fit(self, revenue_q, revenue_ytd, fiscal_q: int | None = None) -> tuple | None:
        """How closely the candidate reconciles (check's best hit): (0 for a
        plain sum / 1 for one that needs a residual, the gap to revenue as a
        share of it), or None when it does not reconcile."""
        best, _hits = self._hits(revenue_q, revenue_ytd, fiscal_q)
        return None if best is None else best[:2]

    def _hits(self, revenue_q, revenue_ytd, fiscal_q):
        """(the best hit, all hits) of check: hits are (kind, gap, order, basis, residual)."""
        if self.source != "single" and len(self.items) < 2:
            return None, []
        if self.not_revenue():
            return None, []
        _seg, with_adj = self.sums()
        hits = []
        for order, basis in enumerate(self.bases(fiscal_q)):
            rev = revenue_q if basis == "q" else revenue_ytd
            if not rev:
                continue
            if abs(with_adj - rev) <= abs(rev) * TOLERANCE:
                hits.append((0, abs(with_adj - rev) / abs(rev), order, basis, 0.0))
            elif self.total is not None and abs(self.total - rev) <= abs(rev) * TOLERANCE and len(self.items) >= 2 \
                    and abs(self.total - with_adj) <= abs(rev) * MAX_RESIDUAL_SHARE:
                hits.append((1, abs(self.total - rev) / abs(rev), order, basis, self.total - with_adj))
        return (min(hits) if hits else None), hits


def _checker(revenue_q, revenue_ytd, fiscal_q: int | None):
    """Candidate.check against one period's revenue, as a one-argument call."""
    def check(c: Candidate):
        return c.check(revenue_q, revenue_ytd, fiscal_q)
    return check


def choose(candidates: list[Candidate], revenue_q, revenue_ytd, fiscal_q: int | None = None):
    """(candidate, basis, residual, status) by plan 5-3; (None, None, 0, 'review')
    when there is nothing to choose from. `fiscal_q` (1-4) is the report's
    quarter: it tells which XBRL period is the cumulative one."""
    # Operating segments before a geographic breakdown of the same note, then
    # the order read (segment tables before product tables, the current period
    # first). A filer whose segments are regions still gets them when nothing
    # else reconciles.
    # Kinds of sale and lists of companies or customers last of all (review_agy
    # 2 P1): they are no operating segments, so any other breakdown that
    # reconciles is taken before them.
    rank = {"region": 1, "sales_type": 2, "unknown": 3}

    def key(c):
        return rank.get(c.axis(), 0), c.source == "html_product"
    candidates = sorted(candidates, key=key)
    check = _checker(revenue_q, revenue_ytd, fiscal_q)
    for i, c in enumerate(candidates):
        hit = check(c)
        if hit:
            # Of the readings of this rank that reconcile, the closest one (code
            # review fable 2026-12-09 #2): 삼성에스디에스 2025's first XBRL
            # table was 0.54 % off -- within the tolerance -- while its external
            # revenue table added up exactly; the first one was stored.
            c, hit = _closest(c, hit, [o for o in candidates[i + 1:] if key(o) == key(c)], check,
                              revenue_q, revenue_ytd, fiscal_q)
            rest = [o for o in candidates if o is not c]
            if hit[0] is None:
                c, hit = _settled_reading(c, hit, rest, check)
            if hit[0] is not None and not (c.net() and hit[1] == 0):
                c, hit = _net_reading(c, hit, rest, check)
            return c, hit[0], hit[1], "ok"
    # Nothing reconciles: the first reading of the current period is kept as a
    # mismatch. A prior-period column, a customer list or a cost table is not
    # the period's segments even as a mismatch.
    usable = [c for c in candidates if len(c.items) >= 2 and not c.not_revenue() and not c.customers()
              and c.bases(fiscal_q)]
    if usable:
        return usable[0], None, 0.0, "sum_mismatch"
    return None, None, 0.0, "review"


_SAME_GAP = 1e-6          # gaps to revenue closer than this (a share of it) are a tie: the order read decides


def _closest(first: Candidate, hit, others, check, revenue_q, revenue_ytd, fiscal_q):
    """(candidate, hit) of the reading among `first` and `others` (the same
    rank) that reconciles most closely: a plain sum before one that needs a
    residual, then the smaller gap to revenue; on a tie the first read."""
    best = (first.fit(revenue_q, revenue_ytd, fiscal_q), first, hit)
    for c in others:
        f = c.fit(revenue_q, revenue_ytd, fiscal_q)
        if f is None:
            continue
        if f[0] < best[0][0] or (f[0] == best[0][0] and f[1] < best[0][1] - _SAME_GAP):
            best = (f, c, check(c))
    return best[1], best[2]


def _settled_reading(first: Candidate, hit, others, check):
    """(candidate, hit) of a reading of the same breakdown (source, axis and
    segment names) whose period is stated, else `first` with its basis open:
    the same table shown once without a period mark and once under "3개월" /
    "누적" headers is settled by the marked one."""
    for c in others:
        if c.source != first.source or c.axis() != first.axis() or c.names() != first.names():
            continue
        h = check(c)
        if h and h[0] is not None:
            return c, h
    return first, hit


def is_segment_reading(c: Candidate, single: bool = False) -> bool:
    """Whether a reconciling table of the notes may be stored as the company's
    operating segments (review_agy 2 P1: adding up to the revenue says nothing
    about what a table lists).

    - Kinds of sale ("제품매출 / 기타매출", "재화의 판매 / 용역의 제공") never: the
      revenue note's split, which every company has.
    - Regions only from a table of the segment note itself (``html_segment``,
      or its tagged cells): where the note gives nothing but regions, they are
      the company's segment disclosure -- 기아 ("지역에 대한 공시" with
      intersegment eliminations per region, the only table of its note, also in
      the year it adds that it is one reportable segment), 금호타이어. They are
      stored with axis "region", so the screen never joins them to a year of
      business segments. Regions under a product caption (``html_product``:
      "국내 / 수출" of a product table) are a split of the sales, not segments.
    - A table captioned as product revenue (``html_product``) with product
      names stands in for the segments only without a single-segment statement
      (the only breakdown the notes give; with the statement the segment level
      is the one segment and the table goes to the product level).
    - Companies or customers under a product caption (axis "unknown"): never.
    """
    if c.source in ("xbrl", "tag_segment", "biz_segment", "single"):
        return True                                # SegmentsAxis / a 부문 column: segments whatever their names
    axis = c.axis()
    if axis == "segment":
        return True
    if axis == "region":
        return c.source in ("html_segment", "tag_region")
    if axis == "product":
        return not single
    return False


def _net_reading(first: Candidate, hit, others, check):
    """(candidate, hit) of the external-revenue reading of the same breakdown,
    else `first` as it is. A filer shows its segments gross with an elimination
    row and net in another table (or row); both reconcile, and which came first
    changed from report to report (review_agy 2-1: 현대차 gross, net, gross
    again, so nothing could be compared across the periods). The net one --
    items that add up to the revenue on their own -- is taken whenever it is
    there: same source, same kind of breakdown, same segment names, same basis.
    Other amounts, that is: the same table without its adjustment rows is not
    a net table (롯데쇼핑 2023: a 1.3 % reconciling item, both within the 1 %)."""
    amounts = sorted(v for _n, v in first.items)
    for c in others:
        if c.source != first.source or c.geographic() != first.geographic() \
                or not _same_members(c.names(), first.names()) \
                or not c.net() or sorted(v for _n, v in c.items) == amounts:
            continue
        h = check(c)
        if h and h[0] == hit[0] and h[1] == 0:
            return c, h
    return first, hit


def _same_members(a: frozenset, b: frozenset) -> bool:
    """Whether two readings name the same segments: the same names, or as many
    names each matched to one of the other's that contains it or that it
    contains -- a member renamed between two tables of one filing ("물류" /
    "물류서비스", 삼성에스디에스 2025; code review fable 2026-12-09 #2)."""
    if a == b:
        return True
    if len(a) != len(b):
        return False
    left = set(b)
    for n in sorted(a, key=len, reverse=True):
        match = next((m for m in sorted(left) if n and m and (n in m or m in n)), None)
        if match is None:
            return False
        left.discard(match)
    return True


def _op_fills(chosen: Candidate, basis: str | None, candidates, check, fiscal_q: int | None = None) -> dict:
    """{chosen item: (operating income, source)} for the chosen items that have
    none, from other readings of the same period, breakdown axis and names."""
    if chosen is None or chosen.source == "single" or basis is None:
        return {}
    keys = [normalise(n) for n, _ in chosen.items]
    if len(set(keys)) != len(keys):
        return {}                                  # two items of one name: no one-to-one mapping
    mine = dict(zip(keys, (n for n, _ in chosen.items)))
    amounts = dict(zip(keys, (v for _, v in chosen.items)))
    have = {normalise(n): v for n, v in chosen.ops.items() if v is not None}
    axis = chosen.axis()
    fills: dict = {}
    for c in candidates:
        if len(have) >= len(mine):
            break
        if c is chosen or not c.ops or basis not in c.bases(fiscal_q) or c.not_revenue() or c.axis() != axis:
            continue
        theirs = [normalise(n) for n, _ in c.items]
        if len(set(theirs)) != len(theirs) or not set(mine) <= set(theirs):
            continue                               # the names must map one to one
        if c.bases(fiscal_q) != (basis,):
            hit = check(c)
            same_amounts = all(abs(v - amounts[normalise(n)]) <= abs(amounts[normalise(n)]) * TOLERANCE
                               for n, v in c.items if normalise(n) in amounts)
            if not ((hit and hit[0] == basis) or same_amounts):
                continue
        ops = {normalise(n): v for n, v in c.ops.items() if v is not None and normalise(n) in mine}
        # A reading that disagrees with a value already there shows another
        # measure (segment profit before allocations...): nothing is taken from it.
        if any(abs(ops[k] - v) > max(abs(v) * TOLERANCE, 1.0) for k, v in have.items() if k in ops):
            continue
        for k, v in ops.items():
            if k not in have:
                have[k] = v
                fills[mine[k]] = (v, c.source)
    return fills


def enrich_ops(chosen: Candidate, basis: str | None, candidates, revenue_q, revenue_ytd,
               fiscal_q: int | None = None) -> dict:
    """{item: operating income} for the chosen reading's items that have none
    (review_agy P1-6: the business section's segment table lists revenue only,
    and it comes before the note), taken from other readings of the same
    period -- XBRL, tagged cells, the segment note. The revenue choice is not
    touched.

    Item by item (review_agy 2 P2): a reading that has the operating income of
    some segments only is completed, a value it has -- a real zero too -- is
    never replaced. The other reading must be of the same breakdown axis, its
    segment names the chosen ones one to one (normalised; it may list more),
    and of the same period for certain: its own period says so, it reconciles
    on the same basis, or its revenue per segment is the chosen one. A reading
    whose operating income disagrees with a value already there is left out
    whole; a name no reading has stays without operating income."""
    fills = _op_fills(chosen, basis, candidates, _checker(revenue_q, revenue_ytd, fiscal_q), fiscal_q)
    return {n: v for n, (v, _src) in fills.items()}


def fill_ops(chosen: Candidate, basis: str | None, candidates, revenue_q, revenue_ytd,
             fiscal_q: int | None = None) -> dict:
    """enrich_ops applied to `chosen`: the missing operating incomes are set
    and where each came from is kept in ``chosen.op_sources`` (stored as
    segment_rev.op_source). Returns {item: source} of what was filled."""
    fills = _op_fills(chosen, basis, candidates, _checker(revenue_q, revenue_ytd, fiscal_q), fiscal_q)
    for name, (v, src) in fills.items():
        chosen.ops[name] = v
        chosen.op_sources[name] = src
    return {n: src for n, (_v, src) in fills.items()}
