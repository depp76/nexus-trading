"""Data-layer fixes of code review/gemini.md 2026-12-19 (데이터 계층)."""
import json
import math
import os
import threading
import unittest
from datetime import date, datetime
from unittest import mock

import data.cache as dcache
from data import fx, raw_prices, recovery
from data.collectors import kis, krx, yahoo
from data.dart import lock as lockmod
from data.dart.lock import SyncLock
from tests.test_dart import _TmpMixin


# ── 1: the network's return forgets Yahoo's, the crumb's, KR 3Y's and USD/KRW's failures ──

class TestForgetMoreFailures(unittest.TestCase):
    def setUp(self):
        saved = (dcache._YF_CRUMB_FAILED_AT, dict(dcache._KR3Y_CACHE), dict(dcache._USD_KRW_CACHE))

        def restore():
            dcache._YF_CRUMB_FAILED_AT = saved[0]
            dcache._KR3Y_CACHE.clear()
            dcache._KR3Y_CACHE.update(saved[1])
            dcache._USD_KRW_CACHE.clear()
            dcache._USD_KRW_CACHE.update(saved[2])
            yahoo._QUOTE_BREAKER.reset()
        self.addCleanup(restore)

    def test_stamps_and_breaker_are_cleared(self):
        with self.assertLogs("data.collectors.yahoo", level="WARNING"):
            for _ in range(yahoo._QUOTE_BREAKER.fails_to_skip):
                yahoo._QUOTE_BREAKER.failed("down")
        self.assertTrue(yahoo._QUOTE_BREAKER.aside())
        dcache._YF_CRUMB_FAILED_AT = 123.0
        dcache._KR3Y_CACHE["failed_at"] = datetime.now()
        dcache._USD_KRW_CACHE.update(rate=1400.0, df=None, failed_at=dcache.now_kst(), source="the constant")

        recovery.forget_network_failures()

        self.assertFalse(yahoo._QUOTE_BREAKER.aside())
        self.assertEqual(yahoo._QUOTE_BREAKER.fails, 0)
        self.assertIsNone(dcache._YF_CRUMB_FAILED_AT)
        self.assertIsNone(dcache._KR3Y_CACHE["failed_at"])
        self.assertEqual(dcache._USD_KRW_CACHE["rate"], 1400.0)                   # the value is kept
        # A fallback rate without a series is asked for again at the next call.
        self.assertTrue(fx._usd_krw_refetch_due(dcache._USD_KRW_CACHE))

    def test_a_rate_that_never_failed_keeps_no_stamp(self):
        dcache._USD_KRW_CACHE.update(rate=1400.0, df=None, failed_at=None)
        recovery.forget_network_failures()
        self.assertIsNone(dcache._USD_KRW_CACHE["failed_at"])


# ── 2: FeedBreaker.reset takes the lock ──────────────────────────────────────

class TestBreakerResetLocked(unittest.TestCase):
    def test_reset_waits_for_the_lock(self):
        breaker = dcache.FeedBreaker("test")
        breaker.fails = 5
        done = threading.Event()
        with breaker._lock:
            t = threading.Thread(target=lambda: (breaker.reset(), done.set()))
            t.start()
            self.assertFalse(done.wait(0.2))            # blocked while another thread holds the lock
            self.assertEqual(breaker.fails, 5)
        t.join(5)
        self.assertTrue(done.is_set())
        self.assertEqual(breaker.fails, 0)


# ── 3: safe_float refuses infinities ─────────────────────────────────────────

class TestSafeFloatInfinite(unittest.TestCase):
    def test_infinities_give_the_default(self):
        for value in (math.inf, -math.inf, "inf", "-inf", "Infinity", float("nan"), "nan"):
            self.assertEqual(dcache.safe_float(value, default=-1.0), -1.0, value)

    def test_finite_values_pass(self):
        self.assertEqual(dcache.safe_float("1,234.5"), 1234.5)
        self.assertEqual(dcache.safe_float(3), 3.0)


# ── 4: KIS switched off is not retried ───────────────────────────────────────

