"""data/market.py — Market data aggregation: per-market universe builds, single-stock lookup,
index/MA series. Listings, history and FX live one layer down (data.listing / data.history /
data.fx); callers import those from their own modules or the data_fetcher facade."""
import re
import threading
from datetime import date, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import polars as pl
from data.cache import fdr, fdr_call   # fdr: imported on first use (data.cache.LazyModule)
import logging

from data.cache import (
    PAYLOAD_ERRORS,
    start_date,
    _YF_SESSION,
    safe_float,
    per_from_eps,
    pbr_fields,
    refresh_row_per,
    is_kr_code,
    kr_index_name,
    yahoo_symbol,
)
from data.frames import _to_polars
from data.indicators import (
    CHART_MA_WINDOWS,
    _compute_indicators,
    add_chart_mas,
    chart_ma_column,
    fetch_historical_changes,
    market_beta,
)
from data.listing import (
    get_stock_listing,
    _get_listing_with_norm,
)
from data.history import get_historical_data, get_valuation_history, kr_daily_history
from data.fx import get_usd_krw_rate
from data.collectors.naver import (
    _fast_kr_history,
    fetch_naver_per_batch,
    fetch_naver_annual_consensus_batch,
    _fetch_naver_per_single,
    _fetch_naver_info,
    _fetch_kr_listing_naver,
    IncompleteListing,
    _get_kr3y_df,
)
from data.collectors.yahoo import (
    fetch_us_index_members,
    fetch_us_market_data,
    fill_missing_bps,
    quote_bps,
    quote_current_year_eps,
    quote_traded_on,
)
from data.quotes import get_kr_index_prices, get_kr_quotes
from data.market_pulse import INDEX_TICKER as PULSE_INDEX_TICKER, attach_market_pulse
from data.collectors.kis import KIS_ERRORS, _KST, fetch_kis_index_quote, kis_error_text
from data.krx_calendar import is_krx_open_day
from data.collectors.krx import (
    _get_vkospi_pdf,
    _get_jp10y_df,
)

logger = logging.getLogger(__name__)

# Mapping: display label -> (FDR ticker, color)
INDEX_TICKERS = {
    "KOSPI":     ("^KS11",  "#4a90d9"),
    "KOSDAQ":    ("^KQ11",  "#27ae60"),
    "S&P500":    ("^GSPC",  "#9b59b6"),
    "NASDAQ":    ("^IXIC",  "#e87040"),
    "NASDAQ 100":("^NDX",   "#d35400"),
    "Dow Jones": ("^DJI",   "#8e44ad"),
    "SOX":       ("^SOX",   "#16a085"),     # Philadelphia Semiconductor (docs/ui.md 8.108)
    "US10YT":    ("^TNX",   "#1abc9c"),
    "JP10YT":    ("JP10YT", "#e74c3c"),
    "KR3YT":     ("KR3YT",  "#2ecc71"),
    "VIX":       ("^VIX",   "#f39c12"),
    "WTI":       ("CL=F",   "#8e44ad"),
    "VKOSPI":    ("VKOSPI", "#c0392b"),
    "USD/KRW":   ("KRW=X",  "#7f8c8d"),     # Yahoo's live rate (docs/ui.md 8.108)
    # The Dashboard's dollar index and the S&P 500 equal-weight gap (docs/ui.md 8.110).
    "DXY":       ("DX-Y.NYB", "#95a5a6"),
    "S&P500 EW": ("^SPXEW", "#a569bd"),
}

_INDEX_DISPLAY_NAMES = {
    "KOSPI":     "KOSPI",
    "KOSDAQ":    "KOSDAQ",
    "S&P500":    "S&P500",
    "NASDAQ":    "Nasdaq",
    "NASDAQ 100":"Nasdaq 100",
    "Dow Jones": "Dow Jones",
    "SOX":       "SOX",
    "USD/KRW":   "USD/KRW",
    "DXY":       "Dollar Index",
    "S&P500 EW": "S&P500 Equal Weight",
    "US10YT":    "US 10Y Treasury",
    "JP10YT":    "JP 10Y Bond",
    "KR3YT":     "KR 3Y Bond",
    "VIX":       "VIX",
    "WTI":       "WTI Crude Oil",
    "VKOSPI":    "VKOSPI",
}
# Index rows whose history is a past session's close, not a live quote (docs/ui.md 8.122);
# since 8.141 VKOSPI's figure is KIS's live one while the KRX session of the day runs.
_CLOSE_ONLY_INDICES = frozenset({"VKOSPI"})
_KRX_OPEN = datetime.strptime("09:00", "%H:%M").time()
# From here the day's VKOSPI figure is final (KRX closes 15:30): it is asked once
# and kept, not asked of KIS on every 60-second tick to midnight (review fable 2026-12-13).
_VKOSPI_FINAL_AT = datetime.strptime("15:45", "%H:%M").time()
_VKOSPI_FINAL: dict = {}           # date -> (level, change) read after _VKOSPI_FINAL_AT


def _vkospi_live(now: datetime | None = None) -> tuple[float, float | None] | None:
    """(level, change vs the previous session) of KIS's VKOSPI now (index code
    0503, docs/ui.md 8.141) once today's KRX session has begun -- a trading day
    from 09:00 KST; after 15:30 it is the day's close. None before that (KIS
    would answer the last session's close, which the history already holds), on
    a closed day, or when KIS fails. Asked of KIS directly: Naver has no VKOSPI,
    so data.quotes' Naver -> KIS chain would count every ask as a Naver failure.
    The change is KIS's own (8.153): the daily series can be a session short (its
    last bar is filled the next day) and a holiday KIS's calendar could not name
    answers the last session's figures -- both made the series' 1d wrong."""
    now = now or datetime.now(_KST)
    if now.weekday() >= 5 or now.time() < _KRX_OPEN or is_krx_open_day(now.date()) is False:
        return None
    if now.date() in _VKOSPI_FINAL:
        return _VKOSPI_FINAL[now.date()]
    try:
        got = fetch_kis_index_quote("VKOSPI")
    except KIS_ERRORS as e:
        logger.info("VKOSPI live quote unavailable (KIS): %s", kis_error_text(e))
        return None
    if got is not None and now.time() >= _VKOSPI_FINAL_AT:
        _VKOSPI_FINAL.clear()                 # only today's is ever needed
        _VKOSPI_FINAL[now.date()] = got
    return got
