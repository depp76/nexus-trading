// One ECharts canvas that follows its option and its box's size.
import { useEffect, useRef } from "react";
import * as echarts from "echarts";

export default function EChart({ option, className = "", style }: {
  option: echarts.EChartsCoreOption; className?: string; style?: React.CSSProperties;
}) {
  const box = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  useEffect(() => {
    if (!box.current) return;
    inst.current ??= echarts.init(box.current, undefined, { renderer: "canvas" });
    inst.current.setOption(option, { notMerge: true });
  }, [option]);
  useEffect(() => {
    if (!box.current) return;
    const observer = new ResizeObserver(() => inst.current?.resize());
    observer.observe(box.current);
    return () => { observer.disconnect(); inst.current?.dispose(); inst.current = null; };
  }, []);
  return <div ref={box} className={`echart ${className}`} style={style} />;
}
