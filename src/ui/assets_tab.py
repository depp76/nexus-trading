"""ui/assets_tab.py — TradingRecordTab, the "Total Assets" tab (docs/ui.md 8.44).

Total assets rebuilt from the records instead of typed in week by week (the
Asset Trend tab merged into this one on 2026-12-02, user decision): the
securities accounts -- cash from the cash-flow ledger and the trades, the
stocks at each day's close, the CMA -- plus the withdrawals that became
other assets. Maths in the Qt-free ui.assets_calc; inputs from
AssetTrendThread.

KPI strip: the live total Trading History sends (update_live_asset) and this
week's P/L | securities · withdrawn · principal · total P/L | TWR (since the
start, annualised, this year), MWR (annualised since the start, this year;
docs/ui.md 8.62) and KOSPI this year. Below, three sub-tabs of one width:
주간 (the weekly table) | 손익 분해 (one row per month from
assets_calc.PL_MONTH_START, a row for what came before it, and the total) |
종목별.

Layout of 2026-12-02 (user direction): there is no toolbar row. The currency
button and the 매매기준율 label sit in the sub-tab row's right corner, and
the button changes only the weekly table's 구성 group -- header 구성(KRW) /
구성(USD), its five columns in won or in dollars at the row's 매매기준율
(the principal as principal_usd: each deposit at its own day's rate). The
KPI strip, the chart with its hover box and every other column are always
won; the table's USD group of the same morning was removed (the numbers no
longer fitted).

No refresh button (user direction 2026-12-02): the first show computes, then
MainWindow's 60-second auto-update tick (auto_update_tick) recomputes with
today's live prices; an unchanged result repaints nothing and a changed one
keeps the table's scroll position. The 구성 button went the same day (the
parts are always shown).

The chart (the accounts as stacked areas, the TWR against KOSPI) opens in a
window of its own from the 그래프 button beside the currency button
(ui/dialogs/assets_chart.py, docs/ui.md 8.53, 2026-12-03); it was drawn in
the tab above the table from 2026-12-02 until then.

The weekly records typed before the merge stay in portfolio.db
(asset_records) but are no longer shown (user decision 2026-12-02).

Closed weeks (docs/ui.md 8.59, 2026-12-04): a week's row is saved in
weekly_snapshots once the week has ended; a later run whose total or
principal differs marks the row and shows the 마감 갱신 button, which
replaces the saved values after a confirmation.
"""
from __future__ import annotations

import datetime as _dt
import logging
import sqlite3

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QMenu, QMessageBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import trade_db
from i18n import tr
from threads.account_threads import AssetTrendThread
from ui.assets_calc import PL_BEFORE, PL_MONTH_START, PL_PARTS, build, snapshot_of, week_closed, week_key
from ui.colors import LOSS, PROFIT, WARN
from ui.dialogs.assets_chart import AssetsChartDialog, fmt_amount as _fmt, fmt_pct as _pct
from ui.common import (
    BTN_H, EqualWidthTabBar, KpiStrip, TAB_MARGINS, TAB_SPACING, ThreadOwnerMixin, fix_toolbar_widths, install_table_keys,
    FooterBar, make_button, register_toolbar_labels, setup_table, stale_sender,
)
from ui.table_headers import GroupedHeaderView
from ui.table_items import NumericItem
from ui.theme import TEXT_SUB

logger = logging.getLogger(__name__)

_TITLE = "Total Assets"     # message boxes are titled with the tab name (docs/ui.md 8.5)

# Cycle buttons (value, label); the first is the default and shows unchecked.
# The 그래프 button (docs/ui.md 8.53): opens the chart window.
_CHART_LABEL = tr("그래프", "Chart")
# "구성 통화" (was "통화" until 2026-12-03, docs/ui.md 8.51): it converts only the
# weekly table's 구성 columns; the button and the rate show on 주간 only.
# The 마감 갱신 button (docs/ui.md 8.59): shown while closed weeks differ from their snapshots.
_RESNAP_LABEL = tr("마감 갱신", "Re-close")
_CURRENCY_STATES = (("KRW", tr("구성 통화(KRW)", "Parts (KRW)")), ("USD", tr("구성 통화(USD)", "Parts (USD)")))
_GROUP_GAP = 12
# Starting column widths of the 손익 분해 / 종목별 tables (px): month or code,
# stock name, amount.
_LABEL_COL_W = 100
_NAME_COL_W = 180
_AMOUNT_COL_W = 130