_INDEX_ORDER = {
    "S&P500": 0, "S&P500 Equal Weight": 0.5, "Nasdaq": 1, "Nasdaq 100": 2, "Dow Jones": 3, "SOX": 3.5,
    "KOSPI": 4, "KOSDAQ": 5, "USD/KRW": 5.5, "Dollar Index": 5.6,
    "US 10Y Treasury": 6, "JP 10Y Bond": 7, "KR 3Y Bond": 8,
    "VIX": 9, "VKOSPI": 10, "WTI Crude Oil": 11,
}


def _build_kr_stock_res(code, name, market, marcap):
    if marcap <= 0 or not name or name.startswith('KR_'):
        n_nv, mc_nv = _fetch_naver_info(code)
        if n_nv:
            name = n_nv
        if mc_nv > 0:
            marcap = mc_nv

    quote = get_kr_quotes([code], nxt=True).get(code)   # a Universe row: live display (8.97, 8.102)
    current_price = _kr_price_with_fallback(code, {code: quote.price} if quote else {})
    krx_price, quote_date = _krx_basis(quote, current_price)
    changes = fetch_historical_changes(code, current_price, quote_date=quote_date)
    quote_day = {"quote_day": quote_date.isoformat()} if quote_date else {}
    _, per_vals = _fetch_naver_per_single(code)
    annual = fetch_naver_annual_consensus_batch([code]).get(code) or {}
    row = {
        "ticker": code,
        "name": name,
        "market": market,
        "price": current_price,
        "market_cap": int(marcap),
        "cap_price": krx_price,
        "currency": "₩",
        "changes": changes,
        **quote_day,
        **_kr_per_fields(per_vals, current_price, annual),
    }
    row.update(pbr_fields(row, per_vals.get("bps"), annual.get("bps")))
    return row


def _kr_listing(market, top_n):
    """Top-`top_n` listing rows for `market` from the Naver scrape. A listing not read
    in full -- some pages (docs/ui.md 8.136) or none at all -- raises IncompleteListing:
    the market counts as failed, so the screen keeps its previous rows and retries.
    FDR's listing is no stand-in: it has no ETFs, a third of Naver's KOSPI top 500, and
    the switch to it went unnoticed (code review 2026-12-12 P2, user decision). The
    research loaders keep their own Naver -> FDR rule (data.listing.get_kr_listing_ranked)."""
    try:
        results_list = _fetch_kr_listing_naver(market, top_n)
    except IncompleteListing:
        raise
    except PAYLOAD_ERRORS as e:
        raise IncompleteListing(f"{market} listing: Naver failed: {e}") from e
    if not results_list:
        raise IncompleteListing(f"{market} listing: no page of Naver's listing was read")
    return results_list


def _kr_price_with_fallback(ticker, naver_prices):
    """The Naver quote for `ticker`, or the last close in its daily history when it is
    missing or 0. The history is read with the same start_date() key that
    fetch_historical_changes uses next, so the fallback costs no extra request (it
    fetched a separate 10-day window until 2026-11-20, review_agy.md L2)."""
    current_price = naver_prices.get(ticker, 0.0)
    if current_price == 0:
        try:
            df_p = get_historical_data(ticker, start_date())
            closes = df_p.get_column('Close').drop_nulls() if not df_p.is_empty() else []
            if len(closes) > 0:
                current_price = float(closes[-1])
        except (pl.exceptions.PolarsError, IndexError, ValueError):
            logger.debug("Historical price fallback failed for ticker=%s", ticker, exc_info=True)
    return current_price


def _krx_basis(quote, current_price):
    """(KRX price, quote day) of a quote: the KRX price is what the book value
    behind the index PBR is computed with (docs/ui.md 8.97; the MA divergences
    follow the shown price since 8.107); the shown price and no day
    when there is no quote (the price then came from the daily history)."""
    if quote is None:
        return current_price, None
    krx = quote.krx_price
    return (krx if krx and krx > 0 else current_price), quote.traded_on


def _fetch_kr_rows(results_list, naver_quotes, progress_callback):
    """Price + historical changes for every listing row on a 20-worker pool:
    {ticker: (name, marcap, price, changes, krx_price, quote_date)}, reporting (done, total) as
    rows finish. `naver_quotes`: {code: data.quotes.Quote}; the price is the quote's
    display price (NXT's in its sessions), `krx_price` what the book value is
    computed with (docs/ui.md 8.97, 8.107)."""
    naver_prices = {code: q.price for code, q in naver_quotes.items()}
    total = len(results_list)
    done_count = 0
    _lock = threading.Lock()

    def _process_one(item):
        nonlocal done_count
        ticker = item['Code']
        name   = item['Name']
        marcap = item['Marcap']

        current_price = _kr_price_with_fallback(ticker, naver_prices)
        krx_price, quote_date = _krx_basis(naver_quotes.get(ticker), current_price)

        changes = fetch_historical_changes(ticker, current_price, quote_date=quote_date)
        with _lock:
            done_count += 1
            count = done_count
        if progress_callback:
            progress_callback(min(count, total), total)
        return ticker, str(name), marcap, current_price, changes, krx_price, quote_date

    hist_data: dict = {}
    with ThreadPoolExecutor(max_workers=20) as exe:
        futures = [exe.submit(_process_one, item) for item in results_list]
        for f in as_completed(futures):
            ticker, *fields = f.result()
            hist_data[ticker] = tuple(fields)
    return hist_data


