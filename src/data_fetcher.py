"""data_fetcher.py — Facade module for the data package.

Re-exports the names UI and thread code actually import, so they keep one
import location while `data/` stays free to move things between its layers.
Data access only: no strategy symbols belong here.

This module is the single re-export list (data/__init__.py holds none), and
tests patch the real implementation modules (`data.cache`, `data.history`,
`data.fx`, `data.collectors.*`) rather than names on this facade (roadmap
6-2a). Trimmed on 2026-09-19 from 79 names (most of them private cache
internals nobody outside `data/` used) to the ones below; add a name here
only when a caller outside `data/` needs it.
"""

from data.cache import (
    start_date,
    is_kr_code,
    is_us_market,
    safe_float,
    refresh_row_cap,
    refresh_row_per,
    _USD_KRW_CACHE,       # tests reset the FX session cache through the facade
    _HIST_CACHE_STATS,    # tests assert the counters are shared with data.cache
    _YF_SESSION,          # tests patch the Yahoo session's .get
)

from data.frames import _to_polars

from data.indicators import fetch_historical_changes, session_settled

from data.collectors.naver import _fetch_naver_info, get_kr3y_quote

# Live KR quotes through the provider chain (Naver, then KIS; docs/ui.md 8.102).
from data.quotes import get_kr_index_prices, get_kr_prices, get_kr_quotes, provider_status

from data.collectors.yahoo import (
    yf_quote_batch,
    fetch_us_quotes,
    fetch_us_realtime_prices,
    fetch_wti_futures_curve,
)

from data.dividend_schedule import get_dividend_schedule, get_dividend_schedule_since
from data.krx_calendar import is_krx_session_open
from data.collectors.kis import (
    fetch_account_balance,
    fetch_cma_balance,
    fetch_kis_period_rights,
    is_expected_kis_failure,
    kis_error_text,
    fetch_kis_executions,
    fetch_kis_trade_costs,
)
from data.flows import fetch_investor_trend

from data.listing import _get_listing_with_norm, kr_markets_of

from data.market_pulse import attach_market_pulse
from data.history import get_historical_data, get_valuation_history, kis_history_fallback

from data.fx import (
    get_usd_krw_base_history,
    get_usd_krw_history,
    get_usd_krw_rate,
    get_usd_krw_rate_for_date,
)

# DART financial statements for the MA chart's 재무 tab (read-only, dart.db).
from data.dart.query import company_financials
from data.market import (
    INDEX_TICKERS,
    MARKET_INDEX_MARKETS,
    attach_equal_weight,
    attach_market_index,
    fetch_index_members,
    fetch_market_data,
    fetch_single_stock,
    get_index_close_for_date,
    fetch_all_indices_mas,
    fetch_stock_ma_multi,
    fetch_major_indices_as_stocks,
    refresh_close_only_rows,
    yahoo_company_name,
)
