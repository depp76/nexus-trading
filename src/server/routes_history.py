"""server/routes_history.py — Trading History's routes (roadmap 4-1 step 3).

- GET  /api/history                 the lots, the stock account's KPIs, the footer line
- POST /api/history/kis/preview     KIS 조회: 예수금 and the new executions' import plan (nothing saved to the trades)
- POST /api/history/kis/apply {token}    추가: save the previewed plan
- POST /api/history/kis/cancel {token}   취소: drop it
- POST /api/history/trades {market, ticker, buy_date, buy_price, qty, buy_amount, confirm}
                                    거래 추가: checked, the ticker looked up; saved only with confirm

Trades are never edited or deleted (docs/ui.md 8.54): there is no such route.
"""
import asyncio
import logging
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from server.deps import Deps
from server.jsonable import to_jsonable

logger = logging.getLogger(__name__)


class _Token(BaseModel):
    token: str


class _Trade(BaseModel):
    market: str
    ticker: str
    buy_date: str
    buy_price: float | str
    qty: float | str
    buy_amount: float | str | None = None
    confirm: bool = False


def register(app: FastAPI, deps: Deps) -> None:
    history = deps.history

    @app.get("/api/history")
    async def get_history(request: Request):
        deps.require_session(request)
        return JSONResponse(to_jsonable(await asyncio.to_thread(history.view)))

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
        values = body.model_dump(exclude={"confirm"})
        try:
            out = await asyncio.to_thread(history.add_trade, values, body.confirm)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except sqlite3.Error as e:
            logger.error("Trade save failed", exc_info=True)
            raise HTTPException(status_code=503, detail=f"portfolio.db: {e}") from None
        await deps.announce()
        return JSONResponse(to_jsonable(out))
