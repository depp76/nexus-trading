"""data/recovery.py — forget the failures the data layer remembers.

Called when the network is back after a time without it (services.network,
server/state.py): the failures it remembers then are not the sources' own. Kept out
of the modules it clears so none of them imports another for it; nothing in data/
imports this module.
"""
import logging
from datetime import datetime

from data import cache, history, listing, market_pulse, quotes, yield_curve
from data.collectors import krx, naver, yahoo

logger = logging.getLogger(__name__)


def forget_network_failures() -> None:
    """Forget the quote providers' failures, the Naver daily-bar breaker, the empty-history
    memo and the day's listings (an empty listing is kept 30 minutes; the good ones are
    asked again once, which is one request each), and the 30-minute cool-downs a start
    without the network leaves: VKOSPI's (KRX, KIS, the series' last check when it read
    nothing), FRED's HY OAS and the Treasury curve's years (code review 2026-12-18), and
    Yahoo's quote breaker, the Yahoo crumb's, the KR 3Y series' and the USD/KRW
    rate's failure stamps (code review/gemini.md 2026-12-19).
    Values already held are kept; only the wait before the next ask goes."""
    quotes.reset()
    naver._DAILY_BREAKER.reset()
    yahoo._QUOTE_BREAKER.reset()
    # Not under _YF_CRUMB_LOCK / _KR3Y_LOCK / _USD_KRW_LOCK: each is held across its
    # fetch, and one name's or one key's write is atomic.
    cache._YF_CRUMB_FAILED_AT = None
    cache._KR3Y_CACHE["failed_at"] = None
    # A stamp long past, not None: a rate without a series and without a stamp counts
    # as fresh (fx._usd_krw_refetch_due), so None would keep a fallback rate for good.
    if cache._USD_KRW_CACHE.get("failed_at") is not None:
        cache._USD_KRW_CACHE["failed_at"] = datetime.min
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
