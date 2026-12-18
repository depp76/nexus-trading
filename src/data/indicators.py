"""data/indicators.py — Technical indicator calculations using Polars & NumPy
(_compute_indicators, fetch_historical_changes)."""
import calendar
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
import math
import polars as pl
import numpy as np
import logging

from data.cache import now_kst, start_date, is_kr_code, _CHANGE_KEYS, _HIST_CACHE_STALE_TTL, _CAL_PERIODS
from data.frames import _to_polars
from data.history import get_historical_data

logger = logging.getLogger(__name__)


def _compute_indicators(df: pl.DataFrame, windows=(10, 20, 60)) -> pl.DataFrame:
    """Add RSI14 and MA columns to a Polars OHLCV DataFrame (in-place style)."""
    # Ensure all OHLCV columns exist — batch-add all missing columns in one call
    missing = {c for c in ("Date", "Open", "High", "Low", "Close", "Volume") if c not in df.columns}
    if missing:
        df = df.with_columns([pl.lit(0.0).alias(c) for c in missing])
    df = df.select(["Date", "Open", "High", "Low", "Close", "Volume"])

    # Fallback: fill zero OHL from Close
    is_zero = (pl.col("Open") == 0) & (pl.col("High") == 0) & (pl.col("Low") == 0)
    df = df.with_columns([
        pl.when(is_zero).then(pl.col("Close")).otherwise(pl.col("Open")).alias("Open"),
        pl.when(is_zero).then(pl.col("Close")).otherwise(pl.col("High")).alias("High"),
        pl.when((pl.col("Open") == 0) & (pl.col("Low") == 0))
          .then(pl.col("Close")).otherwise(pl.col("Low")).alias("Low"),
    ])

    # RSI 14 (Wilder EMA) + MA — single consolidated with_columns pass
    # Computing gain/loss inline avoids two separate mutation calls.
    delta     = pl.col("Close") - pl.col("Close").shift(1)
    gain      = pl.when(delta > 0).then(delta).otherwise(0)
    loss      = pl.when(delta < 0).then(-delta).otherwise(0)
    avg_gain  = gain.ewm_mean(com=13, adjust=False)
    avg_loss  = loss.ewm_mean(com=13, adjust=False)
    # No movement at all (avg gain and avg loss both 0: a flat or suspended stretch,
    # and the first bar) is the neutral 50, not 100: 0/0 used to be filled with 1e9
    # (review_agy.md M5). Gains with no losses still give 100 (x/0 = inf).
    rsi14     = (pl.when((avg_gain == 0) & (avg_loss == 0)).then(pl.lit(50.0))
                 .otherwise(100 - (100 / (1 + avg_gain / avg_loss))))

    # MA60 is always computed: the long divergence ratio uses it (MA50 until 2026-11-18;
    # changed with the strategy's trend line, spec v07 10-13). A 60 in `windows` is not repeated.
    all_windows = tuple(dict.fromkeys((*windows, 60)))
    df = df.with_columns([
        *[pl.col("Close").rolling_mean(window_size=w, min_samples=1).alias(f"MA{w}") for w in all_windows],
        rsi14.alias("RSI14"),
    ])
    # MA divergence ratios (base = 100%): current_price / MA_N * 100
    div_exprs = [(pl.col("Close") / pl.col("MA60") * 100).alias("MA60_Div")]
    if "MA20" in df.columns:
        div_exprs.append((pl.col("Close") / pl.col("MA20") * 100).alias("MA20_Div"))
    df = df.with_columns(div_exprs)
    return df


# Moving averages the MA charts draw (docs/ma60_unification_2026-11-18.md
# 1.2): strict simple averages, `min_samples=window`, so a bar without a full
# window of closes behind it has no value and the line is not drawn there.
# They live in their own "SMA<w>" columns: the MA<w> columns above keep
# min_samples=1 because the divergence ratios (and the Universe table) are
# computed from them and stay unchanged.
CHART_MA_WINDOWS = (20, 60, 200)      # MA50 left the chart menu on 2026-11-18 (spec v07)


def chart_ma_column(window: int) -> str:
    return f"SMA{window}"


