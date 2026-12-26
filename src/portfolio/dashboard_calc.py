"""The Dashboard's figures (docs/ui.md 8.76), Qt-free.

Everything here is read from what Trading Universe and Total Asset already
computed: the Universe's index rows (server/state.py UniverseState) and Total Asset's
build() result. No fetch, no DB read, no formulas of its own beyond picking
and checking values, so the Dashboard always shows what the source screen shows.
"""
from __future__ import annotations

import datetime as _dt
import math

from i18n import tr
from portfolio.assets_calc import mwr

# The market cards, matched by ticker -- never by row number or display
# name, which sorting and the language switch change (docs/ui.md 8.76, 8.78).
# Nasdaq is the composite (^IXIC), not the Nasdaq-100 (^NDX). The change of
# each is in the unit its Universe row uses (change_mode): percent for the
# indices, basis points for the 10Y yield, points for VIX / VKOSPI, won for
# USD/KRW and dollars for WTI. Two rows since 8.108: the equity markets
# (with the KOSPI / KOSDAQ breadth and foreign flows, PULSE_CARDS, between
# Korea and the US), then the dollar, rates, volatility and oil. 8.110 added the
# dollar index (DXY) and the Korean 3-year yield to the second row. Since
# 8.116 one strip a country (8.140; the web's Dashboard lays them out). The Dow joined in 8.139.
MARKET_INDICES = (
    ("KOSPI", "^KS11"),
    ("KOSDAQ", "^KQ11"),
    ("S&P500", "^GSPC"),
    ("NASDAQ", "^IXIC"),
    ("DOW", "^DJI"),
    ("SOX", "^SOX"),
    ("USD/KRW", "KRW=X"),
    ("DXY", "DX-Y.NYB"),
    ("US 10Y", "^TNX"),
    ("KR 3Y", "KR3YT"),
    ("VIX", "^VIX"),
    ("VKOSPI", "VKOSPI"),
    ("WTI", "CL=F"),
)
# The S&P 500 equal-weight index: not a card, its gap to the S&P 500 is that card's tooltip (8.110).
EQUAL_WEIGHT_TICKER = "^SPXEW"
# data.market_pulse's cells, on ^KS11 / ^KQ11 (8.108; 기관 · 선물 · 프로그램 since 8.114).
PULSE_CARDS = ("breadth", "foreign", "institutional", "futures", "program")
_PULSE_TICKERS = (("KOSPI", "^KS11"), ("KOSDAQ", "^KQ11"))
# The unit of a ticker whose row does not say (a row from an older cache).
_DEFAULT_MODE = {"^TNX": "bp", "KR3YT": "bp", "^VIX": "abs", "VKOSPI": "abs", "CL=F": "abs", "KRW=X": "abs"}
# The volatility indices: their change is in points, named "p" (docs/ui.md 8.247).
_POINT_TICKERS = frozenset({"^VIX", "VKOSPI"})
_DEFAULT_CURRENCY = {"^TNX": "%", "KR3YT": "%", "CL=F": "$"}


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def market_cards(rows: list[dict]) -> list[dict]:
    """One card per MARKET_INDICES entry: label, ticker, price and the
    one-session change in percent. price/change are None when the Universe
    has no usable row for that index (missing, or a price <= 0). "as_of"
    (YYYY-MM-DD) is the session of a close-only index (VKOSPI, docs/ui.md
    8.122), else None; "live" whether that figure is KIS's live one (8.141)."""
    by_ticker = {r.get("ticker"): r for r in rows or []}
    out = []
    for label, ticker in MARKET_INDICES:
        row = by_ticker.get(ticker) or {}
        price = row.get("price")
        ok = _finite(price) and price > 0
        change = (row.get("changes") or {}).get("1d")
        out.append({"label": label, "ticker": ticker, "price": price if ok else None,
                    "change": change if ok and _finite(change) else None,
                    "mode": row.get("change_mode") or _DEFAULT_MODE.get(ticker, "pct"),
                    "currency": row.get("currency") or _DEFAULT_CURRENCY.get(ticker, ""),
                    "as_of": row.get("as_of") if ok else None,
                    "live": bool(row.get("live")) if ok else False})
    return out


