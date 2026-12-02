"""ui/assets_tab.py — TradingRecordTab, the "Total Assets" tab (docs/ui.md 8.44).

Total assets rebuilt from the records instead of typed in week by week (the
Asset Trend tab merged into this one on 2026-12-02, user decision): the
securities accounts -- cash from the cash-flow ledger and the trades, the
stocks at each day's close, the CMA -- plus the withdrawals that became
other assets. Maths in the Qt-free ui.assets_calc; inputs from
AssetTrendThread.

KPI strip: the live total Trading History sends (update_live_asset) and this
week's P/L | securities · withdrawn · principal · total P/L | TWR (since the
start, annualised, this year) and KOSPI this year. Chart: the accounts as
stacked areas and the TWR against KOSPI. Below: 주간 (the weekly table) |
손익 분해 | 종목별. The currency button turns every amount and return into
USD (USD TWR, KOSPI in USD); 그래프 opens TotalAssetsGraphDialog.

The weekly records typed before the merge stay in portfolio.db
(asset_records) but are no longer shown (user decision 2026-12-02).
"""
from __future__ import annotations

import bisect
import datetime as _dt
import logging

import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from i18n import tr
from threads.fetch_threads import AssetTrendThread
from ui.assets_calc import PL_PARTS, build
from ui.colors import LOSS, PROFIT
from ui.common import (
    KpiStrip, TAB_MARGINS, TAB_SPACING, ThreadOwnerMixin, fix_toolbar_widths, install_table_keys, make_button,
    make_footer_label, register_toolbar_labels, setup_table, stale_sender,
)
from ui.dialogs import TotalAssetsGraphDialog
from ui.table_headers import GroupedHeaderView
from ui.table_items import NumericItem
from ui.theme import ACCENT, HDR_BG, SURFACE, TEXT, TEXT_FAINT, TEXT_MUTED, TEXT_SUB

logger = logging.getLogger(__name__)

_TITLE = "Total Assets"     # message boxes are titled with the tab name (docs/ui.md 8.5)

# Cycle buttons (value, label); the first is the default and shows unchecked.
_CURRENCY_STATES = (("KRW", tr("통화(KRW)", "Currency (KRW)")), ("USD", tr("통화(USD)", "Currency (USD)")))
_PARTS_STATES = ((False, tr("구성(숨김)", "Parts (Hidden)")), (True, tr("구성(보기)", "Parts (Shown)")))
_LBL_GRAPH = tr("그래프", "Graph")
_LBL_REFRESH = tr("새로고침", "Refresh")
_GROUP_GAP = 12

# The weekly table: (key, label). 날짜 · 총자산 · KOSPI 대비 are one header
# cell over both rows; the rest sit under a group. No week column (user
# direction 2026-12-02): the date says which week it is.
COLUMNS = [
    ("date", tr("날짜", "Date")),
    ("kospi", tr("종가", "Close")), ("kospi_week", tr("주간 %", "Weekly %")), ("kospi_cum", tr("누적 %", "Cum. %")),
    ("total", tr("총자산", "Total Assets")), ("excess", tr("KOSPI 대비", "vs KOSPI")),
    ("week_flow", tr("입출금", "Flows")), ("week_pl", tr("손익", "P/L")), ("week_twr", "%"),
    ("cum_pl", tr("손익", "P/L")), ("twr", "TWR"),
    ("stocks", tr("주식", "Stocks")), ("cash", tr("예수금", "Cash")), ("cma", "CMA"),
    ("withdrawal", tr("출금", "Withdrawn")), ("principal", tr("원금", "Principal")),
]
COL = {key: i for i, (key, _label) in enumerate(COLUMNS)}
_PART_COLS = [COL[k] for k in ("stocks", "cash", "cma", "withdrawal", "principal")]
_GROUPS = [("KOSPI", COL["kospi"], 3, TEXT_SUB), (tr("주간", "Weekly"), COL["week_flow"], 3, TEXT_SUB),
           (tr("누적", "Cumulative"), COL["cum_pl"], 2, TEXT_SUB), (tr("구성", "Parts"), COL["stocks"], 5, TEXT_SUB)]
