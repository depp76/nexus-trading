"""threads/chart_threads.py — the MA chart window's thread: StockMaThread (a
stock's MA chart). The index MA dialog's IndexMaThread / index_regimes were
removed on 2026-12-12 (code review P2: no caller).

Split out of threads/fetch_threads.py on 2026-12-03 (code review gemini.md #1).
Since 2026-12-17 (web migration step 1, roadmap 4-1) the work is
services/chart.py (Qt-free, shared with the web server); the helpers are
re-exported for the callers and tests that import them from here.
"""
from PyQt6.QtCore import QThread, pyqtSignal

from services import chart as _svc
from services.chart import held_buys, kr_bar_is_provisional, stock_chart_overlays  # noqa: F401 - re-exported


class StockMaThread(QThread):
    """Background thread: one stock's MA chart (services.chart.load_stock_chart)."""
    # ticker, name, df|None, error, investor_data, market, change_mode, overlays, buys --
    # market / change_mode echo the constructor args so slots can be plain bound
    # methods instead of closures capturing per-request context (CLAUDE.md threads
    # rule); overlays are the strategy's chart lines (stock_chart_overlays), buys
    # the purchases still held (held_buys).
    finished = pyqtSignal(str, str, object, str, list, str, str, object, object)

    def __init__(self, ticker, name, market, change_mode='pct', variant=None):
        super().__init__()
        self.ticker = ticker
        self.name = name
        self.market = market
        self.change_mode = change_mode
        self.variant = variant      # the strategy variant whose chart lines to draw (None: default)

    def run(self):
        got = _svc.load_stock_chart(self.ticker, self.market, self.variant)
        self.finished.emit(self.ticker, self.name, got.df, got.error, got.side, self.market, self.change_mode,
                           got.overlays, got.buys)
