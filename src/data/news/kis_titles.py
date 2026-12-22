"""KIS domestic news titles, newest first, walked back in time (docs/news_llm_plan.md 2.1, 4.2, 4.3).

One call gives up to 40 titles at or before a date and time (KST). There is no continuation header: the
oldest row's time is asked again, which repeats at least that row, and rows are told apart by their id.
KIS sorts and cuts by when it *received* a title -- the first 14 digits of its id -- not by the time it
shows, which moves when an article is edited (received 14:08, shown 19:07; seen 2026-12-22): the walk goes
by `Title.received`.

A reply is judged in order: HTTP status, KIS's own result (`rt_cd`), the list, then each row. HTTP 200
with a business error or without the list is a failure, never "no news".

Off until the user has confirmed that KIS's terms allow titles to be kept and summarised (plan 8):
`fetch_page` raises `NewsNotAllowed` unless NEXUS_NEWS_KIS=1 (environment or .env).
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import paths
from data.collectors import kis

KST = timezone(timedelta(hours=9))
SOURCE = "kis_kr"
PATH = "/uapi/domestic-stock/v1/quotations/news-title"
TR_ID = "FHKST01011800"
PAGE_ROWS = 40
PAUSE_S = 0.5            # between calls: the running server uses the same key and paces only itself
ALLOW_ENV = "NEXUS_NEWS_KIS"


class NewsNotAllowed(RuntimeError):
    """KIS's terms are not confirmed for this use (NEXUS_NEWS_KIS is not 1)."""


class BadReply(RuntimeError):
    """KIS answered, but not with a usable page of titles."""


class RateLimited(RuntimeError):
    """Still over the per-second limit after `_kis_get`'s own retries: stop asking for this session."""


@dataclass(frozen=True)
class Title:
    source: str
    id: str
    at: datetime                 # KST, aware: the time KIS shows (a later one for an edited article)
    outlet: str
    title: str
    codes: tuple = ()            # the stocks KIS links to it (up to 10; not proof the title is about them)

    @property
    def received(self) -> datetime:
        """When KIS received it, from its id; the shown time when the id does not start with one."""
        try:
            return datetime.strptime(self.id[:14], "%Y%m%d%H%M%S").replace(tzinfo=KST) if self.id[:14].isdigit() \
                and len(self.id) >= 14 else self.at
        except ValueError:
            return self.at


@dataclass
class Page:
    titles: list
    rows: int                    # rows received, dropped ones included
    dropped: list = field(default_factory=list)       # why a row was left out, one entry a row


@dataclass
class Progress:
    """Where the walk back stands. `cursor` is the next time to ask at; status: partial (more to get),
    complete (reached the start), provider_end (KIS has nothing older)."""
    cursor: datetime
    status: str = "partial"
    calls: int = 0
    dropped: int = 0
    gaps: list = field(default_factory=list)          # seconds with more titles than KIS gives (ISO, KST)
    error: str = ""


def allowed() -> bool:
    value = os.environ.get(ALLOW_ENV)
    if value is None and os.environ.get("NEXUS_SKIP_ENV_FILE", "0").strip() in ("", "0"):
        try:
            from dotenv import dotenv_values
            value = dotenv_values(paths.ENV_FILE).get(ALLOW_ENV) if os.path.isfile(paths.ENV_FILE) else None
        except (ImportError, OSError, UnicodeDecodeError):
            value = None
    return (value or "").strip() == "1"


