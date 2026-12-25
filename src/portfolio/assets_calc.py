"""portfolio/assets_calc.py — pure maths behind the Total Asset screen (docs/ui.md 8.40,
8.41, 8.44; was the Asset Trend tab's, merged into Total Assets on 2026-12-02).
No Qt and no network: prices come in as plain series, so every rule is
unit-tested on made-up numbers.

For every valuation day the securities accounts are rebuilt from the records
instead of being typed in:

* **cash** (stock account) = the ledger's stock-account flows (deposits,
  withdrawals, CMA moves, income; portfolio.cash_flow_calc) - buy amounts + sell
  amounts, both of which already carry fees and taxes (docs/ui.md 8.28);
* **stocks** = every lot held that day x the day's close (US closes x the
  day's USD/KRW; a missing price falls back to the lot's buy price and is
  counted in `stale`); the closes are split-adjusted, so a lot bought or
  sold before a split is first put in the series' shares (`split_adjusted`,
  docs/ui.md 8.57);
* **CMA** = moves into the CMA - moves out + CMA interest;
* **securities** = cash + stocks + CMA; **total** = securities + the
  withdrawal total (money that became other assets, user decision
  2026-12-02), principal and withdrawal by the re-deposit rule.

**TWR** is measured on the securities, not on the total: the withdrawn money
earns nothing in the total and would drag the rate down more every year.
Days are chained with the day's net external flow F_d (deposit - withdrawal)
(`chain_twr`): money coming in works from the start of its day,
r = S_d / (S_{d-1} + F_d) - 1, money going out leaves at the close,
r = (S_d - F_d) / S_{d-1} - 1. (Until 2026-12-12 every flow was taken at the
close, so a deposit invested the same day had its day's P/L divided by the
balance before it, and the first deposit's day was left out.) CMA moves and
income are inside the securities and never a flow.

**In USD** (user direction 2026-12-02): every amount divided by that day's
USD/KRW -- the day's 매매기준율 (services/account.py AssetInputsJob), which also turns US closes
into won; the USD TWR chains the same way on USD values, so it carries the
currency's move. The USD principal adds each day's new principal at that
day's rate, so the USD P/L is total_usd - principal_usd. Since the layout
change of 2026-12-02 the tab shows dollars only in the weekly table's parts
columns (each amount over the row's rate, the principal as `principal_usd`);
the other `*_usd` figures are still computed.

**Weekly P/L** is the change of the total P/L (total - principal): a
withdrawal or a re-deposit leaves the total as it is and new principal
raises both, so no flow shows up as profit (the old typed weekly table took
total - last week's total).
"""
from __future__ import annotations

import bisect
import calendar
import datetime as _dt
import functools
import math
import sys

from data_fetcher import COMBINED_BARS_FROM, is_us_market
from i18n import tr
from portfolio.cash_flow_calc import CMA_SIGN, STOCK_SIGN, lot_held_qty, replay
from portfolio.split_calc import split_factor

_EXTERNAL = {"deposit": 1, "withdrawal": -1}


class Series:
    """A date-sorted price series with "the last value on or before d"."""

    def __init__(self, points: dict[str, float]):
        # NaN, infinity and 0 are dropped: one infinite close made the day's
        # securities, and every TWR / MWR after it, infinite or NaN (code review 2026-12-12).
        self.dates = sorted(d for d, v in points.items() if math.isfinite(v) and v > 0)
        self._values = [points[d] for d in self.dates]

    def at(self, date: str) -> float | None:
        i = bisect.bisect_right(self.dates, date) - 1
        return self._values[i] if i >= 0 else None

    def date_at(self, date: str) -> str | None:
        """The date of the value `at` gives (the last one on or before `date`)."""
        i = bisect.bisect_right(self.dates, date) - 1
        return self.dates[i] if i >= 0 else None

    def __bool__(self):
        return bool(self.dates)


_held_qty = lot_held_qty     # the one "held on a day" rule (cash_flow_calc)


def _close(t: dict, day: str, prices: dict, fx: Series, us_tickers: set[str]) -> tuple[float, bool]:
    """The lot's close in KRW on `day` and whether it came from a price
    series (False: the buy price stands in)."""
    series = prices.get(t.get("ticker") or "")
    close = series.at(day) if series else None
    if close is not None and t.get("ticker") in us_tickers:
        rate = fx.at(day) if fx else None
        close = close * rate if rate else None
    if close is None:
        return float(t.get("buy_price") or 0.0), False
    return close, True


def split_adjusted(trades: list[dict], prices: dict[str, Series], fx: Series, us_tickers: set[str],
                   overrides: dict[str, float] | None = None) -> list[dict]:
    """The trades in the units of the price series (docs/ui.md 8.57, 8.58).

    The closes are adjusted for later splits (Naver 수정주가, yfinance), the
    trades keep the shares and prices of their day: LS ELECTRIC bought at
    320,000 in 2025-10 sits at 62,200 in the series after its 5-for-1 split,
    so the lot was valued at a fifth. Each lot's buy (and sale) is compared
    with that day's close (`_close`, in won); a ratio near a split step scales
    the shares by it and the price by its inverse. Amounts (fees and taxes
    inside) never change, so cash, cost and realized P/L stay as recorded.
    `overrides` (orig_key -> buy factor, trade_db.load_split_factors: what
    the KIS balance settled, portfolio.split_calc) win over the buy-side price test.
    A sold lot keeps its factors only when they leave it sold out
    (`_consistent_factors`). Returns copies; a lot that needs nothing is passed through as it is."""
    overrides = overrides or {}
    out = []
    for t in trades:
        fb = fs = 1.0
        if t.get("orig_key") in overrides:
            fb = overrides[t["orig_key"]]
        elif t.get("buy_date"):
            fb = split_factor(float(t.get("buy_price") or 0.0), _series_close(t, t["buy_date"], prices, fx, us_tickers))
        if t.get("sell_date"):
            fs = split_factor(float(t.get("sell_price") or 0.0),
                              _series_close(t, t["sell_date"], prices, fx, us_tickers))
            fb, fs = _consistent_factors(t, fb, fs)
        if fb == 1.0 and fs == 1.0:
            out.append(t)
            continue
        a = dict(t)
        a["qty"] = float(t.get("qty") or 0.0) * fb
        a["buy_price"] = float(t.get("buy_price") or 0.0) / fb
        if t.get("sell_date"):
            a["sell_qty"] = float(t.get("sell_qty") or 0.0) * fs
            a["sell_price"] = float(t.get("sell_price") or 0.0) / fs
        a["split_factor"] = (fb, fs)
        out.append(a)
    return out


def _consistent_factors(t: dict, fb: float, fs: float) -> tuple[float, float]:
    """The buy / sell factors of a sold lot, kept only when they leave it
    sold out: qty x fb must equal sell_qty x fs. A fill far from its day's
    close without a split (an IPO day, a US fill) made the price test invent
    one on one side only, so a lot bought at 30,000 on a day that closed at
    20,000 and sold whole at 21,000 kept 5 phantom shares for ever (code
    review 2026-12-09). The pair is narrowed to the side that fits -- (fb, 1),
    then (1, fs) -- else 1 / 1. A row without a sell quantity is left as it is."""
    qty, sell_qty = float(t.get("qty") or 0.0), float(t.get("sell_qty") or 0.0)
    if qty <= 0 or sell_qty <= 0:
        return fb, fs

    def fits(b: float, s: float) -> bool:
        return abs(qty * b - sell_qty * s) <= 1e-6 * max(1.0, sell_qty * s)

    for b, s in ((fb, fs), (fb, 1.0), (1.0, fs)):
        if fits(b, s):
            return b, s
    return 1.0, 1.0


def _series_close(t: dict, day: str, prices: dict, fx: Series, us_tickers: set[str]) -> float | None:
    """`_close` without its buy-price fallback: None when the series has no value."""
    close, ok = _close(t, day, prices, fx, us_tickers)
    return close if ok else None


def fallback_tickers(trades: list[dict], prices: dict, fx: Series, us_tickers: set[str], day: str) -> list[str]:
    """The tickers of the lots held on `day` that are valued at their buy
    price there (`_close`: no price series, or a US close without a USD/KRW
    rate) -- the build's "missing" (code review/codex.md, 2026-12-08: it was
    every traded ticker with an empty series, sold ones included and a US
    holding without a rate left out)."""
    return sorted({t.get("ticker") or "" for t in trades
                   if _held_qty(t, day) and not _close(t, day, prices, fx, us_tickers)[1]})


