// Keeping the user's zoom across a redraw. The pages rebuild a chart's option whenever its data
// arrives again (the Dashboard every minute) or a line is switched on or off (the MA chart), and
// ECharts' setOption(notMerge) puts dataZoom back to the option's own window. When the x axis is
// the same as before, the window the user left is carried into the new option. Pure, tested in
// zoom.test.ts.

/** A dataZoom window in percent of the axis. */
export interface ZoomWindow { start: number; end: number }

type Obj = Record<string, unknown>;
const list = (v: unknown): Obj[] => (Array.isArray(v) ? v : v && typeof v === "object" ? [v] : []) as Obj[];

/** The windows of a chart's current option (echarts getOption()); null without a dataZoom. */
export function readZoom(current: unknown): ZoomWindow[] | null {
  const zooms = list((current as Obj | null)?.dataZoom);
  if (!zooms.length) return null;
  return zooms.map((z) => ({
    start: typeof z.start === "number" ? z.start : 0,
    end: typeof z.end === "number" ? z.end : 100,
  }));
}

/** `option` with its dataZoom windows set to `zoom` (in order; its own startValue / endValue
 *  dropped). Unchanged when the counts differ. */
export function withZoom<T>(option: T, zoom: ZoomWindow[] | null): T {
  const zooms = list((option as Obj).dataZoom);
  if (!zoom || !zooms.length || zooms.length !== zoom.length) return option;
  const dataZoom = zooms.map((z, i) => {
    const { startValue: _s, endValue: _e, ...rest } = z;
    return { ...rest, start: zoom[i].start, end: zoom[i].end };
  });
  return { ...(option as Obj), dataZoom } as T;
}

/** What a zoom is kept across: the x axes' categories (count, first, last). "" when the option
 *  has no dataZoom (nothing to keep). */
export function zoomKey(option: unknown): string {
  const o = option as Obj;
  if (!list(o.dataZoom).length) return "";
  return list(o.xAxis).map((x) => {
    const data = Array.isArray(x.data) ? x.data : [];
    return `${data.length}:${String(data[0] ?? "")}:${String(data[data.length - 1] ?? "")}`;
  }).join("|");
}
