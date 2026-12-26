"""services/index_valuation.py — tPER / fPER and tPBR / fPBR of the Trading Universe's
index rows, summed from the stock rows already in the table (PBR 2026-11-30,
PER 2026-12-10). Pure, no Qt.

No free source publishes an index PBR (KRX's index PER/PBR page needs a log-in,
Yahoo's ETF priceToBook divides by a NAV figure: SPY 1.7x), so an index's PBR
is its constituents' total market cap over their total book value -- KRX's own
formula -- over the Universe rows of its market: KOSPI's top 500, KOSDAQ's top
700 and, by the US rows' "indices", the constituents of the S&P 500 and the Nasdaq-100 (8.242). An index whose market is switched off (fewer than MIN_MEMBERS rows
with a value) shows no PBR; the Nasdaq Composite and Dow Jones have no constituent
list here and never do.

An index's PER is the same kind of ratio, total market cap over total earnings
(docs/ui.md 8.130): no source the app uses publishes one either.

A row's shares are its cap over the price the cap stands at (`cap_price`, KRX's
for a KR row), its value shares x the shown price, its book shares x BPS and its
earnings shares x EPS, so both follow the 60 s price update (8.132). fPBR sums
only the stocks with a consensus BPS (none of the US ones). Losses count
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

# Index row ticker -> the index its PBR is summed over: a KR market, or one of the US
# market's two indices, which its rows name in "indices" (docs/ui.md 8.242).
INDEX_MEMBERS = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ", "^GSPC": "S&P500", "^NDX": "NASDAQ 100"}
INDEX_MARKET = {"KOSPI": "KOSPI", "KOSDAQ": "KOSDAQ", "S&P500": "US", "NASDAQ 100": "US"}   # index -> Universe market
MEMBER_MARKETS = tuple(dict.fromkeys(INDEX_MARKET.values()))
MIN_MEMBERS = 50
_RATIO_FIELDS = ("trailing_per", "forward_per", "per_basis", "trailing_pbr", "forward_pbr", "pbr_basis")


def _members(rows: list, index: str) -> list:
    return [r for r in rows if not r.get("is_index")
            and (r.get("market") == index or index in (r.get("indices") or ()))]


def has_members(rows: list, market: str) -> bool:
    """Do `rows` hold enough members of each index of the Universe market `market`?"""
    return all(len(_members(rows, index)) >= MIN_MEMBERS for index, m in INDEX_MARKET.items() if m == market)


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


def apply_index_valuation(rows: list, members_by_market: dict | None = None) -> list:
    """Set `trailing_per` / `forward_per`, `trailing_pbr` / `forward_pbr` and what
    they are summed from, `per_basis` / `pbr_basis` ({"market", "n", "fn"}), on the
    index rows of `rows` in place; the positions of the rows that changed.
    `members_by_market`: the members of markets whose rows are not in `rows`
    (switched off, docs/ui.md 8.131); they stand in for the ones found there."""
    given = members_by_market or {}
    changed = []
    for i, row in enumerate(rows):
        index = INDEX_MEMBERS.get(row.get("ticker")) if row.get("is_index") else None
        if index is None:
            # A saved Nasdaq Composite row still has the ratios it got from the
            # 150 largest names until 2026-12-10 (docs/ui.md 8.133).
            if row.get("is_index") and (row.get("per_basis") or row.get("pbr_basis")):
                row.update(dict.fromkeys(_RATIO_FIELDS))
                changed.append(i)
            continue
        members = _one_per_company(_members(given.get(INDEX_MARKET[index], rows), index))
        tper, fper, per_basis = _pair(index, members, "eps_trailing", "eps_forward", 1)
        tpbr, fpbr, pbr_basis = _pair(index, members, "bps_trailing", "bps_forward", 2)
        new = {"trailing_per": tper, "forward_per": fper, "per_basis": per_basis,
               "trailing_pbr": tpbr, "forward_pbr": fpbr, "pbr_basis": pbr_basis}
        if any(row.get(k) != v for k, v in new.items()):
            row.update(new)
            changed.append(i)
    return changed
