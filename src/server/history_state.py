"""server/history_state.py — the server's one copy of Trading History (the stock account).

What TradingHistoryTab keeps and does, without its widgets (services/history.py
HistoryBook): the lots from the trades table, their prices (the full fetch after
every load, the live quotes at every minute's :00), the stock account's KPIs, and
the KIS 조회:

- a browser's KIS 조회 reads the account, fills 예수금 (app_settings.json), and when
  there are new executions keeps the import plan under a token and returns its
  preview; 추가 applies exactly that plan (`kis_apply(token)`), one transaction in
  trade_db.apply_kis_import. A plan made before another write to the trades is
  refused (LookupError), as is one older than PREVIEW_TTL_S.
- every KIS_AUTO_INTERVAL_S the minute loop imports new executions without the
  preview, as the desktop's unattended sync does (docs/ui.md 8.28) -- never while
  a preview waits or another KIS query runs.
- after either, the cash check goes to AssetState (docs/ui.md 8.43, 8.66) and the
  Total Asset result is computed again.

Idempotency is trade_db's (`kis_imports`: an order already imported only brings
its difference). Trades are never edited or deleted (docs/ui.md 8.54); 거래 추가
adds a buy the KIS 조회 cannot bring.

Locks: `_lock` over the book and the fields the readers take (no network inside),
`_kis_lock` over one KIS query or import -- and over every reading of the trades into
the book, so a reload never interleaves with a write --, `_price_lock` over one price
fetch.

A book that could not be read again after a write (`_stale`) plans nothing: the KIS
조회, the unattended import and 추가 read the trades first and stop when they still
cannot (code review/codex.md 2026-12-17 P0: a plan on the lots before a sale sold the
same shares twice). A write answers once the trades are saved and the book read again;
the prices and the Total Asset result follow in the background (after_write; code
review/gemini.md 2026-12-17 P1: a slow fetch inside the request invited a retry).
"""
import datetime as _dt
import logging
import math
import secrets
import sqlite3
import threading
import time

import app_settings
import trade_db
from i18n import tr
from services import account
from services import history as svc
from services import universe as universe_svc

logger = logging.getLogger(__name__)


def kpi_groups() -> tuple:
    """The KPI strip's cells (TradingHistoryTab._build_kpi_strip): ((key, label), ...) per group."""
    return (
        (("stock_account", tr("주식 계좌", "Stock Account")), ("deposit", tr("예수금", "Deposit"))),
        (("cost_basis", tr("매입 원가", "Cost Basis")), ("eval_total", tr("평가액", "Valuation")),
         ("pos_pl", tr("주식 손익", "Stock P/L")), ("pos_pl_pct", tr("주식 손익률", "Stock P/L %"))),
    )