def add_chart_mas(df: pl.DataFrame, windows=CHART_MA_WINDOWS) -> pl.DataFrame:
    """`df` with an "SMA<w>" column per window: the mean of the last `w`
    closes, null until `w` valid closes are in the window (a missing close
    inside it makes the value missing too; nothing is filled or dropped)."""
    close = pl.col("Close").cast(pl.Float64)
    return df.with_columns([
        close.rolling_mean(window_size=w, min_samples=w).alias(chart_ma_column(w)) for w in windows
    ])


# Yahoo instruments that trade round the clock from Sunday 18:00 ET (FX, futures,
# the dollar index): their Monday session starts on New York's Sunday evening --
# 08:00 KST on Monday in winter -- so Sunday from then on is not a closed weekend
# (docs/ui.md 8.124).
_ROUND_CLOCK_TICKERS = frozenset({"KRW=X", "CL=F", "DX-Y.NYB"})
_ROUND_CLOCK_OPEN = time(18, 0)


def _round_clock(ticker: str) -> bool:
    return ticker in _ROUND_CLOCK_TICKERS or ticker.endswith(("=X", "=F"))


def _weekend_closed(now, round_clock: bool) -> bool:
    """True when no session can have started since the last bar: Saturday and
    Sunday, except a round-the-clock instrument's Sunday from 18:00 ET (`now`
    is New York time for those, _session_clock)."""
    if now.weekday() == 5:
        return True
    if now.weekday() == 6:
        return not (round_clock and now.time() >= _ROUND_CLOCK_OPEN)
    return False


def _current_session_index(last_date, last_close, current_price, n, now, quote_date=None, kr=False,
                           round_clock=False) -> int:
    """Index, in a length-`n` array of closes, of the session `current_price`
    belongs to -- so that "N sessions ago" is `closes[index - N]` in
    fetch_historical_changes (review_agy.md 2.3).

    The last bar (index n-1) *is* the current session when it is dated today,
    when today is a weekend (no session can have started since), or when nothing
    has traded since it (current_price equals its close: before the KR open, on a
    holiday, or for US-hours instruments through the Korean day). Otherwise the
    current session is a new one past the end of the array (index n), so 1d
    compares against the last bar rather than the one before it. The old fixed
    `n - 1 - N` offset was one session short whenever the source had no bar for
    today yet, which turned every 1d figure into a two-session change.

    `round_clock` (FX and futures, _ROUND_CLOCK_TICKERS): Sunday from 18:00 ET
    is their Monday session, so it is not a closed weekend there; the price
    rule decides as on a weekday (docs/ui.md 8.124).

    `quote_date` (the day the quote was traded, when its source says: Naver's
    localTradedAt) settles it without the price comparison: a quote traded
    after the last bar's day is a new session even at an unchanged price -- NXT's
    pre-market trades before any KRX bar of the day exists, and a price equal to
    the previous close read as the previous session, so 1d showed that session's
    change instead of 0 % (code review/codex.md 2026-12-07 P1 2) -- and a quote
    of the last bar's own day belongs to that bar (NXT's after-market close seen
    before 08:00 the next morning). Without it (Yahoo, indices, KIS) the price
    rule below decides, as before."""
    if last_date >= now.date() or _weekend_closed(now, round_clock):
        return n - 1
    if quote_date is not None:
        return n if quote_date > last_date else n - 1
    if kr and _kr_no_session_yet(now):
        # A KR quote without its trade day (KIS, after Naver failed) before NXT's
        # pre-market or on a KRX holiday is the last session's: KIS's NXT close can
        # be a tick off Naver's combined close, which the price rule below took for
        # a new session (code review/gemini.md 2026-12-08 P1).
        return n - 1
    if last_close > 0 and math.isclose(current_price, last_close, rel_tol=1e-6):
        return n - 1
    return n


def _kr_no_session_yet(now) -> bool:
    """True when no KR session can have traded today at `now` (KST): before
    08:00, or a day the KRX calendar calls a holiday (unknown counts as open)."""
    if now.time() < _KR_FIRST_TRADE:
        return True
    from data.krx_calendar import is_krx_open_day
    return is_krx_open_day(now.date()) is False


