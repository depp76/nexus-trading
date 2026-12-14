"""data/collectors/naver.py — Naver Finance scraping and API fetchers."""
import json
import math
import re
import time
import ast
import threading
from datetime import datetime, timedelta, date as _date
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import NamedTuple
import pandas as pd
import polars as pl
import requests
import logging

from data.cache import (
    KR_INDEX_ALIASES, PAYLOAD_ERRORS, _KR3Y_CACHE, _KR3Y_LOCK, _NAVER_SESSION, _pdf_is_stale, kr_index_name,
)

logger = logging.getLogger(__name__)

# The KR 3-year treasury yield from Naver's mobile market-index API (docs/ui.md 8.110):
# the old finance.naver.com interestDailyQuote page answers 410 Gone since 2026-09-17,
# and the series was off until this replaced it. `prices` pages the daily closes
# (newest first, at most 60 a page, today's not among them); `productDetail` is the
# latest quote, today's during the session.
_KR3Y_BASE = "https://m.stock.naver.com/front-api/marketIndex"
_KR3Y_CODE = "KR3YT=RR"
_KR3Y_PAGE = 60
_KR3Y_PAGES = 7          # about 420 sessions: the change table's one year and its 52 weeks
_KR3Y_REFETCH_TTL = timedelta(minutes=30)


class FeedBreaker:
    """Circuit breaker of one Naver feed, as data.quotes' ProviderHealth: after
    `fails_to_skip` failed calls in a row the feed is put aside for
    `retry_after` seconds -- calls are answered empty without a request -- and
    then one call tries it again; a success brings it back. One WARNING line
    when it is put aside (with the last error) and one when it is back (with the
    calls skipped meanwhile); the single failures are DEBUG, so a Universe
    refresh of hundreds of codes cannot flood the log (code review 2026-12-12 P2)."""

    def __init__(self, name: str, fails_to_skip: int = 3, retry_after: float = 600.0):
        self.name, self.fails_to_skip, self.retry_after = name, fails_to_skip, retry_after
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.fails, self.retry_at, self.skipped, self.trips = 0, 0.0, 0, 0

    def usable(self) -> bool:
        """True when a call may go out. Once the pause is over, the first caller
        claims the retry (the next pause starts now), so only one call probes."""
        with self._lock:
            if self.fails < self.fails_to_skip:
                return True
            now = time.monotonic()
            if now >= self.retry_at:
                self.retry_at = now + self.retry_after
                return True
            self.skipped += 1
            return False

    def aside(self) -> bool:
        """True while the feed is put aside and its pause is not over. Unlike
        usable() it claims nothing: a call already under way asks it before
        its next retry, and stops when other calls have put the feed aside
        meanwhile (code review/gemini.md 2026-12-12 P1)."""
        with self._lock:
            return self.fails >= self.fails_to_skip and time.monotonic() < self.retry_at

    def ok(self) -> None:
        with self._lock:
            if self.fails >= self.fails_to_skip:
                logger.warning("Naver %s feed back; %d calls skipped while it was aside", self.name, self.skipped)
            self.fails, self.skipped = 0, 0

    def failed(self, error) -> None:
        with self._lock:
            self.fails += 1
            if self.fails < self.fails_to_skip:
                return
            self.retry_at = time.monotonic() + self.retry_after
            if self.fails == self.fails_to_skip:
                self.trips += 1
                logger.warning("Naver %s feed failed %d times in a row (last: %s); put aside for %.0f min",
                               self.name, self.fails, error, self.retry_after / 60)
            else:
                logger.warning("Naver %s feed still failing (%s); aside for another %.0f min, %d calls skipped",
                               self.name, error, self.retry_after / 60, self.skipped)


# The siseJson daily bars (_fast_kr_history). While aside a KR code gets an empty
# frame; data.history's own fallbacks (KIS inside kis_history_fallback(), Yahoo for
# the KR indices) are what they were when Naver gives nothing.
_DAILY_BREAKER = FeedBreaker("daily-bar")
_DAILY_BAR_SCHEMA = [("Date", pl.Date), ("Open", pl.Float64), ("High", pl.Float64), ("Low", pl.Float64),
                     ("Close", pl.Float64), ("Volume", pl.Float64)]