class HistoryState:
    PRICES_RETRY_S = 300             # a full price fetch that priced nothing is tried again after this
    KIS_AUTO_INTERVAL_S = 30 * 60     # the unattended import's interval (docs/ui.md 8.28)
    PREVIEW_TTL_S = 15 * 60           # a preview nobody answered stops blocking the unattended import

    def __init__(self, assets=None, clock=_dt.datetime.now, monotonic=time.monotonic):
        self.book = svc.HistoryBook()
        self.version = 0                  # +1 whenever what the page shows changes
        self.updated_at: _dt.datetime | None = None     # the last price update that succeeded
        self.error = ""                   # why the last price update failed
        self.message = ""                 # the footer's last line (a KIS 조회's result)
        self.loaded = False
        self._assets = assets
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.RLock()
        self._kis_lock = threading.Lock()
        self._price_lock = threading.Lock()
        self._generation = 0              # +1 at every write to the trades made here
        self._preview: dict | None = None
        self._kis_auto_last: float | None = None
        self._loaded_day: _dt.date | None = None
        self._stale = False               # the trades changed and could not be read again
        self._prices_due = False          # the book was read again without its prices
        self._quotes: dict = {}           # ticker -> (price in its currency, session day, when read)
        self._prices_retry_at: _dt.datetime | None = None   # a fetch that priced nothing: not before this

    def now(self) -> _dt.datetime:
        """This state's clock: what the minute loop reads (app.py history_loop)."""
        return self._clock()

    # --- readers ---
    def notice(self) -> dict:
        with self._lock:
            return {"type": "history", "version": self.version, "error": self.error}

    def deposit(self) -> float | None:
        """예수금 as the last KIS 조회 saved it (app_settings.json); None when never read."""
        raw = str(app_settings.get(app_settings.KEY_DEPOSIT, "") or "").replace(",", "").strip()
        try:
            value = float(raw) if raw and raw != "-" else None
        except ValueError:
            return None
        return value if value is None or math.isfinite(value) else None

    def view(self) -> dict:
        """GET /api/history (before to_jsonable)."""
        deposit = self.deposit()
        with self._lock:
            values = self.book.summary(deposit, self._clock().date())
            kpis = [[dict(values[key], key=key, label=label.upper()) for key, label in group]
                    for group in kpi_groups()]
            return {"version": self.version, "updated_at": self.updated_at, "error": self.error,
                    "message": self.message, "loaded": self.loaded, "kpis": kpis, "rows": self.book.rows(),
                    "held": self.book.held_tickers(), "kis_busy": self._kis_lock.locked(),
                    "preview_waiting": self._live_preview() is not None, "markets": list(svc.MARKETS)}

    def _live_preview(self) -> dict | None:      # under _lock
        p = self._preview
        if p is not None and self._monotonic() - p["at"] > self.PREVIEW_TTL_S:
            self._preview = p = None
        return p

    # --- loading and prices ---
    def reload(self) -> bool:
        """The trades table again, then every lot's price (TradingHistoryTab.load_from_db).
        False when the table could not be read (the old lots stay, marked stale when a
        write came before). Waits for a KIS query or import under way."""
        with self._kis_lock:
            ok = self._load_book()
        if ok:
            self.fetch_prices()
        return ok

    def _load_book(self) -> bool:
        """The trades into the book (under _kis_lock); False when they could not be read."""
        try:
            trades = trade_db.load_all_trades()
        except sqlite3.Error as e:
            logger.error("Trading History: trades unreadable", exc_info=True)
            with self._lock:
                self.error = f"portfolio.db: {e}"
                self.version += 1
            return False
        try:
            splits = trade_db.load_split_factors()
        except sqlite3.Error:
            logger.error("trade_splits read failed; the last split factors stay", exc_info=True)
            splits = None
        with self._lock:
            self.book.load(trades, splits)
            # The day counts at once (the tab's _refresh_summary): the minute's quotes
            # go by them (a lot sold within 30 days).
            self.book.summary(None, self._clock().date())
            self.loaded = True
            self._stale = False
            self._prices_due = True
            if self.error.startswith("portfolio.db:"):
                self.error = ""
            self._loaded_day = self._clock().date()
            self.version += 1
        return True

    def _ensure_book(self) -> bool:
        """Under _kis_lock, before a plan or a save: a book never read (the first load
        failed or has not run yet) or left stale by a write is read first; False when it
        still cannot be -- an empty book plans the fills against no lots and closes the
        wrong ones (code review/codex.md 2026-12-19)."""
        with self._lock:
            ready = self.loaded and not self._stale
        return ready or self._load_book()

    def fetch_prices(self) -> bool:
        """The full price fetch (services.account.PositionPriceJob): names, markets,
        current prices, the period returns and the split test. True when applied."""
        with self._price_lock:
            with self._lock:
                self._prices_due = False
                job, request = self.book.price_job(self._clock().date())
            if job is None:
                return False
            results = job.run_job()
            if not any((r or {}).get("curr_price", 0) > 0 for r in results or ()):
                # Nothing priced (the job failed, or every source did): ask again at a later
                # minute, or the period returns, names and the split test stayed empty until
                # the next day's load (Fable review 2026-12-18). Not before PRICES_RETRY_S.
                with self._lock:
                    self._prices_due = True
                    self._prices_retry_at = self._clock() + _dt.timedelta(seconds=self.PRICES_RETRY_S)
                if not results:
                    return False
            with self._lock:
                if not self.book.apply_prices(results, request):
                    return False
                if not self._prices_due:
                    self._prices_retry_at = None
                self.updated_at = self._clock()
                self.version += 1
                return True

    def tick(self) -> bool:
        """Every minute's :00: the live quotes of the open lots and the lots sold within
        30 days (TradingHistoryTab._start_realtime_price_update); on a new day, or
        before the first load, the whole load. Then the unattended KIS import when
        its interval has passed. True when the shown figures changed."""
        with self._lock:
            stale = not self.loaded or self._stale or self._loaded_day != self._clock().date()
            prices_due = self._prices_due and (self._prices_retry_at is None
                                               or self._clock() >= self._prices_retry_at)
        if stale:
            changed = self.reload()
        elif prices_due:
            changed = self.fetch_prices()
        else:
            changed = self.tick_quotes()
        return self.auto_sync() or changed

    def live_quotes(self) -> dict:
        """{ticker: (price in its own currency, the session day it was traded, when it was read)} of the
        minute's quotes, for 주간 수익률 (docs/ui.md 8.227)."""
        with self._lock:
            return dict(self._quotes)

    def tick_quotes(self) -> bool:
        """The minute's live quotes alone; True when a price or the error text changed."""
        if not self._price_lock.acquire(blocking=False):
            return False                  # a full fetch is running: it brings the same quotes
        try:
            with self._lock:
                kr, us = self.book.realtime_tickers()
            if not kr and not us:
                return False
            native: dict = {}
            prices, error = account.fetch_realtime_prices(kr, us, native=native)
            now = self._clock()
            kr_day = account.kr_quote_day(now) if any(t in prices for t in kr) else ""
            fresh = {**{t: (prices[t], kr_day) for t in kr if t in prices}, **native}
            read_at = now.strftime("%Y-%m-%d %H:%M")
            with self._lock:
                changed = self.error != error
                for t, (price, day) in fresh.items():
                    if not day or not svc.is_quote(price):
                        continue          # no session of its own: the last close, which 주간 수익률 has
                    changed = changed or self._quotes.get(t, ())[:2] != (price, day)
                    self._quotes[t] = (price, day, read_at)
                self.error = error
                if prices and self.book.apply_realtime(prices):
                    changed = True
                if prices:
                    self.updated_at = self._clock()
                if changed:
                    self.version += 1
                return changed
        finally:
            self._price_lock.release()

    # --- KIS 조회 ---
    def _set_deposit(self, value) -> str:
        """Save a readable deposit; the footer text that says what happened. A file that
        could not be written keeps the old value and says so (code review/codex.md,
        gemini.md 2026-12-17 P1: the save's failure was shown as done, or ended the
        KIS 조회 and the unattended import with an error)."""
        if isinstance(value, (int, float)) and math.isfinite(value):
            try:
                saved = app_settings.set_value(app_settings.KEY_DEPOSIT, f"{int(value):,}")
            except OSError:
                logger.error("예수금 could not be saved", exc_info=True)
                saved = False
            if not saved:
                return tr(f"계좌 예수금 {int(value):,} KRW를 저장하지 못해 예수금 칸은 그대로 두었습니다",
                          f"Account deposit {int(value):,} KRW could not be saved; Deposit was left as it was")
            return tr(f"계좌 예수금: {int(value):,} KRW (추정) -- 예수금에 입력했습니다",
                      f"Account deposit: {int(value):,} KRW (estimate) -- filled into Deposit")
        return tr("계좌 예수금을 읽지 못해 예수금 칸은 그대로 두었습니다",
                  "The account deposit was unreadable; Deposit was left as it was")

    def _say(self, text: str) -> None:
        with self._lock:
            self.message = text
            self.version += 1

    def _cash_check(self, balances: dict | None, unattended: bool) -> int:
        """Hand the balances to Total Asset's check; how many rows wait for the user."""
        if self._assets is None:
            return 0
        with self._lock:
            tickers = self.book.cash_tickers()
        return self._assets.run_cash_check(balances, tickers, unattended).get("pending", 0)

    def _after_import(self) -> None:
        """The trades changed (under _kis_lock): any preview is void and the lots are read
        again -- or the book is marked stale, and nothing plans on it until it is read."""
        with self._lock:
            self._generation += 1
            self._preview = None
            self._stale = True
        self._load_book()

    def after_write(self) -> None:
        """After a write, in the background: the lots' prices and Total Asset's result."""
        self.fetch_prices()
        if self._assets is not None:
            self._assets.refresh()

    def _stale_text(self) -> str:
        return tr("보유분을 다시 읽지 못했습니다 (portfolio.db). 잠시 후 다시 시도하세요",
                  "The lots could not be read again (portfolio.db); try again shortly")

    def kis_preview(self) -> dict:
        """A browser's KIS 조회 (TradingHistoryTab._on_kis_account_fetched). Returns
        {"status": "busy" | "error" | "none" | "preview", "message", ...}: "preview"
        carries the token and the KIS 체결 반영 window's content; nothing is saved to
        the trades until kis_apply(token)."""
        if not self._kis_lock.acquire(blocking=False):
            return {"status": "busy", "message": tr("KIS 조회가 진행 중입니다", "A KIS query is already running")}
        try:
            with self._lock:
                self._kis_auto_last = self._monotonic()   # the unattended import waits a full interval after this
                self._preview = None                      # a new query replaces a preview left open
            if not self._ensure_book():
                return self._kis_error(self._stale_text())
            with self._lock:
                blanks = self.book.blank_market_tickers()
            try:
                start = svc.kis_query_start(self._clock().date())
            except sqlite3.Error as e:
                return self._kis_error(tr(f"DB를 읽지 못했습니다:\n{e}", f"Could not read the DB:\n{e}"))
            result, err = account.fetch_kis_account(start, blank_markets=blanks)
            if err:
                self._say(tr("KIS 조회 실패", "KIS fetch failed"))
                return {"status": "error", "message": tr(f"KIS 계좌를 조회하지 못했습니다:\n{err}",
                                                         f"Failed to query the KIS account:\n{err}")}
            with self._lock:
                self.book.fill_blank_markets(result.get("markets") or {})
            deposit = result.get("deposit")
            deposit_msg = self._set_deposit(deposit)
            if result.get("exec_error"):
                self._say(deposit_msg)
                return {"status": "error", "message": tr(
                    f"체결 내역을 조회하지 못했습니다:\n{result['exec_error']}",
                    f"The executions could not be fetched:\n{result['exec_error']}")}
            try:
                with self._lock:
                    plan, split_msg = self.book.plan(result)
            except sqlite3.Error as e:
                logger.error("kis_imports / trade_splits access failed", exc_info=True)
                return self._kis_error(tr(f"DB를 읽지 못했습니다:\n{e}", f"Could not read the DB:\n{e}"))
            if not plan.rows and not plan.warnings:
                text = " · ".join(t for t in (deposit_msg + tr(" · 새 체결 없음", " · no new executions"), split_msg) if t)
                self._say(text)
                return {"status": "none", "message": text, "cash_pending": self._cash_check(result, False)}
            token = secrets.token_hex(8)
            with self._lock:
                self._preview = {"token": token, "plan": plan, "result": result, "deposit_msg": deposit_msg,
                                 "generation": self._generation, "at": self._monotonic()}
                self.message = " · ".join(t for t in (deposit_msg, split_msg) if t)
                self.version += 1
            return dict(svc.plan_view(plan, deposit), status="preview", token=token, message=deposit_msg)
        finally:
            self._kis_lock.release()

    def _kis_error(self, text: str) -> dict:
        self._say(tr("KIS 조회 실패", "KIS fetch failed"))
        return {"status": "error", "message": text}

    def kis_cancel(self, token: str) -> None:
        """취소: the preview is dropped; the next KIS 조회 brings the same fills back."""
        with self._lock:
            if self._preview is not None and self._preview["token"] == token:
                self._preview = None
                self.version += 1

    def kis_apply(self, token: str) -> dict:
        """추가: save the previewed plan. LookupError when the preview is gone, too old
        or made before another write to the trades (ask KIS again); ValueError when it
        has nothing to save; sqlite3.Error / ValueError from the save itself."""
        with self._kis_lock:
            with self._lock:
                p = self._live_preview()
                if p is None or p["token"] != token:
                    # Another browser's newer preview stays (code review/codex.md 2026-12-17 P1).
                    raise LookupError("preview is no longer current")
                if p["generation"] != self._generation or self._stale:
                    self._preview = None
                    raise LookupError("preview is no longer current")
                plan, result, deposit_msg = p["plan"], p["result"], p["deposit_msg"]
                if not self.loaded:
                    # A plan is only made on a read book; a book not read now writes nothing.
                    self._preview = None
                    raise LookupError("preview is no longer current")
            if not plan.applicable:
                raise ValueError(tr("반영할 체결이 없습니다", "Nothing to apply"))
            trade_db.apply_kis_import(plan.records, plan.imports, plan.skipped)
            n = sum(1 for r in plan.rows if r.applied)
            self._after_import()
            text = deposit_msg + tr(f" · 체결 {n}건 반영", f" · {n} execution(s) applied")
            self._say(text)
            pending = self._cash_check(result, False) if all(r.applied for r in plan.rows) else 0
            return {"applied": n, "message": text, "cash_pending": pending}

    def _auto_due(self) -> bool:
        """The unattended import may run: no preview waits and its interval has passed."""
        with self._lock:
            if self._live_preview() is not None:
                return False
            last = self._kis_auto_last
            return last is None or self._monotonic() - last >= self.KIS_AUTO_INTERVAL_S

    def auto_sync(self) -> bool:
        """The unattended import (TradingHistoryTab.auto_kis_sync_tick /
        _on_kis_auto_fetched): at most every KIS_AUTO_INTERVAL_S, never while a
        preview waits or a KIS query runs. True when trades were imported."""
        if not self._auto_due():
            return False
        if not self._kis_lock.acquire(blocking=False):
            return False
        imported = False
        try:
            # Asked again under _kis_lock: a KIS 조회 that ended between the first check and
            # the acquire left a preview, or set _kis_auto_last (code review/codex.md 2026-12-19).
            with self._lock:
                if not self._auto_due():
                    return False
                self._kis_auto_last = self._monotonic()
            if not self._ensure_book():
                logger.error("KIS auto sync: the trades could not be read again; skipped")
                self._say(self._stale_text())
                return False
            with self._lock:
                blanks = self.book.blank_market_tickers()
            try:
                start = svc.kis_query_start(self._clock().date())
            except sqlite3.Error:
                logger.error("KIS auto sync: kis_imports unreadable", exc_info=True)
                return False
            result, err = account.fetch_kis_account(start, auto=True, blank_markets=blanks)
            if err or result.get("exec_error"):
                logger.warning("KIS auto sync failed: %s", err or result.get("exec_error"))
                self._say(tr("KIS 자동 반영 실패 (다음 주기에 다시 시도)", "KIS auto sync failed (retrying next cycle)"))
                return False
            with self._lock:
                self.book.fill_blank_markets(result.get("markets") or {})
            # The deposit follows the account as the lots do (review fable 2026-12-13 money #1).
            if isinstance(result.get("deposit"), (int, float)) and math.isfinite(result["deposit"]):
                self._set_deposit(result["deposit"])
            try:
                with self._lock:
                    plan, _split_msg = self.book.plan(result)
            except sqlite3.Error:
                logger.error("KIS auto sync: kis_imports / trade_splits access failed", exc_info=True)
                return False
            for w in plan.warnings:
                logger.warning("KIS auto sync: %s", w)
            held = sum(1 for r in plan.rows if not r.applied)
            if not plan.applicable:
                if held:
                    self._say(tr(f"KIS 자동 반영: 보류 {held}건 (다음 주기에 다시 확인)",
                                 f"KIS auto sync: {held} held (checked again next cycle)"))
                else:
                    with self._lock:
                        self.version += 1          # the deposit may have changed
                    self._cash_check(result, True)
                return False
            try:
                trade_db.apply_kis_import(plan.records, plan.imports, plan.skipped)
            except (sqlite3.Error, ValueError):
                logger.error("KIS auto sync save failed", exc_info=True)
                self._say(tr("KIS 자동 반영: 저장 실패", "KIS auto sync: save failed"))
                return False
            n = sum(1 for r in plan.rows if r.applied)
            logger.info("KIS auto sync: %d execution row(s) applied, %d held", n, held)
            self._after_import()
            msg = tr(f"KIS 자동 반영: 체결 {n}건", f"KIS auto sync: {n} execution(s) applied")
            if held:
                msg += tr(f" · 보류 {held}건", f" · {held} held")
            if plan.warnings:
                msg += tr(f" · 경고 {len(plan.warnings)}건 (server.log)", f" · {len(plan.warnings)} warning(s) (server.log)")
            self._say(msg)
            if not held:
                self._cash_check(result, True)
            imported = True
            return True
        finally:
            self._kis_lock.release()
            if imported:
                self.after_write()

    # --- 거래 추가 ---
    def add_trade(self, values: dict, confirm: bool, request_id: str = "") -> dict:
        """거래 추가 (TradeEntryDialog): the fields are checked, the ticker looked up
        (its company name), and with `confirm` the buy is saved -- without, the one
        line to confirm is returned ({"status": "confirm", "company", "summary"}).
        `request_id` names the confirmed request: sent again (an answer lost on the
        way), it saves nothing and answers with the trade it saved ("duplicate": True;
        code review/codex.md 2026-12-17 P0). ValueError with the dialog's text for a
        bad field or an unknown ticker; sqlite3.Error when the save failed. The prices
        and Total Asset follow with after_write(), which the route runs in the background."""
        trade, why = svc.check_new_trade(values, self._clock().date().isoformat())
        if trade is None:
            raise ValueError(why)
        ok, company, err = universe_svc.validate_ticker(trade["market"], trade["ticker"])
        if not ok:
            raise ValueError(tr(f"종목 정보를 찾을 수 없는 종목코드입니다:\n{trade['ticker']}\n\n상세: {err or ''}",
                                f"Ticker is not valid (Could not find stock information):\n{trade['ticker']}\n\n"
                                f"Details: {err or ''}"))
        if not confirm:
            return {"status": "confirm", "company": company, "summary": svc.new_trade_summary(trade, company)}
        with self._kis_lock:              # not between a KIS plan and its save
            key, saved = trade_db.add_trade_once(svc.new_trade_record(trade, company),
                                                 request_id or secrets.token_hex(16))
            if saved:
                self._after_import()
        if saved:
            self._say(tr(f"거래 추가: {company} ({trade['ticker']})", f"Trade added: {company} ({trade['ticker']})"))
        return {"status": "saved", "orig_key": key, "duplicate": not saved}
