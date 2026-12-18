"""VKOSPI from KIS (docs/ui.md 8.141): index code 0503's daily bars fill the days
KRX has not published (or failed on), KRX's own row replaces them later, and
the live figure follows KIS while the day's KRX session runs."""
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import pandas as pd
from PyQt6.QtWidgets import QApplication

from data import market
from data.collectors import kis

app = QApplication.instance() or QApplication([])


class TestLiveFigure(unittest.TestCase):
    """KIS's VKOSPI while today's KRX session runs (8.141)."""

    MON_10 = datetime(2026, 12, 14, 10, 0, tzinfo=kis._KST)

    def setUp(self):
        market._VKOSPI_FINAL.clear()
        self.addCleanup(market._VKOSPI_FINAL.clear)

    def _live(self, now, level=49.54, open_day=True, error=None):
        fetch = MagicMock(return_value=(level, 2.45) if level else None, side_effect=error)
        with patch.object(market, "fetch_kis_index_quote", fetch), \
                patch.object(market, "is_krx_open_day", return_value=open_day):
            return market._vkospi_live(now), fetch


    def _pdf(self):
        days = pd.to_datetime(["2026-12-09", "2026-12-10", "2026-12-11"])
        closes = [49.76, 47.09, 47.09]
        return pd.DataFrame({"Close": closes, "Open": closes, "High": closes, "Low": closes, "Volume": 0},
                            index=pd.DatetimeIndex(days, name="Date"))


    def test_live_flag_reaches_the_dashboard_rows(self):
        from ui.universe_tab import UniverseTab
        self.assertIn("live", UniverseTab._LW_FIELDS)


if __name__ == "__main__":
    unittest.main()
