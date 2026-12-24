"""Groups that tell one event, joined by the local LLM (docs/news_llm_plan.md 10.11): what may be joined,
what is asked and kept, the night's step. The titles are made up but for 한국피아이엠's; a fake model."""
import csv
import datetime as dt
import json
import os
import threading
from types import SimpleNamespace

import pytest

import paths
import requests
from data.news import kis_titles as kt
from data.news.store import NewsStore, read_stories
from llm import news_labels, news_stories as ns
from llm.client import LlmInvalid, LlmUnavailable, OllamaClient, Settings, validate
from llm.tasks import news_story as task
from server.news_state import NewsState
from services import news, news_sync, news_view

KST = kt.KST
START = dt.datetime(2026, 9, 23, tzinfo=KST)
MARK = dt.datetime(2026, 12, 22, 1, tzinfo=KST)
PIM = news.Company("448900", "한국피아이엠")
BONUS = ["한국피아이엠, 주당 2주 배정 무상증자 결정", "한국피아이엠, 200% 무상증자…로봇 신사업 성장 기대",
         '한국피아이엠, 주당 2주 무상증자…"주주가치 제고"', '한국피아이엠 "주당 2주 무상증자…내년 1월29일 신주 상장"']
OTHER = "한국피아이엠, 美 휴머노이드 로봇사 초정밀 소재 2종 양산 수주"


def T(title, n=0, day=16, outlet="가나일보"):
    at = dt.datetime(2026, 12, day, 14, n, tzinfo=KST)
    return kt.Title(kt.SOURCE, at.strftime("%Y%m%d%H%M%S") + f"900{n:02d}", at, outlet, title, ("448900",))


def save(titles):
    with NewsStore() as store:
        store.save_page(store.open_span("448900", START, MARK), titles, kt.Progress(START, "complete"))


class Model:
    """One event for the titles with one of `words`, another for each other title."""
    model = "fake"

    def __init__(self, *words, fail=None):
        self.words, self.fail, self.calls = words, fail, []

    def chat(self, messages, schema):
        rows = json.loads(messages[1]["content"])["기사"]
        self.calls.append([r["제목"] for r in rows])
        if self.fail:
            raise self.fail
        data = {"events": [{"id": r["id"], "event": next((i for i, w in enumerate(self.words) if w in r["제목"]), len(self.words) + r["id"])}
                           for r in rows]}
        assert validate(data, schema) == []
        return SimpleNamespace(data=data)


def read(model="fake"):
    return read_stories("448900", task.TASK_VERSION, model)


# ---- what may be joined -----------------------------------------------------------------------

@pytest.mark.parametrize("a, b, ok", [
    (BONUS[0], BONUS[1], True), (BONUS[0], BONUS[3], True),
    ("가나 '에이닷올' 출격", "가나 '에이닷올', 출시 첫날 정보 통제 논란", False),
    ("가나, 공급계약 체결", "가나, 공급계약 해지", False), ("가나, 유상증자 결정", "가나, 유상증자 결정 정정", False),
    ("가나, 3,074억원 규모 공급계약", "가나, 가스운반선 2척 3074억원 수주", True),
    ("가나, 3,074억원 규모 공급계약", "가나, LNGC 6722억 수주", False),
    ("가나 6천500억원 유상증자", "가나, 6,500억원 규모 증자", True), ("가나 1조5000억 투자", "가나, 1.5조원 투자", True),
    ("가나, 3분기 영업이익 905.01억원", "가나, 3Q 영업익 900억", True),
    ("가나, 3분기 영업익 240억", "가나, 3Q 누적 영업익 684억", True),              # two figures of one report
    ("가나, 3분기 매출 9.6조 최대", "가나 3분기 영업익 7560억", True),
    ("가나, 3분기 영업익 240억", "가나, 3분기 영업익 684억", False),
    ("가나, 3분기 순이익 240억", "가나, 3분기 순익 684억", False),
    ("가나, 3분기 영업이익 500억원 달성", "가나, 3분기 영업손실 500억…적자전환", False),
    ("가나 3분기 영업익 +500억", "가나 3분기 영업익 -500억", False),
    ("가나 6천5백억원 증자", "가나 6,500억원 증자", True), ("가나 6천5백억원 증자", "가나 9,000억원 증자", False),
    ("가나, 세종에 4.27조 투자", "가나, 세종에 4조 투자", True), ("가나, 5천억원 투자", "가나, 5500억원 투자", True),      # rounded or cut
    ("가나, 1조9196억원 수주", "가나, 약 2조원 수주", True), ("가나, 상금 1.4억원", "가나, 상금 1억4000만원", True),
    ("가나, 영업익 54억", "가나, 영업이익 53억", True), ("가나, 1.87조 공급계약", "가나, 1.88조 수주", True),
    ("가나, 4조 투자", "가나, 5조 투자", False), ("가나, 1.3천억원 공급", "가나, 1300억 공급", True),
    ("가나 3분기 영업손실 208억", "가나, 3분기 영업손 208억", True),
    ("가나, 160억원 규모 전환사채", "가나, 200억원 규모 전환사채", False), ("가나, 999.99억 증자", "가나, 1,999.99억 증자", False),
    ("가나, 3분기 호실적", "가나, 4분기 적자 전망", False), ("가나, 수주 80억달러", "가나, 80억 수주…6722억 규모", True)])
