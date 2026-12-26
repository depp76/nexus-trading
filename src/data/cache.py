"""data/cache.py — In-memory caching, sessions, and timing helpers."""
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from collections import OrderedDict
import json
import math
import os
import queue
import ssl
import threading
import time as _clock
import logging
import weakref
import polars as pl
import urllib3
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.connection import is_connection_dropped

import paths

logger = logging.getLogger(__name__)

# Korea's clock (no daylight saving). The server may run on a machine set to another
# zone (code review 2026-12-18): code that means the Korean day or time asks now_kst().
KST = timezone(timedelta(hours=9))


def now_kst(clock=None) -> datetime:
    """Now on the Korean clock as a naive datetime, so it compares with the naive
    stamps the data layer keeps (on a machine set to KST it is datetime.now()).
    `clock`: the caller's own `datetime` name (`now_kst(datetime)`), so a test
    that pins that module's datetime still pins this; default this module's.
    A pinned `now` that is naive is returned as it is."""
    now = (clock or datetime).now(KST)
    return now.replace(tzinfo=None) if getattr(now, "tzinfo", None) is not None else now


# ---------------------------------------------------------------------------
# JSON file caches under cache/ (and the root token/VKOSPI files): one reader
# and one writer instead of a copy per module (code review gemini.md #6,
# 2026-12-03). `log` is the caller's logger, so its messages keep their
# module's name; `what` names the cache in them.
# ---------------------------------------------------------------------------
def load_json_cache(path: str, parse=None, default=dict, *, log: logging.Logger, what: str,
                    level: int = logging.DEBUG):
    """`parse(raw)` of the JSON in `path` (the raw value without `parse`), or
    `default()` -- a factory, so each caller gets a fresh value -- when the
    file is missing (silently) or unreadable or of the wrong shape (logged at
    `level` with the traceback). `parse` turns a well-formed file into the
    caller's shape; the KeyError / TypeError / AttributeError / ValueError it
    raises on a file of another shape counts as unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return parse(raw) if parse is not None else raw
    except FileNotFoundError:
        return default()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        log.log(level, "%s cache unreadable, ignoring", what, exc_info=True)
        return default()


def save_json_cache(path: str, payload, *, log: logging.Logger, what: str, ensure_ascii: bool = True,
                    private: bool = False) -> bool:
    """Write `payload` to `path` atomically (a .tmp file then os.replace), the
    folder made first. A failure is logged as a warning, never raised: a cache
    that cannot be written only costs a refetch. True when written.

    `private` (the KIS access token): outside Windows the file is the user's alone
    (0600) from the moment it is created, whatever the umask, and a file left
    readable by others is replaced by one that is not (code review/codex.md
    2026-12-17 P0 4). Windows is unchanged."""
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = path + ".tmp"
        with _open_for_write(tmp, private and paths.POSIX_PRIVATE) as f:
            json.dump(payload, f, ensure_ascii=ensure_ascii)
        os.replace(tmp, path)
        return True
    except OSError:
        log.warning("%s cache save failed", what, exc_info=True)
        return False


def _open_for_write(path: str, private: bool):
    """`path` opened for writing as UTF-8 text; `private` creates it with mode 0600
    and sets that mode on a file that was already there (O_CREAT's mode is not applied
    to an existing file), before anything is written to it."""
    if not private:
        return open(path, "w", encoding="utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(path, 0o600)
    except OSError:
        os.close(fd)
        raise
    return os.fdopen(fd, "w", encoding="utf-8")


class LazyModule:
    """A module imported on first attribute access. FinanceDataReader pulls in
    plotly (about 0.24 s of the desktop app's start, 2026-11-16 measurement)
    and only background work calls it, so `fdr = LazyModule("FinanceDataReader")`
    keeps it off the import path. Tests can still patch the name."""

    def __init__(self, name: str):
        self._lazy_name = name
        self._lazy_mod = None

    def __getattr__(self, attr: str):
        mod = self.__dict__["_lazy_mod"]
        if mod is None:
            import importlib
            mod = importlib.import_module(self.__dict__["_lazy_name"])
            self.__dict__["_lazy_mod"] = mod
        return getattr(mod, attr)


fdr = LazyModule("FinanceDataReader")

# How long one FinanceDataReader call may take. FDR's own requests carry no timeout,
# so an unresponsive host held the caller for the OS connect timeout or longer
# (code review 2026-12-12 P2).
FDR_TIMEOUT_S = 30.0


# At most this many fdr-call threads alive at once (code review 2026-12-18): a call that
# timed out leaves its thread running, and on a 24/7 server a host that hangs every
# request would pile them up a few a minute. Past the cap a call is refused at once.
FDR_MAX_THREADS = 16
_FDR_THREADS: set = set()
_FDR_THREADS_LOCK = threading.Lock()


class FdrTimeout(TimeoutError):
    """A FinanceDataReader call gave no answer within its timeout (or was
    refused because FDR_MAX_THREADS earlier calls are still running)."""


def fdr_call(fn, *args, timeout: float | None = None):
    """`fn(*args)` -- a FinanceDataReader function, looked up by the caller
    (`fdr_call(fdr.DataReader, code, start)`) so tests can patch it -- run in a
    daemon thread. Returns its result or re-raises its exception; raises
    FdrTimeout (logged at WARNING) when it has not answered after `timeout`
    seconds (default FDR_TIMEOUT_S, read at call time). The thread is then left to finish on its own: Python cannot stop
    it, and being a daemon it does not hold the app open at exit. With
    FDR_MAX_THREADS such threads still alive, FdrTimeout is raised without
    starting another."""
    timeout = FDR_TIMEOUT_S if timeout is None else timeout
    box: dict = {}
    name = getattr(fn, "__name__", repr(fn))

    def run():
        try:
            box["value"] = fn(*args)
        except BaseException as e:      # handed to the caller as it is
            box["error"] = e
        finally:
            with _FDR_THREADS_LOCK:
                _FDR_THREADS.discard(threading.current_thread())

    worker = threading.Thread(target=run, name="fdr-call", daemon=True)
    with _FDR_THREADS_LOCK:
        if len(_FDR_THREADS) >= FDR_MAX_THREADS:
            logger.warning("FinanceDataReader %s%r refused: %d earlier calls still running", name, args, len(_FDR_THREADS))
            raise FdrTimeout(f"FinanceDataReader {name} refused: {len(_FDR_THREADS)} calls still running")
        _FDR_THREADS.add(worker)
    try:
        worker.start()
    except BaseException:
        with _FDR_THREADS_LOCK:
            _FDR_THREADS.discard(worker)
        raise
    worker.join(timeout)
    if worker.is_alive():
        logger.warning("FinanceDataReader %s%r gave no answer in %.0f s; given up", name, args, timeout)
        raise FdrTimeout(f"FinanceDataReader {name} timed out after {timeout:.0f} s")
    if "error" in box:
        raise box["error"]
    return box.get("value")

# What fetching and parsing one external payload can raise when the source is down or
# answers with something unexpected: transport/HTTP errors, an undecodable body
# (json.JSONDecodeError is a ValueError), and a payload whose shape differs from the
# parser's (a missing key, a short list, a list or None where a dict was expected, a
# number where a string was), which surfaces as KeyError/IndexError/TypeError/
# AttributeError. Inner excepts around such a fetch catch this instead of Exception so
# a NameError/ImportError/RuntimeError from our own code is not mistaken for "no data".
PAYLOAD_ERRORS = (requests.RequestException, ValueError, KeyError, IndexError, TypeError, AttributeError)

class KeyedLocks:
    """One lock per key for single-flight fetches, removed when its last holder or
    waiter is done. Dropping a key's lock as soon as its first holder finished (the
    rule until 2026-11-20) let a newcomer take a fresh lock and run alongside a
    waiter still queued on the old one (review_agy.md H5); the count of threads
    using an entry keeps it until all of them have left."""

    def __init__(self):
        self._guard = threading.Lock()
        self._locks: dict = {}   # key -> [lock, number of threads holding or waiting]

    @contextmanager
    def hold(self, key):
        with self._guard:
            entry = self._locks.get(key)
            if entry is None:
                entry = self._locks[key] = [threading.Lock(), 0]
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._guard:
                entry[1] -= 1
                if entry[1] <= 0 and self._locks.get(key) is entry:
                    del self._locks[key]

    def clear(self) -> None:
        with self._guard:
            self._locks.clear()

    def __len__(self) -> int:
        with self._guard:
            return len(self._locks)


def start_date() -> str:
    """Lookback start (YYYY-MM-DD) for the daily-history fetches: 410 calendar
    days back (about 285 trading days) safely covers the 200D MA + YTD windows.
    Computed per call rather than once at import so a session left running
    across midnight keeps a correct window (roadmap 6-2f)."""
    return (now_kst() - timedelta(days=410)).strftime("%Y-%m-%d")


# Yahoo symbols whose "." is part of the name (the ICE dollar index), not a
# share-class separator like BRK.B -> BRK-B (docs/ui.md 8.110).
_YAHOO_AS_IS = frozenset({"DX-Y.NYB"})


def yahoo_symbol(ticker) -> str:
    """The Yahoo Finance symbol of `ticker`: a class share's "." becomes "-"
    (BRK.B -> BRK-B); an index ("^..."), a future / FX pair ("...=F",
    "KRW=X") and _YAHOO_AS_IS are kept as they are."""
    t = str(ticker or "")
    if t in _YAHOO_AS_IS or t.startswith("^") or "=" in t:
        return t
    return t.replace(".", "-")


def is_kr_code(ticker) -> bool:
    """True for a 6-character KRX stock/ETF/ETN code (digits, occasionally with
    a letter for preferred/ETN issues), as opposed to a US symbol or an index
    alias. Shared by the fetch routing in data/market.py and the KR/US splits of
    the portfolio and services code (roadmap 6-2e; ui/history_tab.py's until the
    desktop app was removed on 2026-12-18)."""
    t = str(ticker or "")
    return len(t) == 6 and "." not in t and any(c.isdigit() for c in t)


# Market labels that denote a US-listed position. "US" is the generic label a
# position gets after a Yahoo lookup (PositionPriceFetchThread's, on the desktop);
# and the Trading Universe's one US market (docs/ui.md 8.242); the exchange names are what the trade
# entry offered; "NASDAQ 100" / "S&P500" (and "NASDAQ 150") were Universe markets until 2026-12-26.
_US_MARKETS = frozenset({"US", "NASDAQ", "NYSE", "AMEX", "NASDAQ 150", "NASDAQ 100", "S&P500", "S&P 500"})


def is_us_market(market) -> bool:
    """True when a trade record's `market` label refers to a US listing.

    Single source of truth for the KR/US split of Trading History positions;
    the desktop's PositionPriceFetchThread (price routing) and TradingHistoryTab
    (KR/US P/L aggregation) used to carry their own, slightly different, tuples.
    """
    return str(market or "").strip().upper() in _US_MARKETS


# Period changes (docs/ui.md 8.170, user decision 2026-12-15): "1d" is against
# the previous session; the others are calendar periods, (months, days) back from
# the current session's date, against the last close on or before that day --
# 3/5/10/20/60/120 sessions until then ("3d" .. "120d"), which a holiday week
# stretched past the period the label names.
_CAL_PERIODS = {"1w": (0, 7), "2w": (0, 14), "1m": (1, 0), "3m": (3, 0), "6m": (6, 0)}
_CHANGE_KEYS = ("1d",) + tuple(_CAL_PERIODS)

# Tickers that FDR resolves natively but yfinance cannot (needs ^ prefix, or is KR-only).
# These are routed directly to fdr.DataReader, bypassing yfinance entirely to
# prevent "possibly delisted; no timezone found" warnings.
_FDR_ONLY_TICKERS = frozenset({
    "JP10YT", "KR3YT",                       # Bond yields (handled elsewhere too)
    "USD/KRW",                               # FX pair
    "KS11", "KQ11",                          # Korean indices without caret
})

# KOSPI / KOSDAQ by every ticker spelling the app uses for them (code review
# 2026-12-12 P2: the mapping was written out in six places).
KR_INDEX_ALIASES = {"KOSPI": ("KOSPI", "^KS11", "KS11"), "KOSDAQ": ("KOSDAQ", "^KQ11", "KQ11")}
_KR_INDEX_BY_ALIAS = {alias: name for name, aliases in KR_INDEX_ALIASES.items() for alias in aliases}


def kr_index_name(ticker) -> str | None:
    """"KOSPI" / "KOSDAQ" for any spelling in KR_INDEX_ALIASES (case and
    surrounding spaces ignored), None for anything else."""
    return _KR_INDEX_BY_ALIAS.get(str(ticker or "").strip().upper())


class FeedBreaker:
    """Circuit breaker of one feed (a Naver feed, Yahoo's v7 quotes), as
    data.quotes' ProviderHealth: after
    `fails_to_skip` failed calls in a row the feed is put aside for
    `retry_after` seconds -- calls are answered empty without a request -- and
    then one call tries it again; a success brings it back. One WARNING line
    when it is put aside (with the last error) and one when it is back (with the
    calls skipped meanwhile); the single failures are DEBUG, so a Universe
    refresh of hundreds of codes cannot flood the log (code review 2026-12-12 P2)."""

    def __init__(self, name: str, fails_to_skip: int = 3, retry_after: float = 600.0, provider: str = "Naver",
                 log: logging.Logger | None = None):
        self.name, self.fails_to_skip, self.retry_after = name, fails_to_skip, retry_after
        self.provider, self._log = provider, log or logger
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        # Under the lock: data.recovery resets a breaker other threads are using
        # (code review/gemini.md 2026-12-19).
        with self._lock:
            self.fails, self.retry_at, self.skipped, self.trips = 0, 0.0, 0, 0

    def usable(self) -> bool:
        """True when a call may go out. Once the pause is over, the first caller
        claims the retry (the next pause starts now), so only one call probes."""
        with self._lock:
            if self.fails < self.fails_to_skip:
                return True
            now = _clock.monotonic()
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
            return self.fails >= self.fails_to_skip and _clock.monotonic() < self.retry_at

    def ok(self) -> None:
        with self._lock:
            if self.fails >= self.fails_to_skip:
                self._log.warning("%s %s feed back; %d calls skipped while it was aside",
                               self.provider, self.name, self.skipped)
            self.fails, self.skipped = 0, 0

    def failed(self, error) -> None:
        with self._lock:
            self.fails += 1
            if self.fails < self.fails_to_skip:
                return
            self.retry_at = _clock.monotonic() + self.retry_after
            if self.fails == self.fails_to_skip:
                self.trips += 1
                self._log.warning("%s %s feed failed %d times in a row (last: %s); put aside for %.0f min",
                               self.provider, self.name, self.fails, error, self.retry_after / 60)
            else:
                self._log.warning("%s %s feed still failing (%s); aside for another %.0f min, %d calls skipped",
                               self.provider, self.name, error, self.retry_after / 60, self.skipped)


# Module-level USD/KRW rate cache (data/fx.py). "failed_at" stamps the last failed
# fetch so a fallback rate served without a series is retried (review_agy.md C1).
_USD_KRW_CACHE: dict = {"rate": None, "df": None, "fetched_at": None, "failed_at": None, "source": None}
_JP10Y_CACHE: dict = {"df": None}
_KR3Y_CACHE: dict = {"df": None, "failed_at": None}

# One lock per low-traffic cache above, serializing its check-then-fetch-then-set
# cycle so concurrent callers (e.g. fetch_major_indices_as_stocks fanning out one
# thread per index) don't each redundantly fetch on a cold/stale cache. They used
# to share a single lock, which let one slow download (a timed-out MOF CSV) stall
# the unrelated lookups behind it.
_USD_KRW_LOCK = threading.Lock()
_JP10Y_LOCK = threading.Lock()
_KR3Y_LOCK = threading.Lock()

# Staging cache for yfinance bulk downloads: fetch_us_stock_data_bulk() fills it
# per chunk and _fetch_historical_uncached() reads it before hitting the network.
# Up to six chunk threads of one run, and two runs at once (NASDAQ + S&P 500 share
# about 90 symbols), write it, so every access goes through the helpers below under
# _YF_BULK_LOCK; _YF_BULK_REFS counts the runs holding each key, and a key is dropped
# only when the last of them releases it (review_agy.md H2).
_YF_BULK_CACHE: dict = {}
_YF_BULK_REFS: dict = {}
_YF_BULK_LOCK = threading.Lock()


def yf_bulk_put(key, df, held: set) -> None:
    """Stage one bulk-downloaded frame under `key` for the run whose held-key set
    is `held` (the set is updated here, under the lock)."""
    with _YF_BULK_LOCK:
        _YF_BULK_CACHE[key] = df
        if key not in held:
            held.add(key)
            _YF_BULK_REFS[key] = _YF_BULK_REFS.get(key, 0) + 1


def yf_bulk_get(key):
    """The staged frame for `key`, or None."""
    with _YF_BULK_LOCK:
        return _YF_BULK_CACHE.get(key)


def yf_bulk_release(held: set) -> None:
    """Release a finished run's keys; a key another run still holds stays."""
    with _YF_BULK_LOCK:
        for key in held:
            refs = _YF_BULK_REFS.get(key, 0) - 1
            if refs > 0:
                _YF_BULK_REFS[key] = refs
            else:
                _YF_BULK_REFS.pop(key, None)
                _YF_BULK_CACHE.pop(key, None)
        held.clear()

# Shared history cache — only non-empty DataFrames are stored,
# so transient fetch failures (e.g. during parallel startup) are retried.
# Capped at _HIST_CACHE_MAX entries; least-recently-used entries are evicted first.
_HIST_CACHE: OrderedDict = OrderedDict()  # (ticker, start) -> polars DataFrame; (ticker, start, "valuation") for get_valuation_history
_HIST_CACHE_LOCK = threading.Lock()
# Sized for the largest Trading Universe -- every market of
# services.universe.UNIVERSE_MARKET_SIZES switched on, 1,820 names -- plus
# the index rows, the held stocks' valuation keys and the MA chart's longer
# frames, with room to spare. At 1000 the default Universe alone (KOSPI 500 +
# KOSDAQ 700) kept the cache full: app.log showed size=1000/1000 at a 20-25 %
# hit rate, and every evicted frame was fetched from Naver again inside the
# 60-second tick (code review 2026-12-12 A). data/ does not import threads/, so
# the number is written here and tests/test_hist_cache_size.py holds the two
# together.
# Memory (polars estimated_size of a Date + OHLCV + Change frame): a Universe
# frame is start_date()'s 410 days, about 285 bars and 16 KB, so a full Universe
# is ~30 MB and 3000 such frames ~50 MB; a 10-year frame (2,480 bars, the MA
# chart and Total Asset) is ~136 KB, and those are tens of keys, not thousands.
_HIST_CACHE_MAX = 3000  # Maximum number of (ticker, start) frames cached in memory
# Wall-clock time of the last successful network fetch per _HIST_CACHE key (same
# key, same lock; data.history keeps the two dicts in step). Lets _hist_df_is_stale()
# stop re-fetching a frame that merely has no bar for today yet (review_agy.md 2.1).
_HIST_CACHE_FETCHED_AT: dict = {}
# How long a frame whose last bar predates today is still served on a weekday
# before it is fetched again to look for today's bar.
_HIST_CACHE_STALE_TTL = timedelta(minutes=30)
# A frame fetched with today's bar before this time (KST, the app's clock) is
# fetched once more after it: a KR stock's bar is the combined KRX + NXT one
# (docs/ui.md 8.106) and keeps moving until NXT closes at 20:00, and a bar read
# intraday was otherwise served until the cache dropped it (code review/gemini.md
# 2026-12-08 P2).
_HIST_DAY_FINAL = time(20, 10)
# By Saturday 08:00 KST the week's last bars are final everywhere -- the KRX
# Friday bar since 20:10, the US Friday close since early Saturday. A frame
# read before then is fetched once more on the weekend (code review fable
# 2026-12-08 data 1: a Friday intraday bar stood in for the close all weekend).
_WEEKEND_FINAL = time(8, 0)

# ── Cache efficiency monitoring (see get_historical_data / _log_hist_cache_stats) ──
# Counters live in one mutable dict rather than two module-level ints so that
# every importer (data.market, the data_fetcher facade, tests) shares the same
# object instead of a stale copy of an int (roadmap 6-2a).
_HIST_CACHE_STATS: dict = {"hits": 0, "misses": 0}
_HIST_CACHE_STATS_LOCK = threading.Lock()   # the counters are bumped from every fetch thread
_HIST_CACHE_LOG_INTERVAL = 100  # log the hit/miss ratio every N lookups


class SharedTlsAdapter(HTTPAdapter):
    """An HTTPS adapter whose connections share one SSLContext with the CA
    bundle loaded once.

    requests (2.32.3 and later) hands every new connection the certifi path,
    and urllib3 then parses the whole bundle again for that connection: about
    0.1 s of CPU each, serialized by the GIL. A refresh opens 20-30 Naver
    connections at once, so its first batch waited about 3 s on that alone
    (200 PER requests on 30 workers: 3.4 s -> 0.3 s, measured 2026-11-16).
    Verification is unchanged: the same bundle, CERT_REQUIRED, host name check.
    Only the default `verify=True` is handled here; a custom bundle path or
    verify=False keeps requests' own per-connection behaviour."""

    _ctx = None                      # built at the first request, shared by every instance of the class
    _ctx_lock = threading.Lock()

    @staticmethod
    def _make_context():
        ctx = urllib3.util.ssl_.create_urllib3_context()
        ctx.load_verify_locations(requests.certs.where())
        return ctx

    @classmethod
    def shared_context(cls):
        """The class's one context. Built on first use, in the worker thread
        that makes the first request, so importing this module stays cheap."""
        if cls.__dict__.get("_ctx") is None:
            with cls._ctx_lock:
                if cls.__dict__.get("_ctx") is None:
                    cls._ctx = cls._make_context()
        return cls.__dict__["_ctx"]

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert)
        if verify is True and host_params.get("scheme") == "https":
            pool_kwargs.pop("ca_certs", None)
            pool_kwargs.pop("ca_cert_dir", None)
            pool_kwargs["ssl_context"] = self.shared_context()
        return host_params, pool_kwargs

    def cert_verify(self, conn, url, verify, cert):
        super().cert_verify(conn, url, verify, cert)
        if verify is True:
            conn.ca_certs = None
            conn.ca_cert_dir = None

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        with _ADAPTERS_LOCK:
            _ADAPTERS.add(self)          # for prune_dropped_connections


