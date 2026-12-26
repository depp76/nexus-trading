"""data/collectors/yahoo.py — Yahoo Finance batch quotes, US market data, and futures curves."""
import math
import time
import re
import threading
import requests
from datetime import date, datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import logging

from data.cache import (
    FeedBreaker,
    PAYLOAD_ERRORS,
    _YF_SESSION,
    _NAVER_SESSION,
    _get_yf_crumb,
    start_date,
    safe_float,
    per_from_eps,
    pbr_fields,
    refresh_row_per,
    yahoo_symbol,
    yf_bulk_put,
    yf_bulk_release,
)
from data.frames import _to_polars
from data.indicators import _round_clock, fetch_historical_changes
from data.history import get_valuation_history, has_fresh_history, valuation_bulk_key
from data.listing import get_nasdaq100, get_stock_listing
from data.fx import get_usd_krw_rate
from data.collectors.naver import fetch_dow_symbols, fetch_naver_us_bps_batch

logger = logging.getLogger(__name__)

# Yahoo's v7 quotes behind a breaker (code review 2026-12-18): during an outage a
# batch cost up to ~57 s every minute (three 15 s tries per chunk and the crumb's
# two 5 s requests) and logged a traceback per chunk. Three failed batches in a
# row put the feed aside for ten minutes, as data.quotes' ProviderHealth does.
_QUOTE_BREAKER = FeedBreaker("v7 quote", provider="Yahoo", log=logger)


def yf_quote_batch(symbols: list, timeout: int = 15, chunk_size: int = 50, max_retries: int = 3) -> dict:
    """Batch-fetch raw Yahoo Finance v7 quote results for a list of symbols.

    Handles chunking, crumb retrieval/refresh-on-401, and retry-with-backoff
    in one place, shared by every caller that needs Yahoo quote data.

    A batch whose every chunk fails counts as one failure of _QUOTE_BREAKER;
    while it is put aside the batch answers {} without a request. A failed
    chunk is one WARNING line without a traceback (an outage repeats it every
    minute); a reply of the wrong shape keeps its traceback at DEBUG.
    """
    if not symbols:
        return {}
    if not _QUOTE_BREAKER.usable():
        return {}
    # This call is the one probe of a feed put aside: no retries of its own.
    if _QUOTE_BREAKER.fails >= _QUOTE_BREAKER.fails_to_skip:
        max_retries = 1

    chunks = [symbols[i:i + chunk_size] for i in range(0, len(symbols), chunk_size)]

    def _fetch_chunk(chunk):
        crumb = _get_yf_crumb()
        params = {"symbols": ",".join(chunk)}
        if crumb:
            params["crumb"] = crumb

        resp = None
        for attempt in range(max_retries):
            try:
                resp = _YF_SESSION.get(
                    "https://query2.finance.yahoo.com/v7/finance/quote",
                    params=params,
                    timeout=timeout,
                )
                # 401 -> crumb expired: refresh and retry immediately
                if resp.status_code == 401:
                    crumb = _get_yf_crumb(force_refresh=True, stale_crumb=params.get("crumb", ""))
                    if crumb:
                        params["crumb"] = crumb
                    else:
                        params.pop("crumb", None)
                    resp = _YF_SESSION.get(
                        "https://query2.finance.yahoo.com/v7/finance/quote",
                        params=params,
                        timeout=timeout,
                    )
                resp.raise_for_status()
                break
            except requests.RequestException as e:
                if attempt == max_retries - 1:
                    raise e
                time.sleep(1)

        chunk_results = {}
        if resp:
            for item in resp.json().get("quoteResponse", {}).get("result") or []:
                sym = item.get("symbol", "")
                if sym:
                    chunk_results[sym] = item
        return chunk_results

    results: dict = {}
    errors: list = []
    if len(chunks) == 1:
        try:
            results.update(_fetch_chunk(chunks[0]))
        except PAYLOAD_ERRORS as e:
            errors.append(e)
    else:
        with ThreadPoolExecutor(max_workers=min(len(chunks), 4)) as exe:
            futures = {exe.submit(_fetch_chunk, c): c for c in chunks}
            for fut in as_completed(futures):
                try:
                    results.update(fut.result())
                except PAYLOAD_ERRORS as e:
                    errors.append(e)

    if errors:
        last = errors[-1]
        logger.warning("YF v7 quote batch: %d of %d chunks failed (%s: %s)",
                       len(errors), len(chunks), type(last).__name__, last)
        if not isinstance(last, requests.RequestException):
            logger.debug("YF v7 quote reply unreadable", exc_info=last)
    if errors and len(errors) == len(chunks):
        _QUOTE_BREAKER.failed(f"{type(errors[-1]).__name__}: {errors[-1]}")
    else:
        _QUOTE_BREAKER.ok()
    return results


