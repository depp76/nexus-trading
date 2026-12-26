"""server/app.py — create_app(): the web server's routes, WebSocket and minute loop.

- GET  /api/health             no login: is the server up, has the Universe loaded, the error
                               text and the retry status (waiting for the network, failed loads
                               in a row, the parts missing, the next try)
- POST /api/login {password}   sets the session cookie; POST /api/logout clears it
- GET  /api/session            200 with a valid session, else 401 (what the page asks when its
                               WebSocket drops: log in again, or just reconnect)
- GET  /api/universe           the rows, their version and when they changed
- GET  /api/chart?ticker=&market=[&variant=]   one stock's MA chart (services.chart)
- GET  /api/company-info?ticker=   the MA chart's 기업 정보 tab: DART results and segments (services.company_info)
- GET  /api/highlights         the rows' status {ticker: "On" | "Tg"} (services.highlights, docs/ui.md 1.7)
- POST /api/highlights/cycle {ticker}   the identity cell's button: - -> On (보유) -> Tg (관심) -> -;
                               the other browsers hear {"type": "highlights"} and ask again
- POST /api/universe/markets {markets}   the market toggles (docs/ui.md 2.1): saved in
                               custom_settings.json `markets`; a market switched off goes from the
                               rows, one switched on is loaded alone (UniverseState.apply_markets)
- WS   /ws                     {"type": "universe", "version": n, "error": text, "status": text} at
                               the connect and whenever one changes (new rows, a failure, a
                               recovery, a retry, the wait for the network)
- /                            the built frontend (web/dist) when it exists

The minute loop (start_loop=True) waits for DNS first (at most
services.network.DNS_WAIT_S: a LaunchDaemon starts before the Mac's network), runs
the full load, then a quote refresh at every minute's :00, whether or not a browser
is connected (user decision 2026-12-17, roadmap 4-1), and wakes between the minutes
when a load that missed a part is due again (UniverseState: 30 s, doubling, at most
5 minutes); each step in a worker thread so the server keeps answering; beside it the members of the switched-off index markets are fetched when
due (UniverseState.refresh_index_members). The backup loop beside it copies
portfolio.db and the settings files once a day (services.backup.DailyBackup: at the
minute tick of 04:30, and at the start only when the newest backup is older than 24
hours; user decision 2026-12-17), in a worker thread too. Everything but /api/health and /api/login
needs the session cookie. Identical chart requests under way at once share one load.
"""
import asyncio
import contextlib
import datetime as _dt
import functools
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from server import output_logs, routes_assets, routes_history, routes_news, routes_opinions, routes_strategy, routes_universe
from server.assets_state import AssetState
from server.auth import COOKIE, SESSION_SECONDS, Auth
from server.dart_state import DartState
from server.deps import Deps
from server.history_state import HistoryState
from server.jsonable import frame_columns, to_jsonable
from server.news_state import NewsState
from server.signals_state import SignalsState
from server.state import UniverseState
from server.strategy_state import StrategyState
from server.weekly_state import WeeklyState
from services import dart_sync
from services.backup import DailyBackup

logger = logging.getLogger(__name__)

DART_PROGRESS_S = 1.0             # how often a DART run's progress line is announced
NEWS_PROGRESS_S = 10.0            # while a news-title collection runs, how often its notice is looked at
NEWS_STOP_WAIT_S = 5.0            # ... and a news-title collection (it ends before its next KIS call)
DART_STOP_WAIT_S = 5.0            # at shutdown, how long a cancelled DART run is waited for
LOOP_RESTART_S = 5.0              # a server loop that died of an error is started again this much later


def next_minute(now: _dt.datetime) -> _dt.datetime:
    """The next minute's :00 after `now` (the desktop's tick, docs/ui.md 8.178)."""
    return (now + _dt.timedelta(minutes=1)).replace(second=0, microsecond=0)


