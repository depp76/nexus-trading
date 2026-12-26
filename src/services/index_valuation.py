"""services/index_valuation.py — tPER / fPER and tPBR / fPBR of the Trading Universe's
index rows. Pure, no Qt. One source a country (user decision 2026-12-26, docs/ui.md 8.245):
Naver for Korea, Yahoo for the US.

The US (us_valuation): tPER / tPBR are those of the stocks an ETF on the index holds
(US_ETFS), fPER is summed from the constituents' next-year consensus -- the Dow, a price
average, as its 30 prices over their EPS. The Nasdaq Composite has no fPER (no constituents
here, none on the ETF) and no US index an fPBR (nobody publishes a consensus BPS).

Korea (below), PBR since 2026-11-30, PER since 2026-12-10: no free source publishes an index PBR
(KRX's index PER/PBR page needs a log-in), so an index's PBR is its constituents' total
market cap over their total book value -- KRX's own formula -- over the Universe rows of its
market: KOSPI's top 500, KOSDAQ's top 700. Fewer than MIN_MEMBERS rows with a value: none.

An index's PER is the same kind of ratio, total market cap over total earnings
(docs/ui.md 8.130): no source the app uses publishes one either.

A row's shares are its cap over the price the cap stands at (`cap_price`, KRX's
for a KR row), its value shares x the shown price, its book shares x BPS and its
earnings shares x EPS, so both follow the 60 s price update (8.132). fPBR sums
only the stocks with a consensus BPS. Losses count
(user decision 2026-12-10): leaving them out makes KOSDAQ 15x instead of 41x.
Rows without an EPS (ETFs, no consensus for fPER) are left out of both sums.

A US company with several share classes (GOOGL / GOOG, FOXA / FOX, NWSA / NWS)
has a row per class, and Yahoo's marketCap on each is the whole company's, so
each row's book and earnings are the whole company's too: summing both rows
would count the company twice. US rows are therefore counted once per company
(same name), the class with the largest market cap standing for it. KR rows
keep one entry per listing: Naver's cap is per class, so a preferred share's
shares x BPS is only its class's share of the book.
"""
from __future__ import annotations

import math

# Index row ticker -> the KR market its ratios are summed over.
INDEX_MEMBERS = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ"}
# US index row ticker -> (the ETF its tPER / tPBR come from, the index its fPER is summed over:
# a name in the constituents' "indices", None for none).
US_INDEX_SOURCES = {"^GSPC": ("SPY", "S&P500"), "^IXIC": ("ONEQ", None), "^NDX": ("QQQ", "NASDAQ 100"),
                    "^DJI": ("DIA", "Dow Jones")}
US_ETFS = tuple(etf for etf, _index in US_INDEX_SOURCES.values())
DOW_MEMBERS = 30
US = "US"
MEMBER_MARKETS = (*INDEX_MEMBERS.values(), US)       # what the index rows are valued from, by market
MIN_MEMBERS = 50
_RATIO_FIELDS = ("trailing_per", "forward_per", "per_basis", "trailing_pbr", "forward_pbr", "pbr_basis")


def _members(rows: list, market: str) -> list:
    return [r for r in rows if not r.get("is_index") and r.get("market") == market]


def has_members(rows: list, market: str) -> bool:
    """Do `rows` hold enough members of the KR market `market`?"""
    return len(_members(rows, market)) >= MIN_MEMBERS


def _company_key(row: dict):
    """One key per company: the name for a US row (one row per share class,
    each carrying the company's cap), else the listing itself."""
    if row.get("currency") == "$" and row.get("name"):
        return ("us", row["name"])
    return ("row", id(row))


def _one_per_company(members: list) -> list:
    """`members` with each multi-class US company reduced to its largest-cap row."""
    best = {}
    for r in members:
        key = _company_key(r)
        kept = best.get(key)
        if kept is None or (r.get("market_cap") or 0) > (kept.get("market_cap") or 0):
            best[key] = r
    return list(best.values())


def _number(v) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(v)


def _positive(v) -> bool:
    return _number(v) and v > 0


def _shares_and_price(row: dict):
    """(shares, shown price) of a row, or None: its cap over the price the cap
    stands at. A row cached before 2026-12-10 has no `cap_price`."""
    cap, price = row.get("market_cap"), row.get("usd_price") if row.get("currency") == "$" else row.get("price")
    base = row.get("cap_price") or price
    return (cap / base, price) if all(map(_positive, (cap, price, base))) else None


def _usable(members: list, key: str) -> list:
    """The members a ratio over the per-share figure `key` is summed from."""
    return [r for r in members if _number(r.get(key)) and r[key] != 0 and _shares_and_price(r)]


def summed_ratio(members: list, key: str, digits: int) -> tuple:
    """(sum of market values / sum of shares x `key`, an EPS or a BPS; members
    used). Only the result is rounded: a row's own PBR is rounded to 0.01, which
    cost a 0.004x company its place in the sum (docs/ui.md 8.132). None for too
    few members or when the figures of the market as a whole are not positive."""
    used = _usable(members, key)
    value = total = 0.0
    for r in used:
        shares, price = _shares_and_price(r)
        value += shares * price
        total += shares * r[key]
    if len(used) < MIN_MEMBERS or total <= 0:
        return None, len(used)
    return round(value / total, digits), len(used)


