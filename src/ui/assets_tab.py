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
stacked areas and the TWR against KOSPI. Below: 주간 (the weekly table:
won and dollar figures side by side, the dollar ones at the day's 매매기준율)
| 손익 분해 | 종목별, the parts columns always shown. The currency button
turns the KPI strip and the chart into USD (USD TWR, KOSPI in USD).

No refresh button (user direction 2026-12-02): the first show computes, then
MainWindow's 60-second auto-update tick (auto_update_tick) recomputes with
today's live prices; an unchanged result repaints nothing and a changed one
keeps the table's scroll position. The 구성 and 그래프 buttons went the same
day (the parts are always shown; TotalAssetsGraphDialog was removed).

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
from ui.table_headers import GroupedHeaderView
from ui.table_items import NumericItem
from ui.theme import ACCENT, HDR_BG, SURFACE, TEXT, TEXT_FAINT, TEXT_MUTED, TEXT_SUB

logger = logging.getLogger(__name__)

_TITLE = "Total Assets"     # message boxes are titled with the tab name (docs/ui.md 8.5)

# Cycle buttons (value, label); the first is the default and shows unchecked.
_CURRENCY_STATES = (("KRW", tr("통화(KRW)", "Currency (KRW)")), ("USD", tr("통화(USD)", "Currency (USD)")))
_GROUP_GAP = 12

# The weekly table: (key, label). 날짜 · 총자산 · KOSPI 대비 are one header
# cell over both rows; the rest sit under a group. No week column (user
# direction 2026-12-02): the date says which week it is. The USD group shows
# the dollar figures next to the won ones whatever the currency button says
# (user direction 2026-12-02), each at that day's 매매기준율.
COLUMNS = [
    ("date", tr("날짜", "Date")),
    ("kospi", tr("종가", "Close")), ("kospi_week", tr("주간 %", "Weekly %")), ("kospi_cum", tr("누적 %", "Cum. %")),
    ("total", tr("총자산", "Total Assets")), ("excess", tr("KOSPI 대비", "vs KOSPI")),
    ("week_flow", tr("입출금", "Flows")), ("week_pl", tr("손익", "P/L")), ("week_twr", "%"),
    ("cum_pl", tr("손익", "P/L")), ("twr", "TWR"),
    ("fx", tr("환율", "Rate")), ("total_usd", tr("총자산", "Total")), ("cum_pl_usd", tr("누적 손익", "Cum. P/L")),
    ("twr_usd", "TWR"), ("excess_usd", tr("KOSPI 대비", "vs KOSPI")),
    ("stocks", tr("주식", "Stocks")), ("cash", tr("예수금", "Cash")), ("cma", "CMA"),
    ("withdrawal", tr("출금", "Withdrawn")), ("principal", tr("원금", "Principal")),
]
COL = {key: i for i, (key, _label) in enumerate(COLUMNS)}
_GROUPS = [("KOSPI", COL["kospi"], 3, TEXT_SUB), (tr("주간", "Weekly"), COL["week_flow"], 3, TEXT_SUB),
           (tr("누적", "Cumulative"), COL["cum_pl"], 2, TEXT_SUB), ("USD", COL["fx"], 5, TEXT_SUB),
           (tr("구성", "Parts"), COL["stocks"], 5, TEXT_SUB)]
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
        self._live_total = 0.0
        self._auto = False            # the running computation is a 60 s tick
        self._updated_at = None       # when the last result came in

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
        self._pl_table = self._make_table(PL_COLUMNS, tr("탭을 열면 총 손익을 나눠 보여 줍니다.",
                                                         "The total P/L is split when the tab opens."))
        self._pl_table.setToolTip(tr("총 손익(총자산 − 원금) = 실현 손익 + 평가 손익 + 배당 + 이자 + 기타. "
                                     "연도 행의 평가 손익은 그해 동안의 증감. 원화 기준.",
                                     "Total P/L (total − principal) = realized + unrealized + dividends + interest + "
                                     "other. A year row's unrealized P/L is its change over the year. In KRW."))
        self._tabs.addTab(self._pl_table, tr("손익 분해", "P/L Breakdown"))
        self._stock_table = self._make_table(STOCK_COLUMNS, tr("탭을 열면 종목별 손익이 계산됩니다.",
                                                               "P/L by stock is computed when the tab opens."))
        self._stock_table.setSortingEnabled(True)
        self._tabs.addTab(self._stock_table, tr("종목별", "By Stock"))
        split.addWidget(self._tabs)
        split.setSizes([380, 420])
        root.addWidget(split, 1)
        self._footer = make_footer_label(tr("탭을 열면 시세를 불러와 계산합니다.", "Prices are loaded and computed when the tab opens."))
        root.addWidget(self._footer)

    # ---layout ---
    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        self._currency_btn = make_button(_CURRENCY_STATES[0][1], checkable=True, on_click=self._on_currency_clicked,
                                         tooltip=tr("KPI와 차트를 원화 ↔ 달러 기준으로 전환 (주간 표는 둘 다 보여 줌)",
                                                    "Switch the KPIs and the chart between KRW and USD "
                                                    "(the weekly table shows both)"))
        row.addWidget(self._currency_btn)
        row.addSpacing(_GROUP_GAP)
        self._rate_lbl = QLabel(tr("매매기준율: -", "USD/KRW base rate: -"))
        self._rate_lbl.setObjectName("muted")
        row.addWidget(self._rate_lbl)
        row.addStretch()
        fix_toolbar_widths([self._currency_btn])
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

    @staticmethod
    def _sub_labels() -> list[str]:
        labels = [label for _key, label in COLUMNS]
        labels[COL["total"]] = tr("총자산(KRW)", "Total Assets (KRW)")
        return labels

    # ---loading ---
    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh()

    def refresh(self, auto: bool = False):
        """Recompute from the ledger, the trades, the closes and today's live
        prices. `auto` (the 60 s tick) reports no progress and no result in
        the status bar."""
        if self._thread is not None and self._thread.isRunning():
            return
        self._auto = auto
        thread = AssetTrendThread()
        if not auto:
            thread.progress.connect(self.status_message)
        thread.finished.connect(self._on_inputs)
        self._track_thread(thread, "_thread")
        thread.start()

    def auto_update_tick(self):
        """MainWindow's 60-second auto-update tick: recompute once the tab has
        loaded (a tab never opened is left alone)."""
        if self._loaded_once:
            self.refresh(auto=True)

    def _on_inputs(self, inputs: dict, error: str):
        if stale_sender(self, "_thread"):
            return
        if error:
            if not self._auto:
                self.status_message.emit(tr(f"총자산 계산 실패: {error}", f"Total assets failed: {error}"))
            self._footer.setText(tr(f"불러오기 실패: {error}", f"Load failed: {error}"))
            return
        self.show_result(build(inputs, _dt.date.today().isoformat()), auto=self._auto)

    def show_result(self, result: dict, auto: bool = False):
        """Show a computed result. An auto update that changed nothing only
        moves the footer's time; one that did keeps the table where it was."""
        self._updated_at = _dt.datetime.now()
        if auto and self._result and _same_result(result, self._result):
            self._update_footer(result)
            return
        self._result = result
        self._render(keep_view=auto)
        if not auto:
            self.status_message.emit(tr("총자산 계산 완료", "Total assets ready"))

    def _render(self, keep_view: bool = False):
        result = self._result
        s = result.get("summary") or {}
        fx = s.get("fx")
        name = "USD/KRW (Yahoo): " if result.get("fx_source") == "yahoo" else tr("매매기준율: ", "USD/KRW base rate: ")
        self._rate_lbl.setText(name + (f"{fx:,.1f}" if fx else "-"))
        self._fill_kpis(s)
        tables = (self._table, self._pl_table, self._stock_table)
        scroll = [(t.verticalScrollBar().value(), t.horizontalScrollBar().value()) for t in tables]
        hovered = self.hovered
        self._fill_table(result.get("weekly") or [], scroll_to_latest=not keep_view)
        self._fill_breakdown(result.get("breakdown") or {})
        self._draw(result.get("weekly") or [])
        if keep_view:
            for t, (v, h) in zip(tables, scroll):
                t.verticalScrollBar().setValue(v)
                t.horizontalScrollBar().setValue(h)
            if hovered is not None and hovered < len(result.get("weekly") or []):
                self.show_hover(hovered)
        self._update_footer(result)

    # ---currency ---
    @property
    def _usd(self) -> bool:
        return self._currency == "USD"

    def _on_currency_clicked(self, _checked: bool = False):
        self._set_currency("USD" if self._currency == "KRW" else "KRW")

    def _set_currency(self, value: str):
        self._currency = value
        self._currency_btn.setText(dict(_CURRENCY_STATES)[value])
        self._currency_btn.setChecked(value != _CURRENCY_STATES[0][0])
        if self._result:
            self._render()
        else:
            self._update_live_kpis()

    # ---values in the chosen currency ---
    def _money(self, krw: float | None, rate: float | None, usd: float | None = None) -> float | None:
        """The amount in the chosen currency: `usd` when given (a USD figure
        computed on its own), else `krw` over the rate."""
        if not self._usd:
            return krw
        if usd is not None:
            return usd
        return krw / rate if krw is not None and rate else None

    def _fmt(self, v: float | None, signed: bool = False, usd: bool | None = None) -> str:
        """`v` as won or, when `usd` (default: the currency button), dollars."""
        if v is None:
            return "-"
        if self._usd if usd is None else usd:
            sign = ("+" if v > 0 else "-" if v < 0 else "") if signed else ("-" if v < 0 else "")
            return f"{sign}${abs(v):,.0f}"
        return f"{v:+,.0f}" if signed else f"{v:,.0f}"

    def _sfx(self, key: str) -> str:
        return key + "_usd" if self._usd else key

    # ---KPI strip ---
    def _fill_kpis(self, s: dict):
        if not s:
            # Nothing left to value (the last trade and ledger row were deleted):
            # the figures of the result before must not stay (review 2026-12-02).
            for key in ("securities", "withdrawal", "principal", "total_pl", "twr", "twr_annual", "twr_ytd",
                        "kospi_ytd"):
                self._kpi.set_value(key, "-", tooltip="")
            self._update_live_kpis()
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
    def _fill_table(self, weekly: list[dict], scroll_to_latest: bool = True):
        """Won columns in won and the USD group in dollars, whatever the
        currency button says (it only switches the KPIs and the chart)."""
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
                    "kospi_week": self._pct_item(w.get("kospi_week")),
                    "kospi_cum": self._pct_item(w.get("kospi_cum")),
                    "total": self._amount(w["total"]),
                    "excess": self._pct_item(w.get("excess")),
                    "week_flow": self._amount(w["week_flow"], signed=True, plain=True),
                    "week_pl": self._amount(w["week_pl"], signed=True),
                    "week_twr": self._pct_item(w.get("week_twr")),
                    "cum_pl": self._amount(w["cum_pl"], signed=True),
                    "twr": self._pct_item(w.get("twr")),
                    "fx": self._num(f"{rate:,.1f}" if rate else "-", rate or float("-inf")),
                    "total_usd": self._amount(w.get("total_usd"), usd=True),
                    "cum_pl_usd": self._amount(w.get("cum_pl_usd"), signed=True, usd=True),
                    "twr_usd": self._pct_item(w.get("twr_usd")),
                    "excess_usd": self._pct_item(w.get("excess_usd")),
                }
                for key in ("stocks", "cash", "cma", "withdrawal", "principal"):
                    cells[key] = self._amount(w[key])
                for key, item in cells.items():
                    table.setItem(r, COL[key], item)
        finally:
            table.setUpdatesEnabled(True)
            table.setSortingEnabled(True)
        if scroll_to_latest:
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

    def _amount(self, v: float | None, signed: bool = False, plain: bool = False, usd: bool = False) -> NumericItem:
        """A table amount: won unless `usd` (the table ignores the currency button)."""
        if v is None:
            return self._num("-", float("-inf"))
        if signed and not round(v):
            return self._num("" if plain else "0", 0.0)
        return self._num(self._fmt(v, signed, usd), v, None if plain else (_color(round(v)) if signed else None))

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

    def _update_footer(self, result: dict):
        s = result.get("summary") or {}
        missing = result.get("missing") or []
        parts = [tr(f"기준일 {s.get('date', '-')}", f"As of {s.get('date', '-')}"),
                 tr("증권 계좌 = 장부의 입출금 − 매수 + 매도 + 보유 종목 × 종가 + CMA · 주간 손익은 입출금 제외",
                    "Securities = ledger flows − buys + sells + holdings × close + CMA · weekly P/L excludes flows"),
                 {"base": tr("달러 환산 = 그날 매매기준율", "USD at the day's base rate"),
                  "mixed": tr("달러 환산 = 그날 매매기준율 (그 이전은 Yahoo 종가)",
                              "USD at the day's base rate (Yahoo's close before it starts)"),
                  "yahoo": tr("매매기준율을 못 읽어 Yahoo 환율 종가로 환산", "Base rates unavailable: USD at Yahoo's close")
                  }.get(result.get("fx_source") or "base")]
        if self._updated_at is not None:
            parts.append(tr(f"1분마다 자동 갱신 · 최근 {self._updated_at:%H:%M:%S}",
                            f"Auto-updated every minute · last {self._updated_at:%H:%M:%S}"))
        if missing:
            parts.append(tr(f"시세 없는 종목 {len(missing)}개는 매입가로 평가 ({', '.join(missing)})",
                            f"{len(missing)} tickers without prices valued at cost ({', '.join(missing)})"))
        self._footer.setText("   ·   ".join(parts))

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        return {"currency": self._currency}

    def import_state(self, state: dict) -> None:
        self._set_currency(state.get("currency", "KRW"))


def _same_result(a: dict, b: dict) -> bool:
    """True when two results show the same numbers (an auto update that
    found nothing new)."""
    keys = ("weekly", "summary", "breakdown", "missing", "fx_source")
    return all(a.get(k) == b.get(k) for k in keys)


# Every label this tab's toolbar buttons can show (the shared toolbar width).
register_toolbar_labels(*(label for _, label in _CURRENCY_STATES))
