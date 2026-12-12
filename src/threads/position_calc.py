"""threads/position_calc.py — the pure parts of PositionPriceFetchThread (no Qt,
no network): matching a position's code or name to a listing row, the Yahoo symbols
of the names no listing matched, and one position's price / P/L row.

Moved out of the thread class on 2026-12-03 (code review gemini.md #1) so they
are tested without a thread; the code is unchanged.
"""
from __future__ import annotations

import re

from data_fetcher import is_us_market


def match_listing(name: str, df_krx, df_etf):
    """KRX then ETF listing row for `name` ({"code", "market"}), exact NameNorm first; None if absent."""
    search_term = re.sub(r'[\s_]+', '', name.upper())

    row = df_krx[df_krx['NameNorm'] == search_term]
    if row.empty:
        row = df_krx[df_krx['NameNorm'].str.contains(search_term, regex=False, na=False)]

    if row.empty:
        row = df_etf[df_etf['NameNorm'] == search_term]
    if row.empty:
        row = df_etf[df_etf['NameNorm'].str.contains(search_term, regex=False, na=False)]

    if row.empty:
        return None
    code_col = 'Symbol' if 'Symbol' in row.columns else 'Code'
    code = str(row.iloc[0][code_col])
    if code.isdigit():
        code = code.zfill(6)
    market = row.iloc[0].get('Market', 'KRX') if 'Market' in row.columns else 'ETF'
    if "KOSDAQ GLOBAL" in market:
        market = "KOSDAQ"
    return {"code": code, "market": market}


def match_code(code: str, df_krx, df_etf) -> dict:
    """{"code", "market"} for a KR `code` whose trade has no market: the
    market of its KRX listing row ("ETF" for an ETF listing row, "" when
    neither listing has it). Matched by the code only -- a name match
    (match_listing) could pick another stock whose name contains this one's
    and write its ticker into the trade (code review 2026-12-12 P2)."""
    market = ""
    if 'Code' in df_krx.columns:
        row = df_krx[df_krx['Code'].astype(str) == code]
        if not row.empty:
            market = str(row.iloc[0].get('Market', '') or '') if 'Market' in row.columns else ''
            if "KOSDAQ" in market.upper():
                market = "KOSDAQ"
            return {"code": code, "market": market}
    if 'Symbol' in df_etf.columns and not df_etf[df_etf['Symbol'].astype(str) == code].empty:
        market = "ETF"
    return {"code": code, "market": market}


def us_quote_targets(names: list, tickers: list, name_to_info: dict) -> tuple[list, list]:
    """Names left unresolved by the listing step (once each) and the Yahoo symbols to quote them by."""
    us_names = []
    yq_safe = []
    seen_us: set = set()
    for i, name in enumerate(names):
        if not name:
            continue
        if name not in name_to_info and name not in seen_us:
            seen_us.add(name)
            us_names.append(name)
            t = tickers[i]
            yq_safe.append(t.upper() if t else name.upper())
    return us_names, yq_safe


def empty_row(i: int) -> dict:
    """The result row for a position without a name."""
    return {
        "index":       i,
        "ticker":      "",
        "market":      "",
        "name":        "",
        "curr_price":  0.0,
        "curr_pl":     0.0,
        "curr_pl_pct": 0.0,
        "wk1":         0.0,
        "wk2":         0.0,
        "mth1":        0.0,
    }


def position_row(i: int, name: str, info: dict | None, price_map: dict, us_price_map: dict,
                 us_price_map_usd: dict, is_open: bool, qty, buy_amt) -> tuple[dict, float]:
    """One named position's result row with zero 1w/2w/1m changes (the thread
    fills them in), and the price its changes are measured from: USD for a US
    position -- the history it is compared with is in USD -- KRW otherwise."""
    if info:
        code = info["code"]
        market = info["market"]
        resolved_name = info.get("name")
    else:
        code = ""
        market = ""
        resolved_name = None

    curr_price = 0.0
    curr_pl = 0.0
    curr_pl_pct = 0.0

    is_us = is_us_market(market)

    # ---Current price (KRW for display) ---
    if info and not is_us:
        curr_price = price_map.get(code, 0.0)
    elif info and is_us:
        curr_price = us_price_map.get(name, 0.0)

    # ---Raw USD price for historical comparison ---
    # fetch_historical_changes uses the ticker's historical Close (USD)
    # so we must pass the USD price, not the KRW-converted one.
    if is_us:
        curr_price_for_hist = us_price_map_usd.get(name, 0.0)
    else:
        curr_price_for_hist = curr_price

    # ---P/L (open positions only) ---
    if is_open:
        if curr_price > 0 and qty > 0:
            eval_val = curr_price * qty
            curr_pl = eval_val - buy_amt
            curr_pl_pct = (curr_pl / buy_amt * 100) if buy_amt else 0.0

    return {
        "index":       i,
        "ticker":      code,
        "market":      market,
        "name":        resolved_name,
        "curr_price":  curr_price,
        "curr_pl":     curr_pl,
        "curr_pl_pct": curr_pl_pct,
        "wk1":         0.0,
        "wk2":         0.0,
        "mth1":        0.0,
    }, curr_price_for_hist
