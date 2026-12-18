// docs/ui.md 8.186: the removal window's wording.
import { describe, expect, it } from "vitest";
import { objectParticle, removeConfirmText, removedText, stockLabel } from "./removal";

describe("목록에서 제거 wording", () => {
  it("names the stock with its code and keeps the trade records", () => {
    expect(removeConfirmText({ ticker: "005930", name: "삼성전자" }))
      .toBe("삼성전자(005930)를 목록에서 제거합니다. 거래 기록은 지워지지 않습니다.");
    expect(removedText({ ticker: "000660", name: "SK하이닉스" })).toBe("SK하이닉스(000660)를 목록에서 제거했습니다.");
    expect(removedText({ ticker: "035420", name: "NAVER" })).toBe("NAVER(035420)을(를) 목록에서 제거했습니다.");
  });
  it("falls back to the code", () => {
    expect(stockLabel({ ticker: "AAPL" })).toBe("AAPL");
    expect(removedText({ ticker: "AAPL", name: "AAPL" })).toBe("AAPL을(를) 목록에서 제거했습니다.");
  });
  it("picks the particle by the final consonant", () => {
    expect(objectParticle("현대차")).toBe("를");
    expect(objectParticle("한진칼")).toBe("을");
    expect(objectParticle("Apple")).toBe("을(를)");
  });
});
