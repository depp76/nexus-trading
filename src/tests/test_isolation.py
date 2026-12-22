"""tests/test_isolation.py — the test session never touches the machine's own data
(conftest: _isolated_runtime_files).

If one of these fails, a test could read or overwrite the real portfolio.db,
custom_settings.json, app_settings.json or archive/."""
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

    def test_no_paths_entry_points_into_the_repo(self):
        # .env, app.log, caches, reports, ... (reviews/gemini.md 2026-12-01 P0): every runtime
        # path read at call time is a temporary one.
        from tests.subprocess_isolation import redirected_paths
        self.assertEqual(redirected_paths(paths, "x"), {})
        self.assertFalse(_inside_repo(paths.ENV_FILE))


    def test_the_names_the_code_reads_point_outside_the_repo(self):
        # Restored from the desktop's copy (git show 511da1f:src/tests/desktop/test_isolation.py)
        # without its ui/QSettings parts: the stage-B removal dropped these checks with the
        # desktop folder (code review/codex.md 2026-12-18 P0).
        import trade_db
        import services.backup as backup
        for name, value in [
            ("trade_db._DB_FILE", trade_db._DB_FILE),
            ("backup.DB_FILE", backup.DB_FILE), ("backup.CUSTOM_SETTINGS_FILE", backup.CUSTOM_SETTINGS_FILE),
            ("backup.ARCHIVE_DIR", backup.ARCHIVE_DIR), ("backup.DATA_DIR", backup.DATA_DIR),
            *[("backup_files()", p) for p in backup.backup_files()],
            ("paths.UNIVERSE_CACHE_FILE", paths.UNIVERSE_CACHE_FILE), ("paths.DART_DB_FILE", paths.DART_DB_FILE),
            ("paths.LLM_DB_FILE", paths.LLM_DB_FILE), ("paths.NEWS_DB_FILE", paths.NEWS_DB_FILE),
            ("paths.DART_CACHE_DIR", paths.DART_CACHE_DIR), ("paths.HOLDOUT_LEDGER_FILE", paths.HOLDOUT_LEDGER_FILE),
            ("paths.APP_SETTINGS_FILE", paths.APP_SETTINGS_FILE),
            ("paths.CUSTOM_SETTINGS_FILE", paths.CUSTOM_SETTINGS_FILE),
        ]:
            with self.subTest(name=name):
                self.assertFalse(_inside_repo(str(value)), value)

    def test_no_module_copy_of_a_runtime_path_points_into_the_repo(self):
        # `from paths import X` copies, str or Path (PR #106 review): the conftest sweep
        # leaves none of them under the repo root.
        import sys
        from tests.conftest import RUNTIME_ROOTS, _module_runtime_paths
        import data.collectors.kis as kis
        import strategy.trend_following.snapshot as snapshot
        import data.rates  # noqa: F401
        import data.krx_calendar  # noqa: F401
        left = [(getattr(m, "__name__", "?"), n) for m, n, _v in _module_runtime_paths(RUNTIME_ROOTS, "x")]
        self.assertEqual(left, [])
        for value in (kis.KIS_TOKEN_CACHE_FILE, kis._KIS_TOKEN_CACHE_PATH, snapshot.SNAPSHOT_ROOT,
                      sys.modules["data.rates"].CD91_CACHE_FILE,
                      sys.modules["data.krx_calendar"].KRX_CALENDAR_CACHE_FILE):
            with self.subTest(value=str(value)):
                self.assertFalse(_inside_repo(str(value)))

    def test_no_key_reaches_a_test(self):
        # The real api_key_from_env (conftest replaces the module's with a stub), loaded
        # afresh from its file: it reads paths.ENV_FILE, which must not be the repo's .env.
        import importlib.util
        from data.dart import client
        from tests.subprocess_isolation import SECRET_ENV
        spec = importlib.util.spec_from_file_location("_fresh_dart_client", client.__file__)
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        self.assertIsNone(fresh.api_key_from_env())
        self.assertEqual([k for k in SECRET_ENV if k != "KIS_KEY_PATH" and os.environ.get(k)], [])
        key_dir = os.environ["KIS_KEY_PATH"]
        self.assertFalse(_inside_repo(key_dir))
        self.assertNotIn("trading mcp", key_dir.lower())

    def test_a_child_process_never_collects_news(self):
        # code review/gemini.md 2026-12-22: a shell with the setting must not turn it on in a child.
        from unittest.mock import patch
        from tests.subprocess_isolation import child_env
        with patch.dict(os.environ, {"NEXUS_NEWS_KIS": "1"}):
            self.assertNotIn("NEXUS_NEWS_KIS", child_env("x"))

    def test_the_trade_db_of_a_test_starts_empty(self):
        import trade_db
        trade_db.init_db()
        self.assertEqual(trade_db.load_all_trades(), [])
        self.assertEqual(trade_db.load_cash_flows(), [])


if __name__ == "__main__":
    unittest.main()
