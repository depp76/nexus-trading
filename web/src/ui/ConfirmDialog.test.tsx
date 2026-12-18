// docs/ui.md 8.197: the shared confirmation window.
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import ConfirmDialog from "./ConfirmDialog";
import { confirmButtonClass, confirmKey } from "./confirm";

const noop = () => undefined;

describe("ConfirmDialog", () => {
  it("names the action in the title and the button, 취소 first", () => {
    const html = renderToStaticMarkup(
      <ConfirmDialog title="기록 삭제" action="삭제" danger onConfirm={noop} onCancel={noop}>2건을 삭제합니다</ConfirmDialog>);
    expect(html).toContain('aria-label="기록 삭제"');
    expect(html).toContain("2건을 삭제합니다");
    expect(html.indexOf(">취소<")).toBeLessThan(html.indexOf(">삭제<"));
    expect(html).toContain('class="warn"');
    expect(html).not.toContain('class="primary"');
  });
  it("uses the primary fill for an ordinary action", () => {
    const html = renderToStaticMarkup(<ConfirmDialog title="거래 저장 확인" action="저장" onConfirm={noop} onCancel={noop}>x</ConfirmDialog>);
    expect(html).toContain('class="primary"');
    expect(confirmButtonClass(true)).toBe("warn");
  });
  it("cancels on Esc and does nothing on Enter away from a button", () => {
    expect(confirmKey("Escape", false)).toBe("cancel");
    expect(confirmKey("Enter", false)).toBe("swallow");
    expect(confirmKey("Enter", true)).toBe("pass");
    expect(confirmKey("a", false)).toBe("pass");
  });
});