def test_what_code_lets_the_model_join(a, b, ok):
    assert news.may_join(a, b) is ok and news.may_join(b, a) is ok


def test_groups_of_one_story_are_joined_and_nothing_is_lost():
    titles = [T(t, i) for i, t in enumerate(BONUS)] + [T(OTHER, 9), T("한국피아이엠(주) 무상증자결정", 10, outlet="코스닥 공시")]
    stories = {t.id: (t.title, 0 if "증자" in t.title else 1) for t in titles}
    apart, got = news.select(titles, PIM), news.select(titles, PIM, stories=stories)
    assert len(apart.groups) == 6 and [len(g.titles) for g in got.groups] == [4, 1, 1]
    assert sorted(t.id for g in got.groups for t in g.titles) == sorted(t.id for t in titles)
    assert got.groups[2].disclosure                                       # a filing stays by itself
    assert len(news.select(titles, PIM, stories={k: ("다른 제목", s) for k, (_, s) in stories.items()}).groups) == 6


def test_a_refused_pair_stays_apart_inside_one_story():
    titles = [T("한국피아이엠, 새 공장 가동", 0), T("한국피아이엠 신공장 문 열어", 1), T("한국피아이엠 공장 특혜 의혹", 2)]
    got = news.select(titles, PIM, stories={t.id: (t.title, 0) for t in titles})
    assert [len(g.titles) for g in got.groups] == [2, 1]


# ---- what is asked and kept -------------------------------------------------------------------

def test_a_week_is_asked_once_and_again_when_it_changed():
    save([T(t, i) for i, t in enumerate(BONUS)] + [T("한국피아이엠, 연탄 나눔", 8), T(OTHER, 9, day=9)])
    model = Model("증자")
    got = ns.run([PIM], START, client=model)
    assert (got.status, got.weeks, got.weeks_waiting) == ("done", 1, 0)   # not the week with one group
    assert model.calls == [BONUS] and len({s for _, s in read().values()}) == 1
    assert ns.run([PIM], START, client=model).weeks == 0 and len(model.calls) == 1
    save([T(OTHER, 20, day=17)])
    assert ns.run([PIM], START, client=model).weeks == 1 and model.calls[1] == [*BONUS, OTHER]
    assert len({s for _, s in read().values()}) == 2
    assert read_stories("448900", task.TASK_VERSION, "another") == {}


def test_a_week_at_the_window_s_edge_is_whole():
    """2026-09-23 is a Wednesday: the Monday's title is read too, or the week would change every night."""
    day = dt.datetime(2026, 9, 21, 9, tzinfo=KST)
    save([kt.Title(kt.SOURCE, (day + dt.timedelta(days=d)).strftime("%Y%m%d%H%M%S") + "90000", day + dt.timedelta(days=d), "가나",
                   t, ("448900",)) for d, t in ((0, BONUS[0]), (2, OTHER))])
    model = Model()
    assert ns.run([PIM], START, client=model).weeks == 1 and len(model.calls[0]) == 2


