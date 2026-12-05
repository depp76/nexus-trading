"""Inter-process lock for DART collection (docs/dart_db_plan_2026-11-26.md 6, 11-5).

The lock is a file (``cache/dart/sync.lock``) created with O_EXCL and holding
the owner's pid and start time. A second collector (app, CLI or scheduler) that
finds it skips its run. A lock whose process is gone, or whose owner has not
renewed it for ``STALE_AFTER`` seconds, is taken over (plan 8: stale-lock
recovery). The owner renews it (``refresh``, the ``beat`` time) at most every
``BEAT_EVERY`` seconds while it works, so a run longer than STALE_AFTER keeps
its lock (code review/codex.md 2026-12-06 P1 7: the age used to be counted
from the start, and a live two-hour run lost its lock to a second collector,
which then recorded it as interrupted). A lock without a beat (written before
this) is judged by its start time as before.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time

logger = logging.getLogger(__name__)

STALE_AFTER = 2 * 60 * 60   # seconds without a renewal
BEAT_EVERY = 60             # seconds between renewals


def pid_alive(pid: int) -> bool:
    """Whether process `pid` is running. On Windows os.kill would terminate the
    process, so OpenProcess / GetExitCodeProcess is asked instead.

    The ctypes prototypes are declared: without them a HANDLE comes back as a
    32-bit int and can be truncated on 64-bit Python. A process that exists but
    may not be opened (another account, e.g. a scheduled task run elevated)
    answers ERROR_ACCESS_DENIED and counts as alive, like PermissionError on
    POSIX -- its lock must not be taken over (review_agy H5)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class SyncLock:
    """``acquire()`` -> True when this process now holds the lock; ``release()``
    removes the file only if it is still ours. Usable as a context manager
    (``__enter__`` returns whether the lock was taken)."""

    def __init__(self, path: str, stale_after: float = STALE_AFTER, clock=time.time):
        self.path = path
        self.stale_after = stale_after
        self._clock = clock
        self._token = None
        self._beat_at = 0.0

    def acquire(self) -> bool:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        for _ in range(2):
            now = self._clock()
            token = {"pid": os.getpid(), "started": now, "beat": now, "nonce": os.urandom(4).hex()}
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if not self._reclaim_if_stale():
                    return False
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(token, f)
            self._token = token
            self._beat_at = token["beat"]
            return True
        return False

    def refresh(self) -> None:
        """Renew the lock's beat time (at most every BEAT_EVERY seconds): the
        file is replaced whole, and only while it is still ours. A failed
        write is retried on the next call."""
        if self._token is None:
            return
        now = self._clock()
        if now - self._beat_at < BEAT_EVERY:
            return
        self._beat_at = now
        if self._read() != self._token:
            logger.warning("DART sync lock %s is no longer ours; not renewed", self.path)
            return
        token = {**self._token, "beat": now}
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(token, f)
            os.replace(tmp, self.path)
            self._token = token
        except OSError:
            logger.warning("Could not renew DART sync lock %s", self.path, exc_info=True)
            try:
                os.remove(tmp)
            except OSError:
                pass

    def release(self) -> None:
        if self._token is None:
            return
        try:
            if self._read() == self._token:
                os.remove(self.path)
        except OSError:
            logger.warning("Could not remove DART sync lock %s", self.path, exc_info=True)
        self._token = None

    @property
    def held(self) -> bool:
        return self._token is not None

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _reclaim_if_stale(self) -> bool:
        """Remove the existing lock when its owner is gone or has not renewed it
        for STALE_AFTER seconds."""
        info = self._read()
        try:
            started, pid = float(info.get("beat", info.get("started", 0))), int(info.get("pid", -1))
        except (AttributeError, TypeError, ValueError):
            info = None                 # not a lock this code wrote: judged by the file's age below
        if isinstance(info, dict):
            age = self._clock() - started
            alive = pid_alive(pid)
            if alive and age < self.stale_after:
                return False
            logger.warning("Reclaiming stale DART sync lock (pid %s, alive=%s, age %.0f s)",
                           info.get("pid"), alive, age)
        else:
            # An unreadable lock: a writer may be between O_EXCL and the dump; only
            # take it over when the file itself is old.
            try:
                if self._clock() - os.path.getmtime(self.path) < 60:
                    return False
            except OSError:
                return True
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("Could not remove stale DART sync lock %s", self.path, exc_info=True)
            return False
        return True

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()
