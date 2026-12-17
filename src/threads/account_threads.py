"""threads/account_threads.py — Trading History's and Total Assets' threads:
the positions' prices and P/L (PositionPriceFetchThread), the KIS 조회
(KisAccountThread), the cash check after it (KisCashThread), the 입출금 장부's
dividend schedules (DividendScheduleThread) and Total Assets' inputs
(AssetTrendThread).

Split out of threads/fetch_threads.py on 2026-12-03 (code review gemini.md #1).
Since 2026-12-17 (web migration step 3, roadmap 4-1) the work itself is
services/account.py, Qt-free, shared with the web server: each thread here runs
one of its jobs or functions and emits what it returns. The helpers are
re-exported for the callers and tests that import them from here.
"""
import logging

from PyQt6.QtCore import QThread, pyqtSignal

from services import account as _svc
from services.account import (  # noqa: F401 - re-exported (moved to services.account, 2026-12-17)
    ASSET_FETCH_WORKERS,
    AssetInputsJob,
    PositionPriceJob,
    _is_price,
    _kis_failed,
    _last_on_or_before,
)

logger = logging.getLogger(__name__)


class PositionPriceFetchThread(PositionPriceJob, QThread):
    """services.account.PositionPriceJob in a thread.

    Signal prices_ready(results, request_id): list of dicts, one per input
    position (``index`` = its position in the input lists), and the
    ``request_id`` the caller passed in, echoed back so the slot can drop a
    stale run's results (review_codex.md C10)."""
    prices_ready = pyqtSignal(list, int)
    status_message = pyqtSignal(str)  # short progress text, forwarded to the shown tab's footer row

    def __init__(self, *args, **kwargs):
        QThread.__init__(self)
        PositionPriceJob.__init__(self, *args, **kwargs)

    def _status(self, text: str) -> None:
        self.status_message.emit(text)

    def run(self):
        self.prices_ready.emit(self.run_job(), self.request_id)


class KisAccountThread(QThread):
    """Trading History's KIS 조회 (services.account.fetch_kis_account, docs/ui.md 8.28).

    finished(result, error): error is "" when the balance came back.
    (Replaces AccountDepositThread, which fetched the deposit alone; that REST call
    used to run on the UI thread, roadmap 6-1c.)"""
    finished = pyqtSignal(object, str)

    def __init__(self, start, parent=None, auto: bool = False, blank_markets=()):
        super().__init__(parent)
        self._start = start
        self._auto = auto
        # KR tickers of saved trades whose market is blank: looked up with the
        # executions' tickers so the tab can fill them in (docs/ui.md 8.55).
        self._blank_markets = set(blank_markets)

    def run(self):
        result, error = _svc.fetch_kis_account(self._start, self._auto, self._blank_markets)
        self.finished.emit(result, error)

    _markets_of = staticmethod(_svc.markets_of)


class KisCashThread(QThread):
    """The cash check after a KIS 조회 (services.account.fetch_kis_cash; docs/ui.md
    8.39, 8.42, 8.43).

    finished(result, error): error is "" when the deposit came back; nothing is
    emitted when the thread was asked to stop."""
    finished = pyqtSignal(object, str)

    def __init__(self, tickers=(), start: str = "", balances: dict | None = None, auto: bool = False):
        super().__init__()
        self._tickers = list(tickers)
        self._start = start
        self._balances = balances
        self._auto = auto

    def run(self):
        got = _svc.fetch_kis_cash(self._tickers, self._start, self._balances, self._auto,
                                  should_stop=self.isInterruptionRequested)
        if got is not None:
            self.finished.emit(*got)


class DividendScheduleThread(QThread):
    """The 입출금 장부's dividend details (services.account.fetch_dividend_schedules,
    docs/ui.md 8.50).

    finished(schedule, error): schedule is ticker -> rows; error is the last
    failure's text ("" when every stock came back)."""
    finished = pyqtSignal(object, str)

    def __init__(self, pay_dates: dict[str, list[str]]):
        super().__init__()
        self._pay_dates = pay_dates

    def run(self):
        got = _svc.fetch_dividend_schedules(self._pay_dates, should_stop=self.isInterruptionRequested)
        if got is not None:
            self.finished.emit(*got)


class AssetTrendThread(AssetInputsJob, QThread):
    """services.account.AssetInputsJob in a thread (docs/ui.md 8.40, 8.44).

    progress(text); finished(result, error): error "" on success; nothing is
    emitted when the thread was asked to stop."""
    progress = pyqtSignal(str)
    finished = pyqtSignal(object, str)

    def _status(self, text: str) -> None:
        self.progress.emit(text)

    def _stopped(self) -> bool:
        return self.isInterruptionRequested()

    def run(self):
        got = self.run_job()
        if got is not None:
            self.finished.emit(*got)
