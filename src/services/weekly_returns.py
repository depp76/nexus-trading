"""services/weekly_returns.py — the closes Trading History's 주간 수익률 values the lots at (docs/ui.md 8.221),
and the view built from them (portfolio/weekly_returns.py does the arithmetic).

KR codes (stocks and ETFs): KRX regular-session closes as traded, no adjustment, no NXT
(data.raw_prices.get_krx_raw_closes, KIS market "J", cached per code). US tickers: the listed close
(data.history.get_valuation_history: split-adjusted, not dividend-adjusted), up to the last settled
session. A ticker whose fetch fails leaves its lots without weeks, its reason in `errors`; the others
are computed. Reads the trades only: nothing is written to portfolio.db.
"""
from __future__ import annotations

import datetime as _dt
import logging
from zoneinfo import ZoneInfo

from data_fetcher import get_krx_raw_closes, get_valuation_history, is_kr_code, kis_error_text, now_kst, session_settled
from portfolio import weekly_returns as calc

logger = logging.getLogger(__name__)
_KST = ZoneInfo("Asia/Seoul")


def _us_closes(ticker: str, start: str, now: _dt.datetime) -> dict[str, float]:
    df = get_valuation_history(ticker, start)
    if df is None or df.is_empty() or "Date" not in df.columns or "Close" not in df.columns:
        return {}
    out = {}
    # session_settled reads a naive time as the exchange's own clock: `now` is Korea's, so it says so.
    aware = now if now.tzinfo else now.replace(tzinfo=_KST)
    for d, c in zip(df["Date"], df["Close"]):
        day = str(d)[:10]
        if c is None or not float(c) > 0 or day < start:
            continue
        # The session still trading is not a close (the user's rule: the newest close).
        if not session_settled(ticker, _dt.date.fromisoformat(day), aware):
            continue
        out[day] = float(c)
    return out


def fetch_closes(trades: list[dict], now: _dt.datetime | None = None) -> tuple[dict, dict]:
    """({ticker: {YYYY-MM-DD: close}}, {ticker: why it failed}) for every ticker of `trades`, each from
    its first buy."""
    now = now or now_kst()
    first: dict[str, str] = {}
    for t in trades:
        ticker, day = str(t.get("ticker") or ""), str(t.get("buy_date") or "")
        if ticker and day and (ticker not in first or day < first[ticker]):
            first[ticker] = day
    closes: dict[str, dict] = {}
    errors: dict[str, str] = {}
    for ticker, start in sorted(first.items()):
        try:
            if is_kr_code(ticker):
                closes[ticker] = get_krx_raw_closes(ticker, _dt.date.fromisoformat(start), now)
            else:
                closes[ticker] = _us_closes(ticker, start, now)
        except Exception as e:
            # boundary: a per-ticker loop -- one ticker's failure leaves the others' lots computed.
            logger.warning("weekly returns: closes of %s failed", ticker, exc_info=True)
            errors[ticker] = kis_error_text(e) if str(e) else type(e).__name__
    return closes, errors


def build_view(trades: list[dict], now: _dt.datetime | None = None) -> dict:
    """GET /api/history/weekly's result: the lots, their weeks, the newest close used (`as_of`) and the
    tickers whose closes could not be read (`errors`)."""
    closes, errors = fetch_closes(trades, now)
    lots = calc.weekly_lots(trades, closes, errors=errors)
    as_of = max((max(c) for c in closes.values() if c), default="")
    view = calc.to_view(lots, as_of)
    view["errors"] = errors
    return view
