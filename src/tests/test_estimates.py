"""The analysts' consensus of the 리포트 tab (data.collectors.naver, services/estimate_view.py; docs/ui.md 8.239)."""
from types import SimpleNamespace

import pytest

from data.collectors import naver
from services import estimate_view


def reply(titles, rows, status=200):
    """`titles`: [(period, consensus)]; `rows`: {title: display values}."""
    info = {"trTitleList": [{"title": f"{p}.", "key": p.replace(".", ""), "isConsensus": "Y" if e else "N"} for p, e in titles],
            "rowList": [{"title": name, "columns": {p.replace(".", ""): {"value": v} for (p, _), v in zip(titles, values)}}
                        for name, values in rows.items()]}
    return SimpleNamespace(status_code=status, json=lambda: {"financeInfo": info})


@pytest.fixture
def naver_replies(monkeypatch):
    monkeypatch.setattr(naver, "_BOOK_DAY_CACHE", {})
    s = SimpleNamespace(annual=None, quarter=None, asked=[])

    def get(url, timeout):
        s.asked.append(url.rsplit("/", 1)[1])
        return getattr(s, s.asked[-1])
    monkeypatch.setattr(naver, "_NAVER_SESSION", SimpleNamespace(get=get))
    return s


ANNUAL = [("2024.12", False), ("2025.12", False), ("2026.12", True)]
QUARTERS = [("2025.12", False), ("2026.09", False), ("2026.12", True)]


def test_the_year_and_the_quarter_against_a_year_before(naver_replies):
    naver_replies.annual = reply(ANNUAL, {"매출액": ["1", "3,336,059", "7,184,987"], "영업이익": ["1", "-100", "50"], "당기순이익": ["1", "10", "-"],
                                          "EPS": ["1", "2", "45,205"], "BPS": ["1", "2", "-"]})
    naver_replies.quarter = reply(QUARTERS, {"매출액": ["938,374", "1", "2,178,605"], "영업이익": ["10", "1", "-5"], "당기순이익": ["-1", "1", "-2"]})
    got = estimate_view.stock_estimates("005930")
    assert got["names"] == ["매출", "영업이익", "순이익"]
    year, quarter = got["annual"], got["quarter"]
    assert (year["label"], year["base_label"], quarter["label"], quarter["base_label"]) == ("2026", "2025", "4Q26", "4Q25")
    assert (year["rows"][0]["value"], year["rows"][0]["base"], round(year["rows"][0]["change"], 3)) == (7184987, 3336059, 1.154)
    assert [r["turn"] for r in year["rows"]] == [None, "turn_profit", None] and year["rows"][2]["value"] is None
    assert round(quarter["rows"][0]["change"], 3) == 1.322 and [r["turn"] for r in quarter["rows"]] == [None, "turn_loss", "loss_continued"]
    # The Universe's EPS / BPS read the same reply: nothing is asked twice.
    assert naver.fetch_naver_annual_consensus_batch(["005930"]) == {"005930": {"period": "2026.12", "eps": 45205.0, "bps": None}}
    estimate_view.stock_estimates("005930")
    assert naver_replies.asked == ["annual", "quarter"]


def test_a_stock_nobody_covers_has_none_and_its_quarters_are_not_asked(naver_replies):
    naver_replies.annual = reply(ANNUAL[:2], {"매출액": ["1", "2"]})
    assert estimate_view.stock_estimates("000001") is None and naver_replies.asked == ["annual"]


def test_a_failed_part_leaves_the_other(naver_replies):
    naver_replies.annual = reply([], {}, status=500)
    naver_replies.quarter = reply(QUARTERS[1:], {"매출액": ["1", "2"]})
    got = estimate_view.stock_estimates("005930")
    assert got["annual"] is None and got["quarter"]["base_label"] == ""          # no year-before quarter to compare with
    assert got["quarter"]["rows"][0] == {"value": 2.0, "base": None, "change": None, "turn": None}
    naver_replies.quarter = reply([], {}, status=500)
    naver._BOOK_DAY_CACHE.clear()
    assert estimate_view.stock_estimates("005930") is None


def test_a_fiscal_year_not_ending_in_december_shows_its_month(naver_replies):
    naver_replies.annual = reply([("2026.03", False), ("2027.03", True)], {"매출액": ["1", "2"]})
    naver_replies.quarter = reply([("2025.12", False), ("2026.12", True)], {"매출액": ["1", "2"]})
    got = estimate_view.stock_estimates("001230")
    assert (got["annual"]["label"], got["annual"]["base_label"], got["quarter"]["label"]) == ("27.03", "26.03", "26.12")


def test_an_estimate_column_without_figures_is_no_estimate(naver_replies):
    naver_replies.annual = reply(ANNUAL, {"매출액": ["1", "2", "-"]})
    naver_replies.quarter = reply(QUARTERS, {})
    assert estimate_view.stock_estimates("005930") is None
