"""The nightly news-title collection (docs/news_llm_plan.md 4.2, 6, 10 step 3): news.db, one night's run,
its schedule and the server's loop. Made-up titles; KIS is never called."""
import asyncio
import datetime as dt
import gzip
import os
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import app_settings
import paths
from data.collectors import kis
from data.news import kis_titles as kt
from data.news import sync as ns
from data.news.pilot_store import PilotStore
from data.news.store import NewsStore
from server.news_state import NewsState
from services import backup
from services import news_sync as svc

KST = kt.KST
MARK = dt.datetime(2026, 12, 23, 1, tzinfo=KST)
START = dt.datetime(2026, 9, 24, tzinfo=KST)
KEEP = dt.datetime(2026, 6, 23, tzinfo=KST)


class Feed:
    """KIS over a list of titles per stock: at most 40 received at or before the time asked for."""

    def __init__(self, **stocks):
        self.stocks = stocks
        self.asked = []
        self.fail: dict = {}

    def __call__(self, code, until):
        self.asked.append((code, until))
        if code in self.fail:
            raise self.fail[code]
        rows = sorted((t for t in self.stocks.get("s" + code, []) if t.received <= until), key=lambda t: t.id, reverse=True)
        return kt.Page(rows[:40], len(rows[:40]))


def T(at, n=0, title="안랩, 계약 체결"):
    return kt.Title(kt.SOURCE, at.strftime("%Y%m%d%H%M%S") + f"{n:05d}", at, "가나일보", title, ("053800",))


def series(count, end=MARK, step=dt.timedelta(hours=6)):
    return [T(end - step * (i + 1), i) for i in range(count)]


def night(feed, codes=("053800",), mark=MARK, start=START, **kw):
    return ns.run_sync(codes, mark=mark, window_start=start, keep_from=KEEP, fetch=feed, sleep=lambda s: None, **kw)


def stored(code="053800", start=START):
    with NewsStore() as s:
        return s.titles(code, start)


# ---- one night ------------------------------------------------------------------------------

def test_the_first_night_takes_the_window_and_the_next_only_a_day():
    feed = Feed(s053800=series(600))
    r = night(feed)
    wanted = {t.id for t in feed.stocks["s053800"] if t.received >= START}
    assert (r.status, r.stocks, r.new, r.waiting) == ("done", 1, len(wanted), 0)
    assert {t.id for t in stored()} == wanted
    later = MARK + dt.timedelta(days=1)
    feed.stocks["s053800"] += [T(MARK + dt.timedelta(hours=2), 9)]
    feed.asked.clear()
    r = night(feed, mark=later)
    assert (r.status, r.new, r.calls) == ("done", 1, 1)
    with NewsStore() as s:
        assert [(p.start, p.end) for p in s.spans("053800")] == [(START, MARK), (MARK - dt.timedelta(days=1), later)]


def test_a_busy_stock_does_not_hold_the_others_back(monkeypatch):
    monkeypatch.setattr(ns, "FIRST_CALLS", 2)
    monkeypatch.setattr(ns, "STOCK_CALLS", 5)
    feed = Feed(s005930=series(2000, step=dt.timedelta(minutes=20)), s053800=series(30))
    r = night(feed, ("005930", "053800"))
    assert [c for c, _ in feed.asked[:3]] == ["005930", "005930", "053800"]
    assert (r.status, r.waiting, r.stocks) == ("partial", 1, 2)
    assert sum(c == "005930" for c, _ in feed.asked) == 5
    # The next night: the new day first, then the backlog from where it stood.
    feed.stocks["s005930"].append(T(MARK + dt.timedelta(hours=1), 7))
    seen = {t.id for t in stored("005930")}
    monkeypatch.setattr(ns, "STOCK_CALLS", 400)
    r = night(feed, ("005930", "053800"), mark=MARK + dt.timedelta(days=1))
    assert (r.status, r.waiting) == ("done", 0)
    assert {t.id for t in stored("005930")} == {t.id for t in feed.stocks["s005930"] if t.received >= START} > seen


