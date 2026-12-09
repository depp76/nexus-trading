"""data/dividend_schedule.py — KIS 예탁원 dividend schedules, cached on disk.

The 입출금 장부 shows each dividend's shares and dividend per share (docs/ui.md 8.50);
the ledger has only the pay day and the amount, so the per-share figure comes from
the market's schedule (``collectors.kis.fetch_ksd_dividends``). A past dividend never
changes, so a stock's rows are kept in ``cache/ksd_dividends.json`` and fetched again
only when a pay day is asked for that the cache does not have, at most once a day per
stock (the KIS endpoint answers 500 now and then; a failure serves what is cached).
"""
import datetime as _dt
import logging
import threading

import paths
from data.collectors.kis import KIS_ERRORS, fetch_ksd_dividends, kis_error_text
from data.cache import load_json_cache, save_json_cache

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
MATCH_DAYS = 5          # a schedule row whose pay day is this close is the ledger's dividend
_LOOKBACK_DAYS = 400    # record dates this far before the oldest pay day asked for


def _load() -> dict:
    return load_json_cache(paths.KSD_DIVIDEND_CACHE_FILE, lambda raw: raw if isinstance(raw, dict) else {},
                           log=logger, what="dividend schedule")


def _save(data: dict) -> None:
    save_json_cache(paths.KSD_DIVIDEND_CACHE_FILE, data, log=logger, what="dividend schedule", ensure_ascii=False)


def _covers(rows: list[dict], pay_date: str) -> bool:
    day = _dt.date.fromisoformat(pay_date)
    for r in rows:
        try:
            if abs((_dt.date.fromisoformat(r["pay_date"]) - day).days) <= MATCH_DAYS:
                return True
        except (KeyError, TypeError, ValueError):
            continue
    return False


def get_dividend_schedule(code: str, pay_dates: list[str], today: str | None = None) -> list[dict]:
    """The schedule rows of `code` (fetch_ksd_dividends' shape) covering `pay_dates`
    as far as KIS knows them. Raises a KIS_ERRORS member only when nothing is cached
    and the fetch fails."""
    today = today or _dt.date.today().isoformat()
    with _LOCK:
        data = _load()
        entry = data.get(code) or {}
        rows = list(entry.get("rows") or [])
        missing = [d for d in pay_dates if not _covers(rows, d)]
        if not missing:
            return rows
        start = (_dt.date.fromisoformat(min(pay_dates)) - _dt.timedelta(days=_LOOKBACK_DAYS)).isoformat()
        # Once a day per stock -- but only for a window the stored coverage already
        # reaches: an older pay day asked for after today's fetch needs its own
        # (mirrors get_dividend_schedule_since).
        if entry.get("fetched") == today and entry.get("since", "9999") <= start:
            return rows
        try:
            fresh = fetch_ksd_dividends(code, start, today)
        except KIS_ERRORS as e:
            if "fetched" in entry:          # [] cached is an answer too
                logger.warning("dividend schedule fetch failed for %s, serving the cache: %s", code, kis_error_text(e))
                return rows
            raise
        rows = _merge(rows, fresh)
        data[code] = {"fetched": today, "since": min(start, entry.get("since") or start), "rows": rows}
        _save(data)
        return rows


def _merge(rows: list[dict], fresh: list[dict]) -> list[dict]:
    """`rows` with `fresh` over them, one row per (record date, kind, pay date);
    a row without a pay date gives way to one of the same record date and kind
    that has it -- KIS fills the pay date in later, and the two were kept side
    by side (code review/gemini.md 2026-12-08 P1)."""
    merged = {(r.get("record_date"), r.get("kind"), r.get("pay_date")): r for r in rows + fresh}
    dated = {(rd, kind) for rd, kind, pay in merged if pay}
    merged = {key: r for key, r in merged.items() if key[2] or (key[0], key[1]) not in dated}
    return sorted(merged.values(), key=lambda r: (r.get("record_date") or "", r.get("pay_date") or ""))


def get_dividend_schedule_since(code: str, since: str, today: str | None = None) -> list[dict]:
    """The schedule rows of `code` whose record date is `since` or later, for
    Total Asset's cash check (docs/ui.md 8.103): fetched from KIS at most once a
    day per stock and kept in the same cache -- the check runs every 30
    minutes and used to ask KIS for every held stock each time. Rows already
    fetched today are served as they are; a failed fetch serves the cache, and
    raises a KIS_ERRORS member only when nothing is cached."""
    today = today or _dt.date.today().isoformat()
    with _LOCK:
        data = _load()
        entry = data.get(code) or {}
        rows = list(entry.get("rows") or [])
        if entry.get("fetched") != today or entry.get("since", "9999") > since:
            try:
                fresh = fetch_ksd_dividends(code, since, today)
            except KIS_ERRORS as e:
                # A stock fetched before with no dividend has rows == [] cached: that
                # is an answer, not a miss (code review/gemini.md 2026-12-08 P1).
                if "fetched" not in entry:
                    raise
                logger.warning("dividend schedule fetch failed for %s, serving the cache: %s", code, kis_error_text(e))
            else:
                rows = _merge(rows, fresh)
                data[code] = {"fetched": today, "since": min(since, entry.get("since") or since), "rows": rows}
                _save(data)
        return [r for r in rows if (r.get("record_date") or "") >= since]
