"""tests/test_perf_2026_12_12_portfolio.py -- the performance review of
2026-12-12 on Total Asset's maths (code review/codex.md P1, gemini.md P0/P2):

- `daily_values` values only the lots held on a day (`_LotBook`: a lot's
  held quantity is worked out again on its buy and sell dates only), reads
  the day's USD/KRW once and parses the accrual periods' dates once;
- `xirr` bisects straight away when the flows change sign once along the
  dates (`_one_change_bracket`) instead of scanning 801 grid points;
- `lagging_tickers` checks a ticker once, `week_of` is cached and
  `chart_buys` builds its one series once.

Every number must stay the same float: the implementations before the
change are copied below (`_old_*`) and a randomized harness compares old and
new `build` results -- daily rows, weekly rows, summary (TWR, MWR), P/L
breakdown -- and `xirr` with `==`, not with a tolerance."""
import datetime as _dt
import math
import random
import unittest
from unittest.mock import patch

from portfolio import assets_calc as ac
from portfolio.assets_calc import (
    ACCRUED_KINDS, _EXTERNAL, _MWR_GRID, Series, _close, _cost, _held_qty, _hidden_roots, _npv, accrual_periods,
    accrued, build, daily_values, xirr,
)
from portfolio.cash_flow_calc import CMA_SIGN, STOCK_SIGN, replay
from portfolio.chart_buys import chart_buys


# --- the implementations before the change (HEAD ad6bdd6), kept for comparison ---

def _old_lagging_tickers(trades, prices, us_tickers, kr_sessions, us_sessions, day):
    out = set()
    for t in trades:
        ticker = t.get("ticker") or ""
        series = prices.get(ticker)
        if not series or not _held_qty(t, day):
            continue
        used = series.date_at(day)
        market = (us_sessions if ticker in us_tickers else kr_sessions).date_at(day)
        if used and market and used < market:
            out.add(ticker)
    return sorted(out)


def _old_week_of(date):
    d = _dt.date.fromisoformat(date)
    if d.weekday() >= 5:
        d += _dt.timedelta(days=7 - d.weekday())
    return tuple(d.isocalendar()[:2])


def _old_daily_values(flows, trades, prices, fx, days, us_tickers):
    replay_rows, _ = replay(flows)
    periods = accrual_periods(flows, days[-1]) if days else []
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
            if f["kind"] not in ACCRUED_KINDS:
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
        stocks, stock_cost, stale = 0.0, 0.0, 0
        for t in trades:
            qty = _held_qty(t, day)
            if not qty:
                continue
            close, ok = _close(t, day, prices, fx, us_tickers)
            stale += not ok
            stocks += qty * close
            stock_cost += _cost(t, qty)
        day_accrued = accrued(periods, day)
        day_paid = sum(amount for _after, until, amount in periods if day >= until)
        day_cash = cash + day_accrued
        securities = day_cash + stocks + cma
        rate = fx.at(day) if fx else None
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


def _old_xirr(cash_flows):
    by_day = {}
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
    values = [_npv(g, flows) for g in _MWR_GRID]
    exact = [i for i, v in enumerate(values) if v == 0]
    brackets = [i for i in range(len(values) - 1) if values[i] * values[i + 1] < 0]
    roots = len(exact) + len(brackets)
    if roots <= 1 and sum(a * b < 0 for (_, a), (_, b) in zip(flows, flows[1:])) > 1:
        roots += _hidden_roots(flows, values)
    if roots != 1:
        return None, span
    if exact:
        return _MWR_GRID[exact[0]], span
    lo, hi = _MWR_GRID[brackets[0]], _MWR_GRID[brackets[0] + 1]
    f_lo = _npv(lo, flows)
    for _ in range(100):
        mid = (lo + hi) / 2
        f_mid = _npv(mid, flows)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2, span


def _old_build(inputs, today):
    """`build` with every changed function swapped for its old copy."""
    with patch.object(ac, "daily_values", _old_daily_values), patch.object(ac, "xirr", _old_xirr), \
            patch.object(ac, "lagging_tickers", _old_lagging_tickers), patch.object(ac, "week_of", _old_week_of):
        return ac.build(inputs, today)


# --- exact comparison ---

