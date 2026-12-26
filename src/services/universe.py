"""services/universe.py — the Trading Universe's work without Qt: the full load
(load_universe), the switched-off markets' index members (index_members), the
60-second quote refresh (refresh_quotes), one added stock (fetch_single), the ATR%
chart's series (atr_chart) and the trade dialog's ticker check (validate_ticker).

Moved out of threads/universe_threads.py on 2026-12-17 (web migration step 1,
roadmap 4-1): the desktop's QThreads call these and emit what they return, and
the web server calls the same functions. Progress goes through plain callbacks
instead of Qt signals. Like the thread modules this imports data access from
data_fetcher only, and nothing from PyQt, ui or threads
(tests/test_services_qt_free.py).
"""
import json
import logging
import math
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date as _date

from i18n import tr
from data_fetcher import (
    ATR_PERIOD,
    ATR_PERIODS,
    atr_history,
    atr_key,
    fetch_index_members,
    fetch_market_data,
    fetch_single_stock,
    _fetch_naver_info,
    yahoo_company_name,
    INDEX_TICKERS,
    fetch_etf_ratios,
    load_json_cache,
    now_kst,
    save_json_cache,
)

from services.index_valuation import US, US_ETFS, merge_us_valuation, us_valuation, us_valuation_complete

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# One stock, its ATR% chart, the trade dialog's ticker check
# ---------------------------------------------------------------------------
def fetch_single(market: str, ticker: str) -> tuple[dict | None, str]:
    """(row | None, error): one stock added to the Universe; never raises."""
    try:
        result, error = fetch_single_stock(market, ticker)
    except Exception as e:
        # boundary: the caller always gets an answer (review_agy H7: the Add button is re-enabled).
        logger.error("fetch_single failed for %s", ticker, exc_info=True)
        result, error = None, str(e) or type(e).__name__
    return result, error or ""


def atr_chart(ticker: str, period: int = ATR_PERIOD) -> tuple[dict | None, str]:
    """(data | None, error): the last year of a row's ATR%(period) for its chart
    window (docs/ui.md 8.177, 8.181). Reads the daily bars the row's own figure was
    computed from -- a KR code's get_historical_data, a US stock's dividend-unadjusted
    closes from get_valuation_history (8.154) -- mostly from the history cache.
    `data` is data.indicators.atr_history's dict; never raises."""
    from data_fetcher import get_historical_data, get_valuation_history, is_kr_code, start_date
    data, error = None, ""
    try:
        read = get_historical_data if is_kr_code(ticker) else get_valuation_history
        data = atr_history(read(ticker, start_date()), ticker, period=period)
        if data is None:
            error = tr(f"ATR%({period})을 계산할 일봉이 부족합니다.",
                       f"Not enough daily bars for ATR%({period}).")
    except Exception as e:
        # boundary: the waiting window always gets an answer.
        logger.error("atr_chart failed for %s", ticker, exc_info=True)
        error = str(e) or type(e).__name__
    return data, error


def validate_ticker(market: str, ticker: str) -> tuple[bool, str, str]:
    """(is_valid, company, error) for TradeEntryDialog: fetch_single_stock first,
    then Yahoo (data.market.yahoo_company_name), then (KOSPI/KOSDAQ) Naver; never raises."""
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
        # boundary: the dialog must always get an answer.
        logger.warning("validate_ticker failed for ticker=%s", ticker, exc_info=True)
        err = str(e)
    return is_valid, company, err or ""


# ---------------------------------------------------------------------------
# All-market data fetch thread (full load)
# ---------------------------------------------------------------------------
# The Trading Universe's markets and how many names each brings, in display
# order (docs/ui.md 2.1). Only the markets switched on in the toolbar are
# fetched; all are on by default. US is the constituents of the S&P 500 and the
# Nasdaq-100 (docs/ui.md 8.242), so its number is only a ceiling above the list's length.
UNIVERSE_MARKET_SIZES = {"KOSPI": 500, "KOSDAQ": 700, "US": 620}
INDICES_FIRST_S = 30.0      # the longest the US market waits for the indices in a full load
DEFAULT_UNIVERSE_MARKETS = tuple(UNIVERSE_MARKET_SIZES)     # all on (user decision 2026-12-26)


def _merge_market_rows(all_data: list, market_results: dict, markets) -> list:
    """Append each market's rows to `all_data` (the index rows are already in
    it), in display order, a ticker once; returns the markets that came back empty."""
    empty = []
    have = {x.get("ticker") for x in all_data}
    for market in markets:
        rows = market_results.get(market, [])
        for x in rows:
            if x.get("ticker") not in have:
                have.add(x.get("ticker"))
                all_data.append(x)
        if not rows:
            empty.append(market)
    return empty


