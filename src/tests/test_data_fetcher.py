"""
tests/test_data_fetcher.py — LRU cache and yf_quote_batch tests (mock-based)
"""
import threading
import time
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch, MagicMock

import requests

import data_fetcher
import data.cache as dcache
import data.history as history


def _reset_hist_cache():
    dcache._HIST_CACHE.clear()
    dcache._HIST_CACHE_FETCHED_AT.clear()
    dcache._HIST_CACHE_STATS["hits"] = 0
    dcache._HIST_CACHE_STATS["misses"] = 0


def _history_ending(end, n=5):
    """n weekday rows ending on `end` (a date), Close rising by 1 per row."""
    import polars as pl
    from datetime import timedelta
    dates = []
    d = end
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    closes = [100.0 + i for i in range(n)]
    return pl.DataFrame({"Date": dates, "Close": closes, "Open": closes,
                         "High": closes, "Low": closes, "Volume": [1000.0] * n})


class TestHistDfIsStale(unittest.TestCase):
    """_hist_df_is_stale's TTL rule (review_agy.md 2.1): a frame whose last bar
    predates today is re-fetched on a weekday only when its last fetch is older
    than _HIST_CACHE_STALE_TTL, so a source with no bar for today yet (before the
    KR open, a holiday, US-hours instruments during the Korean day) no longer
    turns every lookup into a network fetch."""

    MONDAY = datetime(2026, 9, 28, 8, 30)      # a weekday, before the KR open
    FRIDAY = date(2026, 9, 25)

    def _stale(self, df, fetched_at, now):
        with patch("data.cache.datetime") as mdt:
            mdt.now.return_value = now
            return dcache._hist_df_is_stale(df, fetched_at)

    def test_unknown_fetch_time_keeps_last_bar_rule(self):
        df = _history_ending(self.FRIDAY)
        self.assertTrue(self._stale(df, None, self.MONDAY))

    def test_recent_fetch_is_fresh_even_without_todays_bar(self):
        df = _history_ending(self.FRIDAY)
        fetched_at = self.MONDAY - timedelta(minutes=5)
        self.assertFalse(self._stale(df, fetched_at, self.MONDAY))

    def test_fetch_older_than_ttl_is_stale(self):
        df = _history_ending(self.FRIDAY)
        fetched_at = self.MONDAY - dcache._HIST_CACHE_STALE_TTL - timedelta(seconds=1)
        self.assertTrue(self._stale(df, fetched_at, self.MONDAY))

    def test_frame_with_todays_bar_never_stale(self):
        df = _history_ending(self.MONDAY.date())
        fetched_at = self.MONDAY - timedelta(hours=6)
        self.assertFalse(self._stale(df, fetched_at, self.MONDAY))

    def test_weekend_refetches_once_a_frame_read_before_the_bars_settled(self):
        # Code review fable 2026-12-08 data 1: a Friday intraday bar was served
        # all weekend. Read before Saturday 08:00 -> fetched once more after it.
        df = _history_ending(self.FRIDAY)
        saturday = datetime(2026, 9, 26, 12, 0)
        sunday = datetime(2026, 9, 27, 12, 0)
        self.assertFalse(self._stale(df, None, saturday))                            # unknown fetch time
        self.assertTrue(self._stale(df, datetime(2026, 9, 25, 10, 0), saturday))     # Friday intraday
        self.assertTrue(self._stale(df, datetime(2026, 9, 25, 23, 40), sunday))      # US Friday intraday
        self.assertFalse(self._stale(df, datetime(2026, 9, 26, 9, 0), sunday))       # after the bars settled
        self.assertFalse(self._stale(df, datetime(2026, 9, 25, 23, 40),
                                     datetime(2026, 9, 26, 7, 0)))                    # before 08:00: not yet

    def test_empty_or_none_never_stale(self):
        import polars as pl
        self.assertFalse(self._stale(None, None, self.MONDAY))
        self.assertFalse(self._stale(pl.DataFrame(), None, self.MONDAY))


