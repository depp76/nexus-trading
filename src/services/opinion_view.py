"""services/opinion_view.py — the MA chart's 리포트 tab: the brokers' target prices of a KR stock
(docs/ui.md 8.238).

KIS gives each opinion's date, broker, wording and target, not the target before it: that is the same
broker's one before in the year asked for. A target from before a stock split is in other shares than today's
price: it is shown as given, and takes no part in the averages, the chart or a comparison across the split.
Not a trading signal: no strategy or backtest reads this.
"""
from __future__ import annotations

import datetime as _dt
import logging
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor

from data_fetcher import (
    get_broker_opinions, get_historical_data, get_kr_prices, kis_error_text, kr_fund_codes, now_kst, start_date,
)
from i18n import tr
from portfolio.split_calc import split_factor
from services.estimate_view import stock_estimates
from services.news import window_start

logger = logging.getLogger(__name__)

STALE_DAYS = 30              # the newest opinion older than this is pointed out


def _closes(ticker: str) -> list:
    """[(YYYY-MM-DD, close)] oldest first; [] when the history cannot be had (the opinions still show)."""
    try:
        df = get_historical_data(ticker, start_date())
        if df is None or df.is_empty():
            return []
        return [(str(d)[:10], float(c)) for d, c in zip(df["Date"], df["Close"]) if c is not None and c > 0]
    except Exception:
        # boundary: third-party history sources; the tab opens without the price line.
        logger.warning("Closes of %s failed", ticker, exc_info=True)
        return []


def _price(ticker: str, closes: list) -> float | None:
    """The price now, else the last close."""
    try:
        now = get_kr_prices([ticker]).get(ticker)
    except Exception:
        # boundary: the quote providers; the last close stands in.
        logger.warning("Price of %s failed", ticker, exc_info=True)
        now = None
    return now or (closes[-1][1] if closes else None)


def _same_word(a: str, b: str) -> bool:
    return a.replace(" ", "").casefold() == b.replace(" ", "").casefold()


def opinion_rows(rows: list, closes: list, price: float | None) -> list:
    """`rows` (newest first) with `change` (the target against the same broker's one before, a fraction; None when
    there is nothing to compare with), `upside` (against `price`), `split` (in the shares of before a split) and
    `prev_opinion` only where the opinion changed."""
    days = [d for d, _ in closes]
    before: dict = {}        # broker -> (target, split factor)
    out = []
    for r in reversed(rows):
        i = bisect_left(days, r["date"])
        factor = split_factor(r["prev_close"] or 0, closes[i - 1][1] if i else None)
        target, last = r["target"], before.get(r["broker"])
        out.append({
            "date": r["date"], "broker": r["broker"], "opinion": r["opinion"], "target": target,
            "prev_opinion": "" if _same_word(r["prev_opinion"], r["opinion"]) else r["prev_opinion"],
            "change": target / last[0] - 1 if target and last and last[1] == factor else None,
            "upside": target / price - 1 if target and price and factor == 1 else None,
            "split": factor != 1,
        })
        if target:
            before[r["broker"]] = (target, factor)
    return out[::-1]


def summary(rows: list, since: str, price: float | None) -> dict:
    """The targets in force: each broker's newest opinion since `since`, one that still names a target."""
    newest: dict = {}
    for r in rows:
        if r["date"] >= since:
            newest.setdefault(r["broker"], r)
    held = [r for r in newest.values() if r["target"] and not r["split"]]
    targets = [r["target"] for r in held]
    changes = [r["change"] for r in held if r["change"] is not None]
    mean = sum(targets) / len(targets) if targets else None
    return {"since": since, "brokers": len(held), "mean": mean, "high": max(targets, default=None),
            "low": min(targets, default=None), "upside": mean / price - 1 if mean and price else None,
            "up": sum(c > 0 for c in changes), "same": sum(c == 0 for c in changes), "down": sum(c < 0 for c in changes),
            "unknown": len(held) - len(changes)}


def _estimates(ticker: str) -> dict | None:
    try:
        return stock_estimates(ticker)
    except Exception:
        # boundary: another provider's table; the opinions show without it.
        logger.warning("Estimates of %s failed", ticker, exc_info=True)
        return None


def stock_opinions(ticker: str, now: _dt.datetime | None = None) -> dict:
    """GET /api/opinions's answer. Never raises for a KIS failure: `status` is "failed" with its message.
    `estimates` (services/estimate_view.py, or None) comes with every status but a fund's."""
    if ticker in kr_fund_codes([ticker]).codes:
        return {"status": "none", "message": tr("ETF · ETN에는 증권사 투자의견이 없습니다.", "ETFs and ETNs have no broker opinions.")}
    with ThreadPoolExecutor(max_workers=1) as exe:       # Naver is asked beside KIS
        estimates = exe.submit(_estimates, ticker)
        return {**_opinions(ticker, now), "estimates": estimates.result()}


def _opinions(ticker: str, now: _dt.datetime | None) -> dict:
    try:
        got = get_broker_opinions(ticker)
    except Exception as e:
        # boundary: KIS (off, refused, unreachable); the page still offers the search link.
        logger.warning("Opinions of %s failed: %s", ticker, kis_error_text(e), exc_info=True)
        return {"status": "failed", "message": kis_error_text(e)}
    if not got.rows:
        return {"status": "none", "message": tr("최근 1년간 증권사 투자의견이 없습니다.", "No broker opinions in the last year.")}
    today = (now or now_kst()).date()
    closes = _closes(ticker)
    price = _price(ticker, closes)
    rows = opinion_rows(got.rows, closes, price)
    first = min(rows[-1]["date"], (today - _dt.timedelta(days=365)).isoformat())
    return {
        "status": "ok", "at": got.at.strftime("%Y-%m-%d %H:%M"), "price": price, "latest": rows[0]["date"],
        "stale": (today - _dt.date.fromisoformat(rows[0]["date"])).days > STALE_DAYS,
        "summary": summary(rows, window_start(today).isoformat(), price),
        "rows": rows, "closes": [[d, c] for d, c in closes if d >= first],
    }