def load_universe(markets=DEFAULT_UNIVERSE_MARKETS, include_indices: bool = True,
                  on_progress: Callable[[str, int, int], None] | None = None,
                  on_part: Callable[[str, list], None] | None = None) -> tuple[list, list]:
    """The full Universe load: (rows, failed parts). `markets`: which of
    UNIVERSE_MARKET_SIZES (in their display order); `include_indices` False for a
    market switched on after a refresh (only its rows). on_progress(part, done, total)
    and on_part(part, rows) as each part ("Indices" or a market) moves or arrives.
    A failed part -- raised or empty -- is listed, so the caller can keep its previous
    rows for it (docs/ui.md 8.8). Never raises."""
    from data_fetcher import fetch_major_indices_as_stocks

    markets = tuple(m for m in UNIVERSE_MARKET_SIZES if m in set(markets))
    progress = on_progress or (lambda part, done, total: None)
    part_done = on_part or (lambda part, rows: None)
    all_data = []
    failed_parts = []
    try:
        # Indices and the KR markets all at once (2026-11-16: the
        # index step used to finish first, 1.3-2.7 s, before any market
        # started). The rows are still assembled indices first.
        markets_config = [(m, UNIVERSE_MARKET_SIZES[m]) for m in markets]

        if include_indices:
            progress("Indices", 0, len(INDEX_TICKERS))
        for market, top_n in markets_config:
            progress(market, 0, top_n)

        # The US market's 500-odd daily-bar requests go to Yahoo, as most indices' do: it starts
        # once the indices are in, so they are not the ones refused (docs/ui.md 8.243).
        indices_done = threading.Event()

        def fetch_indices():
            try:
                return fetch_major_indices_as_stocks()
            finally:
                indices_done.set()

        def fetch_market_task(market, top_n):
            if market == "US" and include_indices:
                indices_done.wait(INDICES_FIRST_S)
            def progress_cb(current, total, m=market):
                progress(m, current, total)
            return fetch_market_data(market, top_n, progress_cb)

        indices_data = []
        market_results = {}
        n_tasks = len(markets_config) + (1 if include_indices else 0)
        with ThreadPoolExecutor(max_workers=max(1, n_tasks)) as executor:
            futures = {executor.submit(fetch_market_task, m, n): m for m, n in markets_config}
            if include_indices:
                futures[executor.submit(fetch_indices)] = "Indices"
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
                part_done(part, data)
                if part == "Indices":
                    indices_data = data
                    if not data:
                        failed_parts.append("Indices")
                else:
                    market_results[part] = data
        all_data.extend(indices_data)
        failed_parts += _merge_market_rows(all_data, market_results, markets)
        del market_results  # release the intermediate dict to free memory
    except Exception as e:
        # boundary: the caller always gets the rows and the failed parts.
        logger.warning("Error inside load_universe: %s", e, exc_info=True)
        failed_parts = (["Indices"] if include_indices else []) + list(markets)
    return all_data, list(dict.fromkeys(failed_parts))


def is_added_us(row: dict) -> bool:
    """A US row that is there only because the user added it: the US market's own rows name
    their "indices" (docs/ui.md 8.242). It shows whether or not the US market is on."""
    return row.get("market") == "US" and not row.get("indices")


def as_added(row: dict, markets) -> dict:
    """An added stock's `row` for `markets`: with the US market off, a copy without the
    "indices" the market's load gave it (is_added_us)."""
    if row.get("market") != "US" or "US" in set(markets) or not row.get("indices"):
        return row
    return {k: v for k, v in row.items() if k != "indices"}


def rows_for_markets(rows: list, markets) -> list:
    """The rows the switched-on `markets` keep: the index rows and the rows of a market
    that is on (the same objects)."""
    on = set(markets)
    return [x for x in rows if x.get("is_index") or x.get("market") == "Index" or x.get("market") in on]


def add_market_rows(rows: list, new: list, markets) -> list:
    """`rows` plus the rows of markets switched on after a load. A name already there keeps
    its row, but for an added US one, which the US market's own row replaces (is_added_us).
    In sort_rows' order, as a full load's: the US chunks arrive in no order."""
    out = list(rows)
    at = {x.get("ticker"): i for i, x in enumerate(out)}
    on = set(markets)
    for x in new:
        i = at.get(x.get("ticker"))
        if i is not None:
            if is_added_us(out[i]) and x.get("indices"):
                out[i] = x
        elif x.get("market") in on:
            at[x.get("ticker")] = len(out)
            out.append(x)
    return sort_rows(out)


