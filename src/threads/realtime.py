"""threads/realtime.py — RealtimePriceThread (Phase 3-1 split)

Split out from: main.py L176-198 (2026-08-29 feat/3-1-modularize). Since
2026-12-17 (web migration step 3, roadmap 4-1) the work is
services.account.fetch_realtime_prices, shared with the web server.
"""
import logging

from PyQt6.QtCore import QThread, pyqtSignal

from services import account as _svc

logger = logging.getLogger(__name__)


class RealtimePriceThread(QThread):
    # (prices, complete): every quote that came back, and False when this
    # request also emitted `failed`. A partial result (KR quotes in, the US
    # call failed) is still applied, but must not clear the failure the
    # same request reported (review_codex.md C12).
    prices_fetched = pyqtSignal(dict, bool)
    status_message = pyqtSignal(str)  # short progress text for the shown tab's footer row
    # Emitted before prices_fetched when a market asked for gave nothing
    # usable: an exception, or no quote at all for that market's tickers
    # (docs/ui.md 8.8). Single tickers missing from an answer are not a
    # failure (a halted or delisted name has no quote).
    failed = pyqtSignal(str)

    def __init__(self, kr_tickers, us_tickers):
        super().__init__()
        self.kr_tickers = kr_tickers
        self.us_tickers = us_tickers

    def _fetch_kr(self) -> dict:
        return _svc.fetch_kr_live(self.kr_tickers, self.status_message.emit)

    def _fetch_us(self) -> dict:
        """US quotes converted to KRW."""
        return _svc.fetch_us_live(self.us_tickers, self.status_message.emit)

    def run(self):
        prices, error = _svc.fetch_realtime_prices(self.kr_tickers, self.us_tickers,
                                                   fetch_kr=self._fetch_kr, fetch_us=self._fetch_us)
        if error:
            self.failed.emit(error)
        self.prices_fetched.emit(prices, not error)