def _kr_per_fields(vals, price, annual=None) -> dict:
    """A KR row's PER/EPS fields from fetch_naver_per_batch's values: the shown
    price / EPS, the rule of the 60 s update (data.cache.refresh_row_per), and
    the EPS themselves for it. Naver's own PER, which can be on the last
    session's close, stands in only where there is no EPS (docs/ui.md 8.128).
    `annual` (fetch_naver_annual_consensus_batch): its EPS, for the same fiscal
    year, where the summary page has no 추정EPS; `eps_forward_annual` then names
    that year for the cell's tooltip (docs/ui.md 8.132)."""
    vals, annual = vals or {}, annual or {}
    feps, from_annual = vals.get("feps"), None
    if feps is None and annual.get("eps") is not None:
        feps, from_annual = annual["eps"], annual.get("period") or "-"
    tper = per_from_eps(price, vals.get("eps"))
    fper = per_from_eps(price, feps)
    return {
        "trailing_per": vals.get("tper") if tper is None else tper,
        "forward_per": vals.get("fper") if fper is None else fper,
        "eps_trailing": vals.get("eps"),
        "eps_forward": feps,
        "eps_forward_annual": from_annual,
    }


def _assemble_kr_results(results_list, hist_data, market, per_by_code, annual_by_code=None):
    """Universe rows in listing order; rows without fetched data are dropped.
    `annual_by_code`: the first estimate year by code (fetch_naver_annual_consensus_batch).
    A `hist_data` value may end with the KRX price and the quote's day
    (_fetch_kr_rows): the book value is computed with the first, on the market
    cap's basis (docs/ui.md 8.97); the second is the row's "quote_day", so the
    60 s tick sees the next session start even at an unchanged price (8.128)."""
    results = []
    for item in results_list:
        ticker = item['Code']
        if ticker not in hist_data:
            continue
        name, marcap, current_price, changes, *rest = hist_data[ticker]
        annual = (annual_by_code or {}).get(ticker) or {}
        row = {
            "ticker": ticker,
            "name": name,
            "market": market,
            "price": current_price,
            "market_cap": marcap,
            "currency": "₩",
            "changes": changes,
            **_kr_per_fields(per_by_code.get(ticker), current_price, annual),
        }
        if rest:
            row["cap_price"] = rest[0]
        if len(rest) > 1 and rest[1] is not None:
            row["quote_day"] = rest[1].isoformat()
        row.update(pbr_fields(row, (per_by_code.get(ticker) or {}).get("bps"),
                              annual.get("bps")))
        results.append(row)
    return results


# Each Universe market's index for the Beta column (docs/ui.md 8.166).
BETA_BENCHMARKS = {"KOSPI": "^KS11", "KOSDAQ": "^KQ11", "S&P500": "^GSPC", "NASDAQ 100": "^NDX"}


def _beta_history(ticker):
    """The daily history a row's changes were computed from (a cache hit after the
    build): Naver's for a KR code, Yahoo's closes without dividends for a US one (8.154)."""
    if is_kr_code(ticker):
        return get_historical_data(ticker, start_date())
    return get_valuation_history(ticker, start_date())


def attach_betas(rows: list, market: str) -> list:
    """`rows` with "beta" and "beta_n" (the returns it took) on every stock row,
    against BETA_BENCHMARKS[market] (data.indicators.market_beta; None when it
    cannot be computed), and the pair under `market` in the row's "betas": a name
    in two markets is one row, and switching its market switches the pair
    (merge_market_betas, use_market_beta; code review/codex.md 2026-12-15).
    The index is read once for the whole list. Returned unchanged for a market
    without an index or when the index has no history."""
    bench_ticker = BETA_BENCHMARKS.get(market)
    if not bench_ticker or not rows:
        return rows
    try:
        bench = get_historical_data(bench_ticker, start_date())
    except Exception:
        # kept broad: the history router spans several third-party libraries; the rows stand without a beta.
        logger.warning("attach_betas: no history for %s", bench_ticker, exc_info=True)
        return rows
    if bench.is_empty():
        logger.info("attach_betas: %s has no daily history; %s rows get no beta", bench_ticker, market)
        return rows
    for row in rows:
        ticker = row.get("ticker")
        if not ticker or row.get("is_index"):
            continue
        try:
            got = market_beta(_beta_history(ticker), bench, ticker)
        except Exception:
            # boundary: one row's history must not drop the others' beta.
            logger.warning("attach_betas failed for ticker=%s", ticker, exc_info=True)
            got = None
        row["beta"], row["beta_n"] = got if got else (None, None)
        row["betas"] = {market: [row["beta"], row["beta_n"]]}
    return rows


def merge_market_betas(kept: dict, other: dict) -> None:
    """Add `other`'s per-market betas to `kept`, the one row a name in two
    markets keeps; `kept`'s own shown beta is left as it is."""
    extra = other.get("betas") or {}
    if extra:
        kept["betas"] = {**extra, **(kept.get("betas") or {})}


def use_market_beta(row: dict, market: str) -> None:
    """Show the beta `row` has against `market`'s index (a row moved to its other
    market); none when that market's pair was never computed."""
    pair = (row.get("betas") or {}).get(market)
    row["beta"], row["beta_n"] = (pair[0], pair[1]) if pair else (None, None)


def fetch_kr_market_data(market="KOSPI", top_n=200, progress_callback=None):
    try:
        results_list = _kr_listing(market, top_n)
        if not results_list:
            logger.error("fetch_kr_market_data: all listing sources failed for market=%s", market)
            return []

        all_codes = [r['Code'] for r in results_list]
        _bg_exe = ThreadPoolExecutor(max_workers=3)
        try:
            _f_prices = _bg_exe.submit(get_kr_quotes, all_codes, nxt=True)   # Universe rows (8.97, 8.102)
            _f_per    = _bg_exe.submit(fetch_naver_per_batch, all_codes)
            _f_annual = _bg_exe.submit(fetch_naver_annual_consensus_batch, all_codes)
            naver_quotes = _f_prices.result()
            hist_data = _fetch_kr_rows(results_list, naver_quotes, progress_callback)
            if not any(fields[2] > 0 for fields in hist_data.values()):
                # The listing was read and then neither a quote nor a daily bar came for
                # any stock (the network went, or was not up yet): rows at price 0 are
                # no rows. The market counts as failed, so the screen keeps its previous
                # rows and the load is tried again (code review/codex.md 2026-12-17).
                logger.error("fetch_kr_market_data: no price for any of %d %s stocks; the market counts as failed",
                             len(results_list), market)
                return []
            per_by_code = _f_per.result()
            annual_by_code = _f_annual.result()
        finally:
            _bg_exe.shutdown(wait=False)

        return _assemble_kr_results(results_list, hist_data, market, per_by_code, annual_by_code)
    except Exception:
        # boundary: contract is [] on any failure; one market's build must not take the refresh down.
        logger.error("fetch_kr_market_data failed for market=%s", market, exc_info=True)
        return []


