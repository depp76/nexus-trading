"""Regression tests for the data-layer findings of the 2026-12-18 code review (the
server runs 24/7 on the Mac mini). No network: sessions and collectors are patched."""
import io
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import requests

import data.cache as dcache
import data.flows as flows
import data.history as history
from data import fx, krx_calendar, listing, market, market_pulse, quotes, rates, recovery, yield_curve
from data.collectors import kis, krx, naver, yahoo
from data.dart import documents, lock as dart_lock, store as dart_store, sync as dart_sync
from data.dart.client import DartApiError


def _reply(status=200, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    if status >= 400:
        r.raise_for_status.side_effect = requests.HTTPError(str(status))
    else:
        r.raise_for_status.return_value = None
    return r


# ── 1: Yahoo quotes behind a breaker ─────────────────────────────────────────

class TestYahooQuoteBreaker(unittest.TestCase):
    def test_three_failed_batches_put_the_feed_aside(self):
        with patch.object(yahoo, "_get_yf_crumb", return_value="c"), \
                patch.object(yahoo.time, "sleep"), \
                patch.object(dcache._YF_SESSION, "get", side_effect=requests.ConnectionError("down")) as get, \
                self.assertLogs("data.collectors.yahoo", level="WARNING") as logs:
            for _ in range(3):
                self.assertEqual(yahoo.yf_quote_batch(["AAPL"]), {})
            asked = get.call_count
            self.assertEqual(yahoo.yf_quote_batch(["AAPL"]), {})     # aside: no request
            self.assertEqual(get.call_count, asked)
        self.assertTrue(yahoo._QUOTE_BREAKER.aside())
        # One line per failed batch, without a traceback; one more when it is put aside.
        self.assertTrue(all(r.exc_info is None for r in logs.records))
        self.assertTrue(any("put aside" in r.getMessage() for r in logs.records))

    def test_a_batch_with_one_good_chunk_keeps_the_feed(self):
        good = _reply(payload={"quoteResponse": {"result": [{"symbol": "AAPL", "regularMarketPrice": 1.0}]}})
        calls = []

        def get(*_a, **kw):
            calls.append(kw["params"]["symbols"])
            if kw["params"]["symbols"].startswith("AAPL"):
                return good
            raise requests.ConnectionError("chunk lost")

        with patch.object(yahoo, "_get_yf_crumb", return_value="c"), patch.object(yahoo.time, "sleep"), \
                patch.object(dcache._YF_SESSION, "get", side_effect=get), \
                self.assertLogs("data.collectors.yahoo", level="WARNING"):
            for _ in range(4):
                self.assertIn("AAPL", yahoo.yf_quote_batch(["AAPL", "MSFT"], chunk_size=1))
        self.assertEqual(yahoo._QUOTE_BREAKER.fails, 0)

    def test_a_failed_crumb_is_not_asked_again_for_a_minute(self):
        with patch.object(dcache._YF_SESSION, "get", side_effect=requests.ConnectionError("down")) as get, \
                self.assertLogs("data.cache", level="INFO"):
            self.assertEqual(dcache._get_yf_crumb(), "")
            self.assertEqual(dcache._get_yf_crumb(force_refresh=True, stale_crumb="old"), "")
        self.assertEqual(get.call_count, 1)


# ── 2: USD/KRW fallback ──────────────────────────────────────────────────────

class TestUsdKrwFallback(unittest.TestCase):
    def setUp(self):
        saved = dict(dcache._USD_KRW_CACHE)
        self.addCleanup(lambda: (dcache._USD_KRW_CACHE.clear(), dcache._USD_KRW_CACHE.update(saved)))
        dcache._USD_KRW_CACHE.update(rate=None, df=None, fetched_at=None, failed_at=None, source=None)
        memo = dict(fx._BASE_MEMO)
        self.addCleanup(lambda: fx._BASE_MEMO.update(memo))

    def test_cold_start_serves_the_newest_base_rate_not_the_constant(self):
        fx._BASE_MEMO["rows"] = {"2026-12-16": 1471.5, "2026-12-17": 1468.0}
        with patch.object(fx, "_fetch_usd_krw_history", side_effect=requests.ConnectionError("down")), \
                self.assertLogs("data.fx", level="WARNING") as logs:
            self.assertEqual(fx.get_usd_krw_rate(), 1468.0)
        self.assertIn("base rate of 2026-12-17", logs.output[0])
        self.assertEqual(dcache._USD_KRW_CACHE["source"], "the base rate of 2026-12-17")

    def test_without_a_base_rate_the_constant_is_named(self):
        fx._BASE_MEMO["rows"] = {}
        with patch.object(fx, "_fetch_usd_krw_history", side_effect=requests.ConnectionError("down")), \
                self.assertLogs("data.fx", level="WARNING") as logs:
            self.assertEqual(fx.get_usd_krw_rate(), fx._USD_KRW_FALLBACK)
        self.assertIn("the constant", logs.output[0])

    def test_a_fallback_is_not_served_later_as_a_fetched_rate(self):
        fx._BASE_MEMO["rows"] = {}
        with patch.object(fx, "_fetch_usd_krw_history", side_effect=requests.ConnectionError("down")), \
                self.assertLogs("data.fx", level="WARNING"):
            fx.get_usd_krw_rate()
        fx._BASE_MEMO["rows"] = {"2026-12-17": 1468.0}       # the base rates came in meanwhile
        dcache._USD_KRW_CACHE["failed_at"] -= fx._USD_KRW_RETRY_AFTER
        with patch.object(fx, "_fetch_usd_krw_history", side_effect=requests.ConnectionError("down")), \
                self.assertLogs("data.fx", level="WARNING"):
            self.assertEqual(fx.get_usd_krw_rate(), 1468.0)


# ── 3: an index investor-trend error body ────────────────────────────────────

class TestIndexInvestorTrendShape(unittest.TestCase):
    def test_an_error_body_gives_no_rows(self):
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(payload={"code": "E", "message": "x"})), \
                self.assertLogs("data.collectors.naver", level="WARNING"):
            self.assertEqual(naver._fetch_index_investor_trend("KOSPI", days=3), [])

    def test_an_odd_item_is_skipped_not_raised(self):
        days = [{"localTradedAt": "2026-12-17", "closePrice": "2,500"}, "junk"]
        trend = _reply(payload={"foreignValue": "1", "institutionalValue": "2", "personalValue": "-3"})
        with patch.object(naver._NAVER_SESSION, "get", side_effect=[_reply(payload=days), trend]):
            rows = naver._fetch_index_investor_trend("KOSPI", days=2)
        self.assertEqual([r["Date"] for r in rows], ["2026.12.17"])


