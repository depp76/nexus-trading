import { describe, expect, it } from "vitest";
import type { Row } from "../api";
import { droppedText, kindText, missingText, newsBasis, outletsText, searchUrl, weekText, type NewsGroup, type StockNews } from "./news";
import { hasStockPages } from "./pages";

const group = (over: Partial<NewsGroup> = {}): NewsGroup => ({
  disclosure: false, folded: "", outlets: 1, count: 1, titles: [{ id: "1", at: "2026-12-22 09:10", outlet: "가나일보", title: "안랩, 계약" }], ...over,
});
const news: StockNews = {
  status: "ok", total: 11656, since: "2026-09-23", until: "2026-12-22 10:45", missing: [], dropped: [["시세 문구", 1200], ["회사명 없음", 3]],
  weeks: [{ start: "2026-12-21", end: "2026-12-27", more: 12, folded: 3, groups: [group(), group()] }, { start: "2026-12-14", end: "2026-12-20", more: 0, folded: 0, groups: [group()] }],
};

describe("the 뉴스 tab's wording", () => {
  it("says what is shown, of how many, and the time collected", () => {
    expect(newsBasis(news)).toBe("제목 11,656건 중 3묶음 · 09-23 ~ 12-22 10:45 수집");
    expect(droppedText(news)).toBe("제외한 제목\n시세 문구 1,200건\n회사명 없음 3건");
    expect(droppedText({ ...news, dropped: [] })).toBe("");
    expect(droppedText({ ...news, dropped: [["시황", 2]], folded: [["홍보", 4]] })).toBe("제외한 제목\n시황 2건\n\n접은 묶음 (전체에서 보임)\n홍보 4묶음");
  });

  it("says a part still to be collected", () => {
    expect(missingText(news)).toBe("");
    expect(missingText({ ...news, missing: [["2026-09-23", "2026-10-02"]] })).toBe("일부 기간 수집 중: 09-23 ~ 10-02");
  });

  it("names the week, the groups past its limit and the outlets", () => {
    expect(weekText(news.weeks![0])).toBe("12-21 ~ 12-27 · 외 12묶음 · 접음 3묶음");
    expect(weekText(news.weeks![1])).toBe("12-14 ~ 12-20");
    expect([group(), group({ disclosure: true }), group({ folded: "홍보" })].map(kindText)).toEqual(["기사", "공시", "홍보"]);
    expect(outletsText(group())).toBe("가나일보");
    expect(outletsText(group({ outlets: 7, count: 9 }))).toBe("언론사 7곳");
  });

  it("puts a title into the search address as text only", () => {
    expect(searchUrl("A&B <계약> 5%")).toBe("https://search.naver.com/search.naver?where=news&query=A%26B%20%3C%EA%B3%84%EC%95%BD%3E%205%25");
  });

  it("is a KOSPI / KOSDAQ stock's page", () => {
    expect(hasStockPages({ ticker: "053800", market: "KOSDAQ" } as Row)).toBe(true);
    expect(hasStockPages({ ticker: "KS11", market: "KOSPI", is_index: true } as Row)).toBe(false);
    expect(hasStockPages({ ticker: "AAPL", market: "NASDAQ 100" } as Row)).toBe(false);
  });
});
