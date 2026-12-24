"""services/news_sync.py — when the server collects news titles, and of which stocks
(docs/news_llm_plan.md 4.2, 6; server/news_state.py runs it).

Every night from 01:00 KST, once, ending at 06:00 at the latest: before the KRX opens and beside the
04:30 backup. A night that was stopped (KIS's rate limit, failures in a row) is tried again after
RETRY_S while the night lasts; one that ran out of time goes on the next night. A server that was down
at 01:00 runs when it is back, if it is still night -- never in the day, when the quotes need KIS.

Whether it runs at all is the page's switch (server/news_state.py).
"""
from __future__ import annotations

import datetime as _dt
import logging

from data_fetcher import (
    is_kr_code, kr_fund_codes, kr_stock_names, news_last_run, now_kst, run_news_sync,
)
from services.highlights import load_highlights
from services.news import KST, company_of, window_start
from services.weekly_movers import months_back

logger = logging.getLogger(__name__)

START = _dt.time(1, 0)
END = _dt.time(6, 0)
RETRY_S = 15 * 60
KEEP_MONTHS = 6              # user decision 2026-12-22 (plan 8)
SETTLED = ("done", "partial")            # a night with one of these is over


def night_mark(now: _dt.datetime) -> _dt.datetime | None:
    """01:00 of the night `now` (naive KST) is in, None by day."""
    return _dt.datetime.combine(now.date(), START) if START <= now.time() < END else None


def is_due(now: _dt.datetime, last: dict | None) -> bool:
    """`last`: news.db's newest run. True when tonight's collection is still to be done."""
    mark = night_mark(now)
    if mark is None:
        return False
    if last is None or _dt.datetime.fromisoformat(last["mark"]) != mark.replace(tzinfo=KST):
        return True
    if last["status"] in SETTLED:
        return False
    ended = last["ended_at"] or last["started_at"]        # no end: the server went down in it
    if last["ended_at"] is None:
        return True
    return now.replace(tzinfo=KST) - _dt.datetime.fromisoformat(ended) >= _dt.timedelta(seconds=RETRY_S)


def stock_codes(rows) -> list:
    """The Universe's Korean common stocks: 보유 · 관심 first, then the table's order. Funds have no
    company news, and a preferred share (a code not ending in 0) shares its common stock's."""
    codes = [str(r["ticker"]) for r in rows or () if not r.get("is_index") and r.get("ticker")]
    codes = [c for c in dict.fromkeys(codes) if is_kr_code(c) and c.endswith("0")]
    if not codes:
        return []
    funds = kr_fund_codes(codes)
    marked = load_highlights()
    return sorted((c for c in codes if c not in funds.codes), key=lambda c: c not in marked)


def run_once(rows, cancel, clock=None):
    """Tonight's collection for the Universe `rows` (data.news.sync.SyncResult). `cancel` is a
    threading.Event; the run also ends at END."""
    clock = clock or now_kst
    now = clock()
    mark = night_mark(now)
    if mark is None:
        raise ValueError(f"not at night: {now}")
    end = _dt.datetime.combine(mark.date(), END)

    def stop() -> str:
        return "cancelled" if cancel.is_set() else "deadline" if clock() >= end else ""

    def day(d: _dt.date) -> _dt.datetime:
        return _dt.datetime.combine(d, _dt.time(), KST)
    return run_news_sync(stock_codes(rows), mark=mark.replace(tzinfo=KST), window_start=day(window_start(mark.date())),
                         keep_from=day(months_back(mark.date(), KEEP_MONTHS)), stop=stop)


def label_once(rows, cancel, result, clock=None):
    """The local LLM's labels for the titles collected (llm/news_labels.py), then which groups tell one
    event (llm/news_stories.py), until END at the latest.
    `result` (its LabelResult) is filled as it goes and returned."""
    from llm import news_labels, news_stories
    clock = clock or now_kst
    mark = night_mark(clock())
    if mark is None:
        raise ValueError("not at night")
    names = kr_stock_names()
    if not names:                             # without them no title names its company: nothing would be asked
        raise RuntimeError("the KRX listing has no names")
    end = _dt.datetime.combine(mark.date(), END)
    companies = [company_of(c, names) for c in stock_codes(rows)]
    start = _dt.datetime.combine(window_start(mark.date()), _dt.time(), KST)

    def stop() -> str:
        return "cancelled" if cancel.is_set() else "deadline" if clock() >= end else ""
    got = news_labels.run(companies, start, stop=stop, result=result)
    return news_stories.run(companies, start, stop=stop, result=got) if got.status == "done" else got


def last_run() -> dict | None:
    return news_last_run()
