"""data.market_pulse: KOSPI / KOSDAQ breadth and foreign flows, US HY OAS
(docs/ui.md 8.108). Naver and FRED are replaced by canned replies."""
import requests

from data import market_pulse as mp

# conftest stubs these two for every test so nothing reaches Naver or FRED;
# the real ones, kept at import (before the fixture runs), are tested here.
FETCH = mp.fetch_market_pulse
HY = mp.get_hy_oas

INTEGRATION = {
    "upDownStockInfo": {"upperCount": "1", "riseCount": "724", "lowerCount": "0",
                        "fallCount": "158", "steadyCount": "28"},
    "dealTrendInfo": {"bizdate": "20261208", "personalValue": "-2,176",
                      "foreignValue": "-10,050", "institutionalValue": "+3,083"},
}
PRICE = [{"localTradedAt": d} for d in
         ("2026-12-08", "2026-12-07", "2026-12-04", "2026-12-03", "2026-12-02", "2026-12-01")]
PAST = {"20261207": "+1,000", "20261204": "-200", "20261203": "+50", "20261202": "-100"}
PAST_INST = {"20261207": "-3,034", "20261204": "+500", "20261203": "+10", "20261202": "-20"}


def _fake(calls, integration=INTEGRATION, fail_past=()):
    def get(url):
        calls.append(url)
        if url.endswith("/integration"):
            return integration
        if "/price?" in url:
            return PRICE
        day = url.rsplit("=", 1)[1]
        if day in fail_past:
            raise requests.ConnectionError("down")
        return {"bizdate": day, "foreignValue": PAST[day], "institutionalValue": PAST_INST[day]}
    return get


def test_breadth_and_five_session_flows(monkeypatch):
    calls = []
    monkeypatch.setattr(mp, "_get", _fake(calls))
    p = FETCH("KOSPI", today="20261208")
    assert (p["rise"], p["steady"], p["fall"], p["upper"], p["lower"]) == (724, 28, 158, 1, 0)
    assert abs(p["ratio"] - 724 / 910) < 1e-12          # flat issues stay in the denominator
    assert p["bizdate"] == "2026-12-08"
    assert p["foreign"] == -10050
    assert p["foreign_5d"] == -10050 + 1000 - 200 + 50 - 100
    # 8.110: the institutions from the same replies.
    assert p["institutional"] == 3083
    assert p["institutional_5d"] == 3083 - 3034 + 500 + 10 - 20
    assert len(calls) == 6                              # integration, price, four past sessions
    # The next refresh asks only the day itself: past sessions and the dates are kept.
    calls.clear()
    assert FETCH("KOSPI", today="20261208")["foreign_5d"] == p["foreign_5d"]
    assert calls == [f"{mp._BASE}/KOSPI/integration"]


def test_a_missing_past_session_leaves_no_sum(monkeypatch):
    monkeypatch.setattr(mp, "_get", _fake([], fail_past=("20261203",)))
    p = FETCH("KOSDAQ", today="20261208")
    assert p["foreign"] == -10050 and p["foreign_5d"] is None
    assert p["institutional"] == 3083 and p["institutional_5d"] is None
    assert p["ratio"] is not None                       # the breadth still shows


def test_nothing_usable(monkeypatch):
    def down(url):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(mp, "_get", down)
    assert FETCH("KOSPI", today="20261208") is None
    monkeypatch.setattr(mp, "_get", _fake([], integration={"upDownStockInfo": {}}))
    assert FETCH("KOSPI", today="20261208") is None


