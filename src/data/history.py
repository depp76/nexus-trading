"""data/history.py — Daily OHLCV history with the shared LRU cache (_HIST_CACHE).

Lowest fetch layer above the collectors: routes KR codes/indices to Naver, bond
yields to their cached pandas series, and everything else to yfinance ->
yahooquery -> FinanceDataReader. Does not import data.market or
data.collectors.yahoo, so indicators/yahoo can import it without a cycle.

A KR code Naver gives nothing for is asked of KIS (``kr_daily_history``,
docs/ui.md 8.104) only inside ``kis_history_fallback()`` -- the MA chart and
Total Asset. The Universe refresh and the strategy datasets read hundreds of
codes, which would turn a Naver block into thousands of KIS calls; they go on
to the old yfinance/FDR path. KR indices fall back to Yahoo's ^KS11 / ^KQ11."""
import contextlib
import contextvars
import logging
import os
import threading
import time
from datetime import datetime
import pandas as pd
import polars as pl
from data.cache import fdr, fdr_call   # fdr: imported on first use (data.cache.LazyModule)

import data.cache as _dc
import paths
from data.cache import (
    KeyedLocks,
    _FDR_ONLY_TICKERS,
    _hist_df_is_stale,
    _record_hist_cache_lookup,
    is_kr_code,
    kr_index_name,
    load_json_cache,
    save_json_cache,
    yahoo_symbol,
    yf_bulk_get,
)
from data.frames import _to_polars
from data.collectors.kis import KIS_ERRORS, kis_error_text
from data.collectors.naver import _fast_kr_history, _get_kr3y_df, fetch_world_index_history
from data.raw_prices import get_kis_daily_history

logger = logging.getLogger(__name__)

# Per-(ticker, start) locks for the single-flight path in get_historical_data,
# keyed the same as _HIST_CACHE.
_HIST_KEY_LOCKS = KeyedLocks()

_KIS_FALLBACK = contextvars.ContextVar("kis_history_fallback", default=False)

# Negative cache: _HIST_CACHE key -> (time.monotonic(), kis_fallback) of a fetch that came
# back empty. Such a key is not asked again for _EMPTY_RETRY_SEC -- a delisted or unknown
# ticker was fetched on every 60-second refresh (code review 2026-12-12 P2). An entry made
# outside kis_history_fallback() does not hold back a call inside it, which also asks KIS.
_EMPTY_AT: dict = {}
_EMPTY_RETRY_SEC = 600.0
# Past this many entries an insert drops the expired ones: the key holds start_date(),
# which changes daily, so a 24/7 server would keep every day's keys (code review 2026-12-18).
_EMPTY_PRUNE_AT = 256


@contextlib.contextmanager
def kis_history_fallback():
    """Inside it, a KR code's daily history Naver gives nothing for is asked
    of KIS (docs/ui.md 8.104). The caller opens it in the worker thread that
    asks (a ContextVar); a pool worker that thread starts does not inherit it."""
    token = _KIS_FALLBACK.set(True)
    try:
        yield
    finally:
        _KIS_FALLBACK.reset(token)


def kr_daily_history(code: str, start: str) -> pl.DataFrame:
    """A KR code's daily bars: Naver's chart API, then KIS's adjusted daily
    bars inside kis_history_fallback(); an empty frame when neither answers."""
    df = _fast_kr_history(code, start)
    if not df.is_empty() or not _KIS_FALLBACK.get():
        return df
    try:
        df = get_kis_daily_history(code, start)
    except KIS_ERRORS as e:
        logger.warning("[history] Naver gave nothing and KIS failed for %s: %s", code, kis_error_text(e))
        return pl.DataFrame()
    if not df.is_empty():
        logger.warning("[history] %s daily bars from KIS (Naver gave nothing)", code)
    return df


def _cached_entry(cache_key):
    """(cached df or None, fresh) for one _HIST_CACHE key; a hit is moved to the
    LRU end. A stale df is still returned so a failed refresh can fall back to it."""
    with _dc._HIST_CACHE_LOCK:
        cached = _dc._HIST_CACHE.get(cache_key)
        fetched_at = _dc._HIST_CACHE_FETCHED_AT.get(cache_key)
        if cached is not None:
            _dc._HIST_CACHE.move_to_end(cache_key)
    if cached is None:
        return None, False
    return cached, not _hist_df_is_stale(cached, fetched_at)


