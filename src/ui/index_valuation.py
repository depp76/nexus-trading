"""ui/index_valuation.py — tPBR / fPBR of the Trading Universe's index rows,
summed from the stock rows already in the table (2026-11-30). Pure, no Qt.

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

A US company with several share classes (GOOGL / GOOG, FOXA / FOX, NWSA / NWS)
has a row per class, and Yahoo's marketCap on each is the whole company's, so
each row's book (cap / PBR) is the whole company's book too: summing both rows
would count the company twice. US rows are therefore counted once per company
(same name), the class with the largest market cap standing for it. KR rows
keep one entry per listing: Naver's cap is per class, so a preferred share's
cap / PBR is only its class's share of the book.
"""
from __future__ import annotations

# Index row ticker -> the Universe market its PBR is summed over.
INDEX_MEMBERS = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ", "^GSPC": "S&P500", "^IXIC": "NASDAQ 150"}
# Markets that only approximate their index (the Nasdaq Composite has ~3,000 names).
APPROXIMATE = {"^IXIC"}
MIN_MEMBERS = 50

_FIELDS = (("trailing_pbr", "book_krw"), ("forward_pbr", "fbook_krw"))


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


def apply_index_pbr(rows: list) -> list:
    """Set `trailing_pbr` / `forward_pbr` and `pbr_basis` ({"market", "n", "fn"})
    on the index rows of `rows` in place; the positions of the rows that changed."""
    changed = []
    for i, row in enumerate(rows):
        market = INDEX_MEMBERS.get(row.get("ticker")) if row.get("is_index") else None
        if market is None:
            continue
        members = _one_per_company(_members(rows, market))
        (tpbr, n), (fpbr, fn) = (summed_pbr(members, p, b) for p, b in _FIELDS)
        basis = {"market": market, "n": n if tpbr is not None else 0, "fn": fn if fpbr is not None else 0}
        new = {"trailing_pbr": tpbr, "forward_pbr": fpbr, "pbr_basis": basis}
        if any(row.get(k) != v for k, v in new.items()):
            row.update(new)
            changed.append(i)
    return changed