def lagging_tickers(trades: list[dict], prices: dict, us_tickers: set[str], kr_sessions: Series,
                    us_sessions: Series, day: str) -> list[str]:
    """The tickers of the lots held on `day` whose close there comes from an
    earlier session than their market's last one on or before `day` (KOSPI's
    dates for a KR lot, the US series' dates for a US one): a series that
    stopped early -- a failed fetch, or a halted stock (docs/ui.md 8.99)."""
    out = set()
    seen = set()            # a ticker's answer is the same for each of its lots (perf review 2026-12-12)
    kr_last, us_last = kr_sessions.date_at(day), us_sessions.date_at(day)
    for t in trades:
        ticker = t.get("ticker") or ""
        if ticker in seen:
            continue
        series = prices.get(ticker)
        if not series or not _held_qty(t, day):
            continue
        seen.add(ticker)
        used = series.date_at(day)
        market = us_last if ticker in us_tickers else kr_last
        if used and market and used < market:
            out.add(ticker)
    return sorted(out)


def _cost(t: dict, qty: float) -> float:
    """The part of the lot's buy amount (fees included) that `qty` shares carry."""
    full = float(t.get("qty") or 0.0)
    return float(t.get("buy_amount") or 0.0) * qty / full if full else 0.0


@functools.lru_cache(maxsize=4096)       # called per row by weekly_rows, calendar_gaps, week_pl (pure)
def week_of(date: str) -> tuple[int, int]:
    """The (ISO year, ISO week) a day is counted in (docs/ui.md 8.85): its own
    week Monday to Friday; a Saturday or Sunday belongs to the next week, so
    every week ends at its Friday (or the last trading day before it) and a
    weekend ledger entry -- the CMA's daily interest, a Saturday transfer --
    opens the next week instead of moving the Friday value."""
    d = _dt.date.fromisoformat(date)
    if d.weekday() >= 5:
        d += _dt.timedelta(days=7 - d.weekday())
    return tuple(d.isocalendar()[:2])


def valuation_days(flows: list[dict], trades: list[dict], calendar: list[str], today: str) -> list[str]:
    """Every day to value: the trading calendar from the first flow on, plus
    the days a flow or trade fell on (a Saturday transfer), up to today."""
    starts = [f["date"] for f in flows] + [t["buy_date"] for t in trades if t.get("buy_date")]
    if not starts:
        return []
    first = min(starts)
    days = {d for d in calendar if first <= d <= today}
    days.update(d for d in (f["date"] for f in flows) if d <= today)
    days.update(t["buy_date"] for t in trades if t.get("buy_date") and t["buy_date"] <= today)
    days.update(t["sell_date"] for t in trades if t.get("sell_date") and t["sell_date"] <= today)
    days.add(today)
    return sorted(days)


# Income paid for a period rather than earned on its day (docs/ui.md 8.61): the
# stock account's deposit interest (예탁금 이용료) comes once a quarter or at a
# withdrawal, for the days since the last payment. Booked on its day, the
# 2026-10-11 payment for July-September landed on a 13.7M balance and added
# 3.4 points to the cumulative TWR. CMA interest is recorded every few days
# and stays on its day.
ACCRUED_KINDS = ("interest",)


def _days_between(a: str, b: str) -> int:
    return (_dt.date.fromisoformat(b) - _dt.date.fromisoformat(a)).days


def accrual_periods(flows: list[dict], last_day: str) -> list[tuple[str, str, float]]:
    """(after, until, amount) per day an ACCRUED_KINDS payment fell on, up to
    `last_day`: the day's net amount (a tax line included) builds up evenly
    over the days after `after` through `until`, the paying day. `after` is
    the previous paying day, or the day before the ledger's first entry for
    the first payment."""
    pays: dict[str, float] = {}
    for f in flows:
        if f["kind"] in ACCRUED_KINDS and f["date"] <= last_day:
            pays[f["date"]] = pays.get(f["date"], 0.0) + STOCK_SIGN[f["kind"]] * float(f["amount"])
    if not pays:
        return []
    first = min(f["date"] for f in flows)
    prev = (_dt.date.fromisoformat(first) - _dt.timedelta(days=1)).isoformat()
    out = []
    for day in sorted(pays):
        out.append((prev, day, pays[day]))
        prev = day
    return out


def accrued(periods: list[tuple[str, str, float]], day: str) -> float:
    """How much of `periods` has built up by the end of `day`."""
    total = 0.0
    for after, until, amount in periods:
        if day >= until:
            total += amount
        elif day > after:
            total += amount * _days_between(after, day) / _days_between(after, until)
    return total


def _accrual_reader(periods: list[tuple[str, str, float]]):
    """`accrued(periods, day)` and the part of it paid by `day`, for many days:
    the period dates are parsed once instead of twice a period a day (perf
    review 2026-12-12). The same sums in the same order, so the same floats."""
    parsed = [(after, until, amount, _dt.date.fromisoformat(after).toordinal(),
               _dt.date.fromisoformat(until).toordinal()) for after, until, amount in periods]

    def read(day: str) -> tuple[float, float]:
        total = 0.0
        day_ord = None
        for after, until, amount, after_ord, until_ord in parsed:
            if day >= until:
                total += amount
            elif day > after:
                if day_ord is None:
                    day_ord = _dt.date.fromisoformat(day).toordinal()
                total += amount * (day_ord - after_ord) / (until_ord - after_ord)
        return total, sum(amount for _after, until, amount, _a, _u in parsed if day >= until)
    return read


def daily_values(flows: list[dict], trades: list[dict], prices: dict[str, Series], fx: Series,
                 days: list[str], us_tickers: set[str]) -> list[dict]:
    """One dict per day: cash, stocks, cma, securities, principal, withdrawal,
    cma_principal (money moved into the CMA - out of it), stock_cost (what the
    lots held that day cost, fees included), total, flow (external, that day), stale (lots valued at their buy price),
    accrued (the deposit interest in `cash` that has built up so far, paid or
    not -- what the snapshots compare without), accruing (the part of it not
    paid yet: money the account does not hold, which `chain_twr` leaves out).
    Deposit interest is in `cash` as it builds up over its period
    (accrual_periods, docs/ui.md 8.61), not on the day it was paid."""
    replay_rows, _ = replay(flows)
    periods = accrual_periods(flows, days[-1]) if days else []
    accrual = _accrual_reader(periods)
    lots = _LotBook(trades, prices, us_tickers)
    out = []
    fi = ti_b = ti_s = ri = 0
    flows_sorted = sorted(flows, key=lambda f: f["date"])
    buys = sorted(trades, key=lambda t: t.get("buy_date") or "")
    sells = sorted((t for t in trades if t.get("sell_date")), key=lambda t: t["sell_date"])
    cash = cma = 0.0
    principal = withdrawal = cma_principal = 0.0
    prev_principal = principal_usd = 0.0
    for day in days:
        flow = 0.0
        while fi < len(flows_sorted) and flows_sorted[fi]["date"] <= day:
            f = flows_sorted[fi]
            amount = float(f["amount"])
            if f["kind"] not in ACCRUED_KINDS:          # added below as it builds up
                cash += STOCK_SIGN[f["kind"]] * amount
            cma += CMA_SIGN.get(f["kind"], 0) * amount
            if f["date"] == day:
                flow += _EXTERNAL.get(f["kind"], 0) * amount
            fi += 1
        while ti_b < len(buys) and (buys[ti_b].get("buy_date") or "") <= day:
            cash -= float(buys[ti_b].get("buy_amount") or 0.0)
            ti_b += 1
        while ti_s < len(sells) and sells[ti_s]["sell_date"] <= day:
            cash += float(sells[ti_s].get("sell_amount") or 0.0)
            ti_s += 1
        while ri < len(replay_rows) and replay_rows[ri]["date"] <= day:
            principal, withdrawal = replay_rows[ri]["principal"], replay_rows[ri]["withdrawal_total"]
            cma_principal = replay_rows[ri]["cma_principal"]
            ri += 1
        rate = fx.at(day) if fx else None
        stocks, stock_cost, stale = lots.value(day, rate)
        day_accrued, day_paid = accrual(day)
        day_cash = cash + day_accrued
        securities = day_cash + stocks + cma
        # A day without a rate keeps its new principal waiting: it is added at
        # the first rate that follows instead of being left out of the USD
        # principal for good, which showed it as USD profit (review 2026-12-02).
        if rate:
            if principal != prev_principal:
                principal_usd += (principal - prev_principal) / rate
            prev_principal = principal
        out.append({"date": day, "cash": day_cash, "stocks": stocks, "cma": cma, "securities": securities,
                    "principal": principal, "withdrawal": withdrawal, "total": securities + withdrawal,
                    "flow": flow, "stale": stale, "fx": rate, "principal_usd": principal_usd,
                    "cma_principal": cma_principal, "stock_cost": stock_cost, "accrued": day_accrued,
                    "accruing": day_accrued - day_paid})
    return out


