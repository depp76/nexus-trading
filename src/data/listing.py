"""data/listing.py — Stock listing lookups (FinanceDataReader) with a day-scoped,
single-flight cache. Sits below market.py so collectors can use listings without
importing the aggregation layer."""
import io
import threading
import time
from collections import OrderedDict
from typing import NamedTuple
from datetime import datetime, timedelta
import logging
import pandas as pd
import requests
from data.cache import fdr, fdr_call   # fdr: imported on first use (data.cache.LazyModule)

from data.cache import PAYLOAD_ERRORS, KeyedLocks, _HTTP_SESSION, now_kst, load_json_cache, safe_float, save_json_cache
from data.collectors.naver import _fetch_kr_listing_naver
import paths

logger = logging.getLogger(__name__)

# How long a provisional listing (see _listing_is_provisional) stays cached.
_PROVISIONAL_TTL = 30 * 60  # seconds

# The daily KRX listing files fdr.StockListing reads, rewritten up to three times a
# day. Files written before the session opens, and those of non-trading days, have
# Marcap empty for every stock. The URL mirrors FDR's internal KrxMarcapListingCache.
_MARCAP_FILE_URL = (
    "https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/"
    "refs/heads/master/data/listing/krx/{date}.csv"
)
_MARCAP_LOOKBACK_DAYS = 10  # spans the longest market closures (Chuseok, Lunar New Year)
_MARCAP_TIMEOUT = 10  # seconds
# The descriptive listing (sector, listing date) FDR's KrxStockListingCache reads.
_DESC_FILE_URL = (
    "https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/"
    "refs/heads/master/data/listing/desc/{date}.csv"
)
# FDR market -> MarketId of the krx files (KrxMarcapListingCache's mkt_map).
_MARCAP_MARKET_IDS = {'KRX': None, 'KRX-MARCAP': None, 'KOSPI': 'STK', 'KOSDAQ': 'KSQ', 'KONEX': 'KNX'}
_DESC_MARKETS = ('KRX-DESC', 'KOSPI-DESC', 'KOSDAQ-DESC', 'KONEX-DESC')
# df.attrs key of a listing read from an earlier day's file (_earlier_krx_listing).
_FALLBACK_ATTR = 'listing_file_date'


def _listing_is_provisional(df) -> bool:
    """True for a listing a later fetch may improve on the same day: a failed
    fetch (empty frame), an earlier day's file standing in for today's
    (_earlier_krx_listing), or a Marcap column with no values yet."""
    if df.empty or df.attrs.get(_FALLBACK_ATTR):
        return True
    return 'Marcap' in df.columns and df['Marcap'].notna().sum() == 0


def _singleflight_cache(maxsize, provisional=None):
    """Like functools.lru_cache(maxsize), but de-duplicates concurrent calls:
    if a second thread requests a key that's still being computed by another
    thread, it waits for and reuses that in-flight result instead of firing
    its own redundant (here, network-bound) computation. Plain lru_cache only
    guarantees the cache structure itself isn't corrupted by concurrent
    access -- it does not prevent two threads from both missing on the same
    key and both calling the wrapped function.

    Entries expire at the day boundary: listings (constituents, market caps)
    change daily, and before this the cache lived for the whole process
    lifetime (roadmap 6-2f). A result for which `provisional(result)` is true
    expires after _PROVISIONAL_TTL instead.

    Only meant for single-argument functions keyed on that argument, which
    is all get_stock_listing/_get_listing_with_norm need."""
    def decorator(fn):
        cache: OrderedDict[str, tuple] = OrderedDict()  # key -> (date, result, expires_at)
        cache_lock = threading.Lock()
        key_locks = KeyedLocks()

        def _lookup(key, today):
            hit = cache.get(key)
            if hit is not None and hit[0] == today and (hit[2] is None or time.monotonic() < hit[2]):
                cache.move_to_end(key)
                return hit[1]
            return None

        def wrapper(key):
            today = now_kst(datetime).date()
            with cache_lock:
                cached = _lookup(key, today)
                if cached is not None:
                    return cached

            # The per-key lock is released and dropped even when fn raises (H5).
            with key_locks.hold(key):
                with cache_lock:
                    cached = _lookup(key, today)
                    if cached is not None:
                        return cached
                result = fn(key)
                with cache_lock:
                    expires_at = None
                    if provisional is not None and provisional(result):
                        expires_at = time.monotonic() + _PROVISIONAL_TTL
                    cache[key] = (today, result, expires_at)
                    cache.move_to_end(key)
                    if len(cache) > maxsize:
                        cache.popitem(last=False)
                return result

        def cache_clear():
            with cache_lock:
                cache.clear()
            key_locks.clear()

        wrapper.cache_clear = cache_clear
        return wrapper
    return decorator