def _text(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def parse_page(payload) -> Page:
    """The titles of one reply; BadReply when it is an error or has no usable list."""
    if not isinstance(payload, dict):
        raise BadReply(f"the reply is not an object: {type(payload).__name__}")
    if str(payload.get("rt_cd", "")).strip() != "0":
        raise BadReply(f"KIS error {payload.get('msg_cd')}: {_text(payload.get('msg1'))}")
    rows = payload.get("output")
    if not isinstance(rows, list):
        raise BadReply("the reply has no list of titles (output)")
    page = Page([], len(rows))
    for row in rows:
        if not isinstance(row, dict):
            page.dropped.append("not an object")
            continue
        rid, text = _text(row.get("cntt_usiq_srno")), _text(row.get("hts_pbnt_titl_cntt"))
        if not rid or not text:
            page.dropped.append("no id" if not rid else "no title")
            continue
        day, clock = _text(row.get("data_dt")), _text(row.get("data_tm"))
        try:
            if len(day) != 8 or len(clock) != 6:      # strptime would read a short one as another time
                raise ValueError("short date or time")
            at = datetime.strptime(day + clock, "%Y%m%d%H%M%S")
        except ValueError:
            page.dropped.append("no date")
            continue
        codes = tuple(dict.fromkeys(c for c in (_text(row.get(f"iscd{i}")) for i in range(1, 11)) if c))
        page.titles.append(Title(SOURCE, rid, at.replace(tzinfo=KST), _text(row.get("dorg")), text, codes))
    if rows and not page.titles:
        raise BadReply(f"none of the {len(rows)} rows is usable: {page.dropped[0]}")
    return page


def fetch_page(code: str, until: datetime) -> Page:
    """Up to 40 titles linked to `code` at or before `until`. Raises a KIS_ERRORS member on failure."""
    if not allowed():
        raise NewsNotAllowed(f"{ALLOW_ENV} is not 1: KIS's terms are not confirmed (docs/news_llm_plan.md 8)")
    until = until.astimezone(KST)
    params = {"FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": code,
              "FID_TITL_CNTT": "", "FID_INPUT_DATE_1": "00" + until.strftime("%Y%m%d"),
              "FID_INPUT_HOUR_1": "0000" + until.strftime("%H%M%S"), "FID_RANK_SORT_CLS_CODE": "",
              "FID_INPUT_SRNO": ""}
    resp = kis._kis_get(PATH, TR_ID, params, 10)
    if kis._rate_limited(resp):
        raise RateLimited("KIS: over the per-second limit")
    resp.raise_for_status()
    return parse_page(resp.json())


def collect(code: str, start: datetime, progress: Progress, *, max_calls: int, on_page=None,
            fetch=fetch_page, seen=(), sleep=time.sleep, stop=None) -> Progress:
    """Walks back from `progress.cursor` to `start`, at most `max_calls` calls, and returns the updated
    `progress` (pass it again to go on). `on_page(new_titles, progress)` is called after every page with
    the titles from `start` on that are not in `seen`; it must save both together. `stop()` true ends the
    walk before the next call.

    An expected failure ends the walk with `error` set and the cursor kept; RateLimited and
    NewsNotAllowed are raised (after the last page was handed over): the caller stops every stock."""
    known = set(seen)
    progress.error = ""
    again = False                                     # the same cursor is being asked a second time
    for n in range(max_calls):
        if progress.status != "partial" or (stop is not None and stop()):
            break
        if n:
            sleep(PAUSE_S)
        try:
            page = fetch(code, progress.cursor)
        except (RateLimited, NewsNotAllowed):
            raise
        except kis.KIS_ERRORS as e:
            progress.error = f"{type(e).__name__}: {e}"
            break
        progress.calls += 1
        late = [t for t in page.titles if t.received > progress.cursor]
        if late:
            progress.error = f"BadReply: a title of {late[0].received.isoformat()} after the time asked for"
            break
        new = [t for t in page.titles if t.id not in known]
        known.update(t.id for t in new)
        kept = [t for t in new if t.received >= start]
        oldest = min((t.received for t in page.titles), default=None)
        if new:
            progress.dropped += len(page.dropped)
        if oldest is not None and oldest < start:
            progress.status, again = "complete", False
        elif oldest is not None and oldest < progress.cursor:
            progress.cursor, again = oldest, False
        elif new:
            again = False                             # the same second, with titles not seen before
        elif not again:
            again = True                              # nothing new: ask once more before judging
        elif page.rows >= PAGE_ROWS:
            # A whole page of one second, twice: KIS has no way past it, so the second is a recorded gap.
            progress.gaps.append(progress.cursor.isoformat())
            progress.cursor, again = progress.cursor - timedelta(seconds=1), False
            if progress.cursor < start:
                progress.status = "complete"
        else:
            progress.status = "provider_end"
        if on_page is not None:
            on_page(kept, progress)
    return progress
