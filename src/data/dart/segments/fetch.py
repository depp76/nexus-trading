"""Fetching and caching a report's XBRL package and document for the segment readers.

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import io
import json
import logging
import os
import zipfile

from data.dart import documents as docs
from data.dart.client import DartApiError, is_no_file
from data.dart.segments import versions
from data.dart.segments.candidates import (
    Candidate,
)
from data.dart.segments.xbrl import (
    _LABEL_DATES, _months, xbrl_candidates,
)
from data.dart.segments.tables import (
    document_candidates, segment_regions,
)
from data.dart.segments.base import _SINGLE, _SPLIT
from data.dart.segments.business import (
    biz_candidates, biz_spans,
)
from data.dart.segments.tags import (
    tag_candidates,
)
from data.dart.segments.slices import (
    load_slice, save_slice, slice_document,
)

logger = logging.getLogger(__name__)


def _cache_path(cache_dir: str, kind: str, rcept_no: str, version: int = versions.PARSER_VERSION) -> str:
    return os.path.join(cache_dir, "segments", rcept_no[:4], f"{rcept_no}_{kind}_v{version}.json")


def _cached(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save(path, data) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        logger.warning("Could not cache DART segment data %s", path, exc_info=True)


def _to_json(cands):
    return [{"source": c.source, "items": c.items, "adjust": c.adjust, "total": c.total, "label": c.label,
             "ops": c.ops, "when": c.when, "span": c.span, "months": c.months, "hint": c.hint,
             **({} if c.residual_ok else {"residual_ok": False})} for c in cands]


def _from_json(data):
    out = []
    for d in data:
        months = d.get("months")
        if months is None and d["source"] == "xbrl":
            # A result cached before the period was kept (PARSER_VERSION is not
            # bumped for it, so no package is asked for again): the label has the dates.
            m = _LABEL_DATES.match(d.get("label", ""))
            months = _months(m.group(1), m.group(2)) if m else None
        c = Candidate(d["source"], [tuple(x) for x in d["items"]], [tuple(x) for x in d["adjust"]], d["total"],
                      d.get("label", ""), d.get("ops") or {}, d.get("when"), d.get("span"), months, d.get("hint"))
        c.residual_ok = d.get("residual_ok", True)
        out.append(c)
    return out


def _ends_in(data, period_end: str | None):
    """The cached candidates whose duration ends in `period_end` ('YYYY-MM')."""
    if period_end is None:
        return data
    out = []
    for d in data:
        m = _LABEL_DATES.match(d.get("label", ""))
        if m and m.group(2)[:7] == period_end:
            out.append(d)
    return out


def fetch_xbrl(client, rcept_no: str, reprt_code: str, fs_div: str, cache_dir: str, accept=None,
               period_end: str | None = None) -> list[Candidate]:
    """XBRL candidates of a filing; only the parsed result is cached (the
    package itself is up to ~1 MB). DART's "no file" answer counts as none.

    `accept(candidates) -> bool`: whether a result cached by the parser version
    before this one will do (it has no segments at all, or they reconcile). It
    is then kept as this version's, so a version that only adds a reading
    (13: "all other segments") asks DART again only for the packages whose
    result did not add up.

    `period_end` ('YYYY-MM', the report's period end): only candidates of
    durations ending then are returned (code review/codex.md 2026-12-06 P0 4).
    A cached result read before that rule whose candidates all end elsewhere
    is read again from the package."""
    path = _cache_path(cache_dir, f"xbrl_{fs_div}", rcept_no)
    data = _cached(path)
    if isinstance(data, list) and data and not _ends_in(data, period_end):
        data = None
    if data is None and accept is not None:
        old = _cached(_cache_path(cache_dir, f"xbrl_{fs_div}", rcept_no, versions.PREVIOUS_PARSER_VERSION))
        if isinstance(old, list) and old and not _ends_in(old, period_end):
            old = None
        if isinstance(old, list) and accept(_from_json(_ends_in(old, period_end))):
            data = old
            _save(path, data)
    if data is None:
        try:
            body = client.get_bytes("fnlttXbrl.xml", {"rcept_no": rcept_no, "reprt_code": reprt_code})
            data = _to_json(xbrl_candidates(body, fs_div, period_end))
        except DartApiError as e:
            if not is_no_file(e):
                raise                      # not an answer about the file: nothing cached, the period stays pending
            data = []
        except zipfile.BadZipFile as e:
            raise DartApiError("bad_reply", f"fnlttXbrl.xml of {rcept_no} is not a readable zip") from e
        _save(path, data)
    return _from_json(_ends_in(data, period_end))


def _single_elsewhere(doc: str) -> bool:
    """The single-segment statement outside the consolidated notes, for a
    document whose consolidated notes give nothing on segments: a group that
    states it in its separate notes only (메디톡스, 슈피겐코리아) or in the
    business section ("회사는 단일 사업부문으로", 풍원정밀) -- docs/ui.md 8.93."""
    for region in segment_regions(doc, False):
        if document_candidates(region)[1]:
            return True
    return any(_SINGLE.search(_SPLIT.sub("", docs._text(doc[a:b]))) for a, b in biz_spans(doc))


def fetch_document(client, rcept_no: str, fs_div: str, cache_dir: str, first_year: int | None = None) \
        -> tuple[list[Candidate], bool, list[Candidate], list[Candidate]]:
    """Document candidates of a filing: the segment note's, the single-segment
    flag, the business section's (biz_candidates) and the XBRL-tagged cells'
    (tag_candidates). The parsed result is cached per parser version, and the
    slice of the document the readers use (slice_document) once: a result of
    another version is read again from the slice, DART is asked only for a
    document that has none. `first_year`: the calendar year the report's
    period starts in (business.biz_candidates)."""
    path = _cache_path(cache_dir, f"doc_{fs_div}", rcept_no, versions.DOC_PARSER_VERSION)
    data = _cached(path)
    if data is None:
        doc = load_slice(cache_dir, rcept_no)
        if doc is None:
            try:
                body = client.get_bytes("document.xml", {"rcept_no": rcept_no})
                with zipfile.ZipFile(io.BytesIO(body)) as zf:
                    names = zf.namelist()
                    main = next((n for n in names if n == f"{rcept_no}.xml"), names[0])
                    doc = slice_document(docs.decode_document(zf.read(main)))
            except DartApiError as e:
                if not is_no_file(e):
                    raise
                doc = ""                   # DART has no document: an empty slice, not asked again
            except (zipfile.BadZipFile, IndexError, KeyError) as e:
                raise DartApiError("bad_reply", f"document.xml of {rcept_no} is not a readable zip") from e
            save_slice(cache_dir, rcept_no, doc)
        # Always read from the slice, so the first reading and a later one agree.
        cands, single = [], False
        for region in segment_regions(doc, fs_div == "CFS"):
            rc, rs = document_candidates(region)
            cands += rc
            single = single or rs
        if not cands and not single:
            single = _single_elsewhere(doc)
        data = {"cands": _to_json(cands), "single": single, "biz": _to_json(biz_candidates(doc, first_year)),
                "tags": _to_json(tag_candidates(doc, fs_div))}
        _save(path, data)
    return (_from_json(data["cands"]), bool(data["single"]), _from_json(data.get("biz") or []),
            _from_json(data.get("tags") or []))
