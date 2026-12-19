"""server/routes_strategy.py — the Strategy tab's routes (roadmap 4-1 step 3).

- GET  /api/strategy/meta[?universe_size=&min_liquidity_eok=&max_positions=&check_weekday=]
                                   the form's choices; the rules' descriptions quote those numbers
- GET  /api/strategy               the run's state and the last result (runs, metrics, NAV, warnings)
- GET  /api/strategy/run?id=&cost= one run's monthly returns and trades
- GET  /api/strategy/holdout       the hold-out ledger's openings so far (the confirmation window, docs/ui.md 8.185)
- POST /api/strategy/run {conditions, markets, start, end, holdout_confirmed}   백테스트: 202, the run goes on in
                                   the background; 428 for an end past DEV_END without holdout_confirmed
- POST /api/strategy/cancel        중지
- POST /api/strategy/clear         초기화
- GET  /api/strategy/report        리포트 저장: the markdown as a download

While a run goes, its progress line reaches the browsers in the "strategy" notice
(twice a second at most); the result is fetched when the notice's version moves.
"""
import asyncio
import datetime as _dt
import logging
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from server.deps import Deps
from server.jsonable import to_jsonable
from server.strategy_state import HoldoutNotConfirmed
from strategy.trend_following import StrategyParams

logger = logging.getLogger(__name__)

PROGRESS_EVERY_S = 0.5


class _Run(BaseModel):
    conditions: dict
    markets: list[str]
    start: _dt.date
    end: _dt.date
    holdout_confirmed: bool = False


def register(app: FastAPI, deps: Deps) -> None:
    state = deps.strategy

    async def watch_progress() -> None:
        """Tell the browsers the progress line while the run goes (announce sends only a change)."""
        while state.is_running():
            await asyncio.sleep(PROGRESS_EVERY_S)
            await deps.announce()

    @app.get("/api/strategy/meta")
    async def meta(request: Request, universe_size: int | None = None, min_liquidity_eok: int | None = None,
                   max_positions: int | None = None, check_weekday: int | None = None):
        deps.require_session(request)
        params = None
        given = {"universe_size": universe_size, "min_liquidity_eok": min_liquidity_eok,
                 "max_positions": max_positions, "check_weekday": check_weekday}
        if any(v is not None for v in given.values()):
            from services.strategy import TrendConditions
            try:
                params = TrendConditions.from_dict({k: v for k, v in given.items() if v is not None}).params()
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from None
        return JSONResponse(to_jsonable(await asyncio.to_thread(state.meta, params or StrategyParams())))

    @app.get("/api/strategy")
    def get_strategy(request: Request):
        deps.require_session(request)
        return JSONResponse(to_jsonable(state.view()))

    @app.get("/api/strategy/run")
    async def run_detail(request: Request, id: str, cost: float):
        deps.require_session(request)
        out = await asyncio.to_thread(state.detail, id, cost)
        if out is None:
            raise HTTPException(status_code=404, detail="no such run in the shown result")
        return JSONResponse(to_jsonable(out))

    @app.get("/api/strategy/holdout")
    async def holdout(request: Request):
        deps.require_session(request)
        try:
            got = await asyncio.to_thread(state.holdout_history)
        except OSError as e:
            logger.warning("Could not read the hold-out ledger", exc_info=True)
            raise HTTPException(status_code=503, detail=f"the hold-out ledger could not be read: {e}") from None
        return JSONResponse(to_jsonable(got))

    @app.post("/api/strategy/run", status_code=202)
    async def start_run(request: Request, body: _Run):
        deps.require_session(request)
        try:
            state.start(body.conditions, body.markets, body.start, body.end, body.holdout_confirmed)
        except HoldoutNotConfirmed as e:
            raise HTTPException(status_code=428, detail=str(e)) from None
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except RuntimeError:
            raise HTTPException(status_code=409, detail="a backtest is already running") from None
        # The run and its progress are scheduled before the announce: a request cancelled
        # in that await would otherwise leave the state "running" with no run (code
        # review/codex.md 2026-12-19).
        deps.background(state.run)
        # Among the app's background tasks, so the shutdown cancels it with them.
        tasks = request.app.state.background_tasks
        task = asyncio.ensure_future(watch_progress())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        await deps.announce()
        return {"ok": True}

    @app.post("/api/strategy/cancel")
    async def cancel(request: Request):
        deps.require_session(request)
        stopped = state.cancel()
        await deps.announce()
        return {"ok": stopped}

    @app.post("/api/strategy/clear")
    async def clear(request: Request):
        deps.require_session(request)
        try:
            state.clear()
        except RuntimeError:
            raise HTTPException(status_code=409, detail="a backtest is running") from None
        await deps.announce()
        return {"ok": True}

    @app.get("/api/strategy/report")
    async def report(request: Request):
        deps.require_session(request)
        got = await asyncio.to_thread(state.report)
        if got is None:
            raise HTTPException(status_code=404, detail="no result to save")
        name, text = got
        return Response(text.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
