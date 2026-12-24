"""server/weekly_state.py — Trading History's 주간 수익률 (docs/ui.md 8.221): the lots' weekly returns, computed
in a worker thread when they are out of date and kept in memory for every browser. The server asks at its start
and every minute (app.py weekly_loop, docs/ui.md 8.240), so the sub-tab opens on a finished result.

Out of date: never computed, the trades changed (a KIS import, 거래 추가), or a newer session has settled
since -- KRX's at 16:00 KST, and the US one when a US ticker is in the trades (services.weekly_returns
settled_days). A result with tickers whose closes failed, and a failed computation, are tried again after
RETRY, not sooner (each failure in a row doubles the wait, up to RETRY_MAX). GET /api/history/weekly answers at once with what there is and starts the computation behind it;
the "weekly" notice tells the page when it is done. The trades are only read (trade_db.load_all_trades):
nothing is written to portfolio.db.

The held lots end at Trading History's live prices (docs/ui.md 8.227): `view` values the result again at
the quotes HistoryState read last, without a fetch. The page asks again at every "history" notice, which
a changed quote sends each minute.
"""
from __future__ import annotations

import datetime as _dt
import logging
import threading

import trade_db
from services import weekly_returns as svc

logger = logging.getLogger(__name__)

_KEY_FIELDS = ("id", "ticker", "buy_date", "qty", "buy_price", "buy_amount", "sell_date", "sell_qty", "sell_amount")


class WeeklyState:
    # A result with tickers whose closes failed, or a computation that failed, is tried again after this
    # (code review/codex.md 2026-12-21 #7, #8): a passing KIS error is not kept until the next close, and a
    # lasting one is not retried at every notice.
    RETRY = _dt.timedelta(minutes=10)
    RETRY_MAX = _dt.timedelta(hours=1)     # the server asks day and night: a lasting failure backs off

    def __init__(self, clock=None, load_trades=None, build=None, settled=None, quotes=None):
        from data_fetcher import now_kst
        self._clock = clock or now_kst
        self._load_trades = load_trades or trade_db.load_all_trades
        self._build = build or svc.build_view
        self._settled = settled or svc.settled_days
        self._quotes = quotes or dict          # {ticker: (price, session day, when read)}
        self._lock = threading.Lock()          # the fields below
        self._run = threading.Lock()           # one computation at a time
        self.version = 0
        self.running = False
        self.error = ""
        self.result: dict | None = None
        self._inputs = None                    # the trades and closes of `result`
        self._key = None                       # what `result` was computed from
        self._retry_at: _dt.datetime | None = None   # a failure's (or failed tickers') next try
        self._failures = 0                     # failures in a row

    def notice(self) -> dict:
        with self._lock:
            return {"type": "weekly", "version": self.version, "running": self.running, "error": self.error}

    def view(self) -> dict:
        with self._lock:
            out = {"version": self.version, "running": self.running, "error": self.error, "result": self.result}
            inputs = self._inputs
        quotes = self._quotes()
        if inputs is not None and quotes:
            try:
                out["result"] = svc.live_view(inputs, quotes)
            except Exception:
                # boundary: the result at the closes is still right.
                logger.exception("weekly returns: the live prices could not be applied")
        return out

    def _key_of(self, trades: list[dict], now: _dt.datetime) -> tuple:
        rows = tuple(sorted(tuple(str(t.get(f, "")) for f in _KEY_FIELDS) for t in trades))
        return rows, self._settled(trades, now)

    def due(self) -> bool:
        """True when the page should get a new computation: none yet, its trades or settled closes are not
        the result's, or the retry time of a failure (or of failed tickers) has come. False while one runs,
        and after a failed computation until its retry time. A portfolio.db that cannot be read is due
        (compute says why)."""
        now = self._clock()
        with self._lock:
            if self.running:
                return False
            key, retry_at, failed = self._key, self._retry_at, bool(self.error)
        if retry_at is not None:
            if now >= retry_at:
                return True
            if failed:          # a failed computation waits for its retry time whatever else changed
                return False
            # Failed tickers wait for the retry time too, but new trades are computed at once.
        try:
            return key is None or self._key_of(self._load_trades(), now) != key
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
            now = self._clock()
            try:
                trades = self._load_trades()
                key = self._key_of(trades, now)
                result = self._build(trades, now)
                error = ""
            except Exception as e:
                # boundary: a server worker -- the page shows the error and the last result stays.
                logger.exception("weekly returns failed")
                key, result, error = None, None, f"{type(e).__name__}: {e}"
            with self._lock:
                if result is not None:
                    self._inputs = result.pop("inputs", None)
                    self.result, self._key = result, key
                self.error = error
                failed = bool(error) or bool(result and result.get("errors"))
                self._failures = self._failures + 1 if failed else 0
                wait = min(self.RETRY * 2 ** min(self._failures - 1, 8), self.RETRY_MAX) if failed else None
                self._retry_at = now + wait if wait else None
                self.running = False
                self.version += 1
            return True
        finally:
            self._run.release()