def fetch_market_data(market, top_n, progress_callback=None):
    """A Universe market's rows, each stock with its beta to the market's index (8.166)."""
    if market in ("KOSPI", "KOSDAQ"):
        rows = fetch_kr_market_data(market, top_n, progress_callback)
    else:
        rows = fetch_us_market_data(market, top_n, progress_callback)
    return attach_betas(rows, market)


def fetch_index_members(market: str, top_n: int) -> list:
    """The stock rows of a Universe market with only what its index's PER / PBR is
    summed from (price, cap, EPS, BPS; ui.index_valuation), for a market switched
    off in the table (docs/ui.md 8.131). No daily bars, so seconds instead of a
    full build. [] on failure."""
    try:
        if market not in ("KOSPI", "KOSDAQ"):
            return fetch_us_index_members(market, top_n)
        listing = _kr_listing(market, top_n)
        codes = [r['Code'] for r in listing]
        # The three at once, as fetch_kr_market_data asks them (code review/gemini.md
        # 2026-12-12 P2): the same pools, so no more requests at a time than a full build.
        with ThreadPoolExecutor(max_workers=3) as exe:
            f_quotes = exe.submit(get_kr_quotes, codes, nxt=True)
            f_per = exe.submit(fetch_naver_per_batch, codes)
            f_annual = exe.submit(fetch_naver_annual_consensus_batch, codes)
            quotes = f_quotes.result()
            per_by_code, annual_by_code = f_per.result(), f_annual.result()
        hist = {}
        for r in listing:
            quote = quotes.get(r['Code'])
            if quote is not None:
                krx_price, _day = _krx_basis(quote, quote.price)
                hist[r['Code']] = (r['Name'], r['Marcap'], quote.price, {}, krx_price)
        return _assemble_kr_results(listing, hist, market, per_by_code, annual_by_code)
    except Exception:
        # boundary: contract is [] on any failure; the index cells keep their last members.
        logger.warning("fetch_index_members failed for market=%s", market, exc_info=True)
        return []


def _match_krx_rows(ticker, search_term):
    """Rows of the KRX listing for `ticker`: by code, then ISU_CD, then the exact and
    finally the partial normalised name."""
    df_krx = get_stock_listing('KRX')
    row_krx = df_krx[df_krx['Code'] == ticker]
    if row_krx.empty and 'ISU_CD' in df_krx.columns:
        row_krx = df_krx[df_krx['ISU_CD'] == ticker]

    if row_krx.empty:
        df_krx_norm = _get_listing_with_norm('KRX')
        row_exact = df_krx_norm[df_krx_norm['NameNorm'] == search_term]
        row_krx = row_exact if not row_exact.empty else \
                  df_krx_norm[df_krx_norm['NameNorm'].str.contains(search_term, na=False, regex=False)]
    return row_krx


def _listed_market(target, requested):
    """The market a KRX listing row is on, KOSPI or KOSDAQ (the KOSDAQ GLOBAL
    segment is KOSDAQ). `requested` where the app has no market for it (KONEX)
    or the listing has no Market column (docs/ui.md 8.128)."""
    listed = str(target.get('Market', '')).upper()
    if 'KOSDAQ' in listed:
        return 'KOSDAQ'
    return 'KOSPI' if listed == 'KOSPI' else requested


def _search_krx_and_etf(market, ticker):
    """First KR lookup: the KRX listing, then the KR ETF listing. Returns
    fetch_single_stock's (result, None) on a match, else None. A listed stock's
    row is on its own market, whichever one was asked for; an ETF keeps the
    requested one (the ETF listing names none)."""
    search_term = re.sub(r'[\s_]+', '', ticker.upper())
    row_krx = _match_krx_rows(ticker, search_term)

    if row_krx.empty:
        df_etf_norm = _get_listing_with_norm('ETF/KR')
        row_etf = df_etf_norm[df_etf_norm['Symbol'] == ticker]
        if row_etf.empty:
            row_etf = df_etf_norm[df_etf_norm['NameNorm'].str.contains(search_term, na=False, regex=False)]
        if not row_etf.empty:
            target = row_etf.iloc[0]
            code = str(target.get('Symbol', ticker))
            if code.isdigit():
                code = code.zfill(6)
            name = str(target.get('Name', ticker))
            return _build_kr_stock_res(code, name, market, 0), None
    else:
        target = row_krx.iloc[0]
        code = str(target.get('Code', ticker)).zfill(6)
        name = str(target.get('Name', ticker))
        marcap = safe_float(target.get('Marcap', 0))
        return _build_kr_stock_res(code, name, _listed_market(target, market), marcap), None
    return None


def _fetch_single_kr(market, ticker):
    """fetch_single_stock for KOSPI/KOSDAQ: KRX/ETF search, then a bare KR code, then
    the market's own listing by code or name."""
    try:
        found = _search_krx_and_etf(market, ticker)
        if found is not None:
            return found
    except Exception:
        # boundary: best-effort first lookup over pandas listings and the network; any failure falls through to the lookups below.
        logger.warning("KRX search error for ticker='%s'", ticker, exc_info=True)

    if is_kr_code(ticker):
        res = _build_kr_stock_res(ticker, "", market, 0)
        # A code no source knows builds a row with no name and price 0: that is
        # "not found", not a stock (the listing lookup below is the last chance).
        if res.get("name") or safe_float(res.get("price")) > 0:
            return res, None

    df_listing = get_stock_listing(market)
    row = df_listing[df_listing['Code'] == ticker]
    if row.empty:
        row = df_listing[df_listing['Name'].str.upper().str.contains(ticker.upper(), na=False, regex=False)]
    if not row.empty:
        target = row.iloc[0]
        code = str(target.get('Code', ticker)).zfill(6)
        name = str(target.get('Name', ticker))
        marcap = safe_float(target.get('Marcap', target.get('MarCap', 0)))
        return _build_kr_stock_res(code, name, market, marcap), None

    return None, f"Ticker/Name '{ticker}' not found in {market}"