class _LotBook:
    """The lots held day by day for `daily_values` (perf review 2026-12-12,
    code review/codex.md P1 and gemini.md P0): every day valued every trade
    ever made (500 days x 2,000 lots: 1,000,000 held-quantity checks for
    10,000 lots held). A lot's held quantity (`_held_qty`) changes only on
    its buy and sell dates, so it is worked out again only when one of them
    is reached, and each day values the lots held then in the trades' order --
    the order the old loop added them in, so the sums are the same floats.
    A lot's close is `_close`'s, looked up once per ticker and day, with the
    day's USD/KRW read once."""

    def __init__(self, trades: list[dict], prices: dict, us_tickers: set[str]):
        self._trades = trades
        self._events = sorted((d, i) for i, t in enumerate(trades)
                              for d in {t.get("buy_date") or "9999", t.get("sell_date") or ""} if d)
        self._next = 0
        self._held: dict[int, tuple[float, float]] = {}     # trade index -> (qty, cost)
        self._order: list[int] = []
        # _close's lookups: the series by `ticker or ""`, the US test on the ticker as it is.
        self._keys = [(t.get("ticker") or "", t.get("ticker") in us_tickers) for t in trades]
        self._prices = prices
        self._last: str | None = None

    def value(self, day: str, rate: float | None) -> tuple[float, float, int]:
        """(stocks, stock_cost, stale) at the end of `day`, as the old loop over every trade gave them.
        The days come in order; one that goes back starts the book over."""
        if self._last is not None and day < self._last:
            self._next, self._held, self._order = 0, {}, []   # the order too: no event may come before `day`
        self._last = day
        changed = False
        while self._next < len(self._events) and self._events[self._next][0] <= day:
            i = self._events[self._next][1]
            self._next += 1
            t = self._trades[i]
            qty = _held_qty(t, day)
            if qty:
                self._held[i] = (qty, _cost(t, qty))
            else:
                self._held.pop(i, None)
            changed = True
        if changed:
            self._order = sorted(self._held)
        stocks, stock_cost, stale = 0.0, 0.0, 0
        closes: dict[tuple, float | None] = {}
        for i in self._order:
            qty, cost = self._held[i]
            key = self._keys[i]
            if key in closes:
                close = closes[key]
            else:
                series = self._prices.get(key[0])
                close = series.at(day) if series else None
                if close is not None and key[1]:
                    close = close * rate if rate else None
                closes[key] = close
            if close is None:
                stale += 1
                stocks += qty * float(self._trades[i].get("buy_price") or 0.0)
            else:
                stocks += qty * close
            stock_cost += cost
        return stocks, stock_cost, stale


# A day is chained only when the money it started with -- the day before's
# securities, plus the day's net deposit -- is more than this, leaving out the
# deposit interest still accruing: an emptied account holds nothing but that
# accrual, and day over day it grew by whole multiples (deposit 1,000,000,
# everything withdrawn, 900 of interest paid two months later showed a TWR
# of +207%; code review 2026-12-09).
_TWR_MIN_BASE = 1.0


def chain_twr(daily: list[dict]) -> list[dict]:
    """Add `twr` (cumulative growth - 1 since the first day with money) and
    `twr_usd` (the same on USD values; a day without a rate carries the
    growth over) to each day.

    The day's net external flow F decides where it sits (code review
    2026-12-12): a net deposit is there from the start of the day,
    r = S_d / (S_{d-1} + F) - 1 -- it is usually invested the same day, and
    taken at the close its day's P/L was divided by the balance before it
    (5,000 held, 100,000,000 deposited and bought, +1% at the close: +20,000%);
    a net withdrawal leaves at the close, r = (S_d - F) / S_{d-1} - 1 (F < 0).
    The first day is chained the same way from S = 0, so the first deposit's
    own day counts. A day whose base (S_{d-1} + F, or S_{d-1}), the accruing
    deposit interest left out, is not above _TWR_MIN_BASE adds nothing.
    In USD the flow is taken at the day's own rate, as `principal_usd` does.

    The interest left out is the part not paid yet (`accruing`; a row without
    it is taken by its `accrued`): interest already paid is money in the
    account, and with every payment ever made taken off the base, an account
    drawn down to less than that sum stopped chaining for good. A day that
    ends at or below zero (S_d - F <= 0: a buy entered before its deposit and
    a fall, a sale entered without its amount) adds nothing either -- a growth
    of zero or less never turns positive again, whatever the later days do,
    and securities that hold cash and a CMA do not lose everything in a day:
    such a day is a gap in the records (code review 2026-12-12, second round;
    user decision the same day: zero is skipped as well, so the cumulative
    growth is always above 0)."""
    growth = growth_usd = 1.0
    prev_s = prev_accruing = 0.0
    prev_fx = None
    for row in daily:
        s, flow, rate = row["securities"], row["flow"], row.get("fx")
        inflow = flow if flow > 0 else 0.0
        end = s - (flow - inflow)
        # The divisor itself must clear the floor too: a negative `accruing`
        # (a correction) raises the guarded base above the real one, and a zero or
        # negative divisor would raise or flip the growth's sign (code review/gemini.md
        # 2026-12-19).
        if (prev_s - prev_accruing + inflow > _TWR_MIN_BASE and prev_s + inflow > _TWR_MIN_BASE
                and end > 0):
            growth *= end / (prev_s + inflow)
            # The day before in USD; nothing was held then -> no rate needed.
            prev_usd = prev_s / prev_fx if prev_fx else (0.0 if not prev_s else None)
            if rate and prev_usd is not None and prev_usd + inflow / rate > 0:
                growth_usd *= (end / rate) / (prev_usd + inflow / rate)
        row["twr"] = growth - 1.0
        row["twr_usd"] = growth_usd - 1.0
        prev_s, prev_accruing, prev_fx = s, row.get("accruing", row.get("accrued", 0.0)), rate
    return daily


# MWR (docs/ui.md 8.62; the deleted note: git show a76134d^:docs/mwr.md): the XIRR of the investor's cash flows on
# the securities (stock account + CMA, the same scope as the TWR). Solved for
# the growth over the whole span (so a span of a few days is no harder than a
# year), scanned on a log grid and bisected only when the NPV changes sign
# exactly once there: a ledger whose flows allow two rates shows none rather
# than whichever one a solver lands on. Two rates inside one grid step leave
# no sign change between its ends; `_hidden_roots` finds them at the NPV's
# turning point (code review 2026-12-12, second round). Flows that change sign
# once go straight to the bisection (`_one_change_bracket`, perf review
# 2026-12-12): the same step, the same root, without the 801-point scan.
_MWR_GRID = [0.01 * (10_000 ** (i / 800)) for i in range(801)]     # span growth 0.01 .. 100


def _npv(growth: float, flows: list[tuple[float, float]]) -> float:
    return sum(v / growth ** t for t, v in flows)


