"""server/dart_state.py — the server's DART auto collection (desktop removal stage A, 2026-12-18).

`DartState` runs services.dart_sync.run_once in the server's loop (server/app.py
`dart_loop`, one run at a time in a worker thread), keeps the page's status line and
cancels the run at shutdown (the run stops at its next report / page boundary;
everything up to the last finished report is committed, so the next run resumes there).

On by default since 2026-12-18 (user decision, after dart.db moved to the Mac mini and the
desktop app was deleted); `NEXUS_DART_SYNC=0` (environment or .env) turns it off -- e.g.
on a machine whose dart.db is a copy, since the daily limit is counted per file and two
collectors with one key would not see each other's calls (deploy/macos/README.md 8).
"""
from __future__ import annotations

import logging
import os
import threading

from services import dart_sync as svc

logger = logging.getLogger(__name__)

ENV = "NEXUS_DART_SYNC"


def enabled_from_env() -> bool:
    """On unless NEXUS_DART_SYNC is set to 0 / false / off / no."""
    return os.environ.get(ENV, "").strip().lower() not in ("0", "false", "off", "no")


class DartState:
    def __init__(self, enabled: bool | None = None, run=None, universe_codes=None):
        """`run(at_start, force, cancel=, on_started=, on_progress=, universe_codes=)` is one
        run (services.dart_sync.run_once by default; tests pass their own);
        `universe_codes()` the Universe's KOSPI/KOSDAQ codes in table order, or None."""
        self.enabled = enabled_from_env() if enabled is None else enabled
        self._run = run or svc.run_once
        self._universe_codes = universe_codes or (lambda: None)
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self.version = 0
        self._view = {"text": "", "tip": "", "tone": "", "limit": ""}
        self._info: dict = {}
        self._progress: tuple | None = None
        self._running = False
        self._last_force = False         # the last run was forced (next_run keeps it across a skip)
        self.last_out: dict | None = None

    # ---- what the page reads ---------------------------------------------------------------

    def notice(self) -> dict:
        """{"type": "dart", "enabled", "version", "running", "text", "tip", "tone", "limit"}."""
        with self._lock:
            return {"type": "dart", "enabled": self.enabled, "version": self.version, "running": self._running,
                    **self._view}

    def _set_view(self, view: dict) -> None:
        """Under _lock: the line, a new version only when it changed."""
        view = {"limit": "", **view}
        if view != self._view:
            self._view = view
            self.version += 1

    # ---- one run -----------------------------------------------------------------------

    def run(self, at_start: bool, force: bool = False) -> dict:
        """One run, blocking (the loop calls it in a worker thread); returns its outcome."""
        if self._cancel.is_set():
            return {"status": "failed", "error": "cancelled", "result": None, "info": None}
        self._idle.clear()
        # The line before this run: a run skipped for another collector's lock keeps it, not the
        # "수집 중" on_started put up meanwhile (gemini.md 2026-12-18 P1).
        with self._lock:
            before = self._view.get("text", "")
            self._last_force = force
        out: dict = {"status": "failed", "error": "internal error", "result": None, "info": None}
        try:
            codes = self._universe_codes()
            out = self._run(at_start, force, cancel=self._cancel, on_started=self._on_started,
                            on_progress=self._on_progress, universe_codes=codes)
        except Exception as e:  # boundary: one run's failure must not leave "수집 중" up for good
            logger.exception("DART auto sync failed")
            out = {"status": "failed", "error": str(e) or type(e).__name__, "result": None, "info": None}
        finally:
            # The outcome first, then idle: wait_idle() returns with the last state in place
            # (gemini.md 2026-12-18 P1).
            with self._lock:
                self._running = False
                self._progress = None
                self.last_out = out
                self._set_view(svc.done_view(out, before))
            self._idle.set()
        status = out.get("status")
        if status not in ("not_due",):
            logger.info("DART auto sync: %s%s", status, f" ({out.get('error')})" if out.get("error") else "")
        return out

    def _on_started(self, info: dict) -> None:
        with self._lock:
            self._running = True
            self._info = info or {}
            self._progress = None
            self._set_view(svc.running_view(self._info, None))

    def _on_progress(self, done, total, msg) -> None:
        with self._lock:
            self._progress = (int(done), int(total), str(msg))
            self._set_view(svc.running_view(self._info, self._progress))

    def next_run(self) -> tuple[float, bool, bool]:
        """(seconds, at_start, force) for the run after the last one."""
        return svc.next_run(self.last_out or {}, forced=self._last_force)

    # ---- shutdown ----------------------------------------------------------------------

    def stop(self) -> None:
        """The server is stopping: the run under way stops at its next boundary, none starts."""
        self._cancel.set()

    def wait_idle(self, timeout: float) -> bool:
        """Wait up to `timeout` s for a run under way to end (after stop()); True when none runs."""
        return self._idle.wait(timeout)

    def is_running(self) -> bool:
        return not self._idle.is_set()
