"""services/news_view.py — the MA chart's 뉴스 tab: a stock's news titles of the last three months
(docs/ui.md 8.230, docs/news_llm_plan.md 10.6).

The titles of news.db after the rules of services/news.py (what is dropped, grouped and kept), by week,
the newest first. No model is called here (its labels, made at night, are read) and nothing is fetched but the day's KRX listing (the names: a title
that names 삼성전자우 or another company whose name contains this one's is not this one's).
"""
from __future__ import annotations

import datetime as _dt
from collections import Counter

from data_fetcher import kr_fund_codes, kr_stock_names, news_labels_of_stock, news_of_stock, news_stories_of_stock, now_kst
from i18n import tr
from llm.client import configured_model
from llm.tasks.news_label import TASK_VERSION
from llm.tasks.news_story import TASK_VERSION as STORY_VERSION
from services import news

# The local LLM's labels fold titles too. Off until the user has checked a sample (docs/news_llm_plan.md
# 10.8, tools/news_labels.py); the labels are collected meanwhile.
FOLD_BY_LABEL = False
# Its stories join groups that tell one event (on by the user's decision of 2026-12-24, plan 10.11).
JOIN_BY_STORY = True
GROUP_TITLES = 30            # titles a group lists when it is opened


def common_code(ticker: str) -> str:
    """A preferred share's common stock, whose news it shares (005935 -> 005930)."""
    return ticker if ticker.endswith("0") else ticker[:-1] + "0"


def stock_news(ticker: str, name: str = "", everything: bool = False, now: _dt.datetime | None = None) -> dict:
    """GET /api/news's answer. `everything`: the article groups past the weekly number and the folded ones too. `name` is used
    when the listing does not know the stock. Raises sqlite3.Error when news.db cannot be read."""
    code = common_code(ticker)
    start = _dt.datetime.combine(news.window_start((now or now_kst()).date()), _dt.time(), news.KST)
    titles, spans = news_of_stock(code, start)
    if not spans:
        return {"status": "none", "message": _why_none(code)}
    company = news.company_of(code, kr_stock_names(), name)
    labels = news_labels_of_stock(code, TASK_VERSION, configured_model()) if FOLD_BY_LABEL else None
    stories = news_stories_of_stock(code, STORY_VERSION, configured_model()) if JOIN_BY_STORY else None
    picked = news.select(titles, company, labels=labels, stories=stories)
    weeks: dict = {}
    for kept, groups, count in ((True, picked.groups, ""), (everything, picked.cut, "more"), (everything, picked.folded, "folded")):
        for g in groups:
            day = g.first.astimezone(news.KST).date()
            week = weeks.setdefault(day - _dt.timedelta(days=day.weekday()), {"groups": [], "more": 0, "folded": 0})
            if kept:
                week["groups"].append(g)
            else:
                week[count] += 1
    return {
        "status": "ok", "name": company.name, "code": code, "total": picked.total,
        "since": max(start, min(_reached(s) for s in spans)).date().isoformat(),
        "until": _minute(max(s.end for s in spans)),
        # What is still to be collected: the walk goes from a span's end back to its start.
        "missing": [[max(start, s.start).date().isoformat(), s.progress.cursor.date().isoformat()]
                    for s in spans if s.progress.status == "partial"],
        "dropped": [[reason, n] for reason, n in picked.drop_counts().most_common()],
        "folded": [[reason, n] for reason, n in Counter(g.folded for g in picked.folded).most_common()],
        "weeks": [{"start": monday.isoformat(), "end": (monday + _dt.timedelta(days=6)).isoformat(),
                   "more": week["more"], "folded": week["folded"],
                   "groups": [_group(g) for g in sorted(week["groups"], key=lambda g: (g.first, g.titles[0].id),
                                                        reverse=True)]}
                  for monday, week in sorted(weeks.items(), reverse=True)],
    }


def _why_none(code: str) -> str:
    if code in kr_fund_codes([code]).codes:
        return tr("ETF · ETN은 뉴스를 수집하지 않습니다.", "No news is collected for ETFs and ETNs.")
    return tr("아직 뉴스를 수집하지 않은 종목입니다.\nUniverse의 국내 종목을 매일 01:00에 수집합니다 (계정 ▾ → 뉴스 제목 수집).",
              "No news collected for this stock yet.\nThe Universe's Korean stocks are collected every night at 01:00.")


def _reached(span) -> _dt.datetime:
    """How far back a span's titles go: KIS had nothing older than the cursor of one it ended."""
    return span.progress.cursor if span.progress.status == "provider_end" else span.start


def _minute(at: _dt.datetime) -> str:
    return at.astimezone(news.KST).strftime("%Y-%m-%d %H:%M")


def _group(g) -> dict:
    return {"disclosure": g.disclosure, "folded": g.folded, "outlets": len(g.outlets), "count": len(g.titles),
            "titles": [{"id": t.id, "at": _minute(t.at), "outlet": t.outlet, "title": t.title}
                       for t in g.titles[:GROUP_TITLES]]}
