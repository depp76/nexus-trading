import os
import unittest


class TestSignalSlotArity(unittest.TestCase):
    """The worker signals now echo request context so slots are bound methods."""


    def test_auto_backup_covers_every_hand_entered_state_file(self):
        # Everything typed in by hand lives in portfolio.db (trades + asset
        # snapshots), custom_settings.json and, since 2026-12-17, app_settings.json
        # (the language and 예수금, moved out of QSettings); all must be in the list.
        # (the test session points these names at temporary files, conftest)
        # The list is services.backup's since 2026-12-17 (threads.fetch_threads before).
        import services.backup as backup
        import paths
        self.assertEqual(set(backup.backup_files()),
                         {backup.DB_FILE, backup.CUSTOM_SETTINGS_FILE, paths.APP_SETTINGS_FILE})
        self.assertEqual({os.path.basename(p) for p in backup.backup_files()},
                         {"portfolio.db", "custom_settings.json", "app_settings.json"})


if __name__ == "__main__":
    unittest.main()


