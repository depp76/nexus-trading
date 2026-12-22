"""services/account.py — Trading History's and Total Asset's work without Qt
(web migration step 3, roadmap 4-1, 2026-12-17; threads/account_threads.py until then).

The desktop threads and the web server run the same code: the positions' prices
and P/L (PositionPriceJob; its pure parts are threads/position_calc.py's, moved to
services/position_calc.py), the KIS 조회 (fetch_kis_account), the cash check after it
(fetch_kis_cash), the 입출금 장부's dividend schedules (fetch_dividend_schedules),
the live prices of the held positions (fetch_realtime_prices) and Total Asset's
inputs (AssetInputsJob). A job reports progress through `_status(text)` and asks
`_stopped()` whether to give up; the QThread subclasses in threads/ override the
two with their signal and isInterruptionRequested and emit what `run_job` returns.
"""
import contextvars
import datetime as _dt
import logging
import math
from concurrent.futures import ThreadPoolExecutor, as_completed

from i18n import tr
from data_fetcher import (
    get_historical_data,
    get_valuation_history,
    start_date,
)

from portfolio.assets_calc import KOSPI_FETCH_START, build
from services.position_calc import empty_row, match_code, match_listing, position_row, us_quote_targets

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Position price fetch thread (Trading History tab)
# ---------------------------------------------------------------------------
class PositionPriceJob:
    """
    Background thread: resolves company names to KRX codes,
    fetches real-time prices from Naver Finance, and emits P/L results.

    Signal prices_ready(results, request_id): list of dicts, one per input
    position (``index`` = its position in the input lists), and the
    ``request_id`` the caller passed in, echoed back so the slot can drop a
    stale run's results (review_codex.md C10).
    """
    def __init__(self, names: list, tickers: list, markets: list, buy_prices: list, qtys: list, buy_amts: list, is_open: list = None, skip_fetch: list = None,
                 request_id: int = 0, buy_dates: list | None = None, split_check: list | None = None):
        self.request_id = request_id
        # split_check[i]: a lot whose split factor the price test gives; its
        # result gets "split" from the recorded fill price buy_prices[i] and
        # the close of buy_dates[i] (docs/ui.md 8.58) -- the buy of an open lot
        # without a KIS-settled factor, the sale of a closed one (8.143).
        self._buy_dates = buy_dates or [""] * len(names)
        self._split_check = split_check or [False] * len(names)
        # One history per stock for all of its lots: every lot of a name asks
        # from that name's earliest check day, so the calls share one
        # _HIST_CACHE key (and its single-flight) instead of one fetch a lot.
        self._check_from: dict = {}
        for name, day, check in zip(names, self._buy_dates, self._split_check):
            if check and day and day < self._check_from.get(name, "9999"):
                self._check_from[name] = day
        self._names      = names
        self._tickers    = tickers
        self._markets    = markets
        self._buy_prices = buy_prices
        self._qtys       = qtys
        self._buy_amts   = buy_amts
        self._is_open    = is_open if is_open is not None else [True] * len(names)
        # skip_fetch[i]=True - skip price/history fetch (name-resolve only, e.g. stale closed positions)
        self._skip_fetch = skip_fetch if skip_fetch is not None else [False] * len(names)

    def _status(self, text: str) -> None:
        """Short progress text; the thread emits it, the server ignores it."""

    def run_job(self) -> list:
        """The result rows; [] on any failure (never raises)."""
        try:
            return self._run()
        except Exception:
            # boundary: the job's contract; an empty result still clears the caller's
            # "loading prices" label (review_agy H7).
            logger.error("PositionPriceFetchThread failed", exc_info=True)
            return []

    def _run(self) -> list:
        name_to_info = self._resolve_kr_codes()
        # Naver's and Yahoo's quotes at once (code review/gemini.md 2026-12-12 P2). The KR
        # step reads a copy of the map: the US step adds its names to it meanwhile.
        with ThreadPoolExecutor(max_workers=1) as exe:
            f_kr = exe.submit(self._fetch_kr_prices, dict(name_to_info))
            us_price_map, us_price_map_usd = self._fetch_us_prices(name_to_info)
            price_map = f_kr.result()

        def _compute_pl(i, name):
            return self._compute_pl(i, name, name_to_info, price_map, us_price_map, us_price_map_usd)

        max_workers = min(10, max(1, len(self._names)))
        with ThreadPoolExecutor(max_workers=max_workers) as exe:
            return list(exe.map(lambda arg: _compute_pl(*arg), enumerate(self._names)))

    def _resolve_kr_codes(self) -> dict:
        """Step 1: name -> {"code", "market"[, "name"]} for the KR positions (given ticker or listing match)."""
        from data_fetcher import _get_listing_with_norm, is_kr_code, is_us_market

        # ---Build name - KRX code mapping ---
        name_to_info: dict = {}
        self._status(tr("종목 코드 찾는 중...", "Looking up ticker codes..."))
        try:
            # Use cached listings with pre-computed NameNorm (no extra .copy() or regex per call)
            df_krx = _get_listing_with_norm('KRX-DESC')
            df_etf = _get_listing_with_norm('ETF/KR')

            for i, name in enumerate(self._names):
                if not name:
                    continue
                if name in name_to_info:
                    continue

                ticker = self._tickers[i]
                market = self._markets[i]

                if ticker and market and not is_us_market(market):
                    name_to_info[name] = {"code": ticker, "market": market, "name": name}
                    continue

                if is_us_market(market):
                    continue

                if ticker and is_kr_code(ticker):
                    # A KR code without a market: found by the code, never by a part of the name.
                    name_to_info[name] = dict(match_code(ticker, df_krx, df_etf), name=name)
                    continue

                info = match_listing(name, df_krx, df_etf)
                if info is not None:
                    name_to_info[name] = info
        except Exception as e:
            # boundary: each step of this thread runs even when an earlier one failed.
            logger.warning("[PositionPriceFetch] KRX/ETF listing error: %s", e, exc_info=True)
        return name_to_info

    def _fetch_kr_prices(self, name_to_info: dict) -> dict:
        """Step 2: KRX prices (Naver, then KIS), keyed by code ({} on failure)."""
        from data_fetcher import get_kr_prices

        # ---KRX prices via Naver, then KIS ---
        unique_codes = list({v["code"] for v in name_to_info.values()})
        price_map: dict = {}
        if unique_codes:
            self._status(tr(f"국내 시세 받는 중... ({len(unique_codes)}종목)",
                                         f"Fetching KR quotes... ({len(unique_codes)} tickers)"))
            try:
                # KRX's price, its close outside the session: the KIS balance's basis (docs/ui.md 8.156).
                price_map = get_kr_prices(unique_codes, nxt=False)
            except Exception as e:
                # boundary: each step of this thread runs even when an earlier one failed.
                logger.warning("[PositionPriceFetch] Naver price error: %s", e, exc_info=True)
        return price_map

    def _fetch_us_prices(self, name_to_info: dict) -> tuple[dict, dict]:
        """Step 3: Yahoo quotes for the rest; fills name_to_info and returns (KRW, USD) price maps by name."""
        from data_fetcher import get_usd_krw_rate

        # ---Fetch real-time prices via YahooQuery (US/Other) ---
        us_names, yq_safe = us_quote_targets(self._names, self._tickers, name_to_info)

        us_price_map: dict = {}
        us_price_map_usd: dict = {}
        if us_names:
            self._status(tr("Yahoo Finance 응답 기다리는 중...", "Waiting for Yahoo Finance response..."))
            try:
                from data_fetcher import yf_quote_batch
                fx_rate = get_usd_krw_rate()
                prices = yf_quote_batch(yq_safe, timeout=15, chunk_size=30)

                # We always resolve the name to info, even if closed!
                for name, safe_name in zip(us_names, yq_safe):
                    data = prices.get(safe_name)
                    if isinstance(data, dict):
                        # fallback: just assign US market
                        resolved_name = data.get("longName") or data.get("shortName")
                        name_to_info[name] = {"code": safe_name, "market": "US", "name": resolved_name}
                        if 'regularMarketPrice' in data:
                            raw_usd_price = data['regularMarketPrice']
                            us_price_map_usd[name] = raw_usd_price
                            us_price_map[name] = raw_usd_price * fx_rate
            except Exception as e:
                # boundary: each step of this thread runs even when an earlier one failed.
                logger.warning("[PositionPriceFetch] US price error: %s", e, exc_info=True)
        return us_price_map, us_price_map_usd

    def _compute_pl(self, i, name, name_to_info, price_map, us_price_map, us_price_map_usd) -> dict:
        """Step 4: one position's result row (price, P/L, 1w/2w/1m changes)."""
        if not name:
            return empty_row(i)
        row, curr_price_for_hist = position_row(
            i, name, name_to_info.get(name), price_map, us_price_map, us_price_map_usd,
            self._is_open[i], self._qtys[i], self._buy_amts[i])
        row["wk1"], row["wk2"], row["mth1"] = self._trend_changes(i, name, row["ticker"], curr_price_for_hist)
        if self._split_check[i]:
            factor = self._split_of(i, row["ticker"] or self._tickers[i], row["market"] or self._markets[i])
            if factor is not None:
                row["split"] = factor
        return row

    def _split_of(self, i: int, ticker: str, market: str) -> float | None:
        """The lot's split factor from its recorded fill price and that day's
        close -- the buy of an open lot, the sale of a closed one
        (portfolio.split_calc.split_factor; a US close in won at that day's
        base rate, as the recorded price is); None when either is missing.
        The close is the last one within the ten days up to the fill day.
        The close is the valuation series' (get_valuation_history: splits
        only), as in Total Assets -- years of dividends in an adjusted close
        would look like a split (docs/ui.md 8.60)."""
        from data_fetcher import get_usd_krw_base_history, is_us_market
        from portfolio.split_calc import split_factor
        day = self._buy_dates[i]
        if not ticker or not day:
            return None
        try:
            since = (_dt.date.fromisoformat(day) - _dt.timedelta(days=10)).isoformat()
            first = min(day, self._check_from.get(self._names[i], day))
            start = (_dt.date.fromisoformat(first) - _dt.timedelta(days=10)).isoformat()
            close = _last_on_or_before(self._closes_of(get_valuation_history(ticker, start)), day, since)
            if close is not None and is_us_market(market):
                rate = _last_on_or_before(get_usd_krw_base_history(start), day, since)
                close = close * rate if rate else None
        except Exception:
            # boundary: one lot's check must not drop the other rows; history sources raise arbitrary types.
            logger.warning("Split check failed for %s", ticker, exc_info=True)
            return None
        if close is None:
            return None
        return split_factor(float(self._buy_prices[i] or 0.0), close)

    @staticmethod
    def _closes_of(df) -> dict:
        if df is None or df.is_empty() or "Date" not in df.columns or "Close" not in df.columns:
            return {}
        return {str(d)[:10]: float(c) for d, c in zip(df["Date"], df["Close"]) if c is not None}

    def _trend_changes(self, i: int, name: str, code: str, curr_price_for_hist: float) -> tuple:
        """(wk1, wk2, mth1) % changes for position i; zeros when skipped, priceless or failed."""
        from data_fetcher import fetch_historical_changes

        wk1 = 0.0
        wk2 = 0.0
        mth1 = 0.0
        # ---Past % changes (open AND closed, USD-safe) ---
        if curr_price_for_hist > 0 and not self._skip_fetch[i]:
            try:
                fetch_code = code if code else name
                changes = fetch_historical_changes(fetch_code, curr_price_for_hist)
                # None (history shorter than the period) is this table's 0, shown "-".
                wk1  = changes.get("1w") or 0.0     # calendar periods (docs/ui.md 8.170)
                wk2  = changes.get("2w") or 0.0
                mth1 = changes.get("1m") or 0.0
            except Exception as exc:
                # boundary: one position's trend failure must not drop the other rows.
                logger.warning("Error fetching trend for %s: %s", name, exc, exc_info=True)
        return wk1, wk2, mth1