# Every live SharedTlsAdapter (and subclass), so the server can close the pooled
# connections the far end has closed (prune_dropped_connections). Weak: a session
# that goes away (a DART run's) takes its adapter out by itself.
_ADAPTERS: "weakref.WeakSet[SharedTlsAdapter]" = weakref.WeakSet()
_ADAPTERS_LOCK = threading.Lock()


def _prune_pool(pool) -> int:
    """Close the idle connections of one urllib3 pool whose far end has closed them
    (CLOSE_WAIT); returns how many. The queue is drained and put back in its order
    (a LifoQueue: the newest stays on top), a dropped one as the None placeholder
    urllib3 itself leaves. A thread that asks the pool meanwhile finds it empty and
    opens a new connection (the pools do not block); a connection that no longer fits
    when the queue is refilled is closed."""
    q = getattr(pool, "pool", None)
    if q is None:                        # a closed pool
        return 0
    kept, closed = [], 0
    while True:
        try:
            conn = q.get(block=False)
        except queue.Empty:
            break
        if conn is not None and is_connection_dropped(conn):
            conn.close()
            closed += 1
            conn = None
        kept.append(conn)
    for conn in reversed(kept):          # oldest first, so the newest is on top again
        try:
            q.put(conn, block=False)
        except queue.Full:
            if conn is not None:
                conn.close()
    return closed


