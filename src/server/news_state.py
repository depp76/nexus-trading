"""server/news_state.py — the server's nightly collection of news titles (docs/news_llm_plan.md 6).

`NewsState` runs services.news_sync.run_once in a worker thread, asked at every minute's :00 by
server/app.py `news_loop`. The page's `계정 ▾` menu turns it on and off (`set_enabled`; app_settings.json
`news/collect`, on when never set) and shows the last run, from the "news" notice; /api/health has the same.
Once the night's collection is over the local LLM labels the new titles and
joins the groups of one event (services.news_sync.label_once).
"""
from __future__ import annotations

import datetime as _dt
import logging
import sqlite3
import threading
from dataclasses import asdict

import app_settings
from data_fetcher import now_kst
from llm.news_labels import LabelResult
from services import news_sync as svc

logger = logging.getLogger(__name__)

DEFAULT_ON = True            # a new on/off setting defaults to on (CLAUDE.md); the tests turn it off


class NewsState:
    def __init__(self, enabled: bool | None = None, rows=None, run=None, clock=None, last_run=None, label=None):
        """`rows()` gives the Universe's rows, or None before the first load. With a `run` of its own (a test)
        nothing is labelled unless `label` is given too."""
        if enabled is None:
            enabled = app_settings.get(app_settings.KEY_NEWS_COLLECT, DEFAULT_ON) is True
        self.enabled = enabled
        self._lock = threading.Lock()                   # enabled, _run_cancel, and _last / _read / _reads together
        self._run_cancel = threading.Event()            # the run under way's: the switch or the shutdown
        self._rows = rows or (lambda: None)
        self._run = run or svc.run_once
        self._label = label or (svc.label_once if run is None else None)
        self._labels: LabelResult | None = None         # the labelling under way, else the last one
        self._labelling = False
        self._labelled: _dt.datetime | None = None      # the night whose titles are all labelled
        self._label_not_before: _dt.datetime | None = None
        self._clock = clock or now_kst
        self._read_last = last_run or svc.last_run
        self._cancel = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._last: dict | None = None
        self._read = False               # _last is what news.db says
        self._reads = 0                  # +1 when a run starts or ends: a read begun before it is out of date
        self._not_before: _dt.datetime | None = None    # after a try that left no run in news.db
        self._error = ""                 # that try's

    def set_enabled(self, on: bool) -> bool:
        """The page's switch: saved first; False, and nothing changed, when it could not be. Off ends a run
        under way before its next call, with what it got kept; on makes tonight's due again."""
        with self._lock:
            if not app_settings.set_value(app_settings.KEY_NEWS_COLLECT, on):
                return False
            if on and not self.enabled:
                self._not_before, self._error, self._label_not_before = None, "", None
            self.enabled = on
            if not on:
                self._run_cancel.set()
        logger.info("News titles: the nightly collection is %s", "on" if on else "off")
        return True

    def tick(self) -> None:
        """Tonight's collection when it is due, then the labels of what it got; blocks while they run (a
        worker thread's step)."""
        self._collect(self._clock())
        self._label_titles(self._clock())

    def _collect(self, now: _dt.datetime) -> None:
        if not self.enabled or self._cancel.is_set() or svc.night_mark(now) is None:
            return
        if self._not_before is not None and now < self._not_before:
            return
        self._idle.clear()
        try:
            if not self._read:
                self._set_last(self._read_last(), True)
            if not svc.is_due(now, self._last):
                return
            rows = self._rows()
            if not rows:
                return
            with self._lock:
                if not self.enabled or self._cancel.is_set():      # turned off since the check above
                    return
                cancel = self._run_cancel = threading.Event()
            self._error = ""
            self._set_last(self._last, False)
            result = self._run(rows, cancel)
            logger.info("News titles: %s, %d stocks, %d calls, %d new, %d waiting%s", result.status, result.stocks,
                        result.calls, result.new, result.waiting, f" ({result.error})" if result.error else "")
            if result.status == "disabled":                       # nothing changes by asking again tonight
                self._hold(_dt.datetime.combine(now.date(), svc.END), result.status)
            elif result.status == "skipped":
                self._hold(now + _dt.timedelta(seconds=svc.RETRY_S), result.status)
            self._set_last(self._read_last(), True)
        except Exception as e:
            # boundary: a bug or a listing that failed is tried again later, not every minute.
            logger.exception("The news-title collection failed")
            self._set_last(self._last, False)
            self._hold(self._clock() + _dt.timedelta(seconds=svc.RETRY_S), type(e).__name__)
        finally:
            self._idle.set()

    def _label_titles(self, now: _dt.datetime) -> None:
        mark = svc.night_mark(now)
        if self._label is None or mark is None or self._labelled == mark or not self._read or not self._last \
                or self._last["status"] not in svc.SETTLED or svc.is_due(now, self._last):
            return
        if self._label_not_before is not None and now < self._label_not_before:
            return
        rows = self._rows()
        with self._lock:
            if not rows or not self.enabled or self._cancel.is_set():
                return
            cancel = self._run_cancel = threading.Event()
        self._labels, self._labelling = LabelResult(), True
        self._idle.clear()
        try:
            got = self._labels = self._label(rows, cancel, self._labels)
            logger.info("News labels: %s, %d titles, %d waiting; stories: %d weeks, %d waiting%s", got.status,
                        got.labelled, got.waiting, got.weeks, got.weeks_waiting,
                        f" ({got.error})" if got.error else "")
            if got.status == "done":
                self._labelled = mark
            elif got.status != "cancelled":           # unavailable, or partial with titles left: not every minute
                self._label_not_before = now + _dt.timedelta(seconds=svc.RETRY_S)
        except Exception as e:
            # boundary: like the collection's; the titles stay as the rules have them.
            logger.exception("Labelling the news titles failed")
            self._labels.status, self._labels.error = "failed", type(e).__name__
            self._label_not_before = self._clock() + _dt.timedelta(seconds=svc.RETRY_S)
        finally:
            self._labelling = False
            self._idle.set()

    def _set_last(self, last: dict | None, read: bool) -> None:
        with self._lock:
            self._last, self._read = last, read
            self._reads += 1

    def _hold(self, until: _dt.datetime, error: str) -> None:
        self._not_before, self._error = until, error

    def notice(self) -> dict:
        return {"type": "news", **self.health()}

    def health(self) -> dict:
        """What /api/health and the notice say: no stock is named."""
        with self._lock:
            last, error, read, reads = self._last, self._error, self._read, self._reads
        if not read:
            try:
                last = self._read_last()
                with self._lock:
                    if self._reads != reads:          # a run ended meanwhile: what it left is newer
                        last = self._last if self._read else last
                    elif not self.is_running():       # a run under way changes it
                        self._last, self._read = last, True
            except (sqlite3.Error, OSError) as e:
                last, error = None, type(e).__name__
        keys = ("mark", "status", "started_at", "ended_at", "stocks", "calls", "new_titles", "waiting")
        labels = self._labels
        return {"enabled": self.enabled, "running": self.is_running() and not self._labelling,
                "labels": None if labels is None else {"running": self._labelling, **asdict(labels)}, "last_run": {k: last[k] for k in keys} if last else None,
                "error": error}

    def stop(self) -> None:
        """The server is stopping: the run under way ends before its next call."""
        with self._lock:
            self._cancel.set()
            self._run_cancel.set()

    def wait_idle(self, timeout: float) -> bool:
        return self._idle.wait(timeout)

    def is_running(self) -> bool:
        return not self._idle.is_set()
