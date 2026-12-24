"""The local LLM's labels of news titles (docs/news_llm_plan.md 10.8): what is asked, what is kept, what a
label may fold, the night's step and the user's check. Made-up titles, a fake model."""
import csv
import datetime as dt
import importlib.util
import json
import os
import threading
from types import SimpleNamespace

import pytest

import paths
from data.news import kis_titles as kt
from data.news import sync as ns
from data.news.store import NewsStore, read_labels
from llm import news_labels as nl
from llm.client import LlmInvalid, LlmUnavailable, validate
from llm.tasks import news_label as task
from server.news_state import NewsState
from services import news, news_sync, news_view

KST = kt.KST
START = dt.datetime(2026, 9, 23, tzinfo=KST)
MARK = dt.datetime(2026, 12, 22, 1, tzinfo=KST)
AHN = news.Company("053800", "안랩")


def T(title, n=0, day=15, outlet="가나일보", code="053800"):
    at = dt.datetime(2026, 12, day, 9, 10, n, tzinfo=KST)
    return kt.Title(kt.SOURCE, at.strftime("%Y%m%d%H%M%S") + f"{int(code) % 1000:03d}{n:02d}", at, outlet, title, (code,))


def save(titles, code="053800"):
    with NewsStore() as store:
        store.save_page(store.open_span(code, START, MARK), titles, kt.Progress(START, "complete"))


class Model:
    """Labels by a word in the title, E otherwise."""
    model = "fake"

    def __init__(self, words=None, break_on=None):
        self.words, self.break_on, self.calls = words or {}, break_on, []

    def chat(self, messages, schema):
        rows = json.loads(messages[1]["content"])
        self.calls.append([r["제목"] for r in rows])
        if self.break_on and any(self.break_on in r["제목"] for r in rows):
            raise LlmInvalid("not JSON")
        data = {"labels": [{"id": r["id"], "label": next((v for k, v in self.words.items() if k in r["제목"]), "E")} for r in rows]}
        assert validate(data, schema) == []
        return SimpleNamespace(data=data)


# ---- what is asked and kept -------------------------------------------------------------------

def test_only_open_titles_are_asked_and_each_once():
    save([T("안랩, 디자인 어워드 석권"), T("안랩, 디자인 어워드 석권", 1, outlet="다라경제"), T("안랩, 공급계약 체결", 2),
          T("안랩, 연탄 나눔", 3), T("안랩 주가 급등", 4), T("단일판매ㆍ공급계약체결", 5, outlet="코스닥 공시"), T("안랩의 하루", 6),
          T("안랩, 3Q 영업익 100억", 7)])
    model = Model({"어워드": "N"})
    got = nl.run([AHN], START, client=model)
    assert (got.status, got.labelled, got.waiting) == ("done", 2, 0)
    assert model.calls == [["안랩, 디자인 어워드 석권", "안랩의 하루"]]          # no event, publicity, price talk or filing
    assert sorted(read_labels("053800", task.TASK_VERSION, "fake").values()) == ["E", "N", "N"]
    assert nl.run([AHN], START, client=model).labelled == 0 and len(model.calls) == 1
    assert read_labels("053800", task.TASK_VERSION + 1, "fake") == {}
    other = Model()
    other.model = "another"
    assert nl.run([AHN], START, client=other).labelled == 2       # another model reads them again


def test_an_unusable_answer_is_halved_and_a_single_title_given_up():
    save([T(f"안랩 이야기 {'가나다라마'[i]}", i) for i in range(5)])
    got = nl.run([AHN], START, client=Model({"이야기": "N"}, break_on="이야기 다"))
    assert got.status == "done" and sorted(read_labels("053800", task.TASK_VERSION, "fake").values()) == ["?", "N", "N", "N", "N"]


def test_an_answer_must_label_every_row_once():
    assert task.read({"labels": [{"id": 1, "label": "N"}, {"id": 0, "label": "E"}]}, 2) == ["E", "N"]
    assert task.read({"labels": [{"id": 0, "label": "N"}, {"id": 0, "label": "E"}]}, 2) is None
    assert task.read({"labels": [{"id": 0, "label": "N"}]}, 2) is None


def test_a_dead_model_and_the_end_of_the_night_keep_what_was_labelled(monkeypatch):
    monkeypatch.setattr(task, "BATCH", 1)
    save([T(f"안랩 이야기 {'가나다'[i]}", i) for i in range(3)])
    asked = []
    got = nl.run([AHN], START, client=Model(), stop=lambda: asked.append(1) or ("deadline" if len(asked) > 1 else ""))
    assert (got.status, got.labelled, got.waiting) == ("partial", 1, 2)

    class Dead(Model):
        def chat(self, messages, schema):
            raise LlmUnavailable("no answer")
    got = nl.run([AHN], START, client=Dead())
    assert (got.status, got.labelled, got.waiting) == ("unavailable", 0, 2) and len(read_labels("053800", task.TASK_VERSION, "fake")) == 1


