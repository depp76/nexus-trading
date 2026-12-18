// The desktop's KpiStrip (ported from its ui/common.py): a framed row of figures in groups divided by a
// line, each cell a small upper-case caption over its value, with an optional second figure
// right of the value (the market cells' change).
import type { ReactNode } from "react";

export interface KpiCell {
  key: string;
  caption: string;
  value: ReactNode;
  color?: string;
  sub?: ReactNode;
  subColor?: string;
  title?: string;
  valueTitle?: string;
  subTitle?: string;
  blank?: boolean;
  onClick?: () => void;
}

export default function KpiStrip({ groups, cellWidth, title, onClick, className = "" }: {
  groups: KpiCell[][]; cellWidth?: number; title?: string; onClick?: () => void; className?: string;
}) {
  return (
    <div className={`kpi-strip ${onClick ? "clickable" : ""} ${className}`} title={title} onClick={onClick}>
      {groups.map((group, g) => (
        <div className="kpi-group" key={g}>
          {group.map((cell, i) => cell.blank ? (
            <div className="kpi-cell" key={`blank${i}`} style={{ width: cellWidth }} />
          ) : (
            <div className={`kpi-cell ${cell.onClick ? "clickable" : ""}`} key={cell.key} style={{ width: cellWidth }}
                 title={cell.title}
                 // A cell that acts is a button (docs/ui.md 8.190): focus and Enter / Space too.
                 role={cell.onClick ? "button" : undefined} tabIndex={cell.onClick ? 0 : undefined}
                 onKeyDown={cell.onClick && ((e) => {
                   if (e.key === "Enter" || e.key === " ") { e.preventDefault(); cell.onClick!(); }
                 })}
                 onClick={cell.onClick && ((e) => { e.stopPropagation(); cell.onClick!(); })}>
              <div className="kpi-caption">{cell.caption}</div>
              <div className="kpi-line">
                <span className="kpi-value" style={{ color: cell.color }} title={cell.valueTitle}>{cell.value}</span>
                {cell.sub !== undefined && (
                  <span className="kpi-sub" style={{ color: cell.subColor }} title={cell.subTitle}>{cell.sub}</span>
                )}
              </div>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