def seconds_to_next_minute(now: _dt.datetime) -> float:
    """Seconds until the next minute's :00."""
    return max(0.0, (next_minute(now) - now).total_seconds())


async def sleep_to_next_minute(clock, now: _dt.datetime | None = None) -> None:
    """Sleep until `clock()` has reached the :00 after `now` (default: clock()).

    asyncio's timer runs on the monotonic clock and can wake a few ms before the wall
    clock's :00 (seen 2026-12-18: 59.997). A loop that then ran its step and asked for
    "the next :00" again got the same minute 3 ms later and ran the step twice in a row;
    so the remainder is slept here instead. A wall clock set back (more than a minute
    left) aims at the :00 after the new time rather than waiting out the jump."""
    target = next_minute(clock() if now is None else now)
    while True:
        current = clock()
        left = (target - current).total_seconds()
        if left <= 0:
            return
        if left > 60:
            target = next_minute(current)
            left = (target - current).total_seconds()
        await asyncio.sleep(left)


class _Login(BaseModel):
    password: str


class _Ticker(BaseModel):
    ticker: str


class _Markets(BaseModel):
    markets: list[str]


class Hub:
    """The open WebSockets; broadcast() sends to all of them at once and drops the ones
    that fail or do not take the message within `send_timeout` seconds: one stalled
    connection used to hold back the others' notice and the next minute's refresh
    (code review/codex.md 2026-12-17). A dropped browser reconnects and is told the
    version then, so it misses nothing but the notices in between.

    One send at a time per socket (`lock(ws)`): the connect's first notices and a
    broadcast used to overlap on one socket (code review/gemini.md 2026-12-17 P1)."""
    def __init__(self, send_timeout: float = 5.0):
        self.sockets: set[WebSocket] = set()
        self.send_timeout = send_timeout
        self._locks: dict[WebSocket, asyncio.Lock] = {}

    def add(self, ws: WebSocket) -> None:
        self._locks.setdefault(ws, asyncio.Lock())
        self.sockets.add(ws)

    def discard(self, ws: WebSocket) -> None:
        self.sockets.discard(ws)
        self._locks.pop(ws, None)

    def lock(self, ws: WebSocket) -> asyncio.Lock:
        return self._locks.setdefault(ws, asyncio.Lock())

    async def _send(self, ws: WebSocket, message: dict) -> None:
        # A socket dropped meanwhile is not sent to, and its lock is not made again: the
        # setdefault in lock() put a fresh lock back for a socket discard() had removed
        # (code review/gemini.md 2026-12-18 P1). No await between the check and the lock.
        if ws not in self.sockets:
            return
        lock = self.lock(ws)
        try:
            async def send() -> None:
                async with lock:
                    await ws.send_json(message)
            await asyncio.wait_for(send(), self.send_timeout)
        except Exception:
            # boundary: a closed or stalled browser must not stop the others' notice.
            self.discard(ws)
            with contextlib.suppress(Exception):     # kept broad: the socket is given up either way
                await asyncio.wait_for(ws.close(), 1.0)

    async def broadcast(self, message: dict) -> None:
        await asyncio.gather(*(self._send(ws, message) for ws in list(self.sockets)))


def _web_files(static_dir: str):
    """web/dist with cache rules (2026-12-18): index.html is asked again every time
    (`no-cache`, answered 304 when unchanged), so a deploy reaches every browser at its next
    load -- without a Cache-Control header the browser guessed a lifetime from Last-Modified
    and kept the old page, which named chunks the deploy had removed. Vite's `assets/` files
    carry their content hash in their name and are kept a year."""
    from fastapi.staticfiles import StaticFiles

    class WebFiles(StaticFiles):
        def file_response(self, full_path, stat_result, scope, status_code=200):
            response = super().file_response(full_path, stat_result, scope, status_code)
            name = os.path.basename(str(full_path))
            if os.path.basename(os.path.dirname(str(full_path))) == "assets" and name != "index.html":
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "no-cache"
            return response
    return WebFiles(directory=static_dir, html=True)


