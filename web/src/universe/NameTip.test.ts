// The name's box and the 종목 / 코드 column's width (docs/ui.md 8.234).
import { describe, expect, it } from "vitest";
import type { Row } from "../api";
import { identityWidth, othersWidth } from "./identityWidth";
import { nameTip, tipPlace } from "./NameTip";
import type { Strong } from "./strength";
import { columnDefs } from "./UniverseTable";

const row = (over: Partial<Row> = {}): Row => ({ ticker: "161390", name: "한국타이어앤테크놀로지", market: "KOSPI", ...over });
const strong: Strong = { tag: "주간 2/4", market: "S&P 500", hits: [{ week: "12.14~12.18", rank: 5, ret: "+12.3%" }] };

describe("nameTip", () => {
  it("comes up only for a cut name or a row with more to say", () => {
    expect(nameTip(row(), undefined, false)).toBeNull();
    expect(nameTip(row(), undefined, true)).toMatchObject({ name: "한국타이어앤테크놀로지", meta: "161390 · KOSPI", hits: [] });
    expect(nameTip(row({ signal_tip: "점수 81.2" }), undefined, false)?.signal).toBe("점수 81.2");
  });
  it("names the market the weeks are ranked in, and the weekly tag only where a pinned tag took its place", () => {
    expect(nameTip(row(), strong, false)).toMatchObject({ meta: "161390 · S&P 500", weekly: undefined, hits: strong.hits });
    expect(nameTip(row({ signal_tag: "C1 상위 1", signal_tip: "점수 81.2" }), strong, false)?.weekly).toBe("주간 2/4");
  });
  it("opens under the row, above it at the window's end", () => {
    expect(tipPlace({ left: 20, top: 100, bottom: 124 }, 800)).toEqual({ left: 20, top: 128 });
    expect(tipPlace({ left: 20, top: 500, bottom: 524 }, 800)).toEqual({ left: 20, top: 528 });
    expect(tipPlace({ left: 20, top: 700, bottom: 724 }, 800)).toEqual({ left: 20, bottom: 104 });
  });
});

describe("identityWidth", () => {
  it("takes the room the other columns leave, 230 to 320 px", () => {
    const others = othersWidth(columnDefs(14));
    expect(others).toBeGreaterThan(1000);
    expect(identityWidth(others + 100, others)).toBe(230);
    expect(identityWidth(others + 275, others)).toBe(275);
    expect(identityWidth(others + 900, others)).toBe(320);
  });
});
