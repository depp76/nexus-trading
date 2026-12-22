"""tests/test_server_history.py — the web Trading History (roadmap 4-1 step 3, 2026-12-17):
services/history.py (HistoryBook, 거래 추가's rules), server/history_state.py HistoryState
(prices, the KIS 조회 preview -> apply, the unattended import) and the routes of
server/routes_history.py. No network: the price job, the quotes, KIS and the ticker
look-up are stand-ins; portfolio.db and app_settings.json are the test's own (conftest)."""
import datetime as dt
import sqlite3
import time
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import app_settings
import trade_db
from server.app import create_app
from server.assets_state import AssetState
from server.auth import Auth
from server.history_state import HistoryState
from server.state import UniverseState
from services import history as svc
from tests.test_kis_sync import ex

TODAY = dt.date(2026, 12, 17)


def _clock():
    return dt.datetime(2026, 12, 17, 10, 0, 0)


def _trade(company, ticker, buy_date, price, qty, sell=None, market="KOSPI") -> dict:
    rec = {"company": company, "market": market, "ticker": ticker, "buy_date": buy_date, "buy_price": price,
           "qty": qty, "buy_amount": price * qty}
    if sell:
        day, sell_price = sell
        rec.update(sell_date=day, sell_price=sell_price, sell_qty=qty, sell_amount=sell_price * qty)
    return rec


def _seed():
    trade_db.init_db()
    trade_db.upsert_trades([
        _trade("삼성전자", "005930", "2026-11-02", 70000.0, 10.0),
        _trade("SK하이닉스", "000660", "2026-10-01", 100000.0, 5.0, sell=("2026-12-10", 120000.0)),
        _trade("오래된종목", "111111", "2025-03-03", 1000.0, 10.0, sell=("2025-06-02", 900.0)),
    ])


def _prices(job) -> list:
    """A PositionPriceJob.run_job stand-in: 77,000 for 005930, 110,000 for 000660."""
    quote = {"005930": 77000.0, "000660": 110000.0}
    return [{"index": i, "curr_price": quote.get(t, 0.0), "wk1": 1.5 if t == "005930" else 0.0, "wk2": 0.0,
             "mth1": 0.0} for i, t in enumerate(job._tickers)]


def _state(assets=None) -> HistoryState:
    return HistoryState(assets, clock=_clock, monotonic=time.monotonic)


def _loaded(assets=None) -> HistoryState:
    state = _state(assets)
    with patch("services.account.PositionPriceJob.run_job", _prices):
        assert state.reload()
    return state


def _kis(executions=(), deposit=1_000_000.0, holdings=None, **more) -> tuple:
    """A fetch_kis_account answer; `holdings` None: KIS sent no holdings to check against."""
    result = {"deposit": deposit, "cma": 0.0, "holdings": holdings, "holdings_complete": True,
              "executions": list(executions), "costs": None, "markets": {"005930": "KOSPI", "035720": "KOSPI"},
              "exec_error": "", "cma_error": "", "auto": False}
    result.update(more)
    return result, ""