def _fast_kr_history(ticker: str, start: str) -> pl.DataFrame:
    """A KR code's or index's (KOSPI / KOSDAQ) daily bars from Naver's siseJson;
    an empty frame when Naver has none, the request fails, or the feed is put
    aside (_DAILY_BREAKER). An answer without bars (an unknown code) is no failure."""
    if not _DAILY_BREAKER.usable():
        return pl.DataFrame()
    # This call is the one probe of a feed put aside: it keeps its retries and its count.
    probing = _DAILY_BREAKER.fails >= _DAILY_BREAKER.fails_to_skip
    try:
        start_str = start.replace("-", "")
        end_str = datetime.now().strftime("%Y%m%d")
        url = f"https://api.finance.naver.com/siseJson.naver?symbol={ticker}&requestType=1&startTime={start_str}&endTime={end_str}&timeframe=day"
        
        res = None
        for attempt in range(3):
            try:
                res = _NAVER_SESSION.get(url, timeout=8)
                res.raise_for_status()
                break
            except requests.RequestException as e:
                if attempt == 2:
                    raise e
                time.sleep(1)
                if not probing and _DAILY_BREAKER.aside():
                    # Other calls put the feed aside meanwhile: no more retries, and no
                    # failure of its own to count (the pause is already running).
                    return pl.DataFrame()

        text = res.text.replace('\n', '').replace('\t', '').replace(' ', '').replace("'", '"')

        try:
            data = json.loads(text.strip())
        except json.JSONDecodeError:
            logger.debug("json.loads failed for Naver history response, retrying with ast.literal_eval")
            data = ast.literal_eval(text.strip())

        if len(data) > 1:
            # Row tuples with a fixed schema, not a dict a row: the same frame for less
            # work (1,200 codes a full refresh; code review/gemini.md 2026-12-12 P2).
            rows = []
            for row in data[1:]:
                try:
                    ymd = int(row[0])
                    rows.append((_date(ymd // 10000, (ymd % 10000) // 100, ymd % 100),
                                 float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))
                except (ValueError, TypeError, IndexError):
                    logger.debug("Skipping malformed Naver OHLCV row %r", row, exc_info=True)
            if rows:
                df = pl.DataFrame(rows, schema=_DAILY_BAR_SCHEMA, orient="row")
                _DAILY_BREAKER.ok()
                return df.unique(subset=["Date"], keep="last").sort("Date")
    except (*PAYLOAD_ERRORS, SyntaxError) as e:
        # PAYLOAD_ERRORS for the fetch/rows, SyntaxError from ast.literal_eval on a garbled body.
        logger.debug("_fast_kr_history failed for ticker=%s: %s", ticker, e)
        _DAILY_BREAKER.failed(f"{ticker}: {e}")
        return pl.DataFrame()
    _DAILY_BREAKER.ok()
    return pl.DataFrame()


# Naver's overMarketPriceInfo.tradingSessionType values in which the NXT price is the
# newest one (docs/ui.md 8.97): NXT's pre-market (08:00-08:50) and after-market
# (15:30-20:00). In the regular session the KRX price is used.
_NXT_SESSIONS = ("PRE_MARKET", "AFTER_MARKET")


class NaverQuote(NamedTuple):
    """One stock's polling quote. `price`: what a live display shows (NXT's in
    its pre- / after-market when asked for, else KRX's). `krx_price`: the KRX
    price (closePrice), which KRX-based figures keep using while `price` is
    NXT's -- the MA divergences, the book value behind the index PBR (docs/ui.md
    8.97). `traded_on`: the day `price` was traded (localTradedAt), None when
    the reply does not say; it tells a new session from the last daily bar's
    without comparing prices (indicators._current_session_index)."""
    price: float
    krx_price: float | None
    traded_on: _date | None


def _naver_price(value) -> float | None:
    """A Naver price string ("186,900") as a float; None when it is unreadable,
    not finite or not positive."""
    try:
        price = float(str(value).replace(",", ""))
    except ValueError:
        return None
    return price if math.isfinite(price) and price > 0 else None


def _naver_traded_on(source: dict) -> _date | None:
    """The day of a quote's localTradedAt ("2026-12-07T16:42:13.857+09:00")."""
    try:
        return _date.fromisoformat(str(source.get("localTradedAt") or "")[:10])
    except ValueError:
        return None


def _naver_quote(item: dict, nxt: bool) -> NaverQuote | None:
    """The quote of one polling item: closePrice (KRX), or with `nxt` the NXT
    price (overMarketPriceInfo.overPrice) while NXT's pre- / after-market
    is the newest trading. A stock not traded on NXT has no overMarketPriceInfo.
    Only a finite positive price is taken: "-", "0", "NaN" or a negative
    number as the NXT price (no NXT trade yet, a broken field) leaves the same
    reply's KRX price, instead of dropping the stock or showing 0 (code
    review/codex.md 2026-12-07 P1 1); as the KRX price it leaves NXT's alone
    (krx_price None). None when neither is usable: the row keeps its price
    (docs/ui.md 8.136)."""
    krx = _naver_price(item.get("closePrice"))
    over = item.get("overMarketPriceInfo") if nxt else None
    if isinstance(over, dict) and over.get("tradingSessionType") in _NXT_SESSIONS:
        nxt_price = _naver_price(over.get("overPrice"))
        if nxt_price is not None:
            return NaverQuote(nxt_price, krx, _naver_traded_on(over))
    if krx is None:
        return None
    return NaverQuote(krx, krx, _naver_traded_on(item))


def fetch_naver_realtime_quotes(tickers: list, nxt: bool = False, failed: list | None = None) -> dict:
    """Batch-fetch real-time quotes for Korean stocks using Naver mobile polling API:
    {code: NaverQuote}. `nxt=True` (the live displays of Trading Universe and
    Trading History, docs/ui.md 8.97) takes the NXT price in NXT's pre- /
    after-market as the quote's `price`; `krx_price` is the KRX price either way.

    A failed request (network error, a non-200 status, an unreadable reply) is
    told apart from an answer that has no quote for the codes (a suspended or
    delisted one): when no chunk answers, the first failure is raised (a
    PAYLOAD_ERRORS member), so data.quotes counts it against Naver; a chunk that
    answers with nothing returns {} (code review/gemini.md 2026-12-08 P1). An
    item without its code is skipped. `failed`, when given, receives the codes of
    the chunks whose request failed while others answered, so data.quotes can
    ask the next provider for them (code review 2026-12-12 P2)."""
    if not tickers:
        return {}
    chunk_size = 50
    chunks = [tickers[i:i + chunk_size] for i in range(0, len(tickers), chunk_size)]

    def _fetch_chunk(chunk) -> tuple[dict, Exception | None]:
        chunk_result = {}
        codes_str = ",".join(chunk)
        url = f"https://polling.finance.naver.com/api/realtime/domestic/stock/{codes_str}"
        try:
            r = _NAVER_SESSION.get(url, timeout=5)
            r.raise_for_status()
            data = r.json()
            for item in data.get('datas') or []:
                code = str(item.get('itemCode') or '').strip()
                if not code:
                    continue
                quote = _naver_quote(item, nxt)
                if quote is not None:
                    chunk_result[code] = quote
        except PAYLOAD_ERRORS as e:
            logger.debug("Naver realtime prices fetch error", exc_info=True)
            return chunk_result, e
        return chunk_result, None

    results, errors, answered, lost = {}, [], 0, []
    with ThreadPoolExecutor(max_workers=min(len(chunks) or 1, 8)) as exe:
        for chunk, (chunk_result, error) in zip(chunks, exe.map(_fetch_chunk, chunks)):
            results.update(chunk_result)
            if error is None:
                answered += 1
            else:
                errors.append(error)
                lost.extend(c for c in chunk if c not in chunk_result)
    if errors and not answered and not results:
        raise errors[0]
    if errors:
        # The first failure's reason (docs/ui.md 8.165): it was only at DEBUG, so a
        # failed chunk in app.log could not be told from a dropped connection or a 5xx.
        first = errors[0]
        reason = f"{type(first).__name__}: {str(first)[:160]}" if str(first) else type(first).__name__
        logger.info("Naver realtime prices: %d of %d chunks failed (first: %s)", len(errors), len(chunks), reason)
        if failed is not None:
            failed.extend(lost)
    return results


def fetch_naver_realtime_index_prices(symbols=("KOSPI", "KOSDAQ")) -> dict:
    """Batch-fetch real-time prices for Korean indices using Naver mobile polling API.

    Returns a dict mapping symbol aliases (e.g. 'KOSPI', '^KS11', 'KS11', 'KOSDAQ', '^KQ11', 'KQ11')
    to current index prices. Raises the first failure (a PAYLOAD_ERRORS member)
    when no index was read and a request failed, as fetch_naver_realtime_quotes;
    a level that is not a positive number counts as a failed request.
    """
    if not symbols:
        return {}
    query_codes = {name for name in map(kr_index_name, symbols) if name}

    results, errors = {}, []
    for code in query_codes:
        url = f"https://polling.finance.naver.com/api/realtime/domestic/index/{code}"
        try:
            r = _NAVER_SESSION.get(url, timeout=5)
            r.raise_for_status()
            data = r.json()
            for item in data.get("datas") or []:
                item_code = str(item.get("itemCode") or "").strip().upper()
                raw_val = item.get("closePriceRaw")
                if item_code and raw_val is not None:
                    val = _naver_price(raw_val)
                    if val is None:
                        raise ValueError(f"unusable {item_code} level {raw_val!r}")
                    results[item_code] = val
                    for alias in KR_INDEX_ALIASES.get(item_code, ()):
                        results[alias] = val
        except PAYLOAD_ERRORS as e:
            logger.debug("Failed to fetch Naver realtime index price for %s", code, exc_info=True)
            errors.append(e)
    if errors and not results:
        raise errors[0]
    return results


_NAVER_NUMBER = re.compile(r'-?[\d,]*\.?\d+')
# totalInfos entry -> our field. Matched on the stable `code` first; the Korean
# `key` labels are the fallback for an entry without one.
_NAVER_PER_FIELDS = {"per": "tper", "cnsPer": "fper", "eps": "eps", "cnsEps": "feps", "bps": "bps"}
_NAVER_PER_KEYS = {"PER": "tper", "추정PER": "fper", "EPS": "eps", "추정EPS": "feps", "BPS": "bps"}


def _naver_signed_number(val) -> float | None:
    """Signed number from a Naver display value ("-9.82배", "-1,469원", "5.76배");
    None for "N/A", "-" or no digits. The sign is kept: a loss-making company's
    PER/EPS is negative."""
    if not val or not isinstance(val, str):
        return None
    m = _NAVER_NUMBER.search(val)
    if not m:
        return None
    try:
        return float(m.group().replace(',', ''))
    except ValueError:
        return None


def _fetch_naver_per_single(code: str) -> tuple:
    """Fetch PER, EPS and BPS for a single stock via the Naver mobile integration API.

    Returns (code, {"tper", "fper", "eps", "feps", "bps"}), each None when missing:
    trailing PER, consensus (추정) PER, trailing EPS, consensus EPS and the latest
    book value per share (KRW; tPBR = price / bps, data.cache.pbr_from_bps). Naver's
    PER is the live price over that EPS (trailing: the latest four quarters);
    it reads "N/A" when the trailing EPS is negative, so tper is None there and
    callers fill it from the EPS (data.cache.per_from_eps). Signs are kept.
    The consensus BPS is not on this page: fetch_naver_annual_consensus_batch.
    """
    return code, _per_answer(code)[0]


def _per_answer(code: str) -> tuple:
    """(values, answered): _fetch_naver_per_single's values and whether Naver
    answered (status 200 and a parsed reply), which is what fetch_naver_per_batch
    may keep for _PER_CACHE_TTL; a failed request is never kept."""
    out = {"tper": None, "fper": None, "eps": None, "feps": None, "bps": None}
    try:
        url = f"https://m.stock.naver.com/api/stock/{code}/integration"
        r = _NAVER_SESSION.get(url, timeout=5)
        if r.status_code != 200:
            return out, False
        data = r.json()
        for item in data.get('totalInfos', []):
            field = _NAVER_PER_FIELDS.get(item.get('code')) or _NAVER_PER_KEYS.get(item.get('key', ''))
            if field is None:
                continue
            num = _naver_signed_number(item.get('value'))
            if num is not None:
                out[field] = round(num, 1) if field in ("tper", "fper") else num
    except PAYLOAD_ERRORS:
        logger.debug("_fetch_naver_per_single failed for code=%s", code, exc_info=True)
        return {k: None for k in out}, False
    return out, True


# PER / EPS / BPS replies kept for 30 minutes (docs/ui.md 8.149, user decision
# 2026-12-12): the shown PER is the live price over the EPS (market._kr_per_fields,
# cache.refresh_row_per), so only the EPS and book values -- which move with a
# filing, not with the price -- can be up to 30 minutes old. code -> (monotonic, values).
_PER_CACHE_TTL = 30 * 60
_PER_CACHE: dict = {}
_PER_LOCK = threading.Lock()


def _per_cached(code: str) -> tuple:
    now = time.monotonic()
    with _PER_LOCK:
        hit = _PER_CACHE.get(code)
    if hit is not None and now - hit[0] < _PER_CACHE_TTL:
        return code, dict(hit[1])
    vals, answered = _per_answer(code)
    if answered:
        with _PER_LOCK:
            _PER_CACHE[code] = (now, dict(vals))
    return code, vals


def fetch_naver_per_batch(codes: list, max_workers: int = 30) -> dict:
    """Concurrently fetch PER and EPS for a list of Korean stock codes:
    {code: {"tper", "fper", "eps", "feps"}} (see _fetch_naver_per_single).
    A code answered within _PER_CACHE_TTL is not asked again (docs/ui.md 8.149)."""
    result = {}
    if not codes:
        return result
    with ThreadPoolExecutor(max_workers=max_workers) as exe:
        futures = {exe.submit(_per_cached, c): c for c in codes}
        for fut in as_completed(futures):
            try:
                code, vals = fut.result()
                result[code] = vals
            except Exception:
                # boundary: one future must not lose the whole batch; the worker catches fetch errors itself, so only bugs land here.
                logger.warning("Naver PER fetch failed for %s", futures[fut], exc_info=True)
    return result


# Book values per share for tPBR / fPBR (2026-11-30). A book value moves once a
# quarter (the consensus one a few times a month), so each answer is kept for the
# day: only the first full refresh of a day pays for these calls. Key -> (date, bps);
# only definite answers are kept (a reply, or "no such value"), not network failures.
_BOOK_DAY_CACHE: dict = {}
_BOOK_LOCK = threading.Lock()
# Yahoo symbol -> Naver reuters code ("AAPL" -> "AAPL.O"), found once per process.
_NAVER_US_CODES: dict = {}
_NO_ANSWER = object()   # a fetch that failed: not cached, the next refresh asks again


def _book_cached(key, fetch):
    today = _date.today()
    with _BOOK_LOCK:
        hit = _BOOK_DAY_CACHE.get(key)
    if hit is not None and hit[0] == today:
        return hit[1]
    value = fetch()
    if value is _NO_ANSWER:
        return None
    with _BOOK_LOCK:
        _BOOK_DAY_CACHE[key] = (today, value)
    return value


def _fetch_annual_consensus_uncached(code: str):
    """{"period": "2026.12", "eps", "bps"}: the first estimate column of Naver's annual
    table (KRW, a missing figure None), the same fiscal year as integration's 추정EPS;
    {} when no analyst covers the stock (no consensus column), _NO_ANSWER on a failed
    request. Its EPS is there for many stocks whose 추정EPS reads "N/A", and is the same
    figure wherever both are given (2026-12-10: 303 of 303; docs/ui.md 8.132)."""
    try:
        r = _NAVER_SESSION.get(f"https://m.stock.naver.com/api/stock/{code}/finance/annual", timeout=5)
        if r.status_code != 200:
            return _NO_ANSWER
        info = (r.json() or {}).get("financeInfo") or {}
        column = next((t for t in info.get("trTitleList", []) if t.get("isConsensus") == "Y"), None)
        if column is None:
            return {}
        values = {row.get("title"): ((row.get("columns") or {}).get(column.get("key")) or {}).get("value")
                  for row in info.get("rowList", [])}
        return {"period": str(column.get("title") or column.get("key") or "").rstrip("."),
                "eps": _naver_signed_number(values.get("EPS")), "bps": _naver_signed_number(values.get("BPS"))}
    except PAYLOAD_ERRORS:
        logger.debug("Naver annual consensus fetch failed for code=%s", code, exc_info=True)
        return _NO_ANSWER


def fetch_naver_annual_consensus_batch(codes: list, max_workers: int = 16) -> dict:
    """{code: {"period", "eps", "bps"}} of Korean stock codes' first estimate year, {}
    for a stock without one: the BPS for fPBR, the EPS where 추정EPS is missing."""
    if not codes:
        return {}
    def one(code):
        return _book_cached(("kr_annual", code), lambda: _fetch_annual_consensus_uncached(code)) or {}
    with ThreadPoolExecutor(max_workers=max_workers) as exe:
        return dict(zip(codes, exe.map(one, codes)))


def _naver_us_code_candidates(symbol: str, nasdaq_first: bool) -> list:
    """Naver reuters codes to try for a Yahoo symbol: NASDAQ names end in ".O", most
    NYSE names have no suffix, the rest ".K" (DELL.K); a share class is a lower-case
    suffix ("BRK.B" / "BRK-B" -> "BRKb")."""
    s = symbol.strip().upper().replace("-", ".")
    if "." in s:
        head, cls = s.split(".", 1)
        s = head + cls.lower()
    return [f"{s}.O", s, f"{s}.K"] if nasdaq_first else [s, f"{s}.O", f"{s}.K"]


def _fetch_us_bps_uncached(symbol: str, nasdaq_first: bool):
    """A US stock's book value per share in its quote currency (USD), as Naver's
    close / Naver's PBR. Naver's own BPS is in the filer's currency (TSM: TWD per
    ordinary share), and Yahoo's priceToBook divides the ADR price by that
    (TSM 67.9x, ASML 1138x on 2026-11-30, Naver 8.6x / 22.4x), so only the ratio
    is taken from Naver. None for no PBR ("N/A": BRK.B), _NO_ANSWER on a failure."""
    known = _NAVER_US_CODES.get(symbol)
    for code in [known] if known else _naver_us_code_candidates(symbol, nasdaq_first):
        try:
            r = _NAVER_SESSION.get(f"https://api.stock.naver.com/stock/{code}/basic", timeout=5)
            if r.status_code in (404, 409):
                continue          # no such code, try the next suffix
            if r.status_code != 200:
                return _NO_ANSWER     # 429 / 5xx says nothing about the stock: not kept for the day
            data = r.json() or {}
            _NAVER_US_CODES[symbol] = code
            pbr = next((_naver_signed_number(i.get("value")) for i in data.get("stockItemTotalInfos", [])
                        if i.get("code") == "pbr"), None)
            close = _naver_signed_number(str(data.get("closePriceRaw") or data.get("closePrice") or ""))
            if not pbr or not close or close <= 0:
                return None
            return close / pbr
        except PAYLOAD_ERRORS:
            logger.debug("Naver US book fetch failed for %s (%s)", symbol, code, exc_info=True)
            return _NO_ANSWER
    return None if not known else _NO_ANSWER


def fetch_naver_us_bps_batch(symbols: list, nasdaq_first: bool = True, max_workers: int = 16) -> dict:
    """{symbol: book value per share in USD or None} for US symbols (tPBR = price / it).
    `nasdaq_first`: try the ".O" code first (NASDAQ names) instead of the bare one."""
    if not symbols:
        return {}
    def one(sym):
        return _book_cached(("us_bps", sym), lambda: _fetch_us_bps_uncached(sym, nasdaq_first))
    with ThreadPoolExecutor(max_workers=max_workers) as exe:
        return dict(zip(symbols, exe.map(one, symbols)))


def _parse_marcap_krw(text: str) -> int:
    """Naver market-cap text -> KRW int. Naver formats it in 억 (100M KRW) units,
    optionally with a 조 (1T KRW) prefix: "12조3,456" or "3,456"."""
    if '조' in text:
        parts = text.split('조')
        jo = int(re.sub(r'[^\d]', '', parts[0]) or 0)
        eok = int(re.sub(r'[^\d]', '', parts[1]) or 0) if len(parts) > 1 else 0
        total_eok = jo * 10000 + eok
    else:
        cleaned = re.sub(r'[^\d]', '', text)
        total_eok = int(cleaned) if cleaned else 0
    return total_eok * 100_000_000


def _fetch_naver_info(code: str) -> tuple:
    """Fallback: fetch market cap and real name from Naver Finance item integration API or page."""
    # First attempt: mobile integration API (clean JSON, reliable)
    try:
        url_api = f"https://m.stock.naver.com/api/stock/{code}/integration"
        r = _NAVER_SESSION.get(url_api, timeout=5)
        if r.status_code == 200:
            data = r.json()
            name = data.get("stockName", "").strip()
            marcap = 0
            for item in data.get("totalInfos", []):
                if item.get("code") == "marketValue" or item.get("key") == "시총":
                    marcap = _parse_marcap_krw(item.get("value", ""))
                    break
            if name or marcap > 0:
                return name, marcap
    except PAYLOAD_ERRORS:
        logger.debug("Naver integration info fetch failed for code=%s", code, exc_info=True)

    # Second attempt: mobile basic API
    try:
        url_basic = f"https://m.stock.naver.com/api/stock/{code}/basic"
        r = _NAVER_SESSION.get(url_basic, timeout=5)
        if r.status_code == 200:
            data = r.json()
            name = data.get("stockName", "").strip()
            if name:
                return name, 0
    except PAYLOAD_ERRORS:
        logger.debug("Naver basic info fetch failed for code=%s", code, exc_info=True)

    # Third attempt: HTML scraping fallback
    try:
        url = f"https://finance.naver.com/item/main.naver?code={code}"
        r = _NAVER_SESSION.get(url, timeout=5)
        name = ""
        n_match = re.search(r'<title>(.*?)[\s]*:', r.text)
        if n_match:
            name = n_match.group(1).strip()
        m = re.search(r'id=\"_market_sum\">([\s\n\t]*)(.*?)[\s\n\t]*</em>', r.text, re.DOTALL)
        marcap = 0
        if m:
            txt = m.group(2).replace(',', '').replace('\n', '').replace('\t', '').strip()
            marcap = _parse_marcap_krw(txt)
        return name, marcap
    except (requests.RequestException, ValueError):
        logger.debug("Naver info fetch failed for code=%s", code, exc_info=True)
    return "", 0


def _listing_marcap(item: dict) -> int:
    """KRW market cap of one marketValue item: marketValueRaw (exact KRW), else
    marketValue (100M KRW units), else 0. A malformed value costs that one row its
    market cap instead of dropping the whole 100-row page (review_agy.md M5)."""
    raw_marcap = item.get("marketValueRaw")
    if raw_marcap not in (None, ""):
        try:
            return int(float(str(raw_marcap).replace(",", "")))
        except (TypeError, ValueError):
            logger.debug("Naver listing: bad marketValueRaw %r for %s", raw_marcap, item.get("itemCode"))
    cleaned = re.sub(r'[^\d]', '', str(item.get("marketValue") or "0").replace(",", ""))
    return int(cleaned) * 100_000_000 if cleaned else 0


class IncompleteListing(ValueError):
    """Some pages of a market's listing could not be read, others could."""


_LISTING_PAGE_SIZE = 100
_LISTING_TRIES = 3          # per page, a second apart


def _listing_page(market: str, pg: int) -> list:
    """One page of the marketValue listing; raises a PAYLOAD_ERRORS member when
    it was not read, so a failed page is told apart from one past the end."""
    url = f"https://m.stock.naver.com/api/stocks/marketValue/{market}?page={pg}&pageSize={_LISTING_PAGE_SIZE}"
    r = _NAVER_SESSION.get(url, timeout=8)
    if r.status_code != 200:
        raise requests.HTTPError(f"status {r.status_code}")
    data = r.json()
    stocks = data["stocks"]
    if not stocks and int(data.get("totalCount") or 0) > (pg - 1) * _LISTING_PAGE_SIZE:
        raise ValueError(f"empty page {pg} of {data['totalCount']} stocks")
    rows = []
    for s in stocks:
        # zfill only after the emptiness test: "".zfill(6) is "000000" (M5).
        code = str(s.get("itemCode") or "").strip()
        name = str(s.get("stockName") or "").strip()
        if not code or not name:
            continue
        rows.append({"Code": code.zfill(6), "Name": name, "Marcap": _listing_marcap(s)})
    return rows


def _fetch_kr_listing_naver(market, top_n):
    """Primary KR market-listing source: fetch top stocks sorted by market cap
    via Naver Mobile JSON API. Returns list of dicts: [{'Code', 'Name', 'Marcap'}],
    one per code (a stock that changes rank between two requests is on both
    pages). A page that fails is asked again. [] when no page was read; raises
    IncompleteListing when only some were: the 100 stocks of one failed page
    used to vanish from the Universe as if delisted (docs/ui.md 8.136)."""
    needed_pages = (top_n + _LISTING_PAGE_SIZE - 1) // _LISTING_PAGE_SIZE

    def _fetch_page(pg) -> list | None:
        for attempt in range(1, _LISTING_TRIES + 1):
            try:
                return _listing_page(market, pg)
            except PAYLOAD_ERRORS as e:
                logger.warning("Naver listing: %s page %d failed (%d of %d): %s",
                               market, pg, attempt, _LISTING_TRIES, e)
                if attempt < _LISTING_TRIES:
                    time.sleep(1)
        return None

    with ThreadPoolExecutor(max_workers=min(needed_pages, 5)) as exe:
        pages = list(exe.map(_fetch_page, range(1, needed_pages + 1)))
    failed = [i for i, rows in enumerate(pages, 1) if rows is None]
    if len(failed) == len(pages):
        return []
    if failed:
        raise IncompleteListing(f"{market} listing: pages {failed} of {needed_pages} not read")
    by_code: dict = {}
    for row in (r for rows in pages for r in rows):
        by_code.setdefault(row["Code"], row)
    return list(by_code.values())[:top_n]


def _kr3y_rows(items) -> dict:
    """{Timestamp: close} of Naver market-index price items. An item without
    a date (pd.Timestamp("") is NaT, not an error) or a finite close is
    skipped: a NaT sorts last and broke _pdf_is_stale's date comparison."""
    out = {}
    for item in items or []:
        day = str(item.get("localTradedAt") or "")[:10]
        close = item.get("closePrice")
        try:
            ts, value = pd.Timestamp(day), float(str(close).replace(",", ""))
        except (TypeError, ValueError):
            continue
        if pd.isna(ts) or not math.isfinite(value):
            continue
        out[ts] = value
    return out


def _kr3y_detail_row(detail: dict, rows: dict) -> tuple | None:
    """(Timestamp, close) of Naver's productDetail, placed on the day it really
    traded. Outside the session Naver stamps the last close with the time it is
    asked: on Saturday 2026-12-12 Friday's 3.557 came as "2026-12-12T11:58",
    and the series got a Saturday row equal to Friday's -- the change table's
    1d read 0 bp instead of -6.9 (docs/ui.md 8.152). Such a quote is the last
    daily row's again: the same close, its `fluctuations` that row's change
    (or, without one to compare, a weekend day). `rows` is {Timestamp: close}
    of the daily pages; None when the detail has no usable figure."""
    parsed = _kr3y_rows([detail])
    if not parsed:
        return None
    day, value = next(iter(parsed.items()))
    earlier = sorted(d for d in rows if d < day)
    if not earlier or abs(rows[earlier[-1]] - value) > 1e-9:
        return day, value
    last = earlier[-1]
    try:
        fluct = float(str(detail.get("fluctuations")).replace(",", ""))
    except (TypeError, ValueError):
        fluct = math.nan
    if len(earlier) >= 2 and math.isfinite(fluct):
        same_change = abs((rows[last] - rows[earlier[-2]]) - fluct) < 5e-4
        return (last, value) if same_change else (day, value)
    return (last, value) if day.weekday() >= 5 else (day, value)


def _kr3y_detail() -> dict:
    """Naver's productDetail of the KR 3Y yield: the live quote in the session
    (``delayTime`` 0), the last close outside it."""
    res = _NAVER_SESSION.get(f"{_KR3Y_BASE}/productDetail", timeout=5,
                             params={"category": "bond", "reutersCode": _KR3Y_CODE})
    res.raise_for_status()
    return res.json().get("result") or {}


def get_kr3y_quote() -> tuple[float, _date] | None:
    """The KR 3Y yield now (percent) and the day it traded, for the 60 s
    refresh (docs/ui.md 8.123); None when Naver gave nothing usable. The
    day-cached series' row of that day, when it has one, takes the quote too,
    so the change table and the MA chart read the same figure. No row is
    added: a series without that day must stay stale for _get_kr3y_df, which
    then reads the daily pages again (a failed or missed day is filled in)."""
    try:
        detail = _kr3y_detail()
    except PAYLOAD_ERRORS as e:
        logger.info("KR3Y quote failed: %s", e)
        return None
    with _KR3Y_LOCK:
        cached = _KR3Y_CACHE["df"]
        daily = {} if cached is None or cached.empty else dict(cached["Close"].items())
    # A close restamped with the time asked is the day it traded (_kr3y_detail_row).
    try:
        found = _kr3y_detail_row(detail, daily)
    except PAYLOAD_ERRORS as e:            # a reply of the wrong shape (review fable 2026-12-13)
        logger.info("KR3Y quote unreadable: %s", e)
        return None
    if found is None:
        return None
    day, value = found
    with _KR3Y_LOCK:
        cached = _KR3Y_CACHE["df"]
        if cached is not None and not cached.empty and cached.index[-1] == day:
            hist = cached.copy()
            hist.iloc[-1, hist.columns.get_loc("Close")] = value
            _KR3Y_CACHE["df"] = hist
    return value, day.date()


def _get_kr3y_df():
    """The KR 3-year treasury yield, daily (percent), as a pandas frame indexed
    by Date with a Close column; cached for the day (_pdf_is_stale), the last
    good series kept when Naver fails. A stale series is asked for again at most
    every _KR3Y_REFETCH_TTL (code review 2026-12-12 P2: on a weekday without a
    row -- a KRX holiday, before the first quote, Naver down -- every call read
    all seven pages again), as _get_jp10y_df does."""
    with _KR3Y_LOCK:
        cached = _KR3Y_CACHE["df"]
        if cached is not None and not _pdf_is_stale(cached):
            return cached
        # (frame, time) of the last try; it counts only for that same frame object.
        tried = _KR3Y_CACHE.get("tried")
        if (cached is not None and tried is not None and tried[0] is cached
                and datetime.now() - tried[1] < _KR3Y_REFETCH_TTL):
            return cached
        if cached is not None:
            _KR3Y_CACHE["tried"] = (cached, datetime.now())
        try:
            def fetch_page(page):
                res = _NAVER_SESSION.get(f"{_KR3Y_BASE}/prices", timeout=5, params={
                    "category": "bond", "reutersCode": _KR3Y_CODE, "page": page, "pageSize": _KR3Y_PAGE})
                res.raise_for_status()
                return res.json().get("result") or []

            with ThreadPoolExecutor(max_workers=_KR3Y_PAGES) as exe:
                pages = list(exe.map(fetch_page, range(1, _KR3Y_PAGES + 1)))
            rows = _kr3y_rows([item for page in pages for item in page])
            try:
                # Today's, in the session; outside it the last close again, on its own day.
                found = _kr3y_detail_row(_kr3y_detail(), rows)
                if found is not None:
                    rows[found[0]] = found[1]
            except PAYLOAD_ERRORS as e:
                logger.info("KR3Y latest quote failed, daily closes only: %s", e)
            if not rows:
                logger.warning("KR3Y: Naver gave no rows, keeping cached series")
                return cached
            hist = pd.DataFrame({"Close": rows}).rename_axis("Date").sort_index()
            _KR3Y_CACHE["df"] = hist
            _KR3Y_CACHE["tried"] = (hist, datetime.now())
            return hist
        except PAYLOAD_ERRORS as e:
            logger.warning("KR3Y fetch failed, keeping cached series: %s", e)
            return cached


def _fetch_index_investor_trend(market: str, days: int = 60) -> list:
    """Fetch daily investor trend for KOSPI / KOSDAQ indices using Naver Mobile API."""
    url_price = f"https://m.stock.naver.com/api/index/{market}/price?pageSize={days}&page=1"
    try:
        res = _NAVER_SESSION.get(url_price, timeout=5)
        res.raise_for_status()
        price_data = res.json()
    except PAYLOAD_ERRORS:
        logger.error("Error fetching %s investor trend dates", market, exc_info=True)
        return []

    results = []

    def _fetch_day(item):
        date_str = item.get("localTradedAt", "")
        if not date_str:
            return None
        bizdate = date_str.replace("-", "")
        url_trend = f"https://m.stock.naver.com/api/index/{market}/trend?bizdate={bizdate}"
        try:
            # Inside the try: one day with an odd closePrice is skipped, not the whole list (M5).
            close_price = int(float(str(item.get("closePrice") or "0").replace(",", "")))
            r = _NAVER_SESSION.get(url_trend, timeout=5)
            r.raise_for_status()
            t_data = r.json()

            def _parse_val(val_str):
                if not val_str:
                    return 0
                return int(str(val_str).replace(',', '').replace('+', ''))

            foreign = _parse_val(t_data.get("foreignValue", "0"))
            inst = _parse_val(t_data.get("institutionalValue", "0"))
            retail = _parse_val(t_data.get("personalValue", "0"))

            return {
                "Date": date_str.replace("-", "."),
                "Close": close_price,
                "Foreigner": foreign,
                "Institution": inst,
                "Retail": retail,
            }
        except PAYLOAD_ERRORS:
            logger.debug("Investor trend day fetch failed for market=%s date=%s", market, date_str, exc_info=True)
            return None

    with ThreadPoolExecutor(max_workers=10) as exe:
        raw = list(exe.map(_fetch_day, price_data))
    results = [r for r in raw if r]
    results.sort(key=lambda x: x["Date"], reverse=True)
    return results


_TREND_PAGE_SIZE = 60   # the endpoint answers HTTP 400 above ~60-70 rows per request


def _to_int(text) -> int:
    """'+1,016,744' / '-5,943,474' / '' -> int (empty means 0)."""
    t = str(text or "").replace(",", "").replace("+", "").strip()
    return int(t) if t else 0


def _parse_trend_rows(items: list) -> list:
    """Map Naver mobile ``/api/stock/<code>/trend`` items (newest first) to flow rows.
    Rows without a trade (volume 0, e.g. suspended days) are dropped. Individuals are the
    API's own ``individualPureBuyQuant``; the institution figure is the aggregate
    ``organPureBuyQuant`` (no investment-trust / private-equity split)."""
    rows = []
    for it in items or []:
        try:
            biz = str(it["bizdate"])
            if _to_int(it.get("accumulatedTradingVolume")) == 0:
                continue
            rows.append({
                "Date": f"{biz[:4]}.{biz[4:6]}.{biz[6:8]}",
                "Close": _to_int(it.get("closePrice")),
                "Foreigner": _to_int(it.get("foreignerPureBuyQuant")),
                "Institution": _to_int(it.get("organPureBuyQuant")),
                "Retail": _to_int(it.get("individualPureBuyQuant")),
                "InvestmentTrust": 0,
                "PrivateEquity": 0,
            })
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def _fetch_investor_trend_naver(ticker: str, days: int = 60) -> list:
    """Daily net purchases (shares) per investor group for one stock, newest first, up to
    `days` rows. Source: Naver mobile ``/api/stock/<code>/trend``. The legacy frgn.naver
    page became a script-rendered page without tables (confirmed 2026-10-14), so the old
    table scrape returned nothing. Paging is by ``bizdate`` (rows strictly before that
    date); the plain ``page`` parameter is ignored by the server. A page that fails ends
    the walk with the rows collected so far; `fetch_investor_trend_paged` also says
    whether that happened."""
    return fetch_investor_trend_paged(ticker, days)[0]


def fetch_investor_trend_paged(ticker: str, days: int = 60) -> tuple:
    """`_fetch_investor_trend_naver` plus a completeness flag: (rows, complete), where
    complete is False when a page request failed before `days` rows or the end of the
    series were reached, so the rows are only the newest part of what was asked for.
    data/flows.py records full coverage only for a complete walk (review_agy.md H1)."""
    if isinstance(ticker, int):
        ticker = f"{ticker:06d}"
    elif isinstance(ticker, str) and ticker.isdigit():
        ticker = ticker.zfill(6)

    url = f"https://m.stock.naver.com/api/stock/{ticker}/trend"
    rows: list = []
    bizdate = None
    complete = True
    while len(rows) < days:
        params = {"pageSize": _TREND_PAGE_SIZE}
        if bizdate:
            params["bizdate"] = bizdate
        try:
            res = _NAVER_SESSION.get(url, params=params, timeout=8)
            res.raise_for_status()
            items = res.json()
            if not items:
                break
            rows.extend(_parse_trend_rows(items))
            oldest = str(items[-1].get("bizdate") or "")
        except PAYLOAD_ERRORS:
            logger.warning("[_fetch_investor_trend_naver] Error for ticker=%s bizdate=%s", ticker, bizdate, exc_info=True)
            complete = False
            break
        if len(oldest) != 8 or oldest == bizdate or len(items) < _TREND_PAGE_SIZE:
            break
        bizdate = oldest
    return rows[:days], complete


# Naver's daily USD/KRW quotes: the 매매기준율 (base rate) Hana Bank posts, the
# figure the "closePrice" field carries next to the cash/remittance rates.
_NAVER_FX_URL = "https://m.stock.naver.com/front-api/marketIndex/prices"
NAVER_FX_PAGE_SIZE = 60     # the endpoint refuses more


def fetch_naver_usd_krw_base_page(page: int) -> dict[str, float]:
    """{YYYY-MM-DD: base rate} of one page of Naver's daily USD/KRW quotes,
    newest first (page 1 holds today's latest notice); empty past the
    oldest page. Raises PAYLOAD_ERRORS on a failed or odd reply."""
    res = _NAVER_SESSION.get(_NAVER_FX_URL, params={"category": "exchange", "reutersCode": "FX_USDKRW",
                                                    "page": page, "pageSize": NAVER_FX_PAGE_SIZE}, timeout=8)
    res.raise_for_status()
    rows = res.json().get("result") or []
    if not isinstance(rows, list):
        raise ValueError(f"unexpected USD/KRW reply: {str(rows)[:120]}")
    out = {}
    for r in rows:
        day = str(r.get("localTradedAt") or "")[:10]
        rate = float(str(r.get("closePrice") or "0").replace(",", ""))
        if len(day) == 10 and rate > 0:
            out[day] = rate
    return out
