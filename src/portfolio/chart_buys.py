"""portfolio/chart_buys.py — the buys of a stock still held, in the units of
its MA chart (pure, no Qt and no network; docs/ui.md 8.137).

The trades keep the won price and the shares of their day, while the chart's
closes are adjusted for later splits and a US stock's are in dollars. Each
open lot is therefore put through Total Asset's split rule
(assets_calc.split_adjusted: the KIS-settled factor, else fill price over
that day's close) and a US price is divided by its day's USD/KRW.
"""
from __future__ import annotations

from dataclasses import dataclass

from data_fetcher import is_us_market
from portfolio.assets_calc import Series, split_adjusted


@dataclass(frozen=True)
class ChartBuy:
    """One star: `qty` shares bought on `date` (YYYY-MM-DD) at `price`, in
    the chart's currency and current shares."""
    date: str
    price: float
    qty: float


def open_lots(trades: list[dict], ticker: str) -> list[dict]:
    """The lots of `ticker` not sold yet (Trading History's rule: neither a
    sell date nor a sell price; the sold part of a lot is its own record)."""
    want = str(ticker or "").strip().upper()
    return [t for t in trades
            if want and str(t.get("ticker") or "").strip().upper() == want and t.get("buy_date")
            and not t.get("sell_date") and not t.get("sell_price")]


def chart_buys(lots: list[dict], closes: dict[str, float], fx: dict[str, float] | None = None,
               splits: dict[str, float] | None = None) -> list[ChartBuy]:
    """The stars of the open `lots` of one ticker, oldest first. `closes` is
    its split-adjusted series (date -> close, dollars for a US stock), `fx`
    USD/KRW by date, `splits` orig_key -> factor settled by the KIS balance.
    Buys of one day at one price are one star. A US lot without a rate is
    left out: its won price has no place on a dollar axis."""
    rates = Series(fx or {})
    us = {t["ticker"] for t in lots if is_us_market(t.get("market"))}
    series = Series(closes)         # one ticker: one series for every lot (perf review 2026-12-12)
    prices = {t["ticker"]: series for t in lots}
    merged: dict[tuple, float] = {}
    for t in split_adjusted(lots, prices, rates, us, splits):
        price, qty = float(t.get("buy_price") or 0.0), float(t.get("qty") or 0.0)
        if t["ticker"] in us:
            rate = rates.at(t["buy_date"])
            price = price / rate if rate else 0.0
        if price <= 0 or qty <= 0:
            continue
        key = (t["buy_date"][:10], round(price, 4))
        merged[key] = merged.get(key, 0.0) + qty
    return [ChartBuy(day, price, qty) for (day, price), qty in sorted(merged.items())]
