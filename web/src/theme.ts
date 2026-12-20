// The "Soft Slate" tokens (docs/ui.md 8.16), copied value for value from the desktop app's
// ui/theme.py and ui/colors.py (deleted 2026-12-18) so the web screens kept its look; this file is
// now where they are defined.
// PROFIT (blue) = up, LOSS (red) = down (user direction 2026-09-22).

export const BG = "#303844";
export const SURFACE = "#3a4452";
export const ZEBRA = "#3e4857";
// Table headers (docs/ui.md 8.208, 2026-12-20): darker than the rows, so the header reads as the table's frame
// and the rows as its content (the desktop's #424e5e was lighter than the rows, 1.17:1, and read as a first row).
// styles.css --hdr is the same.
export const HDR_BG = "#2b333e";
// The column-group band above a header row (styles.css --band): darker again than HDR_BG.
export const BAND_BG = "#262d37";
export const BAND_TEXT = "#c6ceda";
// The one strong rule: under the header (2 px) and between column groups (1 px). styles.css --line-rule.
export const LINE_RULE = "#66768a";
// The Universe table's groups by nature (8.208): a 2 px line over the group's band.
export const NATURE_FUND = "#6fd3c4";     // size and valuation, from the statements
export const NATURE_TECH = "#c4b8f1";     // indicators computed from the price history (ACCENT)
export const NATURE_QUOTE = "#e3c86a";    // the live quote and period returns
// An index row (KOSPI, KOSDAQ ...) in the Universe table: set apart from the stocks.
export const INDEX_ROW_BG = "#343d4a";
export const TEXT = "#f0f2f6";
export const TEXT_SUB = "#dce1e9";
export const TEXT_MUTED = "#c6ceda";
// Table header labels: one step behind the cells on the darker header (7.15:1 on HDR_BG; it was #dce1e9 on
// #424e5e, 6.44:1, after a user report on 2026-12-17 that the desktop's color read faint). styles.css --header-text.
export const HEADER_TEXT = "#b8c3d1";
// Table header labels one px under the cells (12 px = the desktop's 9 pt), weight 500 (Malgun Gothic Regular on
// Windows, Pretendard Medium elsewhere): Pretendard SemiBold at the
// cells' size read larger than the content (user report 2026-12-18), and 11 px SemiBold smudged in Korean
// (code review/gemini.md 2026-12-18; 11/600, 11/500, 12/500, 12/600 compared on the Universe table).
// styles.css --header-font-size / --header-font-weight are the same.
export const HEADER_FONT_PX = 11;
export const HEADER_FONT_WEIGHT = 500;
export const TEXT_FAINT = "#afb9c6";
export const TEXT_EMPTY = "#8592a3";
export const LINE = "#526071";
export const LINE_GRID = "#47535f";
export const LINE_GROUP = "#5d6b7d";
export const ACCENT = "#c4b8f1";
export const ACCENT_BG = "#514b69";
export const ACCENT_TEXT = "#d6cdf8";   // accent-colored text on the dark surfaces (theme.py ACCENT_TEXT)

export const PROFIT = "#a5c9ff";
export const LOSS = "#ffb1a8";
export const FLAT = "#aeb8c6";
export const OK = "#8fd6b0";
export const WARN = "#f2b866";
export const DANGER = "#ff9e94";   // colors.py DANGER: the refresh dot on a failure

export const MA_RAMP: Record<string, string> = { SMA20: "#d1c5ff", SMA60: "#bcabff", SMA200: "#977cff" };
export const MA_DIV60 = "#a993ff";          // the MA chart's Div(60) line (Div(20) is MA_RAMP.SMA20)
// colors.py: the badges (KpiCard / TargetCheckCard) and the Strategy chart's fixed lines.
export const OK_BG = "#2f5446";
export const OK_TEXT = "#bdefd3";
export const WARN_BG = "#5a4a2e";
export const WARN_TEXT = "#ffdda6";
export const FAIL_BG = "#5e3b42";
export const FAIL_TEXT = "#ffc7c0";
export const NA_BG = "#4a5666";
export const NA_TEXT = "#dce1e9";
export const SERIES_BENCH = "#afb9c6";      // BM1, dashed
export const SERIES_TARGET = WARN;          // the -15% drawdown target line, dashed
export const DRAWDOWN_ALPHA = 0.25;         // LOSS fill under the focused run's drawdown
export const SERIES_PALETTE = ["#c4b8f1", "#6fd3c4", "#f5a863", "#a6d96a", "#f08cc8", "#e3c86a", "#9fb8d0", "#d2a894"];

// The page's font list (styles.css :root, 2026-12-18): "Nexus UI" is Windows' Malgun Gothic (local faces,
// Regular / Bold), Pretendard -- served from public/fonts -- where that is not installed (macOS). The grid
// and the charts take it from here.
export const FONT_FAMILY =
  '"Nexus UI", "Malgun Gothic", "Segoe UI", "Pretendard", "Apple SD Gothic Neo", "Noto Sans KR", sans-serif';

export function fgFor(value: number): string {
  return value > 0 ? PROFIT : value < 0 ? LOSS : FLAT;
}

function hexToRgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** A token at an opacity: "rgba(r, g, b, alpha)". */
export function withAlpha(hex: string, alpha: number): string {
  const [r, g, b] = hexToRgb(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

export const ROW_HOVER = withAlpha(ACCENT, 0.08);         // the Universe table's hovered row
export const AXIS_SHADOW = withAlpha(TEXT_MUTED, 0.18);   // the 기업 정보 charts' hovered period
export const HATCH_FILL = withAlpha(SURFACE, 0.75);       // the 기업 정보 bars' hatching (a partial period)

/** colors.heatmap_bg: alpha = 0.04 + min(|v| / scale, 1) * 0.20, PROFIT above 0, LOSS below. */
export function heatmapBg(value: number, scale: number): string | undefined {
  if (value === 0 || !Number.isFinite(value)) return undefined;
  const [r, g, b] = hexToRgb(value > 0 ? PROFIT : LOSS);
  const alpha = 0.04 + Math.min(Math.abs(value) / scale, 1) * 0.2;
  return `rgba(${r}, ${g}, ${b}, ${alpha.toFixed(3)})`;
}
