// The Universe footer's heatmap legend (ported from the desktop's ui/heat_legend.py HeatLegend, docs/ui.md 1.2 / 8.7):
// a LOSS -> 0 -> PROFIT bar drawn with heatmapBg itself, and where each column group reaches full
// color (the scales of UniverseTable's columns: 등락 5, 1주-6개월 10, MA Div 20).
import { heatmapBg } from "../theme";

const STOPS = 24;

export default function HeatLegend() {
  const colors = Array.from({ length: STOPS + 1 }, (_, i) => heatmapBg((i / STOPS) * 2 - 1, 1) ?? "transparent");
  return (
    <span className="heat-legend" title="셀 색은 변동이 클수록 짙어지고 아래 값에서 가장 짙습니다. 파랑 = 상승, 빨강 = 하락. 금리는 ±25bp 기준.">
      <span>−</span>
      <span className="heat-bar" style={{ background: `linear-gradient(to right, ${colors.join(", ")})` }} />
      <span>+</span>
      <span>최대 색  등락 ±5%  ·  1주–6개월 ±10%  ·  MA Div 100 ±20</span>
    </span>
  );
}
