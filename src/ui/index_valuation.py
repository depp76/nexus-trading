"""ui/index_valuation.py — tPER / fPER and tPBR / fPBR of the Trading Universe's
index rows, summed from the stock rows already in the table (PBR 2026-11-30,
PER 2026-12-10). Pure, no Qt.

No free source publishes an index PBR (KRX's index PER/PBR page needs a log-in,
Yahoo's ETF priceToBook divides by a NAV figure: SPY 1.7x), so an index's PBR
is its constituents' total market cap over their total book value -- KRX's own
formula -- over the Universe rows of its market: KOSPI's top 500, KOSDAQ's top
700, S&P500's 510 and, as an approximation of the Nasdaq Composite, the
NASDAQ 150. An index whose market is switched off (fewer than MIN_MEMBERS rows
with a value) shows no PBR; Nasdaq 100 and Dow Jones have no constituent list
here and never do.

Each stock row carries its book totals in KRW (`book_krw` / `fbook_krw`,
data.cache.pbr_fields, fixed at the full refresh) and its current PBR, so
sum(book x PBR) / sum(book) follows the 60 s price update as the stock PBRs do.
fPBR sums only the stocks with a consensus BPS (none of the US ones).

An index's PER is the same kind of ratio, total market cap over total earnings
(docs/ui.md 8.130): no source the app uses publishes one either. A row's shares
are its cap over the price the cap stands at (`cap_price`, KRX's for a KR row),
its earnings shares x EPS and its value shares x the shown price. Losses count
(user decision 2026-12-10): leaving them out makes KOSDAQ 15x instead of 41x.
Rows without an EPS (ETFs, no consensus for fPER) are left out of both sums.

A US company with several share classes (GOOGL / GOOG, FOXA / FOX, NWSA / NWS)
has a row per class, and Yahoo's marketCap on each is the whole company's, so
each row's book (cap / PBR) is the whole company's book too: summing both rows
would count the company twice. US rows are therefore counted once per company
(same name), the class with the largest market cap standing for it. KR rows
keep one entry per listing: Naver's cap is per class, so a preferred share's
cap / PBR is only its class's share of the book.
"""
from __future__ import annotations

import math

# Index row ticker -> the Universe market its PBR is summed over.
INDEX_MEMBERS = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ", "^GSPC": "S&P500", "^IXIC": "NASDAQ 150"}
# Markets that only approximate their index (the Nasdaq Composite has ~3,000 names).
APPROXIMATE = {"^IXIC"}
MIN_MEMBERS = 50

_FIELDS = (("trailing_pbr", "book_krw"), ("forward_pbr", "fbook_krw"))
_PER_FIELDS = ("eps_trailing", "eps_forward")


def _members(rows: list, market: str) -> list:
    return [r for r in rows if not r.get("is_index")
            and (r.get("market") == market or market in (r.get("also_in") or ()))]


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


def summed_pbr(members: list, pbr_key: str, book_key: str) -> tuple:
    """(sum of market caps / sum of book values rounded to 0.01, or None; members used)."""
    pairs = [(r[book_key], r[pbr_key]) for r in members if r.get(book_key) and r.get(pbr_key)]
    book = sum(b for b, _ in pairs)
    if len(pairs) < MIN_MEMBERS or book <= 0:
        return None, len(pairs)
    return round(sum(b * p for b, p in pairs) / book, 2), len(pairs)


def _positive(v) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(v) and v > 0


def summed_per(members: list, eps_key: str) -> tuple:
    """(sum of market values / sum of earnings rounded to 0.1; members used). None
    for too few members or when the market as a whole made no profit."""
    value = earnings = 0.0
    used = 0
    for r in members:
        eps, cap = r.get(eps_key), r.get("market_cap")
        price = r.get("usd_price") if r.get("currency") == "$" else r.get("price")
        base = r.get("cap_price") or price      # a row cached before 2026-12-10 has no cap_price
        if not (isinstance(eps, (int, float)) and math.isfinite(eps) and all(map(_positive, (cap, price, base)))):
            continue
        value += cap * price / base
        earnings += cap * eps / base
        used += 1
    if used < MIN_MEMBERS or earnings <= 0:
        return None, used
    return round(value / earnings, 1), used


def _basis(market: str, trailing, n: int, forward, fn: int, forward_rows: list, rows: list, same) -> dict:
    """What an index's pair of ratios is summed from: 0 rows for a missing one.
    The forward ratio covers fewer companies than the trailing one, so it comes
    with the trailing ratio of the same companies (`f_trailing`, from `same`) and
    their share of the members' market cap (`f_share`, 0-1); both None without it."""
    out = {"market": market, "n": n if trailing is not None else 0, "fn": 0, "f_trailing": None, "f_share": None}
    if forward is not None:
        total = sum(r["market_cap"] for r in rows if _positive(r.get("market_cap")))
        covered = sum(r["market_cap"] for r in forward_rows if _positive(r.get("market_cap")))
        out.update(fn=fn, f_trailing=same(forward_rows)[0], f_share=round(covered / total, 3) if total else None)
    return out


def apply_index_valuation(rows: list, members_by_market: dict | None = None) -> list:
    """Set `trailing_per` / `forward_per`, `trailing_pbr` / `forward_pbr` and what
    they are summed from, `per_basis` / `pbr_basis` ({"market", "n", "fn"}), on the
    index rows of `rows` in place; the positions of the rows that changed.
    `members_by_market`: the members of markets whose rows are not in `rows`
    (switched off, docs/ui.md 8.131); they stand in for the ones found there."""
    given = members_by_market or {}
    changed = []
    for i, row in enumerate(rows):
        market = INDEX_MEMBERS.get(row.get("ticker")) if row.get("is_index") else None
        if market is None:
            continue
        members = _one_per_company(given[market] if market in given else _members(rows, market))
        (tpbr, n), (fpbr, fn) = (summed_pbr(members, p, b) for p, b in _FIELDS)
        (tper, en), (fper, efn) = (summed_per(members, k) for k in _PER_FIELDS)
        new = {"trailing_per": tper, "forward_per": fper, "per_basis": _basis(market, tper, en, fper, efn,
                                   [r for r in members if r.get("eps_forward") is not None], members,
                                   lambda m: summed_per(m, "eps_trailing")),
               "trailing_pbr": tpbr, "forward_pbr": fpbr, "pbr_basis": _basis(market, tpbr, n, fpbr, fn,
                                   [r for r in members if r.get("fbook_krw") and r.get("forward_pbr")], members,
                                   lambda m: summed_pbr(m, "trailing_pbr", "book_krw"))}
        if any(row.get(k) != v for k, v in new.items()):
            row.update(new)
            changed.append(i)
    return changed