def has_fresh_history(ticker: str, start: str, valuation: bool = False) -> bool:
    """True when get_historical_data(ticker, start) -- with `valuation`,
    get_valuation_history -- would be served from the cache without a request.
    The US bulk download skips such symbols (code review 2026-12-12 P2: it
    downloaded every chunk on each refresh)."""
    key = (ticker, start, "valuation") if valuation else (ticker, start)
    with _dc._HIST_CACHE_LOCK:
        cached = _dc._HIST_CACHE.get(key)
        fetched_at = _dc._HIST_CACHE_FETCHED_AT.get(key)
    return cached is not None and not _hist_df_is_stale(cached, fetched_at)


def get_historical_data(ticker: str, start: str) -> pl.DataFrame:
    """Historical data with a smart cache that skips empty DataFrames.

    _HIST_CACHE is a plain OrderedDict shared across every fetch thread
    (up to 20 concurrent workers during a full-universe refresh), so all
    reads/writes to it are serialized under _HIST_CACHE_LOCK.

    Single-flight: on a miss, the calling thread claims a per-key lock
    (_HIST_KEY_LOCKS) before fetching, so if 20 threads miss on the same
    ticker at once (a full-universe refresh), only the first actually hits
    the network -- the rest block on the lock and then re-check the cache,
    which the first thread has by then populated (review_agy.md #4; before
    this every one of them fired its own redundant Naver/yfinance request).
    The network fetch itself still happens outside _HIST_CACHE_LOCK, so
    concurrent misses on *different* keys still run in parallel.

    A stale entry whose refresh comes back empty is returned as it is
    rather than an empty frame (review_agy.md H5).

    The cache dict/lock/max are read through the `data.cache` module object
    (`_dc`) rather than imported names so tests can rebind e.g.
    `data.cache._HIST_CACHE_MAX` and have it take effect here. Tests patch
    `data.history._fetch_historical_uncached` / `_hist_df_is_stale`.
    """
    return _cached_fetch((ticker, start), lambda: _fetch_historical_uncached(ticker, start))


def _cached_fetch(cache_key, fetch) -> pl.DataFrame:
    """get_historical_data's cache and single-flight for one _HIST_CACHE key;
    `fetch()` is the network call on a miss."""
    cached, fresh = _cached_entry(cache_key)
    if fresh:
        _record_hist_cache_lookup(hit=True)
        return cached

    with _HIST_KEY_LOCKS.hold(cache_key):
        cached, fresh = _cached_entry(cache_key)
        if fresh:
            _record_hist_cache_lookup(hit=True)
            return cached
        fallback = _KIS_FALLBACK.get()
        if _recently_empty(cache_key, fallback):
            return cached if cached is not None else pl.DataFrame()

        _record_hist_cache_lookup(hit=False)

        df = fetch()
        if df.is_empty():
            _remember_empty(cache_key, fallback)
            return cached if cached is not None else df
        _EMPTY_AT.pop(cache_key, None)
        max_size = _dc._HIST_CACHE_MAX
        with _dc._HIST_CACHE_LOCK:
            if cache_key not in _dc._HIST_CACHE and len(_dc._HIST_CACHE) >= max_size:
                try:
                    evicted_key, _ = _dc._HIST_CACHE.popitem(last=False)
                    _dc._HIST_CACHE_FETCHED_AT.pop(evicted_key, None)
                except KeyError:
                    logger.debug("LRU cache eviction failed", exc_info=True)
            _dc._HIST_CACHE[cache_key] = df
            _dc._HIST_CACHE.move_to_end(cache_key)
            _dc._HIST_CACHE_FETCHED_AT[cache_key] = _dc.now_kst(datetime)   # the Korean clock, as _hist_df_is_stale's
        return df


def _remember_empty(cache_key, fallback: bool) -> None:
    """Record an empty fetch of `cache_key` in _EMPTY_AT, first dropping the entries
    _recently_empty no longer honours once there are _EMPTY_PRUNE_AT of them."""
    now = time.monotonic()
    if len(_EMPTY_AT) >= _EMPTY_PRUNE_AT:
        for key, (at, _had) in list(_EMPTY_AT.items()):
            if now - at >= _EMPTY_RETRY_SEC:
                _EMPTY_AT.pop(key, None)
    _EMPTY_AT[cache_key] = (now, fallback)