def prune_dropped_connections() -> int:
    """Close every pooled HTTPS connection of the SharedTlsAdapter sessions that the
    far end has closed; returns how many (docs/ui.md 8.202).

    urllib3 checks a pooled connection only when it takes it out, and takes the
    newest first. A burst (a full Universe load: dozens of Naver requests at once)
    leaves that many connections in the pool; Naver closes them while idle, the next
    ticks reuse only the top few, and the rest stayed below in CLOSE_WAIT for good --
    each an open file. On 2026-12-19 the server held 195 of them (86 to one Naver
    address) and, at launchd's limit of 256 files, could open no database or key file
    any more ("unable to open database file"). The server calls this every minute."""
    with _ADAPTERS_LOCK:
        adapters = list(_ADAPTERS)
    closed = 0
    for adapter in adapters:
        pools = getattr(getattr(adapter, "poolmanager", None), "pools", None)
        if pools is None:
            continue
        for key in pools.keys():
            pool = pools.get(key)
            if pool is not None:
                closed += _prune_pool(pool)
    return closed


def open_file_count() -> int | None:
    """How many files (sockets and pipes included) this process has open, or None
    where that cannot be read (/dev/fd on macOS, /proc/self/fd on Linux; not Windows)."""
    for folder in ("/proc/self/fd", "/dev/fd"):
        try:
            return len(os.listdir(folder))
        except OSError:
            continue
    return None


