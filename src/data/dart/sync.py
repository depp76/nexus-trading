"""The one DART collection entry point (docs/dart_db_plan_2026-11-26.md 6, 11, 12).

``run_sync(mode, trigger, ...)`` is called by the CLI (``tools/dart_sync.py``)
and the web server's collector (``services/dart_sync.py`` from ``server/dart_state.py``,
on with ``NEXUS_DART_SYNC=1``; the desktop app's thread until 2026-12-18); they
differ only in how they start it. Progress goes to ``on_progress(done, total, msg)`` and a stop
request comes from ``cancel`` (a callable or a ``threading.Event``), checked at
every report / list-window boundary.

Modes (plan 11-3 order inside ``auto``):

- ``init``: company list, then the market-wide periodic-report list of the
  window (calendar quarters from Jan 1 of ``today.year - years``), resumable
  through ``sync_state.list_backfill_cursor``.
- ``daily``: company list when older than 7 days; the report list from
  ``daily_until - 3 days`` to today; financials of the new receipts only.
- ``backfill``: financials of every filing not fetched yet (``fin_fetch``),
  Universe stocks first, then the rest by market cap; then the originals
  (below).
- ``auto``: company list (if stale) -> list backfill (if unfinished) -> daily
  -> the backfill stock by stock in the Trading Universe's order (its KOSPI
  rows, then its KOSDAQ rows, as the table lists them): each stock's pending
  financials, then its pending segment periods; then the financials of the
  stocks outside the Universe by market cap (user direction 2026-11-26; until
  then auto read the segments of the daily window only, plan 11-3-4); then
  the originals.
- originals (the last step of ``auto`` and ``backfill``, user decision
  2026-12-12): a period first collected after it was corrected has only the
  correction's numbers -- the API serves the newest version -- so as-of
  queries had nothing for it until the correction's date. The first receipt's
  own document is read (``documents.fetch_document_income``, one call each)
  and its income statement stored under that receipt and its date. A document
  without a readable statement gets an ``original_unreadable`` issue and is
  not asked again; a failed request is asked again next run.
- ``segments``: revenue by business segment of the target companies, all
  pending periods (stage 4, plan 5; the initial load is this explicit run --
  most periods need the report document, a few MB each): the Universe's KOSPI/KOSDAQ stocks and ``segment_targets.json``;
  annual reports of the whole window and the quarterly reports of the last
  SEGMENT_QUARTER_YEARS fiscal years, newest first, once their financials are in;
  a period is read from its newest receipt that is not an attachment-only
  correction (8.83).

With ``tickers`` the list comes from per-company searches and only those
companies' financials are fetched (verification runs).

Every run is a ``sync_run`` row: ``done``, ``partial`` (daily limit, run budget
or cancel), ``failed``, ``skipped`` (another collector holds the lock) or
``no_key`` (no DART_API_KEY; nothing is called).
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import logging
import os
import sqlite3
import uuid

import paths
from data.dart import corp as corp_mod
from data.dart import documents as docs
from data.dart import filings as fil
from data.dart import financials as fin
from data.dart import segments as seg
from data.dart.client import (
    DAILY_LIMIT, DartApiError, DartBudgetExceeded, DartCancelled, DartClient, api_key_from_env, calls_today,
    is_fatal, kst_today,
)
from data.dart.lock import LockLost, SyncLock, lock_path_for
from data.dart.migrations import SchemaTooNew, connect
from data.dart.readonly import open_readonly
from data.dart.store import get_state, now_iso, set_state

logger = logging.getLogger(__name__)

DART_YEARS = 5                 # 5 business years + the current one (plan header)
DAILY_OVERLAP_DAYS = 3         # plan 11-3-2
MODES = ("init", "daily", "backfill", "auto", "segments")
_KEY_FROM_ENV = object()
_KST = _dt.timezone(_dt.timedelta(hours=9))
EVENING_HOUR = 19              # plan 11-2: one run after 19:00 KST catches the day's filings
INITIAL_PENDING_PERIODS = 1000  # more periods than this still to fetch = the initial load (plan 11-8)
MAX_CONSECUTIVE_ERRORS = 5     # per-period request failures in a row before the run gives up
# A report is listed at once but its statements are loaded into the financial
# API hours later. For this many days after a receipt, an answer without it (a
# 013, or still the previous version's numbers) means "not loaded yet": nothing
# is cached and the receipt stays pending (review_agy M4, review_codex P1).
RECENT_FILING_DAYS = 7
# Past that wait, a correction the API still answers with an older receipt for
# is not closed with the older numbers (review_codex 3 P1): it is kept as
# ``awaiting_correction`` and asked again every CORRECTION_RETRY_DAYS, without
# the reply cache, until CORRECTION_GIVE_UP_DAYS after its receipt.
CORRECTION_RETRY_DAYS = 7
CORRECTION_GIVE_UP_DAYS = 365
ATTACHMENT_ONLY_TAGS = fil.ATTACHMENT_ONLY_TAGS
FETCH_LOG_KEEP_DAYS = 90
# Free pages worth compacting at start (ensure_schema): what dropping fin_raw left.
COMPACT_FREE_BYTES = 256 * 1024 * 1024
# Bumped when store_filings keeps more than before: the market-wide list is then
# walked again (past windows come from the cache). 2: one fiscal year before
# the window is kept for non-December filers (review_agy H4).
LIST_VERSION = "2"
# Quarterly segment data for the current fiscal year and the four before it, so
# the 기업 정보 tab's five years (docs/ui.md 8.83, user direction 2026-12-04:
# 2022-2026 in 2026, 2023-2027 in 2027) can be split by quarter. Was 2.
SEGMENT_QUARTER_YEARS = 5
_SEGMENT_TARGETS_FILE = os.path.join(os.path.dirname(__file__), "segment_targets.json")


def kst_now() -> _dt.datetime:
    return _dt.datetime.now(_KST)


def _parse_kst(text: str | None) -> _dt.datetime | None:
    if not text:
        return None
    try:
        t = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return t.replace(tzinfo=_KST) if t.tzinfo is None else t.astimezone(_KST)


def is_due(last_run: str | None, last_status: str | None, now: _dt.datetime, at_start: bool,
           last_error: str | None = None) -> bool:
    """Plan 11-2. At the collector's start (the server's; the desktop app's
    until 2026-12-18): run unless a run already finished after today's
    19:00 KST. On the 30-minute check: run only after 19:00, and only if no run
    finished after 19:00 today.

    A run that failed, or that stopped because it was cancelled / its process
    ended (the server stopped mid-collection), does not count as tonight's run:
    the next start resumes it (plan 11-6; review_agy M2). A run stopped by
    the daily limit or a run budget does count -- there is nothing left to
    spend today."""
    now = now.astimezone(_KST) if now.tzinfo else now.replace(tzinfo=_KST)
    evening = now.replace(hour=EVENING_HOUR, minute=0, second=0, microsecond=0)
    last = _parse_kst(last_run)
    err = (last_error or "").lower()
    interrupted = last_status == "partial" and err.startswith(("cancelled", "interrupted"))
    done_tonight = last is not None and last >= evening and last_status != "failed" and not interrupted
    if done_tonight:
        return False
    return at_start or now >= evening


def collection_status(db_path: str | None = None, today: _dt.date | None = None, years: int = DART_YEARS) -> dict:
    """What a status display needs, read from dart.db: last run (time, status,
    calls, new filings), whether the list backfill is done, the periods in the
    window and how many still lack financials, and today's calls / limit left.
    Read-only (no write lock; review_agy H1); without a dart.db, the empty state."""
    today = today or kst_now().date()
    empty = {"last_run": None, "last_status": None, "last_calls": None, "last_added": None, "last_error": None,
             "last_auto_error": None,
             "last_trigger": None, "last_run_status": None, "list_done": False, "periods_total": 0,
             "periods_pending": 0, "calls_today": 0, "calls_left": DAILY_LIMIT}
    conn = open_readonly(db_path or paths.DART_DB_FILE)
    if conn is None:
        return empty
    try:
        first = first_fiscal_year(today, years)
        # A correction awaiting its numbers counts as missing only while it is
        # still asked for (_pending_sql); one past CORRECTION_GIVE_UP_DAYS is
        # never asked again and stayed "still to fetch" for good (review fable
        # 2026-12-12 P2).
        give_up = (today - _dt.timedelta(days=CORRECTION_GIVE_UP_DAYS)).isoformat()
        run = conn.execute("SELECT status, calls, filings_added, error, finished_at, trigger FROM sync_run "
                           "WHERE status NOT IN ('running', 'skipped') ORDER BY started_at DESC LIMIT 1").fetchone()
        total, pending = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(p.missing > 0), 0) FROM ("
            " SELECT f.corp_code, f.bsns_year, f.reprt_code,"
            " SUM(x.rcept_no IS NULL OR (x.status = 'awaiting_correction' AND f.rcept_dt >= ?)) AS missing"
            " FROM filing f LEFT JOIN company c ON c.corp_code = f.corp_code"
            " LEFT JOIN fin_fetch x ON x.rcept_no = f.rcept_no WHERE f.bsns_year >= ? AND c.unsupported IS NULL"
            " GROUP BY f.corp_code, f.bsns_year, f.reprt_code) p", (give_up, first)).fetchone()
        used = calls_today(conn, today.isoformat())
        return {
            "last_run": get_state(conn, "last_run"),
            "last_status": get_state(conn, "last_run_status"),
            "last_calls": run["calls"] if run else None,
            "last_added": run["filings_added"] if run else None,
            "last_error": run["error"] if run else None,
            "last_trigger": run["trigger"] if run else None,
            "last_run_status": run["status"] if run else None,
            # The error of the run last_run / last_status describe (None in a
            # file written before it was kept: last_error stands in).
            "last_auto_error": get_state(conn, "last_run_error"),
            "list_done": get_state(conn, "list_backfill_done") == "1",
            "periods_total": int(total or 0),
            "periods_pending": int(pending or 0),
            "calls_today": used,
            "calls_left": max(0, DAILY_LIMIT - used),
        }
    except sqlite3.Error:
        logger.warning("DART status read failed", exc_info=True)
        return empty
    finally:
        conn.close()


def ensure_schema(db_path: str | None = None) -> bool:
    """Bring an existing dart.db to the current schema (migrations.connect) and
    say whether it is current now. A missing file is left missing (the first
    run creates it) and a newer one untouched. The server's collector
    (services/dart_sync.run_once) calls it before it reads anything, since
    readers never migrate (review fable 2026-12-12 #11)."""
    path = db_path or paths.DART_DB_FILE
    if not os.path.exists(path):
        return False
    try:
        conn = connect(path)
    except SchemaTooNew as e:
        logger.warning("DART schema left as it is: %s", e)
        return False
    try:
        free = conn.execute("PRAGMA freelist_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    finally:
        conn.close()
    if free >= COMPACT_FREE_BYTES:
        # Schema 22 dropped fin_raw, most of the file: compacted once here, in
        # the DART thread before its run (about 2 s for the 1.2 GB file on a
        # copy). A failure (a reader holding the file past the busy timeout)
        # only leaves the free pages for later writes or `--vacuum`.
        try:
            got = vacuum(path)
            if got:
                logger.info("DART dart.db compacted: %.0f MB -> %.0f MB", got[0] / 1e6, got[1] / 1e6)
        except sqlite3.Error:
            logger.warning("DART dart.db compaction failed; run tools/dart_sync.py --vacuum", exc_info=True)
    return True


def is_initial_load(status: dict) -> bool:
    """Whether the first full collection is still under way (plan 11-8 label)."""
    return not status.get("list_done") or status.get("periods_pending", 0) > INITIAL_PENDING_PERIODS


@dataclasses.dataclass
class SyncResult:
    status: str                       # done / partial / failed / skipped / no_key
    run_id: str
    calls: int = 0
    filings_added: int = 0
    periods_fetched: int = 0
    pending_left: int = 0
    error: str | None = None
    segments_done: int = 0
    periods_failed: int = 0           # financial periods whose request failed (left pending)
    segments_failed: int = 0          # segment periods whose request failed
    unknown_tickers: tuple = ()       # tickers with no corp code even after the company list
    periods_waiting: int = 0          # financial periods DART has not loaded yet (left pending, not progress)
    # Why a partial run stopped: daily_limit (our api_usage count), server_limit
    # (DART's 020), budget (this run's), cancelled; None otherwise (review_codex 4 P2).
    stop_reason: str | None = None
    originals_filled: int = 0         # original receipts read from their documents (fill_originals)


class _Cancelled(Exception):
    pass


# What a per-period step never takes for "this one period could not be read":
# the stops of the whole run (daily limit / budget, cancel, a lost lock) and a
# database error, which the next period would hit too. run_sync handles them.
# Except an IntegrityError: one period's rows breaking a constraint say nothing of
# the next period's, so it is that period's error (code review 2026-12-18).
_RUN_STOPS = (DartBudgetExceeded, DartCancelled, _Cancelled, LockLost, sqlite3.Error)


def _stops_run(e: BaseException) -> bool:
    """Whether `e`, raised by one period's step, ends the run (_RUN_STOPS)."""
    return isinstance(e, _RUN_STOPS) and not isinstance(e, sqlite3.IntegrityError)


def _is_cancelled(cancel) -> bool:
    if cancel is None:
        return False
    if hasattr(cancel, "is_set"):
        return cancel.is_set()
    return bool(cancel())


def first_fiscal_year(today: _dt.date, years: int = DART_YEARS) -> int:
    return today.year - years


def run_sync(mode: str = "auto", trigger: str = "cli", *, budget: int | None = None, cancel=None,
             on_progress=None, tickers=None, api_key=_KEY_FROM_ENV, db_path: str | None = None,
             cache_dir: str | None = None, lock_path: str | None = None, client_factory=None,
             today: _dt.date | None = None, years: int = DART_YEARS, priority=None,
             universe_codes=None) -> SyncResult:
    """Collect DART data; see the module docstring. `client_factory(conn, key,
    run_id)` replaces the HTTP client (tests); `priority` is the stock-code order
    for the financial backfill (default: Universe cache, then market cap).
    `universe_codes` stands in for the Universe cache's list (universe_priority) and
    is otherwise used the same way -- the web server passes the rows it holds, as it
    writes no universe_cache.json (desktop removal stage A, 2026-12-18)."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    run_id = f"{_dt.datetime.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
    db_path = db_path or paths.DART_DB_FILE
    cache_dir = cache_dir or paths.DART_CACHE_DIR
    lock_path = lock_path or lock_path_for(db_path)      # the database's lock, not the cache folder's
    today = today or _dt.date.fromisoformat(kst_today())
    key = api_key_from_env() if api_key is _KEY_FROM_ENV else api_key

    try:
        conn = connect(db_path)
    except SchemaTooNew as e:
        # A newer app's file: not migrated back, and no run is recorded in it.
        logger.warning("DART sync skipped: %s", e)
        return SyncResult("failed", run_id, error=str(e))
    try:
        if not key:
            _record_run(conn, run_id, trigger, mode, "no_key", 0, 0, "DART_API_KEY is not set", finished=True)
            return SyncResult("no_key", run_id, error="DART_API_KEY is not set")
        lock = SyncLock(lock_path)
        if not lock.acquire():
            _record_run(conn, run_id, trigger, mode, "skipped", 0, 0, "another DART collector holds the lock",
                        finished=True)
            return SyncResult("skipped", run_id)
        try:
            # Holding the lock means no other run is alive: a 'running' row left by a
            # process that ended mid-run (a server stopped or killed during it) is closed here.
            conn.execute("UPDATE sync_run SET status = 'partial', finished_at = ?, "
                         "error = 'interrupted: the process ended during the run' WHERE status = 'running'",
                         (now_iso(),))
            _record_run(conn, run_id, trigger, mode, "running", 0, 0, None)
            if client_factory is not None:
                client = client_factory(conn, key, run_id)
                if getattr(client, "_cancel", None) is None and hasattr(client, "_cancel"):
                    client._cancel = cancel          # waits inside the client stop on cancel too
            else:
                client = DartClient(conn, key, cache_dir, run_id=run_id, budget=budget, cancel=cancel)
            try:
                job = _Job(conn, client, today, years, cancel, on_progress, tickers, priority, universe_codes)
                job.heartbeat = lock.refresh          # a long run keeps its lock (codex.md 2026-12-06 P1 7)
                status, error, stop_reason = "done", None, None
                try:
                    job.run(mode)
                except DartBudgetExceeded as e:
                    status, error, stop_reason = "partial", str(e), getattr(e, "reason", "daily_limit")
                    conn.rollback()
                except (DartCancelled, _Cancelled) as e:
                    status, error, stop_reason = "partial", str(e) or "cancelled", "cancelled"
                    conn.rollback()
                except LockLost as e:
                    # Another collector took the lock over: stop at once rather
                    # than collect beside it (code review fable 2026-12-09 #7).
                    status, error, stop_reason = "partial", str(e), "lock_lost"
                    conn.rollback()
                except Exception as e:
                    # boundary: a run records any failure in sync_run instead of raising into the caller's thread.
                    logger.exception("DART sync failed (run %s)", run_id)
                    status, error = "failed", f"{type(e).__name__}: {e}"
                    conn.rollback()
                if status == "done" and (job.periods_failed or job.segments_failed):
                    # Requests that failed after their retries were skipped and left
                    # pending: the run is not "done" (review_codex 3 P2). A report
                    # whose statements DART has not loaded yet is a wait, not a failure.
                    status = "partial"
                    error = (f"request failures: {job.periods_failed} financial period(s), "
                             f"{job.segments_failed} segment period(s); left pending")
                    if job.periods_unreadable or job.segments_unreadable:
                        # Not requests: periods whose reply or document broke a
                        # reader. They are marked, not left pending (code review
                        # 2026-12-12 A).
                        error += (f" -- of these, read errors: {job.periods_unreadable} financial, "
                                  f"{job.segments_unreadable} segment (marked 'error', see the log)")
                calls = getattr(client, "calls", 0)
                pending = job.pending_count()
                if mode == "auto" and not tickers:
                    # Only the full collection is the evening run is_due looks
                    # for: a manual --backfill / --segments / --tickers run after
                    # 19:00 kept the app from catching the day's filings until the
                    # next evening (review fable 2026-12-12 P2). Its error goes
                    # with it, so is_due never pairs this run's status with
                    # another run's error.
                    set_state(conn, "last_run", kst_now().isoformat(timespec="seconds"))
                    set_state(conn, "last_run_status", status)
                    set_state(conn, "last_run_error", error or "")
                _prune_fetch_log(conn)
                _record_run(conn, run_id, trigger, mode, status, calls, job.filings_added, error, finished=True)
                return SyncResult(status, run_id, calls, job.filings_added, job.periods_fetched, pending, error,
                                  job.segments_done, job.periods_failed, job.segments_failed,
                                  tuple(job.unknown_tickers), job.periods_waiting, stop_reason,
                                  job.originals_filled)
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
        finally:
            lock.release()
    finally:
        conn.close()


def vacuum(db_path: str | None = None, lock_path: str | None = None) -> tuple[int, int] | None:
    """Give the free pages of dart.db back to the disk (schema 22 dropped
    fin_raw, most of the file). Brings the file to the current schema first,
    holds the collector's lock so no run writes meanwhile, and checkpoints the
    WAL. Returns (bytes before, bytes after); None when there is no file, the
    file is newer than this code or another collector holds the lock. Run it
    with the server stopped: VACUUM rewrites the whole file and keeps readers
    out while it does (it needs about the file's size again in free disk)."""
    path = db_path or paths.DART_DB_FILE
    if not os.path.exists(path):
        return None
    lock = SyncLock(lock_path or lock_path_for(path))
    if not lock.acquire():
        return None
    try:
        try:
            conn = connect(path)
        except SchemaTooNew as e:
            logger.warning("DART vacuum skipped: %s", e)
            return None
        try:
            before = os.path.getsize(path)
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        return before, os.path.getsize(path)
    finally:
        lock.release()


def _prune_fetch_log(conn) -> None:
    """Drop fetch_log rows older than FETCH_LOG_KEEP_DAYS (one row per API call
    otherwise grows without end; review_agy L3). Not committed."""
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=FETCH_LOG_KEEP_DAYS)).isoformat(timespec="seconds")
    conn.execute("DELETE FROM fetch_log WHERE fetched_at < ?", (cutoff,))


def _record_run(conn, run_id, trigger, mode, status, calls, added, error, finished=False) -> None:
    conn.execute(
        "INSERT INTO sync_run(run_id, trigger, mode, started_at, status, calls, filings_added, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(run_id) DO UPDATE SET status = excluded.status, "
        "calls = excluded.calls, filings_added = excluded.filings_added, error = excluded.error",
        (run_id, trigger, mode, now_iso(), status, calls, added, error))
    if finished:
        conn.execute("UPDATE sync_run SET finished_at = ? WHERE run_id = ?", (now_iso(), run_id))
    conn.commit()


class _Job:
    def __init__(self, conn, client, today, years, cancel, on_progress, tickers, priority, universe_codes=None):
        self.conn = conn
        self.client = client
        self.today = today
        self.first_year = first_fiscal_year(today, years)
        self.cancel = cancel
        self.on_progress = on_progress
        self.tickers = [str(t).zfill(6) for t in tickers] if tickers else None
        self.priority = priority
        self.universe_codes = [str(c).zfill(6) for c in universe_codes] if universe_codes is not None else None
        self.filings_added = 0
        self.periods_fetched = 0
        self.periods_failed = 0
        self.periods_waiting = 0
        self._still_pending: set = set()  # receipts asked in this run that stayed pending (not picked again)
        self.segments_done = 0
        self.segments_failed = 0
        # Of the failed ones, the periods a reader raised on (counted in
        # periods_failed / segments_failed too): marked 'error', not left pending.
        self.periods_unreadable = 0
        self.segments_unreadable = 0
        self.originals_filled = 0         # original receipts read from their documents (fill_originals)
        self.unknown_tickers: list[str] = []
        self.account_map = fin.load_account_map()
        self._order: list[str] | None = None      # backfill order, built once per run
        self._order_has_caps = False

    # ---- plumbing ----------------------------------------------------------------

    heartbeat = None                         # SyncLock.refresh of the run's lock

    def _check(self):
        if self.heartbeat is not None:
            self.heartbeat()
        if _is_cancelled(self.cancel):
            raise _Cancelled("cancelled")

    def _progress(self, done, total, msg):
        if self.heartbeat is not None:
            self.heartbeat()
        if self.on_progress:
            try:
                self.on_progress(done, total, msg)
            except Exception:
                # boundary: a progress callback must never stop the collection.
                logger.warning("DART progress callback failed", exc_info=True)

    def run(self, mode):
        if mode in ("init", "daily", "auto") or (mode in ("backfill", "segments") and self.tickers):
            self.sync_corp_list(force=(mode == "init"))
        if self.tickers:
            # A verification run: these companies' lists, then everything of theirs
            # still pending -- whatever the mode but "init" (lists only). `--daily
            # --tickers` used to stop after the lists (review_codex P2).
            self.list_for_tickers()
            if mode != "init":
                self.fetch_financials()
            if mode in ("segments", "auto"):
                self.fetch_segments()
            if mode in ("backfill", "auto"):
                self.fill_originals()
            return
        if mode == "segments":
            self.fetch_segments()
            return
        if mode in ("init", "auto", "backfill") or get_state(self.conn, "list_backfill_done") != "1":
            self.list_backfill()
        if mode in ("daily", "auto"):
            since = self.daily_list()
            # Receipts left pending as "not loaded yet" stay in reach until they are
            # past that wait: the financial window starts RECENT_FILING_DAYS before
            # the list window, or a daily-only user would never get back to a
            # report answered 013 for a few days (review_codex P2).
            since = (_dt.date.fromisoformat(since) - _dt.timedelta(days=RECENT_FILING_DAYS + 1)).isoformat()
            self._daily_since = since
            self.fetch_financials(since=since)
            # Only now is the window "done": a run stopped before this line keeps the
            # old daily_until, so the next daily run covers the same days again
            # instead of leaving their financials to a later backfill (review_agy L4).
            set_state(self.conn, "daily_until", self.today.isoformat())
            self.conn.commit()
        if mode == "backfill":
            self.fetch_financials()
        if mode == "auto":
            self.backfill_by_stock()
        if mode in ("backfill", "auto"):
            # Last: the lowest priority, on what is left of the day's calls.
            self.fill_originals()

    # ---- company list ------------------------------------------------------------

    def sync_corp_list(self, force=False):
        last = get_state(self.conn, "corp_list_at")
        if last and not force:
            age = self.today - _dt.date.fromisoformat(last[:10])
            if age.days < corp_mod.CORP_LIST_MAX_AGE_DAYS:
                return
        # Also on a ticker run: a stock listed since the last list has no corp
        # code in an old one (review_codex 3 P2).
        self._progress(0, 1, "corp list")
        corp_mod.sync_corp_codes(self.client, self.conn)
        set_state(self.conn, "corp_list_at", self.today.isoformat())
        self.conn.commit()

    # ---- filing lists ------------------------------------------------------------

    def list_backfill(self):
        if get_state(self.conn, "list_backfill_done") == "1":
            if get_state(self.conn, "list_version", "1") == LIST_VERSION:
                return
            # The list rules changed: walk the windows again (cached pages, no calls
            # for past quarters) so filings the old rules dropped are stored.
            set_state(self.conn, "list_backfill_done", "0")
            set_state(self.conn, "list_backfill_cursor", "")
            self.conn.commit()
        start = _dt.date(self.first_year, 1, 1)
        cursor = get_state(self.conn, "list_backfill_cursor")
        if cursor:
            start = max(start, _dt.date.fromisoformat(cursor))
        windows = fil.quarter_windows(start, self.today)
        for i, (bgn, end) in enumerate(windows):
            self._check()
            self._progress(i, len(windows), f"filing list {bgn}..{end}")
            for cls in ("Y", "K"):
                rows = fil.fetch_filing_list(self.client, bgn, end, corp_cls=cls, cacheable=end < self.today,
                                             check=self._check)
                self.filings_added += fil.store_filings(self.conn, rows, self.first_year)
            set_state(self.conn, "list_backfill_cursor", (end + _dt.timedelta(days=1)).isoformat())
            self.conn.commit()
        set_state(self.conn, "list_backfill_done", "1")
        set_state(self.conn, "list_version", LIST_VERSION)
        if not get_state(self.conn, "daily_until"):
            set_state(self.conn, "daily_until", self.today.isoformat())
        self.conn.commit()

    def daily_list(self) -> str:
        """Report list since daily_until - 3 days; returns the window start (ISO)."""
        last = get_state(self.conn, "daily_until") or self.today.isoformat()
        start = _dt.date.fromisoformat(last) - _dt.timedelta(days=DAILY_OVERLAP_DAYS)
        for bgn, end in fil.quarter_windows(start, self.today):
            self._check()
            for cls in ("Y", "K"):
                rows = fil.fetch_filing_list(self.client, bgn, end, corp_cls=cls, check=self._check)
                self.filings_added += fil.store_filings(self.conn, rows, self.first_year)
            self.conn.commit()
        return start.isoformat()

    def list_for_tickers(self):
        corps = self._corps_for_tickers()
        start = _dt.date(self.first_year, 1, 1)
        for i, corp in enumerate(corps):
            self._check()
            self._progress(i, len(corps), f"filing list {corp}")
            rows = fil.fetch_filing_list(self.client, start, self.today, corp_code=corp, check=self._check)
            self.filings_added += fil.store_filings(self.conn, rows, self.first_year)
            self.conn.commit()

    def _corps_for_tickers(self) -> list[str]:
        out = []
        for t in self.tickers or []:
            row = self.conn.execute("SELECT corp_code FROM company WHERE stock_code = ?", (t,)).fetchone()
            if row:
                out.append(row[0])
            else:
                logger.warning("DART: no corp code for stock %s", t)
                if t not in self.unknown_tickers:
                    self.unknown_tickers.append(t)
        return out

    # ---- financials --------------------------------------------------------------

    def _pending_sql(self, since=None):
        """Filings without financials, plus corrections awaiting their numbers
        whose retry day has come (review_codex 3 P1)."""
        give_up = (self.today - _dt.timedelta(days=CORRECTION_GIVE_UP_DAYS)).isoformat()
        sql = ("SELECT f.rcept_no, f.corp_code, f.reprt_code, f.bsns_year, f.rcept_dt, f.report_nm, c.stock_code, "
               "c.fiscal_month, x.status AS fetch_status "
               "FROM filing f JOIN company c ON c.corp_code = f.corp_code "
               "LEFT JOIN fin_fetch x ON x.rcept_no = f.rcept_no "
               "WHERE (x.rcept_no IS NULL OR (x.status = 'awaiting_correction' "
               "AND COALESCE(x.retry_after, '') <= ? AND f.rcept_dt >= ?) "
               # A period a reader raised on (_mark_unreadable_period) is asked
               # again from its retry day, like a correction awaiting its numbers.
               "OR (x.status = 'error' AND COALESCE(x.retry_after, '') <= ?)) AND f.bsns_year >= ? "
               "AND c.unsupported IS NULL")     # REIT-like fiscal cycles are not collected (8.90)
        args: list = [self.today.isoformat(), give_up, self.today.isoformat(), self.first_year]
        if since:
            sql += " AND f.rcept_dt >= ?"
            args.append(since)
        if self.tickers:
            sql += f" AND c.stock_code IN ({','.join('?' * len(self.tickers))})"
            args.extend(self.tickers)
        return sql, args

    def pending_count(self) -> int:
        """Periods (company, fiscal year, report) still without financials --
        the unit collection_status counts too (review_agy M9)."""
        try:
            sql, args = self._pending_sql()
            return self.conn.execute(
                "SELECT COUNT(*) FROM (SELECT 1 FROM (" + sql + ") GROUP BY corp_code, bsns_year, reprt_code)",
                args).fetchone()[0]
        except Exception:
            # boundary: only a status figure; never fail the run's bookkeeping over it.
            logger.warning("DART pending count failed", exc_info=True)
            return -1

    def fetch_financials(self, since=None):
        """Financials of the pending filings (`since`: only those received from
        that day -- the daily phase, reported as "new financials"; the backfill
        phase as "financials").

        One period failing (a network error after the retries, a broken reply)
        is logged and left pending for the next run; the run stops only on a
        fatal status (key / service problems) or MAX_CONSECUTIVE_ERRORS failures
        in a row (review_agy H3). A period a reader raised on is marked 'error'
        and passed over until its retry day (_financial_step)."""
        groups = self._pending_groups(since)
        if not groups:
            return                      # nothing to order: no Universe / market-cap lookup (review_agy M1)
        rank = self._rank({g[0]["stock_code"] for g in groups.values()})
        q_of = fil.Q_BY_REPRT
        order = sorted(groups, key=lambda k: (rank(groups[k][0]["stock_code"]), k[0], k[1], q_of[k[2]]))
        total = len(order)
        label = "new financials" if since else "financials"
        errors = {"fin": 0, "seg": 0}
        for i, key in enumerate(order):
            self._progress(i, total, f"{label} {groups[key][0]['stock_code']} {key[1]} {key[2]}")
            self._financial_step(key, groups[key], errors)
        self._progress(total, total, f"{label} done")

    def _pending_groups(self, since=None) -> dict:
        """(corp, fiscal year, reprt) -> the pending filings of that period."""
        sql, args = self._pending_sql(since)
        groups: dict = {}
        for r in self.conn.execute(sql, args):
            r = dict(r)
            if r["rcept_no"] not in self._still_pending:
                groups.setdefault((r["corp_code"], r["bsns_year"], r["reprt_code"]), []).append(r)
        return groups

    def _financial_step(self, key, members, errors) -> None:
        """One period's financials. A failing request is logged and left pending
        for the next run; the run stops only on a fatal status or
        MAX_CONSECUTIVE_ERRORS failures in a row (review_agy H3).

        Anything else a period raises (a reply or a document of a shape a
        reader does not expect) concerns that period only: it is logged with
        its traceback, counted as failed and marked 'error' in fin_fetch with a
        retry day. Left pending it came first again in every later run -- the
        order is fixed -- and no period after it was ever collected (code
        review 2026-12-12 A)."""
        self._check()
        corp, fy, reprt = key
        try:
            closed = self._fetch_group(corp, fy, reprt, members)
        except DartApiError as e:
            self.conn.rollback()
            if is_fatal(e):
                raise
            errors["fin"] += 1
            self.periods_failed += 1
            logger.warning("DART %s %s %s skipped (left pending): %s", members[0]["stock_code"], fy, reprt, e)
            if errors["fin"] >= MAX_CONSECUTIVE_ERRORS:
                raise
            return
        except Exception as e:
            if _stops_run(e):
                raise
            # boundary: one period's reader failing must not end the run for the periods after it.
            self.conn.rollback()
            logger.exception("DART %s %s %s could not be read (marked 'error')", members[0]["stock_code"], fy, reprt)
            self.periods_failed += 1
            self.periods_unreadable += 1
            self._mark_unreadable_period(members, e)
            self.conn.commit()
            return
        errors["fin"] = 0
        self.conn.commit()
        # Only a period whose pending receipts got their numbers is progress; one
        # DART has not loaded yet is a wait -- counting it made the app start
        # another run a minute later for nothing (review_codex 4 P1).
        self._still_pending |= {m["rcept_no"] for m in members} - closed
        if closed:
            self.periods_fetched += 1
        else:
            self.periods_waiting += 1

    def _mark_unreadable_period(self, members, error) -> None:
        """fin_fetch 'error' for the pending receipts of a period a reader
        raised on, asked again from CORRECTION_RETRY_DAYS on (the retry state
        of a correction awaiting its numbers; _pending_sql). A receipt already
        awaiting its correction keeps that state and only gets the later day."""
        now = now_iso()
        retry = (self.today + _dt.timedelta(days=CORRECTION_RETRY_DAYS)).isoformat()
        for m in members:
            if m.get("fetch_status") == "awaiting_correction":
                self.conn.execute("UPDATE fin_fetch SET retry_after = ? WHERE rcept_no = ?", (retry, m["rcept_no"]))
            else:
                self.conn.execute(
                    "INSERT OR REPLACE INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div, fetched_at, retry_after) "
                    "VALUES (?, 'error', NULL, NULL, ?, ?)", (m["rcept_no"], now, retry))

    def _segment_step(self, p, errors) -> None:
        """One period's segments; failures handled like a financial period's.
        A period a reader raised on is recorded in seg_fetch with the reader
        version, so it is passed over until that version changes
        (_mark_unreadable_segments; code review 2026-12-12 A)."""
        self._check()
        try:
            if self._segment_period(p):
                self.segments_done += 1
        except DartApiError as e:
            self.conn.rollback()
            if is_fatal(e):
                raise
            errors["seg"] += 1
            self.segments_failed += 1
            logger.warning("DART segments %s %s %s skipped: %s", p["stock_code"], p["bsns_year"],
                           p["reprt_code"], e)
            if errors["seg"] >= MAX_CONSECUTIVE_ERRORS:
                raise
            return
        except Exception as e:
            if _stops_run(e):
                raise
            # boundary: one period's reader failing must not end the run for the periods after it.
            self.conn.rollback()
            logger.exception("DART segments %s %s %s could not be read (marked for this reader version)",
                             p["stock_code"], p["bsns_year"], p["reprt_code"])
            self.segments_failed += 1
            self.segments_unreadable += 1
            self._mark_unreadable_segments(p["rcept_no"], e)
            self.conn.commit()
            return
        errors["seg"] = 0
        self.conn.commit()

    def _mark_unreadable_segments(self, rcept, error) -> None:
        """seg_fetch for a period whose reading raised: status 'error' at the
        current reader version. A period read before (by an older version)
        keeps its status and its stored rows -- they are still what is shown --
        and only moves to the current version with the failure in its detail.
        Either way _segment_pending passes it over until the version changes."""
        what = f"read error ({seg.versions.read_version()}): {type(error).__name__}: {error}"[:500]
        if self.conn.execute("SELECT 1 FROM seg_fetch WHERE rcept_no = ?", (rcept,)).fetchone():
            self.conn.execute("UPDATE seg_fetch SET version = ?, detail = ? WHERE rcept_no = ?",
                              (seg.versions.read_version(), what, rcept))
        else:
            seg.record_fetch(self.conn, rcept, "error", None, what)

    def backfill_by_stock(self) -> None:
        """The auto backfill (user direction 2026-11-26): stock by stock in the
        Trading Universe's order -- a stock's pending financials, then its
        pending segment periods (they need the financials of the same receipt)
        -- so the stocks at the top of the table are complete first; then the
        other stocks' financials by market cap. Progress: "financials ..." for
        each financial period (done / total = the financial periods pending at
        the start, what the status line's percentage reads) and "segments ..." for each
        segment period."""
        groups = self._pending_groups()
        targets = self.segment_targets()
        target_set = set(targets)
        by_stock: dict = {}
        for key, members in groups.items():
            by_stock.setdefault(members[0]["stock_code"], []).append(key)
        if not by_stock and not targets:
            return
        # Only stocks with pending financials decide whether the KRX market-cap
        # file is needed (review_agy M1); a segment-only target sorts by the Universe.
        rank = self._rank(set(by_stock)) if by_stock else (lambda _s: 0)
        tpos = {c: i for i, c in enumerate(targets)}
        stocks = sorted(set(by_stock) | target_set, key=lambda c: (rank(c), tpos.get(c, len(tpos)), c or ""))   # a company without a stock code
        q_of = fil.Q_BY_REPRT
        total = len(groups)
        i = 0
        errors = {"fin": 0, "seg": 0}
        # Every target's pending segment periods in one query: asked stock by
        # stock it rebuilt the target table and scanned filing and seg_fetch
        # each time, tens of seconds a run with nothing to do (code review
        # fable 2026-12-08 DART D2). A financial step adds no filing and no
        # seg_fetch row, so the list made up front stays right.
        seg_by_stock: dict = {}
        for p in self._segment_pending(targets):
            seg_by_stock.setdefault(p["stock_code"], []).append(p)
        for stock in stocks:
            for key in sorted(by_stock.get(stock, []), key=lambda k: (k[0], k[1], q_of[k[2]])):
                self._progress(i, total, f"financials {stock} {key[1]} {key[2]}")
                self._financial_step(key, groups[key], errors)
                i += 1
            if stock in target_set:
                for p in seg_by_stock.get(stock, []):
                    self._progress(i, total, f"segments {stock} {p['bsns_year']} {p['reprt_code']}")
                    self._segment_step(p, errors)
        self._progress(total, total, "financials done")

    def _fetch_group(self, corp, fy, reprt, members) -> set:
        """Fetch and store one period; returns the receipts among `members` (the
        pending ones) that were closed -- empty when they all still wait."""
        latest = max(m["rcept_no"] for m in members)
        got = self._period_statements(corp, fy, reprt, members, latest)
        if got is None:
            return set()
        fs_div, rows, source, kw = got
        now = now_iso()
        q = fil.Q_BY_REPRT[reprt]
        self.conn.execute(
            f"DELETE FROM fin_issue WHERE kind = 'no_data' AND rcept_no IN ({','.join('?' * len(members))})",
            [m["rcept_no"] for m in members])
        if not rows:
            # Nothing readable for a correction of a period already stored from an
            # older receipt: the correction waits and is asked again like one the
            # API does not serve yet, instead of being closed as "no data" (code
            # review/codex.md 2026-12-06 P0 5).
            prior = self.conn.execute(
                "SELECT MAX(rcept_no), MAX(fs_div) FROM fin_std WHERE corp_code = ? AND fiscal_year = ? "
                "AND fiscal_q = ? AND COALESCE(derived, 0) <> 2", (corp, fy, q)).fetchone()
            if prior[0] and any(m["rcept_no"] > prior[0] for m in members):
                return self._close_receipts(corp, fy, q, members, prior[0], prior[1], "none", "ok", now)
            self.conn.executemany(
                "INSERT OR REPLACE INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div, fetched_at) "
                "VALUES (?, 'no_data', NULL, NULL, ?)", [(m["rcept_no"], now) for m in members])
            fin.record_issue(self.conn, latest, corp, fy, q, "no_data",
                             "no API data and no income statement found in the document")
            return {m["rcept_no"] for m in members}
        # A document's numbers are stored under the receipt they were read from
        # (code review/codex.md 2026-12-06 P0 5), not the period's newest one.
        doc_rcept = kw.pop("doc_rcept", None)
        src, missing = fin.store_period(self.conn, corp, fy, reprt, fs_div, rows, self.account_map,
                                        fallback_rcept=doc_rcept or latest, **kw)
        if source == "document":
            fin.record_issue(self.conn, src, corp, fy, q, "from_document",
                             "API 013; read from the report's income statement table")
        status = "unmapped" if missing else ("document" if source == "document" else "ok")
        return self._close_receipts(corp, fy, q, members, src, fs_div, source, status, now)

    def _period_statements(self, corp, fy, reprt, members, latest):
        """One period's statement rows: (fs_div, rows, source, store_period
        keywords) with source "api" or "document" and rows empty when neither
        has them; None while a recent report's statements are not loaded yet."""
        fm = members[0]["fiscal_month"] or 12
        years = api_years(members, fy, fm)
        recent = any(self._is_recent(m) for m in members)
        # No reply cache for a recent receipt, a correction that changes the
        # statements (its first answers may still be the older numbers) or a
        # retry of one awaiting them: a stale reply must not be served again
        # (review_codex 3 P1).
        fresh = recent or any(m.get("fetch_status") == "awaiting_correction"
                              or (fil.parse_report_name(m.get("report_nm") or "") or (0, 0, 0, ()))[3]
                              and not _attachment_only(m.get("report_nm")) for m in members)
        fs_div, rows = None, []
        for api_year in years:
            fs_div, rows = fin.fetch_period(self.client, corp, api_year, reprt, cache_tag=None if fresh else latest)
            # Every filer's reply is checked against the period asked for, a
            # December one too: DART answers some periods with another period's
            # receipt (웹케시 2022 Q1 with the 2023 Q1 report, an annual's
            # correction with the next year's annual, 아시아종묘's transition
            # year), and those amounts stored as this period gave Q4s of the
            # wrong sign (code review fable 2026-12-09 #1). On a mismatch the
            # rows are dropped and the receipts' own documents are read below.
            if rows and self._period_matches(rows, corp, fy, reprt):
                break
            fs_div, rows = None, []
        if rows:
            return fs_div, rows, "api", {}
        if recent:
            # DART lists a report at once but loads its statements hours later:
            # leave it pending (nothing cached or marked) and ask again next run.
            return None
        # 013 from the API (financial-sector filers before 2023 H2): read the
        # report's own income statement, newest receipt first (a correction
        # of attachments only has no statements; the next one is tried).
        for m in sorted(members, key=lambda m: m["rcept_no"], reverse=True):
            self._check()
            got = docs.fetch_document_income(self.client, m["rcept_no"], reprt, self._cache_dir())
            if got:
                fs_div, rows, financial, nci = got
                return fs_div, rows, "document", {"financial": financial, "nci": nci,
                                                  "doc_rcept": m["rcept_no"]}
        return None, [], "api", {}

    def _close_receipts(self, corp, fy, q, members, src, fs_div, source, status, now) -> set:
        """Mark the period's receipts in fin_fetch after its statements were
        stored from receipt `src`; returns the members that are closed."""
        # A correction newer than the receipt the API answered with is not in
        # these numbers yet. Within RECENT_FILING_DAYS it simply stays pending
        # (asked again next run); after that it is kept as awaiting_correction
        # and asked again every CORRECTION_RETRY_DAYS -- never closed with the
        # older numbers (review_codex P1, review_codex 3 P1). An attachment-only
        # correction changes no statement and is done with the rest. The same
        # holds when the numbers were read from a document: a correction whose
        # own document had no readable income statement is not closed with the
        # original's (code review/codex.md 2026-12-06 P0 5).
        stale = [m for m in members if m["rcept_no"] > src and not _attachment_only(m.get("report_nm"))]
        waiting = {m["rcept_no"] for m in stale if self._is_recent(m)}
        awaiting = {m["rcept_no"] for m in stale} - waiting
        done = ({m["rcept_no"] for m in members} - waiting - awaiting) | {src}
        self.conn.executemany(
            "INSERT OR REPLACE INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div, fetched_at) VALUES (?, ?, ?, ?, ?)",
            [(r, status, src, fs_div, now) for r in sorted(done)])
        retry = (self.today + _dt.timedelta(days=CORRECTION_RETRY_DAYS)).isoformat()
        for r in sorted(awaiting):
            self.conn.execute(
                "INSERT OR REPLACE INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div, fetched_at, retry_after) "
                "VALUES (?, 'awaiting_correction', ?, ?, ?, ?)", (r, src, fs_div, now, retry))
            served = {"api": f"the API still answers with {src}",
                      "document": f"its document has no readable income statement; {src}'s numbers kept"}.get(
                source, f"no statements from the API or its document; {src}'s numbers kept")
            fin.record_issue(self.conn, r, corp, fy, q, "correction_not_served", f"{served}; asked again from {retry}")
        return done & {m["rcept_no"] for m in members}

    # ---- originals of periods corrected before they were collected ----------------

    def _originals_sql(self):
        """The first receipt of each period whose numbers came from a later
        receipt (fin_fetch.src_rcept_no) and that has no statement rows of its
        own, unless its document was already found unreadable."""
        sql = ("SELECT f.rcept_no, f.corp_code, f.reprt_code, f.bsns_year, c.stock_code "
               "FROM filing f JOIN company c ON c.corp_code = f.corp_code "
               "JOIN fin_fetch x ON x.rcept_no = f.rcept_no "
               "WHERE x.status IN ('ok', 'unmapped', 'document') AND x.src_rcept_no > f.rcept_no "
               "AND f.report_nm IS NOT NULL AND f.bsns_year >= ? AND c.unsupported IS NULL "
               "AND f.rcept_no = (SELECT MIN(g.rcept_no) FROM filing g WHERE g.corp_code = f.corp_code "
               "AND g.bsns_year = f.bsns_year AND g.reprt_code = f.reprt_code AND g.report_nm IS NOT NULL) "
               "AND NOT EXISTS (SELECT 1 FROM fin_std t WHERE t.rcept_no = f.rcept_no) "
               "AND NOT EXISTS (SELECT 1 FROM fin_issue i WHERE i.rcept_no = f.rcept_no "
               "AND i.kind = 'original_unreadable')")
        args: list = [self.first_year]
        if self.tickers:
            sql += f" AND c.stock_code IN ({','.join('?' * len(self.tickers))})"
            args.extend(self.tickers)
        return sql + " ORDER BY f.rcept_no DESC", args      # the newest first: the gaps users meet first

    def originals_pending(self) -> int:
        sql, args = self._originals_sql()
        return self.conn.execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]

    def fill_originals(self) -> None:
        """Read the original receipts' documents (module docstring, originals)."""
        sql, args = self._originals_sql()
        pending = [dict(r) for r in self.conn.execute(sql, args).fetchall()]
        errors = {"fin": 0, "seg": 0}
        for i, r in enumerate(pending):
            self._progress(i, len(pending), f"originals {r['stock_code']} {r['bsns_year']} {r['reprt_code']}")
            self._original_step(r, errors)
        if pending:
            self._progress(len(pending), len(pending), "originals done")

    def _original_step(self, r, errors) -> None:
        """One original receipt; failures handled like a financial period's
        (_financial_step), a reader raising records original_unreadable."""
        self._check()
        rcept, corp, fy, reprt = r["rcept_no"], r["corp_code"], r["bsns_year"], r["reprt_code"]
        q = fil.Q_BY_REPRT[reprt]
        try:
            got = docs.fetch_document_income(self.client, rcept, reprt, self._cache_dir())
            if not got:
                fin.record_issue(self.conn, rcept, corp, fy, q, "original_unreadable",
                                 "no income statement in the report's document")
            else:
                fs_div, rows, financial, nci = got
                src, missing = fin.store_period(self.conn, corp, fy, reprt, fs_div, rows, self.account_map,
                                                financial=financial, nci=nci, fallback_rcept=rcept)
                fin.record_issue(self.conn, src, corp, fy, q, "from_document",
                                 "original of a report corrected before it was collected; read from its document")
                self.conn.execute("UPDATE fin_fetch SET status = ?, src_rcept_no = ?, fs_div = ? WHERE rcept_no = ?",
                                  ("unmapped" if missing else "document", src, fs_div, rcept))
                self.originals_filled += 1
        except DartApiError as e:
            self.conn.rollback()
            if is_fatal(e):
                raise
            errors["fin"] += 1
            self.periods_failed += 1
            logger.warning("DART original %s (%s %s %s) skipped (asked again next run): %s",
                           rcept, r["stock_code"], fy, reprt, e)
            if errors["fin"] >= MAX_CONSECUTIVE_ERRORS:
                raise
            return
        except Exception as e:
            if _stops_run(e):
                raise
            # boundary: one document's reader failing must not end the run for the receipts after it.
            self.conn.rollback()
            logger.exception("DART original %s could not be read (original_unreadable)", rcept)
            self.periods_failed += 1
            self.periods_unreadable += 1
            fin.record_issue(self.conn, rcept, corp, fy, q, "original_unreadable",
                             f"read error: {type(e).__name__}: {e}"[:500])
        errors["fin"] = 0
        self.conn.commit()

    # ---- segments (stage 4) -------------------------------------------------------

    def segment_targets(self) -> list[str]:
        """Stock codes whose segments are collected: the given tickers, else the
        Universe's KOSPI/KOSDAQ stocks and segment_targets.json (plan 5-5)."""
        if self.tickers:
            return list(self.tickers)
        if self.priority is not None:
            return list(self.priority)          # an explicit order (tests, callers) is the target list too
        codes = self._universe()
        try:
            with open(_SEGMENT_TARGETS_FILE, encoding="utf-8") as f:
                extra = [str(c).zfill(6) for c in json.load(f).get("stocks", [])]
        except (OSError, ValueError, AttributeError):
            extra = []
        seen = set(codes)
        return codes + [c for c in extra if c not in seen]

    def _segment_pending(self, targets: list[str], since: str | None = None) -> list[dict]:
        if not targets:
            return []
        first_q_year = self.today.year - SEGMENT_QUARTER_YEARS + 1
        self.conn.execute("DROP TABLE IF EXISTS temp.seg_targets")
        self.conn.execute("CREATE TEMP TABLE seg_targets(stock_code TEXT PRIMARY KEY, pos INTEGER)")
        self.conn.executemany("INSERT OR IGNORE INTO temp.seg_targets VALUES (?, ?)",
                              [(c, i) for i, c in enumerate(targets)])
        rows = self.conn.execute(
            "SELECT f.corp_code, f.bsns_year, f.reprt_code, f.rcept_no, f.rcept_dt, f.report_nm, t.pos, c.stock_code "
            "FROM filing f JOIN company c ON c.corp_code = f.corp_code "
            "JOIN temp.seg_targets t ON t.stock_code = c.stock_code "
            "WHERE f.bsns_year >= ? AND (f.reprt_code = '11011' OR f.bsns_year >= ?) AND c.unsupported IS NULL "
            "ORDER BY f.rcept_no", (self.first_year, first_q_year)).fetchall()
        # One receipt per period: the newest that is not a correction of
        # attachments only. An "[첨부정정]" document carries the attachments,
        # not the business section or the notes, so reading it gave "review"
        # and the original's segments were never read (한화비전 2025, docs/ui.md
        # 8.83). The period still counts as new from its newest receipt's day.
        periods: dict = {}
        for r in rows:
            p = periods.setdefault((r["corp_code"], r["bsns_year"], r["reprt_code"]), {"pick": None, "last_dt": ""})
            p["last_dt"] = max(p["last_dt"], r["rcept_dt"] or "")
            if p["pick"] is None or not _attachment_only(r["report_nm"]):
                p["pick"] = r
        # A period read by an older reader version (seg_fetch.version) is read
        # again when its document slice is saved -- no DART call; the stored
        # rows stay shown until then. Before, only "review" / "sum_mismatch"
        # periods were, by a schema migration, so a fix never reached a period
        # stored "ok" (code review fable 2026-12-09 #5). "na" (no revenue to
        # check against) has nothing to read again.
        # A period whose reading raised ("error") is read again by any other
        # version, with or without a slice: it may have failed before one was saved.
        current = seg.versions.read_version()
        cache = self._cache_dir()
        done = {r[0] for r in self.conn.execute("SELECT rcept_no, status, version FROM seg_fetch")
                if r[2] == current or r[1] == "na" or (r[1] != "error" and not seg.has_slice(cache, r[0]))}
        q_of = fil.Q_BY_REPRT
        out = [{k: p["pick"][k] for k in ("corp_code", "bsns_year", "reprt_code", "rcept_no", "pos", "stock_code")}
               for p in periods.values()
               if p["last_dt"] >= (since or "0000") and p["pick"]["rcept_no"] not in done]
        out.sort(key=lambda r: (r["pos"], -r["bsns_year"], -q_of[r["reprt_code"]]))
        return out

    def fetch_segments(self, since: str | None = None):
        """Segment revenue of the target companies' pending periods (plan 5);
        with `since` only periods with a report received from that day.
        A period waits until its financials are in (the check needs revenue);
        one period failing is skipped like a financial period (H3)."""
        pending = self._segment_pending(self.segment_targets(), since)
        total = len(pending)
        errors = {"fin": 0, "seg": 0}
        for i, p in enumerate(pending):
            self._progress(i, total, f"segments {p['stock_code']} {p['bsns_year']} {p['reprt_code']}")
            self._segment_step(p, errors)
        if total:
            self._progress(total, total, "segments done")

    def _segment_period(self, p: dict) -> bool:
        """Read, check and store one period's segments; False when it has to
        wait for its financials."""
        corp, fy, reprt, rcept = p["corp_code"], p["bsns_year"], p["reprt_code"], p["rcept_no"]
        q = fil.Q_BY_REPRT[reprt]
        state, rev = self._segment_revenue(corp, fy, q, rcept)
        if state == "wait":
            return False
        if state == "na":
            seg.record_fetch(self.conn, rcept, "na", None, "financial filer: no revenue to check against")
            return True
        rcept_dt, report_nm = self.conn.execute("SELECT rcept_dt, report_nm FROM filing WHERE rcept_no = ?",
                                                (rcept,)).fetchone()
        parsed = fil.parse_report_name(report_nm or "")
        period_end = f"{parsed[1]:04d}-{parsed[2]:02d}" if parsed else None
        rq, ry, fs_div = rev["value_q"], rev["value_ytd"], rev["fs_div"]
        cache = self._cache_dir()
        year_months = self._year_months(corp, fy) if q == 4 else 12

        def in_year(cands):
            # A short fiscal year's annual XBRL context covers that year's
            # months, not 12: checked as the cumulative (review fable 2026-12-12 P2).
            for c in cands:
                c.year_months = year_months
            return cands

        # A result of the parser version before is kept when it has no segments
        # or they reconcile; only a package that did not add up is asked for again.
        xc = in_year(seg.fetch_xbrl(self.client, rcept, reprt, fs_div, cache, period_end=period_end,
                                    accept=lambda old: not old or seg.choose(in_year(old), rq, ry, q)[3] == "ok"))
        self._check()
        dc, single, bc, tc = seg.fetch_document(self.client, rcept, fs_div, cache,
                                                first_year=self._first_year(parsed, corp, fy, q))
        chosen, basis, residual, status, note_product = seg.choose_segments(xc, dc, single, bc, tc, rq, ry, q, reprt)
        product = seg.choose_products(bc, tc, note_product, rq, ry, q)
        source = chosen.source if chosen is not None else None
        if status == "ok" and any(chosen.ops.get(n) is None for n, _v in chosen.items):
            # Segments without operating income (the business section's table,
            # an XBRL net-revenue table, a table that has it for some segments
            # only): each missing one from another reading of the same period,
            # axis and names; a value already there is kept (review_agy 2 P2).
            seg.fill_ops(chosen, basis, [*xc, *(c for c in tc if c.source == "tag_segment"),
                                         *(c for c in dc if c.source == "html_segment")], rq, ry, q)
        seg.store_segments(self.conn, corp, fy, q, rcept, rcept_dt, chosen, basis, residual, status, source or "")
        p_chosen, p_basis, p_residual = product if product is not None else (None, None, 0.0)
        seg.store_segments(self.conn, corp, fy, q, rcept, rcept_dt, p_chosen, p_basis, p_residual, "ok",
                           p_chosen.source if p_chosen is not None else "", level="product")
        seg.record_fetch(self.conn, rcept, status, source, seg.fetch_detail(chosen, basis, status, product))
        return True

    def _first_year(self, parsed, corp, fy, q) -> int | None:
        """The calendar year a report's period starts in (its name's period end
        less the months it covers: 3 per quarter, a short fiscal year's own
        length for its annual report), for the business section's columns."""
        if not parsed:
            return None
        months = self._year_months(corp, fy) if q == 4 else 3 * q
        return (parsed[1] * 12 + parsed[2] - months) // 12

    def _year_months(self, corp, fy) -> int:
        """The length of a fiscal year in months: a short year's own
        (fiscal_period), else 12."""
        row = self.conn.execute("SELECT months FROM fiscal_period WHERE corp_code = ? AND fiscal_year = ?",
                                (corp, fy)).fetchone()
        return row[0] if row and row[0] else 12

    def _segment_revenue(self, corp, fy, q, rcept) -> tuple:
        """("ok", the revenue row the receipt's segments are checked against),
        ("wait", None) while the receipt's financials are not in, or
        ("na", None) for a filer with no revenue to check against."""
        # The receipt's own financials must be in: a correction whose statements
        # DART has not loaded yet is still pending in fin_fetch, and checking its
        # segment table against the *previous* version's revenue would settle a
        # false mismatch for good (review_codex 2 P1). The revenue is the one
        # stored for this receipt (fin_fetch.src_rcept_no; an attachment-only
        # correction points at the original).
        ff = self.conn.execute("SELECT status, src_rcept_no FROM fin_fetch WHERE rcept_no = ?", (rcept,)).fetchone()
        if ff is None or ff["status"] == "awaiting_correction":
            # Not in yet, or the API still serves the original's statements for
            # this correction: checking the correction's segment table against
            # the original's revenue would settle a false result for good
            # (review_codex 4 P1). An attachment-only correction is "ok" with the
            # original's receipt and goes ahead.
            return "wait", None
        rev = None
        if ff["src_rcept_no"]:
            rev = self.conn.execute(
                "SELECT value_q, value_ytd, fs_div FROM fin_std WHERE corp_code = ? AND fiscal_year = ? "
                "AND fiscal_q = ? AND metric = 'revenue' AND rcept_no = ?", (corp, fy, q, ff["src_rcept_no"])).fetchone()
        if rev is not None:
            return "ok", rev
        na = self.conn.execute(
            "SELECT 1 FROM fin_issue WHERE corp_code = ? AND fiscal_year = ? AND fiscal_q = ? "
            "AND kind = 'revenue_na'", (corp, fy, q)).fetchone()
        return ("na" if na else "wait"), None

    def _is_recent(self, member) -> bool:
        return (self.today - _dt.date.fromisoformat(member["rcept_dt"][:10])).days <= RECENT_FILING_DAYS

    def _cache_dir(self) -> str:
        return getattr(self.client, "cache_dir", None) or paths.DART_CACHE_DIR

    def _period_matches(self, rows, corp, fy, reprt) -> bool:
        """Whether the reply's receipt belongs to the wanted period (an unknown
        or missing receipt is accepted); asked for every filer."""
        src = fin.source_receipt(rows)
        if src is None:
            return True
        row = self.conn.execute("SELECT bsns_year, reprt_code FROM filing WHERE rcept_no = ?", (src,)).fetchone()
        return row is None or (row[0] == fy and row[1] == reprt)

    def _universe(self) -> list[str]:
        """The Universe's KOSPI/KOSDAQ codes in its table order: the caller's, else the cache file's."""
        return list(self.universe_codes) if self.universe_codes is not None else universe_priority()

    def _rank(self, stocks: set):
        """Position of a stock in the backfill order. Built once per run; the
        KRX market-cap file is asked for only when a pending stock is outside
        the Universe list (review_agy M1)."""
        if self.priority is not None:
            order = list(self.priority)
        else:
            if self._order is None:
                self._order = self._universe()
            if not self._order_has_caps and not stocks <= set(self._order):
                self._order = self._order + market_cap_priority(set(self._order))
                self._order_has_caps = True
            order = self._order
        pos = {code: i for i, code in enumerate(order)}
        n = len(pos)
        return lambda stock: pos.get(stock, n)


