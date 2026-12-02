"""ui/asset_trend_tab.py — AssetTrendTab, the "Asset Trend" tab (docs/ui.md 8.40;
P2 of the cash-flow work).

Total assets week by week, rebuilt from the records instead of typed in:
the securities accounts (cash from the Cash Flow ledger and the trades, the
stocks at each day's close, the CMA) plus the withdrawals that became other
assets. The time-weighted return (TWR) of the securities is set against
KOSPI. The Total Assets tab's typed weekly totals are drawn and listed next
to the rebuilt ones so the two can be compared before the user switches
over (user direction 2026-12-02: the old tabs stay until then).
"""
from __future__ import annotations

import datetime as _dt
import logging

import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QHBoxLayout, QHeaderView, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from i18n import tr
from threads.fetch_threads import AssetTrendThread
from ui.asset_trend_calc import PL_PARTS, build
from ui.colors import LOSS, PROFIT
from ui.common import (
    KpiStrip, TAB_MARGINS, TAB_SPACING, ThreadOwnerMixin, fix_toolbar_widths, make_button, make_footer_label,
    register_toolbar_labels, setup_table, stale_sender,
)
from ui.table_items import NumericItem
from ui.theme import ACCENT, TEXT_FAINT, TEXT_MUTED

logger = logging.getLogger(__name__)

_LBL_REFRESH = tr("새로고침", "Refresh")
register_toolbar_labels(_LBL_REFRESH)

COLUMNS = [tr("주", "Week"), tr("주식 평가", "Stocks"), tr("예수금", "Cash"), "CMA", tr("증권 자산", "Securities"),
           tr("출금 누계", "Withdrawn"), tr("총자산", "Total"), tr("원금", "Principal"), tr("주간 입출금", "Week Flow"),
           tr("주간 수익률", "Week TWR"), tr("누적 TWR", "Cum. TWR"), tr("KOSPI 누적", "KOSPI Cum."),
           tr("기존 기록", "Old Record"), tr("차이", "Diff")]
_MONEY_KEYS = ("stocks", "cash", "cma", "securities", "withdrawal", "total", "principal")
_PART_LABELS = {"realized": tr("실현 손익", "Realized"), "unrealized": tr("평가 손익", "Unrealized"),
                "dividend": tr("배당", "Dividends"), "interest": tr("예탁금 이자", "Deposit Interest"),
                "cma_interest": tr("CMA 이자", "CMA Interest"), "other": tr("기타", "Other")}
PL_COLUMNS = [tr("연도", "Year"), *(_PART_LABELS[k] for k in PL_PARTS), tr("합계", "Total")]
STOCK_COLUMNS = [tr("종목", "Stock"), tr("코드", "Code"), _PART_LABELS["realized"], _PART_LABELS["unrealized"],
                 _PART_LABELS["dividend"], tr("합계", "Total")]

_LBL_SECURITIES = tr("증권 계좌 자산", "Securities")
_LBL_WITHDRAWN = tr("출금 (다른 자산)", "Withdrawn (other assets)")
_LBL_OLD = tr("기존 Total Assets 기록", "Old Total Assets records")
_LBL_TWR = tr("누적 TWR", "Cumulative TWR")


def _pct(v) -> str:
    return "-" if v is None else f"{v * 100:+.1f}%"