# ── 4: KIS switched off is not asked for Naver's missing chunks ──────────────

class TestKisRestWhenDisabled(unittest.TestCase):
    def test_disabled_kis_is_not_asked(self):
        kis.disable_kis("preview")
        self.addCleanup(kis.disable_kis, "")
        with patch.object(quotes, "_kis_stock") as kis_stock:
            self.assertEqual(quotes._kis_rest(["005930"], False), {})
        kis_stock.assert_not_called()


# ── 5: the day's final VKOSPI ────────────────────────────────────────────────

class TestVkospiFinal(unittest.TestCase):
    def test_the_kept_final_figure_is_served_without_kis(self):
        now = datetime(2026, 12, 17, 16, 0, tzinfo=kis._KST)        # a Thursday, after 15:45
        market._VKOSPI_FINAL[now.date()] = (18.5, -0.4)
        with patch.object(market, "is_krx_open_day", return_value=True), \
                patch.object(market, "fetch_kis_index_quote") as ask:
            self.assertEqual(market._vkospi_live(now), (18.5, -0.4))
        ask.assert_not_called()


# ── 6: shared sessions ───────────────────────────────────────────────────────

class TestSharedSessions(unittest.TestCase):
    def test_listing_rates_and_fx_never_call_requests_get(self):
        self.assertIsInstance(dcache._HTTP_SESSION.get_adapter("https://x"), dcache.SharedTlsAdapter)
        for mod in (listing, rates, fx):
            src = open(mod.__file__, encoding="utf-8").read()
            self.assertNotIn("requests.get(", src, mod.__name__)


