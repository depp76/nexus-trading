"""data/flows.py — Daily per-stock investor net-purchase history (foreigner /
institution / retail) with a per-ticker JSON cache under cache/investor_flows/.

Source: the Naver Finance frgn page scraped by
``data.collectors.naver.fetch_investor_trend_paged`` (60 rows per page, back
years). Quantities are net shares; the Trend Following dataset multiplies them
by the same row's close to get a KRW amount. Investor data is final only after
the close, so anything built from day t is acted on at t+1 (spec 5) -- the
caller's job, this module just serves the rows.

Also ``fetch_investor_trend``, the MA chart's 60 days (docs/ui.md 8.103):
Naver first, KIS's inquire-investor when Naver gives nothing.

Sits at the collectors' level (imports only ``data.collectors.naver`` /
``data.collectors.kis`` and ``paths``); ``data.market`` must not be imported here.
"""
from __future__ import annotations

import logging
import os
import threading
from datetime import date, datetime, timedelta

import polars as pl

from paths import FLOWS_CACHE_DIR
from data.collectors import kis
from data.collectors.naver import _fetch_index_investor_trend, _fetch_investor_trend_naver, fetch_investor_trend_paged
from data.cache import load_json_cache, save_json_cache

logger = logging.getLogger(__name__)

_FLOW_COLUMNS = ["Date", "Close", "Foreigner", "Institution", "Retail"]
_CACHE_LOCK = threading.Lock()
# How many tickers page through Naver at once. One ticker's fetch is a chain of
# sequential 60-row pages (the cursor is the oldest date of the page before), so
# this is also the number of concurrent requests. It was 2 while a ticker's
# pages were fetched 8 at a time; with sequential paging that made a cold
# 200-name, 4-year load take 324 s (2026-11-16). 16 tickers, 1,300 rows each:
# 19.3 s at 2, 5.1 s at 8, same rows and no errors; the Universe refresh
# already runs 30 requests at once against the same host.
FLOW_FETCH_CONCURRENCY = 8
_FETCH_SEMAPHORE = threading.BoundedSemaphore(FLOW_FETCH_CONCURRENCY)


def _cache_path(ticker: str) -> str:
    return os.path.join(FLOWS_CACHE_DIR, f"{ticker}.json")


def _parse_date(s) -> date | None:
    s = str(s or "").strip().replace(".", "-")
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _load_cache(ticker: str) -> dict:
    def parse(raw: dict) -> dict:
        rows = {r["Date"]: r for r in raw.get("rows", []) if r.get("Date")}
        return {"covers_from": raw.get("covers_from"), "rows": rows}
    # An unreadable file (or one of another shape) is refetched.
    return load_json_cache(_cache_path(ticker), parse, default=lambda: {"covers_from": None, "rows": {}},
                           log=logger, what=f"investor flow ({ticker})")


def _save_cache(ticker: str, cache: dict) -> None:
    payload = {
        "covers_from": cache.get("covers_from"),
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "rows": [cache["rows"][k] for k in sorted(cache["rows"])],
    }
    save_json_cache(_cache_path(ticker), payload, log=logger, what=f"investor flow ({ticker})", ensure_ascii=False)


def _business_days_between(a: date, b: date) -> int:
    if b <= a:
        return 0
    days = 0
    d = a
    while d < b:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days += 1
    return days


def _last_expected_session(today: date) -> date:
    """Latest date a completed row can exist for: yesterday on weekdays, the
    previous Friday over the weekend (today's row is only final after the close)."""
    d = today - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _normalise_rows(raw_rows: list) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in raw_rows or []:
        d = _parse_date(r.get("Date"))
        if d is None:
            continue
        try:
            out[d.isoformat()] = {
                "Date": d.isoformat(),
                "Close": float(r.get("Close", 0) or 0),
                "Foreigner": float(r.get("Foreigner", 0) or 0),
                "Institution": float(r.get("Institution", 0) or 0),
                "Retail": float(r.get("Retail", 0) or 0),
            }
        except (TypeError, ValueError):
            continue
    return out


def _rows_to_frame(rows: dict[str, dict], start: date) -> pl.DataFrame:
    recs = [r for k, r in sorted(rows.items()) if _parse_date(k) >= start]
    if not recs:
        return pl.DataFrame(schema={"Date": pl.Date, "Close": pl.Float64, "Foreigner": pl.Float64,
                                    "Institution": pl.Float64, "Retail": pl.Float64})
    return pl.DataFrame({
        "Date": [_parse_date(r["Date"]) for r in recs],
        "Close": [r["Close"] for r in recs],
        "Foreigner": [r["Foreigner"] for r in recs],
        "Institution": [r["Institution"] for r in recs],
        "Retail": [r["Retail"] for r in recs],
    })