def _fetch_us_close(ticker):
    """The daily history the 60 s update reads too -- Yahoo's closes as listed, not
    adjusted for dividends (get_valuation_history, docs/ui.md 8.154) -- and its last
    non-null close in USD (0.0 when there is none)."""
    df_p = get_valuation_history(ticker, start_date())
    if df_p.is_empty():
        return df_p, 0.0
    close_s = df_p.get_column("Close").drop_nulls()
    return df_p, (float(close_s[-1]) if len(close_s) > 0 else 0.0)


def _yf_name_and_marcap(ticker, yf_symbol):
    """(name, USD market cap, info dict) from yfinance. On failure the name stays the
    ticker, the cap 0, and info whatever yfinance returned before the failure."""
    name = ticker
    usd_marcap = 0
    inf: dict = {}

    try:
        import yfinance as yf
        yft = yf.Ticker(yf_symbol, session=_YF_SESSION)
        inf = yft.info
        usd_marcap = inf.get('marketCap') or inf.get('totalAssets') or 0
        name = inf.get('longName') or inf.get('shortName') or ticker
    except Exception:
        # kept broad: yfinance raises arbitrary third-party exception types.
        logger.debug("yfinance info failed for %s", yf_symbol, exc_info=True)
    return name, usd_marcap, inf


def _yq_name_and_marcap(ticker, yf_symbol, name, usd_marcap):
    """yahooquery fallback for the name and USD market cap; whatever it cannot fill
    is returned unchanged."""
    try:
        from yahooquery import Ticker as YQTicker
        yq = YQTicker(yf_symbol)
        detail = yq.summary_detail.get(yf_symbol, {})
        qt = yq.quote_type.get(yf_symbol, {})
        if isinstance(detail, dict):
            usd_marcap = detail.get('marketCap') or detail.get('totalAssets', 0) or 0
        if isinstance(qt, dict):
            name = qt.get('longName') or qt.get('shortName') or ticker
    except Exception:
        # kept broad: yahooquery raises arbitrary third-party exception types.
        logger.debug("yahooquery summary_detail failed for %s", yf_symbol, exc_info=True)
    return name, usd_marcap


def yahoo_company_name(market: str, ticker: str) -> str | None:
    """The long (else short) name Yahoo's quoteType gives `ticker`, asked by
    its Yahoo symbol (KOSPI .KS, KOSDAQ .KQ, BRK.B as BRK-B); None when
    Yahoo has none or the call fails. TickerValidateThread's second source;
    it called yahooquery itself until the code review of 2026-12-12 (P2)."""
    if market == "KOSPI":
        symbol = f"{ticker}.KS"
    elif market == "KOSDAQ":
        symbol = f"{ticker}.KQ"
    else:
        symbol = ticker.replace(".", "-")
    try:
        from yahooquery import Ticker as YQTicker
        qt = YQTicker(symbol).quote_type
    except Exception:
        # kept broad: yahooquery raises arbitrary third-party exception types.
        logger.debug("yahooquery company-name lookup failed for ticker=%s", ticker, exc_info=True)
        return None
    row = qt.get(symbol) if isinstance(qt, dict) else None
    if not isinstance(row, dict):
        return None
    return row.get('longName') or row.get('shortName') or None


def _info_price(inf):
    return (inf.get('currentPrice') or inf.get('regularMarketPrice')) if isinstance(inf, dict) else None


def _per_from_info(inf, ticker, eps_current_year=None):
    """(trailing, forward) PER from a yfinance info dict, rounded to 0.1; None for a
    missing, non-numeric or NaN value. The forward PER is price / this fiscal
    year's consensus EPS (`eps_current_year`, collectors.yahoo.current_year_eps),
    not yfinance's forwardPE, which is on next year's (2026-11-30)."""
    trailing_per = None
    try:
        tpe = inf.get('trailingPE') if isinstance(inf, dict) else None
        if tpe is not None and isinstance(tpe, (int, float)) and tpe == tpe:
            trailing_per = round(float(tpe), 1)
        if trailing_per is None and isinstance(inf, dict):
            # No trailingPE for a negative trailing EPS: show the negative PER.
            trailing_per = per_from_eps(_info_price(inf), inf.get('trailingEps'))
    except (TypeError, ValueError):
        logger.debug("PER extraction failed for %s", ticker, exc_info=True)
    return trailing_per, per_from_eps(_info_price(inf), eps_current_year)


def _eps_from_info(inf, eps_current_year=None) -> dict:
    """The row's EPS fields (USD) for data.cache.refresh_row_per: trailingEps from a
    yfinance info dict and the current-year consensus EPS; None for a missing or NaN value."""
    v = inf.get('trailingEps') if isinstance(inf, dict) else None
    return {"eps_trailing": float(v) if isinstance(v, (int, float)) and v == v else None,
            "eps_forward": eps_current_year}


def _fetch_single_us(market, ticker):
    """fetch_single_stock for a US market: price history, name and market cap
    from yfinance (yahooquery when the cap is missing), changes and PER. Without
    daily bars the live quote alone makes the row, as in the bulk build; its
    period changes are then empty (docs/ui.md 8.136)."""
    fx_rate = get_usd_krw_rate()
    yf_symbol = ticker.replace(".", "-")

    df_p, usd_price = _fetch_us_close(ticker)
    name, usd_marcap, inf = _yf_name_and_marcap(ticker, yf_symbol)
    live = safe_float(_info_price(inf), 0.0)
    if usd_price == 0 and not live > 0:
        return None, f"Could not fetch price for '{ticker}'"
    if usd_marcap == 0:
        name, usd_marcap = _yq_name_and_marcap(ticker, yf_symbol, name, usd_marcap)

    # The live quote and its day when Yahoo gave one, else the last daily close:
    # price, changes and PER are then on one price (docs/ui.md 8.128).
    quote_date = None
    if live > 0:
        usd_price, quote_date = live, quote_traded_on(inf)
    changes = fetch_historical_changes(yf_symbol, usd_price, df_p, quote_date=quote_date)
    eps_cy = quote_current_year_eps({yf_symbol: inf}).get(yf_symbol) if inf else None
    trailing_per, forward_per = _per_from_info(inf, ticker, eps_cy)

    row = {
        "ticker": ticker,
        "name": name,
        "market": market,
        "price": usd_price * fx_rate,
        "market_cap": usd_marcap * fx_rate,
        "usd_market_cap": usd_marcap,
        "usd_price": usd_price,
        "cap_price": usd_price,
        "currency": "$",
        "changes": changes,
        "trailing_per": trailing_per,
        "forward_per": forward_per,
        **_eps_from_info(inf, eps_cy),
    }
    if quote_date is not None:
        row["quote_day"] = quote_date.isoformat()
    refresh_row_per(row)
    # Yahoo's book value for an American company, Naver's ratio for the rest: an ADR may be
    # several ordinary shares (docs/ui.md 8.134). No consensus BPS for US names.
    bps = quote_bps(inf) if isinstance(inf, dict) and inf.get("country") == "United States" else None
    bps = fill_missing_bps({ticker: bps}, nasdaq_first="NASDAQ" in str(market).upper()).get(ticker)
    row.update(pbr_fields(row, bps, None))
    return row, None


