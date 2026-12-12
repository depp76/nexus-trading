"""tests/test_hist_cache_size.py -- the history cache holds the largest Trading
Universe (code review 2026-12-12 A).

`data.cache._HIST_CACHE_MAX` is a plain number because `data/` does not import
`threads/`; this test is what keeps it in step with the Universe's size. At
1000 the default Universe (KOSPI 500 + KOSDAQ 700) alone overflowed the cache
and every evicted frame was fetched again inside the 60-second tick."""
from data import cache as dcache
from threads.universe_threads import UNIVERSE_MARKET_SIZES

# Index rows, the held stocks' valuation keys, the MA chart's longer frames and
# the keys of the day before (the lookback start moves at midnight).
MARGIN = 500


def test_the_cache_holds_every_market_of_the_universe_with_room_to_spare():
    largest_universe = sum(UNIVERSE_MARKET_SIZES.values())
    assert dcache._HIST_CACHE_MAX >= largest_universe + MARGIN, (
        f"_HIST_CACHE_MAX={dcache._HIST_CACHE_MAX} does not hold the largest Universe "
        f"({largest_universe} names) plus {MARGIN}: raise it in data/cache.py")
