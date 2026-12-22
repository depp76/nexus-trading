"""One night's collection of news titles into news.db (docs/news_llm_plan.md 4.2). No schedule here: the
server's is services/news_sync.py.

First every stock's new span (at most FIRST_CALLS calls each, so one busy stock does not hold the others
back), then what is unfinished, the newest first. Pages are PAUSE_S apart and go through KIS's one pace
with the server's other calls. A refused rate limit ends the night; ERRORS_TO_STOP stocks failing in a
row do too (the network, KIS down). Everything got until then is saved.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import paths
from data.collectors import kis
from data.news import kis_titles as kt
from data.news.store import NewsStore

logger = logging.getLogger(__name__)

FIRST_CALLS = 10
STOCK_CALLS = 400            # a stock and a night, the backlog included
ERRORS_TO_STOP = 5
_LOCK = threading.Lock()


@dataclass
class SyncResult:
    """`status`: done (nothing left), partial (time, a failed stock or a stock's calls ran out: the next
    night goes on), stopped (the rate limit or failures in a row), cancelled, skipped (a run is under
    way), not_allowed, disabled. `waiting`: spans still unfinished."""
    status: str
    stocks: int = 0
    calls: int = 0
    new: int = 0
    waiting: int = 0
    error: str = ""


def run_sync(codes, *, mark: datetime, window_start: datetime, keep_from: datetime, stop=None, fetch=None,
             sleep=None, path: str | None = None) -> SyncResult:
    """Collects the titles of `codes` (in this order) received up to `mark`. `stop()` is asked before
    every call: "" goes on, "deadline" / "cancelled" end the run. Titles received before `keep_from`
    are forgotten first."""
    if not kt.allowed():
        return SyncResult("not_allowed", error=f"{kt.ALLOW_ENV} is not 1")
    if kis.kis_disabled_reason():
        return SyncResult("disabled", error=kis.kis_disabled_reason())
    if not _LOCK.acquire(blocking=False):
        return SyncResult("skipped", error="a collection is under way")
    try:
        with NewsStore(path) as store:
            return _run(store, list(dict.fromkeys(codes)), mark, window_start, keep_from, stop or (lambda: ""),
                        {"fetch": fetch or kt.fetch_page, "sleep": sleep or time.sleep})
    finally:
        _LOCK.release()


def _run(store, codes, mark, window_start, keep_from, stop, how) -> SyncResult:
    run_id = store.start_run(mark)
    out = SyncResult("failed", error="internal error")
    failures = 0
    asked: set = set()
    failed: set = set()                               # tonight: not asked again until the next run

    def walk(span, max_calls: int) -> str:
        """Goes on with one span; why the whole run must end ("" when it need not)."""
        nonlocal failures
        before = span.progress.calls
        if out.calls:
            how["sleep"](kt.PAUSE_S)                  # between stocks as between pages

        def save(titles, progress):
            out.new += store.save_page(span, titles, progress)
        why = ""
        try:
            p = kt.collect(span.code, span.start, span.progress, max_calls=max_calls, on_page=save,
                           stop=lambda: bool(stop()), **how)
        except kt.RateLimited as e:
            p, why = span.progress, str(e)
        asked.add(span.code)
        out.calls += p.calls - before
        if p.error:
            store.save_progress(span, p)
            failures += 1
            failed.add(span.code)
            logger.warning("News titles of %s: %s", span.code, p.error)
            if failures >= ERRORS_TO_STOP:
                why = f"{failures} stocks failed in a row: {p.error}"
        elif p.calls > before:
            failures = 0
        return why

    try:
        store.purge(keep_from)
        store.clip(window_start)
        why, used = "", {}
        for code in codes:
            why = stop() or why
            if why:
                break
            span = store.open_span(code, window_start, mark)
            if span.progress.status == "partial":
                before = span.progress.calls
                why = walk(span, FIRST_CALLS)
                used[code] = span.progress.calls - before
                if why:
                    break
        if not why:
            wanted = set(codes)
            rank = {c: i for i, c in enumerate(codes)}
            # The newest nights first, and in one night the caller's order.
            for span in sorted(store.unfinished(), key=lambda s: (-s.end.timestamp(), rank.get(s.code, 0))):
                left = STOCK_CALLS - used.get(span.code, 0)
                if span.code not in wanted or left <= 0 or span.code in failed:
                    continue
                why = stop()
                if why:
                    break
                before = span.progress.calls
                why = walk(span, left)
                used[span.code] = used.get(span.code, 0) + span.progress.calls - before
                if why:
                    break
        wanted = set(codes)
        out.waiting = sum(s.code in wanted for s in store.unfinished())
        reason = why or stop()
        if reason in ("cancelled", "deadline"):
            out.status, out.error = ("cancelled" if reason == "cancelled" else "partial"), reason
        elif why:
            out.status, out.error = "stopped", why
        else:
            out.status, out.error = ("partial" if out.waiting else "done"), ""
    finally:
        out.stocks = len(asked)
        store.end_run(run_id, out.status, out.stocks, out.calls, out.new, out.waiting, out.error)
    return out


def last_run() -> dict | None:
    """The newest run's row of news.db (UTC times); None without one. Read-only: /api/health asks it.
    Raises sqlite3.Error when the file cannot be read."""
    if not os.path.exists(paths.NEWS_DB_FILE):
        return None
    conn = sqlite3.connect(Path(paths.NEWS_DB_FILE).as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM run ORDER BY id DESC LIMIT 1").fetchone()
        return None if row is None else dict(row)
    finally:
        conn.close()