def test_a_long_week_is_asked_in_parts_and_its_top_stories_together(monkeypatch):
    monkeypatch.setattr(task, "BATCH", 3)
    save([T(t, i) for i, t in enumerate([BONUS[0], OTHER, BONUS[1], BONUS[3]])])
    model = Model("증자")
    ns.run([PIM], START, client=model)
    assert [len(c) for c in model.calls] == [3, 3]                         # a part of one is not asked
    assert len(read()) == 4 and len({s for _, s in read().values()}) == 2


def test_an_unusable_answer_joins_nothing_and_a_dead_model_ends_the_run():
    save([T(t, i) for i, t in enumerate(BONUS)])
    assert ns.run([PIM], START, client=Model(fail=LlmUnavailable("no"))).status == "unavailable" and read() == {}
    model = Model(fail=LlmInvalid("x"))
    assert ns.run([PIM], START, client=model).status == "done" and len({s for _, s in read().values()}) == 4
    assert task.read({"events": [{"id": 0, "event": 1}, {"id": 0, "event": 1}]}, 2) is None


@pytest.mark.parametrize("why, status", [("cancelled", "cancelled"), ("deadline", "partial")])
def test_a_stop_leaves_the_week_waiting(why, status):
    save([T(t, i) for i, t in enumerate(BONUS)])
    model = Model()
    got = ns.run([PIM], START, client=model, stop=lambda: why)
    assert (got.status, got.weeks, got.weeks_waiting, model.calls) == (status, 0, 1, []) and read() == {}


def test_one_run_at_a_time():
    lock = news_labels.run_lock()
    assert lock.acquire()
    assert ns.run([], START, client=Model()).status == "unavailable"
    lock.release()


def test_stories_are_forgotten_with_their_titles_and_an_old_database_has_none():
    assert read() == {} and not os.path.exists(paths.NEWS_DB_FILE)
    save([T(t, i) for i, t in enumerate(BONUS)])
    ns.run([PIM], START, client=Model("증자"))
    with NewsStore() as store:
        store.purge(dt.datetime(2026, 12, 20, tzinfo=KST))                # the week's last day
        assert store.stories("448900", task.TASK_VERSION, "fake")
        store.purge(dt.datetime(2026, 12, 21, tzinfo=KST))
        assert store.stories("448900", task.TASK_VERSION, "fake") == {}
        store.conn.execute("DROP TABLE week_story")
    assert read() == {}


# ---- the page, the night, the sheet -------------------------------------------------------------

def test_the_page_joins_only_when_switched_on(monkeypatch):
    assert news_view.JOIN_BY_STORY                                        # user decision 2026-12-24
    monkeypatch.setattr(news_view, "kr_stock_names", lambda: {"448900": "한국피아이엠"})
    monkeypatch.setenv("NEXUS_LLM_MODEL", "fake")
    save([T(t, i) for i, t in enumerate(BONUS)])
    ns.run([PIM], START, client=Model("증자"))
    for on, sizes in ((False, [1, 1, 1, 1]), (True, [4])):
        monkeypatch.setattr(news_view, "JOIN_BY_STORY", on)
        week = news_view.stock_news("448900", now=dt.datetime(2026, 12, 22, 13))["weeks"][0]
        assert [g["count"] for g in week["groups"]] == sizes


@pytest.mark.parametrize("labels, asked", [("done", True), ("partial", False), ("unavailable", False)])
def test_the_night_asks_after_the_labels_are_done(monkeypatch, labels, asked):
    monkeypatch.setattr(news_sync, "stock_codes", lambda rows: ["448900"])
    monkeypatch.setattr(news_sync, "kr_stock_names", lambda: {"448900": "한국피아이엠"})
    monkeypatch.setattr(news_labels, "run", lambda c, s, stop, result: news_labels.LabelResult(labels))
    seen = []
    monkeypatch.setattr(ns, "run", lambda c, s, stop, result: seen.append(c) or result)
    got = news_sync.label_once([{}], threading.Event(), None, clock=lambda: dt.datetime(2026, 12, 22, 1, 5))
    assert got.status == labels and bool(seen) is asked


