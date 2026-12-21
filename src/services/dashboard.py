"""services/dashboard.py — the Dashboard's screen as data (docs/ui.md 8.76), Qt-free:
what ui/dashboard_tab.py writes into its strips, for the web page to draw.

The figures are portfolio.dashboard_calc's and services.asset_kpis' -- the ones the
desktop Dashboard shows -- so this module only lays them out: the two market strips
(8.116, 8.140) cell by cell with their texts, signs and tooltips, the asset KPI
strips, and the three charts' series. When a rule of ui/dashboard_tab.py changes
before that screen is retired, change it here too.

The language switch does not reload this module: tr() is called inside functions only.
"""
from __future__ import annotations

from i18n import tr
from portfolio.dashboard_calc import (
    as_of_label, asset_series, breadth_sign, breadth_tip, change_digits, composition, equal_weight_tip,
    foreign_tip, format_breadth, format_change, format_eok, format_price, futures, futures_tip, hy_oas_tip,
    market_cards, mwr_series, pbr_tip, perf_series, program_tip, pulse, yield_curve,
)
from services import asset_kpis

# ui/dashboard_tab.py _MARKET_ROWS: one strip a country, groups of cells, None an empty cell.
MARKET_ROWS = ((("^KS11", "^KQ11", None), ("VKOSPI", "KRW=X", "KR3YT"),
                ("breadth", "foreign", "institutional", "futures", "program")),
               (("^GSPC", "^IXIC", "^DJI"), ("^VIX", "DX-Y.NYB", "^TNX"), ("curve", "^SOX", "CL=F")))
# ui/dashboard_charts.py AXIS_START: the weekly charts' first month.
AXIS_START = "2025-01-01"


def pulse_labels() -> dict:
    return {"breadth": tr("상승 비율 KS · KQ", "Advancers KS · KQ"),
            "foreign": tr("외국인 억 KS · KQ", "Foreign KS · KQ"),
            "institutional": tr("기관 억 KS · KQ", "Institutions KS · KQ"),
            # Was "K200 선물 억 외 · 기", cut at the cell's 138 px (8.218); the tooltip names KOSPI 200.
            "futures": tr("선물 억 외 · 기", "Futures F · I"),
            "program": tr("프로그램 억 KS · KQ", "Program KS · KQ"),
            "curve": "Yield Curve"}


def _sign(v) -> int:
    return (v > 0) - (v < 0) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _lines(*texts) -> str:
    return "\n".join(t for t in texts if t)


def _index_cells(rows: list) -> dict:
    """{ticker: cell} for the index cards (DashboardTab._render_market)."""
    cells = {}
    for card in market_cards(rows):
        change = card["change"]
        change_tip = {"bp": tr("1거래일 변화 (bp)", "One-session change (bp)"),
                      "abs": tr("1거래일 변화 (포인트 · 달러)", "One-session change (points / dollars)")}.get(
            card["mode"], tr("1거래일 등락률", "One-session change"))
        # A close-only index (VKOSPI) names its session in the caption and the
        # tooltips, so a past close is not read as a live figure (8.122).
        day = as_of_label(card)
        close_tip = tr(f"{card['as_of']} 종가", f"{card['as_of']} close") if day else ""
        cells[card["ticker"]] = {
            "key": card["ticker"], "kind": "index", "label": card["label"],
            "caption": (card["label"] + (f" · {day}" if day else "")).upper(),
            "value": format_price(card), "sub": format_change(card),
            # 8.73: colored on the change as shown, so "+0.0bp" stays plain.
            "sub_sign": _sign(round(change, change_digits(card))) if change is not None else 0,
            "value_tip": close_tip, "sub_tip": _lines(change_tip, close_tip),
            "tip": tr(f"{card['label']} 이평 차트 보기", f"Open the {card['label']} MA chart")}
    # The index PBRs, the S&P 500 equal-weight gap and the HY spread (8.108, 8.110).
    for ticker in ("^KS11", "^KQ11"):
        cells[ticker]["value_tip"] = pbr_tip(rows, ticker)
    cells["^GSPC"]["value_tip"] = equal_weight_tip(rows)
    cells["^TNX"]["value_tip"] = hy_oas_tip(rows)
    return cells


