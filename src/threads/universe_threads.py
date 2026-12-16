"""threads/universe_threads.py — the Trading Universe's threads: the full load
(AllDataFetchThread), the 60-second lightweight quote refresh
(UniverseLightweightFetchThread), one added stock (SingleStockFetchThread) and
the ticker check of the trade-edit dialog (TickerValidateThread).

Split out of threads/fetch_threads.py on 2026-12-03 (code review gemini.md #1).
"""
import logging
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date as _date

from PyQt6.QtCore import QThread, pyqtSignal

from i18n import tr
from data_fetcher import (
    ATR_PERIOD,
    ATR_PERIODS,
    atr_history,
    atr_key,
    fetch_index_members,
    fetch_market_data,
    fetch_single_stock,
    merge_market_betas,
    _fetch_naver_info,
    yahoo_company_name,
    INDEX_TICKERS,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Single stock fetch thread
# ---------------------------------------------------------------------------
class SingleStockFetchThread(QThread):
    """Background thread to fetch a single stock without blocking the UI.

    finished(result | None, error, ticker): the requested ticker is echoed so
    callers that fan out several lookups can tell the results apart in a bound
    method slot."""
    finished = pyqtSignal(object, str, str)

    def __init__(self, market, ticker):
        super().__init__()
        self.market = market
        self.ticker = ticker

    def run(self):
        try:
            result, error = fetch_single_stock(self.market, self.ticker)
        except Exception as e:
            # boundary: QThread.run; always emit so the Add button is re-enabled (review_agy H7).
            logger.error("SingleStockFetchThread failed for %s", self.ticker, exc_info=True)
            result, error = None, str(e) or type(e).__name__
        self.finished.emit(result, error or "", self.ticker)


# ---------------------------------------------------------------------------
# ATR% chart (docs/ui.md 8.177; the period picked in the toolbar, 8.181)
# ---------------------------------------------------------------------------
class AtrHistoryThread(QThread):
    """The last year of a row's ATR%(period) for its chart window.

    Reads the daily bars the row's own figure was computed from -- a KR code's
    from get_historical_data, a US stock's dividend-unadjusted closes from
    get_valuation_history (as UniverseLightweightFetchThread does, 8.154) --
    mostly from the history cache, so it is no new request after a refresh.
    finished(data | None, error, ticker, serial): data is data.indicators.atr_history's
    dict (its "period" says which ATR); the ticker and the request's serial are
    echoed so the slot needs no closure and can tell this answer from an
    earlier request's."""
    finished = pyqtSignal(object, str, str, int)

    def __init__(self, ticker, serial=0, period=ATR_PERIOD):
        super().__init__()
        self.ticker = ticker
        self.serial = serial
        self.period = period

    def run(self):
        from data_fetcher import get_historical_data, get_valuation_history, is_kr_code, start_date
        data, error = None, ""
        try:
            read = get_historical_data if is_kr_code(self.ticker) else get_valuation_history
            data = atr_history(read(self.ticker, start_date()), self.ticker, period=self.period)
            if data is None:
                error = tr(f"ATR%({self.period})을 계산할 일봉이 부족합니다.",
                           f"Not enough daily bars for ATR%({self.period}).")
        except Exception as e:
            # boundary: QThread.run; always emit so the waiting window gets an answer.
            logger.error("AtrHistoryThread failed for %s", self.ticker, exc_info=True)
            error = str(e) or type(e).__name__
        self.finished.emit(data, error, self.ticker, self.serial)


# ---------------------------------------------------------------------------
# Ticker validation thread (TradeEntryDialog)
# ---------------------------------------------------------------------------
class TickerValidateThread(QThread):
    """Resolve a ticker's display name for TradeEntryDialog without blocking the UI.

    Tries fetch_single_stock first, then falls back to Yahoo (data.market.yahoo_company_name), then (for
    KOSPI/KOSDAQ) Naver — the same three-source chain TradeEntryDialog.on_save()
    used to run synchronously on the UI thread.
    """
    finished = pyqtSignal(bool, str, str)  # is_valid, company, error

    def __init__(self, market, ticker):
        super().__init__()
        self.market = market
        self.ticker = ticker

    def run(self):
        market, ticker = self.market, self.ticker
        is_valid = False
        company = ticker
        err = ""
        try:
            res, err = fetch_single_stock(market, ticker)
            if res is not None:
                is_valid = True
                company = res.get("name", ticker)

            if not is_valid or company == ticker or company.upper() == ticker.upper():
                fetched = yahoo_company_name(market, ticker)
                if fetched:
                    company = fetched
                    is_valid = True

            if (not is_valid or company == ticker or company.upper() == ticker.upper()) and market in ("KOSPI", "KOSDAQ"):
                try:
                    n_nv, _ = _fetch_naver_info(ticker)
                    if n_nv:
                        company = n_nv
                        is_valid = True
                except Exception:
                    # boundary: last fallback of the name chain; _fetch_naver_info handles its own fetch errors, so only bugs land here.
                    logger.warning("Naver company-name lookup failed for ticker=%s", ticker, exc_info=True)
        except Exception as e:
            # boundary: the thread must always emit finished so the dialog is released.
            logger.warning("TickerValidateThread failed for ticker=%s", ticker, exc_info=True)
            err = str(e)

        self.finished.emit(is_valid, company, err or "")


# ---------------------------------------------------------------------------
# All-market data fetch thread (full load)
# ---------------------------------------------------------------------------
# The Trading Universe's markets and how many names each brings, in display
# order (docs/ui.md 2.1). Only the markets switched on in the toolbar are
# fetched; NASDAQ 100 and S&P500 are off by default. Those two are an index's
# constituents, so their number is only a ceiling above the list's length.
UNIVERSE_MARKET_SIZES = {"KOSPI": 500, "KOSDAQ": 700, "NASDAQ 100": 110, "S&P500": 510}
DEFAULT_UNIVERSE_MARKETS = ("KOSPI", "KOSDAQ")


def _merge_market_rows(all_data: list, market_results: dict, markets) -> list:
    """Append each market's rows to `all_data` (the index rows are already in
    it), in display order; returns the markets that came back empty.

    A name in both NASDAQ 100 and S&P500 (AAPL, MSFT, ...) is one row, under
    the first market in display order; `also_in` lists its other markets, so
    switching the first one off keeps the row under the other
    (UniverseTab._rows_for_markets)."""
    empty = []
    first = {x.get("ticker"): x for x in all_data}
    for market in markets:
        rows = market_results.get(market, [])
        for x in rows:
            kept = first.get(x.get("ticker"))
            if kept is None:
                first[x.get("ticker")] = x
                all_data.append(x)
            elif kept.get("market") != market:
                if market not in kept.get("also_in", []):
                    kept.setdefault("also_in", []).append(market)
                merge_market_betas(kept, x)     # its beta against this market's index too (8.166)
        if not rows:
            empty.append(market)
    return empty


class AllDataFetchThread(QThread):
    market_loaded = pyqtSignal(str, list)
    market_progress = pyqtSignal(str, int, int)
    finished_all = pyqtSignal(list)
    # (reason, failed parts) just before finished_all when any part --
    # "Indices" or one of the markets -- raised or came back empty, so the
    # tab can keep its previous rows for those parts (docs/ui.md 8.8).
    failed = pyqtSignal(str, list)

    def __init__(self, markets=DEFAULT_UNIVERSE_MARKETS, include_indices: bool = True):
        """`markets`: which of UNIVERSE_MARKET_SIZES to fetch; `include_indices`
        False for a market switched on after a refresh (only its rows)."""
        super().__init__()
        self.markets = tuple(m for m in UNIVERSE_MARKET_SIZES if m in set(markets))
        self.include_indices = include_indices

    def run(self):
        from data_fetcher import fetch_major_indices_as_stocks

        all_data = []
        failed_parts = []
        try:
            # Indices and the selected markets all at once (2026-11-16: the
            # index step used to finish first, 1.3-2.7 s, before any market
            # started). The rows are still assembled indices first.
            markets_config = [(m, UNIVERSE_MARKET_SIZES[m]) for m in self.markets]

            if self.include_indices:
                self.market_progress.emit("Indices", 0, len(INDEX_TICKERS))
            for market, top_n in markets_config:
                self.market_progress.emit(market, 0, top_n)

            def fetch_market_task(market, top_n):
                def progress_cb(current, total, m=market):
                    self.market_progress.emit(m, current, total)
                return fetch_market_data(market, top_n, progress_cb)

            indices_data = []
            market_results = {}
            n_tasks = len(markets_config) + (1 if self.include_indices else 0)
            with ThreadPoolExecutor(max_workers=max(1, n_tasks)) as executor:
                futures = {executor.submit(fetch_market_task, m, n): m for m, n in markets_config}
                if self.include_indices:
                    futures[executor.submit(fetch_major_indices_as_stocks)] = "Indices"
                for future in as_completed(futures):
                    part = futures[future]
                    try:
                        data = future.result()
                    except Exception as e:
                        # boundary: one part's failure must not lose the others.
                        logger.warning("Error fetching %s: %s", part, e, exc_info=True)
                        if part == "Indices":
                            failed_parts.append("Indices")
                        else:
                            market_results[part] = []
                        continue
                    self.market_loaded.emit(part, data)
                    if part == "Indices":
                        indices_data = data
                        if not data:
                            failed_parts.append("Indices")
                    else:
                        market_results[part] = data
            all_data.extend(indices_data)
            failed_parts += _merge_market_rows(all_data, market_results, self.markets)
            del market_results  # release the intermediate dict to free memory
        except Exception as e:
            # boundary: the thread must reach finally and emit finished.
            logger.warning("Error inside AllDataFetchThread.run: %s", e, exc_info=True)
            failed_parts = (["Indices"] if self.include_indices else []) + list(self.markets)
        finally:
            if failed_parts:
                parts = list(dict.fromkeys(failed_parts))
                self.failed.emit(tr(f"데이터 없음: {', '.join(parts)}", f"no data for {', '.join(parts)}"), parts)
            self.finished_all.emit(all_data)


def _index_members(market):
    return fetch_index_members(market, UNIVERSE_MARKET_SIZES[market])


class IndexMembersThread(QThread):
    """The members behind the index rows' PER / PBR for markets that are switched
    off (docs/ui.md 8.131). finished_all({market: rows}): [] for a market that failed."""
    finished_all = pyqtSignal(dict)

    def __init__(self, markets):
        super().__init__()
        self.markets = tuple(markets)

    def run(self):
        # The markets at once (code review/gemini.md 2026-12-12 P2), as AllDataFetchThread
        # builds them: no more requests at a time than a refresh with them switched on.
        out = {}
        with ThreadPoolExecutor(max_workers=max(1, len(self.markets))) as exe:
            asked = {market: exe.submit(_index_members, market) for market in self.markets}
            for market, future in asked.items():
                try:
                    out[market] = future.result()
                except Exception:
                    # boundary: QThread.run; one market must not lose the others.
                    logger.warning("Index members failed for %s", market, exc_info=True)
                    out[market] = []
        self.finished_all.emit(out)


# ---------------------------------------------------------------------------
# Lightweight universe refresh thread (periodic 60-s tick)
# ---------------------------------------------------------------------------
def _quote_sources(rows: list) -> tuple[list, list, list]:
    """The tickers of `rows` by where their live quote comes from:
    (KR stocks, KR indices, Yahoo -- US stocks, foreign indices, WTI)."""
    kr_tickers, kr_index_tickers, us_yf_tickers = [], [], []
    for item in rows:
        ticker = item.get("ticker", "")
        if not ticker:
            continue
        if item.get("is_index", False):
            if ticker in ("^KS11", "KS11", "KOSPI", "^KQ11", "KQ11", "KOSDAQ"):
                kr_index_tickers.append(ticker)
            elif ticker.startswith("^") or ticker in ("CL=F", "KRW=X", "DX-Y.NYB"):
                us_yf_tickers.append(ticker)
        elif item.get("market") in ("KOSPI", "KOSDAQ"):
            kr_tickers.append(ticker)
        else:
            us_yf_tickers.append(ticker)
    return kr_tickers, kr_index_tickers, us_yf_tickers


_KR3Y = "KR3YT"


def _has_kr3y(rows: list) -> bool:
    """True when the rows hold the KR 3Y yield's index row, whose live quote
    the 60 s tick asks Naver for (docs/ui.md 8.123)."""
    return any(r.get("ticker") == _KR3Y and r.get("is_index") for r in rows)


def _new_quote_day(item: dict, day) -> bool:
    """Store the day the row's quote traded (``quote_day``, ISO); True when it
    moved on from a stored earlier day. A new session that opens at the last
    close leaves the price unchanged, so without this the row kept the last
    session's change until the price moved (docs/ui.md 8.123). The first
    quote of a row only stores its day: the change it shows came with it."""
    if day is None:
        return False
    iso = day.isoformat() if hasattr(day, "isoformat") else str(day)
    old = item.get("quote_day")
    item["quote_day"] = iso
    return old is not None and old != iso


def _usable_price(item: dict, price) -> bool:
    """Whether a quote may be written into the row: a finite number, positive for
    a stock (an index row's WTI can be negative). The collectors drop the rest
    already; a 0 in a US row would lose its KRW rate until the next full
    refresh (docs/ui.md 8.136)."""
    return math.isfinite(price) and price != 0 and (price > 0 or bool(item.get("is_index")))


def _apply_quote(item: dict, new_price: float) -> bool:
    """Write a new quote into a Universe row; False when the price is unchanged.

    A US equity row keeps its quote in usd_price (what the Price cell shows)
    and price in KRW; Yahoo's quote is in USD."""
    usd_row = item.get("currency") == "$" and not item.get("is_index", False)
    if (item.get("usd_price") if usd_row else item.get("price", 0.0)) == new_price:
        return False
    if usd_row:
        old_price, old_usd = item.get("price") or 0.0, item.get("usd_price") or 0.0
        # Same KRW rate as the full refresh used (the row's own ratio).
        item["price"] = new_price * (old_price / old_usd) if old_price > 0 and old_usd > 0 else new_price
        item["usd_price"] = new_price
    else:
        item["price"] = new_price
    return True


# Rows whose reversal one tick brings up to a settled session: their daily
# history is read again then, so a whole Universe is spread over several ticks.
REVERSAL_ROWS_PER_TICK = 100


def _reversal_due(item: dict, settled) -> bool:
    """True when the session the row's quote traded in (`quote_day`) has settled
    (`settled`: data.indicators.session_settled) and the row's reversal pattern
    is still an older session's -- the price no longer moves after the close, so
    nothing else would recompute it (docs/ui.md 8.129). The same for the ATR%
    rank (8.167): it waits for `settled`, the reversal only for the close, so a
    refresh in between left it on the session before until the price moved
    again (code review/codex.md 2026-12-15); both periods' ranks count (8.181).
    `reversal_day` marks a session already done, whatever it gave: once per
    session. A row with the 20-session figure's key but not every other period's
    -- cached before the period choice (8.181) -- is due at once, settled or not
    and whatever `reversal_day` says: nothing else adds the key until the price
    moves."""
    day = item.get("quote_day")
    if not day or item.get("is_index") or item.get("change_mode", "pct") != "pct":
        return False
    changes = item.get("changes") or {}
    if atr_key(ATR_PERIOD) in changes and not all(atr_key(p) in changes for p in ATR_PERIODS):
        return True
    if item.get("reversal_day") == day:
        return False
    found = changes.get("reversal")
    reversal_current = isinstance(found, dict) and str(found.get("date") or "") >= day
    atr_behind = any(isinstance(a, dict) and str(a.get("date") or "") < day
                     for a in (changes.get(atr_key(p)) for p in ATR_PERIODS))
    if reversal_current and not atr_behind:
        return False
    return _quote_day_settled(item, settled)


def _quote_day_settled(item: dict, settled) -> bool:
    """Has the session of the row's quote (`quote_day`) settled?"""
    try:
        return settled(item.get("ticker", ""), _date.fromisoformat(item.get("quote_day") or ""))
    except ValueError:
        return False


def _recheck_failed(old: dict, new: dict) -> bool:
    """A row read again for its settled session or its missing ATR period
    (_reversal_due) got changes from no bars: fetch_historical_changes sets
    "reversal" whenever it read any. Its old changes are kept and the row is
    tried again on a later tick, not wiped to the empty defaults (code review/
    codex.md 2026-12-16 #1 of 8.181)."""
    return "reversal" not in new and bool(old)


# Rows whose changes one tick computes at a time: each may read its daily history
# (Naver's siseJson, which a full refresh asks 20 at a time a market).
CHANGES_WORKERS = 8


def _stand_ins(rows: list) -> list:
    """[(row, its copy)] for the index rows of `rows`: what _on_stand_ins updates."""
    return [(row, dict(row)) for row in rows if row.get("is_index")]


def _on_stand_ins(update, pairs: list) -> tuple[list, BaseException | None]:
    """`update(stand_ins)` (refresh_close_only_rows, attach_market_pulse: each writes
    keys of its own into index rows, in place) on the copies of _stand_ins, so it
    can run while the quotes are written into the rows themselves. ([(row, {key:
    value it wrote})], the exception it raised or None)."""
    before = [dict(stand_in) for _row, stand_in in pairs]
    error = None
    try:
        update([stand_in for _row, stand_in in pairs])
    except Exception as e:
        # boundary: logged by _copy_stand_ins, where the call itself used to be.
        error = e
    return [(row, {k: v for k, v in stand_in.items() if k not in old or old[k] is not v})
            for (row, stand_in), old in zip(pairs, before)], error


def _copy_stand_ins(done: tuple, failure: str) -> None:
    """Write into the rows what _on_stand_ins' update wrote into their stand-ins;
    its exception is logged as `failure`, as the call's own was."""
    written, error = done
    for row, changed in written:
        if changed:
            row.update(changed)
    if error is not None:
        logger.warning(failure, exc_info=error)


class UniverseLightweightFetchThread(QThread):
    finished_all = pyqtSignal(list)
    status_message = pyqtSignal(str)  # short progress text for the shown tab's footer row
    # Emitted just before finished_all when the tick fetched nothing usable:
    # an exception, or no quote at all for the tickers it asked for (the
    # collectors return {} on a network failure instead of raising). A tick
    # that gets some quotes is not a failure. (docs/ui.md 1.10 / 8.7)
    failed = pyqtSignal(str)

    def __init__(self, current_data: list):
        super().__init__()
        # Shallow per-item copy is enough: run() only reassigns top-level keys
        # (price/changes/usd_price) on each item, never mutates nested values
        # in place — a full deepcopy of ~hundreds of nested "changes" dicts
        # every 60s tick is unnecessary work.
        self.current_data = [dict(item) for item in current_data]

    def run(self):
        from data_fetcher import (
            get_kr_quotes,
            get_kr_index_prices,
            fetch_us_quotes,
            fetch_historical_changes,
            refresh_row_cap,
            refresh_row_per,
            session_settled,
            attach_market_pulse,
            get_kr3y_quote,
            get_valuation_history,
            is_kr_code,
            refresh_close_only_rows,
            start_date,
        )

        error = ""
        # Every source at once (code review/gemini.md 2026-12-12 P0: six stages in a row).
        # Not as a `with`: a failed quote stage returns at once, as before, and leaves
        # the side fetches to finish on their own.
        exe = ThreadPoolExecutor(max_workers=5)
        try:
            kr_tickers, kr_index_tickers, us_yf_tickers = _quote_sources(self.current_data)
            # The other sources in the background while this thread asks for the KR
            # quotes; read after them in the order they used to be asked.
            f_index = exe.submit(get_kr_index_prices, kr_index_tickers) if kr_index_tickers else None
            f_us = exe.submit(fetch_us_quotes, us_yf_tickers) if us_yf_tickers else None
            f_kr3y = exe.submit(get_kr3y_quote) if _has_kr3y(self.current_data) else None
            # VKOSPI and the market pulse write only their own keys of the index rows,
            # which no quote below touches: they run on stand-ins beside the quotes and
            # are copied over after them (_on_stand_ins).
            f_close = exe.submit(_on_stand_ins, refresh_close_only_rows, _stand_ins(self.current_data))
            f_pulse = exe.submit(_on_stand_ins, attach_market_pulse, _stand_ins(self.current_data))

            prices_dict = {}
            quote_days = {}      # {ticker: the day its quote traded} for a quote that is no Quote
            kr_quotes = {}       # {code: Quote}: the shown price, the KRX price, the quote's day
            if kr_tickers:
                self.status_message.emit(tr(f"국내 시세 받는 중... ({len(kr_tickers)}종목)",
                                             f"Fetching KR quotes... ({len(kr_tickers)} tickers)"))
                kr_quotes = get_kr_quotes(kr_tickers, nxt=True)   # NXT pre/after (8.97); Naver, then KIS (8.102)
                prices_dict.update({code: q.price for code, q in kr_quotes.items()})
            if f_index is not None:
                prices_dict.update(f_index.result())
            if f_us is not None:
                self.status_message.emit(tr("Yahoo Finance 응답 기다리는 중...", "Waiting for Yahoo Finance response..."))
                for ticker, (price, day) in f_us.result().items():
                    prices_dict[ticker], quote_days[ticker] = price, day
            if (kr_tickers or kr_index_tickers or us_yf_tickers) and not prices_dict:
                error = tr("시세를 받지 못함 (Naver/KIS/Yahoo)", "no quotes received (Naver/KIS/Yahoo)")
            # The KR 3Y yield's live quote from Naver (docs/ui.md 8.123; a full refresh only before).
            # After the check above: one bond quote must not hide that every other quote failed.
            if f_kr3y is not None:
                kr3y = f_kr3y.result()
                if kr3y is not None:
                    prices_dict[_KR3Y], quote_days[_KR3Y] = kr3y

            reversals = 0
            # (item, ticker, new_price, day, recheck) whose changes are computed again;
            # recheck = (the row's reversal_day before) for a row read only by _reversal_due.
            due = []
            for item in self.current_data:
                ticker = item.get("ticker", "")
                if not ticker or ticker not in prices_dict or not _usable_price(item, prices_dict[ticker]):
                    continue

                new_price = prices_dict[ticker]
                quote = kr_quotes.get(ticker)
                day = quote.traded_on if quote else quote_days.get(ticker)
                # `|`, not `or`: both run, so the quote's day is stored even when the price moved.
                moved = _apply_quote(item, new_price) | _new_quote_day(item, day)
                if not item.get("is_index", False):
                    # Outside `moved`: the KRX price can move while the shown one (NXT's) does not.
                    refresh_row_cap(item, quote.krx_price if quote else new_price)
                recheck = None
                if not moved and reversals < REVERSAL_ROWS_PER_TICK and _reversal_due(item, session_settled):
                    moved = True
                    reversals += 1
                    recheck = (item.get("reversal_day"),)
                    # Done for the session only once it has settled: a cached row's
                    # missing ATR period is read before that too, and marking the day
                    # then skipped the settled read (codex 2026-12-16 #2 of 8.181).
                    if _quote_day_settled(item, session_settled):
                        item["reversal_day"] = item["quote_day"]
                if moved:
                    due.append((item, ticker, new_price, day, recheck))

            # The changes of the rows that moved, CHANGES_WORKERS at a time (code review/
            # gemini.md 2026-12-12 P0): after the close up to REVERSAL_ROWS_PER_TICK rows read
            # their daily history again. Written into the rows here, in the rows' order.
            def changes_of(entry):
                item, ticker, new_price, day, _recheck = entry
                # Every change follows the shown quote (NXT's in its sessions; the
                # MA divergences too since docs/ui.md 8.107). A US stock's closes are
                # not adjusted for dividends, as the full refresh's (8.154).
                history = None
                if not item.get("is_index", False) and not is_kr_code(ticker):
                    history = get_valuation_history(ticker, start_date())
                return fetch_historical_changes(ticker, new_price, df_pd=history, mode=item.get("change_mode", "pct"),
                                                quote_date=day)

            with ThreadPoolExecutor(max_workers=CHANGES_WORKERS) as pool:
                computed = [pool.submit(changes_of, entry) for entry in due]
                for (item, ticker, new_price, _day, recheck), future in zip(due, computed):
                    try:
                        new = future.result()
                        if recheck is not None and _recheck_failed(item.get("changes"), new):
                            if recheck[0] is None:
                                item.pop("reversal_day", None)
                            else:
                                item["reversal_day"] = recheck[0]
                            continue
                        item["changes"] = new
                        if item.get("is_index", False):
                            item["usd_price"] = new_price
                        # PER follows the price (2026-11-20): price / the stored EPS.
                        refresh_row_per(item)
                    except Exception:
                        # boundary: one ticker's change-rate failure must not stop the price update of the rest.
                        logger.warning(
                            "UniverseLightweightFetchThread: change-rate fetch failed for ticker=%s",
                            ticker, exc_info=True,
                        )
            # VKOSPI: KRX publishes a session the next morning, after the day's first
            # full refresh has run -- the tick picks it up (8.122; the series is
            # asked of KRX at most once per 30 minutes).
            _copy_stand_ins(f_close.result(), "Close-only index refresh failed")
            # The KOSPI / KOSDAQ breadth and foreign flows of the Dashboard (8.108).
            _copy_stand_ins(f_pulse.result(), "Market pulse failed")
        except Exception as e:
            # boundary: the thread must reach finally and report the error.
            logger.warning("Error in UniverseLightweightFetchThread: %s", e, exc_info=True)
            error = str(e) or type(e).__name__
        finally:
            exe.shutdown(wait=False)
            if error:
                self.failed.emit(error)
            self.finished_all.emit(self.current_data)
