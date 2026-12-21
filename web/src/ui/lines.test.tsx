// docs/ui.md 8.200: the shared filter line and alert line.
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import AlertLine from "./AlertLine";
import FilterBar from "./FilterBar";

const noop = () => undefined;

describe("FilterBar", () => {
  it("keeps its empty line without a filter, so the table does not move", () => {
    expect(renderToStaticMarkup(<FilterBar items={[]} />)).toBe('<div class="filter-line" role="status"></div>');
  });
  it("draws each filter with its undo link, in order", () => {
    const html = renderToStaticMarkup(<FilterBar items={[
      { key: "pin", text: "A3 전략 신호 순서로 고정 중", action: "고정 해제", onAction: noop },
      { key: "stock", text: "종목: 삼성전자", action: "전체 보기", onAction: noop },
    ]} />);
    expect(html).toContain("A3 전략 신호 순서로 고정 중");
    expect(html).toContain("종목: 삼성전자");
    expect(html.indexOf("고정 해제")).toBeLessThan(html.indexOf("전체 보기"));
  });
});

describe("AlertLine", () => {
  it("draws nothing when nothing needs a look", () => {
    expect(renderToStaticMarkup(<AlertLine items={[{ key: "a", text: "" }]} />)).toBe("");
  });
  it("marks the line and gives each part its action", () => {
    const html = renderToStaticMarkup(<AlertLine items={[
      { key: "kis", text: "KIS 체결 조회 실패: 시간 초과", action: "다시 조회", onAction: noop },
      { key: "retry", text: "KOSDAQ 불러오기 실패 · 30초 뒤 다시 시도" },
    ]} />);
    expect(html.startsWith("<div")).toBe(true);
    expect(html).toContain(">!<");
    expect(html).toContain("[다시 조회]");
    expect(html.match(/<button/g)?.length).toBe(1);       // the part without an action has no link
  });
  it("is a span inside another line when inline", () => {
    expect(renderToStaticMarkup(<AlertLine inline items={[{ key: "e", text: "x" }]} />).startsWith("<span")).toBe(true);
  });
});
