"""The MA chart's 뉴스 tab (services/news_view.py, GET /api/news; docs/ui.md 8.230). Made-up titles."""
import datetime as dt
import os
from types import SimpleNamespace

import pandas as pd
import pytest

import paths
from data import listing
from data.news import kis_titles as kt
from data.news.store import NewsStore, read_stock
from services import news_view

KST = kt.KST
NOW = dt.datetime(2026, 12, 22, 13, 0)
START = dt.datetime(2026, 9, 23, tzinfo=KST)
MARK = dt.datetime(2026, 12, 22, 1, tzinfo=KST)
NAMES = {"053800": "안랩", "005930": "삼성전자", "005935": "삼성전자우", "009150": "삼성전기"}


@pytest.fixture(autouse=True)
def _names(monkeypatch):
    monkeypatch.setattr(news_view, "kr_stock_names", lambda: dict(NAMES))
    monkeypatch.setattr(news_view, "kr_fund_codes", lambda codes: SimpleNamespace(codes={"069500"} & set(codes)))


def T(day, title, outlet="가나일보", n=0, code="053800", hour=9):
    at = dt.datetime(2026, *day, hour, 10, n, tzinfo=KST)
    return kt.Title(kt.SOURCE, at.strftime("%Y%m%d%H%M%S") + f"{n:05d}", at, outlet, title, (code,))


def save(titles, code="053800", status="complete", cursor=START, start=START):
    with NewsStore() as store:
        span = store.open_span(code, start, MARK)
        store.save_page(span, titles, kt.Progress(cursor, status))


def test_similar_titles_are_one_row_by_week_newest_first():
    save([T((12, 21), "안랩, 500억원 공급계약 체결"), T((12, 21), "안랩 500억원 공급계약 체결", "다라경제", 1),
          T((12, 15), "안랩 새 보안 제품 출시"), T((12, 16), "단일판매ㆍ공급계약체결", "코스닥 공시"),
          T((12, 17), "안랩 주가 급등"), T((9, 1), "안랩 예전 계약 체결")])
    got = news_view.stock_news("053800", now=NOW)
    assert (got["status"], got["name"], got["total"], got["missing"]) == ("ok", "안랩", 5, [])       # not September 1st's
    assert (got["since"], got["until"]) == ("2026-09-23", "2026-12-22 01:00")
    assert [(w["start"], w["end"], w["more"]) for w in got["weeks"]] == [("2026-12-21", "2026-12-27", 0), ("2026-12-14", "2026-12-20", 0)]
    story = got["weeks"][0]["groups"][0]
    assert (story["outlets"], story["count"], story["disclosure"]) == (2, 2, False)
    assert story["titles"][0] == {"id": "2026122109100000000", "at": "2026-12-21 09:10", "outlet": "가나일보", "title": "안랩, 500억원 공급계약 체결"}
    assert [(g["disclosure"], g["titles"][0]["at"][:10]) for g in got["weeks"][1]["groups"]] == [(True, "2026-12-16"), (False, "2026-12-15")]
    assert sum(n for _, n in got["dropped"]) == 1


def test_the_groups_past_the_weekly_number_are_counted_and_shown_on_request():
    words = ["공장 증설", "특허 등록", "대표 선임", "유상증자 결정", "신제품 공개", "미국 진출", "소송 제기", "배당 확대", "연구소 설립", "합병 추진"]
    save([T((12, 15), f"안랩 {w}", n=i) for i, w in enumerate(words)])
    main, everything = (news_view.stock_news("053800", everything=e, now=NOW)["weeks"][0] for e in (False, True))
    assert (len(main["groups"]), main["more"]) == (8, 2)
    assert (len(everything["groups"]), everything["more"]) == (10, 0)


