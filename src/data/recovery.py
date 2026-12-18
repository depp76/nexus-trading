"""data/recovery.py — forget the failures the data layer remembers.

Called when the network is back after a time without it (services.network,
server/state.py): the failures it remembers then are not the sources' own. Kept out
of the modules it clears so none of them imports another for it; nothing in data/
imports this module.
"""
import logging

from data import history, listing, market_pulse, quotes, yield_curve
from data.collectors import krx, naver

logger = logging.getLogger(__name__)


def forget_network_failures() -> None:
    """Forget the quote providers' failures, the Naver daily-bar breaker, the empty-history
    memo and the day's listings (an empty listing is kept 30 minutes; the good ones are
    asked again once, which is one request each), and the 30-minute cool-downs a start
    without the network leaves: VKOSPI's (KRX, KIS, the series' last check when it read
    nothing), FRED's HY OAS and the Treasury curve's years (code review 2026-12-18).
    Values already held are kept; only the wait before the next ask goes."""
    quotes.reset()
    naver._DAILY_BREAKER.reset()
    history._EMPTY_AT.clear()
    listing.get_stock_listing.cache_clear()
    listing._get_listing_with_norm.cache_clear()
    krx._VKOSPI_LAST_FAIL_TS["ts"] = 0.0
    krx._VKOSPI_KIS_FAIL_TS["ts"] = 0.0
    # Not under _VKOSPI_PDF_LOCK: it is held across the fetch, and one key's write is atomic.
    if krx._VKOSPI_PDF_CACHE.get("failed"):
        krx._VKOSPI_PDF_CACHE["checked_at"] = None
    with market_pulse._LOCK:
        market_pulse._HY.pop("retry_at", None)
    with yield_curve._LOCK:
        for state in yield_curve._YEARS.values():
            state.pop("retry_at", None)
    logger.info("Forgot the data layer's remembered failures")
