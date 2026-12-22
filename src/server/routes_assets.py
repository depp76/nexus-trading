"""server/routes_assets.py — the Dashboard's and Total Asset's routes (roadmap 4-1 step 3).

- GET  /api/dashboard               the market strips (from the Universe's index rows) and the
                                    asset KPIs and charts (from the Total Asset result)
- GET  /api/assets                  the weekly table, the P/L breakdown, by stock
- POST /api/assets/snapshots {weeks, token}   마감 갱신: the closed weeks that differ take the current values
                                    (409 when they changed since the page showed them: token = diffs_token)
- GET  /api/ledger[?details=1]      the 입출금 장부 (details: with the KIS dividend schedules)
- POST /api/ledger {date, kind, amount, name, memo, request_id?}   add an entry (source "manual"); one
                                    request_id is saved once, 409 when it comes back with other values
- PUT  /api/ledger/{id} {..., read}   replace an entry's editable fields; 409 when the row no longer
                                    holds `read` (what the editor showed) or is gone
- POST /api/ledger/delete {ids, read}   delete entries, all or none; 409 as above
- GET  /api/cash-check              the rows a KIS cash check left for the user
- POST /api/cash-check/run          read the KIS balances and check them against the ledger now
- POST /api/cash-check/record {token, picks}   save the ticked rows (409: another list by now)

Every route needs the session; reads and writes run in a worker thread; a write goes
through trade_db (services.assets checks a typed entry as CashFlowDialog does) and is
followed by a recomputation of the Total Asset result, announced over /ws when it is done.
"""
import asyncio
import logging
import sqlite3
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictFloat, StrictInt, StrictStr

import trade_db
from server.deps import Deps
from server.jsonable import to_jsonable
from services import assets as svc
from services import dashboard

logger = logging.getLogger(__name__)


class _Entry(BaseModel):
    date: str
    kind: str
    # Strict: a JSON true is no amount (lax mode made it 1.0; code review/codex.md 2026-12-17 P1).
    amount: StrictFloat | StrictInt | StrictStr
    name: str = ""
    memo: str = ""


class _Read(BaseModel):
    """A ledger row as the editor read it (GET /api/ledger), for the conflict check."""
    date: str
    kind: str
    amount: StrictFloat | StrictInt
    name: str = ""
    memo: str = ""


class _New(_Entry):
    # One id per save intent of the page (a retry after a lost answer reuses it): the entry
    # is saved once (Fable review / code review/codex.md 2026-12-18 P0). None: saved as before.
    request_id: str | None = Field(default=None, min_length=8, max_length=64)


class _Edit(_Entry):
    read: _Read | None = None         # without it (an older page) the row is replaced as before


# A ledger row id: strict (a JSON true is no id -- lax mode made it 1 and deleted row 1) and
# within SQLite's INTEGER (code review/codex.md 2026-12-19). The whole body is checked before
# anything is written: one bad id is a 422 and no row goes.
_RowId = Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]


class _Ids(BaseModel):
    ids: list[_RowId]
    read: list[_Read] | None = None   # one per id, in the same order


class _Weeks(BaseModel):
    weeks: list[str] | None = None
    token: str | None = None          # the view's diffs_token: what the confirmation showed


class _Pick(BaseModel):
    checked: bool
    values: _Entry | None = None


class _Record(BaseModel):
    token: str
    picks: list[_Pick]


def _db_error(e: Exception) -> HTTPException:
    logger.error("portfolio.db failed", exc_info=e)
    return HTTPException(status_code=503, detail=f"portfolio.db: {e}")