def test_a_changed_or_forgotten_title_loses_its_label():
    save([T("안랩의 하루"), T("안랩의 이틀", 1)])
    nl.run([AHN], START, client=Model())
    save([T("안랩의 하루, 다시")])
    assert list(read_labels("053800", task.TASK_VERSION, "fake")) == [T("안랩의 이틀", 1).id]
    with NewsStore() as store:
        store.purge(MARK)
    assert read_labels("053800", task.TASK_VERSION, "fake") == {}


def test_reading_labels_makes_nothing_and_takes_an_older_database():
    assert read_labels("053800", task.TASK_VERSION, "fake") == {} and not os.path.exists(paths.NEWS_DB_FILE)
    with NewsStore() as store:
        store.conn.execute("DROP TABLE title_label")
    assert read_labels("053800", task.TASK_VERSION, "fake") == {}


# ---- code review/codex.md 2026-12-22 R11, R12, R13 ---------------------------------------------

@pytest.mark.parametrize("why, status", [("cancelled", "cancelled"), ("deadline", "partial")])
def test_a_stop_ends_the_halving_too_and_leaves_the_batch_waiting(why, status):
    save([T(f"안랩 이야기 {'가나다라마'[i]}", i) for i in range(5)])
    model = Model(break_on="이야기")
    got = nl.run([AHN], START, client=model, stop=lambda: why if model.calls else "")
    assert len(model.calls) == 1 and (got.status, got.error, got.labelled, got.waiting) == (status, why, 0, 5)
    assert read_labels("053800", task.TASK_VERSION, "fake") == {}
    assert nl.run([AHN], START, client=Model()).labelled == 5


def test_a_title_reworded_while_the_model_reads_it_is_asked_again():
    save([T("안랩의 하루"), T("안랩의 이틀", 1)])

    class Slow(Model):
        def chat(self, messages, schema):
            if not self.calls:
                save([T("안랩의 하루, 다시")])
            return super().chat(messages, schema)
    model = Slow({"하루": "N"})
    got = nl.run([AHN], START, client=model)
    assert (got.status, got.labelled, got.waiting) == ("partial", 1, 1)
    assert read_labels("053800", task.TASK_VERSION, "fake") == {T("", 1).id: "E"}
    got = nl.run([AHN], START, client=model)
    assert got.status == "done" and model.calls[1] == ["안랩의 하루, 다시"]
    assert read_labels("053800", task.TASK_VERSION, "fake") == {T("").id: "N", T("", 1).id: "E"}


def test_another_model_s_labels_are_not_read():
    save([T("안랩의 하루"), T("안랩의 이틀", 1)])
    nl.run([AHN], START, client=Model())
    with NewsStore() as store:
        t = T("안랩의 하루")
        store.save_labels([("053800", t.source, t.id, t.title, "N")], task.TASK_VERSION, "new")
    assert read_labels("053800", task.TASK_VERSION, "new") == {t.id: "N"}
    assert read_labels("053800", task.TASK_VERSION, "fake") == {T("", 1).id: "E"}


# ---- what a label may do ----------------------------------------------------------------------

def test_a_label_folds_but_never_an_event_nor_a_story_with_one():
    award, order = T("안랩, 디자인 어워드 석권"), T("안랩, 디자인 어워드 석권…공급계약도", 1)
    labels = {award.id: "N", order.id: "N"}
    assert news.fold_group(news.Group([award], False), AHN, labels) == "홍보"
    assert news.fold_group(news.Group([award], False), AHN) == ""
    assert news.fold_group(news.Group([order], False), AHN, labels) == ""
    assert news.fold_group(news.Group([award, order], False), AHN, labels) == ""
    assert [news.fold_group(news.Group([award], False), AHN, {award.id: k}) for k in "EOIB?"] == ["", "타사", "IR", "의견", ""]
    assert news.fold_group(news.Group([award], True), AHN, labels) == ""


@pytest.mark.parametrize("title, folds", [
    ("안랩, 새 보안 앱 출시", "N"),                     # a launch may be publicity, but no market talk
    ("안랩, 경주시에 현수막 200장 공급", "N"),
    ("안랩, 50억 공급계약 체결", ""),
    ("안랩, 상장폐지 심사", ""),
    ("안랩, 코스닥150 편입", ""), ("MSCI 정기 리뷰, 안랩 비중 확대", ""),
    ("안랩 3Q 수익성 개선", ""), ("안랩 참사 대책위 출범", ""),
    ("안랩의 하루", "NOIB")])