def test_folded_groups_are_counted_and_shown_on_request():
    save([T((12, 15), "안랩 공장 증설"), T((12, 15), "안랩, 연탄 나눔", n=1), T((12, 8), "[인사] 안랩")])
    main, everything = (news_view.stock_news("053800", everything=e, now=NOW) for e in (False, True))
    assert [(w["start"], len(w["groups"]), w["more"], w["folded"]) for w in main["weeks"]] == [("2026-12-14", 1, 0, 1), ("2026-12-07", 0, 0, 1)]
    assert [(w["start"], [g["folded"] for g in w["groups"]], w["folded"]) for w in everything["weeks"]] == [("2026-12-14", ["홍보", ""], 0), ("2026-12-07", ["인사"], 0)]
    assert sorted(main["folded"]) == sorted(everything["folded"]) == [["인사", 1], ["홍보", 1]] and main["dropped"] == []


def test_no_news_a_fund_and_a_stock_not_collected_say_so():
    save([])
    got = news_view.stock_news("053800", now=NOW)
    assert (got["status"], got["total"], got["weeks"]) == ("ok", 0, [])
    assert news_view.stock_news("069500", now=NOW)["message"].startswith("ETF · ETN")
    assert news_view.stock_news("006110", now=NOW)["message"].startswith("아직 뉴스를 수집하지 않은")


def test_a_preferred_share_shows_its_common_stock_s_news():
    save([T((12, 15), "삼성전자 공장 증설", code="005930"), T((12, 15), "삼성전자우 공장 증설", n=1, code="005930")], code="005930")
    got = news_view.stock_news("005935", "삼성전자우", now=NOW)
    assert (got["code"], got["name"]) == ("005930", "삼성전자")
    assert [t["title"] for w in got["weeks"] for g in w["groups"] for t in g["titles"]] == ["삼성전자 공장 증설"]


def test_a_part_not_collected_and_a_stock_kis_has_no_older_titles_of():
    save([T((12, 15), "안랩 특허 등록")], status="partial", cursor=dt.datetime(2026, 11, 2, 5, tzinfo=KST))
    assert news_view.stock_news("053800", now=NOW)["missing"] == [["2026-09-23", "2026-11-02"]]
    save([], code="009150", status="provider_end", cursor=dt.datetime(2026, 10, 22, 5, tzinfo=KST))
    got = news_view.stock_news("009150", now=NOW)
    assert got["since"] == "2026-10-22" and got["missing"] == []


def test_without_the_listing_the_page_s_name_is_used(monkeypatch):
    monkeypatch.setattr(news_view, "kr_stock_names", dict)
    save([T((12, 15), "안랩 특허 등록")])
    assert news_view.stock_news("053800", "안랩", now=NOW)["weeks"]
    assert news_view.stock_news("053800", "", now=NOW)["name"] == "053800"


def test_reading_never_makes_the_database():
    assert read_stock("053800", START) == ([], [])
    assert not os.path.exists(paths.NEWS_DB_FILE)


def test_the_listing_s_names(monkeypatch):
    monkeypatch.setattr(listing, "get_stock_listing", lambda m: pd.DataFrame({"Code": ["5930", "0015M0"], "Name": ["삼성전자", "새회사"]}))
    assert listing.kr_stock_names() == {"005930": "삼성전자", "0015M0": "새회사"}
    monkeypatch.setattr(listing, "get_stock_listing", lambda m: pd.DataFrame())
    assert listing.kr_stock_names() == {}


def test_the_route(monkeypatch):
    from starlette.testclient import TestClient

    from server.app import create_app
    from server.auth import Auth
    from server.state import UniverseState
    monkeypatch.setattr(news_view, "now_kst", lambda: NOW)
    save([T((12, 15), "안랩 특허 등록")])
    client = TestClient(create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False))
    assert client.get("/api/news?ticker=053800").status_code == 401
    client.post("/api/login", json={"password": "pw"})
    got = client.get("/api/news?ticker=053800&name=안랩&everything=false").json()
    assert got["weeks"][0]["groups"][0]["titles"][0]["title"] == "안랩 특허 등록"
    assert client.get("/api/news?ticker=AAPL").status_code == 400
    assert client.get("/api/news?ticker=../x").status_code == 400
    with open(paths.NEWS_DB_FILE + "-x", "wb") as f:
        f.write(b"not a database" * 100)
    monkeypatch.setattr(paths, "NEWS_DB_FILE", paths.NEWS_DB_FILE + "-x")
    assert client.get("/api/news?ticker=053800").status_code == 503
