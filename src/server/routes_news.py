"""server/routes_news.py — the news routes (docs/ui.md 8.228, 8.230).

- POST /api/news/collect {on}               the nightly title collection on or off (the "news" notice)
- GET  /api/news?ticker=&name=&everything=  the MA chart's 뉴스 tab: a KR stock's titles of the last three
                                            months (services/news_view.py; news.db read-only)
"""
import asyncio
import logging
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from data_fetcher import is_kr_code
from server.deps import Deps
from server.jsonable import to_jsonable
from server.routes_universe import check_ticker

logger = logging.getLogger(__name__)


class _Switch(BaseModel):
    on: bool


def register(app: FastAPI, deps: Deps, news) -> None:
    @app.post("/api/news/collect")
    async def news_collect(request: Request, body: _Switch):
        """The nightly news-title collection on or off (the 계정 menu); the "news" notice."""
        deps.require_session(request)
        if not await asyncio.to_thread(news.set_enabled, body.on):
            raise HTTPException(status_code=500, detail="app_settings.json could not be saved")
        await deps.announce()
        return JSONResponse(to_jsonable(await asyncio.to_thread(news.notice)))

    @app.get("/api/news")
    async def stock_news(request: Request, ticker: str, name: str = "", everything: bool = False):
        from services.news_view import stock_news as build
        deps.require_session(request)
        ticker = check_ticker(ticker.strip().upper())
        if not is_kr_code(ticker):
            raise HTTPException(status_code=400, detail="Korean stocks only")
        try:
            got = await asyncio.to_thread(build, ticker, name.strip()[:64], everything)
        except sqlite3.Error as e:
            logger.warning("News of %s could not be read", ticker, exc_info=True)
            raise HTTPException(status_code=503, detail=f"news.db: {type(e).__name__}: {e}") from None
        return JSONResponse(to_jsonable(got))