def test_the_backlog_keeps_the_callers_order(monkeypatch):
    monkeypatch.setattr(ns, "FIRST_CALLS", 1)
    feed = Feed(s053800=series(100), s000020=series(100))
    night(feed, ("053800", "000020"))
    assert list(dict.fromkeys(c for c, _ in feed.asked[2:])) == ["053800", "000020"]


def test_a_failed_stock_is_left_for_the_next_night_and_then_taken():
    feed = Feed(s005930=series(10), s053800=series(10))
    feed.fail["005930"] = kt.BadReply("KIS error")
    r = night(feed, ("005930", "053800"))
    assert (r.status, r.waiting, r.new) == ("partial", 1, 10)
    assert sum(c == "005930" for c, _ in feed.asked) == 1
    feed.fail.clear()
    r = night(feed, ("005930", "053800"), mark=MARK + dt.timedelta(days=1))
    assert (r.status, r.waiting) == ("done", 0) and len(stored("005930")) == 10


def test_failures_in_a_row_and_the_rate_limit_end_the_night():
    codes = [f"{i:05d}0" for i in range(1, 20)]
    feed = Feed()
    feed.fail = {c: kt.BadReply("down") for c in codes}
    r = night(feed, codes)
    assert r.status == "stopped" and len(feed.asked) == ns.ERRORS_TO_STOP and "in a row" in r.error
    feed = Feed(s000010=series(100))
    feed.fail = {"000020": kt.RateLimited("over the limit")}
    r = night(feed, codes)                                # the same night, tried again
    assert r.status == "stopped" and feed.asked[-1][0] == "000020" and len(stored("000010")) == 100


def test_there_is_a_pause_between_stocks_too():
    waits = []
    ns.run_sync(["000010", "000020", "000030"], mark=MARK, window_start=START, keep_from=KEEP,
                fetch=Feed(s000010=[T(START - dt.timedelta(days=1))]), sleep=waits.append)
    # One call for the first; the other two are asked twice, KIS having nothing.
    assert waits == [kt.PAUSE_S] * 4


def test_the_deadline_and_the_shutdown_keep_what_was_got():
    feed = Feed(s053800=series(300))
    answers = iter(["", "", ""] + ["deadline"] * 50)
    r = night(feed, stop=lambda: next(answers))
    assert (r.status, r.error) == ("partial", "deadline") and 0 < r.calls < 8 and len(stored()) == r.new > 0
    assert night(feed, stop=lambda: "cancelled").status == "cancelled"
    assert night(feed).status == "done" and len(stored()) == 300


def test_nothing_is_asked_with_kis_off():
    feed = Feed()
    kis.disable_kis("a stand-in")
    try:
        assert night(feed).status == "disabled"
    finally:
        kis.disable_kis("")
    assert not feed.asked and not os.path.exists(paths.NEWS_DB_FILE)


def test_one_run_at_a_time():
    with ns._LOCK:
        assert night(Feed()).status == "skipped"


# ---- news.db --------------------------------------------------------------------------------

def test_a_changed_title_keeps_its_old_wording_and_old_titles_go():
    first = T(MARK - dt.timedelta(hours=3), title="안랩, 인수 검토")
    old = T(KEEP - dt.timedelta(days=1), 1)
    with NewsStore() as s:
        span = s.open_span("053800", KEEP - dt.timedelta(days=9), MARK)
        assert s.save_page(span, [first, old], span.progress) == 2
        changed = kt.Title(first.source, first.id, first.at + dt.timedelta(hours=1), first.outlet, "안랩, 인수 부인", ())
        assert s.save_page(span, [changed], span.progress) == 0
        assert [tuple(r) for r in s.conn.execute("SELECT id, title FROM title_version")] == [(first.id, first.title)]
        assert s.purge(KEEP) == 1
        assert [(t.title, t.at) for t in s.titles("053800", KEEP - dt.timedelta(days=30))] == [(changed.title, changed.at)]
        assert s.conn.execute("SELECT COUNT(*) FROM stock_title").fetchone()[0] == 1