def test_attach_keeps_the_last_values(monkeypatch):
    rows = [{"ticker": "^KS11", "is_index": True}, {"ticker": "^KQ11", "is_index": True},
            {"ticker": "^TNX", "is_index": True}, {"ticker": "005930", "market": "KOSPI"}]
    monkeypatch.setattr(mp, "fetch_market_pulse", lambda m: {"market": m})
    monkeypatch.setattr(mp, "get_hy_oas", lambda: {"bp": 355.0})
    assert mp.attach_market_pulse(rows)
    assert rows[0]["pulse"] == {"market": "KOSPI"} and rows[1]["pulse"] == {"market": "KOSDAQ"}
    assert rows[2]["hy_oas"] == {"bp": 355.0} and "pulse" not in rows[3]
    monkeypatch.setattr(mp, "fetch_market_pulse", lambda m: None)
    monkeypatch.setattr(mp, "get_hy_oas", lambda: None)
    assert not mp.attach_market_pulse(rows)
    assert rows[0]["pulse"] == {"market": "KOSPI"} and rows[2]["hy_oas"] == {"bp": 355.0}


def test_parse_hy_oas():
    text = "observation_date,BAMLH0A0HYM2\n" + "\n".join(
        f"2026-11-{d:02d},{v}" for d, v in ((24, 3.40), (25, 3.42), (26, "."), (27, 3.45), (28, 3.47),
                                             (30, 3.48))) + "\n2026-12-01,3.55\n"
    hy = mp.parse_hy_oas(text)
    assert hy["date"] == "2026-12-01"
    assert round(hy["bp"], 6) == 355.0
    assert round(hy["chg_5d"], 6) == 15.0               # vs five observations back, "." skipped
    assert mp.parse_hy_oas("observation_date,BAMLH0A0HYM2\n") is None


class _Resp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


