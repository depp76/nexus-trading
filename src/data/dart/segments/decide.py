"""Which of a period's readings is stored: the segment level and the product level.

Part of data.dart.segments; the package docstring describes the whole reader.
No database and no network: the sync job (data.dart.sync) fetches the readings
and stores what these functions choose."""
from __future__ import annotations

from data.dart.segments.business import choose_biz, is_product_breakdown
from data.dart.segments.candidates import Candidate, choose, is_segment_reading
from data.dart.segments.storage import single_segment


def tagged(cands, source: str, rq, ry, q):
    """(candidate, basis, residual) of the tagged breakdown of one kind that
    reconciles with revenue, or None."""
    c, basis, residual, status = choose([c for c in cands if c.source == source], rq, ry, q)
    return (c, basis, residual) if status == "ok" else None


def choose_segments(xc, dc, single, bc, tc, rq, ry, q, reprt) -> tuple:
    """The segment level of one period from its readings (XBRL `xc`, note
    tables `dc` with the single-segment statement, business section `bc`,
    tagged cells `tc`): (chosen, basis, residual, status, note_product) --
    the last is the notes' product table when it reconciles, the product
    level's last resort."""
    chosen, basis, residual, status = choose(xc, rq, ry, q)
    # The document is read for every period (user direction 2026-11-27):
    # the segment level is XBRL, else the document's XBRL-tagged segments,
    # else the business section's segment table, else the segment note
    # (what its table lists permitting: is_segment_reading), else the
    # tagged regions, else the single segment; the business
    # section's product table (else the tagged products), when it adds up,
    # is kept beside it at the product level. Tagged cells say what they
    # are whatever the table's layout (2026-11-27), so the tagged segments
    # come before the table readers; a region breakdown stays the last
    # resort, as it is among the note's tables.
    note_product = None
    if status != "ok":
        hit = tagged(tc, "tag_segment", rq, ry, q)
        if hit is not None:
            chosen, basis, residual = hit
            status = "ok"
    biz = choose_biz(bc, rq, ry, source="biz_segment", fiscal_q=q) if status != "ok" else None
    if biz is not None:
        chosen, basis, residual = biz
        status = "ok"
    elif status != "ok":
        d_chosen, d_basis, d_residual, d_status = choose(dc, rq, ry, q)
        d_ok = d_status == "ok"
        if d_ok and d_chosen.source == "html_product":
            # The notes' product table: the product level's last resort
            # (when it lists products -- is_product_breakdown in choose_products).
            note_product = (d_chosen, d_basis, d_residual)
        # Adding up to the revenue does not make a table the operating
        # segments (review_agy 2 P1, is_segment_reading): kinds of sale
        # never are, regions only as the segment note's own table (기아;
        # stored with axis "region"), a product table only without the
        # single-segment statement (the only breakdown the notes give; its
        # axis says "product").
        if d_ok and is_segment_reading(d_chosen, single):
            chosen, basis, residual, status = d_chosen, d_basis, d_residual, d_status
        elif (region := tagged(tc, "tag_region", rq, ry, q)) is not None:
            chosen, basis, residual = region
            status = "ok"
        elif single or (d_ok and chosen is None):
            # A single segment by the company's own statement (review_codex 5
            # P1), or by what its notes show: a table of kinds of sale or of
            # regions under a product caption that makes up the whole revenue
            # and no segment table at all. An XBRL reading that did not add
            # up (`chosen`) is kept as the mismatch it is instead.
            chosen, basis = single_segment(rq, ry, reprt)
            residual, status = 0.0, "ok"
        elif not d_ok and status != "sum_mismatch" and d_status == "sum_mismatch":
            chosen, basis, residual, status = d_chosen, d_basis, d_residual, d_status
    return chosen, basis, residual, status, note_product


def choose_products(bc, tc, note_product, rq, ry, q):
    """The product level: the business section's product table first (user
    direction 2026-11-27), else the tagged products, else the notes'
    product table when it lists products (not regions, kinds of sale or
    companies). (candidate, basis, residual) or None."""
    product = choose_biz(bc, rq, ry, source="biz_product", fiscal_q=q)
    if product is None:
        product = tagged([c for c in tc if is_product_breakdown(c)], "tag_product", rq, ry, q)
    if product is None and note_product is not None and is_product_breakdown(note_product[0]):
        product = note_product
    return product


def fetch_detail(chosen: Candidate | None, basis, status: str, product) -> str:
    """seg_fetch.detail: what was read apart from the check."""
    detail = chosen.label if chosen is not None else ""
    if chosen is not None and chosen.source != "single":
        # The axis, a period the table does not settle, and how many
        # segments have an operating income.
        have = sum(1 for n, _v in chosen.items if chosen.ops.get(n) is not None)
        detail = (f"{detail} | axis {chosen.axis()}{'' if basis or status != 'ok' else ' | basis open'}"
                  f" | op {have}/{len(chosen.items)}")
    if product is not None:
        detail = f"{detail} | product: {product[0].label}".strip(" |")
    return detail