def forget_empty(tickers, start: str) -> None:
    """Ask again for `tickers` whose last fetch came back empty, without waiting _EMPTY_RETRY_SEC
    out: the index rows' retry has its own wait (server/state.py)."""
    for ticker in tickers:
        _EMPTY_AT.pop((ticker, start), None)


def _recently_empty(cache_key, fallback: bool) -> bool:
    """True when `cache_key`'s last fetch came back empty within _EMPTY_RETRY_SEC and
    was made with at least the sources this call would ask (see _EMPTY_AT)."""
    entry = _EMPTY_AT.get(cache_key)
    if entry is None:
        return False
    at, had_fallback = entry
    return time.monotonic() - at < _EMPTY_RETRY_SEC and (had_fallback or not fallback)


def _fetch_historical_uncached(ticker: str, start: str) -> pl.DataFrame:
    """Actual fetch — called only on cache miss."""
    try:
        # Fast path for Korean indices via Naver (includes intraday live data)
        index = kr_index_name(ticker)
        if index:
            df = _fast_kr_history(index, start)
            if not df.is_empty():
                return df

        if is_kr_code(ticker):
            # Naver (and KIS inside kis_history_fallback) is the whole source of a KR
            # code: a bare six-digit code means nothing to Yahoo, and FDR asks Naver
            # again, so walking on only added delay (code review/gemini.md 2026-12-08 P2).
            return kr_daily_history(ticker, start)

        if ticker in _FDR_ONLY_TICKERS:
            if ticker == "KR3YT":
                df_pd = _get_kr3y_df()
                if df_pd is not None and not df_pd.empty:
                    if start:
                        df_pd = df_pd[df_pd.index >= start]
                    return _to_polars(df_pd)
                return pl.DataFrame()

            df_pd = fdr_call(fdr.DataReader, ticker, start)
            return _to_polars(df_pd)

        staged = yf_bulk_get(f"{ticker}_{start}")
        if staged is not None:
            return staged

        import yfinance as yf
        yf_ticker = yahoo_symbol(ticker)
        df_pd = None
        try:
            _yf_df = yf.Ticker(yf_ticker).history(start=start, timeout=10, auto_adjust=True)
            if _yf_df is not None and not _yf_df.empty:
                if isinstance(_yf_df.columns, pd.MultiIndex):
                    _yf_df.columns = _yf_df.columns.get_level_values(0)
                df_pd = _yf_df
        except Exception:
            # kept broad: yfinance raises arbitrary third-party exception types.
            logger.debug("yfinance history fetch failed for %s", ticker, exc_info=True)

        if df_pd is None or (hasattr(df_pd, 'empty') and df_pd.empty):
            try:
                from yahooquery import Ticker as YQTicker
                _yq = YQTicker(yf_ticker, asynchronous=False)   # Yahoo's spelling (BRK.B -> BRK-B), as above
                _yq_df = _yq.history(start=start)
                if isinstance(_yq_df, pd.DataFrame) and not _yq_df.empty:
                    _yq_df = _yq_df.reset_index()
                    if 'date' in _yq_df.columns:
                        _yq_df = _yq_df.rename(columns={'date': 'Date', 'close': 'Close', 'high': 'High', 'low': 'Low', 'open': 'Open', 'volume': 'Volume'})
                    df_pd = _yq_df
            except Exception:
                # kept broad: yahooquery raises arbitrary third-party exception types.
                logger.debug("yahooquery history fetch failed for %s", ticker, exc_info=True)

        if df_pd is None or (hasattr(df_pd, 'empty') and df_pd.empty):
            # Yahoo is out: Naver's bars for the indices it has (docs/ui.md 8.243).
            df = fetch_world_index_history(ticker, start)
            if not df.is_empty():
                logger.info("%s: daily bars from Naver, Yahoo gave none", ticker)
                return df
            df_pd = fdr_call(fdr.DataReader, yf_ticker, start)     # FDR asks Yahoo too (8.135)

        return _to_polars(df_pd)
    except Exception:
        # boundary: contract is an empty frame on any failure; the FDR fallback above raises arbitrary types.
        logger.warning("All history sources failed for ticker=%s, returning empty DataFrame", ticker, exc_info=True)
        return pl.DataFrame()