def test_hy_oas_once_a_day_and_a_failure_retried_later(monkeypatch):
    calls = []

    def get(url, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise requests.ReadTimeout("slow")
        return _Resp("observation_date,BAMLH0A0HYM2\n2026-12-04,3.55\n")
    monkeypatch.setattr(mp._FRED_SESSION, "get", get)
    assert HY(today="20261208", now=0.0) is None
    assert HY(today="20261208", now=60.0) is None and len(calls) == 1          # not asked again at once
    assert HY(today="20261208", now=mp._HY_RETRY_S + 1)["bp"] == 355.0
    assert HY(today="20261208", now=10 * mp._HY_RETRY_S)["bp"] == 355.0
    assert len(calls) == 2                                                      # once a day after a success


def test_hy_oas_waits_for_a_slow_fred(monkeypatch):
    # FRED answered in 8-10 s from 2026-12-11; a 5 s read limit failed every ask (8.152).
    seen = []

    def get(url, timeout):
        seen.append(timeout)
        return _Resp("observation_date,BAMLH0A0HYM2\n2026-12-11,2.90\n")
    monkeypatch.setattr(mp._FRED_SESSION, "get", get)
    assert HY(today="20261213", now=0.0)["bp"] == 290.0
    connect, read = seen[0]
    assert connect <= 10 and read >= 20


# ---8.114: program trading and the KOSPI 200 futures' flows ---
FUTURES = mp.fetch_futures_flows
FUT_INTEGRATION = {"dealTrendInfo": {"bizdate": "20261208", "personalValue": "+363",
                                     "foreignValue": "-6,238", "institutionalValue": "+5,940"},
                   "programTrendInfo": None, "upDownStockInfo": None}
FUT_PAST = {"20261207": ("-1,533", "+3,219", "-1,682"), "20261204": ("+2,066", "+13,504", "-15,721"),
            "20261203": ("0", "+100", "-100"), "20261202": ("+10", "-20", "+5")}


def test_program_trading_from_the_same_reply(monkeypatch):
    calls = []
    body = {**INTEGRATION, "programTrendInfo": {"bizdate": "20261208", "indexDifferenceReal": "-413",
                                                "indexBiDifferenceReal": "-1,514", "indexTotalReal": "-1,928"}}
    monkeypatch.setattr(mp, "_get", _fake(calls, integration=body))
    p = FETCH("KOSPI", today="20261208")
    assert (p["program"], p["program_arb"], p["program_nonarb"]) == (-1928, -413, -1514)
    assert len(calls) == 6                              # no call more for it
    monkeypatch.setattr(mp, "_get", _fake([], integration=INTEGRATION))
    mp.reset()
    assert FETCH("KOSPI", today="20261208")["program"] is None


def _fake_futures(calls, integration=FUT_INTEGRATION):
    def get(url):
        calls.append(url)
        assert f"/{mp.FUTURES}/" in url
        if url.endswith("/integration"):
            return integration
        if "/price?" in url:
            return PRICE
        day = url.rsplit("=", 1)[1]
        personal, foreign, inst = FUT_PAST[day]
        return {"bizdate": day, "personalValue": personal, "foreignValue": foreign, "institutionalValue": inst}
    return get


def test_futures_flows_and_five_sessions(monkeypatch):
    calls = []
    monkeypatch.setattr(mp, "_get", _fake_futures(calls))
    f = FUTURES(today="20261208")
    assert f["bizdate"] == "2026-12-08"
    assert (f["foreign"], f["institutional"], f["personal"]) == (-6238, 5940, 363)
    assert f["foreign_5d"] == -6238 + 3219 + 13504 + 100 - 20
    assert f["institutional_5d"] == 5940 - 1682 - 15721 - 100 + 5
    assert f["personal_5d"] == 363 - 1533 + 2066 + 0 + 10
    assert len(calls) == 6
    calls.clear()
    FUTURES(today="20261208")
    assert calls == [f"{mp._BASE}/FUT/integration"]


def test_futures_nothing_usable(monkeypatch):
    def down(url):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(mp, "_get", down)
    assert FUTURES(today="20261208") is None
    monkeypatch.setattr(mp, "_get", _fake_futures([], integration={"dealTrendInfo": None}))
    assert FUTURES(today="20261208") is None


def test_attach_puts_the_futures_on_the_kospi_pulse_and_keeps_them(monkeypatch):
    rows = [{"ticker": "^KS11", "is_index": True}, {"ticker": "^KQ11", "is_index": True}]
    monkeypatch.setattr(mp, "fetch_market_pulse", lambda m: {"market": m})
    monkeypatch.setattr(mp, "fetch_futures_flows", lambda: {"foreign": -6238})
    monkeypatch.setattr(mp, "get_hy_oas", lambda: None)
    assert mp.attach_market_pulse(rows)
    assert rows[0]["pulse"]["futures"] == {"foreign": -6238}
    assert "futures" not in rows[1]["pulse"]
    # The futures failing alone keep their last value on the new pulse.
    monkeypatch.setattr(mp, "fetch_futures_flows", lambda: None)
    assert mp.attach_market_pulse(rows)
    assert rows[0]["pulse"] == {"market": "KOSPI", "futures": {"foreign": -6238}}


def test_a_failed_pulse_does_not_change_the_shared_dict(monkeypatch):
    # The 60 s tick copies rows shallowly: row["pulse"] is the UI thread's dict
    # (code review 2026-12-09). A failed pulse with new futures gets a new dict.
    shared = {"market": "KOSPI", "futures": {"foreign": 1}}
    ui_row = {"ticker": "^KS11", "is_index": True, "pulse": shared}
    rows = [dict(ui_row)]
    monkeypatch.setattr(mp, "fetch_market_pulse", lambda m: None)
    monkeypatch.setattr(mp, "fetch_futures_flows", lambda: {"foreign": 2})
    monkeypatch.setattr(mp, "get_hy_oas", lambda: None)
    assert not mp.attach_market_pulse(rows)
    assert shared == {"market": "KOSPI", "futures": {"foreign": 1}}          # untouched
    assert ui_row["pulse"] is shared
    assert rows[0]["pulse"] is not shared                                    # the tick's copy sees a change
    assert rows[0]["pulse"] == {"market": "KOSPI", "futures": {"foreign": 2}}
