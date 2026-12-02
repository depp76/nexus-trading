"""data/kiwoom_statement.py — the cash entries of a Kiwoom (키움증권) account
statement PDF, for the Cash Flow tab's ledger (docs/ui.md 8.39).

The user traded at Kiwoom from 2025-02 to 2026-09 and keeps two password-
protected statements of that account (reports/KiwoomSecurities_*.pdf). Two
layouts exist and both are read:

* "종합 거래내역 조회" (2025): a record is five lines; the first is
  ``YYYY/MM/DD <거래번호> <적요명> [신용거래구분] <정산금액> ... <예수금잔고>``,
  the second ``KRW <거래종류> [종목명] <거래금액> ...``.
* "잔고 및 거래 명세서" (2026): a record is two lines; the first is
  ``YYYY/MM/DD [종목명] <수량> <거래금액> <수수료> <변제/연체합> <예수금>``,
  the second ``KRW|USD <거래구분> ...``.

Only money that moved in or out of the account, and the income it earned, is
kept: transfers in/out become deposits/withdrawals, 배당금입금 a dividend and
예탁금이용료 the deposit interest (its tax withholding a negative interest).
Trades, the 원화대용 KRW set-asides for US orders, FX settlement and USD rows
are internal to the account and skipped. Each record carries the KRW balance
after it, so `check_balances` can prove no amount was misread.

Korean literals here are the statement's own field values and must match it
verbatim (CLAUDE.md conventions, external-data exception).
"""
from __future__ import annotations

import re

# 적요 / 거래구분 -> ledger kind and sign. A 1-won transfer is the bank's
# account check (소액이체인증), not money put in: it is kept as "other".
_KINDS = {
    "이체입금(지급결제)": ("deposit", 1),
    "소액이체인증입금": ("other", 1),
    "이체출금": ("withdrawal", -1),
    "대체출금": ("withdrawal", -1),
    "배당금입금": ("dividend", 1),
    "예탁금이용료(이자)입금": ("interest", 1),
    "예탁금이용료이자세금출금": ("interest", -1),
}
# Entries that change the KRW balance without being a ledger entry; listed so
# the balance check can follow them (amount sign only).
_INTERNAL_SIGNS = {
    "장내매수": -1, "KOSDAQ매수": -1, "장내매도": 1, "KOSDAQ매도": 1,
    "원화대용지정출금": -1, "원화대용해지입금": 1, "환전정산입금": 1,
}
_DEPOSIT_MIN = 10        # a transfer below this is an account check, not a deposit

_DATE = r"(\d{4}/\d\d/\d\d)"
_NUM = r"(-?[\d,]+(?:\.\d+)?)"
# 2025 layout, first line of a record.
# The 적요명 and the optional 신용거래구분 are words, never numbers, which is
# what tells this layout from the 2026 one (whose first fields are numbers).
_WORD = r"[^\d\s,.-]\S*"
_RE_2025 = re.compile(rf"^{_DATE} (\d+) ({_WORD}) (?:{_WORD} )?{_NUM} .* {_NUM}$")
# 2026 layout, first line of a record (the name may be empty or have spaces).
_RE_2026 = re.compile(rf"^{_DATE} (.*?) ?{_NUM} {_NUM} {_NUM} {_NUM} {_NUM}$")


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _iso(date: str) -> str:
    return date.replace("/", "-")


def parse_statement_text(text: str, source: str) -> list[dict]:
    """Every KRW record of one statement, ledger entries and internal ones,
    in statement order: {"date", "kind", "amount", "name", "balance",
    "label", "ext_key"}. `kind` is None for an internal record; a ledger
    entry's amount is signed (+ into the account). `source` names the file
    in `ext_key` ("kiwoom:<source>:<date>:<n>"), which stays the same when
    the same file is read again, so an import can be repeated safely."""
    lines = text.splitlines()
    out: list[dict] = []
    per_day: dict[str, int] = {}
    for i, line in enumerate(lines):
        nxt = lines[i + 1].split() if i + 1 < len(lines) else []
        m = _RE_2025.match(line)
        if m and nxt[:1] == ["KRW"]:
            date, label, amount, balance = m.group(1), m.group(3), _num(m.group(4)), _num(m.group(5))
            name = nxt[2] if label == "배당금입금" and len(nxt) > 2 and not _is_number(nxt[2]) else ""
        else:
            m = _RE_2026.match(line)
            if not m or nxt[:1] not in (["KRW"], ["USD"]) or len(nxt) < 2:
                continue
            # A USD row is internal, but its first line still carries the KRW
            # balance, which the balance check needs to follow.
            date, label = m.group(1), nxt[1] if nxt[0] == "KRW" else "USD:" + nxt[1]
            if label in ("USD:매수", "USD:매도"):
                continue      # a US stock trade: its balance field is not the KRW balance
            name, amount, balance = m.group(2).strip(), _num(m.group(4)), _num(m.group(7))
            if name in ("0",):
                name = ""
            # This layout shows income before tax; the second line's 소득/주민세
            # (its sixth field) is what was withheld, the account got the rest.
            if label in ("배당금입금", "예탁금이용료(이자)입금") and len(nxt) > 5 and _is_number(nxt[5]):
                amount -= _num(nxt[5])
        iso = _iso(date)
        per_day[iso] = per_day.get(iso, 0) + 1
        kind, sign = _KINDS.get(label, (None, _INTERNAL_SIGNS.get(label, 0)))
        if kind == "deposit" and amount < _DEPOSIT_MIN:
            kind = "other"
        out.append({"date": iso, "kind": kind, "amount": sign * amount, "name": name if kind == "dividend" else "",
                    "balance": balance, "label": label,
                    "ext_key": f"kiwoom:{source}:{iso}:{per_day[iso]}"})
    return out


def _is_number(token: str) -> bool:
    return re.fullmatch(r"-?[\d,]+(?:\.\d+)?", token) is not None


def check_balances(records: list[dict]) -> list[dict]:
    """The ledger entries whose amount does not explain the KRW balance
    change from the record before (empty when every one does). Only
    consecutive records are compared, so a gap the statement does not show
    (USD rows, a page break) cannot raise a false alarm on its own."""
    bad = []
    for prev, rec in zip(records, records[1:]):
        if rec["kind"] is None:
            continue
        if abs(prev["balance"] + rec["amount"] - rec["balance"]) > 0.5:
            bad.append(rec)
    return bad


def ledger_entries(records: list[dict]) -> list[dict]:
    """The records that belong in the cash-flow ledger, as trade_db rows:
    a deposit or withdrawal amount is unsigned (its kind is the direction),
    an income amount keeps its sign (a tax withholding is negative)."""
    out = []
    for r in records:
        if r["kind"] is None:
            continue
        amount = abs(r["amount"]) if r["kind"] in ("deposit", "withdrawal") else r["amount"]
        memo = r["label"] if r["kind"] == "other" or r["amount"] < 0 and r["kind"] != "withdrawal" else ""
        out.append({"date": r["date"], "kind": r["kind"], "amount": amount, "name": r["name"],
                    "memo": memo, "source": "kiwoom", "ext_key": r["ext_key"]})
    return out


def read_pdf_text(path: str, password: str) -> str:
    """The text of a (password-protected) statement PDF. pdfplumber is a
    dev dependency (requirements-dev.txt): only the one-time import tool
    calls this, never the app."""
    import pdfplumber   # lazy: not a runtime dependency
    with pdfplumber.open(path, password=password) as pdf:
        return "\n".join((page.extract_text() or "") for page in pdf.pages)
