"""server/news_state.py — the server's nightly collection of news titles (docs/news_llm_plan.md 6).

`NewsState` runs services.news_sync.run_once in a worker thread, asked at every minute's :00 by
server/app.py `news_loop`. Off unless NEXUS_NEWS_KIS=1 (environment or .env, read at the start). No page
shows it yet; /api/health has its last run while it is on.
"""
from __future__ import annotations

import datetime as _dt
import logging
import sqlite3
import threading

from data_fetcher import now_kst
from services import news_sync as svc

logger = logging.getLogger(__name__)


class NewsState:
    def __init__(self, enabled: bool | None = None, rows=None, run=None, clock=None, last_run=None):
        """`rows()` gives the Universe's rows, or None before the first load."""
        self.enabled = svc.allowed() if enabled is None else enabled
        self._rows = rows or (lambda: None)
        self._run = run or svc.run_once
        self._clock = clock or now_kst
        self._read_last = last_run or svc.last_run
        self._cancel = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._last: dict | None = None
        self._read = False               # _last is what news.db says
        self._not_before: _dt.datetime | None = None    # after a try that left no run in news.db
        self._error = ""                 # that try's

    def tick(self) -> None:
        """Tonight's collection when it is due; blocks while it runs (a worker thread's step)."""
        now = self._clock()
        if not self.enabled or self._cancel.is_set() or svc.night_mark(now) is None:
            return
        if self._not_before is not None and now < self._not_before:
            return
        self._idle.clear()
        try:
            if not self._read:
                self._last, self._read = self._read_last(), True
            if not svc.is_due(now, self._last):
                return
            rows = self._rows()
            if not rows:
                return
            self._read, self._error = False, ""
            result = self._run(rows, self._cancel)
            logger.info("News titles: %s, %d stocks, %d calls, %d new, %d waiting%s", result.status, result.stocks,
                        result.calls, result.new, result.waiting, f" ({result.error})" if result.error else "")
            if result.status in ("disabled", "not_allowed"):      # nothing changes by asking again tonight
                self._hold(_dt.datetime.combine(now.date(), svc.END), result.status)
            elif result.status == "skipped":
                self._hold(now + _dt.timedelta(seconds=svc.RETRY_S), result.status)
            self._last, self._read = self._read_last(), True
        except Exception as e:
            # boundary: a bug or a listing that failed is tried again later, not every minute.
            logger.exception("The news-title collection failed")
            self._read = False
            self._hold(self._clock() + _dt.timedelta(seconds=svc.RETRY_S), type(e).__name__)
        finally:
            self._idle.set()

    def _hold(self, until: _dt.datetime, error: str) -> None:
        self._not_before, self._error = until, error

    def health(self) -> dict:
        """What /api/health says: no stock is named."""
        last, error = self._last, self._error
        if not self._read:
            try:
                last = self._read_last()
                if not self.is_running():             # a run under way changes it
                    self._last, self._read = last, True
            except sqlite3.Error as e:
                last, error = None, type(e).__name__
        keys = ("mark", "status", "started_at", "ended_at", "stocks", "calls", "new_titles", "waiting")
        return {"running": self.is_running(), "last_run": {k: last[k] for k in keys} if last else None,
                "error": error}

    def stop(self) -> None:
        """The server is stopping: the run under way ends before its next call."""
        self._cancel.set()

    def wait_idle(self, timeout: float) -> bool:
        return self._idle.wait(timeout)

    def is_running(self) -> bool:
        return not self._idle.is_set()