class TestHistoryBook(unittest.TestCase):
    def setUp(self):
        _seed()

    def test_load_rows_and_kpis(self):
        state = _loaded()
        view = state.view()
        self.assertEqual([(r["ticker"], r["kind"]) for r in view["rows"]],
                         [("005930", "open"), ("000660", "closed"), ("111111", "closed")])       # newest buy first
        held, sold, old = view["rows"]
        self.assertEqual((held["curr_price"], held["curr_pl"], round(held["curr_pl_pct"], 6), held["wk1"]),
                         (77000.0, 70000.0, 10.0, 1.5))
        self.assertTrue(held["held"])
        self.assertEqual((sold["pl"], sold["pl_pct"], sold["days_held"], sold["curr_days"]), (100000.0, 20.0, 70, 7))
        # A sold lot's Position %: the price now against the sell price (opportunity cost).
        self.assertAlmostEqual(sold["curr_pl_pct"], (110000 - 120000) / 120000 * 100)
        self.assertFalse(old["curr_price"])                         # sold more than 30 days ago: not fetched
        kpis = {c["key"]: c for group in view["kpis"] for c in group}
        self.assertEqual([[c["key"] for c in g] for g in view["kpis"]],
                         [["stock_account", "deposit"], ["cost_basis", "eval_total", "pos_pl", "pos_pl_pct"]])
        self.assertEqual((kpis["cost_basis"]["text"], kpis["eval_total"]["text"]), ("700,000", "770,000"))
        self.assertEqual((kpis["pos_pl"]["text"], kpis["pos_pl"]["color"]), ("+70,000", "profit"))
        self.assertEqual((kpis["pos_pl_pct"]["text"], kpis["pos_pl_pct"]["color"]), ("+10.0%", "profit"))
        self.assertEqual((kpis["deposit"]["text"], kpis["stock_account"]["text"]), ("-", "770,000"))
        app_settings.set_value(app_settings.KEY_DEPOSIT, "230,000")
        kpis = {c["key"]: c for group in state.view()["kpis"] for c in group}
        self.assertEqual((kpis["deposit"]["text"], kpis["stock_account"]["text"]), ("230,000", "1,000,000"))

    def test_the_price_job_gets_what_the_tab_gives_it(self):
        book = svc.HistoryBook()
        book.load(trade_db.load_all_trades(), {})
        job, request = book.price_job(TODAY)
        self.assertEqual(job._tickers, ["111111", "000660", "005930"])          # closed first, then open
        self.assertEqual(job._skip_fetch, [True, False, False])                 # sold > 30 days ago: name only
        self.assertEqual(job._is_open, [False, False, True])
        self.assertEqual(job._buy_prices, [900.0, 120000.0, 70000.0])           # a sale is tested at its price
        self.assertEqual(job._buy_dates, ["2025-06-02", "2026-12-10", "2026-11-02"])
        self.assertEqual(len(request), 3)
        self.assertEqual(svc.HistoryBook().price_job(TODAY), (None, []))

    def test_a_failed_quote_keeps_the_last_price_and_a_reload_carries_it(self):
        state = _loaded()
        with patch("services.account.PositionPriceJob.run_job", lambda job: [
                {"index": i, "curr_price": 0.0} for i in range(3)]):
            state.reload()
        self.assertEqual(state.view()["rows"][0]["curr_price"], 77000.0)

    def test_a_result_for_a_record_that_changed_is_dropped(self):
        book = svc.HistoryBook()
        book.load(trade_db.load_all_trades(), {})
        _job, request = book.price_job(TODAY)
        book.open[0]["ticker"] = "999999"
        self.assertFalse(book.apply_prices([{"index": 2, "curr_price": 5.0}], request))
        self.assertFalse(book.apply_prices([{"index": 9, "curr_price": 5.0}], request))

    def test_the_price_test_s_split_puts_an_open_lot_in_current_shares(self):
        state = _state()
        with patch("services.account.PositionPriceJob.run_job", lambda job: [
                {"index": 2, "curr_price": 15400.0, "split": 5.0}]):
            state.reload()
        row = state.view()["rows"][0]
        self.assertEqual((row["qty"], row["buy_price"], row["split"], row["recorded_qty"]), (50.0, 14000.0, 5.0, 10.0))
        self.assertEqual(row["curr_pl"], 15400.0 * 50 - 700000.0)

    def test_minute_quotes(self):
        state = _loaded()
        version = state.version
        with patch("services.account.fetch_realtime_prices", return_value=({"005930": 78000.0, "000660": 0.0}, "")) as f:
            self.assertTrue(state.tick_quotes())
        self.assertEqual(f.call_args.args[:2], (["000660", "005930"], []))      # held + sold within 30 days
        rows = state.view()["rows"]
        self.assertEqual((rows[0]["curr_price"], rows[1]["curr_price"]), (78000.0, 110000.0))   # a 0 is no quote
        self.assertEqual(state.version, version + 1)
        with patch("services.account.fetch_realtime_prices", return_value=({}, "KR quotes failed")):
            self.assertTrue(state.tick_quotes())                    # the error text is news too
        self.assertEqual((state.error, state.view()["rows"][0]["curr_price"]), ("KR quotes failed", 78000.0))
        with patch("services.account.fetch_realtime_prices", return_value=({"005930": 78000.0}, "KR quotes failed")):
            self.assertFalse(state.tick_quotes())


    def test_the_quotes_are_kept_with_their_session_for_the_weekly_returns(self):
        # docs/ui.md 8.227
        now = [dt.datetime(2026, 12, 16, 8, 59)]
        state = _loaded()
        state._clock = lambda: now[0]

        def tick(price, usd=None):
            def fetch(kr, us, native):
                native.update({"QQQM": usd} if usd else {})
                return {"005930": price}, ""
            with patch("services.account.fetch_realtime_prices", side_effect=fetch), \
                    patch("data_fetcher.is_krx_open_day", side_effect=lambda day: day != dt.date(2026, 12, 25)):
                return state.tick_quotes()
        tick(78000.0)
        self.assertEqual(state.live_quotes(), {})                     # before the open: still the last close
        now[0] = dt.datetime(2026, 12, 16, 9, 1)
        version = state.version
        self.assertTrue(tick(78000.0))                                # the same price, now of today's session
        self.assertEqual(state.version, version + 1)
        self.assertEqual(state.live_quotes(), {"005930": (78000.0, "2026-12-16", "2026-12-16 09:01")})
        now[0] = dt.datetime(2026, 12, 16, 9, 2)
        self.assertFalse(tick(78000.0))                               # nothing new: no notice
        self.assertTrue(tick(78000.0, usd=(210.5, "2026-12-15")))
        self.assertEqual(state.live_quotes()["QQQM"], (210.5, "2026-12-15", "2026-12-16 09:02"))
        for day in (dt.datetime(2026, 12, 19, 11), dt.datetime(2026, 12, 25, 11)):       # a Saturday, a holiday
            now[0] = day
            tick(79000.0)
            self.assertEqual(state.live_quotes()["005930"][1], "2026-12-16")