def _hidden_roots(flows: list[tuple[float, float]], values: list[float]) -> int:
    """How many roots of the NPV sit in grid steps whose two ends have the
    same sign: the NPV turns inside the step and crosses zero twice (once
    when it only touches it). Looked for only where |NPV| stops falling on
    the grid, and settled on the slope's own sign change in that step."""
    slope = [(t, -t * v) for t, v in flows if t]        # the sign of d NPV / d growth
    found = 0
    for i in range(len(values) - 1):
        a, b = values[i], values[i + 1]
        if a * b <= 0:
            continue
        if (i > 0 and abs(values[i - 1]) < abs(a)) or (i + 2 < len(values) and abs(values[i + 2]) < abs(b)):
            continue
        lo, hi = _MWR_GRID[i], _MWR_GRID[i + 1]
        s_lo = _npv(lo, slope)
        if s_lo * _npv(hi, slope) >= 0:
            continue
        for _ in range(60):
            mid = (lo + hi) / 2
            s_mid = _npv(mid, slope)
            if s_lo * s_mid <= 0:
                hi = mid
            else:
                lo, s_lo = mid, s_mid
        turn = _npv((lo + hi) / 2, flows)
        if turn * a <= 0:
            found += 2 if turn else 1
    return found


def xirr(cash_flows: list[tuple[str, float]]) -> tuple[float | None, int]:
    """(G, days): the growth G over the `days` from the first to the last
    date with money that discounts `cash_flows` ((date, amount), the investor's view:
    money put in negative, money out and the end value positive) to zero,
    each amount at G ** (its day / days). The annual rate is
    G ** (365 / days) - 1, the period return G - 1. Same-day amounts are
    netted, and a day whose net amount is 0 is no date of the span: an empty
    account at the start (last year's close of an account refilled in March)
    or at the end (everything withdrawn months ago) stretched the span, and
    with it G, over days no money was in (code review 2026-12-12, second
    round; the annual rate was the same either way). G is None when there is
    no such growth in 0.01 .. 100 (both ends included) or more than one."""
    by_day: dict[str, float] = {}
    for day, amount in cash_flows:
        by_day[day] = by_day.get(day, 0.0) + amount
    if not all(math.isfinite(v) for v in by_day.values()):
        return None, 0
    by_day = {day: v for day, v in by_day.items() if v}
    if len(by_day) < 2:
        return None, 0
    first, last = _dt.date.fromisoformat(min(by_day)), _dt.date.fromisoformat(max(by_day))
    span = (last - first).days
    flows = [((_dt.date.fromisoformat(d) - first).days / span, v) for d, v in sorted(by_day.items())]
    if not any(v < 0 for _, v in flows) or not any(v > 0 for _, v in flows):
        return None, span
    changes = sum(a * b < 0 for (_, a), (_, b) in zip(flows, flows[1:]))
    if changes == 1:
        found = _one_change_bracket(flows)
        if found is not None:
            return _bisect_bracket(flows, found), span
    values = [_npv(g, flows) for g in _MWR_GRID]
    exact = [i for i, v in enumerate(values) if v == 0]                 # a root on a grid point, the last one too
    brackets = [i for i in range(len(values) - 1) if values[i] * values[i + 1] < 0]
    roots = len(exact) + len(brackets)
    # One change of sign along the dates allows one rate at most (Descartes'
    # rule holds for real exponents); only other ledgers can hide a pair.
    if roots <= 1 and changes > 1:
        roots += _hidden_roots(flows, values)
    if roots != 1:
        return None, span
    if exact:
        return _MWR_GRID[exact[0]], span
    return _bisect_bracket(flows, brackets[0]), span


def _bisect_bracket(flows: list[tuple[float, float]], i: int) -> float:
    """The root inside grid step i (its ends' NPVs of opposite signs), bisected."""
    lo, hi = _MWR_GRID[i], _MWR_GRID[i + 1]
    f_lo = _npv(lo, flows)
    for _ in range(100):
        mid = (lo + hi) / 2
        f_mid = _npv(mid, flows)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


# How far |NPV| must stand above the rounding of its sum, relative to the sum
# of its terms' sizes, before its sign is taken as settled (per flow; the sum
# of n terms rounds by about n ulps, each term's power and division by two).
_SIGN_MARGIN = 64 * sys.float_info.epsilon
_GUARD_STEPS = 2


def _one_change_bracket(flows: list[tuple[float, float]]) -> int | None:
    """The grid step `xirr`'s full scan would bisect when the flows change sign
    once along the dates, found with about 20 NPVs instead of 801 (perf
    review 2026-12-12, code review/codex.md P1); None when the answer is not
    certain this way, and `xirr` scans the grid as before -- also when the
    full scan finds no root, an end of the grid is one, or the grid values
    near the root are not all of the sign they should have.

    Why the skipped grid values cannot differ from the scan's: with one sign
    change at t_s, h(g) = g ** t_s x NPV(g) is a sum of terms that all move
    the same way as g grows (Descartes), so the NPV has one root and the
    share of |NPV| in the sum of its terms' sizes only grows away from it.
    Once that share is above _SIGN_MARGIN at the guard points on both sides
    of the step found, every grid value beyond them has the sign of its side
    in floating point too -- no other bracket, no zero -- and the guard steps
    themselves are evaluated."""
    n = len(flows)
    margin = _SIGN_MARGIN * (n + 8)
    last = len(_MWR_GRID) - 1
    cache: dict[int, float] = {}

    def value(i: int) -> float:
        if i not in cache:
            cache[i] = _npv(_MWR_GRID[i], flows)
        return cache[i]

    def settled(i: int) -> bool:
        size = sum(abs(v) / _MWR_GRID[i] ** t for t, v in flows)
        return abs(value(i)) > margin * size

    lo, hi = 0, last
    if not (value(lo) * value(hi) < 0):
        return None                             # no root or an end one: the scan decides
    while hi - lo > 1:                          # value(lo) and value(hi) keep their signs
        mid = (lo + hi) // 2
        v = value(mid)
        if v == 0:
            return None
        if (v < 0) == (value(lo) < 0):
            lo = mid
        else:
            hi = mid
    left, right = max(0, lo - _GUARD_STEPS), min(last, hi + _GUARD_STEPS)
    if any(not (value(j) * value(lo) > 0) for j in range(left, lo)):
        return None
    if any(not (value(j) * value(hi) > 0) for j in range(hi + 1, right + 1)):
        return None
    if (left > 0 and not settled(left)) or (right < last and not settled(right)):
        return None
    return lo


def annual_rate(growth: float | None, days: int) -> float | None:
    """growth ** (365 / days) - 1, None when it cannot be told or overflows."""
    if growth is None or days <= 0:
        return None
    try:
        return growth ** (365 / days) - 1.0
    except OverflowError:
        return None


def mwr(daily: list[dict], start: dict | None = None) -> tuple[float | None, int]:
    """(G, days) as `xirr` for the securities from `start` -- a daily row
    whose close value goes in as the money put in, its own flows left out --
    or from the first deposit, to the last row. Each day's external flow is
    -flow (the rows hold the account's view); the last row's securities come
    back at the end."""
    rows = [r for r in daily if start is None or r["date"] > start["date"]]
    if start is None:
        rows = [r for r in rows if r["securities"] > 0 or r["flow"]]
    if not rows:
        return None, 0
    cf = [(start["date"], -start["securities"])] if start is not None else []
    cf += [(r["date"], -r["flow"]) for r in rows if r["flow"]]
    cf.append((rows[-1]["date"], rows[-1]["securities"]))
    return xirr(cf)


def week_pl(weekly: list[dict], total_pl: float, today: str) -> tuple[float, str] | None:
    """This week's P/L (docs/ui.md 8.44): `total_pl` minus the cumulative P/L
    of the last weekly row of an earlier week (`week_of`: on a weekend that is
    the Friday just gone, 8.85), and that row's date; None
    with no earlier week. Shared by Total Asset and the Dashboard (8.76)."""
    this_week = week_of(today)
    before = [w for w in weekly if week_of(w["date"]) < this_week]
    if not before:
        return None
    last = before[-1]
    return total_pl - last["cum_pl"], last["date"]


