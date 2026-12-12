"""threads/chart_threads.py — the MA chart window's thread: StockMaThread (a
stock's MA chart), with the strategy overlays it attaches (stock_chart_overlays).
The index MA dialog's IndexMaThread / index_regimes were removed on 2026-12-12
(code review P2: no caller).

Split out of threads/fetch_threads.py on 2026-12-03 (code review gemini.md #1).
"""
import contextvars
import datetime as _dt
import logging
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QThread, pyqtSignal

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


def held_buys(ticker: str, df) -> list:
    """The buys of `ticker` still held, for the chart's stars
    (portfolio.chart_buys.ChartBuy, docs/ui.md 8.137); [] when none is held
    or on failure. A US lot is read against the dividend-unadjusted closes
    (as in Total Asset) and its day's USD/KRW; both are fetched for a held
    US stock only."""
    if df is None or df.is_empty():
        return []
    import trade_db
    from data_fetcher import get_usd_krw_base_history, get_valuation_history, is_us_market
    from portfolio.chart_buys import chart_buys, open_lots
    try:
        lots = open_lots(trade_db.load_all_trades(), ticker)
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
        return chart_buys(lots, closes, fx, trade_db.load_split_factors())
    except Exception:
        # boundary: the DB and third-party history sources; the chart opens without the stars.
        logger.warning("held buys failed for %s", ticker, exc_info=True)
        return []


# ---------------------------------------------------------------------------
# Stock MA fetch thread
# ---------------------------------------------------------------------------
class StockMaThread(QThread):
    """Background thread: one stock's daily frame for the MA chart -- RSI,
    the divergence ratios and the chart's strict SMA20/50/60/200 (with their
    warm-up history, data.market.fetch_stock_ma_multi) in one call."""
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
        from data_fetcher import kis_history_fallback
        try:
            with kis_history_fallback():          # KIS's daily bars when Naver gives none (8.104)
                self._run()
        except Exception as e:
            # boundary: QThread.run; always emit so the caller's loading state ends (review_agy H7).
            logger.error("StockMaThread failed for %s", self.ticker, exc_info=True)
            self.finished.emit(self.ticker, self.name, None, str(e) or type(e).__name__, [],
                               self.market, self.change_mode, [], [])

    def _run(self):
        # The investor flows (or the WTI curve) need nothing of the price frame: they
        # are asked beside it (code review/gemini.md 2026-12-12 P2), in a copy of this
        # thread's context (kis_history_fallback), and read where they used to be asked.
        with ThreadPoolExecutor(max_workers=1) as exe:
            side = exe.submit(contextvars.copy_context().run, self._side_data)
            # MA20 feeds the MA20 divergence ratio; the chart's lines are the SMA columns.
            df, err = fetch_stock_ma_multi(self.ticker, self.market, windows=(20,))

            # The KODEX 200 equal-weight line on the KOSPI chart (data.market).
            if self.ticker in ("KS11", "^KS11"):
                from data_fetcher import attach_equal_weight
                df = attach_equal_weight(df)

            # The index of the stock's market, for the chart's "시장지수" toggle.
            if self.market in MARKET_INDEX_MARKETS and df is not None:
                df = attach_market_index(df, self.market)

            investor_data = side.result()
        overlays = stock_chart_overlays(self.ticker, self.market, df, self.variant)
        self.finished.emit(self.ticker, self.name, df, err or "", investor_data, self.market, self.change_mode,
                           overlays, held_buys(self.ticker, df))

    def _side_data(self) -> list:
        """The panel under the chart: 60 days of investor flows for a KR stock or
        index, the futures curve for WTI, [] otherwise."""
        if self.market in ("KOSPI", "KOSDAQ") or (self.market == "Index" and self.ticker in ("KS11", "KQ11", "^KS11", "^KQ11")):
            from data_fetcher import fetch_investor_trend
            return fetch_investor_trend(self.ticker, days=60)
        if self.ticker == "CL=F":
            from data_fetcher import fetch_wti_futures_curve
            return fetch_wti_futures_curve()
        return []
