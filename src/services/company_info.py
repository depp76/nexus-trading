"""services/company_info.py — the MA chart's 기업 정보 tab for the web (docs/ui.md 8.34, 8.98;
the desktop's ui/dialogs/stock_financials.py StockFinancialsTab).

One KOSPI / KOSDAQ stock's DART results and revenue by segment, as text, numbers and
color names the page draws without working anything out: the basis line, the four KPI
cards, and for the quarterly and the annual view the results chart (revenue bars,
operating margin line), its hover lines and table, and the segment chart and table on
the same periods for each breakdown (products, segments). The numbers are
services.dart_financials' (the desktop's), the layout rules the tab's: the newest
fiscal year and the four before it (YEARS_SHOWN), every period in its own currency's
unit in the tables, the chart on the newest period's currency only, at most eight
segment colors and the rest summed.

Colors are names the page maps onto its theme: "loss", "profit", "muted", "empty",
"ok", "warn", or None for the plain text color. Reads dart.db read-only through
data_fetcher.company_financials (a local query); no Qt.
"""
from __future__ import annotations

from data_fetcher import company_financials
from i18n import tr
from services import dart_financials as fm

YEARS_SHOWN = 5                 # fiscal years in both views, the newest included (docs/ui.md 8.83)
SEGMENT_COLORS = 8              # theme SERIES_PALETTE's length: the rest are summed (8.98)
HOVER_MAX_ITEMS = 10
_CHECK_COLOR = {"ok": "ok", "sum_mismatch": "warn", "review": "empty", "na": "empty", "basis_unknown": "warn"}


def _pct(v, digits: int = 1) -> str:
    return "—" if v is None else f"{v * 100:+.{digits}f}%"


def _sign_color(v) -> str | None:
    if v is None:
        return "empty"
    return "profit" if v > 0 else "loss" if v < 0 else "muted"


def _amt(v, div) -> str:
    return "—" if v is None else f"{v / div:,.0f}"


def _loss(v) -> str | None:
    return "loss" if (v or 0) < 0 else None


def _period_label(r: dict, mode: str) -> str:
    if mode == "q":
        return f"{r['fiscal_year']} {r['fiscal_q']}Q"
    if r.get("partial_q"):
        return tr(f"{r['fiscal_year']} {r['partial_q']}Q누적", f"{r['fiscal_year']} Q{r['partial_q']} YTD")
    return str(r["fiscal_year"])


def quarter_ticks(keys) -> list[str]:
    """Q1-Q4 under every quarter, the year on a second line under its first quarter (or
    the first column) -- the desktop's quarter_tick_labels (docs/ui.md 8.82)."""
    return [f"Q{fq}\n{fy}" if fq == 1 or x == 0 else f"Q{fq}" for x, (fy, fq) in enumerate(keys)]


def _note(r: dict, unit_note: str) -> dict:
    parts = [unit_note] if unit_note else []
    if r.get("basis_changed"):
        parts.append(tr("기준 변경", "basis changed"))
    if r.get("annual_restated"):
        parts.append(tr("연간 재작성", "annual restated"))
    if r.get("unit_suspect"):
        parts.append(tr("단위 오류", "unit error"))
    color = None
    turn = r.get("turn")
    if turn in fm.TURN_LABELS:
        parts.append(tr(*fm.TURN_LABELS[turn]))
        color = "profit" if turn == "turn_profit" else "loss"
    if r.get("corrected"):
        parts.append(tr("ⓡ 정정", "ⓡ corrected"))
    text = " ".join(parts)
    tip = (text + (tr("\nⓡ 정정보고서 반영", "\nⓡ corrected report") if r.get("corrected") else "")) if text else ""
    return {"text": text, "color": color, "tip": tip, "align": "left"}


def _basis(quarters: list) -> str:
    b = fm.basis_report(quarters)
    kind = {"CFS": tr("연결", "consolidated"), "OFS": tr("별도", "separate")}.get(b.get("fs_div"), "")
    report = {1: tr("1분기보고서", "Q1 report"), 2: tr("반기보고서", "half-year report"),
              3: tr("3분기보고서", "Q3 report"), 4: tr("사업보고서", "annual report")}[b["fiscal_q"]]
    return tr(f"기준 {b['fiscal_year']} {report} · 접수 {b['rcept_dt']} · {kind}",
              f"Basis {b['fiscal_year']} {report} · received {b['rcept_dt']} · {kind}")