# ── 7: module memos stay bounded ─────────────────────────────────────────────

class TestBoundedMemos(unittest.TestCase):
    def test_empty_history_memo_drops_expired_entries(self):
        old = time.monotonic() - history._EMPTY_RETRY_SEC - 1
        for i in range(history._EMPTY_PRUNE_AT):
            history._EMPTY_AT[(f"T{i}", "2025-01-01")] = (old, False)
        history._remember_empty(("NEW", "2025-01-02"), False)
        self.assertEqual(list(history._EMPTY_AT), [("NEW", "2025-01-02")])

    def test_past_flows_keep_the_recent_sessions_per_market(self):
        def body(url):
            return {"foreignValue": "1", "institutionalValue": "2", "personalValue": "3"}
        with patch.object(market_pulse, "_get", side_effect=body):
            for i in range(30):
                market_pulse._past_flows("KOSPI", f"202611{i + 1:02d}")
            market_pulse._past_flows("KOSDAQ", "20261101")
        kospi = sorted(d for m, d in market_pulse._PAST_FLOWS if m == "KOSPI")
        self.assertEqual(len(kospi), market_pulse._PAST_FLOWS_KEEP)
        self.assertEqual(kospi[-1], "20261130")
        self.assertIn(("KOSDAQ", "20261101"), market_pulse._PAST_FLOWS)

    def test_flows_session_memo_drops_old_days(self):
        with patch.object(flows, "get_krx_sessions", return_value=[]):
            for i in range(30):
                flows._last_expected_session(date(2026, 11, 1) + timedelta(days=i))
        self.assertLessEqual(len(flows._SESSION_MEMO), flows._SESSION_MEMO_DAYS + 1)

    def test_open_day_memo_keeps_the_newest_days(self):
        self.addCleanup(krx_calendar._OPEN_DAY_MEMO.clear)
        krx_calendar._OPEN_DAY_MEMO.clear()
        with patch.object(krx_calendar, "get_krx_sessions", side_effect=lambda a, b: [a]):
            for i in range(100):
                krx_calendar.is_krx_open_day(date(2026, 1, 1) + timedelta(days=i))
        self.assertLess(len(krx_calendar._OPEN_DAY_MEMO), krx_calendar._OPEN_DAY_PRUNE_AT)
        self.assertIn(date(2026, 1, 1) + timedelta(days=99), krx_calendar._OPEN_DAY_MEMO)


# ── 8: fdr_call's threads are capped ─────────────────────────────────────────

