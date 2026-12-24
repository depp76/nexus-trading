"""data/opinions.py — the brokers' opinions and target prices of one KR stock (docs/ui.md 8.238).

KIS's 종목투자의견, a year back, asked when the MA chart's 리포트 tab opens and kept in memory only: nothing is
written to a file or a database (user decision 2026-12-24; KIS's answer on keeping data was about news titles).
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import NamedTuple

from data.cache import KeyedLocks, now_kst
from data.collectors import kis

logger = logging.getLogger(__name__)

LOOKBACK_DAYS = 365
KEEP_S = 3600                # a new opinion shows within the hour
MAX_STOCKS = 200


class Opinions(NamedTuple):
    rows: list               # collectors.kis.fetch_kis_opinions, newest first
    at: datetime             # when KIS was asked (KST)


_CACHE: OrderedDict = OrderedDict()      # code -> (time.monotonic(), Opinions)
_CACHE_LOCK = threading.Lock()
_FETCH_LOCKS = KeyedLocks()


def _cached(code: str) -> tuple | None:
    with _CACHE_LOCK:
        return _CACHE.get(code)


def get_broker_opinions(code: str) -> Opinions:
    """The opinions of `code` in the last LOOKBACK_DAYS. An older answer stands in when KIS fails;
    raises KIS_ERRORS when there is none."""
    with _FETCH_LOCKS.hold(code):
        kept = _cached(code)
        if kept and time.monotonic() - kept[0] < KEEP_S:
            return kept[1]
        now = now_kst()
        start = now - timedelta(days=LOOKBACK_DAYS)
        try:
            rows = kis.fetch_kis_opinions(code, start.strftime("%Y%m%d"), now.strftime("%Y%m%d"))
        except kis.KIS_ERRORS as e:
            if not kept:
                raise
            logger.warning("Opinions of %s: KIS failed (%s); showing those of %s", code, kis.kis_error_text(e), kept[1].at)
            return kept[1]
        got = Opinions(rows, now)
        with _CACHE_LOCK:
            _CACHE[code] = (time.monotonic(), got)
            _CACHE.move_to_end(code)
            while len(_CACHE) > MAX_STOCKS:
                _CACHE.popitem(last=False)
        return got
