"""ui/asset_trend_calc.py — pure maths behind the Asset Trend tab (docs/ui.md 8.40,
P2 of the cash-flow work). No Qt and no network: prices come in as plain
series, so every rule is unit-tested on made-up numbers.

For every valuation day the securities accounts are rebuilt from the records
instead of being typed in:

* **cash** (stock account) = the ledger's stock-account flows (deposits,
  withdrawals, CMA moves, income; ui.cash_flow_calc) - buy amounts + sell
  amounts, both of which already carry fees and taxes (docs/ui.md 8.28);
* **stocks** = every lot held that day x the day's close (US closes x the
  day's USD/KRW; a missing price falls back to the lot's buy price and is
  counted in `stale`);
* **CMA** = moves into the CMA - moves out + CMA interest;
* **securities** = cash + stocks + CMA; **total** = securities + the
  withdrawal total (money that became other assets, user decision
  2026-12-02), principal and withdrawal by the re-deposit rule.

**TWR** is measured on the securities, not on the total: the withdrawn money
earns nothing in the total and would drag the rate down more every year.
Days are chained with the day's external flow (deposit - withdrawal) taken
at the close: r = (S_d - F_d) / S_{d-1} - 1. CMA moves and income are
inside the securities and never a flow.
"""
from __future__ import annotations

import bisect
import datetime as _dt

from data_fetcher import is_us_market
from i18n import tr
from ui.cash_flow_calc import CMA_SIGN, STOCK_SIGN, replay

_EXTERNAL = {"deposit": 1, "withdrawal": -1}


class Series:
    """A date-sorted price series with "the last value on or before d"."""

    def __init__(self, points: dict[str, float]):
        self.dates = sorted(d for d, v in points.items() if v == v and v > 0)   # drop NaN / 0
        self._values = [points[d] for d in self.dates]

    def at(self, date: str) -> float | None:
        i = bisect.bisect_right(self.dates, date) - 1
        return self._values[i] if i >= 0 else None

    def __bool__(self):
        return bool(self.dates)


def _held_qty(t: dict, date: str) -> float:
    if (t.get("buy_date") or "9999") > date:
        return 0.0
    qty = float(t.get("qty") or 0.0)
    sell_date = t.get("sell_date") or ""
    if sell_date and sell_date <= date:
        qty -= float(t.get("sell_qty") or 0.0)
    return max(qty, 0.0)


def _close(t: dict, day: str, prices: dict, fx: Series, us_tickers: set[str]) -> tuple[float, bool]:
    """The lot's close in KRW on `day` and whether it came from a price
    series (False: the buy price stands in)."""
    series = prices.get(t.get("ticker") or "")
    close = series.at(day) if series else None
    if close is not None and t.get("ticker") in us_tickers:
        rate = fx.at(day) if fx else None
        close = close * rate if rate else None
    if close is None:
        return float(t.get("buy_price") or 0.0), False
    return close, True


def _cost(t: dict, qty: float) -> float:
    """The part of the lot's buy amount (fees included) that `qty` shares carry."""
    full = float(t.get("qty") or 0.0)
    return float(t.get("buy_amount") or 0.0) * qty / full if full else 0.0


def valuation_days(flows: list[dict], trades: list[dict], calendar: list[str], today: str) -> list[str]:
    """Every day to value: the trading calendar from the first flow on, plus
    the days a flow or trade fell on (a Saturday transfer), up to today."""
    starts = [f["date"] for f in flows] + [t["buy_date"] for t in trades if t.get("buy_date")]
    if not starts:
        return []
    first = min(starts)
    days = {d for d in calendar if first <= d <= today}
    days.update(d for d in (f["date"] for f in flows) if d <= today)
    days.update(t["buy_date"] for t in trades if t.get("buy_date") and t["buy_date"] <= today)
    days.update(t["sell_date"] for t in trades if t.get("sell_date") and t["sell_date"] <= today)
    days.add(today)
    return sorted(days)