def _change_vs(current_price, ref, mode):
    """Change of `current_price` against `ref`: bp -> difference x 100, abs -> level
    difference in the instrument's own unit (VIX points, $ for WTI), else percent."""
    if mode == 'bp':
        return (current_price - ref) * 100
    if mode == 'abs':
        return current_price - ref
    return (current_price - ref) / ref * 100


def _fill_52w(changes, df, current_price, mode, today):
    """52-week high/low and the current price's distance from each: closing
    prices and the current price itself, so a new high or low made today is the
    end of the range, not a price outside it (docs/ui.md 8.129). `today`: now on
    the clock the bars are dated by (_session_clock).

    A bar dated today is left out: it is the session the current price belongs
    to, read as a snapshot that may be hours old (cached until _HIST_DAY_FINAL),
    so its close is no settled price -- a snapshot at 110 made the high 110 at a
    price of 102 (review fable 2026-12-12 #8, docs/ui.md 8.144). The current
    price stands in for it, as in _fill_ma_ratios."""
    cutoff_52w = (today - timedelta(days=365)).date()
    df_52w = df.filter(pl.col("Date") >= cutoff_52w)
    if df_52w.is_empty():
        df_52w = df
    had_bars = not df_52w.is_empty()
    df_52w = df_52w.filter(pl.col("Date").cast(pl.Date) < today.date())
    high_val = df_52w.select(pl.col("Close").max()).item()
    low_val  = df_52w.select(pl.col("Close").min()).item()
    high_52w = float(high_val) if high_val is not None else 0.0
    low_52w  = float(low_val)  if low_val  is not None else 0.0
    if had_bars and df_52w.is_empty():          # today's bar was the only one: the range is the price
        high_52w = low_52w = current_price
    if high_52w > 0:
        high_52w = max(high_52w, current_price)
    if low_52w > 0:
        low_52w = min(low_52w, current_price)
    changes["52w_high"] = high_52w
    changes["52w_low"]  = low_52w

    if high_52w > 0:
        changes["52w_high_diff"] = _change_vs(current_price, high_52w, mode)
    if low_52w > 0:
        changes["52w_low_diff"] = _change_vs(current_price, low_52w, mode)


def _months_before(day: date, months: int) -> date:
    """`day` moved back `months` calendar months, the day clamped to the month's
    length (05-31 one month back is 04-30)."""
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(y, m + 1, min(day.day, calendar.monthrange(y, m + 1)[1]))


def period_start(session_day: date, key: str) -> date:
    """The day a calendar period (_CAL_PERIODS key) starts from: the session's
    date moved back by its months, then its days (docs/ui.md 8.170)."""
    months, days = _CAL_PERIODS[key]
    return _months_before(session_day, months) - timedelta(days=days)


def _fill_period_changes(changes, closes, dates, current_i, current_price, mode, session_day):
    """"1d" against the session before `current_i`; each _CAL_PERIODS change
    against the last close on or before period_start(session_day) -- the close
    a period of that length ago (docs/ui.md 8.170). `dates`: the bars' days,
    ascending, as datetime64[D]. None (left as is) when the history starts
    after that day: a listing younger than the period."""
    n = len(closes)

    def put(label, idx):
        if 0 <= idx < min(current_i, n):
            old_price = float(closes[idx])
            if old_price > 0:
                changes[label] = _change_vs(current_price, old_price, mode)

    put("1d", current_i - 1)
    for label in _CAL_PERIODS:
        ref = np.datetime64(period_start(session_day, label), "D")
        put(label, int(np.searchsorted(dates, ref, side="right")) - 1)


