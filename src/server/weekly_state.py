"""server/weekly_state.py — Trading History's 주간 수익률 (docs/ui.md 8.221): the lots' weekly returns, computed
in a worker thread when the page asks and they are out of date, kept in memory for every browser.

Out of date: never computed, the trades changed (a KIS import, 거래 추가), or a newer session has settled
since. GET /api/history/weekly answers at once with what there is and starts the computation behind it;
the "weekly" notice tells the page when it is done. The trades are only read (trade_db.load_all_trades):
nothing is written to portfolio.db.
"""
from __future__ import annotations

import datetime as _dt
import logging
import threading

import trade_db
from services import weekly_returns as svc

logger = logging.getLogger(__name__)

# A KRX session's close is final after this (data.raw_prices._RAW_SETTLED_KST): the day the result is for
# moves on then, and a page asking afterwards gets the day's closes.
_SETTLED = _dt.time(16, 0)

_KEY_FIELDS = ("id", "ticker", "buy_date", "qty", "buy_price", "buy_amount", "sell_date", "sell_qty", "sell_amount")


def _settled_day(now: _dt.datetime) -> _dt.date:
    return now.date() if now.time() >= _SETTLED else now.date() - _dt.timedelta(days=1)


class WeeklyState:
    def __init__(self, clock=None, load_trades=None, build=None):
        from data_fetcher import now_kst
        self._clock = clock or now_kst
        self._load_trades = load_trades or trade_db.load_all_trades
        self._build = build or svc.build_view
        self._lock = threading.Lock()          # the fields below
        self._run = threading.Lock()           # one computation at a time
        self.version = 0
        self.running = False
        self.error = ""
        self.result: dict | None = None
        self._key = None                       # what `result` was computed from

    def notice(self) -> dict:
        with self._lock:
            return {"type": "weekly", "version": self.version, "running": self.running, "error": self.error}

    def view(self) -> dict:
        with self._lock:
            return {"version": self.version, "running": self.running, "error": self.error, "result": self.result}

    def _key_of(self, trades: list[dict]) -> tuple:
        rows = tuple(sorted(tuple(str(t.get(f, "")) for f in _KEY_FIELDS) for t in trades))
        return rows, _settled_day(self._clock())

    def due(self) -> bool:
        """True when the page should get a new computation: none yet, or its trades or day are not the
        result's. False while one runs. A portfolio.db that cannot be read is due (compute says why)."""
        with self._lock:
            if self.running:
                return False
            key = self._key
        try:
            return key is None or self._key_of(self._load_trades()) != key
        except Exception:
            # boundary: an unreadable portfolio.db is reported by compute(), not here.
            logger.warning("weekly returns: trades unreadable", exc_info=True)
            return True

    def compute(self) -> bool:
        """The computation, in a worker thread (deps.background). False when one was already running."""
        if not self._run.acquire(blocking=False):
            return False
        try:
            with self._lock:
                self.running = True
                self.version += 1
            try:
                trades = self._load_trades()
                key = self._key_of(trades)
                result = self._build(trades, self._clock())
                error = ""
            except Exception as e:
                # boundary: a server worker -- the page shows the error and the last result stays.
                logger.exception("weekly returns failed")
                key, result, error = None, None, f"{type(e).__name__}: {e}"
            with self._lock:
                if result is not None:
                    self.result, self._key = result, key
                self.error = error
                self.running = False
                self.version += 1
            return True
        finally:
            self._run.release()
