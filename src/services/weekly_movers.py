"""services/weekly_movers.py — Trading Universe's 주간 등락 window (docs/ui.md 8.182): for one market,
every week from three months ago to now, the thirty stocks that rose most and the thirty that
fell most over the week, with their returns and the week's last close.

Exchange-traded products (ETFs and ETNs, which the Universe files under KOSPI / KOSDAQ) are left
out unless the window's ETF 제외 toggle is switched off (data.listing.kr_fund_codes: the ETF listing
and the ETN code range).

A week is a calendar week, Monday to Sunday, of the stock's own trading days. Its return is the
week's last close over the previous week's last close, minus one; a stock without a bar in either
week has no return that week. The current week is included while it runs (`partial`), on the
newest bar there is.

The closes are the ones the Universe rows are computed from: a KR code's daily bars from Naver,
which since 2026-09-14 are the combined KRX + NXT bars -- so a stock NXT trades closes at its last
NXT price (data.history COMBINED_BARS_FROM, docs/ui.md 8.106) -- and a US stock's
split-adjusted, dividend-unadjusted closes (get_valuation_history, 8.154). Both are mostly in the
history cache after a Universe load.

`weekly_strength` reads the same answer for the 종목 menu's 주간 강세 (docs/ui.md 8.225): the stocks that
kept coming up among the risers in the last four finished weeks.

Imports data access from data_fetcher only, nothing from Qt (tests/test_services_qt_free.py).
"""
import datetime as _dt
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from data_fetcher import get_historical_data, get_valuation_history, is_kr_code, kr_fund_codes, now_kst, start_date

logger = logging.getLogger(__name__)

MARKETS = ("KOSPI", "KOSDAQ", "NASDAQ 100", "S&P500")
MONTHS = 3          # the window: from three months ago to now
TOP_N = 30          # the risers and the fallers listed a week (10 until 2026-12-18's second change, 20 until 2026-12-19)
WORKERS = 8         # the history reads run in parallel; most are cache hits
STRENGTH_WEEKS = 4      # 주간 강세 (docs/ui.md 8.225): the finished calendar weeks looked at
STRENGTH_MIN_HITS = 2   # ... and in how many of them the stock is among the risers
US_MARKETS = ("NASDAQ 100", "S&P500")
CACHE_TTL_S = 300   # a market's answer is kept this long (the bars move every few minutes at most)

_cache: dict = {}     # (market, exclude_funds) -> (signature, time, answer)
_wanted: dict = {}    # (market, exclude_funds) -> the signature asked for last
_cache_lock = threading.Lock()


def week_start(day: _dt.date) -> _dt.date:
    """The Monday of `day`'s week."""
    return day - _dt.timedelta(days=day.weekday())


def months_back(day: _dt.date, months: int) -> _dt.date:
    """`day` `months` calendar months earlier, on the month's last day when it has no such day."""
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    m += 1
    for d in range(day.day, 27, -1):
        try:
            return _dt.date(y, m, d)
        except ValueError:
            continue
    return _dt.date(y, m, min(day.day, 28))


def weekly_closes(bars) -> dict:
    """{monday: (last trading day, close)} of an iterable of (date, close); bars without a positive
    close are left out."""
    out: dict = {}
    for day, close in bars:
        if day is None or close is None:
            continue
        try:
            close = float(close)
        except (TypeError, ValueError):
            continue
        if not (close > 0 and math.isfinite(close)):     # NaN and infinity as well (codex.md 2026-12-18 P0)
            continue
        if isinstance(day, _dt.datetime):
            day = day.date()
        key = week_start(day)
        last = out.get(key)
        if last is None or day >= last[0]:
            out[key] = (day, close)
    return out


def weekly_returns(closes: dict, weeks: list) -> dict:
    """{monday: (return %, close, last day, the week before's close)} for each of `weeks` with a
    close in it and in the week before it."""
    out = {}
    for monday in weeks:
        now = closes.get(monday)
        before = closes.get(monday - _dt.timedelta(days=7))
        if now is None or before is None:
            continue
        ret = (now[1] / before[1] - 1.0) * 100.0
        if math.isfinite(ret):          # a tiny close before a huge one overflows
            out[monday] = (ret, now[1], now[0], before[1])
    return out


