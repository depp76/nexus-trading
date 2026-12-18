// docs/ui.md 8.189: the menu buttons' keyboard and items.
import { describe, expect, it } from "vitest";
import { flatItems, menuLabel, nextIndex, startIndex, type MenuGroup } from "./menu";

const groups: MenuGroup[] = [
  { label: "정렬", items: [{ key: "buy", label: "매수순", checked: false }, { key: "month", label: "매수월별", checked: true }] },
  { label: "매도 후 현재가", items: [{ key: "30", label: "30일간", checked: true }, { key: "all", label: "계속 표시", checked: false }] },
];

describe("menu buttons", () => {
  it("starts on the first checked item across groups", () => {
    expect(startIndex(groups)).toBe(1);
    expect(startIndex([{ items: [{ key: "a", label: "a", checked: false }] }])).toBe(0);
    expect(flatItems(groups).map((i) => i.key)).toEqual(["buy", "month", "30", "all"]);
  });
  it("moves with the arrows, wrapping, and Home / End", () => {
    expect(nextIndex(3, 4, "ArrowDown")).toBe(0);
    expect(nextIndex(0, 4, "ArrowUp")).toBe(3);
    expect(nextIndex(1, 4, "ArrowDown")).toBe(2);
    expect(nextIndex(2, 4, "Home")).toBe(0);
    expect(nextIndex(0, 4, "End")).toBe(3);
    expect(nextIndex(2, 4, "x")).toBe(2);
    expect(nextIndex(0, 0, "ArrowDown")).toBe(0);
  });
  it("labels the button with the choice and the mark", () => {
    expect(menuLabel("종목: 전체")).toBe("종목: 전체 ▾");
  });
});