def _is_price(value) -> bool:
    """True for a positive, finite number (not None, 0, NaN or infinity)."""
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def _last_on_or_before(series: dict, day: str, since: str = "") -> float | None:
    """The value of the latest key <= `day` (and >= `since`) in a {YYYY-MM-DD: value} dict."""
    keys = [k for k in series if since <= k <= day]
    return series[max(keys)] if keys else None


def _kis_failed(what: str, e: BaseException) -> str:
    """Log a failed KIS call and return the short text for the screen: one
    line for KIS's or the network's failures, a traceback for anything else
    (a bug of ours). User direction 2026-12-03: the messages were too long."""
    from data_fetcher import is_expected_kis_failure, kis_error_text
    text = kis_error_text(e)
    if is_expected_kis_failure(e):
        logger.warning("%s: %s", what, text)
    else:
        logger.warning("%s: %s", what, text, exc_info=True)
    return text


# ---------------------------------------------------------------------------
# Trading History's KIS 조회
# ---------------------------------------------------------------------------
def fetch_kis_account(start, auto: bool = False, blank_markets=()) -> tuple[dict, str]:
    """Trading History's KIS 조회 (docs/ui.md 8.28): the account balance (deposit +
    holdings) and the executed orders since `start` (a date), plus the market of
    every traded ticker and of `blank_markets` (data.listing.kr_markets_of).

    (result, error): error is "" when the balance came back; result is
    {"deposit", "cma", "holdings", "holdings_complete", "executions", "costs", "markets", "exec_error",
    "cma_error", "auto"}
    -- a failed execution or trade-cost query leaves the deposit usable and says
    why in exec_error; `cma` is the CMA account's balance (data.collectors.kis.fetch_cma_balance,
    docs/ui.md 8.37), read on a manual query only and NaN when it was not read or
    failed (why in cma_error); `costs` are the fees and taxes KIS charged
    (data.collectors.kis.fetch_kis_trade_costs); `auto` echoes the flag (the
    unattended sync, docs/ui.md 8.28). Never raises."""
    from data_fetcher import fetch_account_balance, fetch_cma_balance, fetch_kis_executions, fetch_kis_trade_costs
    try:
        bal = fetch_account_balance()
    except Exception as e:
        # boundary: the caller always gets an answer; the error text is shown to the user.
        return {"auto": auto}, _kis_failed("KIS account balance fetch failed", e)
    result = {"deposit": float(bal["deposit"]), "cma": float("nan"), "holdings": bal["holdings"],
              "holdings_complete": bal.get("holdings_complete", True), "executions": [],
              "costs": [], "markets": {}, "exec_error": "", "cma_error": "", "auto": auto}
    # The unattended sync never touches the cash fields, so it skips the CMA call.
    if not auto:
        try:
            result["cma"] = float(fetch_cma_balance())
        except Exception as e:
            # boundary: the stock account's figures stay usable without the CMA.
            result["cma_error"] = _kis_failed("KIS CMA balance fetch failed", e)
    try:
        result["executions"] = fetch_kis_executions(start)
        if result["executions"]:
            result["costs"] = fetch_kis_trade_costs(start)
    except Exception as e:
        # boundary: the deposit is still worth showing when the execution query fails.
        result["exec_error"] = _kis_failed("KIS executions fetch failed", e)
    tickers = {e["ticker"] for e in result["executions"]} | set(blank_markets)
    if tickers:
        result["markets"] = markets_of(tickers)
    return result, ""