def _fill_ma_ratios(changes, closes, current_price, current_i=None):
    """MA20/MA60 divergence ratios (base = 100%) and the MA20 1-week rate of change
    (pct mode only). MA60 replaced MA50 on 2026-11-18 (spec v07: the strategy's trend line).

    The current session's close in the windows is `current_price`: it replaces the
    last bar when that bar is the current session (`current_i` == len(closes) - 1, per
    _current_session_index; a same-day bar may be a stale intraday snapshot) and is
    appended when the current session has no bar yet (`current_i` == len(closes)).
    None leaves the closes as they are."""
    closes = np.asarray(closes, dtype=float)
    if current_i is not None and len(closes):
        if current_i >= len(closes):
            closes = np.append(closes, current_price)
        else:
            closes = closes.copy()
            closes[-1] = current_price
    n = len(closes)
    if n >= 20:
        ma20 = float(np.mean(closes[-20:]))
        if ma20 > 0:
            changes["ma20_div"] = current_price / ma20 * 100

    if n >= 60:
        ma60 = float(np.mean(closes[-60:]))
        if ma60 > 0:
            changes["ma60_div"] = current_price / ma60 * 100

    # Slope of the MA20 line itself, not price. n >= 25 implies n >= 20, so the
    # divergence block above has already computed ma20 -- reuse it instead of
    # taking the same mean twice.
    if n >= 25:
        ma20_5d_ago = float(np.mean(closes[-25:-5]))
        if ma20_5d_ago > 0:
            changes["ma20_roc_1w"] = (ma20 / ma20_5d_ago - 1) * 100


# Livermore's one-day reversal (docs/ui.md 8.94, code review/codex.md
# 2026-12-06): on the latest *settled* session t against the session before, p,
#   pattern   = H[t] > H[p] and C[t] < C[p] and V[t] > V[p]
#   low break = pattern and C[t] < L[p]
# A filter condition of the 전략 신호 panel's 조건 part only: the 3-year study found no
# lower return after it, so it is shown as a pattern, not as a sell warning.
REVERSAL_NONE, REVERSAL_PATTERN, REVERSAL_LOW_BREAK = 0, 1, 2
# A session's daily bar is final this long after the close (exchange time).
# A KR stock's bar is the combined KRX + NXT one since 2026-09-14 (docs/ui.md
# 8.106): it moves until NXT's after-market closes at 20:00 KST, so it settles
# after that, not after the KRX close (code review/gemini.md 2026-12-08 P1).
_SETTLED_AT = {True: (ZoneInfo("Asia/Seoul"), time(20, 10)),           # NXT closes 20:00 KST
               False: (ZoneInfo("America/New_York"), time(16, 15))}    # US closes 16:00 ET
# NXT's pre-market opens 08:00 KST: before it no KR stock trades in a new session.
_KR_FIRST_TRADE = time(8, 0)
# Non-KR series whose sessions run on the Korean / Japanese day: their bars
# are dated in KST like a KR stock's. Every other non-KR ticker (US stocks,
# Yahoo's US indices, futures, FX) is dated on the New York day.
_ASIAN_DAY_TICKERS = frozenset({"^KS11", "^KQ11", "KS11", "KQ11", "KOSPI", "KOSDAQ", "VKOSPI",
                                "KR3YT", "JP10YT", "^N225"})


def _clock_session_day(ticker: str, now: datetime):
    """The session day of `now` when the quote carries none: today, except a
    round-the-clock instrument's Sunday evening (from _ROUND_CLOCK_OPEN, New
    York time), which is Monday's session (code review fable 2026-12-15 data 1:
    1W .. 6M of USD/KRW, WTI and DXY counted back from Sunday for six hours)."""
    if _round_clock(ticker) and now.weekday() == 6 and now.time() >= _ROUND_CLOCK_OPEN:
        return now.date() + timedelta(days=1)
    return now.date()


def _session_clock(ticker: str) -> datetime:
    """`now` on the clock the ticker's daily bars are dated by (naive): KST for
    KR codes and _ASIAN_DAY_TICKERS, New York time otherwise. Between 00:00 and
    06:00 KST the US session of the day before is live; compared against the
    KST date, its partial bar read as an old one and 1d measured against it
    (code review fable 2026-12-08 data 2)."""
    if is_kr_code(ticker) or ticker in _ASIAN_DAY_TICKERS:
        return now_kst(datetime)
    return datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
# A KRX bar moves at most 30 % a day: a larger step between two bars is an
# adjustment (split, rights) the two bars do not share, so they are not compared.
_KR_LIMIT = 0.30