def _pulse_cells(rows: list) -> dict:
    """The KOSPI · KOSDAQ breadth and flow cells (DashboardTab._render_pulse): two
    numbers a cell, each with its own sign."""
    labels = pulse_labels()
    p = pulse(rows)
    ks, kq = p["KOSPI"], p["KOSDAQ"]

    def cell(key: str, parts: list, tips) -> dict:
        return {"key": key, "kind": "pair", "caption": labels[key].upper(), "parts": parts,
                "value_tip": _lines(*tips), "tip": ""}

    def eok(v) -> dict:
        return {"text": format_eok(v), "sign": _sign(v)}
    out = {"breadth": cell("breadth", [{"text": format_breadth(ks), "sign": breadth_sign(ks)},
                                       {"text": format_breadth(kq), "sign": breadth_sign(kq)}],
                           (tr("오른 종목 ÷ (상승 + 보합 + 하락), 우선주 포함 (Naver)",
                               "Rising ÷ (up + flat + down) issues, preferred included (Naver)"),
                            ks and "KOSPI " + breadth_tip(ks), kq and "KOSDAQ " + breadth_tip(kq)))}
    for key, head in (("foreign", tr("외국인 현물 순매수 (억원, 장중 잠정치; Naver)",
                                     "Foreign net buying (KRW 100M, provisional in the session; Naver)")),
                      ("institutional", tr("기관 현물 순매수 (억원, 장중 잠정치; Naver)",
                                           "Institutional net buying (KRW 100M, provisional in the session; Naver)"))):
        out[key] = cell(key, [eok((ks or {}).get(key)), eok((kq or {}).get(key))],
                        (head, ks and "KOSPI " + foreign_tip(ks, key), kq and "KOSDAQ " + foreign_tip(kq, key)))
    fut = futures(ks)
    out["futures"] = cell("futures", [eok((fut or {}).get("foreign")), eok((fut or {}).get("institutional"))],
                          (tr("KOSPI 200 선물 최근월물 순매수: 외국인 · 기관 (억원, 장중 잠정치; Naver)",
                              "KOSPI 200 front-month futures net buying: foreign · institutions "
                              "(KRW 100M, provisional in the session; Naver)"),
                           futures_tip(fut),
                           fut and tr("만기 주에는 롤오버 매매가 섞인다", "Rollover trades are mixed in on expiry weeks")))
    out["program"] = cell("program", [eok((ks or {}).get("program")), eok((kq or {}).get("program"))],
                          (tr("프로그램 매매 순매수 합계 (억원, 장중 잠정치; Naver)",
                              "Program trading net buying, total (KRW 100M, provisional in the session; Naver)"),
                           ks and "KOSPI " + program_tip(ks), kq and "KOSDAQ " + program_tip(kq)))
    return out


def _curve_cell(data: dict | None) -> dict:
    """The curve cell (DashboardTab._render_curve): the 10Y-2Y and 10Y-3M spreads in bp."""
    spreads = (data or {}).get("spreads") or {}

    def part(bp) -> dict:
        if bp is None:
            return {"text": "-", "sign": 0}
        bp = round(bp)                    # an int: never "-0" (fable 2026-12-15 dashboard 3)
        return {"text": f"{bp:+d}" if bp else "0", "sign": _sign(bp)}
    tips = [tr("미국 국채 장단기 금리차 (bp): 10년 − 2년 · 10년 − 3개월. 음수면 역전",
               "US Treasury spreads (bp): 10Y − 2Y · 10Y − 3M. Negative: inverted")]
    if data:
        tips.append(tr(f"{data['lines'][0][1]} 기준 (미 재무부)", f"As of {data['lines'][0][1]} (US Treasury)"))
    tips.append(tr("클릭하면 금리 곡선", "Click for the yield curve"))
    parts = [part(spreads.get("10Y-2Y")), part(spreads.get("10Y-3M"))] if data else [{"text": "-", "sign": 0}]
    return {"key": "curve", "kind": "pair", "caption": pulse_labels()["curve"].upper(), "parts": parts,
            "value_tip": "\n".join(tips), "tip": tips[-1]}