def _pair(market: str, members: list, trailing_key: str, forward_key: str, digits: int) -> tuple:
    """(trailing ratio, forward ratio, what they are summed from: 0 rows for a
    missing one). The forward ratio covers fewer companies than the trailing
    one, so it comes with the trailing ratio of exactly those companies
    (`f_trailing`, None when one of them has no trailing figure -- the two would
    be of different companies) and their share of the cap (`f_share`, 0-1)."""
    (trailing, n), (forward, fn) = (summed_ratio(members, k, digits) for k in (trailing_key, forward_key))
    basis = {"market": market, "n": n if trailing is not None else 0, "fn": 0, "f_trailing": None, "f_share": None}
    if forward is not None:
        covered = _usable(members, forward_key)
        same, same_n = summed_ratio(covered, trailing_key, digits)
        total = sum(r["market_cap"] for r in members if _positive(r.get("market_cap")))
        basis.update(fn=fn, f_trailing=same if same_n == fn else None,
                     f_share=round(sum(r["market_cap"] for r in covered) / total, 3))
    return trailing, forward, basis


def _dow_forward(members: list) -> tuple:
    """(fPER, members used) of the price average: the 30 prices over their EPS (its divisor
    cancels out). None unless every constituent has both."""
    used = [r for r in members if _positive(r.get("usd_price")) and _number(r.get("eps_forward"))]
    earned = sum(r["eps_forward"] for r in used)
    if len(used) != DOW_MEMBERS or earned <= 0:
        return None, len(used)
    return round(sum(r["usd_price"] for r in used) / earned, 1), len(used)


def us_valuation(etf_ratios: dict, members: list, day: str) -> dict:
    """{index row ticker: its ratio fields} of the US indices from the ETFs' (PER, PBR) and the
    constituents (data's fetch_us_index_members). `day` ("YYYY-MM-DD") is when they were asked.
    Only what came: an index without its ETF has no trailing fields here, one without a sum no
    forward ones, so the caller can keep the last ones (merge_us_valuation)."""
    out: dict = {}
    for ticker, (etf, index) in US_INDEX_SOURCES.items():
        new: dict = {}
        if etf in etf_ratios:
            per, pbr = etf_ratios[etf]
            new.update(trailing_per=round(per, 1), trailing_pbr=round(pbr, 2), etf=etf, etf_day=day)
        held = _one_per_company([r for r in members if index in (r.get("indices") or ())]) if index else []
        fper, n = _dow_forward(held) if index == "Dow Jones" else summed_ratio(held, "eps_forward", 1)
        if fper is not None:
            new.update(forward_per=fper, fn=n, f_day=day)
        out[ticker] = new
    return out


def us_valuation_complete(valuation: dict) -> bool:
    """Did every US index get what it can have?"""
    return all("trailing_per" in (got := valuation.get(ticker) or {}) and (index is None or "forward_per" in got)
               for ticker, (_etf, index) in US_INDEX_SOURCES.items())


def merge_us_valuation(old: dict, new: dict) -> dict:
    """`new` over the last one: what did not come this time keeps its value and its day."""
    return {ticker: {**(old.get(ticker) or {}), **(new.get(ticker) or {})} for ticker in US_INDEX_SOURCES}


def _us_fields(got: dict) -> dict:
    """An index row's ratio fields from its us_valuation entry; the bases name the source."""
    return {"trailing_per": got.get("trailing_per"), "forward_per": got.get("forward_per"),
            "trailing_pbr": got.get("trailing_pbr"), "forward_pbr": None,
            "per_basis": {"source": "yahoo", "etf": got.get("etf"), "etf_day": got.get("etf_day"),
                          "fn": got.get("fn", 0), "f_day": got.get("f_day")},
            "pbr_basis": {"source": "yahoo", "etf": got.get("etf"), "etf_day": got.get("etf_day")}}


def apply_index_valuation(rows: list, members_by_market: dict | None = None) -> list:
    """Set `trailing_per` / `forward_per`, `trailing_pbr` / `forward_pbr` and what
    they stand on, `per_basis` / `pbr_basis`, on the index rows of `rows` in place;
    the positions of the rows that changed. `members_by_market`: the members of KR
    markets whose rows are not in `rows` (switched off, docs/ui.md 8.131), which stand
    in for the ones found there, and under "US" the us_valuation of the US indices."""
    given = members_by_market or {}
    us = given.get(US) or {}
    changed = []
    for i, row in enumerate(rows):
        if not row.get("is_index"):
            continue
        ticker = row.get("ticker")
        market = INDEX_MEMBERS.get(ticker)
        if market is not None:
            members = _members(given.get(market, rows), market)
            tper, fper, per_basis = _pair(market, members, "eps_trailing", "eps_forward", 1)
            tpbr, fpbr, pbr_basis = _pair(market, members, "bps_trailing", "bps_forward", 2)
            new = {"trailing_per": tper, "forward_per": fper, "per_basis": per_basis,
                   "trailing_pbr": tpbr, "forward_pbr": fpbr, "pbr_basis": pbr_basis}
        elif us.get(ticker):
            new = _us_fields(us[ticker])
        else:
            new = dict.fromkeys(_RATIO_FIELDS)      # none, and none left from an earlier rule
        if any(row.get(k) != v for k, v in new.items()):
            row.update(new)
            changed.append(i)
    return changed
