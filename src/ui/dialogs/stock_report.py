"""ui/dialogs/stock_report.py — Gemini per-stock AI report popup (roadmap 2-1,
review.md 2-1)."""
import html
import re

from i18n import tr
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QLabel, QTextEdit
from PyQt6.QtGui import QFont

from ui.common import create_font, FONT_HEADING, FONT_BODY, FONT_CAPTION, make_button, button_row, fit_to_screen
from ui.theme import ACCENT_TEXT, TEXT_MUTED, LINE, ZEBRA


def report_html(text: str) -> str:
    """Gemini's plain text as the dialog's HTML: escaped first, so a reply
    like "PER<10 ... ROE>15%" is shown as written instead of being read as a
    tag, then **bold** -> <b> and line breaks -> <br>."""
    html_text = html.escape(text or "", quote=False)
    html_text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html_text)
    return html_text.replace("\n", "<br>")


def show_stock_report_result(parent, ticker: str, name: str, result_text: str):
    """Display the AI per-stock report in a modal dialog."""
    result_dlg = QDialog(parent)
    result_dlg.setWindowTitle(tr(f"AI 종목 리포트 — {name} ({ticker})", f"AI Stock Report — {name} ({ticker})"))
    fit_to_screen(result_dlg, 560, 420)
    v = QVBoxLayout(result_dlg)
    v.setContentsMargins(16, 14, 16, 14)
    v.setSpacing(10)

    title_lbl = QLabel(f"{name} ({ticker})")
    title_lbl.setFont(create_font(FONT_HEADING, QFont.Weight.Bold))
    title_lbl.setStyleSheet(f"color:{ACCENT_TEXT}; margin-bottom:4px;")
    v.addWidget(title_lbl)

    text_edit = QTextEdit()
    text_edit.setReadOnly(True)
    text_edit.setFont(create_font(FONT_BODY, style_name="Semilight"))
    text_edit.setStyleSheet(
        f"QTextEdit {{ border:1px solid {LINE}; border-radius:6px; padding:8px; background:{ZEBRA}; }}"
    )
    text_edit.setHtml(report_html(result_text))
    v.addWidget(text_edit, 1)

    disclaimer_lbl = QLabel(tr("※ 이 분석은 참고용이며 투자 권유가 아닙니다.", "※ This analysis is for reference only and does not constitute investment advice."))
    disclaimer_lbl.setFont(create_font(FONT_CAPTION, style_name="Semilight"))
    disclaimer_lbl.setStyleSheet(f"color:{TEXT_MUTED};")
    v.addWidget(disclaimer_lbl)

    v.addLayout(button_row(make_button(tr("닫기", "Close"), on_click=result_dlg.accept)))

    result_dlg.exec()