def as_of_label(card: dict) -> str:
    """"12/08" for a close-only card's session (VKOSPI, docs/ui.md 8.122);
    "" for a live quote -- VKOSPI's from KIS too (8.141) -- or a card without a
    usable date."""
    if card.get("live"):
        return ""
    d = str(card.get("as_of") or "")
    return f"{d[5:7]}/{d[8:10]}" if len(d) >= 10 and d[4] == "-" and d[7] == "-" else ""


def pulse(rows: list[dict]) -> dict:
    """{"KOSPI": pulse | None, "KOSDAQ": ...}: data.market_pulse's figures
    the Universe stored on the two index rows (docs/ui.md 8.108)."""
    by_ticker = {r.get("ticker"): r for r in rows or []}
    return {m: (by_ticker.get(t) or {}).get("pulse") or None for m, t in _PULSE_TICKERS}


def format_breadth(p: dict | None) -> str:
    """The share of rising issues, "79.6%"; "-" without one."""
    r = (p or {}).get("ratio")
    return f"{r * 100:.1f}%" if _finite(r) else "-"


def breadth_sign(p: dict | None) -> int:
    """+1 when more than half rose, -1 when less, 0 at half or without data."""
    r = (p or {}).get("ratio")
    if not _finite(r) or round(r * 1000) == 500:
        return 0
    return 1 if r > 0.5 else -1


def format_eok(v) -> str:
    """억원 with a sign: "+3,083", "-10,050"; "-" without a value."""
    return f"{v:+,.0f}" if _finite(v) else "-"


def breadth_tip(p: dict | None) -> str:
    if not p:
        return ""
    return tr(f"상승 {p.get('rise', 0):,} · 보합 {p.get('steady', 0):,} · 하락 {p.get('fall', 0):,}"
              f" (상한 {p.get('upper') or 0} · 하한 {p.get('lower') or 0})",
              f"Up {p.get('rise', 0):,} · flat {p.get('steady', 0):,} · down {p.get('fall', 0):,}"
              f" (limit up {p.get('upper') or 0} · limit down {p.get('lower') or 0})")


def futures(p: dict | None) -> dict | None:
    """The KOSPI 200 futures' flows data.market_pulse put on the KOSPI pulse (8.114)."""
    return (p or {}).get("futures") or None


def futures_tip(f: dict | None) -> str:
    """The futures' foreign / institutional / retail lines: that session and
    the five-session sum, 억원 (8.114)."""
    if not f:
        return ""
    return "\n".join(f"{label} {foreign_tip(f, key)}" for key, label in (
        ("foreign", tr("외국인", "Foreign")), ("institutional", tr("기관", "Institutions")),
        ("personal", tr("개인", "Retail"))))


def program_tip(p: dict | None) -> str:
    """One market's program trading: arbitrage, non-arbitrage and total, 억원 (8.114)."""
    if not p:
        return ""
    return tr(f"{p.get('bizdate') or '-'} 차익 {format_eok(p.get('program_arb'))}억 · "
              f"비차익 {format_eok(p.get('program_nonarb'))}억 · 합계 {format_eok(p.get('program'))}억",
              f"{p.get('bizdate') or '-'} arbitrage KRW {format_eok(p.get('program_arb'))}e8 · "
              f"non-arbitrage {format_eok(p.get('program_nonarb'))}e8 · total {format_eok(p.get('program'))}e8")


def foreign_tip(p: dict | None, group: str = "foreign") -> str:
    """One market's net buying of `group` ("foreign", or "institutional" since
    8.110): that session and the five-session sum, 억원."""
    if not p:
        return ""
    return tr(f"{p.get('bizdate') or '-'} {format_eok(p.get(group))}억 · 5일 합계 {format_eok(p.get(group + '_5d'))}억",
              f"{p.get('bizdate') or '-'} KRW {format_eok(p.get(group))}e8 · 5 sessions "
              f"{format_eok(p.get(group + '_5d'))}e8")


