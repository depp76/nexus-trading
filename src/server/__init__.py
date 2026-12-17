"""server — the web server that replaces the desktop window (roadmap 4-1, B: FastAPI
backend + TypeScript frontend, started 2026-12-17).

Runs headless on the Mac mini (launchd), reached over Tailscale only. It keeps one
copy of the data (the Universe rows), refreshes it every minute whether or not a
browser is connected, and pushes a notice to every open browser over a WebSocket.
The work itself is services/ (shared with the desktop threads until the desktop app
is removed). Run: ``python -m server`` from src/ (see server/__main__.py).

- jsonable.py  plain JSON for rows and polars frames (NaN -> null, dates -> ISO)
- auth.py      the one password (NEXUS_WEB_PASSWORD) and a signed session cookie
- state.py     UniverseState: the rows, the full load and the minute tick
- app.py       create_app(): the routes, the WebSocket and the minute loop
"""
