"""portfolio/chart_buys.py — the buys of a stock still held, in the units of
its MA chart (pure, no Qt and no network; docs/ui.md 8.137), and since
2026-12-18 the buys and sells of its sold lots (8.194: Trading History's
sold rows open the chart too).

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


@dataclass(frozen=True)
class ChartTrade:
    """One point of a sold lot (docs/ui.md 8.194): `side` "buy" or "sell", `qty`
    shares on `date` at `price`, in the chart's currency and current shares."""
    side: str
    date: str
    price: float
    qty: float


def sold_lots(trades: list[dict], ticker: str) -> list[dict]:
    """The lots of `ticker` sold (Trading History's rule: a sell date or a sell price)."""
    want = str(ticker or "").strip().upper()
    return [t for t in trades
            if want and str(t.get("ticker") or "").strip().upper() == want and t.get("buy_date")
            and (t.get("sell_date") or t.get("sell_price"))]


def chart_sold(lots: list[dict], closes: dict[str, float], fx: dict[str, float] | None = None,
               splits: dict[str, float] | None = None) -> list[ChartTrade]:
    """The buy and the sell points of the sold `lots` of one ticker, each put through
    Total Asset's split rule (assets_calc.split_adjusted: the buy and the sell side
    each by its own day) and a US price through its day's USD/KRW, as chart_buys.
    Points of one side, day and price are merged; a point without a price, a
    quantity or (US) a rate is left out. Sorted by date, buys before sells."""
    rates = Series(fx or {})
    us = {t["ticker"] for t in lots if is_us_market(t.get("market"))}
    series = Series(closes)
    prices = {t["ticker"]: series for t in lots}
    merged: dict[tuple, float] = {}
    for t in split_adjusted(lots, prices, rates, us, splits):
        for side, day, price, qty in (
                ("buy", t.get("buy_date"), t.get("buy_price"), t.get("qty")),
                ("sell", t.get("sell_date"), t.get("sell_price"), t.get("sell_qty") or t.get("qty"))):
            if not day:
                continue
            price, qty = float(price or 0.0), float(qty or 0.0)
            if t["ticker"] in us:
                rate = rates.at(str(day)[:10])
                price = price / rate if rate else 0.0
            if price <= 0 or qty <= 0:
                continue
            key = (str(day)[:10], side, round(price, 4))
            merged[key] = merged.get(key, 0.0) + qty
    return [ChartTrade(side, day, price, qty)
            for (day, side, price), qty in sorted(merged.items(), key=lambda kv: (kv[0][0], kv[0][1] != "buy", kv[0][2]))]