def test_an_unfinished_span_wants_nothing_older_than_the_window():
    with NewsStore() as s:
        a = s.open_span("053800", START, MARK)
        a.progress.cursor = START + dt.timedelta(days=2)
        s.save_progress(a, a.progress)
        s.open_span("005930", START, MARK)
        s.clip(START + dt.timedelta(days=5))
        assert [p.code for p in s.unfinished()] == ["005930"]
        assert s.unfinished()[0].start == START + dt.timedelta(days=5)


def test_the_pilots_titles_are_taken_once_and_gone_on_with(tmp_path):
    path = str(tmp_path / "titles.db")
    feed = Feed(s053800=series(300))
    pilot = PilotStore(path)
    end = MARK - dt.timedelta(hours=14)
    pilot.add_stock("053800", "안랩", [], START, end)
    pilot.add_stock("005930", "삼성전자", [], START, end)       # never asked
    kt.collect("053800", START, kt.Progress(end), max_calls=3, fetch=feed, sleep=lambda s: None,
               on_page=lambda new, p: pilot.save_page("053800", new, p))
    had = len(pilot.titles("053800"))
    pilot.close()
    with NewsStore() as s:
        assert s.import_pilot(path) == (1, had)
        assert s.import_pilot(path) == (0, 0)
    r = night(feed)
    assert r.status == "done" and len(stored()) == 300 and r.new == 300 - had


# ---- the schedule ---------------------------------------------------------------------------

def at(h, m=0, day=23):
    return dt.datetime(2026, 12, day, h, m)


def ran(status, day=23, ended="01:10"):
    mark = dt.datetime(2026, 12, day, 1, tzinfo=KST)
    end = None if ended is None else dt.datetime.combine(mark.date(), dt.time.fromisoformat(ended), KST).isoformat()
    return {"mark": mark.astimezone(dt.UTC).isoformat(), "status": status, "started_at": mark.isoformat(), "ended_at": end}


@pytest.mark.parametrize("now,last,due", [
    (at(0, 59), None, False), (at(1), None, True), (at(5, 59), None, True), (at(6), None, False), (at(10), None, False),
    (at(1, 30), ran("done"), False), (at(1, 30), ran("partial"), False), (at(1), ran("done", day=22), True),
    (at(1, 20), ran("stopped"), False), (at(1, 25), ran("stopped"), True), (at(3), ran("cancelled"), True),
    (at(1, 11), ran("running", ended=None), True)])
def test_once_a_night_and_never_by_day(now, last, due):
    assert svc.is_due(now, last) is due


def test_the_stocks_marked_first_without_funds_and_preferred_shares(monkeypatch):
    rows = [{"ticker": "005930"}, {"ticker": "005935"}, {"ticker": "069500"}, {"ticker": "AAPL"}, {"ticker": "KS11", "is_index": True},
            {"ticker": "053800"}, {"ticker": "005930"}]
    monkeypatch.setattr(svc, "kr_fund_codes", lambda codes: SimpleNamespace(codes={"069500"}, complete=True))
    monkeypatch.setattr(svc, "load_highlights", lambda: {"053800": "Tg"})
    assert svc.stock_codes(rows) == ["053800", "005930"]
    assert svc.stock_codes([]) == []


def test_a_night_ends_at_six_and_asks_for_three_months(monkeypatch):
    got = {}
    monkeypatch.setattr(svc, "stock_codes", lambda rows: ["053800"])
    monkeypatch.setattr(svc, "run_news_sync", lambda codes, **kw: got.update(kw, codes=codes))
    clock = [at(1)]
    cancel = threading.Event()
    svc.run_once([{}], cancel, clock=lambda: clock[0])
    assert got["codes"] == ["053800"] and got["mark"] == MARK
    assert got["window_start"] == START and got["keep_from"] == KEEP
    assert got["stop"]() == ""
    clock[0] = at(6)
    assert got["stop"]() == "deadline"
    cancel.set()
    assert got["stop"]() == "cancelled"


# ---- the server -----------------------------------------------------------------------------