def daily_values(flows: list[dict], trades: list[dict], prices: dict[str, Series], fx: Series,
                 days: list[str], us_tickers: set[str]) -> list[dict]:
    """One dict per day: cash, stocks, cma, securities, principal, withdrawal,
    total, flow (external, that day), stale (lots valued at their buy price)."""
    replay_rows, _ = replay(flows)
    out = []
    fi = ti_b = ti_s = ri = 0
    flows_sorted = sorted(flows, key=lambda f: f["date"])
    buys = sorted(trades, key=lambda t: t.get("buy_date") or "")
    sells = sorted((t for t in trades if t.get("sell_date")), key=lambda t: t["sell_date"])
    cash = cma = 0.0
    principal = withdrawal = 0.0
    for day in days:
        flow = 0.0
        while fi < len(flows_sorted) and flows_sorted[fi]["date"] <= day:
            f = flows_sorted[fi]
            amount = float(f["amount"])
            cash += STOCK_SIGN[f["kind"]] * amount
            cma += CMA_SIGN.get(f["kind"], 0) * amount
            if f["date"] == day:
                flow += _EXTERNAL.get(f["kind"], 0) * amount
            fi += 1
        while ti_b < len(buys) and (buys[ti_b].get("buy_date") or "") <= day:
            cash -= float(buys[ti_b].get("buy_amount") or 0.0)
            ti_b += 1
        while ti_s < len(sells) and sells[ti_s]["sell_date"] <= day:
            cash += float(sells[ti_s].get("sell_amount") or 0.0)
            ti_s += 1
        while ri < len(replay_rows) and replay_rows[ri]["date"] <= day:
            principal, withdrawal = replay_rows[ri]["principal"], replay_rows[ri]["withdrawal_total"]
            ri += 1
        stocks, stale = 0.0, 0
        for t in trades:
            qty = _held_qty(t, day)
            if not qty:
                continue
            close, ok = _close(t, day, prices, fx, us_tickers)
            stale += not ok
            stocks += qty * close
        securities = cash + stocks + cma
        out.append({"date": day, "cash": cash, "stocks": stocks, "cma": cma, "securities": securities,
                    "principal": principal, "withdrawal": withdrawal, "total": securities + withdrawal,
                    "flow": flow, "stale": stale})
    return out


def chain_twr(daily: list[dict]) -> list[dict]:
    """Add `twr` (cumulative growth - 1 since the first day with money) to
    each day. A day after an empty account starts the chain again from 1."""
    growth, prev = 1.0, None
    for row in daily:
        if prev is not None and prev["securities"] > 0:
            growth *= (row["securities"] - row["flow"]) / prev["securities"]
        row["twr"] = growth - 1.0
        prev = row
    return daily


def weekly_rows(daily: list[dict], kospi: Series, old_records: dict[str, float]) -> list[dict]:
    """The last day of every ISO week, with the week's external flows, its
    TWR, the cumulative TWR, KOSPI's cumulative change since the first row,
    and the Total Assets tab's typed total for that week (`old_total`, None
    when there is none) to compare with."""
    weeks: dict[tuple, dict] = {}
    flows: dict[tuple, float] = {}
    for row in daily:
        key = _dt.date.fromisoformat(row["date"]).isocalendar()[:2]
        weeks[key] = row
        flows[key] = flows.get(key, 0.0) + row["flow"]
    old_by_week = {_dt.date.fromisoformat(d).isocalendar()[:2]: v for d, v in old_records.items()}
    out = []
    k0 = None
    prev_growth = 1.0
    for key in sorted(weeks):
        row = dict(weeks[key])
        growth = 1.0 + row["twr"]
        row["week_flow"] = flows[key]
        row["week_twr"] = growth / prev_growth - 1.0 if prev_growth else 0.0
        prev_growth = growth
        k = kospi.at(row["date"]) if kospi else None
        if k0 is None and k:
            k0 = k
        row["kospi_cum"] = (k / k0 - 1.0) if (k and k0) else None
        row["old_total"] = old_by_week.get(key)
        out.append(row)
    return out


def summary(daily: list[dict], kospi: Series, year: str) -> dict:
    """The KPI figures: today's total, securities, withdrawal, principal,
    total P/L, cumulative TWR (and annualised), this year's TWR and KOSPI
    over the same two spans."""
    if not daily:
        return {}
    last = daily[-1]
    first_money = next((r for r in daily if r["securities"] > 0), daily[0])
    start_year = [r for r in daily if r["date"] < f"{year}-01-01"]
    base = start_year[-1] if start_year else first_money
    g_last, g_base = 1 + last["twr"], 1 + base["twr"]
    days = (_dt.date.fromisoformat(last["date"]) - _dt.date.fromisoformat(first_money["date"])).days

    def kospi_change(a, b):
        ka, kb = (kospi.at(a), kospi.at(b)) if kospi else (None, None)
        return kb / ka - 1.0 if ka and kb else None
    return {"date": last["date"], "total": last["total"], "securities": last["securities"],
            "withdrawal": last["withdrawal"], "principal": last["principal"],
            "total_pl": last["total"] - last["principal"],
            "twr": last["twr"], "twr_annual": (g_last ** (365 / days) - 1.0) if days > 0 and g_last > 0 else None,
            "twr_ytd": g_last / g_base - 1.0 if g_base else None,
            "kospi": kospi_change(first_money["date"], last["date"]),
            "kospi_ytd": kospi_change(base["date"], last["date"]),
            "since": first_money["date"]}


