"""server/state.py — the server's one copy of the Universe rows.

Every browser reads the same rows; only the minute loop (app.py) writes them. The
full load and the tick are the desktop's (services.universe): load_universe once at
start (and again while it has not succeeded), then refresh_quotes every minute. A
tick still running when the next minute comes is skipped, not stacked. A failed
part of a full load keeps the rows it had (docs/ui.md 8.8); a failed tick keeps the
rows and records the error.
"""
import datetime as _dt
import logging
import threading

from services import universe as svc

logger = logging.getLogger(__name__)


class UniverseState:
    def __init__(self, markets=svc.DEFAULT_UNIVERSE_MARKETS, clock=_dt.datetime.now):
        self.markets = tuple(markets)
        self.rows: list = []
        self.updated_at: _dt.datetime | None = None
        self.error: str = ""
        self.version = 0              # +1 whenever rows change: what the WebSocket announces
        self.loaded = False           # a full load has given rows
        self._clock = clock
        self._lock = threading.Lock()  # one load / tick at a time
        self._progress: dict = {}

    def snapshot(self) -> dict:
        """What GET /api/universe answers (before to_jsonable)."""
        return {"rows": self.rows, "version": self.version, "loaded": self.loaded,
                "updated_at": self.updated_at, "error": self.error, "markets": list(self.markets),
                "progress": dict(self._progress)}

    def _on_progress(self, part: str, done: int, total: int) -> None:
        self._progress[part] = [done, total]

    def full_load(self) -> bool:
        """The whole Universe (indices + markets); True when the rows changed.
        Skipped (False) while another load or tick runs."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            rows, failed = svc.load_universe(self.markets, include_indices=True, on_progress=self._on_progress)
            if failed and self.rows:
                rows = _keep_failed_parts(self.rows, rows, failed, self.markets)
            if not rows:
                self.error = svc.failed_parts_text(failed) if failed else ""
                return False
            self.rows = rows
            self.loaded = True
            self.error = svc.failed_parts_text(failed) if failed else ""
            self._changed()
            return True
        finally:
            self._progress = {}
            self._lock.release()

    def tick(self) -> bool:
        """The minute's quote refresh; before the first successful full load it is
        that load. True when the rows changed; False when skipped or failed."""
        if not self.loaded:
            return self.full_load()
        if not self._lock.acquire(blocking=False):
            logger.info("Universe tick skipped: the previous one is still running")
            return False
        try:
            rows = [dict(r) for r in self.rows]
            error = svc.refresh_quotes(rows)
            self.error = error
            if error:
                return False
            self.rows = rows
            self._changed()
            return True
        finally:
            self._lock.release()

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
