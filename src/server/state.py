"""server/state.py — the server's one copy of the Universe rows.

Every browser reads the same rows; only the minute loop (app.py) writes them. The
full load and the tick are the desktop's (services.universe): load_universe at
start, then refresh_quotes every minute. A tick still running when the next minute
comes is skipped, not stacked. A failed part of a full load keeps the rows it had
(docs/ui.md 8.8); a failed tick keeps the rows and records the error.

The full load runs again, as the desktop's auto tick does (UniverseTab.auto_update_tick):
every minute while there are no rows, FULL_RETRY_S after a load that missed a part
(indices alone used to count as loaded, and KOSPI / KOSDAQ never came), and at the
first tick of a new day (the members and the daily indicators move with the day).

The index rows' PER / PBR are summed here as on the desktop (services.index_valuation,
UniverseTab._value_indices): from the rows of a market that is on, from the members
fetched for one that is off (refresh_index_members: hourly, ten minutes after a
failure, docs/ui.md 8.131).

Two locks: `_lock` is held over a whole load or tick (network inside) so they never
overlap; `_state_lock` only over the fields snapshot() reads, so a reader gets one
consistent set and never iterates a dict a worker is writing (code review 2026-12-17).
"""
import datetime as _dt
import logging
import threading

from services import universe as svc
from services.index_valuation import INDEX_MEMBERS, MIN_MEMBERS, apply_index_valuation, member_count

logger = logging.getLogger(__name__)