def build(inputs: dict, today: str) -> dict:
    """Everything the tab shows, from AssetTrendThread's result: {"daily",
    "weekly", "summary", "missing"} (missing = held tickers without a price
    series, valued at their buy price)."""
    flows, trades = inputs.get("flows", []), inputs.get("trades", [])
    prices = {t: Series(p) for t, p in inputs.get("prices", {}).items()}
    kospi, fx = Series(inputs.get("kospi", {})), Series(inputs.get("fx", {}))
    us = {t["ticker"] for t in trades if is_us_market(t.get("market"))}
    days = valuation_days(flows, trades, kospi.dates, today)
    daily = chain_twr(daily_values(flows, trades, prices, fx, days, us))
    return {"daily": daily, "weekly": weekly_rows(daily, kospi, inputs.get("old", {})),
            "summary": summary(daily, kospi, today[:4]),
            "breakdown": pl_breakdown(flows, trades, prices, fx, us, today),
            "missing": sorted(t for t, s in prices.items() if not s)}


_INCOME_PARTS = ("dividend", "interest", "cma_interest", "other")
PL_PARTS = ("realized", "unrealized", *_INCOME_PARTS)


def unrealized_at(trades: list[dict], prices: dict, fx: Series, us_tickers: set[str], day: str) -> float:
    """Value of the lots held at `day`'s close minus what they cost."""
    out = 0.0
    for t in trades:
        qty = _held_qty(t, day)
        if qty:
            out += qty * _close(t, day, prices, fx, us_tickers)[0] - _cost(t, qty)
    return out


def _realized(t: dict) -> float:
    if not t.get("sell_date"):
        return 0.0
    return float(t.get("sell_amount") or 0.0) - _cost(t, float(t.get("sell_qty") or 0.0))


def pl_breakdown(flows: list[dict], trades: list[dict], prices: dict, fx: Series, us_tickers: set[str],
                 today: str) -> dict:
    """Where the total P/L (total assets - principal) came from (P3, docs/ui.md 8.41).

    total - principal = sells - buys + holdings + income (see the module
    docstring: the withdrawal total minus the principal is the withdrawals
    minus the deposits), which splits exactly into realized P/L (each sale
    minus its share of the buy amount; fees and taxes inside both),
    unrealized P/L of what is held, and the income kinds of the ledger.

    Returns {"total": {part: amount, "sum": ...}, "years": [{"year", parts...,
    "sum"}] (unrealized = its change over the year), "stocks": [{"ticker",
    "name", "realized", "unrealized", "dividend", "sum"}] (largest first)}."""
    def empty():
        return dict.fromkeys(PL_PARTS, 0.0)
    years: dict[str, dict] = {}
    stocks: dict[str, dict] = {}
    names = {}
    for t in trades:
        ticker = t.get("ticker") or t.get("company") or ""
        names.setdefault(ticker, t.get("company") or ticker)
        st = stocks.setdefault(ticker, {"realized": 0.0, "unrealized": 0.0, "dividend": 0.0})
        r = _realized(t)
        if r or t.get("sell_date"):
            st["realized"] += r
            years.setdefault(t["sell_date"][:4], empty())["realized"] += r
        held = _held_qty(t, today)
        if held:
            st["unrealized"] += held * _close(t, today, prices, fx, us_tickers)[0] - _cost(t, held)
    by_name = {t.get("company"): (t.get("ticker") or t.get("company")) for t in trades}
    for f in flows:
        if f["kind"] not in _INCOME_PARTS or f["date"] > today:
            continue
        years.setdefault(f["date"][:4], empty())[f["kind"]] += float(f["amount"])
        if f["kind"] == "dividend":
            ticker = by_name.get(f.get("name") or "") or (f.get("name") or tr("(종목 없음)", "(no stock)"))
            names.setdefault(ticker, f.get("name") or ticker)
            stocks.setdefault(ticker, {"realized": 0.0, "unrealized": 0.0, "dividend": 0.0})["dividend"] += \
                float(f["amount"])
    prev = 0.0
    for year in sorted(years):
        end = today if year == today[:4] else f"{year}-12-31"
        now = unrealized_at(trades, prices, fx, us_tickers, end)
        years[year]["unrealized"] = now - prev
        prev = now
    total = empty()
    year_rows = []
    for year in sorted(years):
        row = years[year]
        row["sum"] = sum(row[k] for k in PL_PARTS)
        for k in PL_PARTS:
            total[k] += row[k]
        year_rows.append({"year": year, **row})
    total["sum"] = sum(total[k] for k in PL_PARTS)
    stock_rows = [{"ticker": k, "name": names.get(k, k), **v, "sum": v["realized"] + v["unrealized"] + v["dividend"]}
                  for k, v in stocks.items()]
    stock_rows.sort(key=lambda r: r["sum"], reverse=True)
    return {"total": total, "years": year_rows, "stocks": stock_rows}
