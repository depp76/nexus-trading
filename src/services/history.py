"""services/history.py — Trading History without Qt (roadmap 4-1 step 3, 2026-12-17).

`HistoryBook` is what ui/history_tab.py TradingHistoryTab keeps between its
widgets: the open and closed lots as loaded from the trades table, their split
factors (docs/ui.md 8.58, 8.143), the quotes a price fetch brought, the stock
account's figures and the KIS import plan. The web server's HistoryState
(server/history_state.py) holds one; the desktop tab still has its own copy of
these steps until it is removed, so a rule changed there changes here too.

`check_new_trade` is TradeEntryDialog's field rules for 거래 추가 (a trade the
KIS 조회 cannot bring, e.g. a US stock). Trades are never edited or deleted
(docs/ui.md 8.54): nothing here does either.

No PyQt, no matplotlib, nothing from `ui` or `threads`; tr() inside functions only.
"""
from __future__ import annotations

import datetime as _dt
import logging
import math
import re

import trade_db
from data_fetcher import is_kr_code
from i18n import tr
from portfolio.cash_flow_calc import KIS_START
from portfolio.history_calc import compute_pl_fields, opportunity_pct, summarize_positions
from portfolio.kis_sync import plan_kis_import
from portfolio.split_calc import kis_split_corrections, recorded, set_split
from services.account import PositionPriceJob

logger = logging.getLogger(__name__)

KIS_FIRST_LOOKBACK_DAYS = 89          # the first KIS 조회 asks this far back (KIS's own limit is 90 days)
QUOTE_FIELDS = ("curr_price", "wk1", "wk2", "mth1")
MARKETS = ("KOSPI", "KOSDAQ", "US")   # 거래 추가's choices (one US choice, user decision 2026-11-15)

# What a row of the web table carries (the record's own fields; the cells are drawn from them).
ROW_FIELDS = ("id", "orig_key", "company", "market", "ticker", "buy_date", "buy_price", "qty", "buy_amount",
              "sell_date", "days_held", "sell_price", "sell_qty", "sell_amount", "pl", "pl_pct",
              "curr_days", "curr_price", "curr_pl", "curr_pl_pct", "wk1", "wk2", "mth1",
              "split", "recorded_qty", "recorded_price")


def is_quote(price) -> bool:
    """A usable quote: a finite number above 0 (a failed quote is 0 or NaN)."""
    return isinstance(price, (int, float)) and math.isfinite(price) and price > 0


def _is_closed(rec: dict) -> bool:
    return bool(rec.get("sell_date") or rec.get("sell_price"))


def _buy_order_key(rec: dict) -> tuple:
    rid = rec.get("id")
    return (rec.get("buy_date", ""), rid if isinstance(rid, int) else 0)