def cma_yield(daily: list[dict]) -> float | None:
    """The CMA's annual yield (docs/ui.md 8.70): its interest (balance - net
    money moved in) over its average balance, every calendar day from the
    first with a balance to the last row counted at the balance of the row on
    or before it, times 365 / days. Moves in and out change the balance, not
    the rate. None before a day with a balance has passed."""
    rows = [r for r in daily if r.get("cma", 0.0) > 0]
    if not rows:
        return None
    first, last = _dt.date.fromisoformat(rows[0]["date"]), _dt.date.fromisoformat(daily[-1]["date"])
    days = (last - first).days
    if days <= 0:
        return None
    by_day = {r["date"]: r.get("cma", 0.0) for r in daily}
    total, balance, day = 0.0, 0.0, first
    for _ in range(days):                       # the balance held over each day, end of day before it
        balance = by_day.get(day.isoformat(), balance)
        total += balance
        day += _dt.timedelta(days=1)
    if total <= 0:
        return None
    end = daily[-1]
    interest = end.get("cma", 0.0) - end.get("cma_principal", 0.0)
    return interest / (total / days) * 365 / days


def _usd(amount: float, rate: float | None) -> float | None:
    return amount / rate if rate else None


def kospi_base(kospi: Series, day: str) -> float | None:
    """KOSPI's close to measure from when the account's TWR starts on `day`: the
    last close before `day`, as `chain_twr` counts the first deposit's own day
    (the money works from the start of it) -- KOSPI taken from that day's close
    left its first day out of `kospi` / `kospi_cum` / `excess` (code review
    2026-12-18). Without an earlier close, that day's own."""
    before = (_dt.date.fromisoformat(day) - _dt.timedelta(days=1)).isoformat()
    return kospi.at(before) or kospi.at(day)


def weekly_rows(daily: list[dict], kospi: Series) -> list[dict]:
    """The last day of every week (`week_of`: Monday to Friday, a weekend day
    counted in the next week; docs/ui.md 8.85) with: `week` (W49), the change of the total from
    the week before (`week_change`, the first week from 0; docs/ui.md 8.241), the week's external
    flows, P/L (change of total - principal) and TWR, the cumulative P/L and
    TWR, KOSPI's close and its weekly / cumulative change from the first
    day, `excess` (TWR - KOSPI), and each of those in USD (`*_usd`; KOSPI in
    USD is its close over that day's USD/KRW)."""
    if not daily:
        return []
    weeks: dict[tuple, dict] = {}
    flows: dict[tuple, float] = {}
    for row in daily:
        key = week_of(row["date"])
        weeks[key] = row
        flows[key] = flows.get(key, 0.0) + row["flow"]
    # KOSPI's base is the close before the first day with money (`kospi_base`), as in
    # `summary`, and its USD base uses that first day's rate, the rate the USD TWR
    # takes the first deposit at (code review 2026-12-12, second round: the first
    # week's close over the first day's rate).
    first = next((r for r in daily if r["securities"] > 0), daily[0])
    k0 = kospi_base(kospi, first["date"]) if kospi else None
    if not k0 and kospi:
        first = weeks[week_of(first["date"])]
        k0 = kospi.at(first["date"])
    k0_usd = k0 / first["fx"] if k0 and first.get("fx") else None
    out = []
    prev = None
    for key in sorted(weeks):
        row = dict(weeks[key])
        rate = row.get("fx")
        k = kospi.at(row["date"]) if kospi else None
        k_usd = k / rate if k and rate else None
        row["week"] = f"W{key[1]:02d}"
        row["week_change"] = row["total"] - (prev["total"] if prev else 0.0)
        row["week_flow"] = flows[key]
        row["cum_pl"] = row["total"] - row["principal"]
        total_usd = _usd(row["total"], rate)
        row["total_usd"] = total_usd
        row["cum_pl_usd"] = total_usd - row["principal_usd"] if total_usd is not None else None
        row["kospi"] = k
        row["kospi_cum"] = k / k0 - 1.0 if k and k0 else None
        row["kospi_cum_usd"] = k_usd / k0_usd - 1.0 if k_usd and k0_usd else None
        for suffix in ("", "_usd"):
            cum = row["kospi_cum" + suffix]
            row["excess" + suffix] = row["twr" + suffix] - cum if cum is not None else None
        if prev is None:
            row["week_pl"], row["week_pl_usd"] = row["cum_pl"], row["cum_pl_usd"]
            row["week_twr"], row["week_twr_usd"] = row["twr"], row["twr_usd"]
            row["kospi_week"] = row["kospi_week_usd"] = None
        else:
            row["week_pl"] = row["cum_pl"] - prev["cum_pl"]
            row["week_pl_usd"] = (row["cum_pl_usd"] - prev["cum_pl_usd"]
                                  if row["cum_pl_usd"] is not None and prev["cum_pl_usd"] is not None else None)
            # A cumulative growth of 0 has no weekly rate after it (chain_twr
            # gives none since 2026-12-12; rows from elsewhere may).
            row["week_twr"] = (1 + row["twr"]) / (1 + prev["twr"]) - 1.0 if 1 + prev["twr"] else None
            row["week_twr_usd"] = ((1 + row["twr_usd"]) / (1 + prev["twr_usd"]) - 1.0
                                   if 1 + prev["twr_usd"] else None)
            pk = prev["kospi"]
            pk_usd = pk / prev["fx"] if pk and prev.get("fx") else None
            row["kospi_week"] = k / pk - 1.0 if k and pk else None
            row["kospi_week_usd"] = k_usd / pk_usd - 1.0 if k_usd and pk_usd else None
        out.append(row)
        prev = row
    return out


def summary(daily: list[dict], kospi: Series, year: str) -> dict:
    """The KPI figures: today's total, securities, withdrawal, principal,
    total P/L, cumulative TWR (and annualised), this year's TWR and KOSPI
    over the same two spans, and the MWR (`mwr`, docs/ui.md 8.62): annual since
    the first deposit and this year's (the annual rate over this year's days)."""
    if not daily:
        return {}
    last = daily[-1]
    first_money = next((r for r in daily if r["securities"] > 0), daily[0])
    start_year = [r for r in daily if r["date"] < f"{year}-01-01"]
    base = start_year[-1] if start_year else first_money
    # A history that began this year has no close before it: this year's TWR
    # is the whole of it. The first day's own return is in its `twr` since
    # 2026-12-12, so dividing by it left that day out (code review, second round).
    g_last, g_base = 1 + last["twr"], (1 + base["twr"] if start_year else 1.0)
    days = (_dt.date.fromisoformat(last["date"]) - _dt.date.fromisoformat(first_money["date"])).days

    def kospi_change(a, b, usd=False, from_before=False):
        # from_before: the span starts with day `a`'s own return (the first deposit's
        # day, as the TWR counts it), so KOSPI starts at the close before it.
        if kospi:
            ka = kospi_base(kospi, a["date"]) if from_before else kospi.at(a["date"])
            kb = kospi.at(b["date"])
        else:
            ka = kb = None
        if usd:
            ka = ka / a["fx"] if ka and a.get("fx") else None
            kb = kb / b["fx"] if kb and b.get("fx") else None
        return kb / ka - 1.0 if ka and kb else None

    def annual(g):
        # annual_rate: a short span with a large growth (x8 in a day) overflows
        # the power and would take the whole result down (code review/codex.md P0).
        return annual_rate(g, days) if g > 0 else None
    u_last, u_base = 1 + last["twr_usd"], (1 + base["twr_usd"] if start_year else 1.0)
    rate = last.get("fx")
    cma_interest = last.get("cma", 0.0) - last.get("cma_principal", 0.0)
    g_all, days_all = mwr(daily)
    mwr_all = annual_rate(g_all, days_all)
    # The cumulative MWR (docs/ui.md 8.78): the span's growth rate G - 1, the
    # rate the annualised figure is G ** (365 / days) - 1 of.
    mwr_cum = g_all - 1.0 if g_all is not None else None
    # This year from last year's last close; a history that began this year is the whole of it.
    g_year, _ = mwr(daily, start_year[-1]) if start_year else mwr(daily)
    mwr_ytd = g_year - 1.0 if g_year is not None else None
    return {"date": last["date"], "total": last["total"], "securities": last["securities"],
            # Per account (docs/ui.md 8.66, 8.70, 8.71): money moves between the
            # stock account and the CMA at any time; the net moves ("money in")
            # are only a ledger fact. 주식 손익 is the stock account as it stands:
            # the lots held now at their value minus what they cost (8.71; it was
            # total P/L - CMA interest, everything ever realized included, in 8.70).
            "stock_account": last.get("cash", 0.0) + last.get("stocks", 0.0),
            "stock_in": last["principal"] - last.get("cma_principal", 0.0),
            "stocks": last.get("stocks", 0.0), "stock_cost": last.get("stock_cost", 0.0),
            "stock_pl": last.get("stocks", 0.0) - last.get("stock_cost", 0.0),
            "cma": last.get("cma", 0.0), "cma_principal": last.get("cma_principal", 0.0),
            "cma_interest": cma_interest, "cma_yield": cma_yield(daily),
            "withdrawal": last["withdrawal"], "principal": last["principal"],
            "total_pl": last["total"] - last["principal"],
            "twr": last["twr"], "twr_annual": annual(g_last),
            "twr_ytd": g_last / g_base - 1.0 if g_base else None,
            "mwr_cum": mwr_cum, "mwr_annual": mwr_all, "mwr_ytd": mwr_ytd,
            "kospi": kospi_change(first_money, last, from_before=True),
            "kospi_ytd": kospi_change(base, last, from_before=not start_year),
            "fx": rate, "total_usd": _usd(last["total"], rate), "securities_usd": _usd(last["securities"], rate),
            "withdrawal_usd": _usd(last["withdrawal"], rate), "principal_usd": last["principal_usd"],
            "total_pl_usd": (last["total"] / rate - last["principal_usd"]) if rate else None,
            "twr_usd": last["twr_usd"], "twr_usd_annual": annual(u_last),
            "twr_usd_ytd": u_last / u_base - 1.0 if u_base else None,
            "kospi_usd": kospi_change(first_money, last, usd=True, from_before=True),
            "kospi_usd_ytd": kospi_change(base, last, usd=True, from_before=not start_year),
            "since": first_money["date"]}