def rank_weeks(stocks: list, weeks: list, today: _dt.date, top_n: int = TOP_N) -> list:
    """The window's weeks, oldest first: {start, end, partial, top, bottom}. `stocks` are
    (row, weekly_returns' dict); an entry's `base` is the week before's close, the return's start.
    `top` lists the `top_n` highest returns, highest
    first, `bottom` the `top_n` lowest, lowest first. A tie is broken by the ticker."""
    out = []
    for monday in weeks:
        entries = []
        last_day = None
        for row, returns in stocks:
            got = returns.get(monday)
            if got is None:
                continue
            ret, close, day, base = got
            last_day = day if last_day is None or day > last_day else last_day
            entries.append({"ticker": row.get("ticker"), "name": row.get("name") or row.get("ticker"),
                            "ret": ret, "base": base, "close": close})
        if not entries:
            continue
        top = sorted(entries, key=lambda e: (-e["ret"], e["ticker"]))[:top_n]
        bottom = sorted(entries, key=lambda e: (e["ret"], e["ticker"]))[:top_n]
        sunday = monday + _dt.timedelta(days=6)
        out.append({"start": monday, "end": last_day, "partial": sunday >= today and today.weekday() < 5,
                    "count": len(entries), "top": top, "bottom": bottom})
    return out


def in_market(row: dict, market: str) -> bool:
    """A stock row of `market`: its own market or, for a name in two, one in `also_in`."""
    if row.get("is_index"):
        return False
    return row.get("market") == market or market in (row.get("also_in") or [])


def market_members(rows: list, market: str) -> list:
    """The Universe stock rows of `market`."""
    return [r for r in rows if in_market(r, market) and r.get("ticker")]


def _closes_of(ticker: str) -> dict:
    """The weekly closes of one stock; {} when its bars cannot be read (logged)."""
    try:
        read = get_historical_data if is_kr_code(ticker) else get_valuation_history
        df = read(ticker, start_date())
        if df is None or df.is_empty() or "Date" not in df.columns or "Close" not in df.columns:
            return {}
        return weekly_closes(zip(df.get_column("Date").to_list(), df.get_column("Close").to_list()))
    except Exception:
        # boundary: one stock's failure leaves it out of the ranking, not the window empty.
        logger.warning("weekly_movers: no bars for %s", ticker, exc_info=True)
        return {}


def weekly_movers(rows: list, market: str, today: _dt.date | None = None, exclude_funds: bool = True) -> dict:
    """{market, from, weeks, stocks, missing, excluded, funds_unknown}: the 주간 등락 window's answer
    for `market` from the Universe rows `rows`. `missing` counts the market's stocks whose bars could
    not be read; with `exclude_funds` the KR ETFs / ETNs are left out (`excluded` of them), and
    `funds_unknown` is True when the ETF listing could not be read (only the ETNs left out)."""
    today = today or now_kst().date()
    first = week_start(months_back(today, MONTHS))
    weeks = []
    monday = first
    while monday <= today:
        weeks.append(monday)
        monday += _dt.timedelta(days=7)
    members = market_members(rows, market)
    excluded, funds_unknown = 0, False
    if exclude_funds:
        kr = [r["ticker"] for r in members if is_kr_code(r["ticker"])]
        if kr:
            funds = kr_fund_codes(kr)
            funds_unknown = not funds.complete
            excluded = sum(1 for r in members if r["ticker"] in funds.codes)
            members = [r for r in members if r["ticker"] not in funds.codes]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        closes = list(pool.map(lambda r: _closes_of(r["ticker"]), members))
    stocks = [(row, weekly_returns(c, weeks)) for row, c in zip(members, closes)]
    return {"market": market, "from": first, "weeks": rank_weeks(stocks, weeks, today),
            "stocks": len(members), "missing": sum(1 for c in closes if not c),
            "excluded": excluded, "funds_unknown": funds_unknown}


