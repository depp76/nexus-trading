import { describe, expect, it } from "vitest";
import type { Notice } from "../api";
import { newsLine, newsOn } from "./news";

const last = { mark: "2026-12-22T16:00:00+00:00", status: "done", ended_at: "2026-12-22T16:40:00+00:00", stocks: 1017,
               new_titles: 1340, waiting: 0 };
const notice = (over = {}): Notice => ({ type: "news", enabled: true, running: false, last_run: null, error: "", ...over }) as Notice;

describe("the news switch", () => {
  it("is unknown until the server has said", () => {
    expect(newsOn(undefined)).toBeNull();
    expect(newsOn(notice())).toBe(true);
    expect(newsOn(notice({ enabled: false }))).toBe(false);
    expect(newsLine(undefined)).toBe("");
  });

  it("says the last night on Korea's clock and what is next", () => {
    expect(newsLine(notice())).toBe("매일 01:00 수집");
    expect(newsLine(notice({ last_run: last }))).toBe("12-23 완료 · 새 제목 1,340건 · 매일 01:00 수집");
    expect(newsLine(notice({ enabled: false, last_run: { ...last, status: "cancelled" } })))
      .toBe("12-23 멈춤 · 새 제목 1,340건 · 꺼짐");
  });

  it("says the labelling under way and one that failed", () => {
    const labels = { running: true, status: "running", labelled: 40, waiting: 1200, error: "" };
    expect(newsLine(notice({ last_run: last, labels }))).toBe("AI 분류 중 · 남은 제목 1,200건");
    expect(newsLine(notice({ labels: { ...labels, waiting: 0 } }))).toBe("AI 분류 중");       // between the two steps
    expect(newsLine(notice({ labels: { ...labels, waiting: 0, weeks_waiting: 3400 } }))).toBe("AI 묶는 중 · 남은 주 3,400건");
    expect(newsLine(notice({ labels: { ...labels, running: false, status: "unavailable" } }))).toBe("AI 분류 실패 · 매일 01:00 수집");
    expect(newsLine(notice({ labels: { ...labels, running: false, status: "done" } }))).toBe("매일 01:00 수집");
  });

  it("says a run under way, a server without KIS and a failure", () => {
    expect(newsLine(notice({ running: true }))).toBe("지금 수집 중");
    expect(newsLine(notice({ running: true, enabled: false }))).toBe("멈추는 중");
    expect(newsLine(notice({ error: "disabled" }))).toBe("이 서버는 KIS를 쓰지 않음 · 매일 01:00 수집");
    expect(newsLine(notice({ error: "RuntimeError" }))).toBe("실패 (RuntimeError) · 매일 01:00 수집");
  });
});
