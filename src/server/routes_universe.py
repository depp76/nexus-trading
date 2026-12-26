"""server/routes_universe.py — the Trading Universe's routes beyond the rows (docs/ui.md 2, 8.95, 8.177).

- POST /api/universe/add {market, ticker}   종목 추가 (custom_settings.json `added`)
- POST /api/universe/remove {ticker}        유니버스에서 제거 (`deleted`)
- GET  /api/universe/prefs                  {atr_period, signals: {on, off}}
- POST /api/universe/prefs {atr_period?, signals?}   the ATR 기간 and the 전략 신호 conditions
- GET  /api/universe/signals                the variants and today's runs ({variant: lists})
- POST /api/universe/signals {variant}      run a variant (202; the "signals" notice follows it)
- GET  /api/universe/check?ticker=&market=&name=&variant=   the MA chart's 전략 점검 for one stock
                                            (services/strategy_check.py; desktop removal stage A)
- GET  /api/atr-chart?ticker=&period=       the ATR% cell's one-year chart (docs/ui.md 8.177)
- GET  /api/universe/weekly-movers?market=&etf=   주간 등락: each week's 30 risers and fallers over
                                            the last three months, ETFs / ETNs only with etf=1
                                            (services/weekly_movers.py, docs/ui.md 8.182)
- GET  /api/universe/weekly-strength        the 종목 menu's 주간 강세 stocks of the markets switched on
                                            (services/weekly_movers.py weekly_strength, docs/ui.md 8.225)
- POST /api/stock-report {ticker}           AI 종목 리포트 (Gemini, gemini_helper)

A change to the prefs, the added / removed tickers or the status is told to every browser
by a {"type": "universe-prefs"} notice (the rows by the "universe" notice as before).
"""
import asyncio
import logging
import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from server.deps import Deps
from server.jsonable import to_jsonable

logger = logging.getLogger(__name__)

ADD_MARKETS = ("KOSPI", "KOSDAQ", "US")      # ui/dialogs/add_ticker.py ADD_TICKER_MARKETS
PROGRESS_EVERY_S = 0.5


class _Add(BaseModel):
    market: str
    ticker: str


class _Remove(BaseModel):
    ticker: str


class _Prefs(BaseModel):
    atr_period: int | None = None
    signals: dict | None = None
    us_index: str | None = None


class _Variant(BaseModel):
    variant: str


class _Report(BaseModel):
    ticker: str


# What a ticker may hold: KRX codes, Yahoo symbols (BRK-B, BRK.B, ^KS11, KRW=X, CL=F).
# A path separator or anything else never reaches the data layer, whose caches put the
# ticker in a file name (Fable review 2026-12-18).
_TICKER = re.compile(r"[A-Z0-9.^=\-]{1,32}")


def check_ticker(ticker: str) -> str:
    """`ticker` as given when it is a ticker; HTTPException 400 otherwise."""
    if not _TICKER.fullmatch(ticker or ""):
        raise HTTPException(status_code=400, detail="bad ticker")
    return ticker


def _ticker(raw: str) -> str:
    return check_ticker(raw.strip().upper())