# What a closed week's snapshot keeps (docs/ui.md 8.59): the weekly row's
# figures, compared on the total without its accrued deposit interest and on
# "principal" (to the won), and on the date (a snapshot taken before 8.85 may
# carry a weekend date the week no longer ends on).
#
# "accrued" (code review 2026-12-12) is the deposit interest in the row's
# cash and total (`accrued`, 8.61). Recording a payment spreads it back over
# the days since the payment before it, so every closed week in between rose
# by its share and all of them showed as differing (14 closed weeks and one
# payment of 30,000: 14 differences). The comparison is on total - accrued,
# each side with its own accrued, so a change of the accrual alone is none.
# A snapshot saved before the column existed has accrued None: it is compared
# on the whole total as before -- nothing starts differing at the upgrade --
# and takes the row's accrued the first time the two agree (`snapshot_accrued`).
SNAPSHOT_KEYS = ("total", "principal", "withdrawal", "securities", "stocks", "cash", "cma", "cum_pl", "twr",
                 "accrued")


def week_key(date: str) -> str:
    """The week (`week_of`) of a YYYY-MM-DD date: "2026-W49"."""
    year, week = week_of(date)
    return f"{year}-W{week:02d}"


def week_closed(date: str, today: str) -> bool:
    """True once the week (`week_of`) holding `date` is closed: from the
    Monday after its Friday. By then the Friday closes are in (the US one
    early on Saturday, KST) and the price sources have settled; a weekend
    entry no longer lands in it (8.85)."""
    year, week = week_of(date)
    friday = _dt.date.fromisocalendar(year, week, 5)
    return _dt.date.fromisoformat(today) > friday + _dt.timedelta(days=2)


# A closed week whose last day has a lagging price series (lagging_tickers)
# waits this many days past its closing Monday for the series to catch up,
# then is saved as it is: a failed fetch recovers by then, a halted stock
# never does and must not hold every later week back (docs/ui.md 8.99).
LAG_GRACE_DAYS = 7


def snapshot_of(row: dict) -> dict:
    """The snapshot of a weekly row: its week, date and SNAPSHOT_KEYS."""
    return {"week": week_key(row["date"]), "date": row["date"],
            **{k: float(row.get(k, 0.0) if k == "accrued" else row[k]) for k in SNAPSHOT_KEYS}}


def snapshot_differs(saved: dict, row: dict) -> bool:
    """True when the closed week's row no longer is what its snapshot kept:
    another date, another principal, or another total once the accrued
    deposit interest is taken out of both (see SNAPSHOT_KEYS). A snapshot
    without an accrued figure (saved before 2026-12-12) is compared on the
    total itself."""
    if saved.get("date") and saved["date"] != row["date"]:
        return True
    if round(float(saved["principal"])) != round(float(row["principal"])):
        return True
    if saved.get("accrued") is None:
        return round(float(saved["total"])) != round(float(row["total"]))
    base = float(saved["total"]) - float(saved["accrued"])
    return abs(base - (float(row["total"]) - float(row.get("accrued", 0.0)))) >= 0.5


def calendar_gaps(weekly: list[dict], kospi: Series, kr_sessions: list[str]) -> dict[str, bool]:
    """week key -> True for every weekly row whose week the trading calendar
    does not vouch for (code review 2026-12-12). The valuation days are
    KOSPI's dates; when that series comes back empty or short the days left
    are the ledger's and the trades' own, a week "ends" on its last trade and
    was frozen at that day's value. A week is vouched for when

    * KOSPI has a session in it and the row is not earlier than the week's
      last KRX session -- KOSPI's dates and `kr_sessions`, the dates of the KR
      price series, which show a KOSPI series that stopped mid-week; or
    * KOSPI has none in it but has sessions both before and after it (a week
      of holidays) and no KR series has one either.
    No network: only the series already read."""
    def last_by_week(dates):
        out = {}
        for d in dates:                       # sorted: the last one of each week stays
            out[week_of(d)] = d
        return out
    kospi_last = last_by_week(kospi.dates)
    kr_last = last_by_week(sorted(set(kospi.dates).union(kr_sessions)))
    gaps = {}
    for row in weekly:
        key = week_of(row["date"])
        if key in kospi_last:
            ok = row["date"] >= kr_last[key]
        else:
            monday = _dt.date.fromisocalendar(*key, 1).isoformat()
            friday = _dt.date.fromisocalendar(*key, 5).isoformat()
            ok = bool(kospi) and kospi.dates[0] < monday and kospi.dates[-1] > friday and key not in kr_last
        gaps[week_key(row["date"])] = not ok
    return gaps


def reconcile_snapshots(weekly: list[dict], saved: dict[str, dict], today: str,
                        fx_source: str = "base") -> tuple[list[dict], dict[str, dict]]:
    """The closed weeks against their snapshots (docs/ui.md 8.59).

    Returns (new, diffs): `new` are snapshots of closed weeks that have none
    yet -- not taken while a lot of the week's last day was valued at its buy
    price (`stale`, no price series) or USD/KRW fell back to Yahoo for every
    day, so a bad day is not frozen, nor within LAG_GRACE_DAYS of the close
    while a lot's series stopped before its market's last session
    (`lagging`, 8.99); `diffs` maps the week of every closed
    row whose total or principal now differs from its snapshot
    (`snapshot_differs`) to that snapshot. The open week is never in either,
    nor is a row marked `calendar_gap` (`calendar_gaps`: the trading calendar
    is missing there, so the row is not the week's close -- it is neither
    frozen nor held against a snapshot taken from a full calendar), nor one
    marked `close_fallback` (a KR lot valued at the combined KRX + NXT closes
    because KIS gave no KRX ones, docs/ui.md 8.156, or a US lot valued at the
    dividend-adjusted closes because the listed ones were not fetched, 8.201)."""
    new, diffs = [], {}
    for row in weekly:
        if not week_closed(row["date"], today) or row.get("calendar_gap") or row.get("close_fallback"):
            continue
        key = week_key(row["date"])
        snap = saved.get(key)
        if snap is None:
            year, week = week_of(row["date"])
            waiting = (row.get("lagging") and _dt.date.fromisoformat(today)
                       <= _dt.date.fromisocalendar(year, week, 5) + _dt.timedelta(days=2 + LAG_GRACE_DAYS))
            if not row.get("stale") and not waiting and fx_source != "yahoo":
                new.append(snapshot_of(row))
        elif snapshot_differs(snap, row):
            diffs[key] = snap
    return new, diffs


