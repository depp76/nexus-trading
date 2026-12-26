"""data_fetcher.py — Facade module for the data package.

Re-exports the names the services and server code actually import (the
desktop's UI and thread code until 2026-12-18), so they keep one import
location while `data/` stays free to move things between its layers.
Data access only: no strategy symbols belong here.

This module is the single re-export list (data/__init__.py holds none), and
tests patch the real implementation modules (`data.cache`, `data.history`,
`data.fx`, `data.collectors.*`) rather than names on this facade (roadmap
6-2a). Trimmed on 2026-09-19 from 79 names (most of them private cache
internals nobody outside `data/` used) to the ones below; add a name here
only when a caller outside `data/` needs it. The cache internals tests used to
reach through it (`_USD_KRW_CACHE`, `_HIST_CACHE_STATS`, `_YF_SESSION`) and the
unused `_to_polars` went on 2026-12-18: tests read them on `data.cache` / `data.frames`.
"""

from data.cache import (
    load_json_cache,
    save_json_cache,
    now_kst,
    open_file_count,
    prune_dropped_connections,
    start_date,
    is_kr_code,
    is_us_market,
    refresh_row_cap,
    refresh_row_per,
)

from data.indicators import ATR_PERIOD, ATR_PERIODS, atr_history, atr_key, fetch_historical_changes, session_settled

from data.collectors.naver import _fetch_naver_info, fetch_naver_finance, get_kr3y_quote

# Live KR quotes through the provider chain (Naver, then KIS; docs/ui.md 8.102).
from data.quotes import get_kr_index_prices, get_kr_prices, get_kr_quotes, provider_status

from data.collectors.yahoo import (
    fetch_etf_ratios,
    yf_quote_batch,
    fetch_us_quotes,
    fetch_us_realtime_prices,
    fetch_wti_futures_curve,
)

from data.dividend_schedule import get_dividend_schedule, get_dividend_schedule_since
from data.krx_calendar import (
    get_krx_sessions,   # the KIS cash check's cum-dividend days (2026-12-18)
    is_krx_open_day,    # the session a KR quote belongs to (docs/ui.md 8.227)
)
from data.collectors.kis import (
    disable_kis,
    kis_disabled_reason,
    fetch_account_balance,
    fetch_cma_balance,
    fetch_kis_period_rights,
    is_expected_kis_failure,
    kis_error_text,
    fetch_kis_executions,
    fetch_kis_trade_costs,
)
from data.flows import fetch_investor_trend
from data.opinions import get_broker_opinions   # the MA chart's 리포트 tab (docs/ui.md 8.238)

from data.listing import _get_listing_with_norm, kr_fund_codes, kr_markets_of, kr_stock_names

from data.market_pulse import attach_market_pulse
# The web server's retry after a time without the network (services.network).
from data.recovery import forget_network_failures
from data.history import (
    COMBINED_BARS_FROM, adjusted_fallback_tickers, get_historical_data, get_valuation_history, kis_history_fallback,
    krx_fallback_codes, load_listed_closes, save_listed_closes,
)

# Trading History's 주간 수익률 (docs/ui.md 8.221): KRX closes as traded, cached per code.
from data.raw_prices import get_krx_raw_closes, last_settled_krx

from data.fx import (
    get_usd_krw_base_history,
    get_usd_krw_history,
    get_usd_krw_rate,
)

# DART financial statements for the MA chart's 재무 tab (read-only, dart.db).
from data.dart.query import company_financials
# DART auto collection, run by the web server (services/dart_sync.py, desktop removal stage A).
# The collector (data.dart.sync: migrations, the segment readers) is imported at the first
# call, not with this facade (code review/gemini.md 2026-12-18 P1; readonly.py keeps the
# readers' query path free of it the same way).
from data.dart.client import DAILY_LIMIT as DART_DAILY_LIMIT


def run_dart_sync(*args, **kwargs):
    from data.dart.sync import run_sync
    return run_sync(*args, **kwargs)


def dart_collection_status(*args, **kwargs):
    from data.dart.sync import collection_status
    return collection_status(*args, **kwargs)


def ensure_dart_schema(*args, **kwargs):
    from data.dart.sync import ensure_schema
    return ensure_schema(*args, **kwargs)


def run_news_sync(*args, **kwargs):
    from data.news.sync import run_sync
    return run_sync(*args, **kwargs)


def news_of_stock(*args, **kwargs):
    from data.news.store import read_stock
    return read_stock(*args, **kwargs)


def news_labels_of_stock(*args, **kwargs):
    from data.news.store import read_labels
    return read_labels(*args, **kwargs)


def news_stories_of_stock(*args, **kwargs):
    from data.news.store import read_stories
    return read_stories(*args, **kwargs)


def news_last_run():
    from data.news.sync import last_run
    return last_run()


def dart_is_due(*args, **kwargs):
    from data.dart.sync import is_due
    return is_due(*args, **kwargs)


def dart_is_initial_load(*args, **kwargs):
    from data.dart.sync import is_initial_load
    return is_initial_load(*args, **kwargs)


def kst_now():
    from data.dart.sync import kst_now as now
    return now()
from data.market import (
    INDEX_TICKERS,
    MARKET_INDEX_MARKETS,
    attach_equal_weight,
    attach_market_index,
    fetch_index_members,
    fetch_market_data,
    fetch_single_stock,
    fetch_stock_ma_multi,
    fetch_major_indices_as_stocks,
    refresh_close_only_rows,
    yahoo_company_name,
)
