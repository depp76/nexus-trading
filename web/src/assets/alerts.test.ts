// docs/ui.md 8.188: Total Asset's alert line.
import { describe, expect, it } from "vitest";
import { alertParts } from "./alerts";

describe("Total Asset alert line", () => {
  it("is empty when nothing needs a look", () => {
    expect(alertParts(0, 0)).toEqual([]);
  });
  it("names closed weeks first, then the ledger gaps, each with its action", () => {
    expect(alertParts(2, 1).map((p) => `${p.text} [${p.action}]`)).toEqual(["마감한 주 2건 값이 바뀜 [검토]", "입출금 1건 미기록 [기록]"]);
    expect(alertParts(0, 3).map((p) => p.key)).toEqual(["cash"]);
    expect(alertParts(1, 0).map((p) => p.key)).toEqual(["reclose"]);
  });
});
