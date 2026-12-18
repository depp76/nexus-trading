"""tests/test_json_cache.py — data.cache.load_json_cache / save_json_cache, the one
reader and writer of the JSON file caches (code review gemini.md #6, 2026-12-03)."""
import logging
import unittest


log = logging.getLogger("tests.json_cache")


class TestKisFailureNamesViaFacade(unittest.TestCase):
    def test_threads_reach_the_kis_error_helpers_through_data_fetcher(self):
        # CLAUDE.md: thread code imports data access from data_fetcher only (gemini.md #1).
        import data_fetcher
        from data.collectors import kis
        self.assertIs(data_fetcher.kis_error_text, kis.kis_error_text)
        self.assertIs(data_fetcher.is_expected_kis_failure, kis.is_expected_kis_failure)
        import inspect
        import re
        from threads import account_threads, chart_threads, fetch_threads, position_calc, universe_threads
        from services import chart as chart_service, universe as universe_service   # the threads' work since 2026-12-17
        for mod in (account_threads, chart_threads, fetch_threads, position_calc, universe_threads, universe_service, chart_service):
            imports = re.findall(r"^\s*(?:from|import)\s+(data\.\S+)", inspect.getsource(mod), re.M)
            self.assertEqual(imports, [], mod.__name__)                        # docstrings may still name them
