"""tests/test_review_2026_12_17_web.py — the fixes for the two reviews of the web server
branch (`code review/codex.md`, `code review/gemini.md`, 2026-12-17): the session's tie to
the password, the WebSocket's refusal, the test isolation of the web credentials, the
Universe state's locking / failure notices / reload schedule / index valuation, the chart
route's shared load and the server's start-up. No network: services are patched."""
import unittest
from pathlib import Path


SRC = Path(__file__).resolve().parents[2]


INDEX = [{"ticker": "^KS11", "is_index": True, "price": 2500.0}, {"ticker": "^KQ11", "is_index": True, "price": 800.0}]


class TestIndexValuationOnTheServer(unittest.TestCase):
    """codex P1 5 / gemini P1 2: the web index rows had no PER / PBR (the desktop sums
    them in UniverseTab._value_indices)."""

    def _desktop(self, rows, members):
        from services.index_valuation import apply_index_valuation
        rows = [dict(r) for r in rows]
        apply_index_valuation(rows, members)
        return rows[0]


    def test_the_old_import_path_still_gives_the_same_functions(self):
        import services.index_valuation as new
        import ui.index_valuation as old
        import ui.universe_tab as tab
        self.assertIs(old.apply_index_valuation, new.apply_index_valuation)
        self.assertIs(tab.apply_index_valuation, new.apply_index_valuation)