def test_on_unless_turned_off_and_the_choice_is_kept(monkeypatch):
    from server import news_state
    monkeypatch.setattr(news_state, "DEFAULT_ON", True)
    monkeypatch.setenv("NEXUS_NEWS_KIS", "0")              # the setting before 2026-12-22 says nothing any more
    s = NewsState()
    assert s.enabled and s.notice()["enabled"]
    assert s.set_enabled(False) and not s.enabled and not NewsState().enabled
    monkeypatch.setattr(app_settings, "_write", lambda values: False)
    assert not s.set_enabled(True) and not s.enabled       # not saved: nothing changed


def test_turning_it_off_ends_the_run_and_on_again_goes_on_that_night():
    clock, runs, started = [at(1, 5)], [], threading.Event()

    def run(rows, cancel):
        runs.append(cancel)
        started.set()
        return ns.SyncResult("cancelled" if len(runs) == 1 and cancel.wait(10) else "done")
    s = NewsState(enabled=True, rows=lambda: [{"ticker": "053800"}], run=run, clock=lambda: clock[0], last_run=lambda: None)
    worker = threading.Thread(target=s.tick)
    worker.start()
    assert started.wait(10) and s.notice()["running"]
    assert s.set_enabled(False)
    worker.join(10)
    assert not s.is_running()
    s.tick()
    assert len(runs) == 1
    assert s.set_enabled(True)
    s.tick()
    assert len(runs) == 2 and not runs[1].is_set()         # a cancel of its own
    s.stop()
    s.tick()
    assert len(runs) == 2


def test_the_page_turns_it_on_and_off():
    from starlette.testclient import TestClient

    from server.app import create_app
    from server.auth import Auth
    from server.state import UniverseState
    news = NewsState(enabled=True)
    client = TestClient(create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False, news=news))
    assert client.post("/api/news/collect", json={"on": False}).status_code == 401 and news.enabled
    client.post("/api/login", json={"password": "pw"})
    with client.websocket_connect("/ws") as ws:
        def heard():
            while (got := ws.receive_json())["type"] != "news":
                pass
            return got
        assert heard() == {"type": "news", "enabled": True, "running": False, "labels": None, "last_run": None, "error": ""}
        assert client.post("/api/news/collect", json={"on": False}).json()["enabled"] is False
        assert heard()["enabled"] is False       # every open page hears it
    assert not news.enabled and app_settings.get(app_settings.KEY_NEWS_COLLECT) is False
    assert client.post("/api/news/collect", json={}).status_code == 422
    with patch.object(app_settings, "_write", return_value=False):
        assert client.post("/api/news/collect", json={"on": True}).status_code == 500
    assert not news.enabled


def test_the_state_runs_once_a_night_when_the_universe_is_loaded():
    calls, last, rows = [], [None], [None]

    def run(given, cancel):
        calls.append(given)
        last[0] = ran("done")
        return ns.SyncResult("done")
    clock = [at(0, 30)]
    s = NewsState(enabled=True, rows=lambda: rows[0], run=run, clock=lambda: clock[0], last_run=lambda: last[0])
    s.tick()
    clock[0] = at(1, 5)
    s.tick()
    assert calls == []
    rows[0] = [{"ticker": "053800"}]
    s.tick()
    s.tick()
    assert calls == [rows[0]] and not s.is_running()
    NewsState(enabled=False, rows=lambda: rows[0], run=run, clock=lambda: clock[0], last_run=lambda: None).tick()
    assert len(calls) == 1


def test_a_try_that_leaves_no_run_is_not_repeated_every_minute():
    clock, tries = [at(1, 5)], []

    def state(run):
        tries.clear()
        return NewsState(enabled=True, rows=lambda: [{"ticker": "053800"}], run=run, clock=lambda: clock[0])

    def run(rows, cancel):
        tries.append(clock[0])
        return night(Feed())
    kis.disable_kis("a stand-in")
    try:
        s = state(run)
        for minute in range(5, 60):
            clock[0] = at(1, minute)
            s.tick()
        assert len(tries) == 1 and s.health()["error"] == "disabled"
        clock[0] = at(1, 0, day=24)                    # the next night asks again
        s.tick()
        assert len(tries) == 2
    finally:
        kis.disable_kis("")

    def broken(rows, cancel):
        tries.append(clock[0])
        raise RuntimeError("the listing is down")
    s = state(broken)
    for minute in range(31):
        clock[0] = at(1, minute)
        s.tick()
    assert tries == [at(1, 0), at(1, 15), at(1, 30)] and s.health()["error"] == "RuntimeError" and not s.is_running()


