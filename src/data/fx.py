"""data/fx.py — USD/KRW rate (Yahoo daily chart) with a session cache, and
the daily 매매기준율 (base rate) series Total Assets converts with."""
from datetime import datetime, timedelta
import logging
import threading
import time
import pandas as pd
import polars as pl
import requests

import paths
from data.cache import (
    PAYLOAD_ERRORS, _USD_KRW_CACHE, _YF_SESSION, now_kst, _USD_KRW_LOCK, _hist_df_is_stale, load_json_cache, save_json_cache,
)
from data.collectors.naver import fetch_naver_usd_krw_base_page
from data.frames import _to_polars

logger = logging.getLogger(__name__)

# The same request fdr.DataReader('USD/KRW') sends (FinanceDataReader's YahooDailyReader:
# symbol KRW=X, daily bars from 1980-01-01), made here so it can carry a timeout — fdr's
# requests.get has none, so an unresponsive host blocked the caller for the OS connect timeout.
# Sent on the shared Yahoo session (data.cache._YF_SESSION) with its own headers.
_USD_KRW_URL = "https://query2.finance.yahoo.com/v8/finance/chart/KRW=X"
_USD_KRW_HEADERS = {"user-agent": "Mozilla/5.0 AppleWebKit/537.36"}
_USD_KRW_START = datetime(1980, 1, 1)
_USD_KRW_TIMEOUT = (10, 15)  # (connect, read) seconds; connect covers three SYN retransmits
_USD_KRW_FALLBACK = 1450.0
# After a failed fetch, how long the cached rate (or, on a cold start while offline, the
# fallback rate) is served before the next call tries the network again.
_USD_KRW_RETRY_AFTER = timedelta(seconds=60)
# How long a fetched rate is served on a weekday. FX trades around the clock, so the
# daily-bar rule of _hist_df_is_stale (one refetch after the day's close) would serve the
# first fetch of the day until the evening.
_USD_KRW_RATE_TTL = timedelta(minutes=10)
# A refresh with a series cached asks only for the bars from this many days before its
# last one, not the whole history from 1980 (code review 2026-12-12 P2); the overlap
# replaces the cached last bars, which may have been read before they were final.
_USD_KRW_OVERLAP_DAYS = 7


def _fetch_usd_krw_history(start: datetime | None = None) -> pd.DataFrame:
    """Daily USD/KRW OHLC + Adj Close indexed by date, shaped like fdr's frame;
    from `start` (default _USD_KRW_START, the whole history)."""
    params = {
        "period1": int(time.mktime((start or _USD_KRW_START).timetuple())),
        "period2": int(time.mktime(datetime.today().timetuple())),
        "interval": "1d",
        "includeAdjustedClose": "true",
    }
    res = _YF_SESSION.get(_USD_KRW_URL, params=params, headers=_USD_KRW_HEADERS, timeout=_USD_KRW_TIMEOUT)
    res.raise_for_status()
    result = res.json()["chart"]["result"][0]
    index = _bar_dates(result["timestamp"], result.get("meta") or {})
    values = {**result["indicators"]["quote"][0], **result["indicators"]["adjclose"][0]}
    col_map = {"open": "Open", "high": "High", "low": "Low", "close": "Close",
               "volume": "Volume", "adjclose": "Adj Close"}
    df = pd.DataFrame(data=values, index=index).rename(columns=col_map)
    return df[list(col_map.values())]


def _bar_dates(timestamps, meta: dict) -> pd.DatetimeIndex:
    """The bars' trading days. KRW=X daily bars start at London midnight, so a UTC date
    labels each bar one day early in British summer time; the stamps are read in the
    exchange's time zone (meta.exchangeTimezoneName, else meta.gmtoffset) before the date
    is taken. Without either the UTC date is used, as before."""
    stamps = pd.to_datetime(timestamps, unit="s")
    tz_name = meta.get("exchangeTimezoneName")
    if tz_name:
        try:
            return stamps.tz_localize("UTC").tz_convert(tz_name).tz_localize(None).normalize()
        except (KeyError, ValueError, TypeError):   # an unknown zone name (ZoneInfo/pytz raise KeyError subclasses)
            logger.debug("USD/KRW: unknown exchange time zone %r", tz_name, exc_info=True)
    offset = meta.get("gmtoffset")
    if isinstance(offset, (int, float)) and not isinstance(offset, bool) and offset:
        return (stamps + pd.Timedelta(seconds=offset)).normalize()
    return stamps.normalize()