def register(app: FastAPI, deps: Deps, signals, broadcast) -> None:
    """`signals` is the SignalsState, `broadcast(message)` sends one notice to every browser."""
    state = deps.universe

    @app.post("/api/universe/add")
    async def add(request: Request, body: _Add):
        from services.highlights import save_added
        deps.require_session(request)
        ticker = _ticker(body.ticker)
        if body.market not in ADD_MARKETS:
            raise HTTPException(status_code=400, detail="market must be KOSPI, KOSDAQ or US")
        row, error = await asyncio.to_thread(state.add_ticker, body.market, ticker)
        if row is None:
            if error == "already":
                raise HTTPException(status_code=409, detail=f"'{ticker}'은(는) 이미 표에 있습니다.")
            raise HTTPException(status_code=404, detail=error or "종목을 찾지 못했습니다.")
        try:
            await asyncio.to_thread(save_added, row.get("market") or body.market, row.get("ticker", ticker))
        except (OSError, ValueError) as e:
            # Not saved: the row goes again, or the page was told "failed" while every browser
            # kept seeing it until the next full load (Fable review / gemini.md 2026-12-18).
            logger.warning("Added ticker %s not saved: %s", ticker, e)
            await asyncio.to_thread(state.remove_ticker, row.get("ticker", ticker))
            raise HTTPException(status_code=500, detail="custom_settings.json could not be saved") from e
        await deps.announce()
        return {"ticker": row.get("ticker", ticker), "name": row.get("name", ticker), "market": row.get("market")}

    @app.post("/api/universe/remove")
    async def remove(request: Request, body: _Remove):
        from services.highlights import save_deleted
        deps.require_session(request)
        ticker = _ticker(body.ticker)
        row = state.row(ticker)
        if row is None:
            # Only a row of the table: anything else piled up in custom_settings.json `deleted`.
            raise HTTPException(status_code=404, detail="not in the table")
        if row.get("is_index"):
            raise HTTPException(status_code=400, detail="an index row is not removed")
        try:
            await asyncio.to_thread(save_deleted, ticker)
        except (OSError, ValueError) as e:
            logger.warning("Removed ticker %s not saved: %s", ticker, e)
            raise HTTPException(status_code=500, detail="custom_settings.json could not be saved") from e
        await asyncio.to_thread(state.remove_ticker, ticker)
        await deps.announce()
        return {"ticker": ticker}

    @app.get("/api/universe/prefs")
    def prefs(request: Request):
        from services.highlights import load_prefs
        deps.require_session(request)
        return load_prefs()

    @app.post("/api/universe/prefs")
    async def save_prefs(request: Request, body: _Prefs):
        from services.highlights import save_prefs as save
        deps.require_session(request)
        try:
            got = await asyncio.to_thread(save, body.atr_period, body.signals, body.us_index)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except OSError as e:
            logger.warning("Universe preferences not saved: %s", e)
            raise HTTPException(status_code=500, detail="custom_settings.json could not be saved") from e
        await broadcast({"type": "universe-prefs"})
        return got

    @app.get("/api/universe/signals")
    def signals_view(request: Request):
        deps.require_session(request)
        return JSONResponse(to_jsonable({**signals.view(), "variants": signals.variants()}))

    async def watch_progress() -> None:
        while signals.notice()["running"]:
            await asyncio.sleep(PROGRESS_EVERY_S)
            await deps.announce()

    @app.post("/api/universe/signals", status_code=202)
    async def run_signals(request: Request, body: _Variant):
        deps.require_session(request)
        try:
            started = signals.start(body.variant)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        if started == "busy":
            raise HTTPException(status_code=409, detail="다른 전략 신호를 계산하는 중입니다")
        if started == "started":
            # Scheduled before the announce: a request cancelled in that await would otherwise
            # leave the run "running" with nothing running it (code review/codex.md 2026-12-19).
            deps.background(lambda: signals.run(body.variant))
            # Kept with the app's background tasks, so the shutdown cancels and awaits it as the
            # Strategy tab's does (Fable review / gemini.md 2026-12-18).
            progress = asyncio.ensure_future(watch_progress())
            tasks = request.app.state.background_tasks
            tasks.add(progress)
            progress.add_done_callback(tasks.discard)
            await deps.announce()
        return {"status": started}

    @app.get("/api/universe/check")
    async def strategy_check(request: Request, ticker: str, market: str, name: str = "", variant: str = ""):
        from services.strategy_check import check_view
        deps.require_session(request)
        ticker = _ticker(ticker)
        got = await asyncio.to_thread(check_view, ticker, market, name, variant, signals.picks_for)
        return JSONResponse(to_jsonable(got))

    @app.get("/api/atr-chart")
    async def atr_chart(request: Request, ticker: str, period: int = 20):
        from services.universe import atr_chart as build
        deps.require_session(request)
        ticker = _ticker(ticker)
        if period not in (14, 20):
            raise HTTPException(status_code=400, detail="period must be 14 or 20")
        data, error = await asyncio.to_thread(build, ticker, period)
        if data is not None:
            row = state.row(ticker) or {}
            data = {**data, "us": row.get("currency") == "$",
                    "table_date": ((row.get("changes") or {}).get("atr" if period == 20 else f"atr{period}") or {}).get("date")}
        return JSONResponse(to_jsonable({"ticker": ticker, "data": data, "error": error}))

    @app.get("/api/universe/weekly-movers")
    async def weekly_movers(request: Request, market: str, etf: bool = False):
        from services.weekly_movers import MARKETS, cached_weekly_movers
        deps.require_session(request)
        if market not in MARKETS:
            raise HTTPException(status_code=400, detail="market must be KOSPI, KOSDAQ or US")
        got = await asyncio.to_thread(cached_weekly_movers, state.stock_rows(), market, not etf)
        return JSONResponse(to_jsonable(got))

    @app.get("/api/universe/weekly-strength")
    async def weekly_strength(request: Request):
        from services.weekly_movers import weekly_strength as build
        deps.require_session(request)
        got = await asyncio.to_thread(build, state.stock_rows(), state.snapshot()["markets"])
        return JSONResponse(to_jsonable(got))

    @app.post("/api/stock-report")
    async def stock_report(request: Request, body: _Report):
        deps.require_session(request)
        ticker = _ticker(body.ticker)
        item = state.row(ticker)
        if item is None:
            raise HTTPException(status_code=404, detail=f"{ticker}의 데이터를 찾지 못했습니다.")

        def build() -> str:
            import gemini_helper
            return gemini_helper.stock_report_summary(dict(item))
        try:
            text = await asyncio.to_thread(build)
        except Exception as e:
            # boundary: the Gemini SDK raises arbitrary types (GeminiStockReportThread).
            logger.warning("Gemini stock report failed for %s", ticker, exc_info=True)
            raise HTTPException(status_code=502, detail=str(e) or type(e).__name__) from e
        return {"ticker": ticker, "name": item.get("name", ticker), "text": text}
