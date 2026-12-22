"""services/assets.py — Total Asset without Qt (web migration step 3, roadmap 4-1,
2026-12-17): what ui/assets_tab.py and its ledger windows do between a computed
result and the screen, for the web server.

- the closed weeks (docs/ui.md 8.59): save_new_snapshots, fill_snapshot_accrued,
  snapshot_changes / accept_snapshot_diffs (the 마감 갱신 button);
- assets_view: the weekly table's rows with their notes, the P/L breakdown and
  the corner's texts, ready to draw;
- the 입출금 장부 (8.39): ledger_view, check_cash_flow (CashFlowDialog's rules),
  parse_amount;
- the KIS cash check (8.43): evaluate_cash_check, cash_rows_still_proposed,
  save_cash_rows -- TradingRecordTab's _show_cash_check / _still_proposed /
  _save_cash_rows.

The maths is portfolio.assets_calc / cash_flow_calc, unchanged. Every write goes
through trade_db. When a rule of ui/assets_tab.py or its dialogs changes before
they are retired, change it here too. The language switch does not reload this
module: tr() is called inside functions only.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import re
import sqlite3

import trade_db
from i18n import tr
from portfolio.assets_calc import (
    PL_BEFORE, PL_MONTH_START, PL_PARTS, TABLE_BASE, build, snapshot_of, week_closed, week_key,
)
from portfolio.cash_flow_calc import (
    INCOME_KINDS, PROPOSED_KEY, check_proposals, check_summary, dividend_detail, kis_check_key, kis_check_keys,
    ledger_memo, name_tickers, replay, split_auto, still_proposed,
)

logger = logging.getLogger(__name__)


# --- the result ---------------------------------------------------------------
def built_result(inputs: dict, today: str) -> dict:
    """The result AssetInputsJob built for `today`, or one built here when it built
    none or for another day (a run across midnight): TradingRecordTab._show_inputs."""
    built, built_for = inputs.get("built") or (None, None)
    return built if built is not None and built_for == today else build(inputs, today)


def same_result(a: dict, b: dict) -> bool:
    """True when two results show the same numbers (an update that found nothing new)."""
    keys = ("weekly", "summary", "breakdown", "missing", "fx_source", "snapshot_diffs")
    return all(a.get(k) == b.get(k) for k in keys)


def calendar_gap_note(result: dict) -> str:
    """The text for a result whose trading calendar is missing or short
    (assets_calc.calendar_gaps); "" when it is whole."""
    if result.get("kospi_missing"):
        return tr("KOSPI 일봉을 읽지 못함: 평가일이 기록이 있는 날뿐이라 마감 저장 · 비교를 건너뜀",
                  "KOSPI daily history is missing: only days with a record are valued, "
                  "closed weeks are neither saved nor compared")
    n = len(result.get("calendar_gaps") or [])
    if not n:
        return ""
    return tr(f"KOSPI 거래일이 빠진 마감 주 {n}개는 저장 · 비교를 건너뜀",
              f"{n} closed week(s) without their KOSPI sessions are neither saved nor compared")


# --- closed weeks (docs/ui.md 8.59) ---------------------------------------------
def save_new_snapshots(result: dict, known: dict) -> bool:
    """Save the snapshots of weeks that closed since the last run; True when one
    was saved. `known` are the snapshots of the result shown before: a week saved
    already (the job read the table before that save) keeps its saved snapshot.
    A failed write is logged; the next run tries again."""
    new = result.get("snapshot_new") or []
    if not new:
        return False
    snapshots = result.setdefault("snapshots", {})
    snapshots.update({k: v for k, v in known.items() if k not in snapshots})
    news = [snap for snap in new if snap["week"] not in known]
    result["snapshot_new"] = []
    if not news:
        return False
    try:
        saved_at = trade_db.save_weekly_snapshots(news)
    except sqlite3.Error:
        logger.error("weekly snapshots could not be saved", exc_info=True)
        return False
    for snap in news:
        snapshots[snap["week"]] = dict(snap, saved_at=saved_at)
    logger.info("closed %d week(s): %s", len(news), ", ".join(s["week"] for s in news))
    return True


def fill_snapshot_accrued(result: dict) -> None:
    """Give the snapshots saved before the `accrued` column the accrued deposit
    interest of their row (assets_calc.snapshot_accrued), so a later interest
    payment is not a difference. A failed write is logged; the next run tries again."""
    accrued = result.get("snapshot_accrued") or {}
    if not accrued:
        return
    try:
        trade_db.fill_snapshot_accrued(accrued)
    except sqlite3.Error:
        logger.error("weekly snapshots' accrued interest could not be saved", exc_info=True)
        return
    snapshots = result.get("snapshots") or {}
    for week, value in accrued.items():
        if week in snapshots and snapshots[week].get("accrued") is None:
            snapshots[week] = dict(snapshots[week], accrued=value)
    result["snapshot_accrued"] = {}


def snapshot_changes(result: dict) -> list[tuple]:
    """(week, the saved snapshot, the row now) of every closed week that differs."""
    diffs = result.get("snapshot_diffs") or {}
    rows = {week_key(w["date"]): w for w in result.get("weekly") or []}
    return [(k, diffs[k], rows[k]) for k in sorted(diffs) if k in rows]


def snapshot_token(result: dict | None) -> str:
    """What the 마감 갱신 window showed, as one short text: every differing week with its
    saved and current values. The page sends it back, and a result whose differences
    changed meanwhile is refused (code review/codex.md 2026-12-17 P0: a week recomputed
    while the window was open was closed at a value the user never saw)."""
    if result is None:
        return ""
    shown = [[k, snap, snapshot_of(now)] for k, snap, now in snapshot_changes(result)]
    text = json.dumps(shown, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def accept_snapshot_diffs(result: dict, weeks: list[str] | None = None,
                          token: str | None = None) -> tuple[int, dict | None]:
    """Save the current values of the closed weeks that differ as their snapshots
    (the 마감 갱신 button, after the user confirmed); `weeks` limits it to the ones
    the user was shown, `token` (snapshot_token of what was shown) refuses a result
    that changed since (LookupError, nothing saved). `result` is not changed: returns
    (how many were saved, {"snapshots", "snapshot_diffs"} -- new dicts for the caller
    to put in place, None when nothing was saved); sqlite3.Error when the write failed."""
    if token is not None and token != snapshot_token(result):
        raise LookupError("the closed weeks' differences changed")
    changed = [c for c in snapshot_changes(result) if weeks is None or c[0] in weeks]
    if not changed:
        return 0, None
    saved_at = trade_db.save_weekly_snapshots([snapshot_of(now) for _k, _s, now in changed])
    snapshots = dict(result.get("snapshots") or {})
    diffs = dict(result.get("snapshot_diffs") or {})
    for k, _snap, now in changed:
        snapshots[k] = dict(snapshot_of(now), saved_at=saved_at)
        diffs.pop(k, None)
    return len(changed), {"snapshots": snapshots, "snapshot_diffs": diffs}


# --- the screen -------------------------------------------------------------------
def _week_note(result: dict, w: dict) -> tuple[str, dict | None]:
    """(tooltip of the row's date, the snapshot it differs from or None)."""
    if w.get("lead"):
        return tr("장부 첫 기록 전의 주: 자산 0, TWR 0% (누적은 2025년 1주차 기준)",
                  "A week before the ledger's first entry: no assets, TWR 0% (cumulative from 2025-W01)"), None
    today = result.get("today") or _dt.date.today().isoformat()
    if not week_closed(w["date"], today):
        return tr("진행 중인 주: 실시간 값 (토 ~ 금, 금요일 다음 월요일에 마감)",
                  "Open week: live values (Sat to Fri, closed the Monday after its Friday)"), None
    key = week_key(w["date"])
    snap = (result.get("snapshots") or {}).get(key)
    if w.get("calendar_gap"):
        return tr("마감한 주, KOSPI 거래일을 읽지 못해 이 행은 주의 마지막 거래일이 아닐 수 있음: 저장 · 비교하지 않음",
                  "Closed week, but its KOSPI sessions are missing, so this row may not be the week's "
                  "last session: neither saved nor compared"), None
    if w.get("close_fallback"):
        return tr("마감한 주, 대체 종가로 평가해 이 값은 임시 값: 저장 · 비교하지 않음 (원래 종가가 들어오면 다시 계산)",
                  "Closed week valued at stand-in closes, so a provisional value: neither saved nor compared "
                  "(recomputed once the regular closes are in)"), None
    if snap is None:
        return tr("마감한 주, 아직 저장 전 (시세 없는 종목 또는 환율 대체가 풀리면 저장)",
                  "Closed week, not saved yet (saved once every price and the base rate are in)"), None
    when = str(snap.get("saved_at", ""))[:10]
    diff = (result.get("snapshot_diffs") or {}).get(key)
    if diff is None:
        return tr(f"마감 값 ({when} 저장)과 같음", f"Same as the closed value (saved {when})"), None
    return tr(f"마감 값 ({when} 저장)과 다름", f"Differs from the closed value (saved {when})"), diff


_ROW_KEYS = ("date", "kospi", "kospi_week", "kospi_cum", "total", "week_flow", "week_pl", "week_twr", "cum_pl",
             "twr", "excess", "stocks", "cash", "cma", "withdrawal", "principal", "principal_usd", "fx")


def _month_label(month: str) -> str:
    if month == PL_BEFORE:
        year = PL_MONTH_START[:4]
        return tr(f"{year}년 이전", f"Before {year}")
    return month


def assets_view(result: dict | None) -> dict | None:
    """Everything the web Total Asset screen draws from a result: the weekly rows
    (newest last, as computed; each with its date's note and, when its closed value
    differs, the warning tooltip), the P/L breakdown (전체 first, then the newest
    month down) and by stock, the corner's rate label and the 마감 갱신 list."""
    if result is None:
        return None
    rows = result.get("table")
    if rows is None:
        rows = [*(result.get("lead_weeks") or []), *(result.get("weekly") or [])]
    gap_weeks = set(result.get("calendar_gaps") or [])
    table = []
    for w in rows:
        note, snap = _week_note(result, w)
        row = {k: w.get(k) for k in _ROW_KEYS}
        row.update(lead=bool(w.get("lead")), note=note, diff_tip="",
                   warn=week_key(w["date"]) in gap_weeks and not w.get("lead"))
        if snap is not None:
            row["warn"] = True
            row["diff_tip"] = tr(
                f"마감 값 {snap['total']:,.0f} · 지금 계산 {w['total']:,.0f} · 차이 {w['total'] - snap['total']:+,.0f}\n"
                f"원금: 마감 {snap['principal']:,.0f} · 지금 {w['principal']:,.0f}",
                f"Closed {snap['total']:,.0f} · now {w['total']:,.0f} · diff {w['total'] - snap['total']:+,.0f}\n"
                f"Principal: closed {snap['principal']:,.0f} · now {w['principal']:,.0f}")
        table.append(row)
    b = result.get("breakdown") or {}
    months = []
    if b:
        months = [dict(b["total"], label=tr("전체", "All"), total_row=True)] + [
            dict(r, label=_month_label(r["month"]), total_row=False) for r in reversed(b["months"])]
    s = result.get("summary") or {}
    fx = s.get("fx")
    rate_name = "USD/KRW (Yahoo): " if result.get("fx_source") == "yahoo" else tr("매매기준율: ", "USD/KRW base rate: ")
    missing = result.get("missing") or []
    before = _month_label(PL_BEFORE)
    return {
        "today": result.get("today"), "table": table, "months": months, "parts": list(PL_PARTS),
        "stocks": list(b.get("stocks") or []),
        "rate_label": rate_name + (f"{fx:,.1f}" if fx else "-"),
        "base_tip": tr(f"2025년 1주차 기준 ({TABLE_BASE} 종가 대비)", f"From 2025-W01 (against the {TABLE_BASE} close)"),
        "pl_tip": tr(
            "총 손익(총자산 − 원금) = 실현 손익 + 평가 손익 + 배당 + 이자 + 기타. "
            f"{PL_MONTH_START}부터 한 달에 한 행: 실현 손익은 매도한 달, 배당·이자는 장부 날짜의 달, "
            "평가 손익은 그달 동안의 증감(이번 달은 오늘까지). "
            f"그 전의 기록이 있으면 '{before}' 한 행. 원화 기준.",
            "Total P/L (total − principal) = realized + unrealized + dividends + interest + other. "
            f"One row per month from {PL_MONTH_START}: realized P/L in the month of the sale, income in the month "
            "of its ledger date, unrealized P/L as its change over the month (this month: up to today). "
            f"Earlier records, if any, are one '{before}' row. In KRW."),
        "diffs": [{"week": k, "date": now["date"], "saved": snap["total"], "now": now["total"]}
                  for k, snap, now in snapshot_changes(result)],
        "diffs_token": snapshot_token(result),
        "missing": missing,
        "note": " · ".join(t for t in (
            tr(f"시세 · 환율 없는 보유 종목 {len(missing)}개는 매입가로 평가 ({', '.join(missing)})",
               f"{len(missing)} held tickers without a price or FX rate valued at cost ({', '.join(missing)})")
            if missing else "", calendar_gap_note(result)) if t),
    }


# --- the 입출금 장부 (docs/ui.md 8.39) -------------------------------------------
def kind_labels() -> dict:
    """ui/dialogs/cash_flow.py KIND_LABELS."""
    return {"deposit": tr("입금", "Deposit"), "withdrawal": tr("출금", "Withdrawal"),
            "to_cma": tr("주식→CMA", "Stock→CMA"), "from_cma": tr("CMA→주식", "CMA→Stock"),
            "dividend": tr("배당", "Dividend"), "interest": tr("예탁금 이자", "Deposit Interest"),
            "cma_interest": tr("CMA 이자", "CMA Interest"), "other": tr("기타", "Other")}


# A typed amount: digits with an optional sign and decimal part. float() alone
# also takes "1e9", "inf" and "nan" (review_codex.md #6; code review
# 2026-12-12 P2: exponent notation turned a typo into a huge amount).
# Commas only as thousands separators: stripping every comma first read "12,50"
# as 1250 and "1,2,3" as 123 (code review/codex.md 2026-12-19).
_AMOUNT_RE = re.compile(r"-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?")

# The earliest date a ledger row may carry: Total Asset subtracts days from the
# first row, and 0001-01-01 minus 10 days raised OverflowError (codex.md 2026-12-19).
MIN_DATE = "1900-01-01"


def _finite(value) -> float | None:
    """A JSON number as a finite float, else None (an int too large for a float too)."""
    try:
        v = float(value)
    except OverflowError:
        return None
    return v if math.isfinite(v) else None


def parse_amount(text: str) -> float | None:
    """The typed total ("1,234,567", "-12.5") as a finite float, else None."""
    raw = str(text).strip()
    if not _AMOUNT_RE.fullmatch(raw):
        return None
    return _finite(raw.replace(",", ""))


def check_cash_flow(values: dict, today: str) -> tuple[dict | None, str]:
    """(the row to save, "") or (None, why not): CashFlowDialog's rules for a typed
    entry -- a real date not after today, a non-zero amount, a positive one for a
    money movement. `values` is {"date", "kind", "amount" (text or number), "name", "memo"}."""
    try:
        date = _dt.date.fromisoformat(str(values.get("date") or "")).isoformat()
    except ValueError:
        return None, tr("날짜를 YYYY-MM-DD로 입력하세요.", "Enter the date as YYYY-MM-DD.")
    # A ledger row records money that moved: never after today (code review 2026-12-12 P2).
    if date > today:
        return None, tr("날짜는 오늘까지만 입력할 수 있습니다.", "The date cannot be after today.")
    if date < MIN_DATE:
        return None, tr(f"날짜는 {MIN_DATE} 이후로 입력하세요.", f"The date cannot be before {MIN_DATE}.")
    kind = values.get("kind")
    if kind not in trade_db.CASH_FLOW_KINDS:
        return None, tr("종류를 고르세요.", "Pick a kind.")
    raw = values.get("amount")
    if isinstance(raw, bool):
        amount = None
    elif isinstance(raw, (int, float)):
        amount = _finite(raw)         # 10**400 raised OverflowError -> 500 (codex.md 2026-12-19)
    else:
        amount = parse_amount(raw or "")
    if amount is None or amount == 0:
        return None, tr("금액을 입력하세요.", "Enter an amount.")
    if kind in trade_db.CASH_FLOW_MOVES and amount < 0:
        return None, tr("입금·출금·CMA 이동은 양수로 입력합니다 (종류가 방향입니다).",
                        "A deposit, withdrawal or CMA move is positive (the kind is the direction).")
    return {"date": date, "kind": kind, "amount": amount, "name": str(values.get("name") or "").strip(),
            "memo": str(values.get("memo") or "").strip()}, ""


def ledger_dividend_days(flows: list[dict], trades: list[dict]) -> dict[str, list[str]]:
    """ticker -> the pay days of the ledger's dividends that name a traded stock
    (what fetch_dividend_schedules is asked for)."""
    tickers = name_tickers(trades)
    out: dict[str, list[str]] = {}
    for f in flows:
        ticker = tickers.get((f.get("name") or "").strip()) if f["kind"] == "dividend" else None
        if ticker:
            out.setdefault(ticker, []).append(f["date"])
    return out


def ledger_view(schedule: dict | None = None) -> dict:
    """The 입출금 장부 window: the rows newest first with the running 원금 / 출금 누계 /
    CMA 투입금 (cash_flow_calc.replay) and the memo cell's text, and the totals for
    its KPI strip. `schedule` (ticker -> KIS dividend schedule rows) adds the
    shares x per-share detail to a dividend's memo (8.50). sqlite3.Error when the
    ledger cannot be read; unreadable trades only lose the dividend details."""
    flows = trade_db.load_cash_flows()
    try:
        trades = trade_db.load_all_trades()
    except sqlite3.Error:
        logger.warning("Cash ledger: trades unreadable, dividend details skipped", exc_info=True)
        trades = []
    tickers = name_tickers(trades)
    schedule = schedule or {}
    labels = kind_labels()
    rows, totals = replay(flows)
    out = []
    for row in reversed(rows):
        detail = None
        if row["kind"] == "dividend":
            ticker = tickers.get((row.get("name") or "").strip())
            if ticker and ticker in schedule:
                detail = dividend_detail(row, schedule[ticker], trades, ticker)
        out.append({"id": row["id"], "date": row["date"], "kind": row["kind"],
                    "kind_label": labels.get(row["kind"], row["kind"]), "amount": row["amount"],
                    "signed": row["kind"] in INCOME_KINDS, "principal": row["principal"],
                    "withdrawal_total": row["withdrawal_total"], "cma_principal": row["cma_principal"],
                    "name": row.get("name") or "", "memo": row.get("memo") or "",
                    "memo_text": ledger_memo(row, detail)})
    return {"rows": out, "totals": totals, "count": len(flows),
            "kinds": [{"key": k, "label": labels[k], "move": k in trade_db.CASH_FLOW_MOVES}
                      for k in trade_db.CASH_FLOW_KINDS],
            "dividend_days": ledger_dividend_days(flows, trades)}


# --- the KIS cash check (docs/ui.md 8.43) -----------------------------------------
def save_cash_rows(rows: list[dict], checked: bool = False) -> int:
    """Add rows to the ledger; returns how many were added (sqlite3.Error / ValueError
    when the save failed).

    `checked`: a check on the current ledger still proposes every row (the
    unattended rows, the confirm window's rows after `still_proposed`), so each is
    money the ledger does not explain yet -- a KIS-check row whose key is in the
    ledger already gets the next ":2", ":3" key and is added
    (cash_flow_calc.kis_check_keys; user decision 2026-12-12). Unchecked, a
    KIS-check row's key is what it is, and one already in the ledger is not added
    again (trade_db.add_cash_flows skips a known key)."""
    if not rows:
        return 0
    rows = [dict({k: v for k, v in r.items() if k != PROPOSED_KEY},
                 source=r.get("source") or "kis_check") for r in rows]
    kis = [r for r in rows if r["source"] == "kis_check" and not r.get("ext_key")]
    if checked and kis:
        taken = {f.get("ext_key") for f in trade_db.load_cash_flows() if f.get("ext_key")}
        keys = kis_check_keys(kis, taken)
    else:
        keys = [kis_check_key(r) for r in kis]
    for r, key in zip(kis, keys):
        r["ext_key"] = key
    return trade_db.add_cash_flows([dict(r, ext_key=r.get("ext_key") or None) for r in rows])


def ledger_inputs() -> tuple:
    """What a cash check compares the KIS balances with: the ledger and the trades as they
    are now. Two of them differ when either was written in between. sqlite3.Error when the
    DB cannot be read."""
    return trade_db.load_cash_flows(), trade_db.load_all_trades()


def evaluate_cash_check(kis_result: dict, today: str) -> dict:
    """A fetch_kis_cash result against the ledger and the trades
    (TradingRecordTab._show_cash_check): {"summary", "pending" (the rows left for
    the user), "saved" (interest rows an unattended check recorded itself)}.
    sqlite3.Error when the DB cannot be read or the unattended rows not saved."""
    flows, trades = ledger_inputs()
    check, proposals = check_proposals(kis_result, flows, trades, today)
    if kis_result.get("dividend_error"):
        logger.warning("Cash check: dividend lookup failed: %s", kis_result["dividend_error"])
    saved = 0
    if kis_result.get("auto"):
        auto, proposals = split_auto(proposals, dividends_known=not kis_result.get("dividend_error"))
        saved = save_cash_rows(auto, checked=True)       # proposed by the ledger just read
    return {"summary": check_summary(kis_result, check), "pending": proposals, "saved": saved}


def cash_rows_still_proposed(rows: list[dict], kis_result: dict | None, today: str) -> list[dict]:
    """The rows a check on the current ledger still proposes, with the balances of
    the check that offered them (code review 2026-12-09: the ledger may have
    changed while they waited). Rows of a check whose balances are not known are
    kept. sqlite3.Error when the DB cannot be read."""
    if not rows or kis_result is None:
        return list(rows)
    flows, trades = trade_db.load_cash_flows(), trade_db.load_all_trades()
    _check, fresh = check_proposals(kis_result, flows, trades, today)
    return still_proposed(rows, fresh)