def _offline_rate() -> tuple[float, str]:
    """(rate, what it is) to serve when no rate has been fetched in this process:
    the newest 매매기준율 the base-rate cache holds (memo, else cache/usd_krw_base.json;
    no request), else the constant _USD_KRW_FALLBACK (code review 2026-12-18: the
    constant was served as if it were real)."""
    rows = _BASE_MEMO["rows"]
    if rows is None:
        rows = _load_base_cache()
    if rows:
        day = max(rows)
        if rows[day] > 0:
            return float(rows[day]), f"the base rate of {day}"
    return _USD_KRW_FALLBACK, "the constant"


def get_usd_krw_rate():
    """Returns USD/KRW FX rate. When the fetch fails: the last rate fetched,
    else the newest cached 매매기준율, else the constant _USD_KRW_FALLBACK --
    one WARNING line naming which."""
    usd_cache = _USD_KRW_CACHE
    with _USD_KRW_LOCK:
        if usd_cache["rate"] is not None and not _usd_krw_refetch_due(usd_cache):
            return usd_cache["rate"]
        # "source": None for a fetched rate, else what the fallback served was.
        if usd_cache["rate"] is not None and usd_cache.get("source") is None:
            fallback, fallback_src = usd_cache["rate"], "the cached"
        else:
            fallback, fallback_src = _offline_rate()
        rate = None
        logged = False
        try:
            df = _fetch_usd_krw_series(usd_cache.get("df"))
            close_s = df.get_column("Close").drop_nulls() if not df.is_empty() else None
            if close_s is not None and len(close_s) > 0:
                usd_cache["df"] = df
                usd_cache["fetched_at"] = now_kst(datetime)
                usd_cache["failed_at"] = None
                rate = float(close_s[-1])
        except requests.RequestException as e:
            # Network-level failures are transient; one line, the next call retries.
            logger.warning("USD/KRW rate fetch failed, using %s rate=%.1f: %s", fallback_src, fallback, e)
            logged = True
        except Exception:
            # boundary: callers rely on always getting a rate; this also covers a changed reply layout (Key/Index/Type/ValueError) and the pandas->polars conversion.
            # Anything else means the response layout changed, which needs the traceback.
            logger.error("USD/KRW rate parse failed, using %s rate=%.1f", fallback_src, fallback, exc_info=True)
            logged = True
        if rate is None:
            # Remember the failure so a cold-start fallback (no series cached) is retried
            # after _USD_KRW_RETRY_AFTER instead of being served until the process ends
            # (review_agy.md C1).
            if not logged:
                logger.warning("USD/KRW rate fetch gave no close, using %s rate=%.1f", fallback_src, fallback)
            rate = fallback
            usd_cache["source"] = None if fallback_src == "the cached" else fallback_src
            usd_cache["failed_at"] = now_kst(datetime)
        else:
            usd_cache["source"] = None
        usd_cache["rate"] = rate
        return rate


def _fetch_usd_krw_series(cached) -> pl.DataFrame:
    """The daily series after a refresh: the whole history without a cached
    series, else the cached rows before the newly fetched window plus that
    window (the last _USD_KRW_OVERLAP_DAYS before the cached last bar onward)."""
    if cached is None or cached.is_empty() or "Date" not in cached.columns:
        return _to_polars(_fetch_usd_krw_history())
    last = cached.get_column("Date").max()
    since = datetime.combine(last - timedelta(days=_USD_KRW_OVERLAP_DAYS), datetime.min.time())
    recent = _to_polars(_fetch_usd_krw_history(since))
    if recent.is_empty() or "Date" not in recent.columns:
        return recent
    first = recent.get_column("Date").min()
    return pl.concat([cached.filter(pl.col("Date") < first), recent], how="diagonal_relaxed")


