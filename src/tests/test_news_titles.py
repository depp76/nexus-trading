"""data.news (docs/news_llm_plan.md 4.2-4.3): KIS's title replies judged row by row, the walk back in
time and the pilot's database. Made-up replies only; KIS is never called."""
from datetime import datetime, timedelta

import pytest

from data.collectors import kis
from data.news import kis_titles as kt
from data.news.pilot_store import PilotStore

END = datetime(2026, 12, 22, 10, 0, 0, tzinfo=kt.KST)
START = datetime(2026, 9, 23, tzinfo=kt.KST)


def row(rid, at, title="안랩, 공급계약 체결", outlet="가나일보", codes=("053800",)):
    out = {"cntt_usiq_srno": rid, "data_dt": at.strftime("%Y%m%d"), "data_tm": at.strftime("%H%M%S"),
           "hts_pbnt_titl_cntt": title, "dorg": outlet}
    out.update({f"iscd{i}": (codes[i - 1] if i <= len(codes) else "") for i in range(1, 11)})
    return out


def reply(rows):
    return {"rt_cd": "0", "msg_cd": "MCA00000", "msg1": "ok", "output": rows}


class FakeKis:
    """Serves `rows` as KIS does: at most 40 at or before the time asked for, newest first."""

    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda r: (r["data_dt"], r["data_tm"]), reverse=True)
        self.asked = []

    def __call__(self, code, until):
        self.asked.append(until)
        key = (until.strftime("%Y%m%d"), until.strftime("%H%M%S"))
        return kt.parse_page(reply([r for r in self.rows if (r["data_dt"], r["data_tm"]) <= key][:40]))


def walk(fetch, max_calls=100, progress=None, seen=()):
    got = []
    p = kt.collect("053800", START, progress or kt.Progress(END), max_calls=max_calls, fetch=fetch, seen=seen,
                   on_page=lambda new, _p: got.extend(new), sleep=lambda s: None)
    return p, got


def spread(n, step=timedelta(hours=5)):
    return [row(f"id{i}", END - step * i) for i in range(n)]


# ---- one reply ------------------------------------------------------------------------------

def test_a_row_becomes_a_title_in_korean_time():
    page = kt.parse_page(reply([row("7", END, "  안랩,  수주 ", codes=("053800", "005930"))]))
    (t,) = page.titles
    assert (t.id, t.at, t.title, t.outlet, t.codes) == ("7", END, "안랩, 수주", "가나일보", ("053800", "005930"))


@pytest.mark.parametrize("payload", [
    {"rt_cd": "1", "msg_cd": "X", "msg1": "no", "output": []},
    {"rt_cd": "0"},
    {"rt_cd": "0", "output": {}},
    {"output": []},
    [],
])
def test_http_200_with_an_error_or_no_list_is_a_failure(payload):
    with pytest.raises(kt.BadReply):
        kt.parse_page(payload)


def test_an_empty_list_is_a_normal_answer():
    assert kt.parse_page(reply([])).titles == []


def test_a_bad_row_is_counted_and_a_page_of_them_is_refused():
    bad = row("", END)
    page = kt.parse_page(reply([bad, row("1", END), {**row("2", END), "data_tm": "9"}, "x"]))
    assert [t.id for t in page.titles] == ["1"]
    assert page.dropped == ["no id", "no date", "not an object"]
    with pytest.raises(kt.BadReply):
        kt.parse_page(reply([bad, bad]))


# ---- the walk back --------------------------------------------------------------------------

def test_the_walk_gets_every_title_once_down_to_the_start():
    rows = spread(500)
    p, got = walk(FakeKis(rows))
    wanted = {r["cntt_usiq_srno"] for i, r in enumerate(rows) if END - timedelta(hours=5) * i >= START}
    assert p.status == "complete" and not p.error and not p.gaps
    assert len(got) == len(wanted) and {t.id for t in got} == wanted


def test_a_spent_budget_leaves_the_rest_for_the_next_run():
    fake = FakeKis(spread(500))
    p, first = walk(fake, max_calls=3)
    assert (p.status, p.calls) == ("partial", 3)
    p, second = walk(fake, progress=p, seen={t.id for t in first})
    assert p.status == "complete"
    assert not {t.id for t in first} & {t.id for t in second}
    assert len(first) + len(second) == len(walk(fake)[1])


def test_the_provider_having_nothing_older_is_asked_twice():
    fake = FakeKis(spread(5))
    p, got = walk(fake)
    assert p.status == "provider_end" and len(got) == 5
    assert fake.asked[-1] == fake.asked[-2]
    empty = FakeKis([])
    assert walk(empty)[0].status == "provider_end" and len(empty.asked) == 2


def test_more_than_a_page_in_one_second_is_a_recorded_gap():
    at = END - timedelta(days=1)
    rows = [row(f"s{i}", at) for i in range(45)] + [row("old", at - timedelta(days=100))]
    p, got = walk(FakeKis(rows))
    assert p.status == "complete"
    assert p.gaps == [at.isoformat()] and len(got) == 40


