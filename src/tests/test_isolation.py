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

    def test_no_paths_entry_points_into_the_repo(self):
        # .env, app.log, caches, reports, ... (reviews/gemini.md 2026-12-01 P0): every runtime
        # path read at call time is a temporary one.
        from tests.subprocess_isolation import redirected_paths
        self.assertEqual(redirected_paths(paths, "x"), {})
        self.assertFalse(_inside_repo(paths.ENV_FILE))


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

    def test_the_trade_db_of_a_test_starts_empty(self):
        import trade_db
        trade_db.init_db()
        self.assertEqual(trade_db.load_all_trades(), [])
        self.assertEqual(trade_db.load_asset_records(), [])


if __name__ == "__main__":
    unittest.main()
