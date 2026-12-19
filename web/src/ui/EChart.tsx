// One ECharts canvas that follows its option and its box's size. `onAxis` hears the
// axis pointer's data index (null when the mouse leaves): the 기업 정보 tab marks the
// same period in its table. A new option on the same x axis keeps the user's zoom (ui/zoom.ts):
// the Dashboard's charts are rebuilt every minute.
import { useEffect, useRef } from "react";
import * as echarts from "echarts";
import { useFontsVersion, withChartFont } from "./fonts";
import { readZoom, withZoom, zoomKey } from "./zoom";

export default function EChart({ option, className = "", style, onAxis }: {
  option: echarts.EChartsCoreOption; className?: string; style?: React.CSSProperties;
  onAxis?: (index: number | null) => void;
}) {
  const shownKey = useRef("");             // zoomKey of the option on the canvas
  const box = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  const axisRef = useRef(onAxis);
  axisRef.current = onAxis;
  const fonts = useFontsVersion();          // 0: the font not there yet -- no text measured on the canvas
  useEffect(() => {
    if (!box.current || !fonts) return;
    if (!inst.current) {
      // Created at the first draw (after the font wait, ui/fonts.ts), with its pointer handlers.
      const chart = echarts.init(box.current, undefined, { renderer: "canvas" });
      chart.on("updateAxisPointer", (e: unknown) => {
        const info = (e as { axesInfo?: { value: unknown }[] }).axesInfo ?? [];
        const v = info.length ? Number(info[0].value) : NaN;
        axisRef.current?.(Number.isFinite(v) ? v : null);
      });
      chart.getZr().on("globalout", () => axisRef.current?.(null));
      inst.current = chart;
    }
    const key = zoomKey(option);
    let next = withChartFont(option);
    if (key && key === shownKey.current) next = withZoom(next, readZoom(inst.current.getOption()));
    shownKey.current = key;
    inst.current.setOption(next, { notMerge: true });
  }, [option, fonts]);
  useEffect(() => {
    if (!box.current) return;
    const observer = new ResizeObserver(() => inst.current?.resize());
    observer.observe(box.current);
    return () => { observer.disconnect(); inst.current?.dispose(); inst.current = null; shownKey.current = ""; };
  }, []);
  return <div ref={box} className={`echart ${className}`} style={style} />;
}