def session_settled(ticker: str, day: date, now: datetime | None = None) -> bool:
    """True once a daily history read now has the final bar of the session `day`:
    _SETTLED_AT on the ticker's exchange clock plus _HIST_CACHE_STALE_TTL, for
    which a frame cached just before that time is still served."""
    tz, settled = _SETTLED_AT[is_kr_code(ticker) or ticker in _ASIAN_DAY_TICKERS]
    local = now or datetime.now(tz)
    local = (local.astimezone(tz) if local.tzinfo else local) - _HIST_CACHE_STALE_TTL
    return local.date() > day or (local.date() == day and local.time() >= settled)


def reversal_pattern(df, ticker: str, now: datetime | None = None) -> dict | None:
    """The one-day reversal on the latest settled session of `df` (a daily
    OHLCV frame of `ticker`), or None when it cannot be judged: fewer than two
    bars, a non-positive or missing price or volume, a bar whose high / low do
    not bracket its close, or (KR) a step beyond the daily limit. A bar of the
    session still trading (dated today in exchange time, before the close
    settles) is left out, so the result never changes intraday.

    {"code": 0 | 1 | 2, "date": t, "prev_date": p, "high", "close", "volume",
    "prev_high", "prev_low", "prev_close", "prev_volume"} -- code 1 is the
    pattern, 2 the pattern with the close below the previous low."""
    try:
        frame = _to_polars(df) if not isinstance(df, pl.DataFrame) else df
        if frame is None or frame.is_empty() or not {"Date", "High", "Low", "Close", "Volume"} <= set(frame.columns):
            return None
        frame = (frame.select(["Date", "High", "Low", "Close", "Volume"])
                 .with_columns(pl.col("Date").cast(pl.Date),
                               *[pl.col(c).cast(pl.Float64) for c in ("High", "Low", "Close", "Volume")])
                 .filter(pl.col("Close").is_not_null()).sort("Date"))
    except (pl.exceptions.PolarsError, TypeError, ValueError):
        return None
    if frame.height == 0:
        return None
    kr = is_kr_code(ticker)
    # The settle clock follows _session_clock: KR codes and the Korean / Japanese day
    # series (^KS11, ^KQ11, ...) are dated in KST, not on New York's day.
    tz, settled = _SETTLED_AT[kr or ticker in _ASIAN_DAY_TICKERS]
    local = now or datetime.now(tz)
    local = local.astimezone(tz) if local.tzinfo else local.replace(tzinfo=tz)
    rows = frame.rows()
    if rows[-1][0] >= local.date() and local.time() < settled:
        rows = rows[:-1]                       # today's session is still trading
    if len(rows) < 2:
        return None
    (pd_, hp, lp, cp, vp), (td, h, lo, c, v) = rows[-2], rows[-1]
    bars = ((hp, lp, cp, vp), (h, lo, c, v))
    if any(x is None or not math.isfinite(x) or x <= 0 for bar in bars for x in bar):
        return None
    if any(not (low <= close <= high) for high, low, close, _vol in bars):
        return None
    if kr and abs(c / cp - 1) > _KR_LIMIT + 0.005:
        return None
    code = REVERSAL_NONE
    if h > hp and c < cp and v > vp:
        code = REVERSAL_LOW_BREAK if c < lp else REVERSAL_PATTERN
    return {"code": code, "date": td.isoformat() if isinstance(td, date) else str(td),
            "prev_date": pd_.isoformat() if isinstance(pd_, date) else str(pd_),
            "high": h, "close": c, "volume": v, "prev_high": hp, "prev_low": lp, "prev_close": cp, "prev_volume": vp}


# Trading Universe's Beta column (docs/ui.md 8.166): the slope of the stock's daily
# log returns on its market index's over the last BETA_SESSIONS common sessions;
# fewer than BETA_MIN_SESSIONS (a recent listing, a long halt) is no beta.
BETA_SESSIONS = 252
BETA_MIN_SESSIONS = 120
# Float slack on the daily-limit test: a step of exactly _KR_LIMIT is a real move.
_BETA_LIMIT_EPS = 1e-9