def pbr_tip(rows: list[dict], ticker: str) -> str:
    """The index row's tPBR / fPBR, the Universe's members' total cap over
    their total book (ui/index_valuation.py, docs/ui.md 8.36), with how many
    members it covers; "" when the row has neither (docs/ui.md 8.110)."""
    row = next((r for r in rows or [] if r.get("ticker") == ticker), None) or {}
    t, f = row.get("trailing_pbr"), row.get("forward_pbr")
    if not _finite(t) and not _finite(f):
        return ""
    basis = row.get("pbr_basis") or {}

    def fmt(v):
        return f"{v:.2f}" if _finite(v) else "-"
    if basis.get("source") == "yahoo":                  # a US index (docs/ui.md 8.245)
        return tr(f"tPBR {fmt(t)} ({basis.get('etf')} ETF 보유 종목 기준, Yahoo)",
                  f"tPBR {fmt(t)} (the stocks {basis.get('etf')} holds, Yahoo)")
    return tr(f"tPBR {fmt(t)} · fPBR {fmt(f)} (Universe 종목 {basis.get('n') or 0}개 · {basis.get('fn') or 0}개 기준)",
              f"tPBR {fmt(t)} · fPBR {fmt(f)} (Universe members {basis.get('n') or 0} · {basis.get('fn') or 0})")


def equal_weight_gap(rows: list[dict]) -> dict | None:
    """The S&P 500 equal-weight index's one-session change minus the S&P
    500's, in percentage points (docs/ui.md 8.110): {"ew", "spx", "gap"};
    None without both."""
    by_ticker = {r.get("ticker"): r for r in rows or []}

    def change(t):
        row = by_ticker.get(t) or {}
        c = (row.get("changes") or {}).get("1d")
        return c if _finite(c) and _finite(row.get("price")) and row["price"] > 0 else None
    ew, spx = change(EQUAL_WEIGHT_TICKER), change("^GSPC")
    if ew is None or spx is None:
        return None
    return {"ew": ew, "spx": spx, "gap": ew - spx}


def equal_weight_tip(rows: list[dict]) -> str:
    g = equal_weight_gap(rows)
    if g is None:
        return ""
    return tr(f"동일가중 격차 {g['gap']:+.2f}%p (동일가중 {g['ew']:+.2f}% − S&P500 {g['spx']:+.2f}%)\n"
              "음수: 대형주가 지수를 끌어올린 날, 양수: 중소형까지 고르게 오른 날",
              f"Equal-weight gap {g['gap']:+.2f}pp (equal weight {g['ew']:+.2f}% − S&P500 {g['spx']:+.2f}%)\n"
              "Negative: the largest names carried the index; positive: the rest did better")


def hy_oas_tip(rows: list[dict]) -> str:
    """The US high-yield OAS the Universe stored on the US 10Y row (8.108):
    level, five-observation change and FRED's date; "" without one."""
    hy = next((r.get("hy_oas") for r in rows or [] if r.get("ticker") == "^TNX"), None)
    if not hy or not _finite(hy.get("bp")):
        return ""
    chg = hy.get("chg_5d")
    chg_text = f"{chg:+.0f}bp" if _finite(chg) else "-"
    return tr(f"미국 하이일드 스프레드 (ICE BofA OAS) {hy['bp']:.0f}bp · 5일 {chg_text} · {hy.get('date')} 기준",
              f"US high-yield spread (ICE BofA OAS) {hy['bp']:.0f}bp · 5 obs {chg_text} · as of {hy.get('date')}")


def _curve_values(curve, n: int) -> list | None:
    """A stored curve as n yields (None where missing), or None when it is not a
    list of numbers / None of that length."""
    if not isinstance(curve, list) or len(curve) != n:
        return None
    if any(v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))) for v in curve):
        return None
    return [v if _finite(v) else None for v in curve]