class HistoryBook:
    """The lots and what is known about them. Not thread-safe: its owner locks."""

    def __init__(self):
        self.open: list[dict] = []
        self.closed: list[dict] = []
        self.kis_splits: dict = {}      # orig_key -> factor the KIS balance settled (trade_splits)
        self.price_splits: dict = {}    # orig_key -> factor the price test found (open lots)
        self.sell_splits: dict = {}     # orig_key -> a sold lot's factor on its sell day (8.143)

    # --- loading ---
    def load(self, trades: list[dict], kis_splits: dict | None = None) -> None:
        """Replace the lots with the trades table's rows (TradingHistoryTab.load_from_db).
        The quotes the replaced records held are handed over, so the figures do not
        fall back to cost until the next price fetch answers."""
        if kis_splits is not None:
            self.kis_splits = dict(kis_splits)
        quotes = self._quotes_by_key()
        self.open, self.closed = [], []
        for rec in trades:
            compute_pl_fields(rec)
            rec.update(quotes.get(rec.get("orig_key"), {}))
            if _is_closed(rec):
                sell_price = rec.get("sell_price", 0.0)
                if rec.get("orig_key") in self.sell_splits:
                    rec["sell_split"] = self.sell_splits[rec["orig_key"]]
                if is_quote(rec.get("curr_price", 0.0)) and sell_price > 0:
                    rec["curr_pl_pct"] = opportunity_pct(rec["curr_price"], sell_price, rec.get("sell_split", 1.0))
                self.closed.append(rec)
            else:
                self.open.append(rec)
                factor = self.split_of(rec)
                if factor != 1.0:
                    set_split(rec, factor)

    def _quotes_by_key(self) -> dict:
        out: dict = {}
        for rec in self.open + self.closed:
            key = rec.get("orig_key")
            fields = {f: rec[f] for f in QUOTE_FIELDS if f in rec and (
                is_quote(rec[f]) if f == "curr_price" else rec[f])}
            if key is not None and fields:
                out[key] = fields
        return out

    def split_of(self, rec: dict) -> float:
        """An open lot's split factor: KIS's, else the price test's, else 1 (8.58)."""
        key = rec.get("orig_key")
        if key in self.kis_splits:
            return self.kis_splits[key]
        return self.price_splits.get(key, 1.0)

    # --- the full price fetch ---
    def price_job(self, today: _dt.date) -> tuple[PositionPriceJob | None, list]:
        """(the job that reads every lot's price, what each of its inputs was) --
        TradingHistoryTab._start_price_fetch. (None, []) without lots."""
        if not self.open and not self.closed:
            return None, []
        names, tickers, markets, prices, qtys, amounts = [], [], [], [], [], []
        is_open, skip, days, check = [], [], [], []
        for r in self.closed:
            since = 0
            if r.get("sell_date"):
                try:
                    since = (today - _dt.date.fromisoformat(r["sell_date"][:10])).days
                except (ValueError, TypeError):
                    logger.debug("bad sell_date %r", r.get("sell_date"))
            names.append(r["company"])
            tickers.append(r.get("ticker", ""))
            markets.append(r.get("market", ""))
            skip.append(since > 30)
            # The sale is tested against its day's close for a split since (8.143).
            prices.append(r.get("sell_price", 0.0))
            days.append(r.get("sell_date", ""))
            check.append(bool(r.get("sell_date")) and r.get("sell_price", 0.0) > 0)
            qtys.append(0)
            amounts.append(0)
            is_open.append(False)
        for r in self.open:
            names.append(r["company"])
            tickers.append(r.get("ticker", ""))
            markets.append(r.get("market", ""))
            skip.append(False)
            prices.append(r.get("recorded_price", r["buy_price"]))
            days.append(r.get("buy_date", ""))
            check.append(r.get("orig_key") not in self.kis_splits)
            qtys.append(r["qty"])
            amounts.append(r["buy_amount"])
            is_open.append(True)
        request = [(r, r.get("company"), r.get("ticker", "")) for r in self.closed + self.open]
        job = PositionPriceJob(names, tickers, markets, prices, qtys, amounts, is_open, skip,
                               buy_dates=days, split_check=check)
        return job, request

    def apply_prices(self, results: list, request: list) -> bool:
        """Put a price job's results on the records its inputs came from
        (TradingHistoryTab._on_prices_ready): a record no longer listed, or whose
        company or ticker changed since, is skipped. True when something was applied."""
        closed_ids = {id(r) for r in self.closed}
        open_ids = {id(r) for r in self.open}
        updated = False
        for res in results:
            idx = res["index"]
            if not 0 <= idx < len(request):
                continue
            rec, company, ticker = request[idx]
            if rec.get("company") != company or rec.get("ticker", "") != ticker:
                continue
            is_closed = id(rec) in closed_ids
            if not is_closed and id(rec) not in open_ids:
                continue
            for field, key in (("ticker", "ticker"), ("market", "market"), ("name", "company")):
                if res.get(field):
                    rec[key] = res[field]
            if is_closed and "split" in res:
                self.sell_splits[rec.get("orig_key")] = rec["sell_split"] = res["split"]
            if not is_closed and "split" in res and rec.get("orig_key") not in self.kis_splits:
                self.price_splits[rec.get("orig_key")] = res["split"]
                if res["split"] != rec.get("split", 1.0):
                    set_split(rec, res["split"])
            curr_price = res.get("curr_price", 0.0)
            # A failed quote (0) keeps the price the record already has.
            if curr_price > 0:
                rec["curr_price"] = curr_price
            if is_closed and is_quote(rec.get("curr_price", 0.0)):
                sell_price = rec.get("sell_price", 0.0)
                if sell_price > 0:
                    rec["curr_pl_pct"] = opportunity_pct(rec["curr_price"], sell_price, rec.get("sell_split", 1.0))
            for key in ("wk1", "wk2", "mth1"):
                if res.get(key, 0.0) != 0.0:
                    rec[key] = res[key]
            updated = True
        return updated

    # --- the minute's quotes ---
    def realtime_tickers(self) -> tuple[list, list]:
        """(KR tickers, US tickers) of the open lots and the lots sold within 30 days."""
        kr, us = set(), set()
        for r in self.open + [c for c in self.closed if c.get("curr_days", 999) <= 30]:
            ticker = r.get("ticker")
            if not ticker:
                continue
            if r.get("market", "") in ("KOSPI", "KOSDAQ") or is_kr_code(ticker):
                kr.add(ticker)
            else:
                us.add(ticker)
        return sorted(kr), sorted(us)

    def apply_realtime(self, prices: dict) -> bool:
        """TradingHistoryTab._on_realtime_prices_fetched: a 0 / NaN is no quote."""
        updated = False
        for r in self.open:
            new = prices.get(r.get("ticker", ""))
            if is_quote(new) and r.get("curr_price", 0.0) != new:
                r["curr_price"] = new
                updated = True
        for r in self.closed:
            if r.get("curr_days", 999) > 30:
                continue
            new = prices.get(r.get("ticker", ""))
            if is_quote(new) and r.get("curr_price", 0.0) != new:
                r["curr_price"] = new
                if r.get("sell_price", 0.0) > 0:
                    r["curr_pl_pct"] = opportunity_pct(new, r["sell_price"], r.get("sell_split", 1.0))
                updated = True
        return updated

    # --- the screen ---
    def held_tickers(self) -> list:
        return sorted({str(r.get("ticker") or "").strip().upper() for r in self.open} - {""})

    def summary(self, deposit: float | None, today: _dt.date | None = None) -> dict:
        """The stock account's KPI cells (TradingHistoryTab._refresh_summary): key ->
        {"text", "color" ("profit" / "loss" / None), "tooltip"}. `deposit` None: not
        read yet. Stamps curr_days / curr_pl on the records, as the tab's summary does."""
        cash = deposit or 0.0
        agg = summarize_positions(self.open, self.closed, deposit=cash, today=today)
        out: dict = {}

        def put(key, text, color=None, tooltip=""):
            out[key] = {"text": text, "color": color, "tooltip": tooltip}

        def color(v):
            return ("profit" if v > 0 else "loss") if round(v) else None
        held = bool(self.open)
        put("stock_account", f"{agg['eval_total'] + cash:,.0f}" if held or deposit is not None else "-",
            tooltip=tr(f"평가액 {agg['eval_total']:,.0f} + 예수금 {cash:,.0f} (KIS 예수금 + 현재가). "
                       "Total Asset의 주식 계좌는 장부로 다시 계산한 값이라 다를 수 있고, 차이는 KIS 조회의 대조가 알려 줍니다",
                       f"Valuation {agg['eval_total']:,.0f} + cash {cash:,.0f} (KIS cash + current prices). "
                       "Total Asset's stock account is rebuilt from the ledger and can differ; KIS Sync's check "
                       "reports a gap"))
        put("deposit", f"{cash:,.0f}" if deposit is not None else "-",
            tooltip=tr("KIS 조회가 읽은 주식 계좌 예수금 (추정)", "The stock account's cash as KIS Sync read it (estimate)"))
        if not held:
            for key in ("cost_basis", "eval_total", "pos_pl", "pos_pl_pct"):
                put(key, "-", tooltip=tr("보유 종목 없음", "No open positions"))
            return out
        pos_pl, cost, rate = agg["pos_pl"], agg["cost_total"], agg["pos_pl_pct"]
        put("cost_basis", f"{cost:,.0f}", tooltip=tr("보유 종목 매입액", "Cost of the open positions"))
        put("eval_total", f"{agg['eval_total']:,.0f}",
            tooltip=tr("보유 종목 현재가 평가액", "Open positions at the current price"))
        put("pos_pl", f"{pos_pl:+,.0f}", color(pos_pl),
            tooltip=tr(f"평가액 − 매입 원가 {cost:,.0f}", f"Valuation − cost {cost:,.0f}"))
        # 8.73: colored by the rate as shown (to 0.1%), not by the amount.
        rate_color = ("profit" if rate > 0 else "loss") if round(rate, 1) else None
        put("pos_pl_pct", f"{rate:+.1f}%" if cost > 0 else "-", rate_color if cost > 0 else None,
            tooltip=tr(f"주식 손익 ÷ 매입 원가 {cost:,.0f}", f"Stock P/L ÷ cost {cost:,.0f}"))
        return out

    def rows(self) -> list[dict]:
        """Every lot in buy order, newest first, held and closed together; same buy
        day: the later-entered trade first (TradingHistoryTab._apply_filter). Call
        after summary(), which stamps the day counts and the open lots' P/L."""
        held = set(self.held_tickers())
        out = []
        for kind, recs in (("closed", self.closed), ("open", self.open)):
            for rec in recs:
                row = {k: rec.get(k) for k in ROW_FIELDS}
                row.update(kind=kind, held=str(rec.get("ticker") or "").strip().upper() in held)
                out.append((_buy_order_key(rec), row))
        out.sort(key=lambda pair: pair[0], reverse=True)
        return [row for _key, row in out]

    # --- KIS 조회 ---
    def blank_market_tickers(self) -> set:
        """KR tickers of saved trades whose market is blank (docs/ui.md 8.55)."""
        return {r.get("ticker", "") for r in self.open + self.closed
                if not r.get("market") and is_kr_code(r.get("ticker", ""))}

    def fill_blank_markets(self, markets: dict) -> int:
        """Write the market of every saved KR trade that has none and `markets` knows
        (TradingHistoryTab._fill_blank_markets); only the market is written. Returns
        how many; a failed save leaves screen and DB as they were (logged)."""
        import sqlite3
        targets = [r for r in self.open + self.closed
                   if not r.get("market") and is_kr_code(r.get("ticker", "")) and markets.get(r.get("ticker", ""))]
        if not targets:
            return 0
        filled = [dict(recorded(r), market=markets[r["ticker"]]) for r in targets]
        try:
            trade_db.upsert_trades(filled)
        except (sqlite3.Error, ValueError):
            logger.error("filling blank markets failed", exc_info=True)
            return 0
        for rec, new in zip(targets, filled):
            rec["market"] = new["market"]
        logger.info("filled the blank market of %d trade(s)", len(filled))
        return len(filled)

    def apply_kis_splits(self, result: dict) -> str:
        """Save and apply the split factors the KIS balance shows
        (TradingHistoryTab._apply_kis_splits, docs/ui.md 8.58). Returns the message
        for the lots whose shown shares changed ("" for none); raises sqlite3.Error."""
        skip = {e.get("ticker", "") for e in result.get("executions") or []}
        corrections = kis_split_corrections(self.open, result.get("holdings"),
                                            result.get("holdings_complete", True), skip,
                                            evidence={**self.price_splits, **self.kis_splits})
        corrections = {k: f for k, f in corrections.items() if self.kis_splits.get(k) != f}
        if not corrections:
            return ""
        trade_db.save_split_factors(corrections, "kis")
        self.kis_splits.update(corrections)
        changed: dict = {}
        for rec in self.open:
            key = rec.get("orig_key")
            if key in corrections and corrections[key] != rec.get("split", 1.0):
                set_split(rec, corrections[key])
                changed.setdefault(rec.get("ticker", ""), (rec.get("company", ""), set()))[1].add(corrections[key])
        logger.info("split factors from the KIS balance saved: %s", corrections)
        if not changed:
            return ""
        text = ", ".join(f"{name}({t}) " + " · ".join(f"×{f:g}" for f in sorted(fs))
                         for t, (name, fs) in sorted(changed.items()))
        return tr(f"KIS 잔고 기준 분할 보정: {text}", f"Splits from the KIS balance: {text}")

    def plan(self, result: dict):
        """(the import plan for a fetch_kis_account result, the split message) --
        TradingHistoryTab._plan_from_result; raises sqlite3.Error."""
        message = self.apply_kis_splits(result)
        imported = trade_db.load_kis_imports()
        unsettled = {r.get("ticker", "") for r in self.open
                     if r.get("split", 1.0) != 1.0 and r.get("orig_key") not in self.kis_splits}
        plan = plan_kis_import(result["executions"], imported, self.open, result.get("markets"),
                               result.get("holdings"), result.get("holdings_complete", True),
                               costs=result.get("costs"), unsettled=unsettled)
        return plan, message

    def cash_tickers(self) -> list:
        """The KR tickers whose dividends matter to a cash check: held, or sold since KIS_START."""
        return sorted({r.get("ticker") for r in self.open + self.closed
                       if r.get("ticker") and is_kr_code(r["ticker"])
                       and (not r.get("sell_date") or r["sell_date"] >= KIS_START)})