def fetch_single_stock(market, ticker):
    """Fetches data for a single stock by market and ticker symbol; the row has
    its beta to the index of the market it is listed in (8.166)."""
    try:
        if market in ("KOSPI", "KOSDAQ"):
            row, error = _fetch_single_kr(market, ticker)
        else:
            row, error = _fetch_single_us(market, ticker)
        if row is not None:
            attach_betas([row], row.get("market") or market)
        return row, error
    except Exception as e:
        # boundary: contract is (None, message) on any failure; the caller shows the message.
        logger.warning("fetch_single_stock failed for market=%s ticker=%s", market, ticker, exc_info=True)
        return None, str(e)


def _index_lookback_start(target: date) -> str:
    """Start of the history window for a `target` date lookup. The default
    watchlist window (start_date(), 410 days) is reused while the target falls
    inside it; older targets widen it to Jan 1 of the year before, so the
    Total Assets tab keeps its KOSPI columns once its first snapshot ages
    past 410 days (review_agy.md 2.3, 2026-09-29). Year-aligned starts keep
    the number of distinct _HIST_CACHE keys small."""
    default = start_date()
    if target.isoformat() >= default:
        return default
    return f"{target.year - 1}-01-01"


def get_index_close_for_date(ticker: str, date_str: str) -> float:
    """Returns the closing price for an index/ticker for a specific date (YYYY-MM-DD)."""
    try:
        target = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        logger.debug("get_index_close_for_date: bad date %r", date_str)
        return 0.0
    df = get_historical_data(ticker, _index_lookback_start(target))
    if df is not None and not df.is_empty():
        try:
            closes = df.filter(pl.col("Date") <= target).get_column("Close").drop_nulls()
            if len(closes) > 0:
                return float(closes[-1])
        except (pl.exceptions.PolarsError, IndexError):
            logger.debug("get_index_close_for_date failed for ticker=%s date=%s", ticker, date_str, exc_info=True)
    return 0.0


_PANDAS_SERIES_LOADERS = {
    "JP10YT": _get_jp10y_df,
    "KR3YT": _get_kr3y_df,
    "VKOSPI": _get_vkospi_pdf,
}


def _naver_code_for(ticker: str):
    """Naver siseJson symbol for a ticker, or None if Naver is not its source."""
    index = kr_index_name(ticker)
    if index:
        return index
    if is_kr_code(ticker):
        return ticker
    return None


def _load_ohlcv_window(ticker: str, start: str, end: str = None) -> pl.DataFrame:
    """Daily OHLCV for [start, end] (end=None -> today) as polars, picking the
    source by ticker type: the day-cached pandas series for bonds/VKOSPI, Naver
    for KR indices and KRX codes, FinanceDataReader for everything else (and as
    the fallback when Naver returns nothing)."""
    loader = _PANDAS_SERIES_LOADERS.get(ticker)
    if loader is not None:
        df_pd = loader()
        if df_pd is None:
            return pl.DataFrame()
        df_pd = df_pd[df_pd.index >= start]
        if end:
            df_pd = df_pd[df_pd.index <= end]
        return _to_polars(df_pd)

    naver_code = _naver_code_for(ticker)
    if naver_code is not None:
        # A stock code may come from KIS when Naver gives nothing (8.104, the chart's context).
        df_kr = kr_daily_history(naver_code, start) if is_kr_code(naver_code) else _fast_kr_history(naver_code, start)
        if not df_kr.is_empty():
            if end:
                end_dt = datetime.strptime(end, "%Y-%m-%d").date()
                df_kr = df_kr.filter(pl.col("Date") <= end_dt)
            return df_kr

    symbol = yahoo_symbol(ticker)     # FDR asks Yahoo, which spells BRK.B as BRK-B (docs/ui.md 8.135)
    df_pd = fdr_call(fdr.DataReader, symbol, start, end) if end else fdr_call(fdr.DataReader, symbol, start)
    df = _to_polars(df_pd)
    # Yahoo lists a round-the-clock instrument's Sundays and the US holidays
    # (DX-Y.NYB: ~52 a year) as rows with no price. They are no sessions: kept,
    # they broke the chart's close line every week and left the strict SMA
    # columns empty throughout (add_chart_mas never skips a missing close).
    if "Close" in df.columns:
        df = df.filter(pl.col("Close").is_not_null() & pl.col("Close").is_not_nan())
    return df


# Valid sessions loaded ahead of the first shown day so a 200-day average
# has a value there (docs/ma60_unification_2026-11-18.md 1.6).
_WARMUP_BARS = 199


def _date_lit(df: pl.DataFrame, d: date) -> pl.Expr:
    """`d` as a literal of `df`'s Date dtype (Date or Datetime)."""
    return pl.lit(d).cast(df.schema["Date"])


def _as_date(v) -> date:
    return v.date() if isinstance(v, datetime) else v


