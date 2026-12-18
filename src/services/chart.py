"""services/chart.py — the MA chart window's data without Qt: one stock's daily
frame with its MA / RSI / divergence columns, the panel under it (investor flows or
the WTI curve), the strategy's chart lines and the buys still held (load_stock_chart).

Moved out of threads/chart_threads.py on 2026-12-17 (web migration step 1, roadmap
4-1): StockMaThread calls load_stock_chart and emits what it returns; the web server
calls the same function. Imports data access from data_fetcher only and nothing from
PyQt, ui or threads (tests/test_services_qt_free.py).
"""
import contextvars
import datetime as _dt
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

from data_fetcher import (
    fetch_stock_ma_multi,
    MARKET_INDEX_MARKETS,
    attach_market_index,
)

logger = logging.getLogger(__name__)

# When a KR daily bar is final: an index's after the KRX close (15:30); a
# stock's, the combined KRX + NXT bar since 2026-09-14 (docs/ui.md 8.106),
# after NXT's after-market close (20:00) (code review/gemini.md 2026-12-08 P1).
_KR_INDEX_CLOSE_FINAL = _dt.time(15, 40)
_KR_STOCK_CLOSE_FINAL = _dt.time(20, 10)


def kr_bar_is_provisional(last_date, now=None, index: bool = False) -> bool:
    """True when a KR daily bar dated `last_date` is still the intraday one
    (today, a weekday, before the close is final: 15:40 for an `index`, 20:10
    for a stock's combined KRX + NXT bar)."""
    now = now or _dt.datetime.now()
    if isinstance(last_date, _dt.datetime):
        last_date = last_date.date()
    final = _KR_INDEX_CLOSE_FINAL if index else _KR_STOCK_CLOSE_FINAL
    return last_date == now.date() and now.weekday() < 5 and now.time() < final


def stock_chart_overlays(ticker: str, market: str, df, variant: str | None = None, now=None) -> list:
    """The strategy's price-panel lines for a stock chart (the breakout
    channel, strategy.signal_api.chart_overlays) under `variant` (default:
    the screens' default variant); [] for other markets or on failure."""
    if df is None or df.is_empty() or not all(c in df.columns for c in ("Date", "High", "Low", "Close")):
        return []
    try:
        from strategy import signal_api
        vid = variant or signal_api.default_variant()
        last = df.get_column("Date")[-1]
        return signal_api.chart_overlays(vid, ticker, market, df,
                                         provisional_last=kr_bar_is_provisional(last, now))
    except Exception:
        # boundary: provider code runs here; the chart opens without the channel.
        logger.warning("chart overlays failed for %s", ticker, exc_info=True)
        return []


def _marks(ticker: str, df, pick, draw, what: str) -> list:
    """`draw(lots, closes, fx, splits)` over the lots `pick(trades, ticker)` chooses; [] when
    there are none or on failure. A US lot is read against the dividend-unadjusted closes
    (as in Total Asset) and its day's USD/KRW; both are fetched for a US stock with lots only."""
    if df is None or df.is_empty():
        return []
    import trade_db
    from data_fetcher import get_usd_krw_base_history, get_valuation_history, is_us_market
    try:
        lots = pick(trade_db.load_all_trades(), ticker)
        if not lots:
            return []
        fx = {}
        if any(is_us_market(t.get("market")) for t in lots):
            first = _dt.date.fromisoformat(min(t["buy_date"] for t in lots)[:10])
            start = (first - _dt.timedelta(days=10)).isoformat()      # a close and a rate for a holiday buy
            df = get_valuation_history(ticker, start)
            fx = get_usd_krw_base_history(start)
        closes = {}
        if not df.is_empty():
            closes = {str(d)[:10]: float(c) for d, c in zip(df["Date"], df["Close"]) if c is not None}
        return draw(lots, closes, fx, trade_db.load_split_factors())
    except Exception:
        # boundary: the DB and third-party history sources; the chart opens without the marks.
        logger.warning("%s failed for %s", what, ticker, exc_info=True)
        return []


