"""data/raw_prices.py — KRX daily prices from KIS, unadjusted (as-traded) or split-adjusted.

``get_historical_data`` and the Naver chart API return split-adjusted prices, which hides the
price level the market actually traded at (tick grid, whole-share sizing, daily limits).
``get_raw_daily_prices`` is what the A5 check of the Nexus validation needs: daily OHLCV with
the KIS "original price" switch (``FID_ORG_ADJ_PRC=1``). ``get_adjusted_daily_prices`` is the
same fetch with the switch off, the independent source ``data.price_crosscheck`` compares
against Naver. Neither is used by the app's own data paths, they touch no cache, and they never
return a row after ``max_date`` (default: the end of the development window, 2024-12-31), so
the holdout year cannot enter through them.

``get_kis_daily_history`` (docs/ui.md 8.104) is the one app path: the split-adjusted daily bars
up to today in Naver's frame shape, the fallback of ``data.history`` when Naver's chart API gives
nothing -- for the MA chart and Total Asset only (``history.kis_history_fallback``), never the
strategy datasets, so the hold-out guard above is not involved.

``get_krx_raw_closes`` (docs/ui.md 8.221) is the other: Trading History's 주간 수익률 values each lot at the
KRX regular-session close as traded (no adjustment, no NXT), up to the last settled session. Past closes
never change, so they are kept per code in ``cache/raw_closes/<code>.json`` and only the sessions after the
last one kept are asked again -- none once a stock is sold out (docs/ui.md 8.240). Not a strategy dataset either.
Every page goes through ``collectors.kis._kis_get``: paced with every other KIS call, the token
and the per-second limit retried there (docs/ui.md 8.101).
"""
import logging
import os
import time
from datetime import date, datetime, timedelta
from datetime import time as dtime

import polars as pl

import paths
from data.cache import load_json_cache, now_kst, save_json_cache
from data.collectors.kis import KIS_ERRORS, KisDisabled, _kis_get

logger = logging.getLogger(__name__)

RAW_DEV_END = date(2024, 12, 31)
_KIS_DAILY_PAGE = 100          # rows per inquire-daily-itemchartprice response
_COLUMNS = ["Date", "Open", "High", "Low", "Close", "Volume", "Value"]


