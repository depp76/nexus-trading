"""data/yield_curve.py -- the US Treasury par yield curve for the Dashboard
(docs/ui.md 8.171).

Source: the Treasury's "Daily Treasury Par Yield Curve Rates" CSV, one file a
year (``daily-treasury-rates.csv/<year>/all``), newest day first, no key. It is
the series FRED's DGS* copy, a session sooner and in one request (~20 KB, about
1 s against FRED's 8-11 s for the same columns on 2026-12-15).

``get_yield_curve`` returns the latest curve with the curves 1, 3, 6 and 12
months before it (the last day on or before that date, as the Universe's calendar
periods, 8.170). The current year is asked again every _REFRESH_S (the day's
curve is published in the US afternoon); a past year, once read after it
ended, never changes. Both are kept in paths.US_YIELD_CURVE_CACHE_FILE, which
is served when the request fails. Each year keeps its own schedule and retry
time, and a reply only adds days (code review/codex.md 2026-12-15). A year is
complete -- final when past, on the refresh schedule when current -- only with no
run of more than _GAP_DAYS without a day from its start to its end (today for the
current year) and no maturity missing from the reply; else it is asked again
after _RETRY_S. A comparison is drawn only from a day within _GAP_DAYS of its
target, and the years read reach back from the latest day, not from today
(second codex pass, docs/ui.md 8.175).

Sits at the collectors' level (imports only ``data.cache`` and ``paths``);
``data.market_pulse.attach_market_pulse`` writes the result onto the US 10Y
index row, where the Dashboard reads it.
"""
from __future__ import annotations

import calendar
import datetime as _dt
import logging
import math
import threading
import time

import requests

import paths
from data.cache import PAYLOAD_ERRORS, SharedTlsAdapter, load_json_cache, save_json_cache

logger = logging.getLogger(__name__)

# (CSV column, short label) of the maturities drawn, shortest first. The
# 1.5-, 2- and 4-month bills are left out: three points crowded into the
# first tenth of the curve.
TENORS = (("1 Mo", "1M"), ("3 Mo", "3M"), ("6 Mo", "6M"), ("1 Yr", "1Y"), ("2 Yr", "2Y"), ("3 Yr", "3Y"),
          ("5 Yr", "5Y"), ("7 Yr", "7Y"), ("10 Yr", "10Y"), ("20 Yr", "20Y"), ("30 Yr", "30Y"))
LABELS = tuple(label for _col, label in TENORS)

_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
        "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}"
        "&page&_format=csv")
_SESSION = requests.Session()
_SESSION.mount("https://", SharedTlsAdapter(pool_maxsize=2))
_TIMEOUT = (5, 20)
_REFRESH_S = 3 * 3600      # the current year again after this long
_RETRY_S = 1800            # a failed ask again after 30 minutes
# The longest run of calendar days without a curve that is still a market
# holiday (a long weekend round Christmas is 4); longer is missing data.
_GAP_DAYS = 10

_LOCK = threading.Lock()
# year -> {"days": {YYYY-MM-DD: [yield or None per TENORS]}, "at": monotonic s of the
# last good reply (None: not this process), "final": read after the year ended,
# "retry_at": monotonic s before which a failed year is not asked again}
_YEARS: dict[int, dict] = {}


def parse_csv(text: str) -> dict[str, list]:
    """The Treasury CSV ('Date,"1 Mo",...' then "12/14/2026,4.29,...") ->
    {YYYY-MM-DD: [yield in % or None per TENORS]}. A column the file lacks
    (the 1.5-month bill began in 2025), an empty cell or a value that is not a
    finite number is None; a row without any of TENORS is left out."""
    lines = (text or "").splitlines()
    if not lines:
        return {}
    head = [h.strip().strip('"') for h in lines[0].split(",")]
    at = [head.index(col) if col in head else None for col, _label in TENORS]
    out = {}
    for line in lines[1:]:
        cells = line.split(",")
        try:
            day = _dt.datetime.strptime(cells[0].strip().strip('"'), "%m/%d/%Y").date().isoformat()
        except ValueError:
            continue
        values = []
        for i in at:
            try:
                v = float(cells[i]) if i is not None and i < len(cells) else None
            except ValueError:
                v = None
            # "nan" / "inf" read as floats: no yield (code review/codex.md 2026-12-15 P1 4).
            values.append(v if v is not None and math.isfinite(v) else None)
        if any(v is not None for v in values):
            out[day] = values
    return out


def _months_before(day: _dt.date, months: int) -> _dt.date:
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    return _dt.date(y, m + 1, min(day.day, calendar.monthrange(y, m + 1)[1]))


