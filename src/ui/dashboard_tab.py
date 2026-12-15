"""ui/dashboard_tab.py — the Dashboard tab (docs/ui.md 8.76).

The first tab: the markets' last move, the whole wealth in won and this
year's performance against KOSPI on one read-only screen, with three charts --
the invested money's make-up, the wealth's weekly amounts (securities and
withdrawn, Total Asset's chart window until 2026-12-06, docs/ui.md 8.88) and
the cumulative TWR against KOSPI. Every value
comes from what another tab already computed (MainWindow wires the signals;
tabs never reference each other):

- the market cards from Trading Universe's index rows (index_rows_changed /
  refresh_failed), matched by ticker in dashboard_calc.MARKET_INDICES;
- the US Treasury yield curve from the same index rows (the US 10Y row's
  "yield_curve", data.yield_curve via the Universe's refresh, 8.171): its
  spreads in the US strip's cell left of SOX, which opens the curve window
  (8.172; a chart card for a day);
- the rest from Total Asset's result (result_ready / result_failed). Shown
  first, the Dashboard asks for that result (assets_needed ->
  TradingRecordTab.ensure_loaded), so its figures do not wait for a visit to
  Total Asset, and the one running computation serves both screens.

No fetch, no timer, no DB read of its own. A failed source marks only its own
area, keeping the last good values; an empty ledger clears the asset figures
("-"), a real 0 shows as 0. When the data came in is the header's one
"최근 갱신" time (docs/ui.md 8.100): the section rows say only what is wrong
(waiting, failed), the valuation date is the asset strips' tooltip.
"""
from __future__ import annotations

import datetime as _dt

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from i18n import tr
from ui.colors import LOSS, PROFIT
from ui.theme import TEXT_FAINT
from ui.common import (
    FONT_HEADING, KpiStrip, TAB_MARGINS, TAB_SPACING,
    FOOTER_MESSAGE_MS, ThreadOwnerMixin, create_font,
)
from ui.asset_kpis import LEDGER_KEYS, LEDGER_TIP, PERF_GROUPS, WEALTH_GROUPS, fill_asset_kpis
from portfolio.dashboard_calc import (
    as_of_label, asset_series, breadth_sign, breadth_tip, change_digits, composition,
    equal_weight_tip, foreign_tip, format_breadth, format_change, format_eok, format_price, futures,
    futures_tip, hy_oas_tip, market_cards, mwr_series, pbr_tip, perf_series, program_tip, pulse, yield_curve,
)
from ui.dashboard_charts import AXIS_START, AssetChart, CompositionChart, PerfChart

_KPI_PRICE = "00,000.00"
_KPI_CHANGE = "-$00.00"           # the widest change a market cell reserves (8.79)
_KPI_PAIR = "-00,000 · -00,000"   # a pair cell: KOSPI · KOSDAQ, foreign · institutions (8.108, 8.140)
# The market strips, one a country (8.116; by country on three strips in
# 8.115, three since 8.114, two since 8.108): each is groups of cells
# divided like the asset strips (8.100), a key being a MARKET_INDICES ticker
# or a data.market_pulse cell, None an empty cell. Since 8.140 a column holds
# the same kind of figure in both countries: the headline indices (Korea has
# two, so a blank sits over the Dow) | volatility, currency, rate | each
# market's own (Korea's breadth and flows; SOX and WTI). Every cell has one
# width (8.110), so the columns and both dividers line up.
_MARKET_ROWS = ((("^KS11", "^KQ11", None), ("VKOSPI", "KRW=X", "KR3YT"),
                 ("breadth", "foreign", "institutional", "futures", "program")),
                (("^GSPC", "^IXIC", "^DJI"), ("^VIX", "DX-Y.NYB", "^TNX"), ("curve", "^SOX", "CL=F")))