def _kpis(quarters: list) -> list:
    """The four cards (StockFinancialsTab._build_kpis)."""
    k = fm.kpis(quarters)
    last = k["last"]
    fy, fq = k["quarter"]
    div, _ko, _en = fm.unit_of(last["currency"])
    q = f"{fy} {fq}Q"
    cards = []
    if last["revenue"] is None:
        issue = fm.derived_issue(last)
        cards.append({"label": tr(f"매출 · {q}", f"Revenue · {q}"), "value": "—", "color": "empty",
                      "help": issue or tr("금융업: 매출 해당 없음", "Financial filer: no revenue line")})
    else:
        cards.append({"label": tr(f"매출 · {q}", f"Revenue · {q}"), "value": _amt(last["revenue"], div), "color": None,
                      "help": f"YoY {_pct(last['revenue_yoy'])} · QoQ {_pct(last['revenue_qoq'])}"})
    margin = "" if last["op_margin"] is None else f" ({last['op_margin'] * 100:.1f}%)"
    mchg = k["margin_change"]
    mtxt = "" if mchg is None else tr(f" · 이익률 {mchg * 100:+.1f}%p", f" · margin {mchg * 100:+.1f}pp")
    cards.append({"label": tr(f"영업이익 · {q}", f"Operating income · {q}"),
                  "value": _amt(last["op_income"], div) + margin, "color": _loss(last["op_income"]),
                  "help": f"YoY {_pct(last['op_yoy'])}{mtxt}"})
    ni = tr("지배주주순이익", "Owners' net income") if last["net_is_owners"] else tr("순이익", "Net income")
    cards.append({"label": f"{ni} · {q}", "value": _amt(last["net_income"], div), "color": _loss(last["net_income"]),
                  "help": f"YoY {_pct(last['net_yoy'])} · QoQ {_pct(last['net_qoq'])}"})
    if k["ttm"] is None:
        cards.append({"label": tr("최근 4분기 합계 매출", "Revenue, last 4 quarters"), "value": "—", "color": "empty",
                      "help": ""})
    else:
        cards.append({"label": tr("최근 4분기 합계 매출", "Revenue, last 4 quarters"), "value": _amt(k["ttm"], div),
                      "color": None,
                      "help": tr(f"직전 4분기 대비 {_pct(k['ttm_growth'])}",
                                 f"vs the 4 quarters before {_pct(k['ttm_growth'])}")})
    return cards