def missing_markets(rows: list, markets) -> list:
    """The switched-on `markets` with no row of their own in `rows`, in display order."""
    present = {r.get("market") for r in rows if not r.get("is_index") and not is_added_us(r)}
    return [m for m in UNIVERSE_MARKET_SIZES if m in set(markets) and m not in present]


def missing_indices(rows: list) -> list:
    """The INDEX_TICKERS labels with no index row in `rows`. One index failing is no
    failed part of a load (docs/ui.md 8.136): its row is simply not there."""
    have = {r.get("ticker") for r in rows if r.get("is_index")}
    return [label for label, (ticker, _color) in INDEX_TICKERS.items() if ticker not in have]


def load_indices(labels) -> list:
    """The index rows of `labels` (INDEX_TICKERS keys) alone: what the web server asks
    again for the indices a full load brought no row for, without loading the markets
    again. [] when none came. Never raises."""
    from data_fetcher import fetch_major_indices_as_stocks
    try:
        return fetch_major_indices_as_stocks(list(labels))
    except Exception:
        # boundary: the caller always gets a list.
        logger.warning("Index rows failed for %s", ", ".join(labels), exc_info=True)
        return []


def missing_indices_text(labels: list) -> str:
    """The footer's text for the indices that have no row."""
    return tr(f"지수 없음: {', '.join(labels)}", f"no index row for {', '.join(labels)}")


def failed_parts_text(parts: list) -> str:
    """The footer's text for the parts load_universe could not get."""
    names = [tr("미국", "US") if p == "US" else p for p in parts]
    return tr(f"데이터 없음: {', '.join(names)}", f"no data for {', '.join(names)}")


def _index_members(market):
    return fetch_index_members(market, UNIVERSE_MARKET_SIZES[market])


def load_us_valuation() -> dict:
    """The US indices' ratios as last received (docs/ui.md 8.245); {} when there are none."""
    import paths
    return load_json_cache(paths.US_INDEX_VALUATION_FILE, lambda raw: {str(t): dict(v) for t, v in raw.items()},
                           log=logger, what="US index valuation")


def us_index_valuation() -> tuple[dict, bool]:
    """(the US indices' ratios, did all of them come): asked of Yahoo, the last ones kept for
    what did not come, and saved. Never raises."""
    import paths
    with ThreadPoolExecutor(max_workers=2) as exe:
        asked = {"etfs": exe.submit(fetch_etf_ratios, US_ETFS), "members": exe.submit(_index_members, US)}
        got: dict = {"etfs": {}, "members": []}
        for part, future in asked.items():
            try:
                got[part] = future.result()
            except Exception:
                # boundary: one of the two must not lose the other.
                logger.warning("US index valuation: %s failed", part, exc_info=True)
    new = us_valuation(got["etfs"], got["members"], now_kst().date().isoformat())
    merged = merge_us_valuation(load_us_valuation(), new)
    if any(new.values()):
        save_json_cache(paths.US_INDEX_VALUATION_FILE, merged, log=logger, what="US index valuation")
    return merged, us_valuation_complete(new)


