"""server/assets_state.py — the server's one copy of the Total Asset result.

The Dashboard and Total Asset pages of every browser read the same result; only
refresh() writes it. It is the desktop's computation (services.account.AssetInputsJob
+ portfolio.assets_calc.build): the ledger, the trades, the daily closes and today's
live prices. The minute loop (app.py) runs it at every minute's :00 whether or not a
browser is connected, as TradingRecordTab.auto_update_tick does, and the routes run
it after every write (a ledger entry, a KIS import, a closed week accepted). A
refresh asked for while one runs runs once more after it: the running one may have
read the ledger or the trades before the change that asked (code review fable
2026-12-08).

The closed weeks are saved here as the tab saves them (services.assets, docs/ui.md
8.59); the rows a KIS cash check left for the user (8.43) wait here too -- in
memory, as on the desktop: a restart forgets them and the next check finds them again.

Two locks, as UniverseState: `_lock` over a whole refresh (network inside), and
`_state_lock` over the fields the readers take. The ledger has two more: `_cash_lock` over
its writes (no network inside) and `_check_lock` over a whole cash check.
"""
import datetime as _dt
import logging
import math
import secrets
import sqlite3
import threading

import trade_db
from i18n import tr
from portfolio.cash_flow_calc import memo_display
from services import account
from services import assets as svc
from services import dashboard

logger = logging.getLogger(__name__)


