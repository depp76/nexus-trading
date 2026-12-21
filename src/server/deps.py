"""server/deps.py — what the route modules (routes_*.py) get from create_app()."""
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import Request


@dataclass
class Deps:
    require_session: Callable[[Request], None]     # raises 401 without a valid session cookie
    announce: Callable[[], Awaitable[None]]        # tell the browsers what changed (every state's notice)
    run_and_announce: Callable[[Callable], Awaitable[None]]   # a state step in a worker thread, then announce
    background: Callable[[Callable], None]         # the same, not awaited: the request answers first
    universe: Any
    assets: Any
    history: Any = None
    strategy: Any = None
    weekly: Any = None         # Trading History's 주간 수익률 (server/weekly_state.py)