def held_buys(ticker: str, df) -> list:
    """The buys of `ticker` still held, for the chart's stars
    (portfolio.chart_buys.ChartBuy, docs/ui.md 8.137); [] when none is held
    or on failure."""
    from portfolio.chart_buys import chart_buys, open_lots
    return _marks(ticker, df, open_lots, chart_buys, "held buys")


def sold_trades(ticker: str, df) -> list:
    """The buy and sell points of the sold lots of `ticker` (portfolio.chart_buys.ChartTrade,
    docs/ui.md 8.194); [] when none was sold or on failure."""
    from portfolio.chart_buys import chart_sold, sold_lots
    return _marks(ticker, df, sold_lots, chart_sold, "sold trades")


class StockChart(NamedTuple):
    """One stock's MA chart: `df` (polars, None on failure), `error` ("" when none),
    `side` (the panel under the chart: investor flows, the WTI curve or []),
    `overlays` (stock_chart_overlays), `buys` (held_buys) and `sold` (sold_trades, 8.194)."""
    df: object
    error: str
    side: list
    overlays: list
    buys: list
    sold: list = []


def side_data(ticker: str, market: str) -> list:
    """The panel under the chart: 60 days of investor flows for a KR stock or
    index, the futures curve for WTI, [] otherwise."""
    if market in ("KOSPI", "KOSDAQ") or (market == "Index" and ticker in ("KS11", "KQ11", "^KS11", "^KQ11")):
        from data_fetcher import fetch_investor_trend
        return fetch_investor_trend(ticker, days=60)
    if ticker == "CL=F":
        from data_fetcher import fetch_wti_futures_curve
        return fetch_wti_futures_curve()
    return []


def load_stock_chart(ticker: str, market: str, variant: str | None = None) -> StockChart:
    """One stock's daily frame for the MA chart -- RSI, the divergence ratios and the
    chart's strict SMA20/50/60/200 (with their warm-up history,
    data.market.fetch_stock_ma_multi) in one call -- with the panel under it, the
    lines of strategy `variant` (None: the default) and the buys still held.
    KIS's daily bars stand in when Naver gives none (8.104). Never raises: a failure
    is a StockChart with df None and the error."""
    from data_fetcher import kis_history_fallback
    try:
        with kis_history_fallback():
            return _load(ticker, market, variant)
    except Exception as e:
        # boundary: the caller's loading state must end (review_agy H7).
        logger.error("load_stock_chart failed for %s", ticker, exc_info=True)
        return StockChart(None, str(e) or type(e).__name__, [], [], [])


def _load(ticker: str, market: str, variant: str | None) -> StockChart:
    # The investor flows (or the WTI curve) need nothing of the price frame: they
    # are asked beside it (code review/gemini.md 2026-12-12 P2), in a copy of this
    # context (kis_history_fallback), and read where they used to be asked.
    with ThreadPoolExecutor(max_workers=1) as exe:
        side = exe.submit(contextvars.copy_context().run, side_data, ticker, market)
        # MA20 feeds the MA20 divergence ratio; the chart's lines are the SMA columns.
        df, err = fetch_stock_ma_multi(ticker, market, windows=(20,))

        # The KODEX 200 equal-weight line on the KOSPI chart (data.market).
        if ticker in ("KS11", "^KS11"):
            from data_fetcher import attach_equal_weight
            df = attach_equal_weight(df)

        # The index of the stock's market, for the chart's "시장지수" toggle.
        if market in MARKET_INDEX_MARKETS and df is not None:
            df = attach_market_index(df, market)

        investor_data = side.result()
    overlays = stock_chart_overlays(ticker, market, df, variant)
    return StockChart(df, err or "", investor_data, overlays, held_buys(ticker, df), sold_trades(ticker, df))