def composition(rows: list, market: str) -> tuple:
    """What a cached answer stands for: the market's stocks (code and name), sorted."""
    return tuple(sorted((str(r["ticker"]), str(r.get("name") or "")) for r in market_members(rows, market)))


def cached_weekly_movers(rows: list, market: str, exclude_funds: bool = True, today: _dt.date | None = None) -> dict:
    """weekly_movers, kept CACHE_TTL_S per market and ETF choice for as long as the market's stocks
    and the day stay the same -- not the rows' version, which moves every minute with the quotes.
    A stock added or removed, or a market that was still loading (no stocks: never kept), is
    computed again. Only the answer for the newest stocks asked for is kept: a late answer for an
    earlier set does not replace it (code review/codex.md 2026-12-18 P1)."""
    today = today or now_kst().date()
    key = (market, exclude_funds)
    sig = (today, composition(rows, market))
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] == sig and now - hit[1] < CACHE_TTL_S:
            return hit[2]
        _wanted[key] = sig
    got = weekly_movers(rows, market, today=today, exclude_funds=exclude_funds)
    with _cache_lock:
        if sig[1] and _wanted.get(key) == sig:
            _cache[key] = (sig, now, got)
    return got


def finished_weeks(market: str, today: _dt.date, n: int = STRENGTH_WEEKS) -> list:
    """The Mondays of the newest `n` finished calendar weeks, oldest first (`today` is Korea's date).
    A KR week is over on Saturday; a US one on Sunday, since Friday's session there runs into
    Saturday morning in Korea."""
    monday = week_start(today)
    if today.weekday() < (6 if market in US_MARKETS else 5):
        monday -= _dt.timedelta(days=7)
    return [monday - _dt.timedelta(days=7 * i) for i in reversed(range(n))]


def strong_stocks(answer: dict, window: list) -> list:
    """[{ticker, count, hits: [{start, end, rank, ret}]}] of a weekly_movers answer: the stocks among the
    risers (a return above 0) in at least STRENGTH_MIN_HITS weeks of `window` and among the fallers
    (below 0) in none, most weeks first. A week without a column counts for nobody and no
    earlier week takes its place (the 8.184 marks' rule)."""
    hits: dict = {}
    fell = set()
    wanted = set(window)
    for week in answer["weeks"]:
        if week["start"] not in wanted:
            continue
        for rank, e in enumerate(week["top"], 1):
            if e["ret"] > 0:
                hits.setdefault(e["ticker"], []).append(
                    {"start": week["start"], "end": week["end"], "rank": rank, "ret": e["ret"]})
        fell.update(e["ticker"] for e in week["bottom"] if e["ret"] < 0)
    out = [{"ticker": t, "count": len(h), "hits": h} for t, h in hits.items()
           if len(h) >= STRENGTH_MIN_HITS and t not in fell]
    return sorted(out, key=lambda s: (-s["count"], s["ticker"]))


def weekly_strength(rows: list, markets, today: _dt.date | None = None) -> dict:
    """{weeks, top_n, markets: {market: {from, to, stocks, funds_unknown}}}: the 주간 강세 stocks of each of `markets`,
    ETFs / ETNs left out; `from` / `to` are the Monday and the Friday the weeks looked at run between. The rule's last part, the price above its 60-day average, moves with the
    quotes and is the page's (web/src/universe/strength.ts). It narrows the list to look at;
    it is no buy signal (docs/ui.md 8.225 has the test that found no edge)."""
    today = today or now_kst().date()
    out = {}
    for market in markets:
        got = cached_weekly_movers(rows, market, today=today)
        window = finished_weeks(market, today)
        out[market] = {"from": window[0], "to": window[-1] + _dt.timedelta(days=4), "stocks": strong_stocks(got, window),
                       "funds_unknown": got["funds_unknown"]}
    return {"weeks": STRENGTH_WEEKS, "top_n": TOP_N, "markets": out}
