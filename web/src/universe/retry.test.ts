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

  it("names the indices without a row when every part came (code review/codex.md 2026-12-17)", () => {
    expect(retryText({ ...idle, failures: 2, missing_indices: ["S&P500", "VIX"],
      next_retry_at: "2026-12-17T07:01:30" }))
      .toBe("지수 일부 없음 S&P500, VIX (2회 시도) · 다음 시도 07:01:30");
    // A failed part comes first: the indices are named in the error text beside it.
    expect(retryText({ ...idle, failures: 1, failed_parts: ["KOSDAQ"], missing_indices: ["VIX"],
      next_retry_at: "2026-12-17T07:00:30" }))
      .toBe("불러오기 실패 KOSDAQ (1회 연속) · 다음 시도 07:00:30");
    expect(retryText({ ...idle, missing_indices: [] })).toBe("");
  });
});
