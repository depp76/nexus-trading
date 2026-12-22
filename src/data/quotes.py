"""data/quotes.py — live KR quotes through a provider chain (docs/ui.md 8.102).

The one entry point for "the price now" of a Korean stock or index: Trading
Universe, Trading History, Total Asset's today value and the Dashboard all ask
here, never a collector by name. Each feed has an ordered chain of providers --
Naver's polling API first, KIS (data.collectors.kis) when Naver fails -- so a
blocked or changed Naver API turns into KIS quotes and a status line instead
of "-" everywhere.

Rules (ProviderHealth):

* A call fails when the provider raises or answers a non-empty request with no
  quote at all. Some codes missing (a halted stock) is not a failure, so KIS
  is not asked every minute for a stock nobody trades.
* A call that fails goes on to the next provider in the same call.
* FAILS_TO_SKIP failures in a row put a provider aside for RETRY_AFTER_S; the
  chain skips it (and its timeout) until then, and the first call after that
  tries it again -- one success brings it back.
* provider_status() says which feeds are served by a fallback (the desktop's
  header dot until 2026-12-18; kept for the web).

Sits above the collectors and krx_calendar, below market.py; imports no Qt.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime
from typing import NamedTuple

from data.cache import KR_INDEX_ALIASES, PAYLOAD_ERRORS, kr_index_name
from data.collectors import kis, naver

logger = logging.getLogger(__name__)

FAILS_TO_SKIP = 3
RETRY_AFTER_S = 600


class Quote(NamedTuple):
    """One stock's quote, whoever sent it. `price`: what a live display shows
    (NXT's in its pre- / after-market when asked for, else KRX's).
    `krx_price`: the KRX price, which KRX-based figures keep using (the MA
    divergences, the index PBR's book value; docs/ui.md 8.97). `traded_on`:
    the day `price` was traded, None when the provider does not say (KIS).
    `source`: "naver" or "kis"."""
    price: float
    krx_price: float | None
    traded_on: date | None
    source: str


class ProviderHealth:
    """One provider of one feed: consecutive failures and, once put aside,
    the time it may be tried again."""

    def __init__(self):
        self.fails = 0
        self.retry_at = 0.0          # time.monotonic(); 0: in use
        self.down_since: datetime | None = None

    def usable(self, now: float) -> bool:
        """Whether to ask it. Once the pause is over the first caller claims the retry (the next
        pause starts now), so the others do not all wait on a provider that is still down
        (code review/gemini.md 2026-12-22 IMP-05; data.cache.FeedBreaker does the same)."""
        if self.fails < FAILS_TO_SKIP:
            return True
        if now < self.retry_at:
            return False
        self.retry_at = now + RETRY_AFTER_S
        return True

    def ok(self) -> None:
        self.fails, self.retry_at, self.down_since = 0, 0.0, None

    def failed(self, now: float) -> None:
        self.fails += 1
        if self.fails >= FAILS_TO_SKIP:
            self.retry_at = now + RETRY_AFTER_S
            self.down_since = self.down_since or datetime.now()


# feed -> its providers, in order. Providers are looked up by name at call
# time, so a test patches the collector function, not this table.
_FEEDS = {
    "stock": ("naver", "kis"),
    "index": ("naver", "kis"),
}
_LOCK = threading.Lock()
_HEALTH: dict[tuple[str, str], ProviderHealth] = {}
_SERVING: dict[str, tuple[str, datetime]] = {}     # feed -> (provider of the last answer, since)
# What one provider call may raise: a collector's own errors. A bug of ours
# (anything else) is not a provider failure and propagates.
_PROVIDER_ERRORS = (*PAYLOAD_ERRORS, *kis.KIS_ERRORS)


def _health(feed: str, provider: str) -> ProviderHealth:
    key = (feed, provider)
    if key not in _HEALTH:
        _HEALTH[key] = ProviderHealth()
    return _HEALTH[key]


def _chain(feed: str, calls: dict, wanted: int):
    """The first provider of `feed` (in _FEEDS order, skipping those put
    aside) whose call answers; ({}, None) when none does. `calls`: provider ->
    zero-argument function returning a dict; `wanted` the number of codes
    asked for (0 answers {} without calling anyone).

    A provider that raises counts as a failure; one that answers {} too, unless
    a single code was asked for: one stock without a quote (suspended,
    delisted, a mistyped code) says nothing of the provider, so it moves on to
    the next one without putting the first aside for the whole feed (code
    review/gemini.md 2026-12-08 P1).

    A provider put aside is skipped, but when every provider tried after it
    failed too it is tried once more before answering nothing: an empty answer
    while the first provider has recovered helps no one."""
    if not wanted:
        return {}, None
    # KIS switched off in this process (kis.disable_kis: a preview stand-in server; the
    # desktop from 2026-12-17 to its removal): not a provider, not a failure.
    providers = [p for p in _FEEDS[feed] if not (p == "kis" and kis.kis_disabled_reason())]
    skipped = []
    for i, name in enumerate(providers):
        with _LOCK:
            usable = _health(feed, name).usable(time.monotonic())
        if not usable and i < len(providers) - 1:
            skipped.append((i, name))
            continue
        answer = _call_provider(feed, i, name, calls, wanted)
        if answer is not None:
            return answer
    for i, name in skipped:
        answer = _call_provider(feed, i, name, calls, wanted)
        if answer is not None:
            return answer
    return {}, None


def _error_text(provider: str, e: BaseException) -> str:
    """One line for a provider's failure. kis_error_text words every network
    error as KIS's ("KIS connection failed"), so a Naver failure read as KIS's
    in app.log (docs/ui.md 8.164): only KIS's own errors go through it."""
    if provider == "kis":
        return kis.kis_error_text(e)
    return kis._without_query(f"{type(e).__name__}: {e}") if str(e) else type(e).__name__


def _call_provider(feed: str, i: int, name: str, calls: dict, wanted: int):
    """One provider's turn in _chain: (answer, name) when it answered, else None
    (its failure recorded, unless it was a single code it had no quote for)."""
    providers = _FEEDS[feed]
    now = time.monotonic()
    raised = False
    try:
        got = calls[name]()
    except _PROVIDER_ERRORS as e:
        logger.info("[quotes] %s %s failed: %s", feed, name, _error_text(name, e))
        got, raised = {}, True
    if not got and not raised and wanted == 1:
        return None
    with _LOCK:
        health = _health(feed, name)
        if got:
            health.ok()
            if _SERVING.get(feed, (None,))[0] != name:
                _SERVING[feed] = (name, datetime.now())
                if i:
                    logger.warning("[quotes] %s served by %s (%s failed)", feed, name, providers[0])
                else:
                    logger.info("[quotes] %s back on %s", feed, name)
            return got, name
        health.failed(now)
    return None


def _naver_stock(codes: list, nxt: bool, failed: list | None = None) -> dict:
    return {code: Quote(q.price, q.krx_price, q.traded_on, "naver")
            for code, q in naver.fetch_naver_realtime_quotes(codes, nxt=nxt, failed=failed).items()}


def _kis_stock(codes: list, nxt: bool) -> dict:
    if nxt:
        # KIS has no session field: NXT's price only outside the KRX session (8.97).
        from data.krx_calendar import is_krx_session_open
        nxt = not is_krx_session_open()
    return {code: Quote(price, krx, None, "kis") for code, (price, krx) in kis.fetch_kis_multi_quotes(codes, nxt).items()}


def get_kr_quotes(codes: list, nxt: bool = False) -> dict:
    """{code: Quote} for KR stock codes, from the first provider that answers.
    `nxt=True` (the live displays, docs/ui.md 8.97) takes NXT's price in its
    pre- / after-market. Codes without a quote are left out; {} when every
    provider failed."""
    codes = list(dict.fromkeys(c for c in codes or [] if c))
    lost: list = []
    got, source = _chain("stock", {"naver": lambda: _naver_stock(codes, nxt, lost),
                                   "kis": lambda: _kis_stock(codes, nxt)}, len(codes))
    if source == "naver" and lost:
        got = {**got, **_kis_rest(lost, nxt)}
    return got


def _kis_rest(codes: list, nxt: bool) -> dict:
    """KIS quotes for the codes of the Naver chunks that failed while others
    answered (code review 2026-12-12 P2: those stocks showed no price although
    KIS was there). Naver still counts as serving the feed, so neither
    provider's health changes; KIS is not asked while it is put aside, nor
    when it is switched off in this process (kis.disable_kis: a preview
    stand-in server; code review 2026-12-18)."""
    if kis.kis_disabled_reason():
        return {}
    with _LOCK:
        if not _health("stock", "kis").usable(time.monotonic()):
            return {}
    try:
        return _kis_stock(codes, nxt)
    except _PROVIDER_ERRORS as e:
        logger.info("[quotes] KIS for %d codes Naver missed failed: %s", len(codes), kis.kis_error_text(e))
        return {}


def get_kr_prices(codes: list, nxt: bool = False) -> dict:
    """{code: price} of get_kr_quotes."""
    return {code: q.price for code, q in get_kr_quotes(codes, nxt=nxt).items()}


def _index_names(symbols) -> list:
    return list(dict.fromkeys(name for name in map(kr_index_name, symbols or ()) if name))


def get_kr_index_prices(symbols=("KOSPI", "KOSDAQ")) -> dict:
    """{alias: level} of KOSPI / KOSDAQ now, every alias of an index asked for
    ("KOSPI", "^KS11", "KS11"; "KOSDAQ", "^KQ11", "KQ11"), from the first
    provider that answers; {} when none does."""
    names = _index_names(symbols)

    def naver_call():
        got = naver.fetch_naver_realtime_index_prices(names)
        return {n: got[n] for n in names if n in got}
    got, _ = _chain("index", {"naver": naver_call, "kis": lambda: kis.fetch_kis_index_prices(names)}, len(names))
    return {alias: level for name, level in got.items() for alias in KR_INDEX_ALIASES[name]}


def provider_status() -> list[tuple[str, str, str, datetime]]:
    """(feed, first provider, provider in use, since) of every feed served by
    a fallback now -- its last answer came from a provider after the first.
    Feeds are "stock" and "index"; the screen words them. Empty when every
    feed is on its first provider (or has not been asked yet)."""
    with _LOCK:
        return [(feed, _FEEDS[feed][0], name, since) for feed, (name, since) in sorted(_SERVING.items())
                if name != _FEEDS[feed][0]]


def reset() -> None:
    """Forget every provider's state (tests)."""
    with _LOCK:
        _HEALTH.clear()
        _SERVING.clear()
