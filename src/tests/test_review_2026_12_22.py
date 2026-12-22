"""The small fixes of code review/codex.md and gemini.md 2026-12-22 (docs/ui.md 8.231): KIS answers that are
incomplete or unreadable, the lock's renewal, the LLM client's errors, llm.log, and two server states."""
import datetime as dt
import json
import os
import threading
from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi.testclient import TestClient

import paths
import trade_db
from data.collectors import kis
from data.dart import lock as dart_lock
from llm import client as lc
from portfolio.kis_sync import plan_kis_import
from server import output_logs
from server.app import create_app
from server.auth import Auth
from server.news_state import NewsState
from server.state import UniverseState
from server.weekly_state import WeeklyState
from services import account, assets

TODAY = dt.date(2026, 12, 21)


def _reply(cont="", fk="", nk="", **body):
    r = MagicMock()
    r.json.return_value = {"rt_cd": "0", "ctx_area_fk100": fk, "ctx_area_nk100": nk, **body}
    r.headers = {"tr_cont": cont}
    return r


def _kis(monkeypatch, *pages):
    """KIS answering with `pages` in turn; the (fk, nk, tr_cont) asked for."""
    calls, left = [], list(pages)

    def get(path, tr_id, params, timeout, tr_cont=""):
        calls.append((params["CTX_AREA_FK100"], params["CTX_AREA_NK100"], tr_cont))
        return left.pop(0)
    monkeypatch.setattr(kis, "_get_kis_account", lambda: ("12345678", "01"))
    monkeypatch.setattr(kis, "_kis_get", get)
    return calls


# ---- R03: the account's rights ------------------------------------------------------------------

def test_the_rights_are_read_to_the_last_page(monkeypatch):
    calls = _kis(monkeypatch, _reply("M", "F1", "N1", output=[]), _reply("F", "F2", "N2", output=[{"pdno": "1"}]),
                 _reply("D", output=[{"pdno": "2"}]))
    assert [r["pdno"] for r in kis.fetch_kis_period_rights("2026-09-13", "2026-12-21")] == ["1", "2"]
    assert calls == [("", "", ""), ("F1", "N1", "N"), ("F2", "N2", "N")]
    _kis(monkeypatch, _reply(msg_cd="KIER2620", rt_cd="7"))
    assert kis.fetch_kis_period_rights("2026-09-13", "2026-12-21") == []


@pytest.mark.parametrize("pages", [
    [_reply("M", output=[{}])],                                                         # more, but no cursor
    [_reply("M", "F1", "N1", output=[{}]), _reply("M", "F1", "N1", output=[{}])],       # the same cursor again
    [_reply("M", "F1", "N1", output=[{}]), _reply(rt_cd="1", msg1="busy")]])
def test_rights_not_read_to_the_end_are_a_failure(monkeypatch, pages):
    _kis(monkeypatch, *pages)
    with pytest.raises(kis.KIS_ERRORS):
        kis.fetch_kis_period_rights("2026-09-13", "2026-12-21")


def test_rights_past_the_page_limit_are_a_failure(monkeypatch):
    monkeypatch.setattr(kis, "_RIGHTS_MAX_PAGES", 2)
    calls = _kis(monkeypatch, *(_reply("M", f"F{i}", "N", output=[{}]) for i in range(3)))
    with pytest.raises(kis.KIS_ERRORS):
        kis.fetch_kis_period_rights("2026-09-13", "2026-12-21")
    assert len(calls) == 2


def test_no_interest_is_recorded_when_the_rights_are_incomplete(monkeypatch):
    trade_db.init_db()
    for pages, saved in (([_reply("M", output=[{}])], 0), ([_reply("D", output=[])], 1)):
        _kis(monkeypatch, *pages)
        with patch("data_fetcher.get_krx_sessions", return_value=[]):
            result, error = account.fetch_kis_cash((), "2026-09-13", balances={"deposit": 5000.0, "cma": 0.0}, auto=True)
        assert error == "" and bool(result["dividend_error"]) == (not saved)
        got = assets.evaluate_cash_check(result, "2026-12-21")
        assert (got["saved"], [f["kind"] for f in trade_db.load_cash_flows()]) == (saved, ["interest"] * saved)


# ---- R01, R02: executions and their costs ------------------------------------------------------

def _filled(code, odno):
    return {"ord_dt": "20261221", "ord_tmd": "093000", "odno": odno, "pdno": code, "prdt_name": code, "sll_buy_dvsn_cd": "02",
            "tot_ccld_qty": "1", "tot_ccld_amt": "10000", "avg_prvs": "10000"}


@pytest.mark.parametrize("odno", ["", "  "])
def test_an_execution_without_its_order_number_stops_the_import(monkeypatch, odno):
    _kis(monkeypatch, _reply("D", output1=[_filled("005930", "1"), _filled("000660", odno)]))
    with pytest.raises(kis.KIS_ERRORS):
        kis.fetch_kis_executions(TODAY, today=TODAY)
    # A row with no fill needs no number.
    _kis(monkeypatch, _reply("D", output1=[_filled("005930", "1"), dict(_filled("000660", odno), tot_ccld_qty="0")]))
    assert [e["ticker"] for e in kis.fetch_kis_executions(TODAY, today=TODAY)] == ["005930"]


