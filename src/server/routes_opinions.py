"""server/routes_opinions.py — GET /api/opinions?ticker=: the MA chart's 리포트 tab, the brokers' opinions
and target prices of a KR stock (services/opinion_view.py, docs/ui.md 8.238)."""
import asyncio

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from data_fetcher import is_kr_code
from server.deps import Deps
from server.jsonable import to_jsonable
from server.routes_universe import check_ticker


def register(app: FastAPI, deps: Deps) -> None:
    @app.get("/api/opinions")
    async def opinions(request: Request, ticker: str):
        from services.opinion_view import stock_opinions
        deps.require_session(request)
        ticker = check_ticker(ticker.strip().upper())
        if not is_kr_code(ticker):
            raise HTTPException(status_code=400, detail="Korean stocks only")
        return JSONResponse(to_jsonable(await asyncio.to_thread(stock_opinions, ticker)))