_attachment_only = fil.is_attachment_only


def api_years(members, fiscal_year: int, fiscal_month: int) -> list[int]:
    """The ``bsns_year`` values to ask the financial API for, in order. DART's
    is the calendar year in which the reported period ends (checked 2026-11-26
    on March / June year-end filers: "분기보고서 (2026.06)" of the year ending
    2027-03 is bsns_year 2026), so the report name gives it directly; without
    a name (a stub filing), the fiscal year and the one before."""
    for m in sorted(members, key=lambda m: m["rcept_no"], reverse=True):
        parsed = fil.parse_report_name(m.get("report_nm") or "")
        if parsed:
            return [parsed[1]]
    return [fiscal_year] if fiscal_month == 12 else [fiscal_year, fiscal_year - 1]


def universe_priority() -> list[str]:
    """The Universe cache's KOSPI/KOSDAQ stock codes in the Trading Universe
    table's order (KOSPI by market cap, then KOSDAQ by market cap; user direction
    2026-11-26 -- before, both markets were merged by market cap, plan 11-3-3)."""
    try:
        with open(paths.UNIVERSE_CACHE_FILE, encoding="utf-8") as f:
            rows = json.load(f)
        out, seen = [], set()
        for r in rows:
            if isinstance(r, dict) and r.get("market") in ("KOSPI", "KOSDAQ") and r.get("ticker"):
                code = str(r["ticker"]).zfill(6)
                if code not in seen:
                    seen.add(code)
                    out.append(code)
        return out
    except (OSError, ValueError, TypeError):
        logger.info("DART priority: no Universe cache", exc_info=True)
        return []


def market_cap_priority(seen: set) -> list[str]:
    """Every other KRX stock by its latest market cap (one download of the KRX file)."""
    try:
        from data.listing import _fetch_recent_marcaps
        _day, caps = _fetch_recent_marcaps()
        return [c for c, _ in sorted(caps.items(), key=lambda kv: -(kv[1] or 0)) if c not in seen]
    except Exception:
        # kept broad: the KRX market-cap file is optional ordering input; any failure keeps the Universe order.
        logger.warning("DART priority: market caps unavailable", exc_info=True)
        return []