def quote_traded_on(item: dict) -> date | None:
    """The day a Yahoo quote (a v7 quote item or a yfinance info dict) was
    traded, on its exchange's clock: regularMarketTime in exchangeTimezoneName.
    None when either is missing or unreadable."""
    try:
        return datetime.fromtimestamp(float(item["regularMarketTime"]), ZoneInfo(item["exchangeTimezoneName"])).date()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None     # ZoneInfoNotFoundError is a KeyError


def fetch_us_quotes(tickers: list) -> dict:
    """{ticker: (price, the day it was traded | None)} from one Yahoo quote
    batch. The day is left None for round-the-clock instruments (FX, futures,
    the dollar index): their daily bars are not dated by the exchange's
    calendar day, so fetch_historical_changes keeps its price rule for them.
    A symbol whose price is not a usable number is left out on its own: one
    "N/A" used to fail the whole batch, and a 0 wiped a row's KRW rate
    (docs/ui.md 8.136)."""
    if not tickers:
        return {}

    yf_symbols = [yahoo_symbol(t) for t in tickers]
    orig_map = {s: t for s, t in zip(yf_symbols, tickers)}

    quotes = yf_quote_batch(yf_symbols, timeout=15)
    results = {}
    for sym, item in quotes.items():
        ticker = orig_map.get(sym, sym)
        try:
            price = float(item.get("regularMarketPrice"))
        except (TypeError, ValueError):
            continue
        # A futures price can be negative (WTI, 2020-04-20).
        if math.isfinite(price) and (price > 0 or (price < 0 and _round_clock(ticker))):
            results[ticker] = (price, None if _round_clock(ticker) else quote_traded_on(item))

    return results


def fetch_us_realtime_prices(tickers: list) -> dict:
    """{ticker: price} of fetch_us_quotes, for callers that need no trade day."""
    return {t: price for t, (price, _day) in fetch_us_quotes(tickers).items()}


def fetch_wti_futures_curve():
    """Fetches the latest prices for the next 8 WTI futures contracts."""
    from dateutil.relativedelta import relativedelta
    month_codes = {1: 'F', 2: 'G', 3: 'H', 4: 'J', 5: 'K', 6: 'M', 7: 'N', 8: 'Q', 9: 'U', 10: 'V', 11: 'X', 12: 'Z'}
    now = datetime.now()

    symbols_to_try = []
    # Test up to next 12 months (some might be delisted or inactive)
    for i in range(12):
        dt = now + relativedelta(months=i)
        code = month_codes[dt.month]
        # YF usually uses 2-digit years for NYM futures
        yr = dt.strftime("%y")
        sym = f"CL{code}{yr}.NYM"
        symbols_to_try.append((sym, dt.strftime("%Y-%m")))

    import yfinance as yf
    td = yf.download(
        [s[0] for s in symbols_to_try],
        period="1d",
        group_by="ticker",
        progress=False,
        threads=True
    )

    results = []
    if td is not None and not td.empty:
        for sym, month_label in symbols_to_try:
            try:
                if len(symbols_to_try) == 1:
                    close_price = td['Close'].iloc[-1]
                else:
                    if sym in td.columns.levels[0]:
                        close_price = td[sym]['Close'].iloc[-1]
                    else:
                        continue

                if not np.isnan(close_price):
                    results.append({"Contract": month_label, "Symbol": sym, "Close": float(close_price)})
                    if len(results) == 8:
                        break
            except (KeyError, IndexError, TypeError, ValueError):
                logger.debug("WTI contract parse error for sym=%s", sym, exc_info=True)
    return results


_US_BULK_CHUNK_SIZE = 20
_YQ_META_TIMEOUT = 35  # seconds to wait for each yahooquery metadata call


@dataclass
class _UsBulkRun:
    """Shared state of one fetch_us_stock_data_bulk call (read by every chunk worker)."""
    market_name: str
    fx_rate: float
    total: int
    progress_callback: object
    naver_mcaps: dict
    lock: object
    yf_semaphore: object
    # The Naver market caps while their prefetch still runs (a Future of the dict),
    # read on the first symbol that needs one (naver_mcap).
    naver_mcaps_pending: object = None
    mcap_lock: object = field(default_factory=threading.Lock)
    # The lookback start, fixed once per run: the bulk download, the staging key and
    # the per-symbol get_valuation_history call must agree even across midnight (H2).
    start: str = field(default_factory=start_date)
    yf_bulk_keys_added: set = field(default_factory=set)
    done_count: int = 0

    def naver_mcap(self, symbol: str) -> float:
        """The Naver market cap (USD) of a bare symbol, 0 when it has none; waits
        for the prefetch the first time one is needed."""
        if self.naver_mcaps_pending is not None:
            with self.mcap_lock:
                if self.naver_mcaps_pending is not None:
                    self.naver_mcaps = self.naver_mcaps_pending.result()
                    self.naver_mcaps_pending = None
        return self.naver_mcaps.get(symbol, 0)

    def tick(self) -> None:
        """Count one finished symbol and report progress (called from each symbol worker)."""
        with self.lock:
            self.done_count += 1
            _c = self.done_count
        if self.progress_callback:
            self.progress_callback(min(_c, self.total), self.total)


