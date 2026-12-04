"""The Dashboard's figures (docs/ui.md 8.76), Qt-free.

Everything here is read from what Trading Universe and Total Asset already
computed: the Universe's index rows (UniverseTab.index_rows) and Total Asset's
build() result. No fetch, no DB read, no formulas of its own beyond picking
and checking values, so the Dashboard always shows what the source tab shows.
"""
from __future__ import annotations

import math

from portfolio.assets_calc import mwr, week_pl

# The market cards, matched by ticker -- never by row number or display
# name, which sorting and the language switch change (docs/ui.md 8.76, 8.78).
# Nasdaq is the composite (^IXIC), not the Nasdaq-100 (^NDX). The change of
# each is in the unit its Universe row uses (change_mode): percent for the
# indices, basis points for the 10Y yield, points for VIX / VKOSPI and
# dollars for WTI.
MARKET_INDICES = (
    ("KOSPI", "^KS11"),
    ("KOSDAQ", "^KQ11"),
    ("S&P500", "^GSPC"),
    ("NASDAQ", "^IXIC"),
    ("US 10Y", "^TNX"),
    ("VIX", "^VIX"),
    ("VKOSPI", "VKOSPI"),
    ("WTI", "CL=F"),
)
# The unit of a ticker whose row does not say (a row from an older cache).
_DEFAULT_MODE = {"^TNX": "bp", "^VIX": "abs", "VKOSPI": "abs", "CL=F": "abs"}
_DEFAULT_CURRENCY = {"^TNX": "%", "CL=F": "$"}


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def market_cards(rows: list[dict]) -> list[dict]:
    """One card per MARKET_INDICES entry: label, ticker, price and the
    one-session change in percent. price/change are None when the Universe
    has no usable row for that index (missing, or a price <= 0)."""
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
                    "currency": row.get("currency") or _DEFAULT_CURRENCY.get(ticker, "")})
    return out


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
    """The one-session change in its own unit: +0.83%, +3.2bp, +0.45, +$0.45."""
    c = card["change"]
    if c is None:
        return "-"
    if card["mode"] == "bp":
        return f"{c:+.1f}bp"
    if card["mode"] == "abs":
        sign = "+" if c >= 0 else "-"
        return f"{sign}${abs(c):,.2f}" if card["currency"] == "$" else f"{c:+.2f}"
    return f"{c:+.2f}%"


def asset_figures(result: dict, today: str) -> dict | None:
    """The headline figures from a Total Asset result, or None when it has
    nothing to value (an empty ledger: the old figures must go, not stay).
    week_pl is None with no earlier week to compare with; mwr_ytd None when
    the flows allow no single rate -- both shown as "-"."""
    s = (result or {}).get("summary") or {}
    if not s:
        return None
    got = week_pl(result.get("weekly") or [], s["total_pl"], today)
    return {
        "date": s.get("date"), "since": s.get("since"),
        "total": s["total"], "total_pl": s["total_pl"],
        "week_pl": got[0] if got else None, "week_base": got[1] if got else None,
        "twr_ytd": s.get("twr_ytd"), "kospi_ytd": s.get("kospi_ytd"), "mwr_ytd": s.get("mwr_ytd"),
    }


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


def mwr_series(daily: list[dict], dates: list[str]) -> list[float | None]:
    """The cumulative MWR at each of `dates`, in percent (docs/ui.md 8.80):
    the XIRR growth G - 1 of the money put in up to that day, the figure the
    MWR (누적) cell shows for the last day (assets_calc.summary's mwr_cum).
    None for a date with no daily row or no single rate."""
    pos = {r["date"]: i for i, r in enumerate(daily)}
    out = []
    for d in dates:
        i = pos.get(d)
        g = mwr(daily[:i + 1])[0] if i is not None else None
        out.append((g - 1.0) * 100 if g is not None and _finite(g) else None)
    return out


def perf_series(result: dict, mwr_values: list | None = None) -> dict:
    """Weekly cumulative TWR, cumulative MWR and KOSPI over the same span,
    since the start, in percent (8.76, 8.80). A week without a value is None
    (drawn as a break in the line, not bridged); None rather than NaN so two
    series compare equal and an unchanged result does not redraw the chart.
    `mwr_values` is mwr_series() already computed for these weeks (the
    Dashboard keeps it while the daily rows stay the same)."""
    weekly = (result or {}).get("weekly") or []
    dates = [w["date"] for w in weekly]
    twr = [w["twr"] * 100 if _finite(w.get("twr")) else None for w in weekly]
    kospi = [w["kospi_cum"] * 100 if _finite(w.get("kospi_cum")) else None for w in weekly]
    if mwr_values is None:
        mwr_values = mwr_series((result or {}).get("daily") or [], dates)
    return {"dates": dates, "twr": twr, "mwr": list(mwr_values), "kospi": kospi}
