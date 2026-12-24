"""Labels the collected news titles with the local LLM (docs/news_llm_plan.md 10.8), after the night's
collection (server/news_state.py) or by hand (tools/news_labels.py run).

Only titles the rules leave open are asked about (services.news.is_open), each once a stock and a task
version: the labels are kept in news.db beside the titles. An answer that is unusable is asked again in
halves; a single title without one is kept as UNKNOWN, which folds nothing. A model that does not answer
ends the run, with what was labelled kept (as does another process's run under way: the model answers one
request at a time, and the night's run beside one by hand would time out); so do the switch and the end of the night, asked before every
call, and the batch they fall in is asked again next time.
"""
from __future__ import annotations

import csv
import logging
import os
import random
from dataclasses import dataclass, field

import paths
from data.dart.lock import LockLost, SyncLock
from data.news.store import NewsStore
from llm.client import LlmContextExceeded, LlmInvalid, LlmUnavailable, OllamaClient
from llm.news_pilot import _cell, _read_rows
from llm.tasks import news_label as task
from services import news

logger = logging.getLogger(__name__)

UNKNOWN = "?"


@dataclass
class LabelResult:
    """`status`: done, partial (time ran out, or titles were reworded meanwhile), cancelled, unavailable
    (the model does not answer)."""
    status: str = "running"
    labelled: int = 0
    waiting: int = 0
    error: str = ""
    weeks: int = 0               # stocks' weeks whose groups were joined (llm/news_stories.py), after the labels
    weeks_waiting: int = 0


def run_lock() -> SyncLock:
    """One run of the news tasks at a time, beside news.db: the model answers one request at a time."""
    return SyncLock(os.path.join(os.path.dirname(os.path.abspath(paths.NEWS_DB_FILE)), "cache", "news_labels.lock"))


def pending(store: NewsStore, companies, start, model: str) -> dict:
    """{(company name, title): [(code, source, id), ...]} still to be labelled, in the companies' order:
    one wording is asked once."""
    out: dict = {}
    for company in companies:
        have = store.labelled(company.code, task.TASK_VERSION, model)
        for t in store.titles(company.code, start):
            if (t.source, t.id) not in have and news.is_open(t, company):
                out.setdefault((company.name, t.title), []).append((company.code, t.source, t.id))
    return out


class Stopped(Exception):
    """The run must end before its next call; its text says why."""


def _ask(client, rows: list, stop) -> list:
    why = stop()
    if why:
        raise Stopped(why)
    try:
        labels = task.read(client.chat(task.build_messages(rows), task.schema(len(rows))).data, len(rows))
    except (LlmInvalid, LlmContextExceeded):
        labels = None
    if labels is not None:
        return labels
    if len(rows) == 1:
        return [UNKNOWN]
    half = len(rows) // 2
    return _ask(client, rows[:half], stop) + _ask(client, rows[half:], stop)


def run(companies, start, stop=None, client=None, path: str | None = None, result: LabelResult | None = None) -> LabelResult:
    """Labels the open titles of `companies` (services.news.Company) received from `start` on. `stop()` is
    asked before every call: "" goes on, "deadline" / "cancelled" end the run. `result` is filled as it goes."""
    out = result or LabelResult()
    ask_stop = stop or (lambda: "")
    lock = run_lock()
    if not lock.acquire():
        out.status, out.error = "unavailable", "another process is labelling"
        return out

    def stop() -> str:
        lock.refresh()                          # asked before every call: a long run keeps its lock
        return ask_stop()
    own = client is None
    try:
        client = client or OllamaClient(stop=ask_stop)
        with NewsStore(path) as store:
            todo = list(pending(store, companies, start, client.model).items())
            out.waiting = len(todo)
            for i in range(0, len(todo), task.BATCH):
                batch = todo[i:i + task.BATCH]
                labels = _ask(client, [row for row, _ in batch], stop)
                saved = store.save_labels([(*key, title, label) for ((_, title), keys), label in zip(batch, labels)
                                           for key in keys], task.TASK_VERSION, client.model)
                n = sum(saved.issuperset(keys) for _, keys in batch)
                out.labelled += n
                out.waiting -= n                # a title reworded meanwhile is still waiting
        out.status = "partial" if out.waiting else "done"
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


