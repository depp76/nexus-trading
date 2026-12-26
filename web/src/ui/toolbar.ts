// The one toolbar button width shared by Trading Universe, Trading History, Total Asset and
// Strategy (ported from the desktop's ui/common.py register_toolbar_labels / toolbar_button_width, docs/ui.md 8.17):
// the widest label any of their toolbar buttons can show, at least TOOLBAR_MIN_W, so no
// label change resizes a button and every toolbar button has the same size. Set once at
// the start (and again when the web font has loaded) as the CSS variable --toolbar-btn-w,
// which `.toolbar-btn` takes.
import { FONT_FAMILY } from "../theme";

export const TOOLBAR_MIN_W = 80;            // TOOLBAR_MIN_BTN_W
const PADDING = 12 * 2 + 1 * 2;             // QPushButton padding 5px 12px + the 1 px border

/** Every label a toolbar button can show; a new toolbar button adds its labels here. */
export const TOOLBAR_LABELS = [
  // Trading Universe
  "KOSPI", "KOSDAQ", "미국 ▾", "미국: 전체 ▾", "미국: S&P 500 ▾", "미국: NASDAQ 100 ▾", "종목: 전체 ▾", "종목: 보유 ▾", "종목: 관심 ▾", "종목: 강세 ▾", "종목 추가",
  "전략 신호", "전략 신호 (99)", "주간 등락", "ATR 14일 ▾", "ATR 20일 ▾",
  // Trading History
  "보기 ▾", "KIS 체결 조회", "조회 중…", "거래 추가",
  // Total Asset
  "KIS 잔고 대조", "구성 통화(KRW)", "구성 통화(USD)", "입출금 장부",
  // Strategy
  "NASDAQ", "NYSE", "매매전략", "중지", "백테스트", "결과 지우기", "리포트 내려받기",
];

/** The shared width for `measure`(label) = the label's text width in px. */
export function toolbarWidth(measure: (text: string) => number, labels: readonly string[] = TOOLBAR_LABELS): number {
  return Math.max(TOOLBAR_MIN_W, ...labels.map((l) => Math.ceil(measure(l)) + PADDING));
}

/** Measure the labels in the buttons' font and set --toolbar-btn-w. */
export function applyToolbarWidth(): void {
  const ctx = document.createElement("canvas").getContext("2d");
  if (!ctx) return;
  // The buttons' font: the body's 9 pt in the app's family; semibold for a checked / primary button.
  const widest = Math.max(...[400, 600].map((weight) => {
    ctx.font = `${weight} 9pt ${FONT_FAMILY}`;
    return toolbarWidth((t) => ctx.measureText(t).width);
  }));
  document.documentElement.style.setProperty("--toolbar-btn-w", `${widest}px`);
}