def markets_of(tickers: set) -> dict:
    """ticker -> KOSPI / KOSDAQ / ETF (data.listing.kr_markets_of: the KRX and
    ETF listings, then the Universe's saved list); {} for unknown ones."""
    from data_fetcher import kr_markets_of
    try:
        return kr_markets_of(tickers)
    except Exception:
        # kept broad: a lookup failure only leaves the markets blank (filled on a later run).
        logger.warning("KIS executions: market lookup failed", exc_info=True)
        return {}


def fetch_kis_cash(tickers=(), start: str = "", balances: dict | None = None, auto: bool = False,
                   should_stop=None) -> tuple[dict, str] | None:
    """The cash check after a KIS 조회 (docs/ui.md 8.39, 8.42, 8.43): the stock
    account's deposit and the CMA balance (or what `balances` holds of them, as
    fetch_kis_account has just read them: {"deposit"} alone leaves the CMA to be read
    here, docs/ui.md 8.226), the account's rights
    (period-rights) and the dividend schedule of `tickers` (record dates from
    `start` minus half a year, so a dividend paid after `start` is covered).
    `auto` is echoed back: the unattended sync's check.

    (result, error): result is {"deposit", "cma", "cma_error", "rights",
    "schedule" (ticker -> rows), "dividend_error", "auto"}; error is "" when the
    deposit came back. A failed CMA or dividend call leaves its part empty and
    says why, so the rest can still be checked. None when `should_stop()` turned
    true between two stocks. Never raises."""
    from data_fetcher import (fetch_account_balance, fetch_cma_balance, fetch_kis_period_rights,
                              get_dividend_schedule_since, get_krx_sessions)
    result = {"cma": float("nan"), "cma_error": "", "rights": [], "schedule": {}, "dividend_error": "",
              "auto": auto}
    if balances is not None:
        result.update({k: balances[k] for k in ("deposit", "cma", "cma_error") if k in balances})
    if "deposit" not in result:
        try:
            result["deposit"] = float(fetch_account_balance()["deposit"])
        except Exception as e:
            # boundary: the caller always gets an answer; the error text is shown to the user.
            return {"auto": auto}, _kis_failed("KIS deposit fetch failed", e)
    if balances is None or "cma" not in balances:
        try:
            result["cma"] = float(fetch_cma_balance())
        except Exception as e:
            # boundary: the stock account's check stays usable without the CMA.
            result["cma_error"] = _kis_failed("KIS CMA balance fetch failed", e)
    today = _dt.date.today().isoformat()
    if start:
        try:
            result["rights"] = fetch_kis_period_rights(start, today)
        except Exception as e:
            # boundary: the dividends are a convenience; the balances are still checked.
            result["dividend_error"] = _kis_failed("KIS period-rights fetch failed", e)
        since = (_dt.date.fromisoformat(start) - _dt.timedelta(days=183)).isoformat()
        for ticker in tickers:
            if should_stop is not None and should_stop():
                return None
            try:
                # Cached, KIS at most once a day a stock (docs/ui.md 8.103): this
                # check runs every 30 minutes and asked KIS for every stock each time.
                result["schedule"][ticker] = get_dividend_schedule_since(ticker, since, today)
            except Exception as e:
                # boundary: one stock's schedule must not stop the others.
                result["dividend_error"] = _kis_failed(f"KIS dividend schedule fetch failed for {ticker}", e)
        # The KRX open days of the dividends' range: the cum-dividend day steps back over
        # holidays too, not only weekends (cash_flow_calc.cum_dividend_day; Fable review
        # 2026-12-18). Without them the weekend rule stands.
        try:
            result["sessions"] = get_krx_sessions(_dt.date.fromisoformat(since) - _dt.timedelta(days=10),
                                                  _dt.date.fromisoformat(today))
        except Exception:
            # boundary: the calendar is a refinement; the check runs without it.
            logger.info("KRX sessions unavailable for the cash check", exc_info=True)
    return result, ""