# ---- the user's check ------------------------------------------------------------------------

SHEET_FIELDS = ("표시", "종목코드", "종목명", "날짜", "언론사", "제목", "ID")
USELESS, VITAL = "x", "!"


def write_sheet(path: str, store: NewsStore, companies, start, end, n: int, seed: int = 0) -> int:
    """A random `n` of the article groups the main list shows by the rules alone, first told in [start, end):
    표시 is to be filled with x (of no use to an investor) or ! (must not be hidden), or left empty. The
    model's label is not on it, so that it leads nobody."""
    groups = []
    for company in companies:
        picked = news.select(store.titles(company.code, start), company)
        groups += [(company, g) for g in picked.groups if not g.disclosure and g.first < end]
    chosen = random.Random(seed).sample(groups, min(n, len(groups)))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(SHEET_FIELDS)
        for company, g in chosen:
            t = g.titles[0]
            out.writerow(["", "A" + company.code, company.name, t.at.strftime("%Y-%m-%d"), _cell(t.outlet), _cell(t.title),
                          "id:" + " ".join(x.id for x in g.titles)])
    return len(chosen)


@dataclass
class Score:
    """How the labels did on a filled sheet. `hidden_vital` and `missed` name the titles."""
    rows: int = 0
    vital: int = 0
    useless: int = 0
    folded_useless: int = 0
    folded_other: int = 0            # neither x nor !, folded
    unlabelled: int = 0              # rows with an open title the model has not labelled yet
    missing: int = 0                 # rows not scored: a title of theirs is no longer kept
    changed: int = 0                 # rows not scored: the title was reworded after the sheet was made
    hidden_vital: list = field(default_factory=list)
    missed: list = field(default_factory=list)


def _mark(row) -> str:
    return (row["표시"] or "").strip().lower().replace("\uff01", VITAL)


def _code(row) -> str:
    return (row["종목코드"] or "").removeprefix("A")


def _ids(row) -> list:
    return (row["ID"] or "").removeprefix("id:").split()


def score(path: str, store: NewsStore, companies, labels_of) -> Score:
    """`labels_of(code)`: {title id: label}. ValueError when the file is not a sheet or has no mark. The
    titles are found by the sheet's IDs, whatever their age: read from the last three months only, the
    oldest rows went one by one and the same sheet could turn to a pass (code review/codex.md 2026-12-22 R10)."""
    rows = _read_rows(path)
    if not rows or not {"표시", "종목코드", "ID"} <= set(rows[0]):
        raise ValueError(f"not a label sheet: {path}")
    by_code = {c.code: c for c in companies}
    if not any(_mark(row) in (VITAL, USELESS) for row in rows):
        raise ValueError("no row is marked with x or !")
    out = Score()
    ids_of: dict = {}                    # each stock is read once
    for row in rows:
        ids_of.setdefault(_code(row), set()).update(_ids(row))
    kept = {code: store.titles_by_id(code, ids) for code, ids in ids_of.items() if code in by_code}
    labels_by = {code: labels_of(code) for code in kept}
    for row in rows:
        code, ids = _code(row), _ids(row)
        if not ids or any(i not in kept.get(code, {}) for i in ids):
            out.missing += 1
            continue
        company, labels, titles = by_code[code], labels_by[code], [kept[code][i] for i in ids]
        if "제목" in row and news.squeeze(row["제목"] or "") != news.squeeze(titles[0].title):
            out.changed += 1
            continue
        folded = news.fold_group(news.Group(titles, False), company, labels)
        mark, line = _mark(row), f"{company.name}: {titles[0].title}"
        out.rows += 1
        out.unlabelled += any(news.is_open(t, company) and t.id not in labels for t in titles)
        if mark == VITAL:
            out.vital += 1
            if folded:
                out.hidden_vital.append(f"{line} ({folded})")
        elif mark == USELESS:
            out.useless += 1
            if folded:
                out.folded_useless += 1
            else:
                out.missed.append(line)
        elif folded:
            out.folded_other += 1
    return out
