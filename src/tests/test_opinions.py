"""The brokers' opinions: KIS's reply, its memory cache and the MA chart's 리포트 tab (docs/ui.md 8.238)."""
import datetime as dt
from types import SimpleNamespace

import polars as pl
import pytest

from data import opinions
from data.collectors import kis
from services import opinion_view as view

NOW = dt.datetime(2026, 12, 24, 13, 0)


def raw(day, broker="키움", target="270000", opinion="BUY", prev="BUY", close="175900"):
    return {"stck_bsop_date": day, "mbcr_name": broker, "hts_goal_prc": target, "invt_opnn": opinion, "invt_opnn_cls_code": "2",
            "rgbf_invt_opnn": prev, "rgbf_invt_opnn_cls_code": "3", "stck_prdy_clpr": close}


def row(day, broker="키움", target=100.0, opinion="BUY", prev="BUY", close=80.0):
    return {"date": day, "broker": broker, "opinion": opinion, "prev_opinion": prev, "target": target, "prev_close": close}


@pytest.fixture
def replies(monkeypatch):
    """KIS's answers in turn (a list of rows or an exception); returns the asked end dates."""
    asked, queue = [], []

    def get(path, tr_id, params, timeout, tr_cont=""):
        assert path.endswith("/invest-opinion") and tr_id == "FHKST663300C0"
        asked.append(params["FID_INPUT_DATE_2"])
        got = queue.pop(0)
        if isinstance(got, Exception):
            raise got
        body = got if isinstance(got, dict) else {"rt_cd": "0", "output": got}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)
    monkeypatch.setattr(kis, "_kis_get", get)
    return SimpleNamespace(asked=asked, queue=queue)


@pytest.fixture(autouse=True)
def _empty_cache():
    opinions._CACHE.clear()
    yield
    opinions._CACHE.clear()


def test_a_reply_is_read_and_a_target_of_zero_is_none(replies):
    replies.queue.append([raw("20261123", "한국투자", "0", "NotRated", "NotRated"), raw("20261214"), raw("bad"), raw("20261201", broker="")])
    got = kis.fetch_kis_opinions("005930", "20251224", "20261224")
    assert got == [{"date": "2026-12-14", "broker": "키움", "opinion": "BUY", "prev_opinion": "BUY", "target": 270000.0, "prev_close": 175900.0},
                   {"date": "2026-11-23", "broker": "한국투자", "opinion": "NotRated", "prev_opinion": "NotRated", "target": None, "prev_close": 175900.0}]
    assert replies.asked == ["0020261224"]


def test_a_full_reply_is_followed_from_its_oldest_day_without_repeats(replies):
    first = [raw("20261201", f"사{i}") for i in range(98)] + [raw("20260301", "가"), raw("20260301", "나")]
    replies.queue += [first, [raw("20260301", "가"), raw("20260301", "나"), raw("20260301", "다"), raw("20260105", "가")]]
    got = kis.fetch_kis_opinions("005930", "20251224", "20261224")
    assert replies.asked == ["0020261224", "0020260301"]
    assert len(got) == 102 and [r["broker"] for r in got[-4:]] == ["가", "나", "다", "가"]


def test_a_first_page_s_failure_raises_and_a_later_one_keeps_what_was_read(replies):
    replies.queue.append({"rt_cd": "1", "msg1": "no"})
    with pytest.raises(RuntimeError, match="no"):
        kis.fetch_kis_opinions("005930", "20251224", "20261224")
    replies.queue += [[raw("20261201", f"사{i}") for i in range(99)] + [raw("20260301")], RuntimeError("down")]
    assert len(kis.fetch_kis_opinions("005930", "20251224", "20261224")) == 100


def test_kis_is_asked_once_an_hour_and_an_old_answer_stands_in(monkeypatch):
    calls, clock = [], SimpleNamespace(t=1000.0)
    monkeypatch.setattr(opinions, "time", SimpleNamespace(monotonic=lambda: clock.t))

    def fetch(code, start, end):
        calls.append(code)
        if len(calls) == 2:
            raise RuntimeError("down")
        return [len(calls)]
    monkeypatch.setattr(kis, "fetch_kis_opinions", fetch)
    assert opinions.get_broker_opinions("005930").rows == opinions.get_broker_opinions("005930").rows == [1] and len(calls) == 1
    clock.t += opinions.KEEP_S
    assert opinions.get_broker_opinions("005930").rows == [1] and len(calls) == 2
    assert opinions.get_broker_opinions("005930").rows == [3]
    monkeypatch.setattr(opinions, "MAX_STOCKS", 1)
    opinions.get_broker_opinions("000660")
    assert list(opinions._CACHE) == ["000660"]


def test_without_an_answer_the_failure_is_raised(monkeypatch):
    monkeypatch.setattr(kis, "fetch_kis_opinions", lambda *a: (_ for _ in ()).throw(kis.KisDisabled("off")))
    with pytest.raises(kis.KisDisabled):
        opinions.get_broker_opinions("005930")


CLOSES = [("2026-10-01", 80.0), ("2026-12-01", 80.0)]


