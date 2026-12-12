"""The saved slice of a document: the places the segment readers use.

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import gzip
import logging
import os
import re

from data.dart.segments import versions
from data.dart.segments.tables import (
    doc_titles, segment_spans,
)
from data.dart.segments.business import (
    biz_spans,
)
from data.dart.segments.tags import (
    _TAG_CONTEXT, _tagged_tables,
)

logger = logging.getLogger(__name__)

# A document.xml is 3-15 MB and only the parsed candidates used to be kept, so
# every change of the readers asked DART for every document again (review_agy
# P1-5). What the readers look at is a small part: the business section's two
# sections, the places of the segment note (consolidated and separate), and the
# tagged tables with the text before them. That part is saved gzipped under
# cache/dart/seg_doc/ and a later parser version reads it instead of the API.
# The slice keeps every <TITLE> (the region finders go by them) and the kept
# parts in their order, each part whole, so the finders give the same regions
# on the slice as on the document.

_SLICE_MARK = re.compile(r"^<!--seg_slice v(\d+)-->")
_SLICE_CUT = "\n<!--cut-->\n"


# The last table opening and closing tag of a part, matched as `str.upper()`
# then `rfind` matched them (the tags' letters have no other case forms), without
# two upper-case copies of every part (code review/gemini.md 2026-12-12 P0).
_TABLE_OPEN = re.compile(r"<TABLE", re.I)
_TABLE_CLOSE = re.compile(r"</TABLE>", re.I)


def _last(pattern: re.Pattern, text: str) -> int:
    """Start of the last match of `pattern` in `text`, -1 when none (str.rfind)."""
    last = -1
    for m in pattern.finditer(text):
        last = m.start()
    return last


def slice_document(doc: str) -> str:
    """The parts of a document the segment readers use (see above), in order.
    The document's titles are scanned once (tables.doc_titles) and handed to
    the region finders."""
    titles = doc_titles(doc)
    spans = [(a, b) for a, b, _t in titles]
    spans += biz_spans(doc, titles)
    for consolidated in (True, False):
        spans += segment_spans(doc, consolidated, titles)
    spans += [(max(0, tm.start() - _TAG_CONTEXT), tm.end()) for tm in _tagged_tables(doc)]
    merged: list[list[int]] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    parts = []
    for a, b in merged:
        part = doc[a:b]
        # A part cut inside a table: closed, so it does not run on into the
        # next part's tables when the whole slice is scanned for tagged ones.
        if _last(_TABLE_OPEN, part) > _last(_TABLE_CLOSE, part):
            part += "</TABLE>"
        parts.append(part)
    return _SLICE_CUT.join(parts)


def _slice_path(cache_dir: str, rcept_no: str) -> str:
    return os.path.join(cache_dir, "seg_doc", rcept_no[:4], f"{rcept_no}.xml.gz")


def has_slice(cache_dir: str, rcept_no: str) -> bool:
    """Whether a receipt's slice is saved (reading it again asks DART nothing)."""
    return os.path.exists(_slice_path(cache_dir, rcept_no))


def load_slice(cache_dir: str, rcept_no: str) -> str | None:
    """The saved slice ("" when DART has no document for the receipt); None
    when there is none of this SLICE_VERSION or it cannot be read."""
    try:
        with gzip.open(_slice_path(cache_dir, rcept_no), "rt", encoding="utf-8") as f:
            text = f.read()
    except (OSError, EOFError, UnicodeDecodeError):       # gzip.BadGzipFile is an OSError
        return None
    m = _SLICE_MARK.match(text)
    if not m or int(m.group(1)) != versions.SLICE_VERSION:
        return None
    return text[m.end():]


def save_slice(cache_dir: str, rcept_no: str, text: str) -> None:
    path = _slice_path(cache_dir, rcept_no)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            f.write(f"<!--seg_slice v{versions.SLICE_VERSION}-->{text}")
        os.replace(tmp, path)
    except OSError:
        logger.warning("Could not cache DART document slice %s", path, exc_info=True)
