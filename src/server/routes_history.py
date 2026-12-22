"""server/routes_history.py — Trading History's routes (roadmap 4-1 step 3).

- GET  /api/history                 the lots, the stock account's KPIs, the footer line
- GET  /api/history/weekly          주간 수익률 (docs/ui.md 8.221): the lots' weekly returns as last computed;
                                    when out of date a computation starts behind the answer ("weekly" notice)
- POST /api/history/kis/preview     KIS 조회: 예수금 and the new executions' import plan (nothing saved to the trades)
- POST /api/history/kis/apply {token}    추가: save the previewed plan
- POST /api/history/kis/cancel {token}   취소: drop it
- POST /api/history/trades {market, ticker, buy_date, buy_price, qty, buy_amount, confirm, request_id}
                                    거래 추가: checked, the ticker looked up; saved only with confirm,
                                    once per request_id

A write answers once the trades are saved; the prices and the Total Asset result
follow in the background (HistoryState.after_write) and are announced over /ws.

Trades are never edited or deleted (docs/ui.md 8.54): there is no such route.
"""
import asyncio
import logging
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictFloat, StrictInt, StrictStr

import trade_db
from server.deps import Deps
from server.jsonable import to_jsonable

logger = logging.getLogger(__name__)


class _Token(BaseModel):
    token: str


# Strict: a JSON true is no number (lax mode made it 1.0; code review/codex.md 2026-12-17 P1).
_Number = StrictFloat | StrictInt | StrictStr


class _Trade(BaseModel):
    market: str
    ticker: str
    buy_date: str
    buy_price: _Number
    qty: _Number
    buy_amount: _Number | None = None
    confirm: bool = False
    request_id: str = ""        # the confirmed request's id: sent again, it saves nothing


def register(app: FastAPI, deps: Deps) -> None:
    history = deps.history

    @app.get("/api/history")
    async def get_history(request: Request):
        deps.require_session(request)
        return JSONResponse(to_jsonable(await asyncio.to_thread(history.view)))

    @app.get("/api/history/weekly")
    async def get_weekly(request: Request):
        deps.require_session(request)
        weekly = deps.weekly
        if await asyncio.to_thread(weekly.due):
            deps.background(weekly.compute)
        # In a worker thread: view() waits for the history state's lock, held over database writes.
        return JSONResponse(to_jsonable(await asyncio.to_thread(weekly.view)))

    @app.post("/api/history/kis/preview")
    async def kis_preview(request: Request):
        deps.require_session(request)
        out = await asyncio.to_thread(history.kis_preview)
        await deps.announce()
        return JSONResponse(to_jsonable(out))

    @app.post("/api/history/kis/apply")
    async def kis_apply(request: Request, body: _Token):
        deps.require_session(request)
        try:
            out = await asyncio.to_thread(history.kis_apply, body.token)
        except LookupError:
            raise HTTPException(status_code=409, detail="preview is no longer current") from None
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            logger.error("KIS import save failed", exc_info=True)
            raise HTTPException(status_code=503, detail=f"portfolio.db: {e}") from None
        finally:
            await deps.announce()
        deps.background(history.after_write)
        return JSONResponse(to_jsonable(out))

    @app.post("/api/history/kis/cancel")
    async def kis_cancel(request: Request, body: _Token):
        deps.require_session(request)
        await asyncio.to_thread(history.kis_cancel, body.token)
        await deps.announce()
        return {"ok": True}

    @app.post("/api/history/trades")
    async def add_trade(request: Request, body: _Trade):
        deps.require_session(request)
        values = body.model_dump(exclude={"confirm", "request_id"})
        if len(body.request_id) > 64:
            raise HTTPException(status_code=422, detail="bad request_id")
        try:
            out = await asyncio.to_thread(history.add_trade, values, body.confirm, body.request_id)
        except trade_db.TradeRequestConflict:
            raise HTTPException(status_code=409, detail="this request was saved with other values") from None
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            logger.error("Trade save failed", exc_info=True)
            raise HTTPException(status_code=503, detail=f"portfolio.db: {e}") from None
        await deps.announce()
        if out.get("status") == "saved" and not out.get("duplicate"):
            deps.background(history.after_write)
        return JSONResponse(to_jsonable(out))
