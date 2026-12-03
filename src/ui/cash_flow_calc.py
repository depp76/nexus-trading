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

import datetime as _dt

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
INCOME_KINDS = ("dividend", "interest", "cma_interest", "other")

# What each kind does to the stock account's cash and to the CMA's.
STOCK_SIGN = {"deposit": 1, "withdrawal": -1, "to_cma": -1, "from_cma": 1,
               "dividend": 1, "interest": 1, "other": 1, "cma_interest": 0}
CMA_SIGN = {"to_cma": 1, "from_cma": -1, "cma_interest": 1}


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
              start: str = KIS_START, today: str = "") -> dict:
    """The KIS balances against what the ledger explains since `start`:
    expected deposit = stock-account cash flows - buys + sells (trade amounts
    carry their fees and taxes), expected CMA = moves in - moves out + CMA
    interest. A NaN balance (not read) leaves its gap None. With `today`, a
    flow, buy or sell dated after it is left out: it has not reached the
    balances yet (review 2026-12-02)."""
    end = today or "9999-12-31"
    exp_dep = exp_cma = 0.0
    for f in flows:
        if f["date"] < start or f["date"] > end or f.get("source") == KIWOOM_SOURCE:
            continue
        amount = float(f["amount"])
        exp_dep += STOCK_SIGN[f["kind"]] * amount
        exp_cma += CMA_SIGN.get(f["kind"], 0) * amount
    for t in trades:
        if start <= (t.get("buy_date") or "") <= end:
            exp_dep -= float(t.get("buy_amount") or 0.0)
        if start <= (t.get("sell_date") or "") <= end:
            exp_dep += float(t.get("sell_amount") or 0.0)

    def gap(actual, expected):
        return None if actual != actual else round(actual - expected)   # NaN check
    return {"expected_deposit": exp_dep, "deposit_gap": gap(deposit, exp_dep),
            "expected_cma": exp_cma, "cma_gap": gap(cma, exp_cma)}


# ---dividends (docs/ui.md 8.42) ---
# KIS has no API for the deposit interest or the CMA interest, and none for
# the account's transfers; for dividends it has the market's schedule
# (ksdinfo/dividend) and the account's rights (period-rights, not yet seen
# with data). A dividend is found from either, so a large dividend is no
# longer taken for a deposit.
DIVIDEND_MATCH_DAYS = 5      # a ledger dividend this close to the pay day is the same one


def withholding_net(gross: float) -> float:
    """A Korean cash dividend after withholding: 14% income tax and 10% of it
    as local tax, each cut to 10 KRW (matched 14 of 16 Kiwoom dividends to the
    won, 2026-12-02; the other two were a tax-free one and a wrong quantity)."""
    income = int(gross * 0.14) // 10 * 10
    return gross - income - int(income * 0.1) // 10 * 10


def _weekdays_before(day: str, n: int) -> str:
    d = _dt.date.fromisoformat(day)
    while n:
        d -= _dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d.isoformat()


def held_qty(trades: list[dict], ticker: str, day: str) -> float:
    """Shares of `ticker` held at the end of `day` by the trade records."""
    qty = 0.0
    for t in trades:
        if t.get("ticker") != ticker or (t.get("buy_date") or "9999") > day:
            continue
        qty += float(t.get("qty") or 0.0)
        if t.get("sell_date") and t["sell_date"] <= day:
            qty -= float(t.get("sell_qty") or 0.0)
    return max(qty, 0.0)


_SCHEDULE_MEMO_PREFIXES = ("배당일정 추정", "Schedule estimate")   # _dividend_memo's own text


def name_tickers(trades: list[dict]) -> dict[str, str]:
    """Company name -> ticker from the trade records (the ledger names its
    dividends by the statement's company name)."""
    out: dict[str, str] = {}
    for t in trades:
        name, ticker = (t.get("company") or "").strip(), (t.get("ticker") or "").strip()
        if name and ticker:
            out.setdefault(name, ticker)
    return out