def get_investor_flows(ticker: str, start: str, today: date | None = None) -> pl.DataFrame:
    """Daily rows (Date, Close, Foreigner, Institution, Retail) from `start`
    (YYYY-MM-DD) to the last completed session, served from the cache when it
    already covers that range and fetched (and cached) otherwise."""
    ticker = str(ticker).zfill(6)
    start_d = _parse_date(start) or date(2000, 1, 1)
    today = today or date.today()
    last_needed = _last_expected_session(today)

    with _CACHE_LOCK:
        cache = _load_cache(ticker)
    rows = cache["rows"]
    covers_from = _parse_date(cache.get("covers_from")) if cache.get("covers_from") else None
    have_dates = sorted(rows)
    newest = _parse_date(have_dates[-1]) if have_dates else None

    need_history = covers_from is None or covers_from > start_d
    need_recent = newest is None or newest < last_needed
    if need_history or need_recent:
        if need_history or newest is None:
            days = _business_days_between(start_d, today) + 10
        else:
            days = _business_days_between(newest, today) + 5
        try:
            with _FETCH_SEMAPHORE:
                fetched, complete = fetch_investor_trend_paged(ticker, days=days)
        except Exception:
            # boundary: one ticker's failed fetch falls back to its cached rows; the fetcher catches HTTP errors itself.
            logger.warning("investor flow fetch failed for %s", ticker, exc_info=True)
            fetched, complete = [], False
        # Only completed sessions: a row of today read during the session is
        # provisional, and once cached it was never fetched again (code review
        # fable 2026-12-08 data 3). The next fetch overlaps the newest rows, so
        # one cached before this rule is replaced then.
        new_rows = {k: r for k, r in _normalise_rows(fetched).items() if k <= last_needed.isoformat()}
        if new_rows and not complete and newest is not None and min(new_rows) > newest.isoformat():
            # A walk cut short by a failed page that does not reach back to the cached
            # rows would leave a gap behind the new newest row, which later calls would
            # never fill (they only fetch past the newest row). Keep the cache as it is.
            logger.warning("investor flow fetch for %s incomplete and not contiguous; not cached", ticker)
            new_rows = {}
        if new_rows:
            with _CACHE_LOCK:
                # Re-read under the lock: another thread may have saved this ticker
                # while this one was on the network (review_agy.md H1).
                cache = _load_cache(ticker)
                disk_newest = max(cache["rows"]) if cache["rows"] else None
                cache["rows"].update(new_rows)
                if complete and (need_history or newest is None):
                    cache["covers_from"] = _merged_covers_from(cache.get("covers_from"), disk_newest, start_d)
                _save_cache(ticker, cache)
            rows = cache["rows"]
    return _rows_to_frame({k: r for k, r in rows.items() if k <= last_needed.isoformat()}, start_d)


def _merged_covers_from(disk_covers_from, disk_newest, start_d: date) -> str:
    """covers_from after a complete walk from today back to `start_d`. The file's
    own, earlier covers_from (e.g. saved by another thread meanwhile) is kept only
    when its rows reach `start_d`, so the two ranges join without a gap."""
    other = _parse_date(disk_covers_from) if disk_covers_from else None
    if other is not None and other < start_d and disk_newest and disk_newest >= start_d.isoformat():
        return other.isoformat()
    return start_d.isoformat()


_INDEX_TICKERS = {"KS11": "KOSPI", "KOSPI": "KOSPI", "^KS11": "KOSPI",
                  "KQ11": "KOSDAQ", "KOSDAQ": "KOSDAQ", "^KQ11": "KOSDAQ"}


def fetch_investor_trend(ticker, days: int = 60) -> list:
    """Daily net purchases (shares) per investor group, newest first, up to
    `days` rows, for the MA chart (docs/ui.md 8.103): Naver's trend API first
    (foreigner / institution / retail, the same groups KIS gives), KIS's
    inquire-investor when Naver gives nothing -- it was the other way round
    until 2026-12-08, one KIS call per chart opened. KOSPI / KOSDAQ come from
    Naver's index trend. [] when neither answers."""
    if isinstance(ticker, int):
        ticker = f"{ticker:06d}"
    elif isinstance(ticker, str) and ticker.isdigit():
        ticker = ticker.zfill(6)
    if ticker in _INDEX_TICKERS:
        return _fetch_index_investor_trend(_INDEX_TICKERS[ticker], days)
    rows = _fetch_investor_trend_naver(ticker, days)
    if rows:
        return rows
    try:
        rows = kis.fetch_kis_investor_trend(ticker, days)
    except kis.KIS_ERRORS as e:
        logger.warning("[fetch_investor_trend] Naver gave nothing and KIS failed for %s: %s",
                       ticker, kis.kis_error_text(e))
        return []
    if rows:
        logger.info("[fetch_investor_trend] %s from KIS (Naver gave nothing)", ticker)
    return rows