def _results(quarters: list, mode: str) -> tuple[dict, list]:
    """The results chart, hover lines and table of one view; also the period keys the
    segment section is laid on."""
    first_fy = quarters[-1]["fiscal_year"] - YEARS_SHOWN + 1
    if mode == "q":
        rows = [q for q in quarters if q["fiscal_year"] >= first_fy]
        keys = [(r["fiscal_year"], r["fiscal_q"]) for r in rows]
        ticks = quarter_ticks(keys)
    else:
        rows = [r for r in fm.annual_rows(quarters) if r["fiscal_year"] >= first_fy]
        keys = [(r["fiscal_year"], r["partial_q"] or 4) for r in rows]
        ticks = [_period_label(r, mode) for r in rows]
    base = (rows[-1]["currency"] or "KRW") if rows else "KRW"
    div, unit_ko, unit_en = fm.unit_of(base)
    bars, margins, hover, periods = [], [], [], []
    other = False
    for r in rows:
        own_div, own_ko, own_en = fm.unit_of(r["currency"])
        same = (r["currency"] or "KRW") == base
        other = other or not same
        mark = None
        if r["revenue"] is None:
            mark = (tr("단위 오류", "Unit error") if r.get("unit_suspect")
                    else tr("계산 불가", "No Q4") if mode == "q" and r.get("q3_unit_suspect")
                    else tr("연간 재작성", "Annual restated") if mode == "q" and r.get("annual_restated") else None)
        hatched = bool(fm.derived_issue(r)) if mode == "q" else bool(r.get("partial_q"))
        bars.append({"value": r["revenue"] / div if (same and r["revenue"] is not None) else None,
                     "loss": (r["op_income"] or 0) < 0, "hatched": hatched, "mark": mark if same else None})
        margins.append(r["op_margin"] * 100 if r["op_margin"] is not None else None)
        label = _period_label(r, mode)
        lines = [label + ("†" if r.get("derived") else "")]
        if not same:
            lines.append(tr(f"단위 {own_ko}", f"Unit {own_en}"))
        lines.append(tr("매출 ", "Revenue ") + _amt(r["revenue"], own_div) + f"  YoY {_pct(r['revenue_yoy'], 0)}")
        lines.append(tr("영업이익 ", "Op. income ") + _amt(r["op_income"], own_div) + f"  YoY {_pct(r['op_yoy'], 0)}")
        if r["op_margin"] is not None:
            lines.append(tr("영업이익률 ", "Op. margin ") + f"{r['op_margin'] * 100:.1f}%")
        issue = fm.derived_issue(r) if mode == "q" else None
        if issue:
            lines.append((tr("빗금: ", "Hatched: ") if r["revenue"] is not None else tr("빈칸: ", "Empty: ")) + issue)
        hover.append(lines)
        tips = []
        if r.get("derived"):
            tips.append(tr("† 4분기 = 사업보고서 연간값 − 3분기 누적(계산값)",
                           "† Q4 = annual report total − Q3 cumulative (derived)"))
        if r.get("lookahead"):
            tips.append(tr("‡ 사업보고서 이후 정정된 3분기로 계산한 값",
                           "‡ derived from a Q3 corrected after the annual report"))
        periods.append({"label": label + ("†" if r.get("derived") else "") + ("‡" if r.get("lookahead") else ""),
                        "tip": "\n".join(tips)})
    owners = any(q.get("net_is_owners") for q in quarters)
    names = [tr("매출", "Revenue"), "YoY", tr("영업이익", "Op. income"), "YoY", tr("이익률", "Margin"),
             tr("지배순이익", "Owners' NI") if owners else tr("순이익", "Net income"), "YoY",
             tr("비고", "Notes"), tr("접수일", "Received")]
    columns = []
    for r in rows:
        own_div, own_ko, own_en = fm.unit_of(r["currency"])
        unit_note = tr(f"단위 {own_ko}", f"unit {own_en}") if (r["currency"] or "KRW") != base else ""
        columns.append([
            {"text": _amt(r["revenue"], own_div), "color": None},
            {"text": _pct(r["revenue_yoy"], 0), "color": _sign_color(r["revenue_yoy"])},
            {"text": _amt(r["op_income"], own_div), "color": _loss(r["op_income"])},
            {"text": _pct(r["op_yoy"], 0), "color": _sign_color(r["op_yoy"])},
            {"text": "—" if r["op_margin"] is None else f"{r['op_margin'] * 100:.1f}%", "color": _loss(r["op_margin"])},
            {"text": _amt(r["net_income"], own_div), "color": _loss(r["net_income"])},
            {"text": _pct(r["net_yoy"], 0), "color": _sign_color(r["net_yoy"])},
            _note(r, unit_note),
            {"text": r["rcept_dt"], "color": "muted", "align": "center"},
        ])
    table = [{"name": name, "sub": name == "YoY", "cells": [col[i] for col in columns]}
             for i, name in enumerate(names)]
    view = {"periods": periods, "ticks": ticks, "unit": tr(f"매출 ({unit_ko})", f"Revenue ({unit_en})"),
            "chart_note": tr("차트: 통화가 다른 기간 제외", "Chart: other-currency periods left out") if other else "",
            "bars": bars, "margins": margins, "hover": hover, "table": table}
    return view, keys