@_singleflight_cache(maxsize=16, provisional=_listing_is_provisional)
def get_stock_listing(market: str) -> pd.DataFrame:
    """Cached version of fdr.StockListing to prevent redundant network requests.

    FDR's live KrxStockListing is deliberately not used: it POSTs to the http://
    KRX URL, whose 301 to https turns the POST into a GET that returns HTML, so
    it always fails with JSONDecodeError (FDR 0.9.202)."""
    try:
        return fdr_call(fdr.StockListing, market)
    except Exception as e:
        # kept broad: FinanceDataReader raises arbitrary third-party exception types.
        fallback = _earlier_krx_listing(market)
        if fallback is not None:
            # FDR asks for the file of KRX's latest work day, which the cache repo
            # publishes some time into that day (404 until then, 2026-12-02).
            logger.info("fdr.StockListing('%s') failed (%s: %s); using the %s listing file until today's is out",
                        market, type(e).__name__, e, fallback.attrs[_FALLBACK_ATTR])
            return fallback
        logger.error("fdr.StockListing('%s') failed", market, exc_info=True)
        return pd.DataFrame(columns=['Symbol', 'Code', 'Name', 'Market'])


# Nasdaq's own list of the index's constituents (docs/ui.md 8.133).
_NASDAQ100_URL = "https://api.nasdaq.com/api/quote/list-type/nasdaq100"
_NASDAQ100_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
_NASDAQ100_MIN = 90     # a shorter reply is not the index (it has 100 companies, ~101 symbols)
_NASDAQ100_LOCK = threading.Lock()


def get_nasdaq100() -> list:
    """[(symbol, name)] of the Nasdaq-100's constituents from Nasdaq's site, asked
    once a day and kept in NASDAQ100_CACHE_FILE; the last list received when the
    request fails (the index changes a few names a year), [] when there is none."""
    with _NASDAQ100_LOCK:
        day, kept = load_json_cache(
            paths.NASDAQ100_CACHE_FILE, lambda raw: (raw["date"], [(str(s), str(n)) for s, n in raw["symbols"]]),
            lambda: ("", []), log=logger, what="Nasdaq-100 list")
        today = now_kst(datetime).date().isoformat()
        if day == today and kept:
            return kept
        try:
            r = _HTTP_SESSION.get(_NASDAQ100_URL, headers=_NASDAQ100_HEADERS, timeout=10)
            r.raise_for_status()
            rows = r.json()["data"]["data"]["rows"]
            symbols = [(str(x["symbol"]).strip().upper().replace("/", "."), str(x.get("companyName") or x["symbol"]))
                       for x in rows]
            if len(symbols) < _NASDAQ100_MIN:
                raise ValueError(f"only {len(symbols)} constituents")
        except PAYLOAD_ERRORS:
            logger.warning("Nasdaq-100 constituents request failed; using the list of %s", day or "none", exc_info=True)
            return kept
        save_json_cache(paths.NASDAQ100_CACHE_FILE, {"date": today, "symbols": symbols},
                        log=logger, what="Nasdaq-100 list")
        return symbols


def _earlier_krx_listing(market: str, today=None):
    """A KRX listing (`KRX`/`KOSPI`/... or `*-DESC`) read from the newest file of
    an earlier day in FDR's cache repo, processed as FinanceDataReader does
    (FDR 0.9.202 KrxMarcapListingCache / KrxStockListingCache); None for other
    markets or when no file is found. An empty or unreadable file is passed over
    for the day before; a failed request ends the search, since it would fail
    (and time out) for every day. The frame is marked with _FALLBACK_ATTR, so
    the cache keeps it only _PROVISIONAL_TTL and today's file is tried again."""
    market = market.upper()
    if market in _MARCAP_MARKET_IDS:
        url = _MARCAP_FILE_URL
        dtype = {'Code': str, 'Dept': str, 'ChangeCode': str, 'MarketId': str}
    elif market in _DESC_MARKETS:
        url = _DESC_FILE_URL
        dtype = {'Code': str}
    else:
        return None
    today = today or now_kst(datetime).date()
    for days_back in range(1, _MARCAP_LOOKBACK_DAYS + 1):
        day = (today - timedelta(days=days_back)).isoformat()
        try:
            r = _HTTP_SESSION.get(url.format(date=day), timeout=_MARCAP_TIMEOUT)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text), index_col=0, dtype=dtype).reset_index(drop=True)
            if market in _MARCAP_MARKET_IDS:
                mkt = _MARCAP_MARKET_IDS[market]
                if mkt is not None:
                    df = df[df['MarketId'] == mkt].reset_index(drop=True)
            else:
                df['ListingDate'] = pd.to_datetime(df['ListingDate'], errors='coerce')
                if market != 'KRX-DESC':
                    df = df[df['Market'] == market.replace('-DESC', '')].reset_index(drop=True)
        except requests.RequestException:
            logger.warning("Could not read the %s listing file of %s", market, day, exc_info=True)
            return None
        except (ValueError, KeyError):
            # pandas CSV errors are ValueErrors; KeyError: a file without the expected column.
            logger.warning("Unusable %s listing file of %s", market, day, exc_info=True)
            continue
        if df.empty:
            continue
        df.attrs = {'exchange': 'KRX', 'source': 'KRX', 'data': 'LISTINGS', _FALLBACK_ATTR: day}
        return df
    return None