class YFTlsAdapter(SharedTlsAdapter):
    _ctx = None

    @staticmethod
    def _make_context():
        ctx = SharedTlsAdapter._make_context()
        try:
            ctx.set_ciphers('DEFAULT@SECLEVEL=1')
        except ssl.SSLError:
            logger.debug("TLS cipher SECLEVEL=1 not supported, using default context")
        return ctx


_YF_SESSION = requests.Session()
# Pool size: fetch_us_stock_data_bulk runs up to 6 chunks x 5 symbol workers on this
# session at once; the default pool of 10 discarded connections under that load (H3).
_YF_SESSION.mount("https://", YFTlsAdapter(pool_maxsize=32))
_YF_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
})
_YF_CRUMB = None
_YF_CRUMB_LOCK = threading.Lock()
# A failed crumb fetch is not tried again for _YF_CRUMB_RETRY_S (code review
# 2026-12-18): every chunk of every batch asked again, two 5 s requests each.
_YF_CRUMB_FAILED_AT: float | None = None     # _clock.monotonic()
_YF_CRUMB_RETRY_S = 60.0

# Shared session for all Naver Finance endpoints — reuses TCP/TLS connections
# across the many per-ticker requests fired by the collectors in
# data/collectors/naver.py (real-time price batches, PER lookups, listing
# pages, investor-trend pages), instead of each call opening a fresh connection.
class DroppedConnectionRetry(urllib3.util.Retry):
    """One more try, on a new connection, of a GET that failed before any
    reply: a pooled connection the server had already closed ("Connection
    aborted. RemoteDisconnected", docs/ui.md 8.164) or a connect that failed.
    A read timeout is not tried again -- the server is slow, not gone, and a
    second wait would double the 5 s a quote may cost."""

    def increment(self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None):
        if isinstance(error, urllib3.exceptions.ReadTimeoutError):
            raise error.with_traceback(_stacktrace)
        return super().increment(method, url, response, error, _pool, _stacktrace)