# The pulse cells (8.108, 8.114): key, caption. The English ones leave the unit
# to the tooltip: with it they set every cell's width (8.140).
_PULSE_LABELS = {"breadth": tr("상승 비율 KS · KQ", "Advancers KS · KQ"),
                 "foreign": tr("외국인 억 KS · KQ", "Foreign KS · KQ"),
                 "institutional": tr("기관 억 KS · KQ", "Institutions KS · KQ"),
                 "futures": tr("K200 선물 억 외 · 기", "K200 futures F · I"),
                 "program": tr("프로그램 억 KS · KQ", "Program KS · KQ"),
                 # The US Treasury curve's spreads, bp (8.172): a click opens the curve.
                 # Captioned "Yield Curve" since 8.173 (금리차 bp 10Y−2Y · 3M in 8.172).
                 "curve": "Yield Curve"}


def _equal_cells(*strips: KpiStrip, width: int | None = None) -> int:
    """Give every cell of `strips` one width (docs/ui.md 8.110), the widest
    one's unless `width` is given: the cells start at even steps instead of
    each taking its own content's width plus a share of the strip's slack.
    Returns the width."""
    cells = [c for s in strips for c in s.cell_widgets.values()]
    if width is None:
        width = max(c.sizeHint().width() for c in cells)
    for c in (*cells, *(b for s in strips for b in s.blanks)):
        c.setFixedWidth(width)
    return width


def _color(v):
    return (PROFIT if v > 0 else LOSS) if v else None


def _section(title: str) -> QLabel:
    lbl = QLabel(title)
    lbl.setFont(create_font(FONT_HEADING))
    return lbl


def _status_label(align=Qt.AlignmentFlag.AlignRight) -> QLabel:
    """A status line in a section's title row (docs/ui.md 8.79): its text,
    however long, takes the room the row has and never widens the tab --
    a long one is cut, the tooltip has all of it."""
    lbl = _muted()
    lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    lbl.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
    return lbl