def _load_with_warmup(ticker: str, display_start: date, end: date = None,
                      bars: int = _WARMUP_BARS) -> pl.DataFrame:
    """_load_ohlcv_window from early enough that `bars` valid closes precede
    `display_start`. A calendar guess (~1.5 calendar days a session) is
    doubled while the count falls short (a trading halt before the shown
    range), until a longer request brings no older bar: then the history
    simply begins there (a new listing) and the frame is returned as it is --
    its first averages stay missing, they are never back-filled."""
    end_s = end.strftime("%Y-%m-%d") if end else None
    days = int(bars * 365 / 240) + 14
    df, first = pl.DataFrame(), None
    for _ in range(4):
        start = display_start - timedelta(days=days)
        longer = _load_ohlcv_window(ticker, start.strftime("%Y-%m-%d"), end_s)
        if longer.is_empty() or "Close" not in longer.columns:
            return df if not df.is_empty() else longer
        new_first = _as_date(longer.get_column("Date")[0])
        if first is not None and new_first >= first:
            return df                       # nothing older exists
        df, first = longer, new_first
        before = df.filter((pl.col("Date") < _date_lit(df, display_start)) & pl.col("Close").is_not_null()).height
        if before >= bars:
            return df
        days *= 3
    return df


def fetch_stock_ma_multi(ticker, market, windows=(10, 20, 60), days=3650, target_year=None):
    """Fetches OHLCV for a single stock and computes MA/RSI using Polars.

    target_year=None: the trailing `days` calendar days (at least 3x the
    widest window) are shown. target_year=YYYY: Sep 1 of the prior year
    through Dec 31 of that year.

    RSI, the MA<w> columns and the divergence ratios come from
    _compute_indicators over the shown range exactly as before. The chart's
    strict SMA20/50/60/200 columns are computed over a longer frame
    (_load_with_warmup) and joined on Date, so they have values from the
    first shown day whenever the history exists (2026-11-18).
    """
    try:
        if target_year is not None:
            display_start = date(target_year - 1, 9, 1)
            end = date(target_year, 12, 31)
        else:
            max_window = max(windows)
            display_start = (datetime.now() - timedelta(days=max(days, max_window * 3))).date()
            end = None

        full = _load_with_warmup(ticker, display_start, end)
        if full.is_empty():
            return None, f"No data for '{ticker}'."
        shown = full.filter(pl.col("Date") >= _date_lit(full, display_start))
        if shown.is_empty():
            return None, f"No data for '{ticker}'."
        df = _compute_indicators(shown, windows)
        sma_cols = [chart_ma_column(w) for w in CHART_MA_WINDOWS]
        chart = (add_chart_mas(full.select(["Date", "Close"]), CHART_MA_WINDOWS)
                 .select(["Date", *sma_cols])
                 .unique(subset="Date", keep="last", maintain_order=True)
                 .with_columns(pl.col("Date").cast(df.schema["Date"])))
        return df.join(chart, on="Date", how="left"), None
    except Exception as e:
        # boundary: contract is (None, message) on any failure; FinanceDataReader raises arbitrary types.
        logger.warning("fetch_stock_ma_multi failed for ticker=%s", ticker, exc_info=True)
        return None, str(e)


# Stock markets whose MA chart can overlay the market's index (user direction
# 2026-11-17): market key -> its INDEX_TICKERS label. The label is the
# market key itself ("NASDAQ 100" is ^NDX).
MARKET_INDEX_LABELS = {"KOSPI": "KOSPI", "KOSDAQ": "KOSDAQ", "NASDAQ 100": "NASDAQ 100", "S&P500": "S&P500"}
MARKET_INDEX_MARKETS = tuple(MARKET_INDEX_LABELS)


def attach_market_index(df: pl.DataFrame, market: str) -> pl.DataFrame:
    """`df` (a stock's daily frame) with a "MarketIndex" column: the close of
    the index of `market` on each of its dates (null where the index has no
    bar). Returned unchanged for other markets or when the index cannot be
    loaded -- the chart then simply has no index line."""
    if market not in MARKET_INDEX_MARKETS or df is None or df.is_empty() or "Date" not in df.columns:
        return df
    fdr_ticker = INDEX_TICKERS[MARKET_INDEX_LABELS[market]][0]
    try:
        first = df.get_column("Date")[0]
        idx = _load_ohlcv_window(fdr_ticker, first.strftime("%Y-%m-%d"))
        if idx.is_empty() or "Close" not in idx.columns:
            return df
        idx = idx.select([
            pl.col("Date").cast(df.schema["Date"]),
            pl.col("Close").cast(pl.Float64).alias("MarketIndex"),
        ]).unique(subset="Date", keep="last")
        return df.join(idx, on="Date", how="left")
    except Exception:
        # kept broad: FinanceDataReader raises arbitrary third-party exception types.
        logger.warning("attach_market_index failed for market=%s", market, exc_info=True)
        return df


KOSPI_EQUAL_WEIGHT_CODE = "252650"   # KODEX 200 equal-weight ETF: the KOSPI chart's EqualWeight line


def attach_equal_weight(df: pl.DataFrame) -> pl.DataFrame:
    """`df` (KOSPI's daily frame) with an "EqualWeight" column: the close of
    the KODEX 200 equal-weight ETF on each of its dates (FinanceDataReader).
    Returned unchanged when the series cannot be loaded. StockMaThread called
    FinanceDataReader itself until the code review of 2026-12-12 (P2)."""
    if df is None or df.is_empty() or "Date" not in df.columns:
        return df
    try:
        first = df.get_column("Date")[0].strftime("%Y-%m-%d")
        ew_df = _to_polars(fdr_call(fdr.DataReader, KOSPI_EQUAL_WEIGHT_CODE, first))
        if ew_df.is_empty() or "Close" not in ew_df.columns:
            return df
        return df.join(ew_df.select([pl.col("Date"), pl.col("Close").alias("EqualWeight")]), on="Date", how="left")
    except Exception:
        # kept broad: FinanceDataReader raises arbitrary third-party exception types.
        logger.warning("Error fetching KODEX 200 EW", exc_info=True)
        return df


