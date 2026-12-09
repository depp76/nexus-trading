"""portfolio/split_calc.py — stock splits between the trade records and the prices
(pure, no Qt; docs/ui.md 8.57, 8.58).

The trades keep the shares and prices of their day (the records are read-only,
8.54), while the daily closes are adjusted for later splits (Naver 수정주가,
yfinance) and the live quotes are post-split prices. A lot bought before a
split is therefore put into the current shares before it is valued:
qty x factor, buy price / factor; the amounts (fees and taxes inside) never
change.

Where a lot's factor comes from, the first that has one:

1. KIS (`kis_split_corrections`): the account's holdings are the real share
   count. When one split explains the KIS count of an open domestic ticker
   (the lots bought up to some day times one step, exactly) and KIS's average
   buy price moved with it -- so a missing trade is not taken for a split --
   those per-lot factors are saved (trade_db `trade_splits`, source "kis").
   A count that several splits would explain (lots bought before and after
   one) waits for the price test of its lots; once the factors in use make
   the KIS count they are saved too, so they no longer depend on that test
   (docs/ui.md 8.60).
2. The prices (`split_factor`): the fill price over that day's close, snapped
   to the nearest split step.

Both tabs use the same rule: Trading History for its open lots
(TradingHistoryTab, PositionPriceFetchThread), Total Assets for every lot
(portfolio.assets_calc.split_adjusted).
"""
from __future__ import annotations

from data_fetcher import is_kr_code, is_us_market

# Split / bonus-issue ratios looked for (and their inverses, reverse splits).
SPLIT_STEPS = (1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 20.0, 25.0, 50.0, 100.0)
_SPLIT_NONE = 1.4      # a fill within x1.4 of that day's close is the same share
_SPLIT_TOL = 0.12      # how far a price ratio may sit from a step and still be it
_EPS = 1e-6
_AVG_TOL = 0.05        # recorded average buy price vs KIS's x factor


def _candidates() -> list[float]:
    return [f for step in SPLIT_STEPS for f in (step, 1 / step)]


def split_factor(fill_price: float, close: float | None) -> float:
    """Shares of the adjusted price series per recorded share: the step
    (SPLIT_STEPS or its inverse) nearest to fill / close when that ratio is
    past _SPLIT_NONE, else 1. 1 also when there is no close or no step fits."""
    if not fill_price or not close or close <= 0 or fill_price <= 0:
        return 1.0
    r = fill_price / close
    if 1 / _SPLIT_NONE <= r <= _SPLIT_NONE:
        return 1.0
    # The nearest step, not the first within the tolerance: x5.58 sits within
    # _SPLIT_TOL of both 5 and 6, and 6 is the nearer (code review 2026-12-09).
    dist, best = min((abs(r / f - 1), f) for f in _candidates())
    return best if dist <= _SPLIT_TOL else 1.0


def kis_factor(recorded_qty: float, kis_qty: float) -> float | None:
    """The factor (1 or a split step) that turns `recorded_qty` into exactly
    `kis_qty`, or None when none does. Share counts are whole, so this is an
    exact test, not a nearest match."""
    if recorded_qty <= 0 or kis_qty <= 0:
        return None
    for f in (1.0, *_candidates()):
        if abs(recorded_qty * f - kis_qty) <= _EPS * max(1.0, kis_qty):
            return f
    return None


def set_split(rec: dict, factor: float) -> None:
    """Put an open record in current shares (in place): qty x factor and buy
    price / factor from its recorded values, which it keeps in
    `recorded_qty` / `recorded_price`; `split` holds the factor. A factor of
    1 restores the recorded values."""
    if "recorded_qty" not in rec:
        rec["recorded_qty"] = float(rec.get("qty") or 0.0)
        rec["recorded_price"] = float(rec.get("buy_price") or 0.0)
    rec["qty"] = rec["recorded_qty"] * factor
    rec["buy_price"] = rec["recorded_price"] / factor if factor else rec["recorded_price"]
    rec["split"] = factor


def recorded(rec: dict) -> dict:
    """A copy of `rec` as the trades table holds it: the recorded shares and
    price, without the split keys (for a write that must not change them)."""
    out = {k: v for k, v in rec.items() if k not in ("split", "recorded_qty", "recorded_price")}
    if "recorded_qty" in rec:
        out["qty"], out["buy_price"] = rec["recorded_qty"], rec["recorded_price"]
    return out


def _domestic(lot: dict) -> bool:
    return is_kr_code(lot.get("ticker", "")) and not is_us_market(lot.get("market", ""))


def _recorded_qty(lot: dict) -> float:
    return float(lot.get("recorded_qty", lot.get("qty")) or 0.0)


def _recorded_price(lot: dict) -> float:
    return float(lot.get("recorded_price", lot.get("buy_price")) or 0.0)


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= _EPS * max(1.0, abs(b))