def test_a_target_is_compared_with_the_same_broker_s_one_before():
    rows = [row("2026-12-20", target=110.0), row("2026-12-19", "하나", 90.0), row("2026-12-10", target=None, opinion="NotRated"),
            row("2026-11-01", target=100.0, prev="Hold"), row("2026-10-20", "하나", 90.0, opinion="buy")]
    got = view.opinion_rows(rows, CLOSES, 100.0)
    assert [r["change"] and round(r["change"], 4) for r in got] == [0.1, 0, None, None, None]
    assert [r["upside"] and round(r["upside"], 4) for r in got] == [0.1, -0.1, None, 0, -0.1]
    assert [r["prev_opinion"] for r in got] == ["", "", "BUY", "Hold", ""]


def test_a_target_of_before_a_split_is_neither_compared_nor_averaged():
    # 5-for-1 between the two: that day's close was 400 where the adjusted series says 80.
    rows = [row("2026-12-20", target=100.0), row("2026-11-01", target=500.0, close=400.0), row("2026-10-20", target=400.0, close=400.0)]
    got = view.opinion_rows(rows, CLOSES, 100.0)
    assert [r["split"] for r in got] == [False, True, True]
    assert [r["change"] for r in got] == [None, 0.25, None] and got[1]["upside"] is None
    s = view.summary(got, "2026-09-25", 100.0)
    assert (s["brokers"], s["mean"], s["unknown"]) == (1, 100.0, 1)


def test_the_summary_takes_each_broker_s_newest_opinion_of_the_window():
    rows = [row("2026-12-20", "가", 120.0), row("2026-12-19", "나", 80.0), row("2026-12-18", "다", None), row("2026-12-01", "다", 300.0),
            row("2026-11-20", "라", 100.0), row("2026-10-10", "라", 100.0), row("2026-10-01", "가", 100.0), row("2026-09-30", "나", 100.0),
            row("2026-08-01", "마", 900.0)]
    s = view.summary(view.opinion_rows(rows, [], 80.0), "2026-09-25", 80.0)
    assert s == {"since": "2026-09-25", "brokers": 3, "mean": 100.0, "high": 120.0, "low": 80.0, "upside": 0.25,
                 "up": 1, "same": 1, "down": 1, "unknown": 0}
    assert view.summary([], "2026-09-25", None)["mean"] is None


@pytest.fixture
def sources(monkeypatch):
    s = SimpleNamespace(rows=[row("2026-12-14")], price={"005930": 80.0})
    monkeypatch.setattr(view, "kr_fund_codes", lambda codes: SimpleNamespace(codes={"069500"} & set(codes)))
    monkeypatch.setattr(view, "get_broker_opinions", lambda code: opinions.Opinions(s.rows, NOW))
    monkeypatch.setattr(view, "get_kr_prices", lambda codes: s.price)
    monkeypatch.setattr(view, "now_kst", lambda: NOW)
    monkeypatch.setattr(view, "stock_estimates", lambda t: {"names": []})
    monkeypatch.setattr(view, "get_historical_data", lambda t, start: pl.DataFrame(
        {"Date": [dt.date(2025, 1, 2), dt.date(2026, 12, 23)], "Close": [70.0, 90.0]}))
    return s


def test_the_tab_s_answer(sources):
    got = view.stock_opinions("005930")
    assert (got["status"], got["price"], got["latest"], got["stale"], got["at"]) == ("ok", 80.0, "2026-12-14", False, "2026-12-24 13:00")
    assert got["estimates"] == {"names": []}
    assert got["closes"] == [["2026-12-23", 90.0]] and got["summary"]["since"] == "2026-09-25"
    sources.price, sources.rows = {}, [row("2026-11-23")]
    got = view.stock_opinions("005930")
    assert got["price"] == 90.0 and got["stale"]


def test_without_prices_the_opinions_still_show(sources, monkeypatch):
    def down(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(view, "get_kr_prices", down)
    monkeypatch.setattr(view, "get_historical_data", down)
    got = view.stock_opinions("005930")
    assert got["status"] == "ok" and got["price"] is None and got["closes"] == [] and got["summary"]["upside"] is None


def test_a_fund_a_stock_without_opinions_and_a_failure_say_so(sources, monkeypatch):
    assert view.stock_opinions("069500")["message"].startswith("ETF · ETN")
    sources.rows = []
    assert view.stock_opinions("005930")["status"] == "none"
    monkeypatch.setattr(view, "get_broker_opinions", lambda code: (_ for _ in ()).throw(kis.KisDisabled("off")))
    got = view.stock_opinions("005930")
    assert got["status"] == "failed" and got["estimates"] == {"names": []}
    monkeypatch.setattr(view, "stock_estimates", lambda t: 1 / 0)
    assert view.stock_opinions("005930")["estimates"] is None


def test_the_route(sources):
    from starlette.testclient import TestClient

    from server.app import create_app
    from server.auth import Auth
    from server.state import UniverseState
    client = TestClient(create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False))
    assert client.get("/api/opinions?ticker=005930").status_code == 401
    client.post("/api/login", json={"password": "pw"})
    assert client.get("/api/opinions?ticker=005930").json()["rows"][0]["broker"] == "키움"
    assert client.get("/api/opinions?ticker=AAPL").status_code == 400