def test_what_a_label_may_fold(title, folds):
    t = T(title)
    got = "".join(k for k in "ENOIB?" if news.fold_group(news.Group([t], False), AHN, {t.id: k}))
    assert got == folds and news.is_open(t, AHN) == bool(folds)


def test_the_company_s_own_name_is_no_event():
    ipark, t = news.Company("294870", "IPARK현대산업개발"), T("IPARK현대산업개발, 브랜드 새 단장", code="294870")
    assert news.fold_group(news.Group([t], False), ipark, {t.id: "B"}) == "의견"


def test_the_page_uses_the_labels_only_when_switched_on(monkeypatch):
    monkeypatch.setattr(news_view, "kr_stock_names", lambda: {"053800": "안랩"})
    save([T("안랩, 디자인 어워드 석권"), T("안랩의 하루", 1)])
    nl.run([AHN], START, client=Model({"어워드": "N"}))
    now = dt.datetime(2026, 12, 22, 13)
    for on, model, groups in ((False, "fake", 2), (True, "fake", 1), (True, "another", 2)):      # the model in use only
        monkeypatch.setattr(news_view, "FOLD_BY_LABEL", on)
        monkeypatch.setenv("NEXUS_LLM_MODEL", model)
        assert len(news_view.stock_news("053800", now=now)["weeks"][0]["groups"]) == groups


# ---- the night --------------------------------------------------------------------------------

def _state(label, status="done"):
    clock, last = [dt.datetime(2026, 12, 23, 1, 5)], [None]

    def run(rows, cancel):
        mark = dt.datetime(2026, 12, 23, 1, tzinfo=KST)
        last[0] = {"mark": mark.isoformat(), "status": status, "started_at": mark.isoformat(), "ended_at": mark.isoformat(),
                   "stocks": 1, "calls": 1, "new_titles": 1, "waiting": 0}
        return ns.SyncResult(status)
    state = NewsState(enabled=True, rows=lambda: [{"ticker": "053800"}], run=run, clock=lambda: clock[0],
                      last_run=lambda: last[0], label=label)
    return state, clock


def test_the_titles_are_labelled_once_after_the_night_s_collection():
    seen = []

    def label(rows, cancel, result):
        seen.append((state.notice()["running"], state.notice()["labels"]["running"], state.is_running()))
        result.status = "done"
        return result
    state, clock = _state(label)
    state.tick()
    state.tick()
    assert seen == [(False, True, True)] and not state.is_running() and state.health()["labels"]["status"] == "done"
    clock[0] = dt.datetime(2026, 12, 23, 9)
    state.tick()
    assert len(seen) == 1


def test_a_collection_that_was_stopped_is_not_labelled_yet():
    state, _ = _state(lambda *a: pytest.fail("asked"), status="stopped")
    state.tick()
    assert state.health()["labels"] is None


@pytest.mark.parametrize("fails", ["unavailable", "raises"])
def test_a_model_that_fails_is_tried_again_after_a_quarter_of_an_hour(fails):
    tries = []

    def label(rows, cancel, result):
        tries.append(1)
        if fails == "raises":
            raise RuntimeError("boom")
        result.status = "unavailable"
        return result
    state, clock = _state(label)
    state.tick()
    state.tick()
    assert len(tries) == 1 and state.health()["labels"]["status"] in ("unavailable", "failed")
    clock[0] += dt.timedelta(minutes=16)
    state.tick()
    assert len(tries) == 2


def test_turning_it_off_ends_the_labelling():
    started, got = threading.Event(), []

    def label(rows, cancel, result):
        started.set()
        got.append(cancel.wait(10))
        result.status = "cancelled"
        return result
    state, _ = _state(label)
    worker = threading.Thread(target=state.tick)
    worker.start()
    assert started.wait(10) and state.set_enabled(False)
    worker.join(10)
    assert got == [True] and not state.is_running()


def test_the_night_s_step_names_the_stocks_and_ends_at_six(monkeypatch):
    got = {}
    monkeypatch.setattr(news_sync, "stock_codes", lambda rows: ["053800"])
    monkeypatch.setattr(news_sync, "kr_stock_names", lambda: {"053800": "안랩", "123450": "안랩스"})
    monkeypatch.setattr(nl, "run", lambda companies, start, **kw: got.update(kw, companies=companies, start=start)
                        or nl.LabelResult("partial"))
    clock, cancel = [dt.datetime(2026, 12, 22, 1, 5)], threading.Event()
    news_sync.label_once([{}], cancel, nl.LabelResult(), clock=lambda: clock[0])
    assert got["companies"] == [news.Company("053800", "안랩", ("안랩스",))] and got["start"] == START
    assert got["stop"]() == ""
    clock[0] = dt.datetime(2026, 12, 22, 6)
    assert got["stop"]() == "deadline"
    monkeypatch.setattr(news_sync, "kr_stock_names", dict)
    with pytest.raises(RuntimeError):
        news_sync.label_once([{}], cancel, nl.LabelResult(), clock=lambda: dt.datetime(2026, 12, 22, 1, 5))


