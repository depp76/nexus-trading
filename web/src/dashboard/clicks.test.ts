// docs/ui.md 8.190: which Dashboard cells act on a click.
import { describe, expect, it } from "vitest";
import { assetCellAction, marketCellAction } from "./clicks";

describe("Dashboard click areas", () => {
  it("acts only on index, curve and ledger cells", () => {
    expect(marketCellAction({ kind: "index", key: "^KS11" })).toBe("chart");
    expect(marketCellAction({ kind: "pair", key: "curve" })).toBe("curve");
    expect(marketCellAction({ kind: "pair", key: "breadth" })).toBeNull();
    expect(marketCellAction({ kind: "blank", key: "" })).toBeNull();
    expect(assetCellAction({ ledger: true })).toBe("ledger");
    expect(assetCellAction({ ledger: false })).toBeNull();
  });
});