def dividend_detail(flow: dict, rows: list[dict], trades: list[dict], ticker: str) -> dict | None:
    """{"qty", "per_share"} of a ledger dividend (docs/ui.md 8.50), or None.

    The per-share amount is the schedule row whose pay day is nearest the
    ledger's (within DIVIDEND_MATCH_DAYS). The quantity is the one that gives
    the ledger amount to the won, after withholding or tax-free; failing that,
    the shares the trades held two weekdays before the record day."""
    try:
        day = _dt.date.fromisoformat(flow["date"])
    except (KeyError, TypeError, ValueError):
        return None
    best, best_gap = None, DIVIDEND_MATCH_DAYS + 1
    for r in rows:
        try:
            gap = abs((_dt.date.fromisoformat(r.get("pay_date") or "") - day).days)
        except ValueError:
            continue
        if gap < best_gap and (r.get("per_share") or 0) > 0:
            best, best_gap = r, gap
    if best is None:
        return None
    ps, amount = float(best["per_share"]), float(flow.get("amount") or 0.0)
    guesses = {round(amount / ps), round(amount / (ps * 0.846))}
    for q in sorted(guesses):
        for cand in (q - 1, q, q + 1):
            if cand > 0 and (cand * ps == amount or withholding_net(cand * ps) == amount):
                return {"qty": float(cand), "per_share": ps}
    qty = held_qty(trades, ticker, _weekdays_before(best["record_date"], 2)) if best.get("record_date") else 0.0
    return {"qty": qty, "per_share": ps} if qty else None


def ledger_memo(row: dict, detail: dict | None = None) -> str:
    """The 입출금 장부's memo cell (docs/ui.md 8.50): the stock's name first
    (the 종목 column was folded in here), for a dividend its shares x dividend
    per share, then the re-deposit note and the row's own memo. A KIS-check
    dividend's memo already holds the shares and per-share figure, so the
    derived one is not repeated."""
    memo = row.get("memo") or ""
    parts = [row.get("name") or ""]
    if row.get("kind") == "dividend" and detail and not memo.startswith(_SCHEDULE_MEMO_PREFIXES):
        parts.append(tr(f"{detail['qty']:,.0f}주 × {detail['per_share']:,.0f}원",
                        f"{detail['qty']:,.0f} sh x {detail['per_share']:,.0f} KRW"))
    if row.get("kind") == "deposit" and row.get("redeposit"):
        parts.append(tr(f"재입금 {row['redeposit']:,.0f}", f"re-deposit {row['redeposit']:,.0f}"))
    parts.append(memo)
    return " · ".join(p for p in parts if p)


def _already_recorded(flows: list[dict], name: str, pay_date: str) -> bool:
    day = _dt.date.fromisoformat(pay_date)
    return any(f["kind"] == "dividend" and f.get("name") == name
               and abs((_dt.date.fromisoformat(f["date"]) - day).days) <= DIVIDEND_MATCH_DAYS for f in flows)


def expected_dividends(schedule: dict[str, list[dict]], trades: list[dict], flows: list[dict], *,
                       start: str, today: str) -> list[dict]:
    """Dividends paid from `start` to `today` that the ledger lacks, from the
    schedule (ticker -> data_fetcher.fetch_ksd_dividends rows): the shares
    held two weekdays before the record day (T+2 settlement) x the dividend
    per share, net of withholding. Each: {"date", "ticker", "name", "qty",
    "per_share", "gross", "amount", "basis": "schedule"}."""
    names = {t.get("ticker"): t.get("company") or t.get("ticker") for t in trades}
    out = []
    for ticker, rows in schedule.items():
        for row in rows:
            pay = row.get("pay_date") or ""
            if not pay or not start <= pay <= today or not row.get("per_share"):
                continue
            qty = held_qty(trades, ticker, _weekdays_before(row["record_date"], 2))
            name = names.get(ticker) or row.get("name") or ticker
            if not qty or _already_recorded(flows, name, pay):
                continue
            gross = qty * row["per_share"]
            out.append({"date": pay, "ticker": ticker, "name": name, "qty": qty, "per_share": row["per_share"],
                        "gross": gross, "amount": withholding_net(gross), "basis": "schedule"})
    return sorted(out, key=lambda d: (d["date"], d["name"]))