def save_universe_list(rows) -> bool:
    """Write the Universe's members -- ticker and market, in the table's order, no index rows -- to
    paths.UNIVERSE_CACHE_FILE (universe_cache.json) after a full load. The desktop wrote it;
    since its removal nothing did, yet two readers depend on it: data.listing.kr_markets_of
    (a KR code's market when the listings cannot be read -- the 2026-12-02 "saved without a
    market" fix) and the DART CLI's Universe priority (Fable review 2026-12-18). Atomic (a
    temporary file, then os.replace); a failure is logged, never raised. True when written."""
    import paths
    # Members only: the DART priority reader does not tell index rows apart.
    slim = [{"ticker": r.get("ticker"), "market": r.get("market")}
            for r in rows or () if r.get("ticker") and not r.get("is_index")]
    path = paths.UNIVERSE_CACHE_FILE
    tmp = f"{path}.tmp"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(slim, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except OSError:
        logger.warning("universe_cache.json could not be written", exc_info=True)
        return False


def index_members(markets) -> dict:
    """{market: member rows} behind the index rows' PER / PBR for KR markets that are
    switched off (docs/ui.md 8.131), and for "US" us_index_valuation's answer; [] for a
    market that failed. Never raises."""
    # The markets at once (code review/gemini.md 2026-12-12 P2), as load_universe
    # builds them: no more requests at a time than a refresh with them switched on.
    markets = tuple(markets)
    out = {}
    with ThreadPoolExecutor(max_workers=max(1, len(markets))) as exe:
        asked = {market: exe.submit(us_index_valuation) if market == US else exe.submit(_index_members, market)
                 for market in markets}
        for market, future in asked.items():
            try:
                out[market] = future.result()
            except Exception:
                # boundary: one market must not lose the others.
                logger.warning("Index members failed for %s", market, exc_info=True)
                out[market] = []
    return out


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




def refresh_quotes(rows: list, on_status: Callable[[str], None] | None = None) -> str:
    """The 60-second lightweight refresh: writes the live quotes, their changes and
    the index rows' side figures into `rows` (its dicts, in place -- pass copies);
    returns "" or the error when the tick fetched nothing usable: an exception, or
    no quote at all for the tickers it asked for (the collectors return {} on a
    network failure instead of raising). A tick that gets some quotes is not a
    failure (docs/ui.md 1.10 / 8.7). on_status(text): short progress text. Never raises."""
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

    status = on_status or (lambda text: None)
    current_data = rows
    error = ""
    # Every source at once (code review/gemini.md 2026-12-12 P0: six stages in a row).
    # Not as a `with`: a failed quote stage returns at once, as before, and leaves
    # the side fetches to finish on their own.
    exe = ThreadPoolExecutor(max_workers=5)
    try:
        kr_tickers, kr_index_tickers, us_yf_tickers = _quote_sources(current_data)
        # The other sources in the background while this thread asks for the KR
        # quotes; read after them in the order they used to be asked.
        f_index = exe.submit(get_kr_index_prices, kr_index_tickers) if kr_index_tickers else None
        f_us = exe.submit(fetch_us_quotes, us_yf_tickers) if us_yf_tickers else None
        f_kr3y = exe.submit(get_kr3y_quote) if _has_kr3y(current_data) else None
        # VKOSPI and the market pulse write only their own keys of the index rows,
        # which no quote below touches: they run on stand-ins beside the quotes and
        # are copied over after them (_on_stand_ins).
        f_close = exe.submit(_on_stand_ins, refresh_close_only_rows, _stand_ins(current_data))
        f_pulse = exe.submit(_on_stand_ins, attach_market_pulse, _stand_ins(current_data))

        prices_dict = {}
        quote_days = {}      # {ticker: the day its quote traded} for a quote that is no Quote
        kr_quotes = {}       # {code: Quote}: the shown price, the KRX price, the quote's day
        if kr_tickers:
            status(tr(f"국내 시세 받는 중... ({len(kr_tickers)}종목)",
                                         f"Fetching KR quotes... ({len(kr_tickers)} tickers)"))
            kr_quotes = get_kr_quotes(kr_tickers, nxt=True)   # NXT pre/after (8.97); Naver, then KIS (8.102)
            prices_dict.update({code: q.price for code, q in kr_quotes.items()})
        if f_index is not None:
            prices_dict.update(f_index.result())
        if f_us is not None:
            status(tr("Yahoo Finance 응답 기다리는 중...", "Waiting for Yahoo Finance response..."))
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
        for item in current_data:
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
        # boundary: the caller always gets the error.
        logger.warning("Error in refresh_quotes: %s", e, exc_info=True)
        error = str(e) or type(e).__name__
    finally:
        exe.shutdown(wait=False)
    return error


# ---------------------------------------------------------------------------
# The user's own tickers: 종목 추가 / 유니버스에서 제거 (custom_settings.json added / deleted)
# ---------------------------------------------------------------------------
def sort_rows(rows: list) -> list:
    """UniverseTab._sort_key: the index rows in their order, then each market in display
    order (one without a toggle -- an added NASDAQ / NYSE name -- last) by market cap."""
    order = {name: i for i, name in enumerate(UNIVERSE_MARKET_SIZES)}

    def key(r):
        if r.get("is_index"):
            return (0, r.get("index_order", 99), 0.0)
        try:
            cap = float(r.get("market_cap") or 0)
        except (TypeError, ValueError):
            cap = 0.0
        return (1, order.get(r.get("market"), len(order)), -cap)
    return sorted(rows, key=key)


def with_user_rows(rows: list, added_rows: dict, deleted) -> list:
    """`rows` without the `deleted` tickers, plus each row of `added_rows` ({ticker: row})
    that is not there yet, in sort_rows' order (UniverseTab.on_finished_all)."""
    deleted = set(deleted)
    out = [r for r in rows if r.get("ticker") not in deleted]
    have = {r.get("ticker") for r in out}
    out += [r for t, r in added_rows.items() if t not in have and t not in deleted]
    return sort_rows(out)


def fetch_added(items: list) -> dict:
    """{ticker: (row | None, error)} for the added tickers `items` ([{market, ticker}]), a
    few at a time (UniverseTab._refetch_missing_added). Never raises."""
    if not items:
        return {}
    with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
        futures = {pool.submit(fetch_single, x["market"], x["ticker"]): x["ticker"] for x in items}
        return {futures[f]: f.result() for f in as_completed(futures)}