class TestFdrThreadCap(unittest.TestCase):
    def test_a_call_past_the_cap_is_refused_at_once(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def hang():
            release.wait(5)

        with patch.object(dcache, "FDR_MAX_THREADS", 1), self.assertLogs("data.cache", level="WARNING"):
            with self.assertRaises(dcache.FdrTimeout):
                dcache.fdr_call(hang, timeout=0.05)            # times out; its thread stays
            started = time.monotonic()
            with self.assertRaises(dcache.FdrTimeout):
                dcache.fdr_call(lambda: 1, timeout=5)           # refused, not waited for
            self.assertLess(time.monotonic() - started, 1.0)
        release.set()
        for _ in range(100):
            if not dcache._FDR_THREADS:
                break
            time.sleep(0.01)
        self.assertEqual(dcache.fdr_call(lambda: 2), 2)        # the slot is free again


# ── 9: KR3Y backs off with nothing cached ────────────────────────────────────

class TestKr3yBackoff(unittest.TestCase):
    def test_a_cold_failure_is_not_retried_within_the_backoff(self):
        dcache._KR3Y_CACHE["df"] = None
        with patch.object(naver._NAVER_SESSION, "get", side_effect=requests.ConnectionError("down")) as get, \
                self.assertLogs("data.collectors.naver", level="WARNING"):
            self.assertIsNone(naver._get_kr3y_df())
            asked = get.call_count
            self.assertIsNone(naver._get_kr3y_df())
        self.assertEqual(get.call_count, asked)
        dcache._KR3Y_CACHE["failed_at"] -= naver._KR3Y_FAIL_BACKOFF
        with patch.object(naver._NAVER_SESSION, "get", side_effect=requests.ConnectionError("down")) as get, \
                self.assertLogs("data.collectors.naver", level="WARNING"):
            naver._get_kr3y_df()
        self.assertGreater(get.call_count, 0)


# ── 10: the network's return forgets the cool-downs ──────────────────────────

class TestForgetCooldowns(unittest.TestCase):
    def test_cooldowns_are_cleared_and_values_kept(self):
        saved = (dict(krx._VKOSPI_LAST_FAIL_TS), dict(krx._VKOSPI_KIS_FAIL_TS), dict(krx._VKOSPI_PDF_CACHE))
        self.addCleanup(lambda: (krx._VKOSPI_LAST_FAIL_TS.update(saved[0]), krx._VKOSPI_KIS_FAIL_TS.update(saved[1]),
                                 krx._VKOSPI_PDF_CACHE.update(saved[2])))
        krx._VKOSPI_LAST_FAIL_TS["ts"] = krx._VKOSPI_KIS_FAIL_TS["ts"] = time.time()
        krx._VKOSPI_PDF_CACHE.update(checked_at=datetime.now(), failed=True)
        market_pulse._HY.update(retry_at=time.monotonic() + 999, value={"v": 1})
        yield_curve._YEARS[2026] = {"days": {"2026-12-17": [1.0]}, "final": False, "at": None,
                                    "retry_at": time.monotonic() + 999}
        recovery.forget_network_failures()
        self.assertEqual((krx._VKOSPI_LAST_FAIL_TS["ts"], krx._VKOSPI_KIS_FAIL_TS["ts"]), (0.0, 0.0))
        self.assertIsNone(krx._VKOSPI_PDF_CACHE["checked_at"])
        self.assertNotIn("retry_at", market_pulse._HY)
        self.assertEqual(market_pulse._HY["value"], {"v": 1})
        self.assertNotIn("retry_at", yield_curve._YEARS[2026])
        self.assertIn("2026-12-17", yield_curve._YEARS[2026]["days"])

    def test_a_successful_vkospi_check_keeps_its_stamp(self):
        saved = dict(krx._VKOSPI_PDF_CACHE)
        self.addCleanup(krx._VKOSPI_PDF_CACHE.update, saved)
        stamp = datetime.now()
        krx._VKOSPI_PDF_CACHE.update(checked_at=stamp, failed=False)
        recovery.forget_network_failures()
        self.assertEqual(krx._VKOSPI_PDF_CACHE["checked_at"], stamp)


# ── 11: the Korean clock ─────────────────────────────────────────────────────

class _UtcClock(datetime):
    """A machine on UTC: 2026-12-17 23:30 UTC is 2026-12-18 08:30 KST."""
    @classmethod
    def now(cls, tz=None):
        utc = datetime(2026, 12, 17, 23, 30, tzinfo=UTC)
        return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)


class TestNowKst(unittest.TestCase):
    def test_now_kst_is_the_korean_wall_clock_whatever_the_machine_zone(self):
        self.assertEqual(dcache.now_kst(_UtcClock), datetime(2026, 12, 18, 8, 30))
        with patch.object(dcache, "datetime", _UtcClock):
            self.assertEqual(dcache.now_kst(), datetime(2026, 12, 18, 8, 30))
            self.assertEqual(dcache.start_date(), (date(2026, 12, 18) - timedelta(days=410)).isoformat())

    def test_a_pinned_naive_clock_is_returned_as_it_is(self):
        pinned = MagicMock()
        pinned.now.return_value = datetime(2026, 9, 28, 8, 30)
        self.assertEqual(dcache.now_kst(pinned), datetime(2026, 9, 28, 8, 30))