def fetch_indice_as_stock(label_ticker):
    label, (fdr_ticker, _color) = label_ticker
    is_bond = label in ("US10YT", "JP10YT", "KR3YT")

    try:
        if label == "JP10YT":
            df = _to_polars(_get_jp10y_df())
        elif label == "KR3YT":
            df = _to_polars(_get_kr3y_df())
        elif label == "VKOSPI":
            df = _to_polars(_get_vkospi_pdf())
        else:
            # KOSPI / KOSDAQ too: get_historical_data asks Naver first and falls back to
            # Yahoo's ^KS11 / ^KQ11 (docs/ui.md 8.124). Calling _fast_kr_history here
            # skipped that, so a Naver outage dropped the index row and the breadth /
            # flow cells that ride on it.
            df = get_historical_data(fdr_ticker, start_date())

        if df.is_empty():
            logger.info("Index %s: no daily history; its row is left out", label)
            return None
        close_series = df.get_column("Close").drop_nulls()
        val = close_series[-1] if len(close_series) > 0 else None
        current_price = float(val) if val is not None else 0.0

        # For domestic indices, attempt to get exact real-time quote from polling API
        if label in ("KOSPI", "KOSDAQ") or fdr_ticker in ("^KS11", "^KQ11"):
            try:
                rt_dict = get_kr_index_prices([label])
                rt_val = rt_dict.get(fdr_ticker) or rt_dict.get(label)
                if rt_val is not None and rt_val > 0:
                    current_price = float(rt_val)
            except (TypeError, ValueError):
                logger.debug("Realtime index quote for %s failed; keeping last close", label, exc_info=True)

        # VKOSPI: KIS's figure of the session under way, measured against the last close (8.141).
        live_day = live_change = None
        if label == "VKOSPI":
            live = _vkospi_live()
            if live is not None:
                (current_price, live_change), live_day = live, datetime.now(_KST).date()

        if is_bond:
            chg_mode = 'bp'
        elif label in ('VIX', 'WTI', 'VKOSPI', 'USD/KRW'):     # USD/KRW: won, as quoted in Korea
            chg_mode = 'abs'
        else:
            chg_mode = 'pct'

        changes = fetch_historical_changes(fdr_ticker, current_price, df, mode=chg_mode, quote_date=live_day)
        if live_change is not None:
            changes["1d"] = live_change      # KIS's own, not the series' (8.153)
        name = _INDEX_DISPLAY_NAMES.get(label, label)
        order = _INDEX_ORDER.get(name, 99)
        # A close-only series (VKOSPI: KRX publishes a session the next morning) says
        # which session its figure is, for the Dashboard card (docs/ui.md 8.122).
        # A live figure (VKOSPI from KIS, 8.141) is today's: "live" tells the card not to
        # read it as a published close.
        as_of = None
        if live_day is not None:
            as_of = live_day.isoformat()
        elif label in _CLOSE_ONLY_INDICES:
            last = df.filter(pl.col("Close").is_not_null()).get_column("Date")
            as_of = str(last[-1])[:10] if len(last) else None

        return {
            "ticker": fdr_ticker,
            "name": name,
            "market": "Index",
            "price": current_price,
            "market_cap": float('inf'),
            "usd_price": current_price,
            "currency": "%" if is_bond else ("$" if label == "WTI" else ""),
            "changes": changes,
            "is_index": True,
            "is_bond": is_bond,
            "change_mode": chg_mode,
            "index_order": order,
            "as_of": as_of,
            "live": live_day is not None,
        }
    except Exception:
        # boundary: one index must not drop the others; contract is None on any failure.
        logger.error("Index fetch failed for label=%s", label, exc_info=True)
        return None


def refresh_close_only_rows(rows: list) -> bool:
    """Bring the close-only index rows (VKOSPI) of a Universe row list up to
    date, in place: the 60 s tick calls it, since KRX publishes a session the
    next morning -- after the day's first full refresh -- and the series is
    asked again at most once per _HIST_CACHE_STALE_TTL (krx._get_vkospi_pdf);
    while the session runs the row follows KIS's live figure (8.141). True
    when a row moved."""
    moved = False
    for label in _CLOSE_ONLY_INDICES:
        ticker = INDEX_TICKERS[label][0]
        row = next((r for r in rows if r.get("is_index") and r.get("ticker") == ticker), None)
        if row is None:
            continue
        new = fetch_indice_as_stock((label, INDEX_TICKERS[label]))
        if new and new.get("as_of") and (new["as_of"] != row.get("as_of") or new["price"] != row.get("price")
                                         or bool(new.get("live")) != bool(row.get("live"))):
            for key in ("price", "usd_price", "changes", "as_of", "live"):
                row[key] = new[key]
            moved = True
    return moved


def fetch_major_indices_as_stocks(labels=None):
    """The index rows, in display order. `labels`: only these INDEX_TICKERS keys (the
    web server's retry of the indices a load brought no row for), None for all."""
    wanted = [item for item in INDEX_TICKERS.items() if labels is None or item[0] in set(labels)]
    n = len(wanted)
    results = []
    # KOSPI / KOSDAQ breadth and foreign net buying ride on their index rows (8.108).
    # They are asked beside the indices, on stand-ins for those rows, and copied onto
    # them afterwards (code review/gemini.md 2026-12-12 P0: they used to wait for the
    # whole index pool).
    asked = {ticker for _label, (ticker, _color) in wanted}
    stand_ins = [{"ticker": t, "is_index": True} for t in (*PULSE_INDEX_TICKER.values(), "^TNX") if t in asked]
    with ThreadPoolExecutor(max_workers=n + 1) as executor:
        pulse = executor.submit(attach_market_pulse, stand_ins)
        futures = {executor.submit(fetch_indice_as_stock, item): item for item in wanted}
        for future in as_completed(futures):
            res = future.result()
            if res:
                results.append(res)
        try:
            pulse.result()
        except Exception:
            # boundary: the pulse is extra; the index rows stand without it.
            logger.warning("Market pulse failed", exc_info=True)
    results.sort(key=lambda x: x.get('index_order', 99))
    by_ticker = {r.get("ticker"): r for r in results}
    for stand_in in stand_ins:
        row = by_ticker.get(stand_in["ticker"])
        if row is not None:
            row.update({k: v for k, v in stand_in.items() if k not in ("ticker", "is_index")})
    return results