class TestRawPricesKisDisabled(unittest.TestCase):
    def test_kis_disabled_is_raised_at_once(self):
        with mock.patch.object(raw_prices, "_kis_get", side_effect=kis.KisDisabled("off")) as get, \
                mock.patch.object(raw_prices.time, "sleep") as sleep:
            with self.assertRaises(kis.KisDisabled):
                raw_prices._get_page("005930", date(2026, 1, 1), date(2026, 2, 1), attempts=4)
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()


# ── 5: the KRX day is Korea's ────────────────────────────────────────────────

class TestKstDay(unittest.TestCase):
    def test_kis_history_ends_on_the_korean_day(self):
        kst_today = date(2026, 12, 19)
        with mock.patch.object(raw_prices, "now_kst", return_value=datetime(2026, 12, 19, 0, 30)), \
                mock.patch.object(raw_prices, "_get_daily_prices",
                                  return_value=raw_prices.rows_to_frame([])) as get:
            raw_prices.get_kis_daily_history("005930", "2026-12-01")
        self.assertEqual(get.call_args.args[3], kst_today)

    def test_weekend_check_uses_the_korean_clock(self):
        import pandas as pd
        pdf = pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex([datetime(2026, 12, 17)]))   # Thursday
        with mock.patch.object(krx, "now_kst", return_value=datetime(2026, 12, 19, 9, 0)):      # Saturday in Korea
            self.assertTrue(krx._misses_last_weekday(pdf))
        with mock.patch.object(krx, "now_kst", return_value=datetime(2026, 12, 18, 9, 0)):      # Friday
            self.assertFalse(krx._misses_last_weekday(pdf))


# ── 6: a lock that cannot be linked back is not lost ─────────────────────────

class TestLockPutBack(_TmpMixin, unittest.TestCase):
    def _lock(self, clock):
        os.makedirs(self.cache, exist_ok=True)
        return SyncLock(self.lock, clock=lambda: clock[0])

    def _rewrite_during_rename(self, clock):
        fresh = {"pid": os.getpid(), "started": clock[0], "beat": clock[0], "nonce": "fresh"}
        real_rename = os.rename

        def rename(src, dst):
            with open(src, "w", encoding="utf-8") as f:
                json.dump(fresh, f)
            real_rename(src, dst)
        return rename

    def test_a_refused_link_writes_the_fresh_lock_back(self):
        clock = [1000.0]
        self.assertTrue(self._lock(clock).acquire())
        clock[0] += lockmod.STALE_AFTER + 1
        third = self._lock(clock)
        with mock.patch.object(lockmod.os, "rename", side_effect=self._rewrite_during_rename(clock)), \
                mock.patch.object(lockmod.os, "link", side_effect=PermissionError("no hard links")), \
                self.assertLogs("data.dart.lock", level="WARNING"):
            self.assertFalse(third.acquire())
        with open(self.lock, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["nonce"], "fresh")
        self.assertEqual(sorted(os.listdir(self.cache)), ["sync.lock"])

    def test_when_nothing_can_be_written_back_the_aside_copy_is_kept(self):
        clock = [1000.0]
        self.assertTrue(self._lock(clock).acquire())
        clock[0] += lockmod.STALE_AFTER + 1
        third = self._lock(clock)
        real_open = os.open

        def refuse_lock_path(path, flags, *args):
            # Only the put-back: the path is free then (acquire's own O_EXCL meets the old lock).
            if (os.path.abspath(path) == os.path.abspath(self.lock) and flags & os.O_EXCL
                    and not os.path.exists(path)):
                raise PermissionError("denied")
            return real_open(path, flags, *args)
        with mock.patch.object(lockmod.os, "rename", side_effect=self._rewrite_during_rename(clock)), \
                mock.patch.object(lockmod.os, "link", side_effect=PermissionError("no hard links")), \
                mock.patch.object(lockmod.os, "open", side_effect=refuse_lock_path), \
                self.assertLogs("data.dart.lock", level="WARNING"):
            self.assertFalse(third.acquire())
        names = os.listdir(self.cache)
        self.assertNotIn("sync.lock", names)
        kept = [n for n in names if n.startswith("sync.lock.stale.")]
        self.assertEqual(len(kept), 1)
        with open(os.path.join(self.cache, kept[0]), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["nonce"], "fresh")


if __name__ == "__main__":
    unittest.main()