def register(app: FastAPI, deps: Deps) -> None:
    assets, universe = deps.assets, deps.universe

    def checked_entry(body: _Entry) -> dict:
        values, why = svc.check_cash_flow(body.model_dump(include=set(_Entry.model_fields)),
                                          assets.now().date().isoformat())
        if values is None:
            raise HTTPException(status_code=422, detail=why)
        return values

    @app.get("/api/dashboard")
    async def get_dashboard(request: Request):
        deps.require_session(request)

        def build() -> dict:
            snap = universe.snapshot()
            market = dashboard.market_view(snap["rows"])
            market.update(loaded=snap["loaded"], error=snap["error"], updated_at=snap["updated_at"],
                          version=snap["version"])
            return {"market": market, "assets": assets.dashboard()}
        return JSONResponse(to_jsonable(await asyncio.to_thread(build)))

    @app.get("/api/assets")
    async def get_assets(request: Request):
        deps.require_session(request)
        return JSONResponse(to_jsonable(await asyncio.to_thread(assets.view)))

    @app.post("/api/assets/snapshots")
    async def accept_snapshots(request: Request, body: _Weeks):
        deps.require_session(request)
        try:
            n = await asyncio.to_thread(assets.accept_snapshot_diffs, body.weeks, body.token)
        except LookupError:
            raise HTTPException(status_code=409, detail="the closed weeks changed: look again") from None
        except sqlite3.Error as e:
            raise _db_error(e) from None
        if assets.rerun_pending():        # a ledger change asked for one meanwhile
            deps.background(assets.refresh)
        await deps.announce()
        return {"ok": True, "saved": n}

    @app.get("/api/ledger")
    async def get_ledger(request: Request, details: bool = False):
        deps.require_session(request)
        try:
            return JSONResponse(to_jsonable(await asyncio.to_thread(assets.ledger, details)))
        except sqlite3.Error as e:
            raise _db_error(e) from None

    @app.post("/api/ledger")
    async def add_entry(request: Request, body: _New):
        deps.require_session(request)
        row = dict(checked_entry(body), source="manual")

        def write():
            if body.request_id:
                return trade_db.add_cash_flow_once(row, body.request_id)
            return trade_db.add_cash_flows([row])
        try:
            await asyncio.to_thread(assets.ledger_write, write)
        except trade_db.CashFlowConflict:
            raise HTTPException(status_code=409, detail="this request was saved with other values") from None
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            raise _db_error(e) from None
        deps.background(assets.refresh)
        return {"ok": True}

    @app.put("/api/ledger/{row_id}")
    async def update_entry(request: Request, body: _Edit, row_id: int = Path(ge=1, le=2**63 - 1)):
        deps.require_session(request)
        row = checked_entry(body)
        read = body.read.model_dump() if body.read else None
        try:
            await asyncio.to_thread(assets.ledger_write, lambda: trade_db.update_cash_flow(row_id, row, read))
        except trade_db.CashFlowConflict:
            raise HTTPException(status_code=409, detail="the entry was changed or deleted meanwhile") from None
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            raise _db_error(e) from None
        deps.background(assets.refresh)
        return {"ok": True}

    @app.post("/api/ledger/delete")
    async def delete_entries(request: Request, body: _Ids):
        deps.require_session(request)
        try:
            read = [r.model_dump() for r in body.read] if body.read is not None else None
            n = await asyncio.to_thread(assets.ledger_write,     # one transaction: all or none
                                        lambda: trade_db.delete_cash_flows(body.ids, read))
        except trade_db.CashFlowConflict:
            raise HTTPException(status_code=409, detail="an entry was changed or deleted meanwhile") from None
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            raise _db_error(e) from None
        deps.background(assets.refresh)
        return {"ok": True, "deleted": n}

    @app.get("/api/cash-check")
    async def cash_pending(request: Request):
        deps.require_session(request)
        return JSONResponse(to_jsonable(assets.cash_pending()))

    @app.post("/api/cash-check/run")
    async def cash_check_run(request: Request):
        """The check on its own (the desktop ran it after a KIS 조회 only): the
        balances are read from KIS, the dividends looked up for the stocks the
        trades hold or sold since KIS_START."""
        deps.require_session(request)

        def run() -> dict:
            return assets.run_cash_check(None, svc_cash_tickers(), unattended=False)
        try:
            out = await asyncio.to_thread(run)
        except sqlite3.Error as e:
            raise _db_error(e) from None
        if out["saved"]:
            deps.background(assets.refresh)
        await deps.announce()
        return JSONResponse(to_jsonable(out))

    @app.post("/api/cash-check/record")
    async def cash_check_record(request: Request, body: _Record):
        deps.require_session(request)
        picks = [{"checked": p.checked, "values": p.values.model_dump() if p.values else None} for p in body.picks]
        try:
            out = await asyncio.to_thread(assets.record_cash, body.token, picks)
        except LookupError:
            raise HTTPException(status_code=409, detail="pending rows changed") from None
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            raise _db_error(e) from None
        if out["saved"]:
            deps.background(assets.refresh)
        await deps.announce()
        return JSONResponse(to_jsonable(out))


def svc_cash_tickers() -> list[str]:
    """The KR tickers whose dividends matter to a cash check -- held, or sold since
    KIS_START (TradingHistoryTab._start_cash_check)."""
    from data_fetcher import is_kr_code
    from portfolio.cash_flow_calc import KIS_START
    return sorted({t.get("ticker") for t in trade_db.load_all_trades()
                   if t.get("ticker") and is_kr_code(t["ticker"])
                   and (not t.get("sell_date") or t["sell_date"] >= KIS_START)})
