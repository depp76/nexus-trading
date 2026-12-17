import { describe, expect, it } from "vitest";
import { createGate } from "./requests";

describe("createGate", () => {
  it("drops an answer that comes after a later request's", () => {
    const gate = createGate();
    const first = gate.begin();
    const second = gate.begin();
    expect(second.take()).toBe(true);
    expect(first.take()).toBe(false);
  });
  it("takes answers that come in order", () => {
    const gate = createGate();
    const first = gate.begin();
    const second = gate.begin();
    expect(first.take()).toBe(true);
    expect(second.take()).toBe(true);
  });
  it("drops every answer asked before a logout, and takes the ones asked after", () => {
    const gate = createGate();
    const before = gate.begin();
    gate.reset();
    expect(before.live()).toBe(false);
    expect(before.take()).toBe(false);
    const after = gate.begin();
    expect(after.live()).toBe(true);
    expect(after.take()).toBe(true);
  });
});
