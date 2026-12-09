"""portfolio/kis_sync.py — turn KIS executed orders into Trading History rows (pure, no Qt).

The history tab's "KIS 조회" button (docs/ui.md 8.28) fetches the account's
deposit, holdings and executed orders; `plan_kis_import` works out what that
means for the trades table, and the tab shows the plan for confirmation before
`trade_db.apply_kis_import` saves it in one transaction.

Rules:
- An order is identified by "<order date>:<order no>" (KIS order numbers repeat
  across days). `imported` holds how much of each order is already in the
  table (cumulative qty and amount), so a re-run, or an order that filled more
  after the last run, only brings in the difference.
- Fills are summed per (date, ticker, side, price): orders at the same price on
  one day become one row, a different price is its own row (user direction
  2026-11-24: every trade is recorded on its own, never averaged; one order
  filled at several prices comes as one row at KIS's average for that order).
- A buy is a new open lot. A sell closes open lots of that ticker first in, first
  out (oldest buy date first); a lot sold only in part is split: the sold part becomes
  the closed row, the rest stays open as its own row.
- A sell larger than the open quantity is skipped whole and reported, and its
  orders are not marked as imported, so it comes back on the next run (add the
  missing buy first). Its order keys go to `ImportPlan.skipped`; the tab saves
  them as pending (trade_db `kis_pending`) so the next query starts no later
  than the skipped day even when later orders of the same run were imported
  (review_codex.md 2026-11-20 #1).
- KIS can list one order on several rows; each order counts once, with its
  largest cumulative fill (review_agy M12-1).
- Lots are matched first in, first out at every sell: a buy imported in the
  same run that is older than a lot already in the table is closed first
  (review_codex.md 2026-11-20 #2).
- Amounts include the real fees and taxes (user direction 2026-11-24), as the
  manual records always had: buy amount = price x qty + fee + tax, sell amount =
  price x qty - fee - tax; the prices stay the execution prices. The costs come
  from KIS's trade-profit query (`costs`, data.collectors.kis.parse_trade_cost
  rows), summed per (date, ticker, side) and shared over that day's rows by
  trade amount (a row holding both sides splits its fee by amount and gives its
  tax to the sell). A (date, ticker, side) whose costs KIS has not reported yet,
  or reports for less than the executed amount, is held back like a skipped
  sell (not marked imported, kept pending) together with every later fill of
  that ticker in the run, so the lots stay in order; a later run brings it in.
  `costs=None` imports without costs (only callers that have none, e.g. tests).
- A split factor only the price test found (not settled by the KIS balance) is
  never written into the table by an import: that ticker's lots are matched in
  their recorded shares, or in the factor's when the KIS balance confirms it,
  else its fills are held back (`plan_kis_import`'s `unsettled`; code review
  2026-12-09).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from data_fetcher import is_kr_code, is_us_market
from i18n import tr

logger = logging.getLogger(__name__)

_EPS = 1e-9


@dataclass
class PreviewRow:
    date: str
    side: str            # "buy" / "sell"
    ticker: str
    name: str
    qty: float
    price: float
    amount: float
    note: str
    applied: bool = True


@dataclass
class ImportPlan:
    records: list = field(default_factory=list)    # trade dicts to upsert (with orig_key = update)
    imports: list = field(default_factory=list)    # (order_key, cumulative qty, cumulative amount)
    rows: list = field(default_factory=list)       # PreviewRow, in date order
    warnings: list = field(default_factory=list)
    skipped: list = field(default_factory=list)    # (order_key, order date) of skipped sells

    @property
    def applicable(self) -> bool:
        return bool(self.records)


def order_key(execution: dict) -> str:
    return f"{execution['date']}:{execution['order_no']}"


def _dedupe_orders(executions: list) -> list:
    """One row per order key, the one with the largest cumulative fill, in the
    order the keys first appear. Without this a duplicated row was subtracted
    from `imported` twice and imported twice."""
    best: dict = {}
    for e in executions:
        key = order_key(e)
        if key not in best or e["qty"] > best[key]["qty"]:
            best[key] = e
    return list(best.values())


def _new_deltas(executions: list, imported: dict) -> list:
    """Each order's fill not yet in the table: (execution, delta qty, delta amount, key)."""
    out = []
    for e in _dedupe_orders(executions):
        key = order_key(e)
        done_qty, done_amt = imported.get(key, (0.0, 0.0))
        dq = e["qty"] - done_qty
        if dq <= _EPS:
            continue
        da = e["amount"] - done_amt
        if da <= 0:
            da = e["price"] * dq
        out.append((e, dq, da, key))
    return out


