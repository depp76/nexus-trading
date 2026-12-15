"""ui/dialogs/yield_curve.py -- the US Treasury yield curve window (docs/ui.md 8.172).

Opened from the Dashboard's US strip, the curve cell left of SOX: the
YieldCurveChart (the latest curve against 1, 3, 6 and 12 months before, the
10Y-2Y / 10Y-3M spreads, a hover box) at a readable size. It was a chart card
on the Dashboard's chart row for a day (8.171). Non-modal: the Dashboard keeps
one and hands it each new curve while it is open (set_data).
"""
from __future__ import annotations

from PyQt6.QtWidgets import QDialog, QVBoxLayout

from i18n import tr
from ui.common import button_row, fit_to_screen, make_button
from ui.dashboard_charts import YieldCurveChart


class YieldCurveDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("미국 국채 금리 곡선", "US Treasury Yield Curve"))
        root = QVBoxLayout(self)
        # 150 % of the first window (900 x 560, chart 420; user direction 2026-12-15, 8.173).
        self.chart = YieldCurveChart(height=630)
        root.addWidget(self.chart, 1)
        root.addLayout(button_row(make_button(tr("닫기", "Close"), on_click=self.close)))
        fit_to_screen(self, 1350, 840)

    def set_data(self, data) -> None:
        """dashboard_calc.yield_curve()'s dict, or None (waiting)."""
        self.chart.show_data(data)