def fetch_dividend_schedules(pay_dates: dict[str, list[str]], should_stop=None) -> tuple[dict, str] | None:
    """The 입출금 장부's dividend details (docs/ui.md 8.50): the KIS dividend
    schedule of every stock in `pay_dates` (ticker -> the ledger's pay days),
    served from cache/ksd_dividends.json when it already has them.

    (schedule, error): schedule is ticker -> rows; error is the last failure's
    text ("" when every stock came back). None when `should_stop()` turned true."""
    from data_fetcher import get_dividend_schedule
    schedule, error = {}, ""
    for ticker, days in pay_dates.items():
        if should_stop is not None and should_stop():
            return None
        try:
            schedule[ticker] = get_dividend_schedule(ticker, days)
        except Exception as e:
            # boundary: one stock's schedule must not stop the others; the memo just lacks it.
            error = _kis_failed(f"dividend schedule failed for {ticker}", e)
    return schedule, error


# ---------------------------------------------------------------------------
# The held positions' live prices (Trading History's 60-second update)
# ---------------------------------------------------------------------------
def fetch_kr_live(kr_tickers, on_status=None) -> dict:
    """The KR positions' prices now, keyed by code."""
    if on_status is not None:
        on_status(tr(f"국내 시세 받는 중... ({len(kr_tickers)}종목)", f"Fetching KR quotes... ({len(kr_tickers)} tickers)"))
    from data_fetcher import get_kr_prices
    # KRX's price, its close outside the session: holdings are valued as the
    # KIS balance values them (docs/ui.md 8.156; NXT's price 8.97-8.155). The same
    # provider chain as the first prices (Naver, then KIS; 8.102), so History's
    # two price steps no longer show one source's price, then the other's.
    return get_kr_prices(kr_tickers, nxt=False)


