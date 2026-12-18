"""tests/test_i18n.py — UI language selection (docs/ui.md 8.20)."""
import unittest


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


if __name__ == "__main__":
    unittest.main()