def yield_curve(rows: list[dict]) -> dict | None:
    """The US Treasury curves the Universe stored on the US 10Y row (8.171),
    checked: {"tenors", "lines": [(key, date, [yield or None])] newest first
    -- "now", "m1", "m3", "m6", "y1" (3 and 6 months since 8.173), a comparison
    only when the data reaches it --,
    "spreads": {"10Y-2Y", "10Y-3M": bp or None}}; None without a curve.

    The row may come from universe_cache.json, read before the first live
    load (code review/codex.md 2026-12-15 P0): any shape
    other than a list of maturity names and lists of numbers of that length is
    no curve (the chart waits) or, for a comparison, no line -- never an
    exception."""
    yc = next((r.get("yield_curve") for r in rows or [] if isinstance(r, dict) and r.get("ticker") == "^TNX"),
              None)
    if not isinstance(yc, dict):
        return None
    tenors = yc.get("tenors")
    if not isinstance(tenors, list) or not tenors or not all(isinstance(t, str) for t in tenors):
        return None
    now_values = _curve_values(yc.get("curve"), len(tenors))
    if now_values is None or all(v is None for v in now_values):
        return None
    lines = [("now", yc.get("date"), now_values)]
    for key, field in (("m1", "month_ago"), ("m3", "months3_ago"), ("m6", "months6_ago"), ("y1", "year_ago")):
        past = yc.get(field)
        values = _curve_values(past.get("curve"), len(tenors)) if isinstance(past, dict) else None
        if values is not None and any(v is not None for v in values):
            lines.append((key, past.get("date"), values))
    now = dict(zip(tenors, now_values))

    def spread(long, short):
        a, b = now.get(long), now.get(short)
        return (a - b) * 100 if a is not None and b is not None else None
    return {"tenors": tenors, "lines": lines,
            "spreads": {"10Y-2Y": spread("10Y", "2Y"), "10Y-3M": spread("10Y", "3M")}}


def format_price(card: dict) -> str:
    """The level as the Universe shows it: 4.25% for the 10Y yield, $71.20
    for WTI, 2,612.35 for an index; "-" with no price."""
    p = card["price"]
    if p is None:
        return "-"
    if card["currency"] == "%":
        return f"{p:.2f}%"
    if card["currency"] == "$":
        return f"${p:,.2f}"
    return f"{p:,.2f}"


def format_change(card: dict) -> str:
    """The one-session change in its own unit: +0.83%, +3.2bp, +$0.45, +0.45p for VIX /
    VKOSPI; USD/KRW's has none (user decision 2026-12-26, docs/ui.md 8.247)."""
    c = card["change"]
    if c is None:
        return "-"
    if card["mode"] == "bp":
        return f"{c:+.1f}bp"
    if card["mode"] == "abs":
        sign = "+" if c >= 0 else "-"
        if card["ticker"] in _POINT_TICKERS:
            return f"{c:+.2f}p"
        return f"{sign}${abs(c):,.2f}" if card["currency"] == "$" else f"{c:+.2f}"
    return f"{c:+.2f}%"


def change_digits(card: dict) -> int:
    """The decimals format_change shows the change with: its color is
    decided on the change rounded to them, so a "+0.0bp" is not colored
    (docs/ui.md 8.73)."""
    return 1 if card["mode"] == "bp" else 2


def composition(result: dict) -> dict:
    """The invested money's make-up on the last day: stocks, cash, CMA.

    kind "donut": all three finite and >= 0 with a positive sum -- parts are
    (label key, amount, share). kind "zero": all three 0. kind "table": a
    negative balance (cash can go below 0) -- signed amounts, no shares, since
    absolute values would show a make-up that is not there. kind "missing":
    no last day or a value that is not a number."""
    daily = (result or {}).get("daily") or []
    if not daily:
        return {"kind": "missing", "parts": [], "total": None, "date": None}
    last = daily[-1]
    values = [("stocks", last.get("stocks")), ("cash", last.get("cash")), ("cma", last.get("cma", 0.0))]
    if not all(_finite(v) for _k, v in values):
        return {"kind": "missing", "parts": [], "total": None, "date": last.get("date")}
    total = sum(v for _k, v in values)
    if any(v < 0 for _k, v in values):
        return {"kind": "table", "parts": [(k, v, None) for k, v in values], "total": total, "date": last["date"]}
    if total <= 0:
        return {"kind": "zero", "parts": [(k, v, None) for k, v in values], "total": 0.0, "date": last["date"]}
    return {"kind": "donut", "parts": [(k, v, v / total) for k, v in values], "total": total, "date": last["date"]}