def _beta_closes(df) -> pl.DataFrame:
    """(Date, Close) of a daily frame: finite positive closes only (an inf close made
    the beta NaN, which every range filter let through), one bar a day, in date order."""
    df = _to_polars(df)
    if df.is_empty() or "Close" not in df.columns or "Date" not in df.columns:
        return pl.DataFrame(schema={"Date": pl.Date, "Close": pl.Float64})
    close_f = pl.col("Close").cast(pl.Float64)
    return (df.select(pl.col("Date").cast(pl.Date), close_f.alias("Close"))
              .filter(pl.col("Close").is_not_null() & pl.col("Close").is_finite() & (pl.col("Close") > 0))
              .unique(subset="Date", keep="last").sort("Date"))


def market_beta(stock_df, bench_df, ticker: str, now: datetime | None = None) -> tuple[float, int] | None:
    """(beta, returns used) of `ticker` against its market index, or None.

    Both frames are joined on their common dates; a session not settled yet
    (session_settled on the stock's clock) is left out, so the figure does not
    move with today's partial bar. Returns are log returns between consecutive
    common bars. A KR step larger than the daily limit (_KR_LIMIT) is an
    adjustment the two series do not share and is dropped. Beta is
    cov(stock, index) / var(index) on the last BETA_SESSIONS returns."""
    # Sorted after the join: polars does not promise an inner join's row order
    # (code review fable 2026-12-15 data 2), and the returns below are by position.
    joined = _beta_closes(stock_df).join(_beta_closes(bench_df), on="Date", suffix="_i").sort("Date")
    if joined.height and not session_settled(ticker, joined.get_column("Date")[-1], now):
        joined = joined.head(joined.height - 1)
    if joined.height < 2:
        return None
    closes = joined.get_column("Close").to_numpy()
    s = np.diff(np.log(closes))
    b = np.diff(np.log(joined.get_column("Close_i").to_numpy()))
    if is_kr_code(ticker):
        # On the closes' own ratio with a float margin: a limit day (1,000 -> 1,300)
        # came out as 0.30000000000000004 and was dropped as an adjustment.
        keep = np.abs(closes[1:] / closes[:-1] - 1.0) <= _KR_LIMIT + _BETA_LIMIT_EPS
        s, b = s[keep], b[keep]
    s, b = s[-BETA_SESSIONS:], b[-BETA_SESSIONS:]
    n = len(s)
    if n < BETA_MIN_SESSIONS:
        return None
    var = float(np.var(b, ddof=1))
    if not var > 0:
        return None
    beta = float(np.cov(s, b, ddof=1)[0, 1] / var)
    return (beta, n) if math.isfinite(beta) else None


# Trading Universe's ATR% column (docs/ui.md 8.167): Wilder's ATR over a period
# of sessions as a share of the close, and where the latest settled session's
# figure ranks among the last ATR_SESSIONS figures; fewer than ATR_MIN_SESSIONS
# figures is no rank. The column shows ATR_PERIODS' 14 or 20 sessions, picked in
# the Universe toolbar (docs/ui.md 8.181); ATR_PERIOD is the default.
ATR_PERIOD = 20
ATR_PERIODS = (14, 20)
ATR_SESSIONS = 252
ATR_MIN_SESSIONS = 120


def atr_key(period: int) -> str:
    """The `changes` key of a period's figure: "atr" for 20 -- the key the
    column had before the choice, so a cached row keeps its figure -- else
    "atr<period>"."""
    return "atr" if period == ATR_PERIOD else f"atr{period}"


