"""strategy/common/prices.py — strategy-agnostic price structures shared by
every strategy package and by strategy.signal_api (moved out of
strategy.trend_following.dataset on 2026-11-16, which re-exports them).

``PriceBook`` is OHLCV for a set of tickers on one calendar (T x N arrays);
``align_frame`` reindexes a polars frame onto a calendar; ``flow_arrays``
turns per-ticker investor-flow frames into KRW amount arrays;
``ResearchCancelled`` / ``check_stop`` / ``say`` are the cancel and progress
plumbing the worker threads use.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime

import numpy as np
import pandas as pd
import polars as pl

logger = logging.getLogger(__name__)

_OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def _say(progress, msg: str) -> None:
    if progress is not None:
        try:
            progress(msg)
        except Exception:  # boundary: the caller's progress callback
            logger.debug("progress callback failed", exc_info=True)


def _to_date(d) -> date:
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return datetime.strptime(str(d)[:10], "%Y-%m-%d").date()


_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


def calendar_keys(calendar: list[date]) -> np.ndarray | None:
    """`calendar` as int64 days since 1970-01-01 for ``align_frame``'s fast path, or None when an
    entry is not a plain ``date`` (a datetime / Timestamp compares unequal to every date, which
    only the pandas path reproduces). Spec trend_following.md 9-37."""
    if not all(type(d) is date for d in calendar):
        return None
    return np.fromiter((d.toordinal() - _EPOCH_ORDINAL for d in calendar), dtype=np.int64, count=len(calendar))


def _frame_day_keys(df: pl.DataFrame) -> pl.Series | None:
    """The Date column as days since 1970 (Int64, nulls kept), or None for a dtype the fast path
    does not take (strings, time-zone-aware datetimes, objects)."""
    s = df["Date"]
    if s.dtype == pl.Date:
        return s.to_physical().cast(pl.Int64)
    if isinstance(s.dtype, pl.Datetime) and s.dtype.time_zone is None:
        return s.dt.date().to_physical().cast(pl.Int64)
    return None


def _align_fast(df: pl.DataFrame, cal: np.ndarray, cols: list[str], present: list[str]) -> dict[str, np.ndarray] | None:
    """Fast path of ``align_frame``: polars columns straight into float64 arrays, the last row of
    each date mapped onto the calendar with ``np.searchsorted`` instead of a pandas object-index
    reindex. Bit-identical to the pandas path for a Date / naive Datetime column and integer /
    float value columns (the int -> float64 cast is the same rounding); None for anything else,
    which the caller then aligns the pandas way."""
    if any(not (df.schema[c].is_integer() or df.schema[c].is_float()) for c in present):
        return None
    days = _frame_day_keys(df)
    if days is None:
        return None
    keep = days.is_not_null().to_numpy()
    keys = days.to_numpy()[keep].astype(np.int64)     # a null Date never matches (pandas: NaT)
    n_cal = len(cal)
    out = {}
    if keys.size == 0:
        return {c: np.full(n_cal, np.nan) for c in cols}
    # last row of every date (drop_duplicates keep="last"): unique over the reversed keys
    uniq, first_rev = np.unique(keys[::-1], return_index=True)
    last_row = keys.size - 1 - first_rev
    pos = np.searchsorted(uniq, cal)
    pos_c = np.minimum(pos, uniq.size - 1)
    hit = (pos < uniq.size) & (uniq[pos_c] == cal)
    src_rows = last_row[pos_c[hit]]
    for c in cols:
        arr = np.full(n_cal, np.nan)
        if c in present:
            vals = df[c].cast(pl.Float64).to_numpy()
            if not keep.all():
                vals = vals[keep]
            arr[hit] = vals[src_rows]
        out[c] = arr
    return out


def align_frame(df: pl.DataFrame | None, calendar: list[date], cols: list[str],
                cal_keys: np.ndarray | None = None) -> dict[str, np.ndarray]:
    """Reindex a polars frame with a Date column onto `calendar`; missing
    dates become NaN. Returns one float array per requested column.

    A Date (or naive Datetime) column with numeric value columns goes through ``_align_fast``;
    `cal_keys` is ``calendar_keys(calendar)`` when the caller aligns many frames on one calendar.
    Everything else keeps the pandas reindex (spec 9-37)."""
    if df is None or df.is_empty() or "Date" not in df.columns:
        return {c: np.full(len(calendar), np.nan) for c in cols}
    present = [c for c in cols if c in df.columns]
    cal = cal_keys if cal_keys is not None else calendar_keys(calendar)
    if cal is not None and len(cal) == len(calendar):
        fast = _align_fast(df, cal, cols, present)
        if fast is not None:
            return fast
    return _align_pandas(df, calendar, cols, present)


def _align_pandas(df: pl.DataFrame, calendar: list[date], cols: list[str], present: list[str]) -> dict[str, np.ndarray]:
    """The original pandas reindex (any Date / value dtype; ``pd.to_numeric`` coerces non-numbers)."""
    pdf = df.select(["Date"] + present).to_pandas()
    pdf["Date"] = pd.to_datetime(pdf["Date"]).dt.date
    pdf = pdf.drop_duplicates("Date", keep="last").set_index("Date").reindex(calendar)
    out = {}
    for c in cols:
        if c in present:
            out[c] = pd.to_numeric(pdf[c], errors="coerce").to_numpy(dtype=float)
        else:
            out[c] = np.full(len(calendar), np.nan)
    return out


@dataclass
class PriceBook:
    """OHLCV for a set of tickers on one trading calendar (T x N float arrays,
    NaN where a name has no bar)."""
    dates: list[date]
    tickers: list[str]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    markets: dict[str, str] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        self._col = {t: i for i, t in enumerate(self.tickers)}

    @property
    def T(self) -> int:
        return len(self.dates)

    @property
    def N(self) -> int:
        return len(self.tickers)

    def col(self, ticker: str) -> int:
        return self._col[ticker]

    def market_of(self, ticker: str) -> str:
        return self.markets.get(ticker, "KOSPI")

    @classmethod
    def from_frames(cls, frames: dict[str, pl.DataFrame], calendar: list[date],
                    markets: dict[str, str] | None = None, names: dict[str, str] | None = None) -> PriceBook:
        tickers = list(frames)
        T, N = len(calendar), len(tickers)
        arrays = {c: np.full((T, N), np.nan) for c in _OHLCV}
        cal_keys = calendar_keys(calendar)          # once for every ticker (9-37)
        for j, tk in enumerate(tickers):
            cols = align_frame(frames[tk], calendar, _OHLCV, cal_keys)
            for c in _OHLCV:
                arrays[c][:, j] = cols[c]
        book = cls(
            dates=list(calendar), tickers=tickers,
            open=arrays["Open"], high=arrays["High"], low=arrays["Low"],
            close=arrays["Close"], volume=arrays["Volume"],
            markets=dict(markets or {}), names=dict(names or {}),
        )
        fix_halt_bars(book)
        return book


def fix_halt_bars(book: PriceBook) -> int:
    """Replace a non-positive open / high / low on a bar with a positive close by
    that close, in place; volume is left as it is. Returns the cells changed.

    Naver writes a trading-halt session as O/H/L = 0, C = the previous close,
    volume 0. Left as is, the 0 low sits in every rolling low / ATR window that
    covers the day (the Donchian-10 exit cannot fire for 10 sessions, ATR20 is
    inflated for 20, the 52-week low is 0 for a year). The bar becomes a flat
    bar at the close, as ``dataset._fill_closed_days`` and the KIS path already
    write a day without trading; volume 0 still marks it halted (``traded``,
    the engine's fill check). Idempotent. Spec trend_following.md 9-31."""
    close = book.close
    good_close = np.isfinite(close) & (close > 0)
    changed = 0
    for arr in (book.open, book.high, book.low):
        with np.errstate(invalid="ignore"):
            bad = good_close & (arr <= 0)
        n = int(bad.sum())
        if n:
            arr[bad] = close[bad]
            changed += n
    if changed:
        logger.info("fixed %d halt-bar O/H/L cells (non-positive with a positive close)", changed)
    return changed


def _flow_arrays(stocks: PriceBook, calendar: list[date], flow_frames: dict[str, pl.DataFrame] | None
                 ) -> tuple[np.ndarray | None, np.ndarray | None]:
    """(flow_fi, flow_retail): T x N KRW flow amounts for the spec 2-3 F filter, or (None, None)."""
    if not flow_frames:
        return None, None
    T, N = stocks.T, stocks.N
    flow_fi = np.full((T, N), np.nan)
    flow_retail = np.full((T, N), np.nan)
    cal_keys = calendar_keys(calendar)
    for tk, fdf in flow_frames.items():
        if tk not in stocks._col or fdf is None or fdf.is_empty():
            continue
        j = stocks.col(tk)
        cols = align_frame(fdf, calendar, ["Foreigner", "Institution", "Retail", "Close"], cal_keys)
        px = cols["Close"]
        # Amount proxy: net quantity x the same page's close (spec 2-3 normalises
        # by trading value, so both sides are in KRW).
        flow_fi[:, j] = (cols["Foreigner"] + cols["Institution"]) * px
        # Since NEX-23 (Naver mobile trend API) "Retail" is the API's own
        # individual net purchase, not -(Foreigner + Institution): other
        # corporations/the state make the three not sum to zero. Snapshots
        # built before that (<= dev_2021_2024_nex21) had flow_retail == -flow_fi.
        flow_retail[:, j] = cols["Retail"] * px
    return flow_fi, flow_retail


class ResearchCancelled(RuntimeError):
    """Raised by load_dataset / run_research when the caller's `should_stop`
    callable returns True (the Stop button of the Trend Following tab)."""


def _check_stop(should_stop, futures=None) -> None:
    if should_stop is not None and should_stop():
        for f in futures or ():
            f.cancel()      # queued fetches never start; in-flight ones finish
        raise ResearchCancelled("cancelled")


# Public names (the underscore ones are kept for the old import sites).
say = _say
check_stop = _check_stop
to_date = _to_date
flow_arrays = _flow_arrays