def mwr_series(daily: list[dict], dates: list[str], prev: tuple | None = None) -> list[float | None]:
    """The cumulative MWR at each of `dates`, in percent (docs/ui.md 8.80):
    the XIRR growth G - 1 of the money put in up to that day, the figure the
    MWR (누적) cell shows for the last day (assets_calc.summary's mwr_cum).
    None for a date with no daily row or no single rate.

    `prev` is (daily, dates, values) of an earlier call: a date whose daily
    rows up to it are unchanged keeps its value, so the 60-second update,
    which during the session moves only today's row, solves the last week
    alone instead of every week (one XIRR per week, code review/gemini.md
    2026-12-05 P1)."""
    pos = {r["date"]: i for i, r in enumerate(daily)}
    known, same = {}, 0
    if prev is not None:
        old_daily, old_dates, old_values = prev
        known = dict(zip(old_dates, old_values))
        for a, b in zip(old_daily, daily):
            if a != b:
                break
            same += 1
    out = []
    for d in dates:
        i = pos.get(d)
        if i is not None and i < same and d in known:
            out.append(known[d])
            continue
        g = mwr(daily[:i + 1])[0] if i is not None else None
        out.append((g - 1.0) * 100 if g is not None and _finite(g) else None)
    return out


def perf_series(result: dict, mwr_values: list | None = None) -> dict:
    """Weekly cumulative TWR, cumulative MWR and KOSPI over the same span,
    since the start, in percent (8.76, 8.80). A week without a value is None
    (drawn as a break in the line, not bridged); None rather than NaN so two
    series compare equal and an unchanged result does not redraw the chart.
    `mwr_values` is mwr_series() already computed for the weekly rows' dates
    (the Dashboard keeps it while the daily rows stay the same).

    Since 8.118 the weeks are Total Asset's table rows (`table`, 8.117) when
    the result has them: from 2025-W01, KOSPI on that base, and the weeks
    before the ledger at 0 % TWR and MWR (no money, no return)."""
    weekly = (result or {}).get("weekly") or []
    rows = (result or {}).get("table") or weekly
    if mwr_values is None:
        mwr_values = mwr_series((result or {}).get("daily") or [], [w["date"] for w in weekly])
    by_date = dict(zip((w["date"] for w in weekly), mwr_values))
    return {"dates": [r["date"] for r in rows],
            "twr": [r["twr"] * 100 if _finite(r.get("twr")) else None for r in rows],
            "mwr": [0.0 if r.get("lead") else by_date.get(r["date"]) for r in rows],
            "kospi": [r["kospi_cum"] * 100 if _finite(r.get("kospi_cum")) else None for r in rows]}


def asset_series(result: dict, start: str | None = None) -> dict:
    """Weekly amounts for the Dashboard's asset chart (docs/ui.md 8.88, the
    Total Asset chart window's upper panel until 2026-12-06): the securities
    accounts and the whole wealth (securities + withdrawn), in won, with the
    week's P/L for the hover box. None where a value is not a number, so an
    unchanged result compares equal and does not redraw.

    With `start` (YYYY-MM-DD), the weeks from it to the first weekly row are
    put in front at 0 won, a week apart on the first row's weekday, so the
    chart runs from the axis' start (user direction 2026-12-08, 8.100):
    before the ledger's first entry there was no money in these accounts.
    Since 8.118 the weeks are Total Asset's table rows (`table`, 8.117) when
    the result has them: its weeks before the ledger, on their own last
    sessions from 2025-W01, are those zeros."""
    weekly = (result or {}).get("table") or (result or {}).get("weekly") or []

    def won(v):
        return float(v) if _finite(v) else None
    lead = []
    if start and weekly:
        day = _dt.date.fromisoformat(weekly[0]["date"]) - _dt.timedelta(days=7)
        while day.isoformat() >= start:
            lead.insert(0, day.isoformat())
            day -= _dt.timedelta(days=7)
    zeros = [0.0] * len(lead)
    return {"dates": lead + [w["date"] for w in weekly],
            "securities": zeros + [won(w.get("securities")) for w in weekly],
            "total": zeros + [won(w.get("total")) for w in weekly],
            "week_pl": [None] * len(lead) + [None if w.get("lead") else won(w.get("week_pl")) for w in weekly]}