def rights_dividends(rows: list[dict], trades: list[dict], flows: list[dict], *, start: str,
                     today: str) -> list[dict]:
    """Paid cash from the account's rights (data_fetcher.fetch_kis_period_rights
    rows): a row with a cash payment day and an allocated amount, net of its
    tax_amt. The field meanings come from the KIS example's names only, so
    these rows go to the user like any other suggestion."""
    names = {t.get("ticker"): t.get("company") for t in trades}
    out = []
    for row in rows:
        pay = str(row.get("cash_dfrm_dt") or "")
        try:
            gross = float(str(row.get("last_alct_amt") or "0").replace(",", ""))
            tax = float(str(row.get("tax_amt") or "0").replace(",", ""))
        except ValueError:
            continue
        if len(pay) != 8 or gross <= 0:
            continue
        pay = f"{pay[:4]}-{pay[4:6]}-{pay[6:]}"
        ticker = str(row.get("shtn_pdno") or row.get("pdno") or "")[-6:]
        name = names.get(ticker) or str(row.get("prdt_name") or "").strip() or ticker
        if not start <= pay <= today or _already_recorded(flows, name, pay):
            continue
        out.append({"date": pay, "ticker": ticker, "name": name, "qty": None, "per_share": None,
                    "gross": gross, "amount": gross - tax, "basis": "rights"})
    return out


def merge_dividends(from_rights: list[dict], from_schedule: list[dict]) -> list[dict]:
    """The account's own rows first; a schedule estimate only for a dividend
    the rights did not report (same stock, pay days within a few days)."""
    out = list(from_rights)
    for d in from_schedule:
        day = _dt.date.fromisoformat(d["date"])
        if not any(r["ticker"] == d["ticker"] and abs((_dt.date.fromisoformat(r["date"]) - day).days)
                   <= DIVIDEND_MATCH_DAYS for r in from_rights):
            out.append(d)
    return sorted(out, key=lambda d: (d["date"], d["name"]))


def _dividend_memo(d: dict) -> str:
    if d["basis"] == "rights":
        return tr("KIS 권리현황", "KIS rights")
    gross_used = d["amount"] == d["gross"]
    return tr(f"배당일정 추정: {d['qty']:,.0f}주 × {d['per_share']:,.0f}원"
              + (" (비과세로 보임)" if gross_used else " − 원천징수 15.4%"),
              f"Schedule estimate: {d['qty']:,.0f} sh x {d['per_share']:,.0f} KRW"
              + (" (looks tax-free)" if gross_used else " - 15.4% withholding"))


def suggest(result: dict, date: str, dividends: list[dict] = ()) -> list[dict]:
    """Ledger rows that would close the gaps `reconcile` found, dated `date`
    (the user can change any of them before saving). Dividends found from
    KIS (`merge_dividends`) come first, each on its pay day, and their sum is
    taken out of the stock-account gap; when what is left is the withholding
    tax of a schedule estimate (give or take SMALL_GAP of interest), that
    dividend was tax-free and its gross amount is used. A small remaining stock-account gap is deposit interest
    (a small negative one too, but `split_auto` never records that unasked),
    a larger one a deposit or withdrawal; a positive CMA gap under
    CMA_SMALL_GAP is CMA interest, a larger one money put straight into the
    CMA, and a negative one of any size money taken straight out of it --
    interest is never negative (review 2026-12-02)."""
    out = []
    g = result.get("deposit_gap")
    divs = [dict(d) for d in dividends]
    if divs and g is not None:
        g -= sum(d["amount"] for d in divs)
        for d in divs:
            tax = d["gross"] - d["amount"]
            # Interest can arrive in the same gap, so "the tax is what is left" is
            # read within SMALL_GAP; a tax that small cannot be told from interest.
            if d["basis"] == "schedule" and tax > SMALL_GAP and abs(g - tax) <= SMALL_GAP:
                d["amount"], g = d["gross"], g - tax
    for d in divs:
        out.append({"date": d["date"], "kind": "dividend", "amount": d["amount"], "name": d["name"],
                    "memo": _dividend_memo(d)})
    if g:
        if abs(g) <= SMALL_GAP:
            out.append({"date": date, "kind": "interest", "amount": g})
        else:
            out.append({"date": date, "kind": "deposit" if g > 0 else "withdrawal", "amount": abs(g)})
    g = result.get("cma_gap")
    if g:
        if 0 < g < CMA_SMALL_GAP:
            out.append({"date": date, "kind": "cma_interest", "amount": g})
        elif g > 0:
            out += [{"date": date, "kind": "deposit", "amount": g},
                    {"date": date, "kind": "to_cma", "amount": g}]
        else:
            out += [{"date": date, "kind": "from_cma", "amount": -g},
                    {"date": date, "kind": "withdrawal", "amount": -g}]
    for row in out:
        row.setdefault("memo", tr("KIS 대조로 찾은 차이", "Gap found by the KIS check"))
        row["source"] = "kis_check"
    return out