class _RetryNoticeAsInfo(logging.Filter):
    """urllib3 logs each retry as a WARNING ("Retrying (...) after connection
    broken by ..."). A DroppedConnectionRetry's is expected -- a few a tick at
    the 60 s update -- so it goes to app.log as INFO and stays off the console
    (WARNING and above, main.setup_logging; docs/ui.md 8.165). Every other
    urllib3 warning (a full pool, another session's retries) keeps its level."""

    def filter(self, record: logging.LogRecord) -> bool:
        if (record.levelno == logging.WARNING and isinstance(record.args, tuple) and record.args
                and isinstance(record.args[0], DroppedConnectionRetry)):
            record.levelno, record.levelname = logging.INFO, "INFO"
        return True


logging.getLogger("urllib3.connectionpool").addFilter(_RetryNoticeAsInfo())


def dropped_connection_retry() -> DroppedConnectionRetry:
    """GET only, at once (no back-off), never on a reply's status."""
    return DroppedConnectionRetry(total=1, connect=1, read=1, status=0, other=0, redirect=0,
                                  allowed_methods=frozenset({"GET"}), backoff_factor=0,
                                  raise_on_status=False)


_NAVER_SESSION = requests.Session()
# The 60 s tick reuses the pooled connections; Naver closes some of them between
# ticks, and without a retry each one was a failed quote or market-pulse request
# at the start of a tick (14-35 an hour on 2026-12-14, docs/ui.md 8.164).
_NAVER_SESSION.mount("https://", SharedTlsAdapter(pool_maxsize=100, max_retries=dropped_connection_retry()))
_NAVER_SESSION.headers.update({"User-Agent": "Mozilla/5.0"})

