"""portfolio/history_calc.py — Pure P/L maths for the Trading History screen (no Qt);
services/history.py HistoryBook calls it. Split out of the desktop's
TradingHistoryTab on 2026-09-17 (the desktop was deleted on 2026-12-18).
"""
import datetime as _dt
import logging


logger = logging.getLogger(__name__)


def compute_pl_fields(rec: dict):
    """Recalculate pl, pl_pct, days_held and curr_days in-place."""
    s_amt = rec.get("sell_amount", 0.0)
    b_amt = rec.get("buy_amount", 0.0)
    s_qty = rec.get("sell_qty", 0.0)
    b_qty = rec.get("qty", 0.0)

    if s_qty > 0 and b_qty > 0 and s_qty < b_qty:
        prorated_b_amt = b_amt * (s_qty / b_qty)
        rec["pl"]     = s_amt - prorated_b_amt if (s_amt > 0 and prorated_b_amt > 0) else 0.0
        rec["pl_pct"] = (rec["pl"] / prorated_b_amt * 100) if prorated_b_amt > 0 else 0.0
    else:
        rec["pl"]     = s_amt - b_amt if (s_amt > 0 and b_amt > 0) else 0.0
        rec["pl_pct"] = (rec["pl"] / b_amt * 100) if b_amt > 0 else 0.0
    try:
        bd = _dt.datetime.strptime(rec.get("buy_date", ""), "%Y-%m-%d").date()
        sd_str = rec.get("sell_date", "")
        if sd_str:
            sd = _dt.datetime.strptime(sd_str, "%Y-%m-%d").date()
            rec["days_held"] = (sd - bd).days
            rec["curr_days"] = 0
        else:
            rec["days_held"] = 0
            rec["curr_days"] = (_dt.date.today() - bd).days
    except (ValueError, TypeError):
        logger.debug(
            "Days-held calculation failed for company=%s buy_date=%s",
            rec.get("company"), rec.get("buy_date"), exc_info=True,
        )


def _parse_ymd(s, cache: dict):
    """Parse a 'YYYY-MM-DD...' string (memoised); None for blank or malformed."""
    if not s:
        return None
    if s not in cache:
        try:
            cache[s] = _dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            cache[s] = None
    return cache[s]


def _pct(num, den):
    return (num / den * 100) if den else 0.0


def _stamp_curr_days(records: list, today) -> None:
    """`curr_days`: days since the sell date, else days since the buy date
    (left alone when neither parses)."""
    date_cache: dict = {}
    for r in records:
        sell_dt = _parse_ymd(r.get("sell_date", ""), date_cache)
        if sell_dt:
            r["curr_days"] = (today - sell_dt).days
        else:
            buy_dt = _parse_ymd(r.get("buy_date", ""), date_cache)
            if buy_dt:
                r["curr_days"] = (today - buy_dt).days


def opportunity_pct(curr_price: float, sell_price: float, sell_split: float = 1.0) -> float:
    """A sold lot's "since the sale" %: the current price against the sell
    price in today's shares, sell_price / `sell_split` (the lot's split
    factor on its sell day, portfolio.split_calc.split_factor). The records
    keep the price of their day while a quote is per current share, so a lot
    sold at 320,000 before a 5-for-1 split read -80% at 64,000 (code review
    2026-12-12, docs/ui.md 8.143). 0 without a sell price."""
    base = sell_price / (sell_split or 1.0) if sell_price else 0.0
    return (curr_price - base) / base * 100 if base > 0 else 0.0