# ---the KIS check as Trading History runs it (docs/ui.md 8.43) ---
AUTO_KINDS = ("interest", "cma_interest")


def check_proposals(result: dict, flows: list[dict], trades: list[dict], today: str) -> tuple[dict, list[dict]]:
    """(reconcile's figures, the rows to offer) from a KisCashThread result:
    dividends from the account's rights, else from the schedule, then what is
    left of the gaps (`suggest`)."""
    check = reconcile(flows, trades, deposit=result.get("deposit", float("nan")),
                      cma=result.get("cma", float("nan")), today=today)
    dividends = merge_dividends(
        rights_dividends(result.get("rights") or [], trades, flows, start=KIS_START, today=today),
        expected_dividends(result.get("schedule") or {}, trades, flows, start=KIS_START, today=today))
    return check, suggest(check, today, dividends)


def split_auto(proposals: list[dict]) -> tuple[list[dict], list[dict]]:
    """(rows the unattended sync records itself, rows left for the user). Only
    interest is recorded unasked (user decision 2026-12-02): `suggest` calls a
    stock-account gap interest only up to SMALL_GAP and a CMA gap only under
    CMA_SMALL_GAP; deposits, withdrawals and dividends change what the user
    owns or are estimates, so they wait. So does a negative "interest": money
    that left an account is not income, and recording it unasked would turn
    an unrecorded withdrawal into a loss (review 2026-12-02)."""
    def is_auto(p):
        return p["kind"] in AUTO_KINDS and float(p["amount"]) > 0
    auto = [dict(p, memo=tr("자동 기록 (KIS 대조)", "Recorded automatically (KIS check)"))
            for p in proposals if is_auto(p)]
    return auto, [p for p in proposals if not is_auto(p)]


def check_summary(result: dict, check: dict) -> str:
    """Two lines: each account's KIS balance, the ledger's figure and the gap."""
    if check["deposit_gap"] is None:        # KIS sent no readable deposit: only the CMA is checked
        lines = [tr("주식 계좌 예수금을 읽지 못했습니다", "Stock deposit unreadable")]
    else:
        lines = [tr(f"주식 계좌 예수금 {result['deposit']:,.0f} (장부 기준 {check['expected_deposit']:,.0f}, "
                    f"차이 {check['deposit_gap']:+,.0f})",
                    f"Stock deposit {result['deposit']:,.0f} (ledger {check['expected_deposit']:,.0f}, "
                    f"gap {check['deposit_gap']:+,.0f})")]
    if check["cma_gap"] is None:
        lines.append(tr(f"CMA 잔고를 읽지 못했습니다 {result.get('cma_error', '')}",
                        f"CMA balance unreadable {result.get('cma_error', '')}"))
    else:
        lines.append(tr(f"CMA 잔고 {result['cma']:,.0f} (장부 기준 {check['expected_cma']:,.0f}, "
                        f"차이 {check['cma_gap']:+,.0f})",
                        f"CMA {result['cma']:,.0f} (ledger {check['expected_cma']:,.0f}, gap {check['cma_gap']:+,.0f})"))
    return "\n".join(lines)
