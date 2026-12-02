"""ui/cash_flow_calc.py — pure maths behind the Cash Flow tab (docs/ui.md 8.39).
No Qt, so every rule is unit-tested without a widget.

The ledger (trade_db.cash_flows) records the money that moved in or out of
the securities accounts and the income they earned. From it:

* **원금 / 출금** follow the re-deposit rule Trading History has used since
  2026-11-16 (docs/ui.md 8.16, 8.37): a withdrawal adds to the withdrawal
  total; a deposit first pays back that total and only what is left over is
  new principal. Every transfer runs through the user's bank account, so a
  move from one broker to another is a withdrawal and a deposit, and the
  rule nets it out. Within a day withdrawals go first, so a same-day round
  trip changes nothing.
* **CMA 투입금** = moves into the CMA - moves out of it.
* **KIS check** (`reconcile`): the stock account's deposit KIS reports against
  what the ledger and the trades explain since `KIS_START`; what is left is a
  deposit, a withdrawal or income nobody recorded yet (`suggest`). KIS has no
  API for an account's transfers (checked 2026-12-02), so this is how new
  ones are found. Money put straight into the CMA is a deposit plus a move
  to the CMA on the same day.
"""
from __future__ import annotations

from i18n import tr

# The stock account at KIS took its first money on this day (user, 2026-12-02);
# the Kiwoom account was emptied the same week. Ledger rows from the Kiwoom
# statements never count towards the KIS check.
KIS_START = "2026-09-13"
KIWOOM_SOURCE = "kiwoom"

# A gap at or under this is income (deposit interest) rather than a transfer.
SMALL_GAP = 10_000
# The CMA earns more per month than the stock account's deposit interest.
CMA_SMALL_GAP = 1_000_000

KIND_LABELS = {
    "deposit": tr("입금", "Deposit"),
    "withdrawal": tr("출금", "Withdrawal"),
    "to_cma": tr("주식→CMA", "Stock→CMA"),
    "from_cma": tr("CMA→주식", "CMA→Stock"),
    "dividend": tr("배당", "Dividend"),
    "interest": tr("예탁금 이자", "Deposit Interest"),
    "cma_interest": tr("CMA 이자", "CMA Interest"),
    "other": tr("기타", "Other"),
}
SOURCE_LABELS = {
    "kiwoom": tr("키움 명세서", "Kiwoom statement"),
    "kis_check": tr("KIS 대조", "KIS check"),
    "manual": tr("직접 입력", "Manual"),
}
INCOME_KINDS = ("dividend", "interest", "cma_interest", "other")

# What each kind does to the stock account's cash and to the CMA's.
_STOCK_SIGN = {"deposit": 1, "withdrawal": -1, "to_cma": -1, "from_cma": 1,
               "dividend": 1, "interest": 1, "other": 1, "cma_interest": 0}
_CMA_SIGN = {"to_cma": 1, "from_cma": -1, "cma_interest": 1}


def _order_key(flow: dict):
    return (flow["date"], 0 if flow["kind"] == "withdrawal" else 1, flow.get("id") or 0)


def replay(flows: list[dict]) -> tuple[list[dict], dict]:
    """Apply the ledger in order. Returns (rows, totals): each row is the
    flow plus `principal`, `withdrawal_total` and `cma_principal` after it
    and, for a deposit, the part that paid back withdrawals (`redeposit`);
    totals has the final three figures, the gross deposits and withdrawals
    and the income per kind."""
    principal = withdrawn = cma_in = 0.0
    totals = {"deposits": 0.0, "withdrawals": 0.0, **{k: 0.0 for k in INCOME_KINDS}}
    rows = []
    for f in sorted(flows, key=_order_key):
        kind, amount = f["kind"], float(f["amount"])
        redeposit = 0.0
        if kind == "deposit":
            redeposit = min(withdrawn, amount)
            withdrawn -= redeposit
            principal += amount - redeposit
            totals["deposits"] += amount
        elif kind == "withdrawal":
            withdrawn += amount
            totals["withdrawals"] += amount
        elif kind == "to_cma":
            cma_in += amount
        elif kind == "from_cma":
            cma_in -= amount
        else:
            totals[kind] += amount
        rows.append(dict(f, principal=principal, withdrawal_total=withdrawn, cma_principal=cma_in,
                         redeposit=redeposit))
    totals.update(principal=principal, withdrawal=withdrawn, cma_principal=cma_in)
    return rows, totals


def reconcile(flows: list[dict], trades: list[dict], *, deposit: float, cma: float,
              start: str = KIS_START) -> dict:
    """The KIS balances against what the ledger explains since `start`:
    expected deposit = stock-account cash flows - buys + sells (trade amounts
    carry their fees and taxes), expected CMA = moves in - moves out + CMA
    interest. A NaN balance (not read) leaves its gap None."""
    exp_dep = exp_cma = 0.0
    for f in flows:
        if f["date"] < start or f.get("source") == KIWOOM_SOURCE:
            continue
        amount = float(f["amount"])
        exp_dep += _STOCK_SIGN[f["kind"]] * amount
        exp_cma += _CMA_SIGN.get(f["kind"], 0) * amount
    for t in trades:
        if (t.get("buy_date") or "") >= start:
            exp_dep -= float(t.get("buy_amount") or 0.0)
        if (t.get("sell_date") or "") >= start:
            exp_dep += float(t.get("sell_amount") or 0.0)

    def gap(actual, expected):
        return None if actual != actual else round(actual - expected)   # NaN check
    return {"expected_deposit": exp_dep, "deposit_gap": gap(deposit, exp_dep),
            "expected_cma": exp_cma, "cma_gap": gap(cma, exp_cma)}


def suggest(result: dict, date: str) -> list[dict]:
    """Ledger rows that would close the gaps `reconcile` found, dated `date`
    (the user can change any of them before saving). A small stock-account
    gap is deposit interest, a larger one a deposit or withdrawal; a CMA gap
    under CMA_SMALL_GAP is CMA interest, a larger one money put straight in
    (or taken straight out of) the CMA."""
    out = []
    g = result.get("deposit_gap")
    if g:
        if abs(g) <= SMALL_GAP:
            out.append({"date": date, "kind": "interest", "amount": g})
        else:
            out.append({"date": date, "kind": "deposit" if g > 0 else "withdrawal", "amount": abs(g)})
    g = result.get("cma_gap")
    if g:
        if abs(g) < CMA_SMALL_GAP:
            out.append({"date": date, "kind": "cma_interest", "amount": g})
        elif g > 0:
            out += [{"date": date, "kind": "deposit", "amount": g},
                    {"date": date, "kind": "to_cma", "amount": g}]
        else:
            out += [{"date": date, "kind": "from_cma", "amount": -g},
                    {"date": date, "kind": "withdrawal", "amount": -g}]
    for row in out:
        row.update(source="kis_check", memo=tr("KIS 대조로 찾은 차이", "Gap found by the KIS check"))
    return out


def compare_with_history(totals: dict, history: dict) -> list[tuple[str, float, float]]:
    """(label, ledger value, Trading History value) for the three figures
    Trading History keeps by hand, to show they agree before the tabs are
    switched over."""
    return [(tr("원금", "Principal"), totals["principal"], history.get("principal", 0.0)),
            (tr("출금", "Withdrawal"), totals["withdrawal"], history.get("withdrawal", 0.0)),
            (tr("CMA 투입금", "CMA In"), totals["cma_principal"], history.get("cma_principal", 0.0))]
