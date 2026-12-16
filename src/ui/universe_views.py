"""ui/universe_views.py — Trading Universe filter state and the range
conditions of the 전략 신호 panel (docs/ui.md 2.6 / 8.9 / 8.95). Pure logic, no Qt:
StockTable turns each table row into a plain dict (`row_values`) and the
table's row filtering goes through `matches()` here.

A *filter state* is a dict:
    {"market": "ALL" | [market, ...], "status": ""|"On"|"Tg",
     "search": str, "ranges": {field_key: [lo | None, hi | None]}}
`market` is the list of markets switched on in the toolbar (MARKETS keys),
or "ALL" for a state that leaves the market selection alone; index rows are
never hidden by it. A single market string reads as a one-market list.
Range bounds are kept in the units the user typed (see RANGE_FIELDS).
The saved views were folded into the Filters panel on 2026-11-19 and its
quick picks removed the same day (user direction): each range condition is a
check box instead (docs/ui.md 8.9).
"""
from __future__ import annotations

from dataclasses import dataclass

from i18n import tr


@dataclass(frozen=True)
class RangeField:
    key: str          # StockTable COLUMNS key
    label: str
    unit: str         # shown next to the inputs
    scale: float      # typed value * scale = the cell's stored value
    pct_only: bool    # change columns: rows not in % (yields in bp, VIX/WTI levels) never match
    # A pattern instead of a column range: (value, label) choices, stored as
    # [value, None] -- "this level or stronger" (docs/ui.md 8.94).
    choices: tuple = ()


# The numeric columns that take a range filter, in table order.
RANGE_FIELDS = (
    RangeField("cap", tr("시총", "Cap"), tr("억원", "100M KRW"), 1.0, False),
    RangeField("tper", "tPER", "x", 1.0, False),
    RangeField("fper", "fPER", "x", 1.0, False),
    RangeField("tpbr", "tPBR", "x", 1.0, False),
    RangeField("fpbr", "fPBR", "x", 1.0, False),
    RangeField("beta", "Beta", tr("지수 대비", "vs index"), 1.0, False),
    # The rank of the period the toolbar picked (14 or 20 sessions, docs/ui.md 8.181):
    # the value is read from the table's cell, which shows that period.
    RangeField("atr", "ATR%", tr("1년 중 %", "% of the year"), 0.01, False),
    RangeField("range52w", tr("52주 위치", "52W position"), tr("범위 대비 %", "% of range"), 0.01, False),
    RangeField("chg", tr("등락", "Chg"), "%", 1.0, True),
    RangeField("ma20div", "MA20 Div", tr("가격 / MA x100", "price / MA x100"), 1.0, False),
    RangeField("ma60div", "MA60 Div", tr("가격 / MA x100", "price / MA x100"), 1.0, False),
    RangeField("w1", tr("1주", "1W"), "%", 1.0, True),
    RangeField("w2", tr("2주", "2W"), "%", 1.0, True),
    RangeField("m1", tr("1개월", "1M"), "%", 1.0, True),
    RangeField("m3", tr("3개월", "3M"), "%", 1.0, True),
    RangeField("m6", tr("6개월", "6M"), "%", 1.0, True),
    # Livermore's one-day reversal on the latest settled session (data.indicators.reversal_pattern):
    # 1 = the pattern, 2 = with the close below the previous low. A pattern, not a sell
    # signal (code review/codex.md 2026-12-06: no lower return after it in 3 years).
    RangeField("reversal", tr("리버모어 반전", "Livermore reversal"), "", 1.0, True,
               choices=((1, tr("반전 패턴", "Reversal pattern")),
                        (2, tr("전일 저가 이탈까지", "Close below the previous low")))),
)
FIELD_BY_KEY = {f.key: f for f in RANGE_FIELDS}
# Range keys that were renamed: a filter with the old key is moved to the new one
# when it is read. MA50 Div became MA60 Div on 2026-11-18 (spec v07: the strategy's trend line);
# the bounds are kept as typed (both are price / MA x100 around 100).
# The 3D .. 120D session changes became 1W .. 6M calendar periods on 2026-12-15
# (docs/ui.md 8.170); a saved bound moves to the column that took its place.
LEGACY_RANGE_KEYS = {"ma50div": "ma60div",
                     "d3": "w1", "d10": "w2", "d20": "m1", "d60": "m3", "d120": "m6"}


def migrate_ranges(ranges: dict) -> tuple[dict, bool]:
    """`ranges` with legacy keys renamed (a new key already present wins); and whether anything moved."""
    out, moved = {}, False
    for key, bounds in (ranges or {}).items():
        new = LEGACY_RANGE_KEYS.get(key)
        if new is not None:
            moved = True
            if new in (ranges or {}):
                continue
            key = new
        out[key] = bounds
    return out, moved


# The toolbar's markets in display order: key (stored in rows and settings)
# -> display name (toggle buttons and their tooltips). "NASDAQ 100" is the
# index's constituents since 2026-12-10 (user direction, docs/ui.md 8.133); from
# 2026-11-18 the market was the 150 largest NASDAQ-listed names, stored as
# "NASDAQ 150" (LEGACY_MARKET_KEYS migrates saved values).
MARKETS = {"KOSPI": "KOSPI", "KOSDAQ": "KOSDAQ", "NASDAQ 100": "NASDAQ 100", "S&P500": "S&P 500"}

