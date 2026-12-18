"""tests/test_ma60_conversion.py — 2026-11-18 (user direction, spec v07 10-13):
every remaining MA50 became MA60 -- the long divergence ratio (data and the MA
chart's divergence panel), the Universe "MA60 Div" column / range filter, and
saved views that filtered "MA50 Div" are moved to "MA60 Div" when read."""
import pytest
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from ui.universe_columns import COLUMNS, COL_MA60DIV  # noqa: E402
from ui.universe_views import (  # noqa: E402
    FIELD_BY_KEY, LEGACY_RANGE_KEYS, matches, migrate_ranges, normalize,
)


class TestUniverseColumnAndFilter(unittest.TestCase):

    def test_column_and_filter_are_ma60(self):
        self.assertEqual((COLUMNS[COL_MA60DIV].key, COLUMNS[COL_MA60DIV].label), ("ma60div", "MA60 Div"))
        self.assertIn("ma60div", FIELD_BY_KEY)
        self.assertNotIn("ma50div", FIELD_BY_KEY)
        self.assertEqual(LEGACY_RANGE_KEYS["ma50div"], "ma60div")

    def test_legacy_key_is_moved_with_its_bounds(self):
        self.assertEqual(normalize({"ranges": {"ma50div": [95, 110]}})["ranges"], {"ma60div": [95.0, 110.0]})
        self.assertEqual(migrate_ranges({"ma50div": [1, 2], "ma60div": [3, 4]}), ({"ma60div": [3, 4]}, True))
        self.assertEqual(migrate_ranges({"tper": [0, 12]}), ({"tper": [0, 12]}, False))
        row = {"market": "KOSPI", "status": "-", "name": "X", "ticker": "X", "mode": "pct",
               "values": {"ma60div": 104.0}}
        self.assertTrue(matches(row, normalize({"ranges": {"ma50div": [100, 110]}})))

    @pytest.mark.ui
    def test_old_saved_views_are_dropped(self):
        """The saved views went into the Filters panel on 2026-11-19: a `views`
        key left in custom_settings.json is dropped on load (docs/ui.md 8.9)."""
        from ui.universe_tab import UniverseTab
        settings = {"views": [{"name": "old", "market": "ALL", "status": "", "search": "",
                               "ranges": {"ma50div": [None, 98.0]}}]}

        def fake_load(path, default=None):
            return settings if str(path).endswith("custom_settings.json") else default
        with patch("ui.universe_tab.safe_load_json", side_effect=fake_load), \
                patch("ui.universe_tab.atomic_save_json"):
            tab = UniverseTab()
        self.assertNotIn("views", tab.custom_settings)


@pytest.mark.ui
class TestTestsLeaveTheRealCacheAlone(unittest.TestCase):

    def test_universe_cache_path_is_temporary_in_tests(self):
        import os
        import paths
        real = os.path.join(paths.BASE_DIR, "universe_cache.json")
        self.assertNotEqual(os.path.abspath(paths.UNIVERSE_CACHE_FILE), os.path.abspath(real))


if __name__ == "__main__":
    unittest.main()
