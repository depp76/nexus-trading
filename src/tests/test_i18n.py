"""tests/test_i18n.py — UI language selection (docs/ui.md 8.20)."""
import unittest
from unittest.mock import patch


import i18n


class TestTr(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("ko")

    def test_default_is_korean(self):
        self.assertEqual(i18n.DEFAULT_LANGUAGE, "ko")
        self.assertEqual(i18n.language(), "ko")      # the test session never loads saved settings
        self.assertEqual(i18n.tr("닫기", "Close"), "닫기")

    def test_english(self):
        i18n.set_language("en")
        self.assertEqual(i18n.tr("닫기", "Close"), "Close")

    def test_unknown_language_falls_back_to_korean(self):
        i18n.set_language("fr")
        self.assertEqual(i18n.language(), "ko")

    def test_save_rejects_unknown_language(self):
        with self.assertRaises(ValueError):
            i18n.save_language("fr")

    def test_saved_language_ignores_garbage(self):
        class _S:
            def get(self, *_a):          # the store is app_settings since 2026-12-17 (QSettings.value before)
                return "xx"
        with patch.object(i18n, "_settings", return_value=_S()):
            self.assertEqual(i18n.saved_language(), "ko")


if __name__ == "__main__":
    unittest.main()
