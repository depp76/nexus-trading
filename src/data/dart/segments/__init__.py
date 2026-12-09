"""Revenue by business segment (docs/dart_db_plan_2026-11-26.md 5, stage 4).

Sources, in plan 5-1 order:

1. ``xbrl``: the report's XBRL package (``fnlttXbrl.xml``). Revenue facts on an
   entity member of ``SegmentsAxis`` / ``SegmentConsolidationItemsAxis`` are
   segments; IFRS reconciling members (intersegment elimination, unallocated,
   material reconciling items) are adjustments. Member names come from the
   Korean label linkbase. Large filers tag these from about 2023 on.
   ``tag_segment`` / ``tag_region`` / ``tag_product`` (2026-11-27): the same
   facts as the document's value cells carry them (``ACODE`` / ``ACONTEXT``
   attributes of a filer that tags its notes, often not in the XBRL package --
   기아): read by member, whatever the table's layout, names from the table's
   labels (see "XBRL tags inside the document"). The tagged segments come
   right after the package, the tagged regions after the note's tables, the
   tagged products after the business section's product table.
2. ``html_segment``: the segment note of the report's document ("영업부문",
   "부문별 정보"), consolidated notes for a consolidated filer.
3. ``html_product``: a revenue table by product in that note -- what a filer
   with a single operating segment (SK하이닉스, 주성엔지니어링) discloses there.
   ``single``: a single segment and no usable breakdown: one segment equal to
   the company's revenue.

Tables have no fixed layout (segments as rows or columns, sub-columns under a
segment, one table per period or "3개월 | 누적" columns, totals, eliminations),
so every table near the note heading is read into *candidates* -- one per
plausible revenue row / column -- and the plan 5-3 check chooses: a candidate
is accepted when its segments plus adjustments (or the table's own total)
come within 1 % of the period's revenue in fin_std, the 3-month value
(basis ``q``) or the cumulative one (``ytd``). Adding up is a check of the
amounts only, so what a table lists and for which period is settled first
(review_codex 5, 2026-11-27): an order book, an expense table and a customer
list are told by the caption before the table, the header path and the item
names and never become candidates, and a candidate keeps its period (당기 /
전기, 3개월 / 누적, the XBRL dates) and is checked against that period's
revenue only. A table whose total matches but whose segment rows do not add up
(segments reported gross, "기타" not shown) gets the difference as a residual
adjustment row. Nothing matching: the first segment candidate is stored as
``sum_mismatch``; nothing read at all: ``review``.

review_agy (2026-11-27): when a gross reading (with elimination rows) and a
net one of the same segments both reconcile, the net one is taken (`choose`),
so a company does not change basis with the order of its tables; a chosen
reading without operating income gets it from another reading of the period
(`enrich_ops`); and the part of a document the readers look at is saved
(`slice_document`, cache/dart/seg_doc/), so a later parser version reads the
documents again without asking DART for them.

review_agy 2 (2026-11-27): what a breakdown lists is kept apart from where it
was read -- `Candidate.axis` (segment / product / region / sales_type /
unknown, stored as segment_rev.axis). Kinds of sale and, beside a
single-segment statement or under a product caption, regions are not stored as
the company's operating segments (`is_segment_reading`); a table that fits
both the quarter's and the cumulative revenue and names no period is stored
with basis NULL (`Candidate.check`), so nothing is differenced from it; and
operating income is filled in segment by segment (`fill_ops`).

Adjustment rows are stored with ``segment_code`` "_adj" (and "_residual" for a
computed difference), so the segments alone are ``segment_code NOT LIKE '_%'``.
``segment_map`` gets a draft row per new segment name (``note = 'auto'``,
normalised name as the code, the fiscal years it was seen); rows a user edits
(any other note) are left alone (plan 5-4).
"""
from data.dart.segments import versions
from data.dart.segments.base import (
    TOLERANCE, MAX_RESIDUAL_SHARE, is_total, _NOT_REVENUE, normalise, _clean,
)
from data.dart.segments.candidates import (
    Candidate, choose, is_segment_reading, enrich_ops, fill_ops,
)
from data.dart.segments.xbrl import (
    xbrl_candidates,
)
from data.dart.segments.tables import (
    MAX_REGIONS, segment_regions, segment_spans, segment_region, table_candidates, document_candidates,
)
from data.dart.segments.business import (
    biz_regions, biz_spans, biz_table_candidates, biz_candidates, is_product_breakdown, choose_biz,
)
from data.dart.segments.tags import (
    parse_tag_context, tag_table_candidates, tag_candidates,
)
from data.dart.segments.slices import (
    slice_document, has_slice, load_slice, save_slice,
)
from data.dart.segments.fetch import (
    _cache_path, _save, _to_json, _from_json, fetch_xbrl, fetch_document,
)
from data.dart.segments.storage import (
    store_segments, _segment_code, unmatched_codes, single_segment, record_fetch,
)
from data.dart.segments.decide import choose_products, choose_segments, fetch_detail, tagged

# The names other modules and the tests reach through the package. The version constants
# are read as ``segments.versions.NAME`` so that a changed value is seen by every reader.
__all__ = [
    "versions", "TOLERANCE", "MAX_RESIDUAL_SHARE", "is_total", "_NOT_REVENUE", "normalise", "_clean", "Candidate",
    "choose", "is_segment_reading", "enrich_ops", "fill_ops", "xbrl_candidates", "MAX_REGIONS", "segment_regions",
    "segment_spans", "segment_region", "table_candidates", "document_candidates", "biz_regions", "biz_spans",
    "biz_table_candidates", "biz_candidates", "is_product_breakdown", "choose_biz", "parse_tag_context",
    "tag_table_candidates", "tag_candidates", "slice_document", "has_slice", "load_slice", "save_slice", "_cache_path", "_save",
    "_to_json", "_from_json", "fetch_xbrl", "fetch_document", "store_segments", "_segment_code", "unmatched_codes",
    "single_segment", "record_fetch",
    "choose_products", "choose_segments", "fetch_detail", "tagged",
]