def _same(a, b, path="") -> str | None:
    """None when `a` and `b` are the same down to every float's bits (NaN
    equals NaN, 0.0 is not -0.0); else where they differ."""
    if type(a) is not type(b):
        return f"{path}: type {type(a).__name__} != {type(b).__name__}"
    if isinstance(a, float):
        if math.isnan(a) and math.isnan(b):
            return None
        if a != b or math.copysign(1.0, a) != math.copysign(1.0, b):
            return f"{path}: {a!r} != {b!r}"
        return None
    if isinstance(a, dict):
        if list(a) != list(b):
            return f"{path}: keys {list(a)} != {list(b)}"
        for k in a:
            d = _same(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, (list, tuple)):
        if len(a) != len(b):
            return f"{path}: len {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = _same(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    return None if a == b else f"{path}: {a!r} != {b!r}"


# --- random ledgers ---

def _days(first: _dt.date, n: int) -> list[str]:
    return [(first + _dt.timedelta(days=i)).isoformat() for i in range(n)]


def _random_inputs(rng: random.Random) -> tuple[dict, str]:
    first = _dt.date(2024, 10, 1) + _dt.timedelta(days=rng.randrange(200))
    span = rng.randrange(20, 160)
    all_days = _days(first, span)
    weekdays = [d for d in all_days if _dt.date.fromisoformat(d).weekday() < 5]
    today = all_days[-1 - rng.randrange(3)]
    kospi = {} if rng.random() < 0.1 else {d: 2_500.0 + rng.uniform(-50, 50) for d in weekdays
                                           if rng.random() < 0.95}
    fx = {} if rng.random() < 0.15 else {d: 1_300.0 + rng.uniform(-30, 30) for d in weekdays
                                         if rng.random() < 0.85}
    tickers = [(f"K{i}", "KOSPI") for i in range(rng.randrange(1, 6))] + \
              [(f"U{i}", "NASDAQ") for i in range(rng.randrange(0, 4))]
    prices = {}
    for ticker, _market in tickers:
        if rng.random() < 0.12:
            continue                                            # no series: valued at the buy price
        base = rng.uniform(10, 300) if ticker.startswith("U") else rng.uniform(5_000, 200_000)
        stop = len(weekdays) - (rng.randrange(1, 10) if rng.random() < 0.2 else 0)   # a lagging series
        series = {}
        for d in weekdays[:max(stop, 1)]:
            if rng.random() < 0.93:
                base *= 1 + rng.uniform(-0.03, 0.03)
                series[d] = base
        if rng.random() < 0.05 and series:
            series[next(iter(series))] = float("nan")          # dropped by Series
        prices[ticker] = series
    flows, fid = [], 1

    def flow(day, kind, amount, **extra):
        nonlocal fid
        flows.append({"id": fid, "date": day, "kind": kind, "amount": amount, "source": "manual", **extra})
        fid += 1
    flow(all_days[0], "deposit", rng.choice([10_000_000.0, 50_000_000.0, 123_456_789.0]))
    for _ in range(rng.randrange(0, 25)):
        day = rng.choice(all_days)                              # weekends too
        kind = rng.choice(["deposit", "withdrawal", "to_cma", "from_cma", "cma_interest", "interest",
                           "interest", "dividend", "other"])
        amount = rng.choice([0.0, round(rng.uniform(1, 5_000_000), 2), float(rng.randrange(1, 300))])
        extra = {"name": rng.choice(["Name K0", "Name U0", "Unknown"])} if kind == "dividend" else {}
        flow(day, kind, amount, **extra)
        if rng.random() < 0.15:
            flow(day, rng.choice(["deposit", "withdrawal"]), amount)       # another the same day
    trades = []
    for k in range(rng.randrange(0, 40)):
        ticker, market = rng.choice(tickers)
        buy = rng.choice(all_days)
        if rng.random() < 0.03:
            buy = ""                                            # no buy date: never held
        px = rng.uniform(10, 300) * 1_300 if market != "KOSPI" else rng.uniform(5_000, 200_000)
        if rng.random() < 0.1 and ticker in prices and buy in prices[ticker]:
            px = prices[ticker][buy] * (1_300 if market != "KOSPI" else 1) * rng.choice([5.0, 2.0])  # a split
        qty = float(rng.randrange(1, 200))
        t = {"ticker": ticker, "company": "Name " + ticker, "market": market, "buy_date": buy,
             "buy_price": px, "qty": qty, "buy_amount": px * qty * 1.00015, "orig_key": f"k{k}",
             "sell_date": "", "sell_qty": 0.0, "sell_price": 0.0, "sell_amount": 0.0}
        r = rng.random()
        if r < 0.55 and buy:
            sell = rng.choice([d for d in all_days if d >= buy] + [buy])
            if rng.random() < 0.08:
                sell = (_dt.date.fromisoformat(today) + _dt.timedelta(days=5)).isoformat()   # after today
            if rng.random() < 0.05:
                sell = all_days[0]                              # before the buy
            sq = rng.choice([qty, qty, max(1.0, qty // 2), qty * 5.0, qty + 1.0])
            sp = px * rng.uniform(0.8, 1.2)
            t.update(sell_date=sell, sell_qty=sq, sell_price=sp, sell_amount=sp * sq * 0.998)
        if rng.random() < 0.03:
            t["qty"] = 0.0
        trades.append(t)
    splits = {f"k{k}": 5.0 for k in range(len(trades)) if rng.random() < 0.03}
    snapshots = {}
    if rng.random() < 0.3:
        snapshots = {"2025-W02": {"week": "2025-W02", "date": "2025-01-10", "total": 1.0, "principal": 1.0,
                                  "accrued": None}}
    return ({"flows": flows, "trades": trades, "prices": prices, "kospi": kospi, "fx": fx, "splits": splits,
             "snapshots": snapshots, "fx_source": "base"}, today)


class TestRandomizedEquivalence(unittest.TestCase):
    """Old and new `build` give the same result, float for float."""

    def test_build_is_unchanged_on_random_ledgers(self):
        rng = random.Random(20261212)
        checked = 0
        for case in range(400):
            inputs, today = _random_inputs(rng)
            new = build(inputs, today)
            old = _old_build(inputs, today)
            diff = _same(old, new, "build")
            self.assertIsNone(diff, f"case {case}: {diff}")
            checked += bool(new["daily"])
        self.assertGreater(checked, 300)

    def test_daily_values_with_days_out_of_order(self):
        rng = random.Random(7)
        for _ in range(40):
            inputs, today = _random_inputs(rng)
            prices = {t: Series(p) for t, p in inputs["prices"].items()}
            fx = Series(inputs["fx"])
            us = {t["ticker"] for t in inputs["trades"] if t["market"] != "KOSPI"}
            days = sorted({t["buy_date"] for t in inputs["trades"] if t["buy_date"]} | {today})
            # The stocks part does not depend on the order; cash and the ledger do,
            # so only the lot side is compared here.
            book = ac._LotBook(inputs["trades"], prices, us)
            for day in days + days[::-1]:
                rate = fx.at(day) if fx else None
                old = _old_daily_values([], inputs["trades"], prices, fx, [day], us)[0]
                self.assertEqual(book.value(day, rate), (old["stocks"], old["stock_cost"], old["stale"]))


def _xirr_cases(rng: random.Random):
    start = _dt.date(2025, 1, 1)
    for _ in range(600):
        n = rng.randrange(2, 30)
        days = sorted(rng.sample(range(rng.randrange(n, 900)), n))
        shape = rng.random()
        if shape < 0.5:                         # money in, then the value out: one change of sign
            cut = rng.randrange(1, n)
            amounts = [-rng.uniform(1, 1e7) for _ in range(cut)] + [rng.uniform(1, 3e7) for _ in range(n - cut)]
        elif shape < 0.6:                       # the investor's view reversed
            cut = rng.randrange(1, n)
            amounts = [rng.uniform(1, 1e7) for _ in range(cut)] + [-rng.uniform(1, 3e7) for _ in range(n - cut)]
        else:                                   # any signs, zero days included
            amounts = [rng.choice([-1, 1, 0]) * rng.uniform(1, 1e7) for _ in range(n)]
        flows = [((start + _dt.timedelta(days=d)).isoformat(), a) for d, a in zip(days, amounts)]
        if rng.random() < 0.2:
            flows.append(flows[rng.randrange(len(flows))])     # a second amount on a day
        yield flows


class TestXirrEquivalence(unittest.TestCase):

    def test_random_flows(self):
        rng = random.Random(4242)
        fast = 0
        for flows in _xirr_cases(rng):
            self.assertEqual(xirr(flows), _old_xirr(flows), flows)
            fast += 1
        self.assertEqual(fast, 600)

    def test_edge_cases(self):
        cases = [
            [("2025-01-01", -1.0), ("2026-01-01", 100.0)],                  # the last grid point is the root
            [("2025-01-01", -100.0), ("2026-01-01", 1.0)],                  # the first grid point
            [("2025-01-01", -1.0), ("2026-01-01", 1_000.0)],                # above the grid: none
            [("2025-01-01", -1_000.0), ("2026-01-01", 1.0)],                # below: none
            [("2025-01-01", -100.0), ("2025-06-01", 0.0), ("2026-01-01", 110.0)],   # a zero day
            [("2025-01-01", -100.0), ("2025-06-01", 230.0), ("2026-01-01", -132.0)],  # two changes
            [("2025-01-01", -100.0), ("2025-01-02", 100.0)],                # growth 1
            [("2025-01-01", -100.0), ("2025-01-01", 50.0), ("2026-01-01", 60.0)],    # same day netted
        ]
        for flows in cases:
            self.assertEqual(xirr(flows), _old_xirr(flows), flows)

    def test_one_change_of_sign_takes_few_npvs(self):
        # codex.md: 499 days of 100 in, 55,000 back on the last day -> 902 NPVs.
        first = _dt.date(2024, 1, 1)
        cf = [((first + _dt.timedelta(days=i)).isoformat(), -100.0) for i in range(499)]
        cf.append(((first + _dt.timedelta(days=499)).isoformat(), 55_000.0))
        calls = []
        real = ac._npv
        with patch.object(ac, "_npv", lambda g, f: calls.append(g) or real(g, f)):
            got = xirr(cf)
        self.assertEqual(got, (1.210696515148122, 499))
        self.assertEqual(got, _old_xirr(cf))
        self.assertLess(len(calls), 130)            # 100 of them the bisection itself


def _codex_ledger():
    """codex.md P1: 500 valuation days, 2,000 lots held five days each."""
    days = _days(_dt.date(2024, 1, 1), 500)
    trades = []
    for i in range(2_000):
        b = (i * 247) % 495
        trades.append({"ticker": f"T{i % 50}", "market": "KOSPI", "buy_date": days[b], "buy_price": 100.0,
                       "qty": 10.0, "buy_amount": 1_000.0, "sell_date": days[b + 5], "sell_qty": 10.0,
                       "sell_price": 101.0, "sell_amount": 1_010.0})
    prices = {f"T{k}": Series({d: 100.0 + k + j * 0.1 for j, d in enumerate(days)}) for k in range(50)}
    flows = [{"id": 1, "date": days[0], "kind": "deposit", "amount": 1e6, "source": "manual"}]
    return flows, trades, prices, days


class TestDailyValuesWork(unittest.TestCase):

    def test_closed_lots_are_not_checked_again(self):
        flows, trades, prices, days = _codex_ledger()
        calls = []
        real = ac._held_qty
        with patch.object(ac, "_held_qty", lambda t, d: calls.append(d) or real(t, d)):
            new = daily_values(flows, trades, prices, Series({}), days, set())
        self.assertLessEqual(len(calls), 2 * len(trades))      # once per buy and sell date, not 1,000,000
        self.assertIsNone(_same(_old_daily_values(flows, trades, prices, Series({}), days, set()), new))


class TestSmallerItems(unittest.TestCase):

    def test_week_of_is_cached_and_unchanged(self):
        for i in range(800):
            d = (_dt.date(2024, 12, 1) + _dt.timedelta(days=i)).isoformat()
            self.assertEqual(ac.week_of(d), _old_week_of(d))
        self.assertGreater(ac.week_of.cache_info().hits + ac.week_of.cache_info().currsize, 0)

    def test_lagging_tickers_unchanged(self):
        rng = random.Random(99)
        for _ in range(60):
            inputs, today = _random_inputs(rng)
            prices = {t: Series(p) for t, p in inputs["prices"].items()}
            us = {t["ticker"] for t in inputs["trades"] if t["market"] != "KOSPI"}
            kospi = Series(inputs["kospi"])
            us_sessions = Series({d: 1.0 for t in us if t in prices for d in prices[t].dates})
            for day in sorted({t["buy_date"] for t in inputs["trades"] if t["buy_date"]} | {today}):
                self.assertEqual(ac.lagging_tickers(inputs["trades"], prices, us, kospi, us_sessions, day),
                                 _old_lagging_tickers(inputs["trades"], prices, us, kospi, us_sessions, day))

    def test_chart_buys_builds_one_series(self):
        lots = [{"ticker": "AAA", "market": "KOSPI", "buy_date": f"2026-01-0{i}", "buy_price": 100.0, "qty": 1.0,
                 "orig_key": f"k{i}"} for i in range(1, 6)]
        built = []
        real = ac.Series.__init__

        def init(self, points):
            built.append(points)
            real(self, points)
        with patch.object(ac.Series, "__init__", init):
            out = chart_buys(lots, {"2026-01-01": 100.0})
        self.assertEqual(len(built), 2)             # the rates and the closes, not one a lot
        self.assertEqual(len(out), 5)


if __name__ == "__main__":
    unittest.main()