def _usd_krw_refetch_due(usd_cache: dict) -> bool:
    """True when get_usd_krw_rate must try the network although a rate is cached.

    - Within _USD_KRW_RETRY_AFTER of a failed fetch: never, with or without a series
      (a stale series and a timing-out host used to retry on every call, each up to
      the request timeout under _USD_KRW_LOCK).
    - No series: only after a failure (review_agy.md C1). A rate without a series and
      without a failure stamp was seeded by a caller (tests) and counts as fresh.
    - A series: on a weekday once _USD_KRW_RATE_TTL has passed since the fetch, else
      by the daily-bar rule of _hist_df_is_stale (weekends; no fetch stamp)."""
    now = now_kst(datetime)      # the clock of the stamps and of _hist_df_is_stale
    failed_at = usd_cache.get("failed_at")
    if failed_at is not None and now - failed_at < _USD_KRW_RETRY_AFTER:
        return False
    df = usd_cache.get("df")
    if df is None:
        return failed_at is not None
    fetched_at = usd_cache.get("fetched_at")
    if now.weekday() < 5 and fetched_at is not None and now - fetched_at >= _USD_KRW_RATE_TTL:
        return True
    return _hist_df_is_stale(df, fetched_at)


def get_usd_krw_history() -> pl.DataFrame:
    """Daily USD/KRW (Date, Close) from the same cached Yahoo series the spot
    rate reads; empty when it cannot be fetched. The Trend Following research
    converts US prices to KRW with it (spec 9-25)."""
    get_usd_krw_rate()
    df = _USD_KRW_CACHE.get("df")
    if df is None or df.is_empty() or "Close" not in df.columns or "Date" not in df.columns:
        return pl.DataFrame()
    return df.select(["Date", "Close"])


# ---------------------------------------------------------------------------
# 매매기준율: the daily USD/KRW base rate (Naver, Hana Bank's notice), cached
# in cache/usd_krw_base.json. Past days never change, so a refresh reads only
# the pages newer than the cache (today's row is re-read: the bank posts
# several notices a day and the latest stands).
# ---------------------------------------------------------------------------
_BASE_LOCK = threading.Lock()
_BASE_MEMO: dict = {"rows": None, "fetched_at": None}
_BASE_TTL = timedelta(minutes=30)
_BASE_MAX_PAGES = 200           # ~48 years at 60 rows a page; a guard, not a limit reached


def _load_base_cache() -> dict[str, float]:
    return load_json_cache(paths.USD_KRW_BASE_CACHE_FILE, lambda raw: {k: float(v) for k, v in raw.items()},
                           log=logger, what="USD/KRW base-rate")


def _save_base_cache(rows: dict[str, float]) -> None:
    save_json_cache(paths.USD_KRW_BASE_CACHE_FILE, dict(sorted(rows.items())), log=logger, what="USD/KRW base-rate")


def get_usd_krw_base_history(start: str) -> dict[str, float]:
    """{YYYY-MM-DD: 매매기준율} from `start` (YYYY-MM-DD) to today, business
    days only. A failed download returns what the cache holds (possibly
    nothing); the caller fills the gaps."""
    with _BASE_LOCK:
        rows = _BASE_MEMO["rows"]
        fresh = _BASE_MEMO["fetched_at"] is not None and datetime.now() - _BASE_MEMO["fetched_at"] < _BASE_TTL
        if rows is None:
            rows = _load_base_cache()
        if not (fresh and rows and min(rows) <= start):
            rows = _update_base_rows(dict(rows), start)
            _BASE_MEMO["rows"], _BASE_MEMO["fetched_at"] = rows, datetime.now()
        return {d: v for d, v in rows.items() if d >= start}


def _update_base_rows(rows: dict[str, float], start: str) -> dict[str, float]:
    """Read pages newest first until they reach what the cache already holds
    (and the cache reaches back to `start`) or `start` itself."""
    cached = dict(rows)
    covered_back = bool(rows) and min(rows) <= start
    newest_cached = max(rows) if rows else None
    today = now_kst(datetime).date().isoformat()     # the bank's day
    try:
        for page in range(1, _BASE_MAX_PAGES + 1):
            got = fetch_naver_usd_krw_base_page(page)
            if not got:
                break
            rows.update(got)
            oldest = min(got)
            if oldest <= start or (covered_back and newest_cached and oldest < min(newest_cached, today)):
                break
    except PAYLOAD_ERRORS as e:
        # The pages read so far are dropped: kept, they could leave a hole between
        # themselves and the cache that the next refresh (which stops at the first
        # page reaching the newest day held) would never fill (review 2026-12-02).
        logger.warning("USD/KRW base-rate fetch failed, using %d cached days: %s", len(cached), e)
        return cached
    _save_base_cache({d: v for d, v in rows.items() if d < today})
    return rows
