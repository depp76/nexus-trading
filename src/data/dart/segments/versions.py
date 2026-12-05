"""Parser and slice versions of the segment readers (data.dart.segments).

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations


# Bumped whenever reading changes: cached results of another version are read again.
# XBRL and documents apart, so a change in document reading does not ask for the
# XBRL packages again (13: the business section, 2026-11-27; 14: review_codex 5 --
# order / cost / customer tables left out, the period of a column kept, a product
# sold by several segments added up). The XBRL result gained the period's length,
# which an older cached result gives through its label (_from_json): no bump.
# XBRL 13 / documents 17 (2026-11-27, review_agy): "all other segments" is a
# segment, account names and instant columns are no revenue, "&cr;" is a line
# break, tagged operating income. An XBRL result of the version before that
# already reconciles is kept (fetch_xbrl `accept`), and a document is read again
# from its saved slice (SLICE_VERSION), so neither bump asks DART for much.
# Documents 18 (2026-11-27, review_agy 2): "재화의 판매 / 용역의 제공" and the timing
# of recognition are kinds of sale (the business section's candidates are
# filtered by it); read again from the saved slices.
# Documents 19 (2026-12-04, docs/ui.md 8.84): of two business-section readings
# with the same amounts the product breakdown is kept (_unique_readings).
# Documents 20 (2026-12-06, docs/ui.md 8.93): more names of the consolidated total
# row ("연결후금액", "연결장부가액", ...), and the single-segment statement of the
# separate notes or the business section when the consolidated notes say nothing.
PARSER_VERSION = 13
PREVIOUS_PARSER_VERSION = 12
DOC_PARSER_VERSION = 20

# The saved slice of a document (slice_document): bumped only when the *places*
# read change (segment_spans, biz_spans, the tagged tables), not the reading.
SLICE_VERSION = 1