def snapshot_accrued(weekly: list[dict], saved: dict[str, dict], today: str) -> dict[str, float]:
    """week -> the row's accrued deposit interest, for the closed weeks whose
    snapshot has none yet (saved before 2026-12-12) and agrees with the row:
    the totals are the same to the won, so the interest in them is too. A
    snapshot that differs keeps None until 마감 갱신 saves the row."""
    out = {}
    for row in weekly:
        if not week_closed(row["date"], today) or row.get("calendar_gap"):
            continue
        key = week_key(row["date"])
        snap = saved.get(key)
        if snap is not None and snap.get("accrued") is None and not snapshot_differs(snap, row):
            out[key] = float(row.get("accrued", 0.0))
    return out


# The weekly table starts here even though the ledger begins later (user
# direction 2026-12-08, docs/ui.md 8.112): the weeks before the first entry
# are lead rows with KOSPI only. The Monday of 2025-W01 (2024-12-30).
LEAD_START = _dt.date.fromisocalendar(2025, 1, 1).isoformat()
# KOSPI is read from here, so the first lead week has a weekly change.
KOSPI_FETCH_START = (_dt.date.fromisoformat(LEAD_START) - _dt.timedelta(days=14)).isoformat()


def lead_weeks(weekly: list[dict], kospi: Series, fx: Series) -> list[dict]:
    """The weeks from LEAD_START to the one before the first weekly row
    (docs/ui.md 8.112): KOSPI's close and weekly change, every amount 0 and
    every rate of the account None (there was no money yet), `lead` True.
    They are shown only: no snapshot, summary, chart or KPI reads them, and
    KOSPI's cumulative change keeps the first deposit as its base."""
    if not kospi:
        return []
    first_week = week_of(weekly[0]["date"]) if weekly else None
    last: dict[tuple, str] = {}
    for day in kospi.dates:
        key = week_of(day)
        if day >= LEAD_START and (first_week is None or key < first_week):
            last[key] = day
    out = []
    for key in sorted(last):
        day = last[key]
        k = kospi.at(day)
        monday = _dt.date.fromisocalendar(key[0], key[1], 1).isoformat()
        pk = kospi.at((_dt.date.fromisoformat(monday) - _dt.timedelta(days=3)).isoformat())   # the Friday before
        row = {"date": day, "week": f"W{key[1]:02d}", "lead": True, "fx": fx.at(day) if fx else None,
               "kospi": k, "kospi_week": k / pk - 1.0 if k and pk else None,
               "kospi_cum": None, "kospi_cum_usd": None, "kospi_week_usd": None,
               "excess": None, "excess_usd": None, "week_twr": None, "week_twr_usd": None,
               "twr": None, "twr_usd": None, "principal_usd": 0.0}
        for name in ("total", "week_change", "week_flow", "week_pl", "cum_pl", "stocks", "cash", "cma",
                     "withdrawal", "principal", "securities"):
            row[name] = 0.0
        out.append(row)
    return out


# The weekly table's base (docs/ui.md 8.117): KOSPI's close the Friday before 2025-W01.
TABLE_BASE = (_dt.date.fromisoformat(LEAD_START) - _dt.timedelta(days=3)).isoformat()


def table_rows(lead: list[dict], weekly: list[dict], kospi: Series) -> list[dict]:
    """The weekly table's rows (docs/ui.md 8.117): the lead weeks, then the
    weekly rows, copied with every figure that can be had from 2025-W01 on.

    - KOSPI's cumulative change from its close the Friday before 2025-W01
      (TABLE_BASE) instead of the first deposit; without that close the
      rows keep their own.
    - The lead weeks' TWR and weekly %: 0 -- no money, no return, so the
      account's chained growth from 2025-W01 is 1 until the first deposit and
      its TWR from then on is the same as from 2025-W01.
    - KOSPI 대비 (TWR - KOSPI) on that base, the lead weeks included.
    - KOSPI's weekly change of the first ledger week, against the lead week
      before it.
    Only the table reads them: `weekly`, the snapshots, the summary and the
    Dashboard keep the first deposit as KOSPI's base."""
    base = kospi.at(TABLE_BASE) if kospi else None
    out, prev = [], None
    for src in (*lead, *weekly):
        row = dict(src)
        if row.get("lead"):
            row["twr"] = row["week_twr"] = 0.0
        k = row.get("kospi")
        if base:
            row["kospi_cum"] = k / base - 1.0 if k else None
            row["excess"] = (row["twr"] - row["kospi_cum"]
                             if row.get("twr") is not None and row["kospi_cum"] is not None else None)
        if row.get("kospi_week") is None and k and prev and prev.get("kospi"):
            row["kospi_week"] = k / prev["kospi"] - 1.0
        out.append(row)
        prev = row
    return out


def build(inputs: dict, today: str) -> dict:
    """Everything the screen shows, from services/account.py AssetInputsJob's result (its
    "splits": orig_key -> KIS-settled buy factor, docs/ui.md 8.58; "snapshots":
    week -> its saved snapshot, 8.59): {"daily", "weekly", "snapshot_new",
    "snapshot_diffs" (reconcile_snapshots), "snapshot_accrued" (snapshot_accrued), "summary", "missing",
    "fx_source", "kospi_missing", "calendar_gaps"} (missing = the tickers
    held on the last day and valued at their buy price there, `fallback_tickers`; fx_source = where
    USD/KRW came from, passed through; kospi_missing = the job's flag or an empty KOSPI series: no
    trading calendar, so no week is frozen or compared; calendar_gaps = the closed weeks left out for
    that or for a calendar that does not reach them, `calendar_gaps`)."""
    flows, trades = inputs.get("flows", []), inputs.get("trades", [])
    prices = {t: Series(p) for t, p in inputs.get("prices", {}).items()}
    kospi, fx = Series(inputs.get("kospi", {})), Series(inputs.get("fx", {}))
    us = {t["ticker"] for t in trades if is_us_market(t.get("market"))}
    # 8.85: a US trading day the KRX is shut on (a Korean-holiday Friday) is a
    # valuation day too, so the week ends on the US Friday close.
    calendar_days = sorted(set(kospi.dates).union(*(prices[t].dates for t in us if t in prices)))
    # 8.57: lots in the series' (split-adjusted) shares; KIS-settled factors first (8.58).
    trades = split_adjusted(trades, prices, fx, us, inputs.get("splits"))
    days = valuation_days(flows, trades, calendar_days, today)
    daily = chain_twr(daily_values(flows, trades, prices, fx, days, us))
    weekly = weekly_rows(daily, kospi)
    us_sessions = Series({d: 1.0 for t in us if t in prices for d in prices[t].dates})
    kospi_missing = bool(inputs.get("kospi_missing")) or not kospi
    gaps = calendar_gaps(weekly, kospi, sorted({d for t, p in prices.items() if t not in us for d in p.dates}))
    fallback = set(inputs.get("close_fallback") or ())
    adjusted = set(inputs.get("adjusted_fallback") or ())
    for row in weekly:
        row["lagging"] = lagging_tickers(trades, prices, us, kospi, us_sessions, row["date"])
        row["calendar_gap"] = kospi_missing or gaps[week_key(row["date"])]
        # A week with a lot valued at the combined closes for want of KRX's
        # (docs/ui.md 8.156; only from COMBINED_BARS_FROM, before it Naver's bars
        # are KRX's) or at the dividend-adjusted closes for want of the listed
        # ones (8.201; every week held: the adjustment moves all earlier closes)
        # is neither frozen nor held against its snapshot (review fable
        # 2026-12-13 money #3).
        kr_fallback = bool(fallback) and row["date"] >= COMBINED_BARS_FROM and any(
            t.get("ticker") in fallback and _held_qty(t, row["date"]) for t in trades)
        us_fallback = bool(adjusted) and any(
            t.get("ticker") in adjusted and _held_qty(t, row["date"]) for t in trades)
        row["close_fallback"] = kr_fallback or us_fallback
    saved = inputs.get("snapshots") or {}
    snapshot_new, snapshot_diffs = reconcile_snapshots(weekly, saved, today, inputs.get("fx_source", "base"))
    lead = lead_weeks(weekly, kospi, fx)
    return {"daily": daily, "weekly": weekly, "lead_weeks": lead, "table": table_rows(lead, weekly, kospi),
            "snapshot_new": snapshot_new, "snapshot_diffs": snapshot_diffs,
            "snapshot_accrued": snapshot_accrued(weekly, saved, today),
            "kospi_missing": kospi_missing and bool(daily),
            "calendar_gaps": [week_key(w["date"]) for w in weekly
                              if w["calendar_gap"] and week_closed(w["date"], today)],
            "snapshots": dict(inputs.get("snapshots") or {}), "today": today,
            "summary": summary(daily, kospi, today[:4]),
            "breakdown": pl_breakdown(flows, trades, prices, fx, us, today),
            "missing": fallback_tickers(trades, prices, fx, us, daily[-1]["date"]) if daily else [],
            "fx_source": inputs.get("fx_source", "base")}


