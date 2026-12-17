"""data/recovery.py — forget the failures the data layer remembers.

Called when the network is back after a time without it (services.network,
server/state.py): the failures it remembers then are not the sources' own. Kept out
of the modules it clears so none of them imports another for it; nothing in data/
imports this module.
"""
import logging

from data import history, listing, quotes
from data.collectors import naver

logger = logging.getLogger(__name__)


def forget_network_failures() -> None:
    """Forget the quote providers' failures, the Naver daily-bar breaker, the empty-history
    memo and the day's listings (an empty listing is kept 30 minutes; the good ones are
    asked again once, which is one request each)."""
    quotes.reset()
    naver._DAILY_BREAKER.reset()
    history._EMPTY_AT.clear()
    listing.get_stock_listing.cache_clear()
    listing._get_listing_with_norm.cache_clear()
    logger.info("Forgot the data layer's remembered failures")