class AssetState:
    CHECK_TRIES = 3               # KIS readings of one cash check while the ledger keeps changing

    def __init__(self, clock=_dt.datetime.now, job=None):
        self.result: dict | None = None
        self.version = 0              # +1 whenever the shown numbers change
        self.updated_at: _dt.datetime | None = None    # the last refresh that succeeded
        self.error = ""
        self._clock = clock
        self._job = job or (lambda: account.AssetInputsJob().run_job())
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._rerun = False
        self._mwr_cache = None
        # The KIS cash check (docs/ui.md 8.43): the rows waiting for the user, the two
        # summary lines and the fetch_kis_cash result they came from.
        self._cash_pending: list = []
        self._cash_summary = ""
        self._cash_result: dict | None = None
        self._cash_lock = threading.Lock()      # the ledger's writes; never held over a KIS call
        self._check_lock = threading.Lock()     # one cash check at a time, its KIS calls included
        # Names the pending list: a new random token whenever the rows are replaced, so a
        # window opened before a restart cannot record into the new list (code review/codex.md
        # 2026-12-17 P0: a count from 0 named a different list after a restart).
        self._cash_token = secrets.token_hex(8)
        self._schedule: dict = {}         # ticker -> KIS dividend schedule rows, for the ledger's memos (8.50)

    def now(self) -> _dt.datetime:
        return self._clock()

    # --- readers ---
    def notice(self) -> dict:
        """What the WebSocket announces: the pages fetch again when one differs."""
        with self._state_lock:
            return {"type": "assets", "version": self.version, "error": self.error,
                    "pending": len(self._cash_pending)}

    def status(self) -> dict:
        with self._state_lock:
            return self._status()

    def view(self) -> dict:
        """GET /api/assets (before to_jsonable)."""
        with self._state_lock:
            return dict(self._status(), view=svc.assets_view(self.result))

    # --- under _state_lock ---
    def _status(self) -> dict:
        return {"version": self.version, "updated_at": self.updated_at, "error": self.error,
                "loaded": self.result is not None, "cash_pending": len(self._cash_pending)}

    def dashboard(self) -> dict:
        """The asset half of GET /api/dashboard."""
        with self._state_lock:
            # The version and the result read together: the page keys its view by the version.
            result, cache, status = self.result, self._mwr_cache, self._status()
        view, cache = dashboard.asset_view(result, self._clock().date().isoformat(), cache)
        with self._state_lock:
            if self.result is result:
                self._mwr_cache = cache
        return dict(status, **view)

    # --- the computation ---
    def refresh(self) -> bool:
        """Compute the result again; True when the shown numbers changed. Asked for
        while one runs, it is run once more after that one (and answers False)."""
        if not self._lock.acquire(blocking=False):
            with self._state_lock:
                self._rerun = True
            # Every holder asks _rerun again after its release; one that released just
            # before the flag was set has gone, and the run is taken here.
            if not self._lock.acquire(blocking=False):
                return False
        changed = False
        while True:
            try:
                while True:
                    with self._state_lock:
                        self._rerun = False
                    changed = self._refresh() or changed
                    with self._state_lock:
                        if not self._rerun:
                            break
            finally:
                self._lock.release()
            # A request between the last check and the release only set _rerun: it is run
            # here, or by whoever took the run meanwhile (code review/codex.md 2026-12-19).
            with self._state_lock:
                if not self._rerun:
                    return changed
            if not self._lock.acquire(blocking=False):
                return changed

    def _refresh(self) -> bool:
        got = self._job()
        if got is None:
            return False
        inputs, error = got
        if error:
            with self._state_lock:
                self.error = error
            return False
        today = self._clock().date().isoformat()
        result = svc.built_result(inputs, today)
        with self._state_lock:
            known = (self.result or {}).get("snapshots") or {}
        closed_now = svc.save_new_snapshots(result, known)
        svc.fill_snapshot_accrued(result)
        with self._state_lock:
            self.error = ""
            self.updated_at = self._clock()
            if not closed_now and self.result is not None and svc.same_result(result, self.result):
                return False
            self.result = result
            self.version += 1
            return True

    def accept_snapshot_diffs(self, weeks: list[str] | None = None, token: str | None = None) -> int:
        """The 마감 갱신 button: the closed weeks that differ take the current values.
        `token` is the diffs_token the page showed: LookupError when the differences
        changed since (nothing saved). The result's snapshot dicts are replaced, never
        changed in place, under _state_lock: a reader may be going through them (code
        review/gemini.md 2026-12-17 P1)."""
        with self._lock:                  # not while a refresh replaces the result
            with self._state_lock:
                result = self.result
            if result is None:
                if token:
                    raise LookupError("no result")
                return 0
            n, fields = svc.accept_snapshot_diffs(result, weeks, token)
            if fields:
                with self._state_lock:
                    if self.result is result:
                        self.result = dict(result, **fields)
                    self.version += 1
            return n

    def rerun_pending(self) -> bool:
        """A refresh was asked for while _lock was held by something that is not a refresh
        (accept_snapshot_diffs): refresh() only marks _rerun then, and only a refresh loop
        runs it -- the caller schedules one, or it waits for the next minute (code
        review/codex.md 2026-12-18 P1)."""
        with self._state_lock:
            return self._rerun

    def ledger_write(self, write):
        """Run one ledger write (`write()`, the page's add / edit / delete) under the cash
        check's lock: the check reads the ledger, proposes rows and saves them in one hold
        of _cash_lock, so a manual entry can no longer land between its look and its save
        and be recorded twice, once by hand and once by the check (code review/codex.md
        2026-12-18 P0). A check asking KIS does not hold it: the entry is saved at once and
        the check starts over (run_cash_check)."""
        with self._cash_lock:
            return write()

    # --- the KIS cash check (docs/ui.md 8.43) ---
    def cash_pending(self) -> dict:
        """The rows waiting, their summary and the list's generation (what a 기록 names)."""
        labels = svc.kind_labels()
        with self._state_lock:
            # memo stays the stored text (the page sends an edited row back with it); memo_text
            # is its wording on the screen (storage rule 2026-12-18).
            return {"rows": [dict(r, kind_label=labels.get(r["kind"], r["kind"]),
                                  memo_text=memo_display(r.get("memo"))) for r in self._cash_pending],
                    "summary": self._cash_summary, "token": self._cash_token,
                    "kinds": [{"key": k, "label": labels[k], "move": k in trade_db.CASH_FLOW_MOVES}
                              for k in trade_db.CASH_FLOW_KINDS]}

    def _set_pending(self, rows: list) -> None:      # under _state_lock
        self._cash_pending = list(rows)
        self._cash_token = secrets.token_hex(8)

    def ledger(self, details: bool = False) -> dict:
        """The 입출금 장부 (services.assets.ledger_view). With `details`, the KIS
        dividend schedules of the ledger's dividends are read first (cached per
        stock by the data layer; a failed stock only leaves its memo without the
        shares x per-share detail)."""
        with self._state_lock:
            schedule = dict(self._schedule)
        view = svc.ledger_view(schedule)
        if details and view["dividend_days"]:
            got = account.fetch_dividend_schedules(view["dividend_days"])
            if got is not None and got[0]:
                with self._state_lock:
                    self._schedule.update(got[0])
                    schedule = dict(self._schedule)
                view = svc.ledger_view(schedule)
        return view

    def run_cash_check(self, balances, tickers, unattended: bool) -> dict:
        """Compare the KIS balances with the ledger and the trades and look for
        dividends of `tickers` (TradingRecordTab.run_cash_check). `balances` is the
        fetch_kis_account result; what it did not read (the unattended import skips the
        CMA) or could not is read here, and only that: the deposit asked for twice within a
        second drew the ledger's limit EGW00215 (docs/ui.md 8.226). None reads both.
        Unattended, interest is recorded straight away; the rest waits for the user.
        Returns {"error", "summary", "pending", "saved"}.

        The ledger may be written while KIS is asked (code review/gemini.md 2026-12-22 IMP-07:
        an entry waited for every call). Balances read before such a write do not belong to the
        ledger after it -- a withdrawal just entered would leave a gap that passes for interest --
        so the balances are read again, CHECK_TRIES times in all; then nothing is offered or
        saved, and the rows that waited stay."""
        from portfolio.cash_flow_calc import KIS_START
        if balances is not None:
            known = {k: balances[k] for k in ("deposit", "cma")
                     if isinstance(balances.get(k), (int, float)) and math.isfinite(balances[k])}
            if balances.get("cma_error"):
                known.pop("cma", None)
            balances = known or None
        with self._check_lock:
            for _try in range(self.CHECK_TRIES):
                try:
                    before = svc.ledger_inputs()
                except sqlite3.Error as e:
                    return self._check_db_failed(e)
                result, err = account.fetch_kis_cash(list(tickers), KIS_START, balances=balances, auto=unattended)
                if err:
                    logger.warning("Cash check failed: %s", err)
                    return {"error": err, "summary": "", "pending": 0, "saved": 0}
                with self._cash_lock:
                    try:
                        if svc.ledger_inputs() != before:
                            logger.info("Cash check: the ledger or the trades changed meanwhile")
                            balances = None
                            continue
                        out = svc.evaluate_cash_check(result, self._clock().date().isoformat())
                    except (sqlite3.Error, ValueError) as e:
                        return self._check_db_failed(e)
                    with self._state_lock:
                        self._set_pending(out["pending"])
                        self._cash_summary = out["summary"]
                        self._cash_result = result
                return {"error": "", "summary": out["summary"], "pending": len(out["pending"]), "saved": out["saved"]}
        return {"error": tr("확인하는 동안 장부나 거래가 계속 바뀌었습니다. 잠시 뒤 다시 확인하세요",
                            "The ledger or the trades kept changing during the check; try again shortly"),
                "summary": "", "pending": 0, "saved": 0}

    @staticmethod
    def _check_db_failed(e: Exception) -> dict:      # called while handling `e`
        logger.error("Cash check: DB failed", exc_info=True)
        return {"error": str(e), "summary": "", "pending": 0, "saved": 0}

    def record_cash(self, token: str, picks: list[dict]) -> dict:
        """The 입출금 확인 window's 기록 (TradingRecordTab.review_cash_pending). `picks`
        has one {"checked", "values" (the edited fields or None)} per pending row of
        list `token`. The ticked rows that a check on the ledger as it is now
        still proposes are saved; the others stay pending unless the ledger explains
        them by now. Returns {"saved", "dropped", "recheck"}; LookupError when the list
        is no longer the one the page showed, ValueError for an edit the ledger cannot
        hold, sqlite3.Error when the save failed (nothing is changed then). After the
        save, a failure to work out the rows left is no failure of the save: the list
        is emptied and "recheck" is True -- the next check finds those rows again
        (code review/codex.md 2026-12-17 P1)."""
        from portfolio.cash_flow_calc import edited_proposal
        with self._cash_lock:
            with self._state_lock:
                if token != self._cash_token or len(picks) != len(self._cash_pending):
                    raise LookupError("the pending rows changed")
                rows = [dict(r) for r in self._cash_pending]
                kis_result = self._cash_result
            today = self._clock().date().isoformat()
            chosen, left = [], []
            for row, pick in zip(rows, picks):
                if pick.get("values"):
                    values, why = svc.check_cash_flow(pick["values"], today)
                    if values is None:
                        raise ValueError(why)
                    row = edited_proposal(row, values)
                (chosen if pick.get("checked") else left).append(row)
            keep = svc.cash_rows_still_proposed(chosen, kis_result, today)
            saved = svc.save_cash_rows(keep, checked=kis_result is not None)
            recheck = False
            try:
                rest = svc.cash_rows_still_proposed(left, kis_result, today)
            except (sqlite3.Error, ValueError):
                logger.error("Cash check: the rows left could not be worked out after the save", exc_info=True)
                rest, recheck = [], True
            with self._state_lock:
                self._set_pending(rest)
            return {"saved": saved, "dropped": len(chosen) - len(keep), "recheck": recheck}