class TestNewTradeRules(unittest.TestCase):
    OK = {"market": "US", "ticker": " qqqm ", "buy_date": "2026-12-1", "buy_price": "210.5", "qty": "3",
          "buy_amount": ""}

    def test_check_new_trade(self):
        trade, why = svc.check_new_trade(self.OK, "2026-12-17")
        self.assertEqual((trade, why), ({"market": "US", "ticker": "QQQM", "buy_date": "2026-12-01",
                                         "buy_price": 210.5, "qty": 3.0, "buy_amount": 631.5}, ""))
        self.assertEqual(svc.check_new_trade(dict(self.OK, buy_amount="1,000"), "2026-12-17")[0]["buy_amount"], 1000.0)
        for change, text in (({"market": "NYSE"}, "시장"), ({"ticker": " "}, "종목코드"),
                             ({"buy_date": "2026-12-18"}, "미래"), ({"buy_date": "12/01"}, "YYYY-MM-DD"),
                             ({"buy_price": "0"}, "0보다 큰"), ({"qty": "-1"}, "0보다 큰"),
                             ({"qty": "inf"}, "0보다 큰"), ({"buy_price": True}, "0보다 큰"),
                             ({"buy_amount": "-5"}, "매수 금액"), ({"buy_amount": "nan"}, "매수 금액")):
            trade, why = svc.check_new_trade(dict(self.OK, **change), "2026-12-17")
            self.assertIsNone(trade, change)
            self.assertIn(text, why, change)

    def test_commas_only_as_thousands_separators_and_no_percent(self):
        # code review/codex.md 2026-12-19: "12,50" was read as 1250 and "1%2" as 12.
        for text in ("12,50", "1,2,3", "1%2", "5%", "1e3", "1,234,"):
            with self.subTest(text=text):
                trade, why = svc.check_new_trade(dict(self.OK, buy_price=text), "2026-12-17")
                self.assertIsNone(trade)
                self.assertIn("0보다 큰", why)
        trade, _ = svc.check_new_trade(dict(self.OK, buy_price="1,234.50", qty="2"), "2026-12-17")
        self.assertEqual((trade["buy_price"], trade["buy_amount"]), (1234.5, 2469.0))
        self.assertEqual(svc.check_new_trade(dict(self.OK, qty=".5"), "2026-12-17")[0]["qty"], 0.5)

    def test_a_buy_date_before_1900_is_refused(self):
        # codex.md 2026-12-19: 0001-01-01 later overflowed Total Asset's start - 10 days.
        trade, why = svc.check_new_trade(dict(self.OK, buy_date="0001-01-01"), "2026-12-17")
        self.assertIsNone(trade)
        self.assertIn("1900-01-01", why)
        self.assertIsNotNone(svc.check_new_trade(dict(self.OK, buy_date="1900-01-01"), "2026-12-17")[0])

    def test_summary_is_the_dialog_s_line(self):
        trade, _ = svc.check_new_trade(self.OK, "2026-12-17")
        self.assertEqual(svc.new_trade_summary(trade, "Invesco NASDAQ 100 ETF").splitlines()[0],
                         "Invesco NASDAQ 100 ETF (QQQM) · 수량 3 · 단가 210.5 · 금액 631.5")
        self.assertIn("수정하거나 삭제할 수 없습니다", svc.new_trade_summary(trade, ""))


