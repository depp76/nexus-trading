"""tests/test_review_2026_11_20_history.py — regression tests for the
2026-11-20 reviews (review_codex.md #1-#4, review_agy.md C2/H6/H17/H18/M2/M4/
M7/M12/M13) in the Trading History / KIS sync area. No network: every KIS and
Yahoo call is patched; settings writes go to the test's own app_settings.json."""
import json
import os
import sqlite3
import unittest

import requests
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


import trade_db  # noqa: E402
from data.collectors import kis  # noqa: E402
from tests.test_trade_db import TempDBMixin  # noqa: E402
from portfolio.kis_sync import plan_kis_import  # noqa: E402


def ex(date, order_no, ticker, side, qty, price, name=None, time="090000"):
    """A parsed execution (data.collectors.kis.parse_execution shape)."""
    return {"date": date, "time": time, "order_no": order_no, "ticker": ticker, "name": name or f"N{ticker}",
            "side": side, "qty": float(qty), "amount": float(qty) * price, "price": float(price)}


def lot(key, ticker, buy_date, qty, price, name=None, market="KOSPI"):
    return {"orig_key": key, "company": name or f"N{ticker}", "market": market, "ticker": ticker,
            "buy_date": buy_date, "buy_price": price, "qty": float(qty), "buy_amount": qty * price,
            "sell_date": "", "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}


# ── review_codex.md #1: a skipped sell keeps the next query range open ──────


# ── review_codex.md #2: FIFO across a later-imported older buy ──────────────
class TestFifoWithOlderImportedBuy(unittest.TestCase):

    def test_the_oldest_buy_is_closed_first(self):
        table_lot = lot("k10", "005930", "2026-11-10", 1, 200.0)
        plan = plan_kis_import([ex("2026-11-01", "1", "005930", "buy", 1, 100.0),
                                ex("2026-11-15", "2", "005930", "sell", 1, 300.0)], {}, [table_lot])
        closed = [r for r in plan.records if r["sell_date"]]
        self.assertEqual(len(closed), 1)
        c = closed[0]
        self.assertEqual((c["buy_date"], c["buy_amount"], c["sell_amount"]), ("2026-11-01", 100.0, 300.0))
        self.assertEqual(c["sell_amount"] - c["buy_amount"], 200.0)                # realized P/L
        self.assertNotIn("k10", [r["orig_key"] for r in plan.records])           # the 11-10 lot stays open
        self.assertEqual(table_lot["sell_date"], "")


# ── review_codex.md #3: an unreadable deposit keeps the field ──────────────


# ── review_codex.md #4: ledger-only symbols and balance paging ──────────────
class TestHoldingsReconciliation(unittest.TestCase):

    def test_ledger_only_kr_symbol_is_reported_and_us_is_not(self):
        lots = [lot("a", "005930", "2026-10-01", 1, 100.0, name="삼성전자"),
                lot("u", "AAPL", "2026-10-01", 1, 100.0, market="US")]
        plan = plan_kis_import([], {}, lots, holdings=[])
        self.assertEqual(len(plan.warnings), 1)
        self.assertIn("삼성전자(005930)", plan.warnings[0])
        self.assertIn("KIS 잔고 0주", plan.warnings[0])

    def test_incomplete_paging_withholds_missing_symbols_only(self):
        lots = [lot("a", "005930", "2026-10-01", 1, 100.0), lot("b", "000660", "2026-10-01", 1, 100.0)]
        plan = plan_kis_import([], {}, lots, holdings=[{"ticker": "000660", "qty": 3.0}], holdings_complete=False)
        self.assertEqual(len(plan.warnings), 1)                 # 000660 differs; 005930 is withheld
        self.assertIn("000660", plan.warnings[0])

    def _page(self, tickers, cont):
        r = MagicMock()
        r.json.return_value = {"rt_cd": "0", "output1": [{"pdno": t, "prdt_name": t, "hldg_qty": "1"} for t in tickers],
                               "output2": [{"dnca_tot_amt": "10"}], "ctx_area_fk100": "F", "ctx_area_nk100": "N"}
        r.headers = {"tr_cont": cont}
        return r

    def test_balance_reads_every_page(self):
        calls = []

        def fake_get(path, tr_id, params, timeout, tr_cont=""):
            calls.append((params["CTX_AREA_FK100"], tr_cont))
            return self._page(["000001"], "M") if len(calls) == 1 else self._page(["000002"], "D")

        with patch.object(kis, "_get_kis_account", return_value=("12345678", "01")), \
                patch.object(kis, "_kis_get", side_effect=fake_get), patch.object(kis.time, "sleep"):
            bal = kis.fetch_account_balance()
        self.assertEqual([h["ticker"] for h in bal["holdings"]], ["000001", "000002"])
        self.assertTrue(bal["holdings_complete"])
        self.assertEqual(calls, [("", ""), ("F", "N")])


# ── review_agy M12-1: one order on several rows ─────────────────────────────
class TestDuplicateOrderRows(unittest.TestCase):

    def test_duplicated_order_is_imported_once(self):
        e = ex("2026-11-20", "1", "005930", "buy", 10, 100.0)
        plan = plan_kis_import([e, dict(e)], {}, [])
        self.assertEqual(len(plan.records), 1)
        self.assertEqual(plan.records[0]["qty"], 10.0)
        self.assertEqual(plan.imports, [("2026-11-20:1", 10.0, 1000.0)])
        grown = dict(e, qty=15.0, amount=1500.0)
        self.assertEqual(plan_kis_import([e, grown], {}, []).records[0]["qty"], 15.0)   # largest fill wins


# ── review_agy M2: trade_db ─────────────────────────────────────────────────
class TestTradeDb(TempDBMixin, unittest.TestCase):

    def test_wal_is_set_by_init_db(self):
        conn = sqlite3.connect(trade_db._DB_FILE)
        try:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        finally:
            conn.close()

    def test_kis_imports_reject_non_finite_numbers(self):
        with self.assertRaises(ValueError):
            trade_db.apply_kis_import([lot(None, "005930", "2026-11-20", 1, 1.0)], [("2026-11-20:1", float("inf"), 1.0)])
        self.assertEqual(trade_db.load_all_trades(), [])
        self.assertEqual(trade_db.load_kis_imports(), {})

    def test_bad_legacy_snapshot_row_is_skipped(self):
        with open(trade_db._ASSET_JSON, "w", encoding="utf-8") as f:
            json.dump([{"date": "2026-01-02", "total": "n/a"}, {"date": "2026-01-09", "total": 100.0},
                       {"date": "2026-01-16", "total": "inf"}], f)
        conn = trade_db._connect()
        try:
            conn.execute("DELETE FROM migrations")
            conn.commit()
            trade_db._migrate_asset_records_json(conn)
        finally:
            conn.close()
        self.assertEqual(trade_db.load_asset_records(), [{"date": "2026-01-09", "total": 100.0, "manual": True}])


# ── review_agy M4: KIS collector ────────────────────────────────────────────
class TestKisCollector(unittest.TestCase):

    def setUp(self):
        self._keys = dict(kis._KIS_KEYS_CACHE)
        self._token = dict(kis._KIS_TOKEN_CACHE)
        kis._KIS_KEYS_CACHE.clear()

    def tearDown(self):
        kis._KIS_KEYS_CACHE.clear()
        kis._KIS_KEYS_CACHE.update(self._keys)
        kis._KIS_TOKEN_CACHE.update(self._token)

    def test_keys_are_read_once_and_cached_as_a_pair(self):
        with patch.object(kis, "_read_kis_keys", return_value=("k", "s")) as read:
            self.assertEqual(kis._get_kis_keys(), ("k", "s"))
            self.assertEqual(kis._get_kis_keys(), ("k", "s"))
        read.assert_called_once()

    def _resp(self, status, body):
        r = MagicMock()
        r.status_code = status
        r.json.return_value = body
        return r

    def test_refused_token_is_dropped_and_the_call_retried_once(self):
        kis._KIS_TOKEN_CACHE.update(token="old", expires=1e18)
        tokens = iter(["old", "new"])
        replies = [self._resp(500, {"rt_cd": "1", "msg_cd": "EGW00123"}), self._resp(200, {"rt_cd": "0"})]
        with patch.object(kis, "_kis_headers", side_effect=lambda tr_id: {"authorization": f"Bearer {next(tokens)}"}), \
                patch.object(kis._KIS_SESSION, "get", side_effect=replies) as get, \
                patch.object(kis, "_load_kis_token_cache", return_value={"token": "old"}), \
                patch.object(kis, "_save_kis_token_cache") as save:
            r = kis._kis_get("/x", "TR", {}, timeout=1)
        self.assertEqual(r.json(), {"rt_cd": "0"})
        self.assertEqual(get.call_count, 2)
        self.assertIsNone(kis._KIS_TOKEN_CACHE["token"])
        save.assert_called_once_with({})

    def test_401_is_retried_only_once(self):
        with patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"}), \
                patch.object(kis._KIS_SESSION, "get", return_value=self._resp(401, {})) as get, \
                patch.object(kis, "_load_kis_token_cache", return_value={}), \
                patch.object(kis, "_save_kis_token_cache"):
            r = kis._kis_get("/x", "TR", {}, timeout=1)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(get.call_count, 2)


# ── 2026-12-16: token issuance refused with 403 (once-a-minute limit) ───────
class TestKisTokenIssuance(unittest.TestCase):

    def setUp(self):
        self._keys = dict(kis._KIS_KEYS_CACHE)
        self._token = dict(kis._KIS_TOKEN_CACHE)
        self._fail = dict(kis._KIS_TOKEN_FAIL)
        kis._KIS_KEYS_CACHE.update(appkey="k", appsecret="s")
        kis._KIS_TOKEN_CACHE.update(token=None, expires=0)
        kis._KIS_TOKEN_FAIL.update(until=0.0, error=None)
        self._patches = [
            patch.object(kis, "_get_kis_keys", return_value=("k", "s")),
            patch.object(kis, "_load_kis_token_cache", return_value={}),
            patch.object(kis, "_save_kis_token_cache"),
            patch.object(kis.time, "sleep"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        kis._KIS_KEYS_CACHE.clear()
        kis._KIS_KEYS_CACHE.update(self._keys)
        kis._KIS_TOKEN_CACHE.update(self._token)
        kis._KIS_TOKEN_FAIL.update(self._fail)

    @staticmethod
    def _reply(status, body):
        r = requests.Response()
        r.status_code = status
        r.url = "https://openapi.koreainvestment.com:9443/oauth2/tokenP"
        r._content = json.dumps(body).encode()
        return r

    def test_403_is_not_retried_and_pauses_further_requests(self):
        refused = self._reply(403, {"error_code": "EGW00133",
                                    "error_description": "접근토큰 발급 잠시 후 다시 시도하세요(1분당 1회)"})
        with patch.object(kis._KIS_SESSION, "post", return_value=refused) as post:
            with self.assertRaises(requests.HTTPError) as first:
                kis._get_kis_token()
            with self.assertRaises(requests.HTTPError):
                kis._get_kis_token()
        self.assertEqual(post.call_count, 1)
        self.assertEqual(kis.kis_error_text(first.exception),
                         "KIS 403 tokenP: EGW00133 접근토큰 발급 잠시 후 다시 시도하세요(1분당 1회)")

    def test_issuance_is_asked_again_after_the_pause(self):
        refused = self._reply(403, {"error_code": "EGW00133"})
        issued = self._reply(200, {"access_token": "t", "expires_in": 86400})
        with patch.object(kis._KIS_SESSION, "post", side_effect=[refused, issued]) as post:
            with self.assertRaises(requests.HTTPError):
                kis._get_kis_token()
            kis._KIS_TOKEN_FAIL["until"] = 0.0
            self.assertEqual(kis._get_kis_token(), ("t", "k", "s"))
        self.assertEqual(post.call_count, 2)
        self.assertIsNone(kis._KIS_TOKEN_FAIL["error"])

    def test_server_error_is_still_retried(self):
        issued = self._reply(200, {"access_token": "t", "expires_in": 86400})
        with patch.object(kis._KIS_SESSION, "post", side_effect=[self._reply(502, {}), issued]) as post:
            self.assertEqual(kis._get_kis_token()[0], "t")
        self.assertEqual(post.call_count, 2)


# ── review_agy M7: realtime thread and reload ───────────────────────────────


# ── review_agy H6: replies from retired threads ─────────────────────────────


# ── review_agy H17: debounced settings flushed ──────────────────────────────


# ── review_agy H18 / M12-6: trade edit dialogs ──────────────────────────────


# ── review_agy C2: TradeEntryDialog while the ticker check runs ─────────────


# ── review_agy M12-4 / M12-7: history tab numbers ───────────────────────────

# ── review_agy M13: labels ──────────────────────────────────────────────────


if __name__ == "__main__":
    unittest.main()


