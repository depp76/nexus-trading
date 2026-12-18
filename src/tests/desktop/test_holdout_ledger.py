"""tests/test_holdout_ledger.py — trend_following.md 10-7 (2026-11-18) and 10-15
(2026-11-20, review M10): every load whose window reaches past DEV_END leaves
one line in the hold-out ledger before any data is read -- written by the load
layer (``dataset.record_holdout_open`` from ``load_dataset`` / ``load_snapshot``),
so a Strategy-tab run, a script and a direct call are all recorded, each once.
Loads inside the development window leave none. A temporary ledger file only
(conftest.py points paths.HOLDOUT_LEDGER_FILE at one for every test)."""
import json
import os
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

import paths  # noqa: E402
from strategy.trend_following import ResearchRequest  # noqa: E402
from strategy.trend_following import dataset as dataset_mod  # noqa: E402
from threads.strategy_threads import TrendFollowingResearchThread


class TestHoldoutLedger(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "holdout_ledger.jsonl")

    def tearDown(self):
        for root, dirs, files in os.walk(self.dir, topdown=False):
            for f in files:
                os.remove(os.path.join(root, f))
            for d in dirs:
                os.rmdir(os.path.join(root, d))
        os.rmdir(self.dir)

    def _lines(self, path=None):
        path = path or self.path
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(x) for x in fh if x.strip()]


    def test_strategy_tab_run_is_recorded_once_before_the_data_load(self):
        """Even a run that fails or is cancelled while loading counts as opened; the thread no
        longer writes its own line, so the load layer's is the only one."""
        req = ResearchRequest(start=date(2021, 1, 4), end=date(2025, 6, 30), variant_ids=("C1",),
                              allow_holdout=True)
        t = TrendFollowingResearchThread(req)
        got = []
        t.finished.connect(lambda r, e: got.append((r, e)))
        with patch.object(paths, "HOLDOUT_LEDGER_FILE", self.path), \
                patch.object(dataset_mod, "get_historical_data", side_effect=RuntimeError("offline")):
            t.run()
        self.assertEqual(got, [(None, "offline")])
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["source"], lines[0]["start"], lines[0]["end"], lines[0]["variants"],
                          lines[0]["markets"]), ("strategy_tab", "2021-01-04", "2025-06-30", ["C1"], ["KOSPI"]))


    def _unwritable(self):
        blocker = os.path.join(self.dir, "a_file")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        return os.path.join(blocker, "sub", "ledger.jsonl")       # a folder under a file: never writable


    def test_strategy_tab_run_reports_the_ledger_failure(self):
        req = ResearchRequest(start=date(2021, 1, 4), end=date(2025, 6, 30), variant_ids=("C1",),
                              allow_holdout=True)
        t = TrendFollowingResearchThread(req)
        got = []
        t.finished.connect(lambda r, e: got.append((r, e)))
        with patch.object(paths, "HOLDOUT_LEDGER_FILE", self._unwritable()), \
                patch.object(dataset_mod, "get_historical_data") as fetch:
            t.run()
        fetch.assert_not_called()
        self.assertEqual(len(got), 1)
        self.assertIsNone(got[0][0])
        self.assertIn("hold-out ledger", got[0][1])


if __name__ == "__main__":
    unittest.main()