def kr_quote_day(now: _dt.datetime) -> str:
    """The KRX session a KR quote read at `now` (naive KST) belongs to: today from 09:00 on an open day,
    else "" -- before the open, on a weekend and on a holiday it is still the last close."""
    from data_fetcher import is_krx_open_day
    if now.weekday() >= 5 or now.time() < _dt.time(9, 0) or is_krx_open_day(now.date()) is False:
        return ""
    return now.date().isoformat()


def fetch_us_live(us_tickers, on_status=None, native: dict | None = None) -> dict:
    """US quotes converted to KRW; `native` is filled with {ticker: (USD price, the day it was traded)}."""
    if on_status is not None:
        on_status(tr("Yahoo Finance 응답 기다리는 중...", "Waiting for Yahoo Finance response..."))
    from data_fetcher import fetch_us_quotes, get_usd_krw_rate
    fx_rate = get_usd_krw_rate()
    quotes = fetch_us_quotes(us_tickers)
    if native is not None:
        native.update((t, (price, day.isoformat() if day else "")) for t, (price, day) in quotes.items())
    return {ticker: price * fx_rate for ticker, (price, _day) in quotes.items()}


def fetch_realtime_prices(kr_tickers, us_tickers, on_status=None, fetch_kr=None, fetch_us=None,
                          native: dict | None = None) -> tuple[dict, str]:
    """(prices, error): every quote that came back (US ones in won), and why a
    market asked for gave nothing usable -- an exception, or no quote at all for
    that market's tickers (docs/ui.md 8.8); "" when both answered. Single tickers
    missing from an answer are no failure (a halted or delisted name has no quote).
    A partial result (KR quotes in, the US call failed) is still returned
    (review_codex.md C12). `fetch_kr` / `fetch_us` replace the two fetches (the
    desktop thread passes its own methods). `native` is filled with the US quotes
    in dollars and their trade day (fetch_us_live). Never raises."""
    if fetch_kr is None:
        def fetch_kr():
            return fetch_kr_live(kr_tickers, on_status)
    if fetch_us is None:
        def fetch_us():
            return fetch_us_live(us_tickers, on_status, native)

    prices = {}
    raised = []          # exception texts, shown as they are
    empty = []           # markets that answered with no quote
    # KR and US are fetched independently: a KR failure used to skip the
    # Yahoo call altogether (review_agy M7).
    for tickers, fetch, empty_msg in (
            (kr_tickers, fetch_kr, tr("국내 시세를 받지 못함 (Naver/KIS)", "no KR quotes received (Naver/KIS)")),
            (us_tickers, fetch_us, tr("미국 시세를 받지 못함 (Yahoo)", "no US quotes received (Yahoo)"))):
        if not tickers:
            continue
        try:
            got = fetch()
        except Exception as e:
            # boundary: one market's failure must not lose the other's quotes or the error report.
            logger.warning("RealtimePriceThread failed: %s", e, exc_info=True)
            raised.append(str(e) or type(e).__name__)
            continue
        prices.update(got)
        if not got:
            empty.append(empty_msg)
    if raised:
        error = "; ".join(raised)
    elif empty and not prices:
        error = tr("시세를 받지 못함 (Naver/KIS/Yahoo)", "no quotes received (Naver/KIS/Yahoo)")
    else:
        error = "; ".join(empty)
    return prices, error