def curve_view(data: dict | None) -> dict | None:
    """dashboard_calc.yield_curve's dict with each line named for the chart (8.171, 8.174)."""
    if not data:
        return None
    names = {"now": tr("현재", "Now"), "m1": tr("1개월 전", "1 month ago"), "m3": tr("3개월 전", "3 months ago"),
             "m6": tr("6개월 전", "6 months ago"), "y1": tr("1년 전", "1 year ago")}
    return {"tenors": data["tenors"], "spreads": data["spreads"],
            "lines": [{"key": key, "label": names[key], "date": day, "values": values}
                      for key, day, values in data["lines"]]}


def market_view(rows: list | None) -> dict:
    """The two market strips and the yield curve from the Universe's index rows."""
    rows = [r for r in rows or [] if isinstance(r, dict) and r.get("is_index")]
    curve = yield_curve(rows)
    cells = {**_index_cells(rows), **_pulse_cells(rows), "curve": _curve_cell(curve)}
    strips = [[[cells[key] if key is not None else {"key": "", "kind": "blank"} for key in group]
               for group in strip] for strip in MARKET_ROWS]
    return {"strips": strips, "curve": curve_view(curve)}


def _kpi_strip(groups, values: dict) -> list:
    return [[dict(values.get(key) or {"text": "-", "color": None, "tooltip": ""}, key=key, label=label.upper(),
                  ledger=key in asset_kpis.LEDGER_KEYS) for key, label in group] for group in groups]


def asset_view(result: dict | None, today: str, mwr_cache: tuple | None = None) -> tuple[dict, tuple | None]:
    """(the asset half of the Dashboard, the weekly-MWR cache to pass next time):
    the KPI strips (services.asset_kpis), the invested money's make-up and the
    two weekly charts' series. `mwr_cache` is (daily, dates, values) of an earlier
    call: a week whose daily rows are unchanged keeps its XIRR
    (DashboardTab._perf_series)."""
    values: dict = {}

    def set_value(key, text, color=None, tooltip=None):
        values[key] = {"text": text, "color": color, "tooltip": tooltip or ""}
    asset_kpis.fill_asset_kpis(set_value, result, today)
    valued = ((result or {}).get("summary") or {}).get("date")
    view = {"wealth": _kpi_strip(asset_kpis.wealth_groups(), values),
            "perf": _kpi_strip(asset_kpis.perf_groups(), values),
            "valued": valued, "has_result": result is not None,
            "composition": None, "assets": None, "returns": None}
    if result is None:
        return view, mwr_cache
    daily = result.get("daily") or []
    dates = [w["date"] for w in result.get("weekly") or []]
    if mwr_cache is None or mwr_cache[0] != daily or mwr_cache[1] != dates:
        mwr_cache = (daily, dates, mwr_series(daily, dates, prev=mwr_cache))
    comp = composition(result)
    labels = {"stocks": tr("주식", "Stocks"), "cash": tr("예수금", "Cash"), "cma": "CMA"}
    view["composition"] = {"kind": comp["kind"], "total": comp["total"], "date": comp["date"],
                           "parts": [{"key": k, "label": labels[k], "value": v, "share": s}
                                     for k, v, s in comp["parts"]]}
    view["assets"] = asset_series(result, AXIS_START)
    view["returns"] = perf_series(result, mwr_cache[2])
    return view, mwr_cache