def _segments(data: dict, mode: str, keys: list, level: str, ticks: list) -> dict:
    """One breakdown on the results' periods (StockFinancialsTab._refresh_segments)."""
    sv = fm.segment_view(data, mode=mode, level=level, keys=keys)
    cols, segs = sv["columns"], sv["segments"]
    div, unit_ko, unit_en = fm.unit_of(sv["currency"])
    annual = mode != "q"
    labels = [c["label"] + ("*" if c["gross"] else "") for c in cols]
    series = [{"name": s["name"], "color": i, "values": [None if v is None else v / div for v in s["values"]]}
              for i, s in enumerate(segs[:SEGMENT_COLORS])]
    rest = segs[SEGMENT_COLORS:]
    if rest:
        sums = []
        for vals in zip(*(s["values"] for s in rest)):
            have = [v for v in vals if v is not None]
            sums.append(sum(have) / div if have else None)
        series.append({"name": tr(f"외 {len(rest)}개", f"{len(rest)} others"), "color": -1, "values": sums})
    rows = []
    for i, s in enumerate(segs):
        cells = []
        for v, g, sh in zip(s["values"], s["yoy"], s["shares"]):
            second = [f"{sh * 100:.0f}%"] if sh is not None else []
            if g is not None:
                second.append(_pct(g, 0))
            cells.append({"text": "—" if v is None else f"{v / div:,.0f}", "sub": " · ".join(second),
                          "color": _sign_color(g) if g is not None else None})
        if annual:
            cells.append({"text": _pct(s["cagr"]), "sub": "", "color": _sign_color(s["cagr"])})
        rows.append({"name": s["name"], "color": i if i < SEGMENT_COLORS else -1, "cells": cells})
    check = []
    for c in cols:
        label = tr(*fm.CHECK_LABELS.get(c["status"], (c["status"], c["status"]))) if c["status"] else ""
        if c.get("source") == "single":
            label = tr("단일부문", "Single segment")
        axis = fm.axis_label(c)
        if axis and c["status"]:
            label = f"{label} · {axis}"
        tip = ""
        if c["status"] == "basis_unknown":
            tip = tr("표가 3개월·누적 중 어느 기간인지 밝히지 않아 분기 환산과 증감 계산에서 뺍니다.",
                     "The table does not say whether it is 3-month or cumulative, "
                     "so no quarter split or growth is derived.")
        elif axis:
            tip = tr(f"분류 기준({axis})이 다른 기간과는 증감을 계산하지 않습니다.",
                     f"Broken down by {axis}; no growth is computed against a period on another axis.")
        check.append({"text": label, "color": _CHECK_COLOR.get(c["status"], "empty"), "tip": tip})
    hover = []
    for idx, label in enumerate(labels):
        lines = [label]
        for s in segs:
            v, sh, g = s["values"][idx], s["shares"][idx], s["yoy"][idx]
            if v is None:
                continue
            extra = " · ".join(x for x in ((f"{sh * 100:.0f}%" if sh is not None else ""),
                                           (_pct(g, 0) if g is not None else "")) if x)
            lines.append(f"{s['name']} {_amt(v, div)}" + (f"  {extra}" if extra else ""))
        if len(lines) == 1:
            lines.append(tr("사업부 자료 없음", "no segment data"))
        elif len(lines) - 1 > HOVER_MAX_ITEMS:
            more = len(lines) - 1 - HOVER_MAX_ITEMS
            lines = [*lines[:HOVER_MAX_ITEMS + 1], tr(f"외 {more}개", f"+{more} more")]
        hover.append(lines)
    return {"has_values": sv["has_values"], "unit": tr(f"매출 ({unit_ko})", f"Revenue ({unit_en})"),
            "headers": [*labels, *([tr("연평균", "CAGR")] if annual else [])],
            "ticks": ticks if mode == "q" else labels,
            "partial": [bool(c["partial"]) for c in cols],
            "series": series, "rows": rows, "check": check, "hover": hover}


def company_info(ticker: str) -> dict:
    """GET /api/company-info: {"status": "ok" | "empty" | "unsupported", "message", ...}.
    "ok" carries "basis", "unit", "kpis", "levels", "level" (the default breakdown) and
    "views": {"q" | "y": {results..., "segments": {level: ...}}}. Raises what the read
    raises (the route answers 503)."""
    data = company_financials(ticker)
    if data and (data.get("company") or {}).get("unsupported"):
        return {"status": "unsupported", "message": tr(
            "결산 주기가 12개월이 아닌 회사(6 · 3개월 결산 리츠 등)는 DART 재무 데이터를 지원하지 않습니다.",
            "Companies whose fiscal year is not twelve months long (REITs closing every six or three months) "
            "are not supported.")}
    if not data or not data.get("rows"):
        return {"status": "empty", "message": tr(
            "이 종목의 DART 재무 데이터가 아직 없습니다. DART 수집기가 모으는 중입니다.",
            "No DART financials for this stock yet; the DART collector is gathering them.")}
    quarters = fm.quarter_rows(data)
    _div, unit_ko, unit_en = fm.unit_of(fm.basis_report(quarters).get("currency"))
    default = fm.segment_view(data)
    levels = default["levels"] if default["columns"] else []
    views = {}
    for mode in ("q", "y"):
        view, keys = _results(quarters, mode)
        view["segments"] = {lv: _segments(data, mode, keys, lv, view["ticks"]) for lv in levels}
        views[mode] = view
    return {"status": "ok", "message": "", "basis": _basis(quarters), "unit": tr(f"단위 {unit_ko}", f"Unit {unit_en}"),
            "kpis": _kpis(quarters), "levels": levels, "level": default["level"] if levels else None,
            "views": views}