def kis_query_start(today: _dt.date) -> _dt.date:
    """First day to ask KIS for executions (TradingHistoryTab._kis_query_start): the
    last imported order's day or the earliest skipped sell still pending, whichever
    is earlier, else KIS_FIRST_LOOKBACK_DAYS back."""
    days = []
    for raw in (trade_db.last_kis_import_date(), trade_db.earliest_kis_pending_date()):
        if not raw:
            continue
        try:
            days.append(_dt.datetime.strptime(raw, "%Y-%m-%d").date())
        except ValueError:
            logger.warning("kis_imports/kis_pending: bad order date %r", raw)
    return min(days) if days else today - _dt.timedelta(days=KIS_FIRST_LOOKBACK_DAYS)


def plan_view(plan, deposit) -> dict:
    """The KIS 체결 반영 window's content (ui/dialogs/kis_sync.py KisSyncDialog)."""
    n_new = sum(1 for r in plan.rows if r.applied)
    readable = isinstance(deposit, (int, float)) and math.isfinite(deposit)
    dep = (tr(f"예수금 {deposit:,.0f}원", f"Deposit {deposit:,.0f} KRW") if readable
           else tr("예수금 조회 불가", "Deposit unavailable"))
    sides = {"buy": tr("매수", "Buy"), "sell": tr("매도", "Sell")}
    return {
        "head": tr(f"{dep} · 새 체결 {n_new}건을 Trading History에 반영합니다.",
                   f"{dep} · {n_new} new fill(s) to apply to Trading History."),
        "rows": [{"date": r.date, "side": r.side, "side_label": sides.get(r.side, r.side), "name": r.name,
                  "ticker": r.ticker, "qty": r.qty, "price": r.price, "amount": r.amount, "note": r.note,
                  "applied": r.applied} for r in plan.rows],
        "warnings": list(plan.warnings),
        "applicable": plan.applicable,
        "note": tr("금액은 KIS가 정산한 수수료·세금 포함. 매도는 먼저 산 보유분부터 청산합니다. "
                   "취소하면 저장하지 않으며, 다음 KIS 조회에서 다시 보입니다.",
                   "Amounts include the fees and taxes KIS charged. A sell closes the oldest open lots "
                   "first. Cancel saves nothing; the fills show again on the next fetch."),
    }