def _group_fills(deltas: list) -> list:
    """Sum the deltas per (date, ticker, side, price); buys before sells on a
    day, then by ticker and price. The price is the delta's own (delta amount /
    delta qty), not the order's cumulative average: a later fill of an order
    imported before must not share a row with another order that happens to
    match that average (reviews/codex.md 2026-12-01 P2)."""
    groups: dict = {}
    for e, dq, da, key in deltas:
        px = round(da / dq, 4)
        g = groups.setdefault((e["date"], e["ticker"], e["side"], px),
                              {"date": e["date"], "ticker": e["ticker"], "side": e["side"], "name": e["name"],
                               "px": px, "qty": 0.0, "amount": 0.0, "imports": []})
        g["qty"] += dq
        g["amount"] += da
        g["imports"].append((key, e["qty"], e["amount"]))
    return sorted(groups.values(),
                  key=lambda g: (g["date"], 0 if g["side"] == "buy" else 1, g["ticker"], g["px"]))


def _side_costs(costs: list) -> dict:
    """(date, ticker, side) -> [trade amount, fee, tax] summed over KIS cost rows."""
    out: dict = {}
    for c in costs:
        buy, sell = c.get("buy_amount", 0.0), c.get("sell_amount", 0.0)
        total = buy + sell
        if total <= 0:
            continue
        for side, amt in (("buy", buy), ("sell", sell)):
            if amt <= 0:
                continue
            acc = out.setdefault((c["date"], c["ticker"], side), [0.0, 0.0, 0.0])
            acc[0] += amt
            acc[1] += c.get("fee", 0.0) * amt / total
            if side == "sell" or sell <= 0:          # taxes belong to the sell
                acc[2] += c.get("tax", 0.0)
    return out


def _executed_totals(executions: list) -> dict:
    """(date, ticker, side) -> the whole day's executed amount (every order's
    cumulative fill, imported before or not), to compare with KIS's costs."""
    out: dict = {}
    for e in _dedupe_orders(executions):
        k = (e["date"], e["ticker"], e["side"])
        out[k] = out.get(k, 0.0) + e["amount"]
    return out