def test_the_sheet_lists_the_joins_the_page_would_make(tmp_path):
    save([T(t, i) for i, t in enumerate([*BONUS, OTHER])])
    ns.run([PIM], START, client=Model("증자"))
    path = str(tmp_path / "s.csv")
    with NewsStore() as store:
        assert ns.write_sheet(path, store, [PIM], START, "fake", 200) == (3, 3, 5, 2)
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert {r[4] for r in rows[1:]} == {BONUS[0]} and {r[5] for r in rows[1:]} == set(BONUS[1:])


# ---- code review/codex.md, gemini.md 2026-12-24 ----------------------------------------------------

def test_titles_of_different_amounts_are_never_one_group():
    a, b = T("한국피아이엠, 공급계약 100억원", 0), T("한국피아이엠, 공급계약 900억원", 1)
    for stories in (None, {t.id: (t.title, 0) for t in (a, b)}):
        assert len(news.select([a, b], PIM, stories=stories).groups) == 2
    same = [T("한국피아이엠, 세종에 4.27조 투자", 0), T("한국피아이엠, 세종에 4조 투자", 1)]
    assert len(news.select(same, PIM).groups) == 1


def test_a_story_looks_at_every_title_s_amount():
    titles = [T("한국피아이엠, 로봇 부품 대형 공급계약", 0), T("한국피아이엠, 로봇 부품 대형 공급계약 100억", 1),
              T("한국피아이엠, 900억 납품 따냈다", 2)]
    assert [len(g.titles) for g in news.select(titles, PIM).groups] == [2, 1]
    got = news.select(titles, PIM, stories={t.id: (t.title, 0) for t in titles})
    assert [len(g.titles) for g in got.groups] == [2, 1]


def _page(monkeypatch, titles):
    monkeypatch.setattr(news_view, "kr_stock_names", lambda: {"448900": "한국피아이엠"})
    save(titles)


@pytest.mark.parametrize("name, value", [("NEXUS_LLM_CTX", "bad"), ("NEXUS_LLM_URL", "http://example.com")])
def test_a_wrong_llm_setting_does_not_take_the_page_down(monkeypatch, name, value):
    _page(monkeypatch, [T(BONUS[0])])
    monkeypatch.setenv(name, value)
    assert news_view.stock_news("448900", now=dt.datetime(2026, 12, 22, 13))["status"] == "ok"
    for run in (news_labels.run, ns.run):                                 # nor leave the runs locked out
        with pytest.raises(ValueError):
            run([PIM], START)
        lock = news_labels.run_lock()
        assert lock.acquire()
        lock.release()


def test_the_window_s_first_week_is_joined_though_its_first_title_is_older(monkeypatch):
    def at(day, title, n):
        when = dt.datetime(2026, 9, day, 9, n, tzinfo=KST)
        return kt.Title(kt.SOURCE, when.strftime("%Y%m%d%H%M%S") + f"900{n:02d}", when, "가나", title, ("448900",))
    _page(monkeypatch, [at(21, BONUS[0], 0), at(24, BONUS[0] + " 발표", 1), at(24, BONUS[1], 2)])
    monkeypatch.setenv("NEXUS_LLM_MODEL", "fake")
    ns.run([PIM], START, client=Model("증자"))
    weeks = news_view.stock_news("448900", now=dt.datetime(2026, 12, 22, 13))["weeks"]
    assert [g["count"] for w in weeks for g in w["groups"]] == [2]