# ---- the user's check -------------------------------------------------------------------------

def _tool():
    spec = importlib.util.spec_from_file_location("news_labels_tool", os.path.join(os.path.dirname(__file__), "..", "..", "tools", "news_labels.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def test_a_marked_sheet_is_scored(tmp_path):
    save([T("안랩, 디자인 어워드 석권"), T("안랩의 하루", 1), T("안랩 신사업 윤곽", 2), T("안랩, 공급계약 체결", 3), T("안랩, 연탄 나눔", 4)])
    nl.run([AHN], START, client=Model({"어워드": "N", "신사업": "B"}))
    path = str(tmp_path / "sheet.csv")
    with NewsStore() as store:
        assert nl.write_sheet(path, store, [AHN], START, MARK, 300) == 4        # the folded one is not shown anyway
        with pytest.raises(ValueError):
            nl.score(path, store, [AHN], lambda c: {})
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        assert "N" not in {c for r in rows for c in r}
        marks = {"안랩, 디자인 어워드 석권": "X", "안랩의 하루": "x", "안랩 신사업 윤곽": "!", "안랩, 공급계약 체결": "!"}
        for r in rows[1:]:
            r[0] = marks[r[5]]
        with open(path, "w", encoding="cp949", newline="") as f:                 # as Excel saves it
            csv.writer(f).writerows(rows)
        s = nl.score(path, store, [AHN], lambda c: read_labels(c, task.TASK_VERSION, "fake"))
        assert (s.rows, s.vital, s.useless, s.folded_useless, s.unlabelled) == (4, 2, 2, 1, 0)
        assert s.hidden_vital == ["안랩: 안랩 신사업 윤곽 (의견)"] and s.missed == ["안랩: 안랩의 하루"]
        assert nl.score(path, store, [AHN], lambda c: {}).unlabelled == 3
    text = _tool()._score_text(s)
    assert "1/2 = 50.0%" in text and "기준 미달" in text


def _sheet(path, marks):
    """A filled sheet of (mark, title) rows."""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(nl.SHEET_FIELDS)
        out.writerows([m, "A053800", "안랩", "", "", t.title, "id:" + t.id] for m, t in marks)


def test_a_sheet_that_lost_or_changed_a_row_gives_no_verdict(tmp_path):
    """code review/codex.md 2026-12-22 R10: without its wrongly folded row the sheet passed."""
    wrong, right, useless = T("안랩의 하루", day=1), T("안랩의 이틀", 1), T("안랩의 사흘", 2)
    save([wrong, right, useless])
    path, labels = str(tmp_path / "sheet.csv"), {wrong.id: "N", right.id: "E", useless.id: "N"}
    _sheet(path, [("!", wrong), ("\uff01", right), ("x", useless)])

    def scored():
        with NewsStore() as store:
            s = nl.score(path, store, [AHN], lambda c: labels)
        return s, _tool()._score_text(s)
    s, text = scored()
    assert (s.rows, s.vital, len(s.hidden_vital), s.missing, s.changed) == (3, 2, 1, 0, 0) and "기준 미달" in text
    save([T("안랩, 전혀 다른 이야기", day=1)])
    s, text = scored()
    assert (s.rows, s.missing, s.changed) == (2, 0, 1) and "판정 보류" in text and "기준 통과" not in text
    with NewsStore() as store:
        store.purge(dt.datetime(2026, 12, 10, tzinfo=KST))
    s, text = scored()
    assert (s.rows, s.missing, s.changed) == (2, 1, 0) and "판정 보류" in text and "기준 통과" not in text


def test_the_tool_scores_a_sheet_older_than_the_window(tmp_path, monkeypatch, capsys):
    old, useless = T("안랩의 하루", day=1), T("안랩의 이틀", 1)
    save([old, useless])
    nl.run([AHN], START, client=Model({"안랩": "N"}))
    path, tool = str(tmp_path / "sheet.csv"), _tool()
    _sheet(path, [("!", old), ("x", useless)])
    monkeypatch.setenv("NEXUS_LLM_MODEL", "fake")
    monkeypatch.setattr(tool, "kr_stock_names", lambda: {"053800": "안랩"})
    monkeypatch.setattr(tool, "now_kst", lambda: dt.datetime(2027, 3, 10, 12))         # window from 2026-12-11
    monkeypatch.setattr("sys.argv", ["news_labels.py", "score", path])
    assert tool.main() == 0
    out = capsys.readouterr().out
    assert "모델 fake" in out and "중요한 기사를 접음: 1/1" in out and "기준 미달" in out