def _blank_lot(company: str, market: str, ticker: str, date: str, price: float, qty: float, amount: float) -> dict:
    return {"orig_key": None, "company": company, "market": market, "ticker": ticker,
            "buy_date": date, "buy_price": price, "qty": qty, "buy_amount": amount,
            "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}


def _fmt_qty(q: float) -> str:
    return f"{q:,.0f}" if abs(q - round(q)) < _EPS else f"{q:,.4f}"


def _is_domestic_lot(lot: dict) -> bool:
    """A lot the KIS domestic balance should list (KR code, not a US market)."""
    return is_kr_code(lot.get("ticker", "")) and not is_us_market(lot.get("market", ""))


def _open_lots_by_ticker(open_lots: list) -> dict:
    """Working copies of the open lots, per ticker, oldest buy first (stable for ties)."""
    lots: dict = {}
    for rec in open_lots:
        lots.setdefault(rec.get("ticker", ""), []).append(dict(rec))
    for lst in lots.values():
        lst.sort(key=lambda r: r.get("buy_date", ""))
    return lots


def _close_lots(avail: list, ticker_lots: list, touched: dict, date: str, qty: float, price: float,
                amount: float) -> list[str]:
    """Close `qty` of the open lots `avail` (oldest first) with a sell of
    `amount` in all; a lot larger than what is left is split. Returns one
    description per lot closed."""
    left = qty
    closed_parts = []
    for lot in avail:
        if left <= _EPS:
            break
        lot_qty = lot.get("qty", 0.0)
        take = min(lot_qty, left)
        if lot_qty - take > _EPS:
            # Split: the sold part keeps this row (and its orig_key), the rest is a new open row.
            buy_amount = lot.get("buy_amount", 0.0)
            sold_cost = buy_amount * (take / lot_qty) if lot_qty else 0.0
            rest = dict(lot, orig_key=None, qty=lot_qty - take, buy_amount=buy_amount - sold_cost)
            at = next(i for i, x in enumerate(ticker_lots) if x is lot)     # identity, not dict equality
            ticker_lots.insert(at + 1, rest)
            touched[id(rest)] = rest
            lot["qty"], lot["buy_amount"] = take, sold_cost
        lot.update(sell_date=date, sell_price=price, sell_qty=take, sell_amount=amount * take / qty)
        touched[id(lot)] = lot
        closed_parts.append(tr(f"{lot.get('buy_date', '')} 매수분 {_fmt_qty(take)}주",
                               f"{_fmt_qty(take)} bought {lot.get('buy_date', '')}"))
        left -= take
    return closed_parts


def _holdings_warnings(lots: dict, rows: list, holdings: list, holdings_complete: bool) -> list[str]:
    """One warning per ticker whose open quantity after the plan differs from
    the KIS balance."""
    out = []
    after = {t: sum(lot.get("qty", 0.0) for lot in lst if not lot.get("sell_date")) for t, lst in lots.items()}
    kis_qty = {h["ticker"]: h["qty"] for h in holdings}
    names = {h["ticker"]: h.get("name", "") for h in holdings}
    # Domestic tickers the table will hold, so a stock only the ledger has
    # is checked too (review_codex.md 2026-11-20 #4); US lots are not in
    # the KIS domestic balance.
    ledger = {t for t, lst in lots.items()
              if any(not lot.get("sell_date") and _is_domestic_lot(lot) for lot in lst)}
    for t in ledger:
        names.setdefault(t, next((lot.get("company", "") for lot in lots[t]), ""))
    names.update({r.ticker: r.name for r in rows})
    for t in sorted(set(kis_qty) | {r.ticker for r in rows} | ledger):
        if t not in kis_qty and not holdings_complete:
            continue          # it may be on a balance page that was never read
        have, want = after.get(t, 0.0), kis_qty.get(t, 0.0)
        if abs(have - want) > _EPS:
            out.append(tr(
                f"{names.get(t, '')}({t}): KIS 잔고 {_fmt_qty(want)}주, 반영 후 Trading History 보유 {_fmt_qty(have)}주.",
                f"{names.get(t, '')} ({t}): KIS holds {_fmt_qty(want)}, Trading History will hold {_fmt_qty(have)}."))
    return out


def plan_kis_import(executions: list, imported: dict, open_lots: list, markets: dict | None = None,
                    holdings: list | None = None, holdings_complete: bool = True,
                    costs: list | None = None, unsettled: set | frozenset = frozenset()) -> ImportPlan:
    """The plan for `executions` (data.collectors.kis.parse_execution dicts) against
    the table's open lots. `imported`: order_key -> (qty, amount) already saved;
    `markets`: ticker -> market for new lots; `holdings`: KIS holdings
    ({"ticker", "name", "qty"}) to cross-check the open quantity after the plan,
    every domestic ticker the table will hold included; `holdings_complete`
    False (balance paging cut off) withholds the verdict for tickers missing
    from `holdings`; `costs`: KIS fee/tax rows (see the module rules; None =
    amounts without costs). Never changes its inputs.

    `unsettled`: tickers whose open lots are shown in current shares by a
    split factor only the price test found (split_calc.split_factor; the KIS
    balance has not settled it). The plan writes lots in the shares it
    matches them in, so such a guess would be saved for good (code review
    2026-12-09: a fill far from that day's close without a split). Their
    fills are planned on the recorded shares; when the KIS balance after that
    plan does not hold the ticker's count but the plan in the factor's shares
    does, that one is used (the balance confirms the split); when neither
    does, the ticker's fills are held back (kept pending, retried next run)."""
    markets = markets or {}
    has_fills = {e["ticker"] for e, _dq, _da, _k in _new_deltas(executions, imported)}
    guessed = set(unsettled) & has_fills
    plan, lots = _build_plan(executions, imported, open_lots, markets, costs, guessed, set())
    if guessed and holdings is not None:
        kis_qty = {h["ticker"]: float(h.get("qty") or 0.0) for h in holdings}
        known = {t for t in guessed if t in kis_qty or holdings_complete}
        wrong = {t for t in known if not _holds(lots, t, kis_qty.get(t, 0.0))}
        if wrong:
            _alt, alt_lots = _build_plan(executions, imported, open_lots, markets, costs, guessed - wrong, set())
            hold = {t for t in wrong if not _holds(alt_lots, t, kis_qty.get(t, 0.0))}
            if hold:
                logger.warning("KIS import: fills of %s held back -- the KIS balance confirms neither the "
                               "recorded shares nor the price test's split factor", ", ".join(sorted(hold)))
            plan, lots =_build_plan(executions, imported, open_lots, markets, costs, guessed - wrong, hold)
    if holdings is not None:
        plan.warnings.extend(_holdings_warnings(lots, plan.rows, holdings, holdings_complete))
    return plan


def _holds(lots: dict, ticker: str, want: float) -> bool:
    """Whether the open working lots of `ticker` add up to `want` shares."""
    have = sum(lot.get("qty", 0.0) for lot in lots.get(ticker, []) if not lot.get("sell_date"))
    return abs(have - want) <= _EPS


def _as_recorded(lot: dict) -> dict:
    """A copy of an open lot in its recorded shares (as split_calc.recorded)."""
    out = {k: v for k, v in lot.items() if k not in ("split", "recorded_qty", "recorded_price")}
    if "recorded_qty" in lot:
        out["qty"], out["buy_price"] = lot["recorded_qty"], lot["recorded_price"]
    return out


def _build_plan(executions: list, imported: dict, open_lots: list, markets: dict, costs: list | None,
                as_recorded: set, hold: set) -> tuple[ImportPlan, dict]:
    """One pass of plan_kis_import: the plan and the working lots after it.
    The lots of `as_recorded` tickers are matched in their recorded shares;
    the fills of `hold` tickers are held back."""
    plan = ImportPlan()
    lots = _open_lots_by_ticker([_as_recorded(r) if r.get("ticker", "") in as_recorded else r for r in open_lots])
    touched: dict = {}          # id(working lot) -> working lot, to save

    side_costs = _side_costs(costs) if costs is not None else None
    executed = _executed_totals(executions) if costs is not None else {}
    held_back: set = set()      # tickers with a fill waiting for its costs in this run

    for g in _group_fills(_new_deltas(executions, imported)):
        qty, gross = g["qty"], g["amount"]
        price = gross / qty
        amount = gross
        if g["ticker"] in hold:
            plan.rows.append(PreviewRow(g["date"], g["side"], g["ticker"], g["name"], qty, price, gross,
                                        tr("보류: KIS 잔고가 분할 여부를 확인해 주지 않음",
                                           "Held: the KIS balance does not confirm the split"), False))
            plan.skipped.extend((key, g["date"]) for key, _q, _a in g["imports"])
            continue
        if side_costs is not None:
            k3 = (g["date"], g["ticker"], g["side"])
            sc = side_costs.get(k3)
            if g["ticker"] in held_back or sc is None or sc[0] + 0.5 < executed.get(k3, 0.0):
                held_back.add(g["ticker"])
                plan.rows.append(PreviewRow(g["date"], g["side"], g["ticker"], g["name"], qty, price, gross,
                                            tr("보류: KIS 수수료·세금 정산 전", "Held: KIS fees/taxes not settled yet"),
                                            False))
                plan.skipped.extend((key, g["date"]) for key, _q, _a in g["imports"])
                continue
            cost = (sc[1] + sc[2]) * gross / sc[0]
            amount = gross + cost if g["side"] == "buy" else gross - cost
        if g["side"] == "buy":
            lot = _blank_lot(g["name"], markets.get(g["ticker"], ""), g["ticker"], g["date"], price, qty, amount)
            lots.setdefault(g["ticker"], []).append(lot)
            touched[id(lot)] = lot
            plan.imports.extend(g["imports"])
            plan.rows.append(PreviewRow(g["date"], "buy", g["ticker"], g["name"], qty, price, amount,
                                        tr("새 보유", "New position")))
            continue

        # Sell: only open lots bought on or before the sell date.
        # Sorted here, not once up front: a buy of this run may be older than
        # a lot already in the table (stable, so ties keep table order).
        avail = sorted((lot for lot in lots.get(g["ticker"], [])
                        if not lot.get("sell_date") and lot.get("buy_date", "") <= g["date"]),
                       key=lambda r: r.get("buy_date", ""))
        held = sum(lot.get("qty", 0.0) for lot in avail)
        if held + _EPS < qty:
            msg = tr(f"건너뜀: 보유 {_fmt_qty(held)}주보다 많은 매도",
                     f"Skipped: sells more than the {_fmt_qty(held)} held")
            plan.rows.append(PreviewRow(g["date"], "sell", g["ticker"], g["name"], qty, price, amount, msg, False))
            plan.skipped.extend((key, g["date"]) for key, _q, _a in g["imports"])
            plan.warnings.append(tr(
                f"{g['date']} {g['name']}({g['ticker']}) 매도 {_fmt_qty(qty)}주: Trading History의 보유는 {_fmt_qty(held)}주라 "
                "건너뛰었습니다. 빠진 매수를 먼저 추가한 뒤 다시 조회하세요.",
                f"{g['date']} {g['name']} ({g['ticker']}) sell of {_fmt_qty(qty)}: Trading History holds "
                f"{_fmt_qty(held)}, so it was skipped. Add the missing buy, then fetch again."))
            continue

        closed_parts = _close_lots(avail, lots.get(g["ticker"], []), touched, g["date"], qty, price, amount)
        plan.imports.extend(g["imports"])
        plan.rows.append(PreviewRow(g["date"], "sell", g["ticker"], g["name"], qty, price, amount,
                                    tr("청산: ", "Closes: ") + ", ".join(closed_parts)))

    plan.records = list(touched.values())
    return plan, lots