_INCOME_PARTS = ("dividend", "interest", "cma_interest", "other")
PL_PARTS = ("realized", "unrealized", *_INCOME_PARTS)
# The P/L breakdown has one row per month from this month on (user direction
# 2026-12-02); whatever is dated before it is one row keyed PL_BEFORE, so the
# rows still add up to total - principal.
PL_MONTH_START = "2025-01"
PL_BEFORE = "before"


def _month_end(month: str) -> str:
    """The last day of "YYYY-MM"."""
    year, mon = int(month[:4]), int(month[5:7])
    return f"{month}-{calendar.monthrange(year, mon)[1]:02d}"


def _month_range(first: str, last: str) -> list[str]:
    """Every "YYYY-MM" from `first` to `last`, both included."""
    out = []
    year, mon = int(first[:4]), int(first[5:7])
    while f"{year:04d}-{mon:02d}" <= last:
        out.append(f"{year:04d}-{mon:02d}")
        year, mon = (year + 1, 1) if mon == 12 else (year, mon + 1)
    return out


def _month_parts(after: str, until: str, amount: float) -> list[tuple[str, float]]:
    """`amount` built up evenly over the days after `after` through `until`,
    split by calendar month: (a day of that month, its part)."""
    total = _days_between(after, until)
    out = []
    start = _dt.date.fromisoformat(after) + _dt.timedelta(days=1)
    end = _dt.date.fromisoformat(until)
    while start <= end:
        last = min(end, _dt.date.fromisoformat(_month_end(start.isoformat()[:7])))
        out.append((start.isoformat(), amount * ((last - start).days + 1) / total))
        start = last + _dt.timedelta(days=1)
    return out


def unrealized_at(trades: list[dict], prices: dict, fx: Series, us_tickers: set[str], day: str) -> float:
    """Value of the lots held at `day`'s close minus what they cost."""
    out = 0.0
    for t in trades:
        qty = _held_qty(t, day)
        if qty:
            out += qty * _close(t, day, prices, fx, us_tickers)[0] - _cost(t, qty)
    return out


def _realized(t: dict, today: str) -> float:
    """The lot's realized P/L; 0 for a lot not sold by `today`. The shares
    sold carry the lot's cost at most: a sale after a split is in the new
    shares, and where no price series puts the lot in them (`split_adjusted`)
    50 sold of 10 bought took five times the buy amount off, while the cash
    and `_held_qty` kept the lot as sold out (code review 2026-12-12, second round)."""
    if not t.get("sell_date") or t["sell_date"] > today:
        return 0.0
    sold = min(float(t.get("sell_qty") or 0.0), float(t.get("qty") or 0.0))
    return float(t.get("sell_amount") or 0.0) - _cost(t, sold)


def pl_breakdown(flows: list[dict], trades: list[dict], prices: dict, fx: Series, us_tickers: set[str],
                 today: str) -> dict:
    """Where the total P/L (total assets - principal) came from (P3, docs/ui.md 8.41).

    total - principal = sells - buys + holdings + income (see the module
    docstring: the withdrawal total minus the principal is the withdrawals
    minus the deposits), which splits exactly into realized P/L (each sale
    minus its share of the buy amount; fees and taxes inside both),
    unrealized P/L of what is held, and the income kinds of the ledger.

    Returns {"total": {part: amount, "sum": ...}, "months": [{"month", parts...,
    "sum"}], "stocks": [{"ticker", "name", "realized", "unrealized",
    "dividend", "sum"}] (largest first)}.

    "months" has one row per month from PL_MONTH_START to today's month,
    every month in between included, so a month without a sale or income
    still shows what its holdings did (review 2026-12-02; per year until the
    user asked for months the same day). Realized P/L goes to the month of
    the sale, income to the month of its ledger date (deposit interest to the
    months it built up in, accrual_periods, docs/ui.md 8.61), and unrealized is its
    change over the month: the lots held at the month's last day (today for
    the current month) at that day's close minus their cost, minus the same
    at the end of the row before. Whatever is dated before PL_MONTH_START --
    a sale, income, or a lot bought by then -- is one leading row with
    "month" == PL_BEFORE (unrealized as of the day before PL_MONTH_START),
    present only when there is such a record, so the rows add up to the
    total exactly. Nothing recorded gives no rows. A sale dated after `today`
    has not happened yet: the lot is still held."""
    def empty():
        return dict.fromkeys(PL_PARTS, 0.0)
    months: dict[str, dict] = {}

    def bucket(date: str) -> dict:
        key = date[:7]
        return months.setdefault(key if key >= PL_MONTH_START else PL_BEFORE, empty())
    stocks: dict[str, dict] = {}
    names = {}
    for t in trades:
        ticker = t.get("ticker") or t.get("company") or ""
        names.setdefault(ticker, t.get("company") or ticker)
        st = stocks.setdefault(ticker, {"realized": 0.0, "unrealized": 0.0, "dividend": 0.0})
        r = _realized(t, today)
        if t.get("sell_date") and t["sell_date"] <= today:
            st["realized"] += r
            bucket(t["sell_date"])["realized"] += r
        held = _held_qty(t, today)
        if held:
            st["unrealized"] += held * _close(t, today, prices, fx, us_tickers)[0] - _cost(t, held)
    by_name = {t.get("company"): (t.get("ticker") or t.get("company")) for t in trades}
    for f in flows:
        if f["kind"] not in _INCOME_PARTS or f["date"] > today:
            continue
        if f["kind"] not in ACCRUED_KINDS:      # deposit interest: by the months it built up in, below
            bucket(f["date"])[f["kind"]] += float(f["amount"])
        if f["kind"] == "dividend":
            ticker = by_name.get(f.get("name") or "") or (f.get("name") or tr("(종목 없음)", "(no stock)"))
            names.setdefault(ticker, f.get("name") or ticker)
            stocks.setdefault(ticker, {"realized": 0.0, "unrealized": 0.0, "dividend": 0.0})["dividend"] += \
                float(f["amount"])
    for after, until, amount in accrual_periods(flows, today):
        for day, part in _month_parts(after, until, amount):
            bucket(day)["interest"] += part
    bought = [t["buy_date"] for t in trades if t.get("buy_date") and t["buy_date"] <= today]
    if any(d[:7] < PL_MONTH_START for d in bought):
        months.setdefault(PL_BEFORE, empty())
    if months or bought:
        for month in _month_range(PL_MONTH_START, today[:7]):
            months.setdefault(month, empty())
    order = sorted(months, key=lambda m: (m != PL_BEFORE, m))
    before_end = (_dt.date.fromisoformat(PL_MONTH_START + "-01") - _dt.timedelta(days=1)).isoformat()
    prev = 0.0
    total = empty()
    month_rows = []
    for month in order:
        if month == PL_BEFORE:
            end = min(today, before_end)
        else:
            end = today if month == today[:7] else _month_end(month)
        row = months[month]
        now = unrealized_at(trades, prices, fx, us_tickers, end)
        row["unrealized"] = now - prev
        prev = now
        row["sum"] = sum(row[k] for k in PL_PARTS)
        for k in PL_PARTS:
            total[k] += row[k]
        month_rows.append({"month": month, **row})
    total["sum"] = sum(total[k] for k in PL_PARTS)
    stock_rows = [{"ticker": k, "name": names.get(k, k), **v, "sum": v["realized"] + v["unrealized"] + v["dividend"]}
                  for k, v in stocks.items()]
    stock_rows.sort(key=lambda r: r["sum"], reverse=True)
    return {"total": total, "months": month_rows, "stocks": stock_rows}