@dataclass
class _UsChunkMeta:
    """Per-chunk metadata keyed by Yahoo symbol: live price and its trade day, market cap,
    display name, trailing/forward PER."""
    price: dict = field(default_factory=dict)          # USD
    traded_on: dict = field(default_factory=dict)
    market_cap: dict = field(default_factory=dict)
    name: dict = field(default_factory=dict)
    trailing_per: dict = field(default_factory=dict)
    forward_per: dict = field(default_factory=dict)
    eps_trailing: dict = field(default_factory=dict)   # USD, for data.cache.refresh_row_per
    eps_forward: dict = field(default_factory=dict)
    bps: dict = field(default_factory=dict)            # USD, quote_bps


def _is_valid_pe(v) -> bool:
    """True for a finite int/float value (not NaN, an infinity or a bool)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _prefetch_naver_us_market_caps(market_name: str, total: int) -> dict:
    """Naver market caps (USD) by bare symbol, fetched IN PARALLEL across pages; partial on failure.
    An exchange's own market asks that exchange; the US market is listed on both NYSE and NASDAQ."""
    naver_mcaps = {}
    try:
        exchanges = [ex for ex in ("NASDAQ", "NYSE") if ex in market_name.upper()] or ["NYSE", "NASDAQ"]
        pages = [(ex, p) for ex in exchanges for p in range(1, max(3, (total // 100) + 2) + 1)]

        def _fetch_naver_mcap_page(page):
            nm, p = page
            r = _NAVER_SESSION.get(
                f"https://api.stock.naver.com/stock/exchange/{nm}/marketValue?page={p}&pageSize=100",
                timeout=5
            )
            d = r.json()
            page_data = {}
            if 'stocks' in d and d['stocks']:
                for s in d['stocks']:
                    page_data[s.get('reutersCode', '').split('.')[0]] = float(s.get('marketValueRaw') or 0)
            return page_data

        with ThreadPoolExecutor(max_workers=min(len(pages), 8)) as exe:
            for page_result in exe.map(_fetch_naver_mcap_page, pages):
                naver_mcaps.update(page_result)
    except PAYLOAD_ERRORS:
        logger.warning("Naver market cap prefetch failed, market caps may be incomplete", exc_info=True)
    return naver_mcaps


def _store_bulk_history(orig_sym: str, single_df, run: _UsBulkRun) -> None:
    """Stage one symbol's bulk-downloaded history for get_valuation_history
    (data.cache.yf_bulk_put; skipped when empty)."""
    if not single_df.empty:
        yf_bulk_put(valuation_bulk_key(orig_sym, run.start), _to_polars(single_df), run.yf_bulk_keys_added)


def _prefetch_chunk_history(yf_symbols: list, run: _UsBulkRun) -> None:
    """Step 0: bulk pre-fetch one chunk's history via yfinance into the staging cache.
    Symbols whose history is already fresh in _HIST_CACHE are left out; nothing is
    downloaded when all of them are. The closes are as listed, split-adjusted but not
    for dividends (auto_adjust=False): the rows' changes are price moves, as a KR
    row's are (data.history.get_valuation_history, docs/ui.md 8.154)."""
    yf_symbols = [s for s in yf_symbols if not has_fresh_history(s.replace("-", "."), run.start, valuation=True)]
    if not yf_symbols:
        return
    try:
        import yfinance as yf
        with run.yf_semaphore:
            bulk_df = yf.download(
                yf_symbols,
                start=run.start,
                progress=False,
                timeout=15,
                auto_adjust=False,
                threads=False
            )
        if bulk_df is not None and not bulk_df.empty:
            for sym in yf_symbols:
                try:
                    orig_sym = sym.replace("-", ".")
                    if isinstance(bulk_df.columns, pd.MultiIndex):
                        if sym in bulk_df.columns.get_level_values(1):
                            _store_bulk_history(orig_sym, bulk_df.xs(sym, level=1, axis=1).dropna(how='all'), run)
                    else:
                        if len(yf_symbols) == 1 and sym == yf_symbols[0]:
                            _store_bulk_history(orig_sym, bulk_df.dropna(how='all'), run)
                except Exception:
                    # boundary: one symbol's slice must not drop the chunk; _to_polars on a yfinance frame can raise polars/pyarrow types.
                    logger.debug("YF bulk history slice failed for sym=%s, skipping", sym, exc_info=True)
    except Exception:
        # kept broad: yf.download raises arbitrary third-party exception types.
        logger.warning("YF bulk history fetch error (chunk)", exc_info=True)


def _apply_v7_quotes(yf_symbols: list, meta: _UsChunkMeta) -> None:
    """Primary metadata source: the Yahoo Finance v7 quote API. fPER is price /
    this fiscal year's consensus EPS (quote_current_year_eps), not Yahoo's
    forwardPE, which is on next year's (2026-11-30)."""
    try:
        quotes = yf_quote_batch(yf_symbols, timeout=25, chunk_size=len(yf_symbols) or 1)
        for sym, item in quotes.items():
            _set_price(meta, sym, item.get("regularMarketPrice"), quote_traded_on(item))
            meta.bps[sym] = quote_bps(item)
            mc = item.get("marketCap") or item.get("totalAssets") or 0
            meta.market_cap[sym] = float(mc)
            n = item.get("longName") or item.get("shortName")
            if n:
                meta.name[sym] = n
            tpe = item.get("trailingPE")
            if _is_valid_pe(tpe):
                meta.trailing_per[sym] = round(float(tpe), 1)
            else:
                # Yahoo leaves trailingPE out for a negative trailing EPS:
                # show the negative PER instead of a blank cell.
                neg = per_from_eps(item.get("regularMarketPrice"), item.get("epsTrailingTwelveMonths"))
                if neg is not None:
                    meta.trailing_per[sym] = neg
            if _is_valid_pe(item.get("epsTrailingTwelveMonths")):
                meta.eps_trailing[sym] = float(item["epsTrailingTwelveMonths"])
        for sym, eps in quote_current_year_eps(quotes).items():
            _set_forward(meta, sym, quotes[sym].get("regularMarketPrice"), eps)
    except PAYLOAD_ERRORS:
        logger.warning("YF v7 quote fetch error (chunk)", exc_info=True)


# Below this price / book the two are of different share classes: Yahoo gives
# BRK-B the book value of a BRK-A share (0.001x).
_MIN_YAHOO_PBR = 0.02


def quote_bps(quote: dict):
    """Yahoo's book value per share (USD) from a v7 quote or yfinance info, or None
    where it is not the traded share's. It is common equity per share, where
    Naver's PBR also counts preferred stock (VST 12.0x against 7.3x; docs/ui.md
    8.134). A company reporting in another currency has it in that currency per
    ordinary share (ASML 1,124x, TSM 66x). A dollar-reporting ADR of several
    ordinary shares (HSBC, BP, DEO) cannot be told from a quote: callers ask
    only for index constituents, or for a company known to be American."""
    price, bps = quote.get("regularMarketPrice") or quote.get("currentPrice"), quote.get("bookValue")
    if quote.get("currency") != "USD" or quote.get("financialCurrency") != "USD":
        return None
    if not (_is_valid_pe(price) and _is_valid_pe(bps)) or price <= 0 or bps == 0 or abs(price / bps) < _MIN_YAHOO_PBR:
        return None
    return float(bps)


def fill_missing_bps(bps: dict, nasdaq_first: bool) -> dict:
    """`bps` ({symbol: Yahoo's BPS or None}) with Naver's where Yahoo has none."""
    missing = [s for s, v in bps.items() if v is None]
    try:
        return {**bps, **fetch_naver_us_bps_batch(missing, nasdaq_first)}
    except Exception:
        # boundary: tPBR is optional; a failed batch leaves those cells empty, the rows stay.
        logger.warning("Naver US book values failed for %d symbols", len(missing), exc_info=True)
        return bps


def _set_price(meta: _UsChunkMeta, sym: str, price, traded_on=None) -> None:
    """Store a symbol's live price and the day it was traded (no usable price: left out)."""
    if not _is_valid_pe(price) or price <= 0:
        return
    meta.price[sym] = float(price)
    if traded_on is not None:
        meta.traded_on[sym] = traded_on


def _set_forward(meta: _UsChunkMeta, sym: str, price, eps) -> None:
    """Store a symbol's current-year EPS and the fPER it gives (None: left out)."""
    if eps is None:
        return
    meta.eps_forward[sym] = eps
    fper = per_from_eps(price, eps)
    if fper is not None:
        meta.forward_per[sym] = fper


def _yq_modules(symbols: list, modules: list) -> dict:
    """yahooquery quoteSummary `modules` by symbol, one request bounded by
    _YQ_META_TIMEOUT; a symbol yahooquery could not answer maps to a string.
    {} on failure."""
    if not symbols:
        return {}
    from yahooquery import Ticker as YQTicker   # at first use: off the app's start-up path
    exe = ThreadPoolExecutor(max_workers=1)
    try:
        # The Ticker is made in there too: it asks Yahoo for a cookie and a crumb first.
        out = exe.submit(lambda: YQTicker(symbols, asynchronous=False, timeout=30).get_modules(modules)
                         ).result(timeout=_YQ_META_TIMEOUT)
    except Exception:
        # kept broad: yahooquery raises arbitrary types (and result() raises TimeoutError); {} means "no data".
        logger.warning("yahooquery %s failed for %d symbols", modules, len(symbols), exc_info=True)
        return {}
    finally:
        exe.shutdown(wait=False)
    return out if isinstance(out, dict) else {}


def fetch_eps_trend_batch(yf_symbols: list) -> dict:
    """{symbol: {"0y", "+1y", "currency"}}: the consensus EPS of this and next
    fiscal year and the currency the estimates are in (yahooquery earningsTrend,
    one request). A symbol without a trend is left out; {} on failure."""
    out = {}
    for sym, data in _yq_modules(yf_symbols, ["earningsTrend"]).items():
        # Asked for one module, yahooquery returns that module itself, not {name: module}.
        if isinstance(data, dict) and "earningsTrend" in data:
            data = data["earningsTrend"]
        trend = _parse_eps_trend(data)
        if trend:
            out[sym] = trend
    return out


def _parse_eps_trend(module) -> dict:
    """{"0y", "+1y", "currency"} from one earningsTrend module; {} when it has no
    current-year row."""
    rows = module.get("trend") if isinstance(module, dict) else None
    out = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("period") not in ("0y", "+1y"):
            continue
        est = row.get("earningsEstimate")
        if isinstance(est, dict):
            out[row["period"]] = est.get("avg") if _is_valid_pe(est.get("avg")) else None
            out.setdefault("currency", est.get("earningsCurrency"))
    return out if "0y" in out else {}


def _needs_eps_trend(quote: dict) -> bool:
    """True when a quote's estimates may be in another currency than its price
    (an ADR: financialCurrency CNY / EUR / DKK ...), so epsCurrentYear cannot be
    used as it is."""
    fin = quote.get("financialCurrency")
    return bool(fin) and fin != (quote.get("currency") or "USD")


def current_year_eps(quote: dict, trend: dict = None):
    """This fiscal year's consensus EPS in the quote currency (USD), or None.

    Naver's fPER (KR rows) is on the current year's consensus, Yahoo's forwardPE
    on next year's (`epsForward` is earningsTrend "+1y"), so a US fPER is
    price / `epsCurrentYear` instead. That field is in the estimates' currency
    (BABA: CNY, NVO: DKK, ASML: EUR; TSM / SAP: USD although they report in
    TWD / EUR), while epsForward is converted to USD. For a quote whose
    financialCurrency is not its price currency, `trend` (fetch_eps_trend_batch)
    tells the estimates' currency; when that is not the price's either, the
    current-year EPS is converted at Yahoo's own rate, 0y x epsForward / +1y.
    None when that is not possible, rather than a figure in the wrong
    currency. (2026-11-30)"""
    cur = quote.get("currency") or "USD"
    if not _needs_eps_trend(quote):
        eps = quote.get("epsCurrentYear")
        return float(eps) if _is_valid_pe(eps) else None
    if not trend or trend.get("0y") is None:
        return None
    cy = float(trend["0y"])
    if trend.get("currency") == cur:
        return cy
    ny, fwd = trend.get("+1y"), quote.get("epsForward")
    if not (_is_valid_pe(ny) and _is_valid_pe(fwd)) or ny == 0 or fwd / ny <= 0:
        return None
    return cy * fwd / ny


def quote_current_year_eps(quotes: dict) -> dict:
    """{symbol: current_year_eps(...)} for a dict of Yahoo quotes (v7 quote items or
    yfinance info dicts); earningsTrend is requested only for the symbols whose
    estimates may be in another currency."""
    quotes = {s: q for s, q in quotes.items() if isinstance(q, dict)}
    trends = fetch_eps_trend_batch([s for s, q in quotes.items() if _needs_eps_trend(q)])
    return {s: current_year_eps(q, trends.get(s)) for s, q in quotes.items()}


_YQ_FALLBACK_MODULES = ["summaryDetail", "quoteType", "price", "defaultKeyStatistics", "earningsTrend"]


def _yq_quote(data: dict) -> tuple:
    """(a v7-quote-like dict, its earningsTrend) from one symbol's yahooquery
    modules, so the fallback reads the PER inputs the way _apply_v7_quotes does."""
    def mod(name):
        m = data.get(name)
        return m if isinstance(m, dict) else {}
    price, stats = mod("price"), mod("defaultKeyStatistics")
    trend = _parse_eps_trend(data.get("earningsTrend"))
    quote = {
        "currency": price.get("currency") or "USD",
        # The estimates' own currency: current_year_eps converts when it is not the price's.
        "financialCurrency": trend.get("currency"),
        "regularMarketPrice": price.get("regularMarketPrice"),
        "trailingPE": mod("summaryDetail").get("trailingPE"),
        "epsTrailingTwelveMonths": stats.get("trailingEps"),
        "epsForward": stats.get("forwardEps"),
        "epsCurrentYear": trend.get("0y"),
    }
    return quote, trend


def _apply_yq_fallback(yf_symbols: list, meta: _UsChunkMeta) -> None:
    """Fallback: yahooquery for any symbols the v7 quote left without a market cap
    and a name -- cap, name and the same PER / EPS fields as the v7 path, so the
    60 s update recomputes their PER too and a loss shows a negative tPER
    (2026-11-30)."""
    missing = [s for s in yf_symbols if s not in meta.market_cap and s not in meta.name]
    for sym, data in _yq_modules(missing, _YQ_FALLBACK_MODULES).items():
        if not isinstance(data, dict):
            continue
        try:
            detail = data.get("summaryDetail") if isinstance(data.get("summaryDetail"), dict) else {}
            qt = data.get("quoteType") if isinstance(data.get("quoteType"), dict) else {}
            meta.market_cap.setdefault(sym, detail.get("marketCap") or detail.get("totalAssets") or 0)
            n = qt.get("longName") or qt.get("shortName")
            if n:
                meta.name.setdefault(sym, n)
            quote, trend = _yq_quote(data)
            price, eps, tpe = quote["regularMarketPrice"], quote["epsTrailingTwelveMonths"], quote["trailingPE"]
            if sym not in meta.price:
                _set_price(meta, sym, price)
            tper = round(float(tpe), 1) if _is_valid_pe(tpe) else per_from_eps(price, eps)
            if tper is not None:
                meta.trailing_per.setdefault(sym, tper)
            if _is_valid_pe(eps):
                meta.eps_trailing.setdefault(sym, float(eps))
            if sym not in meta.eps_forward:
                _set_forward(meta, sym, price, current_year_eps(quote, trend))
        except PAYLOAD_ERRORS:
            logger.debug("yahooquery fallback parse failed for %s", sym, exc_info=True)


def _resolve_us_market_cap(symbol: str, yf_symbol: str, meta: _UsChunkMeta, run: _UsBulkRun) -> float:
    """USD market cap: chunk quote metadata, then the Naver prefetch, then yfinance fast_info."""
    usd_marcap = meta.market_cap.get(yf_symbol, 0)
    if usd_marcap == 0:
        usd_marcap = run.naver_mcap(symbol.split('.')[0])
    if usd_marcap == 0:
        try:
            import yfinance as yf
            fi = yf.Ticker(yf_symbol, session=_YF_SESSION).fast_info
            usd_marcap = float(getattr(fi, 'market_cap', 0) or 0)
        except Exception:
            # kept broad: yfinance raises arbitrary third-party exception types.
            logger.debug("yfinance fast_info failed for %s", yf_symbol, exc_info=True)
    return usd_marcap


def _process_us_symbol(symbol: str, name: str, meta: _UsChunkMeta, run: _UsBulkRun):
    """One symbol's result row (prices in KRW via run.fx_rate), or None when it has no price.
    The price is the chunk's live quote, the last daily close only without one:
    the daily history may be a cached frame older than the quote the PERs come
    from (docs/ui.md 8.128)."""
    yf_symbol = symbol.replace(".", "-")
    try:
        df_history = get_valuation_history(symbol, run.start)      # no dividend adjustment (8.154)
        usd_price = meta.price.get(yf_symbol, 0.0)
        traded_on = meta.traded_on.get(yf_symbol)
        if usd_price == 0 and not df_history.is_empty() and "Close" in df_history.columns:
            close_valid = df_history.get_column('Close').drop_nulls()
            if len(close_valid) > 0:
                usd_price = safe_float(close_valid[-1])

        if usd_price == 0:
            return None

        usd_marcap = _resolve_us_market_cap(symbol, yf_symbol, meta, run)

        display_name = meta.name.get(yf_symbol) or name or symbol
        changes = fetch_historical_changes(symbol, usd_price, df_history, quote_date=traded_on)
        row = {
            "ticker": symbol,
            "name": display_name,
            "market": run.market_name,
            "price": usd_price * run.fx_rate,
            "market_cap": usd_marcap * run.fx_rate,
            "usd_market_cap": usd_marcap,
            "usd_price": usd_price,
            "cap_price": usd_price,
            "currency": "$",
            "changes": changes,
            "trailing_per": meta.trailing_per.get(yf_symbol),
            "forward_per": meta.forward_per.get(yf_symbol),
            "eps_trailing": meta.eps_trailing.get(yf_symbol),
            "eps_forward": meta.eps_forward.get(yf_symbol),
            "bps_trailing": meta.bps.get(yf_symbol),
        }
        if traded_on is not None:
            row["quote_day"] = traded_on.isoformat()
        refresh_row_per(row)
        return row
    except Exception:
        # boundary: one bad symbol must not sink the chunk; logged with traceback.
        logger.error("US stock data fetch failed for symbol=%s", symbol, exc_info=True)
        return None
    finally:
        run.tick()


def _process_us_chunk(chunk: list, run: _UsBulkRun) -> list:
    """One chunk of (symbol, name): history prefetch, metadata, then per-symbol rows in parallel."""
    yf_symbols = [s.replace(".", "-") for s, _ in chunk]
    meta = _UsChunkMeta()

    _prefetch_chunk_history(yf_symbols, run)
    _apply_v7_quotes(yf_symbols, meta)
    _apply_yq_fallback(yf_symbols, meta)

    chunk_results = []
    with ThreadPoolExecutor(max_workers=5) as exe:
        futures = [exe.submit(_process_us_symbol, s, n, meta, run) for s, n in chunk]
        for f in as_completed(futures):
            res = f.result()
            if res:
                chunk_results.append(res)

    return chunk_results


def fetch_us_stock_data_bulk(symbols_with_names, market_name, fx_rate, progress_callback=None):
    """Fetches US stock data using yahooquery (batched history + meta, per-stock parallel processing)."""
    total = len(symbols_with_names)
    chunk_size = _US_BULK_CHUNK_SIZE
    chunks = [symbols_with_names[i:i + chunk_size] for i in range(0, total, chunk_size)]
    num_chunks = len(chunks)

    # Naver's market caps (only for a symbol Yahoo gives none) load beside the chunks
    # instead of before them (code review/gemini.md 2026-12-12 P1): Naver's pages and
    # Yahoo's chunks are separate hosts and pools.
    prefetch = ThreadPoolExecutor(max_workers=1)
    run = _UsBulkRun(
        market_name=market_name,
        fx_rate=fx_rate,
        total=total,
        progress_callback=progress_callback,
        naver_mcaps={},
        lock=threading.Lock(),
        yf_semaphore=threading.Semaphore(3),
        naver_mcaps_pending=prefetch.submit(_prefetch_naver_us_market_caps, market_name, total),
    )

    results = []
    try:
        with ThreadPoolExecutor(max_workers=min(num_chunks, 6)) as executor:
            for rs in executor.map(lambda c: _process_us_chunk(c, run), chunks):
                results.extend(rs)
        run.naver_mcap("")          # a prefetch that raised raises here, as it did before the chunks
    finally:
        prefetch.shutdown(wait=True)
        # Release this run's staged frames even when a chunk raised; a key an
        # overlapping run still holds stays until it finishes.
        yf_bulk_release(run.yf_bulk_keys_added)
    bps_by_symbol = fill_missing_bps({r["ticker"]: r["bps_trailing"] for r in results}, "NASDAQ" in market_name.upper())
    for row in results:
        # No consensus book value is published for US names: fPBR stays empty.
        row.update(pbr_fields(row, bps_by_symbol.get(row["ticker"]), None))
    return results


# Class shares the S&P 500 listing spells without their separator; no rule tells
# them from a plain symbol (FOXA), so they are named (docs/ui.md 8.129).
_LISTING_CLASS_SHARES = {"BRKB": "BRK.B", "BFB": "BF.B"}


# The Trading Universe's one US market: every constituent of US_INDICES, once
# (docs/ui.md 8.242). A row's "indices" names the ones it is in.
US_MARKET = "US"
US_INDICES = ("S&P500", "NASDAQ 100")


def _us_market_symbols(top_n: int) -> tuple:
    """([(symbol, listing name)], {symbol: [index, ...]}) of US_MARKET, the S&P 500 first.
    ([], {}) when either list is missing: half a market is a failed one, so the caller
    keeps the rows it had and tries again (docs/ui.md 8.136)."""
    names, indices = {}, {}
    for index in US_INDICES:
        listed = _us_listing_symbols(index, top_n)
        if not listed:
            logger.warning("US market: no constituents of %s", index)
            return [], {}
        for sym, name in listed:
            names.setdefault(sym, name)
            indices.setdefault(sym, []).append(index)
    return list(names.items())[:top_n], indices


def _with_indices(rows: list, indices: dict) -> list:
    """`rows` with each one's "indices" (US_INDICES order)."""
    for row in rows:
        row["indices"] = list(indices.get(row["ticker"], ()))
    return rows


def _us_listing_symbols(market: str, top_n: int) -> list:
    """[(symbol, listing name)] of a US index, at most `top_n`: the Nasdaq-100's
    constituents (docs/ui.md 8.133) or the head of `market`'s listing. [] without a list."""
    if market == "NASDAQ 100":
        return get_nasdaq100()[:top_n]
    df_list = get_stock_listing(market)
    if df_list.empty:
        return []
    _VALID_SYM = re.compile(r'^[A-Z]{1,5}(\.[A-Z]{1,2})?$')
    mask = df_list['Symbol'].astype(str).str.strip().str.upper().str.match(_VALID_SYM)
    raw_list = df_list[mask][['Symbol', 'Name']].head(top_n).values.tolist()
    return [(_LISTING_CLASS_SHARES.get(str(sym), str(sym)), str(nm)) for sym, nm in raw_list]


# A quote batch answering for less than this share of an index's members is a
# failed one: each 50-symbol chunk that fails is only logged by yf_quote_batch,
# and one is 10% of the S&P 500.
_MEMBERS_MIN_SHARE = 0.95


def fetch_us_index_members(top_n: int) -> list:
    """The rows the US indices' fPER is summed from (services.index_valuation, docs/ui.md 8.245):
    each constituent's quote, its "indices" -- "Dow Jones" beside US_INDICES -- and as
    `eps_forward` next fiscal year's consensus EPS (Yahoo's epsForward, in USD), not this
    year's as on the stock rows. Caps in USD: the sums are ratios. Raises ValueError when the
    quotes came back for too few of them (_MEMBERS_MIN_SHARE; docs/ui.md 8.136)."""
    listed, indices = _us_market_symbols(top_n)
    names = dict(listed)
    if not names:
        return []
    for sym in fetch_dow_symbols():
        names.setdefault(sym, sym)
        indices.setdefault(sym, []).append("Dow Jones")
    quotes = yf_quote_batch([s.replace(".", "-") for s in names])
    if len(quotes) < _MEMBERS_MIN_SHARE * len(names):
        raise ValueError(f"US indices: quotes for {len(quotes)} of {len(names)} members")
    rows = []
    for sym, name in names.items():
        q = quotes.get(sym.replace(".", "-")) or {}
        price, cap, eps = q.get("regularMarketPrice"), q.get("marketCap"), q.get("epsForward")
        if not (_is_valid_pe(price) and price > 0 and _is_valid_pe(cap) and cap > 0):
            continue
        rows.append({"ticker": sym, "name": q.get("longName") or q.get("shortName") or name, "market": US_MARKET,
                     "currency": "$", "price": float(price), "usd_price": float(price), "cap_price": float(price),
                     "market_cap": float(cap), "eps_forward": float(eps) if _is_valid_pe(eps) else None})
    return _with_indices(rows, indices)


def fetch_etf_ratios(etfs) -> dict:
    """{ETF: (PER, PBR)} of the stocks each ETF holds (Yahoo's topHoldings equityHoldings); an
    ETF without both is left out, {} on failure. Yahoo gives them as earnings and book per
    price (0.0425 for 23.5). Not the quote's priceToBook, which divides by the fund's NAV."""
    out = {}
    for sym, data in _yq_modules(list(etfs), ["topHoldings"]).items():
        if isinstance(data, dict) and "topHoldings" in data:
            data = data["topHoldings"]
        held = data.get("equityHoldings") if isinstance(data, dict) else None
        pair = [held.get(k) if isinstance(held, dict) else None for k in ("priceToEarnings", "priceToBook")]
        if all(_is_valid_pe(v) and v > 0 for v in pair):
            out[sym] = tuple(float(1 / v if v < 1 else v) for v in pair)
    return out


def fetch_us_market_data(market=US_MARKET, top_n=620, progress_callback=None):
    """The rows of US_MARKET, each with its "indices", or of one index (_us_listing_symbols)."""
    try:
        if market == US_MARKET:
            symbols_with_names, indices = _us_market_symbols(top_n)
        else:
            symbols_with_names, indices = _us_listing_symbols(market, top_n), {}
        if not symbols_with_names:
            return []
        fx_rate = get_usd_krw_rate()
        rows = fetch_us_stock_data_bulk(symbols_with_names, market, fx_rate, progress_callback)
        return _with_indices(rows, indices) if indices else rows
    except Exception:
        # boundary: contract is [] on any failure; the bulk fetch below spans several third-party libraries.
        logger.error("fetch_us_market_data failed for market=%s", market, exc_info=True)
        return []


_US_LISTING_SYM = re.compile(r'^[A-Z]{1,5}([.-][A-Z]{1,2})?$')


def get_us_listing_ranked(market: str, pool_size: int) -> list:
    """The largest common stocks of a US exchange ("NASDAQ" | "NYSE"), largest first:
    [{"Code": Yahoo symbol, "Name", "Marcap": USD market cap}]. The FDR listing comes in
    roughly market-cap order, so only its first `pool_size` symbols are quoted; Yahoo's
    marketCap ranks them and its quoteType drops ETFs / funds / preferreds. Empty on failure."""
    try:
        df = get_stock_listing(market)
    except Exception:
        # boundary: contract is [] on failure; get_stock_listing wraps FDR, which raises arbitrary types.
        logger.warning("US listing failed for %s", market, exc_info=True)
        return []
    if df is None or df.empty or "Symbol" not in df.columns:
        return []
    names = {}
    for sym, nm in df[["Symbol", "Name"]].head(max(pool_size, 1)).values.tolist():
        ysym = str(sym).strip().upper().replace(" ", "-").replace(".", "-")
        if _US_LISTING_SYM.match(ysym):
            names.setdefault(ysym, str(nm))
    quotes = yf_quote_batch(list(names))
    rows = []
    for ysym, nm in names.items():
        q = quotes.get(ysym) or {}
        cap = q.get("marketCap")
        if q.get("quoteType", "EQUITY") != "EQUITY" or not cap:
            continue
        rows.append({"Code": ysym, "Name": nm, "Marcap": float(cap)})
    rows.sort(key=lambda r: -r["Marcap"])
    return rows
