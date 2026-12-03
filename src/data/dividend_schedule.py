"""data/dividend_schedule.py — KIS 예탁원 dividend schedules, cached on disk.

The 입출금 장부 shows each dividend's shares and dividend per share (docs/ui.md 8.50);
the ledger has only the pay day and the amount, so the per-share figure comes from
the market's schedule (``collectors.kis.fetch_ksd_dividends``). A past dividend never
changes, so a stock's rows are kept in ``cache/ksd_dividends.json`` and fetched again
only when a pay day is asked for that the cache does not have, at most once a day per
stock (the KIS endpoint answers 500 now and then; a failure serves what is cached).
"""
import datetime as _dt
import json
import logging
import os
import threading

import paths
from data.collectors.kis import KIS_ERRORS, fetch_ksd_dividends, kis_error_text

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
MATCH_DAYS = 5          # a schedule row whose pay day is this close is the ledger's dividend
_LOOKBACK_DAYS = 400    # record dates this far before the oldest pay day asked for


def _load() -> dict:
    try:
        with open(paths.KSD_DIVIDEND_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.debug("dividend schedule cache unreadable, ignoring", exc_info=True)
        return {}


def _save(data: dict) -> None:
    path = paths.KSD_DIVIDEND_CACHE_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        logger.warning("dividend schedule cache save failed", exc_info=True)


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
        if not missing or entry.get("fetched") == today:
            return rows
        start = (_dt.date.fromisoformat(min(pay_dates)) - _dt.timedelta(days=_LOOKBACK_DAYS)).isoformat()
        try:
            fresh = fetch_ksd_dividends(code, start, today)
        except KIS_ERRORS as e:
            if rows:
                logger.warning("dividend schedule fetch failed for %s, serving the cache: %s", code, kis_error_text(e))
                return rows
            raise
        merged = {(r.get("record_date"), r.get("kind"), r.get("pay_date")): r for r in rows + fresh}
        rows = sorted(merged.values(), key=lambda r: (r.get("record_date") or "", r.get("pay_date") or ""))
        data[code] = {"fetched": today, "rows": rows}
        _save(data)
        return rows