# Session for the Japan MOF JGB CSVs (data/collectors/krx.py::_get_jp10y_df). On 2026-10-19
# a share of new connections to it never completed (2 of 12 attempts not connected within
# 10 s, while the rest connected in ~0.02 s and an immediate new attempt usually succeeded;
# a 15-run check later that day needed 11 retries, 3 of them a second one). The same day
# connects to Yahoo, KRX and GitHub dropped too, so the cause is more likely the local
# network than the MOF host. Either way, connection failures are retried right away
# instead of waiting longer on one attempt. Reads are not retried. One session also lets
# the two CSVs reuse a connection when the server keeps it open.
_MOF_SESSION = requests.Session()
_MOF_SESSION.mount("https://", SharedTlsAdapter(max_retries=urllib3.util.Retry(
    total=None, connect=3, read=0, status=0, other=0, backoff_factor=0)))

# Session for the hosts without one of their own (code review 2026-12-18; they called
# requests.get, a new connection and CA-bundle parse each time): GitHub's KRX listing
# files and Nasdaq's constituents (data/listing.py), ECOS (data/rates.py). requests'
# own headers; a caller passes any it needs.
_HTTP_SESSION = requests.Session()
_HTTP_SESSION.mount("https://", SharedTlsAdapter(pool_maxsize=4))

# Shared session for the KIS (Korea Investment & Securities) Open API (data/collectors/kis.py).
_KIS_SESSION = requests.Session()
_KIS_SESSION.mount("https://", SharedTlsAdapter())