# --- 거래 추가 (ui/dialogs/trade_edit.py TradeEntryDialog) ----------------------------
# A typed price / quantity / amount: commas only as thousands separators, no "%"
# and no exponent -- stripping every comma and "%" read "12,50" as 1250 and "1%2"
# as 12 (code review/codex.md 2026-12-19). "5." and ".5" stay accepted as before.
_NUMBER_RE = re.compile(r"[-+]?((\d{1,3}(,\d{3})+|\d+)(\.\d*)?|\.\d+)")

# The earliest buy date: Total Asset subtracts days from the first trade, and
# 0001-01-01 minus 10 days raised OverflowError (codex.md 2026-12-19).
MIN_BUY_DATE = _dt.date(1900, 1, 1)


def _number(value) -> float | None:
    """A typed number ("1,234.5") or a JSON number; None when it is neither or not finite."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            v = float(value)
        except OverflowError:         # an int too large for a float (codex.md 2026-12-18 P1)
            return None
    else:
        text = str(value or "").strip()
        if not _NUMBER_RE.fullmatch(text):
            return None
        try:
            v = float(text.replace(",", ""))
        except (ValueError, OverflowError):
            return None
    return v if math.isfinite(v) else None


def fmt_num(value) -> str:
    """Thousands commas, every decimal kept, trailing zeros dropped (field_inputs._fmt_num_value)."""
    return f"{float(value):,.10f}".rstrip("0").rstrip(".") if value else ""


def check_new_trade(values: dict, today: str) -> tuple[dict | None, str]:
    """(the buy fields of a trade to add, "") or (None, why not): the dialog's
    rules -- a market of its list, a ticker, a YYYY-MM-DD buy date not after
    today, a price and a quantity above 0, an amount above 0 or empty (then
    price x quantity)."""
    market = str(values.get("market") or "")
    if market not in MARKETS:
        return None, tr("시장을 선택하세요.", "Pick a market.")
    ticker = str(values.get("ticker") or "").strip().upper()
    if not ticker:
        return None, tr("종목코드를 입력하세요.", "Ticker is required.")
    try:
        day = _dt.datetime.strptime(str(values.get("buy_date") or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        day = None
    if day is None or day.isoformat() > today:
        return None, tr("날짜 형식이 올바르지 않거나 미래 날짜입니다 (YYYY-MM-DD, 오늘까지)",
                        "Invalid date format or a future date (YYYY-MM-DD, today at the latest)")
    if day < MIN_BUY_DATE:
        return None, tr(f"매수일은 {MIN_BUY_DATE.isoformat()} 이후로 입력하세요",
                        f"The buy date cannot be before {MIN_BUY_DATE.isoformat()}")
    price, qty = _number(values.get("buy_price")), _number(values.get("qty"))
    if price is None or price <= 0 or qty is None or qty <= 0:
        return None, tr("매수가와 수량에는 0보다 큰 숫자를 입력하세요", "Enter a price and a quantity greater than 0")
    raw_amount = values.get("buy_amount")
    blank = raw_amount is None or (isinstance(raw_amount, str) and not raw_amount.replace(",", "").strip())
    amount = None if blank else _number(raw_amount)
    if not blank and (amount is None or amount <= 0):
        return None, tr("매수 금액은 비워 두거나 0보다 큰 숫자를 입력하세요",
                        "Leave the amount empty or enter a number greater than 0")
    # The amount saved -- typed or price x quantity -- must itself be above 0 and finite:
    # 1e-300 x 1e-30 was saved as 0, 1e308 x 10 passed as inf and the DB refused it
    # (code review/codex.md 2026-12-18 P1).
    final = amount if amount else price * qty
    if not (math.isfinite(final) and final > 0):
        return None, tr("매수 금액이 올바르지 않습니다 (단가 × 수량이 0이거나 너무 큽니다)",
                        "The amount is not valid (price x quantity is 0 or too large)")
    return {"market": market, "ticker": ticker, "buy_date": day.isoformat(), "buy_price": price, "qty": qty,
            "buy_amount": final}, ""


def new_trade_summary(trade: dict, company: str) -> str:
    """The last look before the save (TradeEntryDialog._confirm_save): a saved
    trade can be neither edited nor deleted."""
    name = f"{company} ({trade['ticker']})" if company else trade["ticker"]
    qty, price, amount = (fmt_num(trade[k]) for k in ("qty", "buy_price", "buy_amount"))
    return tr(f"{name} · 수량 {qty} · 단가 {price} · 금액 {amount}\n\n"
              f"매수일 {trade['buy_date']}. 저장한 거래는 수정하거나 삭제할 수 없습니다. 저장할까요?",
              f"{name} · qty {qty} · price {price} · amount {amount}\n\n"
              f"Bought {trade['buy_date']}. A saved trade cannot be edited or deleted. Save it?")


def new_trade_record(trade: dict, company: str) -> dict:
    """The record trade_db.upsert_trade saves for an added buy (no orig_key: the
    INSERT claims one)."""
    return {"company": company or trade["ticker"], "market": trade["market"], "ticker": trade["ticker"],
            "buy_date": trade["buy_date"], "buy_price": trade["buy_price"], "qty": trade["qty"],
            "buy_amount": trade["buy_amount"], "position_w": 0.0, "sell_date": "", "days_held": 0,
            "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0, "pl": 0.0, "pl_pct": 0.0,
            "curr_days": 0, "curr_price": 0.0, "curr_pl": 0.0, "curr_pl_pct": 0.0, "curr_pct_pl": 0.0,
            "wk1": 0.0, "wk2": 0.0, "mth1": 0.0, "is_custom": True}
