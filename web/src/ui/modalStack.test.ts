import { describe, expect, it, vi } from "vitest";
import { createModalStack } from "./modalStack";

describe("createModalStack", () => {
  it("Escape closes the innermost window only", () => {
    const stack = createModalStack();
    const outer = vi.fn(), inner = vi.fn();
    const popOuter = stack.push(outer);
    const popInner = stack.push(inner);
    expect(stack.escape()).toBe(true);
    expect(inner).toHaveBeenCalledTimes(1);
    expect(outer).not.toHaveBeenCalled();
    popInner();
    stack.escape();
    expect(outer).toHaveBeenCalledTimes(1);
    popOuter();
    expect(stack.escape()).toBe(false);
  });

  it("a window taken off out of order leaves the others", () => {
    const stack = createModalStack();
    const a = vi.fn(), b = vi.fn();
    const popA = stack.push(a);
    stack.push(b);
    popA();
    popA();                     // twice: no harm
    expect(stack.size()).toBe(1);
    stack.escape();
    expect(b).toHaveBeenCalledTimes(1);
    expect(a).not.toHaveBeenCalled();
  });
});