def parse_kis_daily_rows(items: list[dict], max_date: date = RAW_DEV_END) -> list[dict]:
    """KIS ``output2`` items -> ascending, de-duplicated rows with int prices, dropping rows
    after ``max_date`` and rows without a usable price (blank / zero OHLC)."""
    out: dict[date, dict] = {}
    for item in items or []:
        try:
            d = datetime.strptime(str(item["stck_bsop_date"]), "%Y%m%d").date()
            o, h, lo, c = (int(item.get(k) or 0) for k in ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr"))
            vol = int(item.get("acml_vol") or 0)
            val = int(float(item.get("acml_tr_pbmn") or 0))
        except (KeyError, ValueError, TypeError):
            continue
        if d > max_date or min(o, h, lo, c) <= 0:
            continue
        out[d] = {"Date": d, "Open": o, "High": h, "Low": lo, "Close": c, "Volume": vol, "Value": val}
    return [out[d] for d in sorted(out)]


def _oldest_item_date(items: list[dict]) -> date | None:
    """The oldest ``stck_bsop_date`` among KIS ``output2`` items, priced or not: where the
    next page starts, so a page of zero-price rows (a long suspension) does not end the
    paging (code review/gemini.md 2026-12-08 P1)."""
    days = []
    for item in items or []:
        try:
            days.append(datetime.strptime(str(item["stck_bsop_date"]), "%Y%m%d").date())
        except (KeyError, ValueError, TypeError):
            continue
    return min(days) if days else None


def rows_to_frame(rows: list[dict]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame({c: [] for c in _COLUMNS}, schema={
            "Date": pl.Date, "Open": pl.Int64, "High": pl.Int64, "Low": pl.Int64, "Close": pl.Int64,
            "Volume": pl.Int64, "Value": pl.Int64})
    return pl.DataFrame(rows).select(_COLUMNS)


def _get_page(ticker: str, start: date, cursor: date, attempts: int = 4, adjusted: bool = False,
              market_div: str = "J") -> dict:
    """One KIS page; HTTP errors (KIS answers 500 or a rt_cd error under bursts) are retried with a growing pause.
    A refused token is reissued and retried in _kis_get (review 2026-12-02), which also paces the call."""
    params = {"FID_COND_MRKT_DIV_CODE": market_div, "FID_INPUT_ISCD": ticker,
              "FID_INPUT_DATE_1": start.strftime("%Y%m%d"), "FID_INPUT_DATE_2": cursor.strftime("%Y%m%d"),
              "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0" if adjusted else "1"}
    for k in range(attempts):
        try:
            r = _kis_get("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100",
                         params, timeout=10)
            r.raise_for_status()
            body = r.json()
            if body.get("rt_cd") == "0":
                return body
            err = RuntimeError(f"KIS daily prices for {ticker} failed: {body.get('msg1')}")
        except (FileNotFoundError, KisDisabled):
            # No KIS key files, or KIS switched off in this process: waiting brings
            # neither back (gemini.md 2026-12-08 P1, 2026-12-19).
            raise
        except KIS_ERRORS as e:
            err = e
        if k == attempts - 1:
            raise err
        time.sleep(1.5 * (k + 1))      # rate-limit answers come back as rt_cd != 0 with a misleading message
    raise RuntimeError("unreachable")


def get_raw_daily_prices(ticker: str, start: date, end: date | None = None, max_date: date = RAW_DEV_END,
                         pause: float = 0.3) -> pl.DataFrame:
    """Unadjusted daily OHLCV of a KRX code for ``start..min(end, max_date)`` (Date, Open, High,
    Low, Close, Volume, Value in KRW)."""
    return _get_daily_prices(ticker, start, end, max_date, pause, adjusted=False)


def get_adjusted_daily_prices(ticker: str, start: date, end: date | None = None, max_date: date = RAW_DEV_END,
                              pause: float = 0.3) -> pl.DataFrame:
    """Split-adjusted daily OHLCV from KIS, same shape and holdout guard as ``get_raw_daily_prices``."""
    return _get_daily_prices(ticker, start, end, max_date, pause, adjusted=True)


def _get_daily_prices(ticker: str, start: date, end: date | None, max_date: date, pause: float,
                      adjusted: bool, attempts: int = 4, market_div: str = "J") -> pl.DataFrame:
    """Pages backwards through KIS, 100 sessions per call."""
    stop = min(end or max_date, max_date)
    cursor = stop
    rows: dict[date, dict] = {}
    while cursor >= start:
        body = _get_page(ticker, start, cursor, attempts=attempts, adjusted=adjusted, market_div=market_div)
        items = body.get("output2", [])
        oldest = _oldest_item_date(items)
        if oldest is None:
            break
        for row in parse_kis_daily_rows(items, max_date):
            if row["Date"] >= start:
                rows[row["Date"]] = row
        if oldest <= start or oldest >= cursor + timedelta(days=1):
            break
        cursor = oldest - timedelta(days=1)
        if pause:
            time.sleep(pause)
    logger.info("%s daily prices %s: %d rows", "adjusted" if adjusted else "raw", ticker, len(rows))
    return rows_to_frame([rows[d] for d in sorted(rows)])


def get_kis_daily_history(ticker: str, start: str, market: str = "UN") -> pl.DataFrame:
    """Split-adjusted daily bars of a KRX code from `start` (YYYY-MM-DD) to
    today, shaped like naver._fast_kr_history's frame (Date, Open, High, Low,
    Close, Volume as floats). `market` "UN" (KRX + NXT combined, as Naver's
    bars are since 2026-09-14, docs/ui.md 8.106) is data.history's fallback
    when Naver gives nothing (8.104); "J" (KRX alone) is the holdings'
    valuation close (8.156). Today's bar is the session so far. Raises a
    KIS_ERRORS member when a page fails."""
    first = date.fromisoformat(start)
    df = _get_daily_prices(ticker, first, None, now_kst(datetime).date(), pause=0.0, adjusted=True, attempts=2,
                           market_div=market)
    if df.is_empty():
        return pl.DataFrame()
    return df.select(pl.col("Date").cast(pl.Date),
                     *(pl.col(c).cast(pl.Float64) for c in ("Open", "High", "Low", "Close", "Volume")))


# A KRX session's close is final once KIS has the day's bar (15:30 close, the closing auction and KIS's own
# update; docs/ui.md 8.221): a bar dated today before this is the session so far and is never kept.
_RAW_SETTLED_KST = dtime(16, 0)


def raw_closes_path(ticker: str) -> str:
    return os.path.join(paths.cache_path("raw_closes"), f"{ticker}.json")


def last_settled_krx(now: datetime) -> date:
    """The newest KRX session day whose close is final at `now` (Korea's wall clock): today from 16:00, else
    yesterday (a calendar day; a weekend or a holiday simply has no bar)."""
    today = now.date()
    return today if now.time() >= _RAW_SETTLED_KST else today - timedelta(days=1)


def _parse_raw_closes(raw) -> tuple[date, date | None, dict[str, float]]:
    until = raw.get("until")                # absent in the files written before docs/ui.md 8.240
    return (date.fromisoformat(raw["since"]), date.fromisoformat(until) if until else None,
            {str(k): float(v) for k, v in raw["closes"].items()})


def get_krx_raw_closes(ticker: str, start: date, now: datetime | None = None,
                       end: date | None = None) -> dict[str, float]:
    """{YYYY-MM-DD: close} of a KRX code from `start` to the last settled session, or to `end` when that is
    earlier (a stock sold out: its last sell day, docs/ui.md 8.240): KIS's daily bars, market "J" (KRX
    regular session, no NXT), unadjusted (docs/ui.md 8.221). Cached per code with the first day asked
    (`since`) and the last (`until`); a call asks KIS only for the sessions after the newest one kept, once
    for each new last day, and for those before `since` when `start` is earlier. Raises a KIS_ERRORS member
    when a needed page fails -- nothing is served then, so a lot is never valued on a series with a gap at
    its end."""
    now = now or now_kst(datetime)
    settled = last_settled_krx(now)
    stop = min(settled, end) if end else settled
    path = raw_closes_path(ticker)
    since, until, kept = load_json_cache(path, _parse_raw_closes, default=lambda: (None, None, {}),
                                         log=logger, what=f"raw closes {ticker}")
    if since is None:
        head, tail = None, (start, stop)
    else:
        newest = date.fromisoformat(max(kept)) if kept else since - timedelta(days=1)
        until = max(until or newest, newest)
        # Up to `since`, whatever `end` is: the closes kept have no gap between `since` and the newest.
        head = (start, min(since - timedelta(days=1), settled))
        # From the newest close, not from `until`: a day KIS answered without a bar it should have had is
        # asked again with the next one.
        tail = (newest + timedelta(days=1), stop) if until < stop else None
    head, tail = (ask if ask and ask[0] <= ask[1] else None for ask in (head, tail))
    if head or tail:
        for first, last in filter(None, (head, tail)):
            df = _get_daily_prices(ticker, first, last, settled, pause=0.0, adjusted=False, attempts=2,
                                   market_div="J")
            for d, c in zip(df["Date"].to_list(), df["Close"].to_list()):
                if c and float(c) > 0:
                    kept[d.isoformat()] = float(c)
        if tail:
            # Today without a bar may be KIS being late: only a past day counts as asked without one.
            done = stop if stop < now.date() or stop.isoformat() in kept else stop - timedelta(days=1)
            until = max(until or done, done)
        since = start if since is None else min(start, since)
        save_json_cache(path, {"since": since.isoformat(), "until": until.isoformat(),
                               "closes": dict(sorted(kept.items()))},
                        log=logger, what=f"raw closes {ticker}")
    first_key, last_key = start.isoformat(), stop.isoformat()
    return {d: c for d, c in kept.items() if first_key <= d <= last_key}
