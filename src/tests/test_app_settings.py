import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


import app_settings
import i18n
import paths
from tests.subprocess_isolation import child_env

SRC = Path(__file__).resolve().parents[1]


def _file() -> dict:
    with open(paths.APP_SETTINGS_FILE, encoding="utf-8") as f:
        return json.load(f)


class TestStore(unittest.TestCase):
    def test_the_file_is_the_tests_own(self):
        from tests.test_isolation import _inside_repo
        self.assertFalse(_inside_repo(paths.APP_SETTINGS_FILE))
        self.assertEqual(os.path.basename(paths.APP_SETTINGS_FILE), "app_settings.json")

    def test_no_file_means_defaults_and_no_file_made_by_a_read(self):
        self.assertEqual(app_settings.load(), {})
        self.assertEqual(app_settings.get("ui/language", "ko"), "ko")
        self.assertFalse(os.path.exists(paths.APP_SETTINGS_FILE))

    def test_set_get_and_the_other_keys_stay(self):
        self.assertTrue(app_settings.set_value("ui/language", "en"))
        self.assertTrue(app_settings.set_value("trading_history/deposit", "7,000"))
        self.assertEqual(_file(), {"ui/language": "en", "trading_history/deposit": "7,000"})
        self.assertEqual(app_settings.get("trading_history/deposit"), "7,000")
        self.assertFalse(os.path.exists(paths.APP_SETTINGS_FILE + ".tmp"))

    def test_korean_text_is_stored_as_written(self):
        app_settings.set_value("note", "예수금")
        with open(paths.APP_SETTINGS_FILE, encoding="utf-8") as f:
            self.assertIn("예수금", f.read())

    def test_only_missing_keeps_what_the_file_has(self):
        app_settings.set_value("ui/language", "en")
        app_settings.update({"ui/language": "ko", "trading_history/deposit": "1"}, only_missing=True)
        self.assertEqual(_file(), {"ui/language": "en", "trading_history/deposit": "1"})

    def test_an_unreadable_file_reads_as_defaults_and_is_kept_aside_by_a_write(self):
        os.makedirs(os.path.dirname(paths.APP_SETTINGS_FILE), exist_ok=True)
        for broken in ("{not json", "[1, 2]"):
            with open(paths.APP_SETTINGS_FILE, "w", encoding="utf-8") as f:
                f.write(broken)
            with self.assertLogs("app_settings", level="WARNING"):
                self.assertEqual(app_settings.get("ui/language", "ko"), "ko")
            with open(paths.APP_SETTINGS_FILE, encoding="utf-8") as f:
                self.assertEqual(f.read(), broken)                     # a read changes nothing
            with self.assertLogs("app_settings", level="WARNING"):
                self.assertTrue(app_settings.set_value("ui/language", "en"))
            self.assertEqual(_file(), {"ui/language": "en"})
            folder = os.path.dirname(paths.APP_SETTINGS_FILE)
            aside = [n for n in os.listdir(folder) if n.startswith("app_settings.json.corrupt-")]
            self.assertEqual(len(aside), 1)
            with open(os.path.join(folder, aside[0]), encoding="utf-8") as f:
                self.assertEqual(f.read(), broken)
            os.remove(os.path.join(folder, aside[0]))
            os.remove(paths.APP_SETTINGS_FILE)

    def test_a_failed_write_is_logged_not_raised_and_keeps_the_old_file(self):
        app_settings.set_value("ui/language", "en")
        with patch("app_settings.os.replace", side_effect=OSError("read-only")), \
                self.assertLogs("app_settings", level="WARNING"):
            self.assertFalse(app_settings.set_value("ui/language", "ko"))
        self.assertEqual(_file(), {"ui/language": "en"})


class TestLayer(unittest.TestCase):
    def test_i18n_and_the_store_import_no_qt(self):
        """Back from tests/desktop (gemini.md 2026-12-18 P1): a layer rule of kept code."""
        import ast
        for name in ("i18n.py", "app_settings.py"):
            tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
            mods = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | \
                   {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
            self.assertEqual({m for m in mods if m.split(".")[0] in ("PyQt6", "ui", "data", "threads")}, set(), name)


class TestLanguage(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("ko")

    def test_save_and_load_go_through_the_file(self):
        self.assertEqual(i18n.saved_language(), "ko")                  # no file: the default
        i18n.save_language("en")
        self.assertEqual(_file()["ui/language"], "en")
        self.assertEqual(i18n.saved_language(), "en")
        self.assertEqual(i18n.load_language(), "en")
        self.assertEqual(i18n.tr("닫기", "Close"), "Close")

    def test_a_value_that_is_no_language_is_the_default(self):
        app_settings.set_value("ui/language", ["en"])
        self.assertEqual(i18n.saved_language(), "ko")


    def test_loading_the_language_loads_no_qt(self):
        """What the server needs: load_language() before any ui import, without PyQt."""
        code = ("import sys, i18n; i18n.save_language('en'); print(i18n.load_language()); "
                "print(sorted({m.split('.')[0] for m in sys.modules} & {'PyQt6', 'ui', 'threads'}))")
        with tempfile.TemporaryDirectory() as tmp:
            env = child_env(tmp)
            env["NEXUS_DATA_DIR"] = os.path.join(tmp, "data")          # the child's own app_settings.json
            out = subprocess.run([sys.executable, "-c", code], cwd=SRC, env=env,
                                 capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip().splitlines(), ["en", "[]"])
            self.assertTrue(os.path.isfile(os.path.join(tmp, "data", "app_settings.json")))


if __name__ == "__main__":
    unittest.main()