def _cost(**values):
    return kis.parse_trade_cost({"trad_dt": "20261221", "pdno": "005930", "buy_amt": "10000", "sll_amt": "0",
                                 "fee": "10", "tl_tax": "0", **values})


@pytest.mark.parametrize("bad", [{"fee": "bad"}, {"fee": ""}, {"fee": None}, {"fee": "NaN"}, {"fee": "inf"},
                                 {"tl_tax": "bad"}, {"tl_tax": "NaN"}])
def test_a_fill_waits_until_its_costs_can_be_read(bad):
    fill, imported, records = kis.parse_execution(_filled("005930", "1")), {}, []
    for cost in (_cost(**bad), _cost()):
        plan = plan_kis_import([fill], imported, [], costs=[c for c in (cost,) if c is not None])
        imported.update({k: (q, a) for k, q, a in plan.imports})
        records.append([r["buy_amount"] for r in plan.records])
    assert records == [[], [10010.0]]
    assert plan_kis_import([fill], imported, [], costs=[_cost()]).records == []


def test_costs_of_zero_and_a_blank_tax_are_costs():
    assert [(c["fee"], c["tax"]) for c in (_cost(fee="0"), _cost(fee=0), _cost(tl_tax=""), _cost(tl_tax=None))] \
        == [(0.0, 0.0), (0.0, 0.0), (10.0, 0.0), (10.0, 0.0)]


# ---- IMP-04, IMP-06, IMP-12 ---------------------------------------------------------------------

def test_a_lock_renewal_that_failed_is_tried_at_the_next_call(tmp_path):
    clock = [1000.0]
    lock = dart_lock.SyncLock(str(tmp_path / "sync.lock"), clock=lambda: clock[0])
    assert lock.acquire()
    clock[0] += dart_lock.BEAT_EVERY
    with patch.object(dart_lock.os, "replace", side_effect=OSError("busy")):
        lock.refresh()
    clock[0] += 1
    lock.refresh()
    with open(lock.path, encoding="utf-8") as f:
        assert json.load(f)["beat"] == clock[0]


@pytest.mark.parametrize("error", [requests.exceptions.ChunkedEncodingError("cut"), requests.exceptions.ContentDecodingError("bad")])
def test_an_answer_cut_off_is_no_answer(error):
    session = MagicMock()
    session.post.side_effect = session.get.side_effect = error
    client = lc.OllamaClient(lc.Settings(url="http://127.0.0.1:11434", model="m", num_ctx=4096, timeout_s=1.0), session=session)
    with pytest.raises(lc.LlmUnavailable):
        client.chat([{"role": "user", "content": "x"}], {"type": "object"})
    assert session.post.call_count == 1                 # retried only when nothing answered
    with pytest.raises(lc.LlmUnavailable):
        client.version()


def test_the_local_llm_s_log_is_kept_small_too():
    os.makedirs(paths.LOG_DIR, exist_ok=True)
    path = os.path.join(paths.LOG_DIR, "llm.log")
    with open(path, "ab", buffering=0) as other:              # Ollama's, opened by launchd to append
        other.write(b"old\n" * 50 + b"newest\n")
        assert output_logs.trim(max_bytes=20) == ["llm.log"]
        other.write(b"after\n")
    with open(path, "rb") as f, open(path + ".1", "rb") as kept:
        assert f.read() == b"after\n" and kept.read().endswith(b"old\nnewest\n")


# ---- IMP-01, IMP-02 -----------------------------------------------------------------------------

def test_the_weekly_view_is_not_built_on_the_event_loop():
    import asyncio
    on_loop = []

    def quotes():
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return {}
    weekly = WeeklyState(load_trades=list, build=lambda trades, now: {"held": [], "closed": []}, quotes=quotes)
    app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False, weekly=weekly)
    with TestClient(app) as client:
        client.post("/api/login", json={"password": "pw"})
        assert client.get("/api/history/weekly").status_code == 200
    assert on_loop and not any(on_loop)


def test_a_health_read_overtaken_by_a_run_does_not_hide_the_run():
    from data.news.sync import SyncResult
    kst = dt.timezone(dt.timedelta(hours=9))

    def row(day):
        mark = dt.datetime(2026, 12, day, 1, tzinfo=kst).isoformat()
        return {"mark": mark, "status": "done", "started_at": mark, "ended_at": mark, "stocks": 1, "calls": 1,
                "new_titles": 1, "waiting": 0}
    db, runs, reading, go = [row(22)], [], threading.Event(), threading.Event()

    def last_run():
        got = db[0]
        if threading.current_thread().name == "health":
            reading.set()
            assert go.wait(10)
        return got

    def run(rows, cancel):
        runs.append(1)
        db[0] = row(23)
        return SyncResult("done")
    state = NewsState(enabled=True, rows=lambda: [{"ticker": "053800"}], run=run, last_run=last_run,
                      clock=lambda: dt.datetime(2026, 12, 23, 1, 5))
    said = []
    reader = threading.Thread(target=lambda: said.append(state.health()), name="health")
    reader.start()
    assert reading.wait(10)
    state.tick()                                          # a whole run while the read waits
    go.set()
    reader.join(10)
    assert [s["last_run"]["mark"] for s in (said[0], state.health())] == [row(23)["mark"]] * 2
    state.tick()
    assert runs == [1]                                    # tonight's is not run again
