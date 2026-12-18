"""tests/test_i18n.py — UI language selection (docs/ui.md 8.20)."""
import pytest
import os
import unittest

from PyQt6.QtWidgets import QApplication

import i18n
from ui.language_switch import LanguageSwitch, FLAG_ICONS

app = QApplication.instance() or QApplication([])


class TestLanguageSwitch(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("ko")

    def test_flag_icons_exist(self):
        for path in FLAG_ICONS.values():
            self.assertTrue(os.path.isfile(path), path)

    @pytest.mark.ui
    def test_current_language_is_checked(self):
        sw = LanguageSwitch()
        self.assertEqual(list(sw.buttons), ["ko", "en"])
        self.assertTrue(sw.buttons["ko"].isChecked())
        self.assertFalse(sw.buttons["en"].isChecked())
        self.assertFalse(sw.buttons["ko"].icon().isNull())
        self.assertEqual(sw.buttons["en"].toolTip(), "English")
        self.assertEqual(sw.buttons["en"].text(), "")      # flag only, no label (8.1)
        i18n.set_language("en")
        self.assertTrue(LanguageSwitch().buttons["en"].isChecked())

    @pytest.mark.ui
    def test_other_flag_requests_a_switch_and_reset_restores(self):
        sw = LanguageSwitch()
        got = []
        sw.language_requested.connect(got.append)
        sw.buttons["ko"].click()                 # current language: no request
        self.assertEqual(got, [])
        sw.buttons["en"].click()
        self.assertEqual(got, ["en"])
        self.assertTrue(sw.buttons["en"].isChecked())
        sw.reset()                               # switch declined
        self.assertTrue(sw.buttons["ko"].isChecked())


if __name__ == "__main__":
    unittest.main()
