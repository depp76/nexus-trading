"""tests/test_json_cache.py — data.cache.load_json_cache / save_json_cache, the one
reader and writer of the JSON file caches (code review gemini.md #6, 2026-12-03)."""
import json
import logging
import os
import tempfile
import unittest
from unittest.mock import patch

from data.cache import load_json_cache, save_json_cache

log = logging.getLogger("tests.json_cache")


class TestJsonCache(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "sub", "c.json")      # the folder does not exist yet

    def test_round_trip_makes_the_folder_and_leaves_no_tmp(self):
        self.assertTrue(save_json_cache(self.path, {"a": 1.5, "이름": "삼성"}, log=log, what="t", ensure_ascii=False))
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        with open(self.path, encoding="utf-8") as f:
            self.assertIn("삼성", f.read())                           # ensure_ascii=False kept as is
        self.assertEqual(load_json_cache(self.path, log=log, what="t"), {"a": 1.5, "이름": "삼성"})
        parsed = load_json_cache(self.path, lambda raw: {k: str(v) for k, v in raw.items()}, log=log, what="t")
        self.assertEqual(parsed["a"], "1.5")

    def test_missing_file_is_a_fresh_default_without_a_log(self):
        with self.assertNoLogs(log):
            first = load_json_cache(self.path, log=log, what="t")
        first["x"] = 1
        self.assertEqual(load_json_cache(self.path, log=log, what="t"), {})         # not the same dict
        self.assertIsNone(load_json_cache(self.path, default=lambda: None, log=log, what="t"))

    def test_unreadable_or_wrong_shape_is_logged_at_the_callers_level(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        with self.assertLogs(log, logging.WARNING) as logs:
            self.assertEqual(load_json_cache(self.path, log=log, what="KRX calendar", level=logging.WARNING), {})
        self.assertIn("KRX calendar cache unreadable", logs.output[0])
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(["a", "list"], f)
        with self.assertLogs(log, logging.DEBUG):
            got = load_json_cache(self.path, lambda raw: raw["days"], default=lambda: ({}, None), log=log, what="t")
        self.assertEqual(got, ({}, None))

    def test_a_failed_save_is_logged_not_raised(self):
        with patch("data.cache.os.replace", side_effect=PermissionError("locked")), \
                self.assertLogs(log, logging.WARNING) as logs:
            self.assertFalse(save_json_cache(self.path, {"a": 1}, log=log, what="CD91"))
        self.assertIn("CD91 cache save failed", logs.output[0])