def split_explanations(qtys: list[float], buy_dates: list[str], want: float) -> list[list[float]]:
    """Every way one split explains a share count: per-lot factors for lots
    given oldest first (recorded shares `qtys`, their `buy_dates`) that make
    exactly `want` shares, when the lots bought up to some day all took one
    step (SPLIT_STEPS or an inverse) and the later ones none. Lots of one day
    are never told apart. All of them taking the step is the last entry when
    it fits; a count the records already make gives nothing (no split).

    Two answers for one count are why the KIS balance alone cannot settle a
    ticker bought on both sides of a split: 10 shares before a 2-for-1 and 10
    after it make 30, and so would 20 shares that all took a 3-for-2."""
    out = []
    total = sum(qtys)
    if want <= 0 or total <= 0 or _same(total, want):
        return out
    for k in range(1, len(qtys) + 1):
        if k < len(qtys) and buy_dates[k] == buy_dates[k - 1]:
            continue
        before = sum(qtys[:k])
        after = total - before
        if before <= 0:
            continue
        for f in _candidates():
            if _same(before * f + after, want):
                out.append([f] * k + [1.0] * (len(qtys) - k))
                break
    return out


def _settle(lots: list[dict], want: float, evidence: dict) -> list[float] | None:
    """The per-lot factors (lots oldest first) the KIS count `want` settles,
    or None when it settles nothing -- see kis_split_corrections."""
    qtys = [_recorded_qty(lot) for lot in lots]
    applied = [float(lot.get("split", 1.0)) for lot in lots]
    if _same(sum(float(lot.get("qty") or 0.0) for lot in lots), want):
        # The factors in use already make the KIS count: keep them for good,
        # when there is one to keep.
        return applied if any(f != 1.0 for f in applied) else None
    if _same(sum(qtys), want):
        return [1.0] * len(lots)            # KIS holds the recorded shares: there was no split
    found = split_explanations(qtys, [lot.get("buy_date") or "" for lot in lots], want)
    if len(found) > 1:
        # More than one split fits the count: only the lots' own factors
        # (the price test's, or what KIS settled before) can tell which.
        known = [evidence.get(lot.get("orig_key")) for lot in lots]
        found = [e for e in found if all(p is None or _same(f, p) for f, p in zip(e, known))]
    return found[0] if len(found) == 1 else None


def kis_split_corrections(open_lots: list[dict], holdings: list[dict] | None, holdings_complete: bool = True,
                          skip: set | frozenset = frozenset(),
                          evidence: dict[str, float] | None = None) -> dict[str, float]:
    """orig_key -> factor for the open domestic lots whose split factor the
    KIS balance settles (docs/ui.md 8.58, 8.60). The balance is one share
    count and one average price per ticker, so it confirms factors lot by lot
    and never spreads a made-up ratio over lots that differ. Per ticker, with
    `evidence` (orig_key -> the factor the price test found for that lot, or
    the one KIS settled earlier; a lot not in it has none yet):

    * its lots, in the shares they are shown in (qty), already make the KIS
      count: their factors are returned as they are when one of them is not
      1, so the caller saves them and they no longer hang on the price test;
    * the recorded shares make the KIS count: every lot gets 1 (KIS says
      there was no split, whatever the price test said);
    * else the count is explained by one split (`split_explanations`). A
      single explanation is taken, against the price test too: the count is
      the broker's. Several explanations -- lots bought on different days,
      some maybe after the split -- are narrowed by `evidence`; the ticker is
      left alone unless exactly one remains. So a KIS reply that comes before
      the price test has answered (app start) waits for it instead of
      guessing.

    In every case the recorded cost over the KIS count must be KIS's average
    buy price (within _AVG_TOL): the broker divides its average by the split,
    while a missing or extra trade changes the count and leaves the average
    (recorded 5, KIS 10 after a missing buy is not 2-for-1). Only lots with
    an orig_key are returned. Tickers in `skip` (fills in this query not
    imported yet: the balance is already past them) and, when the balance
    paging was cut off, tickers KIS did not list are left alone."""
    if holdings is None:
        return {}
    evidence = evidence or {}
    kis_qty = {h["ticker"]: float(h.get("qty") or 0.0) for h in holdings}
    kis_avg = {h["ticker"]: float(h.get("avg_price") or 0.0) for h in holdings}
    by_ticker: dict[str, list[dict]] = {}
    for lot in open_lots:
        if not lot.get("sell_date") and _domestic(lot):
            by_ticker.setdefault(lot["ticker"], []).append(lot)
    out: dict[str, float] = {}
    for ticker, lots in by_ticker.items():
        if ticker in skip or (ticker not in kis_qty and not holdings_complete):
            continue
        want, avg = kis_qty.get(ticker, 0.0), kis_avg.get(ticker, 0.0)
        cost = sum(_recorded_qty(lot) * _recorded_price(lot) for lot in lots)
        if want <= 0 or not avg or abs(cost / want / avg - 1) > _AVG_TOL:
            continue
        lots = sorted(lots, key=lambda lot: lot.get("buy_date") or "")      # stable: table order within a day
        factors = _settle(lots, want, evidence)
        if factors is None:
            continue
        out.update({lot["orig_key"]: f for lot, f in zip(lots, factors) if lot.get("orig_key")})
    return out