# The weekly table: (key, label). 날짜 · 총자산 · KOSPI 대비 are one header
# cell over both rows; the rest sit under a group. No week column (user
# direction 2026-12-02): the date says which week it is. No USD group either
# (same day): the 구성 group alone follows the currency button.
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
PART_KEYS = ("stocks", "cash", "cma", "withdrawal", "principal")     # the 구성 group, in column order


def parts_group_label(currency: str) -> str:
    """The 구성 group's header: it names the currency its columns are in."""
    return tr(f"구성({currency})", f"Parts ({currency})")


_GROUPS = [("KOSPI", COL["kospi"], 3, TEXT_SUB), (tr("주간", "Weekly"), COL["week_flow"], 3, TEXT_SUB),
           (tr("누적", "Cumulative"), COL["cum_pl"], 2, TEXT_SUB),
           (parts_group_label("KRW"), COL["stocks"], len(PART_KEYS), TEXT_SUB)]
_MERGED = (COL["date"], COL["total"], COL["excess"])

_PART_LABELS = {"realized": tr("실현 손익", "Realized"), "unrealized": tr("평가 손익", "Unrealized"),
                "dividend": tr("배당", "Dividends"), "interest": tr("예탁금 이자", "Deposit Interest"),
                "cma_interest": tr("CMA 이자", "CMA Interest"), "other": tr("기타", "Other")}
PL_COLUMNS = [tr("월", "Month"), *(_PART_LABELS[k] for k in PL_PARTS), tr("합계", "Total")]
STOCK_COLUMNS = [tr("종목", "Stock"), tr("코드", "Code"), _PART_LABELS["realized"], _PART_LABELS["unrealized"],
                 _PART_LABELS["dividend"], tr("합계", "Total")]


def _color(v):
    return (PROFIT if v > 0 else LOSS) if v else None


def _month_label(month: str) -> str:
    """A breakdown row's label: the month, or what came before the first one."""
    if month == PL_BEFORE:
        year = PL_MONTH_START[:4]
        return tr(f"{year}년 이전", f"Before {year}")
    return month


