"""tests/test_review_2026_12_22_rest.py — the last of the 2026-12-22 reviews' items (docs/ui.md 8.233)."""
import datetime as dt
import logging
import math
import os
import sys
import time
import types
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import paths
import trade_db
from data import quotes
from data.collectors import kis, naver, yahoo
from data.dart.lock import SyncLock
from llm import news_labels
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from services import news
from starlette.testclient import TestClient
from strategy.trend_following import robustness


# ---- R04: nothing of the account in the log ------------------------------------------------------

def _rights(body):
    r = MagicMock(headers={})
    r.json.return_value = body
    return patch.multiple(kis, _get_kis_account=lambda: ("12345678", "01"), _kis_get=lambda *a, **k: r)


def test_the_rights_rows_are_counted_not_logged(caplog):
    row = {"pdno": "SECRET-CODE", "last_alct_amt": "987654", "tax_amt": "", "prdt_name": None}
    with _rights({"rt_cd": "0", "output": [row]}), caplog.at_level(logging.DEBUG):
        assert kis.fetch_kis_period_rights("2026-09-13", "2026-12-22") == [row]
    assert "1 rows; fields with a value: last_alct_amt pdno" in caplog.text
    assert "SECRET" not in caplog.text and "987654" not in caplog.text


def test_a_rights_error_without_a_text_names_its_code_only():
    with _rights({"rt_cd": "1", "msg_cd": "EGW00123", "output": [{"pdno": "SECRET"}]}):
        with pytest.raises(RuntimeError, match="EGW00123") as e:
            kis.fetch_kis_period_rights("2026-09-13", "2026-12-22")
    assert "SECRET" not in str(e.value)


def test_a_bad_account_file_is_not_quoted(tmp_path, monkeypatch):
    (tmp_path / "kis_account.txt").write_text("98765432-1")
    monkeypatch.setattr(kis, "_kis_key_dir", lambda: str(tmp_path))
    with pytest.raises(ValueError, match="found 9 characters") as e:
        kis._get_kis_account()
    assert "98765432" not in str(e.value)


# ---- R05: one request id, one trade -----------------------------------------------------------------

TRADE = {"market": "KOSPI", "ticker": "005930", "buy_date": "2026-12-21", "buy_price": "70000", "qty": "1",
         "buy_amount": "70000", "confirm": True, "request_id": "a1b2c3d4e5f6a7b8"}


@pytest.fixture
def client():
    trade_db.init_db()
    app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False)
    with TestClient(app) as c, patch("server.history_state.HistoryState.after_write"), \
            patch("services.universe.validate_ticker", side_effect=lambda m, t: (True, "삼성전자", None)):
        c.post("/api/login", json={"password": "pw"})
        yield c


def test_the_same_request_with_another_quantity_is_refused(client):
    assert client.post("/api/history/trades", json=TRADE).json()["duplicate"] is False
    assert client.post("/api/history/trades", json=TRADE).json()["duplicate"] is True
    assert client.post("/api/history/trades", json=dict(TRADE, qty="2", buy_amount="140000")).status_code == 409
    assert [t["qty"] for t in trade_db.load_all_trades()] == [1.0]


def test_a_repeat_is_known_after_a_sale_and_under_another_company_name():
    trade_db.init_db()
    rec = {"company": "삼성전자", "market": "KOSPI", "ticker": "005930", "buy_date": "2026-12-21", "buy_price": 70000.0,
           "qty": 2.0, "buy_amount": 140000.0}
    key, saved = trade_db.add_trade_once(dict(rec), "r1")
    trade_db.upsert_trade(dict(rec, orig_key=key, qty=1.0, buy_amount=70000.0))
    assert saved and trade_db.add_trade_once(dict(rec, company="Samsung"), "r1") == (key, False)


def test_a_request_of_the_old_table_is_answered_as_before():
    trade_db.init_db()
    with trade_db._open() as conn, conn:
        conn.execute("DROP TABLE trade_requests")
        conn.execute("CREATE TABLE trade_requests (request_id TEXT PRIMARY KEY, orig_key TEXT NOT NULL, created_at TEXT)")
        conn.execute("INSERT INTO trade_requests (request_id, orig_key) VALUES ('old', 'k')")
    trade_db.init_db()
    rec = {"company": "x", "buy_date": "2026-12-21", "qty": 3.0}
    assert trade_db.add_trade_once(rec, "old") == ("k", False)


# ---- the routes' input (IMP-10, IMP-11) ----------------------------------------------------------------

def test_a_row_id_past_sqlite_s_range_is_refused(client):
    entry = {"date": "2026-12-01", "kind": "deposit", "amount": 1000}
    assert client.put(f"/api/ledger/{2**63}", json=entry).status_code == 422
    assert client.put(f"/api/ledger/{2**63 - 1}", json=entry).status_code != 422