def _mark_open_positions(open_data: list) -> tuple[float, float, float, float]:
    """Set `curr_pl` / `curr_pl_pct` on every open record and return the
    (kr_cost, kr_eval, us_cost, us_eval) totals; a record without a quote is
    carried at cost."""
    from data_fetcher import is_us_market

    kr_cost = kr_eval = us_cost = us_eval = 0.0
    for r in open_data:
        buy_amt = r.get("buy_amount", 0.0)
        qty = r.get("qty", 0.0)
        price = r.get("curr_price", 0.0)
        if price > 0 and qty > 0:
            eval_val = price * qty
            r["curr_pl"] = eval_val - buy_amt
            r["curr_pl_pct"] = (r["curr_pl"] / buy_amt * 100) if buy_amt else 0.0
        else:
            eval_val = buy_amt          # no quote yet: carry at cost
            r["curr_pl"] = 0.0
            r["curr_pl_pct"] = 0.0
        if is_us_market(r.get("market", "")):
            us_cost += buy_amt
            us_eval += eval_val
        else:
            kr_cost += buy_amt
            kr_eval += eval_val
    return kr_cost, kr_eval, us_cost, us_eval


def _stamp_position_weights(open_data: list, closed_data: list, nav: float) -> None:
    """`position_w` (evaluation weight in `nav`) and `curr_pct_pl` on open
    records; both zero on closed ones."""
    for r in open_data:
        qty = r.get("qty", 0.0)
        price = r.get("curr_price", 0.0)
        ev = (price * qty) if price > 0 and qty > 0 else r.get("buy_amount", 0.0)
        r["position_w"] = _pct(ev, nav) if nav > 0 else 0.0
        r["curr_pct_pl"] = r["curr_pl_pct"] * (r["position_w"] / 100.0) if r["position_w"] else 0.0
    for r in closed_data:
        r["position_w"] = 0.0
        r["curr_pct_pl"] = 0.0


def summarize_positions(open_data: list, closed_data: list, *, deposit: float, today=None) -> dict:
    """Aggregate the Trading History positions for its KPI cells (the stock account).

    Mutates the records in place the same way the tab used to:
      * every record gets `curr_days` (days since sell for closed rows, days
        held for open rows);
      * open records get `curr_pl` / `curr_pl_pct` from `curr_price * qty`
        (zero while no price has arrived), plus `position_w` (evaluation
        weight in total invested capital) and `curr_pct_pl`;
      * closed records get `position_w = curr_pct_pl = 0`.

    Returns a dict with the KR / US / total cost, evaluation, P/L and P/L %
    figures, the stock account's value (`nav` = evaluation + `deposit`) and the
    deposit ratio. Pure function, unit-tested; services/history.py
    HistoryBook.summary renders it.

    The total-asset figures (`cumulative_asset`, `total_pl`, `total_pl_pct`,
    `cma_interest`) and their inputs (`cma`, `cma_principal`) went on 2026-12-18:
    Trading History is the stock account's screen since 2026-12-04 (docs/ui.md
    8.66) and Total Asset computes those from the ledger (with the `withdrawal` and
    `principal` arguments, which nothing read any more).
    """
    today = today or _dt.date.today()
    _stamp_curr_days(closed_data + open_data, today)

    kr_cost, kr_eval, us_cost, us_eval = _mark_open_positions(open_data)
    cost_total = kr_cost + us_cost
    eval_total = kr_eval + us_eval

    # The stock account: current holdings + its cash; the position weights are
    # shares of it.
    nav = eval_total + deposit

    _stamp_position_weights(open_data, closed_data, nav)
    # The open positions' P/L % is against their cost (user direction
    # 2026-12-02; it was against deposit + cost from 2026-11-16).

    return {
        "kr_cost": kr_cost, "kr_pl": kr_eval - kr_cost, "kr_pl_pct": _pct(kr_eval - kr_cost, kr_cost),
        "us_cost": us_cost, "us_pl": us_eval - us_cost, "us_pl_pct": _pct(us_eval - us_cost, us_cost),
        "cost_total": cost_total, "eval_total": eval_total,
        "pos_pl": eval_total - cost_total, "pos_pl_pct": _pct(eval_total - cost_total, cost_total),
        "nav": nav,
        "deposit_pct": _pct(deposit, nav) if nav > 0 else 0.0,
    }
