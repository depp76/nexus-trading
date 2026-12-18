import { describe, expect, it } from "vitest";
import { readZoom, withZoom, zoomKey } from "./zoom";

const option = (dates: string[]) => ({
  xAxis: { type: "category", data: dates },
  dataZoom: [{ type: "inside", startValue: 1, endValue: dates.length - 1 }],
  series: [{ type: "line", data: dates.map(() => 1) }],
});

describe("zoom", () => {
  it("reads the windows a chart is at", () => {
    expect(readZoom({ dataZoom: [{ start: 20, end: 80, startValue: 3 }] })).toEqual([{ start: 20, end: 80 }]);
    expect(readZoom({})).toBeNull();
    expect(readZoom(null)).toBeNull();
  });

  it("puts a window into a new option in place of its own", () => {
    const next = withZoom(option(["a", "b", "c"]), [{ start: 10, end: 60 }]);
    expect(next.dataZoom).toEqual([{ type: "inside", start: 10, end: 60 }]);
    expect(next.series).toHaveLength(1);
    // A different number of windows, or none read: the option as it is.
    const two = withZoom(option(["a"]), [{ start: 1, end: 2 }, { start: 3, end: 4 }]);
    expect(two.dataZoom).toEqual([{ type: "inside", startValue: 1, endValue: 0 }]);
    expect(withZoom(option(["a"]), null)).toEqual(option(["a"]));
  });

  it("keys on the x axis: the same dates keep the zoom, new ones do not", () => {
    expect(zoomKey(option(["a", "b", "c"]))).toBe(zoomKey(option(["a", "b", "c"])));
    expect(zoomKey(option(["a", "b", "c"]))).not.toBe(zoomKey(option(["a", "b", "c", "d"])));
    expect(zoomKey({ xAxis: { data: ["a"] } })).toBe("");
    expect(zoomKey({ xAxis: [{ data: ["a", "b"] }, { data: ["a", "b"] }], dataZoom: {} })).toBe("2:a:b|2:a:b");
  });
});