# Daily histories AssetInputsJob reads at a time (Naver's siseJson for KR codes,
# Yahoo for the rest; a full Universe refresh asks siseJson 20 at a time a market).
ASSET_FETCH_WORKERS = 4


class AssetInputsJob:
    """The Total Asset tab's inputs (docs/ui.md 8.40, 8.44): the cash-flow
    ledger, the trades and a daily close for every traded ticker, plus USD/KRW
    and KOSPI, and the result built from them (portfolio.assets_calc.build).

    The closes are the valuation series (data.history.get_valuation_history,
    docs/ui.md 8.60): adjusted for splits, not for dividends, so a US
    holding's past value does not move at every later ex-dividend day.

    USD/KRW is the day's 매매기준율 (user direction 2026-12-02); days before
    that series starts, or every day when it cannot be read, take Yahoo's
    close (`fx_source` says which: "base", "mixed" or "yahoo").

    Today's close of every stock held and of KOSPI is the live price (Naver
    for KR codes, Yahoo for the rest) when one comes back: the daily-history
    cache keeps today's first bar, so the 60-second auto update would
    otherwise repeat the same numbers all day (user direction 2026-12-02).

    run_job() -> (result, error) or None when stopped: result is {"flows", "trades",
    "prices" (ticker -> {date: close}), "kospi", "fx", "fx_source", "splits"
    (orig_key -> the split factor the KIS balance settled, docs/ui.md 8.58),
    "snapshots" (week -> the closed week's saved snapshot, 8.59),
    "close_fallback" / "adjusted_fallback" (the KR tickers valued at the combined
    KRX + NXT closes, 8.156, and the US ones at the dividend-adjusted closes, 8.201:
    no week holding them is frozen or compared),
    "kospi_missing" (KOSPI's daily history came back empty: it is the trading
    calendar, so assets_calc.build freezes and compares no week without it;
    code review 2026-12-12), "built" (assets_calc.build of the rest for
    `today`: done here, not on the UI thread at every 60-second tick; code
    review 2026-12-12 P2)}, error "" on success."""

    def _status(self, text: str) -> None:
        """Progress text; the thread emits it."""

    def _stopped(self) -> bool:
        return False

    def run_job(self) -> tuple[dict, str] | None:
        from data_fetcher import kis_history_fallback
        with kis_history_fallback():              # KIS's daily bars when Naver gives none (8.104)
            return self._run()

    def _run(self) -> tuple[dict, str] | None:
        import trade_db
        from data_fetcher import get_usd_krw_base_history, get_usd_krw_history
        try:
            flows = trade_db.load_cash_flows()
            trades = trade_db.load_all_trades()
            starts = [f["date"] for f in flows] + [t["buy_date"] for t in trades if t.get("buy_date")]
            start = min(starts) if starts else start_date()
            tickers = sorted({t["ticker"] for t in trades if t.get("ticker")})
            # A rate for a weekend start; a stored row before 1900 (from before the
            # validators' lower bound) must not overflow the subtraction (codex.md 2026-12-19).
            earliest = max(_dt.date.fromisoformat(start), _dt.date(1900, 1, 1))
            fx_start = (earliest - _dt.timedelta(days=10)).isoformat()
            # The histories ASSET_FETCH_WORKERS at a time, the rates and KOSPI beside them
            # (code review/gemini.md 2026-12-12 P0: one after another). Each task runs in
            # a copy of this thread's context, so kis_history_fallback() holds in it.
            exe = ThreadPoolExecutor(max_workers=ASSET_FETCH_WORKERS)
            try:
                def submit(fn, *args):
                    return exe.submit(contextvars.copy_context().run, fn, *args)
                f_base = submit(get_usd_krw_base_history, fx_start)
                f_yahoo = submit(get_usd_krw_history)
                # From 2025-W01 even when the ledger starts later: the lead weeks (8.112).
                f_kospi = submit(get_historical_data, "KS11", min(start, KOSPI_FETCH_START))
                # KRX's closes for the KR stocks held on a day Naver's bars are combined
                # KRX + NXT ones (docs/ui.md 8.156): the KIS balance values at them.
                krx = self.krx_valued(trades)
                pending = {submit(get_valuation_history, ticker, start, ticker in krx): ticker
                           for ticker in tickers}
                histories = {}
                for i, future in enumerate(as_completed(pending), 1):
                    if self._stopped():
                        return None
                    self._status(tr(f"시세 불러오는 중... ({i}/{len(tickers)})",
                                    f"Loading prices... ({i}/{len(tickers)})"))
                    histories[pending[future]] = future.result()
                prices = {ticker: self._closes(histories[ticker]) for ticker in tickers}
                self._status(tr("매매기준율 불러오는 중...", "Loading USD/KRW base rates..."))
                fx, fx_source = self.merge_fx(f_base.result(), self._closes(f_yahoo.result()), fx_start)
                kospi = self._closes(f_kospi.result())
            finally:
                exe.shutdown(wait=False, cancel_futures=True)
            kospi_missing = not kospi           # before the live point below: that one day is no calendar
            if kospi_missing:
                logger.warning("KOSPI daily history is empty: Total Assets has no trading calendar")
            today = _dt.date.today().isoformat()
            self._overlay_live(trades, prices, kospi, today)
            from data_fetcher import adjusted_fallback_tickers, krx_fallback_codes
            result = {"flows": flows, "trades": trades, "prices": prices,
                      "kospi": kospi, "fx": fx, "fx_source": fx_source, "kospi_missing": kospi_missing,
                      # Held KR tickers valued at the combined closes for want of KRX's (8.156).
                      "close_fallback": sorted(krx & krx_fallback_codes()),
                      # US tickers valued at the dividend-adjusted closes for want of the listed ones (8.201).
                      "adjusted_fallback": sorted(set(tickers) & adjusted_fallback_tickers(start)),
                      "splits": trade_db.load_split_factors(),
                      "snapshots": trade_db.load_weekly_snapshots()}
            result["built"] = build(result, today), today
        except Exception as e:
            # boundary: the caller always gets an answer; the error text is shown to the user.
            logger.warning("Asset trend inputs failed", exc_info=True)
            return {}, str(e)
        return result, ""

    @staticmethod
    def krx_valued(trades: list[dict]) -> set[str]:
        """KR tickers with a lot held on or after COMBINED_BARS_FROM (not sold
        before it): their closes from then on come from KRX (docs/ui.md 8.156).
        The others were valued only on days Naver's bars are KRX's already."""
        from data_fetcher import COMBINED_BARS_FROM, is_kr_code
        return {t["ticker"] for t in trades
                if t.get("ticker") and is_kr_code(t["ticker"])
                and (not t.get("sell_date") or t["sell_date"] >= COMBINED_BARS_FROM)}

    @staticmethod
    def held_tickers(trades: list[dict], today: str) -> set[str]:
        """Tickers with shares left at `today` (portfolio.cash_flow_calc.lot_held_qty)."""
        from portfolio.cash_flow_calc import lot_held_qty
        return {t["ticker"] for t in trades if t.get("ticker") and lot_held_qty(t, today) > 0}

    def _overlay_live(self, trades: list[dict], prices: dict, kospi: dict, today: str) -> None:
        """Write today's live price over today's close (in place); a quote
        that does not come back leaves the history's value."""
        from data_fetcher import (
            get_kr_index_prices, get_kr_prices, is_kr_code, yf_quote_batch,
        )
        held = sorted(self.held_tickers(trades, today))
        kr = [t for t in held if is_kr_code(t)]
        us = [t for t in held if not is_kr_code(t)]
        # Each source on its own: one that fails leaves the others' values
        # (code review/gemini.md 2026-12-08 P1). Yahoo and KOSPI are asked in the
        # background while this thread asks for the KR prices (code review/gemini.md
        # 2026-12-12 P0), and read after them, in the order they used to be asked.
        live, k = {}, None
        with ThreadPoolExecutor(max_workers=2) as exe:
            f_us = exe.submit(yf_quote_batch, us, timeout=10) if us else None
            f_kospi = exe.submit(get_kr_index_prices, ("KOSPI",))
            if kr:
                try:
                    # KRX's price (its close outside the session), as the KRX closes
                    # the holdings are valued at (docs/ui.md 8.156; NXT's price 8.107-8.155).
                    live.update(get_kr_prices(kr, nxt=False))
                except Exception:
                    # boundary: live prices are a refinement; the KR quote chain runs collector code.
                    logger.warning("Live KR prices for Total Assets failed", exc_info=True)
            if f_us is not None:
                try:
                    for sym, q in f_us.result().items():
                        if isinstance(q, dict) and q.get("regularMarketPrice"):
                            live[sym] = float(q["regularMarketPrice"])
                except Exception:
                    # boundary: yf_quote_batch raises arbitrary third-party types.
                    logger.warning("Live US prices for Total Assets failed", exc_info=True)
            try:
                k = f_kospi.result().get("KOSPI")
            except Exception:
                # boundary: live prices are a refinement.
                logger.warning("Live KOSPI for Total Assets failed", exc_info=True)
        for ticker, price in live.items():
            # Not onto a series that came back empty: one live point would hide
            # that every earlier day is valued at the buy price (`missing`) and
            # make today's TWR jump (code review fable 2026-12-08 portfolio 5).
            # A finite price only: an infinite one would make today's value,
            # and the TWR / MWR with it, infinite (code review 2026-12-12).
            if prices.get(ticker) and _is_price(price):
                prices[ticker][today] = price
        if _is_price(k):
            kospi[today] = k

    @staticmethod
    def merge_fx(base: dict, yahoo: dict, start: str) -> tuple[dict, str]:
        """The base rates from `start` on, with Yahoo's closes only for the
        days before the first of them."""
        if not base:
            return yahoo, "yahoo"
        first = min(base)
        earlier = {d: v for d, v in yahoo.items() if start <= d < first}
        return {**earlier, **base}, ("mixed" if earlier else "base")

    @staticmethod
    def _closes(df) -> dict:
        """{YYYY-MM-DD: close}; empty when the frame has no Date/Close."""
        if df is None or df.is_empty() or "Date" not in df.columns or "Close" not in df.columns:
            return {}
        return {str(d): float(c) for d, c in zip(df["Date"], df["Close"]) if c is not None}