def test_every_ticker_route_takes_tickers_only(client):
    assert client.post("/api/highlights/cycle", json={"ticker": "../../x"}).status_code == 400
    assert client.get("/api/company-info", params={"ticker": "a b"}).status_code == 400
    assert client.post("/api/highlights/cycle", json={"ticker": "BRK-B"}).status_code == 200


# ---- the feeds (IMP-05) ----------------------------------------------------------------------------------

def test_one_caller_tries_a_provider_again_after_its_pause():
    h = quotes.ProviderHealth()
    for _ in range(quotes.FAILS_TO_SKIP):
        h.failed(100.0)
    later = 100.0 + quotes.RETRY_AFTER_S
    assert [h.usable(later - 1), h.usable(later), h.usable(later), h.usable(later + 1)] == [False, True, False, False]
    assert h.usable(later + quotes.RETRY_AFTER_S)
    h.ok()
    assert h.usable(later) and h.usable(later)


def test_the_book_values_day_is_korea_s(monkeypatch):
    monkeypatch.setattr(naver, "_BOOK_DAY_CACHE", {})
    days = [dt.datetime(2026, 12, 21, 23, 59), dt.datetime(2026, 12, 22, 0, 1)]
    monkeypatch.setattr(naver, "now_kst", lambda cls=None: days[0])
    fetch = MagicMock(side_effect=[1.0, 2.0])
    assert [naver._book_cached("k", fetch), naver._book_cached("k", fetch)] == [1.0, 1.0]
    days.pop(0)
    assert naver._book_cached("k", fetch) == 2.0


def test_a_per_must_be_a_finite_number():
    assert [yahoo._is_valid_pe(v) for v in (12, 1.5, math.nan, math.inf, True, None, "3")] == [True, True] + [False] * 5


def test_making_the_yahoo_ticker_is_bounded_too(monkeypatch):
    monkeypatch.setattr(yahoo, "_YQ_META_TIMEOUT", 0.05)
    began = time.monotonic()
    with patch("yahooquery.Ticker", side_effect=lambda *a, **k: time.sleep(1.5)):
        assert yahoo._yq_modules(["AAPL"], ["earningsTrend"]) == {}
    assert time.monotonic() - began < 1.0


# ---- one labelling run at a time (IMP-04) --------------------------------------------------------------------

def test_labelling_waits_for_the_other_process():
    model = MagicMock(model="m")
    lock = SyncLock(os.path.join(os.path.dirname(os.path.abspath(paths.NEWS_DB_FILE)), "cache", "news_labels.lock"))
    assert lock.acquire()
    out = news_labels.run([], dt.datetime(2026, 12, 1, tzinfo=dt.UTC), client=model)
    assert (out.status, out.error) == ("unavailable", "another process is labelling")
    lock.release()
    for _ in range(2):                                                    # given back after a run
        assert news_labels.run([], dt.datetime(2026, 12, 1, tzinfo=dt.UTC), client=model).status == "done"


# ---- news groups (IMP-08) --------------------------------------------------------------------------------------

def test_a_title_s_wording_is_worked_out_once():
    at = dt.datetime(2026, 12, 21, 9, tzinfo=dt.timezone(dt.timedelta(hours=9)))
    titles = [SimpleNamespace(id=str(i), at=at, title=f"가나전자 신규 공장 착공 {'+' if i % 2 else '-'}5%", outlet="x", source="s")
              for i in range(40)]
    with patch.object(news, "is_disclosure", return_value=False), \
            patch.object(news, "_wording", side_effect=news._wording) as wording:
        groups = news.group_titles(titles, news.Company("000001", "가나전자"))
    assert sorted(len(g.titles) for g in groups) == [20, 20]              # +5% and -5% are never one group
    assert wording.call_count == len(titles)


# ---- IMP-16, IMP-13 -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 2)])
def test_the_worst_weekday_does_not_depend_on_where_a_nan_stands(order):
    values = [math.nan, 0.10, 0.04]
    runs = [SimpleNamespace(variant="A0", weekday=day, whole=SimpleNamespace(cagr=values[i], mdd=values[i]))
            for day, i in enumerate(order)]
    got = robustness.RobustnessResult.weekday_summary(SimpleNamespace(weekday_runs=runs))[0]
    assert got["worst_cagr"].whole.cagr == got["worst_mdd"].whole.mdd == 0.04
    assert got["cagr_spread"] == pytest.approx(0.06)


def test_a_module_first_imported_in_a_test_does_not_keep_its_folder(tmp_path, monkeypatch):
    from tests import conftest
    runtime = tmp_path / "runtime"
    mod = types.ModuleType("made_up_module")
    mod.__file__ = os.path.join(conftest._SRC_DIR, "made_up_module.py")
    mod.CACHE_FILE = str(runtime / "cache" / "x.json")
    before = set(sys.modules)
    monkeypatch.setitem(sys.modules, "made_up_module", mod)
    conftest._unpin_new_modules(before, str(runtime))
    assert os.path.normcase(mod.CACHE_FILE) == os.path.normcase(os.path.join(str(conftest.RUNTIME_ROOTS[0]), "cache", "x.json"))