class TestHistCacheFetchedAt(unittest.TestCase):
    """get_historical_data records each fetch's time next to the frame and uses it
    on the next lookup, so a weekday lookup of a frame without today's bar hits
    the cache instead of re-fetching (the review_agy.md 2.1 scenario end to end)."""

    MONDAY = datetime(2026, 9, 28, 8, 30)

    def setUp(self):
        _reset_hist_cache()

    def _patched_now(self):
        """One fixed weekday 'now' for both the fetch-time stamp (data.history)
        and the stale check (data.cache)."""
        p_cache = patch("data.cache.datetime")
        p_hist = patch("data.history.datetime")
        m_cache, m_hist = p_cache.start(), p_hist.start()
        self.addCleanup(p_cache.stop)
        self.addCleanup(p_hist.stop)
        m_cache.now.return_value = self.MONDAY
        m_hist.now.return_value = self.MONDAY

    @patch("data.history._fetch_historical_uncached")
    def test_weekday_lookup_without_todays_bar_hits_cache(self, mock_fetch):
        mock_fetch.return_value = _history_ending(date(2026, 9, 25))   # ends Friday
        self._patched_now()
        data_fetcher.get_historical_data("005930", "2026-01-01")
        data_fetcher.get_historical_data("005930", "2026-01-01")
        mock_fetch.assert_called_once()
        self.assertEqual(dcache._HIST_CACHE_STATS["hits"], 1)
        self.assertIn(("005930", "2026-01-01"), dcache._HIST_CACHE_FETCHED_AT)

    @patch("data.history._fetch_historical_uncached")
    def test_lookup_after_ttl_refetches(self, mock_fetch):
        mock_fetch.return_value = _history_ending(date(2026, 9, 25))
        self._patched_now()
        data_fetcher.get_historical_data("005930", "2026-01-01")
        key = ("005930", "2026-01-01")
        dcache._HIST_CACHE_FETCHED_AT[key] = self.MONDAY - dcache._HIST_CACHE_STALE_TTL - timedelta(seconds=1)
        data_fetcher.get_historical_data("005930", "2026-01-01")
        self.assertEqual(mock_fetch.call_count, 2)
        self.assertEqual(dcache._HIST_CACHE_FETCHED_AT[key], self.MONDAY)   # re-stamped

    @patch("data.history._fetch_historical_uncached")
    def test_eviction_drops_fetch_time(self, mock_fetch):
        mock_fetch.return_value = _history_ending(date(2026, 9, 25))
        with patch.object(dcache, "_HIST_CACHE_MAX", 3), \
             patch("data.history._hist_df_is_stale", return_value=False):
            for i in range(5):
                data_fetcher.get_historical_data(f"TICKER{i}", "2026-01-01")
        self.assertEqual(set(dcache._HIST_CACHE_FETCHED_AT), set(dcache._HIST_CACHE))
        self.assertLessEqual(len(dcache._HIST_CACHE_FETCHED_AT), 3)


class TestHistCache(unittest.TestCase):
    """LRU cache of get_historical_data. Patches target the implementation
    modules (data.history / data.cache), not the data_fetcher facade (roadmap 6-2a)."""

    def setUp(self):
        _reset_hist_cache()

    def _make_polars_df(self, n=5):
        import polars as pl
        from datetime import date
        dates = [date(2024, 1, d) for d in range(1, n+1)]
        closes = [100.0 + d for d in range(n)]
        return pl.DataFrame({"Date": dates, "Close": closes,
                             "Open": closes, "High": closes,
                             "Low": closes, "Volume": [1000]*n})

    @patch("data.history._fetch_historical_uncached")
    def test_cache_miss_on_first_call(self, mock_fetch):
        mock_fetch.return_value = self._make_polars_df()
        data_fetcher.get_historical_data("005930", "2024-01-01")
        self.assertEqual(dcache._HIST_CACHE_STATS["misses"], 1)
        self.assertEqual(dcache._HIST_CACHE_STATS["hits"], 0)

    @patch("data.history._fetch_historical_uncached")
    def test_cache_hit_on_second_call(self, mock_fetch):
        df = self._make_polars_df()
        mock_fetch.return_value = df
        with patch("data.history._hist_df_is_stale", return_value=False):
            data_fetcher.get_historical_data("005930", "2024-01-01")
            data_fetcher.get_historical_data("005930", "2024-01-01")
        self.assertEqual(dcache._HIST_CACHE_STATS["hits"], 1)
        mock_fetch.assert_called_once()

    @patch("data.history._fetch_historical_uncached")
    def test_stale_cache_triggers_refetch(self, mock_fetch):
        df = self._make_polars_df()
        mock_fetch.return_value = df
        with patch("data.history._hist_df_is_stale", return_value=True):
            data_fetcher.get_historical_data("005930", "2024-01-01")
            data_fetcher.get_historical_data("005930", "2024-01-01")
        self.assertEqual(mock_fetch.call_count, 2)

    @patch("data.history._fetch_historical_uncached")
    def test_empty_df_not_cached(self, mock_fetch):
        import polars as pl
        mock_fetch.return_value = pl.DataFrame()
        data_fetcher.get_historical_data("INVALID", "2024-01-01")
        self.assertNotIn(("INVALID", "2024-01-01"), dcache._HIST_CACHE)

    @patch("data.history._fetch_historical_uncached")
    def test_lru_eviction_at_max(self, mock_fetch):
        df = self._make_polars_df()
        mock_fetch.return_value = df
        with patch.object(dcache, "_HIST_CACHE_MAX", 3), \
             patch("data.history._hist_df_is_stale", return_value=False):
            for i in range(4):
                data_fetcher.get_historical_data(f"TICKER{i}", "2024-01-01")
        self.assertLessEqual(len(dcache._HIST_CACHE), 3)

    def test_facade_shares_stats_dict(self):
        """The facade must expose the very same stats object, not a copy."""
        self.assertIs(data_fetcher._HIST_CACHE_STATS, dcache._HIST_CACHE_STATS)

    def test_concurrent_misses_on_same_key_single_flight(self):
        """20 threads racing to fetch the same (ticker, start) on a cold
        cache must collapse into one underlying fetch (review_agy.md #4),
        not 20 redundant network calls."""
        df = self._make_polars_df()
        call_count = {"n": 0}
        call_lock = threading.Lock()

        def slow_fetch(ticker, start):
            with call_lock:
                call_count["n"] += 1
            time.sleep(0.05)
            return df

        with patch("data.history._fetch_historical_uncached", side_effect=slow_fetch), \
             patch("data.history._hist_df_is_stale", return_value=False):
            threads = [threading.Thread(target=data_fetcher.get_historical_data,
                                         args=("005930", "2024-01-01")) for _ in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)

        self.assertEqual(call_count["n"], 1)
        self.assertEqual(len(history._HIST_KEY_LOCKS), 0)

    def test_concurrent_misses_on_different_keys_not_serialized(self):
        """The single-flight lock is per-key, so unrelated tickers must still
        fetch in parallel rather than queue behind one another."""
        df = self._make_polars_df()

        def slow_fetch(ticker, start):
            time.sleep(0.1)
            return df

        with patch("data.history._fetch_historical_uncached", side_effect=slow_fetch), \
             patch("data.history._hist_df_is_stale", return_value=False):
            threads = [threading.Thread(target=data_fetcher.get_historical_data,
                                         args=(f"TICKER{i}", "2024-01-01")) for i in range(5)]
            start_t = time.time()
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            elapsed = time.time() - start_t

        self.assertLess(elapsed, 0.3)  # would be ~0.5s if serialized