# ── 12: DART ─────────────────────────────────────────────────────────────────

class TestDartFixes(unittest.TestCase):
    def test_a_crashed_lock_is_trusted_minutes_not_hours(self):
        self.assertLessEqual(dart_lock.STALE_AFTER, 30 * 60)
        self.assertGreaterEqual(dart_lock.STALE_AFTER, 10 * dart_lock.BEAT_EVERY)

    def test_stored_version_tells_a_new_file_from_an_error(self):
        conn = sqlite3.connect(":memory:")
        self.assertIsNone(dart_store._stored_version(conn))           # no sync_state: a new file
        conn.execute("CREATE TABLE sync_state(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO sync_state VALUES ('schema_version', '7')")
        self.assertEqual(dart_store._stored_version(conn), 7)
        locked = MagicMock()
        locked.execute.side_effect = sqlite3.OperationalError("database is locked")
        with self.assertRaises(sqlite3.OperationalError):
            dart_store._stored_version(locked)

    def test_an_integrity_error_is_the_period_s_not_the_run_s(self):
        self.assertFalse(dart_sync._stops_run(sqlite3.IntegrityError("UNIQUE constraint failed")))
        self.assertTrue(dart_sync._stops_run(sqlite3.OperationalError("disk I/O error")))
        self.assertTrue(dart_sync._stops_run(sqlite3.DatabaseError("database disk image is malformed")))
        self.assertFalse(dart_sync._stops_run(ValueError("odd reply")))


class TestDocumentIncomeCache(unittest.TestCase):
    RCEPT = "20220516000123"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, "document", self.RCEPT[:4], f"{self.RCEPT}_is.xml")

    def _client(self, error=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(f"{self.RCEPT}.xml", "<DOCUMENT><P>no statement here</P></DOCUMENT>")
        client = MagicMock()
        if error is not None:
            client.get_bytes.side_effect = error
        else:
            client.get_bytes.return_value = buf.getvalue()
        return client

    def _cache(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def _read(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    def test_not_found_is_cached_with_the_reader_version(self):
        client = self._client()
        self.assertIsNone(documents.fetch_document_income(client, self.RCEPT, "11013", self.dir))
        self.assertEqual(self._read(), f"<!--no_statement:v{documents.READER_VERSION}-->")
        self.assertIsNone(documents.fetch_document_income(client, self.RCEPT, "11013", self.dir))
        self.assertEqual(client.get_bytes.call_count, 1)                # this reader: not asked again

    def test_an_older_reader_s_not_found_is_asked_again(self):
        self._cache(f"<!--no_statement:v{documents.READER_VERSION - 1}-->")
        client = self._client()
        documents.fetch_document_income(client, self.RCEPT, "11013", self.dir)
        self.assertEqual(client.get_bytes.call_count, 1)

    def test_the_old_empty_marker_is_asked_again_once(self):
        self._cache("")
        client = self._client()
        documents.fetch_document_income(client, self.RCEPT, "11013", self.dir)
        documents.fetch_document_income(client, self.RCEPT, "11013", self.dir)
        self.assertEqual(client.get_bytes.call_count, 1)

    def test_no_document_stays_final(self):
        client = self._client(error=DartApiError("014", "no file"))
        self.assertIsNone(documents.fetch_document_income(client, self.RCEPT, "11013", self.dir))
        self.assertIsNone(documents.fetch_document_income(client, self.RCEPT, "11013", self.dir))
        self.assertEqual(client.get_bytes.call_count, 1)
        self.assertEqual(self._read(), documents._NO_DOCUMENT)


if __name__ == "__main__":
    unittest.main()
