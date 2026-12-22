"""Labels the collected news titles with the local LLM (docs/news_llm_plan.md 10.8), after the night's
collection (server/news_state.py) or by hand (tools/news_labels.py run).

Only titles the rules leave open are asked about (services.news.is_open), each once a stock and a task
version: the labels are kept in news.db beside the titles. An answer that is unusable is asked again in
halves; a single title without one is kept as UNKNOWN, which folds nothing. A model that does not answer
ends the run, with what was labelled kept.
"""
from __future__ import annotations

import csv
import logging
import random
from dataclasses import dataclass, field

from data.news.store import NewsStore
from llm.client import LlmContextExceeded, LlmInvalid, LlmUnavailable, OllamaClient
from llm.news_pilot import _cell, _read_rows
from llm.tasks import news_label as task
from services import news

logger = logging.getLogger(__name__)

UNKNOWN = "?"


@dataclass
class LabelResult:
    """`status`: done, partial (time ran out), cancelled, unavailable (the model does not answer)."""
    status: str = "running"
    labelled: int = 0
    waiting: int = 0
    error: str = ""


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


def _ask(client, rows: list) -> list:
    try:
        labels = task.read(client.chat(task.build_messages(rows), task.schema(len(rows))).data, len(rows))
    except (LlmInvalid, LlmContextExceeded):
        labels = None
    if labels is not None:
        return labels
    if len(rows) == 1:
        return [UNKNOWN]
    half = len(rows) // 2
    return _ask(client, rows[:half]) + _ask(client, rows[half:])


def run(companies, start, stop=None, client=None, path: str | None = None, result: LabelResult | None = None) -> LabelResult:
    """Labels the open titles of `companies` (services.news.Company) received from `start` on. `stop()` is
    asked before every call: "" goes on, "deadline" / "cancelled" end the run. `result` is filled as it goes."""
    out = result or LabelResult()
    stop = stop or (lambda: "")
    own = client is None
    client = client or OllamaClient()
    try:
        with NewsStore(path) as store:
            todo = list(pending(store, companies, start, client.model).items())
            out.waiting = len(todo)
            for i in range(0, len(todo), task.BATCH):
                why = stop()
                if why:
                    out.status, out.error = ("cancelled" if why == "cancelled" else "partial"), why
                    return out
                batch = todo[i:i + task.BATCH]
                labels = _ask(client, [row for row, _ in batch])
                store.save_labels([(*key, label) for (_, keys), label in zip(batch, labels) for key in keys],
                                  task.TASK_VERSION, client.model)
                out.labelled += len(batch)
                out.waiting -= len(batch)
        out.status = "done"
    except LlmUnavailable as e:
        out.status, out.error = "unavailable", str(e)[:200]
    finally:
        if own:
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
    hidden_vital: list = field(default_factory=list)
    missed: list = field(default_factory=list)


def score(path: str, store: NewsStore, companies, start, labels_of) -> Score:
    """`labels_of(code)`: {title id: label}. ValueError when the file is not a sheet or has no mark."""
    rows = _read_rows(path)
    if not rows or not {"표시", "종목코드", "ID"} <= set(rows[0]):
        raise ValueError(f"not a label sheet: {path}")
    by_code = {c.code: c for c in companies}
    out = Score()
    for row in rows:
        company = by_code.get((row["종목코드"] or "").removeprefix("A"))
        ids = set((row["ID"] or "").removeprefix("id:").split())
        titles = [t for t in store.titles(company.code, start) if t.id in ids] if company else []
        if not titles:
            continue
        labels = labels_of(company.code)
        folded = news.fold_group(news.Group(titles, False), company, labels)
        mark, line = (row["표시"] or "").strip().lower(), f"{company.name}: {titles[0].title}"
        out.rows += 1
        out.unlabelled += any(news.is_open(t, company) and t.id not in labels for t in titles)
        if mark in (VITAL, "\uff01"):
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
    if not out.vital + out.useless:
        raise ValueError("no row is marked with x or !")
    return out