class TradingRecordTab(ThreadOwnerMixin, QWidget):
    status_message = pyqtSignal(str)       # result text for the shown tab's footer row (8.47)
    progress_message = pyqtSignal(str)     # computation progress for the header line (8.56)
    # A 종목별 row asked for its trades (docs/ui.md 8.52): MainWindow shows them in Trading History.
    show_trades_requested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._result: dict = {}
        self._loaded_once = False
        self._currency = "KRW"
        self._live_total: float | None = None   # Trading History's live total; None until it sends one
        self._auto = False            # the running computation is a 60 s tick

        root = QVBoxLayout(self)
        root.setContentsMargins(*TAB_MARGINS)
        root.setSpacing(TAB_SPACING)
        root.addWidget(self._build_kpi_strip())
        self._chart_dlg: AssetsChartDialog | None = None   # the 그래프 window, made on first use (8.53)
        self._tabs = QTabWidget()
        # 주간 | 손익 분해 | 종목별 at one width; the row is tall enough for the corner's button.
        self._tabs.setTabBar(EqualWidthTabBar(min_height=BTN_H + 2))
        self._tabs.setCornerWidget(self._build_corner(), Qt.Corner.TopRightCorner)
        self._tabs.addTab(self._build_table(), tr("주간", "Weekly"))
        self._pl_table = self._make_table(PL_COLUMNS, tr("탭을 열면 총 손익을 나눠 보여 줍니다.",
                                                         "The total P/L is split when the tab opens."),
                                          [_LABEL_COL_W] + [_AMOUNT_COL_W] * (len(PL_COLUMNS) - 1))
        before = _month_label(PL_BEFORE)
        self._pl_table.setToolTip(tr(
            "총 손익(총자산 − 원금) = 실현 손익 + 평가 손익 + 배당 + 이자 + 기타. "
            f"{PL_MONTH_START}부터 한 달에 한 행: 실현 손익은 매도한 달, 배당·이자는 장부 날짜의 달, "
            "평가 손익은 그달 동안의 증감(이번 달은 오늘까지). "
            f"그 전의 기록이 있으면 '{before}' 한 행. 원화 기준.",
            "Total P/L (total − principal) = realized + unrealized + dividends + interest + other. "
            f"One row per month from {PL_MONTH_START}: realized P/L in the month of the sale, income in the month "
            "of its ledger date, unrealized P/L as its change over the month (this month: up to today). "
            f"Earlier records, if any, are one '{before}' row. In KRW."))
        self._tabs.addTab(self._pl_table, tr("손익 분해", "P/L Breakdown"))
        self._stock_table = self._make_table(STOCK_COLUMNS, tr("탭을 열면 종목별 손익이 계산됩니다.",
                                                               "P/L by stock is computed when the tab opens."),
                                             [_NAME_COL_W, _LABEL_COL_W] + [_AMOUNT_COL_W] * (len(STOCK_COLUMNS) - 2))
        self._stock_table.setSortingEnabled(True)
        # Double-click / Enter / context menu: that stock's trades in Trading History (8.52).
        self._stock_table.cellDoubleClicked.connect(self._on_stock_activated)
        install_table_keys(self._stock_table, on_activate=self._on_stock_activated)
        self._stock_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._stock_table.customContextMenuRequested.connect(self._on_stock_menu)
        self._stock_table.setToolTip(tr("더블클릭 · Enter: Trading History에서 이 종목의 거래 보기",
                                        "Double-click / Enter: this stock's trades in Trading History"))
        self._tabs.addTab(self._stock_table, tr("종목별", "By Stock"))
        self._pl_scroll_pending = False     # the breakdown still has to scroll to its newest month
        self._tabs.currentChanged.connect(self._on_sub_tab_changed)
        root.addWidget(self._tabs, 1)
        # No lasting footer line (8.44 ⑦); this row shows only the short-lived
        # messages and takes no height otherwise (docs/ui.md 8.47).
        self._footer = FooterBar(hide_when_empty=True)
        root.addWidget(self._footer)

    def show_status_message(self, text: str) -> None:
        self._footer.show_message(text)

    # ---layout ---
    def _build_corner(self) -> QWidget:
        """The sub-tab row's right corner: the day's rate and the currency
        button of the weekly table's 구성 group, shown on 주간 only (8.51)."""
        corner = QWidget()
        self._corner = corner
        row = QHBoxLayout(corner)
        row.setContentsMargins(0, 1, 0, 0)
        row.setSpacing(_GROUP_GAP)
        self._rate_lbl = QLabel(tr("매매기준율: -", "USD/KRW base rate: -"))
        self._rate_lbl.setObjectName("muted")
        row.addWidget(self._rate_lbl)
        self._resnap_btn = make_button(_RESNAP_LABEL, on_click=self.accept_snapshot_diffs)
        self._resnap_btn.hide()
        row.addWidget(self._resnap_btn)
        self._chart_btn = make_button(_CHART_LABEL, on_click=self.open_chart,
                                      tooltip=tr("총자산 · 증권 계좌 · TWR · KOSPI 차트를 새 창으로 엽니다",
                                                 "Open the total, securities, TWR and KOSPI chart in a window"))
        row.addWidget(self._chart_btn)
        self._currency_btn = make_button(_CURRENCY_STATES[0][1], checkable=True, on_click=self._on_currency_clicked,
                                         tooltip=tr("주간 표의 구성 칸(주식 · 예수금 · CMA · 출금 · 원금)을 원화 ↔ 달러로 전환. "
                                                    "달러는 그 행 날짜의 매매기준율, 원금은 입금한 날의 환율. "
                                                    "나머지 칸 · KPI · 차트는 늘 원화.",
                                                    "Switch the weekly table's parts columns (stocks, cash, CMA, "
                                                    "withdrawn, principal) between KRW and USD. Dollars at the row's "
                                                    "base rate, the principal at each deposit's rate. The other "
                                                    "columns, the KPIs and the chart stay in KRW."))
        row.addWidget(self._currency_btn)
        fix_toolbar_widths([self._resnap_btn, self._chart_btn, self._currency_btn])
        return corner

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
        strip.add("mwr_annual", tr("MWR (연환산)", "MWR (ann.)"))
        strip.add("mwr_ytd", tr("MWR (올해)", "MWR (YTD)"))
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
    def _make_table(columns: list[str], empty_text: str, widths: list[int]) -> QTableWidget:
        """A breakdown table with fixed starting column widths (user direction
        2026-12-02: stretched to the window they were far too wide); the
        columns stay resizable and the space right of the last one is left empty."""
        table = QTableWidget(0, len(columns))
        setup_table(table, empty_text=empty_text)
        table.setHorizontalHeaderLabels(columns)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for c, w in enumerate(widths):
            table.setColumnWidth(c, w)
        install_table_keys(table)
        return table

    @staticmethod
    def _centered(text: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        return item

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
        the footer row."""
        if self._thread is not None and self._thread.isRunning():
            return
        self._auto = auto
        thread = AssetTrendThread()
        if not auto:
            thread.progress.connect(self.progress_message)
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
            return
        self.show_result(build(inputs, _dt.date.today().isoformat()), auto=self._auto)

    def show_result(self, result: dict, auto: bool = False):
        """Show a computed result. An auto update that changed nothing
        repaints nothing; one that did keeps the table where it was. No
        footer line under the tables (user direction 2026-12-02): a manual
        run reports in the footer row (8.47), with the tickers valued at cost."""
        closed_now = self._save_new_snapshots(result)
        if auto and not closed_now and self._result and _same_result(result, self._result):
            return
        self._result = result
        self._render(keep_view=auto)
        if not auto:
            missing = result.get("missing") or []
            self.status_message.emit(tr("총자산 계산 완료", "Total assets ready") + (tr(
                f" · 시세 없는 종목 {len(missing)}개는 매입가로 평가 ({', '.join(missing)})",
                f" · {len(missing)} tickers without prices valued at cost ({', '.join(missing)})") if missing else ""))

    # ---closed weeks (docs/ui.md 8.59) ---
    def _save_new_snapshots(self, result: dict) -> bool:
        """Save the snapshots of weeks that closed since the last run (any
        run, the 60 s tick included: the first one on Monday closes last
        week); True when one was saved. A week this tab saved already (the
        thread read the table before that save) keeps its saved snapshot. A
        failed write is logged; the next run tries again."""
        new = result.get("snapshot_new") or []
        if not new:
            return False
        known = self._result.get("snapshots") or {}
        snapshots = result.setdefault("snapshots", {})
        snapshots.update({k: v for k, v in known.items() if k not in snapshots})
        news = [snap for snap in new if snap["week"] not in known]
        result["snapshot_new"] = []
        if not news:
            return False
        try:
            saved_at = trade_db.save_weekly_snapshots(news)
        except sqlite3.Error:
            logger.error("weekly snapshots could not be saved", exc_info=True)
            return False
        for snap in news:
            snapshots[snap["week"]] = dict(snap, saved_at=saved_at)
        logger.info("closed %d week(s): %s", len(news), ", ".join(s["week"] for s in news))
        return True

    def _sync_resnap_button(self) -> None:
        n = len(self._result.get("snapshot_diffs") or {})
        self._resnap_btn.setVisible(bool(n))
        self._resnap_btn.setText(f"{_RESNAP_LABEL} ({n})" if n else _RESNAP_LABEL)
        self._resnap_btn.setToolTip(tr(
            f"마감한 주 {n}개의 지금 계산이 저장된 마감 값과 다릅니다 (지난 날짜의 기록이 바뀜). 눌러서 확인하고 갱신",
            f"{n} closed week(s) now compute differently from their saved values (a past record changed). "
            "Click to review and update"))

    def accept_snapshot_diffs(self, _checked: bool = False) -> bool:
        """Show the closed weeks whose values changed and, when confirmed,
        save the current values as their snapshots. True when saved."""
        diffs = self._result.get("snapshot_diffs") or {}
        rows = {week_key(w["date"]): w for w in self._result.get("weekly") or []}
        changed = [(k, diffs[k], rows[k]) for k in sorted(diffs) if k in rows]
        if not changed:
            return False
        lines = [f"{now['date']}: {snap['total']:,.0f} → {now['total']:,.0f} ({now['total'] - snap['total']:+,.0f})"
                 for _k, snap, now in changed]
        shown = "\n".join(lines[:15]) + (tr(f"\n… 외 {len(lines) - 15}주", f"\n… and {len(lines) - 15} more")
                                          if len(lines) > 15 else "")
        answer = QMessageBox.question(self, _TITLE, tr(
            f"마감한 주 {len(changed)}개의 총자산이 저장된 값과 다릅니다 (마감 값 → 지금 계산):\n\n{shown}\n\n"
            "지난 날짜의 기록(체결 · 입출금 · 분할 보정)이 바뀐 결과입니다. 지금 계산으로 마감 값을 바꿀까요?",
            f"The total of {len(changed)} closed week(s) differs from the saved value (saved → now):\n\n{shown}\n\n"
            "A past record (a fill, a cash flow, a split) changed. Replace the saved values with the current ones?"))
        if answer != QMessageBox.StandardButton.Yes:
            return False
        try:
            saved_at = trade_db.save_weekly_snapshots([snapshot_of(now) for _k, _s, now in changed])
        except sqlite3.Error as e:
            logger.error("weekly snapshots could not be updated", exc_info=True)
            QMessageBox.critical(self, _TITLE, tr(f"마감 값을 저장하지 못했습니다:\n{e}", f"Could not save:\n{e}"))
            return False
        snapshots = self._result.setdefault("snapshots", {})
        for k, _snap, now in changed:
            snapshots[k] = dict(snapshot_of(now), saved_at=saved_at)
            diffs.pop(k, None)
        self._render(keep_view=True)
        self.status_message.emit(tr(f"마감 값 {len(changed)}주 갱신", f"{len(changed)} closed week(s) updated"))
        return True

    def _week_note(self, w: dict) -> tuple[str, dict | None]:
        """(tooltip of the row's date, the snapshot it differs from or None)."""
        today = self._result.get("today") or _dt.date.today().isoformat()
        if not week_closed(w["date"], today):
            return tr("진행 중인 주: 실시간 값 (다음 주 월요일에 마감)",
                      "Open week: live values (closed next Monday)"), None
        key = week_key(w["date"])
        snap = (self._result.get("snapshots") or {}).get(key)
        if snap is None:
            return tr("마감한 주, 아직 저장 전 (시세 없는 종목 또는 환율 대체가 풀리면 저장)",
                      "Closed week, not saved yet (saved once every price and the base rate are in)"), None
        when = str(snap.get("saved_at", ""))[:10]
        diff = (self._result.get("snapshot_diffs") or {}).get(key)
        if diff is None:
            return tr(f"마감 값 ({when} 저장)과 같음", f"Same as the closed value (saved {when})"), None
        return tr(f"마감 값 ({when} 저장)과 다름", f"Differs from the closed value (saved {when})"), diff

    def _render(self, keep_view: bool = False):
        result = self._result
        s = result.get("summary") or {}
        fx = s.get("fx")
        name = "USD/KRW (Yahoo): " if result.get("fx_source") == "yahoo" else tr("매매기준율: ", "USD/KRW base rate: ")
        self._rate_lbl.setText(name + (f"{fx:,.1f}" if fx else "-"))
        self._fill_kpis(s)
        self._sync_resnap_button()
        tables = (self._table, self._pl_table, self._stock_table)
        scroll = [(t.verticalScrollBar().value(), t.horizontalScrollBar().value()) for t in tables]
        self._fill_table(result.get("weekly") or [], scroll_to_latest=not keep_view)
        self._fill_breakdown(result.get("breakdown") or {}, scroll_to_latest=not keep_view)
        self._redraw_chart(keep_hover=keep_view)
        if keep_view:
            for t, (v, h) in zip(tables, scroll):
                t.verticalScrollBar().setValue(v)
                t.horizontalScrollBar().setValue(h)

    # ---currency (the weekly table's 구성 group only) ---
    @property
    def _usd(self) -> bool:
        return self._currency == "USD"

    def _on_currency_clicked(self, _checked: bool = False):
        self._set_currency("USD" if self._currency == "KRW" else "KRW")

    def _set_currency(self, value: str):
        """Refill the weekly table where it stands; the KPI strip and the
        chart are in won whatever the button says."""
        self._currency = value
        self._currency_btn.setText(dict(_CURRENCY_STATES)[value])
        self._currency_btn.setChecked(value != _CURRENCY_STATES[0][0])
        self._grouped_hdr.set_group_label(COL["stocks"], parts_group_label(value))
        if self._result:
            bars = (self._table.verticalScrollBar(), self._table.horizontalScrollBar())
            scroll = [bar.value() for bar in bars]
            self._fill_table(self._result.get("weekly") or [], scroll_to_latest=False)
            for bar, v in zip(bars, scroll):
                bar.setValue(v)

    # ---KPI strip (always KRW) ---
    def _fill_kpis(self, s: dict):
        if not s:
            # Nothing left to value (the last trade and ledger row were deleted):
            # the figures of the result before must not stay (review 2026-12-02).
            for key in ("securities", "withdrawal", "principal", "total_pl", "twr", "twr_annual", "twr_ytd",
                        "mwr_annual", "mwr_ytd", "kospi_ytd"):
                self._kpi.set_value(key, "-", tooltip="")
            self._update_live_kpis()
            return
        set_value = self._kpi.set_value
        for key in ("securities", "withdrawal", "principal"):
            set_value(key, _fmt(s[key]))
        pl = s["total_pl"]
        set_value("total_pl", _fmt(pl, signed=True), _color(pl), tooltip=tr("총자산 − 원금", "Total assets − principal"))
        twr = s.get("twr")
        set_value("twr", _pct(twr), _color(twr), tooltip=tr(
            f"{s['since']}부터, 증권 계좌 자산 기준 시간가중수익률 (같은 기간 KOSPI {_pct(s.get('kospi'))})",
            f"Since {s['since']}, time-weighted return of the securities "
            f"(KOSPI over the same span {_pct(s.get('kospi'))})"))
        for key in ("twr_annual", "twr_ytd", "kospi_ytd"):
            v = s.get(key)
            set_value(key, _pct(v), _color(v))
        # 8.62: the money-weighted return; "-" when the flows allow no single rate.
        mwr_tip = tr("금액가중수익률(XIRR): 입금·출금한 날짜와 금액, 지금 증권 계좌 평가액으로 계산. "
                     "돈이 많을 때의 수익률이 더 크게 반영된다. 해가 없거나 둘 이상이면 -",
                     "Money-weighted return (XIRR) from the days and amounts of each deposit and withdrawal and "
                     "today's securities; the return while more money was in counts more. - when no single rate fits")
        v = s.get("mwr_annual")
        set_value("mwr_annual", _pct(v), _color(v), tooltip=tr(f"{s['since']}부터, 연환산. ", f"Since {s['since']}, annualised. ") + mwr_tip)
        v = s.get("mwr_ytd")
        set_value("mwr_ytd", _pct(v), _color(v), tooltip=tr("작년 마지막 평가액부터 올해 기간 수익률. ",
                                                            "This year's period return from last year's last value. ") + mwr_tip)
        self._update_live_kpis()

    def update_live_asset(self, current_total: float):
        """Trading History's live total (its total_asset_updated signal)."""
        self._live_total = current_total
        self._update_live_kpis()

    def _update_live_kpis(self):
        s = (self._result or {}).get("summary") or {}
        weekly = (self._result or {}).get("weekly") or []
        # A real 0 from Trading History is a value, not "missing" (8.51); until
        # History sends one, the rebuilt total of the last day stands in and
        # the tooltip says so, with its day.
        if self._live_total is not None:
            live = self._live_total
            tip = tr("Trading History의 실시간 총자산 (평가액 + 예수금 + CMA + 출금)",
                     "Trading History's live total (valuation + cash + CMA + withdrawn)")
        else:
            live = s.get("total")
            tip = tr(f"{s.get('date', '-')} 기준 재계산 값 (장부 · 거래 · 종가). Trading History의 실시간 값이 오면 바뀝니다",
                     f"Rebuilt for {s.get('date', '-')} (ledger, trades, closes); replaced by Trading History's "
                     "live total when it arrives")
        if live is None:
            self._kpi.set_value("live", "-")
            self._kpi.set_value("week_pl", "-")
            return
        self._kpi.set_value("live", _fmt(live), tooltip=tip)
        this_week = _dt.date.today().isocalendar()[:2]
        before = [w for w in weekly if _dt.date.fromisoformat(w["date"]).isocalendar()[:2] < this_week]
        if not before or not s:
            self._kpi.set_value("week_pl", "-")
            return
        last = before[-1]
        pl = live - s["principal"] - last["cum_pl"]
        self._kpi.set_value("week_pl", _fmt(pl, signed=True), _color(pl), tooltip=tr(
            f"{last['date']} 종가 대비 총 손익의 변화 (입출금 제외)",
            f"Change of the total P/L since the {last['date']} close (flows excluded)"))

    # ---weekly table ---
    def _fill_table(self, weekly: list[dict], scroll_to_latest: bool = True):
        """Every column in won except the 구성 group, which follows the
        currency button: in USD each amount over the row's rate, the
        principal as principal_usd, `-` on a day without a rate."""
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
                }
                for key in PART_KEYS:
                    if not self._usd:
                        cells[key] = self._amount(w[key])
                    elif not rate:
                        cells[key] = self._amount(None)
                    else:
                        cells[key] = self._amount(w["principal_usd"] if key == "principal" else w[key] / rate,
                                                  usd=True)
                note, snap = self._week_note(w)
                cells["date"].setToolTip(note)
                if snap is not None:
                    tip = tr(f"마감 값 {snap['total']:,.0f} · 지금 계산 {w['total']:,.0f} · 차이 {w['total'] - snap['total']:+,.0f}\n"
                             f"원금: 마감 {snap['principal']:,.0f} · 지금 {w['principal']:,.0f}",
                             f"Closed {snap['total']:,.0f} · now {w['total']:,.0f} · diff {w['total'] - snap['total']:+,.0f}\n"
                             f"Principal: closed {snap['principal']:,.0f} · now {w['principal']:,.0f}")
                    for key in ("date", "total"):
                        cells[key].setForeground(QColor(WARN))
                        cells[key].setToolTip(tip)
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
        """A table amount: won unless `usd` (the 구성 group in USD)."""
        if v is None:
            return self._num("-", float("-inf"))
        if signed and not round(v):
            return self._num("" if plain else "0", 0.0)
        return self._num(_fmt(v, signed, usd), v, None if plain else (_color(round(v)) if signed else None))

    def _pct_item(self, v: float | None) -> NumericItem:
        return self._num(_pct(v), v if v is not None else float("-inf"), _color(v))

    # ---P/L breakdown (KRW) ---
    def _fill_breakdown(self, b: dict, scroll_to_latest: bool = True):
        if not b:
            return
        table = self._pl_table
        table.setUpdatesEnabled(False)
        try:
            # 전체 first, then the newest month down to the oldest (user direction 2026-12-02).
            rows = [(tr("전체", "All"), b["total"])] + [(_month_label(r["month"]), r) for r in reversed(b["months"])]
            table.setRowCount(len(rows))
            for r, (label, row) in enumerate(rows):
                table.setItem(r, 0, self._centered(label))
                for c, key in enumerate((*PL_PARTS, "sum"), 1):
                    table.setItem(r, c, self._krw(row[key]))
            bold = table.item(0, 0).font()
            bold.setBold(True)
            for c in range(table.columnCount()):
                table.item(0, c).setFont(bold)
        finally:
            table.setUpdatesEnabled(True)
        if scroll_to_latest:
            self._pl_scroll_pending = True
            self._scroll_breakdown()
        table = self._stock_table
        table.setSortingEnabled(False)
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(b["stocks"]))
            for r, row in enumerate(b["stocks"]):
                table.setItem(r, 0, self._centered(row["name"]))
                table.setItem(r, 1, self._centered(row["ticker"]))
                for c, key in enumerate(("realized", "unrealized", "dividend", "sum"), 2):
                    table.setItem(r, c, self._krw(row[key]))
        finally:
            table.setUpdatesEnabled(True)
            table.setSortingEnabled(True)
            table.sortItems(len(STOCK_COLUMNS) - 1, Qt.SortOrder.DescendingOrder)   # largest total first

    def _scroll_breakdown(self):
        """Show the total row and the current month, at the top since the
        months run newest first. A hidden table has no scroll range yet, so
        the scroll waits for its sub-tab to open."""
        if self._pl_scroll_pending and self._tabs.currentWidget() is self._pl_table:
            self._pl_scroll_pending = False
            self._pl_table.scrollToTop()

    def _on_sub_tab_changed(self, index: int):
        # The rate and the 구성 통화 button act on the weekly table alone (8.51).
        self._corner.setVisible(index == 0)
        self._scroll_breakdown()

    # ---the 그래프 window (8.53) ---
    def open_chart(self, _checked: bool = False):
        """Open the chart window, or bring the open one to the front."""
        if self._chart_dlg is None:
            self._chart_dlg = AssetsChartDialog(self)
            self._chart_dlg.chart.draw(self._result.get("weekly") or [])
        self._chart_dlg.show()
        self._chart_dlg.raise_()
        self._chart_dlg.activateWindow()

    def _redraw_chart(self, keep_hover: bool = False):
        """A new result reaches the open chart window; a closed one is drawn
        when it opens next."""
        dlg = self._chart_dlg
        if dlg is None:
            return
        if dlg.isVisible():
            dlg.chart.draw(self._result.get("weekly") or [], keep_hover=keep_hover)
        else:
            dlg.deleteLater()            # stale; the next open builds it from the current result
            self._chart_dlg = None

    # ---종목별 -> Trading History (8.52) ---
    def _stock_ticker_at(self, row: int) -> str:
        item = self._stock_table.item(row, 1) if row >= 0 else None
        return item.text().strip() if item is not None else ""

    def _on_stock_activated(self, row: int, _col: int = 0):
        ticker = self._stock_ticker_at(row)
        if ticker:
            self.show_trades_requested.emit(ticker)

    def _on_stock_menu(self, pos):
        row = self._stock_table.rowAt(pos.y())
        if not self._stock_ticker_at(row):
            return
        menu = QMenu(self)
        menu.addAction(tr("거래 내역 보기 (Trading History)", "Show trades (Trading History)"),
                       lambda: self._on_stock_activated(row))
        menu.exec(self._stock_table.viewport().mapToGlobal(pos))

    @classmethod
    def _krw(cls, v: float) -> NumericItem:
        return cls._num(f"{v:+,.0f}" if round(v) else "0", v, _color(round(v)))

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        return {"currency": self._currency}

    def import_state(self, state: dict) -> None:
        self._set_currency(state.get("currency", "KRW"))


def _same_result(a: dict, b: dict) -> bool:
    """True when two results show the same numbers (an auto update that
    found nothing new)."""
    keys = ("weekly", "summary", "breakdown", "missing", "fx_source", "snapshot_diffs")
    return all(a.get(k) == b.get(k) for k in keys)


# Every label the currency button can show (it keeps the shared toolbar width).
register_toolbar_labels(*(label for _, label in _CURRENCY_STATES), _CHART_LABEL, f"{_RESNAP_LABEL} (99)")
