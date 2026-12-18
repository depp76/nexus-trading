"""portfolio/cash_flow_calc.py — pure maths behind the 입출금 장부 (cash-flow ledger,
docs/ui.md 8.39) and Total Asset's KIS cash check. No Qt and no network, so every
rule is unit-tested on plain rows.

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
import re

from i18n import tr

# The stock account at KIS took its first money on this day (user, 2026-12-02);
# the Kiwoom account was emptied the same week. Ledger rows from the Kiwoom
# statements never count towards the KIS check.
KIS_START = "2026-09-13"
KIWOOM_SOURCE = "kiwoom"

# A gap at or under this is income (deposit interest) rather than a transfer.
SMALL_GAP = 10_000
# A positive CMA gap is CMA interest only up to what the CMA can have earned
# since its last interest entry (user decision 2026-12-09; it was any gap
# under 1,000,000): the ledger's CMA balance x CMA_INTEREST_MAX_RATE a year
# over those days, and never less than CMA_INTEREST_FLOOR. Live interest
# entries are about 7,000 KRW each.
CMA_INTEREST_MAX_RATE = 0.05
CMA_INTEREST_FLOOR = 10_000
CMA_INTEREST_DEFAULT_DAYS = 31     # no earlier CMA row to count from: a month
# A stock-account gap and a CMA gap that offset each other within this share
# of the CMA gap (or 1 KRW) are a transfer between the two accounts.
TRANSFER_TOL = 0.001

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


def _krx_closed(d: _dt.date) -> bool:
    """A weekend or Dec 31 (KRX is always shut on the year's last day); other
    holidays are not known here -- the fallback when no KRX calendar is given."""
    return d.weekday() >= 5 or (d.month == 12 and d.day == 31)


def _closed_rule(sessions):
    """`d -> closed?` from the KRX open days `sessions` (dates or YYYY-MM-DD
    strings, e.g. data.krx_calendar.get_krx_sessions): a day inside their range
    is open only when listed; outside it, and without sessions, `_krx_closed`."""
    days = {s.isoformat() if isinstance(s, _dt.date) else str(s)[:10] for s in (sessions or ())}
    if not days:
        return _krx_closed
    lo, hi = min(days), max(days)

    def closed(d: _dt.date) -> bool:
        iso = d.isoformat()
        return iso not in days if lo <= iso <= hi else _krx_closed(d)
    return closed


def cum_dividend_day(record_date: str, sessions=None) -> str:
    """The last day a buy still settles (T+2) by `record_date`: two sessions
    before it, or, when the record date is no session (a weekend, Dec 31),
    two sessions before the last session on or before it. Stepping back two
    weekdays from a Dec 31 or Sunday record date counted the holdings of the
    ex-dividend day (review fable 2026-12-13 money #4: a lot bought on
    2024-12-27 was offered the 2024-12-31 dividend, one sold that day not).

    `sessions` (KRX open days covering the record date and the days before it)
    makes holidays count too (code review 2026-12-18: record date 2025-10-10,
    after the Chuseok holidays, is 2025-10-01, not 10-08); without them only
    weekends and Dec 31 are known."""
    closed = _closed_rule(sessions)
    d = _dt.date.fromisoformat(record_date)
    while closed(d):
        d -= _dt.timedelta(days=1)
    n = 2
    while n:
        d -= _dt.timedelta(days=1)
        if not closed(d):
            n -= 1
    return d.isoformat()


def lot_held_qty(t: dict, day: str) -> float:
    """Shares one trade record (a lot) holds at the end of `day`: its qty from
    its buy date, less its sell_qty from its sell date, never below 0. The
    one rule for "held on a day" (code review 2026-12-12 P2: Total Asset's
    valuation, the dividend estimate and the live-price overlay each had a
    copy, and the two summing ones let a lot sold in more shares than it
    was bought in -- a split -- take shares off the ticker's other lots)."""
    if (t.get("buy_date") or "9999") > day:
        return 0.0
    qty = float(t.get("qty") or 0.0)
    sell_date = t.get("sell_date") or ""
    if sell_date and sell_date <= day:
        qty -= float(t.get("sell_qty") or 0.0)
    return max(qty, 0.0)


def held_qty(trades: list[dict], ticker: str, day: str) -> float:
    """Shares of `ticker` held at the end of `day` by the trade records."""
    return sum(lot_held_qty(t, day) for t in trades if t.get("ticker") == ticker)


# ---stored memos: one language (user decision 2026-12-18) ---
# "저장은 한 언어 또는 코드값으로, 번역은 표시할 때만": a memo this module writes
# into the ledger is the same text whatever the UI language is -- Korean, the
# form every row stored before has -- and `memo_display` translates it for the
# screen.
MEMO_RIGHTS = "KIS 권리현황"
MEMO_KIS_GAP = "KIS 대조로 찾은 차이"
MEMO_AUTO = "자동 기록 (KIS 대조)"
_SCHEDULE_MEMO_PREFIX = "배당일정 추정"
_TAX_FREE = " (비과세로 보임)"
_WITHHOLDING = " − 원천징수 15.4%"
# A schedule-estimate memo as stored ("Schedule estimate": a row saved while the
# English UI was on, before 2026-12-18).
_SCHEDULE_MEMO_PREFIXES = (_SCHEDULE_MEMO_PREFIX, "Schedule estimate")
_SCHEDULE_MEMO_RE = re.compile(
    r"^배당일정 추정: (?P<qty>[\d,]+)주 × (?P<ps>[\d,]+)원(?P<tail> \(비과세로 보임\)| − 원천징수 15\.4%)?(?P<rest>.*)$",
    re.S)


def schedule_memo(qty: float, per_share: float, tax_free: bool) -> str:
    """The stored memo of a dividend estimated from the KSD schedule (Korean, never tr())."""
    return (f"{_SCHEDULE_MEMO_PREFIX}: {qty:,.0f}주 × {per_share:,.0f}원"
            + (_TAX_FREE if tax_free else _WITHHOLDING))


def memo_display(memo: str | None) -> str:
    """A stored ledger memo in the current UI language: the memos this module
    writes (MEMO_*, `schedule_memo`) are translated, anything else -- what the
    user typed, a statement's text -- is shown as stored."""
    if not memo:
        return ""
    fixed = {MEMO_RIGHTS: tr(MEMO_RIGHTS, "KIS rights"),
             MEMO_KIS_GAP: tr(MEMO_KIS_GAP, "Gap found by the KIS check"),
             MEMO_AUTO: tr(MEMO_AUTO, "Recorded automatically (KIS check)")}
    if memo in fixed:
        return fixed[memo]
    m = _SCHEDULE_MEMO_RE.match(memo)
    if m:
        tail = {_TAX_FREE: " (looks tax-free)", _WITHHOLDING: " - 15.4% withholding"}.get(m["tail"] or "", "")
        return tr(memo, f"Schedule estimate: {m['qty']} sh x {m['ps']} KRW{tail}{m['rest']}")
    return memo


def name_tickers(trades: list[dict]) -> dict[str, str]:
    """Company name -> ticker from the trade records (the ledger names its
    dividends by the statement's company name)."""
    out: dict[str, str] = {}
    for t in trades:
        name, ticker = (t.get("company") or "").strip(), (t.get("ticker") or "").strip()
        if name and ticker:
            out.setdefault(name, ticker)
    return out


def dividend_detail(flow: dict, rows: list[dict], trades: list[dict], ticker: str,
                    sessions=None) -> dict | None:
    """{"qty", "per_share"} of a ledger dividend (docs/ui.md 8.50), or None.

    The per-share amount is the schedule row whose pay day is nearest the
    ledger's (within DIVIDEND_MATCH_DAYS). The quantity is the one that gives
    the ledger amount to the won, after withholding or tax-free; failing that,
    the shares the trades held on the last cum-dividend day (cum_dividend_day,
    with the KRX open days `sessions` when given)."""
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
    qty = (held_qty(trades, ticker, cum_dividend_day(best["record_date"], sessions))
           if best.get("record_date") else 0.0)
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
    parts.append(memo_display(memo))
    return " · ".join(p for p in parts if p)


def _already_recorded(flows: list[dict], name: str, pay_date: str) -> bool:
    day = _dt.date.fromisoformat(pay_date)
    return any(f["kind"] == "dividend" and f.get("name") == name
               and abs((_dt.date.fromisoformat(f["date"]) - day).days) <= DIVIDEND_MATCH_DAYS for f in flows)


def expected_dividends(schedule: dict[str, list[dict]], trades: list[dict], flows: list[dict], *,
                       start: str, today: str, sessions=None) -> list[dict]:
    """Dividends paid from `start` to `today` that the ledger lacks, from the
    schedule (ticker -> data_fetcher.get_dividend_schedule_since rows): the shares
    held on the last cum-dividend day (T+2 settlement, cum_dividend_day) x the dividend
    per share, net of withholding. Each: {"date", "ticker", "name", "qty",
    "per_share", "gross", "amount", "basis": "schedule"}."""
    names = {t.get("ticker"): t.get("company") or t.get("ticker") for t in trades}
    out = []
    for ticker, rows in schedule.items():
        for row in rows:
            pay = row.get("pay_date") or ""
            if not pay or not start <= pay <= today or not row.get("per_share"):
                continue
            qty = held_qty(trades, ticker, cum_dividend_day(row["record_date"], sessions))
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
    """The stored memo of a suggested dividend: one language, never tr() (memo_display shows it)."""
    if d["basis"] == "rights":
        return MEMO_RIGHTS
    return schedule_memo(d["qty"], d["per_share"], d["amount"] == d["gross"])


def cma_interest_cap(cma_balance: float, days: int | None) -> float:
    """The most CMA interest a gap may be taken for (user decision
    2026-12-09): `cma_balance` (the ledger's) at CMA_INTEREST_MAX_RATE a year
    over `days` (None: CMA_INTEREST_DEFAULT_DAYS), at least CMA_INTEREST_FLOOR."""
    days = CMA_INTEREST_DEFAULT_DAYS if days is None else max(int(days), 1)
    return max(float(CMA_INTEREST_FLOOR), max(cma_balance, 0.0) * CMA_INTEREST_MAX_RATE * days / 365)


def cma_interest_days(flows: list[dict], today: str) -> int | None:
    """Days from the ledger's last CMA interest entry up to `today` (from its
    first CMA row when it has no interest yet); None without either. The rows
    are the ones `reconcile` counts (from KIS_START, not the Kiwoom ones)."""
    cma_rows = [f for f in flows if f["kind"] in CMA_SIGN and KIS_START <= f["date"] <= today
                and f.get("source") != KIWOOM_SOURCE]
    interest = [f["date"] for f in cma_rows if f["kind"] == "cma_interest"]
    since = max(interest) if interest else min((f["date"] for f in cma_rows), default=None)
    if since is None:
        return None
    try:
        return (_dt.date.fromisoformat(today) - _dt.date.fromisoformat(since)).days
    except ValueError:
        return None


def suggest(result: dict, date: str, dividends: list[dict] = (), cma_days: int | None = None) -> list[dict]:
    """Ledger rows that would close the gaps `reconcile` found, dated `date`
    (the user can change any of them before saving). Dividends found from
    KIS (`merge_dividends`) come first, each on its pay day, and their sum is
    taken out of the stock-account gap; when what is left is the withholding
    tax of a schedule estimate (give or take SMALL_GAP of interest), that
    dividend was tax-free and its gross amount is used.

    A stock-account gap and a CMA gap that offset each other (within
    TRANSFER_TOL of the CMA gap, or 1 KRW) are a transfer between the two
    (`to_cma` / `from_cma`; user decision 2026-12-09), not a withdrawal and
    CMA interest: the CMA gap is the amount moved and the few won left of
    the stock-account gap go through its own rule. A small remaining stock-account gap is deposit interest (a
    small negative one too, but `split_auto` never records that unasked), a
    larger one a deposit or withdrawal. A positive CMA gap up to
    `cma_interest_cap` (the ledger's CMA balance, `result["expected_cma"]`,
    over `cma_days` since the last CMA interest entry) is CMA interest, a
    larger one money put straight into the CMA, and a negative one of any
    size money taken straight out of it -- interest is never negative
    (review 2026-12-02)."""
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
    c = result.get("cma_gap")
    if g and c and (g > 0) != (c > 0) and abs(g + c) <= max(1.0, TRANSFER_TOL * abs(c)):
        # The CMA's gap is the amount moved; the few won the stock account
        # differs by stay with it (its own rule: interest at that size).
        out.append({"date": date, "kind": "to_cma" if c > 0 else "from_cma", "amount": abs(c)})
        g, c = g + c, 0
    if g:
        if abs(g) <= SMALL_GAP:
            out.append({"date": date, "kind": "interest", "amount": g})
        else:
            out.append({"date": date, "kind": "deposit" if g > 0 else "withdrawal", "amount": abs(g)})
    g = c
    if g:
        if 0 < g <= cma_interest_cap(float(result.get("expected_cma") or 0.0), cma_days):
            out.append({"date": date, "kind": "cma_interest", "amount": g})
        elif g > 0:
            out += [{"date": date, "kind": "deposit", "amount": g},
                    {"date": date, "kind": "to_cma", "amount": g}]
        else:
            out += [{"date": date, "kind": "from_cma", "amount": -g},
                    {"date": date, "kind": "withdrawal", "amount": -g}]
    for row in out:
        row.setdefault("memo", MEMO_KIS_GAP)       # stored: one language (memo_display)
        row["source"] = "kis_check"
    return out


# ---the KIS check as Trading History runs it (docs/ui.md 8.43) ---
AUTO_KINDS = ("interest", "cma_interest")


def check_proposals(result: dict, flows: list[dict], trades: list[dict], today: str,
                    sessions=None) -> tuple[dict, list[dict]]:
    """(reconcile's figures, the rows to offer) from a services/account.py fetch_kis_cash result:
    dividends from the account's rights, else from the schedule, then what is
    left of the gaps (`suggest`, the CMA interest bounded by the days since
    the ledger's last CMA interest entry). `sessions`: KRX open days for the
    schedule's cum-dividend days (cum_dividend_day); None reads the result's own
    "sessions", if the fetch put them there."""
    if sessions is None:
        sessions = result.get("sessions")
    check = reconcile(flows, trades, deposit=result.get("deposit", float("nan")),
                      cma=result.get("cma", float("nan")), today=today)
    dividends = merge_dividends(
        rights_dividends(result.get("rights") or [], trades, flows, start=KIS_START, today=today),
        expected_dividends(result.get("schedule") or {}, trades, flows, start=KIS_START, today=today,
                           sessions=sessions))
    return check, suggest(check, today, dividends, cma_interest_days(flows, today))


def split_auto(proposals: list[dict], dividends_known: bool = True) -> tuple[list[dict], list[dict]]:
    """(rows the unattended sync records itself, rows left for the user). Only
    interest is recorded unasked (user decision 2026-12-02): `suggest` calls a
    stock-account gap interest only up to SMALL_GAP and a CMA gap only up to
    `cma_interest_cap` (user decision 2026-12-09); deposits, withdrawals,
    transfers between the accounts and dividends change what the user owns
    or are estimates, so they wait. So does a negative "interest": money
    that left an account is not income, and recording it unasked would turn
    an unrecorded withdrawal into a loss (review 2026-12-02).

    With `dividends_known` False (the dividend lookup failed) the stock
    account's small gap may be a dividend, so its "interest" waits too; the
    CMA's interest is no dividend and is still recorded (review fable
    2026-12-13 money #5)."""
    def is_auto(p):
        if p["kind"] == "interest" and not dividends_known:
            return False
        return p["kind"] in AUTO_KINDS and float(p["amount"]) > 0
    auto = [dict(p, memo=MEMO_AUTO)
            for p in proposals if is_auto(p)]
    return auto, [p for p in proposals if not is_auto(p)]


def kis_check_key(row: dict) -> str:
    """The ledger ext_key of a KIS-check row: its day, kind, amount and name,
    so the same proposal saved twice (two windows, a check that ran again
    before the first was saved) is one row (code review 2026-12-09)."""
    return f"kis_check:{row['date']}:{row['kind']}:{round(float(row['amount']))}:{row.get('name') or ''}"


def kis_check_keys(rows: list[dict], taken) -> list[str]:
    """The ext_keys of KIS-check rows that a check on the current ledger
    still proposes (the unattended rows, or the confirm window's rows after
    `still_proposed`): `kis_check_key`, with ":2", ":3", ... when that key is
    already in the ledger (`taken`) or earlier in `rows`. Such a row is money
    the ledger does not explain yet -- a second deposit of the same amount on
    the same day is its own row (user decision 2026-12-12, "KIS 입금은 모두
    처리"); a row saved twice is kept out by `still_proposed`, not by the key."""
    used = set(taken)
    out = []
    for r in rows:
        base = kis_check_key(r)
        key, n = base, 1
        while key in used:
            n += 1
            key = f"{base}:{n}"
        used.add(key)
        out.append(key)
    return out


PROPOSED_KEY = "proposed"


def _ident(row: dict) -> tuple:
    return row["kind"], round(float(row["amount"])), row.get("name") or ""


def proposal_ident(row: dict) -> tuple:
    """(kind, amount, name) of the proposal a row came from: its own, or what
    `edited_proposal` kept when the user changed one of the three."""
    kept = row.get(PROPOSED_KEY)
    return tuple(kept) if kept else _ident(row)


def edited_proposal(row: dict, values: dict) -> dict:
    """`row` with the user's `values` over it. When the kind, the amount or
    the name changed, the row keeps what the check proposed under
    PROPOSED_KEY, so `still_proposed` goes on recognising it (code review
    2026-12-12: an edited row matched no fresh proposal and was dropped as
    "already in the ledger"); edited back, the key goes."""
    origin = proposal_ident(row)
    out = {k: v for k, v in dict(row, **values).items() if k != PROPOSED_KEY}
    if _ident(out) != origin:
        out[PROPOSED_KEY] = origin
    return out


def still_proposed(rows: list[dict], fresh: list[dict]) -> list[dict]:
    """The rows of an earlier check that a check on today's ledger still
    proposes (`fresh`, check_proposals' rows): matched one for one by kind,
    amount and name -- not by day, since a gap is dated the day it was found --
    of the proposal as it was offered (`proposal_ident`), so a row the user
    edited is still matched and returned with its edited values.
    A row the ledger now explains (recorded meanwhile, by hand or by another
    check) is dropped (code review 2026-12-09)."""
    pool = [_ident(p) for p in fresh]
    out = []
    for r in rows:
        k = proposal_ident(r)
        if k in pool:
            pool.remove(k)
            out.append(r)
    return out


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
