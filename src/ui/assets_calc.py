"""ui/assets_calc.py — pure maths behind the Total Assets tab (docs/ui.md 8.40,
8.41, 8.44; was the Asset Trend tab's, merged into Total Assets on 2026-12-02).
No Qt and no network: prices come in as plain series, so every rule is
unit-tested on made-up numbers.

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

**In USD** (user direction 2026-12-02): every amount divided by that day's
USD/KRW -- the day's 매매기준율 (AssetTrendThread), which also turns US closes
into won; the USD TWR chains the same way on USD values, so it carries the
currency's move. The USD principal adds each day's new principal at that
day's rate, so the USD P/L is total_usd - principal_usd. Since the layout
change of 2026-12-02 the tab shows dollars only in the weekly table's parts
columns (each amount over the row's rate, the principal as `principal_usd`);
the other `*_usd` figures are still computed.

**Weekly P/L** is the change of the total P/L (total - principal): a
withdrawal or a re-deposit leaves the total as it is and new principal
raises both, so no flow shows up as profit (the old typed weekly table took
total - last week's total).
"""
from __future__ import annotations

import bisect
import calendar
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
    prev_principal = principal_usd = 0.0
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
        rate = fx.at(day) if fx else None
        # A day without a rate keeps its new principal waiting: it is added at
        # the first rate that follows instead of being left out of the USD
        # principal for good, which showed it as USD profit (review 2026-12-02).
        if rate:
            if principal != prev_principal:
                principal_usd += (principal - prev_principal) / rate
            prev_principal = principal
        out.append({"date": day, "cash": cash, "stocks": stocks, "cma": cma, "securities": securities,
                    "principal": principal, "withdrawal": withdrawal, "total": securities + withdrawal,
                    "flow": flow, "stale": stale, "fx": rate, "principal_usd": principal_usd})
    return out


def chain_twr(daily: list[dict]) -> list[dict]:
    """Add `twr` (cumulative growth - 1 since the first day with money) and
    `twr_usd` (the same on USD values; a day without a rate carries the
    growth over) to each day."""
    growth = growth_usd = 1.0
    prev = None
    for row in daily:
        if prev is not None and prev["securities"] > 0:
            growth *= (row["securities"] - row["flow"]) / prev["securities"]
            if row.get("fx") and prev.get("fx"):
                growth_usd *= ((row["securities"] - row["flow"]) / row["fx"]) / (prev["securities"] / prev["fx"])
        row["twr"] = growth - 1.0
        row["twr_usd"] = growth_usd - 1.0
        prev = row
    return daily


def _usd(amount: float, rate: float | None) -> float | None:
    return amount / rate if rate else None


