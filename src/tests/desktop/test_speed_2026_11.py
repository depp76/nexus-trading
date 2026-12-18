"""tests/test_speed_2026_11.py — the 2026-11-16 speed pass (roadmap.md):
one shared TLS context per session, the lazy FinanceDataReader import, the
JP10Y incremental download and re-fetch window, indices fetched alongside the
markets and investor-flow concurrency (the Total Assets inline chart this pass
first deferred was removed the same day). No network."""
import threading
import time
import unittest
from unittest.mock import patch


_HIST = "Interest Rate\nDate,1Y,10Y\n2024/01/04,0.01,0.60\n2024/01/05,0.02,0.62\n"
_RECENT = "Interest Rate\nDate,1Y,10Y\n2024/02/01,0.02,0.65\n2024/02/02,0.03,0.66\n"


class TestIndicesRunAlongsideMarkets(unittest.TestCase):
    def test_indices_do_not_hold_the_markets_back_and_come_first_in_the_rows(self):
        from threads.universe_threads import AllDataFetchThread
        started = {}
        market_started = threading.Event()

        def slow_indices():
            started["Indices"] = time.perf_counter()
            # the old code finished this step before any market began
            self.assertTrue(market_started.wait(5), "markets did not start while the index step ran")
            return [{"ticker": "^KS11", "market": "Index"}]

        def market(m, n, cb):
            started[m] = time.perf_counter()
            market_started.set()
            return [{"ticker": m, "market": m}]

        t = AllDataFetchThread()
        done, loaded, failed = [], [], []
        t.finished_all.connect(done.append)
        t.market_loaded.connect(lambda part, rows: loaded.append(part))
        t.failed.connect(lambda reason, parts: failed.append(parts))
        with patch("data_fetcher.fetch_major_indices_as_stocks", side_effect=slow_indices), \
             patch("services.universe.fetch_market_data", side_effect=market):
            t.run()
        self.assertEqual([x["ticker"] for x in done[0]], ["^KS11", "KOSPI", "KOSDAQ"])   # indices first
        self.assertEqual(done[0][0]["market"], "Index")
        self.assertEqual(sorted(loaded), ["Indices", "KOSDAQ", "KOSPI"])
        self.assertEqual(failed, [])

    def test_a_failed_index_step_keeps_the_markets(self):
        from threads.universe_threads import AllDataFetchThread
        t = AllDataFetchThread()
        done, failed = [], []
        t.finished_all.connect(done.append)
        t.failed.connect(lambda reason, parts: failed.append(parts))
        with patch("data_fetcher.fetch_major_indices_as_stocks", side_effect=RuntimeError("down")), \
             patch("services.universe.fetch_market_data",
                   side_effect=lambda m, n, cb: [{"ticker": m, "market": m}]), \
             self.assertLogs("services.universe", level="WARNING"):
            t.run()
        self.assertEqual([x["ticker"] for x in done[0]], ["KOSPI", "KOSDAQ"])
        self.assertEqual(failed, [["Indices"]])


