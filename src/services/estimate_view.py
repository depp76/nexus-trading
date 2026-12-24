"""services/estimate_view.py — the analysts' consensus of a KR stock's revenue and profit, for the MA chart's
리포트 tab (docs/ui.md 8.239).

From Naver's results tables: the first estimated year against the year before it, and the first estimated
quarter against the same quarter a year before. Naver gives the mean only: no range and no number of brokers.
Not a trading signal: no strategy or backtest reads this.
"""
from __future__ import annotations

from data_fetcher import fetch_naver_finance
from i18n import tr
from services import dart_financials as fm

ROWS = ("매출액", "영업이익", "당기순이익")          # Naver's row titles


def _names() -> tuple:
    return tr("매출", "Revenue"), tr("영업이익", "Operating income"), tr("순이익", "Net income")


def _label(period: str, kind: str, year_end: str) -> str:
    """"2026" of a December year, "26.03" of another; "4Q26" of a quarter, "26.12" when the fiscal year is another."""
    year, _, month = period.partition(".")
    if year_end != "12" or not month.isdigit():
        return period[2:]
    return year if kind == "annual" else f"{int(month) // 3}Q{year[2:]}"


def _part(table: dict | None, kind: str, year_end: str) -> dict | None:
    """{"label", "base_label", "rows": [{"value", "base", "change", "turn"}]} (억원) of the first estimate; None
    when there is none."""
    columns = (table or {}).get("columns") or []
    at = next((i for i, c in enumerate(columns) if c["estimate"]), None)
    if at is None:
        return None
    period = columns[at]["period"]
    year, dot, month = period.partition(".")
    before = f"{int(year) - 1}{dot}{month}" if year.isdigit() else ""
    base = next((i for i, c in enumerate(columns) if c["period"] == before and not c["estimate"]), None)
    rows = []
    for title in ROWS:
        values = table["rows"].get(title) or [None] * len(columns)
        value, was = values[at], None if base is None else values[base]
        rows.append({"value": value, "base": was, "change": fm.growth(value, was), "turn": fm._turn(value, was)})
    if all(r["value"] is None for r in rows):
        return None
    return {"label": _label(period, kind, year_end), "base_label": "" if base is None else _label(before, kind, year_end), "rows": rows}


def stock_estimates(ticker: str) -> dict | None:
    """{"names", "annual", "quarter"}, a part None without an estimate; None when there is neither."""
    annual = fetch_naver_finance(ticker, "annual")
    columns = (annual or {}).get("columns") or []
    if annual is not None and not any(c["estimate"] for c in columns):
        return None                      # nobody covers it: the quarters are not asked
    year_end = columns[-1]["period"].partition(".")[2] if columns else "12"
    parts = {"annual": _part(annual, "annual", year_end),
             "quarter": _part(fetch_naver_finance(ticker, "quarter"), "quarter", year_end)}
    return {"names": list(_names()), **parts} if any(parts.values()) else None
