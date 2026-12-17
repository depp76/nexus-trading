"""server/routes_assets.py — the Dashboard's and Total Asset's routes (roadmap 4-1 step 3).

- GET  /api/dashboard               the market strips (from the Universe's index rows) and the
                                    asset KPIs and charts (from the Total Asset result)
- GET  /api/assets                  the weekly table, the P/L breakdown, by stock
- POST /api/assets/snapshots {weeks}   마감 갱신: the closed weeks that differ take the current values
- GET  /api/ledger[?details=1]      the 입출금 장부 (details: with the KIS dividend schedules)
- POST /api/ledger {date, kind, amount, name, memo}      add an entry (source "manual")
- PUT  /api/ledger/{id}             replace an entry's editable fields
- POST /api/ledger/delete {ids}     delete entries, all or none
- GET  /api/cash-check              the rows a KIS cash check left for the user
- POST /api/cash-check/run          read the KIS balances and check them against the ledger now
- POST /api/cash-check/record {generation, picks}   save the ticked rows

Every route needs the session; reads and writes run in a worker thread; a write goes
through trade_db (services.assets checks a typed entry as CashFlowDialog does) and is
followed by a recomputation of the Total Asset result, announced over /ws when it is done.
"""
import asyncio
import logging
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import trade_db
from server.deps import Deps
from server.jsonable import to_jsonable
from services import assets as svc
from services import dashboard

logger = logging.getLogger(__name__)


class _Entry(BaseModel):
    date: str
    kind: str
    amount: float | str
    name: str = ""
    memo: str = ""


class _Ids(BaseModel):
    ids: list[int]


class _Weeks(BaseModel):
    weeks: list[str] | None = None


class _Pick(BaseModel):
    checked: bool
    values: _Entry | None = None


class _Record(BaseModel):
    generation: int
    picks: list[_Pick]


def _db_error(e: Exception) -> HTTPException:
    logger.error("portfolio.db failed", exc_info=e)
    return HTTPException(status_code=503, detail=f"portfolio.db: {e}")


def register(app: FastAPI, deps: Deps) -> None:
    assets, universe = deps.assets, deps.universe

    def checked_entry(body: _Entry) -> dict:
        values, why = svc.check_cash_flow(body.model_dump(), assets.now().date().isoformat())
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
            n = await asyncio.to_thread(assets.accept_snapshot_diffs, body.weeks)
        except sqlite3.Error as e:
            raise _db_error(e) from None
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
    async def add_entry(request: Request, body: _Entry):
        deps.require_session(request)
        row = dict(checked_entry(body), source="manual")
        try:
            await asyncio.to_thread(trade_db.add_cash_flows, [row])
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            raise _db_error(e) from None
        deps.background(assets.refresh)
        return {"ok": True}

    @app.put("/api/ledger/{row_id}")
    async def update_entry(request: Request, row_id: int, body: _Entry):
        deps.require_session(request)
        row = checked_entry(body)
        try:
            await asyncio.to_thread(trade_db.update_cash_flow, row_id, row)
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
            n = await asyncio.to_thread(trade_db.delete_cash_flows, body.ids)     # one transaction: all or none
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
        """The check on its own (the desktop runs it after a KIS 조회 only): the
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
            out = await asyncio.to_thread(assets.record_cash, body.generation, picks)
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
