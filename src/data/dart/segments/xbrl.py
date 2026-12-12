"""Segment revenue from a report's XBRL package.

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import html
import io
import re
import zipfile

from data.dart import documents as docs
from data.dart.segments.base import (
    _ADJ_MEMBERS, _ADJ_NAMES, _OTHER_MEMBER, _OTHER_NAME,
)
from data.dart.segments.candidates import (
    Candidate,
)

_CTX = re.compile(r"<xbrli:context id=\"([^\"]+)\">(.*?)</xbrli:context>", re.S)
_DIM = re.compile(r"<xbrldi:explicitMember dimension=\"([^\"]+)\">([^<]+)</xbrldi:explicitMember>")
_PER = re.compile(r"<xbrli:(startDate|endDate|instant)>([^<]+)<")
_FACT = re.compile(r"<(ifrs-full:Revenue|ifrs-full:RevenueFromContractsWithCustomers|dart:OperatingIncomeLoss)\b"
                   r"([^>]*)>([^<]*)<")
_ATTR = re.compile(r"([\w:]+)=\"([^\"]*)\"")
_LABEL_DATES = re.compile(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})")


def _attrs(tag: str) -> dict:
    return dict(_ATTR.findall(tag))


def _labels(lab: str) -> dict:
    """{element id: Korean standard label} from a label linkbase (attributes
    in any order), without the "[구성요소]" / "[member]" mark of a member."""
    locs, arcs, labels = {}, {}, {}
    for m in re.finditer(r"<link:loc\b([^>]*)/?>", lab):
        a = _attrs(m.group(1))
        if "xlink:label" in a and "xlink:href" in a:
            locs[a["xlink:label"]] = a["xlink:href"].split("#")[-1]
    for m in re.finditer(r"<link:labelArc\b([^>]*)/?>", lab):
        a = _attrs(m.group(1))
        if "xlink:from" in a and "xlink:to" in a:
            arcs.setdefault(a["xlink:to"], a["xlink:from"])
    for m in re.finditer(r"<link:label\b([^>]*)>([^<]*)</link:label>", lab):
        a = _attrs(m.group(1))
        if not a.get("xlink:role", "").endswith("/label"):
            continue
        loc = arcs.get(a.get("xlink:label", ""))
        if loc in locs:
            text = re.sub(r"\s*\[[^\]]*\]$", "", html.unescape(m.group(2))).strip()
            labels.setdefault(locs[loc], text)
    return labels


def _months(start: str, end: str) -> int | None:
    """Length of an XBRL duration in whole months ("2025-01-01", "2025-06-30": 6)."""
    try:
        (y1, m1, d1), (y2, m2, d2) = ([int(x) for x in d[:10].split("-")] for d in (start, end))
    except ValueError:
        return None
    n = (y2 - y1) * 12 + (m2 - m1) + (1 if d2 >= d1 else 0)
    return n if n > 0 else None


def _read_package(zip_bytes: bytes):
    """(instance document text, Korean labels) of an XBRL package, None without an instance."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = zf.namelist()
        inst = next((n for n in names if n.endswith(".xbrl")), None)
        if inst is None:
            return None
        x = zf.read(inst).decode("utf-8", errors="replace")
        lab_name = next((n for n in names if n.endswith("lab-ko.xml")), None)
        labels = _labels(zf.read(lab_name).decode("utf-8", errors="replace")) if lab_name else {}
    return x, labels


def _segment_contexts(x: str, want: str) -> dict:
    """The contexts that say a segment: id -> (kind, member, start, end,
    family) with kind "segment" (the filer's own member), "adjust" (a
    reconciling item) or "other" (the standard "all other segments")."""
    contexts = {}
    for m in _CTX.finditer(x):
        dims = dict(_DIM.findall(m.group(2)))
        per = dict(_PER.findall(m.group(2)))
        if "startDate" not in per:
            continue
        cs = dims.pop("ifrs-full:ConsolidatedAndSeparateFinancialStatementsAxis", None)
        if cs and not cs.endswith(want):
            continue
        seg_axes = {k: v for k, v in dims.items()
                    if k in ("ifrs-full:SegmentsAxis", "ifrs-full:SegmentConsolidationItemsAxis")}
        if len(seg_axes) != len(dims) or not seg_axes:
            continue                               # another axis (products, regions...) or no segment at all
        entity = [v for v in seg_axes.values() if not v.startswith("ifrs-full:")]
        ifrs = [v.split(":")[1] for v in seg_axes.values() if v.startswith("ifrs-full:")]
        if entity:
            kind, member = "segment", entity[0]
            fam = re.search(r"Of([A-Za-z0-9]+?TableOf)Member$", member.split(":")[-1])
            family = fam.group(1) if fam else ""
        elif any(i in _ADJ_MEMBERS for i in ifrs):
            kind, member = "adjust", next(i for i in ifrs if i in _ADJ_MEMBERS)
            family = None                          # an adjustment belongs to whichever table it reconciles
        elif _OTHER_MEMBER in ifrs:
            kind, member = "other", f"ifrs-full:{_OTHER_MEMBER}"
            family = None                          # the standard member: of whichever table lists the segments
        else:
            continue                               # the segments' own subtotal
        contexts[m.group(1)] = (kind, member, per["startDate"], per["endDate"], family)
    return contexts