def _on_or_before(days: dict, day: _dt.date):
    """(date, curve) of the last day in `days` on or before `day`, or None --
    also when that day is more than _GAP_DAYS before `day`: a hole in the data,
    not a holiday, so the comparison is left out rather than drawn from another
    period (code review/codex.md, second pass P1 1)."""
    key = day.isoformat()
    past = [d for d in days if d <= key]
    if not past:
        return None
    d = max(past)
    if (day - _dt.date.fromisoformat(d)).days > _GAP_DAYS:
        return None
    return {"date": d, "curve": days[d]}


def build(days: dict) -> dict | None:
    """The Dashboard's curves from {YYYY-MM-DD: curve}: the latest day and the
    days 1, 3, 6 and 12 months before it (None where the data does not reach;
    3 and 6 months since docs/ui.md 8.173)."""
    if not days:
        return None
    latest = max(days)
    last = _dt.date.fromisoformat(latest)
    return {"tenors": list(LABELS), "date": latest, "curve": days[latest],
            "month_ago": _on_or_before(days, _months_before(last, 1)),
            "months3_ago": _on_or_before(days, _months_before(last, 3)),
            "months6_ago": _on_or_before(days, _months_before(last, 6)),
            "year_ago": _on_or_before(days, _months_before(last, 12))}


def _valid_year(year: int, days) -> dict[str, list] | None:
    """`days` of `year` from the disk as {YYYY-MM-DD: curve}, or None when any
    key is not an ISO date of that year or any curve is not len(TENORS) finite
    numbers / None (code review/codex.md 2026-12-15 P1 6): such a year is asked
    again rather than failing build() on every call."""
    if not isinstance(days, dict):
        return None
    out = {}
    for day, curve in days.items():
        try:
            if _dt.date.fromisoformat(day).year != year or day != _dt.date.fromisoformat(day).isoformat():
                return None
        except (TypeError, ValueError):
            return None
        if not isinstance(curve, list) or len(curve) != len(TENORS):
            return None
        values = []
        for v in curve:
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)):
                return None
            values.append(None if v is None else float(v))
        out[day] = values
    return out


def _load_disk() -> dict[int, dict]:
    """{year: {"days", "final"}} from the disk cache; a damaged year is left out
    (asked again), the others kept. A file of the first format (no "final",
    2026-12-15 only) has no year final: each is asked once more."""
    def parse(raw):
        final = {int(y) for y in raw.get("final") or []}
        out = {}
        for y, days in raw["years"].items():
            year = int(y)
            valid = _valid_year(year, days)
            if valid is None:
                logger.info("[yield_curve] disk cache year %s damaged: asked again", y)
                continue
            out[year] = {"days": valid, "final": year in final}
        return out
    return load_json_cache(paths.US_YIELD_CURVE_CACHE_FILE, parse, log=logger, what="US yield curve")


def _complete(year: int, days: dict, today: _dt.date) -> bool:
    """Whether `days` cover `year` from 1 January to its end (31 December, or
    today for the current year) with no run longer than _GAP_DAYS without a
    day (second codex pass P1 1 / 3: a year of one row is not final)."""
    end = _dt.date(year, 12, 31) if year < today.year else today
    marks = [_dt.date(year, 1, 1) - _dt.timedelta(days=1)]
    marks += sorted(_dt.date.fromisoformat(d) for d in days)
    marks.append(end + _dt.timedelta(days=1))
    if len(marks) == 2:
        return False
    return all((b - a).days <= _GAP_DAYS for a, b in zip(marks, marks[1:]))


def _year_closed(year: int, days: dict, today: _dt.date) -> bool:
    """Whether a past year can be final: its last weekday's curve is held, or
    the new year is a week old (a day still missing then is not coming). The
    31 December curve is out in the US afternoon, 1 January morning in Korea:
    a year read on New Year's morning ending the 30th was made final for good
    (code review fable 2026-12-15 dashboard 1)."""
    last = _dt.date(year, 12, 31)
    while last.weekday() >= 5:
        last -= _dt.timedelta(days=1)
    return (bool(days) and max(days) >= last.isoformat()) or today >= _dt.date(year + 1, 1, 8)


def _merge(old: dict, new: dict) -> tuple[dict, bool]:
    """`new` merged into `old` maturity by maturity -- a value the reply lacks
    keeps the one there (second codex pass P1 2) -- and whether the reply was
    partial: a maturity it lacks that `old` has that day, or a maturity missing
    from every row of the reply (a column cut off)."""
    out = dict(old)
    partial = any(all(c[i] is None for c in new.values()) for i in range(len(TENORS))) if new else False
    for d, curve in new.items():
        prev = old.get(d)
        if prev is None:
            out[d] = curve
            continue
        if any(v is None and p is not None for v, p in zip(curve, prev)):
            partial = True
        out[d] = [p if v is None else v for v, p in zip(curve, prev)]
    return out, partial