@_singleflight_cache(maxsize=4, provisional=_listing_is_provisional)
def _get_listing_with_norm(market: str) -> pd.DataFrame:
    """Cached listing with pre-computed NameNorm column (upper, stripped)."""
    df = get_stock_listing(market).copy()
    df['NameNorm'] = df['Name'].str.upper().str.replace(r'[\s_]+', '', regex=True)
    return df


def _universe_markets() -> dict:
    """ticker -> KOSPI / KOSDAQ from the Trading Universe's last saved list
    (universe_cache.json), index rows left out. Read at call time from
    paths.UNIVERSE_CACHE_FILE (tests point it elsewhere)."""
    rows = load_json_cache(paths.UNIVERSE_CACHE_FILE, lambda raw: raw if isinstance(raw, list) else [],
                           default=list, log=logger, what="Universe")
    out = {}
    for r in rows:
        if isinstance(r, dict) and not r.get("is_index") and r.get("market") in ("KOSPI", "KOSDAQ"):
            out[str(r.get("ticker", ""))] = r["market"]
    return out


def kr_stock_names() -> dict:
    """{code: name} of every KRX-listed stock, preferred shares included (the day's KRX-DESC listing);
    {} when it cannot be read."""
    df = get_stock_listing("KRX-DESC")
    col = "Symbol" if "Symbol" in df.columns else "Code"
    if df.empty or col not in df.columns or "Name" not in df.columns:
        return {}
    return dict(zip(df[col].astype(str).str.zfill(6), df["Name"].astype(str)))


def kr_markets_of(tickers) -> dict:
    """ticker -> KOSPI / KOSDAQ / KONEX / ETF for KR codes (docs/ui.md 8.55).

    Looked up in order: the KRX listing (stocks), the ETF listing ("ETF"),
    then the Trading Universe's saved list -- the listings are downloads and
    were unreachable when two KIS imports of 2026-12-02 were saved without a
    market. The ETF listing comes before the Universe, which files ETFs under
    KOSPI. A source that fails is skipped; a ticker no source knows is left
    out and logged."""
    wanted = {str(t) for t in tickers if t}
    out: dict = {}
    for listing, default in (("KRX-DESC", "KRX"), ("ETF/KR", "ETF")):
        left = wanted - set(out)
        if not left:
            break
        try:
            df = get_stock_listing(listing)
            code_col = "Symbol" if "Symbol" in df.columns else "Code"
            codes = df[code_col].astype(str).str.zfill(6)
            for t in left:
                row = df[codes == t]
                if row.empty:
                    continue
                market = str(row.iloc[0].get("Market", default)) if "Market" in row.columns else default
                out[t] = "KOSDAQ" if "KOSDAQ" in market else market
        except Exception:
            # kept broad: fdr's listing download raises arbitrary types; the next source is tried.
            logger.warning("market lookup: the %s listing is unavailable", listing, exc_info=True)
    left = wanted - set(out)
    if left:
        universe = _universe_markets()
        out.update({t: universe[t] for t in left if t in universe})
    missing = sorted(wanted - set(out))
    if missing:
        logger.warning("market lookup: no source knows %s; left blank", ", ".join(missing))
    return out


# ETN short codes start with 5, 6 or 7: no KRX stock and no ETF does (2,880 stocks and 1,199 ETFs
# checked on 2026-12-18; the six ETNs in the Universe were 530031, 550082, 580058, 610063, 700026,
# 760009). Told by the code, an ETN needs no listing, and a stock missing from a stale stock listing
# (one listed today) is never taken for one (code review/codex.md 2026-12-18 P1).
_ETN_FIRST_DIGITS = ("5", "6", "7")


class FundCodes(NamedTuple):
    """kr_fund_codes' answer: `codes` the ETFs / ETNs found, `complete` False when the ETF listing
    could not be read -- ETFs may then be among the rest."""
    codes: set
    complete: bool