def weekly_rows(daily: list[dict], kospi: Series) -> list[dict]:
    """The last day of every ISO week with: `week` (W49), the week's external
    flows, P/L (change of total - principal) and TWR, the cumulative P/L and
    TWR, KOSPI's close and its weekly / cumulative change from the first
    day, `excess` (TWR - KOSPI), and each of those in USD (`*_usd`; KOSPI in
    USD is its close over that day's USD/KRW)."""
    if not daily:
        return []
    weeks: dict[tuple, dict] = {}
    flows: dict[tuple, float] = {}
    for row in daily:
        key = _dt.date.fromisoformat(row["date"]).isocalendar()[:2]
        weeks[key] = row
        flows[key] = flows.get(key, 0.0) + row["flow"]
    first = daily[0]
    k0 = kospi.at(first["date"]) if kospi else None
    if not k0 and kospi:
        k0 = kospi.at(next(iter(weeks.values()))["date"])
    k0_usd = k0 / first["fx"] if k0 and first.get("fx") else None
    out = []
    prev = None
    for key in sorted(weeks):
        row = dict(weeks[key])
        rate = row.get("fx")
        k = kospi.at(row["date"]) if kospi else None
        k_usd = k / rate if k and rate else None
        row["week"] = f"W{key[1]:02d}"
        row["week_flow"] = flows[key]
        row["cum_pl"] = row["total"] - row["principal"]
        total_usd = _usd(row["total"], rate)
        row["total_usd"] = total_usd
        row["cum_pl_usd"] = total_usd - row["principal_usd"] if total_usd is not None else None
        row["kospi"] = k
        row["kospi_cum"] = k / k0 - 1.0 if k and k0 else None
        row["kospi_cum_usd"] = k_usd / k0_usd - 1.0 if k_usd and k0_usd else None
        for suffix in ("", "_usd"):
            cum = row["kospi_cum" + suffix]
            row["excess" + suffix] = row["twr" + suffix] - cum if cum is not None else None
        if prev is None:
            row["week_pl"], row["week_pl_usd"] = row["cum_pl"], row["cum_pl_usd"]
            row["week_twr"], row["week_twr_usd"] = row["twr"], row["twr_usd"]
            row["kospi_week"] = row["kospi_week_usd"] = None
        else:
            row["week_pl"] = row["cum_pl"] - prev["cum_pl"]
            row["week_pl_usd"] = (row["cum_pl_usd"] - prev["cum_pl_usd"]
                                  if row["cum_pl_usd"] is not None and prev["cum_pl_usd"] is not None else None)
            # A cumulative growth of 0 (everything lost) has no weekly rate after it.
            row["week_twr"] = (1 + row["twr"]) / (1 + prev["twr"]) - 1.0 if 1 + prev["twr"] else None
            row["week_twr_usd"] = ((1 + row["twr_usd"]) / (1 + prev["twr_usd"]) - 1.0
                                   if 1 + prev["twr_usd"] else None)
            pk = prev["kospi"]
            pk_usd = pk / prev["fx"] if pk and prev.get("fx") else None
            row["kospi_week"] = k / pk - 1.0 if k and pk else None
            row["kospi_week_usd"] = k_usd / pk_usd - 1.0 if k_usd and pk_usd else None
        out.append(row)
        prev = row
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

    def kospi_change(a, b, usd=False):
        ka, kb = (kospi.at(a["date"]), kospi.at(b["date"])) if kospi else (None, None)
        if usd:
            ka = ka / a["fx"] if ka and a.get("fx") else None
            kb = kb / b["fx"] if kb and b.get("fx") else None
        return kb / ka - 1.0 if ka and kb else None

    def annual(g):
        return (g ** (365 / days) - 1.0) if days > 0 and g > 0 else None
    u_last, u_base = 1 + last["twr_usd"], 1 + base["twr_usd"]
    rate = last.get("fx")
    return {"date": last["date"], "total": last["total"], "securities": last["securities"],
            "withdrawal": last["withdrawal"], "principal": last["principal"],
            "total_pl": last["total"] - last["principal"],
            "twr": last["twr"], "twr_annual": annual(g_last),
            "twr_ytd": g_last / g_base - 1.0 if g_base else None,
            "kospi": kospi_change(first_money, last),
            "kospi_ytd": kospi_change(base, last),
            "fx": rate, "total_usd": _usd(last["total"], rate), "securities_usd": _usd(last["securities"], rate),
            "withdrawal_usd": _usd(last["withdrawal"], rate), "principal_usd": last["principal_usd"],
            "total_pl_usd": (last["total"] / rate - last["principal_usd"]) if rate else None,
            "twr_usd": last["twr_usd"], "twr_usd_annual": annual(u_last),
            "twr_usd_ytd": u_last / u_base - 1.0 if u_base else None,
            "kospi_usd": kospi_change(first_money, last, usd=True),
            "kospi_usd_ytd": kospi_change(base, last, usd=True),
            "since": first_money["date"]}


def build(inputs: dict, today: str) -> dict:
    """Everything the tab shows, from AssetTrendThread's result: {"daily",
    "weekly", "summary", "missing", "fx_source"} (missing = held tickers
    without a price series, valued at their buy price; fx_source = where
    USD/KRW came from, passed through)."""
    flows, trades = inputs.get("flows", []), inputs.get("trades", [])
    prices = {t: Series(p) for t, p in inputs.get("prices", {}).items()}
    kospi, fx = Series(inputs.get("kospi", {})), Series(inputs.get("fx", {}))
    us = {t["ticker"] for t in trades if is_us_market(t.get("market"))}
    days = valuation_days(flows, trades, kospi.dates, today)
    daily = chain_twr(daily_values(flows, trades, prices, fx, days, us))
    return {"daily": daily, "weekly": weekly_rows(daily, kospi),
            "summary": summary(daily, kospi, today[:4]),
            "breakdown": pl_breakdown(flows, trades, prices, fx, us, today),
            "missing": sorted(t for t, s in prices.items() if not s),
            "fx_source": inputs.get("fx_source", "base")}


_INCOME_PARTS = ("dividend", "interest", "cma_interest", "other")
PL_PARTS = ("realized", "unrealized", *_INCOME_PARTS)
# The P/L breakdown has one row per month from this month on (user direction
# 2026-12-02); whatever is dated before it is one row keyed PL_BEFORE, so the
# rows still add up to total - principal.
PL_MONTH_START = "2025-01"
PL_BEFORE = "before"


def _month_end(month: str) -> str:
    """The last day of "YYYY-MM"."""
    year, mon = int(month[:4]), int(month[5:7])
    return f"{month}-{calendar.monthrange(year, mon)[1]:02d}"


def _month_range(first: str, last: str) -> list[str]:
    """Every "YYYY-MM" from `first` to `last`, both included."""
    out = []
    year, mon = int(first[:4]), int(first[5:7])
    while f"{year:04d}-{mon:02d}" <= last:
        out.append(f"{year:04d}-{mon:02d}")
        year, mon = (year + 1, 1) if mon == 12 else (year, mon + 1)
    return out


