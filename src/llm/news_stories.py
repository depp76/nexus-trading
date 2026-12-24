"""Joins the news groups that tell one event, with the local LLM (docs/news_llm_plan.md 10.11): after the
night's labels (services/news_sync.py) or by hand (tools/news_stories.py).

The rules group titles by their letters; the model is asked, a stock's week at a time, which of those
groups are the same event. Its answer is kept in news.db with the titles it read, so a week is asked
again only when its groups changed. It is the model's word alone: what may be joined is decided when it is
read (services.news.join_stories). Runs end and fail as the labelling's do (llm/news_labels.py), and
never beside it.
"""
from __future__ import annotations

import csv
import logging
import random
from datetime import timedelta

from data.dart.lock import LockLost
from data.news.store import NewsStore
from llm.client import LlmContextExceeded, LlmInvalid, LlmUnavailable, OllamaClient
from llm.news_labels import LabelResult, Stopped, run_lock
from llm.news_pilot import _cell
from llm.tasks import news_story as task
from services import news

logger = logging.getLogger(__name__)


def _week_start(start):
    """The Monday 00:00 of `start`'s week: a week cut by the window's edge would change every night."""
    return start - timedelta(days=start.weekday())


def pending(store: NewsStore, companies, start, model: str) -> list:
    """[(Monday, company, groups)] not asked yet as they are now: the newest week first, then the
    companies' order."""
    out = []
    for company in companies:
        have = store.stories(company.code, task.TASK_VERSION, model)
        for week, groups in news.story_weeks(store.titles(company.code, _week_start(start)), company).items():
            asked = {tuple(group[0]) for story in have.get(week.isoformat(), ()) for group in story}
            if asked != {(g.titles[0].id, g.titles[0].title) for g in groups}:
                out.append((week, company, groups))
    return sorted(out, key=lambda w: w[0], reverse=True)          # stable: the companies' order is kept


def _ask(client, company, groups: list, stop) -> list:
    """`groups` as lists of one event each. An unusable answer is asked again in halves."""
    if len(groups) < 2:
        return [[g] for g in groups]
    why = stop()
    if why:
        raise Stopped(why)
    rows = [(g.first.astimezone(news.KST).strftime("%m-%d %H:%M"), g.titles[0].title) for g in groups]
    try:
        events = task.read(client.chat(task.build_messages(company.name, rows), task.schema(len(rows))).data, len(rows))
    except (LlmInvalid, LlmContextExceeded):
        events = None
    if events is None:
        half = len(groups) // 2
        return _ask(client, company, groups[:half], stop) + _ask(client, company, groups[half:], stop)
    out: dict = {}
    for event, g in zip(events, groups):
        out.setdefault(event, []).append(g)
    return list(out.values())


def stories_of(client, company, groups: list, stop) -> list:
    """The week's `groups` (oldest first) as stories. More than a call takes are asked in parts, then the
    most widely reported stories of all parts once more together."""
    parts = [groups[i:i + task.BATCH] for i in range(0, len(groups), task.BATCH)]
    stories = [s for part in parts for s in _ask(client, company, part, stop)]
    if len(parts) < 2:
        return stories
    stories.sort(key=lambda s: -len({o for g in s for o in g.outlets}))
    top = sorted(stories[:task.BATCH], key=lambda s: (s[0].first, s[0].titles[0].id))
    of = {s[0].titles[0].id: s for s in top}
    joined = _ask(client, company, [s[0] for s in top], stop)
    return [[g for head in heads for g in of[head.titles[0].id]] for heads in joined] + stories[task.BATCH:]


def run(companies, start, stop=None, client=None, path: str | None = None, result: LabelResult | None = None) -> LabelResult:
    """Asks about the weeks of `companies` from `start`'s on; `stop` as in news_labels.run. `result`'s
    `weeks` and `weeks_waiting` are filled as it goes."""
    out = result or LabelResult()
    ask_stop = stop or (lambda: "")
    lock = run_lock()
    if not lock.acquire():
        out.status, out.error = "unavailable", "another process is labelling"
        return out

    def stop() -> str:
        lock.refresh()
        return ask_stop()
    own = client is None
    out.status = "running"
    try:
        client = client or OllamaClient(stop=ask_stop)
        with NewsStore(path) as store:
            todo = pending(store, companies, start, client.model)
            out.weeks_waiting = len(todo)
            for week, company, groups in todo:
                stories = stories_of(client, company, groups, stop)
                store.save_stories(company.code, week.isoformat(),
                                   [[[[t.id, t.title] for t in g.titles] for g in s] for s in stories],
                                   task.TASK_VERSION, client.model)
                out.weeks += 1
                out.weeks_waiting -= 1
        out.status = "done"
    except Stopped as e:
        out.status, out.error = ("cancelled" if str(e) == "cancelled" else "partial"), str(e)
    except LlmUnavailable as e:
        # The server's /api/health shows `error` without a login: the kind only, the text goes to the log.
        logger.warning("The local LLM gave no answer: %s", e)
        why = ask_stop()
        out.status, out.error = ("cancelled" if why == "cancelled" else "partial" if why else "unavailable",
                                 why or type(e).__name__)
    except LockLost as e:
        logger.warning("The news run lost its lock: %s", e)
        out.status, out.error = "partial", type(e).__name__
    finally:
        lock.release()
        if own and client is not None:
            client.close()
    return out


SHEET_FIELDS = ("표시", "종목코드", "종목명", "주", "대표 제목", "합쳐진 제목")


def write_sheet(path: str, store: NewsStore, companies, start, model: str, n: int, seed: int = 0) -> tuple:
    """A random `n` of the joins the page would make, a row each: the story's first title and the first title
    of a group joined to it. (rows written, joins there are, groups before, groups after)."""
    rows, before, after = [], 0, 0
    for company in companies:
        stories = {id_: (title, (week, i)) for week, found in store.stories(company.code, task.TASK_VERSION, model).items()
                   for i, story in enumerate(found) for group in story for id_, title in group}
        for week, groups in news.story_weeks(store.titles(company.code, start), company).items():
            heads = {g.titles[0].id for g in groups}
            joined = news.join_stories(groups, stories)
            before, after = before + len(groups), after + len(joined)
            for g in joined:
                first, *others = [t for t in g.titles if t.id in heads]
                rows += [("", "A" + company.code, company.name, week.isoformat(), _cell(first.title), _cell(t.title))
                         for t in others]
    chosen = random.Random(seed).sample(rows, min(n, len(rows)))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(SHEET_FIELDS)
        out.writerows(chosen)
    return len(chosen), len(rows), before, after