def kr_fund_codes(tickers) -> FundCodes:
    """The KR codes of `tickers` that are exchange-traded products, not stocks (docs/ui.md 8.182):
    those in the ETF listing (`ETF/KR`) and the ETNs, by their code (_ETN_FIRST_DIGITS). The
    Universe files both under KOSPI / KOSDAQ. A code in neither stays a stock: a stock listing
    could be a day old and miss a stock listed today."""
    wanted = {str(t) for t in tickers if t}
    df = get_stock_listing("ETF/KR")
    col = "Symbol" if "Symbol" in df.columns else "Code"
    etfs = set() if df.empty or col not in df.columns else set(df[col].astype(str).str.zfill(6))
    codes = {t for t in wanted if t in etfs or (len(t) == 6 and t.isdigit() and t[0] in _ETN_FIRST_DIGITS)}
    return FundCodes(codes, bool(etfs))


def _fetch_recent_marcaps(today=None) -> tuple:
    """Market caps from the newest earlier daily file that has them, as
    (file_date, {code: marcap}); (None, {}) if none is found or the download fails."""
    today = today or now_kst(datetime).date()
    for days_back in range(1, _MARCAP_LOOKBACK_DAYS + 1):
        day = (today - timedelta(days=days_back)).isoformat()
        try:
            r = _HTTP_SESSION.get(_MARCAP_FILE_URL.format(date=day), timeout=_MARCAP_TIMEOUT)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text), usecols=['Code', 'Marcap'], dtype={'Code': str})
        except requests.RequestException:
            logger.warning("Could not read the market-cap file of %s", day, exc_info=True)
            return None, {}
        except ValueError:
            # pandas CSV errors (ParserError, EmptyDataError, a missing usecols column) are ValueErrors.
            logger.warning("Unusable market-cap file of %s", day, exc_info=True)
            continue
        df = df.dropna(subset=['Marcap'])
        if not df.empty:
            return day, {str(c).zfill(6): safe_float(m) for c, m in zip(df['Code'], df['Marcap'])}
    return None, {}


def get_kr_listing_ranked(market: str, top_n: int) -> list[dict]:
    """The top-`top_n` rows (Code, Name, Marcap, ...) of a KR market by market cap for the
    research loaders: the Naver listing, else -- on any failure or an empty reply -- the FDR
    fallback; [] when both fail. Public so strategy code does not import the two private
    readers (trend_following.md 9-36). Unlike market._kr_listing (the Universe screen) a
    partly-read Naver listing is not re-raised: the research loader takes the FDR one."""
    try:
        rows = _fetch_kr_listing_naver(market, top_n)
    except Exception:  # kept broad: any listing failure falls back to FDR (the loader's rule since 9-25)
        logger.warning("Naver %s listing failed, trying FDR fallback", market, exc_info=True)
        rows = []
    if not rows:
        rows = _fetch_kr_listing_fdr_fallback(market, top_n)
    return rows or []


def _fetch_kr_listing_fdr_fallback(market, top_n):
    """Fallback KR market-listing source, ranked by market cap. When today's listing
    has no market caps, the newest earlier ones rank it instead; returns [] if there
    are none at all, because an unranked listing is not a top-N universe."""
    try:
        df = get_stock_listing(market)
        code_col = 'Code' if 'Code' in df.columns else ('Symbol' if 'Symbol' in df.columns else None)
        marcap_col = next((c for c in ('Marcap', 'MarCap', 'MarketCap') if c in df.columns), None)
        if df is None or df.empty or not code_col or 'Name' not in df.columns or not marcap_col:
            # KRX-DESC has no market caps but still supplies the codes and names
            df_desc = get_stock_listing('KRX-DESC')
            if df_desc is not None and not df_desc.empty and 'Market' in df_desc.columns:
                df = df_desc[df_desc['Market'].str.upper() == market.upper()]
                code_col = 'Code' if 'Code' in df.columns else ('Symbol' if 'Symbol' in df.columns else None)
                marcap_col = next((c for c in ('Marcap', 'MarCap', 'MarketCap') if c in df.columns), None)

        if df is None or df.empty or not code_col or 'Name' not in df.columns:
            return []

        rows = [
            {
                'Code': str(row[code_col]).zfill(6),
                'Name': str(row['Name']),
                'Marcap': safe_float(row[marcap_col]) if marcap_col else 0.0,
            }
            for _, row in df.iterrows()
        ]
        if not any(r['Marcap'] > 0 for r in rows):
            file_date, marcaps = _fetch_recent_marcaps()
            for r in rows:
                r['Marcap'] = marcaps.get(r['Code'], 0.0)
            if not any(r['Marcap'] > 0 for r in rows):
                logger.error("FDR listing fallback has no market caps for market=%s, cannot rank it", market)
                return []
            logger.warning("FDR listing for market=%s has no market caps, ranking by those of %s", market, file_date)
        rows.sort(key=lambda x: -x['Marcap'])
        return rows[:top_n]
    except Exception:
        # boundary: contract is [] on any failure; the FDR listing and the CSV lookup raise assorted types.
        logger.warning("FDR listing fallback failed for market=%s", market, exc_info=True)
        return []