class AssetTrendTab(ThreadOwnerMixin, QWidget):
    status_message = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._result: dict = {}
        self._loaded_once = False

        root = QVBoxLayout(self)
        root.setContentsMargins(*TAB_MARGINS)
        root.setSpacing(TAB_SPACING)
        bar = QHBoxLayout()
        bar.addStretch()
        self.refresh_btn = make_button(_LBL_REFRESH, "primary", self.refresh)
        fix_toolbar_widths([self.refresh_btn])
        bar.addWidget(self.refresh_btn)
        root.addLayout(bar)
        root.addWidget(self._build_kpi_strip())

        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        self.fig = Figure(figsize=(9, 5), constrained_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.canvas.setMinimumHeight(260)
        split.addWidget(self.canvas)
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_table(), tr("주간", "Weekly"))
        self._pl_table = self._make_table(PL_COLUMNS, tr("새로고침을 누르면 총 손익을 나눠 보여 줍니다.",
                                                         "Press Refresh to split the total P/L."))
        self._pl_table.setToolTip(tr("총 손익(총자산 − 원금) = 실현 손익 + 평가 손익 + 배당 + 이자 + 기타. "
                                     "연도 행의 평가 손익은 그해 동안의 증감.",
                                     "Total P/L (total − principal) = realized + unrealized + dividends + interest + "
                                     "other. A year row's unrealized P/L is its change over the year."))
        self._tabs.addTab(self._pl_table, tr("손익 분해", "P/L Breakdown"))
        self._stock_table = self._make_table(STOCK_COLUMNS, tr("새로고침을 누르면 종목별 손익이 계산됩니다.",
                                                               "Press Refresh to compute P/L by stock."))
        self._stock_table.setSortingEnabled(True)
        self._tabs.addTab(self._stock_table, tr("종목별", "By Stock"))
        split.addWidget(self._tabs)
        split.setSizes([420, 360])
        root.addWidget(split, 1)
        self._footer = make_footer_label(tr("새로고침을 누르면 시세를 불러와 계산합니다.", "Press Refresh to load prices and compute."))
        root.addWidget(self._footer)

    def _build_kpi_strip(self) -> KpiStrip:
        strip = KpiStrip()
        self._kpi = strip
        strip.add("total", tr("총자산", "Total Assets"))
        strip.add("securities", tr("증권 계좌 자산", "Securities"))
        strip.add("withdrawal", tr("출금 (다른 자산)", "Withdrawn"))
        strip.add("principal", tr("원금", "Principal"))
        strip.add("total_pl", tr("총 손익", "Total P/L"))
        strip.add_divider()
        strip.add("twr", tr("TWR (누적)", "TWR (cum.)"))
        strip.add("twr_annual", tr("TWR (연환산)", "TWR (ann.)"))
        strip.add("twr_ytd", tr("TWR (올해)", "TWR (YTD)"))
        strip.add("kospi_ytd", tr("KOSPI (올해)", "KOSPI (YTD)"))
        for _val, sub in strip.cells.values():
            sub.hide()
        return strip

    def _build_table(self) -> QTableWidget:
        self._table = self._make_table(COLUMNS, tr("새로고침을 누르면 주간 자산이 계산됩니다.",
                                                   "Press Refresh to compute the weekly assets."))
        return self._table

    @staticmethod
    def _make_table(columns: list[str], empty_text: str) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        setup_table(table, empty_text=empty_text)
        table.setHorizontalHeaderLabels(columns)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        return table

    # ---loading ---
    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh()

    def refresh(self):
        self.refresh_btn.setEnabled(False)
        thread = AssetTrendThread()
        thread.progress.connect(self.status_message)
        thread.finished.connect(self._on_inputs)
        self._track_thread(thread, "_thread")
        thread.start()

    def _on_inputs(self, inputs: dict, error: str):
        if stale_sender(self, "_thread"):
            return
        self.refresh_btn.setEnabled(True)
        if error:
            self.status_message.emit(tr(f"자산 추이 계산 실패: {error}", f"Asset trend failed: {error}"))
            self._footer.setText(tr(f"불러오기 실패: {error}", f"Load failed: {error}"))
            return
        self.show_result(build(inputs, _dt.date.today().isoformat()))

    def show_result(self, result: dict):
        self._result = result
        self._fill_kpis(result.get("summary") or {})
        self._fill_table(result.get("weekly") or [])
        self._fill_breakdown(result.get("breakdown") or {})
        self._draw(result.get("weekly") or [])
        self._update_footer(result)
        self.status_message.emit(tr("자산 추이 계산 완료", "Asset trend ready"))

    # ---drawing ---
    def _fill_kpis(self, s: dict):
        if not s:
            return
        for key in ("total", "securities", "withdrawal", "principal"):
            self._kpi.set_value(key, f"{s[key]:,.0f}")
        self._kpi.set_value("total", f"{s['total']:,.0f}", tooltip=tr(
            "증권 계좌 자산 + 출금(다른 자산이 된 돈)", "Securities + withdrawals (money that became other assets)"))
        pl = s["total_pl"]
        self._kpi.set_value("total_pl", f"{pl:+,.0f}", PROFIT if pl > 0 else LOSS if pl < 0 else None,
                            tooltip=tr("총자산 − 원금", "Total assets − principal"))
        for key in ("twr", "twr_annual", "twr_ytd", "kospi_ytd"):
            v = s.get(key)
            self._kpi.set_value(key, _pct(v), (PROFIT if v > 0 else LOSS) if v else None)
        self._kpi.set_value("twr", _pct(s["twr"]), (PROFIT if s["twr"] > 0 else LOSS) if s["twr"] else None,
                            tooltip=tr(f"{s['since']}부터, 증권 계좌 자산 기준 시간가중수익률 "
                                       f"(같은 기간 KOSPI {_pct(s.get('kospi'))})",
                                       f"Since {s['since']}, time-weighted return of the securities "
                                       f"(KOSPI over the same span {_pct(s.get('kospi'))})"))

    def _fill_table(self, weekly: list[dict]):
        table = self._table
        table.setUpdatesEnabled(False)
        try:
            rows = list(reversed(weekly))
            table.setRowCount(len(rows))
            for r, w in enumerate(rows):
                items = [QTableWidgetItem(w["date"])]
                items += [self._num(f"{w[k]:,.0f}", w[k]) for k in _MONEY_KEYS]
                items.append(self._num(f"{w['week_flow']:+,.0f}" if w["week_flow"] else "", w["week_flow"]))
                for key in ("week_twr", "twr", "kospi_cum"):
                    v = w.get(key)
                    items.append(self._num(_pct(v), v if v is not None else 0.0, colored=v))
                old = w.get("old_total")
                items.append(self._num(f"{old:,.0f}" if old is not None else "", old or 0.0))
                diff = w["total"] - old if old is not None else None
                items.append(self._num(f"{diff:+,.0f}" if diff is not None else "", diff or 0.0))
                for c, item in enumerate(items):
                    table.setItem(r, c, item)
        finally:
            table.setUpdatesEnabled(True)

    def _fill_breakdown(self, b: dict):
        if not b:
            return
        table = self._pl_table
        table.setUpdatesEnabled(False)
        try:
            rows = [(r["year"], r) for r in b["years"]] + [(tr("전체", "All"), b["total"])]
            table.setRowCount(len(rows))
            for r, (label, row) in enumerate(rows):
                table.setItem(r, 0, QTableWidgetItem(label))
                for c, key in enumerate((*PL_PARTS, "sum"), 1):
                    table.setItem(r, c, self._money(row[key]))
            bold = table.item(len(rows) - 1, 0).font()
            bold.setBold(True)
            for c in range(table.columnCount()):
                table.item(len(rows) - 1, c).setFont(bold)
        finally:
            table.setUpdatesEnabled(True)
        table = self._stock_table
        table.setSortingEnabled(False)
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(b["stocks"]))
            for r, row in enumerate(b["stocks"]):
                table.setItem(r, 0, QTableWidgetItem(row["name"]))
                table.setItem(r, 1, QTableWidgetItem(row["ticker"]))
                for c, key in enumerate(("realized", "unrealized", "dividend", "sum"), 2):
                    table.setItem(r, c, self._money(row[key]))
        finally:
            table.setUpdatesEnabled(True)
            table.setSortingEnabled(True)
            table.sortItems(len(STOCK_COLUMNS) - 1, Qt.SortOrder.DescendingOrder)   # largest total first

    @classmethod
    def _money(cls, v: float) -> NumericItem:
        return cls._num(f"{v:+,.0f}" if round(v) else "0", v, colored=round(v))

    @staticmethod
    def _num(text: str, key: float, colored=None) -> NumericItem:
        item = NumericItem(text, key)
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if colored:
            item.setForeground(QColor(PROFIT if colored > 0 else LOSS))
        return item

    def _draw(self, weekly: list[dict]):
        self.fig.clear()
        if not weekly:
            self.canvas.draw_idle()
            return
        ax1, ax2 = self.fig.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": [3, 2]})
        x = [_dt.date.fromisoformat(w["date"]) for w in weekly]
        sec = [w["securities"] / 1e8 for w in weekly]
        tot = [w["total"] / 1e8 for w in weekly]
        ax1.fill_between(x, 0, sec, color=ACCENT, alpha=0.55, label=_LBL_SECURITIES, linewidth=0)
        ax1.fill_between(x, sec, tot, color=TEXT_FAINT, alpha=0.35, label=_LBL_WITHDRAWN, linewidth=0)
        old = [(xi, w["old_total"] / 1e8) for xi, w in zip(x, weekly) if w.get("old_total") is not None]
        if old:
            ax1.plot([o[0] for o in old], [o[1] for o in old], color=TEXT_MUTED, linestyle="--", linewidth=1,
                     label=_LBL_OLD)
        ax1.set_ylabel(tr("억 원", "100M KRW"))
        ax1.legend(loc="upper left", fontsize=8, frameon=False)
        ax1.grid(alpha=0.2)
        ax2.plot(x, [w["twr"] * 100 for w in weekly], color=PROFIT, linewidth=1.6, label=_LBL_TWR)
        kx = [(xi, w["kospi_cum"] * 100) for xi, w in zip(x, weekly) if w.get("kospi_cum") is not None]
        if kx:
            ax2.plot([k[0] for k in kx], [k[1] for k in kx], color=TEXT_MUTED, linewidth=1.2, label="KOSPI")
        ax2.axhline(0, color=TEXT_FAINT, linewidth=0.8)
        ax2.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:+.0f}%"))
        ax2.legend(loc="upper left", fontsize=8, frameon=False)
        ax2.grid(alpha=0.2)
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%y-%m"))
        self.canvas.draw_idle()

    def _update_footer(self, result: dict):
        s = result.get("summary") or {}
        missing = result.get("missing") or []
        parts = [tr(f"기준일 {s.get('date', '-')}", f"As of {s.get('date', '-')}"),
                 tr("증권 계좌 자산 = 장부의 현금 흐름 − 매수 + 매도 + 보유 종목 × 종가 + CMA",
                    "Securities = ledger cash flows − buys + sells + holdings × close + CMA")]
        if missing:
            parts.append(tr(f"시세 없는 종목 {len(missing)}개는 매입가로 평가 ({', '.join(missing)})",
                            f"{len(missing)} tickers without prices valued at cost ({', '.join(missing)})"))
        self._footer.setText("   ·   ".join(parts))

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        return {}

    def import_state(self, state: dict) -> None:
        pass