def _years_needed(today: _dt.date, latest: str | None) -> list[int]:
    """The years a year-ago comparison may read: from the year of (the latest
    day, or today, less 12 months and _GAP_DAYS) to this year, last year at
    least -- in early January, while the latest day is still last December's,
    that is the year before last (second codex pass P1 4)."""
    start = _dt.date.fromisoformat(latest) if latest else today
    first = (_months_before(start, 12) - _dt.timedelta(days=_GAP_DAYS)).year
    return list(range(min(first, today.year - 1), today.year + 1))


def _ask(year: int) -> dict[str, list]:
    r = _SESSION.get(_URL.format(year=year), timeout=_TIMEOUT)
    r.raise_for_status()
    return parse_csv(r.text)


def _due(year: int, state: dict, today: _dt.date, now: float) -> bool:
    """Whether `year` is asked now: never before its own retry time; a past
    year until it has been read after it ended (final); the current year when
    never read in this process or older than _REFRESH_S."""
    if now < state.get("retry_at", 0.0):
        return False
    if year < today.year:
        return not state.get("final")
    at = state.get("at")
    return at is None or now - at >= _REFRESH_S


def get_yield_curve(today: _dt.date | None = None, now: float | None = None) -> dict | None:
    """build() over the years _years_needed names; None when there is nothing.

    Each year has its own state (code review/codex.md 2026-12-15): the days
    read, when they were read, whether they are final and when a failed ask
    may be tried again. A past year is final only once read complete after its
    end (_complete; a final year from the disk is checked again). A reply is
    merged into the days already there, day by day and maturity by maturity
    (_merge), never replacing them: a reply without a day of that year counts
    as a failure, and a partial reply or a year still incomplete after it is
    asked again after _RETRY_S, as a request error is; each year keeps its own
    schedule. The years asked are today's (_years_needed); when the latest day
    read calls for an older one (the new year before its first curve), it is
    asked in a second round."""
    today = today or _dt.date.today()
    now = time.monotonic() if now is None else now
    with _LOCK:
        if not _YEARS:
            for y, state in _load_disk().items():
                final = (state["final"] and _complete(y, state["days"], today)
                         and _year_closed(y, state["days"], today))
                _YEARS[y] = {"days": state["days"], "final": final, "at": None}
    asked_any = False
    for _round in range(2):
        with _LOCK:
            # Today's years first; then those the latest day read calls for (a
            # cache's stale latest day would ask for years not needed).
            years = _years_needed(today, None if _round == 0 else _latest(today))
            due = [y for y in years if _due(y, _YEARS.get(y, {}), today, now)]
            for y in due:
                # Claimed before asking, so a call meanwhile does not ask again.
                _YEARS.setdefault(y, {"days": {}, "final": False, "at": None})["retry_at"] = now + _RETRY_S
        if not due:
            break
        asked = {}
        for y in due:
            try:
                days = _ask(y)
            except PAYLOAD_ERRORS as e:
                logger.info("[yield_curve] Treasury %d failed: %s", y, e)
                continue
            days = {d: c for d, c in days.items() if d.startswith(f"{y}-")}
            if days:
                asked[y] = days
            else:
                logger.info("[yield_curve] Treasury %d: no day in the reply", y)
        with _LOCK:
            for y, days in asked.items():
                state = _YEARS[y]
                state["days"], partial = _merge(state.get("days") or {}, days)
                if partial or not _complete(y, state["days"], today):
                    # Kept, but asked again after _RETRY_S (retry_at stays).
                    logger.info("[yield_curve] Treasury %d: %s, asked again later", y,
                                "partial reply" if partial else "days missing")
                    state["final"] = False
                    continue
                state["at"] = now
                state["final"] = y < today.year and _year_closed(y, state["days"], today)
                state.pop("retry_at", None)
            asked_any = asked_any or bool(asked)
    with _LOCK:
        keep = [y for y in sorted(_YEARS) if today.year - 2 <= y <= today.year and _YEARS[y].get("days")]
        if asked_any:
            save_json_cache(paths.US_YIELD_CURVE_CACHE_FILE,
                            {"years": {str(y): _YEARS[y]["days"] for y in keep},
                             "final": [y for y in keep if _YEARS[y].get("final")]},
                            log=logger, what="US yield curve")
        merged = {}
        first = min(_years_needed(today, None)[0], _years_needed(today, _latest(today))[0])
        for y in range(first, today.year + 1):
            merged.update(_YEARS.get(y, {}).get("days") or {})
    return build(merged)


def _latest(today: _dt.date) -> str | None:
    """The latest day held for this year or before (under _LOCK)."""
    days = [max(st["days"]) for y, st in _YEARS.items() if y <= today.year and st.get("days")]
    return max(days) if days else None


def reset() -> None:
    """Forget the years read (tests)."""
    with _LOCK:
        _YEARS.clear()
