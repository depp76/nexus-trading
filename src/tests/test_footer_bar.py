"""tests/test_footer_bar.py — the one footer row per tab (docs/ui.md 8.47):
the window status bar is gone, its short-lived messages sit beside the tab's
lasting status line, and an empty row takes no height."""
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget

from ui.common import FooterBar

app = QApplication.instance() or QApplication([])


def _host(bar: FooterBar) -> QWidget:
    host = QWidget()
    QVBoxLayout(host).addWidget(bar)
    return host


class TestFooterBar(unittest.TestCase):
    def test_message_shares_the_row_and_clears_itself(self):
        bar = FooterBar("데이터를 불러왔습니다.")
        host = _host(bar)
        bar.show_message("국내 시세 받는 중...", ms=20)
        self.assertEqual((bar.text(), bar.message.text()), ("데이터를 불러왔습니다.", "국내 시세 받는 중..."))
        self.assertEqual(bar.message.toolTip(), "국내 시세 받는 중...")
        self.assertIs(bar.message.parentWidget(), bar.label.parentWidget())      # one row
        bar._timer.timeout.emit()
        self.assertEqual((bar.message.text(), bar.message.toolTip()), ("", ""))
        self.assertFalse(bar.isHidden())        # a row with a lasting line stays
        host.deleteLater()

    def test_hide_when_empty(self):
        bar = FooterBar(hide_when_empty=True)
        self.assertTrue(bar.isHidden())
        host = _host(bar)
        bar.show_message("총자산 계산 완료")
        self.assertFalse(bar.isHidden())
        bar.clear_message()
        self.assertTrue(bar.isHidden())
        bar.setText("현재가 불러오는 중...")
        self.assertFalse(bar.isHidden())
        bar.setText("")
        self.assertTrue(bar.isHidden())
        host.deleteLater()

    def test_an_unparented_bar_never_opens_as_a_window(self):
        bar = FooterBar(hide_when_empty=True)
        bar.setText("x")
        self.assertFalse(bar.isVisible())
        host = _host(bar)                       # in a layout it shows with its text
        self.assertFalse(bar.isHidden())
        host.deleteLater()


class TestTabsUseTheRow(unittest.TestCase):
    def test_every_tab_shows_messages_in_its_footer(self):
        from ui.assets_tab import TradingRecordTab
        from ui.history_tab import TradingHistoryTab
        from ui.strategy_tab import StrategyTab
        from ui.universe_tab import UniverseTab
        with patch("ui.universe_tab.safe_load_json", side_effect=lambda _p, default=None: default):
            u = UniverseTab()
        h = TradingHistoryTab()
        h._settings_save_timer.stop()
        a = TradingRecordTab()
        s = StrategyTab()
        for tab, bar in ((u, u.footer_bar), (h, h._footer), (a, a._footer),
                         (s, s.trend_following_tab.footer_bar)):
            tab.show_status_message("메시지")
            self.assertEqual(bar.message.text(), "메시지", type(tab).__name__)
            bar.clear_message()
        # Universe: the lasting line, the DART limit line and the heat legend in one row.
        from PyQt6.QtWidgets import QLabel
        limit = QLabel("DART 한도")
        u.add_footer_widget(limit)
        row = u.footer_bar.layout()
        self.assertLess(row.indexOf(limit), row.indexOf(u.heat_legend))
        self.assertIs(u.footer_lbl, u.footer_bar.label)
        # History's and Total Assets' rows take no height until there is something to say.
        self.assertTrue(h._footer.isHidden())
        self.assertTrue(a._footer.isHidden())

    def test_universe_progress_is_not_repeated_as_a_message(self):
        from ui.universe_tab import UniverseTab
        with patch("ui.universe_tab.safe_load_json", side_effect=lambda _p, default=None: default):
            u = UniverseTab()
        got = []
        u.status_message.connect(got.append)
        with patch("ui.universe_tab.stale_sender", return_value=False):
            u.on_market_progress("KOSPI", 3, 5)
        self.assertEqual(got, [])
        self.assertIn("3/5", u.footer_lbl.text())


if __name__ == "__main__":
    unittest.main()