def unrealized_at(trades: list[dict], prices: dict, fx: Series, us_tickers: set[str], day: str) -> float:
    """Value of the lots held at `day`'s close minus what they cost."""
    out = 0.0
    for t in trades:
        qty = _held_qty(t, day)
        if qty:
            out += qty * _close(t, day, prices, fx, us_tickers)[0] - _cost(t, qty)
    return out


def _realized(t: dict, today: str) -> float:
    """The lot's realized P/L; 0 for a lot not sold by `today`."""
    if not t.get("sell_date") or t["sell_date"] > today:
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

    Returns {"total": {part: amount, "sum": ...}, "months": [{"month", parts...,
    "sum"}], "stocks": [{"ticker", "name", "realized", "unrealized",
    "dividend", "sum"}] (largest first)}.

    "months" has one row per month from PL_MONTH_START to today's month,
    every month in between included, so a month without a sale or income
    still shows what its holdings did (review 2026-12-02; per year until the
    user asked for months the same day). Realized P/L goes to the month of
    the sale, income to the month of its ledger date, and unrealized is its
    change over the month: the lots held at the month's last day (today for
    the current month) at that day's close minus their cost, minus the same
    at the end of the row before. Whatever is dated before PL_MONTH_START --
    a sale, income, or a lot bought by then -- is one leading row with
    "month" == PL_BEFORE (unrealized as of the day before PL_MONTH_START),
    present only when there is such a record, so the rows add up to the
    total exactly. Nothing recorded gives no rows. A sale dated after `today`
    has not happened yet: the lot is still held."""
    def empty():
        return dict.fromkeys(PL_PARTS, 0.0)
    months: dict[str, dict] = {}

    def bucket(date: str) -> dict:
        key = date[:7]
        return months.setdefault(key if key >= PL_MONTH_START else PL_BEFORE, empty())
    stocks: dict[str, dict] = {}
    names = {}
    for t in trades:
        ticker = t.get("ticker") or t.get("company") or ""
        names.setdefault(ticker, t.get("company") or ticker)
        st = stocks.setdefault(ticker, {"realized": 0.0, "unrealized": 0.0, "dividend": 0.0})
        r = _realized(t, today)
        if t.get("sell_date") and t["sell_date"] <= today:
            st["realized"] += r
            bucket(t["sell_date"])["realized"] += r
        held = _held_qty(t, today)
        if held:
            st["unrealized"] += held * _close(t, today, prices, fx, us_tickers)[0] - _cost(t, held)
    by_name = {t.get("company"): (t.get("ticker") or t.get("company")) for t in trades}
    for f in flows:
        if f["kind"] not in _INCOME_PARTS or f["date"] > today:
            continue
        bucket(f["date"])[f["kind"]] += float(f["amount"])
        if f["kind"] == "dividend":
            ticker = by_name.get(f.get("name") or "") or (f.get("name") or tr("(종목 없음)", "(no stock)"))
            names.setdefault(ticker, f.get("name") or ticker)
            stocks.setdefault(ticker, {"realized": 0.0, "unrealized": 0.0, "dividend": 0.0})["dividend"] += \
                float(f["amount"])
    bought = [t["buy_date"] for t in trades if t.get("buy_date") and t["buy_date"] <= today]
    if any(d[:7] < PL_MONTH_START for d in bought):
        months.setdefault(PL_BEFORE, empty())
    if months or bought:
        for month in _month_range(PL_MONTH_START, today[:7]):
            months.setdefault(month, empty())
    order = sorted(months, key=lambda m: (m != PL_BEFORE, m))
    before_end = (_dt.date.fromisoformat(PL_MONTH_START + "-01") - _dt.timedelta(days=1)).isoformat()
    prev = 0.0
    total = empty()
    month_rows = []
    for month in order:
        if month == PL_BEFORE:
            end = min(today, before_end)
        else:
            end = today if month == today[:7] else _month_end(month)
        row = months[month]
        now = unrealized_at(trades, prices, fx, us_tickers, end)
        row["unrealized"] = now - prev
        prev = now
        row["sum"] = sum(row[k] for k in PL_PARTS)
        for k in PL_PARTS:
            total[k] += row[k]
        month_rows.append({"month": month, **row})
    total["sum"] = sum(total[k] for k in PL_PARTS)
    stock_rows = [{"ticker": k, "name": names.get(k, k), **v, "sum": v["realized"] + v["unrealized"] + v["dividend"]}
                  for k, v in stocks.items()]
    stock_rows.sort(key=lambda r: r["sum"], reverse=True)
    return {"total": total, "months": month_rows, "stocks": stock_rows}