def _get_yf_crumb(force_refresh: bool = False, stale_crumb=None):
    """The cached Yahoo crumb, fetched on first use. `force_refresh` (after a 401)
    fetches a new one, unless `stale_crumb` -- the crumb the caller was rejected
    with -- has already been replaced by another thread, so a burst of 401s from
    parallel chunks triggers one refresh (review_agy.md H3). A failed fetch
    returns "" and leaves the cache empty; the next call tries again once
    _YF_CRUMB_RETRY_S has passed, and returns "" until then."""
    global _YF_CRUMB, _YF_CRUMB_FAILED_AT
    with _YF_CRUMB_LOCK:
        if _YF_CRUMB is not None and not force_refresh:
            return _YF_CRUMB
        if force_refresh and stale_crumb is not None and _YF_CRUMB and _YF_CRUMB != stale_crumb:
            return _YF_CRUMB
        if (_YF_CRUMB is None and _YF_CRUMB_FAILED_AT is not None
                and _clock.monotonic() - _YF_CRUMB_FAILED_AT < _YF_CRUMB_RETRY_S):
            return ""
        _YF_CRUMB = None  # reset before re-fetch
        try:
            _YF_SESSION.get("https://fc.yahoo.com", timeout=5)
            res = _YF_SESSION.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=5)
            res.raise_for_status()
            crumb = res.text.strip()
            # A crumb is a short token; anything else is an error page, not a crumb.
            if crumb and len(crumb) <= 64 and not any(c.isspace() or c in "<>{}" for c in crumb):
                _YF_CRUMB = crumb
            else:
                logger.warning("Yahoo Finance crumb reply was not a crumb (%d chars)", len(crumb))
        except requests.RequestException as e:
            # Transient network failure; the next call retries, so no traceback on the console.
            logger.info("Failed to fetch Yahoo Finance crumb (%s: %s), quote batches may fail",
                        type(e).__name__, e)
        _YF_CRUMB_FAILED_AT = None if _YF_CRUMB else _clock.monotonic()
        return _YF_CRUMB or ""


def _record_hist_cache_lookup(hit: bool) -> None:
    """Count one _HIST_CACHE lookup and emit the periodic stats line."""
    with _HIST_CACHE_STATS_LOCK:
        _HIST_CACHE_STATS["hits" if hit else "misses"] += 1
        hits, misses = _HIST_CACHE_STATS["hits"], _HIST_CACHE_STATS["misses"]
    _log_hist_cache_stats(hits, misses)


def _log_hist_cache_stats(hits=None, misses=None) -> None:
    """Log _HIST_CACHE's cumulative hit/miss ratio at INFO level every
    _HIST_CACHE_LOG_INTERVAL lookups, so cache effectiveness is visible in app.log
    without adding per-call noise. `hits`/`misses` are the counts the caller
    read under the stats lock (default: the current counters)."""
    if hits is None or misses is None:
        hits = _HIST_CACHE_STATS["hits"]
        misses = _HIST_CACHE_STATS["misses"]
    total = hits + misses
    if total and total % _HIST_CACHE_LOG_INTERVAL == 0:
        hit_rate = hits / total * 100
        logger.info(
            "_HIST_CACHE stats: %d hits / %d misses (%.1f%% hit rate), size=%d/%d",
            hits, misses, hit_rate, len(_HIST_CACHE), _HIST_CACHE_MAX,
        )


def _hist_df_is_stale(df, fetched_at=None) -> bool:
    """True if a cached polars daily-history df (with a "Date" column) should be
    fetched again: its last bar predates today, today is a weekday, and the frame
    was not fetched within the last _HIST_CACHE_STALE_TTL.

    The last-bar test alone (the rule until 2026-09-28) made every weekday lookup
    a miss whenever the source had no bar for today yet -- before the KR open, on
    KR holidays, and for US-hours instruments all through the Korean day -- so the
    cache re-fetched on every call (review_agy.md 2.1). The TTL bounds that to one
    fetch per key per window while still picking up today's bar once it is
    published. `fetched_at` is the datetime of the entry's last network fetch;
    None (unknown) keeps the plain last-bar rule.

    A frame that already has today's bar but was fetched before _HIST_DAY_FINAL
    is stale once after that time, so the day's final bar replaces the intraday
    one (code review/gemini.md 2026-12-08 P2).

    Those two "the bars are final now" rules come before the TTL: a frame read
    at 19:50 was otherwise served as the day's final bar until 20:20, and a
    reversal pattern judged on it after 20:10 (review fable 2026-12-12 #9,
    docs/ui.md 8.144). The TTL only bounds the look for a bar not there yet."""
    if df is None or df.is_empty():
        return False
    now = now_kst()
    if now.weekday() >= 5:  # Sat/Sun: nothing new, but a frame read before the week's bars were final
        settled = (now - timedelta(days=now.weekday() - 5)).replace(
            hour=_WEEKEND_FINAL.hour, minute=_WEEKEND_FINAL.minute, second=0, microsecond=0)
        return fetched_at is not None and fetched_at < settled <= now
    try:
        last_date = df.get_column("Date")[-1]
    except (pl.exceptions.ColumnNotFoundError, IndexError):
        logger.debug("_hist_df_is_stale: failed to read last date from df", exc_info=True)
        return False
    if callable(getattr(last_date, "date", None)):     # a datetime, not a date
        last_date = last_date.date()
    if last_date >= now.date():
        # Today's bar read before the day's bars are final: fetch it once after.
        return (fetched_at is not None and fetched_at.date() == now.date()
                and fetched_at.time() < _HIST_DAY_FINAL <= now.time())
    return fetched_at is None or now - fetched_at >= _HIST_CACHE_STALE_TTL