def test_the_health_line_reads_news_db_once_and_never_writes(monkeypatch):
    night(Feed(s053800=series(5)))
    monkeypatch.setattr(ns, "NewsStore", lambda *a: pytest.fail("news.db was opened to write"))
    reads = []
    s = NewsState(enabled=True, clock=lambda: at(10), last_run=lambda: reads.append(1) or svc.last_run())
    for _ in range(3):
        assert s.health()["last_run"]["new_titles"] == 5
    assert len(reads) == 1
    with open(paths.NEWS_DB_FILE, "wb") as f:
        f.write(b"not a database" * 100)
    broken = NewsState(enabled=True, clock=lambda: at(10)).health()
    assert broken["last_run"] is None and broken["error"] == "DatabaseError"


def test_the_health_line_says_the_switch_and_the_last_run():
    from starlette.testclient import TestClient

    from server.app import create_app
    from server.auth import Auth
    from server.state import UniverseState
    night(Feed(s053800=series(5)))
    auth = Auth(password="pw", secret="s")
    got = TestClient(create_app(UniverseState(("KOSPI",)), auth, start_loop=False)).get("/api/health").json()
    assert got["news"]["enabled"] is False and got["news"]["running"] is False and got["news"]["last_run"]["new_titles"] == 5


def test_the_loop_runs_it_and_the_shutdown_ends_it():
    from server import app as server_app
    from server.auth import Auth
    from server.dart_state import DartState
    from server.state import UniverseState
    started, ended = threading.Event(), []

    def run(rows, cancel):
        started.set()
        ended.append(cancel.wait(10))
        return ns.SyncResult("cancelled")
    news = NewsState(enabled=True, rows=lambda: [{"ticker": "053800"}], run=run, clock=lambda: at(1, 5), last_run=lambda: None)
    app = server_app.create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), news=news,
                                dart=DartState(enabled=False))

    async def soon(clock, now=None):
        await asyncio.sleep(0.02)

    async def serve():
        async with app.router.lifespan_context(app):
            assert await asyncio.to_thread(started.wait, 10)
    with patch("services.universe.load_universe", return_value=([{"ticker": "053800", "market": "KOSPI"}], [])), \
            patch("services.universe.refresh_quotes", return_value=""), \
            patch("services.universe.index_members", return_value={}), \
            patch.object(server_app, "sleep_to_next_minute", soon):
        asyncio.run(serve())
    assert ended == [True] and not news.is_running()


# ---- the weekly copy --------------------------------------------------------------------------

def test_news_db_is_copied_weekly_beside_dart_db():
    first = dt.datetime(2026, 12, 23, 4, 30, 1)
    assert not backup.news_backup_due(first) and backup.run_news_backup(first) is None
    night(Feed(s053800=series(5)))
    assert backup.news_backup_due(first)
    dest = backup.DailyBackup(backup=lambda now, keep: "daily").run(first)
    assert dest == "daily" and os.listdir(backup.ARCHIVE_DIR) == ["news_20261223_043001.db.gz"]
    assert not backup.news_backup_due(first + dt.timedelta(days=6))
    for week in range(1, 6):
        backup.run_news_backup(first + dt.timedelta(weeks=week))
    names = sorted(os.listdir(backup.ARCHIVE_DIR))
    assert len(names) == 4 and names[0] == "news_20270106_043001.db.gz"
    restored = os.path.join(os.path.dirname(backup.ARCHIVE_DIR), "restored.db")
    with gzip.open(os.path.join(backup.ARCHIVE_DIR, names[0]), "rb") as fin, open(restored, "wb") as fout:
        fout.write(fin.read())
    con = sqlite3.connect(restored)
    try:
        assert con.execute("SELECT COUNT(*) FROM title").fetchone()[0] == 5
    finally:
        con.close()
