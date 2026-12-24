"""services/weekly_returns.py — the closes Trading History's 주간 수익률 values the lots at (docs/ui.md 8.221),
and the view built from them (portfolio/weekly_returns.py does the arithmetic).

KR codes (stocks and ETFs): KRX regular-session closes as traded, no adjustment, no NXT
(data.raw_prices.get_krx_raw_closes, KIS market "J", cached per code). US tickers: the listed close
(data.history.get_valuation_history: split-adjusted, not dividend-adjusted), up to the last settled
session. A stock sold out is read up to its last sell day and then never asked again: its closes stay in
cache/raw_closes (KR) and cache/listed_closes (US) (docs/ui.md 8.240). A ticker whose fetch fails leaves its lots without weeks, its reason in `errors`; the others
are computed. Reads the trades only: nothing is written to portfolio.db.
"""
from __future__ import annotations

import datetime as _dt
import logging
from zoneinfo import ZoneInfo

from data_fetcher import (
    adjusted_fallback_tickers, get_krx_raw_closes, get_valuation_history, is_kr_code, kis_error_text, last_settled_krx,
    load_listed_closes, now_kst, save_listed_closes, session_settled,
)
from i18n import tr
from portfolio import weekly_returns as calc

logger = logging.getLogger(__name__)
_KST = ZoneInfo("Asia/Seoul")


class NoListedCloses(ValueError):
    """Yahoo gave no listed (dividend-unadjusted) closes; the dividend-adjusted ones are not used here."""


def _aware(now: _dt.datetime) -> _dt.datetime:
    # session_settled reads a naive time as the exchange's own clock: `now` is Korea's, so it says so.
    return now if now.tzinfo else now.replace(tzinfo=_KST)


def last_settled_us(now: _dt.datetime) -> _dt.date:
    """The newest US calendar day whose close is final at `now` (session_settled's rule)."""
    aware = _aware(now)
    day = aware.astimezone(_dt.UTC).date() + _dt.timedelta(days=1)
    while not session_settled("SPY", day, aware):
        day -= _dt.timedelta(days=1)
    return day


def settled_days(trades: list[dict], now: _dt.datetime) -> tuple:
    """What a result's closes depend on besides the trades: the newest settled KRX day and, when a US ticker
    is held or was, the newest settled US day (code review/codex.md 2026-12-21 #3)."""
    us = any(not is_kr_code(str(t.get("ticker") or "")) for t in trades if t.get("ticker"))
    return last_settled_krx(now), (last_settled_us(now) if us else None)


def _us_closes(ticker: str, start: str, now: _dt.datetime, end: str = "",
               buy_days: frozenset = frozenset()) -> dict[str, float]:
    """The listed closes from `start`. `end` (a stock sold out: its last sell day): from the kept file when
    it covers the holding, and kept once a fetch does -- a close on every buy day (each sets a lot's rate)
    and one on or after `end`."""
    def covers(closes: dict) -> bool:
        return bool(end and closes) and max(closes) >= end and buy_days <= closes.keys()

    if end:
        kept = load_listed_closes(ticker)
        if covers(kept):
            return kept
    df = get_valuation_history(ticker, start)
    # get_valuation_history falls back to the dividend-adjusted closes when the listed ones fail: those
    # would move every week that crosses an ex-dividend day (code review/codex.md 2026-12-21 #6).
    if ticker in adjusted_fallback_tickers(start):
        raise NoListedCloses(tr("상장 종가 없음", "no listed closes"))
    if df is None or df.is_empty() or "Date" not in df.columns or "Close" not in df.columns:
        return {}
    out = {}
    aware = _aware(now)
    for d, c in zip(df["Date"], df["Close"]):
        day = str(d)[:10]
        if c is None or not float(c) > 0 or day < start:
            continue
        # The session still trading is not a close (the user's rule: the newest close).
        if not session_settled(ticker, _dt.date.fromisoformat(day), aware):
            continue
        out[day] = float(c)
    if covers(out):
        save_listed_closes(ticker, out)
    return out


def _sold_out(trades: list[dict]) -> dict[str, str]:
    """{ticker: its last sell day} of the tickers with no share left."""
    lots = calc.split_lots(trades)
    held = {lot.ticker for lot in lots if not lot.closed}
    out: dict[str, str] = {}
    for lot in lots:
        if lot.ticker not in held:
            out[lot.ticker] = max(out.get(lot.ticker, ""), lot.sell_date)
    return out


def _last_krx_weekday(now: _dt.datetime) -> str:
    day = last_settled_krx(now)
    return (day - _dt.timedelta(days=max(day.weekday() - 4, 0))).isoformat()


def fetch_closes(trades: list[dict], now: _dt.datetime | None = None) -> tuple[dict, dict]:
    """({ticker: {YYYY-MM-DD: close}}, {ticker: why it failed}) for every ticker of `trades`, each from
    its first buy, a stock sold out to its last sell day."""
    now = now or now_kst()
    first: dict[str, str] = {}
    for t in trades:
        ticker, day = str(t.get("ticker") or ""), str(t.get("buy_date") or "")
        if ticker and day and (ticker not in first or day < first[ticker]):
            first[ticker] = day
    ends = _sold_out(trades)
    closes: dict[str, dict] = {}
    errors: dict[str, str] = {}
    for ticker, start in sorted(first.items()):
        end = ends.get(ticker, "")
        try:
            if is_kr_code(ticker):
                closes[ticker] = get_krx_raw_closes(ticker, _dt.date.fromisoformat(start), now,
                                                    end=_dt.date.fromisoformat(end) if end else None)
            else:
                days = frozenset(str(t.get("buy_date")) for t in trades if t.get("ticker") == ticker)
                closes[ticker] = _us_closes(ticker, start, now, end, days)
        except Exception as e:
            # boundary: a per-ticker loop -- one ticker's failure leaves the others' lots computed.
            logger.warning("weekly returns: closes of %s failed", ticker, exc_info=True)
            errors[ticker] = kis_error_text(e) if str(e) else type(e).__name__
    return closes, errors


def build_view(trades: list[dict], now: _dt.datetime | None = None) -> dict:
    """GET /api/history/weekly's result at the settled closes: the lots, their weeks, the newest close used
    (`as_of`) and the tickers whose closes could not be read (`errors`). "inputs" is what live_view values
    again at the live prices; the page does not get it."""
    now = now or now_kst()
    closes, errors = fetch_closes(trades, now)
    inputs = (trades, closes, errors, _last_krx_weekday(now))
    return {**_view(*inputs), "inputs": inputs}


def live_view(inputs: tuple, quotes: dict) -> dict:
    """build_view's result with the held lots at `quotes` ({ticker: (price, session day, when read)},
    HistoryState.live_quotes). Arithmetic only: no fetch."""
    return _view(*inputs, live=quotes)


def _view(trades: list[dict], closes: dict, errors: dict, settled: str, live: dict | None = None) -> dict:
    errors = dict(errors)
    lots = calc.weekly_lots(trades, closes, errors=errors, live=live, settled=settled)
    as_of = max((max(c) for c in closes.values() if c), default="")
    view = calc.to_view(lots, as_of)
    view["errors"] = errors
    return view