def _atr_input(df, ticker: str, now: datetime | None):
    """(dates, high, low, close) of the bars every ATR period is computed from,
    oldest first, or None: the bad bars left out and the session settled on the
    ticker's clock decided once (see atr_percentile), so all periods of a row
    end on the same session (code review/codex.md 2026-12-16 #3 of 8.181)."""
    df = _to_polars(df)
    if df.is_empty() or not {"Date", "High", "Low", "Close"} <= set(df.columns):
        return None
    cols = [pl.col(c).cast(pl.Float64, strict=False) for c in ("High", "Low", "Close")]
    ok = pl.all_horizontal([c.is_not_null() & c.is_finite() & (c > 0) for c in cols]) \
        & (pl.col("Low") <= pl.col("Close")) & (pl.col("Close") <= pl.col("High"))
    bars = (df.select(pl.col("Date").cast(pl.Date), *cols).filter(ok)
              .unique(subset="Date", keep="last").sort("Date"))
    if bars.height and not session_settled(ticker, bars.get_column("Date")[-1], now):
        bars = bars.head(bars.height - 1)
    high, low, close = (bars.get_column(c).to_numpy() for c in ("High", "Low", "Close"))
    return bars.get_column("Date").to_list(), high, low, close


def _atr_series(bars, period: int):
    """(dates, close, atr, pct) of every session with an ATR over `period`
    sessions from _atr_input's bars, oldest first, or None without enough bars
    (period + ATR_MIN_SESSIONS); atr[k] belongs to bar period + k."""
    if bars is None:
        return None
    dates, high, low, close = bars
    if len(close) < period + ATR_MIN_SESSIONS:
        return None
    prev = close[:-1]
    tr = np.maximum(high[1:] - low[1:], np.maximum(np.abs(high[1:] - prev), np.abs(low[1:] - prev)))
    atr = np.empty(len(tr) - period + 1)
    atr[0] = tr[:period].mean()
    for i, r in enumerate(tr[period:], start=1):
        atr[i] = (atr[i - 1] * (period - 1) + r) / period
    close = close[period:]
    return dates[period:], close, atr, atr / close * 100.0


def _atr_bars(df, ticker: str, now: datetime | None, period: int = ATR_PERIOD):
    """_atr_series of one period straight from `df`."""
    return _atr_series(_atr_input(df, ticker, now), period)


def atr_percentiles(df, ticker: str, now: datetime | None = None, periods=ATR_PERIODS) -> dict:
    """{period: atr_percentile's dict or None} for each of `periods`, from one
    reading of the bars (one settled-session decision for all of them)."""
    bars = _atr_input(df, ticker, now)
    return {p: _atr_rank(_atr_series(bars, p), p) for p in periods}


def atr_percentile(df, ticker: str, now: datetime | None = None, period: int = ATR_PERIOD) -> dict | None:
    """{"pct", "rank", "low", "high", "n", "date", "period"} of `df` (daily OHLC of `ticker`), or None.

    True range = max(high - low, |high - prev close|, |low - prev close|); the ATR
    starts at the mean of the first `period` ranges and is Wilder-smoothed after
    it. `pct` is the ATR / close x100 of the latest session settled on the
    ticker's clock (session_settled: a partial bar's range is still filling in),
    `rank` its place among the last `n` (<= ATR_SESSIONS) figures, 0 = the
    lowest and 1 = the highest, `low` / `high` the lowest and highest of them and
    `date` that session's ISO date. Bars without a finite positive high, low and
    close, or whose close is outside its high-low range (Low <= Close <= High, as
    reversal_pattern asks), are left out: one bad bar skewed the rank for two weeks
    (code review/codex.md 2026-12-15). A value that is no number is such a bar,
    not an error that would take the row's other changes down with it."""
    return _atr_rank(_atr_bars(df, ticker, now, period), period)


def _atr_rank(series, period: int = ATR_PERIOD) -> dict | None:
    """atr_percentile's dict from _atr_bars' tuple (None passes through)."""
    if series is None:
        return None
    dates, _close, _atr, pct = series
    window = pct[-ATR_SESSIONS:]
    n = len(window)
    if n < ATR_MIN_SESSIONS or not np.isfinite(window).all():
        return None
    now_pct = float(window[-1])
    rank = float((window < now_pct).sum()) / (n - 1)
    return {"pct": now_pct, "rank": rank, "low": float(window.min()), "high": float(window.max()),
            "n": n, "date": dates[-1].isoformat(), "period": period}