# Naver's KR daily bars are KRX closes up to 2026-09-11 and the combined KRX +
# NXT closes (NXT's after-market to 20:00 included) from this day on (docs/ui.md 8.106).
COMBINED_BARS_FROM = "2026-09-14"
# KR codes whose last krx=True valuation stood on Naver's combined bars (KIS
# gave no KRX bars and none were held): Total Asset freezes no week on them.
_KRX_FALLBACK: set = set()
_KRX_FALLBACK_LOCK = threading.Lock()


def krx_fallback_codes() -> set:
    """The KR codes now valued at the combined KRX + NXT closes instead of KRX's
    (docs/ui.md 8.156): a closed week is not frozen, nor held against its
    snapshot, on them (review fable 2026-12-13 money #3)."""
    with _KRX_FALLBACK_LOCK:
        return set(_KRX_FALLBACK)


# (ticker, start) of the Yahoo tickers whose last valuation from `start` stood on
# get_historical_data's dividend-adjusted closes (the listed ones could not be
# fetched): Total Asset freezes no week they are held in (docs/ui.md 8.201).
# Keyed by start too, so the Universe's US rows (another start) do not clear or
# set what Total Asset's own fetch found.
_ADJUSTED_FALLBACK: set = set()


def adjusted_fallback_tickers(start: str) -> set:
    """The Yahoo tickers now valued from `start` at the dividend-adjusted closes
    instead of the listed ones (docs/ui.md 8.201): every closed week a lot of
    them is held in is neither frozen nor held against its snapshot -- such a
    week was saved about 90,000 won low on 2026-12-18 (QQQM) and then showed as changed."""
    with _KRX_FALLBACK_LOCK:
        return {ticker for ticker, s in _ADJUSTED_FALLBACK if s == start}


def get_valuation_history(ticker: str, start: str, krx: bool = False) -> pl.DataFrame:
    """Daily history for valuing a holding on a past day (Total Assets, the
    split test of Trading History; docs/ui.md 8.57, 8.60): closes adjusted for
    splits but not for dividends.

    get_historical_data's Yahoo closes (auto_adjust=True) also carry every
    later dividend, so each ex-dividend day lowers all the closes before it:
    a holding's past value kept changing, and a lot held for years drifted
    away from its fill price. Here a Yahoo ticker's Close is the one Yahoo
    lists (auto_adjust=False: split-adjusted only). KR codes are Naver's
    수정주가 (splits and rights, no cash dividends) and go through
    get_historical_data unchanged, as does a Yahoo ticker whose unadjusted
    fetch fails (logged, and named by adjusted_fallback_tickers, docs/ui.md
    8.201) -- a slightly low close is better than none.

    Trading Universe's US stock rows read it too (docs/ui.md 8.154): their
    changes, MA divergences and 52-week range are price moves, as a KR row's
    are, and the 52-week high a price that traded -- the dividend-adjusted
    closes made JPM's 120D -8.49 % for a -9.35 % price move.

    Cached in _HIST_CACHE under its own key, (ticker, start, "valuation"), with
    the same staleness rule and single-flight; the US bulk download stages its
    frames for it (valuation_bulk_key). Charts and strategies keep
    get_historical_data's series.

    `krx` (Total Asset's holdings, docs/ui.md 8.156): a KR code's closes from
    COMBINED_BARS_FROM on are KRX's regular-session closes (KIS market "J"),
    the price the KIS balance and HTS value a holding at and the KOSPI index
    closes on, not Naver's combined KRX + NXT ones."""
    if is_kr_code(ticker):
        df = get_historical_data(ticker, start)
        return _with_krx_closes(ticker, start, df) if krx else df
    df = _cached_fetch((ticker, start, "valuation"), lambda: _fetch_unadjusted_uncached(ticker, start))
    fallback = df.is_empty() or "Close" not in df.columns
    with _KRX_FALLBACK_LOCK:
        (_ADJUSTED_FALLBACK.add if fallback else _ADJUSTED_FALLBACK.discard)((ticker, start))
    if fallback:
        logger.warning("No unadjusted history for %s; valuing with the dividend-adjusted closes", ticker)
        return get_historical_data(ticker, start)
    return df


