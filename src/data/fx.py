"""data/fx.py — USD/KRW rate (Yahoo daily chart) with a session cache, and
the daily 매매기준율 (base rate) series Total Assets converts with."""
from datetime import date, datetime, timedelta
import json
import logging
import os
import threading
import time
import pandas as pd
import polars as pl
import requests

import paths
from data.cache import PAYLOAD_ERRORS, _USD_KRW_CACHE, _USD_KRW_LOCK, _hist_df_is_stale
from data.collectors.naver import fetch_naver_usd_krw_base_page
from data.frames import _to_polars

logger = logging.getLogger(__name__)

# The same request fdr.DataReader('USD/KRW') sends (FinanceDataReader's YahooDailyReader:
# symbol KRW=X, daily bars from 1980-01-01), made here so it can carry a timeout — fdr's
# requests.get has none, so an unresponsive host blocked the caller for the OS connect timeout.
_USD_KRW_URL = "https://query2.finance.yahoo.com/v8/finance/chart/KRW=X"
_USD_KRW_HEADERS = {"user-agent": "Mozilla/5.0 AppleWebKit/537.36"}
_USD_KRW_START = datetime(1980, 1, 1)
_USD_KRW_TIMEOUT = (10, 15)  # (connect, read) seconds; connect covers three SYN retransmits
_USD_KRW_FALLBACK = 1450.0
# After a failed fetch with no series cached yet (a cold start while offline), how long
# the fallback rate is served before the next call tries the network again.
_USD_KRW_RETRY_AFTER = timedelta(seconds=60)


def _fetch_usd_krw_history() -> pd.DataFrame:
    """Daily USD/KRW OHLC + Adj Close indexed by date, shaped like fdr's frame."""
    params = {
        "period1": int(time.mktime(_USD_KRW_START.timetuple())),
        "period2": int(time.mktime(datetime.today().timetuple())),
        "interval": "1d",
        "includeAdjustedClose": "true",
    }
    res = requests.get(_USD_KRW_URL, params=params, headers=_USD_KRW_HEADERS, timeout=_USD_KRW_TIMEOUT)
    res.raise_for_status()
    result = res.json()["chart"]["result"][0]
    index = pd.to_datetime(result["timestamp"], unit="s").normalize()
    values = {**result["indicators"]["quote"][0], **result["indicators"]["adjclose"][0]}
    col_map = {"open": "Open", "high": "High", "low": "Low", "close": "Close",
               "volume": "Volume", "adjclose": "Adj Close"}
    df = pd.DataFrame(data=values, index=index).rename(columns=col_map)
    return df[list(col_map.values())]


def get_usd_krw_rate():
    """Returns USD/KRW FX rate."""
    usd_cache = _USD_KRW_CACHE
    with _USD_KRW_LOCK:
        if usd_cache["rate"] is not None and not _usd_krw_refetch_due(usd_cache):
            return usd_cache["rate"]
        fallback = usd_cache["rate"] if usd_cache["rate"] is not None else _USD_KRW_FALLBACK
        rate = None
        try:
            df = _to_polars(_fetch_usd_krw_history())
            close_s = df.get_column("Close").drop_nulls() if not df.is_empty() else None
            if close_s is not None and len(close_s) > 0:
                usd_cache["df"] = df
                usd_cache["fetched_at"] = datetime.now()
                usd_cache["failed_at"] = None
                rate = float(close_s[-1])
        except requests.RequestException as e:
            # Network-level failures are transient; one line, the next call retries.
            logger.warning("USD/KRW rate fetch failed, using cached/fallback rate=%.1f: %s", fallback, e)
        except Exception:
            # boundary: callers rely on always getting a rate; this also covers a changed reply layout (Key/Index/Type/ValueError) and the pandas->polars conversion.
            # Anything else means the response layout changed, which needs the traceback.
            logger.error("USD/KRW rate parse failed, using cached/fallback rate=%.1f", fallback, exc_info=True)
        if rate is None:
            # Remember the failure so a cold-start fallback (no series cached) is retried
            # after _USD_KRW_RETRY_AFTER instead of being served until the process ends
            # (review_agy.md C1).
            rate = fallback
            usd_cache["failed_at"] = datetime.now()
        usd_cache["rate"] = rate
        return rate


def _usd_krw_refetch_due(usd_cache: dict) -> bool:
    """True when get_usd_krw_rate must try the network although a rate is cached:
    the cached series is stale, or there is no series at all because the last
    fetch failed and _USD_KRW_RETRY_AFTER has passed since (review_agy.md C1).
    A rate without a series and without a failure stamp was seeded by a caller
    (tests) and counts as fresh."""
    df = usd_cache.get("df")
    if df is None:
        failed_at = usd_cache.get("failed_at")
        return failed_at is not None and datetime.now() - failed_at >= _USD_KRW_RETRY_AFTER
    return _hist_df_is_stale(df, usd_cache.get("fetched_at"))


def get_usd_krw_history() -> pl.DataFrame:
    """Daily USD/KRW (Date, Close) from the same cached Yahoo series the spot
    rate reads; empty when it cannot be fetched. The Trend Following research
    converts US prices to KRW with it (spec 9-25)."""
    get_usd_krw_rate()
    df = _USD_KRW_CACHE.get("df")
    if df is None or df.is_empty() or "Close" not in df.columns or "Date" not in df.columns:
        return pl.DataFrame()
    return df.select(["Date", "Close"])


def get_usd_krw_rate_for_date(date_str: str) -> float:
    """Returns USD/KRW rate for a specific date (YYYY-MM-DD)."""
    get_usd_krw_rate()
    df = _USD_KRW_CACHE.get("df")
    if df is not None and not df.is_empty():
        try:
            target = datetime.strptime(date_str, "%Y-%m-%d").date()
            sub = df.filter(pl.col("Date") <= target)
            closes = sub.get_column("Close").drop_nulls()
            if len(closes) > 0:
                return float(closes[-1])
        except (ValueError, pl.exceptions.PolarsError):
            logger.debug("get_usd_krw_rate_for_date failed for date=%s", date_str, exc_info=True)
    return get_usd_krw_rate()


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
    try:
        with open(paths.USD_KRW_BASE_CACHE_FILE, encoding="utf-8") as f:
            return {k: float(v) for k, v in json.load(f).items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError):
        logger.debug("USD/KRW base-rate cache unreadable, ignoring", exc_info=True)
        return {}


def _save_base_cache(rows: dict[str, float]) -> None:
    path = paths.USD_KRW_BASE_CACHE_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dict(sorted(rows.items())), f)
        os.replace(tmp, path)
    except OSError:
        logger.warning("USD/KRW base-rate cache save failed", exc_info=True)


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
    today = date.today().isoformat()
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
