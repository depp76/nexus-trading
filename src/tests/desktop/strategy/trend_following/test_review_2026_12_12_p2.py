"""Code review 2026-12-12, P2 strategy items (trend_following.md 9-36): SignalPicksThread
echoes its variant and cache generation; load_dataset refuses a pinned ticker list with
markets other than KOSPI; the research loader's listing goes through a public data.listing
function; a BM mix holding a price-only ETF is not labelled total return; research warns
about fill years outside the transaction-tax table."""
import unittest
from unittest.mock import patch


class TestSignalPicksThreadEcho(unittest.TestCase):
    def _run(self, **patch_kw):
        from threads.strategy_threads import SignalPicksThread
        worker = SignalPicksThread([], "C2", generation=7)
        got = []
        worker.finished.connect(lambda *a: got.append(a))
        with patch("threads.strategy_threads.signal_api.run_picks", **patch_kw):
            worker.run()                         # synchronously, on this thread
        self.assertEqual(len(got), 1)
        return got[0]

    def test_success_echoes_variant_and_generation(self):
        picks, err, vid, gen = self._run(return_value="PICKS")
        self.assertEqual((picks, err, vid, gen), ("PICKS", "", "C2", 7))

    def test_failure_echoes_variant_and_generation(self):
        picks, err, vid, gen = self._run(side_effect=RuntimeError("boom"))
        self.assertEqual((picks, err, vid, gen), (None, "boom", "C2", 7))

    def test_generation_set_after_construction_is_echoed(self):
        from threads.strategy_threads import SignalPicksThread
        worker = SignalPicksThread([], "A0")
        worker.cache_generation = 3
        got = []
        worker.finished.connect(lambda *a: got.append(a))
        with patch("threads.strategy_threads.signal_api.run_picks", return_value=None):
            worker.run()
        self.assertEqual(got[0][2:], ("A0", 3))


if __name__ == "__main__":
    unittest.main()
