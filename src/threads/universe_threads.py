"""threads/universe_threads.py — the Trading Universe's threads: the full load
(AllDataFetchThread), the 60-second lightweight quote refresh
(UniverseLightweightFetchThread), one added stock (SingleStockFetchThread) and
the ticker check of the trade-edit dialog (TickerValidateThread).

Split out of threads/fetch_threads.py on 2026-12-03 (code review gemini.md #1).
Since 2026-12-17 (web migration step 1, roadmap 4-1) the work itself is
services/universe.py, Qt-free, shared with the web server: each thread here runs
one of its functions and emits what it returns. The helpers are re-exported for
the callers and tests that import them from here.
"""
import logging

from PyQt6.QtCore import QThread, pyqtSignal

from data_fetcher import ATR_PERIOD
from services import universe as _svc
from services.universe import (  # noqa: F401 - re-exported (moved to services.universe, 2026-12-17)
    CHANGES_WORKERS,
    DEFAULT_UNIVERSE_MARKETS,
    REVERSAL_ROWS_PER_TICK,
    UNIVERSE_MARKET_SIZES,
    _apply_quote,
    _copy_stand_ins,
    _has_kr3y,
    _merge_market_rows,
    _new_quote_day,
    _on_stand_ins,
    _quote_day_settled,
    _quote_sources,
    _recheck_failed,
    _reversal_due,
    _stand_ins,
    _usable_price,
)

logger = logging.getLogger(__name__)


class SingleStockFetchThread(QThread):
    """One stock for the Universe without blocking the UI (services.universe.fetch_single).

    finished(result | None, error, ticker): the requested ticker is echoed so
    callers that fan out several lookups can tell the results apart in a bound
    method slot."""
    finished = pyqtSignal(object, str, str)

    def __init__(self, market, ticker):
        super().__init__()
        self.market = market
        self.ticker = ticker

    def run(self):
        result, error = _svc.fetch_single(self.market, self.ticker)
        self.finished.emit(result, error, self.ticker)


class AtrHistoryThread(QThread):
    """The last year of a row's ATR%(period) for its chart window
    (services.universe.atr_chart; docs/ui.md 8.177, 8.181).

    finished(data | None, error, ticker, serial): the ticker and the request's
    serial are echoed so the slot needs no closure and can tell this answer from
    an earlier request's."""
    finished = pyqtSignal(object, str, str, int)

    def __init__(self, ticker, serial=0, period=ATR_PERIOD):
        super().__init__()
        self.ticker = ticker
        self.serial = serial
        self.period = period

    def run(self):
        data, error = _svc.atr_chart(self.ticker, self.period)
        self.finished.emit(data, error, self.ticker, self.serial)


class TickerValidateThread(QThread):
    """Resolve a ticker's display name for TradeEntryDialog without blocking the UI
    (services.universe.validate_ticker)."""
    finished = pyqtSignal(bool, str, str)  # is_valid, company, error

    def __init__(self, market, ticker):
        super().__init__()
        self.market = market
        self.ticker = ticker

    def run(self):
        self.finished.emit(*_svc.validate_ticker(self.market, self.ticker))


class AllDataFetchThread(QThread):
    """The full Universe load (services.universe.load_universe)."""
    market_loaded = pyqtSignal(str, list)
    market_progress = pyqtSignal(str, int, int)
    finished_all = pyqtSignal(list)
    # (reason, failed parts) just before finished_all when any part --
    # "Indices" or one of the markets -- raised or came back empty, so the
    # tab can keep its previous rows for those parts (docs/ui.md 8.8).
    failed = pyqtSignal(str, list)

    def __init__(self, markets=DEFAULT_UNIVERSE_MARKETS, include_indices: bool = True):
        """`markets`: which of UNIVERSE_MARKET_SIZES to fetch; `include_indices`
        False for a market switched on after a refresh (only its rows)."""
        super().__init__()
        self.markets = tuple(m for m in UNIVERSE_MARKET_SIZES if m in set(markets))
        self.include_indices = include_indices

    def run(self):
        rows, failed = _svc.load_universe(self.markets, self.include_indices,
                                          on_progress=self.market_progress.emit,
                                          on_part=self.market_loaded.emit)
        if failed:
            self.failed.emit(_svc.failed_parts_text(failed), failed)
        self.finished_all.emit(rows)


class IndexMembersThread(QThread):
    """The members behind the index rows' PER / PBR for markets that are switched
    off (services.universe.index_members; docs/ui.md 8.131).
    finished_all({market: rows}): [] for a market that failed."""
    finished_all = pyqtSignal(dict)

    def __init__(self, markets):
        super().__init__()
        self.markets = tuple(markets)

    def run(self):
        self.finished_all.emit(_svc.index_members(self.markets))


class UniverseLightweightFetchThread(QThread):
    """The 60-second quote refresh (services.universe.refresh_quotes)."""
    finished_all = pyqtSignal(list)
    status_message = pyqtSignal(str)  # short progress text for the shown tab's footer row
    # Emitted just before finished_all when the tick fetched nothing usable:
    # an exception, or no quote at all for the tickers it asked for (the
    # collectors return {} on a network failure instead of raising). A tick
    # that gets some quotes is not a failure. (docs/ui.md 1.10 / 8.7)
    failed = pyqtSignal(str)

    def __init__(self, current_data: list):
        super().__init__()
        # Shallow per-item copy is enough: the refresh only reassigns top-level keys
        # (price/changes/usd_price) on each item, never mutates nested values
        # in place — a full deepcopy of ~hundreds of nested "changes" dicts
        # every 60s tick is unnecessary work.
        self.current_data = [dict(item) for item in current_data]

    def run(self):
        error = _svc.refresh_quotes(self.current_data, on_status=self.status_message.emit)
        if error:
            self.failed.emit(error)
        self.finished_all.emit(self.current_data)