class UniverseState:
    FULL_RETRY_S = 600              # a full load that missed a part is tried again this much later
    INDEX_MEMBERS_S = 3600          # a switched-off market's members are fetched again after an hour,
    INDEX_MEMBERS_RETRY_S = 600     # or after ten minutes when that failed

    def __init__(self, markets=svc.DEFAULT_UNIVERSE_MARKETS, clock=_dt.datetime.now):
        self.markets = tuple(markets)
        self.rows: list = []
        self.updated_at: _dt.datetime | None = None
        self.error: str = ""          # the load's and the tick's, joined
        self.version = 0              # +1 whenever rows change: what the WebSocket announces
        self.loaded = False           # a full load has given rows
        self._clock = clock
        self._lock = threading.Lock()         # one load / tick at a time
        self._state_lock = threading.Lock()   # the fields below and above, never held over I/O
        self._progress: dict = {}
        self._load_error = ""
        self._tick_error = ""
        self._full_day: _dt.date | None = None        # the day of the last full load without a failed part
        self._retry_at: _dt.datetime | None = None    # when a load that missed a part is tried again
        self._members_lock = threading.Lock()         # one members fetch at a time
        self._index_members: dict = {}
        self._index_members_due: dict = {}

    def snapshot(self) -> dict:
        """What GET /api/universe answers (before to_jsonable)."""
        with self._state_lock:
            return {"rows": self.rows, "version": self.version, "loaded": self.loaded,
                    "updated_at": self.updated_at, "error": self.error, "markets": list(self.markets),
                    "progress": dict(self._progress)}

    def notice(self) -> dict:
        """What the WebSocket announces: the rows' version and the error text. A browser
        asks for the rows again when either differs from what it shows, so a failure and
        a recovery reach it even when no row changed."""
        with self._state_lock:
            return {"type": "universe", "version": self.version, "error": self.error}

    def _on_progress(self, part: str, done: int, total: int) -> None:
        with self._state_lock:
            self._progress[part] = [done, total]

    def full_load(self) -> bool:
        """The whole Universe (indices + markets); True when the rows changed.
        Skipped (False) while another load or tick runs."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            return self._full_load()
        finally:
            self._lock.release()

    def _full_load(self) -> bool:
        started = self._clock()
        try:
            rows, failed = svc.load_universe(self.markets, include_indices=True, on_progress=self._on_progress)
        finally:
            with self._state_lock:
                self._progress = {}
        if failed:
            self._retry_at = started + _dt.timedelta(seconds=self.FULL_RETRY_S)
        else:
            self._retry_at, self._full_day = None, started.date()
        with self._state_lock:
            self._load_error = svc.failed_parts_text(failed) if failed else ""
            if rows:
                self._tick_error = ""
            self._join_errors()
            if not rows:                # nothing came: the rows and their time stay as they are
                return False
            if failed and self.rows:
                rows = _keep_failed_parts(self.rows, rows, failed, self.markets)
            self.rows = self._valued(rows)
            self.loaded = True
            self._changed()
            return True

    def _full_load_due(self, now: _dt.datetime) -> bool:
        if not self.loaded:
            return True
        if self._retry_at is not None:
            return now >= self._retry_at
        return self._full_day is not None and now.date() != self._full_day

    def tick(self) -> bool:
        """The minute's step: the quote refresh, or the full load when one is due (no
        rows yet, a part missed FULL_RETRY_S ago, a new day). True when the rows
        changed; False when skipped or failed."""
        if not self._lock.acquire(blocking=False):
            logger.info("Universe tick skipped: the previous one is still running")
            return False
        try:
            if self._full_load_due(self._clock()):
                return self._full_load()
            with self._state_lock:
                rows = [dict(r) for r in self.rows]
            error = svc.refresh_quotes(rows)
            with self._state_lock:
                self._tick_error = error
                self._join_errors()
                if error:
                    return False
                self.rows = self._valued(rows)
                self._changed()
                return True
        finally:
            self._lock.release()

    def refresh_index_members(self) -> bool:
        """Fetch the members of the index markets that are switched off and due, and sum
        the index rows again; True when a row changed. Skipped while one is running."""
        if not self._members_lock.acquire(blocking=False):
            return False
        try:
            now = self._clock()
            due = [m for m in INDEX_MEMBERS.values()
                   if m not in self.markets and now >= self._index_members_due.get(m, now)]
            if not due:
                return False
            for m in due:
                self._index_members_due[m] = now + _dt.timedelta(seconds=self.INDEX_MEMBERS_RETRY_S)
            fetched = svc.index_members(due)
            with self._state_lock:
                for m, rows in fetched.items():
                    if rows:                    # a failed market keeps its last members
                        self._index_members[m] = rows
                        self._index_members_due[m] = self._clock() + _dt.timedelta(seconds=self.INDEX_MEMBERS_S)
                if not self.rows:
                    return False
                rows = self._valued(self.rows)
                if all(a is b or a == b for a, b in zip(rows, self.rows)):
                    return False
                self.rows = rows
                self._changed()
                return True
        finally:
            self._members_lock.release()

    # --- under _state_lock ---
    def _valued(self, rows: list) -> list:
        """`rows` with the index rows' PER / PBR summed (UniverseTab._value_indices).
        The index rows are copies: a reader may still hold the ones in `rows`."""
        rows = [dict(r) if r.get("is_index") else r for r in rows]
        members = {}
        for m in INDEX_MEMBERS.values():
            if m not in self.markets:
                members[m] = self._index_members.get(m, [])
            elif member_count(rows, m) < MIN_MEMBERS and self._index_members.get(m):
                members[m] = self._index_members[m]
        apply_index_valuation(rows, members)
        return rows

    def _join_errors(self) -> None:
        self.error = "; ".join(e for e in (self._load_error, self._tick_error) if e)

    def _changed(self) -> None:
        self.version += 1
        self.updated_at = self._clock()


def _keep_failed_parts(old: list, new: list, failed: list, markets) -> list:
    """`new` plus the old rows of the parts that failed this time ("Indices" or a
    market), indices first and the markets in display order."""
    def part(row):
        return "Indices" if row.get("is_index") else row.get("market")
    failed = set(failed)
    rows = [r for r in new if part(r) not in failed] + [r for r in old if part(r) in failed]
    order = {name: i for i, name in enumerate(("Indices", *markets))}
    return sorted(rows, key=lambda r: order.get(part(r), len(order)))
