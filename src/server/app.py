"""server/app.py — create_app(): the web server's routes, WebSocket and minute loop.

- GET  /api/health             no login: is the server up, has the Universe loaded
- POST /api/login {password}   sets the session cookie; POST /api/logout clears it
- GET  /api/session            200 with a valid session, else 401 (what the page asks when its
                               WebSocket drops: log in again, or just reconnect)
- GET  /api/universe           the rows, their version and when they changed
- GET  /api/chart?ticker=&market=[&variant=]   one stock's MA chart (services.chart)
- WS   /ws                     {"type": "universe", "version": n} after every change
- /                            the built frontend (web/dist) when it exists

The minute loop (start_loop=True) runs the full load at start, then a quote
refresh at every minute's :00, whether or not a browser is connected (user
decision 2026-12-17, roadmap 4-1), each in a worker thread so the server keeps
answering. Everything but /api/health and /api/login needs the session cookie.
"""
import asyncio
import datetime as _dt
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from server.auth import COOKIE, SESSION_SECONDS, Auth
from server.jsonable import frame_columns, to_jsonable
from server.state import UniverseState

logger = logging.getLogger(__name__)


def seconds_to_next_minute(now: _dt.datetime) -> float:
    """Seconds until the next minute's :00 (the desktop's tick, docs/ui.md 8.178)."""
    nxt = (now + _dt.timedelta(minutes=1)).replace(second=0, microsecond=0)
    return max(0.0, (nxt - now).total_seconds())


class _Login(BaseModel):
    password: str


class Hub:
    """The open WebSockets; broadcast() drops the ones that fail."""
    def __init__(self):
        self.sockets: set[WebSocket] = set()

    async def broadcast(self, message: dict) -> None:
        for ws in list(self.sockets):
            try:
                await ws.send_json(message)
            except Exception:
                # boundary: a closed browser must not stop the others' notice.
                self.sockets.discard(ws)


def create_app(state: UniverseState | None = None, auth: Auth | None = None,
               start_loop: bool = True, static_dir: str | None = None,
               secure_cookie: bool | None = None) -> FastAPI:
    state = state or UniverseState()
    auth = auth or Auth()
    hub = Hub()
    if secure_cookie is None:
        secure_cookie = os.environ.get("NEXUS_WEB_SECURE_COOKIE", "") == "1"

    async def run_and_announce(step) -> None:
        try:
            changed = await asyncio.to_thread(step)
        except Exception:
            # boundary: services never raise; a bug must not end the loop.
            logger.exception("Universe update failed")
            return
        if changed:
            await hub.broadcast({"type": "universe", "version": state.version})

    async def minute_loop() -> None:
        await run_and_announce(state.full_load)
        while True:
            await asyncio.sleep(seconds_to_next_minute(_dt.datetime.now()))
            await run_and_announce(state.tick)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not auth.enabled:
            logger.warning("NEXUS_WEB_PASSWORD is not set: nobody can log in")
        task = asyncio.create_task(minute_loop()) if start_loop else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    app = FastAPI(title="Nexus Trading", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.universe = state
    app.state.hub = hub

    def require_session(request: Request) -> None:
        if not auth.valid(request.cookies.get(COOKIE)):
            raise HTTPException(status_code=401, detail="login required")

    @app.get("/api/health")
    def health():
        return {"ok": True, "loaded": state.loaded, "version": state.version}

    @app.post("/api/login")
    def login(body: _Login, response: Response):
        if not auth.check_password(body.password):
            raise HTTPException(status_code=401, detail="wrong password")
        response.set_cookie(COOKIE, auth.new_session(), max_age=SESSION_SECONDS, httponly=True,
                            samesite="strict", secure=secure_cookie)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        # The attributes the login set: a browser may keep a Secure cookie otherwise.
        response.delete_cookie(COOKIE, httponly=True, samesite="strict", secure=secure_cookie)
        return {"ok": True}

    @app.get("/api/session")
    def session(request: Request):
        require_session(request)
        return {"ok": True}

    @app.get("/api/universe")
    def universe(request: Request):
        require_session(request)
        return JSONResponse(to_jsonable(state.snapshot()))

    @app.get("/api/chart")
    async def chart(request: Request, ticker: str, market: str, variant: str | None = None):
        require_session(request)
        from services.chart import load_stock_chart
        got = await asyncio.to_thread(load_stock_chart, ticker, market, variant)
        return JSONResponse({"ticker": ticker, "market": market, "error": got.error,
                             "frame": frame_columns(got.df), "side": to_jsonable(got.side),
                             "overlays": to_jsonable(got.overlays), "buys": to_jsonable(got.buys)})

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        if not auth.valid(socket.cookies.get(COOKIE)):
            # After the accept: a close before it is an HTTP 403 to the handshake, and
            # the browser sees code 1006, not this one (code review 2026-12-17).
            await socket.close(code=4401)
            return
        hub.sockets.add(socket)
        try:
            await socket.send_json({"type": "universe", "version": state.version})
            while True:
                await socket.receive_text()          # the browser sends nothing; this waits for its close
        except WebSocketDisconnect:
            pass
        finally:
            hub.sockets.discard(socket)

    if static_dir and os.path.isdir(static_dir):
        from fastapi.staticfiles import StaticFiles
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="web")

    return app
