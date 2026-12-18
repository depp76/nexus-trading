"""tests/test_isolation.py — the test session never touches the machine's own data
(conftest: _isolated_runtime_files and the QSettings replacement).

If one of these fails, a test could read or overwrite the real portfolio.db,
custom_settings.json, archive/ or the registry settings."""
import os
import unittest

import paths


def _inside_repo(path: str) -> bool:
    """In the repo or in one of the machine's NEXUS_*_DIR runtime folders (conftest.RUNTIME_ROOTS)."""
    from tests.conftest import RUNTIME_ROOTS
    low = os.path.normcase(os.path.abspath(path))
    return any(low == os.path.normcase(r) or low.startswith(os.path.normcase(r) + os.sep)
               for r in RUNTIME_ROOTS)


class TestRuntimeFilesAreTemporary(unittest.TestCase):
    def test_the_names_the_code_reads_point_outside_the_repo(self):
        import trade_db
        import services.backup as backup
        import ui.universe_tab as universe_tab
        for name, value in [
            ("trade_db._DB_FILE", trade_db._DB_FILE), ("trade_db._ASSET_JSON", trade_db._ASSET_JSON),
            ("universe_tab.CUSTOM_SETTINGS_FILE", universe_tab.CUSTOM_SETTINGS_FILE),
            # The backup's paths: services.backup since 2026-12-17 (threads.fetch_threads before).
            ("backup.DB_FILE", backup.DB_FILE), ("backup.CUSTOM_SETTINGS_FILE", backup.CUSTOM_SETTINGS_FILE),
            ("backup.ARCHIVE_DIR", backup.ARCHIVE_DIR), ("backup.DATA_DIR", backup.DATA_DIR),
            *[("backup_files()", p) for p in backup.backup_files()],
            ("paths.UNIVERSE_CACHE_FILE", paths.UNIVERSE_CACHE_FILE), ("paths.DART_DB_FILE", paths.DART_DB_FILE),
            ("paths.DART_CACHE_DIR", paths.DART_CACHE_DIR), ("paths.HOLDOUT_LEDGER_FILE", paths.HOLDOUT_LEDGER_FILE),
        ]:
            with self.subTest(name=name):
                self.assertFalse(_inside_repo(value), value)


    def test_no_module_copy_of_a_runtime_path_points_into_the_repo(self):
        # `from paths import X` copies, str or Path (PR #106 review): the conftest sweep
        # leaves none of them under the repo root.
        import sys
        from tests.conftest import RUNTIME_ROOTS, _module_runtime_paths
        import data.collectors.kis as kis
        import strategy.trend_following.snapshot as snapshot
        import ui.trend_following_tab as tft
        left = [(getattr(m, "__name__", "?"), n) for m, n, _v in _module_runtime_paths(RUNTIME_ROOTS, "x")]
        self.assertEqual(left, [])
        for value in (kis.KIS_TOKEN_CACHE_FILE, snapshot.SNAPSHOT_ROOT, tft.REPORTS_DIR,
                      sys.modules["data.rates"].CD91_CACHE_FILE, sys.modules["data.krx_calendar"].KRX_CALENDAR_CACHE_FILE):
            with self.subTest(value=str(value)):
                self.assertFalse(_inside_repo(str(value)))


class TestSettingsAreNotTheRegistry(unittest.TestCase):
    SCOPE = ("PortfolioManagement", "PortfolioManagement")

    def test_app_settings_are_an_ini_file_that_starts_empty(self):
        from PyQt6.QtCore import QSettings
        s = QSettings(*self.SCOPE)
        self.assertEqual(s.format(), QSettings.Format.IniFormat)
        self.assertFalse(_inside_repo(s.fileName()))
        self.assertEqual(s.allKeys(), [])                    # nothing of the machine's settings, nor of another test

    def test_a_value_written_by_one_test_is_gone_in_the_next(self):
        from PyQt6.QtCore import QSettings
        s = QSettings(*self.SCOPE)
        self.assertIsNone(s.value("trading_history/principal"))
        s.setValue("trading_history/principal", "1")
        s.sync()
        self.assertEqual(QSettings(*self.SCOPE).value("trading_history/principal"), "1")

    def test_a_value_written_by_one_test_is_gone_in_the_next_again(self):
        # the pair of the test above: whichever runs second sees a fresh file
        from PyQt6.QtCore import QSettings
        s = QSettings(*self.SCOPE)
        self.assertIsNone(s.value("trading_history/principal"))
        s.setValue("trading_history/principal", "2")
        s.sync()

    def test_an_explicit_ini_file_is_left_alone(self):
        import tempfile
        from PyQt6.QtCore import QSettings
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "own.ini")
            s = QSettings(path, QSettings.Format.IniFormat)
            s.setValue("k", "v")
            s.sync()
            self.assertEqual(os.path.normcase(s.fileName()), os.path.normcase(path))
            self.assertTrue(os.path.isfile(path))


if __name__ == "__main__":
    unittest.main()