class TestKisFlow(unittest.TestCase):
    def setUp(self):
        _seed()
        self.assets = MagicMock()
        self.assets.run_cash_check.return_value = {"pending": 2}
        self.state = _loaded(self.assets)
        patcher = patch("services.account.PositionPriceJob.run_job", _prices)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_nothing_new_fills_the_deposit_and_runs_the_cash_check(self):
        with patch("services.account.fetch_kis_account", return_value=_kis()) as fetch:
            out = self.state.kis_preview()
        self.assertEqual(fetch.call_args.args[0], TODAY - dt.timedelta(days=svc.KIS_FIRST_LOOKBACK_DAYS))
        self.assertEqual((out["status"], out["cash_pending"]), ("none", 2))
        self.assertIn("새 체결 없음", out["message"])
        self.assertEqual(app_settings.get(app_settings.KEY_DEPOSIT), "1,000,000")
        balances, tickers, unattended = self.assets.run_cash_check.call_args.args
        self.assertEqual((balances["deposit"], tickers, unattended), (1_000_000.0, ["000660", "005930"], False))
        self.assertEqual(self.state.view()["message"], out["message"])

    def test_preview_saves_nothing_and_apply_saves_exactly_it(self):
        fills = [ex("2026-12-16", "7", "035720", "buy", 4, 50000.0, name="카카오")]
        with patch("services.account.fetch_kis_account", return_value=_kis(fills)):
            out = self.state.kis_preview()
        self.assertEqual(out["status"], "preview")
        self.assertIn("예수금 1,000,000원 · 새 체결 1건", out["head"])
        self.assertEqual([(r["date"], r["side_label"], r["name"], r["qty"], r["price"], r["applied"])
                          for r in out["rows"]], [("2026-12-16", "매수", "카카오", 4.0, 50000.0, True)])
        self.assertTrue(out["applicable"])
        self.assertEqual(len(trade_db.load_all_trades()), 3)                 # nothing saved yet
        self.assertTrue(self.state.view()["preview_waiting"])
        self.assertFalse(self.state.auto_sync())                             # never while a preview waits
        with self.assertRaises(LookupError):
            self.state.kis_apply("not-the-token")
        with patch("services.account.fetch_kis_account", return_value=_kis(fills)):
            again = self.state.kis_preview()                                 # a new query replaces the preview
        with self.assertRaises(LookupError):
            self.state.kis_apply(out["token"])                               # the replaced one is gone
        out = again
        got = self.state.kis_apply(out["token"])
        self.assertEqual((got["applied"], got["cash_pending"]), (1, 2))
        self.assertIn("체결 1건 반영", got["message"])
        trades = trade_db.load_all_trades()
        self.assertEqual(len(trades), 4)
        self.assertEqual(trade_db.load_kis_imports(), {"2026-12-16:7": (4.0, 200000.0)})
        self.assertEqual(self.state.view()["rows"][0]["ticker"], "035720")
        self.assets.refresh.assert_not_called()          # after_write: the route runs it in the background
        with self.assertRaises(LookupError):                                 # a plan is applied once
            self.state.kis_apply(out["token"])
        # The same fills again are nothing new (kis_imports).
        with patch("services.account.fetch_kis_account", return_value=_kis(fills)):
            self.assertEqual(self.state.kis_preview()["status"], "none")
        self.assertEqual(len(trade_db.load_all_trades()), 4)

    def test_a_plan_made_before_another_write_is_refused(self):
        fills = [ex("2026-12-16", "7", "035720", "buy", 4, 50000.0)]
        with patch("services.account.fetch_kis_account", return_value=_kis(fills)):
            out = self.state.kis_preview()
        with patch("services.universe.validate_ticker", return_value=(True, "Invesco QQQM", "")):
            self.state.add_trade(TestNewTradeRules.OK, confirm=True)
        with self.assertRaises(LookupError):
            self.state.kis_apply(out["token"])
        self.assertEqual(trade_db.load_kis_imports(), {})

    def test_an_old_preview_expires(self):
        now = [1000.0]
        state = HistoryState(self.assets, clock=_clock, monotonic=lambda: now[0])
        state.reload()
        with patch("services.account.fetch_kis_account",
                   return_value=_kis([ex("2026-12-16", "7", "035720", "buy", 4, 50000.0)])):
            out = state.kis_preview()
        now[0] += HistoryState.PREVIEW_TTL_S + 1
        self.assertFalse(state.view()["preview_waiting"])
        with self.assertRaises(LookupError):
            state.kis_apply(out["token"])

    def test_cancel_drops_the_preview(self):
        with patch("services.account.fetch_kis_account",
                   return_value=_kis([ex("2026-12-16", "7", "035720", "buy", 4, 50000.0)])):
            out = self.state.kis_preview()
        self.state.kis_cancel(out["token"])
        self.assertFalse(self.state.view()["preview_waiting"])
        with self.assertRaises(LookupError):
            self.state.kis_apply(out["token"])

    def test_failures_are_texts_not_crashes(self):
        with patch("services.account.fetch_kis_account", return_value=({"auto": False}, "KIS 500")):
            out = self.state.kis_preview()
        self.assertEqual(out["status"], "error")
        self.assertIn("KIS 500", out["message"])
        self.assertIsNone(app_settings.get(app_settings.KEY_DEPOSIT))
        with patch("services.account.fetch_kis_account", return_value=_kis(exec_error="timeout", deposit=float("nan"))):
            out = self.state.kis_preview()
        self.assertEqual(out["status"], "error")
        self.assertIn("timeout", out["message"])
        self.assertIsNone(app_settings.get(app_settings.KEY_DEPOSIT))        # an unreadable deposit saves no 0
        self.assertIn("읽지 못해", self.state.view()["message"])

    def test_one_kis_query_at_a_time(self):
        self.assertTrue(self.state._kis_lock.acquire(blocking=False))
        try:
            with patch("services.account.fetch_kis_account") as fetch:
                self.assertEqual(self.state.kis_preview()["status"], "busy")
                self.assertFalse(self.state.auto_sync())
            fetch.assert_not_called()
        finally:
            self.state._kis_lock.release()

    def test_the_unattended_import_applies_without_a_preview_every_half_hour(self):
        now = [1000.0]
        state = HistoryState(self.assets, clock=_clock, monotonic=lambda: now[0])
        state.reload()
        fills = [ex("2026-12-16", "7", "035720", "buy", 4, 50000.0)]
        with patch("services.account.fetch_kis_account", return_value=_kis(fills, auto=True)) as fetch:
            self.assertTrue(state.auto_sync())
            self.assertTrue(fetch.call_args.kwargs["auto"])
            self.assertFalse(state.auto_sync())                              # not again inside the interval
            self.assertEqual(fetch.call_count, 1)
            now[0] += HistoryState.KIS_AUTO_INTERVAL_S
            self.assertFalse(state.auto_sync())                              # asked again: nothing new
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(trade_db.load_all_trades()), 4)
        self.assertIn("KIS 자동 반영: 체결 1건", state.message)
        self.assertEqual(app_settings.get(app_settings.KEY_DEPOSIT), "1,000,000")
        # The deposit just read goes along, after an import and after nothing new (docs/ui.md 8.226).
        self.assertEqual([c.args[0]["deposit"] for c in self.assets.run_cash_check.call_args_list], [1_000_000.0] * 2)
        self.assertTrue(self.assets.run_cash_check.call_args.args[2])
        # A manual KIS 조회 counts as the latest run.
        with patch("services.account.fetch_kis_account", return_value=_kis()) as fetch:
            now[0] += HistoryState.KIS_AUTO_INTERVAL_S
            state.kis_preview()
            self.assertFalse(state.auto_sync())
            self.assertEqual(fetch.call_count, 1)

    def test_a_failed_unattended_import_changes_nothing(self):
        with patch("services.account.fetch_kis_account", return_value=({"auto": True}, "KIS down")):
            self.assertFalse(self.state.auto_sync())
        self.assertIn("KIS 자동 반영 실패", self.state.message)
        self.assertEqual(len(trade_db.load_all_trades()), 3)

    def test_add_trade_confirms_first_and_checks_the_ticker(self):
        with patch("services.universe.validate_ticker", return_value=(True, "Invesco QQQM", "")) as check:
            out = self.state.add_trade(TestNewTradeRules.OK, confirm=False)
            check.assert_called_once_with("US", "QQQM")
            self.assertEqual((out["status"], out["company"]), ("confirm", "Invesco QQQM"))
            self.assertEqual(len(trade_db.load_all_trades()), 3)
            out = self.state.add_trade(TestNewTradeRules.OK, confirm=True)
        self.assertEqual(out["status"], "saved")
        saved = [t for t in trade_db.load_all_trades() if t["ticker"] == "QQQM"]
        self.assertEqual([(t["company"], t["market"], t["buy_date"], t["qty"], t["buy_amount"], t["sell_date"])
                          for t in saved], [("Invesco QQQM", "US", "2026-12-01", 3.0, 631.5, "")])
        self.assertEqual(saved[0]["orig_key"], out["orig_key"])
        self.assets.refresh.assert_not_called()          # after_write: the route runs it in the background
        with patch("services.universe.validate_ticker", return_value=(False, "ZZZZ", "not found")):
            with self.assertRaises(ValueError) as caught:
                self.state.add_trade(dict(TestNewTradeRules.OK, ticker="zzzz"), confirm=True)
        self.assertIn("종목 정보를 찾을 수 없는", str(caught.exception))
        with patch("services.universe.validate_ticker") as check:
            with self.assertRaises(ValueError):
                self.state.add_trade(dict(TestNewTradeRules.OK, qty="0"), confirm=True)
            check.assert_not_called()                                        # a bad field never reaches the network
        self.assertEqual(len(trade_db.load_all_trades()), 4)

    def test_tick_reloads_on_a_new_day(self):
        day = [dt.datetime(2026, 12, 17, 23, 59)]
        state = HistoryState(self.assets, clock=lambda: day[0])
        with patch("services.account.fetch_kis_account", return_value=_kis(auto=True)), \
                patch("services.account.fetch_realtime_prices", return_value=({}, "")) as quotes:
            self.assertTrue(state.tick())                                    # before the first load: the load
            quotes.assert_not_called()
            state.tick()
            quotes.assert_called_once()
            day[0] = dt.datetime(2026, 12, 18, 0, 0)
            with patch.object(state, "reload", wraps=state.reload) as reload:
                state.tick()
            reload.assert_called_once()


