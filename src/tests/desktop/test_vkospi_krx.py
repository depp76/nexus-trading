"""VKOSPI from the KRX Open API's derivative-index service (docs/ui.md 8.122,
code review/codex.md P1): the right endpoint, an old cache brought up to the
newest published session, recent empty replies asked again, and the session
date carried to the Dashboard card."""
import pytest
import unittest
from unittest.mock import patch

import pandas as pd
from PyQt6.QtWidgets import QApplication

from data import market
from data.collectors import krx

app = QApplication.instance() or QApplication([])


def _no_kis(case: unittest.TestCase) -> None:
    """KRX alone: no KIS fill of the history nor live figure (8.141, tested in
    test_vkospi_kis.py)."""
    for target, name, value in ((krx, "_fill_from_kis", False), (market, "_vkospi_live", None)):
        p = patch.object(target, name, return_value=value)
        p.start()
        case.addCleanup(p.stop)


class TestTickPicksUpTheNewSession(unittest.TestCase):
    """KRX publishes a session the next morning, after the day's first full
    refresh: the 60 s tick brings the row up (code review 2026-12-09)."""

    ROW = {"ticker": "VKOSPI", "is_index": True, "price": 50.80, "usd_price": 50.80,
           "changes": {"1d": 2.09}, "change_mode": "abs", "as_of": "2026-12-07"}

    def setUp(self):
        _no_kis(self)

    @staticmethod
    def _pdf(days, closes):
        return pd.DataFrame({"Close": closes, "Open": closes, "High": closes, "Low": closes, "Volume": 0},
                            index=pd.DatetimeIndex(pd.to_datetime(days), name="Date"))


    def test_the_tick_carries_the_session_to_the_universe_rows(self):
        from threads.universe_threads import UniverseLightweightFetchThread
        from ui.universe_tab import UniverseTab
        self.assertIn("as_of", UniverseTab._LW_FIELDS)
        out = []
        moved = {"price": 51.27, "usd_price": 51.27, "changes": {"1d": 0.47}, "as_of": "2026-12-08"}
        with patch("data_fetcher.refresh_close_only_rows",
                   side_effect=lambda rows: rows[0].update(moved) or True) as refresh, \
                patch("data_fetcher.attach_market_pulse", return_value=False):
            t = UniverseLightweightFetchThread([dict(self.ROW)])
            t.finished_all.connect(out.append)
            t.run()
        refresh.assert_called_once()
        self.assertEqual(out[0][0]["as_of"], "2026-12-08")


class TestDashboardSession(unittest.TestCase):

    ROWS = [{"ticker": "^KS11", "price": 2612.35, "changes": {"1d": 0.83}},
            {"ticker": "VKOSPI", "price": 51.27, "changes": {"1d": 0.47}, "as_of": "2026-12-08"}]


    @pytest.mark.ui
    def test_caption_and_tooltips_name_the_session(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        tab = DashboardTab()
        self.addCleanup(tab.close)
        tab.resize(1600, 700)
        tab.show()
        tab.set_index_rows(self.ROWS)
        app.processEvents()
        strip = tab._market
        self.assertEqual(strip.captions["VKOSPI"].text(), "VKOSPI · 12/08")
        self.assertIn("2026-12-08", strip.cells["VKOSPI"][0].toolTip())
        self.assertIn("2026-12-08", strip.cells["VKOSPI"][1].toolTip())
        self.assertEqual(strip.captions["^KS11"].text(), "KOSPI")
        # 8.110: the date does not widen the cell -- one width over both market strips.
        widths = {w.width() for s in (tab._market, tab._us) for w in s.cell_widgets.values()}
        self.assertEqual(len(widths), 1)
        # A row without a session (an older Universe cache) drops the date again.
        tab.set_index_rows([dict(self.ROWS[1], as_of=None)])
        self.assertEqual(strip.captions["VKOSPI"].text(), "VKOSPI")
        self.assertEqual(strip.cells["VKOSPI"][0].toolTip(), "")


if __name__ == "__main__":
    unittest.main()
