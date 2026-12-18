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
``data.collectors.kis``, ``data.krx_calendar`` and ``paths``); ``data.market``
must not be imported here.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, datetime, timedelta

import polars as pl

from paths import FLOWS_CACHE_DIR
from data.collectors import kis
from data.collectors.naver import _fetch_index_investor_trend, _fetch_investor_trend_naver, fetch_investor_trend_paged
from data.cache import kr_index_name, load_json_cache, now_kst, save_json_cache
from data.krx_calendar import get_krx_sessions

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


# today -> (last expected session, read from the KRX calendar, time.monotonic()).
# A day worked out by the weekday rule because the calendar had no answer is
# asked of the calendar again after _SESSION_RETRY_SEC.
_SESSION_MEMO: dict = {}
_SESSION_RETRY_SEC = 600.0
_SESSION_MEMO_DAYS = 7            # older `today` keys are dropped on insert (a 24/7 server)
_SESSION_LOOKBACK_DAYS = 20       # longer than any KRX holiday run (Chuseok + a weekend)
# ticker -> (last expected session, time.monotonic()) of a fetch that answered
# but had no row for that session (a halted stock): not asked again for that
# session within _RECENT_RECHECK_SEC.
_RECENT_CHECKED: dict = {}
_RECENT_RECHECK_SEC = 3600.0


def _last_expected_session(today: date) -> date:
    """Latest date a completed row can exist for (today's row is only final
    after the close): the last KRX session before `today` (data.krx_calendar,
    code review 2026-12-12 P2 -- a holiday was taken for a missing row and
    every call fetched again), else the last weekday before it."""
    memo = _SESSION_MEMO.get(today)
    if memo is not None and (memo[1] or time.monotonic() - memo[2] < _SESSION_RETRY_SEC):
        return memo[0]
    day, known = today - timedelta(days=1), False
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    try:
        sessions = get_krx_sessions(today - timedelta(days=_SESSION_LOOKBACK_DAYS), today - timedelta(days=1))
    except kis.KIS_ERRORS as e:          # RuntimeError (no answer) included
        logger.debug("KRX calendar unavailable for the flows' last session, weekday rule: %s", e)
    else:
        if sessions:
            day, known = sessions[-1], True
    for old in [d for d in list(_SESSION_MEMO) if abs((today - d).days) > _SESSION_MEMO_DAYS]:
        _SESSION_MEMO.pop(old, None)
    _SESSION_MEMO[today] = (day, known, time.monotonic())
    return day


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
    today = today or now_kst().date()
    last_needed = _last_expected_session(today)

    with _CACHE_LOCK:
        cache = _load_cache(ticker)
    rows = cache["rows"]
    covers_from = _parse_date(cache.get("covers_from")) if cache.get("covers_from") else None
    have_dates = sorted(rows)
    newest = _parse_date(have_dates[-1]) if have_dates else None

    need_history = covers_from is None or covers_from > start_d
    need_recent = newest is None or newest < last_needed
    checked = _RECENT_CHECKED.get(ticker)
    if (need_recent and not need_history and checked is not None and checked[0] == last_needed
            and time.monotonic() - checked[1] < _RECENT_RECHECK_SEC):
        need_recent = False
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
        if fetched and last_needed.isoformat() not in new_rows:
            _RECENT_CHECKED[ticker] = (last_needed, time.monotonic())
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
    index = kr_index_name(ticker)
    if index:
        return _fetch_index_investor_trend(index, days)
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