def _with_krx_closes(code: str, start: str, df: pl.DataFrame) -> pl.DataFrame:
    """`df` (Naver's bars of `code`) with every bar from COMBINED_BARS_FROM
    (or `start`) on taken from KIS's KRX-only daily bars (docs/ui.md 8.156).
    A day KIS has no bar for keeps Naver's. A KIS failure is an empty answer
    to _cached_fetch: the KRX bars it holds stand (stale by at most a day),
    and KIS is asked again only after _EMPTY_RETRY_SEC; with none held,
    Naver's combined bars stand -- a close off by NXT's after-market is better
    than none (review fable 2026-12-13 data #2: a raise dropped the held bars
    and asked KIS again on every tick)."""
    first = max(start, COMBINED_BARS_FROM)

    def fetch() -> pl.DataFrame:
        try:
            return get_kis_daily_history(code, first, market="J")
        except KIS_ERRORS as e:
            logger.warning("[history] KRX closes of %s from KIS failed: %s", code, kis_error_text(e))
            return pl.DataFrame()
    krx = _cached_fetch((code, first, "krx"), fetch)
    fallback = krx.is_empty() or "Close" not in krx.columns
    with _KRX_FALLBACK_LOCK:
        (_KRX_FALLBACK.add if fallback else _KRX_FALLBACK.discard)(code)
    if fallback:
        logger.info("[history] no KRX closes for %s; valuing at the combined closes", code)
        return df
    if df.is_empty() or "Date" not in df.columns:
        return krx
    cols = [c for c in df.columns if c in krx.columns]
    krx = krx.select(cols).cast({c: df.schema[c] for c in cols})
    rest = df.select(cols).filter(~pl.col("Date").is_in(krx["Date"].to_list()))
    return pl.concat([rest, krx]).sort("Date")


def valuation_bulk_key(ticker: str, start: str) -> str:
    """The key under which the US bulk download stages a get_valuation_history frame."""
    return f"{ticker}_{start}_valuation"


def _fetch_unadjusted_uncached(ticker: str, start: str) -> pl.DataFrame:
    """Yahoo's daily bars as listed (split-adjusted, not dividend-adjusted);
    an empty frame on any failure."""
    staged = yf_bulk_get(valuation_bulk_key(ticker, start))
    if staged is not None:
        return staged
    try:
        import yfinance as yf
        df_pd = yf.Ticker(yahoo_symbol(ticker)).history(start=start, timeout=10, auto_adjust=False)
        if df_pd is None or df_pd.empty:
            return pl.DataFrame()
        if isinstance(df_pd.columns, pd.MultiIndex):
            df_pd.columns = df_pd.columns.get_level_values(0)
        return _to_polars(df_pd)
    except Exception:
        # boundary: contract is an empty frame on any failure; yfinance raises arbitrary third-party types.
        logger.warning("Unadjusted history fetch failed for ticker=%s", ticker, exc_info=True)
        return pl.DataFrame()


def _listed_closes_path(ticker: str) -> str:
    return os.path.join(paths.cache_path("listed_closes"), ticker.replace("/", "_") + ".json")


def load_listed_closes(ticker: str) -> dict[str, float]:
    """{YYYY-MM-DD: listed close} kept by save_listed_closes; empty when there is none."""
    return load_json_cache(_listed_closes_path(ticker),
                           lambda raw: {str(k): float(v) for k, v in raw["closes"].items()},
                           log=logger, what=f"listed closes {ticker}")


def save_listed_closes(ticker: str, closes: dict[str, float]) -> None:
    """Keep a US ticker's listed closes over a finished holding (docs/ui.md 8.240). One fetch's closes
    replace the file whole, never a part of it: they are split-adjusted as of that fetch, and two fetches
    around a split do not join."""
    save_json_cache(_listed_closes_path(ticker), {"closes": dict(sorted(closes.items()))},
                    log=logger, what=f"listed closes {ticker}")
