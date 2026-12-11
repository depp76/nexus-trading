"""threads/chart_threads.py — the MA chart windows' threads: IndexMaThread
(the index MA dialog) and StockMaThread (a stock's MA chart), with the regime
shading / strategy overlays they attach (index_regimes, stock_chart_overlays).

Split out of threads/fetch_threads.py on 2026-12-03 (code review gemini.md #1).
"""
import datetime as _dt
import logging

from PyQt6.QtCore import QThread, pyqtSignal

from data_fetcher import (
    fetch_all_indices_mas,
    fetch_stock_ma_multi,
    get_historical_data,
    MARKET_INDEX_MARKETS,
    attach_market_index,
)

logger = logging.getLogger(__name__)

# When a KR daily bar is final: an index's after the KRX close (15:30); a
# stock's, the combined KRX + NXT bar since 2026-09-14 (docs/ui.md 8.106),
# after NXT's after-market close (20:00) (code review/gemini.md 2026-12-08 P1).
_KR_INDEX_CLOSE_FINAL = _dt.time(15, 40)
_KR_STOCK_CLOSE_FINAL = _dt.time(20, 10)
# Index tickers whose panels get the regime shading (each its own market's
# index, docs/ma60_unification_2026-11-18.md 1.2-4), and how far back their
# history is read: MA60 + its 5-session slope + the previous weekly check
# before the first shown day, with room to spare.
_REGIME_INDEX = {"KOSPI": "KS11", "KOSDAQ": "KQ11"}
_REGIME_LOOKBACK_DAYS = 200


def kr_bar_is_provisional(last_date, now=None, index: bool = False) -> bool:
    """True when a KR daily bar dated `last_date` is still the intraday one
    (today, a weekday, before the close is final: 15:40 for an `index`, 20:10
    for a stock's combined KRX + NXT bar)."""
    now = now or _dt.datetime.now()
    if isinstance(last_date, _dt.datetime):
        last_date = last_date.date()
    final = _KR_INDEX_CLOSE_FINAL if index else _KR_STOCK_CLOSE_FINAL
    return last_date == now.date() and now.weekday() < 5 and now.time() < final


def index_regimes(results: dict, variant: str | None = None, now=None) -> dict | None:
    """The KOSPI / KOSDAQ panels' regime shading under `variant` (default:
    the screens' default variant): {"variant", "uses", "legend": (label,
    tooltip), "spans": {panel label: [RegimeSpan]}}. Each index is judged on
    its own history, read from before the first shown day so the state on
    that day is the one the strategy would have. None when the strategy layer
    cannot be loaded."""
    from strategy import signal_api
    try:
        vid = variant or signal_api.default_variant()
        out = {"variant": vid, "uses": signal_api.uses_regime(vid),
               "legend": signal_api.regime_legend(vid), "spans": {}}
    except Exception:
        # boundary: the strategy registry imports every provider module.
        logger.warning("regime shading unavailable", exc_info=True)
        return None
    if not out["uses"]:
        return out
    for label, ticker in _REGIME_INDEX.items():
        df = (results.get(label) or (None, None))[0]
        if df is None or df.is_empty():
            continue
        try:
            first = df.get_column("Date")[0]
            first = first.date() if isinstance(first, _dt.datetime) else first
            start = (first - _dt.timedelta(days=_REGIME_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
            hist = get_historical_data(ticker, start)
            if hist is None or hist.is_empty():
                continue
            dates = list(hist.get_column("Date"))
            closes = hist.get_column("Close").to_numpy()
            out["spans"][label] = signal_api.regime_spans(
                vid, label, dates, closes, provisional_last=kr_bar_is_provisional(dates[-1], now, index=True))
        except Exception:
            # kept broad: one panel's history (third-party sources) must not drop the others.
            logger.warning("regime spans failed for %s", label, exc_info=True)
    return out


# ---------------------------------------------------------------------------
# Index MA fetch thread
# ---------------------------------------------------------------------------
class IndexMaThread(QThread):
    # {label: (df|None, err)}, index_regimes() result (or None)
    finished = pyqtSignal(object, object)

    def __init__(self, variant: str | None = None):
        super().__init__()
        self.variant = variant

    def run(self):
        try:
            results = fetch_all_indices_mas()
            regimes = index_regimes(results, self.variant)
        except Exception:
            # boundary: QThread.run; always emit so the dialog leaves its loading state (review_agy H7).
            logger.error("IndexMaThread failed", exc_info=True)
            results, regimes = {}, None
        self.finished.emit(results, regimes)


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
        # MA20 feeds the MA20 divergence ratio; the chart's lines are the SMA columns.
        df, err = fetch_stock_ma_multi(self.ticker, self.market, windows=(20,))

        # --- Add Equal Weight Index for KOSPI ---
        if self.ticker in ("KS11", "^KS11") and df is not None and not df.is_empty():
            try:
                import FinanceDataReader as fdr
                import polars as pl
                from data_fetcher import _to_polars
                first_date_str = df.get_column("Date")[0].strftime("%Y-%m-%d")
                ew_pd = fdr.DataReader("252650", first_date_str)
                if not ew_pd.empty:
                    ew_df = _to_polars(ew_pd)
                    if not ew_df.is_empty() and "Close" in ew_df.columns:
                        ew_df = ew_df.select([pl.col("Date"), pl.col("Close").alias("EqualWeight")])
                        df = df.join(ew_df, on="Date", how="left")
            except Exception as e:
                # kept broad: FinanceDataReader raises arbitrary third-party exception types.
                logger.warning("Error fetching KODEX 200 EW: %s", e, exc_info=True)
        # ----------------------------------------

        # The index of the stock's market, for the chart's "시장지수" toggle.
        if self.market in MARKET_INDEX_MARKETS and df is not None:
            df = attach_market_index(df, self.market)

        investor_data = []
        if self.market in ("KOSPI", "KOSDAQ") or (self.market == "Index" and self.ticker in ("KS11", "KQ11", "^KS11", "^KQ11")):
            from data_fetcher import fetch_investor_trend
            investor_data = fetch_investor_trend(self.ticker, days=60)
        elif self.ticker == "CL=F":
            from data_fetcher import fetch_wti_futures_curve
            investor_data = fetch_wti_futures_curve()
        overlays = stock_chart_overlays(self.ticker, self.market, df, self.variant)
        self.finished.emit(self.ticker, self.name, df, err or "", investor_data, self.market, self.change_mode,
                           overlays, held_buys(self.ticker, df))