def _muted(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    return lbl


class DashboardTab(ThreadOwnerMixin, QWidget):
    open_tab_requested = pyqtSignal(str)   # "universe" | "assets": a card was clicked
    assets_needed = pyqtSignal()           # shown before any asset result: compute it
    ledger_requested = pyqtSignal()        # 원금 / 출금 clicked: Total Asset opens the ledger (8.77)
    ma_chart_requested = pyqtSignal(str)   # an index cell clicked: the Universe opens its MA chart (8.119)
    status_message = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict] | None = None      # the last index rows accepted
        self._market_error = ""
        self._result: dict | None = None          # the last Total Asset result
        self._charts_stale = False                # a result came while another tab was in front
        self._curve_dialog = None                 # the yield-curve window, once opened (8.172)
        self._asset_error = ""
        self._build_ui()
        self._render_market()
        self._render_assets()

    # ---layout ---
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*TAB_MARGINS)
        root.setSpacing(TAB_SPACING)

        head = QHBoxLayout()
        head.addWidget(_section(tr("시장", "Markets")))
        # The short-lived messages sit in this title row (8.79): a footer row
        # that appeared with them took its height from the charts.
        self._message = _status_label(Qt.AlignmentFlag.AlignLeft)
        self._message.setObjectName("faint")
        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.timeout.connect(self._clear_message)
        head.addSpacing(16)
        head.addWidget(self._message, 1)
        self._market_status = _status_label()
        head.addWidget(self._market_status, 1)
        root.addLayout(head)
        # Two strips like the asset ones, one a country (8.116; 8.115 had
        # Korea on two, 8.114 a macro row, 8.108 two strips, 8.100 one of
        # eight): Korea with its flows, then the US. Each index's change sits
        # right of its level, so a strip is as tall as the asset ones.
        labels = {c["ticker"]: c["label"] for c in market_cards([])}
        self._labels = labels
        self._market, self._us = KpiStrip(), KpiStrip()
        self._market_strips = (self._market, self._us)
        plain = None
        for strip, groups in zip(self._market_strips, _MARKET_ROWS):
            for i, group in enumerate(groups):
                if i:
                    strip.add_divider()
                for key in group:
                    if key is None:
                        strip.add_blank()
                    elif key in labels:
                        strip.add(key, labels[key], sample=_KPI_PRICE, inline_sub=_KPI_CHANGE)
                        plain = plain or strip.cells[key][0].sizeHint().height()
                    else:
                        # Built like the index cells (an inline sub-label, hidden: it took 11px of a
                        # figure that is wider than theirs, 8.140), so the strip keeps their height;
                        # their two colored numbers are rich text, whose line is a few pixels taller than a
                        # plain figure's: held to the index figures' height.
                        strip.add(key, _PULSE_LABELS[key], sample=_KPI_PAIR, inline_sub=" ")
                        value, unused = strip.cells[key]
                        value.setFixedHeight(plain)
                        unused.hide()
                        value.parentWidget().setMinimumWidth(value.fontMetrics().horizontalAdvance(_KPI_PAIR))
                        margins = strip.cell_widgets[key].layout().contentsMargins()
                        margins.setRight(2)               # the next cell's left margin is gap enough
                        strip.cell_widgets[key].layout().setContentsMargins(margins)
            strip.layout().addStretch(1)         # a shorter strip's cells at the left of a full-width frame
            strip.setCursor(Qt.CursorShape.PointingHandCursor)
            strip.setToolTip(tr("Trading Universe에서 보기", "Open in Trading Universe"))
            strip.installEventFilter(self)
            root.addWidget(strip, 0, Qt.AlignmentFlag.AlignLeft)
        self._market_keys = list(labels)
        # An index cell opens that index's MA chart (8.119), its caption and
        # figures too: the click lands on whichever label is under the mouse.
        # The breadth and flow cells, and the strips' gaps, open the Universe.
        self._chart_widgets: dict = {}
        for strip in self._market_strips:
            for key, cell in strip.cell_widgets.items():
                if key not in labels:
                    continue
                cell.setToolTip(tr(f"{labels[key]} 이평 차트 보기", f"Open the {labels[key]} MA chart"))
                for w in (cell, *cell.findChildren(QLabel)):
                    w.installEventFilter(self)
                    self._chart_widgets[w] = key
        self._market_cells = {k: v for s in self._market_strips for k, v in s.cells.items()}
        # The curve cell opens the yield-curve window (8.172), its caption and figure too.
        curve_cell = self._us.cell_widgets["curve"]
        self._curve_widgets = {curve_cell, *curve_cell.findChildren(QLabel)}
        for w in self._curve_widgets:
            w.installEventFilter(self)

        # The asset KPIs, Total Asset's strip until 8.77: the wealth and each
        # account, then the rates -- two strips at their own width.
        head = QHBoxLayout()
        head.addWidget(_section(tr("내 자산", "My Assets")))
        self._asset_status = _status_label()
        head.addWidget(self._asset_status, 1)
        root.addLayout(head)
        self._kpi = self._asset_strip(WEALTH_GROUPS)
        self._perf = self._asset_strip(PERF_GROUPS)
        self.kpi_cells = {**self._kpi.cells, **self._perf.cells}
        # The whole 원금 / 출금 cell opens the ledger, its caption too (code
        # review/gemini.md 2026-12-05 P1): the click lands on whichever label
        # is under the mouse, so every widget of the cell is watched.
        self._ledger_widgets = set()
        for key in LEDGER_KEYS:
            cell = self._kpi.cell_widgets[key]
            cell.setToolTip(LEDGER_TIP)
            for w in (cell, *cell.findChildren(QLabel)):
                w.installEventFilter(self)
                self._ledger_widgets.add(w)
        for strip in (self._kpi, self._perf):
            root.addWidget(strip, 0, Qt.AlignmentFlag.AlignLeft)
        # One cell width per section, the market cells and the asset cells
        # (8.110), and the market strips as wide as the wealth strip (8.100,
        # 8.108): the narrower side's cells widen to make up the difference.
        # Until 8.110 the strips were stretched to one width, which spread the
        # cells of the strip with fewer of them apart.
        market_w = _equal_cells(*self._market_strips)
        asset_w = _equal_cells(self._kpi, self._perf)

        def columns(strip: KpiStrip) -> int:
            return len(strip.cell_widgets) + len(strip.blanks)
        widest = max(self._market_strips, key=columns)
        gap = self._kpi.sizeHint().width() - widest.sizeHint().width()
        if gap > 0:
            n = columns(widest)
            _equal_cells(*self._market_strips, width=market_w + -(-gap // n))
        elif gap < 0:
            n = len(self._kpi.cell_widgets)
            _equal_cells(self._kpi, self._perf, width=asset_w + -(gap // n))
        width = max(s.sizeHint().width() for s in (*self._market_strips, self._kpi))
        for strip in (*self._market_strips, self._kpi):
            strip.setMinimumWidth(width)

        charts = QHBoxLayout()
        charts.setSpacing(TAB_SPACING)
        self._comp_chart = CompositionChart()
        self._mwr_cache = None            # (daily rows, weekly dates, mwr_series) of the last result
        self._perf_chart = PerfChart()
        self._asset_chart = AssetChart()          # Total Asset's 그래프 window until 8.88
        # Both weekly charts show the same months while scrolling (8.89).
        self._asset_chart.view_changed.connect(self._perf_chart.scroll_to)
        self._perf_chart.view_changed.connect(self._asset_chart.scroll_to)
        for title, chart, stretch in ((tr("운용자산 구성", "Invested Money"), self._comp_chart, 2),
                                      (tr("자산 추이", "Wealth"), self._asset_chart, 3),
                                      (tr("누적 수익률", "Cumulative return"),
                                       self._perf_chart, 3)):
            box = QFrame()
            box.setObjectName("DashboardCard")
            lay = QVBoxLayout(box)
            lay.setContentsMargins(12, 8, 12, 8)
            lay.addWidget(_muted(title))
            lay.addWidget(chart, 1)
            charts.addWidget(box, stretch)
        root.addLayout(charts, 1)


    def _asset_strip(self, groups) -> KpiStrip:
        strip = KpiStrip()
        for i, group in enumerate(groups):
            if i:
                strip.add_divider()
            for key, label, sample in group:
                strip.add(key, label, sample=sample)
        for _v, sub in strip.cells.values():
            sub.hide()
        strip.setCursor(Qt.CursorShape.PointingHandCursor)
        strip.installEventFilter(self)
        return strip

    def _set_kpi(self, key: str, text: str, color: str | None = None, tooltip: str | None = None) -> None:
        strip = self._kpi if key in self._kpi.cells else self._perf
        strip.set_value(key, text, color, tooltip)

    def market_cell(self, i: int) -> tuple:
        """The (level, change) labels of the i-th MARKET_INDICES entry."""
        return self._market_cells[self._market_keys[i]]

    def _strip_of(self, key: str) -> KpiStrip:
        return next(s for s in self._market_strips if key in s.cells)

    def showEvent(self, event):  # noqa: N802 -- Qt override
        super().showEvent(event)
        if self._charts_stale:
            self._show_charts()
        if self._result is None:
            self.assets_needed.emit()

    def eventFilter(self, obj, event):  # noqa: N802 -- Qt override
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if obj in self._ledger_widgets:
                self.ledger_requested.emit()
                return True
            if obj in self._curve_widgets:
                self.open_yield_curve()
                return True
            if obj in self._chart_widgets:
                self.ma_chart_requested.emit(self._chart_widgets[obj])
                return True
            if obj is self._kpi or obj is self._perf:
                self.open_tab_requested.emit("assets")
                return True
            if obj in self._market_strips:
                self.open_tab_requested.emit("universe")
                return True
        return super().eventFilter(obj, event)

    def show_status_message(self, text: str) -> None:
        """A result message from MainWindow, in the market title row for
        FOOTER_MESSAGE_MS like the other tabs' footer messages (8.47, 8.79)."""
        self._message.setText(text)
        self._message.setToolTip(text)
        self._message_timer.start(FOOTER_MESSAGE_MS)

    def _clear_message(self) -> None:
        self._message.clear()
        self._message.setToolTip("")

    # ---inputs (MainWindow wires them) ---
    def set_index_rows(self, rows: list) -> None:
        """Trading Universe accepted a full or light update (or loaded its cache)."""
        self._rows = [dict(r) for r in rows or []]
        self._market_error = ""
        self._render_market()

    def set_market_failed(self, reason: str) -> None:
        self._market_error = reason or tr("갱신 실패", "update failed")
        self._render_market()

    def set_asset_result(self, result: dict) -> None:
        """Total Asset computed a result (an unchanged auto update too: the
        time it arrived still moves on)."""
        self._result = result
        self._asset_error = ""
        self._render_assets()

    def set_asset_failed(self, error: str) -> None:
        self._asset_error = error or tr("계산 실패", "failed")
        self._render_assets()

    # ---rendering ---
    def _render_market(self) -> None:
        rows = self._rows or []
        for card in market_cards(rows):
            key = card["ticker"]
            strip = self._strip_of(key)
            _value, sub = strip.cells[key]
            change = card["change"]
            strip.set_value(key, format_price(card))
            sub.setText(format_change(card))
            color = _color(round(change, change_digits(card))) if change is not None else None
            sub.setStyleSheet(f"color:{color};" if color else "")
            change_tip = {"bp": tr("1거래일 변화 (bp)", "One-session change (bp)"),
                          "abs": tr("1거래일 변화 (포인트 · 달러)", "One-session change (points / dollars)")}.get(
                card["mode"], tr("1거래일 등락률", "One-session change"))
            # A close-only index (VKOSPI) names its session in the caption and the
            # tooltips, so a past close is not read as a live figure (8.122).
            day = as_of_label(card)
            caption = self._labels[key] + (f" · {day}" if day else "")
            strip.captions[key].setText(caption.upper())
            # A past close comes from KRX (published the next morning) or, until then, KIS (8.141).
            close_tip = tr(f"{card['as_of']} 종가", f"{card['as_of']} close") if day else ""
            strip.cells[key][0].setToolTip(close_tip)
            sub.setToolTip("\n".join(t for t in (change_tip, close_tip) if t))
        self._render_pulse(rows)
        self._render_curve(rows)
        # When they came in is the header's 최근 갱신 (8.100); this row says only what is wrong.
        if self._market_error:
            text = tr("갱신 실패 · 이전 값", "Update failed · last values")
        elif self._rows is None:
            text = tr("시세 대기 중", "Waiting for quotes")
        else:
            text = ""
        self._market_status.setText(text)
        self._market_status.setToolTip("\n".join(t for t in (text, self._market_error) if t))

    def _render_pulse(self, rows: list) -> None:
        """The KOSPI · KOSDAQ breadth and the flows (8.108, 8.114: foreign,
        institutional, futures, program), each number in its own color, the
        details in the tooltip; the US 10Y cell's tooltip gets the HY spread."""
        p = pulse(rows)
        ks, kq = p["KOSPI"], p["KOSDAQ"]

        def colored(text: str, sign: int) -> str:
            color = (PROFIT if sign > 0 else LOSS) if sign else None
            return f'<span style="color:{color}">{text}</span>' if color else text

        def sign(v) -> int:
            return (v > 0) - (v < 0) if isinstance(v, (int, float)) else 0
        sep = f'<span style="color:{TEXT_FAINT}"> · </span>'
        self._market.set_value("breadth", colored(format_breadth(ks), breadth_sign(ks)) + sep
                               + colored(format_breadth(kq), breadth_sign(kq)),
                               tooltip="\n".join(t for t in (
                                   tr("오른 종목 ÷ (상승 + 보합 + 하락), 우선주 포함 (Naver)",
                                      "Rising ÷ (up + flat + down) issues, preferred included (Naver)"),
                                   ks and "KOSPI " + breadth_tip(ks), kq and "KOSDAQ " + breadth_tip(kq)) if t))
        def pair(key: str, a, b, tips) -> None:
            self._market.set_value(key, colored(format_eok(a), sign(a)) + sep + colored(format_eok(b), sign(b)),
                                   tooltip="\n".join(t for t in tips if t))
        # The spot flows by investor (8.108; institutions their own cell since 8.114, the tooltip's
        # second block in 8.110), the KOSPI 200 futures' and the program trading (8.114).
        for key, head in (("foreign", tr("외국인 현물 순매수 (억원, 장중 잠정치; Naver)",
                                         "Foreign net buying (KRW 100M, provisional in the session; Naver)")),
                          ("institutional", tr("기관 현물 순매수 (억원, 장중 잠정치; Naver)",
                                               "Institutional net buying (KRW 100M, provisional in the session; Naver)"))):
            pair(key, (ks or {}).get(key), (kq or {}).get(key),
                 (head, ks and "KOSPI " + foreign_tip(ks, key), kq and "KOSDAQ " + foreign_tip(kq, key)))
        fut = futures(ks)
        pair("futures", (fut or {}).get("foreign"), (fut or {}).get("institutional"),
             (tr("KOSPI 200 선물 최근월물 순매수: 외국인 · 기관 (억원, 장중 잠정치; Naver)",
                 "KOSPI 200 front-month futures net buying: foreign · institutions "
                 "(KRW 100M, provisional in the session; Naver)"),
              futures_tip(fut),
              fut and tr("만기 주에는 롤오버 매매가 섞인다", "Rollover trades are mixed in on expiry weeks")))
        pair("program", (ks or {}).get("program"), (kq or {}).get("program"),
             (tr("프로그램 매매 순매수 합계 (억원, 장중 잠정치; Naver)",
                 "Program trading net buying, total (KRW 100M, provisional in the session; Naver)"),
              ks and "KOSPI " + program_tip(ks), kq and "KOSDAQ " + program_tip(kq)))
        tnx_value, _sub = self._us.cells["^TNX"]
        tnx_value.setToolTip(hy_oas_tip(rows))
        # The index PBRs and the S&P 500 equal-weight gap (8.110).
        for ticker in ("^KS11", "^KQ11"):
            self._market.cells[ticker][0].setToolTip(pbr_tip(rows, ticker))
        self._us.cells["^GSPC"][0].setToolTip(equal_weight_tip(rows))

    def _render_curve(self, rows: list) -> None:
        """The curve cell (8.172): the 10Y-2Y and 10Y-3M spreads in bp, each in
        its sign's color (an inverted curve red), the curve's date and the two
        spreads spelled out in the tooltip; the open curve window gets the curve."""
        data = yield_curve(rows)
        spreads = (data or {}).get("spreads") or {}

        def part(bp) -> str:
            if bp is None:
                return "-"
            bp = round(bp)                    # an int: never "-0" (fable 2026-12-15 dashboard 3)
            color = PROFIT if bp > 0 else LOSS if bp < 0 else None
            text = f"{bp:+d}" if bp else "0"
            return f'<span style="color:{color}">{text}</span>' if color else text
        sep = f'<span style="color:{TEXT_FAINT}"> · </span>'
        value = part(spreads.get("10Y-2Y")) + sep + part(spreads.get("10Y-3M")) if data else "-"
        tips = [tr("미국 국채 장단기 금리차 (bp): 10년 − 2년 · 10년 − 3개월. 음수면 역전",
                   "US Treasury spreads (bp): 10Y − 2Y · 10Y − 3M. Negative: inverted")]
        if data:
            tips.append(tr(f"{data['lines'][0][1]} 기준 (미 재무부)", f"As of {data['lines'][0][1]} (US Treasury)"))
        tips.append(tr("클릭하면 금리 곡선", "Click for the yield curve"))
        self._us.set_value("curve", value, tooltip="\n".join(tips))
        self._us.cell_widgets["curve"].setToolTip(tips[-1])
        if self._curve_dialog is not None and self._curve_dialog.isVisible():
            self._curve_dialog.set_data(data)

    def close_curve_dialog(self) -> None:
        """Close the yield-curve window (before a language switch, 8.176)."""
        if self._curve_dialog is not None:
            self._curve_dialog.close()

    def open_yield_curve(self) -> None:
        """The yield-curve window (8.172): one, raised if open, with the curve now."""
        from ui.dialogs import YieldCurveDialog
        if self._curve_dialog is None:
            self._curve_dialog = YieldCurveDialog(self)
        self._curve_dialog.set_data(yield_curve(self._rows) if self._rows is not None else None)
        self._curve_dialog.show()
        self._curve_dialog.raise_()
        self._curve_dialog.activateWindow()

    def _perf_series(self) -> dict:
        """perf_series for the current result. The weekly MWR is an XIRR per
        week (about 0.1 s for two years); a week whose daily rows are as last
        time keeps its value, so the 60-second refresh, which during the
        session moves only today's row, solves only the last week."""
        daily = self._result.get("daily") or []
        dates = [w["date"] for w in self._result.get("weekly") or []]
        cache = self._mwr_cache
        if cache is None or cache[0] != daily or cache[1] != dates:
            self._mwr_cache = (daily, dates, mwr_series(daily, dates, prev=cache))
        return perf_series(self._result, self._mwr_cache[2])

    def _render_assets(self) -> None:
        fill_asset_kpis(self._set_kpi, self._result, _dt.date.today().isoformat())
        valued = ((self._result or {}).get("summary") or {}).get("date")
        # The time is the header's 최근 갱신 and the valuation date the strips'
        # tooltip (8.100); this row says only what is wrong.
        if self._asset_error:
            text = tr("계산 실패 · 이전 값", "Failed · last values") if self._result is not None else tr("계산 실패", "Failed")
        elif self._result is None:
            text = tr("계산 대기 중", "Waiting for Total Asset")
        elif not valued:
            text = tr("장부 비어 있음", "Empty ledger")
        else:
            text = ""
        self._asset_status.setText(text)
        self._asset_status.setToolTip("\n".join(t for t in (text, self._asset_error) if t))
        tip = tr("Total Asset에서 보기", "Open in Total Asset")
        if valued:
            tip = tr(f"평가 기준일 {valued}", f"Valued {valued}") + "\n" + tip
        for strip in (self._kpi, self._perf):
            strip.setToolTip(tip)
        self._show_charts()

    def _show_charts(self) -> None:
        """The three charts from the result. Charts redraw only when their own
        data changed (a market update never reaches here), and not while the
        window is up with another tab in front: during market hours every
        60-second tick moved the last point and the three full matplotlib
        draws took ~0.5 s of the UI thread for a tab nobody was looking at
        (review fable 2026-12-13 money #6, docs/ui.md 8.160). They catch up
        in showEvent."""
        if self.window().isVisible() and not self.isVisible():
            self._charts_stale = True
            return
        self._charts_stale = False
        self._comp_chart.show_data(composition(self._result) if self._result is not None else None)
        self._asset_chart.show_data(asset_series(self._result, AXIS_START.isoformat())
                                    if self._result is not None else None)
        self._perf_chart.show_data(self._perf_series() if self._result is not None else None)

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        # The failures too (code review/gemini.md 2026-12-05 P1): a language
        # switch must not hide that the last update failed.
        # The weekly MWR cache too: without it the new tab solved every week's
        # XIRR again on the UI thread (~0.1 s for two years; perf review 2026-12-12).
        return {"rows": self._rows, "result": self._result, "market_error": self._market_error,
                "asset_error": self._asset_error, "mwr_cache": self._mwr_cache,
                "curve_open": self._curve_dialog is not None and self._curve_dialog.isVisible()}

    def import_state(self, state: dict) -> None:
        state = state or {}
        if state.get("rows") is not None:
            self._rows = state["rows"]
        self._market_error = state.get("market_error", "")
        if state.get("rows") is not None or self._market_error:
            self._render_market()
        if state.get("result") is not None:
            self._result = state["result"]
        if state.get("mwr_cache") is not None:
            self._mwr_cache = state["mwr_cache"]      # _perf_series still checks it against the result
        self._asset_error = state.get("asset_error", "")
        if state.get("result") is not None or self._asset_error:
            self._render_assets()
        if state.get("curve_open"):
            self.open_yield_curve()                   # open before the switch (8.176)
