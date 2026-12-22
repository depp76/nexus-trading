"""server/news_state.py — the server's nightly collection of news titles (docs/news_llm_plan.md 6).

`NewsState` runs services.news_sync.run_once in a worker thread, asked at every minute's :00 by
server/app.py `news_loop`. Off unless NEXUS_NEWS_KIS=1 (environment or .env, read at the start). No page
shows it yet; /api/health has its last run while it is on.
"""
from __future__ import annotations

import logging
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

    def tick(self) -> None:
        """Tonight's collection when it is due; blocks while it runs (a worker thread's step)."""
        now = self._clock()
        if not self.enabled or self._cancel.is_set() or svc.night_mark(now) is None:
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
            self._read = False           # whatever happens, the next tick asks news.db
            result = self._run(rows, self._cancel)
            logger.info("News titles: %s, %d stocks, %d calls, %d new, %d waiting%s", result.status, result.stocks,
                        result.calls, result.new, result.waiting, f" ({result.error})" if result.error else "")
        finally:
            self._idle.set()

    def health(self) -> dict:
        """What /api/health says: no stock is named."""
        last = self._last if self._read else self._read_last()
        keys = ("mark", "status", "started_at", "ended_at", "stocks", "calls", "new_titles", "waiting")
        return {"running": self.is_running(), "last_run": {k: last[k] for k in keys} if last else None}

    def stop(self) -> None:
        """The server is stopping: the run under way ends before its next call."""
        self._cancel.set()

    def wait_idle(self, timeout: float) -> bool:
        return self._idle.wait(timeout)

    def is_running(self) -> bool:
        return not self._idle.is_set()