def atr_history(df, ticker: str, now: datetime | None = None, period: int = ATR_PERIOD) -> dict | None:
    """The last year of the ATR% column's figure, for its chart (docs/ui.md 8.177):
    {"dates": [date], "close": [float], "atr": [float], "pct": [float],
    "rank": atr_percentile's dict}, the last ATR_SESSIONS settled sessions,
    oldest first, on the same bars and smoothing as the column -- so the
    chart's last point is the column's figure. None when the column has none.
    The bars are read once: two reads could fall on either side of the
    session's settling time and give a rank a day behind the line (code
    review/codex.md 2026-12-16 #3)."""
    series = _atr_bars(df, ticker, now, period)
    rank = _atr_rank(series, period)
    if rank is None:
        return None
    dates, close, atr, pct = (part[-ATR_SESSIONS:] for part in series)
    return {"dates": list(dates), "close": [float(v) for v in close], "atr": [float(v) for v in atr],
            "pct": [float(v) for v in pct], "rank": rank, "period": period}


def fetch_historical_changes(ticker, current_price, df_pd=None, mode='pct', quote_date=None):
    """Calculates historical changes (single-pass numpy, no redundant I/O).

    mode: 'pct' | 'bp' | 'abs'

    Every figure uses `current_price`, NXT's outside the KRX session (docs/ui.md
    8.97): the daily bars are the combined KRX + NXT ones since 2026-09-14, so
    the MA20 / MA60 divergence takes the shown price too (8.107; until then it
    took a separate KRX price).
    `quote_date`: the day `current_price` was traded, see _current_session_index.

    A period change (_CHANGE_KEYS) that cannot be computed -- no price, no
    history, a listing younger than the period -- is None, never 0: 0 is a
    price that did not move (docs/ui.md 8.128). The 52-week and MA figures
    keep 0.0 for "none", which no real value of theirs is.
    """
    changes = dict.fromkeys(_CHANGE_KEYS)
    changes.update({
        "52w_high": 0.0, "52w_low": 0.0,
        "52w_high_diff": 0.0, "52w_low_diff": 0.0,
        "ma20_div": 0.0, "ma60_div": 0.0, "ma20_roc_1w": 0.0
    })
    if current_price <= 0:
        return changes

    try:
        if df_pd is None:
            df = get_historical_data(ticker, start_date())
        else:
            df = _to_polars(df_pd)
        if df.is_empty():
            return changes

        _fill_52w(changes, df, current_price, mode, _session_clock(ticker))
        if mode == 'pct':
            changes["reversal"] = reversal_pattern(df, ticker)
            # The ATR% Rank column (8.167), every period's key -- None without a figure:
            # a row with "atr" but not "atr14" is a cache from before the period choice
            # (_reversal_due, 8.181). Set with "reversal", only when the bars were read.
            for period, got in atr_percentiles(df, ticker).items():
                changes[atr_key(period)] = got

        # Period changes (single numpy array pass)
        # NaN closes too: one NaN in the last 20/60 made the MA ratios NaN, then 0 (M5).
        close_f = pl.col("Close").cast(pl.Float64)
        hist = df.filter(close_f.is_not_null() & close_f.is_not_nan()).sort("Date")
        closes = hist.get_column("Close").to_numpy()
        n = len(closes)
        if n == 0:
            return changes

        bar_dates = hist.get_column("Date").cast(pl.Date)
        last_date = bar_dates[-1]
        now = _session_clock(ticker)
        current_i = _current_session_index(last_date, float(closes[-1]), current_price, n, now,
                                           quote_date,
                                           kr=is_kr_code(ticker), round_clock=_round_clock(ticker))
        # The current session's day: its bar's, or for a session past the bars the
        # quote's trade day (else today) -- what the calendar periods count back from.
        session_day = last_date if current_i < n else (quote_date or _clock_session_day(ticker, now))
        _fill_period_changes(changes, closes, bar_dates.to_numpy().astype("datetime64[D]"),
                             current_i, current_price, mode, session_day)

        if mode == 'pct':
            _fill_ma_ratios(changes, closes, current_price, current_i)

    except Exception:
        # boundary: contract is the changes dict with whatever was computed on any failure (history fetch + numeric work for one ticker).
        logger.error("fetch_historical_changes failed for ticker=%s", ticker, exc_info=True)

    return changes
