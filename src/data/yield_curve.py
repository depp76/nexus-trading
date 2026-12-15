"""data/yield_curve.py -- the US Treasury par yield curve for the Dashboard
(docs/ui.md 8.171).

Source: the Treasury's "Daily Treasury Par Yield Curve Rates" CSV, one file a
year (``daily-treasury-rates.csv/<year>/all``), newest day first, no key. It is
the series FRED's DGS* copy, a session sooner and in one request (~20 KB, about
1 s against FRED's 8-11 s for the same columns on 2026-12-15).

``get_yield_curve`` returns the latest curve with the curves a month and a year
before it (the last day on or before that date, as the Universe's calendar
periods, 8.170). The current year is asked again every _REFRESH_S (the day's
curve is published in the US afternoon); a past year never changes, so it is
read once and kept in paths.US_YIELD_CURVE_CACHE_FILE, with the current year
too, which is served when the request fails.

Sits at the collectors' level (imports only ``data.cache`` and ``paths``);
``data.market_pulse.attach_market_pulse`` writes the result onto the US 10Y
index row, where the Dashboard reads it.
"""
from __future__ import annotations

import calendar
import datetime as _dt
import logging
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

_LOCK = threading.Lock()
# year -> {"days": {YYYY-MM-DD: [yield or None per TENORS]}, "at": monotonic s of the ask}
_YEARS: dict[int, dict] = {}
_STATE: dict[str, float] = {}       # {"retry_at": monotonic s}


def parse_csv(text: str) -> dict[str, list]:
    """The Treasury CSV ('Date,"1 Mo",...' then "12/14/2026,4.29,...") ->
    {YYYY-MM-DD: [yield in % or None per TENORS]}. A column the file lacks
    (the 1.5-month bill began in 2025) or an empty cell is None; a row without
    any of TENORS is left out."""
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
                values.append(float(cells[i]) if i is not None and i < len(cells) else None)
            except ValueError:
                values.append(None)
        if any(v is not None for v in values):
            out[day] = values
    return out


def _months_before(day: _dt.date, months: int) -> _dt.date:
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    return _dt.date(y, m + 1, min(day.day, calendar.monthrange(y, m + 1)[1]))


def _on_or_before(days: dict, day: _dt.date):
    """(date, curve) of the last day in `days` on or before `day`, or None."""
    key = day.isoformat()
    past = [d for d in days if d <= key]
    if not past:
        return None
    d = max(past)
    return {"date": d, "curve": days[d]}


def build(days: dict) -> dict | None:
    """The Dashboard's curves from {YYYY-MM-DD: curve}: the latest day and the
    days a month and a year before it (None where the data does not reach)."""
    if not days:
        return None
    latest = max(days)
    last = _dt.date.fromisoformat(latest)
    return {"tenors": list(LABELS), "date": latest, "curve": days[latest],
            "month_ago": _on_or_before(days, _months_before(last, 1)),
            "year_ago": _on_or_before(days, _months_before(last, 12))}


def _load_disk() -> dict[int, dict]:
    def parse(raw):
        return {int(y): {str(d): [None if v is None else float(v) for v in c] for d, c in days.items()}
                for y, days in raw["years"].items()}
    return load_json_cache(paths.US_YIELD_CURVE_CACHE_FILE, parse, log=logger, what="US yield curve")


def _ask(year: int) -> dict[str, list]:
    r = _SESSION.get(_URL.format(year=year), timeout=_TIMEOUT)
    r.raise_for_status()
    return parse_csv(r.text)


def get_yield_curve(today: _dt.date | None = None, now: float | None = None) -> dict | None:
    """build() over this year and last year. The current year is asked when it
    is older than _REFRESH_S (from the disk cache at the first call, which is
    always asked); last year once, then from the disk. A failure keeps what
    there is and is asked again after _RETRY_S; None when there is nothing."""
    today = today or _dt.date.today()
    now = time.monotonic() if now is None else now
    years = (today.year - 1, today.year)
    with _LOCK:
        if not _YEARS:
            for y, days in _load_disk().items():
                # From the disk: a past year is final, the current one is asked again.
                _YEARS[y] = {"days": days, "at": None if y >= today.year else now}
        due = [y for y in years
               if _YEARS.get(y, {}).get("at") is None
               or (y == today.year and now - _YEARS[y]["at"] >= _REFRESH_S)]
        if due and now < _STATE.get("retry_at", 0.0):
            due = []
        if due:
            _STATE["retry_at"] = now + _RETRY_S
    asked = {}
    for y in due:
        try:
            days = _ask(y)
        except PAYLOAD_ERRORS as e:
            logger.info("[yield_curve] Treasury %d failed: %s", y, e)
            continue
        if days or y < today.year:
            asked[y] = days
        elif today.month == 1:
            asked[y] = days           # no business day of the new year yet
    with _LOCK:
        for y, days in asked.items():
            _YEARS[y] = {"days": days, "at": now}
        if asked:
            _STATE.pop("retry_at", None)
            save_json_cache(paths.US_YIELD_CURVE_CACHE_FILE,
                            {"years": {str(y): v["days"] for y, v in _YEARS.items() if y in years}},
                            log=logger, what="US yield curve")
        merged = {}
        for y in years:
            merged.update(_YEARS.get(y, {}).get("days") or {})
    return build(merged)


def reset() -> None:
    """Forget the years read (tests)."""
    with _LOCK:
        _YEARS.clear()
        _STATE.clear()
