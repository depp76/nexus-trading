// One ECharts canvas that follows its option and its box's size. `onAxis` hears the
// axis pointer's data index (null when the mouse leaves): the 기업 정보 tab marks the
// same period in its table.
import { useEffect, useRef } from "react";
import * as echarts from "echarts";

export default function EChart({ option, className = "", style, onAxis }: {
  option: echarts.EChartsCoreOption; className?: string; style?: React.CSSProperties;
  onAxis?: (index: number | null) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  const axisRef = useRef(onAxis);
  axisRef.current = onAxis;
  useEffect(() => {
    if (!box.current) return;
    inst.current ??= echarts.init(box.current, undefined, { renderer: "canvas" });
    inst.current.setOption(option, { notMerge: true });
  }, [option]);
  useEffect(() => {
    if (!box.current) return;
    const observer = new ResizeObserver(() => inst.current?.resize());
    observer.observe(box.current);
    const chart = inst.current;
    const onPointer = (e: unknown) => {
      const info = (e as { axesInfo?: { value: unknown }[] }).axesInfo ?? [];
      const v = info.length ? Number(info[0].value) : NaN;
      axisRef.current?.(Number.isFinite(v) ? v : null);
    };
    const onOut = () => axisRef.current?.(null);
    chart?.on("updateAxisPointer", onPointer);
    chart?.getZr().on("globalout", onOut);
    return () => {
      chart?.off("updateAxisPointer", onPointer);
      observer.disconnect(); inst.current?.dispose(); inst.current = null;
    };
  }, []);
  return <div ref={box} className={`echart ${className}`} style={style} />;
}