_MERGED = (COL["date"], COL["total"], COL["excess"])

_PART_LABELS = {"realized": tr("실현 손익", "Realized"), "unrealized": tr("평가 손익", "Unrealized"),
                "dividend": tr("배당", "Dividends"), "interest": tr("예탁금 이자", "Deposit Interest"),
                "cma_interest": tr("CMA 이자", "CMA Interest"), "other": tr("기타", "Other")}
PL_COLUMNS = [tr("연도", "Year"), *(_PART_LABELS[k] for k in PL_PARTS), tr("합계", "Total")]
STOCK_COLUMNS = [tr("종목", "Stock"), tr("코드", "Code"), _PART_LABELS["realized"], _PART_LABELS["unrealized"],
                 _PART_LABELS["dividend"], tr("합계", "Total")]


def _pct(v) -> str:
    return "-" if v is None else f"{v * 100:+.1f}%"


def _color(v):
    return (PROFIT if v > 0 else LOSS) if v else None


class TradingRecordTab(ThreadOwnerMixin, QWidget):
    status_message = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._result: dict = {}
        self._loaded_once = False
        self._currency = "KRW"
        self._show_parts = False
        self._live_total = 0.0
        self._graph_dlg = None

        root = QVBoxLayout(self)
        root.setContentsMargins(*TAB_MARGINS)
        root.setSpacing(TAB_SPACING)
        root.addLayout(self._build_toolbar())
        root.addWidget(self._build_kpi_strip())
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        self.fig = Figure(figsize=(9, 5), constrained_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.canvas.setMinimumHeight(240)
        self._hover = None            # the chart's hover artists, rebuilt with every draw
        self.hovered = None           # index of the week under the mouse, or None
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)
        split.addWidget(self.canvas)
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_table(), tr("주간", "Weekly"))
        self._pl_table = self._make_table(PL_COLUMNS, tr("새로고침을 누르면 총 손익을 나눠 보여 줍니다.",
                                                         "Press Refresh to split the total P/L."))
        self._pl_table.setToolTip(tr("총 손익(총자산 − 원금) = 실현 손익 + 평가 손익 + 배당 + 이자 + 기타. "
                                     "연도 행의 평가 손익은 그해 동안의 증감. 원화 기준.",
                                     "Total P/L (total − principal) = realized + unrealized + dividends + interest + "
                                     "other. A year row's unrealized P/L is its change over the year. In KRW."))
        self._tabs.addTab(self._pl_table, tr("손익 분해", "P/L Breakdown"))
        self._stock_table = self._make_table(STOCK_COLUMNS, tr("새로고침을 누르면 종목별 손익이 계산됩니다.",
                                                               "Press Refresh to compute P/L by stock."))
        self._stock_table.setSortingEnabled(True)
        self._tabs.addTab(self._stock_table, tr("종목별", "By Stock"))
        split.addWidget(self._tabs)
        split.setSizes([380, 420])
        root.addWidget(split, 1)
        self._footer = make_footer_label(tr("탭을 열면 시세를 불러와 계산합니다.", "Prices are loaded and computed when the tab opens."))
        root.addWidget(self._footer)
        self._apply_parts_visibility()

    # ---layout ---
    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        self._currency_btn = make_button(_CURRENCY_STATES[0][1], checkable=True, on_click=self._on_currency_clicked,
                                         tooltip=tr("금액과 수익률을 원화 ↔ 달러 기준으로 전환",
                                                    "Switch amounts and returns between KRW and USD"))
        row.addWidget(self._currency_btn)
        row.addSpacing(_GROUP_GAP)
        self._rate_lbl = QLabel("USD/KRW: -")
        self._rate_lbl.setObjectName("muted")
        row.addWidget(self._rate_lbl)
        row.addStretch()
        self._parts_btn = make_button(_PARTS_STATES[0][1], checkable=True, on_click=self._on_parts_clicked,
                                      tooltip=tr("주간 표에 주식 · 예수금 · CMA · 출금 · 원금 칸 보이기",
                                                 "Show the stocks / cash / CMA / withdrawn / principal columns"))
        self._graph_btn = make_button(_LBL_GRAPH, on_click=self._show_graph)
        self.refresh_btn = make_button(_LBL_REFRESH, "primary", self.refresh,
                                       tooltip=tr("장부 · 거래 기록 · 종가로 다시 계산", "Recompute from the ledger, trades and closes"))
        for btn in (self._parts_btn, self._graph_btn):
            row.addWidget(btn)
        row.addSpacing(_GROUP_GAP)
        row.addWidget(self.refresh_btn)
        fix_toolbar_widths([self._currency_btn, self._parts_btn, self._graph_btn, self.refresh_btn])
        return row

    def _build_kpi_strip(self) -> KpiStrip:
        strip = KpiStrip()
        self._kpi = strip
        strip.add("live", tr("총자산(실시간)", "Total (live)"))
        strip.add("week_pl", tr("이번 주 손익", "This Week P/L"))
        strip.add_divider()
        strip.add("securities", tr("증권 계좌", "Securities"))
        strip.add("withdrawal", tr("출금", "Withdrawn"))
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
        table = QTableWidget(0, len(COLUMNS))
        setup_table(table, empty_text=tr("탭을 열면 주간 자산이 계산됩니다.", "The weekly assets are computed when the tab opens."))
        self._grouped_hdr = GroupedHeaderView(_GROUPS, self._sub_labels(), table, group_h=22, sub_h=18,
                                              sortable=True, merged=_MERGED)
        table.setHorizontalHeader(self._grouped_hdr)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._grouped_hdr.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._grouped_hdr.setSortIndicator(COL["date"], Qt.SortOrder.DescendingOrder)
        install_table_keys(table)
        self._table = table
        return table

    @staticmethod
    def _make_table(columns: list[str], empty_text: str) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        setup_table(table, empty_text=empty_text)
        table.setHorizontalHeaderLabels(columns)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        install_table_keys(table)
        return table

    def _sub_labels(self) -> list[str]:
        labels = [label for _key, label in COLUMNS]
        labels[COL["total"]] = tr(f"총자산({self._currency})", f"Total Assets ({self._currency})")
        return labels

    # ---loading ---
    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh()

    def refresh(self):
        if self._thread is not None and self._thread.isRunning():
            return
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
            self.status_message.emit(tr(f"총자산 계산 실패: {error}", f"Total assets failed: {error}"))
            self._footer.setText(tr(f"불러오기 실패: {error}", f"Load failed: {error}"))
            return
        self.show_result(build(inputs, _dt.date.today().isoformat()))

    def show_result(self, result: dict):
        self._result = result
        self._render()
        self.status_message.emit(tr("총자산 계산 완료", "Total assets ready"))

    def _render(self):
        result = self._result
        s = result.get("summary") or {}
        fx = s.get("fx")
        self._rate_lbl.setText(f"USD/KRW: {fx:,.1f}" if fx else "USD/KRW: -")
        self._fill_kpis(s)
        self._fill_table(result.get("weekly") or [])
        self._fill_breakdown(result.get("breakdown") or {})
        self._draw(result.get("weekly") or [])
        self._update_footer(result)

    # ---currency / parts ---
    @property
    def _usd(self) -> bool:
        return self._currency == "USD"

    def _on_currency_clicked(self, _checked: bool = False):
        self._set_currency("USD" if self._currency == "KRW" else "KRW")

    def _set_currency(self, value: str):
        self._currency = value
        self._currency_btn.setText(dict(_CURRENCY_STATES)[value])
        self._currency_btn.setChecked(value != _CURRENCY_STATES[0][0])
        self._grouped_hdr.set_sub_labels(self._sub_labels())
        if self._result:
            self._render()
        else:
            self._update_live_kpis()

    def _on_parts_clicked(self, _checked: bool = False):
        self._show_parts = not self._show_parts
        self._apply_parts_visibility()

    def _apply_parts_visibility(self):
        self._parts_btn.setText(dict(_PARTS_STATES)[self._show_parts])
        self._parts_btn.setChecked(self._show_parts)
        for c in _PART_COLS:
            self._table.setColumnHidden(c, not self._show_parts)

    # ---values in the chosen currency ---
    def _money(self, krw: float | None, rate: float | None, usd: float | None = None) -> float | None:
        """The amount in the chosen currency: `usd` when given (a USD figure
        computed on its own), else `krw` over the rate."""
        if not self._usd:
            return krw
        if usd is not None:
            return usd
        return krw / rate if krw is not None and rate else None

    def _fmt(self, v: float | None, signed: bool = False) -> str:
        if v is None:
            return "-"
        if self._usd:
            sign = ("+" if v > 0 else "-" if v < 0 else "") if signed else ("-" if v < 0 else "")
            return f"{sign}${abs(v):,.0f}"
        return f"{v:+,.0f}" if signed else f"{v:,.0f}"

    def _sfx(self, key: str) -> str:
        return key + "_usd" if self._usd else key

    # ---KPI strip ---
    def _fill_kpis(self, s: dict):
        if not s:
            return
        fx = s.get("fx")
        set_value = self._kpi.set_value
        set_value("securities", self._fmt(self._money(s["securities"], fx, s.get("securities_usd"))))
        set_value("withdrawal", self._fmt(self._money(s["withdrawal"], fx, s.get("withdrawal_usd"))))
        set_value("principal", self._fmt(self._money(s["principal"], fx, s.get("principal_usd"))),
                  tooltip=tr("달러 기준 원금은 입금한 날의 환율로 바꿔 더한 값", "The USD principal adds each deposit at its day's rate")
                  if self._usd else "")
        pl = self._money(s["total_pl"], fx, s.get("total_pl_usd"))
        set_value("total_pl", self._fmt(pl, signed=True), _color(pl), tooltip=tr("총자산 − 원금", "Total assets − principal"))
        twr = s.get(self._sfx("twr"))
        set_value("twr", _pct(twr), _color(twr), tooltip=tr(
            f"{s['since']}부터, 증권 계좌 자산 기준 시간가중수익률 (같은 기간 KOSPI {_pct(s.get(self._sfx('kospi')))})",
            f"Since {s['since']}, time-weighted return of the securities "
            f"(KOSPI over the same span {_pct(s.get(self._sfx('kospi')))})"))
        for key in ("twr_annual", "twr_ytd", "kospi_ytd"):
            src = {"twr_annual": "twr_usd_annual", "twr_ytd": "twr_usd_ytd", "kospi_ytd": "kospi_usd_ytd"}[key] \
                if self._usd else key
            v = s.get(src)
            set_value(key, _pct(v), _color(v))
        self._update_live_kpis()

    def update_live_asset(self, current_total: float):
        """Trading History's live total (its total_asset_updated signal)."""
        self._live_total = current_total
        self._update_live_kpis()

    def _update_live_kpis(self):
        s = (self._result or {}).get("summary") or {}
        weekly = (self._result or {}).get("weekly") or []
        fx = s.get("fx")
        live = self._live_total or s.get("total")
        if not live:
            self._kpi.set_value("live", "-")
            self._kpi.set_value("week_pl", "-")
            return
        self._kpi.set_value("live", self._fmt(self._money(live, fx)), tooltip=tr(
            "Trading History의 실시간 총자산 (평가액 + 예수금 + CMA + 출금)",
            "Trading History's live total (valuation + cash + CMA + withdrawn)"))
        this_week = _dt.date.today().isocalendar()[:2]
        before = [w for w in weekly if _dt.date.fromisoformat(w["date"]).isocalendar()[:2] < this_week]
        if not before or not s:
            self._kpi.set_value("week_pl", "-")
            return
        last = before[-1]
        if self._usd:
            pl = (live / fx - s["principal_usd"] - last["cum_pl_usd"]) if fx and last.get("cum_pl_usd") is not None else None
        else:
            pl = live - s["principal"] - last["cum_pl"]
        self._kpi.set_value("week_pl", self._fmt(pl, signed=True), _color(pl), tooltip=tr(
            f"{last['date']} 종가 대비 총 손익의 변화 (입출금 제외)",
            f"Change of the total P/L since the {last['date']} close (flows excluded)"))

    # ---weekly table ---
    def _fill_table(self, weekly: list[dict]):
        table = self._table
        table.setSortingEnabled(False)
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(weekly))
            for r, w in enumerate(weekly):
                rate = w.get("fx")
                order = _dt.date.fromisoformat(w["date"]).toordinal()
                cells = {
                    "date": self._center(w["date"], order),
                    "kospi": self._num(f"{w['kospi']:,.0f}" if w.get("kospi") else "-", w.get("kospi") or 0.0),
                    "kospi_week": self._pct_item(w.get(self._sfx("kospi_week"))),
                    "kospi_cum": self._pct_item(w.get(self._sfx("kospi_cum"))),
                    "total": self._amount(self._money(w["total"], rate, w.get("total_usd"))),
                    "excess": self._pct_item(w.get(self._sfx("excess"))),
                    "week_flow": self._amount(self._money(w["week_flow"], rate), signed=True, plain=True),
                    "week_pl": self._amount(self._money(w["week_pl"], rate, w.get("week_pl_usd")), signed=True),
                    "week_twr": self._pct_item(w.get(self._sfx("week_twr"))),
                    "cum_pl": self._amount(self._money(w["cum_pl"], rate, w.get("cum_pl_usd")), signed=True),
                    "twr": self._pct_item(w.get(self._sfx("twr"))),
                }
                for key in ("stocks", "cash", "cma", "withdrawal"):
                    cells[key] = self._amount(self._money(w[key], rate))
                cells["principal"] = self._amount(self._money(w["principal"], rate, w.get("principal_usd")))
                for key, item in cells.items():
                    table.setItem(r, COL[key], item)
        finally:
            table.setUpdatesEnabled(True)
            table.setSortingEnabled(True)
        self._scroll_to_latest()

    def _scroll_to_latest(self):
        """Bring the newest week into view whatever the sort order (user
        direction 2026-12-02): the top row when sorted newest first."""
        table = self._table
        rows = [(table.item(r, COL["date"]).text(), r) for r in range(table.rowCount())
                if table.item(r, COL["date"]) is not None]
        if not rows:
            return
        table.scrollToItem(table.item(max(rows)[1], COL["date"]), QTableWidget.ScrollHint.PositionAtCenter)
        if max(rows)[1] == 0:
            table.scrollToTop()

    @staticmethod
    def _center(text: str, order: int) -> NumericItem:
        item = NumericItem(text, order)
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        return item

    @staticmethod
    def _num(text: str, key: float, color=None) -> NumericItem:
        item = NumericItem(text, key)
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if color:
            item.setForeground(QColor(color))
        return item

    def _amount(self, v: float | None, signed: bool = False, plain: bool = False) -> NumericItem:
        if v is None:
            return self._num("-", float("-inf"))
        if signed and not round(v):
            return self._num("" if plain else "0", 0.0)
        return self._num(self._fmt(v, signed), v, None if plain else (_color(round(v)) if signed else None))

    def _pct_item(self, v: float | None) -> NumericItem:
        return self._num(_pct(v), v if v is not None else float("-inf"), _color(v))

    # ---P/L breakdown (KRW) ---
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
                    table.setItem(r, c, self._krw(row[key]))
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
                    table.setItem(r, c, self._krw(row[key]))
        finally:
            table.setUpdatesEnabled(True)
            table.setSortingEnabled(True)
            table.sortItems(len(STOCK_COLUMNS) - 1, Qt.SortOrder.DescendingOrder)   # largest total first

    @classmethod
    def _krw(cls, v: float) -> NumericItem:
        return cls._num(f"{v:+,.0f}" if round(v) else "0", v, _color(round(v)))

    # ---chart ---
    def _draw(self, weekly: list[dict]):
        self.fig.clear()
        self._hover = None
        self.hovered = None
        if not weekly:
            self.canvas.draw_idle()
            return
        ax1, ax2 = self.fig.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": [3, 2]})
        x = [_dt.date.fromisoformat(w["date"]) for w in weekly]
        unit = 1.0 if self._usd else 1e8

        def val(w, key):
            v = self._money(w[key], w.get("fx"))
            return v / unit if v is not None else float("nan")
        sec = [val(w, "securities") for w in weekly]
        tot = [val(w, "total") for w in weekly]
        ax1.fill_between(x, 0, sec, color=ACCENT, alpha=0.55, label=tr("증권 계좌 자산", "Securities"), linewidth=0)
        ax1.fill_between(x, sec, tot, color=TEXT_FAINT, alpha=0.35, label=tr("출금 (다른 자산)", "Withdrawn (other assets)"),
                         linewidth=0)
        if self._usd:
            ax1.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"${v / 1e3:,.0f}k"))
        else:
            ax1.set_ylabel(tr("억 원", "100M KRW"))
        ax1.legend(loc="upper left", fontsize=8, frameon=False)
        ax1.grid(alpha=0.2)
        twr_key, k_key = self._sfx("twr"), self._sfx("kospi_cum")
        ax2.plot(x, [w[twr_key] * 100 for w in weekly], color=PROFIT, linewidth=1.6,
                 label=tr(f"누적 TWR ({self._currency})", f"Cumulative TWR ({self._currency})"))
        kx = [(xi, w[k_key] * 100) for xi, w in zip(x, weekly) if w.get(k_key) is not None]
        if kx:
            ax2.plot([k[0] for k in kx], [k[1] for k in kx], color=TEXT_MUTED, linewidth=1.2,
                     label="KOSPI" + (" (USD)" if self._usd else ""))
        ax2.axhline(0, color=TEXT_FAINT, linewidth=0.8)
        ax2.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:+.0f}%"))
        ax2.legend(loc="upper left", fontsize=8, frameon=False)
        ax2.grid(alpha=0.2)
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%y-%m"))
        self._add_hover(ax1, ax2, x, sec, tot, weekly)
        self.canvas.draw_idle()

    # ---chart hover: a marker on every line at the week under the mouse ---
    def _add_hover(self, ax1, ax2, x, sec, tot, weekly):
        twr_key, k_key = self._sfx("twr"), self._sfx("kospi_cum")
        nan = float("nan")
        series = [(ax1, sec, ACCENT), (ax1, tot, TEXT_FAINT),
                  (ax2, [w[twr_key] * 100 for w in weekly], PROFIT),
                  (ax2, [w[k_key] * 100 if w.get(k_key) is not None else nan for w in weekly], TEXT_MUTED)]
        markers = []
        for ax, values, color in series:
            (m,) = ax.plot([x[-1]], [values[-1]], "o", markersize=7, color=color, markerfacecolor=SURFACE,
                           markeredgewidth=2, zorder=8, visible=False)
            markers.append((m, values))
        lines = [ax.axvline(x[-1], color=TEXT_FAINT, linewidth=0.8, linestyle=":", zorder=7, visible=False)
                 for ax in (ax1, ax2)]
        box = ax1.annotate("", xy=(0, 1), xycoords="axes fraction", xytext=(8, -8), textcoords="offset points",
                           ha="left", va="top", fontsize=8.5, color=TEXT, zorder=9, visible=False, linespacing=1.6,
                           bbox={"boxstyle": "round,pad=0.5", "fc": HDR_BG, "ec": TEXT_FAINT, "alpha": 0.95})
        self._hover = {"x": x, "num": mdates.date2num(x), "weekly": weekly, "markers": markers, "lines": lines,
                       "box": box, "axes": (ax1, ax2)}

    def hover_text(self, i: int) -> str:
        """The value box of week i: date, total, securities, P/L of the week,
        TWR and KOSPI, in the chosen currency."""
        w = self._result["weekly"][i]
        rate = w.get("fx")
        k = w.get(self._sfx("kospi_cum"))
        return "\n".join([
            w["date"],
            tr("총자산", "Total") + "  " + self._fmt(self._money(w["total"], rate, w.get("total_usd"))),
            tr("증권 계좌", "Securities") + "  " + self._fmt(self._money(w["securities"], rate)),
            tr("주간 손익", "Week P/L") + "  " + self._fmt(self._money(w["week_pl"], rate, w.get("week_pl_usd")), signed=True),
            f"TWR  {_pct(w.get(self._sfx('twr')))}   KOSPI  {_pct(k)}",
        ])

    def show_hover(self, i: int | None):
        h = self._hover
        if h is None or i == self.hovered:
            return
        self.hovered = i
        visible = i is not None
        for m, values in h["markers"]:
            if visible:
                m.set_data([h["x"][i]], [values[i]])
            m.set_visible(visible and values[i] == values[i])        # NaN (no KOSPI) shows no marker
        for line in h["lines"]:
            if visible:
                line.set_xdata([h["x"][i], h["x"][i]])
            line.set_visible(visible)
        if visible:
            # The box sits in the corner away from the mouse.
            right = i > len(h["x"]) / 2
            h["box"].set_text(self.hover_text(i))
            h["box"].xy = (0, 1) if right else (1, 1)
            h["box"].set_position((8, -46) if right else (-8, -8))     # left: below the legend
            h["box"].set_ha("left" if right else "right")
        h["box"].set_visible(visible)
        self.canvas.draw_idle()

    def _on_motion(self, event):
        h = self._hover
        if h is None or event.inaxes not in h["axes"] or event.xdata is None:
            self.show_hover(None)
            return
        num = h["num"]
        j = bisect.bisect_left(num, event.xdata)
        if j >= len(num):
            j = len(num) - 1
        elif j > 0 and event.xdata - num[j - 1] < num[j] - event.xdata:
            j -= 1
        self.show_hover(j)

    def _on_leave(self, _event):
        self.show_hover(None)

    def _show_graph(self):
        weekly = (self._result or {}).get("weekly") or []
        if not weekly:
            self.status_message.emit(tr("그래프: 아직 계산된 주간 자산이 없습니다", "Graph: no weekly assets computed yet"))
            return
        nan = float("nan")
        dlg = TotalAssetsGraphDialog(
            [w["date"] for w in weekly],
            [w["kospi_cum"] * 100 if w.get("kospi_cum") is not None else 0.0 for w in weekly],
            [w["twr"] * 100 for w in weekly],
            [w["twr_usd"] * 100 for w in weekly],
            [w["total"] for w in weekly],
            [w["total_usd"] if w.get("total_usd") is not None else nan for w in weekly],
            self, kospi_levels=[w.get("kospi") for w in weekly])
        self._graph_dlg = dlg
        try:
            dlg.exec()
        finally:
            self._graph_dlg = None

    def _update_footer(self, result: dict):
        s = result.get("summary") or {}
        missing = result.get("missing") or []
        parts = [tr(f"기준일 {s.get('date', '-')}", f"As of {s.get('date', '-')}"),
                 tr("증권 계좌 = 장부의 입출금 − 매수 + 매도 + 보유 종목 × 종가 + CMA · 주간 손익은 입출금 제외",
                    "Securities = ledger flows − buys + sells + holdings × close + CMA · weekly P/L excludes flows")]
        if missing:
            parts.append(tr(f"시세 없는 종목 {len(missing)}개는 매입가로 평가 ({', '.join(missing)})",
                            f"{len(missing)} tickers without prices valued at cost ({', '.join(missing)})"))
        self._footer.setText("   ·   ".join(parts))

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        return {"currency": self._currency, "show_parts": self._show_parts}

    def import_state(self, state: dict) -> None:
        self._show_parts = bool(state.get("show_parts", False))
        self._apply_parts_visibility()
        self._set_currency(state.get("currency", "KRW"))


# Every label this tab's toolbar buttons can show (the shared toolbar width).
register_toolbar_labels(*(label for _, label in _CURRENCY_STATES), *(label for _, label in _PARTS_STATES),
                        _LBL_GRAPH, _LBL_REFRESH)