def test_exactly_the_titles_of_one_second_across_pages_are_kept():
    at = END - timedelta(days=1)
    rows = [row(f"n{i}", at + timedelta(minutes=i)) for i in range(1, 31)] + [row(f"s{i}", at) for i in range(30)]
    p, got = walk(FakeKis(rows))
    assert len(got) == 60 and not p.gaps


def test_a_failure_keeps_the_place():
    fake = FakeKis(spread(500))
    calls = []

    def flaky(code, until):
        calls.append(until)
        if len(calls) == 3:
            raise kt.BadReply("KIS error")
        return fake(code, until)
    p, got = walk(flaky)
    assert p.status == "partial" and "KIS error" in p.error
    assert p.cursor == min(t.at for t in got)
    assert walk(fake, progress=p)[0].status == "complete"


def test_a_reply_that_ignores_the_time_asked_for_stops_the_walk():
    p, _ = walk(lambda code, until: kt.parse_page(reply(spread(1))),
                progress=kt.Progress(END - timedelta(days=3)))
    assert p.status == "partial" and "after the time asked" in p.error


def test_an_edited_title_shown_later_neither_stops_nor_skips():
    """KIS cuts by the time in the id; the shown time of an edited article is later (live, 2026-12-22)."""
    rows = [row((END - timedelta(hours=5) * i).strftime("%Y%m%d%H%M%S") + f"{i:05d}", END - timedelta(hours=5) * i)
            for i in range(200)]
    for i in (39, 50, 100):                       # one of them the last of a page
        shown = END - timedelta(hours=5) * i + timedelta(hours=9)
        rows[i] = {**rows[i], "data_dt": shown.strftime("%Y%m%d"), "data_tm": shown.strftime("%H%M%S")}

    def fetch(code, until):
        key = until.strftime("%Y%m%d%H%M%S")
        return kt.parse_page(reply([r for r in rows if r["cntt_usiq_srno"][:14] <= key][:40]))
    p, got = walk(fetch)
    assert not p.error and not p.gaps and len(got) == 200


def test_the_rate_limit_ends_the_session():
    def limited(code, until):
        raise kt.RateLimited("over")
    with pytest.raises(kt.RateLimited):
        walk(limited)


# ---- the request ----------------------------------------------------------------------------

class _Resp:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        pass


def test_nothing_is_asked_before_the_terms_are_confirmed(monkeypatch):
    monkeypatch.setattr(kis, "_kis_get", lambda *a, **k: pytest.fail("KIS was called"))
    with pytest.raises(kt.NewsNotAllowed):
        kt.fetch_page("053800", END)
    monkeypatch.setenv("NEXUS_NEWS_KIS", "0")
    with pytest.raises(kt.NewsNotAllowed):
        kt.fetch_page("053800", END)


def test_the_request_and_the_rate_limit(monkeypatch):
    monkeypatch.setenv("NEXUS_NEWS_KIS", "1")
    asked = []
    body = reply([row("1", END)])
    monkeypatch.setattr(kis, "_kis_get", lambda path, tr, params, timeout: asked.append((tr, params)) or _Resp(body))
    assert [t.id for t in kt.fetch_page("053800", END).titles] == ["1"]
    tr, params = asked[0]
    assert tr == "FHKST01011800" and params["FID_INPUT_ISCD"] == "053800"
    assert (params["FID_INPUT_DATE_1"], params["FID_INPUT_HOUR_1"]) == ("0020261222", "0000100000")
    body = {"rt_cd": "1", "msg_cd": "EGW00201"}
    with pytest.raises(kt.RateLimited):
        kt.fetch_page("053800", END)


# ---- the pilot's database -------------------------------------------------------------------

def test_a_page_and_its_place_are_kept_and_the_window_stays(tmp_path):
    path = str(tmp_path / "p" / "titles.db")
    store = PilotStore(path)
    store.add_stock("053800", "안랩", ["안랩블록"], START, END)
    p, _ = kt.Progress(END), None
    kt.collect("053800", START, p, max_calls=2, fetch=FakeKis(spread(500)), sleep=lambda s: None,
               on_page=lambda new, pr: store.save_page("053800", new, pr))
    store.close()
    store = PilotStore(path)
    store.add_stock("053800", "다른 이름", [], END, END)
    (s,) = store.stocks()
    assert (s.name, s.longer_names, s.start, s.end) == ("안랩", ["안랩블록"], START, END)
    assert (s.progress.cursor, s.progress.calls, s.progress.status) == (p.cursor, 2, "partial")
    titles = store.titles("053800")
    assert len(titles) == 79 and titles == sorted(titles, key=lambda t: t.at)
    assert titles[-1].at == END and titles[-1].at.utcoffset() == timedelta(hours=9)
    store.save_page("053800", titles[:3], p)              # the same titles again
    assert len(store.titles("053800")) == 79
    store.close()
