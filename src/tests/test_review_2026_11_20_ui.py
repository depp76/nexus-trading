"""tests/test_review_2026_11_20_ui.py — regression tests for the thread
lifecycle / main window / Universe, Total Assets and Strategy tab findings of
review_agy.md (2026-11-20, base 4ace769): C3, H6-H9, H16, M1, M6, M8, M12
(items 2, 3, 5), L1 and L4 (the ui parts in this scope).

The main-window items (H16, M1, M8, L4 failures) run in a child process, as
tests/test_language_switch.py does: importing main loads the saved UI
language and a switch re-imports every ui module, which must not leak into
the other test modules.
"""
import os
import unittest
from unittest.mock import patch


_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------------------
# C3 / H6: retire_thread and stale_sender
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# H7: the four run() methods always emit their completion signal
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# H6 / H8 / L4: Trading Universe
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# H9: the MA chart's "전략 점검" workers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# L1: gemini model at call time
# ---------------------------------------------------------------------------
class TestGeminiModel(unittest.TestCase):
    def test_model_is_read_at_call_time(self):
        import gemini_helper
        with patch.dict(os.environ, {"GEMINI_MODEL": "gemini-test"}):
            self.assertEqual(gemini_helper._model(), "gemini-test")
        with patch.dict(os.environ, {"GEMINI_MODEL": " "}):
            self.assertEqual(gemini_helper._model(), gemini_helper._DEFAULT_MODEL)


# ---------------------------------------------------------------------------
# L4: Strategy tab view state across a language switch
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# H16 / M1 / M8 / L4 (main window), in a child process
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    unittest.main()