class Session:
    """Ollama that answers 500 with a title in it, or times out."""
    def __init__(self, on_post=None):
        self.posts, self.on_post = 0, on_post

    def post(self, *a, **k):
        self.posts += 1
        if self.on_post:
            self.on_post()
            raise requests.Timeout("slow")
        return SimpleNamespace(status_code=500, text="SECRET " + BONUS[0])


@pytest.mark.parametrize("run", [news_labels.run, ns.run])
def test_the_model_s_error_text_is_not_in_the_result(run):
    save([T("한국피아이엠의 하루"), T("한국피아이엠 신사옥 이야기", 1)])
    got = run([PIM], START, client=OllamaClient(Settings(), session=Session()))
    assert (got.status, got.error) == ("unavailable", "LlmUnavailable")   # /api/health shows it without a login


@pytest.mark.parametrize("run", [news_labels.run, ns.run])
@pytest.mark.parametrize("why, status", [("cancelled", "cancelled"), ("deadline", "partial")])
def test_a_request_is_not_tried_again_once_stopped(run, why, status):
    save([T("한국피아이엠의 하루"), T("한국피아이엠 신사옥 이야기", 1)])
    stopped = []
    session = Session(lambda: stopped.append(1))

    def stop():
        return why if stopped else ""
    got = run([PIM], START, stop=stop, client=OllamaClient(Settings(), session=session, stop=stop))
    assert (session.posts, got.status, got.error) == (1, status, why) and read(Settings().model) == {}


def test_turning_the_collection_off_during_the_pause_ends_the_walk():
    calls, off = [], []

    def fetch(code, cursor):
        calls.append(cursor)
        return kt.Page([T(OTHER)], 1)
    got = kt.collect("448900", START, kt.Progress(MARK), max_calls=2, fetch=fetch, sleep=lambda s: off.append(1),
                     stop=lambda: bool(off))
    assert len(calls) == 1 and got.status == "partial" and got.cursor == T(OTHER).received


def test_a_night_with_titles_left_is_not_tried_every_minute():
    clock, tries = [dt.datetime(2026, 12, 23, 1, 5)], []
    mark = dt.datetime(2026, 12, 23, 1, tzinfo=KST).isoformat()
    last = {"mark": mark, "status": "done", "started_at": mark, "ended_at": mark, "stocks": 1, "calls": 1, "new_titles": 1, "waiting": 0}
    state = NewsState(enabled=True, rows=lambda: [{"ticker": "448900"}], run=lambda *a: pytest.fail("collected"),
                      clock=lambda: clock[0], last_run=lambda: last,
                      label=lambda rows, cancel, result: tries.append(1) or news_labels.LabelResult("partial", waiting=1))
    for minutes, n in ((0, 1), (1, 1), (16, 2)):
        clock[0] = dt.datetime(2026, 12, 23, 1, 5) + dt.timedelta(minutes=minutes)
        state.tick()
        assert len(tries) == n


def test_an_answer_that_never_ends_is_cut():
    bodies = []

    class Endless:
        def post(self, url, json, **k):
            bodies.append(json)
            return SimpleNamespace(status_code=200, json=lambda: {"message": {"content": '{"events": [{"id": 0, "event": 1111'},
                                                                  "done_reason": "length"}, text="")
    save([T(BONUS[0]), T(OTHER, 1)])
    assert ns.run([PIM], START, client=OllamaClient(Settings(), session=Endless())).status == "done"
    assert bodies[0]["options"]["num_predict"] > 0 and len({s for _, s in read(Settings().model).values()}) == 2
    with pytest.raises(LlmInvalid):
        OllamaClient(Settings(think=None), session=Endless()).chat([], {"type": "object"})
    assert "num_predict" not in bodies[-1]["options"]                     # thinking may be long


def test_a_number_out_of_range_for_every_title_is_no_answer():
    """KT's week of 77 groups became two stories (2026-12-24): one 19-digit number for every title."""
    data = {"events": [{"id": i, "event": 1186723200000000000} for i in range(3)]}
    assert validate(data, task.schema(3)) and task.read(data, 3) is None
    assert task.read({"events": [{"id": i, "event": 1} for i in range(3)]}, 3) == [1, 1, 1]
