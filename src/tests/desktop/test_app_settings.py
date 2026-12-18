"""tests/test_app_settings.py — app_settings.json (roadmap 4-1 step 1, 2026-12-17): the
UI language and Trading History's 예수금 in a Qt-free JSON file in the data folder, and
the one-time copy of the old QSettings values (qsettings_migration)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

import app_settings
import i18n
import paths
import qsettings_migration
from tests.subprocess_isolation import child_env

SRC = Path(__file__).resolve().parents[2]


def _file() -> dict:
    with open(paths.APP_SETTINGS_FILE, encoding="utf-8") as f:
        return json.load(f)


class _Settings:
    """A QSettings stand-in: value(key, default)."""
    def __init__(self, **values):
        self.values = {k.replace("__", "/"): v for k, v in values.items()}
        self.writes = 0

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, *_a):
        self.writes += 1

    def remove(self, *_a):
        self.writes += 1


class TestMigrationModule(unittest.TestCase):
    def test_importing_it_loads_no_qt(self):
        """The half of the kept language test that names qsettings_migration (codex.md 2026-12-18 P1):
        it asks QSettings only when called."""
        code = "import sys, qsettings_migration; print(sorted({m.split('.')[0] for m in sys.modules} & {'PyQt6', 'ui', 'threads'}))"
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run([sys.executable, "-c", code], cwd=SRC, env=child_env(tmp),
                                 capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip().splitlines()[-1], "[]")


class TestMigration(unittest.TestCase):
    def test_copies_the_language_and_the_deposit_once(self):
        old = _Settings(ui__language="en", trading_history__deposit="1,234,567", trading_history__principal="9")
        self.assertTrue(qsettings_migration.migrate(old, _Settings()))
        saved = _file()
        self.assertEqual((saved["ui/language"], saved["trading_history/deposit"]), ("en", "1,234,567"))
        self.assertNotIn("trading_history/principal", saved)           # unread since 2026-12-04
        self.assertTrue(saved[app_settings.KEY_MIGRATED])
        self.assertEqual(old.writes, 0)                                # QSettings is left as it is

    def test_it_does_not_run_again_or_replace_a_newer_file_value(self):
        old = _Settings(ui__language="en", trading_history__deposit="100")
        qsettings_migration.migrate(old, _Settings())
        app_settings.set_value("ui/language", "ko")                    # changed since, in the file
        app_settings.set_value("trading_history/deposit", "")          # emptied since
        self.assertFalse(qsettings_migration.migrate(old, _Settings()))
        self.assertEqual((app_settings.get("ui/language"), app_settings.get("trading_history/deposit")), ("ko", ""))

    def test_a_value_already_in_the_file_wins_even_on_the_first_run(self):
        app_settings.set_value("ui/language", "ko")
        self.assertTrue(qsettings_migration.migrate(_Settings(ui__language="en", trading_history__deposit="5"),
                                                    _Settings()))
        self.assertEqual((app_settings.get("ui/language"), app_settings.get("trading_history/deposit")), ("ko", "5"))

    def test_the_deposit_of_the_old_scope_is_found(self):
        qsettings_migration.migrate(_Settings(), _Settings(trading_history__deposit="42"))
        self.assertEqual(app_settings.get("trading_history/deposit"), "42")
        os.remove(paths.APP_SETTINGS_FILE)
        qsettings_migration.migrate(_Settings(trading_history__deposit="7"), _Settings(trading_history__deposit="42"))
        self.assertEqual(app_settings.get("trading_history/deposit"), "7")           # the current scope first

    def test_nothing_stored_is_still_recorded(self):
        """A new machine (the Mac mini): no QSettings values, one run, defaults after."""
        self.assertTrue(qsettings_migration.migrate(_Settings(ui__language="xx", trading_history__deposit="-"),
                                                    _Settings()))
        self.assertEqual(list(_file()), [app_settings.KEY_MIGRATED])
        self.assertFalse(qsettings_migration.migrate(_Settings(ui__language="en"), _Settings()))
        self.assertEqual(i18n.saved_language(), "ko")

    def test_a_write_that_fails_is_tried_again_next_time(self):
        old = _Settings(ui__language="en")
        with patch("app_settings.os.replace", side_effect=OSError("read-only")), \
                self.assertLogs("app_settings", level="WARNING"):
            self.assertFalse(qsettings_migration.migrate(old, _Settings()))
        self.assertTrue(qsettings_migration.migrate(old, _Settings()))
        self.assertEqual(app_settings.get("ui/language"), "en")

    def test_a_failing_backend_is_logged_and_does_not_stop_the_start(self):
        class _Broken:
            def value(self, *_a):
                raise RuntimeError("backend")
        with self.assertLogs("qsettings_migration", level="WARNING") as logs:
            self.assertFalse(qsettings_migration.migrate(_Broken(), _Settings()))
        self.assertIsNotNone(logs.records[0].exc_info)
        self.assertFalse(os.path.exists(paths.APP_SETTINGS_FILE))

    def test_the_real_qsettings_class_is_read_in_the_default_call(self):
        from PyQt6.QtCore import QSettings                             # conftest: a per-test INI file
        s = QSettings(*qsettings_migration.SCOPE)
        s.setValue("ui/language", "en")
        s.setValue("trading_history/deposit", "3,000")
        s.sync()
        self.assertTrue(qsettings_migration.migrate())
        self.assertEqual((app_settings.get("ui/language"), app_settings.get("trading_history/deposit")),
                         ("en", "3,000"))
        self.assertEqual(QSettings(*qsettings_migration.SCOPE).value("trading_history/deposit"), "3,000")

    def test_main_migrates_before_it_loads_the_language(self):
        source = (SRC / "main.py").read_text(encoding="utf-8")
        migrate, load, first_ui = (source.index("qsettings_migration.migrate()"), source.index("i18n.load_language()"),
                                   source.index("\nfrom ui."))
        self.assertLess(migrate, load)
        self.assertLess(load, first_ui)


@pytest.mark.ui
class TestHistoryTabDeposit(unittest.TestCase):
    """예수금 on the screen: read from the file, the old QSettings value copied in once."""

    def _tab(self):
        from PyQt6.QtWidgets import QApplication
        from ui.history_tab import TradingHistoryTab
        self.app = QApplication.instance() or QApplication([])
        import trade_db
        trade_db.init_db()
        with patch.object(TradingHistoryTab, "_start_price_fetch", lambda self: None):
            tab = TradingHistoryTab()
        self.addCleanup(tab._settings_save_timer.stop)
        return tab

    def test_the_old_qsettings_deposit_shows_and_moves_to_the_file(self):
        from PyQt6.QtCore import QSettings
        s = QSettings(*qsettings_migration.SCOPE)
        s.setValue("trading_history/deposit", "1,500,000")
        s.sync()
        tab = self._tab()
        self.assertEqual(tab._deposit_lbl.text(), "1,500,000")
        self.assertEqual(app_settings.get("trading_history/deposit"), "1,500,000")

    def test_the_file_value_wins_over_qsettings_after_the_migration(self):
        from PyQt6.QtCore import QSettings
        s = QSettings(*qsettings_migration.SCOPE)
        s.setValue("trading_history/deposit", "1")
        s.sync()
        self._tab()                                                    # the migration
        app_settings.set_value("trading_history/deposit", "2,000")     # e.g. a later KIS 조회
        self.assertEqual(self._tab()._deposit_lbl.text(), "2,000")

    def test_a_changed_deposit_is_written_to_the_file_not_qsettings(self):
        from PyQt6.QtCore import QSettings
        tab = self._tab()
        tab._deposit_lbl.setText("8,000")
        tab._on_deposit_changed()
        tab.flush_pending_settings()
        self.assertEqual(app_settings.get("trading_history/deposit"), "8,000")
        self.assertIsNone(QSettings(*qsettings_migration.SCOPE).value("trading_history/deposit"))


if __name__ == "__main__":
    unittest.main()