class TestLogHistCacheStats(unittest.TestCase):

    def setUp(self):
        _reset_hist_cache()

    def test_logs_at_interval(self):
        interval = dcache._HIST_CACHE_LOG_INTERVAL
        with patch.object(dcache.logger, "info") as mock_log:
            dcache._HIST_CACHE_STATS["hits"] = interval - 1
            dcache._log_hist_cache_stats()
            mock_log.assert_not_called()
            dcache._HIST_CACHE_STATS["hits"] = interval
            dcache._log_hist_cache_stats()
            mock_log.assert_called_once()

    def test_no_log_when_total_zero(self):
        with patch.object(dcache.logger, "info") as mock_log:
            dcache._log_hist_cache_stats()
            mock_log.assert_not_called()


class TestYfQuoteBatch(unittest.TestCase):

    def _make_response(self, symbols):
        items = [{"symbol": s, "regularMarketPrice": 100.0} for s in symbols]
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"quoteResponse": {"result": items}}
        resp.raise_for_status = MagicMock()
        return resp

    @patch("data.collectors.yahoo._get_yf_crumb", return_value="test_crumb")
    @patch.object(data_fetcher._YF_SESSION, "get")
    def test_single_chunk(self, mock_get, mock_crumb):
        symbols = ["AAPL", "MSFT", "GOOGL"]
        mock_get.return_value = self._make_response(symbols)
        result = data_fetcher.yf_quote_batch(symbols)
        self.assertEqual(set(result.keys()), set(symbols))
        mock_get.assert_called_once()

    @patch("data.collectors.yahoo._get_yf_crumb", return_value="test_crumb")
    @patch.object(data_fetcher._YF_SESSION, "get")
    def test_empty_symbols(self, mock_get, mock_crumb):
        result = data_fetcher.yf_quote_batch([])
        self.assertEqual(result, {})
        mock_get.assert_not_called()

    @patch("data.collectors.yahoo._get_yf_crumb", return_value="crumb")
    @patch.object(data_fetcher._YF_SESSION, "get")
    def test_returns_symbol_keyed_dict(self, mock_get, mock_crumb):
        mock_get.return_value = self._make_response(["TSLA"])
        result = data_fetcher.yf_quote_batch(["TSLA"])
        self.assertIn("TSLA", result)

    @patch("data.collectors.yahoo.time.sleep")
    @patch("data.collectors.yahoo._get_yf_crumb", return_value="crumb")
    @patch.object(data_fetcher._YF_SESSION, "get")
    def test_network_error_returns_empty(self, mock_get, mock_crumb, _sleep):
        mock_get.side_effect = requests.ConnectionError("Connection error")
        result = data_fetcher.yf_quote_batch(["AAPL"])
        self.assertEqual(result, {})


if __name__ == "__main__":
    unittest.main()
