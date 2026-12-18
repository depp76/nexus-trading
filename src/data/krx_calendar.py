"""data/krx_calendar.py — KRX open days from the KIS holiday API, cached on disk.

A day that was already over when it was fetched never changes, so it is served from
``cache/krx_calendar.json`` forever. Today and later days can still change (a temporary holiday
is declared at short notice), so they are refreshed at most once per calendar day, which also
keeps to the once-a-day use KIS asks for on this TR. If that refresh fails the cached answer is
served with a warning. A day nobody has an answer for raises: guessing "weekday = open" here
would quietly schedule a weekly check on a holiday.
"""
import logging
import threading
import time
from datetime import date, datetime, timedelta

from data.collectors.kis import KIS_ERRORS, _KST, fetch_kis_holiday_page, is_krx_market_open
from paths import KRX_CALENDAR_CACHE_FILE
from data.cache import load_json_cache, save_json_cache

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_PAGE_PAUSE_SEC = 0.3
# is_krx_open_day's answers for this process: {day: (open | None, time.monotonic())}.
# A day without an answer (None) is asked again after _OPEN_DAY_RETRY_SEC.
_OPEN_DAY_MEMO: dict = {}
_OPEN_DAY_RETRY_SEC = 600.0
# Past this many days an insert keeps the newest _OPEN_DAY_KEEP (a 24/7 server asks
# a new day every day; code review 2026-12-18).
_OPEN_DAY_PRUNE_AT = 64
_OPEN_DAY_KEEP = 16


def _today() -> date:
    return datetime.now(_KST).date()


def parse_holiday_rows(items: list[dict]) -> dict[date, bool]:
    """KIS chk-holiday rows -> {day: is_open}. Rows without a readable date or an explicit Y/N
    open flag are dropped, so a malformed row can never read as a closed (or open) day."""
    out: dict[date, bool] = {}
    for item in items or []:
        flag = str(item.get("opnd_yn", "")).strip().upper()
        if flag not in ("Y", "N"):
            continue
        try:
            out[datetime.strptime(str(item["bass_dt"]).strip(), "%Y%m%d").date()] = flag == "Y"
        except (KeyError, ValueError):
            continue
    return out


def _load_cache() -> tuple[dict[date, bool], date | None]:
    def parse(raw: dict) -> tuple[dict[date, bool], date]:
        days = {date.fromisoformat(k): bool(v) for k, v in raw["days"].items()}
        return days, date.fromisoformat(raw["fetched_on"])
    # Unreadable: rebuilt from the API (a warning -- it costs every page again).
    return load_json_cache(KRX_CALENDAR_CACHE_FILE, parse, default=lambda: ({}, None),
                           log=logger, what="KRX calendar", level=logging.WARNING)


def _save_cache(days: dict[date, bool], fetched_on: date) -> None:
    payload = {"fetched_on": fetched_on.isoformat(), "days": {d.isoformat(): days[d] for d in sorted(days)}}
    save_json_cache(KRX_CALENDAR_CACHE_FILE, payload, log=logger, what="KRX calendar")


def _fetch_range(start: date, end: date) -> dict[date, bool]:
    """Every page covering start..end. A page that does not advance ends the walk, and the
    caller's coverage check turns any day still missing into an error."""
    out: dict[date, bool] = {}
    cursor = start
    while cursor <= end:
        page = parse_holiday_rows(fetch_kis_holiday_page(cursor.strftime("%Y%m%d")))
        if not page or max(page) < cursor:
            break
        out.update(page)
        cursor = max(page) + timedelta(days=1)
        if cursor <= end:
            time.sleep(_PAGE_PAUSE_SEC)
    return out


def get_krx_sessions(start: date, end: date) -> list[date]:
    """Ascending KRX open days in start..end. See the module docstring for the cache rules.
    Raises RuntimeError when a day in the range has no answer from KIS or from the cache."""
    if end < start:
        return []
    all_days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    with _LOCK:
        today = _today()
        days, fetched_on = _load_cache()
        refresh_live = fetched_on != today
        needed = [d for d in all_days if d not in days or (d >= today and refresh_live)]
        if needed:
            try:
                fresh = _fetch_range(needed[0], needed[-1])
            except KIS_ERRORS as e:
                fresh = {}
                missing = [d for d in all_days if d not in days]
                if missing:
                    raise RuntimeError(f"KRX calendar unavailable for {missing[0]}..{missing[-1]}: {e}") from e
                logger.warning("KRX calendar refresh failed, serving cached days: %s", e)
            if fresh:
                days.update(fresh)
                # Claim today's refresh only if it reached every live day asked for; a partial
                # walk must not suppress the retry for the days it did not reach, and neither
                # may a walk over past days only (all([]) is True; review_agy.md M3).
                live_needed = [d for d in needed if d >= today]
                live_done = bool(live_needed) and all(d in fresh for d in live_needed)
                _save_cache(days, today if live_done else (fetched_on or today - timedelta(days=1)))
        missing = [d for d in all_days if d not in days]
        if missing:
            raise RuntimeError(f"KIS holiday API returned no answer for {missing[0]}..{missing[-1]}")
        return [d for d in all_days if days[d]]


def is_krx_open_day(day: date | None = None) -> bool | None:
    """Whether `day` (today) is a KRX trading day, None when neither KIS nor the
    cache has an answer. Unlike get_krx_sessions it never raises, and it is
    cheap to call on every price refresh: the answer is kept for the process,
    so KIS is asked at most once a day (get_krx_sessions' own rule) and a
    failure is retried only every ten minutes. Call it off the server's event
    loop: the first call of a day can be a network request."""
    day = day or _today()
    known = _OPEN_DAY_MEMO.get(day)
    if known is not None and (known[0] is not None or time.monotonic() - known[1] < _OPEN_DAY_RETRY_SEC):
        return known[0]
    try:
        answer = bool(get_krx_sessions(day, day))
    except KIS_ERRORS as e:          # RuntimeError (no answer) included
        logger.debug("KRX calendar has no answer for %s: %s", day, e)
        answer = None
    if len(_OPEN_DAY_MEMO) >= _OPEN_DAY_PRUNE_AT:
        for old in sorted(list(_OPEN_DAY_MEMO))[:-_OPEN_DAY_KEEP]:
            _OPEN_DAY_MEMO.pop(old, None)
    _OPEN_DAY_MEMO[day] = (answer, time.monotonic())
    return answer


def is_krx_session_open() -> bool:
    """kis.is_krx_market_open() (a weekday, 09:00-15:30 KST) on a day the KRX
    calendar does not call a holiday. Without an answer from the calendar the
    weekday rule stands -- the behaviour before 2026-12-07. Trading History's
    realtime prices use it to choose between the KRX and the NXT quote
    (docs/ui.md 8.97; code review/codex.md 2026-12-07 P1 3)."""
    if not is_krx_market_open():
        return False                 # no calendar lookup outside the hours
    return is_krx_open_day() is not False