def create_app(state: UniverseState | None = None, auth: Auth | None = None,
               start_loop: bool = True, static_dir: str | None = None,
               secure_cookie: bool | None = None, backup: DailyBackup | None = None,
               clock=_dt.datetime.now, assets: AssetState | None = None,
               history: HistoryState | None = None, strategy: StrategyState | None = None,
               dart: DartState | None = None, weekly: WeeklyState | None = None,
               news: NewsState | None = None) -> FastAPI:
    """`backup` is the daily backup's schedule (a DailyBackup by default; it runs only
    with start_loop) and `clock` the time its loop reads -- the tests pass their own.
    `assets` is the Total Asset result's state (server/assets_state.py), `history`
    Trading History's (server/history_state.py), `strategy` the Strategy tab's research
    run (server/strategy_state.py), `dart` the DART auto collection (server/dart_state.py; off
    unless NEXUS_DART_SYNC=1), `weekly` Trading History's 주간 수익률 (server/weekly_state.py),
    `news` the nightly news-title collection (server/news_state.py; the page turns it on and off)."""
    state = state or UniverseState()
    assets = assets or AssetState()
    history = history or HistoryState(assets)
    weekly = weekly or WeeklyState(quotes=history.live_quotes)

    def _universe_codes():
        snap = state.snapshot()
        return dart_sync.universe_codes(snap["rows"]) if snap["loaded"] else None

    dart = dart or DartState(universe_codes=_universe_codes)

    def _universe_rows():
        snap = state.snapshot()
        return snap["rows"] if snap["loaded"] else None

    news = news or NewsState(rows=_universe_rows)
    strategy = strategy or StrategyState()
    signals = SignalsState(state.stock_rows)
    backup = backup or DailyBackup()
    auth = auth or Auth()
    hub = Hub()
    if secure_cookie is None:
        secure_cookie = os.environ.get("NEXUS_WEB_SECURE_COOKIE", "") == "1"

    # What each state last told the browsers, by notice type; `sources` are the states' notice().
    sources: list = [state.notice, assets.notice, history.notice, strategy.notice, signals.notice, dart.notice,
                     weekly.notice, news.notice]
    # The states beside the Universe start as told: a connecting browser hears their
    # notice anyway, and only a change is worth a broadcast.
    announced: dict = {n["type"]: n for n in (source() for source in sources[1:])}
    tasks: set = set()                # background steps under way (kept so they are not collected)
    network_ready = asyncio.Event()   # set once the start's wait for DNS is over
    first_load_done = asyncio.Event()  # set once the start's full Universe load has ended, however it went

    async def run_and_announce(step) -> None:
        """Run a state step in a worker thread, then tell the browsers when a state's
        notice (its version, its error text) is not what they were last told: a failure
        and a recovery are announced too, not only new rows."""
        try:
            await asyncio.to_thread(step)
        except Exception:
            # boundary: services never raise; a bug must not end the loop.
            logger.exception("State update failed")
            return
        await announce()

    announce_lock = asyncio.Lock()

    def collect_notices() -> list[dict]:
        # In a worker thread: every notice() takes its state's threading lock, which a
        # worker may hold (history's over a book load), and the event loop must not wait
        # on it (code review/codex.md 2026-12-19). The order of `sources` is kept.
        return [source() for source in sources]

    async def announce() -> None:
        # One at a time: the loops and the routes announce at once, and a later notice must
        # not overtake an earlier one on a slow socket (code review/gemini.md 2026-12-18 P1).
        async with announce_lock:
            for notice in await asyncio.to_thread(collect_notices):
                if notice != announced.get(notice["type"]):
                    announced[notice["type"]] = notice
                    await hub.broadcast(notice)

    def background(step) -> None:
        """run_and_announce(step) without waiting for it: a write answers first, the
        recomputation it caused is announced when it is done."""
        task = asyncio.ensure_future(run_and_announce(step))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def minute_loop() -> None:
        members: asyncio.Task | None = None
        loop = asyncio.get_running_loop()

        def announce_soon() -> None:
            task = asyncio.ensure_future(announce())
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        def on_indices() -> None:
            # In the load's worker thread, which outlives a loop closed at the shutdown.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(announce_soon)
        state.on_indices = on_indices
        try:
            # Said before the wait, not after it: a browser sees "waiting for the network".
            state.set_network_wait(state.now())
            await announce()
            await run_and_announce(state.wait_for_network)
            network_ready.set()
            await run_and_announce(state.full_load)
            first_load_done.set()
            while True:
                # Beside the tick, not in it: the members of two markets take longer than a minute's refresh may.
                if members is None or members.done():
                    members = asyncio.create_task(run_and_announce(state.refresh_index_members))
                # The state's clock, which set the retry's time: the wall clock beside a
                # state on another one made every wake a retry that was not due.
                now = state.now()
                wait, retry = seconds_to_next_minute(now), state.seconds_to_retry(now)
                if retry is not None and retry < wait:
                    # A retry before the next :00: wake for it (a hair late, so it is due then).
                    await asyncio.sleep(retry + 0.05)
                    await run_and_announce(state.retry)
                    continue
                await sleep_to_next_minute(state.now, now)
                await run_and_announce(state.tick)
        finally:
            if members is not None:
                members.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await members

    async def assets_loop() -> None:
        """The Total Asset result (server/assets_state.py): once the start's wait for
        the network is over, then at every minute's :00 with today's live prices, as
        the desktop's 60-second tick -- in a task of its own, so a slow Universe load
        does not hold it back. A refresh still running at the next minute is asked to
        run once more (AssetState.refresh)."""
        await network_ready.wait()
        while True:
            await run_and_announce(assets.refresh)
            await sleep_to_next_minute(assets.now)

    async def history_loop() -> None:
        """Trading History (server/history_state.py): the lots and their prices once the
        network is there, then HistoryState.tick at every minute's :00 -- the live
        quotes, and every 30 minutes the unattended KIS import."""
        await network_ready.wait()
        await run_and_announce(history.reload)
        while True:
            await sleep_to_next_minute(history.now)
            await run_and_announce(history.tick)

    async def weekly_loop() -> None:
        """주간 수익률 computed ahead of the page (server/weekly_state.py, docs/ui.md 8.240): once the
        network is there, then at every minute's :00 when it is out of date -- new trades, a newer settled
        session, a retry come due. Nothing is fetched on the other minutes."""
        await network_ready.wait()
        while True:
            if await asyncio.to_thread(weekly.due):
                await run_and_announce(weekly.compute)
            await sleep_to_next_minute(_dt.datetime.now)

    async def backup_loop() -> None:
        """The daily backup (04:30), asked at every minute's :00 like the Universe tick but
        in a task of its own: a slow load or tick does not delay it, nor it them. The copy runs in a worker
        thread, so the server keeps answering; DailyBackup.run never raises."""
        while True:
            now = clock()
            if backup.due(now):
                await asyncio.to_thread(backup.run, now)
                now = clock()                # the copy took time
            # From the time that was checked, not a second reading: a day that turns between
            # the two is then seen at the next minute's :00, not a minute after it.
            await sleep_to_next_minute(clock, now)

    async def dart_loop() -> None:
        """DART auto collection (services/dart_sync.py, server/dart_state.py), when on: the
        first run once the start's Universe load has ended and START_DELAY_S more have passed
        (plan 11-1: neither the first rows nor the first quotes wait for it), then each run
        after the wait services.dart_sync.next_run gives. A run goes in a worker thread;
        its progress line is announced while it goes."""
        if not dart.enabled:
            return
        await first_load_done.wait()
        await asyncio.sleep(dart_sync.START_DELAY_S)
        at_start, force = True, False
        while True:
            step = asyncio.ensure_future(run_and_announce(functools.partial(dart.run, at_start, force)))
            tasks.add(step)
            step.add_done_callback(tasks.discard)
            while not step.done():
                await asyncio.wait({step}, timeout=DART_PROGRESS_S)
                await announce()
            wait, at_start, force = dart.next_run()
            await asyncio.sleep(wait)

    async def news_loop() -> None:
        """The nightly news-title collection (services/news_sync.py, server/news_state.py): asked at
        every minute's :00 whether tonight's is due (01:00-06:00 KST) and switched on. In a worker
        thread, paced with KIS's other calls; the page hears while it runs and when it ends."""
        await first_load_done.wait()
        while True:
            await sleep_to_next_minute(_dt.datetime.now)
            step = asyncio.ensure_future(run_and_announce(news.tick))
            tasks.add(step)
            step.add_done_callback(tasks.discard)
            while not (await asyncio.wait({step}, timeout=NEWS_PROGRESS_S))[0]:
                await announce()

    connections = {"pruned": 0, "last_pruned": 0}

    async def connections_loop() -> None:
        """At every minute's :00, close the pooled HTTPS connections the far end has
        closed (data.cache.prune_dropped_connections, docs/ui.md 8.202): left in the
        pools they stayed open files, and at launchd's limit of 256 the server could
        open no database any more (2026-12-19)."""
        from data_fetcher import prune_dropped_connections
        while True:
            # The wall clock, not the app's `clock`: a housekeeping step on no schedule of
            # the app's, and a test's scripted clock is the backup loop's alone.
            await sleep_to_next_minute(_dt.datetime.now)
            n = await asyncio.to_thread(prune_dropped_connections)
            connections["last_pruned"] = n
            connections["pruned"] += n

    async def output_logs_loop() -> None:
        """launchd's stdout / stderr files kept under their size limit (server/output_logs.py), looked at
        every minute's :00: a flood of tracebacks fills megabytes in minutes."""
        while True:
            await sleep_to_next_minute(_dt.datetime.now)
            await asyncio.to_thread(output_logs.trim)

    loops: list = [assets_loop, history_loop, weekly_loop, dart_loop, connections_loop, news_loop, output_logs_loop]   # started with start_loop, beside the minute and backup loops
    loop_restarts: dict = {}          # name -> times a loop died of an error and was started again

    async def supervised(loop) -> None:
        """Run `loop`; when it ends with an error, log it and start it again after
        LOOP_RESTART_S: a loop that died used to stop for good while /api/health still
        said ok (Fable review 2026-12-18). A loop that returns (DART off) stays ended."""
        name = loop.__name__
        while True:
            try:
                await loop()
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                # boundary: one loop's bug must not stop it for good.
                loop_restarts[name] = loop_restarts.get(name, 0) + 1
                logger.exception("Server loop %s died; starting it again in %.0f s", name, LOOP_RESTART_S)
                await asyncio.sleep(LOOP_RESTART_S)
    stops: list = [strategy.stop, dart.stop, news.stop]   # called at the shutdown, before the loops are cancelled

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not auth.enabled:
            logger.warning("NEXUS_WEB_PASSWORD is not set: nobody can log in")
        task = asyncio.create_task(supervised(minute_loop)) if start_loop else None
        backup_task = asyncio.create_task(supervised(backup_loop)) if start_loop else None
        extra = [asyncio.create_task(supervised(loop)) for loop in loops] if start_loop else []
        _app.state.loop_task = task
        _app.state.backup_task = backup_task
        try:
            yield
        finally:
            # SIGTERM (launchd's stop, `launchctl kickstart -k`) ends here through uvicorn:
            # both loops are cancelled and awaited before the process goes. The wait for
            # DNS is in a worker thread a cancel does not reach: it is told to end first.
            state.stop()
            for stop in stops:
                stop()
            running = [t for t in (task, backup_task, *extra, *tasks) if t is not None]
            for t in running:
                t.cancel()
            for t in running:
                # A task that had already ended with an error raises it here: logged, and the
                # others are still awaited and the DART wait below still runs (Fable review
                # 2026-12-18).
                try:
                    await t
                except asyncio.CancelledError:
                    pass
                except Exception:  # boundary: the shutdown goes on
                    logger.exception("A server task ended with an error")
            # A DART run is in a worker thread a cancel does not reach: it was told to stop
            # (dart.stop) and ends at its next report boundary, with what it got committed.
            if dart.is_running() and not await asyncio.to_thread(dart.wait_idle, DART_STOP_WAIT_S):
                logger.warning("DART run still going after %.0f s at shutdown; the next start resumes it",
                               DART_STOP_WAIT_S)
            if news.is_running() and not await asyncio.to_thread(news.wait_idle, NEWS_STOP_WAIT_S):
                logger.warning("News collection still going after %.0f s at shutdown; the next start resumes it",
                               NEWS_STOP_WAIT_S)

    app = FastAPI(title="Nexus Hub", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.universe = state
    app.state.assets = assets
    app.state.history = history
    app.state.weekly = weekly
    app.state.strategy = strategy
    app.state.dart = dart
    app.state.news = news
    app.state.signals = signals
    app.state.hub = hub
    app.state.run_and_announce = run_and_announce
    app.state.announce = announce
    app.state.background_tasks = tasks

    charts: dict[tuple, asyncio.Future] = {}
    markets_lock = asyncio.Lock()

    async def load_chart(key: tuple):
        """services.chart.load_stock_chart(*key); requests for the same stock, market and
        variant that arrive while one is loading wait for that one (two devices opening a
        chart asked every source twice). Nothing is kept once it has answered: the next
        request reads the prices and the held buys again."""
        from services.chart import load_stock_chart
        task = charts.get(key)
        if task is None:
            task = charts[key] = asyncio.ensure_future(asyncio.to_thread(load_stock_chart, *key))
            task.add_done_callback(lambda _done: charts.pop(key, None))
        return await asyncio.shield(task)

    def require_session(request: Request) -> None:
        if not auth.valid(request.cookies.get(COOKIE)):
            raise HTTPException(status_code=401, detail="login required")

    @app.get("/api/health")
    def health():
        snap = state.snapshot()
        from data_fetcher import open_file_count
        return JSONResponse(to_jsonable({"ok": True, "loaded": snap["loaded"], "version": snap["version"],
                                         "error": snap["error"], "retry": snap["retry"],
                                         "loop_restarts": dict(loop_restarts),
                                         # 8.202: the process's open files and the dropped
                                         # connections closed (in all, at the last minute).
                                         "open_files": open_file_count(), "connections": dict(connections),
                                         "news": news.health()}))

    @app.post("/api/login")
    def login(body: _Login, response: Response):
        ok, wait = auth.try_login(body.password)        # the lock, the compare and the count at once
        if wait > 0:
            raise HTTPException(status_code=429, detail=f"too many wrong passwords: try again in {int(wait) + 1} s")
        if not ok:
            logger.warning("Login refused: wrong password")
            time.sleep(1.0)               # a worker thread (sync route): slows a guessing run down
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
        ticker = routes_universe.check_ticker(ticker.strip())     # as the other ticker routes (gemini.md 2026-12-18 P2)
        got = await load_chart((ticker, market, variant))
        return JSONResponse({"ticker": ticker, "market": market, "error": got.error,
                             "frame": frame_columns(got.df), "side": to_jsonable(got.side),
                             "overlays": to_jsonable(got.overlays), "buys": to_jsonable(got.buys),
                             "sold": to_jsonable(got.sold)})

    @app.get("/api/company-info")
    async def company_info(request: Request, ticker: str):
        """The MA chart's 기업 정보 tab (services.company_info): a KOSPI / KOSDAQ stock's
        DART results and segments from dart.db, read-only."""
        from services.company_info import company_info as build
        require_session(request)
        ticker = routes_universe.check_ticker(ticker.strip())
        try:
            got = await asyncio.to_thread(build, ticker)
        except Exception as e:
            # boundary: a dart.db that cannot be read (locked, a newer schema) is said, not a 500 trace.
            logger.exception("Company info failed for %s", ticker)
            raise HTTPException(status_code=503, detail=f"dart.db: {type(e).__name__}: {e}") from None
        return JSONResponse(to_jsonable(got))

    @app.get("/api/highlights")
    def highlights(request: Request):
        from services.highlights import load_highlights
        require_session(request)
        return load_highlights()

    @app.post("/api/highlights/cycle")
    async def cycle_highlight(request: Request, body: _Ticker):
        from services.highlights import cycle_highlight as cycle
        require_session(request)
        ticker = routes_universe.check_ticker(body.ticker.strip())
        try:
            state_now = await asyncio.to_thread(cycle, ticker)
        except (OSError, ValueError) as e:
            logger.warning("Universe status of %s not saved: %s", ticker, e)
            raise HTTPException(status_code=500, detail="custom_settings.json could not be saved") from e
        await hub.broadcast({"type": "highlights"})
        return {"ticker": ticker, "status": state_now}

    @app.post("/api/universe/markets")
    async def universe_markets(request: Request, body: _Markets):
        from services.highlights import clean_markets, save_markets
        require_session(request)
        if not clean_markets(body.markets):
            raise HTTPException(status_code=400, detail="at least one known market")
        # The file and the state in one order: two requests at once used to finish their
        # save and their set_markets in different orders (code review/gemini.md 2026-12-17 P1).
        async with markets_lock:
            try:
                markets = await asyncio.to_thread(save_markets, body.markets)
            except (OSError, ValueError) as e:
                logger.warning("Universe markets not saved: %s", e)
                raise HTTPException(status_code=500, detail="custom_settings.json could not be saved") from e
            state.set_markets(markets)
        await announce()
        background(state.apply_markets)
        return {"markets": list(markets)}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        ends = auth.expiry(socket.cookies.get(COOKIE))
        if ends is None:
            # After the accept: a close before it is an HTTP 403 to the handshake, and
            # the browser sees code 1006, not this one (code review 2026-12-17).
            await socket.close(code=4401)
            return
        hub.add(socket)
        try:
            async with hub.lock(socket):         # a broadcast meanwhile waits for these
                for notice in await asyncio.to_thread(collect_notices):
                    await socket.send_json(notice)
            while True:
                # The browser sends nothing; this waits for its close -- or for the session's
                # end: an open socket used to keep getting notices after the cookie expired
                # (code review/codex.md 2026-12-18 P0). 4401: the page asks to log in again.
                left = ends - auth.now()
                if left <= 0:
                    hub.discard(socket)
                    with contextlib.suppress(Exception):    # kept broad: the socket is given up
                        await socket.close(code=4401)
                    return
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(socket.receive_text(), timeout=min(left, 3600.0))
        except WebSocketDisconnect:
            pass
        finally:
            hub.discard(socket)

    deps = Deps(require_session=require_session, announce=announce, run_and_announce=run_and_announce,
                background=background, universe=state, assets=assets, history=history,
                strategy=strategy, weekly=weekly)
    routes_assets.register(app, deps)
    routes_history.register(app, deps)
    routes_news.register(app, deps, news)
    routes_opinions.register(app, deps)
    routes_strategy.register(app, deps)
    routes_universe.register(app, deps, signals, hub.broadcast)

    if static_dir and os.path.isdir(static_dir):
        app.mount("/", _web_files(static_dir), name="web")

    return app