_CONTEXT_REF = re.compile(r"contextRef=\"([^\"]+)\"")
_NEGATIVE_SIGN = re.compile(r"sign=\"-\"")


def _segment_facts(x: str, contexts: dict, labels: dict) -> tuple[dict, dict, dict]:
    """The revenue and operating-income facts of the segment contexts:
    (by_period: (start, end, family) -> {"rev", "op"} by segment name,
    adjust: (start, end) -> {name: value}, other: (start, end) -> {"rev", "op"})."""
    by_period: dict = {}
    adjust: dict = {}
    other: dict = {}
    for m in _FACT.finditer(x):
        ref = _CONTEXT_REF.search(m.group(2))
        if not ref or ref.group(1) not in contexts:
            continue
        kind, member, start, end, family = contexts[ref.group(1)]
        val = docs._amount(m.group(3))
        if val is None:
            continue
        if _NEGATIVE_SIGN.search(m.group(2)):
            val = -val
        if kind == "adjust":
            name = _ADJ_NAMES.get(member, member)
            if m.group(1) != "dart:OperatingIncomeLoss":
                adjust.setdefault((start, end), {})[name] = val
            continue
        if kind == "other":
            what = "op" if m.group(1) == "dart:OperatingIncomeLoss" else "rev"
            mine = other.setdefault((start, end), {})
            if what not in mine or m.group(1) == "ifrs-full:Revenue":
                mine[what] = val
            continue
        slot = by_period.setdefault((start, end, family), {"rev": {}, "op": {}})
        name = labels.get(member.replace(":", "_"), member.split(":")[-1])
        if m.group(1) == "dart:OperatingIncomeLoss":
            slot["op"][name] = val
        elif name not in slot["rev"] or m.group(1) == "ifrs-full:Revenue":
            slot["rev"][name] = val              # Revenue wins over RevenueFromContractsWithCustomers
    return by_period, adjust, other


def xbrl_candidates(zip_bytes: bytes, fs_div: str, period_end: str | None = None) -> list[Candidate]:
    """Segment candidates of an XBRL package: one per period (3-month and
    cumulative) ending on the report's period end. `period_end` ('YYYY-MM',
    from the report name) is that end; without it the latest end in the
    package is taken. A package whose segment facts are all of other periods
    (only last year's comparatives) gives none (code review/codex.md
    2026-12-06 P0 4: last year's split was checked against this year's
    revenue and could pass)."""
    package = _read_package(zip_bytes)
    if package is None:
        return []
    x, labels = package
    contexts = _segment_contexts(x, "ConsolidatedMember" if fs_div == "CFS" else "SeparateMember")
    by_period, adjust, other = _segment_facts(x, contexts, labels)
    if not by_period:
        return []
    ends = {end for _s, end, _f in by_period}
    if period_end is not None:
        ends = {end for end in ends if end[:7] == period_end}
        if not ends:
            return []
    last_end = max(ends)
    other_name = labels.get(f"ifrs-full_{_OTHER_MEMBER}") or _OTHER_NAME
    out = []
    for (start, end, family), slot in sorted(by_period.items(), key=lambda kv: kv[0][0], reverse=True):
        if end != last_end or not slot["rev"]:
            continue
        adj = list(adjust.get((start, end), {}).items())
        # "All other segments" has the standard member whatever the table: each
        # table is read with it and, as it may belong to another table, without.
        readings = [(slot["rev"], slot["op"])]
        rest = other.get((start, end), {})
        if rest.get("rev") is not None and other_name not in slot["rev"]:
            ops = {**slot["op"], other_name: rest["op"]} if rest.get("op") is not None else slot["op"]
            readings.insert(0, ({**slot["rev"], other_name: rest["rev"]}, ops))
        # One table of segments (Hyundai shows gross and net revenue tables with
        # the same member names): each table on its own, with and without the
        # reconciling items; the check keeps the one that adds up -- the net
        # one when both do (choose).
        for rev, ops in readings:
            for with_adj in ((True, False) if adj else (False,)):
                out.append(Candidate("xbrl", list(rev.items()), adj if with_adj else [],
                                     label=f"{start}..{end} {family or ''}".strip(), ops=ops,
                                     months=_months(start, end)))
    return out