def _pdf_is_stale(pdf) -> bool:
    """Same as _hist_df_is_stale but for pandas DataFrames indexed by date
    (used by the JP10Y/KR3Y/VKOSPI wrappers)."""
    if pdf is None or pdf.empty:
        return False
    if now_kst().weekday() >= 5:
        return False
    try:
        last_date = pdf.index[-1]
        if hasattr(last_date, "date"):
            last_date = last_date.date()
    except IndexError:
        logger.debug("_pdf_is_stale: failed to read last date from pdf index", exc_info=True)
        return False
    return last_date < now_kst().date()


def safe_float(value, default=0.0):
    """Safely converts a value to float. Returns default if conversion fails or the
    value is None, NaN or infinite (code review/gemini.md 2026-12-19: "inf" passed)."""
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return default if not math.isfinite(value) else float(value)
    try:
        val_str = str(value).replace(',', '').strip()
        f = float(val_str)
        return default if not math.isfinite(f) else f
    except (ValueError, TypeError):
        return default


def per_from_eps(price, eps):
    """price / EPS rounded to 0.1 -- negative for a loss-making company -- or None
    when either is missing, NaN or zero. Fills the trailing PER that Naver
    ("N/A") and Yahoo (no trailingPE) leave empty when trailing EPS is negative."""
    p = safe_float(price, 0.0)
    e = safe_float(eps, 0.0)
    if p <= 0 or e == 0:
        return None
    return round(p / e, 1)


def pbr_from_bps(price, bps):
    """price / book value per share rounded to 0.01 -- negative for a company with
    negative equity -- or None when either is missing, NaN or zero."""
    p = safe_float(price, 0.0)
    b = safe_float(bps, 0.0)
    if p <= 0 or b == 0:
        return None
    return round(p / b, 2)


def row_quote_price(item: dict):
    """The price a row's per-share figures (EPS, BPS) are in: USD for a US row, else KRW."""
    return item.get("usd_price") if item.get("currency") == "$" else item.get("price")


def pbr_fields(item: dict, bps_trailing, bps_forward) -> dict:
    """A stock row's PBR fields from its book values per share (quote currency):
    tPBR / fPBR at the row's price, and the BPS themselves for refresh_row_per and
    the index rows' PBR (ui.index_valuation). (2026-11-30)"""
    price = row_quote_price(item)
    return {"bps_trailing": bps_trailing, "bps_forward": bps_forward,
            "trailing_pbr": pbr_from_bps(price, bps_trailing), "forward_pbr": pbr_from_bps(price, bps_forward)}


def refresh_row_cap(item: dict, price) -> None:
    """Move a Universe row's market cap with `price`, from the price it was
    taken at (`cap_price`, set by the full refresh) -- for a KR row the KRX
    price, not NXT's, the basis of Naver's cap (docs/ui.md 8.97, 8.129); for a
    US row the USD price, its KRW cap at the row's own rate. A row without a
    cap or `cap_price` (cached before 2026-12-10) and an unusable price leave
    it as it is."""
    new, base = safe_float(price, 0.0), safe_float(item.get("cap_price"), 0.0)
    if not (0 < new < math.inf and 0 < base < math.inf) or new == base:
        return
    usd = item.get("currency") == "$"
    key = "usd_market_cap" if usd else "market_cap"
    cap = safe_float(item.get(key), 0.0)
    if not 0 < cap < math.inf:
        return
    item["cap_price"] = new
    item[key] = cap * new / base
    if usd:
        usd_price = safe_float(item.get("usd_price"), 0.0)
        if usd_price > 0:
            item["market_cap"] = item[key] * safe_float(item.get("price"), 0.0) / usd_price


def refresh_row_per(item: dict) -> None:
    """Recompute a Universe row's tPER / fPER and tPBR / fPBR from its current
    price and the EPS / BPS the full refresh stored (`eps_trailing` /
    `eps_forward`, `bps_trailing` / `bps_forward`, in the quote currency), so
    the 60 s price update keeps them in step with the price. Both sources
    define PER as price / EPS (Naver: 4-quarter and current-year consensus EPS;
    Yahoo: epsTrailingTwelveMonths and the current-year consensus EPS,
    collectors.yahoo.current_year_eps). A row without the EPS / BPS
    (cached before 2026-11-20 / 2026-11-30, or none published) keeps its value as is."""
    price = row_quote_price(item)
    for key, src, ratio in (("trailing_per", "eps_trailing", per_from_eps),
                            ("forward_per", "eps_forward", per_from_eps),
                            ("trailing_pbr", "bps_trailing", pbr_from_bps),
                            ("forward_pbr", "bps_forward", pbr_from_bps)):
        per_share = item.get(src)
        if per_share is None:
            continue
        value = ratio(price, per_share)
        if value is not None:
            item[key] = value