# Market keys renamed since they were saved: old key -> current key.
LEGACY_MARKET_KEYS = {"NASDAQ 150": "NASDAQ 100"}


def migrate_market_keys(obj):
    """(`obj` with every string equal to a LEGACY_MARKET_KEYS key replaced by
    its current key, whether anything changed), for custom settings and cached
    universe rows. Only whole string values are compared, so the "Nasdaq 100"
    index row's name and other texts are untouched."""
    if isinstance(obj, str):
        new = LEGACY_MARKET_KEYS.get(obj, obj)
        return new, new != obj
    if isinstance(obj, list):
        pairs = [migrate_market_keys(x) for x in obj]
        return [p[0] for p in pairs], any(p[1] for p in pairs)
    if isinstance(obj, dict):
        pairs = {k: migrate_market_keys(v) for k, v in obj.items()}
        return {k: p[0] for k, p in pairs.items()}, any(p[1] for p in pairs.values())
    return obj, False


def market_list(market) -> list | str:
    """A state's `market` as "ALL" or a list of known markets in display order."""
    if not market or market == "ALL":
        return "ALL"
    given = {market} if isinstance(market, str) else set(market)
    picked = [m for m in MARKETS if m in given]
    return picked or "ALL"


def empty_state() -> dict:
    return {"market": "ALL", "status": "", "search": "", "ranges": {}}


def normalize(state: dict) -> dict:
    """A clean copy: known keys only, ranges with at least one bound, bounds
    as floats. Used before saving and comparing."""
    out = empty_state()
    out["market"] = market_list(state.get("market"))
    out["status"] = state.get("status") or ""
    out["search"] = (state.get("search") or "").strip()
    for key, bounds in migrate_ranges(state.get("ranges") or {})[0].items():
        if key not in FIELD_BY_KEY or not bounds:
            continue
        lo, hi = (list(bounds) + [None, None])[:2]
        lo = None if lo is None else float(lo)
        hi = None if hi is None else float(hi)
        if lo is not None or hi is not None:
            out["ranges"][key] = [lo, hi]
    return out


def same_state(a: dict, b: dict) -> bool:
    na, nb = normalize(a), normalize(b)
    na.pop("name", None)
    nb.pop("name", None)
    return na == nb


def matches(row: dict, state: dict) -> bool:
    """Does a table row pass a filter state? `row` is
    {"market", "status", "name", "ticker", "mode", "values": {key: float | None}}
    where None means the cell has no value (e.g. no PER, no 52W range yet);
    a row with no value never passes a filter on that column."""
    markets = market_list(state.get("market"))
    # Only markets with a toggle are filtered: index rows and single names
    # added from a market without one (NASDAQ / NYSE, 2026-11-15) always show.
    if markets != "ALL" and row.get("market") in MARKETS and row.get("market") not in markets:
        return False
    status = state.get("status") or ""
    if status and row.get("status") != status:
        return False
    search = (state.get("search") or "").strip().lower()
    if search and search not in (row.get("name") or "").lower() and search not in (row.get("ticker") or "").lower():
        return False
    for key, bounds in (state.get("ranges") or {}).items():
        field = FIELD_BY_KEY.get(key)
        if field is None or not bounds:
            continue
        lo, hi = (list(bounds) + [None, None])[:2]
        if lo is None and hi is None:
            continue
        if field.pct_only and row.get("mode", "pct") != "pct":
            return False
        value = (row.get("values") or {}).get(key)
        if value is None:
            return False
        if lo is not None and value < _stored(lo, field.scale):
            return False
        if hi is not None and value > _stored(hi, field.scale):
            return False
    return True


def _stored(typed: float, scale: float) -> float:
    """A typed bound in the cell's stored units. A scale below 1 divides
    (70 / 100), not multiplies (70 * 0.01 = 0.7000000000000001): the 52W position
    or ATR% rank of exactly 0.7 failed "70 and up" (code review/codex.md 2026-12-15)."""
    return typed * scale if scale >= 1 else typed / (1.0 / scale)


def count_matches(rows: list, state: dict) -> int:
    return sum(1 for r in rows if matches(r, state))


def describe_ranges(ranges: dict) -> str:
    """'tPER 0-12 · 52W position >= 90' -- for tooltips and the Filters button."""
    parts = []
    for f in RANGE_FIELDS:
        bounds = ranges.get(f.key)
        if not bounds:
            continue
        lo, hi = (list(bounds) + [None, None])[:2]
        if f.choices:
            label = next((text for value, text in f.choices if lo is not None and value == lo), None)
            parts.append(f"{f.label} · {label}" if label else f.label)
        elif lo is not None and hi is not None:
            parts.append(f"{f.label} {lo:g}–{hi:g}")
        elif lo is not None:
            parts.append(f"{f.label} ≥ {lo:g}")
        elif hi is not None:
            parts.append(f"{f.label} ≤ {hi:g}")
    return " · ".join(parts)