class TestHistoryRoutes(unittest.TestCase):
    def setUp(self):
        _seed()
        patcher = patch("services.account.PositionPriceJob.run_job", _prices)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assets = AssetState(clock=_clock, job=lambda: None)
        self.assets.run_cash_check = MagicMock(return_value={"pending": 0})
        self.history = HistoryState(self.assets, clock=_clock)
        self.history.reload()
        self.app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False,
                              assets=self.assets, history=self.history)
        self._ctx = TestClient(self.app)
        self.client = self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)

    def _login(self):
        self.assertEqual(self.client.post("/api/login", json={"password": "pw"}).status_code, 200)

    def test_every_route_needs_the_session(self):
        self.assertEqual(self.client.get("/api/history").status_code, 401)
        with patch("services.account.fetch_kis_account") as fetch:
            self.assertEqual(self.client.post("/api/history/kis/preview").status_code, 401)
            fetch.assert_not_called()
        self.assertEqual(self.client.post("/api/history/kis/apply", json={"token": "x"}).status_code, 401)
        self.assertEqual(self.client.post("/api/history/kis/cancel", json={"token": "x"}).status_code, 401)
        self.assertEqual(self.client.post("/api/history/trades", json=dict(TestNewTradeRules.OK, confirm=True)).status_code, 401)
        self.assertEqual(len(trade_db.load_all_trades()), 3)

    def test_there_is_no_route_that_edits_or_deletes_a_trade(self):
        # docs/ui.md 8.54: trades are read-only.
        paths = {(m, r.path) for r in self.app.routes for m in getattr(r, "methods", ()) or ()}
        writes = {(m, p) for m, p in paths if p.startswith("/api/history") and m in ("PUT", "PATCH", "DELETE")}
        self.assertEqual(writes, set())

    def test_view_and_notice(self):
        self._login()
        got = self.client.get("/api/history").json()
        self.assertEqual([r["ticker"] for r in got["rows"]], ["005930", "000660", "111111"])
        self.assertEqual(got["kpis"][1][2]["text"], "+70,000")
        self.assertEqual(got["markets"], ["KOSPI", "KOSDAQ", "US"])
        with self.client.websocket_connect("/ws") as ws:
            types = [ws.receive_json()["type"] for _ in range(3)]
        self.assertEqual(types, ["universe", "assets", "history"])

    def test_kis_preview_apply_and_stale_token(self):
        self._login()
        fills = [ex("2026-12-16", "7", "035720", "buy", 4, 50000.0, name="카카오")]
        with patch("services.account.fetch_kis_account", return_value=_kis(fills)):
            out = self.client.post("/api/history/kis/preview").json()
        self.assertEqual((out["status"], len(out["rows"])), ("preview", 1))
        self.assertEqual(self.client.post("/api/history/kis/apply", json={"token": "nope"}).status_code, 409)
        with patch("services.account.fetch_kis_account", return_value=_kis(fills)):
            out = self.client.post("/api/history/kis/preview").json()
        with patch("trade_db.apply_kis_import", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(self.client.post("/api/history/kis/apply", json={"token": out["token"]}).status_code, 503)
        self.assertEqual(len(trade_db.load_all_trades()), 3)
        res = self.client.post("/api/history/kis/apply", json={"token": out["token"]})
        self.assertEqual((res.status_code, res.json()["applied"]), (200, 1))
        self.assertEqual(len(trade_db.load_all_trades()), 4)

    def test_add_trade_route(self):
        self._login()
        with patch("services.universe.validate_ticker", return_value=(True, "Invesco QQQM", "")):
            res = self.client.post("/api/history/trades", json=TestNewTradeRules.OK)
            self.assertEqual((res.status_code, res.json()["status"]), (200, "confirm"))
            self.assertEqual(len(trade_db.load_all_trades()), 3)
            bad = self.client.post("/api/history/trades", json=dict(TestNewTradeRules.OK, qty="0", confirm=True))
            self.assertEqual(bad.status_code, 422)
            self.assertIn("0보다 큰", bad.json()["detail"])
            res = self.client.post("/api/history/trades", json=dict(TestNewTradeRules.OK, confirm=True))
        self.assertEqual(res.json()["status"], "saved")
        self.assertEqual(len(trade_db.load_all_trades()), 4)


if __name__ == "__main__":
    unittest.main()
