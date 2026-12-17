// retryText: the footer's words for the server's network wait and retries (2026-12-17).
import { describe, expect, it } from "vitest";
import { retryText } from "./retry";

const idle = {
  waiting_for_network: false, waiting_since: null, failures: 0, failed_parts: [],
  network_down: false, next_retry_at: null,
};

describe("retryText", () => {
  it("says nothing when all is well or the field is missing", () => {
    expect(retryText(idle)).toBe("");
    expect(retryText(undefined)).toBe("");
  });

  it("says the start waits for the network", () => {
    expect(retryText({ ...idle, waiting_for_network: true, waiting_since: "2026-12-17T07:00:05" }))
      .toBe("네트워크 연결 대기 중 (07:00:05부터)");
  });

  it("names the parts, the count, the network and the next try", () => {
    expect(retryText({ ...idle, failures: 3, failed_parts: ["KOSPI", "KOSDAQ"], network_down: true,
      next_retry_at: "2026-12-17T07:04:00" }))
      .toBe("불러오기 실패 KOSPI, KOSDAQ (3회 연속 · 네트워크 없음) · 다음 시도 07:04:00");
    expect(retryText({ ...idle, failures: 1, failed_parts: ["KOSPI"], next_retry_at: "2026-12-17T07:00:30" }))
      .toBe("불러오기 실패 KOSPI (1회 연속) · 다음 시도 07:00:30");
  });
});
